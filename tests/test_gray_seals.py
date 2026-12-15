"""Procedural geometry only. Do not store case images or OCR results."""
from pathlib import Path

import cv2
import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFont

from local_redactor.gray_seals import detect_gray_seals


def test_neighbouring_round_glyphs_are_not_an_ellipse():
    assets = Path(__file__).resolve().parents[1] / 'resources'
    if not (assets / 'fonts/NotoSansSC-Regular.ttf').exists():
        pytest.skip('Offline font is required for the glyph fixture')
    image = Image.new('RGB', (1300, 480), 'white')
    font = ImageFont.truetype(str(assets / 'fonts/NotoSansSC-Regular.ttf'), 48)
    draw = ImageDraw.Draw(image)
    draw.text((50, 55), '结算编号：11001234567890123456', font=font, fill='black')
    draw.text((50, 165), '合同金额：300000元', font=font, fill='black')
    assert not detect_gray_seals(image)


def impression(img, center, axes, angle=0, tone=70):
    """Unrelated synthetic seal: a tilted ring, short dashes and a central star."""
    x, y = center
    a, b = axes
    cv2.ellipse(img, center, axes, angle, 0, 360, tone, max(2, round(b / 18)), cv2.LINE_AA)
    phi = np.deg2rad(angle)
    mat = np.array([[np.cos(phi), -np.sin(phi)], [np.sin(phi), np.cos(phi)]])
    def at(t, r):
        return np.rint([x, y] + mat @ np.array([a*np.cos(t), b*np.sin(t)]) * r).astype(np.int32)
    for t in np.arange(22) * np.pi / 11:
        cv2.line(img, at(t, .60), at(t, .85), tone, max(1, round(b/26)), cv2.LINE_AA)
    star = np.asarray([at(k*np.pi / 5, .42 if k % 2 == 0 else .17) for k in range(10)])
    cv2.fillPoly(img, [star], tone, cv2.LINE_AA)


def covers(box, expected):
    x, y, r, b = box
    x1, y1, x2, y2 = expected
    area = max(0, min(x2, r) - max(x, x1)) * max(0, min(y2, b) - max(y, y1))
    return area >= .97 * (x2-x1) * (y2-y1) and (r-x)*(b-y) < 2.6 * (x2-x1)*(y2-y1)


@pytest.mark.parametrize('width,relative_radius,contrast,skew,ratio', [
    (420, .075, 50, 0, 1),
    (720, .065, 228, 0, 1),
    (1050, .130, 100, 24, .70),
    (1280, .085, 140, 0, 1),
    (2048, .115, 219, -11, .76),
])
def test_rings_at_different_locations_and_resolutions(width, relative_radius, contrast, skew, ratio):
    canvas = np.full((round(width*1.33), width), 251, np.uint8)
    x, y = round(width * (.36 + skew/160)), round(width * (.75 + skew/110))
    rx, ry = round(width * relative_radius), round(width * relative_radius * ratio)
    impression(canvas, (x, y), (rx, ry), skew, contrast)
    jitter = np.random.default_rng(42).normal(0, 2, canvas.shape)
    noisy = np.clip(canvas.astype(float) + jitter, 0, 255).astype(np.uint8)
    items = detect_gray_seals(Image.fromarray(noisy))
    assert len(items) == 1
    assert items[0]['kind'] == 'seal' and items[0]['ink'] == 'gray'
    assert covers(items[0]['bbox'], [x-rx, y-ry, x+rx, y+ry])


def test_overprint_and_two_distinct_stamps():
    page = np.full((1000, 750), 255, np.uint8)
    for center in [(190, 350), (530, 470)]:
        impression(page, center, (78, 78), tone=205)
    cv2.putText(page, "review 2024", (15, 370), cv2.FONT_HERSHEY_SIMPLEX, 1, 40, 2)
    cv2.line(page, (60, 501), (710, 501), 35, 1)
    items = detect_gray_seals(Image.fromarray(page))
    assert len(items) == 2
    assert all(any(covers(i['bbox'], [x-80, y-80, x+80, y+80]) for i in items)
               for x, y in [(190, 350), (530, 470)])


@pytest.mark.parametrize('rotation', range(4))
@pytest.mark.parametrize('width,ratio,shade', [(530, .38, 58), (1150, .65, 216)])
def test_partial_seal_at_each_edge(rotation, width, ratio, shade):
    page = np.full((round(1.45*width), width), 255, np.uint8)
    y = round(width * .48)
    r = round(width * .1)
    x = -round(r * ratio)
    impression(page, (x, y), (r, r), tone=shade)
    result = detect_gray_seals(Image.fromarray(np.rot90(page, rotation)))
    assert len(result) == 1 and result[0]['kind'] == 'edge_seal'
    left, top, right, bottom = result[0]['bbox']
    cleaned = np.rot90(page, rotation).copy()
    cleaned[top:bottom, left:right] = 255
    assert cleaned.min() == 255


@pytest.mark.parametrize('turn',range(4))
def test_opaque_masks_do_not_generate_phantom_rims_or_hide_other_ink(turn):
    page=np.full((1250,895),255,np.uint8)
    cv2.rectangle(page,(0,130),(67,359),0,-1)
    cv2.rectangle(page,(515,460),(680,625),0,-1)
    cv2.rectangle(page,(846,905),(894,1100),0,-1)
    rotated=lambda:Image.fromarray(np.rot90(page,turn))
    assert detect_gray_seals(rotated())==[]
    impression(page,(-41,650),(95,95),tone=56)
    found=detect_gray_seals(rotated())
    assert len(found)==1 and found[0]['kind']=='edge_seal'


def test_no_candidate_for_form_text_borders_and_bullets():
    page = np.full((1200, 850), 249, np.uint8)
    for y in range(180, 960, 40):
        cv2.rectangle(page, (100, y), (780, y+40), 90, 2)
        cv2.line(page, (210, y), (210, y+40), 40, 1)
        cv2.putText(page, "0.00  A-190  01234567", (115, y+30),
                    cv2.FONT_HERSHEY_SIMPLEX, .81, 60, 1)
        cv2.circle(page, (122, y+14), 8, 30, 1)
    cv2.line(page, (23, 93), (25, 1100), 130, 2)
    cv2.putText(page, "Page 18", (332, 1170), cv2.FONT_HERSHEY_SIMPLEX, .8, 40, 1)
    cv2.circle(page, (412, 1025), 44, 90, 2)
    assert not detect_gray_seals(Image.fromarray(page))


def test_no_duplicates_for_red_ink_or_ordinary_paper():
    for size in [(60, 72), (900, 990)]:
        assert not detect_gray_seals(Image.new('RGB', size, 'white'))
    img = np.full((1200, 800, 3), 255, np.uint8)
    impression(img, (335, 280), (90, 90), tone=(224, 30, 50))
    impression(img, (835, 420), (90, 90), tone=(218, 88, 100))
    assert not detect_gray_seals(Image.fromarray(img))


@pytest.mark.parametrize("center_slice", [.18, .42, .60])
def test_middle_slice_without_a_continuous_outer_arc(center_slice):
    # A middle leaf in a stapled stack may show only a star and the two rims.
    sheet = np.full((980, 750), 252, np.uint8)
    layer = sheet.copy()
    impression(layer, (180, 490), (71, 71), tone=128)
    half = round(71 * center_slice / 2)
    sheet[:, -2*half:] = layer[:, 180-half:180+half]
    items = detect_gray_seals(Image.fromarray(sheet))
    assert len(items) == 1 and items[0]["kind"] == "edge_seal"
    x1, y1, x2, y2 = items[0]["bbox"]
    assert x1 <= sheet.shape[1]-2*half and x2 == sheet.shape[1]
    assert y1 <= 417 and y2 >= 563


def test_faint_arc_next_to_scanner_gutter():
    sheet = np.full((1110, 770), 246, np.uint8)
    layer = sheet.copy()
    impression(layer, (126, 530), (66, 66), tone=216)
    sheet[:, 19:70] = layer[:, 150:201]
    cv2.line(sheet, (18, 110), (19, 1000), 185, 1)
    items = detect_gray_seals(Image.fromarray(sheet))
    assert len(items) == 1
    l, t, r, b = items[0]['bbox']
    assert l == 0 and t < 470 and r >= 62 and b > 590


@pytest.mark.parametrize("caption", ["Page 23", "INV-311", "01/02/2025", "000123456"])
def test_margin_captions_are_not_partial_stamps(caption):
    sheet = np.full((880, 650), 248, np.uint8)
    cv2.putText(sheet, caption, (130, 869), cv2.FONT_HERSHEY_SIMPLEX, .55, 33, 1)
    assert not detect_gray_seals(Image.fromarray(sheet))


def test_do_not_flag_existing_solid_redactions_and_code_patterns():
    sheet = np.full((890, 680), 255, np.uint8)
    cv2.rectangle(sheet, (9, 165), (43, 295), 0, -1)
    cv2.rectangle(sheet, (185, 128), (252, 371), 0, -1)
    for x in range(443, 553, 4):
        cv2.line(sheet, (x, 174), (x, 240), 0, 2)
    dots = np.random.default_rng(124).integers(0, 2, (29, 29), dtype=np.uint8)
    sheet[490:606, 560:676] = cv2.resize(dots*255, (116,116), interpolation=cv2.INTER_NEAREST)
    assert not detect_gray_seals(Image.fromarray(sheet))
