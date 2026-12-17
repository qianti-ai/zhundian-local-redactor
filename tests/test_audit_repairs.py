"""Source anchoring, independent checks and safe batch repair with fictional material."""
import pytest

from local_redactor.engine import Engine
from local_redactor.errors import RedactorError
from local_redactor.review_audit import checks


@pytest.fixture()
def engine(tmp_path, monkeypatch):
    e = Engine(tmp_path / 'vault')
    monkeypatch.setattr(e.runtime, '_verify', lambda *_: [])
    monkeypatch.setattr(e.runtime, 'status', lambda: {'ready':True})
    monkeypatch.setattr(e.detector, 'find_many', lambda rows,policy: {s['id']:[] for s in rows})
    e.create_project('虚构合同', 'only-local-123', remember=False)
    yield e
    e.close()


def start(e, text, literal, kind='organization'):
    uid = e.import_text(text)['documents'][-1]['id']
    e.detect(uid)
    pos = text.index(literal)
    return e.update_review(uid, {'add':{'segment_id':'text:0','start':pos,
                          'end':pos+len(literal),'kind':kind}})['documents'][-1]


def apply(e, doc):
    return e.update_review(doc['id'], {'repair':{'ids':[r['id'] for r in doc['review_checks']
        if r.get('action')], 'revision':doc['revision']}})['documents'][-1]


def test_fix_blocked_and_restore_without_stale_permission(engine,tmp_path):
    name = '春汀工程有限公司'
    text = f'甲方 {name}\n合同项下{name}应付款。{name}。'
    d = start(engine, text, name)
    assert len(d['review_checks']) == 2 and all(c['bulk'] for c in d['review_checks'])
    uid = d['id']
    engine.update_review(uid, {'confirm':True})
    failed = engine.generate(uid)['documents'][0]
    assert not failed['candidate']['valid']
    assert failed['candidate']['issues'][0]['code'] == 'residual'
    with pytest.raises(RedactorError):
        engine.export(uid,tmp_path/'failed')
    fixed = apply(engine,failed)
    assert not fixed['review_checks'] and not fixed['candidate'] and not fixed['confirmed']
    assert len({f['entity_id'] for f in fixed['findings']}) == 1
    with pytest.raises(RedactorError):
        apply(engine,failed)
    assert len(engine._document(uid)['findings']) == 3
    engine.update_review(uid,{'confirm':True})
    assert engine.generate(uid)['documents'][0]['candidate']['valid']
    out = engine.export(uid,tmp_path/'out')['exported_path']
    assert engine.restore(out)['restored']['text'] == text


def test_ignore_cancellations_and_no_implicit_short_name_merge(engine):
    d = start(engine,'陆七参加，陆七签字，陆七另案。','陆七','person')
    assert len(d['review_checks']) == 2
    assert not any(v['bulk'] for v in d['review_checks'])
    d = apply(engine,d)
    d = engine.update_review(d['id'],{'finding_id':d['findings'][2]['id'],'enabled':False})['documents'][0]
    assert d['review_checks'] == []
    d = engine.update_review(d['id'],{'split':d['findings'][1]['id']})['documents'][0]
    fresh = start(engine,'陆七合同，陆七签约。','陆七','person')
    assert fresh['review_checks'][0]['action'] is None


def test_edit_scope_cannot_inject_a_stale_mark(engine):
    d = start(engine,'示例技术中心。示例技术中心','示例技术中心')
    d['review_checks'].append(dict(id='not_an_anchor',action='mark'))
    with pytest.raises(RedactorError):
        apply(engine,d)
    assert len(engine._document(d['id'])['findings']) == 1


def test_independent_number_scan_recovers_unmarked_span(engine):
    d = start(engine,'主体示例公司，收款账号：756431298007。','示例公司')
    engine.update_review(d['id'],{'confirm':True})
    blocked = engine.generate(d['id'])['documents'][0]
    assert not blocked['candidate']['valid']
    assert any(h.get('original') == '756431298007' for h in blocked['review_checks'])
    fixed = apply(engine,blocked)
    assert fixed['findings'][-1]['kind'] == 'bank_account'
    engine.update_review(d['id'],{'confirm':True})
    assert engine.generate(d['id'])['documents'][0]['candidate']['valid']


def test_repair_frames_use_source_dimensions_and_media(engine):
    d = start(engine,'示例服务中心','示例服务中心')
    doc = engine._document(d['id'])
    doc.update(kind='docx',pages=[{'width':200,'height':170},
                                 {'width':150,'height':160,'media':'word/media/test.png'}])
    box = [10,15,70,105]
    doc['candidate'] = dict(valid=False,sha256='x',issues=[
        dict(code='seal_residual',message='复查图像',location={'bbox':box,'media':'word/media/test.png'}),
        dict(code='seal_residual',message='不可重排',location={'bbox':box,'page':0}),
        dict(code='seal_residual',message='超出范围',location={'bbox':[0,0,152,170],'media':'word/media/test.png'})])
    rows = engine.snapshot()['documents'][0]
    assert sum(r.get('action')=='frame' for r in rows['review_checks']) == 1
    fixed = apply(engine,rows)
    assert fixed['regions'] == [{'media':'word/media/test.png','bbox':box}]
    assert fixed['candidate'] is None


def test_pdf_boxes_never_map_new_footer_to_original():
    doc = dict(id='d',revision=7,kind='pdf',segments=[],findings=[],pages=[dict(width=200,height=170)],
               candidate={'issues':[dict(code='seal_residual',message='请核对',
                              location=dict(page=0,bbox=[10,145,95,180]))]})
    assert all(not r.get('action') for r in checks(doc,[]))



def test_short_account_below_header_can_be_located_after_export_block():
    from local_redactor.export_checks import verify_cells
    doc=dict(id='sample', kind='xlsx',revision=3,findings=[],segments=[
        dict(id='cell1',text='账号',location=dict(sheet='信息',sheet_index=0,row=1,column=1,cell='A1')),
        dict(id='cell2',text='765421',location=dict(sheet='信息',sheet_index=0,row=2,column=1,cell='A2'))])
    issues=verify_cells(doc,doc,[])
    assert issues[0]['location']=={'sheet':'信息','cell':'A2'}
    doc['candidate']=dict(valid=False,issues=issues)
    row,=checks(doc,[])
    assert (row['cell'],row['segment_id'],row['original'],row['action'])==('A2','cell2','765421','mark')


def test_secondary_ocr_validation_can_anchor_image_only_problem():
    loc=dict(page=0,bbox=[24,20,127,54])
    doc=dict(id='sample',kind='pdf',pages=[dict(width=220,height=300)],revision=2,findings=[],
             segments=[],candidate=dict(valid=False,issues=[dict(code='new_sensitive',message='核对')],
             review_segments=[dict(text='银行账号：2468075312468',location=loc)]))
    row,=checks(doc,[])
    assert row['action']=='frame' and row['bbox']==loc['bbox'] and row['page']==0


@pytest.mark.parametrize('text,value,kind',[
    ('网站 https://billing.fictional-example.com.cn/sign','billing.fictional-example.com.cn','custom'),
    ('收件人 info@fictional-example.org','info@fictional-example.org','email'),
    ('网址 abc.example.net。','abc.example.net','custom')])
def test_domain_suffix_cannot_become_an_independent_organization(text,value,kind):
    from local_redactor.detection import rule_findings,non_overlapping
    end=text.index(value)+len(value)
    predicted=dict(kind='organization',start=end-3,end=end,original=text[end-3:end],confidence=.99)
    result=non_overlapping(rule_findings(text)+[predicted])
    assert [(q['kind'],q['original']) for q in result]==[(kind,value)]
    assert text[result[0]['start']:result[0]['end']]==value
