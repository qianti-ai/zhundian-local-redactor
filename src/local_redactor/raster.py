"""Render, OCR and rebuild documents without copying any original PDF objects."""
from __future__ import annotations

import hashlib
import unicodedata
from contextlib import closing
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps, ImageSequence

from .errors import RedactorError
from .textops import apply_edits
from .visual_redaction import read_image, visual_candidates, visual_notices, render_replacements, mask_box
from .ocr_geometry import image_parts, ocr_location, replacement_items

PROCESSING_DPI = 180


def _intersection(a, b):
    return max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(0, min(a[3], b[3]) - max(a[1], b[1]))


def _native_segments(path: Path, pages: list, password=None, *, include_rotated=False) -> list[dict]:
    """Supplement OCR in non-overlapping areas, using original glyph geometry."""
    import pypdfium2 as pdfium
    result = []
    with pdfium.PdfDocument(str(path), password=password) as pdf:
        for pi in range(len(pdf)):
            with closing(pdf[pi]) as page:
                if page.get_rotation() != 0 and not include_rotated:
                    # OCR uses rendered rotation; avoid supplementing with unrotated glyph boxes.
                    continue
                tp = page.get_textpage()
                try:
                    lines = []
                    coordinates = pdfium.PdfPosConv(page, (0, 0, pages[pi]['width'], pages[pi]['height'], 0))
                    for ci in range(tp.count_chars()):
                        text = tp.get_text_range(ci, 1)
                        if not text or text in '\r\n\t':
                            continue
                        left, bottom, right, top = tp.get_charbox(ci)
                        corners = [coordinates.to_bitmap(x, y) for x, y in
                                   ((left, bottom), (right, bottom), (left, top), (right, top))]
                        box = [min(p[0] for p in corners), min(p[1] for p in corners),
                               max(p[0] for p in corners), max(p[1] for p in corners)]
                        if (box[0] < 0 or box[1] < 0 or box[2] > pages[pi]['width'] or box[3] > pages[pi]['height']):
                            continue
                        # Font bounds keep underscores/digits in the same logical line;
                        # tight ink boxes incorrectly split reversible placeholders.
                        loose_left, loose_bottom, loose_right, loose_top = tp.get_charbox(ci, loose=True)
                        advance = box
                        if include_rotated:
                            # A colon or bracket may occupy only a few pixels of a
                            # full-width character cell. Use the cell for exact
                            # OCR matching only, never as the pixel erase mask.
                            x0, _ = coordinates.to_bitmap(loose_left, loose_bottom)
                            x1, _ = coordinates.to_bitmap(loose_right, loose_top)
                            if 0 < abs(x1-x0) <= 2 * max(1, box[3]-box[1]):
                                advance = [min(x0, x1, box[0]), box[1], max(x0, x1, box[2]), box[3]]
                        center = (loose_bottom + loose_top) / 2
                        matched = next((line for line in reversed(lines[-8:])
                                        if abs(line['center'] - center) < max(1.6, (loose_top-loose_bottom) * .4)), None)
                        if matched is None:
                            matched = {'center': center, 'chars': []}
                            lines.append(matched)
                        matched['chars'].append((box, text, left, advance))
                    for li, line in enumerate(lines):
                        chars = sorted(line['chars'], key=lambda c: c[2])
                        box = [min(c[0][0] for c in chars), min(c[0][1] for c in chars),
                               max(c[0][2] for c in chars), max(c[0][3] for c in chars)]
                        location = {'page': pi, 'bbox': box, 'native': True, 'confidence': 1.0,
                                    'native_character_boxes': [c[0] for c in chars for _ in c[1]]}
                        if include_rotated:
                            # A native line may span image-only words or separate columns.
                            # Mask individual glyphs on return OCR, never the intervening area.
                            location['native_mask_boxes'] = [c[0] for c in chars if not c[1].isspace()]
                            location['native_match_boxes'] = [c[3] for c in chars for _ in c[1]]
                        result.append({'id': f'p{pi}:native{li}', 'text': ''.join(c[1] for c in chars),
                                       'location': location})
                finally:
                    tp.close()
    return result


def _matching_ocr_boxes(records, native_segments):
    """Find OCR boxes that correspond to a spatially nearby native substring.

    A searchable scan's hidden layer can be offset from its visible pixels. Only
    a whole OCR record matching a native substring may enlarge the erase area;
    a record containing additional image words is never erased as a whole.
    Normalization is solely for locating duplicate pixels, never token recovery.
    """
    brackets = str.maketrans({'〔':'[', '〕':']', '【':'[', '】':']'})

    def normalize(character):
        return ''.join(unicodedata.normalize('NFKC', character).translate(brackets).split())

    candidates = []
    for segment in native_segments:
        letters, boxes = [], []
        loc = segment['location']
        for character, box in zip(segment['text'], loc.get('native_match_boxes', loc['native_character_boxes'])):
            normalized = normalize(character)
            letters.append(normalized)
            boxes.extend([box] * len(normalized))
        candidates.append((''.join(letters), boxes))
    matched_boxes = []
    for record in records:
        value = normalize(record['text'])
        if len(value) < 3:
            continue
        ocr = record['bbox']
        for native, boxes in candidates:
            start = native.find(value)
            found = False
            while start >= 0:
                glyphs = boxes[start:start+len(value)]
                bound = [min(b[0] for b in glyphs), min(b[1] for b in glyphs),
                         max(b[2] for b in glyphs), max(b[3] for b in glyphs)]
                nw, ow = max(1,bound[2]-bound[0]), max(1,ocr[2]-ocr[0])
                nh, oh = max(1,bound[3]-bound[1]), max(1,ocr[3]-ocr[1])
                horizontal = max(0, min(bound[2],ocr[2])-max(bound[0],ocr[0]))
                center_delta = abs((bound[1]+bound[3]-ocr[1]-ocr[3])/2)
                if horizontal / min(nw,ow) >= .65 and center_delta <= max(nh,oh)*.85 and ow <= nw*1.75+6:
                    matched_boxes.append(ocr)
                    found = True
                    break
                start = native.find(value, start+1)
            if found:
                break
    return matched_boxes


def analyze_raster(path: Path, work_dir: Path, runtime, password: str | None = None,
                   *, prefer_native: bool = False, validation: bool = False) -> dict:
    path, work_dir = Path(path), Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    is_pdf = path.suffix.lower() == '.pdf'
    pages, segments, issues = [], [], []
    visual_regions = []
    if is_pdf:
        pages = runtime.render_pdf(path, work_dir / 'pages', dpi=PROCESSING_DPI, password=password)
    else:
        try:
            with Image.open(path) as source:
                for index, frame in enumerate(ImageSequence.Iterator(source)):
                    image = ImageOps.exif_transpose(frame.copy()).convert('RGB')
                    target = work_dir / f'page-{index + 1:06d}.png'
                    image.save(target, format='PNG')
                    pages.append({'path': str(target), 'width': image.width, 'height': image.height,
                                  'width_pt': image.width * 72 / PROCESSING_DPI,
                                  'height_pt': image.height * 72 / PROCESSING_DPI, 'dpi': PROCESSING_DPI})
        except Exception:
            raise RedactorError('image_read', '无法读取图片或其中某一帧，文件未完成。') from None
    if not pages:
        raise RedactorError('empty_document', '文件没有可处理页面。')
    for index, page in enumerate(pages):
        with Image.open(page['path']) as image:
            records,candidates=read_image(image, runtime, returning=prefer_native, validation=validation)
            visual_regions.extend(visual_candidates(candidates,page=index))
        low = 0
        for n, record in enumerate(records):
            if not record['text'].strip():
                continue
            if record['confidence'] < .8:
                low += 1
            segments.append({'id': f'p{index}:ocr{n}', 'text': record['text'],
                             'location': ocr_location(record, page=index)})
        if low:
            issues.append({'code': 'ocr_low', 'message': f'第 {index + 1} 页有 {low} 处低置信文字，请对照原页复核。', 'blocking': False})
        if not records:
            issues.append({'code': 'ocr_empty', 'message': f'第 {index + 1} 页未识别到文字，请检查图片、签名和印章。', 'blocking': False})
    validation_segments=list(segments) if validation else []
    validation_fragments=[]
    if is_pdf:
        # Native extraction is supplementary. It never replaces mandatory page OCR.
        try:
            native = _native_segments(path, pages, password, include_rotated=prefer_native)
            page_segments = {}
            for seg in segments:
                page_segments.setdefault(seg['location']['page'], []).append(seg)
            if prefer_native:
                # Restoration must preserve exact native token characters, rather
                # than OCR's lookalikes. Re-OCR the rest of the actual page after
                # masking native glyphs: a single OCR line may contain BOTH native
                # and image-only text, so dropping overlapping OCR boxes loses data.
                native_by_page = {}
                for seg in native:
                    native_by_page.setdefault(seg['location']['page'], []).append(seg)
                retained = []
                for pi, page in enumerate(pages):
                    originals = native_by_page.get(pi, [])
                    if not originals:
                        retained.extend(page_segments.get(pi, []))
                        continue
                    with Image.open(page['path']) as source:
                        uncovered = source.convert('RGB')
                    draw = ImageDraw.Draw(uncovered)
                    boxes = []
                    for original in originals:
                        boxes.extend(original['location']['native_mask_boxes'])
                    boxes.extend(_matching_ocr_boxes(
                        [{'text':s['text'], 'bbox':s['location']['bbox']} for s in page_segments.get(pi,[])], originals))
                    for x0, y0, x1, y1 in boxes:
                        draw.rectangle([max(0, x0-3), max(0, y0-3),
                                        min(uncovered.width, x1+3), min(uncovered.height, y1+3)], fill='white')
                    records = runtime.ocr(uncovered)
                    fragment_count=0
                    for n, record in enumerate(records):
                        if not record['text'].strip():
                            continue
                        if validation:
                            # Removing text-layer glyphs leaves pieces of strokes.
                            # Inspect even weak fragments for residuals, but never
                            # insert those OCR guesses into the outgoing AI text.
                            validation_fragments.append(record['text'])
                            if record['confidence'] < .8:
                                fragment_count+=1
                                continue
                        if record['confidence'] < .8:
                            raise RedactorError('return_ocr_low', f'第 {pi+1} 页图片文字识别不可靠，未生成还原稿；请提供更清晰的返回文件。')
                        retained.append({'id':f'p{pi}:uncovered{n}', 'text':record['text'],
                                         'location':{'page':pi, 'bbox':record['bbox'], 'ocr':True,
                                                     'confidence':record['confidence']}})
                    if fragment_count:
                        issues.append({'code':'ocr_fragments','blocking':False,
                                       'message':f'第 {pi+1} 页复查发现 {fragment_count} 处低置信图像碎片，已检查残留且未写入 AI 文本，请对照页面复核。'})
                segments = sorted(native + retained, key=lambda s: (s['location']['page'],
                                  s['location']['bbox'][1], s['location']['bbox'][0]))
            else:
                for seg in native:
                    box = seg['location']['bbox']
                    area = max(1, (box[2] - box[0]) * (box[3] - box[1]))
                    if not any(_intersection(box, s['location']['bbox']) / area > .2
                               for s in page_segments.get(seg['location']['page'], [])):
                        segments.append(seg)
        except Exception as exc:
            if prefer_native:
                if isinstance(exc, RedactorError):
                    raise
                raise RedactorError('return_pdf_text', '返回 PDF 的文字提取未完成，未生成还原稿；请检查文件或转换为 Word 后重试。') from None
            issues.append({'code': 'native_text_failed', 'message': '原生文字定位不可用，已逐页进行 OCR；请复核文字。', 'blocking': False})
    if not (validation or prefer_native):
        issues.extend(visual_notices(visual_regions,segments))
    checks = {'validation_regions':visual_regions,'validation_fragments':validation_fragments} if validation else {}
    if validation:
        visual_regions = []
    return {**checks,'validation_segments':validation_segments, 'visual_regions':visual_regions, 'kind': 'pdf' if is_pdf else 'image', 'source_path': str(path), 'segments': segments,
            'pages': pages, 'issues': issues,
            'metadata': {'dpi': PROCESSING_DPI, 'page_count': len(pages), 'raster_rebuilt': True,
                         'native_text_preferred': prefer_native}}


def _draw_fit(draw, box, text, font_path):
    width, height = max(1, box[2] - box[0] - 2), max(1, box[3] - box[1] - 2)
    size = max(6, int(height * .8))
    font = ImageFont.truetype(str(font_path), size)
    while size > 5 and draw.textlength(text, font=font) > width:
        size -= 1
        font = ImageFont.truetype(str(font_path), size)
    if draw.textlength(text, font=font) > width:
        # Fit to a temporary layer, so long stable tokens cannot overrun adjoining text.
        natural = max(1, int(draw.textlength(text, font=font)) + 2)
        layer = Image.new('RGB', (natural, max(8, int(height))), 'white')
        ImageDraw.Draw(layer).text((0, 0), text, font=font, fill='black', anchor='lt')
        target_size = (int(width), max(1, int(height)))
        xscale, yscale = target_size[0]/layer.width, target_size[1]/layer.height
        position = (int(box[0])+1, int(box[1])+1)
        return {'layer': layer.resize(target_size), 'position': position,
                'font_size':size*yscale, 'baseline':position[1]-font.getbbox(text,anchor='ls')[1]*yscale,
                'width':draw.textlength(text,font=font)*xscale}
    draw.text((box[0] + 1, box[1] + 1), text, font=font, fill='black', anchor='lt')
    return {'layer':None, 'position':(box[0]+1,box[1]+1), 'font_size':size,
            'baseline':box[1]+1-font.getbbox(text,anchor='ls')[1],
            'width':draw.textlength(text,font=font)}


def export_raster(document: dict, edits: list, regions: list, output: Path,
                  work_dir: Path, runtime) -> dict:
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.pdfgen import canvas
    from reportlab.lib.utils import ImageReader

    output, work_dir = Path(output), Path(work_dir)
    output.parent.mkdir(parents=True, exist_ok=True)
    work_dir.mkdir(parents=True, exist_ok=True)
    font_path = runtime.font_path()
    font_name = 'ZD_' + hashlib.sha256(str(font_path).encode()).hexdigest()[:12]
    if font_name not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont(font_name, str(font_path)))
    by_id = {s['id']: s for s in document['segments']}
    for region in regions:
        if not isinstance(region.get('page'), int) or not 0 <= region['page'] < len(document['pages']):
            raise RedactorError('region_invalid', '框选区域对应的页面已失效，请重新复核。')
    groups = {}
    for edit in edits:
        if edit['segment_id'] not in by_id:
            raise RedactorError('stale_edit', '脱敏文字位置已失效，请重新复核。')
        groups.setdefault(edit['segment_id'], []).append(edit)
    segments = []
    for seg in document['segments']:
        for part, prepared in image_parts(seg, groups.get(seg['id'], [])):
            segments.append(part)
            if prepared:
                groups[part['id']] = prepared
    clean = {s['id']: apply_edits(s['text'], groups.get(s['id'], [])) for s in segments}
    for seg in segments:
        if seg['location'].get('native') and seg['id'] in groups:
            # Native layers can contain invisible originals. Only approved replacement
            # tokens are rendered for native-only detections, never untouched source text.
            clean[seg['id']] = ' '.join(e['replacement'] for e in groups[seg['id']])
    pdf = canvas.Canvas(str(output), pageCompression=1, invariant=1)
    pdf.setTitle('脱敏材料')
    pdf.setAuthor('')
    masked_pages = []
    expanded_count = 0
    try:
        for pi, page in enumerate(document['pages']):
            with Image.open(page['path']) as source:
                image = source.convert('RGB')
            local = [s for s in segments if s['location'].get('page') == pi]
            region_boxes=[]
            for region in regions:
                if region.get('page')!=pi: continue
                box=region['bbox']
                if len(box)!=4 or not(0<=box[0]<box[2]<=image.width and 0<=box[1]<box[3]<=image.height):
                    raise RedactorError('region_invalid','框选区域不在页面范围内。')
                region_boxes.append(box)
            items=[item for seg in local if seg['id'] in groups
                   for item in replacement_items(seg, groups[seg['id']])]
            partial={item['id'] for item in items if item.get('partial')}
            mask_boxes=[(item['id'],mask_box(image,item)) for item in items]
            image,text_layouts,overflow=render_replacements(image,items,region_boxes,font_path)
            expanded_count+=bool(overflow)
            rendered = work_dir / f'masked-{pi + 1:06d}.png'
            image.save(rendered, format='PNG')
            sx=page.get('width_pt',page['width']*72/PROCESSING_DPI)/page['width']
            sy=page.get('height_pt',page['height']*72/PROCESSING_DPI)/page['height']
            pw,ph=image.width*sx,image.height*sy
            masked_pages.append({**page,'path':str(rendered),'width':image.width,'height':image.height,'width_pt':pw,'height_pt':ph})
            pdf.setPageSize((pw, ph))
            pdf.drawImage(ImageReader(image), 0, 0, width=pw, height=ph)
            for seg in local:
                box = seg['location']['bbox']
                if seg['location'].get('native') and seg['id'] not in groups:
                    continue
                layouts = text_layouts.get(seg['id'])
                covered = (any(_intersection(box, r) for r in region_boxes) or
                           any(owner != seg['id'] and _intersection(box, r) for owner,r in mask_boxes))
                if covered and not layouts:
                    continue
                text = clean[seg['id']]
                if not text:
                    continue
                sx, sy = pw / image.width, ph / image.height
                if seg['id'] in partial and not covered:
                    # Keep unchanged field labels in the searchable layer
                    # while never reintroducing a span covered by a mask.
                    if not any(item['id']==seg['id'] for item in overflow):
                        layouts = None
                    else:
                        # Footnotes already carry the approved tokens. Add
                        # only untouched runs to the original line.
                        layouts = list(layouts or [])
                        cursor = 0
                        chars = seg['location']['char_boxes']
                        for edit in sorted(groups[seg['id']],key=lambda e:e['start']) + [{'start':len(chars),'end':len(chars)}]:
                            end = edit['start']
                            if end > cursor:
                                size=max(1,(box[3]-box[1])*.8)
                                layouts.append({'text':seg['text'][cursor:end], 'position':(chars[cursor][0],box[1]),
                                                'width':chars[end-1][2]-chars[cursor][0], 'font_size':size,
                                                'baseline':box[1]+pdfmetrics.getAscent(font_name,size*sy)/sy})
                            cursor = edit['end']
                if layouts is None:
                    size=max(1,(box[3]-box[1])*(.94 if seg['id'] in partial else .8))
                    layouts=[{'text':text,'font_size':size,'position':(box[0],box[1]),
                              'baseline':box[1]+pdfmetrics.getAscent(font_name,size*sy)/sy,
                              'width':box[2]-box[0]}]
                for layout in layouts:
                    size=layout['font_size']*sy
                    obj=pdf.beginText(layout['position'][0]*sx,ph-layout['baseline']*sy)
                    obj.setFont(font_name,size)
                    natural=pdfmetrics.stringWidth(layout['text'],font_name,size)
                    obj.setHorizScale(max(1,layout['width']*sx/max(natural,.01)*100))
                    obj.setTextRenderMode(3);obj.textOut(layout['text']);pdf.drawText(obj)
            pdf.showPage()
        pdf.save()
    except Exception:
        output.unlink(missing_ok=True)
        raise
    warnings=['PDF 已按页面外观重建；不保留原附件、交互对象或数字签名。']
    if expanded_count: warnings.append(f'{expanded_count} 页因原位空间不足，完整替换文字已放在扩展说明区；原位敏感像素已擦除并标号。')
    if any(r.get('kind') in {'seal','edge_seal'} for r in regions): warnings.append('印章/骑缝章已遮蔽；框内重叠正文也被遮蔽，请核对原件。')
    return {'path':str(output),'pages':masked_pages,'warnings':warnings}
