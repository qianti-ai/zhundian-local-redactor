"""One character-to-pixel mapping for OCR review and outgoing raster masks."""
from __future__ import annotations

import math
import re

import numpy as np

from .errors import RedactorError
from .textops import apply_edits


def _bounds(points):
    return [math.floor(min(p[0] for p in points)), math.floor(min(p[1] for p in points)),
            math.ceil(max(p[0] for p in points)), math.ceil(max(p[1] for p in points))]


def _valid(box):
    return (isinstance(box, (list, tuple)) and len(box) == 4 and
            all(isinstance(n, (int, float)) and math.isfinite(n) for n in box)
            and 0 <= box[0] < box[2] and 0 <= box[1] < box[3])


def _aligned_boxes(record, words, pixels):
    # RapidOCR gives approximate CTC columns. Never cut through a connected
    # stroke just because the recognition peak falls close to that column.
    text = record['text']
    x0, y0, x1, y1 = record['bbox']
    h = y1-y0
    if (len(words) < 2 or not text or ''.join(words[1]) != text
            or len(words[0]) != len(text) or h < 3 or x1-x0 < h*1.3):
        return
    boxes = [_bounds(quad) for quad in words[0]]
    if any(not _valid(b) or b[0] < x0-1 or b[2] > x1+1 for b in boxes):
        return
    centers = [(b[0] + b[2])/2 for b in boxes]
    if any(b-a < 2 for a, b in zip(centers, centers[1:])):
        return
    if max(b[1] for b in boxes)-min(b[1] for b in boxes) > .25*h:
        return
    crop = pixels[y0:y1, x0:x1]
    if crop.size == 0:
        return
    # Use clear vertical gaps on bright document backgrounds. Underlined,
    # oblique or ink-connected runs remain selectable, but are marked unsafe
    # at the individual boundaries where no clean split can be established.
    gaps = np.flatnonzero(np.min(crop, axis=(0, 2)) >= 222) + x0
    cuts = [x0]
    unsafe = []
    for i, (left, right) in enumerate(zip(centers, centers[1:]), 1):
        midpoint = (left+right)/2
        radius = (right-left)*.36
        near = gaps[np.searchsorted(gaps, midpoint-radius):np.searchsorted(gaps, midpoint+radius, side='right')]
        if len(near):
            cut = int(near[np.argmin(np.abs(near-midpoint))])
        else:
            cut = round(midpoint)
            unsafe.append(i)
        cuts.append(cut)
    cuts.append(x1)
    record['char_boxes'] = [[a,y0,b,y1] for a,b in zip(cuts,cuts[1:])]
    if unsafe:
        record['unsafe_cuts'] = unsafe
    if len(words) >= 3 and len(words[2]) == len(text):
        record['char_scores'] = [round(float(n), 4) for n in words[2]]


def positioned_records(rows, pixels):
    records = []
    for polygon, text, score, *words in rows:
        line = {'text': str(text), 'bbox': _bounds(polygon), 'confidence': float(score)}
        if not _valid(line['bbox']):
            raise RedactorError('image_bbox', '扫描文字行坐标异常，请核对原图。')
        _aligned_boxes(line, words, pixels)
        if not line.get('char_boxes'):
            line['ocr_fallback'] = True
        records.append(line)
    return records


_FIELD = re.compile(
    r'(?P<label>银行卡号|(?:银行|收款|付款|结算|对公|开户)?(?:[账帐]号|[账帐]户(?:号(?:码)?)?)|卡号|'
    r'身份证(?:号(?:码)?)?|手机号(?:码)?|联系电话|手机)\s*[:：]?\s*(?P<number>[\d -]*)$')
_CHUNK = re.compile(r'\s*\d[\d -]*[Xx]?\s*')


def join_identifiers(records):
    """Attach neighbouring OCR fragments to an explicit number caption on one image.

    Retain original offsets and separate paint rectangles. Never combine an
    arbitrary sequence of numbers from different columns or different pages.
    """
    numeric = [(i,r) for i,r in enumerate(records) if _CHUNK.fullmatch(r['text'])]
    if not numeric:
        return records
    joined, used = {}, set()
    for i,row in enumerate(records):
        caption = _FIELD.search(row['text'])
        if not caption or row.get('ocr_conflict'):
            continue
        name = caption['label']
        limit = 18 if '身份证' in name else 11 if ('手机' in name or '电话' in name) else 32
        count = sum(c.isdigit() for c in caption['number'])
        parts = [row]
        taken = set()
        while count < min(16, limit) and len(parts)<6:
            left,top,right,bottom = parts[-1]['bbox']
            height = bottom-top
            options = []
            for j,part in numeric:
                if j in used or j in taken or part.get('ocr_conflict'):
                    continue
                x,y,a,b = part['bbox']
                if not .58*height <= b-y <= 1.6*height:
                    continue
                size = sum(c.isalnum() for c in part['text'])
                if count+size > limit:
                    continue
                gap = x-right
                if (min(b,bottom)-max(y,top) >= .6*height
                        and -.12*height <= gap <= height*(1.15 if count else 3.5)):
                    options.append((0,abs(gap),j,size))
                elif (0 <= y-bottom <= .95*height and abs(x-left)<=height
                      and (not count or count+size >= min(limit,15))
                      and not (count >= 11 and size >= 11)):
                    # Don't treat the second row of a multi-column table as
                    # another line of the first row's account number.
                    if not any(r is not parts[-1] and min(bottom,r['bbox'][3])-max(top,r['bbox'][1])>.5*height
                               and r not in parts for r in records):
                        options.append((1, y-bottom,j,size))
            if not options:
                break
            options.sort()
            if len(options)>1 and options[0][0]==options[1][0] and options[1][1]-options[0][1]<height*.4:
                break
            _,_,j,size = options[0]
            count += size
            parts.append(records[j])
            taken.add(j)
        if len(parts)==1 or count<6:
            continue
        used.update(taken)
        joined[i] = _combined(parts)
    return [joined.get(i,row) for i,row in enumerate(records) if i not in used]


def _combined(parts):
    boxes = [p['bbox'] for p in parts]
    bounds = [min(b[0] for b in boxes), min(b[1] for b in boxes),
              max(b[2] for b in boxes), max(b[3] for b in boxes)]
    spans, offset, chars = [], 0, []
    for p in parts:
        size = len(p['text'])
        spans.append(dict(ocr_location(p), start=offset, end=offset+size))
        chars.extend(p.get('char_boxes') or [None]*size)
        offset += size
    return {'text':''.join(p['text'] for p in parts), 'bbox':bounds,
            'confidence':min(p.get('confidence',0) for p in parts),
            'char_boxes':chars,'ocr_parts':spans}


_ADDRESS_HEAD = re.compile(r'(?:住所地?|住址|地址)[：: ]*[^，,。；;：:\n]{1,45}$')
_ADDRESS_END = re.compile(
    r'^[\u4e00-\u9fffA-Za-z0-9０-９（）()、·#/. \-‐‑‒–—―－～]{0,45}'
    r'(?:号|室|单元|楼|栋|层|街道|园区|工业园|大厦|小区|村|路|巷)'
    r'[。；;，,]?$')


def join_wrapped_addresses(records):
    """Rejoin an explicitly labelled address only across adjacent lines in one column."""
    result = []
    for row in records:
        prev = result[-1] if result else None
        if (prev and _ADDRESS_HEAD.search(prev['text']) and _ADDRESS_END.fullmatch(row['text'])
                and not any(r.get('ocr_parts') or r.get('ocr_conflict') for r in (prev,row))
                and not re.search(r'第.{0,5}条|账号|案号|编号|电话|[收发]票|^第', row['text'])):
            x,y,a,b = prev['bbox']
            left,top,right,bottom = row['bbox']
            height=b-y
            if (.65*height <= bottom-top <= 1.5*height and -.2*height <= top-b <= height
                    and abs(x-left) <= 2.5*height and a-x >= 8*height
                    and min(right,a)-max(left,x) > 1.5*height):
                result[-1] = _combined([prev,row])
                continue
        result.append(row)
    return result


def ocr_location(record, **coordinates):
    location = {'ocr': True, 'bbox': record['bbox'], 'confidence': record.get('confidence', 0),
                **coordinates}
    for field in ('char_boxes', 'char_scores', 'unsafe_cuts', 'ocr_source', 'ocr_conflict',
                  'ocr_fallback', 'ocr_alternative', 'ocr_parts'):
        if field in record:
            location[field] = record[field]
    return location


def character_box(segment, start, end):
    """Return a safe partial mask, or None if this line needs the full fallback."""
    loc, text = segment['location'], segment['text']
    line = loc.get('bbox')
    if not _valid(line) or not 0 <= start < end <= len(text):
        return None
    if start == 0 and end == len(text):
        return line
    if segment.get('raw_text', text) != text or loc.get('ocr_conflict') or loc.get('ocr_fallback'):
        return None
    boxes = loc.get('char_boxes')
    if not boxes or len(boxes) != len(text) or float(loc.get('confidence', 1)) < .8:
        return None
    if start in loc.get('unsafe_cuts', ()) or end in loc.get('unsafe_cuts', ()):
        return None
    scores = loc.get('char_scores')
    if scores and (len(scores) != len(text) or min(scores[start:end]) < .65):
        return None
    if any(not _valid(b) or b[0] < line[0] or b[2] > line[2] for b in boxes):
        return None
    if any(a[2] > b[0] for a,b in zip(boxes, boxes[1:])):
        return None
    return [boxes[start][0] if start else line[0], line[1],
            boxes[end-1][2] if end < len(text) else line[2], line[3]]


def requires_line_mask(segment, start, end):
    loc = segment.get('location', {})
    if loc.get('ocr_parts'):
        if segment.get('raw_text',segment['text'])!=segment['text']:
            return True
        edit = {'start':start,'end':end,'replacement':''}
        return any(requires_line_mask(part,e['start'],e['end'])
                   for part,edits in image_parts(segment,[edit]) for e in edits)
    return bool((loc.get('ocr') or loc.get('media')) and character_box(segment, start, end) is None)


def image_parts(segment, edits):
    """Project one logical finding onto several OCR boxes. Emit its token only once."""
    loc = segment['location']
    spans = loc.get('ocr_parts')
    if not spans:
        yield segment, edits
        return
    text = segment['text']
    raw = segment.get('raw_text', text)
    apply_edits(text, edits)  # Validate logical spans before projecting.
    if raw != text and not edits:
        # After a correction we cannot assign individual letters to the old
        # pieces. Check every mask against the entire union before emitting text.
        yield segment, []
        return
    for i,span in enumerate(spans):
        a,b = span['start'],span['end']
        ident = f"{segment['id']}:part{i}"
        part = {'id':ident, 'text':raw[a:b], 'location':{**span,**{
            k:loc[k] for k in ('page','media') if k in loc}}}
        if raw != text:
            # A manual correction invalidates all internal split offsets.
            # Erase every old part, and print only the approved tokens.
            tokens = ' '.join(e['replacement'] for e in edits)
            local = [{'segment_id':ident, 'start':0, 'end':b-a,
                      'replacement':tokens if i==0 else ''}] if edits else []
        else:
            local = [{'segment_id':ident, 'start':max(a,e['start'])-a,
                      'end':min(b,e['end'])-a,'replacement':e['replacement'] if e['start']>=a else ''}
                     for e in edits if e['end']>a and e['start']<b]
        yield part,local


def replacement_items(segment, edits):
    """One exact replacement per selected span, or one conservative whole row."""
    text = segment['text']
    loc = segment['location']
    box = loc.get('bbox')
    if not _valid(box):
        raise RedactorError('image_bbox','图片文字定位无效，请重新识别。')
    ordered = sorted(edits, key=lambda e: e['start'])
    sanitized = apply_edits(text, ordered)
    if loc.get('native'):
        sanitized = ' '.join(e['replacement'] for e in ordered)
    selected = [character_box(segment, e['start'], e['end']) for e in ordered]
    if any(b is None for b in selected) or (len(selected)==1 and selected[0]==box):
        return [{'id':segment['id'], 'bbox':box, 'text':sanitized,
                 'tokens':' '.join(e['replacement'] for e in ordered)}]
    return [{'id':segment['id'], 'bbox':b, 'text':e['replacement'], 'partial':True,
             'left_edge':e['start']==0,'right_edge':e['end']==len(text)}
            for e,b in zip(ordered, selected)]
