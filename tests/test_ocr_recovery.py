"""Unrelated synthetic layouts, known gaps, negative controls and export tests."""
from pathlib import Path
import os

import numpy as np
from PIL import Image, ImageDraw, ImageFont
import pytest

from local_redactor import ocr_recovery as repair
from local_redactor import risks
from local_redactor.errors import RedactorError
from local_redactor.ocr_geometry import image_parts
from local_redactor.runtime import Runtime
from local_redactor.visual_redaction import read_image, visual_candidates

FONT=Path(__file__).resolve().parents[1]/'resources/fonts/NotoSansSC-Regular.ttf'


def sample(size, shade, offset=0):
    if not FONT.is_file() and os.getenv('ZD_FULL_OFFLINE_TESTS') != '1':
        pytest.skip('Offline font is required to render Chinese test rows')
    page = Image.new('RGB',(1100,680),'white')
    draw = ImageDraw.Draw(page)
    font = ImageFont.truetype(str(FONT),size)
    draw.rectangle((10,10,1090,660),outline='black',width=2)
    for j in range(1,6):
        draw.line((12,110*j,1089,110*j),fill='black',width=2)
    records=[]
    for i,word in enumerate(('物资入库单','仓库安全检查记录','验收意见')):
        xy = (46+offset*i,26+110*i)
        box = list(draw.textbbox(xy,word,font=font))
        color = shade if i==1 else 0
        draw.text(xy,word,fill=(color,)*3,font=font)
        records.append(dict(text=word,bbox=box,confidence=.96))
    return page,records


@pytest.mark.parametrize('size,shade,offset',[(13,0,33),(18,180,134),(32,110,150),(47,0,192)])
def test_row_localization_across_scales_and_contrasts(size,shade,offset):
    page,records=sample(size,shade,offset)
    pixels=np.asarray(page)
    assert repair.missing_rows(pixels,records)==[]
    box,=repair.missing_rows(pixels,records[::2])
    x,y,a,b=records[1]['bbox']
    assert box[0]<=x+2 and box[1]<=y+2 and box[2]>=a-2 and box[3]>=b-2
    assert repair.missing_rows(pixels,records[::2],[box])==[]


def test_no_duplicate_or_generated_text_when_row_is_unclear(monkeypatch):
    page,records=sample(32,80)
    def too_uncertain(ocr,pixels,boxes):
        return [dict(text='不可采用的猜测',bbox=box,confidence=.45) for box in boxes]
    monkeypatch.setattr(repair,'recognize_rows',too_uncertain)
    rows,gaps=repair.recover(None,page,records[::2],[])
    assert rows==records[::2]
    assert len(gaps)==1 and gaps[0]['kind']=='ocr_gap' and 'text' not in gaps[0]
    regions=visual_candidates(gaps,page=1)
    r=risks.from_visual(regions[0])
    assert r['level']=='high' and r['original']=='未读文字'
    with pytest.raises(RedactorError):
        risks.require_resolved({'visual_regions':regions,'risks':[r]})


def test_two_columns_remain_separate_and_ordered(monkeypatch):
    page,records=sample(32,0)
    page.paste(page.crop((15,115,430,210)),(615,115))
    def recognize(ocr,pixels,boxes):
        return [dict(text='仓库安全检查记录',bbox=box,confidence=.99) for box in boxes]
    monkeypatch.setattr(repair,'recognize_rows',recognize)
    rows,gaps=repair.recover(None,page,records[::2],[])
    assert not gaps and len(rows)==4
    assert rows[1]['bbox'][2]<rows[2]['bbox'][0]
    assert rows[1]['ocr_source']==rows[2]['ocr_source']=='recovered'
    assert rows[0] is records[0] and rows[-1] is records[-1]


def test_monochrome_impression_never_whitens_print_before_recognition(monkeypatch):
    from local_redactor import visual_redaction as visual
    page,records=sample(25,100)
    seal=dict(kind='seal',ink='gray',bbox=[10,10,280,200])
    monkeypatch.setattr(visual,'detect_stamps',lambda im:[seal])
    calls=[]
    class OnePass:
        def ocr(self,im):
            calls.append(im)
            return records
    rows,regions=read_image(page,OnePass())
    assert calls==[page] and rows==records and regions==[seal]
    assert risks.visual_label(seal)=='黑白章'
    assert read_image(page,OnePass(),validation=True)[1]==[seal]


def test_corrected_joined_row_checks_entire_region_for_hidden_text():
    loc=dict(ocr=True,page=0,bbox=[10,10,160,50],ocr_parts=[
        dict(start=0,end=3,bbox=[10,10,55,50]),
        dict(start=3,end=7,bbox=[80,10,160,50])])
    segment=dict(id='r',raw_text='abc1234',text='abc1235',location=loc)
    assert list(image_parts(segment,[]))==[(segment,[])]


def test_weak_fragments_are_checked_for_residuals_not_copied_to_ai_or_return(tmp_path):
    from reportlab.pdfgen import canvas
    from local_redactor.engine import Engine
    from local_redactor.raster import analyze_raster
    p=tmp_path/'native.pdf'
    pdf=canvas.Canvas(str(p),pagesize=(240,100))
    pdf.drawString(20,50,'Native statement')
    pdf.save()
    class Weak:
        calls=0
        def render_pdf(self,*args,**kwargs):
            return Runtime().render_pdf(*args,**kwargs)
        def ocr(self,image):
            self.calls+=1
            return [] if self.calls==1 else [
                {'text':'13812345678','bbox':[20,50,210,78],'confidence':.6}]
    analysis=analyze_raster(p,tmp_path/'verify',Weak(),prefer_native=True,validation=True)
    assert analysis['validation_fragments']==['13812345678']
    assert all('13812345678' not in r['text'] for r in analysis['segments'])
    assert any(i['code']=='ocr_fragments' for i in analysis['issues'])
    engine=Engine.__new__(Engine)
    engine._state=lambda:{'entities':[]}
    issues=engine._validate({'kind':'pdf','findings':[]},p,analysis)
    assert any(i['code']=='new_sensitive' and i['blocking'] for i in issues)
    with pytest.raises(RedactorError) as err:
        analyze_raster(p,tmp_path/'restore',Weak(),prefer_native=True)
    assert err.value.code=='return_ocr_low'


def test_empty_grid_rules_are_not_new_text():
    page=Image.new("RGB",(940,1220),"white")
    draw=ImageDraw.Draw(page)
    for x in range(50,900,97):
        draw.line((x,0,x,1219),fill='black',width=2)
    for y in range(5,1200,61):
        draw.line((0,y,939,y),fill='gray',width=3)
    assert not repair.missing_rows(np.asarray(page),[])


def test_wrapped_address_reuses_two_physical_boxes_and_one_token():
    from local_redactor.detection import rule_findings
    from local_redactor.ocr_geometry import join_wrapped_addresses, ocr_location
    left=dict(text='材料送达地址：林湾市清水',bbox=[80,90,395,120])
    right=dict(text='镇湖滨路55—59号2栋611室。',bbox=[40,129,500,158])
    row,=join_wrapped_addresses([left,right])
    match,=[m for m in rule_findings(row['text']) if m['kind']=='address']
    assert match['original']=='林湾市清水镇湖滨路55—59号2栋611室'
    seg=dict(id='a',text=row['text'],location=ocr_location(row,page=2))
    edits=[dict(start=match['start'],end=match['end'],replacement='代号')]
    fragments=list(image_parts(seg,edits))
    assert [p['location']['bbox'] for p,_ in fragments]==[left['bbox'],right['bbox']]
    assert [es[0]['replacement'] for _,es in fragments]==['代号','']


@pytest.mark.parametrize('next_text,next_box',[
    ('第十二条 另行编号',[65,130,500,165]),
    ('大新路66号',[780,125,1000,156]),
    ('大新路66号',[65,450,300,483]),
    ('电话：13000000000',[65,122,500,151]),
])
def test_adjacent_fields_are_not_borrowed(next_text,next_box):
    from local_redactor.ocr_geometry import join_wrapped_addresses
    rows=[dict(text='注册地址：林湾市清水镇',bbox=[60,88,450,120]),
          dict(text=next_text,bbox=next_box)]
    assert join_wrapped_addresses(rows)==rows


@pytest.mark.skipif(os.getenv('ZD_FULL_OFFLINE_TESTS')!='1',reason='bundled OCR assets')
def test_real_recognizer_reconstructs_missing_line_without_second_detector(monkeypatch):
    page,records=sample(32,160)
    runtime=Runtime()
    runtime.ocr(page.crop((20,15,390,104)))  # initialize pinned CPU models
    original=page.tobytes()
    rows,gaps=runtime.recover_ocr(page,records[::2],[])
    assert not gaps and [r['text'] for r in rows]==[r['text'] for r in records]
    assert rows[1]['ocr_source']=='recovered'
    assert page.tobytes()==original
