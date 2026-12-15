"""Only synthetic marks and layout, without customer PDFs or downloaded fonts."""
import cv2
import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFilter

from local_redactor.square_seals import detect_square_seals


def _seal(ink):
    stamp = Image.new("L", (150, 150), 255)
    draw = ImageDraw.Draw(stamp)
    draw.rectangle((0, 0, 149, 149), outline=ink, width=5)
    for x, y in ((13, 12), (83, 13), (13, 81), (83, 82)):
        draw.line((x, y+7, x+49, y+7), fill=ink, width=5)
        draw.line((x+17, y, x+17, y+51), fill=ink, width=5)
        draw.line((x+33, y+1, x+28, y+51), fill=ink, width=4)
        draw.line((x+12, y+46, x+43, y+22), fill=ink, width=5)
        draw.line((x+49, y+45, x+6, y+23), fill=ink, width=4)
    return stamp


@pytest.mark.parametrize("size,angle,ink", [
    (44, 0, 55), (65, -73, 0), (94, 23, 160), (152, 43, 205),
    (189, 90, 89), (221, -5, 20), (268, 135, 188),
])
def test_monochrome_square_seal_at_different_scales_and_rotations(size, angle, ink):
    image = Image.new("L", (650, 830), 255)
    stamp = _seal(ink).resize((size, size)).rotate(angle, expand=True, fillcolor=255)
    image.paste(stamp, (112, 173))
    before = image.tobytes()
    regions = detect_square_seals(image)
    assert image.tobytes() == before
    assert len(regions) == 1
    item = regions[0]
    assert item["kind"] == "seal" and item["ink"] == "gray" and item["shape"] == "square"
    assert 0 < item["confidence"] <= 1
    left, top, right, bottom = item["bbox"]
    y, x = np.nonzero(np.asarray(image) < 230)
    assert 0 <= left <= min(x) and max(x) < right <= image.width
    assert 0 <= top <= min(y) and max(y) < bottom <= image.height


def test_empty_grid_checked_boxes_bars_opaque_masks_and_qr_are_not_seals():
    image = Image.new("L", (680, 970), 255)
    draw = ImageDraw.Draw(image)
    for i in range(4):
        for j in range(5):
            x, y = 30+i*130, 30+j*130
            draw.rectangle((x, y, x+130, y+130), outline=0, width=2)
            if i == 0:
                draw.line((x+29, y+60, x+48, y+80, x+93, y+41), fill=0, width=4)
            if i == 1:
                draw.rectangle((x+12, y+12, x+118, y+118), fill=0)
            if i == 2:
                for k in range(12):
                    draw.line((x+13+k*9, y+15, x+13+k*9, y+114), fill=0, width=3)
    qr = cv2.QRCodeEncoder_create().encode("synthetic-only")
    image.paste(Image.fromarray(qr).resize((275, 275), Image.Resampling.NEAREST), (135, 680))
    assert detect_square_seals(image) == []


def test_colored_seal_and_body_text_are_not_monochrome_proposals():
    image = Image.new("RGB", (720, 840), "white")
    red = Image.new("RGB", (150, 150), (220, 25, 25))
    image.paste(red, (35, 33), _seal(0).point(lambda p: 255-p))
    draw = ImageDraw.Draw(image)
    for y in range(205, 796, 32):
        draw.text((51, y), "DEMO 123456789 " * 5, fill="black", font_size=14)
    assert detect_square_seals(image) == []


def test_two_faded_blurred_seals_inside_a_page_frame_are_not_merged():
    image = Image.new("L", (960, 1200), 244)
    draw = ImageDraw.Draw(image)
    draw.rectangle((10, 10, 947, 1187), outline=0, width=2)
    for x, y, angle in ((214, 305, 0), (470, 360, -12)):
        image.paste(_seal(192).rotate(angle, expand=True, fillcolor=244), (x, y))
    image = image.filter(ImageFilter.GaussianBlur(.8))
    regions = detect_square_seals(image)
    assert len(regions) == 2
    for (x, y), item in zip(((290, 380), (558, 448)), regions):
        left, top, right, bottom = item["bbox"]
        assert left < x < right and top < y < bottom


def test_filled_table_with_dense_cells_is_not_a_collection_of_seals():
    image = Image.new("L", (820, 810), 255)
    draw = ImageDraw.Draw(image)
    for row in range(4):
        for col in range(4):
            x, y = 60+row*165, 60+col*165
            draw.rectangle((x, y, x+165, y+165), outline=0, width=3)
            for n in range(3):
                draw.text((x+14, y+26+n*35), "DEMO-0123", fill=0, font_size=21)
    assert detect_square_seals(image) == []


@pytest.mark.parametrize("payload,size,angle", [
    ("https://example.invalid/test", 174, 0),
    ("https://example.invalid/11", 80, 27),
    ("https://example.invalid/synthetic-only", 185, 45),
    ("DEMO" * 28, 208, 90),
    ("x" * 300, 100, -7),
])
def test_qr_matrices_do_not_create_duplicate_seal_reviews(payload, size, angle):
    image = Image.new("RGB", (500, 300), "white")
    matrix = cv2.QRCodeEncoder_create().encode(payload)
    symbol = Image.fromarray(matrix).resize((size, size), Image.Resampling.NEAREST)
    image.paste(symbol.rotate(angle, expand=True, fillcolor=255), (160, 78 if not angle else 12))
    assert detect_square_seals(image) == []


def test_three_qr_finders_exclude_even_a_framed_code_but_keep_adjacent_seal():
    # Surround data modules by a continuous dark rule to imitate a frame.
    matrix = cv2.QRCodeEncoder_create().encode("https://example.invalid/test")[2:-2, 2:-2].copy()
    cv2.rectangle(matrix, (0, 0), (len(matrix)-1, len(matrix)-1), 0, 1)
    image = Image.new("RGB", (600, 380), "white")
    image.paste(Image.fromarray(matrix).resize((175, 175), Image.Resampling.NEAREST), (150, 72))
    image.paste(_seal(70), (360, 72))
    found = detect_square_seals(image)
    assert len(found) == 1
    left, top, right, bottom = found[0]["bbox"]
    assert 325 < left <= 360 and right >= 510 and top <= 72 and bottom >= 222


@pytest.mark.parametrize("angle,ink", [(0, 46), (-26, 140), (33, 90), (14, 177)])
def test_square_frame_crossed_by_table_rules_and_signature(angle, ink):
    image = Image.new('L', (1160, 1450), 254)
    stamp = _seal(ink).rotate(angle, expand=True, fillcolor=255)
    image.paste(stamp, (467, 620))
    draw = ImageDraw.Draw(image)
    for y in range(140, 1130, 71):
        draw.line((151, y, 1001, y), fill=38, width=2)
    for x in range(151, 1050, 142):
        draw.line((x, 140, x, 1063), fill=38, width=2)
    draw.line((398, 770, 472, 730, 445, 799, 530, 684, 518, 742, 681, 698),
              fill=0, width=2)
    regions = detect_square_seals(image)
    assert len(regions) == 1
    left, top, right, bottom = regions[0]['bbox']
    assert 445 < left <= 467 and 590 < top <= 620
    assert 467 + stamp.width <= right < 500 + stamp.width
    assert 620 + stamp.height <= bottom < 660 + stamp.height
