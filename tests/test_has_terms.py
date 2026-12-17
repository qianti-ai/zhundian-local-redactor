"""Offline enhancement candidates for product, medicine and location mentions."""
from copy import deepcopy
import json
import os
from pathlib import Path

import pytest

from local_redactor.engine import Engine
from local_redactor.errors import RedactorError
from local_redactor.has import HasScanner, PREFIX, _decode, self_test, standalone_region
from local_redactor.has_boundaries import checked_spans, review_suggestions
from local_redactor.mapping import restore_text


def simulated(tmp_path, monkeypatch, result):
    scanner = HasScanner(tmp_path)
    monkeypatch.setattr(scanner, '_load', lambda: None)
    monkeypatch.setattr(scanner, '_infer', lambda text: _decode(json.dumps(result)))
    return scanner


def test_prompt_and_exact_product_anchor(tmp_path, monkeypatch):
    assert 'Specified types:["组织","地址","人名","产品名称","药品名称"]' in PREFIX
    name = '云霁检索平台（标准版）V4.0'
    text = '📝' + name + '与' + name + '，云霁胶囊'
    scanner = simulated(tmp_path, monkeypatch, {
        '产品名称': [name, name, '云霁检索平台（标准版）V4.9'],
        '药品名称': ['云霁胶囊'],
    })
    result = scanner.scan([dict(id='x', text=text)], [])
    assert result['unmatched'] == 1
    assert [(x['kind'], x['start']) for x in result['candidates']] == [
        ('product', 1), ('product', text.rindex(name)), ('drug', text.index('云霁胶囊'))]
    for x in result['candidates']:
        assert x['original'] == text[x['start']:x['end']]
        assert not x['conflict'] and 'entity_id' not in x


def test_latin_names_do_not_expand_into_another_model_number(tmp_path, monkeypatch):
    scanner = simulated(tmp_path, monkeypatch, {'产品名称': ['NovaX'], '药品名称': ['M-12']})
    text = '型号NovaX，另有NovaXPlus、V_NovaX。样品M-12，另有M-123。'
    result = scanner.scan([dict(id='x', text=text)], [])
    assert [(c['original'], c['start']) for c in result['candidates']] == [
        ('NovaX', text.index('NovaX')), ('M-12', text.index('M-12'))]


@pytest.mark.parametrize('value', [
    '福建', '西藏自治区', '香港特别行政区', '西安', '北京市', '广州市白云区', '江苏省南京市鼓楼区',
    '广东省 深圳市 南山区', '浙江地区', '上海市场', '贵州区域', '昆山市', '嘉善县', '内蒙古自治区',
    '广西、湖北、浙江省', '海南省，重庆市/安徽',
])
def test_whole_region(value):
    assert standalone_region(value)


@pytest.mark.parametrize('value', [
    '', '上海星谣科技有限公司', '云谷学院东校区', '宁波云帆超市', '北京市海淀区海棠路13号',
    '山东省青岛市兰月小区', '苏州市云山工业园区', '成都市流云街道', '福州星光购物中心',
    '上海市红杉社区', '浙江省嘉兴市南湖区枫溪村', '上海晴湖药业', '杭州市江畔医院西区',
    '湖南、湖北、广州晨澜商贸有限公司', '四川省,成都市新云路18号',
])
def test_detailed_addresses_and_organizations_survive(value):
    assert not standalone_region(value)


def test_region_occurrences_inside_larger_names_are_never_split(tmp_path, monkeypatch):
    company = '上海雨林数据有限公司'
    address = '上海市嘉定区碧云路9号'
    text = f'销售地上海，{company}，地址{address}。'
    # Region was returned first, before the longer address and company.
    scanner = simulated(tmp_path, monkeypatch, {
        '地址': ['上海', '上海市', '嘉定区', address], '组织': [company, '上海'],
    })
    segments = [dict(id='x', text=text)]
    default = scanner.scan(segments, [])
    assert default['unmatched'] == 0
    assert {c['original'] for c in default['candidates']} == {company, address}
    enabled = scanner.scan(segments, [], policy={'regions': True})
    assert all(not c['conflict'] for c in enabled['candidates'])
    assert [(c['original'], c['kind'], c['start']) for c in enabled['candidates']] == [
        (address, 'address', text.index(address)), (company, 'organization', text.index(company)),
        ('上海', 'region', text.index('上海'))]


@pytest.mark.parametrize('kind', ['product', 'drug', 'region'])
def test_new_types_cannot_absorb_other_entities_or_apply_after_edits(kind):
    name = '清澜科技'
    text = name + '检索系统'
    proposal = dict(id='p', segment_id='s', kind=kind, start=0, end=len(text), original=text)
    doc = dict(segments=[dict(id='s', text=text)], findings=[])
    item, = review_suggestions(doc, [], [proposal])
    assert item['decision'] == 'pending'
    doc['findings'].append(dict(id='f', entity_id='a', segment_id='s', kind='organization',
                                start=0, end=len(name), original=name, enabled=True))
    blocked, = review_suggestions(doc, [], [proposal])
    assert blocked['manual_only']
    with pytest.raises(RedactorError) as conflict:
        checked_spans(doc, [], item, None)
    assert conflict.value.code == 'conflict'
    doc['findings'].clear()
    doc['segments'][0]['text'] = '已改'
    with pytest.raises(RedactorError) as stale:
        checked_spans(doc, [], item, None)
    assert stale.value.code == 'has_anchor'


def test_explicit_adoption_roundtrip_and_undo(tmp_path, monkeypatch):
    e = Engine(tmp_path / 'vault')
    monkeypatch.setattr(e.runtime, '_verify', lambda *a: [])
    monkeypatch.setattr(e.runtime, 'status', lambda: {'ready': True})
    monkeypatch.setattr(e.detector, 'find_many', lambda segs, p: {s['id']: [] for s in segs})
    e.has = simulated(tmp_path, monkeypatch, {
        '产品名称': ['沐霁检索库'], '药品名称': ['晨露胶囊'], '地址': ['福建']})
    try:
        e.create_project('虚构产品核对', 'synthetic_password', remember=False)
        text = '请核对沐霁检索库、晨露胶囊，销售范围包括福建。'
        ident = e.import_text(text)['documents'][0]['id']
        e.detect(ident)
        doc = e._document(ident)
        before = deepcopy(e._state()['entities'])
        e.enhance(ident)
        assert not doc['findings'] and before == e._state()['entities']
        risks = [r for r in doc['risks'] if r['source'] == 'has']
        assert {r['kind'] for r in risks} == {'drug', 'product'}
        assert all(r['decision'] == 'pending' for r in risks)
        ids = [r['id'] for r in risks]
        e.update_review(ident, {'risk_decision': dict(ids=ids, decision='mask')})
        e.update_review(ident, {'confirm': True})
        result = e.generate(ident)['documents'][0]['candidate']
        assert result['valid'] and '福建' in result['text']
        assert '〔药品_' in result['text'] and '〔产品_' in result['text']
        assert restore_text(result['text'], e._state()['entities'])[0] == text
        e.update_review(ident, {'risk_decision': dict(ids=ids, decision='pending')})
        assert not doc['findings'] and not doc['candidate']
        e.update_review(ident, {'policy': {'regions': True}})
        e.detect(ident)
        e.enhance(ident)
        assert any(r.get('kind') == 'region' and r['original'] == '福建' for r in doc['risks'])
    finally:
        e.close()


@pytest.mark.skipif(not os.getenv('ZD_HAS_TEST_RESOURCES'), reason='Requires local Q4 bundle')
def test_optional_real_q4_legacy_smoke_and_two_new_types(tmp_path, monkeypatch):
    root = Path(os.environ['ZD_HAS_TEST_RESOURCES']).resolve()
    monkeypatch.setattr('local_redactor.platform_paths.bundled_resources', lambda: root)
    assert self_test(tmp_path) == 0
    report = json.loads((tmp_path / 'has-self-test.json').read_text(encoding='utf-8'))
    assert report['matched'] == report['expected'] == 5
    samples = [
        ('甲方：云澜数据有限公司。乙方：远星信息技术有限公司。产品名称：星穹合同分析系统V2.0。'
         '联系人：陈静。联系地址：成都市武侯区锦绣路20号。', 'product', '星穹合同分析系统V2.0'),
        ('采购方：青湖医药有限公司。药品名称：复方苁蓉胶囊。经办人：贺青山。'
         '收货地址：南京市玄武区风华路18号。代理省份：江苏、浙江、上海。', 'drug', '复方苁蓉胶囊'),
    ]
    scanner = HasScanner(root)
    try:
        for text, kind, name in samples:
            report = scanner.scan([dict(id='x', text=text)], [])
            hits = {(c['kind'], c['original']) for c in report['candidates']}
            assert (kind, name) in hits
            assert {'person', 'address', 'organization'} <= {k for k, _ in hits}
            assert not any(v in {'江苏', '浙江', '上海'} for _, v in hits)
    finally:
        scanner.close()
