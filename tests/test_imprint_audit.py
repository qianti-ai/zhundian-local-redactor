"""Generated imprint fixtures. No material from user files is needed."""
import numpy as np
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
import pytest

from local_redactor import visual_redaction as vr
from local_redactor.code_regions import visual_issues
from local_redactor.seal_audit import audit_ink


def impression(color, clipped=False, inset=40):
    sheet = Image.new('RGB', (800, 1060), 'white')
    stamp = Image.new('RGB', (172, 172), 'white')
    pen = ImageDraw.Draw(stamp)
    pen.ellipse((4, 4, 167, 167), outline=color, width=5)
    for theta in np.linspace(0, 2*np.pi, 24, endpoint=False):
        u,v = np.cos(theta), np.sin(theta)
        pen.line((86+51*u, 86+51*v, 86+72*u, 86+72*v), fill=color, width=4)
    pen.polygon([(86,48),(103,110),(51,74),(121,74),(69,110)], fill=color)
    if clipped:
        sheet.paste(stamp.crop((0,0,49,172)), (sheet.width-inset-49,390))
    else:
        sheet.paste(stamp, (372,280))
    return sheet


@pytest.mark.parametrize('ink',[(206,213,232),(246,213,224),(168,168,168)])
@pytest.mark.parametrize('turn',range(4))
def test_seam_inset_by_scanner_gutter(ink, turn):
    page = impression(ink, True, inset=69)
    canvas = np.rot90(np.asarray(page), turn)
    original = Image.fromarray(canvas)
    found = vr.detect_stamps(original)
    assert any(r['kind']=='edge_seal' for r in found)
    copy = original.copy()
    for candidate in found:
        ImageDraw.Draw(copy).rectangle(candidate['bbox'], fill='black')
    assert not any(r['kind']=='edge_seal' for r in vr.detect_stamps(copy))
    assert np.array_equal(canvas, np.asarray(original))


@pytest.mark.parametrize('ink', [(206,213,232),(246,213,224)])
def test_colour_artifacts_rechecked_without_the_primary_detector(monkeypatch, ink):
    page = impression(ink)
    assert vr.detect_stamps(page)
    monkeypatch.setattr(vr, 'detect_stamps', lambda image: [])
    class NoText:
        def ocr(self, image):
            return []
    _, found = vr.read_image(page, NoText(), validation=True)
    stamp = next(r for r in found if r.get('source')=='ink_audit')
    x,y,right,bottom = stamp['bbox']
    assert x <= 378 and y <= 286 and right >= 535 and bottom >= 444
    checked = {'validation_regions':vr.visual_candidates(found, media='word/media/picture.png')}
    issues = visual_issues({}, checked)
    assert issues[0]['blocking'] and issues[0]['code']=='seal_residual'
    assert issues[0]['location']=={'media':'word/media/picture.png','bbox':stamp['bbox']}


def test_plain_headings_and_flat_masks_do_not_trigger_independent_check():
    page = Image.new('RGB', (800,1060), 'white')
    draw = ImageDraw.Draw(page)
    draw.rectangle((10,260,110,480), fill='black')
    draw.rectangle((500,280,690,470), fill='blue')
    draw.line((35,100,770,100), fill='red', width=6)
    draw.text((60,41),'NOTICE 2026',fill='red',font_size=28)
    assert not audit_ink(page)
    assert not vr.detect_stamps(page)


@pytest.mark.parametrize('turn', range(4))
def test_monochrome_audit_distinguishes_text_strokes_from_a_real_arc(turn):
    font_file = Path(__file__).resolve().parents[1] / 'resources/fonts/NotoSansSC-Regular.ttf'
    if font_file.exists():
        page = Image.new('L', (1300,480), 'white')
        draw = ImageDraw.Draw(page)
        font = ImageFont.truetype(str(font_file), 48)
        draw.text((50,55), '合同编号', font=font, fill='black')
        assert not audit_ink(page.rotate(turn*90, expand=True))
    arc = impression((168,168,168), clipped=True, inset=69).rotate(turn*90, expand=True)
    assert any(r['kind']=='edge_seal' and r['ink']=='gray' for r in audit_ink(arc))


def test_a_kept_stamp_cannot_exempt_a_nearby_or_moved_stamp():
    saved = dict(kind='seal', ink='blue', bbox=[20,50,120,150],
                 enabled=False, reviewed=True, page=2)
    doc = {'visual_regions':[saved]}
    found = [saved, saved, dict(saved,page=3), dict(saved,bbox=[30,50,130,150]),
             dict(saved,kind='edge_seal'), dict(saved,ink='red')]
    issues = visual_issues(doc, {'validation_regions':found})
    assert len(issues)==5
    assert not visual_issues(doc, {'validation_regions':[dict(saved,bbox=[21,50,122,150])]})
    for region in found[2:]:
        problem, = visual_issues(doc, {'validation_regions':[region]})
        assert problem['code']=='seal_residual'
        assert problem['location']=={'page':region['page'],'bbox':region['bbox']}


@pytest.mark.parametrize('office', [True, False])
def test_missing_paint_detected_even_without_a_recognizable_stamp(tmp_path, office):
    fn = tmp_path/'page.png'
    image = Image.new('RGB', (300,200), 'black')
    loc = {'media':'word/media/scan.png'} if office else {'page':0}
    region = dict(kind='seal', enabled=True, reviewed=True, bbox=[21,31,140,150], **loc)
    doc = {'visual_regions':[region]}
    checked = {'validation_regions':[], 'pages':[dict(path=str(fn), **loc)]}
    image.save(fn)
    assert not visual_issues(doc, checked)
    image.putpixel((68,61), (201,156,123))
    image.save(fn)
    issue, = visual_issues(doc, checked)
    assert issue['blocking'] and issue['code']=='seal_residual'
    assert issue['location']==dict(bbox=region['bbox'], **loc)
    fn.unlink()
    assert visual_issues(doc, checked)[0]['blocking']
