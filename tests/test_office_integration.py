"""Opt-in full local resource integration (never connects to remote services).

Set ZD_FULL_OFFLINE_TESTS=1 to run LibreOffice/NER/OCR against the bundled assets.
Small unit regressions remain enabled without the several-hundred-MB resources.
"""
import io
import os
import socket
import zipfile
from pathlib import Path

import pytest
from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from openpyxl import Workbook, load_workbook
from openpyxl.comments import Comment
from PIL import Image, ImageDraw, ImageFont

from local_redactor.engine import Engine
from local_redactor.errors import RedactorError
from local_redactor.office import analyze_office, export_office, office_text
from test_office import Runtime as FakeRuntime, replace_zip


@pytest.fixture
def live_engine(tmp_path,monkeypatch):
    if os.getenv('ZD_FULL_OFFLINE_TESTS') != '1':
        pytest.skip('Set ZD_FULL_OFFLINE_TESTS=1 for bundled resources integration')
    def denied(*args, **kwargs):
        raise AssertionError('Unexpected Python network connection in offline test')
    monkeypatch.setattr(socket.socket,'connect',denied)
    e=Engine(tmp_path/'app')
    assert e.status()['ready'], 'Bundle all local resources before this acceptance test'
    e.create_project('虚构材料离线往返','integration-password')
    try:
        yield e
    finally:
        e.close()


def ensure_exact_marks(engine,document_id,original,kind):
    """Human-review equivalent: isolate exporter correctness from NER quality."""
    doc=engine._document(document_id)
    for segment in doc['segments']:
        if segment['id']=='filename':
            continue
        start=0
        while (pos:=segment['text'].find(original,start))>=0:
            end=pos+len(original)
            current=[f for f in doc['findings'] if f['enabled'] and f['segment_id']==segment['id'] and pos<f['end'] and end>f['start']]
            if len(current)==1 and current[0]['start']==pos and current[0]['end']==end:
                start=end
                continue
            for f in current:
                engine.update_review(document_id,{'finding_id':f['id'],'enabled':False})
            engine.update_review(document_id,{'add':{'segment_id':segment['id'],'start':pos,'end':end,'kind':kind}})
            start=end


def make_candidate(engine,path):
    state=engine.import_file(str(path))
    ident=state['documents'][-1]['id']
    engine.detect(ident)
    ensure_exact_marks(engine,ident,'张三','person')
    ensure_exact_marks(engine,ident,'13812345678','phone')
    engine.update_review(ident,{'confirm':True})
    result=engine.generate(ident)
    candidate=result['documents'][-1]['candidate']
    assert candidate['valid'], candidate['issues']
    return ident,candidate


def test_engine_docx_mask_export_return_cross_run_restore(live_engine,tmp_path):
    source=tmp_path/'合同.docx'
    d=Document()
    p=d.add_paragraph('原告：')
    p.add_run('张').bold=True
    p.add_run('三，联系电话：13812345678。')
    d.sections[0].header.paragraphs[0].text='张三的合同'
    d.core_properties.author='张三'
    d.save(source)
    ident,candidate=make_candidate(live_engine,source)
    assert candidate['pages'] and all(Path(p['path']).is_file() for p in candidate['pages'])
    output=live_engine.export(ident,str(tmp_path/'out'))['exported_path']
    assert '张三' not in '\n'.join(office_text(Path(output)))
    entity=next(e for e in live_engine.snapshot()['entities'] if e['original']=='张三' and e['kind']=='person')
    token=entity['token']
    reply=Document(output)
    p=reply.add_paragraph('建议当事人')
    p.add_run(token[:5]).bold=True
    p.add_run(token[5:])
    change=OxmlElement('w:ins')
    change.set(qn('w:id'),'42')
    change.set(qn('w:author'),'AI')
    run=OxmlElement('w:r'); text=OxmlElement('w:t');text.text=token+'核对付款。'
    run.append(text);change.append(run);p._p.append(change)
    reply.add_comment(p.runs[0],text='请与'+token+'确认',author='AI')
    reply_path=tmp_path/'准典虚构返回.docx';reply.save(reply_path)
    result=live_engine.restore(str(reply_path))['restored']
    assert result['valid'] and result['restored_count']>=4
    restored=Path(live_engine.save_restored(str(tmp_path/'restored'))['restored_path'])
    assert '张三' in '\n'.join(office_text(restored))
    assert token not in '\n'.join(office_text(restored))
    with zipfile.ZipFile(restored) as z:
        assert '<w:ins ' in z.read('word/document.xml').decode()
        assert '请与张三确认' in z.read('word/comments.xml').decode()


def test_engine_xlsx_static_hidden_and_roundtrip(live_engine,tmp_path):
    source=tmp_path/'台账.xlsx'
    wb=Workbook();ws=wb.active
    ws['A1']='姓名';ws['B1']='手机';ws['C1']='合计'
    ws['A2']='张三';ws['B2']=13812345678;ws['C2']='=2+3'
    ws['A2'].comment=Comment('张三批注','张三')
    hidden=wb.create_sheet('内部');hidden.sheet_state='veryHidden';hidden['A1']='张三'
    wb.save(source)
    with zipfile.ZipFile(source) as z:
        xml=z.read('xl/worksheets/sheet1.xml').replace(b'<f>2+3</f><v></v>',b'<f>2+3</f><v>5</v>')
    replace_zip(source,{'xl/worksheets/sheet1.xml':xml})
    ident,candidate=make_candidate(live_engine,source)
    output=Path(live_engine.export(ident,str(tmp_path/'out'))['exported_path'])
    masked=load_workbook(output)
    assert masked.worksheets[0]['C2'].value==5
    assert masked['内部']['A1'].value!='张三'
    assert masked.worksheets[0]['A2'].comment is None
    result=live_engine.restore(str(output))['restored']
    assert result['valid']
    restored=load_workbook(result['path'])
    assert restored.worksheets[0]['A2'].value=='张三'
    assert str(restored.worksheets[0]['B2'].value)=='13812345678'
    assert restored['内部']['A1'].value=='张三'


def test_engine_embedded_image_region_and_reopen(live_engine,tmp_path):
    image=Image.new('RGB',(900,130),'white')
    font=ImageFont.truetype(str(live_engine.runtime.font_path()),42)
    ImageDraw.Draw(image).text((20,30),'联系电话 13812345678',font=font,fill='black')
    image_path=tmp_path/'phone.png';image.save(image_path)
    source=tmp_path/'图片合同.docx'
    d=Document();d.add_paragraph('附件信息');d.add_picture(str(image_path));d.save(source)
    snapshot=live_engine.import_file(str(source));doc=snapshot['documents'][-1];ident=doc['id']
    image_page=next(p for p in doc['pages'] if p.get('media'))
    live_engine.update_review(ident,{'region':{'media':image_page['media'],'bbox':[0,0,900,130]}})
    project=snapshot['project']['path']
    live_engine.open_project(project,'integration-password')
    live_engine.detect(ident);live_engine.update_review(ident,{'confirm':True})
    snapshot=live_engine.generate(ident);candidate=snapshot['documents'][-1]['candidate']
    assert candidate['valid'], candidate['issues']
    with zipfile.ZipFile(candidate['path']) as z:
        page=Image.open(io.BytesIO(z.read(image_page['media'])))
        assert page.getpixel((50,50))==(0,0,0)
    assert '13812345678' not in candidate['text']


def test_office_rejects_unknown_or_outside_media_region(tmp_path):
    image_path=tmp_path/'img.png';Image.new('RGB',(100,60),'red').save(image_path)
    d=Document();d.add_picture(str(image_path));source=tmp_path/'x.docx';d.save(source)
    doc=analyze_office(source,tmp_path/'work',FakeRuntime())
    media=doc['metadata']['media'][0]['media']
    for region in [{'page':0,'bbox':[0,0,50,50]}, {'media':'word/media/missing.png','bbox':[0,0,50,50]},
                   {'media':media,'bbox':[-1,0,50,50]}, {'media':media,'bbox':[0,0,float('nan'),50]}]:
        with pytest.raises(RedactorError):
            export_office(doc,[],[region],tmp_path/'safe.docx',tmp_path,FakeRuntime())


def test_engine_image_labels_keep_exact_ai_text_and_restore(live_engine,tmp_path):
    from openpyxl.drawing.image import Image as XLImage
    image=Image.new('RGB',(180,85),'white')
    font=ImageFont.truetype(str(live_engine.runtime.font_path()),36)
    ImageDraw.Draw(image).text((20,20),'张三',font=font,fill='black')
    picture=tmp_path/'person.png';image.save(picture)
    for kind in ('docx','xlsx'):
        source=tmp_path/('image.'+kind)
        if kind=='docx':
            doc=Document();doc.add_picture(str(picture));doc.save(source)
        else:
            wb=Workbook();wb.active.add_image(XLImage(picture));wb.save(source)
        ident,candidate=make_candidate(live_engine,source)
        entity=next(e for e in live_engine._state()['entities'] if e['original']=='张三' and e['kind']=='person')
        assert candidate['text'].count(entity['token'])==1
        assert '张三' not in candidate['text']
        if kind=='docx': assert candidate['pages']
        else: assert any(s['location'].get('sheet')=='图片替换说明' for s in candidate['segments'])
        output=live_engine.export(ident,tmp_path/('out-'+kind))['exported_path']
        assert entity['token'] in Path(output).with_suffix('.ai.txt').read_text(encoding='utf-8')
        restored=live_engine.restore(output)['restored']
        assert restored['valid'] and '张三' in restored['text']
        assert entity['token'] not in restored['text']
