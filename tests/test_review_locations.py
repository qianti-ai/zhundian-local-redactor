"""Display coordinates use synthetic documents only and never change export data."""
import copy
import re
from contextlib import closing
from pathlib import Path

import pypdfium2 as pdfium
import pytest
from PIL import Image, ImageChops
from pypdf import PdfReader, PdfWriter
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

from local_redactor.review_locations import attach_word_preview_locations, finding_rects, page_selections


ROOT = Path(__file__).resolve().parents[1]
FONT = ROOT / 'resources/fonts/NotoSansSC-Regular.ttf'


def make_pdf(path, page_lines, font=FONT):
    name = 'review-' + str(abs(hash(str(font))))
    if name not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont(name, str(font)))
    pdf = canvas.Canvas(str(path), pagesize=(500, 400))
    for lines in page_lines:
        pdf.setFont(name, 20)
        for index, line in enumerate(lines):
            pdf.drawString(60, 320 - index * 42, line)
        pdf.showPage()
    pdf.save()
    return path


def render(path, folder):
    folder.mkdir()
    result = []
    with pdfium.PdfDocument(str(path)) as pdf:
        for index in range(len(pdf)):
            with closing(pdf[index]) as page, closing(page.render(scale=120 / 72)) as bitmap:
                image = bitmap.to_pil().convert('RGB')
                target = folder / f'{index}.png'
                image.save(target)
                result.append({'path': str(target), 'width': image.width, 'height': image.height})
    return result


def segment(text, ident='s1', part='word/document.xml'):
    return {'id': ident, 'text': text, 'location': {'part': part, 'paragraph': 0}}


def finding(source, word, *, last=False):
    start = source['text'].rindex(word) if last else source['text'].index(word)
    return {'segment_id': source['id'], 'start': start, 'end': start + len(word), 'original': word}


def table_row(*texts, row=0):
    cells = []
    for column, text in enumerate(texts):
        cell = segment(text, f'row{row}-cell{column}')
        cell['location'].update(table_cell=True, table_row=row, paragraph=column)
        cells.append(cell)
    return cells


def test_multi_cell_line_wraps_inside_a_cell_and_maps_drag_to_the_original(tmp_path):
    pdf = make_pdf(tmp_path / 'table.pdf', [['采购人 远澜虚构', '材料有限公司 代表 李四']])
    pages = render(pdf, tmp_path / 'pages')
    cells = table_row('采购人', '远澜虚构 材料有限公司', '代表', '李四')
    metadata = attach_word_preview_locations(pdf, pages, cells)
    assert metadata['preview_location_version'] == 2
    assert metadata['preview_location_status'] == 'complete'
    assert cells[1]['location']['preview_characters'][4] is None
    document = {'pages': pages, 'segments': cells}
    boxes = finding_rects(document, finding(cells[1], cells[1]['text']))
    assert len(boxes) == 2 and boxes[0]['bbox'][3] < boxes[1]['bbox'][1]
    for box in boxes:
        assert box['precision'] == 'exact'
    person = finding_rects(document, finding(cells[3], '李四'))[0]
    assert page_selections(document, 0, person['bbox']) == [
        {'segment_id': cells[3]['id'], 'start': 0, 'end': 2}]


def test_repeated_table_label_does_not_prevent_locating_unique_values(tmp_path):
    pdf = make_pdf(tmp_path / 'rows.pdf', [['联系人 张三', '联系人 王五']])
    pages = render(pdf, tmp_path / 'pages')
    cells = table_row('联系人', '张三') + table_row('联系人', '王五', row=1)
    metadata = attach_word_preview_locations(pdf, pages, cells)
    assert metadata['preview_located_segments'] == 2
    assert metadata['preview_location_issues'] == [
        {'segment_id': cells[i]['id'], 'reason': 'duplicate_source_paragraph'} for i in (0, 2)]
    assert cells[1]['location']['preview_characters'][0][2] < cells[3]['location']['preview_characters'][0][2]


@pytest.mark.parametrize(('lines', 'case'), [
    (['甲方 张三签字'], 'suffix'),
    (['合同甲方 张三'], 'prefix'),
    (['甲方张三'], 'no_gap'),
    (['甲方 张三'], 'another_row'),
    (['甲方 张三'], 'another_part'),
    (['甲方 张三'], 'ordinary_paragraph'),
    (['甲方 张三'], 'competing_source'),
    (['甲方 张三', '甲方 张三'], 'repeated_render'),
    (['甲方 张三', '张三'], 'standalone_and_joined'),
])
def test_table_match_rejects_partial_unrelated_and_ambiguous_lines(tmp_path, lines, case):
    pdf = make_pdf(tmp_path / 'mismatch.pdf', [lines])
    pages = render(pdf, tmp_path / 'pages')
    cells = table_row('甲方', '张三')
    if case == 'another_row':
        cells[1]['location']['table_row'] = 1
    if case == 'another_part':
        cells[1]['location']['part'] = 'word/header1.xml'
    if case == 'ordinary_paragraph':
        cells[0]['location'].pop('table_cell')
    if case == 'competing_source':
        cells.append(segment('甲方张三', 'body'))
    metadata = attach_word_preview_locations(pdf, pages, cells)
    reasons = {item['segment_id']: item['reason'] for item in metadata['preview_location_issues']}
    reason = ('ambiguous_rendered_paragraph' if len(lines) > 1 else 'unreliable_paragraph_boundary')
    assert reasons[cells[1]['id']] == reason
    assert cells[1]['location']['preview_characters'] == [None, None]


def test_unique_paragraph_ignores_only_whitespace_and_keeps_repeated_name_offsets(tmp_path):
    pdf = make_pdf(tmp_path / 'names.pdf', [['甲方张三与乙方张三订立合同。']])
    pages = render(pdf, tmp_path / 'pages')
    source = segment('甲方 张三 与乙方 张三 订立合同。')
    original_location = copy.deepcopy(source['location'])
    metadata = attach_word_preview_locations(pdf, pages, [source])
    assert metadata['preview_location_status'] == 'complete'
    positions = source['location']['preview_characters']
    assert len(positions) == len(source['text'])
    assert all(positions[i] is None for i, c in enumerate(source['text']) if c.isspace())
    document = {'pages': pages, 'segments': [source]}
    first = finding_rects(document, finding(source, '张三'))
    second = finding_rects(document, finding(source, '张三', last=True))
    assert first[0]['precision'] == second[0]['precision'] == 'exact'
    assert first[0]['bbox'][2] < second[0]['bbox'][0]
    assert {k: v for k, v in source['location'].items() if k != 'preview_characters'} == original_location


def test_whole_paragraph_can_wrap_across_lines_and_pages(tmp_path):
    parts = ['甲方张三签订合同', '乙方李四承担义务', '履行期限由双方另行协商']
    pdf = make_pdf(tmp_path / 'wrapped.pdf', [parts[:2], parts[2:]])
    pages = render(pdf, tmp_path / 'pages')
    source = segment(''.join(parts))
    metadata = attach_word_preview_locations(pdf, pages, [source])
    assert metadata['preview_location_status'] == 'complete'
    selected = finding(source, parts[1][-2:] + parts[2][:2])
    rectangles = finding_rects({'pages': pages, 'segments': [source]}, selected)
    assert [rect['page'] for rect in rectangles] == [0, 1]
    full = finding_rects({'pages': pages, 'segments': [source]}, finding(source, source['text']))
    assert len(full) == 3  # No box spans the blank gap between rendered lines.


def test_duplicate_source_paragraphs_are_not_assigned_by_order(tmp_path):
    text = '重复的虚构合同正文'
    pdf = make_pdf(tmp_path / 'duplicate.pdf', [[text, text]])
    pages = render(pdf, tmp_path / 'pages')
    sources = [segment(text, 'a'), segment(text, 'b')]
    metadata = attach_word_preview_locations(pdf, pages, sources)
    assert metadata['preview_location_status'] == 'unavailable'
    assert {i['reason'] for i in metadata['preview_location_issues']} == {'duplicate_source_paragraph'}
    assert all(all(p is None for p in s['location']['preview_characters']) for s in sources)


def test_repeated_header_is_explicitly_unmapped(tmp_path):
    text = '重复的虚构页眉'
    pdf = make_pdf(tmp_path / 'header.pdf', [[text, '第一页材料'], [text, '第二页材料']])
    pages = render(pdf, tmp_path / 'pages')
    source = segment(text, part='word/header1.xml')
    metadata = attach_word_preview_locations(pdf, pages, [source])
    assert metadata['preview_location_issues'][0]['reason'] == 'ambiguous_rendered_paragraph'
    assert all(p is None for p in source['location']['preview_characters'])


@pytest.mark.parametrize(('source_text', 'reason'), [
    ('张三', 'unreliable_paragraph_boundary'),
    ('甲方李四签字', 'text_not_found'),
    ('甲方张三签字。', 'text_not_found'),
])
def test_substrings_fields_and_changed_text_do_not_guess_locations(tmp_path, source_text, reason):
    pdf = make_pdf(tmp_path / 'mismatch.pdf', [['甲方张三签字']])
    pages = render(pdf, tmp_path / 'pages')
    source = segment(source_text)
    metadata = attach_word_preview_locations(pdf, pages, [source])
    assert metadata['preview_location_issues'][0]['reason'] == reason
    assert finding_rects({'pages': pages, 'segments': [source]}, finding(source, source_text)) == []
    assert source_text not in str(metadata)


def test_unavailable_pdf_preserves_plain_text_and_never_raises(tmp_path):
    source = segment('虚构材料原文')
    source['location']['preview_characters'] = [[0, 1, 2, 3, 4]] * len(source['text'])
    metadata = attach_word_preview_locations(tmp_path / 'missing.pdf', [], [source])
    assert metadata['preview_location_status'] == 'unavailable'
    assert metadata['preview_location_issues'][0]['reason'] == 'pdf_preview_unavailable'
    assert source['text'] == '虚构材料原文'
    assert all(p is None for p in source['location']['preview_characters'])


@pytest.mark.parametrize('rotation', [0, 90, 180, 270])
def test_cropped_rotated_pdf_coordinates_match_actual_rendered_ink(tmp_path, rotation):
    original = make_pdf(tmp_path / 'original.pdf', [['甲方张三签字']])
    reader = PdfReader(original)
    page = reader.pages[0]
    page.cropbox.lower_left = (30, 80)
    page.cropbox.upper_right = (440, 380)
    page.rotate(rotation)
    writer = PdfWriter()
    writer.add_page(page)
    pdf = tmp_path / 'cropped.pdf'
    writer.write(pdf)
    pages = render(pdf, tmp_path / 'pages')
    source = segment('甲方张三签字')
    metadata = attach_word_preview_locations(pdf, pages, [source])
    assert metadata['preview_location_status'] == 'complete'
    positions = source['location']['preview_characters']
    box = [min(p[1] for p in positions), min(p[2] for p in positions),
           max(p[3] for p in positions), max(p[4] for p in positions)]
    with Image.open(pages[0]['path']) as image:
        ink = ImageChops.invert(image.convert('RGB')).getbbox()
    assert all(abs(a - b) <= 4 for a, b in zip(box, ink))


def test_pdf_utf16_emoji_counts_as_one_python_character(tmp_path):
    font = Path('C:/Windows/Fonts/seguiemj.ttf')
    if not font.is_file():
        pytest.skip('Windows emoji font fixture unavailable')
    text = 'A😀BC'
    original = make_pdf(tmp_path / 'emoji-original.pdf', [[text]], font=font)
    reader = PdfReader(original)
    # ReportLab writes supplementary CMap targets as five hex digits; correct
    # this synthetic fixture to valid UTF-16BE rather than testing a broken PDF.
    for font_ref in reader.pages[0]['/Resources']['/Font'].values():
        font_object = font_ref.get_object()
        if '/ToUnicode' not in font_object:
            continue
        stream = font_object['/ToUnicode'].get_object()
        stream.set_data(re.sub(rb'<([0-9A-Fa-f]{5,6})>',
                              lambda m: b'<' + chr(int(m[1], 16)).encode('utf-16-be').hex().upper().encode() + b'>',
                              stream.get_data()))
    writer = PdfWriter()
    writer.append(reader)
    pdf = tmp_path / 'emoji.pdf'
    writer.write(pdf)
    pages = render(pdf, tmp_path / 'pages')
    source = segment(text)
    metadata = attach_word_preview_locations(pdf, pages, [source])
    assert metadata['preview_location_status'] == 'complete'
    positions = source['location']['preview_characters']
    assert len(positions) == len(text) == 4
    assert all(position is not None for position in positions)
    rectangle = finding_rects({'pages': pages, 'segments': [source]}, finding(source, 'BC'))[0]
    assert rectangle['bbox'][0] == positions[2][1]
    assert rectangle['bbox'][2] == positions[3][3]


def test_native_character_boxes_are_exact_and_offsets_include_emoji():
    source = {'id': 's', 'text': '😀张三与张三', 'location': {'page': 0, 'native': True,
              'bbox': [0, 0, 120, 20], 'native_character_boxes': [[i * 20, 0, (i + 1) * 20, 20] for i in range(6)]}}
    document = {'pages': [{}], 'segments': [source]}
    assert finding_rects(document, finding(source, '张三', last=True)) == [
        {'page': 0, 'bbox': [80, 0, 120, 20], 'precision': 'exact'}]


def test_ocr_estimate_maps_office_media_page_and_never_changes_redaction_bbox():
    source = {'id': 's', 'text': '电话13812345678', 'location': {'media': 'word/media/image1.png', 'bbox': [20, 10, 220, 40]}}
    document = {'pages': [{'path': 'rendered-word-page.png'}, {'media': 'word/media/image1.png'}], 'segments': [source]}
    before = copy.deepcopy(document)
    rectangles = finding_rects(document, finding(source, '13812345678'))
    assert rectangles[0]['page'] == 1
    assert rectangles[0]['precision'] == 'ocr_estimate'
    assert rectangles[0]['bbox'] == pytest.approx([20 + 200 * 4 / 15, 10, 220, 40])
    assert document == before


def test_ocr_estimate_retains_crlf_offsets_and_distinguishes_lines():
    source = {'id': 's', 'text': 'A张三\r\nB李四', 'location': {'page': 0, 'ocr': True, 'bbox': [0, 0, 100, 40]}}
    assert finding_rects({'pages': [{}], 'segments': [source]}, finding(source, '李四')) == [
        {'page': 0, 'bbox': [20, 20, 100, 40], 'precision': 'ocr_estimate'}]


def test_tall_single_line_ocr_falls_back_without_guessing_horizontal_positions():
    source = {'id': 's', 'text': '甲方张三', 'location': {'page': 0, 'ocr': True, 'bbox': [10, 20, 30, 140]}}
    document = {'pages': [{}], 'segments': [source]}
    before = copy.deepcopy(document)
    assert finding_rects(document, finding(source, '张三')) == []
    assert document == before


def test_stale_findings_excel_and_invalid_pages_have_no_page_rectangle():
    source = {'id': 's', 'text': '张三', 'location': {'page': 0, 'bbox': [0, 0, 100, 30]}}
    document = {'pages': [{}], 'segments': [source]}
    stale = {'segment_id': 's', 'start': 0, 'end': 2, 'original': '李四'}
    assert finding_rects(document, stale) == []
    source['location']['sheet'] = '虚构台账'
    assert finding_rects(document, finding(source, '张三')) == []
    del source['location']['sheet']
    source['location']['page'] = 3
    assert finding_rects(document, finding(source, '张三')) == []


def test_real_docx_split_runs_match_libreoffice_pdf(tmp_path):
    from docx import Document
    from docx.oxml.ns import qn
    from local_redactor.office import analyze_office
    from local_redactor.runtime import Runtime

    runtime = Runtime(ROOT / 'resources')
    source = tmp_path / 'synthetic.docx'
    document = Document()
    paragraph = document.add_paragraph()
    for value in ('甲方', '张', '三', '与代理人张三签订虚构合同。'):
        run = paragraph.add_run(value)
        run.font.name = 'Microsoft YaHei'
        run._element.get_or_add_rPr().rFonts.set(qn('w:eastAsia'), 'Microsoft YaHei')
        run.bold = value == '张'
    document.save(source)
    analysis = analyze_office(source, tmp_path / 'analysis', runtime)
    pdf = runtime.convert_office(source, tmp_path / 'converted', 'pdf')
    pages = runtime.render_pdf(pdf, tmp_path / 'pages', dpi=120)
    metadata = attach_word_preview_locations(pdf, pages, analysis['segments'])
    assert metadata['preview_location_status'] == 'complete'
    body = next(s for s in analysis['segments'] if '张三' in s['text'])
    review = {'pages': pages, 'segments': analysis['segments']}
    first, second = finding_rects(review, finding(body, '张三')), finding_rects(review, finding(body, '张三', last=True))
    assert first and second and first != second
    assert all(r['precision'] == 'exact' for r in first + second)


def test_real_docx_side_by_side_cells_map_each_name_to_its_own_column(tmp_path):
    from docx import Document
    from docx.oxml.ns import qn
    from local_redactor.office import analyze_office
    from local_redactor.runtime import Runtime

    runtime = Runtime(ROOT / 'resources')
    source = tmp_path / 'table.docx'
    document = Document()
    table = document.add_table(rows=2, cols=2)
    names = ['甲方星屿虚构材料有限公司', '乙方远澜虚构设备有限公司', '代表张三', '代表李四']
    for index, text in enumerate(names):
        cell = table.cell(*divmod(index, 2))
        run = cell.paragraphs[0].add_run(text)
        run.font.name = 'Microsoft YaHei'
        run._element.get_or_add_rPr().rFonts.set(qn('w:eastAsia'), 'Microsoft YaHei')
    document.save(source)
    cells = analyze_office(source, tmp_path / 'analysis', runtime)['segments']
    assert all(s['location']['table_cell'] for s in cells)
    rows = [s['location']['table_row'] for s in cells]
    assert rows[0] == rows[1] != rows[2] == rows[3]
    pdf = runtime.convert_office(source, tmp_path / 'converted', 'pdf')
    pages = runtime.render_pdf(pdf, tmp_path / 'pages', dpi=120)
    metadata = attach_word_preview_locations(pdf, pages, cells)
    assert metadata['preview_location_status'] == 'complete'
    review = {'pages': pages, 'segments': cells}
    boxes = [finding_rects(review, finding(cell, name))[0]['bbox'] for cell, name in zip(cells, names)]
    assert boxes[0][2] < boxes[1][0] and boxes[2][2] < boxes[3][0]
    assert boxes[0][3] < boxes[2][1] and boxes[1][3] < boxes[3][1]


@pytest.mark.parametrize("page_number,y,success",[('2',92,True),('7',92,False),('2',48,False)])
def test_cross_page_wrapping_only_ignores_verified_margin_numbers(monkeypatch,page_number,y,success):
    import local_redactor.review_locations as geom
    pages=[dict(width=100,height=100)]*2
    raw='虚构'+page_number+'示例'
    positions=[[0,13,75,21,85],[0,22,75,31,85],[1,47,y,52,y+5],[1,10,12,18,18],[1,19,12,27,18]]
    monkeypatch.setattr(geom,'_pdf_characters',lambda *a,**kw:(raw,positions,{0,2,3},{2,3,5}))
    s=segment('虚构示例')
    doc=dict(segments=[s],pages=pages)
    geom.attach_word_preview_locations(None,pages,[s])
    boxes=finding_rects(doc,finding(s,s['text']))
    assert bool(boxes)==success
    if success:
        assert [b['page'] for b in boxes]==[0,1]
        assert positions[2] not in s['location']['preview_characters']
        assert not page_selections(doc,1,[40,91,56,99])


def test_strict_underscore_bounds_round_to_less_than_one_pixel(tmp_path):
    path=tmp_path/'thin.pdf'
    c=canvas.Canvas(str(path),pagesize=(300,300))
    c.setFont('Helvetica',7)
    c.drawString(30,249.2,'Test_code_01')
    c.save()
    pages=render(path,tmp_path/'rendered')
    s=segment('Test_code_01')
    metadata=attach_word_preview_locations(path,pages,[s])
    assert metadata['preview_location_status']=='complete'
    locations=s['location']['preview_characters']
    for index in (4,9):
        assert locations[index][4]>locations[index][2]
        assert locations[index][1]>=locations[index-1][1]
        assert locations[index][3]<=locations[index+1][3]
