"""Find ink rows missed by the detector, then recognize those rows locally.

Coordinates always refer to the original bitmap. Never guess text from a
template or from another location in the document.
"""
from __future__ import annotations

import cv2
import numpy as np

from .ocr_geometry import positioned_records


def missing_rows(pixels, records, ignore=()):
    """Search the gaps between OCR boxes for groups of similar-sized strokes."""
    gray = cv2.cvtColor(pixels, cv2.COLOR_RGB2GRAY)
    h, w = gray.shape
    if min(h,w) < 48:
        return []
    heights = [r['bbox'][3]-r['bbox'][1] for r in records]
    line = max(10, round(np.median(heights)) if heights else round(min(h,w)/48))
    threshold, ink = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)
    if cv2.countNonZero(ink) > ink.size * .35:
        return []
    # A dark table grid can set the global threshold below the much paler
    # body text. Estimate the local paper level as a second source of ink.
    size = max(5, round(line*.6) | 1)
    paper = cv2.morphologyEx(gray, cv2.MORPH_CLOSE,
                             cv2.getStructuringElement(cv2.MORPH_RECT, (size,size)))
    ink[cv2.subtract(paper,gray) >= 46] = 255
    # Grid lines, page borders and underlines are not text. Remove them
    # before excluding known boxes so they don't turn into short fragments.
    for size in [(line*2,1),(1,line*2)]:
        rulings = cv2.morphologyEx(ink, cv2.MORPH_OPEN,
                                   cv2.getStructuringElement(cv2.MORPH_RECT, size))
        ink[cv2.dilate(rulings, np.ones((3,3), np.uint8)) > 0] = 0
    excluded = [r['bbox'] for r in records] + list(ignore)
    for x,y,a,b in excluded:
        ink[max(0,y):b,max(0,x):a] = 0

    # A faint diagonal watermark can glue a whole row to a neighbouring
    # baseline. Search the darker strokes separately, allowing the wider
    # tracking used in headings. The second mask is for locating text only.
    count = cv2.countNonZero(ink)
    if not count:
        return []
    # Already recognized black type may dominate Otsu's page threshold.
    # Estimate the darker decile of the *remaining* ink so faded text can
    # still be located. Cap the adjustment to avoid restoring pale streaks.
    hist = cv2.calcHist([gray], [0], ink, [256], [0,256])
    foreground = int(np.searchsorted(np.cumsum(hist), count*.1))
    cutoff = max(round(threshold*.85), min(180, foreground+25))
    dark = cv2.bitwise_and(ink, cv2.compare(gray, cutoff, cv2.CMP_LE))
    candidates = _strips(dark, line, excluded, spaced=True)
    # Do not send two overlapping crops to OCR. Suppress the dark line's
    # fragments while preserving the first pass for pale type and small print.
    for x,y,a,b in candidates:
        ink[y:b,x:a] = 0
    candidates.extend(_strips(ink, line, excluded + candidates, spaced=False))
    return sorted(candidates, key=lambda box: (box[1], box[0]))


def _strips(ink, line, excluded, *, spaced):
    h,w = ink.shape
    gap = round(line * (1.3 if spaced else .67))
    join = cv2.getStructuringElement(cv2.MORPH_RECT, (max(3,gap)|1, 3))
    grouped = cv2.morphologyEx(ink, cv2.MORPH_CLOSE, join)
    # Closing must never bridge a previously read field or a masked region.
    for x,y,a,b in excluded:
        grouped[max(0,y):b,max(0,x):a] = 0
    cs,_ = cv2.findContours(grouped, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    areas = []
    for c in cs:
        x,y,bw,bh = cv2.boundingRect(c)
        if spaced:
            if not max(9,.45*line) <= bh <= 2.15*line or not 3*bh <= bw <= 75*bh:
                continue
        elif not max(7,.32*line) <= bh <= 1.65*line or not 1.65*bh <= bw <= 75*bh:
            continue
        crop = ink[y:y+bh,x:x+bw]
        if not .065 < cv2.countNonZero(crop)/(bw*bh) < .57:
            continue
        columns = np.count_nonzero(crop,axis=0)
        if np.mean(columns > .19*bh) < .17:
            continue
        pad = max(1,round(.13*bh))
        areas.append([max(0,x-pad), max(0,y-pad), min(w,x+bw+pad), min(h,y+bh+pad)])
    return areas


def recognize_rows(ocr, pixels, areas):
    """Bypass the detector on localized strips, preserving CTC character boxes."""
    if not areas:
        return []
    cuts = []
    for x,y,a,b in areas:
        crop = np.ascontiguousarray(pixels[y:b,x:a,::-1])
        # Stretch pale scans for the recognizer only. Box alignment and all
        # outgoing edits still use the original pixels.
        lo,hi = np.percentile(crop, (2,95))
        if 30 < hi-lo < 150:
            crop = np.clip((crop.astype(np.float32)-lo)*(255/(hi-lo)),0,255).astype(np.uint8)
        cuts.append(crop)
    quads = np.array([[[x,y],[a,y],[a,b],[x,b]] for x,y,a,b in areas],dtype=np.float32)
    cuts, angles, _ = ocr.text_cls(cuts)
    raw, _ = ocr.text_rec(cuts, return_word_box=True)
    try:
        results = ocr.cal_rec_boxes(cuts, quads, raw)
    except (IndexError, ValueError, ZeroDivisionError, OverflowError):
        results = [r[:2] for r in raw]
    output = []
    for box,rec,angle in zip(quads, results, angles, strict=True):
        if '180' in str(angle[0]) and angle[1] > ocr.text_cls.cls_thresh:
            rec = rec[:2]
        elif len(rec)>2 and len(rec[2]):
            rec = [*rec[:2],np.asarray(rec[2]).astype(int).tolist(),*rec[3:]]
        line, = positioned_records([[box.tolist(),*rec]],pixels)
        output.append(line)
    return output


def recover(ocr, image, records, excluded):
    """Add only trustworthy new lines, surface unresolved long strips separately."""
    pixels = np.asarray(image.convert('RGB'))
    boxes = missing_rows(pixels, records, [c['bbox'] for c in excluded])
    added, uncertain = [], []
    # Bound the model's intermediate memory even on pages full of tiny text.
    for n in range(0, len(boxes), 12):
        for row in recognize_rows(ocr, pixels, boxes[n:n+12]):
            x,y,a,b = row['bbox']
            stretch = (a-x)/(b-y)
            useful = sum(c.isalnum() for c in row['text'])
            if row['confidence'] >= .8 and useful >= 2 and .28 <= stretch / useful <= 1.9:
                added.append(dict(row, ocr_source='recovered'))
            elif stretch >= 4:
                uncertain.append({'kind':'ocr_gap', 'bbox':row['bbox'], 'recheck':True})
    if not added:
        return records, uncertain
    return sorted([*records, *added], key=lambda row:(row['bbox'][1],row['bbox'][0])), uncertain


def recheck_gap(region, original, analysis):
    """Return True for a new unreadable strip in an actual output image.

    Require the same page or embedded image and substantial coverage. An
    unrelated line or a small overlap with an approved edit is insufficient.
    Explicitly kept visual regions are handled by the visual validator.
    """
    if region.get('kind') != 'ocr_gap' or not region.get('recheck'):
        return False
    x,y,a,b = region['bbox']
    area = max(1, (a-x)*(b-y))

    def covers(loc):
        if any(loc.get(k) != region.get(k) for k in ('page','media')):
            return False
        for part in loc.get('ocr_parts') or [loc]:
            if 'bbox' not in part:
                continue
            left,top,right,bottom = part['bbox']
            overlap = max(0,min(a,right)-max(x,left))*max(0,min(b,bottom)-max(y,top))
            if overlap >= .85*area:
                return True
        return False

    # The re-rendered, searchable PDF may already contain a readable native
    # row at the same position. Its content is checked independently.
    if any(seg.get('text','').strip() and seg.get('location',{}).get('native')
           and covers(seg['location']) for seg in analysis.get('segments',())):
        return False
    marked = {f['segment_id'] for f in original.get('findings',()) if f.get('enabled')}
    return not any(seg.get('id') not in marked and seg.get('text','').strip()
                   and covers(seg.get('location',{})) for seg in original.get('segments',()))
