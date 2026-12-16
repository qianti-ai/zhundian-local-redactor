"""Local legal review profiles and deterministic entity-boundary suggestions."""
import re
from collections import defaultdict
from .errors import RedactorError
from .detection import non_overlapping, is_valid_organization, role_person, _ORG_SUFFIX

PROFILES={'general':'通用脱敏','contract':'合同审查','litigation':'诉讼材料','finance':'金融及银行材料','labor':'劳动人事','diligence':'尽职调查'}
_PERSON=r'[\u4e00-\u9fff·]{2,8}(?=[、。，,；;：（(）)\s]|$)'
_ID=r'[0-9A-Za-z０-９][0-9A-Za-z０-９._/-]{2,59}'
_ORG=r'[\u4e00-\u9fffA-Za-z0-9（）()]{2,45}?(?:有限责任公司|股份有限公司|有限公司|律师事务所|大学|学院|银行|分公司|支行|公司)'
_RULES={
    'contract':[('合同编号|协议编号','custom',_ID),('经办人|收款人|授权代表|签约代表','person',_PERSON),
                ('甲方|乙方|丙方|收款单位|账户名称','organization',_ORG)],
    'litigation':[('案号|执行案号','custom',r'[（(]?\d{4}[）)]?[\u4e00-\u9fffA-Za-z0-9-]{3,32}号'),
                  ('证据编号|卷宗编号','custom',_ID),('诉讼代理人|代理律师|上诉人|被上诉人|证人|申请执行人','person',_PERSON)],
    'finance':[('客户号|客户编号|交易流水号|交易流水|流水号|借据编号|贷款编号|交易编号','custom',_ID),
               ('借款人|担保人|开户人','person',_PERSON),('借款人|担保人|开户单位','organization',_ORG)],
    'labor':[('员工编号|社保编号|社保号|工号|员工号|公积金账号','custom',_ID),('员工姓名|员工|劳动者','person',_PERSON),
             ('月薪|年薪|薪酬|实发工资|基本工资|工资|奖金','amount',r'(?:￥|¥|人民币)?[\d,.]+(?:万元|元)?')],
    'diligence':[('关联企业|股东|实际控制人|母公司|子公司','organization',_ORG),
                 ('高管|董事|监事|股东|实际控制人|法定代表人|总经理','person',_PERSON)],
}
_GENERIC_ALIASES={'甲方','乙方','丙方','丁方','甲','乙','公司','本公司','本单位','该公司','贵公司','合同','双方','本协议','本合同','服务方','客户','买方','卖方','出借人','借款人','原告','被告'}
_ALIASES=re.compile(r'(?P<full>[\u4e00-\u9fffA-Za-z0-9]{2,45}?(?:有限责任公司|股份有限公司|有限公司|律师事务所|大学|银行|支行|分公司|公司))\s*[（(，,]?\s*(?:以下简称|下称|简称)[为作：:\s]*[“"「『‘]?(?P<short>[\u4e00-\u9fffA-Za-z0-9]{2,16})(?=[”"’」』）)、，,。；;\s]|$)')
_BOUNDARY=re.compile(r'(?:^|[：:，、\s。；;“（(])(?P<a>(?!(?:甲方|乙方|我方|本单位|由|向|根据|委托))[\u4e00-\u9fffA-Za-z]{2,26}?(?:大学|学院|有限公司|律师事务所))(?P<b>[\u4e00-\u9fffA-Za-z]{2,22}?(?:知网|大学|学院|数据库|有限公司|律师事务所|知库))')

def profile(value):
    if not isinstance(value,str) or value not in PROFILES:
        raise RedactorError('profile','请选择有效的脱敏模板。')
    return value

def apply_profile(doc,policy,predictions):
    rules=_RULES.get(profile(policy.get('profile','general')),())
    if not rules:return
    columns={}
    for seg in doc['segments']:
        loc=seg.get('location',{})
        text=seg['text']
        dest=predictions[seg['id']]
        col=(loc.get('sheet_index'),loc.get('column'))
        def add(a,b,k):
            original=text[a:b]
            if k=='organization' and not is_valid_organization(original):return
            if k=='person':
                original=role_person(original,explicit=True)
                if not original:return
                b=a+len(original)
            # A template must not glue a person back onto an already resolved
            # organisation, or extend a name into a following predicate.
            if k in {'person','organization'} and any(
                p['kind'] in {'person','organization'} and p['start'] < b and p['end'] > a
                and (p['start'] != a or p['end'] != b)
                and not (k == 'organization' and a == p['start'] and p['end'] < b
                         and not p['original'].endswith(_ORG_SUFFIX)) for p in dest
            ):return
            if any(p['kind'] in {'bank_account','phone','id_card','credit_code'} and p['start']<b and p['end']>a for p in dest):return
            dest.append(dict(kind=k,original=original,start=a,end=b,source='profile',confidence=.98))
        if col[1] is not None:
            label=text.strip(' ：:\t')
            fields=[(kind,pat) for labels,kind,pat in rules if re.fullmatch(labels,label)]
            if fields:columns[col]=fields;continue
            if re.fullmatch('日期|利率|数量|订单号|金额|开户行|合同金额|姓名|名称|序号|备注',label):columns.pop(col,None)
            for kind,pat in columns.get(col,[]):
                if re.fullmatch(pat,text):add(0,len(text),kind)
        for labels,kind,pat in rules:
            for m in re.finditer(r'(?:'+labels+r')[ \t]*[：:=＝][ \t]*('+pat+r')',text):
                add(*m.span(1),kind)
        predictions[seg['id']]=non_overlapping(dest)

def suggestions(doc):
    """Propose explicit declarations and plausible neighboring names, never infer a group."""
    active=defaultdict(list)
    for f in doc['findings']:
        if f['enabled']:active[f['segment_id']].append(f)
    for seg in doc['segments']:
        text=seg['text']
        sid=seg['id']
        for m in _ALIASES.finditer(text):
            short=m['short']
            full=m['full']
            if short in _GENERIC_ALIASES or short==full or not is_valid_organization(short) or not is_valid_organization(full):continue
            if any(word in full+short for word in ('支行','分公司','分行','总公司','子公司','分所')):continue
            yield dict(source='alias',segment_id=sid,start=m.start('short'),end=m.end('short'),original=short,
                       full=full,full_start=m.start('full'),reason=f'原文将“{full}”简称为“{short}”，请核对后关联本文件中的同名写法。',action_label='关联并脱敏')
        for m in _BOUNDARY.finditer(text):
            if m['b'].startswith(('与','由','的','和','对','就','及','将','向','在','应','为','或','委托')):continue
            if not all(is_valid_organization(m[k]) for k in ('a','b')):continue
            if all(any(f['start']==m.start(k) and f['end']==m.end(k) for f in active[sid]) for k in ('a','b')):continue
            yield dict(source='boundary',segment_id=sid,start=m.start('a'),end=m.end('b'),original=m['a']+m['b'],
                       cut=m.start('b'),reason=f'可能是两个机构，建议拆为“{m["a"]}”和“{m["b"]}”。',action_label='拆分并脱敏')
