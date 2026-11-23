import json
from pathlib import Path
import pytest
from local_redactor.engine import Engine
from local_redactor.errors import RedactorError


@pytest.fixture
def engine(tmp_path):
    resources=Path(__file__).resolve().parents[1]/'resources'
    if not (resources/'manifest.json').exists(): pytest.skip('Run asset provisioning for integration tests')
    instance=Engine(tmp_path/'local',resources)
    instance.create_project('虚构案件测试','test-password')
    yield instance
    instance.close()


def test_real_ner_text_roundtrip_export_and_reopen(engine,tmp_path):
    engine.import_text('原告：张三，手机13812345678；被告：李四，手机13899995678。金额1000元，日期2026年11月12日。')
    doc=engine.snapshot()['documents'][0]
    engine.detect(doc['id'])
    doc=engine.snapshot()['documents'][0]
    assert {'13812345678','13899995678'} <= {f['original'] for f in doc['findings']}
    with pytest.raises(RedactorError): engine.generate(doc['id'])
    engine.update_review(doc['id'],{'confirm':True})
    snap=engine.generate(doc['id']); candidate=snap['documents'][0]['candidate']
    assert candidate['valid'],candidate['issues']
    assert '13812345678' not in candidate['text'] and '1000元' in candidate['text']
    result=engine.export(doc['id'],tmp_path/'out')
    result=engine.restore(result['exported_path'])
    assert result['restored']['valid']
    assert '13812345678' in result['restored']['text'] and '13899995678' in result['restored']['text']
    engine.save_restored(tmp_path/'restored')
    project=engine.snapshot()['project']['path']
    engine.open_project(project,'test-password')
    assert len(engine.snapshot()['documents'][0]['findings'])>=4
    assert engine.snapshot()['documents'][0]['candidate'] is None


def test_unknown_tokens_block_and_review_changes_invalidate(engine,tmp_path):
    engine.import_text('联系人：张三，电话13812345678。')
    doc=engine.snapshot()['documents'][0]; ident=doc['id']
    engine.detect(ident); engine.update_review(ident,{'confirm':True}); engine.generate(ident)
    finding=engine.snapshot()['documents'][0]['findings'][0]
    engine.update_review(ident,{'finding_id':finding['id'],'enabled':False})
    with pytest.raises(RedactorError): engine.export(ident,tmp_path/'out')
    reply=tmp_path/'reply.txt'; reply.write_text('〔人物_ffffffffffff_0001〕需要履行义务。',encoding='utf-8')
    assert not engine.restore(reply)['restored']['valid']
    with pytest.raises(RedactorError): engine.save_restored(tmp_path/'restored')


def test_aliases_are_nonsensitive_and_export_version_is_bound(engine,tmp_path):
    from local_redactor.mapping import entity_for
    engine.import_text('甲方：虚构甲公司，简称：甲公司。')
    ident=engine.snapshot()['documents'][0]['id']
    engine.detect(ident)
    a=entity_for(engine._state(),'虚构甲公司','organization')
    b=entity_for(engine._state(),'甲公司','organization')
    engine.update_review(ident,{'link':{'entity_id':a['id'],'target_id':b['id']}})
    engine.update_review(ident,{'confirm':True})
    candidate=engine.generate(ident)['documents'][0]['candidate']
    assert candidate['valid'],candidate['issues']
    assert a['token']+' = '+b['token'] in candidate['text']
    version=candidate['dictionary_version']
    engine.import_text('另一份公开材料。')
    other=engine.snapshot()['documents'][-1]['id'];engine.detect(other)
    directory=tmp_path/'exports';directory.mkdir()
    (directory/'准典使用说明.txt').write_text('用户原有说明',encoding='utf-8')
    result=engine.export(ident,directory)
    manifest=json.loads(Path(result['exported_path']).with_suffix('.manifest.json').read_text())
    assert manifest['dictionary_version']==version
    assert manifest['alias_groups']==[[a['token'],b['token']]]
    assert (directory/'准典使用说明.txt').read_text(encoding='utf-8')=='用户原有说明'
    engine.update_review(other,{'link':{'entity_id':a['id'],'target_id':b['id']}})
    assert engine._document(ident)['candidate'] is None
