"""Synthetic P0/P1 behavior through real encrypted project state."""
import pytest
from pathlib import Path
from local_redactor.engine import Engine
from local_redactor.detection import non_overlapping,rule_findings
from local_redactor.errors import RedactorError
from local_redactor.mapping import restore_text
from local_redactor.profiles import apply_profile

@pytest.fixture
def e(tmp_path,monkeypatch):
    engine=Engine(tmp_path/'vault')
    monkeypatch.setattr(engine.runtime,'_verify',lambda *a: [])
    monkeypatch.setattr(engine.runtime,'status',lambda: {'ready':True})
    monkeypatch.setattr(engine.detector,'find',lambda text,p:non_overlapping(rule_findings(text,p)))
    engine.create_project('虚构项目','dummy-pass')
    yield engine
    engine.close()

def analyzed(e,text):
    d=e.import_text(text)['documents'][-1]
    e.detect(d['id'])
    return e._document(d['id'])

def choose(e,d,r,decision='mask'):
    return e.update_review(d['id'],{'risk_decision':{'ids':[r['id']],'decision':decision}})

def generate(e,d):
    e.update_review(d['id'],{'confirm':True})
    return e.generate(d['id'])['documents'][-1]['candidate']

@pytest.mark.parametrize('name,text,expected',[
    ('contract','合同编号：DOC-2025-723，单价 83 元','DOC-2025-723'),
    ('litigation','案号：（2025）浙01民初902号','（2025）浙01民初902号'),
    ('finance','交易流水号：TX20260928123456，利率 6%','TX20260928123456'),
    ('labor','基本工资：28500元，职位主管','28500元'),
    ('diligence','股东：苏明远，股权比例 42%','苏明远')])
def test_profiles_and_stale_preview(e,name,text,expected):
    d=analyzed(e,text)
    e.update_review(d['id'],{'policy':{'profile':name}})
    assert d['needs_detection'] and not d['candidate']
    e.detect(d['id'])
    assert any(f['original']==expected for f in d['findings'])
    c=generate(e,d)
    assert c['valid'] and expected not in c['text']
    assert restore_text(c['text'],e._state()['entities'])[0]==text

def test_profile_salary_cells():
    doc={'segments':[{'id':str(i),'text':v,'location':{'column':1,'sheet_index':0}}
                      for i,v in enumerate(['实发工资','23456','金额','4321'])]}
    predictions={s['id']:[] for s in doc['segments']}
    apply_profile(doc,{'profile':'labor'},predictions)
    assert predictions['1'][0]['kind']=='amount' and not predictions['3']

def test_alias_is_only_suggested_and_each_form_restores(e):
    source='甲方：星屿科技有限公司（以下简称“星屿”），星屿负责验收。'
    d=analyzed(e,source)
    r=next(r for r in d['risks'] if r['source']=='alias')
    assert not any(a.get('group_id') for a in e._state()['entities'])
    choose(e,d,r)
    c=generate(e,d)
    assert c['valid'] and len(c['alias_groups'][0])==2 and '星屿' not in c['text']
    assert restore_text(c['text'].split('\n\n')[0],e._state()['entities'])[0]==source
    choose(e,d,r,'pending')
    assert not d['candidate'] and not any(a.get('group_id') for a in e._state()['entities'])
    other=analyzed(e,'乙方：星屿银行开发区支行（以下简称“星屿银行”）。')
    assert not [r for r in other['risks'] if r['source']=='alias']

def test_split_two_adjacent_organizations(e):
    text='河南理工大学中国知网许可协议'
    d=analyzed(e,text)
    r=next(r for r in d['risks'] if r['source']=='boundary')
    choose(e,d,r)
    assert [f['original'] for f in d['findings'] if f['enabled']]==['河南理工大学','中国知网']
    assert restore_text(generate(e,d)['text'],e._state()['entities'])[0]==text

def test_high_risk_cannot_be_batch_confirmed_even_when_disabled(e):
    from local_redactor.risks import rebuild
    d=analyzed(e,'请核对附件。')
    d['visual_regions']=[dict(id='code',kind='qr',bbox=[5,6,70,71],page=0,enabled=False,reviewed=False)]
    rebuild(d)
    with pytest.raises(RedactorError):generate(e,d)
    r=d['risks'][0]
    choose(e,d,r,'keep')
    assert d['visual_regions'][0]['reviewed'] and not d['visual_regions'][0]['enabled']
    choose(e,d,r,'pending')
    with pytest.raises(RedactorError):generate(e,d)
    choose(e,d,r,'mask')
    assert d['visual_regions'][0]['enabled'] and d['visual_regions'][0]['reviewed']

def test_has_suggestions_not_in_dictionary_until_accepted(e,monkeypatch):
    text='由苏明远支付租金。'
    d=analyzed(e,text)
    def scan(segments,findings,progress):
        progress(1,1)
        return dict(candidates=[dict(id='c1',segment_id='text:0',start=1,end=4,original='苏明远',
                                    kind='person',source='has',conflict=False)],chunks=1,unmatched=0,skipped_numeric=0,complete=True)
    monkeypatch.setattr(e.has,'scan',scan)
    before=len(e._state()['entities'])
    events=[]
    e.enhance(d['id'],progress=lambda a,b:events.append((a,b)))
    assert events==[(1,1)] and len(e._state()['entities'])==before
    r=next(r for r in d['risks'] if r['source']=='has')
    choose(e,d,r)
    c=generate(e,d)
    assert c['valid'] and '苏明远' not in c['text']
    choose(e,d,r,'pending')
    assert '苏明远' in generate(e,d)['text']

def test_interrupted_enhancement_and_unavailable_resource(e,monkeypatch):
    d=analyzed(e,'非敏感说明')
    monkeypatch.setattr(e.has,'scan',lambda *a,**kw: (_ for _ in ()).throw(RedactorError('has_missing','增强组件缺失')))
    with pytest.raises(RedactorError):e.enhance(d['id'])
    assert d['enhancement']['status']=='incomplete'
    with pytest.raises(RedactorError):generate(e,d)
    d['enhancement']['status']='running'
    e._save()
    d=e.open_project(e.snapshot()['project']['path'],'dummy-pass')['documents'][0]
    assert d['enhancement']['status']=='incomplete'
    e.update_review(d['id'],{'discard_enhancement':True})
    assert generate(e,d)['valid']


@pytest.mark.parametrize("separator", ["\r\n", "\n", "\r"])
@pytest.mark.parametrize("paste", [True, False])
def test_text_preserves_paragraphs_through_export_and_restore(e, tmp_path, separator, paste):
    source=separator.join(["借据", "", "联系电话 13812345678", "落款", ""])
    if paste:
        doc=analyzed(e,source)
    else:
        path=tmp_path/"source.txt"
        path.write_bytes(source.encode())
        doc_id=e.import_file(path)["documents"][-1]["id"]
        e.detect(doc_id)
        doc=e._document(doc_id)
    assert doc["segments"][0]["text"]==source
    assert Path(doc["source_path"]).read_bytes()==source.encode()
    assert generate(e,doc)["valid"]
    out=Path(e.export(doc["id"],tmp_path/"exported")["exported_path"])
    raw=out.read_bytes().decode()
    token=next(x["token"] for x in e._state()["entities"] if x["original"]=="13812345678")
    assert raw==source.replace("13812345678",token)
    assert out.with_suffix(".ai.txt").read_bytes()==raw.encode()
    restored=e.restore(out)["restored"]
    assert restored["valid"] and restored["text"]==source
    assert Path(restored["path"]).read_bytes()==source.encode()
