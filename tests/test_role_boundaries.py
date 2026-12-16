"""Fictional role, sentence and company boundaries. No external model/download."""
from pathlib import Path

import pytest

from local_redactor.detection import Detector, _resolve_names, non_overlapping, rule_findings
from local_redactor.profiles import apply_profile


def entities(items):
    return [(p['kind'], p['original']) for p in items]


def model(text, kind, value):
    start = text.index(value)
    return dict(start=start, end=start+len(value), original=value, kind=kind,
                confidence=.97, source='ner')


def combined(text, *candidates):
    items = rule_findings(text) + [model(text, *candidate) for candidate in candidates]
    kept = non_overlapping(_resolve_names(text, items))
    assert all(text[p['start']:p['end']] == p['original'] for p in kept)
    return entities(kept)


@pytest.mark.parametrize('text', [
    '被申请人主张，原告请求，原告提出。被告答辩，原告代理人，申请人未到庭。',
    '原告已履行。被告应当举证。被上诉人反诉。被告未提交。原告无异议。',
    '原告已付款，原告的权利，原告合同，被告拒不承认，原告未获同意。',
    '原告与被告均未出庭，原告提交，被告要求，原告及被告本人。',
    '被告公司，原告单位，原告授权，被告系代理人。上诉人：已撤诉。',
])
def test_prose_after_role_is_not_a_person(text):
    assert not [p for p in rule_findings(text) if p['kind'] == 'person']


@pytest.mark.parametrize('text, names', [
    ('原告尹苍，申请人林照，被告叶牧远，被申请人秦雨禾。', ['尹苍','林照','叶牧远','秦雨禾']),
    ('原告吕夏主张，被告任雪答辩。原告方晴提交材料。', ['吕夏','任雪','方晴']),
    ('原告令狐若初、被告欧阳北辰，申请人：奚月。', ['令狐若初','欧阳北辰','奚月']),
    ('法定代表人向阳，联系人应明，姓名：阿依古丽。', ['向阳','应明','阿依古丽']),
    ('被上诉人姜楠，申请执行人程朗。', ['姜楠', '程朗']),
    ('公司的法定代表人袁青以及委托诉讼代理人江志良、秦夏。', ['袁青','江志良']),
    ('原告许平与被告郭华出庭。', ['许平','郭华']),
])
def test_names_and_predicates_without_colons(text, names):
    assert [p['original'] for p in rule_findings(text) if p['kind']=='person'] == names


def test_role_never_borrows_a_name_across_source_lines():
    assert not rule_findings('系原告职员。系被告员工。')
    assert not rule_findings('原告：\n被告。\n法定代表人\n同意。')
    assert entities(rule_findings('法定代表人：郭晨\n联系地址：云岚路11号')) == [
        ('person','郭晨'), ('address','云岚路11号')]


def test_litigation_profile_also_respects_role_boundaries():
    doc = {'segments':[{'id':'row', 'text':'上诉人：主张，证人：罗禾出庭。代理律师：阿勒木·宁。'}]}
    predictions = {'row':[]}
    apply_profile(doc, {'profile':'litigation'}, predictions)
    assert entities(predictions['row']) == [('person','罗禾'), ('person','阿勒木·宁')]


@pytest.mark.parametrize('sentence, title, person', [
    ('原告贺秋向星屿仪表有限公司索赔。','星屿仪表有限公司','贺秋'),
    ('罗溪任职于蓝雀时装股份有限公司。','蓝雀时装股份有限公司','罗溪'),
    ('被告温竹与梓木农业有限公司共同出资。','梓木农业有限公司','温竹'),
    ('申请人卢远诉被告和墨陶瓷有限公司。','和墨陶瓷有限公司','卢远'),
])
def test_rule_company_cannot_cover_a_person_or_verb(sentence, title, person):
    assert combined(sentence, ('person', person), ('organization',title)) == [
        ('person',person), ('organization',title)]


def test_ner_cannot_join_company_to_another_company_or_person():
    first, second, name = '虚构原影照明有限公司', '虚构雨乔商贸有限公司', '秦澄'
    assert combined(first+second, ('organization',first+second)) == [
        ('organization',first), ('organization',second)]
    assert combined(first+name, ('organization',first+name), ('person',name)) == [
        ('organization',first), ('person',name)]


def test_prefer_complete_rule_when_model_drops_a_suffix_or_city():
    title = '宁波青灯造船股份有限公司'
    assert combined('企业名称：'+title, ('organization','青灯造船股份有限公司')) == [
        ('organization',title)]
    assert combined(title+'签约。', ('organization','宁波青灯造船')) == [('organization',title)]


@pytest.mark.parametrize('reverse', [True, False])
def test_later_full_name_can_resolve_a_different_batch_without_erasing_brands(tmp_path, reverse):
    # No model in this test. An independent field supplies the second signal.
    detector = Detector(tmp_path)
    detector.find = lambda text, policy: non_overlapping(rule_findings(text, policy))
    title = '微澜光学有限公司'
    segments = [
        {'id':'decl','text':'企业名称：' + title},
        {'id':'spacer','text':'这是一段虚构的产品说明。'*40},
        {'id':'sale','text':'产品交由' + title + '承运。'},
        {'id':'other','text':'甲方：西安' + title},
        {'id':'brand','text':'新' + title + '派员。'},
        {'id':'date','text':'2029年6月15日'},
    ]
    if reverse:
        segments.reverse()
    result = detector.find_many(segments)
    assert entities(result['sale']) == [('organization', title)]
    assert entities(result['other']) == [('organization', '西安'+title)]
    assert entities(result['brand']) == [('organization', '新'+title)]
    assert not result['date']
    # A previous document's independent names must not leak into a new file.
    assert entities(detector.find_many([{'id':'one','text':'产品交由'+title+'承运。'}])['one']) != [
        ('organization',title)]


def test_account_and_address_survive_name_resolution():
    text = '经查该装置由松屿气象仪器有限公司生产。收款账号：0033 0511 8022 1996。地址：测试市溪水路八号。'
    assert combined(text,('organization','松屿气象仪器有限公司')) == [
        ('organization','松屿气象仪器有限公司'), ('bank_account','0033 0511 8022 1996'),
        ('address','测试市溪水路八号')]


def test_held_out_industries_with_pinned_local_model():
    root = Path(__file__).resolve().parents[1] / 'resources'
    if not (root/'ner'/'model.onnx').is_file():
        pytest.skip('requires installed offline NER resources')
    detector = Detector(root)
    for sentence, title, name in [
        ('原告何静诉被告云星烘焙有限公司。','云星烘焙有限公司','何静'),
        ('陈晓光任职于上海青川海洋工程有限公司。','上海青川海洋工程有限公司','陈晓光'),
        ('云竹舞台设计有限公司法定代表人梅春。','云竹舞台设计有限公司','梅春'),
    ]:
        values = entities(detector.find(sentence))
        assert ('organization', title) in values
        assert ('person', name) in values
    assert not [p for p in detector.find('原告请求，申请人提出，被告认为，被告不服。')
                if p['kind'] == 'person']


@pytest.mark.parametrize('prefix', ['本市内的第三方', '另行联系供应商', '转账凭证中的', '协议上所列'])
def test_document_reference_requires_separate_evidence_and_no_field(tmp_path, prefix):
    title = '南京镜川机械有限公司'
    detector = Detector(tmp_path)
    detector.find = lambda text, policy: non_overlapping(rule_findings(text, policy))
    segments = [
        {'id':'ref','text':prefix+title+'已经交货。'},
        {'id':'gap','text':'这是虚构的说明。'*60},
        {'id':'seen','text':title+'负责承运。'},
        {'id':'longer','text':'甲方：第三方'+title},
        {'id':'brand','text':'广州'+title+'已收货。'},
    ]
    result = detector.find_many(segments)
    assert entities(result['ref']) == [('organization', title)]
    assert entities(result['longer']) == [('organization','第三方'+title)]
    assert entities(result['brand']) == [('organization','广州'+title)]
    assert entities(detector.find_many(segments[:1])['ref']) != [('organization', title)]
