"""Build the versioned, entirely fictional offline lawyer trial fixture pack.

No network, Office installation, original customer material or PyMuPDF is used.
Run with the local project Python; all dependencies and the fixed font are in
the development/offline bundle. Generated artifacts are intentionally committed.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import importlib.metadata
import io
import json
from pathlib import Path
import zipfile

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt
from lxml import etree as ET
from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.drawing.image import Image as XLImage
from openpyxl.styles import Font, PatternFill
from PIL import Image, ImageDraw, ImageFont
from pypdf import PdfReader, PdfWriter
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas


ROOT = Path(__file__).resolve().parents[1]
VERSION = 1
STAMP = datetime(2026, 1, 1, tzinfo=timezone.utc)
FONT_SHA256 = '1a2d8e0ef217dce39740331f12c35cd1b2b1548b7b8942bee13db20fb5d04370'
FILES = {
    'word': '01_合同样本_跨字体与修订.docx',
    'image_word': '02_附件样本_图片与人工框选.docx',
    'xlsx': '03_台账样本_隐藏表与已缓存公式.xlsx',
    'blocked_xlsx': '04_预期阻止_缺失公式结果.xlsx',
    'png': '05_扫描样本_原始图片.png',
    'pdf': '06_PDF样本_文字扫描混合与旋转.pdf',
    'text': '07_提问样本_同名与简称.txt',
    'blocked_restore': '08_预期阻止_还原异常.txt',
}


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def stable_package(path, changes=None):
    """Normalize timestamps and metadata so rebuilds produce identical hashes."""
    with zipfile.ZipFile(path) as archive:
        parts = {name: archive.read(name) for name in archive.namelist()}
    parts.update(changes or {})
    if 'docProps/core.xml' in parts:
        root = ET.fromstring(parts['docProps/core.xml'])
        for node in root.iter():
            if ET.QName(node).localname in {'created', 'modified', 'lastPrinted'}:
                node.text = '2026-01-01T00:00:00Z'
        parts['docProps/core.xml'] = ET.tostring(root, encoding='UTF-8', xml_declaration=True)
    for name, data in list(parts.items()):
        if name.startswith('word/comments') and name.endswith('.xml'):
            root = ET.fromstring(data)
            for node in root.iter():
                for key in node.attrib:
                    if ET.QName(key).localname in {'date', 'dateUtc'}:
                        node.set(key, '2026-01-01T00:00:00Z')
            parts[name] = ET.tostring(root, encoding='UTF-8', xml_declaration=True)
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for name, data in sorted(parts.items()):
            info = zipfile.ZipInfo(name, (2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o600 << 16
            archive.writestr(info, data)


def word_base(title):
    doc = Document()
    doc.core_properties.author = '虚构作者张三'
    doc.core_properties.title = title
    doc.core_properties.created = doc.core_properties.modified = STAMP
    style = doc.styles['Normal']
    style.font.name = 'Noto Sans SC'
    style.font.size = Pt(11)
    style._element.get_or_add_rPr().rFonts.set(qn('w:eastAsia'), 'Noto Sans SC')
    doc.add_heading(title, 0)
    doc.add_paragraph('固定虚构样本 v1｜仅供功能验证，不构成真实案件或法律意见。')
    return doc


def revision(paragraph, value, kind, ident):
    element = OxmlElement('w:' + kind)
    element.set(qn('w:id'), str(ident))
    element.set(qn('w:author'), '虚构审阅人张三')
    element.set(qn('w:date'), '2026-01-01T00:00:00Z')
    run = OxmlElement('w:r')
    text = OxmlElement('w:delText' if kind == 'del' else 'w:t')
    text.text = value
    run.append(text)
    element.append(run)
    paragraph._p.append(element)


def build_word(output):
    doc = word_base('虚构买卖合同复核材料')
    p = doc.add_paragraph('原告：')
    first = p.add_run('张'); first.bold = True; first.font.name = 'Noto Sans SC'
    second = p.add_run('三'); second.italic = True; second.font.name = 'Arial'
    second._element.get_or_add_rPr().rFonts.set(qn('w:eastAsia'), 'Noto Sans SC')
    p.add_run('，联系电话：13800001234。')
    doc.add_paragraph('被告：李四，联系电话：13899991234。两个号码首三位和末四位相同，中间四位不同。')
    doc.add_paragraph('合同甲方：海州示例法律科技有限公司（以下简称“海州公司”）。')
    doc.add_paragraph('送达地址：虚构省示例市演示区测试路1000号。联系邮箱：case@example.invalid。')
    doc.add_paragraph('签订日期：2026年1月1日；合同价款：12500.50元。日期与金额默认保留。')
    table = doc.add_table(rows=1, cols=3)
    table.style = 'Table Grid'
    for cell, value in zip(table.rows[0].cells, ['身份', '姓名', '联系方式']): cell.text = value
    for data in [('原告', '张三', '13800001234'), ('被告', '李四', '13899991234')]:
        for cell, value in zip(table.add_row().cells, data): cell.text = value
    p = doc.add_paragraph('修订演示：')
    revision(p, '旧联系人王五，号码13811111234。', 'del', 11)
    revision(p, '现联系人李四，号码13899991234。', 'ins', 12)
    doc.add_comment(doc.paragraphs[2].runs[0], text='旧批注：请向张三核对材料。外发副本应删除此批注。', author='虚构审阅人', initials='样本')
    doc.sections[0].header.paragraphs[0].text = '张三与李四｜虚构材料页眉'
    doc.sections[0].footer.paragraphs[0].text = '页脚联系人：张三 13800001234'
    doc.add_paragraph('应检查：跨字体姓名、表格、页眉页脚、接受现有修订、移除旧批注和作者信息。')
    doc.save(output)
    stable_package(output)


def build_scan(output, font_path):
    image = Image.new('RGB', (1240, 1754), '#fbfbf7')
    draw = ImageDraw.Draw(image)
    title = ImageFont.truetype(str(font_path), 45)
    body = ImageFont.truetype(str(font_path), 34)
    small = ImageFont.truetype(str(font_path), 28)
    draw.rectangle((45, 40, 1195, 1714), outline='#b0b0a8', width=2)
    draw.text((85, 85), '虚构证据材料｜固定样本 v1', font=title, fill='#18202c')
    lines = ['仅供脱敏测试，全部信息均为构造数据。', '原告：张三', '联系电话：13800001234',
             '被告：李四', '联系电话：13899991234', '机构：海州示例法律科技有限公司',
             '地址：虚构省示例市测试路1000号', '签订日期：2026年1月1日', '争议金额：12500.50元',
             '两个号码首尾相同，不应合并为同一条映射。']
    for row, line in enumerate(lines):
        y = 210 + row * 93
        draw.text((85, y), line, font=body, fill='#202020')
        draw.line((85, y + 68, 1155, y + 68), fill='#e4e4e0', width=1)
    draw.text((85, 1240), '下方签名、印章和头像演示人工框选：', font=small, fill='#333333')
    draw.text((90, 1320), '张三（示例签名）', font=body, fill='#153b63')
    draw.ellipse((620, 1300, 850, 1530), outline='#ae2929', width=8)
    draw.text((660, 1380), '样本章', font=body, fill='#ae2929')
    draw.ellipse((955, 1325, 1065, 1435), outline='#4c5870', width=5)
    draw.arc((915, 1420, 1105, 1600), 185, 355, fill='#4c5870', width=6)
    draw.text((85, 1630), '图像无文字层；应执行本地 OCR，并人工检查遮蔽范围。', font=small, fill='#555555')
    image.save(output, format='PNG', optimize=True, dpi=(150, 150))


def build_image_word(output, image):
    doc = word_base('虚构附件与图像遮蔽材料')
    doc.add_paragraph('本文正文无须推断图像是否敏感；请检查内嵌图片中的姓名、电话，并手工框选示例签名、样本章与线条头像。')
    doc.add_picture(str(image), width=Inches(4.4))
    doc.save(output)
    stable_package(output)


def build_xlsx(output, image, *, missing_cache=False):
    book = Workbook()
    book.properties.creator = '虚构作者张三'
    book.properties.created = book.properties.modified = STAMP.replace(tzinfo=None)
    sheet = book.active
    sheet.title = '案件台账'
    sheet.append(['固定虚构样本 v1，仅供内测'])
    sheet.merge_cells('A1:E1')
    sheet.append(['主体', '姓名', '手机号', '金额', '核对结论'])
    sheet.append(['原告', '张三', 13800001234, 10000, '待复核'])
    sheet.append(['被告', '李四', 13899991234, 2500.50, '待复核'])
    sheet.append(['合计', None, None, '=SUM(D3:D4)', '此公式用于静态值导出测试'])
    sheet['B3'].comment = Comment('旧批注张三；新建静态副本应移除。', '虚构审阅人')
    sheet['D3'].number_format = sheet['D4'].number_format = sheet['D5'].number_format = '#,##0.00"元"'
    for cell in sheet[2]:
        cell.font = Font(bold=True, color='FFFFFF')
        cell.fill = PatternFill('solid', fgColor='18344D')
    for col, width in [('A', 23), ('B', 18), ('C', 23), ('D', 23), ('E', 45)]: sheet.column_dimensions[col].width = width
    sheet.freeze_panes = 'A3'
    sheet.row_dimensions[4].hidden = True
    hidden = book.create_sheet('隐藏核对页')
    hidden.sheet_state = 'veryHidden'
    hidden.append(['全部隐藏信息同样必须处理'])
    hidden.append(['联系人', '张三', '13800001234'])
    hidden.append(['机构', '海州示例法律科技有限公司'])
    if not missing_cache:
        # A small crop exercises spreadsheet image OCR without bloating the pack.
        with Image.open(image) as scan:
            buffer = io.BytesIO(); scan.crop((65, 370, 1175, 570)).save(buffer, format='PNG'); buffer.seek(0)
        picture = XLImage(buffer); picture.width = 555; picture.height = 100; sheet.add_image(picture, 'A8')
    book.save(output)
    with zipfile.ZipFile(output) as archive:
        xml = archive.read('xl/worksheets/sheet1.xml')
    if not missing_cache:
        needle = b'<f>SUM(D3:D4)</f><v></v>'
        if needle not in xml: raise RuntimeError('Fixture formula cache layout unexpectedly changed')
        xml = xml.replace(needle, b'<f>SUM(D3:D4)</f><v>12500.5</v>')
    stable_package(output, {'xl/worksheets/sheet1.xml': xml})


def build_pdf(output, image, font_path):
    pdfmetrics.registerFont(TTFont('FixtureNoto', str(font_path)))
    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=(595, 842), invariant=1, pageCompression=1)
    pdf.setTitle('固定虚构样本 v1：文字、扫描、混合与旋转')
    pdf.setAuthor('虚构作者张三')
    for page in range(3):
        pdf.setFont('FixtureNoto', 17)
        pdf.drawString(35, 800, f'虚构 PDF 材料 v1｜第 {page + 1} 页')
        if page == 0:
            pdf.setFont('FixtureNoto', 14)
            for index, line in enumerate(['本页有可提取文字。', '原告：张三，联系电话：13800001234。',
                    '被告：李四，联系电话：13899991234。', '机构：海州示例法律科技有限公司。',
                    '日期2026年1月1日；价款12500.50元。', '附件和隐藏内容不应随重建 PDF 导出。']):
                pdf.drawString(40, 735 - index * 48, line)
        else:
            pdf.setFont('FixtureNoto', 11)
            pdf.drawString(35, 772, '图中内容需要 OCR；请检查姓名、电话、签名、印章和头像。')
            pdf.drawImage(ImageReader(str(image)), 60, 45, width=475, height=670, mask='auto')
            if page == 1:
                pdf.drawString(35, 750, '混合页的文字层联系人：李四 13899991234')
            else:
                # This hidden source layer must not be copied into the output.
                text = pdf.beginText(40, 25); text.setFont('FixtureNoto', 10); text.setTextRenderMode(3)
                text.textLine('旧隐藏文字层：王五 13811111234'); pdf.drawText(text)
        pdf.showPage()
    pdf.save()
    reader = PdfReader(io.BytesIO(buffer.getvalue()))
    writer = PdfWriter()
    for page in reader.pages: writer.add_page(page)
    writer.pages[2].rotate(90)
    writer.add_metadata({'/Title': '固定虚构样本 v1', '/Author': '虚构作者张三', '/CreationDate': 'D:20260101000000Z'})
    writer.add_attachment('虚构原始附件.txt', '虚构原始附件：张三，13800001234。重建后不应保留附件。'.encode('utf-8'))
    with output.open('wb') as stream: writer.write(stream)


README = '''# 固定虚构样本包 v1

本目录全部内容由脚本构造，无真实客户文件、身份资料或业务事实。张三、李四、王五、公司名称、地址与号码均仅作测试，不要拨打或联系。图片中的签名、印章和头像都是测试图形。此包不需要 Office、WPS 或互联网才能导入本工具。

## 建议操作

1. 新建“虚构样本验收”事项并设置自己的密码。将 01、02、03、05、06、07 导入同一事项。
2. 自动识别后逐项人工复核，必要时补标或排除。重点核对张三、李四、两个不同手机号、公司全称与简称、详细地址及图片中的信息。识别结果不是正确率承诺。
3. 13800001234 与 13899991234 首三位和末四位相同，中间四位不同，必须拥有不同占位符；同一原词跨文件应保持一致。07 中两个“张三”实际代表不同人，请使用同名拆分；公司全称与“海州公司”可关联，但还原应保留各自原词。
4. 手工框选图片内的示例签名、样本章和线条头像。查看实际候选成果，通过检查后导出；字典备份始终留在本机。
5. 最简单的还原检查：将自己刚导出的 DOCX/XLSX/.ai.txt 当作返回稿导入同一事项，核对真实原词恢复。要测试新批注与修订，可在本机编辑脱敏 DOCX，原样复制本事项实际占位符加入新批注和修订，然后导入还原。不得自行猜测事项编号。
6. 准典往返时仅上传脱敏文件与已脱敏提问。分别验证法律咨询、合同校审和批量核对；本样本包不代表这些外部服务已经验收。

## 每份文件的预期行为

| 文件 | 覆盖内容 | 通过标准 |
|---|---|---|
| 01_合同样本_跨字体与修订.docx | 跨字体姓名、相同首尾手机号、表格、页眉页脚、增删修订、旧批注、作者属性 | 外发副本接受既有修订，删除旧王五记录与旧批注，保留李四新增内容；正文及页眉页脚中已确认项都被处理。 |
| 02_附件样本_图片与人工框选.docx | Word 内嵌图片、示例签名、样本章、线条头像 | 必须检查图片内容；框选区实际像素被覆盖。原扫描像素不能在还原时恢复。 |
| 03_台账样本_隐藏表与已缓存公式.xlsx | 数值型手机号、隐藏行、veryHidden 表、批注、内嵌图片、金额格式、已有公式结果 | 所有工作表与隐藏单元格均处理，公式变为静态值 12500.5，并提示未重算；批注移除；支持的样式和合并关系保留。开启金额脱敏后整格金额可恢复数值；手机号保持字符串安全。 |
| 04_预期阻止_缺失公式结果.xlsx | 故意没有缓存结果的 SUM 公式 | **正确结果是阻止生成/导出并提示本地重算；这不是测试失败。** 在界面执行本地重算后，重新识别、复核与确认才可继续。不得静默当空白或零导出。 |
| 05_扫描样本_原始图片.png | 无文字层的清晰中文扫描图像 | 本地 OCR 后复核；姓名、电话需文字替换或遮蔽；签名、章和头像手工框选。导出为重建 PDF。 |
| 06_PDF样本_文字扫描混合与旋转.pdf | 三页：原生文字、文字与扫描混合、90度旋转扫描；另有隐藏旧文字层和附件 | 三页全部处理；旋转后坐标正确；图片内敏感项不遗漏；重建后不能保留原附件或隐藏旧文字层。返回 PDF 还原为 DOCX，版式会改变。 |
| 07_提问样本_同名与简称.txt | 提问文本、同名不同人、机构简称、日期金额 | 人工拆分两个不同张三，关联公司全称与简称；日期、金额默认保留，按需要开启脱敏。 |
| 08_预期阻止_还原异常.txt | 与任何新建事项无关的假代号、变形括号、缺括号与嵌套代号 | **只用于“导入返回稿还原”：正确结果是异常清单且禁止保存猜测还原稿。不是测试失败。** 正常摘要省略实体不属于错误。 |

07 的同名拆分只在该文件对应人物上执行；01、03 等文件中的原告张三仍应沿用原实体。默认识别不能知道所有同名人物关系，需要人工决定。

## 固定版本与复建

manifest.json 记录版本、各样本与本说明的字节长度/SHA-256、生成依赖版本及固定字体摘要。SHA-256 用于核对样本是否改变，不是加密或脱敏证明。此版本含八个真实格式文件，不包含模型、字体文件或客户材料。PDF 只嵌入所需字形。

开发者在项目目录运行：`.venv\\Scripts\\python.exe scripts\\build_fixture_pack.py`。脚本只使用本地依赖与 resources/fonts/NotoSansSC-Regular.ttf，不下载资源；字体摘要不匹配即失败。同一依赖版本的重建结果应保持完全相同。复制样本到外部程序编辑会改变摘要，这是预期行为。

这些是小型功能样本，不代替 50 文件、300 页 PDF、5 万单元格的规模测试，也不证明已经完成干净 Windows、进程联网监测或准典实际往返验收。
'''


def build(output, font_path):
    if not font_path.is_file() or sha256(font_path) != FONT_SHA256:
        raise SystemExit('固定 Noto Sans SC 字体缺失或摘要不符，请先准备完整本地资源。')
    output.mkdir(parents=True, exist_ok=True)
    paths = {key: output / name for key, name in FILES.items()}
    build_scan(paths['png'], font_path)
    build_word(paths['word'])
    build_image_word(paths['image_word'], paths['png'])
    build_xlsx(paths['xlsx'], paths['png'])
    build_xlsx(paths['blocked_xlsx'], paths['png'], missing_cache=True)
    build_pdf(paths['pdf'], paths['png'], font_path)
    paths['text'].write_text('固定虚构样本 v1，仅作提问脱敏测试。\n原告：张三，电话13800001234。被告：李四，电话13899991234。\n另有证人张三，与原告张三同名但不是同一个人，请人工拆分证人主体。\n海州示例法律科技有限公司（简称海州公司）是虚构合同主体。请人工关联全称与简称。\n请判断2026年1月1日签订、价款12500.50元的虚构买卖合同应进一步核实哪些材料。\n联系地址：虚构省示例市演示区测试路1000号。\n', encoding='utf-8', newline='\n')
    paths['blocked_restore'].write_text('固定虚构样本 v1：此文件只用于还原异常检查，预期阻止。\n串事项：〔人物_deadbeefcafe_0001〕\n变形括号：【电话_deadbeefcafe_0002】\n缺括号：人物_deadbeefcafe_0003\n嵌套：〔〔机构_deadbeefcafe_0004〕〕\n这些代号不是本次事项真实字典，禁止猜测原词。\n', encoding='utf-8', newline='\n')
    readme = output / 'README.md'
    readme.write_text(README, encoding='utf-8', newline='\n')
    manifest = {
        'schema': 1, 'fixture_pack_version': VERSION, 'fictional': True, 'fixed_date': '2026-01-01',
        'generator': 'scripts/build_fixture_pack.py',
        'font': {'name': font_path.name, 'sha256': FONT_SHA256},
        'dependencies': {name: importlib.metadata.version(name) for name in ['python-docx', 'openpyxl', 'Pillow', 'pypdf', 'reportlab', 'lxml']},
        'files': {path.name: {'sha256': sha256(path), 'bytes': path.stat().st_size} for path in [*paths.values(), readme]},
        'expected_blocking': {
            FILES['blocked_xlsx']: 'formula_cache_missing; import succeeds but export must be blocked before confirmed local recalculation',
            FILES['blocked_restore']: 'unknown/altered/incomplete/nested placeholder; restoration must be blocked',
        },
    }
    (output / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n', encoding='utf-8', newline='\n')
    print(json.dumps({'version': VERSION, 'directory': str(output), 'documents': len(paths), 'bytes': sum(p.stat().st_size for p in output.iterdir() if p.is_file())}, ensure_ascii=False))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, default=ROOT / 'tests/fixtures/documents')
    parser.add_argument('--font', type=Path, default=ROOT / 'resources/fonts/NotoSansSC-Regular.ttf')
    arguments = parser.parse_args()
    build(arguments.output, arguments.font)
