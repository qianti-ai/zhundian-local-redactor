"""Offline Office parsing and deterministic, fail-closed export.

DOCX editing is performed on XML character spans rather than python-docx runs.
XLSX exports are new workbooks: no formulas, original caches or external links.
"""
from __future__ import annotations

import copy
import hashlib
import io
import math
import posixpath
import re
import zipfile
from pathlib import Path

from lxml import etree as ET
from PIL import Image, ImageDraw, ImageFont
from openpyxl import Workbook, load_workbook
from openpyxl.cell.cell import MergedCell
from openpyxl.drawing.image import Image as XLImage
from openpyxl.styles.numbers import BUILTIN_FORMATS_REVERSE

from .errors import RedactorError
from .textops import apply_edits
from .visual_redaction import read_image, visual_candidates, visual_notices, render_replacements
from .ocr_geometry import image_parts, ocr_location, replacement_items

W = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
R = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
PKG = 'http://schemas.openxmlformats.org/package/2006/relationships'
CT = 'http://schemas.openxmlformats.org/package/2006/content-types'
NS = {'w': W, 'r': R}
TEXT_TAGS = {f'{{{W}}}t', f'{{{W}}}delText'}
P_TAG = f'{{{W}}}p'
PARSER = ET.XMLParser(resolve_entities=False, no_network=True, remove_blank_text=False)
MAX_UNPACKED = 512 * 1024 * 1024
UNSUPPORTED = ('/embeddings/', '/activeX/', '/charts/', '/diagrams/', '/pivotTables/', '/pivotCache/', '/queryTables/', '/ctrlProps/', '/vbaProject', '/slicer')


def _xml(data: bytes):
    try:
        root = ET.fromstring(data, PARSER)
        if root.getroottree().docinfo.doctype:
            raise ValueError('DTD forbidden')
        return root
    except (ET.XMLSyntaxError, ValueError) as exc:
        raise RedactorError('office_xml', '文档结构损坏或包含不支持的 XML 声明。') from exc


def _read_package(path: Path) -> dict[str, bytes]:
    try:
        with zipfile.ZipFile(path) as z:
            infos = z.infolist()
            if sum(i.file_size for i in infos) > MAX_UNPACKED:
                raise RedactorError('office_size', '文档展开后超过 512 MB，请拆分后重试。')
            names = [i.filename for i in infos if not i.is_dir()]
            if len(names) != len(set(names)):
                raise RedactorError('office_duplicate', '文档包含重复部件，无法确认唯一内容。')
            if any(n.startswith(('/', '\\')) or '..' in n.replace('\\', '/').split('/') for n in names):
                raise RedactorError('office_path', '文档部件路径无效。')
            return {n: z.read(n) for n in names}
    except (zipfile.BadZipFile, OSError) as exc:
        raise RedactorError('office_invalid', '文件不是有效的 DOCX/XLSX 文档。') from exc


def _issue(code, message, blocking=True):
    return {'code': code, 'message': message, 'blocking': blocking}


def _unlocked(path: Path, work_dir: Path, password: str | None) -> Path:
    if zipfile.is_zipfile(path):
        return path
    if not password:
        raise RedactorError('password_required', '文档可能已加密，请输入文件密码。')
    try:
        import msoffcrypto
        with path.open('rb') as stream:
            item = msoffcrypto.OfficeFile(stream)
            item.load_key(password=password)
            result = io.BytesIO()
            item.decrypt(result)
        output = work_dir / ('unlocked' + path.suffix.lower())
        output.write_bytes(result.getvalue())
        if not zipfile.is_zipfile(output):
            raise ValueError('not OOXML')
        return output
    except ImportError as exc:
        raise RedactorError('decrypt_missing', '离线文件解密组件缺失，请使用完整安装包。') from exc
    except Exception as exc:
        raise RedactorError('password_invalid', '文件密码不正确，或当前加密格式不受支持。') from exc


def _unsupported(package: dict, kind: str, restoring=False) -> list[dict]:
    issues = []
    if any(any(marker in '/' + name for marker in UNSUPPORTED) for name in package):
        issues.append(_issue('embedded_object', '文件包含图表、嵌入对象、宏或数据透视缓存；请先在本地移除这些对象后重新导入。'))
    if any(n.startswith('customXml/') for n in package):
        issues.append(_issue('custom_xml_removed', '外发副本将移除自定义 XML 数据与绑定，保留已显示的文字内容。', False))
    for name, data in package.items():
        if name.endswith('.rels'):
            for rel in _xml(data):
                if rel.get('TargetMode') == 'External' and rel.get('Type', '').endswith(('/image', '/oleObject', '/package')):
                    issues.append(_issue('linked_object', '文件包含外部链接图片或对象，离线无法检查其内容；请嵌入本地副本后重新导入。'))
                    break
    if kind == 'docx':
        for name, data in package.items():
            if name.startswith('word/') and name.endswith('.xml'):
                root = _xml(data)
                if root.find('.//w:altChunk', NS) is not None or root.find('.//w:object', NS) is not None:
                    issues.append(_issue('embedded_object', 'Word 包含嵌入的文档或其他对象，请移除后重新导入。'))
                    break
                if not restoring and root.find('.//w:cellMerge', NS) is not None:
                    issues.append(_issue('structural_revision', 'Word 包含单元格合并修订，请先在本地接受或拒绝结构修订后重新导入。'))
                    break
                if not restoring and root.find('.//w:pPr/w:rPr/w:del', NS) is not None:
                    issues.append(_issue('structural_revision', 'Word 包含段落合并修订，请先在本地接受或拒绝结构修订后重新导入。'))
                    break
    elif kind == 'xlsx':
        for name, data in package.items():
            if name.startswith('xl/drawings/') and name.endswith(('.xml', '.vml')):
                root = _xml(data)
                unsupported_shape = any(isinstance(node.tag, str) and ET.QName(node).localname in
                                        {'sp', 'grpSp', 'cxnSp', 'graphicFrame', 'contentPart'} for node in root.iter())
                noncomment_vml = any(isinstance(node.tag, str) and ET.QName(node).localname == 'ClientData'
                                     and node.get('ObjectType') != 'Note' for node in root.iter())
                if unsupported_shape or noncomment_vml:
                    issues.append(_issue('spreadsheet_shape', 'Excel 包含文本框、绘图形状或控件；请先转成普通单元格或本地图片再导入。'))
                    break
    return issues


def _paragraph_nodes(root):
    """Assign each text node to its nearest paragraph (text boxes may nest)."""
    for index, para in enumerate(root.iter(P_TAG)):
        nodes = []
        for node in para.iter():
            if node.tag not in TEXT_TAGS:
                continue
            owner = next((p for p in node.iterancestors() if p.tag == P_TAG), None)
            if owner is para:
                nodes.append(node)
        yield index, para, nodes


def _word_segments(package, restoring=False):
    segments = []
    for name, data in sorted(package.items()):
        if not name.startswith('word/') or not name.endswith('.xml'):
            continue
        if not restoring and name.startswith(('word/comments', 'word/people')):
            continue
        root = _xml(data)
        # Review offsets must describe the exact accepted-revision text that
        # outbound export edits. Deleted characters must never join a live name.
        _sanitize_word(root, restoring)
        rows = {row: number for number, row in enumerate(root.iter(f'{{{W}}}tr'))}
        for idx, para, nodes in _paragraph_nodes(root):
            text = ''.join(n.text or '' for n in nodes)
            if text:
                loc = {'part': name, 'paragraph': idx, 'label': name}
                cell = next(para.iterancestors(f'{{{W}}}tc'), None)
                if cell is not None:
                    row = next(cell.iterancestors(f'{{{W}}}tr'), None)
                    if row in rows:
                        loc.update(table_cell=True, table_row=rows[row])
                segments.append({'id': f'{name}:p:{idx}', 'text': text, 'location': loc})
        # Math, drawing text and uncommon text containers cannot bypass review.
        for idx, node in enumerate(root.iter()):
            if not isinstance(node.tag, str):
                continue
            local = ET.QName(node).localname
            if local == 't' and node.tag not in TEXT_TAGS and node.text:
                segments.append({'id': f'{name}:t:{idx}', 'text': node.text,
                                 'location': {'part': name, 'node': idx, 'label': name}})
    return segments


def refresh_word_table_locations(path, segments):
    # Restore only layout hints from the encrypted copy, never replace edited segments.
    saved = {s['id']: s for s in segments}
    for current in _word_segments(_read_package(path)):
        item = saved.get(current['id'])
        loc = current['location']
        if item and item['text'] == current['text'] and loc.get('table_cell'):
            item['location'].update(table_cell=True, table_row=loc['table_row'])


def _load_image(data: bytes):
    try:
        with Image.open(io.BytesIO(data)) as im:
            if getattr(im, 'n_frames', 1) != 1:
                raise RedactorError('image_frames', 'Office 内含多帧图片，请先拆成单张图片。')
            return im.convert('RGB')
    except RedactorError:
        raise
    except Exception as exc:
        raise RedactorError('image_format', 'Office 包含不支持的矢量或图片格式，请先在本地转换为 PNG/JPEG。') from exc


def _media(package, work_dir, runtime, restoring=False, validation=False):
    segments, images, issues = [], [], []
    media_dir = work_dir / 'media'
    media_dir.mkdir(parents=True, exist_ok=True)
    for name, data in sorted(package.items()):
        if '/media/' not in name:
            continue
        try:
            if Path(name).suffix.lower() not in {'.png', '.jpg', '.jpeg', '.bmp', '.gif', '.tif', '.tiff'}:
                raise RedactorError('image_format', 'Office 内嵌图片格式不受支持，请转换为 PNG/JPEG 后重新导入。')
            image = _load_image(data)
            preview = media_dir / (hashlib.sha256(name.encode()).hexdigest()[:16] + '.png')
            image.save(preview)
            info = {'media': name, 'path': str(preview), 'width': image.width, 'height': image.height}
            records, candidates = read_image(image, runtime, returning=restoring, validation=validation)
            info['visual_regions'] = visual_candidates(candidates, media=name)
            images.append(info)
            for idx, line in enumerate(records):
                if not line.get('text'):
                    continue
                segments.append({'id': f'{name}:ocr:{idx}', 'text': line['text'],
                                 'location': ocr_location(line, media=name,
                                                          image_width=image.width, image_height=image.height)})
        except RedactorError as exc:
            issues.append(_issue(exc.code, exc.message))
    return segments, images, issues


def analyze_office(path: Path, work_dir: Path, runtime, password: str | None = None, *, restoring: bool = False, validation: bool = False) -> dict:
    path, work_dir = Path(path), Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    path = _unlocked(path, work_dir, password)
    package = _read_package(path)
    kind = 'docx' if 'word/document.xml' in package else 'xlsx' if 'xl/workbook.xml' in package else None
    if not kind:
        raise RedactorError('office_kind', '文档内部结构不属于支持的 Word 或 Excel 格式。')
    issues = _unsupported(package, kind, restoring)
    media_segments, media, media_issues = _media(package, work_dir, runtime, restoring, validation)
    issues.extend(media_issues)
    document = {'kind': kind, 'source_path': str(path), 'segments': [], 'pages': [], 'issues': issues,
                'metadata': {'media': media, 'source_sha256': hashlib.sha256(path.read_bytes()).hexdigest(), 'restoring': restoring}}
    if kind == 'docx':
        document['segments'] = _word_segments(package, restoring) + media_segments
        document['metadata']['transformations'] = ['外发副本接受已有修订、移除旧批注及作者等元信息；原件仍保留。']
        # Engine owns real Word pagination/rendering; these pages only contain
        # embedded-image previews so analysis does not convert the file twice.
    else:
        _analyze_xlsx(document, path)
        document['segments'].extend(media_segments)
    document['pages'].extend(media)
    document['visual_regions'] = [region for page in media for region in page.get('visual_regions', [])]
    if validation:
        document['validation_regions'] = document['visual_regions']
        document['visual_regions'] = []
    if not (validation or restoring):
        document['issues'].extend(visual_notices(document['visual_regions'], media_segments))
    return document


def _analyze_xlsx(document, path):
    try:
        raw = load_workbook(path, data_only=False, keep_links=False)
        values = load_workbook(path, data_only=True, keep_links=False)
    except Exception as exc:
        raise RedactorError('xlsx_invalid', '无法读取 Excel 工作簿。') from exc
    sheets = []
    formula_count = 0
    try:
        for fmt in raw._number_formats:
            try:
                for index, (start, end) in enumerate(_format_literals(fmt)):
                    if start != end:
                        document['segments'].append({'id': _format_id(fmt, index), 'text': fmt[start:end],
                            'location': {'number_format': True, 'label': '单元格数字格式中的文字'}})
            except RedactorError as exc:
                document['issues'].append(_issue(exc.code, exc.message))
        for si, sheet in enumerate(raw.worksheets):
            title_id = f'sheet:{si}:title'
            document['segments'].append({'id': title_id, 'text': sheet.title,
                                         'location': {'sheet': sheet.title, 'sheet_index': si, 'sheet_title': True}})
            cells = []
            for cell in sorted(sheet._cells.values(), key=lambda c: (c.row, c.column)):
                if isinstance(cell, MergedCell):
                    continue
                value = cell.value
                if cell.data_type == 'f':
                    formula_count += 1
                    value = values.worksheets[si][cell.coordinate].value
                    if value is None:
                        document['issues'].append(_issue('formula_cache_missing', f'第 {si+1} 个工作表 {cell.coordinate} 缺少公式结果，请本地重算并确认后重新导入。'))
                    elif values.worksheets[si][cell.coordinate].data_type == 'e':
                        document['issues'].append(_issue('formula_error', f'第 {si+1} 个工作表 {cell.coordinate} 的公式结果为错误，不能导出。'))
                if value is not None:
                    text = _cell_text(value)
                    sid = f'sheet:{si}:cell:{cell.coordinate}'
                    document['segments'].append({'id': sid, 'text': text,
                        'location': {'sheet': sheet.title, 'sheet_index': si, 'cell': cell.coordinate, 'row': cell.row, 'column': cell.column,
                                     'scalar_type': type(value).__name__, 'amount_hint': _amount_hint(sheet, cell)}})
                    cells.append({'cell': cell.coordinate, 'row': cell.row, 'column': cell.column, 'text': text, 'segment_id': sid})
                if cell.comment:
                    document['segments'].append({'id': f'sheet:{si}:comment:{cell.coordinate}', 'text': cell.comment.text,
                        'location': {'sheet': sheet.title, 'sheet_index': si, 'cell': cell.coordinate, 'comment': True}})
            sheets.append({'name': sheet.title, 'state': sheet.sheet_state, 'cells': cells,
                           'merged': [str(r) for r in sheet.merged_cells.ranges]})
        document['metadata']['sheets'] = sheets
        document['metadata']['formula_count'] = formula_count
        document['metadata']['transformations'] = ['静态值副本，不包含公式、批注、外部连接或名称定义。']
        if formula_count:
            document['issues'].append(_issue('formula_cache_used', '公式采用文件内已保存结果，未重新计算；请复核这些数值。', False))
    finally:
        raw.close()
        values.close()


def _cell_text(value):
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if hasattr(value, 'isoformat'):
        return value.isoformat()
    return str(value)


def _amount_hint(sheet, cell):
    if re.search(r'[¥￥]|人民币|元', cell.number_format):
        return True
    for row in range(1, min(3, cell.row - 1) + 1):
        heading = sheet._cells.get((row, cell.column))
        if heading is not None and isinstance(heading.value, str) and re.search(
                r'金额|价款|本金|利息|合计|余额|应收|应付|费用|税额|总价|单价', heading.value):
            return True
    return False


def _format_id(fmt, index):
    return f'number-format:{hashlib.sha256(fmt.encode()).hexdigest()[:20]}:{index}'


def _format_literals(fmt):
    """Return quoted literal spans; reject text-bearing syntax we cannot review.

    Standard built-ins are trusted formatting. The supported custom subset has
    quoted text, numeric/date codes, standard color/condition blocks and escaped
    punctuation; unquoted private labels and exotic locale directives fail closed.
    """
    if fmt in BUILTIN_FORMATS_REVERSE:
        return []
    literals, outside, index = [], [], 0
    while index < len(fmt):
        char = fmt[index]
        if char == '"':
            end = fmt.find('"', index + 1)
            if end == -1 or '\\' in fmt[index + 1:end]:
                raise RedactorError('number_format', '工作簿包含不支持的数字显示文字语法，请先在本地改为普通数字格式。')
            literals.append((index + 1, end))
            index = end + 1
            continue
        if char == '[':
            end = fmt.find(']', index + 1)
            content = fmt[index + 1:end] if end >= 0 else ''
            allowed = re.fullmatch(r'(?:[hHmMsS]{1,2}|Black|Blue|Cyan|Green|Magenta|Red|White|Yellow|Color[1-9][0-9]?|[<>=]{1,2}-?\d+(?:\.\d+)?|\$[$€£¥￥]?-[0-9A-Fa-f]+)', content, re.IGNORECASE)
            if not allowed:
                raise RedactorError('number_format', '工作簿包含无法检查的数字格式扩展，请先在本地改为普通数字格式。')
            index = end + 1
            continue
        if char in {'\\', '_', '*'}:
            if index + 1 == len(fmt) or fmt[index + 1].isalnum():
                raise RedactorError('number_format', '数字格式包含未加引号的文字，请先为文字加引号或改为普通数字格式。')
            index += 2
            continue
        outside.append(char)
        index += 1
    codes = ''.join(outside)
    for word in ('General', 'AM/PM', 'A/P'):
        codes = re.sub(re.escape(word), '', codes, flags=re.IGNORECASE)
    if re.search(r'[^0-9#?@.,;:%+\- /()$€£¥￥dmyhsgeE]', codes, re.IGNORECASE):
        raise RedactorError('number_format', '数字格式包含未加引号或不支持的文字，请先在本地改为普通数字格式。')
    return literals


def _safe_number_format(fmt, edit_map):
    original_format = fmt
    literals = _format_literals(fmt)
    for index in range(len(literals) - 1, -1, -1):
        start, end = literals[index]
        selected = edit_map.get(_format_id(original_format, index), [])
        if not selected:
            continue
        value = apply_edits(fmt[start:end], selected)
        if any(c in value for c in ('"', '\\', '\n', '\r')):
            raise RedactorError('number_format', '替换后的数字显示文字包含不支持字符，请使用普通文字占位符。')
        fmt = fmt[:start] + value + fmt[end:]
    return fmt


def _span_replace(nodes, edits):
    original = ''.join(n.text or '' for n in nodes)
    apply_edits(original, edits)  # validates bounds and overlap before mutation
    starts, offset = [], 0
    for node in nodes:
        starts.append(offset)
        offset += len(node.text or '')
    for edit in sorted(edits, key=lambda e: e['start'], reverse=True):
        start, end = edit['start'], edit['end']
        indices = [i for i, node in enumerate(nodes) if starts[i] < end and starts[i] + len(node.text or '') > start]
        if not indices:
            raise RedactorError('span_missing', 'Word 替换位置已失效。')
        first, last = indices[0], indices[-1]
        prefix = (nodes[first].text or '')[:start-starts[first]]
        suffix = (nodes[last].text or '')[end-starts[last]:]
        if first == last:
            nodes[first].text = prefix + edit['replacement'] + suffix
        else:
            nodes[first].text = prefix + edit['replacement']
            for i in indices[1:-1]:
                nodes[i].text = ''
            nodes[last].text = suffix
        for i in indices:
            nodes[i].set('{http://www.w3.org/XML/1998/namespace}space', 'preserve')


def _remove(node):
    parent = node.getparent()
    if parent is not None:
        parent.remove(node)


def _unwrap(node):
    parent = node.getparent()
    if parent is None:
        return
    index = parent.index(node)
    for child in list(node):
        parent.insert(index, child)
        index += 1
    parent.remove(node)


def _sanitize_word(root, restoring):
    if not restoring:
        for row in list(root.iter(f'{{{W}}}tr')):
            if row.find('./w:trPr/w:del', NS) is not None:
                _remove(row)
        for cell in list(root.iter(f'{{{W}}}tc')):
            if cell.find('./w:tcPr/w:cellDel', NS) is not None:
                _remove(cell)
    for node in list(root.iter()):
        if not isinstance(node.tag, str):
            continue
        local = ET.QName(node).localname
        if not restoring and node.tag in {f'{{{W}}}del', f'{{{W}}}moveFrom'}:
            _remove(node)
            continue
        if not restoring and (local.endswith('PrChange') or local in {'commentRangeStart', 'commentRangeEnd', 'commentReference', 'delText'}):
            _remove(node)
            continue
        if not restoring and node.tag in {f'{{{W}}}ins', f'{{{W}}}moveTo'}:
            _unwrap(node)
            continue
        if local in {'bookmarkStart', 'bookmarkEnd', 'docVars', 'mailMerge', 'dataBinding', 'tag', 'alias', 'altChunk', 'fldChar', 'fldData',
                     'embedRegular', 'embedBold', 'embedItalic', 'embedBoldItalic', 'attachedTemplate', 'frameset'}:
            _remove(node)
            continue
        # Keep visible field results, never carry hidden field instructions/URLs.
        if node.tag == f'{{{W}}}instrText':
            _remove(node)
            continue
        if node.tag == f'{{{W}}}fldSimple':
            _unwrap(node)
            continue
        if node.tag == f'{{{W}}}hyperlink':
            for attr in list(node.attrib):
                if ET.QName(attr).localname in {'id', 'anchor', 'tooltip', 'docLocation'}:
                    del node.attrib[attr]
        for attr in list(node.attrib):
            attr_local = ET.QName(attr).localname
            if attr_local in {'author', 'initials', 'date', 'dateUtc', 'descr', 'title', 'tooltip', 'alt', 'userId', 'providerId'}:
                if restoring and attr_local in {'author', 'initials'}:
                    node.attrib[attr] = '审阅人'
                else:
                    del node.attrib[attr]
            elif local in {'docPr', 'cNvPr'} and attr_local == 'name':
                node.attrib[attr] = 'Object'
        if local in {'name', 'aliases'} and node.getparent() is not None and ET.QName(node.getparent()).localname == 'style':
            node.set(f'{{{W}}}val', 'Style')


def _canonical_styles(package):
    """Custom style IDs/names can contain private names; keep formatting by ID map."""
    data = package.get('word/styles.xml')
    if not data:
        return
    root = _xml(data)
    ids = {s.get(f'{{{W}}}styleId'): f'zd{i}' for i,s in enumerate(root.iter(f'{{{W}}}style')) if s.get(f'{{{W}}}styleId')}
    references = {'pStyle', 'rStyle', 'tblStyle', 'basedOn', 'next', 'link', 'numStyleLink', 'styleLink'}
    for name, data in list(package.items()):
        if not name.startswith('word/') or not name.endswith('.xml'):
            continue
        root = _xml(data)
        for node in root.iter():
            if not isinstance(node.tag,str):
                continue
            local = ET.QName(node).localname
            key = f'{{{W}}}styleId'
            if key in node.attrib:
                node.set(key, ids.get(node.get(key), 'zdUnknown'))
            if local in references and node.get(f'{{{W}}}val') in ids:
                node.set(f'{{{W}}}val', ids[node.get(f'{{{W}}}val')])
            if local == 'name' and node.getparent() is not None and node.getparent().tag == f'{{{W}}}style':
                node.set(f'{{{W}}}val', 'Style ' + node.getparent().get(key,'default'))
        package[name] = ET.tostring(root, xml_declaration=True, encoding='UTF-8', standalone=True)


def _draw_media(data, name, document, edit_map, regions, runtime, notes=None):
    image = _load_image(data)
    items=[]
    for segment in document['segments']:
        if segment['location'].get('media') != name: continue
        chosen=edit_map.get(segment['id'],[])
        if not chosen: continue
        for part, edits in image_parts(segment, chosen):
            if edits:
                items.extend(replacement_items(part, edits))
    boxes=[region['bbox'] for region in regions if region.get('media')==name]
    if items or boxes:
        media_names=[m['media'] for m in document.get('metadata',{}).get('media',[])]
        prefix=f'I{media_names.index(name)+1}-' if name in media_names else 'I1-'
        image,_,overflow=render_replacements(image,items,boxes,runtime.font_path(),native_notes=True,marker_prefix=prefix)
        if overflow and notes is not None: notes[name]=overflow
    out=io.BytesIO()
    fmt={'.jpg':'JPEG','.jpeg':'JPEG','.png':'PNG','.bmp':'BMP','.tiff':'TIFF','.tif':'TIFF','.gif':'GIF'}.get(Path(name).suffix.lower())
    if not fmt: raise RedactorError('image_format','不支持此内嵌图片格式。')
    image.save(out,format=fmt)
    return out.getvalue()


def _word_image_notes(package, notes):
    for name,data in list(package.items()):
        if not name.startswith('word/') or not name.endswith('.xml'): continue
        relfile=posixpath.join(posixpath.dirname(name),'_rels',posixpath.basename(name)+'.rels')
        if relfile not in package: continue
        targets={r.get('Id'):posixpath.normpath(posixpath.join(posixpath.dirname(name),r.get('Target',''))).lstrip('/')
                 for r in _xml(package[relfile])}
        root=_xml(data); additions={}
        for node in root.iter():
            target=targets.get(node.get('{'+R+'}embed') or node.get('{'+R+'}id'))
            if target not in notes: continue
            para=next((a for a in node.iterancestors() if a.tag==P_TAG),None)
            if para is not None: additions.setdefault(para,set()).add(target)
        for para,media in additions.items():
            tail=para
            for target in sorted(media):
                for note in notes[target]:
                    paragraph=ET.Element(P_TAG);run=ET.SubElement(paragraph,'{'+W+'}r');text=ET.SubElement(run,'{'+W+'}t')
                    text.text=f"图片替换说明 [{note['label']}]：{note['text']}"
                    tail.addnext(paragraph);tail=paragraph
        if additions: package[name]=ET.tostring(root,xml_declaration=True,encoding='UTF-8',standalone=True)


def _safe_docx(document, edits, regions, output, runtime, restoring):
    package = _read_package(Path(document['source_path']))
    edit_map = _edit_map(edits)
    notes = {}
    removed = {n for n in package if n.startswith(('docProps/', 'customXml/', '_xmlsignatures/'))}
    if not restoring:
        removed.update(n for n in package if n.startswith('word/comments') or n.startswith('word/people'))
    for name in list(package):
        if name in removed:
            del package[name]
            continue
        if '/media/' in name:
            package[name] = _draw_media(package[name], name, document, edit_map, regions, runtime, notes)
            continue
        if not (name.endswith('.xml') or name.endswith('.rels')):
            # Opaque fonts/printer data are not copied into external artifacts.
            removed.add(name)
            del package[name]
            continue
        root = _xml(package[name])
        if name.startswith('word/') and name.endswith('.xml'):
            # Normalize before edits, identically to the analysis pass. Return
            # documents retain revision containers and their separate text nodes.
            _sanitize_word(root, restoring)
            for idx, para, nodes in _paragraph_nodes(root):
                selected = edit_map.get(f'{name}:p:{idx}')
                if selected:
                    _span_replace(nodes, selected)
            for idx, node in enumerate(root.iter()):
                selected = edit_map.get(f'{name}:t:{idx}')
                if selected:
                    node.text = apply_edits(node.text or '', selected)
        package[name] = ET.tostring(root, xml_declaration=True, encoding='UTF-8', standalone=True)
    _word_image_notes(package, notes)
    _canonical_styles(package)
    _prune_word_parts(package)
    with zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED) as z:
        for name, data in package.items():
            z.writestr(name, data)
    warnings=[] if restoring else ['已接受既有修订并清除原批注、属性及外部链接。']
    if notes: warnings.append('图片敏感文字已替换为编号，完整替代文字写在紧邻图片的可编辑说明中；请检查新增段落版式。')
    if any(r.get('kind') in {'seal','edge_seal'} for r in regions): warnings.append('已遮蔽确认的印章/骑缝章；框内重叠正文也被遮蔽，请对照原件核对。')
    return {'path': str(output), 'warnings': warnings}


def _prune_word_parts(package):
    """Drop removed-object relationships, then every unreachable package part.

    Revisions/comments can own images. Removing their visible nodes alone leaves
    originals recoverable from the ZIP until both relationships and parts go.
    """
    graph = {}
    for name in list(package):
        if name.endswith('.rels'):
            owner = '' if name == '_rels/.rels' else posixpath.join(
                posixpath.dirname(posixpath.dirname(name)), posixpath.basename(name)[:-5])
            if owner and owner not in package:
                del package[name]
                continue
            root = _xml(package[name])
            base = posixpath.dirname(owner)
            references = set()
            if owner:
                owner_xml = _xml(package[owner])
                references = {value for node in owner_xml.iter() for key, value in node.attrib.items()
                              if key.startswith('{' + R + '}') or ET.QName(key).localname == 'relid'}
            targets = []
            for rel in list(root):
                target = rel.get('Target', '')
                resolved = posixpath.normpath(posixpath.join(base, target)).lstrip('/')
                explicit = rel.get('Type', '').rsplit('/', 1)[-1] in {'image', 'header', 'footer', 'hyperlink'}
                if (rel.get('TargetMode') == 'External' or resolved not in package
                        or (owner and explicit and rel.get('Id') not in references)):
                    root.remove(rel)
                else:
                    targets.append(resolved)
            graph[owner] = (name, targets)
            package[name] = ET.tostring(root, xml_declaration=True, encoding='UTF-8')
    reachable, pending = {'[Content_Types].xml'}, ['']
    visited = set()
    while pending:
        owner = pending.pop()
        if owner in visited:
            continue
        visited.add(owner)
        if owner:
            reachable.add(owner)
        if owner in graph:
            rels, targets = graph[owner]
            reachable.add(rels)
            pending.extend(targets)
    for name in list(package):
        if name not in reachable:
            del package[name]
    if 'word/document.xml' not in package:
        raise RedactorError('office_relationships', 'Word 主文档关系缺失，无法安全导出。')
    root = _xml(package['[Content_Types].xml'])
    for item in list(root):
        part_name = item.get('PartName')
        if part_name and part_name.lstrip('/') not in package:
            root.remove(item)
    package['[Content_Types].xml'] = ET.tostring(root, xml_declaration=True, encoding='UTF-8')


def _edit_map(edits):
    result = {}
    for edit in edits:
        result.setdefault(edit['segment_id'], []).append(edit)
    return result


def _safe_xlsx(document, edits, regions, output, runtime, restoring=False):
    source = Path(document['source_path'])
    raw = load_workbook(source, data_only=False, keep_links=False)
    values = load_workbook(source, data_only=True, keep_links=False)
    target = Workbook()
    target.remove(target.active)
    target.properties.creator = '准典本地脱敏'
    target.properties.lastModifiedBy = '准典本地脱敏'
    edit_map = _edit_map(edits)
    package = _read_package(source)
    image_notes=[]
    media_by_hash = {hashlib.sha256(data).hexdigest(): name for name,data in package.items() if '/media/' in name}
    try:
        used = set()
        for si, sheet in enumerate(raw.worksheets):
            title = apply_edits(sheet.title, edit_map.get(f'sheet:{si}:title', []))
            if len(title) > 31 or re.search(r'[\\*?:/\[\]]', title) or title.lower() in used:
                raise RedactorError('sheet_title', '替换后的工作表名称过长、重复或包含不支持字符，请调整代号。')
            used.add(title.lower())
            dest = target.create_sheet(title)
            dest.sheet_state = sheet.sheet_state
            dest.sheet_format = copy.copy(sheet.sheet_format)
            dest.freeze_panes = sheet.freeze_panes
            for key, dimension in sheet.column_dimensions.items():
                copied = copy.copy(dimension)
                copied.parent = dest
                copied._style = None
                if dimension.has_style:
                    copied.font, copied.fill = copy.copy(dimension.font), copy.copy(dimension.fill)
                    copied.border, copied.alignment = copy.copy(dimension.border), copy.copy(dimension.alignment)
                    copied.number_format = _safe_number_format(dimension.number_format, edit_map)
                dest.column_dimensions[key] = copied
            for key, dimension in sheet.row_dimensions.items():
                copied = copy.copy(dimension)
                copied.parent = dest
                copied._style = None
                if dimension.has_style:
                    copied.font, copied.fill = copy.copy(dimension.font), copy.copy(dimension.fill)
                    copied.border, copied.alignment = copy.copy(dimension.border), copy.copy(dimension.alignment)
                    copied.number_format = _safe_number_format(dimension.number_format, edit_map)
                dest.row_dimensions[key] = copied
            for cell in sheet._cells.values():
                if isinstance(cell, MergedCell):
                    continue
                value = cell.value
                if cell.data_type == 'f':
                    value_cell = values.worksheets[si][cell.coordinate]
                    if value_cell.value is None or value_cell.data_type == 'e':
                        raise RedactorError('formula_cache_missing', '存在缺失或错误的公式结果，请先本地重算并确认。')
                    value = value_cell.value
                selected = edit_map.get(f'sheet:{si}:cell:{cell.coordinate}', [])
                if selected and value is not None:
                    original_text = _cell_text(value)
                    value = apply_edits(original_text, selected)
                    # Only a complete amount token with explicit stored type is
                    # numeric again. Phone/ID/account identifiers stay strings.
                    if restoring and len(selected) == 1:
                        edit = selected[0]
                        scalar_type = edit.get('scalar_type')
                        if (edit['start'] == 0 and edit['end'] == len(original_text)
                                and original_text.startswith('〔金额_') and original_text.endswith('〕')
                                and scalar_type in {'int', 'float'}):
                            try:
                                number = int(value) if scalar_type == 'int' else float(value)
                                if not math.isfinite(number):
                                    raise ValueError('non-finite')
                                value = number
                            except (ValueError, OverflowError) as exc:
                                raise RedactorError('scalar_restore', '金额原值无法安全恢复为数值，请检查事项字典。') from exc
                new = dest.cell(cell.row, cell.column)
                new.value = value
                if isinstance(value, str):
                    new.data_type = 's'  # Never create formulas from replacement/original strings.
                if cell.has_style:
                    new.font, new.fill = copy.copy(cell.font), copy.copy(cell.fill)
                    new.border, new.alignment = copy.copy(cell.border), copy.copy(cell.alignment)
                    new.number_format, new.protection = _safe_number_format(cell.number_format, edit_map), copy.copy(cell.protection)
            for merged in sheet.merged_cells.ranges:
                dest.merge_cells(str(merged))
            for image in sheet._images:
                data = image._data()
                name = media_by_hash.get(hashlib.sha256(data).hexdigest())
                if not name:
                    raise RedactorError('image_identity', '无法对应表格内图片与复核结果，已阻止导出。')
                notes={}
                safe = _draw_media(data, name, document, edit_map, regions, runtime, notes)
                for note in notes.get(name,[]): image_notes.append([dest.title,f"图片标记 [{note['label']}]",note['text']])
                new_image = XLImage(io.BytesIO(safe))
                new_image.anchor = copy.deepcopy(image.anchor)
                # Original drawing names/descriptions are metadata, never copied.
                for attribute in ('pic', 'sp', 'graphicFrame', 'grpSp', 'cxnSp', 'contentPart'):
                    if hasattr(new_image.anchor, attribute):
                        setattr(new_image.anchor, attribute, None)
                dest.add_image(new_image)
            # Header/footer may contain sensitive strings outside cell grid: omit.
        if image_notes:
            title='图片替换说明';number=2
            while title.lower() in {s.title.lower() for s in target.worksheets}:
                title=f'图片替换说明{number}';number+=1
            note_sheet=target.create_sheet(title)
            note_sheet.append(['工作表','图片标记','完整替换文字'])
            for row in image_notes:
                note_sheet.append(row)
                for cell in note_sheet[note_sheet.max_row]: cell.data_type='s'
            note_sheet.column_dimensions['A'].width=24;note_sheet.column_dimensions['B'].width=28;note_sheet.column_dimensions['C'].width=90
        target.save(output)
    finally:
        raw.close()
        values.close()
        target.close()
    warnings=['已生成静态值副本；公式、批注、页眉页脚、名称及外部连接不随副本导出。']
    if image_notes: warnings.append('图片敏感文字已替换为编号，完整替代文字位于新增的图片替换说明工作表。')
    if any(r.get('kind') in {'seal','edge_seal'} for r in regions): warnings.append('印章框内重叠正文也被遮蔽，请核对原件。')
    return {'path':str(output),'warnings':warnings}


def export_office(document: dict, edits: list, regions: list, output: Path, work_dir: Path, runtime, *, restoring: bool = False) -> dict:
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    if any(i.get('blocking') for i in document.get('issues', [])):
        raise RedactorError('office_blocked', '文档存在尚未处理的问题，已阻止导出。')
    if document['kind'] == 'docx' and document.get('metadata', {}).get('restoring', False) != restoring:
        raise RedactorError('office_mode', 'Word 复核模式已经改变，请按脱敏或还原模式重新读取文件。')
    package = _read_package(Path(document['source_path']))
    if any(i['blocking'] for i in _unsupported(package, document['kind'], restoring)):
        raise RedactorError('office_blocked', '文档包含不支持的嵌入对象，已阻止导出。')
    known = {s['id'] for s in document['segments']}
    if any(e['segment_id'] not in known for e in edits):
        raise RedactorError('stale_edits', '文档或替换位置已经改变，请重新复核。')
    for region in regions:
        media = region.get('media')
        if not media or media not in package or '/media/' not in media:
            raise RedactorError('region_media', 'Office 框选必须对应实际内嵌图片；请在图片预览中重新框选。')
        box = region.get('bbox', [])
        if len(box) != 4 or not all(isinstance(v,(int,float)) and math.isfinite(v) for v in box):
            raise RedactorError('region_invalid', '图片遮蔽区域无效。')
        image = _load_image(package[media])
        if not (0 <= box[0] < box[2] <= image.width and 0 <= box[1] < box[3] <= image.height):
            raise RedactorError('region_bounds', '图片遮蔽区域超出实际图像，请重新框选。')
    expected = document.get('metadata', {}).get('source_sha256')
    if expected and hashlib.sha256(Path(document['source_path']).read_bytes()).hexdigest() != expected:
        raise RedactorError('source_changed', '源文件已经改变，请重新导入。')
    temp = output.with_name(output.name + '.pending')
    try:
        if document['kind'] == 'docx':
            result = _safe_docx(document, edits, regions, temp, runtime, restoring)
        else:
            result = _safe_xlsx(document, edits, regions, temp, runtime, restoring)
        temp.replace(output)
        result['path'] = str(output)
        return result
    finally:
        temp.unlink(missing_ok=True)


def office_text(path: Path, *, include_metadata: bool = True) -> list[str]:
    """Independent package-wide extraction, including hidden text and attributes."""
    package = _read_package(Path(path))
    result = []
    for name, data in sorted(package.items()):
        if not (name.endswith('.xml') or name.endswith('.rels')):
            continue
        root = _xml(data)
        # Inspect the raw package without the analysis/export sanitizers. Each
        # text node belongs only to its nearest paragraph: aggregating all
        # descendants duplicates nested text boxes, and appending the individual
        # nodes again double-counts intentionally retained occurrences.
        paragraph_nodes = {}
        consumed = set()
        if name.startswith('word/'):
            for node in root.iter():
                if node.tag not in TEXT_TAGS:
                    continue
                paragraph = next((p for p in node.iterancestors() if p.tag == P_TAG), None)
                if paragraph is not None:
                    paragraph_nodes.setdefault(paragraph, []).append(node)
                    consumed.add(node)
            for nodes in paragraph_nodes.values():
                # Preserve cross-run words, including hidden/deleted raw text.
                text = ''.join(node.text or '' for node in nodes)
                if text:
                    result.append(text)
        for node in root.iter():
            if node not in consumed and node.text and node.text.strip():
                result.append(node.text)
            if include_metadata:
                result.extend(v for v in node.attrib.values() if v)
    return result
