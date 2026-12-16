import re
import uuid
from .textops import apply_edits
from .errors import RedactorError

LABELS = {'person':'人物','organization':'机构','phone':'电话','id_card':'证件','credit_code':'信用代码','bank_account':'账户','email':'邮箱','address':'地址','date':'日期','amount':'金额','region':'地区','product':'产品','drug':'药品','custom':'信息'}
TOKEN = re.compile(r'〔([^〔〕\n]{1,100})〕')
SUSPICIOUS = re.compile(r'[〔\[【<][^〔〕\[\]【】<>\n]{0,60}?(?:人物|机构|电话|证件|信用代码|账户|邮箱|地址|日期|金额|地区|产品|药品|信息)[_＿][^〔〕\[\]【】<>\n]{0,80}[〕\]】>]')
FRAGMENT = re.compile(r'(?:人物|机构|电话|证件|信用代码|账户|邮箱|地址|日期|金额|地区|产品|药品|信息)[_＿\s]+[A-Za-z0-9]{6,40}[_＿\s]+\d{1,12}')
TOKEN_START = re.compile(r'(?:人物|机构|电话|证件|信用代码|账户|邮箱|地址|日期|金额|地区|产品|药品|信息)[_＿]')


def entity_for(state, original, kind, *, force=False, lookup=None):
    if not force and lookup is not None:
        if (original,kind) in lookup: return lookup[(original,kind)]
    elif not force:
        for entity in state['entities']:
            if entity['original'] == original and entity['kind'] == kind and not entity.get('split'):
                return entity
    counter = state.get('counter', 0)+1
    state['counter'] = counter
    token = f"〔{LABELS.get(kind, '信息')}_{state['id'][:12]}_{counter:04d}〕"
    entity = {'id':uuid.uuid4().hex, 'kind':kind, 'original':original, 'token':token, 'enabled':True, 'split':force, 'group_id':None}
    state['entities'].append(entity)
    if lookup is not None and not force: lookup[(original,kind)]=entity
    return entity


def restore_text(text, entities, *, values=None):
    if values is None: values = {e['token']: e['original'] for e in entities}
    edits, issues = [], []
    for match in TOKEN.finditer(text):
        if match.group() in values:
            if (match.start()>0 and text[match.start()-1] in '〔[［【<') or (match.end()<len(text) and text[match.end()] in '〕]］】>'):
                issues.append({'code':'nested_token','message':'存在嵌套占位符，请与脱敏稿核对。','blocking':True})
            edits.append({'start':match.start(), 'end':match.end(), 'replacement':values[match.group()]})
        elif '_' in match.group():
            issues.append({'code':'unknown_token','message':'存在未知或其他事项的占位符。','blocking':True})
    normalized = text.translate(str.maketrans({'［':'[','］':']','＿':'_'}))
    for match in SUSPICIOUS.finditer(normalized):
        if match.group() not in values and not any(i['code']=='unknown_token' for i in issues):
            issues.append({'code':'altered_token','message':'存在被改写的占位符，请与脱敏稿核对。','blocking':True})
    for match in FRAGMENT.finditer(text):
        if match.start()==0 or text[match.start()-1:match.end()+1] not in values:
            issues.append({'code':'incomplete_token','message':'存在缺失括号或格式被改写的占位符，请核对。','blocking':True})
            break
    exact_ranges=[(m.start(),m.end()) for m in TOKEN.finditer(text) if m.group() in values]
    for match in TOKEN_START.finditer(text):
        if not any(start<match.start()<end for start,end in exact_ranges):
            issues.append({'code':'incomplete_token','message':'存在疑似受损的占位符，请核对原脱敏稿。','blocking':True})
            break
    if issues: return text, [], issues
    return apply_edits(text, edits), edits, issues
