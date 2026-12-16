"""Local rules plus pinned ONNX NER. Never imports a remote inference client."""
import json
import re
from datetime import date
from pathlib import Path
import numpy as np
from .errors import RedactorError

_ROLE = (r'(?:被申请人|申请人|原告|被告|联系人|法定代表人|委托代理人|委托诉讼代理人|'
         r'诉讼代理人|被上诉人|上诉人|申请执行人|姓名)')
_ROLE_BEFORE = re.compile(_ROLE + r'[：: \t　]*$')
_PREDICATE = (r'(?:主张|认为|请求|要求|提出|提起|起诉|辩称|答辩|陈述|诉称|承认|认可|否认|'
              r'承担|负担|提供|提交|指定|委托|授权|申请|同意|确认|支付|履行|应当|已经|依法|'
              r'到庭|出庭|缺席|签收|签字|签署|违约|反诉|上诉|不服|撤回|撤诉|举证|质证|证明)')
_NEXT_ROLE = r'(?:以及|及其|和|与|及|诉)(?=' + _ROLE + r'|代理人|律师)'
_ROLE_PERSON = (_ROLE + r'[：: \t　]*([\u4e00-\u9fff]{2,4}?)(?=[、，,。；;\s（(）)]|$|'
                + _PREDICATE + r'|' + _NEXT_ROLE + r')')
_VERB = re.compile(_PREDICATE)
_ROLE_PHRASE = re.compile(
    r'(?:代理|委托|法定|诉讼|'
    r'本人|双方|一方|一审|二审|公司|单位|职员|员工|律师|住所|证据|意见|责任|权利|义务|合同|关系|代表|'
    r'名下|之间|一并|共同|自行|全部|关于|根据|按照|没有|无需|尚未|明确|实际|直接|'
    + _ROLE + r'|[方已未均尚不应曾亦须仍又并]?' + _PREDICATE + r')')
# An unlabelled role in prose is weak evidence. This is a positive signal for
# rules only, not a whitelist for names from an explicit field or the model.
_COMMON_INITIAL = frozenset(
    '王李张刘陈杨黄赵吴周徐孙马朱胡郭何林高罗郑梁谢宋唐许邓冯韩曹曾彭萧肖'
    '田董潘袁蔡蒋余于杜叶程魏苏吕丁任沈姚卢姜崔钟谭陆汪范金石廖贾夏韦付傅'
    '方白邹孟熊秦邱江尹薛闫段雷侯龙史陶黎贺顾毛郝龚邵万钱严赖孔武戴莫向汤'
    '常温康施文牛洪包安易聂殷翟章鲁倪庞樊兰葛焦俞辛伍季裴费柳乔欧庄穆'
    '滕齐祝左管盛尤苗童曲凌舒阮纪颜梅耿郁阎席路蓝戚涂房仇皮单巫乐祁'
    '郜柴裘应翁邬明吉汲申尚查楚景简关习贲褚尉甄靳解阙岑和平计缪鲍池'
    '游时宁卓华连秋骆佟闵阚冷卫邢昝邝仲原师慕容司赫诸闻东')
_COMPOUND = ('欧阳','司马','夏侯','诸葛','慕容','上官','令狐','独孤','皇甫','长孙','公孙',
             '公羊','南宫','百里','万俟','东方','司徒','司空','闻人','尉迟','赫连','宇文')


def role_person(value, *, explicit=False, model=False):
    """Return the name part of a role field. Never strip a possible surname."""
    if value.endswith(('公司','银行','大学','支行','事务所','医院','学院','中心','法院')):
        return ''
    # A short name may be followed immediately by a verb, even in a table.
    verb = _VERB.search(value, 2)
    if verb:
        value = value[:verb.start()]
    if not 2 <= len(value) <= 8:
        return ''
    if _ROLE_PHRASE.match(value):
        return ''
    if not explicit and not model and not value.startswith(_COMPOUND) and (
        len(value) > 3 or value[0] not in _COMMON_INITIAL
    ):
        return ''
    return value


PATTERNS = [
 ('email', r'[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}'),
 # Keep complete web hosts together instead of treating their suffix as an organisation.
 ('custom', r'(?i)(?<![A-Z0-9_@.-])(?:[A-Z0-9](?:[A-Z0-9-]{0,61}[A-Z0-9])?\.){1,12}(?:cn|com|org|net|gov|edu|info|biz|int|io|ai|tech|hk|tw|uk|de|jp|us)(?![A-Z0-9_-]|\.[A-Z0-9])'),
 ('id_card', r'(?<!\d)\d{17}[\dXx](?!\d)'),
 ('phone', r'(?<!\d)(?:\+?86[- ]?)?1[3-9]\d[- ]?\d{4}[- ]?\d{4}(?!\d)'),
 ('phone', r'(?<!\d)0\d{2,3}[- ]\d{7,8}(?!\d)'),
 ('credit_code', r'(?<![A-Z0-9])[159Y][1239]\d{6}[0-9A-HJ-NPQRTUWXY]{10}(?![A-Z0-9])'),
 ('bank_account', r'(?<![A-Za-z0-9])[0-9]{16,32}(?![A-Za-z0-9])'),
 ('person', _ROLE_PERSON),
 ('organization', r'(?:[\u4e00-\u9fffA-Za-z0-9]|[（(](?!以下简称|简称|下称)[\u4e00-\u9fffA-Za-z0-9]{1,20}[）)]){2,60}?(?:有限责任公司|股份有限公司|有限公司|律师事务所|公司)'),
 ('address', r'(?:送达地址|通讯地址|联系地址|注册地址|住址|住所地?|地址|邮寄至|送达至|寄送至|送至)[：:\s]*([^，,。；;\n]{5,80})'),
]
OPTIONAL = [('dates','date',r'\d{4}[年./-]\d{1,2}[月./-]\d{1,2}日?'),('amounts','amount',r'(?:人民币|￥|¥)?\d[\d,.]*(?:万元|亿元|元)'),('regions','region',r'[\u4e00-\u9fff]{2,8}(?:省|自治区|市|区|县)')]

# Account values are not limited to payment-card lengths. Normalization is
# strictly one code point to one code point so matches still address source text.
_NUMBER_TRANSLATION = str.maketrans('０１２３４５６７８９－﹣−', '0123456789---')
_ACCOUNT_LABEL = r'(?:银行卡号|(?:银行|收款|付款|结算|对公|开户)?(?:[账帐]号|[账帐]户(?:号(?:码)?)?)|卡号)'
_ACCOUNT_PREFIX = re.compile(_ACCOUNT_LABEL + r'[ \t\u00a0\u3000:：]*(?:\r?\n[ \t\u00a0\u3000:：]*)?$')
_ACCOUNT_RUN = re.compile(r'(?<![A-Za-z0-9])[0-9]+(?:[ \t\u00a0\u3000-]+[0-9]+)*(?![A-Za-z0-9])')
_MONEY_AFTER = re.compile(r'[ \t\u00a0\u3000]*(?:[万亿]?元|%|％)')
_DATE_IN_GROUPS = re.compile(r'(?:19|20)[0-9]{2}[- ][0-9]{1,2}[- ][0-9]{1,2}(?![0-9])')


def _explicit_account_before(text, start):
    return bool(_ACCOUNT_PREFIX.search(text[max(0,start-60):start]))


def _account_runs(text):
    """Source-preserving full account spans plus rejected oversized group spans."""
    normalized=text.translate(_NUMBER_TRANSLATION)
    found=[]; oversized=[]
    for match in _ACCOUNT_RUN.finditer(normalized):
        start,end=match.span();value=match.group()
        explicit=_explicit_account_before(normalized,start)
        groups=re.findall(r'[0-9]+',value)
        digits=sum(map(len,groups))
        grouped=len(groups)>1
        # Without a label, prefer recognizable printed account grouping over
        # concatenating two phone numbers or unrelated long identifiers.
        shaped=grouped and all(2<=len(group)<=6 for group in groups)
        if digits>32:
            if explicit or shaped:oversized.append((start,end))
            continue
        if not (6<=digits<=32 if explicit else 16<=digits<=32):continue
        if not explicit and (not grouped or not shaped):continue
        if grouped and _MONEY_AFTER.match(normalized[end:]):continue
        if not explicit and _DATE_IN_GROUPS.search(value):continue
        if not explicit:
            chosen,_=number_classification(normalized,start,end)
            if chosen!='bank_account':continue
        found.append({'start':start,'end':end,'kind':'bank_account',
                      'confidence':.99 if explicit else .8,'original':text[start:end]})
    return found,oversized

# A legal suffix does not turn a pronoun or a whole contract clause into a name.
# These are grammatical categories, not a blacklist of particular client lines.
_ORG_TYPE = r'(?:公司|单位|企业|机构|组织|银行|法院|事务所)'
_GENERIC_ORG_END = re.compile(r'(?:(?:贵|本|该|我|你|您|其|各|这|那|某|对方|双方|相关|有关|上述|前述|下述|各自|其他|其它|任一|任何|一家|几家|某家|这家|那家)' + _ORG_TYPE + r'|我司|贵司|你司|本司|该司|我方|贵方|对方)$')
_GENERIC_FULL_NAME = re.compile(r'(?:本|该|某|上述|前述|其他|一家)(?:有限责任公司|股份有限公司|有限公司)$')
_GENERIC_ORGS = {'公司','有限公司','有限责任公司','股份有限公司','集团公司','分公司','子公司','母公司',
                 '单位','企业','机构','组织','银行','法院','事务所','政府','监管部门','公安机关','检察院',
                 '关联公司','关联企业','上市公司','非上市公司','国有企业','民营企业','金融机构','第三方机构',
                 '政府主管部门','主管部门','主管机关','政府机关','行政机关','司法机关','人民法院','律师事务所',
                 '合作公司','合作企业','目标公司','所属公司','承包公司','施工单位','建设单位','用人单位','本单位'}
_ORG_LEADING_CONTEXT = re.compile(
    r'(?:以下简称|简称|下称|任职于|供职于|就职于|受聘于|隶属于|服务于|甲方|乙方|丙方|丁方|'
    r'被申请人|申请人|被告|原告|委托人|受托人|本单位|本公司|贵公司|我司|你司|贵司|我方|贵方|双方|我们|'
    r'应当|应该|必须|需要|依法|定期|按照|以及|或者|并且|'
    r'委托|授权|聘请|通知|告知|要求|指定|选择|转交给|支付给|交付给|提供给|发送给|送达至)')
_ORG_ACTION = re.compile(r'(?:委托|授权|聘请|通知|告知|指定|选择|转交给|支付给|交付给|提供给|发送给|送达至)(?:向|给)?')
_ORG_EVENT_TIME = re.compile(r'已(?:经)?|曾经|尚未|即将')
_ORG_DEADLINE = re.compile(r'(?<!\d)(?:\d{4}[年./-])?\d{1,2}[月./-]\d{1,2}日?[之以]?[前后]$')
_CLAUSE_SUBJECT = re.compile(r'本单位|本公司|我司|贵司|你司|我方|贵方|双方|甲方|乙方|我们|个人信息|相关资料|上述材料|本合同|本协议')
_NAMED_ORG_CONTEXT = re.compile(r'(?:公司名称|单位名称|企业名称|名称|甲方|乙方|丙方|丁方|原告|被告|申请人|被申请人|以下简称|简称|下称)[：:\s“\"「『]*$')
_PARTY = re.compile(r'(?:被申请人|申请人|原告|被告|甲方|乙方|丙方|丁方|被上诉人|上诉人|委托人|受托人)$')
_FORMAL_TITLE = ('有限责任公司','股份有限公司','有限公司','律师事务所')
_ORG_SUFFIX = _FORMAL_TITLE + ('公司','支行','分行','银行','大学','学院','法院','医院','事务所','研究所')
_LINK_BEFORE = re.compile(
    r'(?:向|给|由|与|为|对|和|在|及|至|系|诉|同|从|于|由其|与其|'
    r'任职于|服务于|隶属于|受聘于|就职于|供职于|诉至|起诉|支付|授权|委托|出具|通知|'
    r'申请|要求|指定|联系|通过|代表|加入|转至|送达|属于|包括|涉及|针对|来自|关于|聘请)$')
_CLAUSE_CUE = re.compile(
    r'(?:依法|根据|按照|以上|上述|下列|应当|已经|有关|本案|该|其|仅|经|均|由|向|'
    r'提供|支付|提交|负责|承担|通知|提出|申请|收取|起诉|判决|诉讼|审理|签订|确认|查明|'
    r'委托|要求|授权|请求|原告|被告|甲方|乙方|代理人|代表人|[0-9]日)')
_DECLARED_FIELD = re.compile(
    r'(?:名称|甲方|乙方|丙方|丁方|原告|被告|申请人|委托人|受托人|开户行|开户银行|'
    r'收款人|收款单位|账户名称|借款人|担保人)[ \t　]*[：:=＝][ \t　“"「『]*$')
_ALIAS_DECLARATION = re.compile(r'(?:以下简称|简称|下称)[为作：:\s]*[“\"「『]?([\u4e00-\u9fffA-Za-z0-9]{1,20}?公司)(?=[”\"」』）)、，,。；;\s]|$)')


def is_valid_organization(text):
    """Reject generic references and polluted learned phrases, not named entities.

    Engine also uses this check before propagating previous automatic findings.
    Existing dictionary tokens remain valid for restoring older exports.
    """
    value = str(text).strip()
    if not 2 <= len(value) <= 100 or not re.search(r'[\u4e00-\u9fffA-Za-z]', value): return False
    if value in _GENERIC_ORGS or _GENERIC_ORG_END.search(value) or _GENERIC_FULL_NAME.fullmatch(value): return False
    if re.search(r'(?:的|所称的|所述的)公司$', value): return False
    if _ORG_LEADING_CONTEXT.match(value): return False
    if any(_CLAUSE_SUBJECT.search(value[:m.start()]) for m in _ORG_ACTION.finditer(value)): return False
    return True


def _declared_aliases(text):
    return {m.group(1) for m in _ALIAS_DECLARATION.finditer(text) if is_valid_organization(m.group(1))}


def valid_identity_number(value):
    """Structural/date/checksum check, not a claim that a real identity exists."""
    if not re.fullmatch(r'\d{17}[\dXx]', value): return False
    provinces = {'11','12','13','14','15','21','22','23','31','32','33','34','35','36','37',
                 '41','42','43','44','45','46','50','51','52','53','54','61','62','63','64','65','71','81','82'}
    if value[:2] not in provinces or value[14:17] == '000': return False
    try:
        birth = date(int(value[6:10]), int(value[10:12]), int(value[12:14]))
        if not date(1900, 1, 1) <= birth <= date.today(): return False
    except ValueError: return False
    weights = (7,9,10,5,8,4,2,1,6,3,7,9,10,5,8,4,2)
    return value[-1].upper() == '10X98765432'[sum(int(c)*w for c,w in zip(value[:17],weights)) % 11]


def number_classification(text, start, end):
    value = text[start:end]
    context = re.split(r'[，,。；;\n]', text[max(0,start-30):start])[-1]
    if _explicit_account_before(text,start):return 'bank_account',.99
    if re.search(r'社会信用代码|信用代码', context): return 'credit_code', .99
    id_context = list(re.finditer(r'身份证|公民身份号码|居民身份号码|证件(?:号码|号)', context))
    account_context = list(re.finditer(r'银行账号|银行卡号|账号|帐号|账户|卡号', context))
    if account_context and (not id_context or account_context[-1].start() > id_context[-1].start()):
        return 'bank_account', .99
    if id_context:
        # OCR errors or invalid checksums never suppress an explicitly labelled ID.
        return 'id_card', .99 if valid_identity_number(value) else .85
    if valid_identity_number(value): return 'id_card', .98
    if re.search(r'(?:证据|订单|流水|合同|发票|案卷|业务|附件)(?:编号|号码|号|流水)?[：:\s]*$', context):
        return None, 0.0
    if (_MONEY_AFTER.match(text[end:]) or re.search(r'(?:金额|价款|总价|人民币|[￥¥])[：:\s]*$',context)
            or text[start-1:start] in {'.',','} or text[end:end+1] in {'.',','} and re.match(r'[.,][0-9]',text[end:])):
        return None,0.0
    return ('id_card', .75) if value[-1] in 'Xx' else ('bank_account', .8)


def organization_start(text, start, end):
    # Context labels are not part of a company's name. Parenthetical locations
    # (e.g. 上海（中国）公司) remain intact; alias-introduction parentheses split spans.
    original_start = start
    # Trim a clear action boundary only when the preceding material is a clause.
    # A company name containing e.g. "委托投资" is not split just for that word.
    for action in _ORG_ACTION.finditer(text[start:end]):
        if _CLAUSE_SUBJECT.search(text[start:start+action.start()]):
            original_start = start + action.end()
        elif not _NAMED_ORG_CONTEXT.search(text[max(0,start-30):start]):
            # Punctuation can leave just the day inside the matched name.
            # Require the full date in context, or a standalone tense marker.
            verb = start + action.start()
            if (_ORG_EVENT_TIME.fullmatch(text[start:verb])
                    or _ORG_DEADLINE.search(text[max(0,start-16):verb])):
                original_start = verb
    start = original_start
    had_context = False
    party_label = False
    while start < end:
        match = _ORG_LEADING_CONTEXT.match(text[start:end])
        if match:
            start += match.end()
            had_context = True
            party_label = bool(_PARTY.fullmatch(match.group()))
        elif party_label and not re.match(r'(?:甲方|乙方|丙方|丁方)', text[start+1:end]):
            # 与、和、向 can also start a registered name immediately after
            # a party label. Wait for stronger evidence before discarding them.
            break
        elif text[start] in '向与和及或给由' and (had_context or text[max(0,start-8):start].endswith(('公司','事务所','）',')'))
                                                  or re.match(r'(?:甲方|乙方|丙方|丁方)', text[start+1:end])):
            start += 1
        else:
            break
    return start


def rule_findings(text, policy=None):
    patterns = list(PATTERNS)
    for switch, kind, pattern in OPTIONAL:
        if (policy or {}).get(switch): patterns.append((kind,pattern))
    numeric_text=text.translate(_NUMBER_TRANSLATION)
    items,oversized_accounts=_account_runs(text)
    aliases = _declared_aliases(text)
    for kind, pattern in patterns:
        numeric=kind in {'id_card','bank_account','credit_code'}
        for m in re.finditer(pattern,numeric_text if numeric else text):
            a,b = m.span(1 if m.lastindex else 0)
            confidence = .98
            if kind == 'person':
                field = text[m.start():a]
                name = role_person(text[a:b], explicit=bool(re.search(r'[:：]',field))
                                   or field.startswith(('姓名','联系人','法定代表人','委托代理人','委托诉讼代理人','诉讼代理人')))
                if not name: continue
                b = a + len(name)
            if kind in ('id_card', 'bank_account'):
                chosen, confidence = number_classification(numeric_text, a, b)
                if chosen != kind: continue
                if kind=='bank_account' and any(a<end and b>start for start,end in oversized_accounts):continue
                if kind=='bank_account' and any(p['kind']==kind and p['start']==a and p['end']==b for p in items):continue
            if kind == 'credit_code':
                context = re.split(r'[，,。；;\n]', text[max(0,a-30):a])[-1]
                if not re.search(r'社会信用代码|信用代码', context) and (
                    re.search(r'身份证|身份号码|证件(?:号码|号)|账号|帐号|账户|卡号', context)
                    or valid_identity_number(text[a:b])):
                    continue
            if kind == 'organization':
                a = organization_start(text, a, b)
                value = text[a:b]
                if not is_valid_organization(value): continue
                # Bare "...公司" needs a name declaration/party field or a local
                # alias, rather than matching arbitrary prose ending in 公司.
                full_name = value.endswith(_FORMAL_TITLE)
                qualified = bool(re.search(r'[（(][^（）()]+[）)]公司$', value))
                if not (full_name or qualified or value in aliases or _NAMED_ORG_CONTEXT.search(text[max(0,a-30):a])):
                    continue
            items.append({'start':a,'end':b,'kind':kind,'confidence':confidence,'original':text[a:b]})
    for alias in aliases:
        for match in re.finditer(re.escape(alias),text):
            items.append({'start':match.start(),'end':match.end(),'kind':'organization','confidence':.99,'original':alias})
    return items


def _independent_titles(text, items):
    """Only collect names with their own field or line, never arbitrary suffixes."""
    for item in items:
        name = item['original']
        if item['kind'] != 'organization' or not name.endswith(_ORG_SUFFIX):
            continue
        a, b = item['start'], item['end']
        left = text[max(0, a-32):a].rstrip(' \t　')
        right = text[b:b+10].lstrip(' \t　')
        if _DECLARED_FIELD.search(left) and (not right or right[0] in '、，,。；;（(\n\r”"'):
            yield name
        elif (not left or left.endswith(('\n','\r'))) and (not right or right[0] in '\n\r'):
            if not _CLAUSE_CUE.search(name) and not name.startswith(('向','由','与','致','给')):
                yield name


# These contexts link an occurrence to a second name observed in the same
# document, including on a different page. They are not global strip rules.
_REFERENCE_END = re.compile(
    r'(?:第三[方人]|交易对方|相对方|承包方|供应商|承运人|经销商|收款方|付款方|受让方|'
    r'(?:回单|凭证|记录|流水|清单|合同|附件|协议|材料|发票|账单|名单|明细|表格|文件)(?:内|上|中)(?:的|所列)?)$'
)


def _resolve_names(text, items, independent=None, observed=()):
    """Reconcile conflicting evidence *before* removing overlapping spans.

    A company suffix pins the right edge. Accept an interior left edge only
    when it also separates a clause/person from an identified organisation.
    An unrelated shorter company with the same suffix proves nothing by itself.
    """
    orgs = [p for p in items if p['kind'] == 'organization']
    if not orgs:
        return items
    titles = independent if independent is not None else set(_independent_titles(text, items))
    people = [p for p in items if p['kind'] == 'person']
    org_edges = {(p['start'],p['end']) for p in orgs if p['original'].endswith(_ORG_SUFFIX)}
    person_ends = {p['end'] for p in people}
    person_starts = {p['start'] for p in people}
    result = []
    for item in items:
        name = item['original']
        if item['kind'] != 'organization':
            result.append(item)
            continue
        a,b = item['start'],item['end']
        if item.get('source') == 'ner' and any(
            (a,cut) in org_edges and (cut in person_starts or (cut,b) in org_edges)
            for cut in range(a+2,b-1)
        ):
            # A joined prediction must not swallow an adjacent person / company.
            continue
        if name not in titles and name.endswith(_ORG_SUFFIX):
            field = _NAMED_ORG_CONTEXT.search(text[max(0,a-30):a])
            for cut in range(a+1,b-2):
                prefix = text[a:cut]
                suffix = text[cut:b]
                reference = (not field and suffix.endswith(_FORMAL_TITLE) and suffix in observed
                             and _REFERENCE_END.search(prefix))
                corroborated = reference or suffix in titles or (cut,b) in org_edges
                link = _LINK_BEFORE.search(prefix)
                party = _PARTY.search(prefix)
                person = cut in person_ends or (link and a+link.start() in person_ends)
                if not (corroborated or (person and link and name.endswith(_FORMAL_TITLE))):
                    continue
                if suffix in _GENERIC_ORGS or not is_valid_organization(suffix):
                    continue
                # Protect a genuine longer name (location, group or brand
                # prefix). Even a repeated shorter suffix does not license a cut.
                if field and not (person or party or prefix in {'系','为'} or _CLAUSE_CUE.search(prefix)):
                    continue
                if reference or party or (person and (link or corroborated)) or (
                    link and (link.start() == 0 or _CLAUSE_CUE.search(prefix) or suffix in titles)
                ):
                    item = {**item, 'start':cut, 'original':suffix}
                    break
        result.append(item)
    return result


def non_overlapping(items):
    kept=[]
    for item in sorted(items,key=lambda e:(-(e['end']-e['start']),-e['confidence'])):
        if len(item['original'])<2: continue
        if not any(item['start']<old['end'] and item['end']>old['start'] for old in kept): kept.append(item)
    return sorted(kept,key=lambda e:e['start'])


class Detector:
    def __init__(self, resource_root):
        self.root = Path(resource_root)/'ner'
        self.session=None

    def load(self):
        if self.session is not None: return
        required=['model.onnx','tokenizer.json','config.json']
        if not all((self.root/name).is_file() for name in required):
            raise RedactorError('ner_missing','离线中文识别模型不完整，请使用包含模型的完整离线包。')
        import onnxruntime as ort
        from tokenizers import Tokenizer
        self.tokenizer=Tokenizer.from_file(str(self.root/'tokenizer.json'))
        self.tokenizer.enable_truncation(max_length=512)
        opts=ort.SessionOptions(); opts.intra_op_num_threads=2
        self.session=ort.InferenceSession(str(self.root/'model.onnx'),sess_options=opts,providers=['CPUExecutionProvider'])
        self.labels=json.loads((self.root/'config.json').read_text(encoding='utf-8'))['id2label']

    def find(self,text,policy=None):
        self.load()
        found=rule_findings(text,policy)
        kinds={'PER':'person','PERSON':'person','ORG':'organization','LOC':'address'}
        for offset in range(0,len(text),350):
            chunk=text[offset:offset+450]
            enc=self.tokenizer.encode(chunk)
            inputs={'input_ids':np.array([enc.ids],dtype=np.int64),'attention_mask':np.array([enc.attention_mask],dtype=np.int64),'token_type_ids':np.array([enc.type_ids],dtype=np.int64)}
            logits=self.session.run(None,{x.name:inputs[x.name] for x in self.session.get_inputs()})[0][0]
            probs=np.exp(logits-logits.max(axis=-1,keepdims=True)); probs/=probs.sum(axis=-1,keepdims=True)
            current=None
            for idx,(a,b) in enumerate(enc.offsets):
                if a==b: continue
                label=self.labels.get(str(int(logits[idx].argmax())),'O')
                category=label.split('-')[-1]
                kind=kinds.get(category)
                if kind == 'address' and not (policy or {}).get('regions') and not re.search(r'(?:路|街|巷|号|室|楼|栋)',chunk[a:b]):
                    # Detailed addresses have an explicit context rule; do not mask province/city by default.
                    kind=None
                if not kind:
                    if current: found.append(current); current=None
                    continue
                if current and label.startswith('I-') and current['kind']==kind and current['end']==offset+a:
                    current['end']=offset+b; current['original']=text[current['start']:current['end']]
                    current['confidence']=min(current['confidence'],float(probs[idx].max()))
                else:
                    if current: found.append(current)
                    current={'start':offset+a,'end':offset+b,'kind':kind,'source':'ner','confidence':float(probs[idx].max()),'original':text[offset+a:offset+b]}
            if current: found.append(current)
        # Apply the same name/generic distinction to the model's predictions.
        cleaned=[]
        for item in found:
            if item.get('source') == 'ner' and item['kind'] == 'person':
                a = item['start']
                role = _ROLE_BEFORE.search(text[max(0,a-20):a])
                if role:
                    value = re.split(_NEXT_ROLE,text[a:item['end']+10],maxsplit=1)[0]
                    name = role_person(item['original'][:len(value)], model=True)
                    if not name: continue
                    item = {**item,'original':name,'end':a+len(name)}
            if item['kind']=='organization':
                start=organization_start(text,item['start'],item['end'])
                value=text[start:item['end']]
                if not is_valid_organization(value): continue
                item={**item,'start':start,'original':value}
            cleaned.append(item)
        return non_overlapping(_resolve_names(text,cleaned))

    def find_many(self,segments,policy=None):
        """Pack small cells into bounded inference windows without crossing locations."""
        result={s['id']:[] for s in segments}
        batch=[]; length=0
        def flush():
            if not batch: return
            text='\n'.join(s['text'] for s in batch)
            predictions=self.find(text,policy)
            offset=0
            for segment in batch:
                end=offset+len(segment['text'])
                result[segment['id']]=[{**p,'start':p['start']-offset,'end':p['end']-offset} for p in predictions if offset<=p['start'] and p['end']<=end]
                offset=end+1
        for segment in segments:
            # Pure numerical/date cells have no semantic NER gain; still run all PII rules.
            if not re.search(r'[\u4e00-\u9fffA-Za-z]',segment['text']):
                result[segment['id']]=non_overlapping(rule_findings(segment['text'],policy))
                location=segment.get('location',{})
                if not result[segment['id']] and (policy or {}).get('amounts') and location.get('amount_hint') and location.get('scalar_type') in {'int','float'}:
                    result[segment['id']]=[{'start':0,'end':len(segment['text']),'kind':'amount','confidence':0.95,'original':segment['text']}]
                continue
            if batch and length+len(segment['text'])+1>350:
                flush(); batch=[]; length=0
            batch.append(segment); length+=len(segment['text'])+1
        flush()
        # A declaration may occur later or in a different inference window.
        # Scope evidence to this call and never concatenate source locations.
        titles = {name for s in segments for name in _independent_titles(s['text'],result[s['id']])}
        observed = {p['original'] for items in result.values() for p in items
                    if p['kind'] == 'organization' and p['original'].endswith(_FORMAL_TITLE)}
        # Batching supplies NER context, not permission to borrow an account label
        # from another source paragraph/page. Re-evaluate account rules locally.
        for segment in segments:
            if not re.search(r'[\u4e00-\u9fffA-Za-z]',segment['text']):continue
            accounts=[p for p in rule_findings(segment['text'],policy) if p['kind']=='bank_account']
            local=[p for p in result[segment['id']] if p['kind']!='bank_account']+accounts
            result[segment['id']]=non_overlapping(_resolve_names(segment['text'],local,titles,observed))
        return result
