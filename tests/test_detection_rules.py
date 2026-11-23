from pathlib import Path
import pytest
from local_redactor.detection import Detector, non_overlapping, rule_findings, valid_identity_number, is_valid_organization


GENERIC_COMPANY_CLAUSES = [
    '提供个人信息或委托贵公司','本单位向贵公司','本单位受贵公司','或本单位与贵公司',
    '本单位按照与贵公司','进行外呼业务的号码为贵公司','并接受政府主管部门及贵公司',
    '合贵公司','明以及贵公司','本单位委托贵公司','应当向贵公司','定期向贵公司','给贵公司',
    '向本公司','该公司','我司','你司','贵司','上述公司','其他企业','相关机构','本单位',
]


@pytest.mark.parametrize('text',GENERIC_COMPANY_CLAUSES)
def test_generic_references_are_not_named_organizations(text):
    assert not is_valid_organization(text)
    assert not [x for x in rule_findings(text) if x['kind']=='organization']


def test_company_rules_need_name_evidence_for_short_forms():
    assert not [x for x in rule_findings('负责办理的公司应当依法提供相关服务。') if x['kind']=='organization']
    text='海川设备有限公司（以下简称海川公司）。海川公司负责交货。'
    companies=[x['original'] for x in rule_findings(text) if x['kind']=='organization']
    assert '海川设备有限公司' in companies
    assert companies.count('海川公司')>=2
    assert ('organization','星野公司') in values('乙方：星野公司。')
    assert is_valid_organization('杭州给力科技有限公司')
    assert is_valid_organization('上海委托投资有限公司')
    assert is_valid_organization('上海富贵有限公司')
    assert is_valid_organization('北京善本有限公司')
    assert not is_valid_organization('某有限责任公司')


def test_contract_actions_are_not_part_of_company_name():
    found=values('本单位委托上海星野科技有限公司办理事务；我方应当向青柏材料有限公司付款。提供个人信息或委托海川设备有限公司。')
    assert found=={('organization','上海星野科技有限公司'),('organization','青柏材料有限公司'),('organization','海川设备有限公司')}
    assert not is_valid_organization('本单位委托上海星野科技有限公司')


def test_real_ner_does_not_restore_generic_company_false_positives():
    resources=Path(__file__).resolve().parents[1]/'resources'
    if not (resources/'ner'/'model.onnx').exists(): pytest.skip('Bundled NER resources required')
    detector=Detector(resources)
    for text in GENERIC_COMPANY_CLAUSES:
        assert not [x for x in detector.find(text) if x['kind']=='organization'],text
    batched=detector.find_many([{'id':str(i),'text':text} for i,text in enumerate(GENERIC_COMPANY_CLAUSES)])
    assert not [x for predictions in batched.values() for x in predictions if x['kind']=='organization']
    text='本单位委托上海星野科技有限公司处理资料。甲方：海川设备有限公司（以下简称海川公司）。海川公司负责交货。'
    names={x['original'] for x in detector.find(text) if x['kind']=='organization'}
    assert {'上海星野科技有限公司','海川设备有限公司','海川公司'} <= names


def values(text):
    return {(p['kind'], p['original']) for p in non_overlapping(rule_findings(text))}


def test_phone_separators_and_address_contexts():
    found = values('手机：135-2468-1357，备用：+86 137 2468 1357。邮寄至广东省深圳市测试路9号2室。')
    assert ('phone', '135-2468-1357') in found
    assert ('phone', '+86 137 2468 1357') in found
    assert ('address', '广东省深圳市测试路9号2室') in found


def test_organization_boundaries_preserve_location_parentheses():
    found = values('甲方星野（中国）公司（以下简称星野公司）与乙方青柏设备有限公司订立合同。任职于天河律师事务所。')
    assert found == {('organization', '星野（中国）公司'), ('organization', '星野公司'),
                     ('organization', '青柏设备有限公司'), ('organization', '天河律师事务所')}


def test_identity_account_context_and_non_sensitive_number_context():
    good = '110101199001012352'
    assert valid_identity_number(good)
    assert not valid_identity_number('110101199002302352')
    assert not valid_identity_number('11010119900101235X')
    assert ('bank_account', '621700123456789012') in values('收款账号：621700123456789012。')
    assert ('id_card', '11010119900101235X') in values('身份证号：11010119900101235X。')
    assert ('id_card', good) in values('证据编号：' + good)  # Do not hide a structurally valid ID.
    assert not values('证据编号202611120001234567，系统流水202611120001234568。')
    assert ('bank_account', '621700123456789012') in values('621700123456789012')


def test_numeric_cell_optional_amount_hint_remains_supported(tmp_path):
    detector = Detector(tmp_path)  # Pure numeric cells do not require NER loading.
    cells = [{'id':'a', 'text':'12000', 'location':{'amount_hint':True, 'scalar_type':'int'}}]
    assert detector.find_many(cells)['a'] == []
    assert detector.find_many(cells, {'amounts':True})['a'][0]['kind'] == 'amount'
