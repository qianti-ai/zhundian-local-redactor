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
    _, ink = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)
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
    for x,y,a,b in [r['bbox'] for r in records] + list(ignore):
        ink[max(0,y):b,max(0,x):a] = 0
    # Project across narrow gaps in characters and between words. Avoid
    # connecting adjacent baselines or treating isolated noise as a word.
    join = cv2.getStructuringElement(cv2.MORPH_RECT, (max(3,round(line*.67))|1, 3))
    grouped = cv2.morphologyEx(ink, cv2.MORPH_CLOSE, join)
    cs,_ = cv2.findContours(grouped, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    areas = []
    for c in cs:
        x,y,bw,bh = cv2.boundingRect(c)
        if not max(7,.32*line) <= bh <= 1.65*line or not 1.65*bh <= bw <= 75*bh:
            continue
        crop = ink[y:y+bh,x:x+bw]
        if not .065 < cv2.countNonZero(crop)/(bw*bh) < .57:
            continue
        columns = np.count_nonzero(crop,axis=0)
        if np.mean(columns > .19*bh) < .17:
            continue
        pad = max(1,round(.13*bh))
        areas.append([max(0,x-pad), max(0,y-pad), min(w,x+bw+pad), min(h,y+bh+pad)])
    return sorted(areas,key=lambda box:(box[1],box[0]))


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
                uncertain.append({'kind':'ocr_gap', 'bbox':row['bbox']})
    if not added:
        return records, uncertain
    return sorted([*records, *added], key=lambda row:(row['bbox'][1],row['bbox'][0])), uncertain
