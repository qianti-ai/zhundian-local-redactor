"""Synthetic cross-industry checks for catalogue terms and project recall."""
from types import SimpleNamespace

import pytest

from local_redactor.engine import Engine
from local_redactor.mapping import entity_for, restore_text
from local_redactor.terms import apply_terms, reviewed_terms


def sample(*texts):
    segments = [{'id':str(i), 'text':t, 'location':{}} for i,t in enumerate(texts)]
    doc = dict(id='d', kind='text', segments=segments, findings=[], issues=[], regions=[],
               confirmed=False, revision=1, needs_detection=False, status='review')
    state = dict(id='abcd01234567', entities=[], policy={}, documents=[doc], revision=1)
    engine = Engine.__new__(Engine)
    engine.vault = SimpleNamespace(data=state,save=lambda:None)
    engine.runtime = SimpleNamespace(_verify=lambda _:None)
    engine.snapshot = lambda:state
    engine.detector = SimpleNamespace(find_many=lambda items,policy:{s['id']:[] for s in items})
    return engine,doc,state


def automatic(*texts):
    e,d,_=sample(*texts)
    e.detect(d['id'])
    return [(f['original'], f['kind']) for f in d['findings']]


@pytest.mark.parametrize('label,value,kind',[
    ('产品名称','微光影像数据分析系统（专业版）V3.1','product'),
    ('软件名称','NorthLake Studio 2.5','product'),
    ('药品名称','云杉宁颗粒','drug'),
    ('品牌名称','弦月制衣','product'),
    ('商品名称','光纤调制器 XA-71','product'),
])
def test_label_is_document_local_and_bidirectional(label,value,kind):
    assert automatic('此前已采购'+value+'。','1.'+label+'：'+value+'，本月交付。')==[(value,kind)]*2


def test_lists_version_and_clause_boundary():
    assert automatic('产品名称：星鲤检索系统、 春晖档案库V2.3使用许可及相关服务。')==[
        ('星鲤检索系统','product'), ('春晖档案库V2.3','product')]
    assert automatic('软件名称：MINE','XMINER 已经停售。')==[('MINE','product')]


def test_medicine_context_not_arbitrary_characters():
    assert automatic('药品“云杉宁片”销售协议','云杉宁片的供货账期。')==[('云杉宁片','drug')]*2
    assert not automatic('《海港宣传片全国巡展》','《飞羽芯片市场研究》','关于原始图片的约定。')


@pytest.mark.parametrize('value',['产品名称：见附件一','产品名称：待定','药品名称：无',
    '产品名称：远岸商贸有限公司','软件名称：甲方应及时确认需求','合同产品名称可另行协商。',
    '产品名称：以上海市场价格为准','产品名称：数据库','药品名称：____'])
def test_never_learn_placeholders_or_instructions(value):
    assert not automatic(value)


def test_sheet_local_product_column_and_overlap_protection():
    _,doc,state=sample('药品名称','松风定胶囊','其他商品','商品名称','华岳科技有限公司')
    for i,s in enumerate(doc['segments']):
        s['location'].update(sheet_index=int(i>1), column=1)
    pred={s['id']:[] for s in doc['segments']}
    apply_terms(doc,state,pred)
    assert pred['1'][0]['kind']=='drug'
    assert not pred['2'] and not pred['4']
    _,doc,state=sample('产品名称：星桥 13812345678')
    old={'kind':'phone','start':8,'end':19,'original':'13812345678'}
    pred={'0':[old]}
    apply_terms(doc,state,pred)
    assert pred['0']==[old]


@pytest.mark.parametrize('kind',['product','drug'])
def test_token_restore_and_damaged_token_rejection(kind):
    _,_,s=sample()
    e=entity_for(s,'海陆试验名',kind)
    assert restore_text(e['token'],s['entities'])[0]=='海陆试验名'
    assert restore_text(e['token'][1:-1],s['entities'])[2]
    assert restore_text(e['token'].replace('_','＿'),s['entities'])[2]


def test_only_explicit_decisions_teach_and_cancellation_retires_but_restores():
    e,doc,state=sample('青泉舒胶囊')
    stale=entity_for(state,'青泉舒胶囊','drug')
    doc['findings']=[dict(id='initial',segment_id='0',start=0,end=5,enabled=True,
                          kind='drug',entity_id=stale['id'],original=stale['original'])]
    _,other,_=sample('另行采购青泉舒胶囊。')
    other['id']='following'
    state['documents'].append(other)
    e.detect('following')
    assert not other['findings']
    e.update_review('d',{'finding_id':'initial','enabled':True})
    e.detect('following')
    assert other['findings'][0]['entity_id']==stale['id']
    e.update_review('d',{'finding_id':'initial','enabled':False})
    assert not reviewed_terms(state)
    e.detect('following')
    assert not other['findings']
    assert restore_text(stale['token'],state['entities'])[0]==stale['original']


def test_manual_term_retained_and_cannot_be_propagated_after_split():
    e,doc,state=sample('海风平台')
    e.update_review('d',{'add':dict(segment_id='0',start=0,end=4,kind='product')})
    assert reviewed_terms(state)=={'海风平台':'product'}
    e.update_review('d',{'split':doc['findings'][0]['id']})
    assert not reviewed_terms(state)


def test_adopted_short_term_does_not_erase_longer_company():
    e,doc,state=sample('星羽数据')
    e.update_review('d',{'add':dict(segment_id='0',start=0,end=4,kind='product')})
    _,other,_=sample('星羽数据服务有限公司')
    current=dict(start=0,end=10,kind='organization',original='星羽数据服务有限公司')
    result={'0':[current]}
    apply_terms(other,state,result)
    assert result['0']==[current]


def test_disabled_field_survives_repeat_detection():
    e,d,_=sample('产品名称：嘉蓝合约工具V2.7')
    e.detect('d')
    e.update_review('d',{'finding_id':d['findings'][0]['id'],'enabled':False})
    e.detect('d')
    assert len(d['findings'])==1 and not d['findings'][0]['enabled']


@pytest.mark.parametrize('title',['《关于清杉宁片区域销售的约定》','《关于<清杉宁片合作协议>的补充》',
                                  '“清杉宁片”项目','清杉宁片全国经销协议'])
def test_drug_title_uses_document_context_without_heading(title):
    assert automatic('经营范围含医药批发。',title)==[('清杉宁片','drug')]
    assert not automatic(title)
    assert not automatic('医药行业。','《关于产品宣传片合作协议》','采购芯片。','包含照片。')

def test_drug_name_does_not_include_unquoted_accounting_prose():
    assert automatic('医药销售。','《关于春山宁片全国市场经销的协议》',
                     '某公司将春山宁片药品入库。','2028年度春山宁片') == [('春山宁片','drug')]*3
    assert automatic('《秋霜宁片全国市场经销协议》') == [('秋霜宁片','drug')]
