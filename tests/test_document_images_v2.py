"""Fictional geometry, red-ink and barcode tests for raster and Office paths."""
import copy
import io
import zipfile
from pathlib import Path

import cv2
import pytest
from PIL import Image, ImageDraw
from docx import Document
from openpyxl import Workbook
from openpyxl.drawing.image import Image as XLImage
from pypdf import PdfReader

from local_redactor.errors import RedactorError
from local_redactor.code_regions import detect_codes, visual_issues
from local_redactor.ocr_geometry import character_box, requires_line_mask
from local_redactor.office import analyze_office, export_office, office_text
from local_redactor.raster import analyze_raster, export_raster
from local_redactor.review_locations import page_selections, finding_rects
from local_redactor.runtime import Runtime
from local_redactor.visual_redaction import detect_stamps, read_image

ROOT = Path(__file__).resolve().parents[1]
TOKEN = '〔人物_abcdef123456_0001〕'


class ImagesOnly:
    def ocr(self,image):
        return []

    def font_path(self):
        return ROOT / 'resources/fonts/NotoSansSC-Regular.ttf'

    def render_pdf(self,*args,**kwargs):
        return Runtime(ROOT / 'resources').render_pdf(*args, **kwargs)


def qr():
    return Image.fromarray(cv2.QRCodeEncoder_create().encode('https://example.invalid/test')).resize(
        (174,174), Image.Resampling.NEAREST)


def bars():
    # Test position only. A readable payload is intentionally unnecessary.
    code = Image.new('L',(380,105),255)
    draw = ImageDraw.Draw(code)
    x=8
    for width in [3,6,3,1,2,4,4,1,2,5]*6:
        draw.rectangle((x,12,x+width-1,85),fill=0)
        x+=width+3
    return code


@pytest.mark.parametrize('angle',[0,90,180,270])
def test_codes_rotate_no_decode(angle):
    for picture, kind in [(qr(),'qr'),(bars(),'barcode')]:
        candidates=detect_codes(picture.rotate(angle,expand=True,fillcolor=255))
        assert len(candidates)==1 and candidates[0]['kind']==kind
        assert 'example.invalid' not in repr(candidates)


def test_several_codes_and_detector_failure(monkeypatch):
    page=Image.new('L',(980,700),255)
    page.paste(qr(),(90,130))
    page.paste(qr().rotate(90),(590,24))
    page.paste(bars(),(240,422))
    assert sorted(c['kind'] for c in detect_codes(page))==['barcode','qr','qr']
    monkeypatch.setattr(cv2,'QRCodeDetector',lambda:None)
    with pytest.raises(RedactorError) as raised:
        detect_codes(page)
    assert raised.value.code=='code_detector'


@pytest.mark.parametrize('kind',['png','docx','xlsx'])
def test_actual_candidate_rechecked_and_explicit_retention_is_local(tmp_path,kind):
    source=tmp_path / ('source.'+kind)
    photo=tmp_path/'qr.png'
    image=Image.new('RGB',(500,300),'white')
    image.paste(qr(), (160,78))
    image.save(photo)
    if kind=='docx':
        word=Document()
        word.add_picture(str(photo))
        word.save(source)
    elif kind=='xlsx':
        wb=Workbook()
        wb.active.add_image(XLImage(photo),'A1')
        wb.save(source)
    else:
        source=photo
    analyze, export=(analyze_raster,export_raster) if kind=='png' else (analyze_office,export_office)
    runtime=ImagesOnly()
    original=analyze(source,tmp_path/'source',runtime)
    region=original['visual_regions'][0]
    assert region['kind']=='qr' and region['enabled'] and not region['reviewed']
    region['reviewed']=True
    for mask in [True,False]:
        target=tmp_path/('out-'+str(mask)+('.pdf' if kind=='png' else '.'+kind))
        export(original,[],[region] if mask else [],target,tmp_path/str(mask),runtime)
        checked=analyze(target,tmp_path/('check-'+str(mask)),runtime,validation=True)
        assert bool(checked['validation_regions']) == (not mask)
        if mask:
            assert not visual_issues(original,checked)
        else:
            assert visual_issues(original,checked)[0]['code']=='code_residual'
            region['enabled']=False
            assert not visual_issues(original,checked)
            region['reviewed']=False
            assert visual_issues(original,checked)
            region['reviewed']=True
            checked['validation_regions'][0]['bbox']=[0,0,30,30]
            assert visual_issues(original,checked)


@pytest.mark.parametrize('edge',[False,True])
def test_faded_seal_dual_reading_and_disagreement(edge):
    image=Image.new('RGB',(600,500),'white')
    ImageDraw.Draw(image).ellipse((-64,80,180,324) if edge else (80,80,324,324),
                                  outline=(245,195,200),width=7)
    found=detect_stamps(image)
    assert found[0]['kind']==('edge_seal' if edge else 'seal')
    calls=[]
    class Dual:
        def ocr(self,im):
            calls.append(im.getpixel((176,202)) if edge else im.getpixel((320,202)))
            return [{'text':'张三' if len(calls)==2 else '张二', 'bbox':[120,180,322,222],
                     'confidence':.98 if len(calls)==2 else .61}]
    records,regions=read_image(image,Dual())
    assert regions and calls==[(245,195,200),(255,255,255)]
    assert records[0]['ocr_conflict'] and records[0]['text']=='张三'
    assert records[0]['ocr_alternative']=='张二'


def test_crossing_text_does_not_crop_the_top_of_a_seam_seal():
    page=Image.new('RGB',(700,450),'white')
    draw=ImageDraw.Draw(page)
    draw.ellipse((-55,90,159,304),outline=(245,195,200),width=8)
    draw.rectangle((0,190,700,207),fill='black')
    seal=detect_stamps(page)[0]
    x,y,a,b=seal['bbox']
    assert seal['kind']=='edge_seal' and x==0 and y<=90 and a>=159 and b>=304


def test_overlapping_red_rings_are_separate_candidates():
    page=Image.new('RGB',(700,450),'white')
    for left in (120,293):
        ImageDraw.Draw(page).ellipse((left,96,left+212,308),outline='red',width=6)
    seals=detect_stamps(page)
    assert len(seals)==2
    assert all(seal['kind']=='seal' for seal in seals)


def test_drag_selection_spans_lines_and_never_interpolates_missing_letters():
    doc={'pages':[{}],'segments':[
        {'id':'a','text':'甲方张','location':{'page':0,'ocr':True,
          'char_boxes':[[0,0,10,10],[10,0,20,10],[20,0,30,10]]}},
        {'id':'b','text':'三','location':{'page':0,'ocr':True,'char_boxes':[[19,12,29,22]]}},
        {'id':'unmapped','text':'四','location':{'page':0,'ocr':True,'bbox':[20,23,30,33]}}]}
    assert page_selections(doc,0,[18,3,29,30])==[
        {'segment_id':'a','start':2,'end':3},
        {'segment_id':'b','start':0,'end':1}]


def _sample(tmp_path):
    image=Image.new('RGB',(450,90),'white')
    draw=ImageDraw.Draw(image)
    for i in range(7):
        draw.rectangle((22+i*50,21,60+i*50,64),fill='black')
    source=tmp_path/'sample.png'
    image.save(source)
    class Positioned(ImagesOnly):
        def ocr(self,image):
            return [{'text':'姓名张三已签字','bbox':[20,20,370,65],'confidence':1.,
                     'char_boxes':[[20+i*50,20,70+i*50,65] for i in range(7)]}]
    return image,source,Positioned()


def test_drag_and_mask_share_original_character_geometry(tmp_path):
    image, source, runtime=_sample(tmp_path)
    doc=analyze_raster(source,tmp_path/'in',runtime)
    seg=doc['segments'][0]
    edit={'segment_id':seg['id'],'start':2,'end':4}
    assert page_selections(doc,0,[128,34,202,49])==[edit]
    assert finding_rects(doc,edit)==[{'page':0,'bbox':[120,20,220,65],'precision':'exact'}]
    out=tmp_path/'out.pdf'
    result=export_raster(doc,[dict(edit,replacement=TOKEN)],[],out,tmp_path/'masked',runtime)
    with Image.open(result['pages'][0]['path']) as rendered:
        assert rendered.crop((0,0,120,90)).tobytes()==image.crop((0,0,120,90)).tobytes()
        assert rendered.crop((226,0,450,90)).tobytes()==image.crop((226,0,450,90)).tobytes()
        assert rendered.getpixel((210,64))==(255,255,255)
    extracted=PdfReader(out).pages[0].extract_text()
    assert '张三' not in extracted and '姓名' in extracted and TOKEN in extracted
    seg['raw_text']=seg['text']
    seg['text']='姓名李四已签字'
    assert page_selections(doc,0,[128,34,202,49])==[]
    assert requires_line_mask(seg,2,4)


def test_office_partial_mask_keeps_label_but_no_original_in_note(tmp_path):
    image, source, runtime=_sample(tmp_path)
    path=tmp_path/'source.docx'
    d=Document()
    d.add_picture(str(source))
    d.save(path)
    doc=analyze_office(path,tmp_path/'in',runtime)
    segment=next(s for s in doc['segments'] if s['location'].get('media'))
    edit={'segment_id':segment['id'],'start':2,'end':4,'replacement':TOKEN}
    out=tmp_path/'candidate.docx'
    export_office(doc,[edit],[],out,tmp_path/'out',runtime)
    with zipfile.ZipFile(out) as zipped:
        with Image.open(io.BytesIO(zipped.read(segment['location']['media']))) as masked:
            assert masked.crop((0,0,120,90)).tobytes()==image.crop((0,0,120,90)).tobytes()
    text=''.join(office_text(out,include_metadata=False))
    assert TOKEN in text and '张三' not in text and '姓名' not in text


def test_unsafe_boundaries_conservatively_rewrite_full_line(tmp_path):
    _, source, runtime=_sample(tmp_path)
    doc=analyze_raster(source,tmp_path/'in',runtime)
    for fault in ({'ocr_conflict':True},{'confidence':.4},{'unsafe_cuts':[2]},{'char_boxes':[]}):
        seg=copy.deepcopy(doc['segments'][0])
        seg['location'].update(fault)
        assert character_box(seg,2,4) is None and requires_line_mask(seg,2,4)
        assert not requires_line_mask(seg,0,len(seg['text']))


@pytest.mark.parametrize('kind',['png','docx','xlsx'])
def test_seal_residual_blocks_export_unless_retained(tmp_path,kind):
    runtime=ImagesOnly()
    image=Image.new('RGB',(650,460),'white')
    ImageDraw.Draw(image).ellipse((180,90,400,310),outline=(240,180,180),width=10)
    photo=tmp_path/'stamp.png'
    image.save(photo)
    source=tmp_path/('document.'+kind)
    if kind=='docx':
        word=Document()
        word.add_picture(str(photo))
        word.save(source)
    elif kind=='xlsx':
        wb=Workbook()
        wb.active.add_image(XLImage(photo),'A1')
        wb.save(source)
    else:
        source=photo
    analyze, export=(analyze_raster,export_raster) if kind=='png' else (analyze_office,export_office)
    original=analyze(source,tmp_path/'source',runtime)
    region=original['visual_regions'][0]
    assert region['kind']=='seal'
    region['reviewed']=True
    for mask in (True, False):
        target=tmp_path/('out-'+str(mask)+('.pdf' if kind=='png' else '.'+kind))
        export(original,[],[region] if mask else [],target,tmp_path/str(mask),runtime)
        checked=analyze(target,tmp_path/('check-'+str(mask)),runtime,validation=True)
        assert bool(checked['validation_regions']) == (not mask)
        if mask:
            assert not visual_issues(original,checked)
        else:
            assert visual_issues(original,checked)[0]['code']=='seal_residual'
            region['enabled']=False
            assert not visual_issues(original,checked)


@pytest.mark.parametrize('kind',['png','docx','xlsx'])
def test_cross_line_account_yields_two_masks_and_one_exact_token(tmp_path,kind):
    from local_redactor.detection import rule_findings
    image=Image.new('RGB',(900,360),'white')
    rows=[('银行账号：',[20,40,200,81]),('73146208',[225,40,423,81]),('9512345678',[225,108,490,149])]
    for _,b in rows:
        ImageDraw.Draw(image).rectangle(b,fill='black')
    class Split(ImagesOnly):
        def ocr(self,image):
            return [{'text':value,'bbox':box,'confidence':.98} for value,box in rows]
    runtime=Split()
    photo=tmp_path/'account.png'
    image.save(photo)
    source=tmp_path/('document.'+kind)
    if kind=='docx':
        word=Document()
        word.add_picture(str(photo))
        word.save(source)
    elif kind=='xlsx':
        wb=Workbook()
        wb.active.add_image(XLImage(photo),'A1')
        wb.save(source)
    else:
        source=photo
    analyze, export=(analyze_raster,export_raster) if kind=='png' else (analyze_office,export_office)
    doc=analyze(source,tmp_path/'in',runtime)
    seg=next(s for s in doc['segments'] if s['location'].get('ocr'))
    assert seg['text']=='银行账号：731462089512345678'
    hit=next(h for h in rule_findings(seg['text']) if h['kind']=='bank_account')
    edit=dict(hit,segment_id=seg['id'],replacement=TOKEN)
    assert [r['bbox'] for r in finding_rects(doc,edit)]==[b for _,b in rows[1:]]
    target=tmp_path/('out.'+('pdf' if kind=='png' else kind))
    result=export(doc,[edit],[],target,tmp_path/'out',runtime)
    if kind=='png':
        masked=Image.open(result['pages'][0]['path'])
        text=PdfReader(target).pages[0].extract_text()
    else:
        with zipfile.ZipFile(target) as package:
            masked=Image.open(io.BytesIO(package.read(seg['location']['media'])))
        text=''.join(office_text(target,include_metadata=False))
    with masked:
        assert masked.getpixel((50,60))==(0,0,0)
        assert masked.getpixel((410,70))==(255,255,255)
        assert masked.getpixel((260,127))==(255,255,255)
    assert text.count(TOKEN)==1 and '73146208' not in text and '9512345678' not in text


def test_adjacent_amount_in_other_column_is_not_an_account_fragment():
    from local_redactor.ocr_geometry import join_identifiers
    rows=[{'text':v,'bbox':box,'confidence':.99} for v,box in [
        ('银行账号',[20,40,200,81]),('金额',[250,40,380,81]),('320000',[20,100,140,142])]]
    assert join_identifiers(rows)==rows


def test_manual_region_never_reappears_in_footer_or_hidden_layer(tmp_path):
    _,source,runtime=_sample(tmp_path)
    doc=analyze_raster(source,tmp_path/'in',runtime)
    edit={'segment_id':doc['segments'][0]['id'],'start':2,'end':4,'replacement':TOKEN}
    region={'page':0,'bbox':[10,15,110,74]}
    out=tmp_path/'out.pdf'
    export_raster(doc,[edit],[region],out,tmp_path/'masked',runtime)
    text=PdfReader(out).pages[0].extract_text()
    assert '姓名' not in text and '张三' not in text and text.count(TOKEN)==1
