"""Display-only character geometry for reviewing actual rendered documents.

Word previews are display-only. OCR spans use the same calibrated character
coordinates as raster redaction. Proportional estimates on old scans never
authorize an export mask or a drag selection.
"""
from __future__ import annotations

import math
import unicodedata
from collections import Counter
from contextlib import closing


LOCATION_VERSION = 2


def _valid_box(box):
    return (isinstance(box, (list, tuple)) and len(box) == 4
            and all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in box)
            and 0 <= box[0] < box[2] and 0 <= box[1] < box[3])


def _union(boxes):
    boxes = [box for box in boxes if _valid_box(box)]
    if not boxes:
        return None
    return [min(b[0] for b in boxes), min(b[1] for b in boxes),
            max(b[2] for b in boxes), max(b[3] for b in boxes)]


def _pdf_characters(pdf_path, pages, *, cell_gaps=None):
    """Return non-whitespace Unicode characters, pixel boxes and line boundaries.

    PDFium's text indices can be UTF-16 code units. Reading one text-range unit
    drops supplementary characters, so read the raw values and combine surrogate
    pairs before assigning Python character indices.
    """
    import pypdfium2 as pdfium

    letters, positions, starts, ends = [], [], set(), set()
    with pdfium.PdfDocument(str(pdf_path)) as pdf:
        if len(pdf) > len(pages):
            raise ValueError('Preview page count differs from PDF')
        for pi in range(len(pdf)):
            info = pages[pi]
            width, height = info['width'], info['height']
            if info.get('media') or width <= 0 or height <= 0:
                raise ValueError('Preview page dimensions unavailable')
            with closing(pdf[pi]) as page, closing(page.get_textpage()) as textpage:
                conversion = pdfium.PdfPosConv(page, (0, 0, width, height, 0))
                raw = []
                pixel_height = page.get_height() / height
                for index in range(textpage.count_chars()):
                    code = int(pdfium.raw.FPDFText_GetUnicode(textpage, index))
                    try:
                        left, bottom, right, top = textpage.get_charbox(index)
                        # A thin glyph (e.g. an underscore) can round to zero
                        # image rows. Ask PDFium for that same glyph's font box.
                        if 0 < top - bottom < pixel_height and left < right:
                            left, bottom, right, top = textpage.get_charbox(index, loose=True)
                        corners = [conversion.to_bitmap(x, y) for x, y in
                                   ((left, bottom), (left, top), (right, bottom), (right, top))]
                        box = [min(p[0] for p in corners), min(p[1] for p in corners),
                               max(p[0] for p in corners), max(p[1] for p in corners)]
                        if not _valid_box(box) or box[2] > width or box[3] > height:
                            box = None
                    except (ValueError, RuntimeError):
                        box = None
                    raw.append((code, box))
                index, line_start = 0, True
                while index < len(raw):
                    code, box = raw[index]
                    index += 1
                    if 0xD800 <= code <= 0xDBFF and index < len(raw) and 0xDC00 <= raw[index][0] <= 0xDFFF:
                        low, low_box = raw[index]
                        index += 1
                        code = 0x10000 + ((code - 0xD800) << 10) + low - 0xDC00
                        box = _union([box, low_box])
                    character = chr(code) if 0 < code <= 0x10FFFF and not 0xD800 <= code <= 0xDFFF else '\ufffd'
                    if character.isspace():
                        if character in '\r\n\v\f\x85\u2028\u2029':
                            ends.add(len(letters))
                            line_start = True
                        elif cell_gaps is not None and not line_start:
                            cell_gaps.add(len(letters))
                        continue
                    if line_start:
                        starts.add(len(letters))
                    elif cell_gaps is not None and box and positions[-1]:
                        # Some PDF writers separate columns by moving the text
                        # cursor, without emitting a space between text runs.
                        _, _, y0, x1, y1 = positions[-1]
                        if box[0] - x1 >= max(y1 - y0, box[3] - box[1]):
                            cell_gaps.add(len(letters))
                    line_start = False
                    letters.append(character)
                    positions.append([pi, *box] if box is not None else None)
                ends.add(len(letters))
    return ''.join(letters), positions, starts, ends


def _joined_table_match(index, offset, values, rows, rendered, starts, ends, gaps, frequencies):
    """Verify both ends of a cell when PDFium ran neighbouring cells together.

    Walk whole source paragraphs outwards to actual line boundaries. A space
    alone is insufficient evidence, as is a prefix/suffix of another cell.
    One cell can span several lines, so only the outer boundaries matter.
    """
    row = rows[index]
    if row is None:
        return False
    left, right = offset, offset + len(values[index])
    i = index
    while left not in starts:
        i -= 1
        if left not in gaps or i < 0 or rows[i] != row or not values[i]:
            return False
        if not rendered.endswith(values[i], 0, left):
            return False
        left -= len(values[i])
    i = index
    while right not in ends:
        i += 1
        if right not in gaps or i >= len(rows) or rows[i] != row or not values[i]:
            return False
        if not rendered.startswith(values[i], right):
            return False
        right += len(values[i])
    # A competing source paragraph may itself explain this entire line.
    return rendered[left:right] not in frequencies


def _without_page_numbers(rendered, positions, starts, ends, pages):
    """Alternate display index only for a paragraph broken by a page number."""
    omit = set()
    for start in starts:
        if not start or not positions[start]:
            continue
        page = positions[start][0]
        number = str(page + 1)
        end = start + len(number)
        if end >= len(rendered) or end not in ends or not rendered.startswith(number, start):
            continue
        left, right = positions[start-1], positions[end]
        if not left or not right or right[0] != left[0] + 1 or page not in (left[0],right[0]):
            continue
        height = pages[page]['height']
        if all(box and box[0] == page and (box[4] <= height * .1 or box[2] >= height * .9)
               for box in positions[start:end]):
            omit.update(range(start, end))
    if not omit:
        return None
    indices = [i for i in range(len(positions)) if i not in omit]
    return ''.join(rendered[i] for i in indices), indices


def _across_pages(value, alternate, starts, ends):
    if not alternate or not value:
        return None
    text, indices = alternate
    offset = text.find(value)
    if offset < 0 or text.find(value, offset+1) >= 0:
        return None
    chosen = indices[offset:offset+len(value)]
    if (chosen[0] in starts and chosen[-1]+1 in ends
            and chosen[-1]-chosen[0]+1 > len(value)):
        return chosen
    return None


def attach_word_preview_locations(pdf_path, pages, segments):
    """Attach exact, unique paragraph matches to the original Word segments.

    ``location.preview_characters`` has exactly ``len(segment['text'])`` entries.
    Each is ``None`` or ``[page, x0, y0, x1, y1]`` in preview-image pixels. Original
    whitespace remains unmapped. Repeated paragraphs, including repeated headers,
    deliberately receive no position; no source/export text or bbox is changed.

    Returned metadata contains counts and reason codes only, never source text.
    A partial/unavailable result is a request to retain the plain-text fallback.
    """
    eligible = [s for s in segments if str(s.get('location', {}).get('part', '')).startswith('word/')
                and isinstance(s.get('text'), str)]
    normalized = [''.join(c for c in s['text'] if not c.isspace()) for s in eligible]
    frequencies = Counter(normalized)
    rows = [(loc['part'], loc.get('table_row')) if loc.get('table_cell') else None
            for loc in (s['location'] for s in eligible)]
    issues, located_segments, located_characters = [], 0, 0
    for segment in eligible:
        segment['location']['preview_characters'] = [None] * len(segment['text'])
    failure = None
    gaps = set()
    try:
        rendered, positions, starts, ends = _pdf_characters(pdf_path, pages, cell_gaps=gaps)
    except Exception:
        # Preview indexing is optional; it must not prevent source text review.
        rendered, positions, starts, ends = '', [], set(), set()
        failure = 'pdf_preview_unavailable'
    alternate = _without_page_numbers(rendered, positions, starts, ends, pages)
    for index, segment in enumerate(eligible):
        value = normalized[index]
        reason = failure
        if reason is None and not value:
            reason = 'no_visible_characters'
        if reason is None and frequencies[value] > 1:
            reason = 'duplicate_source_paragraph'
        matches, had_substring = [], False
        if reason is None:
            offset = rendered.find(value)
            while offset >= 0:
                had_substring = True
                if ((offset in starts and offset + len(value) in ends)
                        or _joined_table_match(index, offset, normalized, rows, rendered,
                                               starts, ends, gaps, frequencies)):
                    matches.append(offset)
                    if len(matches) > 1:
                        break
                offset = rendered.find(value, offset + 1)
            if not matches:
                selected = None if had_substring else _across_pages(value, alternate, starts, ends)
                if not selected:
                    reason = 'unreliable_paragraph_boundary' if had_substring else 'text_not_found'
            elif len(matches) > 1:
                reason = 'ambiguous_rendered_paragraph'
            else:
                selected = range(matches[0], matches[0]+len(value))
        if reason is None:
            cursor = iter(selected)
            for source_index, character in enumerate(segment['text']):
                if not character.isspace():
                    segment['location']['preview_characters'][source_index] = positions[next(cursor)]
            found = sum(p is not None for p in segment['location']['preview_characters'])
            located_characters += found
            if found == len(value):
                located_segments += 1
            else:
                reason = 'glyph_position_unavailable'
        if reason is not None:
            issues.append({'segment_id': segment['id'], 'reason': reason})
    status = ('complete' if eligible and located_segments == len(eligible)
              else 'partial' if located_characters else 'unavailable')
    return {'preview_location_version': LOCATION_VERSION, 'preview_location_status': status,
            'preview_located_segments': located_segments,
            'preview_unlocated_segments': len(eligible) - located_segments,
            'preview_located_characters': located_characters,
            'preview_location_issues': issues}


def _page_index(document, location):
    pages = document.get('pages', [])
    if location.get('media'):
        matches = [index for index, page in enumerate(pages) if page.get('media') == location['media']]
        return matches[0] if len(matches) == 1 else None
    index = location.get('page')
    return index if isinstance(index, int) and not isinstance(index, bool) and 0 <= index < len(pages) else None


def _merge_exact(positions):
    result = []
    for page, *box in positions:
        previous = result[-1] if result else None
        if previous and previous['page'] == page:
            before = previous['bbox']
            overlap = min(box[3], before[3]) - max(box[1], before[1])
            height = min(box[3] - box[1], before[3] - before[1])
            gap = max(box[0] - before[2], before[0] - box[2], 0)
            if overlap >= height * .4 and gap <= max(box[3] - box[1], before[3] - before[1]) * 1.5:
                previous['bbox'] = _union([before, box])
                continue
        result.append({'page': page, 'bbox': list(box), 'precision': 'exact'})
    return result


def _weight(character):
    if unicodedata.combining(character) or character in ('\u200d', '\ufe0f'):
        return 0.0
    if character.isspace():
        return .6
    return 2.0 if unicodedata.east_asian_width(character) in ('W', 'F') else 1.0


def page_selections(document, page_index, bbox):
    """Project a rectangular drag into one or more original Unicode spans."""
    if not _valid_box(bbox) or not 0 <= page_index < len(document.get('pages', [])):
        return []
    selections = []
    for seg in document.get('segments', []):
        loc, text = seg.get('location', {}), seg.get('text', '')
        if loc.get('sheet') or not text or seg.get('raw_text', text) != text:
            continue
        positions = loc.get('preview_characters')
        if not positions:
            if _page_index(document, loc) != page_index:
                continue
            boxes = loc.get('char_boxes') or loc.get('native_character_boxes') or []
            positions = [[page_index, *b] if _valid_box(b) else None for b in boxes]
        if len(positions) != len(text):
            continue
        active = None
        for index, position in enumerate(positions):
            if text[index].isspace():
                continue
            hit = False
            if position and len(position) == 5 and position[0] == page_index and _valid_box(position[1:]):
                _, x0, y0, x1, y1 = position
                # Require the horizontal centre, allowing thin drags through
                # the character rather than requiring a full-height rectangle.
                hit = (bbox[0] <= (x0+x1)/2 < bbox[2] and
                       min(y1,bbox[3]) > max(y0,bbox[1]))
            if not hit:
                active = None
            elif active is None:
                active = {'segment_id':seg['id'], 'start':index, 'end':index+1}
                selections.append(active)
            else:
                active['end'] = index+1
    return selections


def finding_rects(document, finding):
    """Return display rectangles for a finding without mutating the document.

    Exact character arrays are preferred. OCR line boxes are subdivided with
    rough character-width weights and labelled ``ocr_estimate``. These estimates
    never replace the original region used by the redaction/export pipeline.
    """
    segment = next((s for s in document.get('segments', []) if s.get('id') == finding.get('segment_id')), None)
    if segment is None:
        return []
    text, location = segment.get('text', ''), segment.get('location', {})
    start, end = finding.get('start'), finding.get('end')
    if (not isinstance(start, int) or isinstance(start, bool) or not isinstance(end, int) or isinstance(end, bool)
            or not 0 <= start < end <= len(text) or location.get('sheet')):
        return []
    if finding.get('original') is not None and finding['original'] != text[start:end]:
        return []
    indices = [index for index in range(start, end) if not text[index].isspace()]
    if not indices:
        return []
    pages = document.get('pages', [])
    preview = location.get('preview_characters')
    if isinstance(preview, list) and len(preview) == len(text):
        chosen = [preview[index] for index in indices]
        if all(isinstance(p, (list, tuple)) and len(p) == 5 and isinstance(p[0], int)
               and 0 <= p[0] < len(pages) and _valid_box(p[1:]) for p in chosen):
            return _merge_exact(chosen)
    page = _page_index(document, location)
    if page is not None and location.get('ocr_parts'):
        from .ocr_geometry import character_box, image_parts
        rectangles = []
        for part, local in image_parts(segment, [{'start':start,'end':end,'replacement':''}]):
            for edit in local:
                selected = character_box(part, edit['start'], edit['end'])
                rectangles.append({'page':page,'bbox':selected or part['location']['bbox'],
                                   'precision':'exact' if selected else 'ocr_estimate'})
        return rectangles
    if page is not None and location.get('ocr'):
        from .ocr_geometry import character_box
        selected = character_box(segment, start, end)
        if selected is not None and location.get('char_boxes'):
            return [{'page':page, 'bbox':selected, 'precision':'exact'}]
        if location.get('ocr_fallback') or location.get('char_boxes'):
            line = location.get('bbox')
            return [{'page':page, 'bbox':line, 'precision':'ocr_estimate'}] if _valid_box(line) else []
    native = location.get('native_character_boxes')
    if page is not None and isinstance(native, list) and len(native) == len(text):
        chosen = [native[index] for index in indices]
        if all(_valid_box(box) for box in chosen):
            return _merge_exact([[page, *box] for box in chosen])
    box = location.get('bbox')
    if page is None or not _valid_box(box):
        return []
    lines = text.splitlines(keepends=True)
    if (len(lines) == 1 and sum(not c.isspace() for c in text) > 1
            and box[3] - box[1] > (box[2] - box[0]) * 1.5):
        # Without character boxes, a tall line may be vertical or rotated text.
        # A horizontal subdivision would point at the wrong original pixels.
        return []
    result, offset = [], 0
    for line_index, part in enumerate(lines):
        body = part.rstrip('\r\n\v\f\x1c\x1d\x1e\x85\u2028\u2029')
        first, last = max(0, start - offset), min(len(body), end - offset)
        if first < last and body[first:last].strip():
            weights = [_weight(c) for c in body]
            total = sum(weights)
            if total > 0:
                width, height = box[2] - box[0], (box[3] - box[1]) / len(lines)
                left = box[0] + width * sum(weights[:first]) / total
                right = box[0] + width * sum(weights[:last]) / total
                if right > left:
                    result.append({'page': page,
                                   'bbox': [left, box[1] + line_index * height, right, box[1] + (line_index + 1) * height],
                                   'precision': 'ocr_estimate'})
        offset += len(part)
    return result
