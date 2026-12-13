"""Worksheet-scoped account detection. No worksheet contents leave the worker."""
from collections import defaultdict
import re
from openpyxl.utils.cell import range_boundaries
from .errors import RedactorError

_HEADER = re.compile(r'(?:(?:甲方|乙方|丙方|对方|客户|受益人|供应商|单位|个人|收款人?|付款人?|结算|开户|对公|转入|转出|存款|贷款|借款人?|银行|人民币|基本|一般|还款|扣款|划款|指定|入账|出账|退费|退款|银行卡|储蓄卡|信用卡|卡))*'
                     r'(?:[账帐]户(?:[账帐]号|号码?)?|[账帐]号(?:码)?|卡号|银行卡号|开户行[账帐]号|银行[账帐]户号码|IBAN|ACCOUNT(?:NO\.?|NUMBER))',re.I)
_RESET = re.compile(r'(?:金额|余额|合计|总额|单价|流水号|单号|订单|日期|时间|序号|电话|发票|开户行|名称|户名|编号|税额|手机号|合同号|本金|费用|利息|项目|备注|用途|工资|薪资|姓名|证件|身份证|开户银行|币种|数量|总计|比例|地址|信用代码)')
_VALUE = re.compile(r'(?<![\w.])\d+(?:[ \t\u00a0\u202f\u3000‐‑‒–—−－﹣-]+\d+)*(?![\w.]|[,，]\d|[%％])')
_SEPARATORS = re.compile(r'[ \t\r\n\u00a0\u3000:：*＊]+')
_DATE = re.compile(r'(?:19|20)\d{2}[- ]\d{1,2}[- ]\d{1,2}')

def _title(value):
    value=_SEPARATORS.sub('',value)
    return re.sub(r'[（(](?:必填|选填|文本|数字|[0-9～~至\-]+位)[）)]$', '', value)

def value_spans(text):
    for match in _VALUE.finditer(text):
        value=match.group()
        if 6<=sum(c.isdigit() for c in value)<=32 and not _DATE.fullmatch(value):
            yield match.span()

def rows(doc):
    groups=defaultdict(list)
    for seg in doc['segments']:
        loc=seg['location']
        if 'column' in loc and 'row' in loc and 'sheet_index' in loc:
            groups[loc['sheet_index'],loc['row']].append(seg)
    return groups

def merged_headers(doc):
    return {(si,top,left):right for si,s in enumerate(doc.get('metadata',{}).get('sheets',[]))
            for ref in s.get('merged',[]) for left,top,right,_ in [range_boundaries(ref)]}

def account_cells(doc):
    """Track column scopes, repeating and merged headers and local key/value pairs."""
    merges=merged_headers(doc)
    previous_sheet=None
    for (sheet,row),group in sorted(rows(doc).items()):
        if sheet!=previous_sheet:
            active=set()
            previous_sheet=sheet
        preceding=None
        for seg in sorted(group,key=lambda s:s['location']['column']):
            column=seg['location']['column']
            value=seg['text']
            label=_title(value)
            last=merges.get((sheet,row,column),column)
            if _HEADER.fullmatch(label):
                active.update(range(column,last+1))
                preceding=last
                continue
            if _RESET.search(label) and not re.search(r'\d',label):
                active.difference_update(range(column,last+1))
            if column in active or preceding==column-1:
                yield seg
            preceding=None

def add_accounts(doc,predictions):
    doc['issues']=[i for i in doc.get('issues',[]) if i['code']!='number_precision']
    warnings=0
    for seg in account_cells(doc):
        items=predictions[seg['id']]
        for start,end in value_spans(seg['text']):
            original=seg['text'][start:end]
            items[:]=[p for p in items if p['end']<=start or p['start']>=end]
            items.append(dict(start=start,end=end,original=original,kind='bank_account',confidence=.99,source='Excel 账号字段'))
            if seg['location'].get('scalar_type') in {'int','float'} and len(original)>15:
                warnings+=1
    if warnings:
        doc['issues'].append(dict(code='number_precision',blocking=False,
            message=f'有 {warnings} 个账号以超过 15 位的数值保存，Excel 可能已舍入或丢失前导零。请向原始材料核对，还原仅能恢复当前保存值。'))

def column_targets(doc,change):
    if doc.get('kind')!='xlsx' or not isinstance(change,dict) or type(change.get('enabled')) is not bool or any(
            type(change.get(k)) is not int for k in ('column','sheet_index')):
        raise RedactorError('column','请选择账号所在工作表和列。')
    selections=[]
    for s in doc['segments']:
        loc=s['location']
        if loc.get('column')!=change['column'] or loc.get('sheet_index')!=change['sheet_index']:continue
        selections.extend({'segment_id':s['id'],'start':a,'end':b,'kind':'bank_account'} for a,b in value_spans(s['text']))
    if not selections:
        raise RedactorError('column','所选列未找到可标记的 6 至 32 位账号，请核对后手动选词。')
    return selections
