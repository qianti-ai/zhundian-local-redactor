import io
import zipfile
from pathlib import Path

import pytest
from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from lxml import etree as ET
from openpyxl import Workbook, load_workbook
from openpyxl.comments import Comment
from openpyxl.drawing.image import Image as XLImage
from PIL import Image

from local_redactor.office import analyze_office, export_office, office_text, _span_replace, W
from local_redactor.errors import RedactorError


class Runtime:
    def ocr(self, image):
        return []

    def convert_office(self, source, output_dir, extension='pdf', password=None):
        return source

    def render_pdf(self, path, output_dir, dpi=120):
        return []

    def font_path(self):
        return Path(__file__).resolve().parents[1] / 'resources/fonts/NotoSansSC-Regular.ttf'


def edit_all(document, original, token):
    edits = []
    for s in document['segments']:
        start = 0
        while (pos := s['text'].find(original, start)) >= 0:
            edits.append({'segment_id':s['id'], 'start':pos, 'end':pos+len(original), 'replacement':token})
            start = pos+len(original)
    return edits


def replace_zip(path, changes):
    with zipfile.ZipFile(path) as z:
        parts = {n:z.read(n) for n in z.namelist()}
    parts.update(changes)
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as z:
        for n,b in parts.items():
            z.writestr(n,b)


def add_revision(paragraph, text, kind='del'):
    change = OxmlElement('w:'+kind)
    change.set(qn('w:id'), '1')
    change.set(qn('w:author'), '张三')
    change.set(qn('w:date'), '2026-01-01T00:00:00Z')
    run = OxmlElement('w:r')
    t = OxmlElement('w:delText' if kind == 'del' else 'w:t')
    t.text = text
    run.append(t)
    change.append(run)
    paragraph._p.append(change)


def test_docx_cross_run_header_deleted_and_properties(tmp_path):
    source = tmp_path/'source.docx'
    d = Document()
    p = d.add_paragraph('原告：')
    p.add_run('张').bold = True
    p.add_run('三')
    d.sections[0].header.paragraphs[0].text = '张三的合同'
    d.sections[0].footer.paragraphs[0].text = '联系电话 13812345678'
    d.core_properties.author = '张三'
    add_revision(p, '已删除的张三')
    add_revision(p, ' 新增张三', 'ins')
    d.add_comment(p.runs[0], text='张三的旧批注', author='张三', initials='张')
    d.save(source)
    runtime = Runtime()
    doc = analyze_office(source, tmp_path/'work', runtime)
    edits = edit_all(doc,'张三','〔人物_A12_001〕') + edit_all(doc,'13812345678','〔电话_A12_001〕')
    output = tmp_path/'masked.docx'
    export_office(doc, edits, [], output, tmp_path, runtime)
    extracted = '\n'.join(office_text(output))
    assert '张三' not in extracted
    assert '13812345678' not in extracted
    assert '〔人物_A12_001〕' in Document(output).paragraphs[0].text
    assert next(r for r in Document(output).paragraphs[0].runs if '〔人物_A12_001〕' in r.text).bold
    with zipfile.ZipFile(output) as z:
        xml = z.read('word/document.xml')
        assert b'<w:del ' not in xml
        assert b'<w:ins ' not in xml
        assert not any(n.startswith('word/comments') for n in z.namelist())
    assert source.read_bytes() != output.read_bytes()


def test_return_docx_preserves_revisions_and_comments(tmp_path):
    src = tmp_path/'reply.docx'
    d = Document()
    p = d.add_paragraph('原告〔人物_A12_001〕')
    add_revision(p, '旧〔人物_A12_001〕')
    add_revision(p, '新〔人物_A12_001〕', 'ins')
    d.add_comment(p.runs[0], text='请核对〔人物_A12_001〕', author='AI')
    d.save(src)
    doc = analyze_office(src, tmp_path/'work', Runtime(), restoring=True)
    output = tmp_path/'restored.docx'
    export_office(doc, edit_all(doc,'〔人物_A12_001〕','张三'), [], output, tmp_path, Runtime(), restoring=True)
    with zipfile.ZipFile(output) as z:
        xml = z.read('word/document.xml').decode()
        comments = z.read('word/comments.xml').decode()
        assert '<w:del ' in xml and '<w:ins ' in xml
        assert '旧张三' in xml and '新张三' in xml
        assert '请核对张三' in comments
        assert '〔人物_A12_001〕' not in '\n'.join(office_text(output))


def test_docx_nested_textbox_only_owns_its_text(tmp_path):
    d = Document()
    p = d.add_paragraph('外部张三')
    outer = OxmlElement('w:txbxContent')
    inner = OxmlElement('w:p')
    r = OxmlElement('w:r')
    t = OxmlElement('w:t')
    t.text = '内部李四'
    r.append(t)
    inner.append(r)
    outer.append(inner)
    p._p.append(outer)
    src = tmp_path/'textboxes.docx'
    d.save(src)
    doc = analyze_office(src,tmp_path/'work',Runtime())
    texts = [s['text'] for s in doc['segments']]
    assert '外部张三' in texts and '内部李四' in texts
    assert '外部张三内部李四' not in texts


def test_office_package_scan_counts_one_intentionally_retained_occurrence_once(tmp_path):
    source = tmp_path / 'three-occurrences.docx'
    document = Document()
    document.add_paragraph('张三审阅合同，张三确认主体，张三签署。')
    document.save(source)
    analysis = analyze_office(source, tmp_path / 'analysis', Runtime())
    output = tmp_path / 'one-retained.docx'
    edits = edit_all(analysis, '张三', '〔人物_TEST_001〕')
    assert len(edits) == 3
    export_office(analysis, edits[1:], [], output, tmp_path / 'export', Runtime())
    assert Document(output).paragraphs[0].text.count('张三') == 1
    assert '\n'.join(office_text(output)).count('张三') == 1
    assert '\n'.join(office_text(output, include_metadata=False)).count('张三') == 1


def test_office_package_scan_still_detects_cross_run_words_once(tmp_path):
    source = tmp_path / 'cross-run-scan.docx'
    document = Document()
    paragraph = document.add_paragraph('原告')
    paragraph.add_run('张').bold = True
    paragraph.add_run('三')
    paragraph.add_run('请求履行合同。')
    header = document.sections[0].header.paragraphs[0]
    header.add_run('李')
    header.add_run('四').italic = True
    document.save(source)
    texts = office_text(source)
    assert '原告张三请求履行合同。' in texts
    assert '\n'.join(texts).count('张三') == 1
    assert '\n'.join(texts).count('李四') == 1


def test_office_package_scan_nested_textbox_paragraphs_are_not_counted_again(tmp_path):
    source = tmp_path / 'nested-scan.docx'
    document = Document()
    paragraph = document.add_paragraph('外部张三')
    parent = paragraph._p
    for value in ('内部李四', '深层王五'):
        content = OxmlElement('w:txbxContent')
        nested = OxmlElement('w:p')
        run = OxmlElement('w:r')
        text = OxmlElement('w:t')
        text.text = value
        run.append(text)
        nested.append(run)
        content.append(nested)
        parent.append(content)
        parent = nested
    document.save(source)
    texts = office_text(source)
    assert all(value in texts for value in ('外部张三', '内部李四', '深层王五'))
    combined = '\n'.join(texts)
    assert all(combined.count(value) == 1 for value in ('张三', '李四', '王五'))
    assert '外部张三内部李四' not in combined


def test_office_package_scan_keeps_additional_metadata_and_hidden_residuals(tmp_path):
    source = tmp_path / 'hidden-residuals.docx'
    document = Document()
    paragraph = document.add_paragraph('公开保留张三')
    paragraph.add_run('隐藏张三').font.hidden = True
    paragraph._p.set(qn('w:custom'), '张三属性')
    run = OxmlElement('w:r')
    instruction = OxmlElement('w:instrText')
    instruction.text = '张三域指令'
    run.append(instruction)
    paragraph._p.append(run)
    document.core_properties.author = '张三'
    document.save(source)
    texts = office_text(source)
    assert '公开保留张三隐藏张三' in texts
    assert '张三属性' in texts and '张三域指令' in texts
    # One retained body occurrence cannot exempt extra hidden/metadata copies.
    assert '\n'.join(texts).count('张三') == 5


def test_static_excel_hidden_numeric_formula_comments_and_no_formula_injection(tmp_path):
    source = tmp_path/'source.xlsx'
    wb = Workbook()
    ws = wb.active
    ws.title = '张三台账'
    ws['A1'] = '姓名'
    ws['A2'] = '张三'
    ws['B2'] = 13812345678
    ws['A2'].comment = Comment('张三备注', '张三')
    ws['C2'] = '=1+2'
    ws['D2'] = '=danger'
    ws['D2'].data_type = 's'
    ws.merge_cells('A4:C4')
    ws['A4'] = '合同'
    hidden = wb.create_sheet('隐藏')
    hidden.sheet_state = 'veryHidden'
    hidden['A1'] = '张三'
    wb.properties.creator = '张三'
    wb.save(source)
    with zipfile.ZipFile(source) as z:
        xml = z.read('xl/worksheets/sheet1.xml')
    xml = xml.replace(b'<f>1+2</f><v></v>',b'<f>1+2</f><v>3</v>')
    replace_zip(source, {'xl/worksheets/sheet1.xml':xml})
    doc = analyze_office(source,tmp_path/'work',Runtime())
    assert not any(i['blocking'] for i in doc['issues'])
    output = tmp_path/'safe.xlsx'
    edits = edit_all(doc,'张三','〔人物_A12_001〕') + edit_all(doc,'13812345678','〔电话_A12_001〕')
    export_office(doc,edits,[],output,tmp_path,Runtime())
    result = load_workbook(output)
    assert result.worksheets[0]['C2'].value == 3
    assert result.worksheets[0]['D2'].data_type == 's'
    assert result.worksheets[0]['A2'].comment is None
    assert result.worksheets[0]['B2'].value == '〔电话_A12_001〕'
    assert result['隐藏']['A1'].value == '〔人物_A12_001〕'
    assert result['隐藏'].sheet_state == 'veryHidden'
    assert 'A4:C4' in {str(x) for x in result.worksheets[0].merged_cells.ranges}
    assert '张三' not in '\n'.join(office_text(output))
    assert all(c.data_type != 'f' for s in result for row in s for c in row)


def test_excel_missing_formula_cache_blocks(tmp_path):
    source = tmp_path/'source.xlsx'
    wb = Workbook()
    wb.active['A1'] = '=1+2'
    wb.save(source)
    doc = analyze_office(source,tmp_path/'work',Runtime())
    assert any(i['code'] == 'formula_cache_missing' and i['blocking'] for i in doc['issues'])
    with pytest.raises(RedactorError, match='阻止导出'):
        export_office(doc,[],[],tmp_path/'out.xlsx',tmp_path,Runtime())


def test_unsupported_embedding_fails_closed(tmp_path):
    source = tmp_path/'source.docx'
    Document().save(source)
    replace_zip(source,{'word/embeddings/oleObject1.bin':b'private data'})
    doc = analyze_office(source,tmp_path/'work',Runtime())
    assert any(i['code'] == 'embedded_object' for i in doc['issues'])
    with pytest.raises(RedactorError):
        export_office(doc,[],[],tmp_path/'out.docx',tmp_path,Runtime())


def test_source_version_changed_blocks(tmp_path):
    source = tmp_path/'source.docx'
    Document().save(source)
    doc = analyze_office(source,tmp_path/'work',Runtime())
    d = Document(source)
    d.add_paragraph('changed')
    d.save(source)
    with pytest.raises(RedactorError,match='改变'):
        export_office(doc,[],[],tmp_path/'out.docx',tmp_path,Runtime())


def test_docx_external_link_and_field_instructions_removed(tmp_path):
    source = tmp_path/'source.docx'
    d = Document()
    p = d.add_paragraph('公开文字')
    field = OxmlElement('w:fldSimple')
    field.set(qn('w:instr'), 'HYPERLINK "https://private.example/张三"')
    r = OxmlElement('w:r')
    t = OxmlElement('w:t')
    t.text = '公开结果'
    r.append(t)
    field.append(r)
    p._p.append(field)
    d.save(source)
    doc = analyze_office(source,tmp_path/'work',Runtime())
    output = tmp_path/'safe.docx'
    export_office(doc,[],[],output,tmp_path,Runtime())
    assert 'private.example' not in '\n'.join(office_text(output))
    assert '公开结果' in Document(output).paragraphs[0].text


def test_media_rectangles_rewrite_pixels_not_overlay(tmp_path):
    image_path = tmp_path/'source.png'
    im = Image.new('RGB',(100,80),'red')
    im.save(image_path)
    d = Document()
    d.add_picture(str(image_path))
    source = tmp_path/'source.docx'
    d.save(source)
    doc = analyze_office(source,tmp_path/'work',Runtime())
    name = doc['metadata']['media'][0]['media']
    output = tmp_path/'safe.docx'
    export_office(doc,[],[{'media':name,'bbox':[0,0,50,50]}],output,tmp_path,Runtime())
    with zipfile.ZipFile(output) as z:
        result = Image.open(io.BytesIO(z.read(name)))
        assert result.getpixel((20,20)) == (0,0,0)
        assert result.getpixel((70,60)) == (255,0,0)


def test_excel_image_preserved_after_safe_reencoding(tmp_path):
    image_path = tmp_path/'image.png'
    Image.new('RGB',(40,40),'red').save(image_path)
    source = tmp_path/'image.xlsx'
    wb = Workbook()
    wb.active.add_image(XLImage(str(image_path)),'B2')
    wb.save(source)
    doc = analyze_office(source,tmp_path/'work',Runtime())
    name = doc['metadata']['media'][0]['media']
    output = tmp_path/'safe.xlsx'
    export_office(doc,[],[{'media':name,'bbox':[0,0,20,20]}],output,tmp_path,Runtime())
    with zipfile.ZipFile(output) as z:
        media = [n for n in z.namelist() if n.startswith('xl/media/')]
        assert len(media) == 1
        result = Image.open(io.BytesIO(z.read(media[0])))
        assert result.getpixel((10,10)) == (0,0,0)


def test_cross_run_multi_replacements_are_simultaneous():
    root = ET.fromstring(f'<w:p xmlns:w="{W}"><w:r><w:t>张</w:t></w:r><w:r><w:t>三和李四及张三</w:t></w:r></w:p>')
    nodes = list(root.iter(f'{{{W}}}t'))
    _span_replace(nodes,[{'start':0,'end':2,'replacement':'李四'},{'start':3,'end':5,'replacement':'甲'},{'start':6,'end':8,'replacement':'乙'}])
    assert ''.join(n.text or '' for n in nodes) == '李四和甲及乙'


def test_dtd_rejected(tmp_path):
    source = tmp_path/'source.docx'
    Document().save(source)
    replace_zip(source,{'word/document.xml':b'<!DOCTYPE a [<!ENTITY x SYSTEM "file:///secret">]><a>&x;</a>'})
    with pytest.raises(RedactorError,match='XML'):
        analyze_office(source,tmp_path/'work',Runtime())


def test_custom_style_names_do_not_leak_and_formatting_survives(tmp_path):
    from docx.enum.style import WD_STYLE_TYPE
    d = Document()
    style = d.styles.add_style('张三专用样式', WD_STYLE_TYPE.PARAGRAPH)
    style.font.bold = True
    d.add_paragraph('公开正文',style=style)
    source = tmp_path/'style.docx'
    d.save(source)
    doc = analyze_office(source,tmp_path/'work',Runtime())
    output = tmp_path/'safe.docx'
    export_office(doc,[],[],output,tmp_path,Runtime())
    assert '张三' not in '\n'.join(office_text(output))
    restored = Document(output)
    assert restored.paragraphs[0].style.font.bold


def test_external_image_relationship_is_blocked(tmp_path):
    source = tmp_path/'external.docx'
    Document().save(source)
    rel = b'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId99" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="https://example.invalid/private.png" TargetMode="External"/></Relationships>'
    replace_zip(source,{'word/_rels/document.xml.rels':rel})
    doc = analyze_office(source,tmp_path/'work',Runtime())
    assert any(i['code'] == 'linked_object' and i['blocking'] for i in doc['issues'])


def test_password_encrypted_ooxml_requires_password(tmp_path):
    import msoffcrypto
    source = tmp_path/'plain.docx'
    d = Document()
    d.add_paragraph('原告张三')
    d.save(source)
    locked = tmp_path/'locked.docx'
    with source.open('rb') as stream, locked.open('wb') as output:
        msoffcrypto.OfficeFile(stream).encrypt('test-local-password', output)
    with pytest.raises(RedactorError) as error:
        analyze_office(locked,tmp_path/'no-password',Runtime())
    assert error.value.code == 'password_required'
    with pytest.raises(RedactorError) as error:
        analyze_office(locked,tmp_path/'bad-password',Runtime(),'wrong')
    assert error.value.code == 'password_invalid'
    doc = analyze_office(locked,tmp_path/'good-password',Runtime(),'test-local-password')
    assert any(s['text'] == '原告张三' for s in doc['segments'])
    assert zipfile.is_zipfile(doc['source_path'])


def test_deleted_table_row_is_not_retained(tmp_path):
    source = tmp_path/'table.docx'
    d = Document()
    table = d.add_table(rows=2, cols=1)
    table.cell(0,0).text = '当前内容'
    table.cell(1,0).text = '已删除的旧内容'
    props = table.rows[1]._tr.get_or_add_trPr()
    props.append(OxmlElement('w:del'))
    d.save(source)
    doc = analyze_office(source,tmp_path/'work',Runtime())
    output = tmp_path/'safe.docx'
    export_office(doc,[],[],output,tmp_path,Runtime())
    assert '已删除的旧内容' not in '\n'.join(office_text(output))
    assert len(Document(output).tables[0].rows) == 1


def test_outbound_revision_acceptance_precedes_review_offsets(tmp_path):
    d = Document()
    p = d.add_paragraph('原告张')
    add_revision(p, '三')
    add_revision(p, '四', 'ins')
    p.add_run('联系电话13812345678')
    d.add_comment(p.runs[0], text='旧批注张三', author='旧作者')
    source = tmp_path/'revision.docx'
    d.save(source)
    doc = analyze_office(source, tmp_path/'work', Runtime())
    assert '原告张四联系电话13812345678' in [s['text'] for s in doc['segments']]
    assert not any('张三' in s['text'] or s['id'].startswith('word/comments') for s in doc['segments'])
    output = tmp_path/'safe.docx'
    edits = edit_all(doc, '张四', '〔人物_AB_001〕') + edit_all(doc, '13812345678', '〔电话_AB_001〕')
    export_office(doc, edits, [], output, tmp_path, Runtime())
    assert Document(output).paragraphs[0].text == '原告〔人物_AB_001〕联系电话〔电话_AB_001〕'
    with pytest.raises(RedactorError) as error:
        export_office(doc, [], [], tmp_path/'wrong-mode.docx', tmp_path, Runtime(), restoring=True)
    assert error.value.code == 'office_mode'


def test_excel_scalar_amount_restore_and_identifier_strings(tmp_path):
    source = tmp_path/'original.xlsx'
    book = Workbook()
    sheet = book.active
    sheet['A1'], sheet['B1'], sheet['C1'] = 1000, 123.45, 13812345678
    sheet['D1'] = '金额123.45'
    book.save(source)
    doc = analyze_office(source, tmp_path/'work', Runtime())
    by_cell = {s['location']['cell']:s for s in doc['segments'] if s['location'].get('cell')}
    assert by_cell['A1']['location']['scalar_type'] == 'int'
    assert by_cell['B1']['location']['scalar_type'] == 'float'
    outbound = tmp_path/'masked.xlsx'
    edits = edit_all(doc, '1000', '〔金额_AB_001〕') + edit_all(doc, '123.45', '〔金额_AB_002〕') + edit_all(doc, '13812345678', '〔电话_AB_003〕')
    export_office(doc, edits, [], outbound, tmp_path, Runtime())
    reply = analyze_office(outbound, tmp_path/'reply', Runtime(), restoring=True)
    edits = []
    for token, original, scalar in [('〔金额_AB_001〕', '1000', 'int'), ('〔金额_AB_002〕', '123.45', 'float'), ('〔电话_AB_003〕', '13812345678', 'int')]:
        edits.extend({**e, 'scalar_type':scalar} for e in edit_all(reply, token, original))
    restored = tmp_path/'restored.xlsx'
    export_office(reply, edits, [], restored, tmp_path, Runtime(), restoring=True)
    sheet = load_workbook(restored).active
    assert sheet['A1'].value == 1000 and sheet['A1'].data_type == 'n'
    assert sheet['B1'].value == 123.45 and sheet['B1'].data_type == 'n'
    assert sheet['C1'].value == '13812345678' and sheet['C1'].data_type == 's'
    assert sheet['D1'].value == '金额123.45' and sheet['D1'].data_type == 's'


def test_excel_original_image_metadata_is_not_copied(tmp_path):
    image = tmp_path/'source.png'
    Image.new('RGB', (30, 20), 'red').save(image)
    book = Workbook()
    book.active.add_image(XLImage(str(image)), 'C4')
    source = tmp_path/'drawing.xlsx'
    book.save(source)
    with zipfile.ZipFile(source) as z:
        xml = z.read('xl/drawings/drawing1.xml')
    root = ET.fromstring(xml)
    props = next(n for n in root.iter() if ET.QName(n).localname == 'cNvPr')
    props.set('name', '张三私有图片')
    props.set('descr', '13812345678')
    replace_zip(source, {'xl/drawings/drawing1.xml':ET.tostring(root)})
    doc = analyze_office(source, tmp_path/'work', Runtime())
    output = tmp_path/'clean.xlsx'
    export_office(doc, [], [], output, tmp_path, Runtime())
    extracted = '\n'.join(office_text(output))
    assert '张三' not in extracted and '13812345678' not in extracted
    image = load_workbook(output).active._images[0]
    assert image.anchor._from.col == 2 and image.anchor._from.row == 3


def test_deleted_revision_image_has_no_recoverable_zip_payload(tmp_path):
    image = tmp_path/'old.png'
    Image.new('RGB', (20, 20), 'red').save(image)
    d = Document()
    d.add_paragraph('当前公开正文')
    p = d.add_paragraph()
    run = p.add_run()
    run.add_picture(str(image))
    deletion = OxmlElement('w:del')
    deletion.set(qn('w:id'), '77')
    p._p.remove(run._r)
    deletion.append(run._r)
    p._p.append(deletion)
    source = tmp_path/'deleted-picture.docx'
    d.save(source)
    doc = analyze_office(source, tmp_path/'work', Runtime())
    assert len(doc['metadata']['media']) == 1
    output = tmp_path/'clean.docx'
    export_office(doc, [], [], output, tmp_path, Runtime())
    with zipfile.ZipFile(output) as z:
        assert not any('/media/' in name for name in z.namelist())
        assert b'/image"' not in z.read('word/_rels/document.xml.rels')
    assert Document(output).paragraphs[0].text == '当前公开正文'


def test_excel_number_format_literals_detect_mask_and_restore(tmp_path):
    source = tmp_path/'formats.xlsx'
    book = Workbook()
    sheet = book.active
    sheet['A1'], sheet['B1'], sheet['C1'] = '金额', '手机', '本金'
    sheet['A2'], sheet['B2'], sheet['C2'] = 1000, 13812345678, 2000
    sheet['A2'].number_format = '"张三"0.00"张三"'
    sheet.column_dimensions['D'].number_format = '0.00"张三"'
    sheet.row_dimensions[4].number_format = '"张三"0'
    sheet['B3'], sheet['B3'].number_format = 99.5, '￥0.00'
    book.save(source)
    doc = analyze_office(source, tmp_path/'work', Runtime())
    assert not any(i['blocking'] for i in doc['issues'])
    by_cell = {s['location']['cell']:s for s in doc['segments'] if s['location'].get('cell')}
    assert by_cell['A2']['location']['amount_hint'] and by_cell['C2']['location']['amount_hint']
    assert by_cell['B3']['location']['amount_hint']
    assert not by_cell['B2']['location']['amount_hint']
    assert len([s for s in doc['segments'] if s['location'].get('number_format')]) == 4
    masked = tmp_path/'masked.xlsx'
    export_office(doc, edit_all(doc, '张三', '〔人物_AB_001〕'), [], masked, tmp_path, Runtime())
    assert '张三' not in '\n'.join(office_text(masked))
    sheet = load_workbook(masked).active
    assert sheet['A2'].number_format == '"〔人物_AB_001〕"0.00"〔人物_AB_001〕"'
    assert sheet.column_dimensions['D'].number_format == '0.00"〔人物_AB_001〕"'
    assert sheet.row_dimensions[4].number_format == '"〔人物_AB_001〕"0'
    reply = analyze_office(masked, tmp_path/'reply', Runtime(), restoring=True)
    restored = tmp_path/'restored.xlsx'
    export_office(reply, edit_all(reply, '〔人物_AB_001〕', '张三'), [], restored, tmp_path, Runtime(), restoring=True)
    assert load_workbook(restored).active['A2'].number_format == '"张三"0.00"张三"'


@pytest.mark.parametrize('fmt', ['0.00张三', r'0.00\张\三', '0[张三]', '0"unfinished'])
def test_excel_unsupported_literal_format_blocks(tmp_path, fmt):
    source = tmp_path/'format.xlsx'
    book = Workbook(); book.active['A1'] = 5; book.active['A1'].number_format = fmt; book.save(source)
    doc = analyze_office(source, tmp_path/'work', Runtime())
    assert any(i['code'] == 'number_format' and i['blocking'] for i in doc['issues'])
    with pytest.raises(RedactorError):
        export_office(doc, [], [], tmp_path/'masked.xlsx', tmp_path, Runtime())


def test_unsupported_paragraph_merge_revision_blocks(tmp_path):
    source = tmp_path/'merge.docx'
    doc = Document()
    p = doc.add_paragraph('被合并段落')
    properties = OxmlElement('w:pPr'); run_props = OxmlElement('w:rPr')
    run_props.append(OxmlElement('w:del')); properties.append(run_props); p._p.insert(0, properties)
    doc.add_paragraph('下一段'); doc.save(source)
    parsed = analyze_office(source, tmp_path/'work', Runtime())
    assert any(i['code'] == 'structural_revision' and i['blocking'] for i in parsed['issues'])


def test_excel_unsupported_shape_cannot_silently_disappear(tmp_path):
    source = tmp_path/'shape.xlsx'
    book = Workbook(); book.active['A1'] = '正文'; book.save(source)
    shape = b'<xdr:wsDr xmlns:xdr="http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing"><xdr:sp/></xdr:wsDr>'
    replace_zip(source, {'xl/drawings/drawing99.xml':shape})
    parsed = analyze_office(source, tmp_path/'work', Runtime())
    assert any(i['code'] == 'spreadsheet_shape' and i['blocking'] for i in parsed['issues'])
    with pytest.raises(RedactorError):
        export_office(parsed, [], [], tmp_path/'masked.xlsx', tmp_path, Runtime())


def test_solid_media_mask_does_not_require_unneeded_token_to_fit(tmp_path):
    class TinyOCR(Runtime):
        def ocr(self, image):
            return [{'text':'张三', 'bbox':[0,0,3,3], 'confidence':.99}]
    picture = tmp_path/'tiny.png'; Image.new('RGB', (4,4), 'red').save(picture)
    doc = Document(); doc.add_picture(str(picture)); source = tmp_path/'tiny.docx'; doc.save(source)
    parsed = analyze_office(source, tmp_path/'work', TinyOCR())
    media = parsed['metadata']['media'][0]['media']
    output = tmp_path/'masked.docx'
    export_office(parsed, edit_all(parsed, '张三', '〔人物_ABCD_00001〕'),
                  [{'media':media, 'bbox':[0,0,4,4]}], output, tmp_path, TinyOCR())
    with zipfile.ZipFile(output) as z:
        image = Image.open(io.BytesIO(z.read(media)))
        assert image.getextrema() == ((0,0), (0,0), (0,0))
