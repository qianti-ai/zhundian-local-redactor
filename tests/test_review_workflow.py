"""Regression tests for review changes without exercising model provisioning."""
import copy
from types import SimpleNamespace
import pytest
from local_redactor.engine import Engine, DETECTION_VERSION
from local_redactor.errors import RedactorError
from local_redactor.mapping import entity_for


def make_engine():
    doc={'id':'d','kind':'text','segments':[{'id':'a','text':'张三在第一页。'},{'id':'b','text':'李四在下一段。'}],
         'findings':[],'issues':[],'regions':[],'confirmed':False,'needs_detection':False,'revision':1,'status':'review'}
    state={'id':'a'*32,'entities':[],'documents':[doc],'revision':1,'policy':{}}
    e=Engine.__new__(Engine);e.vault=SimpleNamespace(data=state,save=lambda:None)
    e.runtime=SimpleNamespace(_verify=lambda _:None)
    e.snapshot=lambda:copy.deepcopy(state)
    e.detector=SimpleNamespace(find_many=lambda segments,policy:{s['id']:[] for s in segments})
    return e,doc,state


def test_whole_text_multi_segment_marking_is_atomic_and_retained():
    e,d,s=make_engine()
    e.update_review('d',{'add_many':[{'segment_id':'a','start':0,'end':2,'kind':'person'},
                                   {'segment_id':'b','start':0,'end':2,'kind':'person'}]})
    assert [f['original'] for f in d['findings']]==['张三','李四']
    assert all(f['manual'] for f in d['findings'])
    before=copy.deepcopy(d['findings']); count=len(s['entities'])
    with pytest.raises(RedactorError):
        e.update_review('d',{'add_many':[{'segment_id':'a','start':2,'end':3},
                                       {'segment_id':'b','start':0,'end':4}]})
    assert d['findings']==before and len(s['entities'])==count
    e.detect('d')
    assert [f['original'] for f in d['findings']]==['张三','李四']


def test_bad_old_organization_dictionary_is_not_relearned_but_can_restore():
    from local_redactor.mapping import restore_text
    e,d,s=make_engine();d['segments']=[{'id':'a','text':'本单位向贵公司提供资料。'}]
    old=entity_for(s,'本单位向贵公司','organization')
    e.detect('d')
    assert not d['findings'] and d['detection_version']==DETECTION_VERSION
    assert restore_text(old['token'],s['entities'])[0]=='本单位向贵公司'


def test_manual_mark_wins_over_new_automatic_partial_mark():
    e,d,s=make_engine()
    e.update_review('d',{'add':{'segment_id':'a','start':0,'end':3,'kind':'custom'}})
    e.detector.find_many=lambda segments,policy:{'a':[{'start':0,'end':2,'original':'张三','kind':'person','confidence':.95}], 'b':[]}
    e.detect('d')
    assert len(d['findings'])==1 and d['findings'][0]['original']=='张三在'


def test_seal_review_controls_exported_pixels(monkeypatch,tmp_path):
    import local_redactor.raster as raster
    e,d,s=make_engine();d['kind']='image'
    d['visual_regions']=[{'id':'s','kind':'seal','page':0,'bbox':[10,10,50,50],'enabled':True,'reviewed':False},
                         {'id':'edge','kind':'edge_seal','page':0,'bbox':[0,5,8,50],'enabled':True,'reviewed':False}]
    with pytest.raises(RedactorError):e._write(d,[],tmp_path/'x.pdf',tmp_path)
    e.update_review('d',{'visual_region':{'id':'edge','enabled':False}})
    with pytest.raises(RedactorError): e.update_review('d',{'confirm':True})
    e.update_review('d',{'visual_region':{'id':'s','enabled':True}})
    e.update_review('d',{'confirm':True})
    captured=[]
    monkeypatch.setattr(raster,'export_raster',lambda doc,edits,regions,*args:captured.extend(regions) or {})
    e._write(d,[],tmp_path/'x.pdf',tmp_path)
    assert len(captured)==1 and captured[0]['id']=='s' and captured[0]['reviewed']
    e.update_review('d',{'visual_region':{'id':'s','enabled':False}})
    assert not d['confirmed']


@pytest.mark.parametrize('raw,marked,expected',[
    ('张三',True,'residual'),('13812345678',False,'new_sensitive')])
def test_final_validation_checks_original_pixels_beside_native_layer(tmp_path,raw,marked,expected):
    e,d,s=make_engine()
    if marked:
        d['findings']=[{'original':raw,'enabled':True,'segment_id':'a'}]
    analysis={'segments':[{'text':'已脱敏正文'}],
              'validation_segments':[{'text':raw}],'issues':[]}
    errors=e._validate(d,tmp_path/'safe.txt',analysis)
    assert any(i['code']==expected for i in errors)


def test_real_seal_review_survives_encrypted_reopen_and_rescan(tmp_path):
    from pathlib import Path
    from PIL import Image, ImageDraw, ImageFont
    resources=Path(__file__).resolve().parents[1]/'resources'
    source=tmp_path/'stamp.png'
    image=Image.new('RGB',(700,450),'white');draw=ImageDraw.Draw(image)
    draw.text((30,35),'测试合同资料',font=ImageFont.truetype(str(resources/'fonts/NotoSansSC-Regular.ttf'),32),fill='black')
    draw.ellipse((220,130,430,340),outline=(210,20,30),width=8)
    draw.ellipse((-75,160,115,350),outline=(210,20,30),width=8)
    image.save(source)
    e=Engine(tmp_path/'app',resources)
    try:
        e.create_project('虚构印章复核','test-password')
        doc=e.import_file(source)['documents'][0];ident=doc['id']
        assert {r['kind'] for r in doc['visual_regions']}=={'seal','edge_seal'}
        e.detect(ident)
        edge=next(r for r in doc['visual_regions'] if r['kind']=='edge_seal')
        e.update_review(ident,{'visual_region':{'id':edge['id'],'enabled':False}})
        with pytest.raises(RedactorError):e.update_review(ident,{'confirm':True})
        needs=[r['id'] for r in e._document(ident)['risks'] if r['decision']=='pending' and r['level']=='high']
        e.update_review(ident,{'risk_decision':{'ids':needs,'decision':'mask'}})
        e.update_review(ident,{'confirm':True})
        result=e.generate(ident)['documents'][0]['candidate']
        assert result['valid'],result['issues']
        # Inspect the actual rebuilt PDF through the normal candidate renderer.
        with Image.open(result['pages'][0]['path']) as page:
            assert all(v<15 for v in page.convert('RGB').getpixel((325,235)))
            red,green,blue=page.convert('RGB').getpixel((110,255))
            assert red>green+80 and red>blue+80
        project=e.snapshot()['project']['path']
        saved=e._document(ident)['visual_regions']
        e._document(ident).pop('detection_version',None)
        e._save()  # Simulate a matter created by the previous source version.
        reopened=e.open_project(project,'test-password')['documents'][0]
        assert reopened['visual_regions']==saved
        assert reopened['needs_detection'] and not reopened['confirmed']
        assert any(i['code']=='recognition_updated' for i in reopened['issues'])
        assert not next(r for r in reopened['visual_regions'] if r['id']==edge['id'])['enabled']
        refreshed=e.detect_visuals(ident)['documents'][0]
        assert refreshed['needs_detection'] and not refreshed['confirmed']
        assert refreshed['candidate'] is None
        assert {r['kind'] for r in refreshed['visual_regions']}=={'seal','edge_seal'}
        with pytest.raises(RedactorError): e.update_review(ident,{'confirm':True})
    finally:
        e.close()
