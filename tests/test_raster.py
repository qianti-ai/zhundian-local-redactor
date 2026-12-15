import hashlib
import json
from pathlib import Path
import shutil

import pytest
from PIL import Image, ImageDraw, ImageFont
from pypdf import PdfReader, PdfWriter
from reportlab.pdfgen import canvas

from local_redactor.errors import RedactorError
from local_redactor.raster import analyze_raster, export_raster
from local_redactor.runtime import Runtime

RESOURCES = Path(__file__).resolve().parents[1] / 'resources'


@pytest.fixture
def assets(tmp_path):
    root = tmp_path / 'resources'
    for component in ('fonts', 'ocr'):
        source = RESOURCES / component
        if not source.is_dir():
            pytest.skip('Offline build assets not provisioned')
        shutil.copytree(source, root / component)
    entries = {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
               for p in root.rglob('*') if p.is_file()}
    (root / 'manifest.json').write_text(json.dumps({'version': 1, 'files': entries}), encoding='utf-8')
    return root


class FixtureRuntime:
    def __init__(self, assets, records):
        self.runtime, self.records, self.calls = Runtime(assets), records, 0

    def font_path(self):
        return self.runtime.font_path()

    def ocr(self, image):
        self.calls += 1
        return self.records

    def render_pdf(self, *args, **kwargs):
        return self.runtime.render_pdf(*args, **kwargs)


def test_erases_pixels_and_original_pdf_objects(tmp_path, assets):
    font = ImageFont.truetype(str(assets / 'fonts/NotoSansSC-Regular.ttf'), 32)
    image = Image.new('RGB', (600, 150), 'white')
    ImageDraw.Draw(image).text((20, 20), '13812345678', font=font, fill='black')
    source = tmp_path / 'source.png'
    image.save(source)
    runtime = FixtureRuntime(assets, [{'text': '13812345678', 'bbox': [18, 18, 280, 65], 'confidence': .99}])
    document = analyze_raster(source, tmp_path / 'analysis', runtime)
    output = tmp_path / 'safe.pdf'
    result = export_raster(document, [{'segment_id': 'p0:ocr0', 'start': 0, 'end': 11,
                                      'replacement': '〔电话_123_001〕'}], [], output, tmp_path / 'out', runtime)
    reader = PdfReader(output)
    text = ''.join(page.extract_text() for page in reader.pages)
    assert '13812345678' not in text
    assert '〔电话_123_001〕' in text
    assert not reader.attachments
    assert '/Annots' not in reader.pages[0]
    with Image.open(result['pages'][0]['path']) as rewritten:
        assert rewritten.crop((18, 18, 280, 65)).tobytes() != image.crop((18, 18, 280, 65)).tobytes()


def test_every_pdf_page_gets_ocr_even_with_native_text(tmp_path, assets):
    source = tmp_path / 'mixed.pdf'
    pdf = canvas.Canvas(str(source))
    pdf.drawString(40, 750, 'Native text with an embedded sensitive photograph below.')
    photo = Image.new('RGB', (100, 80), 'red')
    from reportlab.lib.utils import ImageReader
    pdf.drawImage(ImageReader(photo), 30, 500, width=100, height=80)
    pdf.showPage()
    pdf.drawImage(ImageReader(photo), 30, 500, width=100, height=80)
    pdf.save()
    runtime = FixtureRuntime(assets, [{'text': '图片手机号13812345678', 'bbox': [20, 20, 300, 60], 'confidence': .99}])
    doc = analyze_raster(source, tmp_path / 'analysis', runtime)
    assert runtime.calls == 2
    assert len(doc['pages']) == 2
    assert {s['location']['page'] for s in doc['segments'] if s['location'].get('ocr')} == {0, 1}


def test_manual_region_removes_searchable_text_too(tmp_path, assets):
    source = tmp_path / 'source.png'
    Image.new('RGB', (300, 100), 'white').save(source)
    runtime = FixtureRuntime(assets, [{'text': '13812345678', 'bbox': [10, 10, 250, 50], 'confidence': .99}])
    doc = analyze_raster(source, tmp_path / 'analysis', runtime)
    output = tmp_path / 'region.pdf'
    export_raster(doc, [], [{'page': 0, 'bbox': [5, 5, 270, 70]}], output, tmp_path / 'out', runtime)
    assert '13812345678' not in PdfReader(output).pages[0].extract_text()


def test_multiframe_tiff_and_rotated_pdf(tmp_path, assets):
    source = tmp_path / 'frames.tiff'
    Image.new('RGB', (100, 80), 'white').save(source, save_all=True, append_images=[Image.new('RGB', (100, 80), 'black')])
    runtime = FixtureRuntime(assets, [])
    assert len(analyze_raster(source, tmp_path / 'tiff', runtime)['pages']) == 2
    pdf = tmp_path / 'plain.pdf'
    c = canvas.Canvas(str(pdf), pagesize=(200, 100))
    c.drawString(10, 50, 'Phone 13812345678')
    c.save()
    writer = PdfWriter()
    writer.add_page(PdfReader(pdf).pages[0].rotate(90))
    rotated = tmp_path / 'rotated.pdf'
    writer.write(rotated)
    doc = analyze_raster(rotated, tmp_path / 'rotated', runtime)
    assert doc['pages'][0]['height'] > doc['pages'][0]['width']
    assert not any(s['location'].get('native') for s in doc['segments'])


def test_missing_or_tampered_asset_is_not_silent(tmp_path, assets):
    with pytest.raises(RedactorError, match='清单缺失'):
        Runtime(tmp_path / 'missing').font_path()
    (assets / 'fonts/NotoSansSC-Regular.ttf').write_bytes(b'not a font')
    with pytest.raises(RedactorError, match='校验失败'):
        Runtime(assets).font_path()


def test_real_offline_ocr_recognizes_phone(assets):
    runtime = Runtime(assets)
    font = ImageFont.truetype(str(runtime.font_path()), 40)
    image = Image.new('RGB', (900, 120), 'white')
    ImageDraw.Draw(image).text((20, 20), '联系电话 13812345678', font=font, fill='black')
    assert '13812345678' in ''.join(r['text'] for r in runtime.ocr(image))


def test_native_hidden_layer_never_copied_into_rebuilt_pdf(tmp_path, assets):
    source = tmp_path / 'hidden.pdf'
    c = canvas.Canvas(str(source), pagesize=(300, 150))
    text = c.beginText(20, 100)
    text.setTextRenderMode(3)
    text.textOut('HiddenSecret 13812345678')
    c.drawText(text)
    c.save()
    runtime = FixtureRuntime(assets, [])
    doc = analyze_raster(source, tmp_path / 'analysis', runtime)
    native = next(s for s in doc['segments'] if s['location'].get('native'))
    plain = tmp_path / 'rebuilt.pdf'
    export_raster(doc, [], [], plain, tmp_path / 'out1', runtime)
    assert 'HiddenSecret' not in PdfReader(plain).pages[0].extract_text()
    selected = tmp_path / 'selected.pdf'
    start = native['text'].index('13812345678')
    export_raster(doc, [{'segment_id': native['id'], 'start': start, 'end': start + 11,
                        'replacement': '[PHONE_1]'}], [], selected, tmp_path / 'out2', runtime)
    extracted = PdfReader(selected).pages[0].extract_text()
    assert '[PHONE_1]' in extracted
    assert 'HiddenSecret' not in extracted
    assert '13812345678' not in extracted


def test_actual_pdf_return_preserves_exact_tokens_and_uncovered_image_ocr(tmp_path, assets):
    from local_redactor.mapping import restore_text
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.lib.utils import ImageReader

    runtime = Runtime(assets)
    token = '〔电话_abcdef123456_0001〕'
    entity = {'token': token, 'original': '13812345678'}
    image = Image.new('RGB', (950, 200), 'white')
    font = ImageFont.truetype(str(runtime.font_path()), 42)
    ImageDraw.Draw(image).text((20, 20), '联系电话：13812345678', font=font, fill='black')
    source = tmp_path / 'scan.png'
    image.save(source)
    doc = analyze_raster(source, tmp_path / 'analysis', runtime)
    segment = next(s for s in doc['segments'] if '13812345678' in s['text'])
    start = segment['text'].index('13812345678')
    output = tmp_path / 'redacted.pdf'
    export_raster(doc, [{'segment_id':segment['id'], 'start':start, 'end':start+11,
                        'replacement':token}], [], output, tmp_path / 'masked', runtime)
    returning = analyze_raster(output, tmp_path / 'return', runtime, prefer_native=True)
    text = '\n'.join(s['text'] for s in returning['segments'])
    restored, edits, issues = restore_text(text, [entity])
    assert text.count(token) == 1
    assert len(edits) == 1 and not issues
    assert '13812345678' in restored

    # A returned PDF may contain image-only text alongside its reliable native layer.
    photo = Image.new('RGB', (950, 150), 'white')
    ImageDraw.Draw(photo).text((20, 20), '图片联系电话 13912345678', font=font, fill='black')
    pdfmetrics.registerFont(TTFont('ReturnFixture', str(runtime.font_path())))
    mixed = tmp_path / 'mixed-return.pdf'
    c = canvas.Canvas(str(mixed), pagesize=(500, 350))
    c.setFont('ReturnFixture', 14)
    c.drawString(30, 300, '联系电话：' + token)
    c.drawImage(ImageReader(photo), 20, 130, width=450, height=71)
    c.save()
    returned = analyze_raster(mixed, tmp_path / 'mixed-analysis', runtime, prefer_native=True)
    native = '\n'.join(s['text'] for s in returned['segments'] if s['location'].get('native'))
    ocr = '\n'.join(s['text'] for s in returned['segments'] if s['location'].get('ocr'))
    assert token in native
    assert '13912345678' in ocr

    rotated = tmp_path / 'rotated-return.pdf'
    writer = PdfWriter()
    writer.add_page(PdfReader(mixed).pages[0].rotate(90))
    writer.write(rotated)
    returned = analyze_raster(rotated, tmp_path / 'rotated-return', runtime, prefer_native=True)
    assert token in '\n'.join(s['text'] for s in returned['segments'] if s['location'].get('native'))


def test_return_pdf_reocr_keeps_same_line_image_text_between_native_runs(tmp_path, assets):
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.lib.utils import ImageReader

    class RecordingRuntime(Runtime):
        def __init__(self, root):
            super().__init__(root)
            self.records = []

        def ocr(self, image):
            result = super().ocr(image)
            self.records.append(result)
            return result

    runtime = RecordingRuntime(assets)
    font_path = runtime.font_path()
    pdfmetrics.registerFont(TTFont('SameLineFixture', str(font_path)))
    font = ImageFont.truetype(str(font_path), 48)
    image = Image.new('RGB', (330, 65), 'white')
    ImageDraw.Draw(image).text((0, 0), '13912345678', font=font, fill='black')
    source = tmp_path / 'same-line.pdf'
    c = canvas.Canvas(str(source), pagesize=(500, 150))
    c.setFont('SameLineFixture', 18)
    c.drawString(30, 80, '联系电话：')
    c.drawImage(ImageReader(image), 120, 73, width=124, height=25)
    c.drawString(250, 80, '以上为图片号码')
    c.save()
    doc = analyze_raster(source, tmp_path / 'same-line', runtime, prefer_native=True)
    assert len(runtime.records) == 2  # Full-page OCR then native-masked OCR.
    assert any('13912345678' in item['text'] for item in runtime.records[0])
    assert '13912345678' in ''.join(s['text'] for s in doc['segments'] if s['location'].get('ocr'))
    assert '联系电话：' in ''.join(s['text'] for s in doc['segments'] if s['location'].get('native'))


def test_match_uses_full_character_width_but_keeps_mixed_image_text():
    from local_redactor.raster import _matching_ocr_boxes

    # A compressed hidden layer ends with very narrow punctuation. The text
    # after the field label is only present in the pixels of the second row.
    cells = [[i*28, 10, i*28+28, 55] for i in range(5)]
    ink = cells[:-1] + [[117, 19, 121, 51]]
    row = {'text':'联系电话：', 'location':{'native_character_boxes':ink, 'native_match_boxes':cells}}
    box = [0, 10, 223, 55]
    assert _matching_ocr_boxes([{'text':'联系电话：','bbox':box}], [row]) == [box]
    assert not _matching_ocr_boxes([{'text':'联系电话：1234','bbox':box}], [row])


def test_return_pdf_second_ocr_failure_blocks_restoration(tmp_path, assets):
    source = tmp_path / 'native.pdf'
    c = canvas.Canvas(str(source))
    c.drawString(30, 700, 'Native text')
    c.save()

    class FailingSecondOCR(FixtureRuntime):
        def ocr(self, image):
            if self.calls:
                raise RedactorError('ocr_failed', 'OCR failed')
            return super().ocr(image)

    runtime = FailingSecondOCR(assets, [])
    with pytest.raises(RedactorError, match='OCR failed'):
        analyze_raster(source, tmp_path / 'analysis', runtime, prefer_native=True)


def test_packaged_selftest_pdf_with_offset_native_layer_restores_exactly(tmp_path, assets):
    from local_redactor.mapping import restore_text

    # Retained synthetic failed bundle self-test: source PNG was 1300x300,
    # Noto Sans SC 48 px, text at (40,80). Native glyphs were roughly 20 px
    # below the visible redrawn pixels. This fixture contains no customer data.
    source = Path(__file__).parent / 'fixtures' / 'returned-native-offset.pdf'
    runtime = Runtime(assets)
    document = analyze_raster(source, tmp_path / 'analysis', runtime, prefer_native=True)
    text = '\n'.join(s['text'] for s in document['segments'])
    token = '〔电话_48e764da05f9_0002〕'
    restored, edits, issues = restore_text(text, [{'token':token, 'original':'13812345678'}])
    assert not issues and len(edits) == 1
    assert restored == '联系电话：13812345678'
    assert not any(s['location'].get('ocr') for s in document['segments'])


def test_search_layer_tracks_visible_shrunk_text_geometry(tmp_path, assets):
    from local_redactor.raster import _native_segments
    from local_redactor.mapping import restore_text

    runtime = Runtime(assets)
    image = Image.new('RGB', (1300,300), 'white')
    font = ImageFont.truetype(str(runtime.font_path()),48)
    ImageDraw.Draw(image).text((40,80), '联系电话：13812345678', font=font, fill='black')
    source = tmp_path / 'selftest.png'
    image.save(source)
    analyzed = analyze_raster(source, tmp_path / 'analyzed', runtime)
    token = '〔电话_48e764da05f9_0002〕'
    seg = next(s for s in analyzed['segments'] if '13812345678' in s['text'])
    start = seg['text'].index('13812345678')
    target = tmp_path / 'redacted.pdf'
    export_raster(analyzed, [{'segment_id':seg['id'], 'start':start, 'end':start+11,
                             'replacement':token}], [], target, tmp_path / 'exported', runtime)
    pages = runtime.render_pdf(target, tmp_path / 'rendered', dpi=180)
    native = _native_segments(target,pages,include_rotated=True)
    with Image.open(pages[0]['path']) as rendered:
        visible = runtime.ocr(rendered)
    assert visible and native
    assert abs(min(s['location']['bbox'][1] for s in native)-min(s['bbox'][1] for s in visible)) <= 6
    assert abs(max(s['location']['bbox'][3] for s in native)-max(s['bbox'][3] for s in visible)) <= 6
    returning = analyze_raster(target, tmp_path / 'return', runtime, prefer_native=True)
    restored, edits, issues = restore_text('\n'.join(s['text'] for s in returning['segments']),
                                           [{'token':token,'original':'13812345678'}])
    assert not issues and len(edits)==1 and restored=='联系电话：13812345678'
