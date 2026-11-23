import io
import zipfile
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFont
from docx import Document
from openpyxl import Workbook, load_workbook
from openpyxl.drawing.image import Image as XLImage
from pypdf import PdfReader

from local_redactor.visual_redaction import detect_stamps, prepare_ocr, inspect_visuals, render_replacements
from local_redactor.office import analyze_office, export_office, office_text
from local_redactor.raster import analyze_raster, export_raster
from local_redactor.mapping import restore_text

ROOT=Path(__file__).resolve().parents[1]
FONT=ROOT/'resources/fonts/NotoSansSC-Regular.ttf'
TOKEN='〔机构_123456abcdef_0001〕'


def stamp_fixture(edge=False):
    image=Image.new('RGB',(700,450),'white');draw=ImageDraw.Draw(image)
    box=(-75,110,115,300) if edge else (220,100,430,310)
    draw.ellipse(box,outline=(210,20,30),width=8)
    draw.ellipse((box[0]+14,box[1]+14,box[2]-14,box[3]-14),outline=(210,20,30),width=2)
    return image


def test_circle_and_edge_stamp_candidates_without_red_heading():
    assert detect_stamps(stamp_fixture())[0]['kind']=='seal'
    assert detect_stamps(stamp_fixture(True))[0]['kind']=='edge_seal'
    image=Image.new('RGB',(700,450),'white')
    ImageDraw.Draw(image).text((30,30),'合同标题及红色重要提示',font=ImageFont.truetype(str(FONT),32),fill='red')
    assert not detect_stamps(image)
    ImageDraw.Draw(image).rectangle((30,120,300,300),fill='red')
    assert not detect_stamps(image)


def test_ocr_copy_removes_stamp_color_but_preserves_black_and_source():
    image=stamp_fixture();ImageDraw.Draw(image).rectangle((180,200,460,206),fill='black')
    before=image.tobytes();clean,candidates=prepare_ocr(image)
    assert candidates and image.tobytes()==before
    assert clean.getpixel((300,202))==(0,0,0)
    assert clean.getpixel((325,102))==(255,255,255)


class Runtime:
    def font_path(self): return FONT
    def ocr(self,image): return [{'text':'张三','bbox':[12,12,39,34],'confidence':.99}]


@pytest.mark.parametrize('kind',['docx','xlsx'])
def test_narrow_office_image_uses_readable_native_note_and_restores(tmp_path,kind):
    image=Image.new('RGB',(180,70),'white');ImageDraw.Draw(image).text((12,12),'张三',font=ImageFont.truetype(str(FONT),20),fill='black')
    picture=tmp_path/'original.png';image.save(picture)
    source=tmp_path/('source.'+kind)
    if kind=='docx':
        document=Document();document.add_picture(str(picture));document.save(source)
    else:
        wb=Workbook();wb.active.add_image(XLImage(picture));wb.create_sheet('图片替换说明');wb.save(source)
    runtime=Runtime();doc=analyze_office(source,tmp_path/'in',runtime)
    seg=next(s for s in doc['segments'] if s['location'].get('media'))
    output=tmp_path/('safe.'+kind)
    result=export_office(doc,[{'segment_id':seg['id'],'start':0,'end':2,'replacement':TOKEN}],[],output,tmp_path/'out',runtime)
    text='\n'.join(office_text(output,include_metadata=False))
    assert TOKEN in text and '张三' not in text and result['warnings']
    restored,changes,issues=restore_text(text,[{'token':TOKEN,'original':'张三'}])
    assert not issues and '张三' in restored and changes
    if kind=='xlsx': assert '图片替换说明2' in load_workbook(output).sheetnames
    with zipfile.ZipFile(output) as z:
        image_data=next(z.read(n) for n in z.namelist() if '/media/' in n)
        assert Image.open(io.BytesIO(image_data)).crop((12,12,39,34)).tobytes()!=image.crop((12,12,39,34)).tobytes()


def test_narrow_raster_expands_footer_with_exact_searchable_token(tmp_path):
    runtime=Runtime();source=tmp_path/'source.png';Image.new('RGB',(180,70),'white').save(source)
    doc=analyze_raster(source,tmp_path/'in',runtime)
    out=tmp_path/'safe.pdf'
    result=export_raster(doc,[{'segment_id':'p0:ocr0','start':0,'end':2,'replacement':TOKEN}],[],out,tmp_path/'out',runtime)
    assert result['pages'][0]['height']>70
    text=''.join(p.extract_text() for p in PdfReader(out).pages)
    assert text.count(TOKEN)==1 and '张三' not in text
    assert restore_text(text,[{'token':TOKEN,'original':'张三'}])[2]==[]


def test_stamp_candidates_have_stable_page_ids_and_export_erases_pixels(tmp_path):
    source=tmp_path/'stamp.png';image=stamp_fixture();image.save(source)
    runtime=Runtime();doc=analyze_raster(source,tmp_path/'in',runtime)
    assert doc['visual_regions'] and doc['visual_regions']==inspect_visuals(doc)
    region=doc['visual_regions'][0]
    assert region['enabled'] and not region['reviewed']
    out=tmp_path/'safe.pdf';result=export_raster(doc,[],[region],out,tmp_path/'out',runtime)
    with Image.open(result['pages'][0]['path']) as rendered:
        crop=np.asarray(rendered.crop(region['bbox']))
        assert crop.max()==0


def test_real_ocr_stamp_cleanup_and_narrow_docx_roundtrip(tmp_path):
    from local_redactor.runtime import Runtime as LiveRuntime
    runtime=LiveRuntime(ROOT/'resources')
    page=Image.new('RGB',(1000,500),'white')
    ImageDraw.Draw(page).text((80,210),'联系电话 13812345678',font=ImageFont.truetype(str(FONT),44),fill='black')
    stamp=Image.new('RGB',page.size,'white');draw=ImageDraw.Draw(stamp)
    draw.ellipse((270,80,620,430),outline=(220,30,30),width=11)
    draw.text((330,170),'测试专用章',font=ImageFont.truetype(str(FONT),36),fill=(220,30,30))
    combined=Image.fromarray(np.minimum(np.asarray(page),np.asarray(stamp)))
    clean,candidates=prepare_ocr(combined)
    assert candidates and '13812345678' in ''.join(r['text'] for r in runtime.ocr(clean))
    # Outbound Office fallback exposes the exact token as ordinary XML text.
    narrow=tmp_path/'narrow.png';small=Image.new('RGB',(120,65),'white');ImageDraw.Draw(small).text((15,10),'张三',font=ImageFont.truetype(str(FONT),28),fill='black');small.save(narrow)
    source=tmp_path/'source.docx';d=Document();d.add_picture(str(narrow));d.save(source)
    doc=analyze_office(source,tmp_path/'analysis',runtime)
    seg=next(s for s in doc['segments'] if '张三' in s['text'])
    output=tmp_path/'safe.docx';export_office(doc,[{'segment_id':seg['id'],'start':seg['text'].index('张三'),'end':seg['text'].index('张三')+2,'replacement':TOKEN}],[],output,tmp_path/'export',runtime)
    returned=analyze_office(output,tmp_path/'returned',runtime,restoring=True)
    all_text='\n'.join(s['text'] for s in returned['segments'])
    text,edits,issues=restore_text(all_text,[{'token':TOKEN,'original':'张三'}])
    assert not issues and len(edits)==1 and '张三' in text


@pytest.mark.parametrize('kind',['png','docx'])
@pytest.mark.parametrize('mode',['return','validation'])
def test_return_and_validation_ocr_preserve_original_red_pixels(tmp_path,kind,mode):
    class PixelRuntime(Runtime):
        def ocr(self,image):
            # This is red seal ink that normal import removes from its OCR copy.
            assert image.convert('RGB').getpixel((325,102))==(210,20,30)
            return super().ocr(image)
    image=tmp_path/'red.png';stamp_fixture().save(image)
    if kind=='docx':
        source=tmp_path/'red.docx';d=Document();d.add_picture(str(image));d.save(source)
        doc=analyze_office(source,tmp_path/'check',PixelRuntime(),restoring=mode=='return',validation=mode=='validation')
    else:
        doc=analyze_raster(image,tmp_path/'check',PixelRuntime(),prefer_native=mode=='return',validation=mode=='validation')
        if mode=='validation': assert doc['validation_segments'][0]['text']=='张三'
    assert not doc['visual_regions']


def test_validation_retains_raw_ocr_before_exact_pdf_native_preference(tmp_path):
    from local_redactor.runtime import Runtime as LiveRuntime
    from reportlab.pdfgen import canvas
    class RawOCRRuntime(Runtime):
        def __init__(self): self.calls=0
        def render_pdf(self,*args,**kwargs): return LiveRuntime(ROOT/'resources').render_pdf(*args,**kwargs)
        def ocr(self,image):
            self.calls+=1
            return [{'text':'13812345678','bbox':[10,10,160,45],'confidence':.99}] if self.calls==1 else []
    source=tmp_path/'native.pdf';pdf=canvas.Canvas(str(source),pagesize=(240,100))
    pdf.drawString(10,60,'Exact native layer');pdf.save()
    doc=analyze_raster(source,tmp_path/'check',RawOCRRuntime(),prefer_native=True,validation=True)
    assert doc['validation_segments'][0]['text']=='13812345678'
    assert any('Exact native layer' in s['text'] for s in doc['segments'])
    assert all('13812345678' not in s['text'] for s in doc['segments'])


def test_multiple_xlsx_images_use_distinct_matching_note_labels(tmp_path,monkeypatch):
    import local_redactor.office as office
    labels=[];render=office.render_replacements
    def record_labels(*args,**kwargs):
        result=render(*args,**kwargs);labels.extend(note['label'] for note in result[2]);return result
    monkeypatch.setattr(office,'render_replacements',record_labels)
    source=tmp_path/'images.xlsx';wb=Workbook()
    for i in range(2):
        image=Image.new('RGB',(160,70),'white');image.putpixel((150,60),(i,0,0))
        path=tmp_path/f'image{i}.png';image.save(path)
        wb.active.add_image(XLImage(path),f'A{1+i*6}')
    wb.save(source);runtime=Runtime();doc=analyze_office(source,tmp_path/'in',runtime)
    edits=[{'segment_id':s['id'],'start':0,'end':2,'replacement':TOKEN} for s in doc['segments'] if s['location'].get('media')]
    output=tmp_path/'safe.xlsx';export_office(doc,edits,[],output,tmp_path/'out',runtime)
    result=load_workbook(output);rows=list(result['图片替换说明'].values)[1:]
    assert labels==['I1-1','I2-1']
    assert [row[1] for row in rows]==['图片标记 [I1-1]','图片标记 [I2-1]']


def test_real_pdf_overflow_validation_keeps_exact_restorable_token(tmp_path):
    from local_redactor.runtime import Runtime as LiveRuntime
    runtime=LiveRuntime(ROOT/'resources')
    image=Image.new('RGB',(180,70),'white');ImageDraw.Draw(image).text((12,12),'张三',font=ImageFont.truetype(str(FONT),28),fill='black')
    source=tmp_path/'small.png';image.save(source)
    doc=analyze_raster(source,tmp_path/'in',runtime)
    segment=next(s for s in doc['segments'] if '张三' in s['text'])
    start=segment['text'].index('张三');out=tmp_path/'safe.pdf'
    export_raster(doc,[{'segment_id':segment['id'],'start':start,'end':start+2,'replacement':TOKEN}],[],out,tmp_path/'out',runtime)
    returned=analyze_raster(out,tmp_path/'check',runtime,prefer_native=True,validation=True)
    text='\n'.join(s['text'] for s in returned['segments'])
    restored,edits,issues=restore_text(text,[{'token':TOKEN,'original':'张三'}])
    assert not issues and len(edits)==1 and '张三' in restored
    assert returned['validation_segments']


def test_real_wide_docx_image_uses_native_note_even_when_token_fits(tmp_path):
    from local_redactor.runtime import Runtime as LiveRuntime
    runtime=LiveRuntime(ROOT/'resources')
    image=Image.new('RGB',(1400,120),'white')
    ImageDraw.Draw(image).text((30,28),'张三委托律师办理本合同争议并提供法律服务。',font=ImageFont.truetype(str(FONT),40),fill='black')
    picture=tmp_path/'wide.png';image.save(picture)
    source=tmp_path/'wide.docx';d=Document();d.add_picture(str(picture));d.save(source)
    doc=analyze_office(source,tmp_path/'analysis',runtime)
    segment=next(s for s in doc['segments'] if s['location'].get('media') and '张三' in s['text'])
    start=segment['text'].index('张三');replacement=segment['text'][:start]+TOKEN+segment['text'][start+2:]
    # This row formerly drew an OCR-dependent placeholder inside the image.
    _,_,overflow=render_replacements(image,[{'id':segment['id'],'bbox':segment['location']['bbox'],'text':replacement}],[],FONT)
    assert not overflow
    output=tmp_path/'safe.docx'
    result=export_office(doc,[{'segment_id':segment['id'],'start':start,'end':start+2,'replacement':TOKEN}],[],output,tmp_path/'export',runtime)
    assert any('图片敏感文字已替换为编号' in warning for warning in result['warnings'])
    with zipfile.ZipFile(output) as package:
        data=next(package.read(name) for name in package.namelist() if '/media/' in name)
        image_text=''.join(record['text'] for record in runtime.ocr(Image.open(io.BytesIO(data))))
        assert '张三' not in image_text and '机构' not in image_text
    returned=analyze_office(output,tmp_path/'returned',runtime,restoring=True)
    text='\n'.join(s['text'] for s in returned['segments'])
    restored,edits,issues=restore_text(text,[{'token':TOKEN,'original':'张三'}])
    assert text.count(TOKEN)==1 and not issues and len(edits)==1 and '张三' in restored


def test_wide_xlsx_image_also_uses_native_note_when_token_fits(tmp_path):
    class WideRuntime(Runtime):
        def ocr(self,image): return [{'text':'张三','bbox':[12,12,850,45],'confidence':.99}]
    picture=tmp_path/'wide.png';Image.new('RGB',(1000,80),'white').save(picture)
    source=tmp_path/'wide.xlsx';wb=Workbook();wb.active.add_image(XLImage(picture));wb.save(source)
    runtime=WideRuntime();doc=analyze_office(source,tmp_path/'analysis',runtime)
    segment=next(s for s in doc['segments'] if s['location'].get('media'))
    output=tmp_path/'safe.xlsx'
    result=export_office(doc,[{'segment_id':segment['id'],'start':0,'end':2,'replacement':TOKEN}],[],output,tmp_path/'export',runtime)
    rows=list(load_workbook(output)['图片替换说明'].values)
    assert rows[1][1:] == ('图片标记 [I1-1]',TOKEN)
    assert any('图片敏感文字已替换为编号' in warning for warning in result['warnings'])
