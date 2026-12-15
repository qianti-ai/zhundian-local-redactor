"""Verification over the actual reconstructed Office and AI artifacts.

Use source coordinates and a second, conservative label scan instead of
trusting findings or concatenating unrelated workbook cells.
"""
from collections import defaultdict, Counter
import re
from openpyxl.utils.cell import range_boundaries
from .textops import apply_edits
from .mapping import TOKEN
from .validation import independent_number_findings

def _error(code,message):
    return {'code':code,'message':message,'blocking':True}

def _contexts(doc):
    spans={}
    for index,sheet in enumerate(doc.get('metadata',{}).get('sheets',[])):
        for area in sheet.get('merged',[]):
            left,top,right,bottom=range_boundaries(area)
            spans[index,top,left]=right
    headings={}
    for seg in doc['segments']:
        pos=seg['location']
        if 'column' not in pos:continue
        sheet,row,col=pos['sheet_index'],pos['row'],pos['column']
        label=re.sub(r'[\s:：﹕=＝*＊]','',seg['text'])
        label=re.sub(r'[（(][^()（）]{0,15}[）)]$','',label)
        if re.search(r'(?:[账帐](?:号(?:码)?|户(?:号码?)?)|卡号|IBAN|ACCOUNT(?:NO\.?|NUMBER))$',label,re.I) and not re.search(r'\d',label):
            right=spans.get((sheet,row,col),col)
            for c in range(col,right+1):headings[sheet,c]=row
            continue
        if re.search(r'金额|单价|余额|合计|总额|日期|时间|编号|单号|发票|流水|订单|姓名|地址|名称|户名|备注|币种|用途|开户行|开户银行|电话|证件|序号|利息|税额|费用|本金|薪资|工资|比例|信用代码|数量|合同号|项目',label) and not re.search(r'\d',label):
            for c in range(col,spans.get((sheet,row,col),col)+1):headings.pop((sheet,c),None)
            continue
        if (sheet,col) in headings or headings.get((sheet,col-1))==row:
            yield seg['id']

def unchecked_account_numbers(text):
    # Independently scan the source even if primary detection returned nothing.
    for m in re.finditer(r'(?<![.\d])\d+(?:[ \t\u00a0\u202f\u3000‐‑‒–—−－﹣-]+\d+)*(?![.\d])',text):
        if sum(c.isdigit() for c in m.group())<6 or re.fullmatch(r'(?:19|20)\d\d[- ]\d{1,2}[- ]\d{1,2}',m.group()):continue
        yield m.start(),m.end()


def verify_cells(doc, analysis, edits):
    by_cell=defaultdict(list)
    for edit in edits:by_cell[edit['segment_id']].append(edit)
    checked=set(_contexts(doc))
    actual={s['id']:s['text'] for s in analysis['segments']}
    allowed=defaultdict(set)
    for f in doc['findings']:
        if not f['enabled'] and not f.get('superseded') and f.get('reviewed'):
            allowed[f['segment_id']].add((f['start'],f['end'],f['original']))
    for seg in doc['segments']:
        sid=seg['id']
        if 'column' not in seg['location']:continue
        chosen=by_cell.get(sid,[])
        if chosen and actual.get(sid)!=apply_edits(seg['text'],chosen):
            return [_error('cell_mismatch','工作表实际内容与复核选区不符，已阻止整组文件导出。')]
        if sid not in checked:continue
        if sid not in actual:
            return [_error('missing_cell','导出工作表缺少账号列中的内容，请核对原件。')]
        for a,b in unchecked_account_numbers(seg['text']):
            if (a,b,seg['text'][a:b]) in allowed[sid]:continue
            if not any(e['start']<=a and e['end']>=b for e in chosen):
                problem = _error('new_sensitive',f"第 {seg['location']['sheet_index']+1} 张表 {seg['location']['cell']} 仍有疑似账号。请标记或明确保留该位置。")
                problem['location'] = {k:seg['location'][k] for k in ('sheet','cell') if k in seg['location']}
                return [problem]
    return []

def verify_ai(path,analysis,groups,entities):
    try:
        saved=path.read_bytes().decode('utf-8')
    except (OSError,UnicodeError):
        return [_error('ai_unreadable','无法重新读取配套 AI 文本，禁止导出。')]
    # Reconstruct from the already checked output and approved tokens only.
    known={e['token'] for e in entities}
    if any(token not in known for group in groups for token in group):
        return [_error('alias_unknown','配套文本含有未知的关联代号。')]
    body='\n'.join(s['text'] for s in analysis['segments'])
    if groups:
        body+='\n\n主体别名关系（以下占位符属于同一主体，返回时保留各自写法）：\n'+'\n'.join(' = '.join(group) for group in groups)
    if saved!=body:
        return [_error('ai_mismatch','配套 AI 文本与已复查成果不符，已阻止整组文件导出。')]
    return []

def detect_numbers(channels,tokens,exempt,*,per_line=False):
    line_end=re.compile(r'[ \t]*[\r\n]')
    def placeholder(match):
        if match.group() not in tokens:
            return match.group()
        # A verified account token already fills the field. Removing it as
        # whitespace can make an unrelated amount on the next line look
        # like the account. Keep checking any suffix on the very same line.
        if match.group().startswith('〔账户_') and line_end.match(match.string,match.end()):
            return '。'
        return ' '
    for text in channels:
        # Preserve segment boundaries for spreadsheets.
        counts=Counter()
        for part in text.splitlines() if per_line else (text,):
            part=TOKEN.sub(placeholder,part)
            for hit in independent_number_findings(part):
                counts[hit['original']]+=1
                if counts[hit['original']]>exempt[hit['original']]:
                    return [_error('new_sensitive','导出复查发现号码或邮箱残留，请返回复核。')]
    return []

def residual(confirmed,channels,exempt):
    """Linear scan over numeric runs keeps ledgers with many identifiers usable."""
    numbers={v for v in confirmed if v.isdecimal()}
    sizes={len(v) for v in numbers}
    for text in channels:
        if any(text.count(v)>exempt[v] for v in confirmed-numbers if v):
            return True
        seen=Counter()
        next_allowed={}
        for match in re.finditer(r'\d+',text):
            run=match.group()
            for size in sizes:
                for start in range(len(run)-size+1):
                    candidate=run[start:start+size]
                    if candidate in numbers and next_allowed.get(candidate,0)<=start+match.start():
                        next_allowed[candidate]=match.start()+start+size
                        seen[candidate]+=1
                        if seen[candidate]>exempt[candidate]:
                            return True
    return False
