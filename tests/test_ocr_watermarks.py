"""Missing lines, mixed stroke levels and validation of previously unseen gaps."""
import os
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont
import pytest

from local_redactor import ocr_recovery as repair
from local_redactor.errors import RedactorError
from local_redactor.runtime import Runtime


FONT = Path(__file__).resolve().parents[1]/'resources/fonts/NotoSansSC-Regular.ttf'


def watermarked(size, shade, tracking, direction=1):
    if not FONT.is_file() and os.getenv('ZD_FULL_OFFLINE_TESTS') != '1':
        pytest.skip('Offline font needed to draw test rows')
    page = Image.new('RGB', (size*32,size*16), 'white')
    draw = ImageDraw.Draw(page)
    font = ImageFont.truetype(str(FONT), size)
    left,top = 4*size,7*size
    for i in range(3):
        x = left+round(size*(1.3+i*3.7))
        dx = round(size*1.3)*direction
        draw.line((x-dx,top-size,x+dx,top+round(size*2.5)),
                  fill=(196,)*3, width=max(2,size//5))
    label = '年度仓库计划'
    glyphs = []
    for n,char in enumerate(label):
        xy = (left+round(n*(1+tracking)*size),top)
        draw.text(xy,char,font=font,fill=(shade,)*3)
        glyphs.append(draw.textbbox(xy,char,font=font))
    records = []
    for j in (3,11):
        xy = (left,j*size)
        draw.text(xy,'工作安排',font=font,fill='black')
        records.append(dict(text='工作安排',bbox=list(draw.textbbox(xy,'工作安排',font=font))))
    box = [left,min(g[1] for g in glyphs),glyphs[-1][2],max(g[3] for g in glyphs)]
    return page, records, dict(text=label,bbox=box)


@pytest.mark.parametrize('size,shade,tracking,direction',[
    (13,135,0,1), (20,160,.65,1), (32,80,0,-1), (44,55,.85,1), (56,10,.7,-1),
])
def test_watermark_strokes_do_not_join_separate_baselines(size,shade,tracking,direction):
    page,records,missed = watermarked(size,shade,tracking,direction)
    pixels = np.asarray(page)
    region, = repair.missing_rows(pixels,records)
    x,y,a,b = missed['bbox']
    assert region[0] <= x+3 and region[1] <= y+3
    assert region[2] >= a-3 and region[3] >= b-3
    assert region[3]-region[1] < size*1.5
    assert not repair.missing_rows(pixels,records+[missed])
    assert not repair.missing_rows(pixels,records,[region])


def test_failed_recognizer_blocks_page(monkeypatch):
    page,records,_ = watermarked(30,20,.65)
    def broken(*_):
        raise RuntimeError('private')
    monkeypatch.setattr(repair,'recognize_rows',broken)
    with pytest.raises(RedactorError) as err:
        Runtime().recover_ocr(page, records, [])
    assert err.value.code == 'ocr_failed'
    assert 'private' not in str(err.value)


def test_unreadable_heading_is_a_recheckable_risk_not_invented_text(monkeypatch):
    page,records,_ = watermarked(30,35,.65)
    def uncertain(ocr,pixels,boxes):
        return [dict(text='猜测',bbox=box,confidence=.55) for box in boxes]
    monkeypatch.setattr(repair,'recognize_rows',uncertain)
    rows,gaps = repair.recover(None,page,records,[])
    assert rows == records
    gap, = gaps
    assert gap['recheck'] and gap['kind']=='ocr_gap' and 'text' not in gap
    assert repair.recheck_gap(dict(gap,page=0),{}, {})


@pytest.mark.parametrize('where,other',[
    ({'page':0},{'page':1}),
    ({'media':'word/media/a.png'},{'media':'word/media/b.png'}),
])
def test_gap_validation_is_location_aware(where,other):
    line = [40,45,240,65]
    gap = dict(kind='ocr_gap',bbox=line,recheck=True,**where)
    seg = dict(id='s1',location=dict(bbox=line,**where),text='仓库计划')
    doc = dict(segments=[seg])
    assert not repair.recheck_gap(gap,doc,{})
    assert repair.recheck_gap(dict(gap,**other),doc,{})
    assert repair.recheck_gap(dict(gap,bbox=[220,45,420,65]),doc,{})
    doc['findings'] = [dict(enabled=True,segment_id='s1')]
    assert repair.recheck_gap(gap,doc,{})
    assert not repair.recheck_gap(gap,doc,dict(segments=[
        dict(text='〔机构_0123456789ab_0001〕',location=dict(bbox=line,native=True,**where))]))


def test_blank_region_inside_a_joined_box_does_not_gain_an_exemption():
    gap = dict(page=1,kind='ocr_gap',bbox=[30,40,230,60],recheck=True)
    doc = dict(segments=[dict(id='s1',text='年报',location=dict(
        page=1,bbox=[30,10,230,105],ocr_parts=[
            dict(bbox=[30,10,230,30]),dict(bbox=[30,80,230,105])]))])
    assert repair.recheck_gap(gap,doc,{})


def test_output_gap_is_blocking_and_retention_is_limited_to_a_single_matching_box(monkeypatch):
    from local_redactor import visual_redaction
    monkeypatch.setattr(visual_redaction,'detect_stamps',lambda im: [])
    monkeypatch.setattr(visual_redaction,'detect_codes',lambda im: [])
    class Unsure:
        def ocr(self,image):
            return []

        def recover_ocr(self,image,records,excluded):
            return records,[dict(kind='ocr_gap',bbox=[25,32,215,60],recheck=True)]

    page = Image.new('RGB',(360,108),'white')
    _,checks = visual_redaction.read_image(page, Unsure(), validation=True)
    proposed, = visual_redaction.visual_candidates(checks,page=2)
    analysis = dict(validation_regions=[proposed])
    errors = visual_redaction.visual_issues({},analysis)
    assert errors[0]['blocking'] and errors[0]['code']=='ocr_gap_residual'
    assert errors[0]['location']==dict(page=2,bbox=proposed['bbox'])
    original = dict(visual_regions=[dict(proposed,enabled=False,reviewed=True)])
    assert not visual_redaction.visual_issues(original,analysis)
    analysis['validation_regions'].append(dict(proposed,page=3))
    failure, = visual_redaction.visual_issues(original,analysis)
    assert failure['location']['page']==3


@pytest.mark.skipif(os.getenv('ZD_FULL_OFFLINE_TESTS')!='1',reason='bundled OCR assets')
def test_watermarked_row_is_read_without_changing_the_original():
    page,records,expected = watermarked(36,40,0)
    runtime = Runtime()
    runtime.ocr(Image.new('RGB',(320,130),'white'))
    before = page.tobytes()
    rows,gaps = runtime.recover_ocr(page,records,[])
    assert not gaps and len(rows)==3
    assert rows[1]['text']==expected['text']
    assert rows[1]['ocr_source']=='recovered'
    assert before == page.tobytes()
