"""Locate graphic codes by geometry only. No payloads are read or resolved."""
from __future__ import annotations

import math
import cv2
import numpy as np

from .errors import RedactorError


CODE_KINDS = {'qr', 'barcode'}


def _intersection(a, b):
    return max(0, min(a[2], b[2])-max(a[0], b[0]))*max(0, min(a[3], b[3])-max(a[1], b[1]))


def _area(box):
    return max(1, (box[2]-box[0])*(box[3]-box[1]))


def _parallel_bars(binary):
    """Supplement barcode proposals for axis-aligned codes (incl. Code 128).

    The OpenCV detector can find only the middle of long codes. Find aligned
    vertical bars independently, including the outer start and stop bars.
    """
    # A horizontal opening of text would often join whole paragraphs. Start
    # from tall thin connected components instead, without merging letters.
    n, labels, stats, _ = cv2.connectedComponentsWithStats(binary, connectivity=8)
    del labels
    if n < 13:
        return
    stats = stats[1:]
    bars = stats[(stats[:,3] >= 12) & (stats[:,3] >= 3*stats[:,2])
                 & (stats[:,4] >= stats[:,2]*stats[:,3]*.73)]
    if len(bars) < 12:
        return
    rows = {}
    for x,y,w,h,_ in bars.tolist():
        # Search overlapping buckets across rounding boundaries.
        step = max(4, 2**(h.bit_length()-3))
        for bucket in {(y+h//2)//step, (y+h//2+step//2)//step}:
            rows.setdefault((step,bucket), []).append((x,y,w,h))
    for group in rows.values():
        if len(group) < 12:
            continue
        run = []
        for bar in sorted(group) + [None]:
            if run and (bar is None or bar[0]-run[-1][0]-run[-1][2] > max(8, run[-1][3]*.5)):
                if len(run) >= 12:
                    x0 = run[0][0]
                    x1 = max(x+w for x,y,w,h in run)
                    top = min(y for x,y,w,h in run)
                    bottom = max(y+h for x,y,w,h in run)
                    dark = sum(w for x,y,w,h in run)/(x1-x0)
                    if (.12 < dark < .88 and x1-x0 >= .55*(bottom-top)
                            and max(y for _,y,_,_ in run)-top <= (bottom-top)*.27):
                        yield [x0, top, x1, bottom]
                run = []
            if bar:
                run.append(bar)


def _has_stripes(gray, quad):
    # Reject regular paragraphs and logos that trigger a gradient response.
    pts = np.asarray(quad, dtype=np.float32)
    warp = cv2.getPerspectiveTransform(pts, np.float32([[0,0],[319,0],[319,159],[0,159]]))
    crop = cv2.warpPerspective(gray, warp, (320,160), borderValue=255)
    _, bw = cv2.threshold(crop, 0, 1, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)
    for plane in (bw, bw.T):
        h = plane.shape[0]
        strip = plane[h//3:2*h//3]
        projection = strip.mean(axis=0)
        transitions = np.count_nonzero(np.diff((projection > .5).astype(np.int8)))
        if transitions >= 18 and np.mean(np.abs(projection-.5)) > .32:
            return True
    return False


def detect_codes(image):
    """Return padded original-pixel rectangles. Any detector failure is fatal."""
    try:
        gray = np.asarray(image.convert('L'))
        if min(gray.shape) < 12 or int(gray.max()) == int(gray.min()):
            return []
        scale = min(1., 2400/max(image.size))
        if scale < 1:
            gray = cv2.resize(gray, (max(1,round(image.width*scale)),max(1,round(image.height*scale))),
                              interpolation=cv2.INTER_AREA)
        border = 20
        padded = cv2.copyMakeBorder(gray,border,border,border,border,cv2.BORDER_CONSTANT,value=255)
        boxes = []
        for kind, detector in [('qr',cv2.QRCodeDetector()),('barcode',cv2.barcode_BarcodeDetector())]:
            ok, points = detector.detectMulti(padded)
            if ok:
                for quad in points:
                    if not np.isfinite(quad).all():
                        raise ValueError('non-finite code position')
                    if kind == 'barcode' and not _has_stripes(padded,quad):
                        continue
                    x,y,w,h = cv2.boundingRect(quad.astype(np.float32))
                    boxes.append((kind,[x-border,y-border,x+w-border,y+h-border]))
        _, binary = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)
        boxes.extend(('barcode',box) for box in _parallel_bars(binary))
        boxes.extend(('barcode',[y,x,b,a]) for x,y,a,b in _parallel_bars(cv2.transpose(binary)))
        found = []
        for kind,raw in sorted(boxes, key=lambda entry: -_area(entry[1])):
            x,y,a,b = raw
            pad = max(3,round(min(a-x,b-y)*.08))
            box = [max(0,math.floor((x-pad)/scale)), max(0,math.floor((y-pad)/scale)),
                   min(image.width,math.ceil((a+pad)/scale)),min(image.height,math.ceil((b+pad)/scale))]
            if box[2]<=box[0] or box[3]<=box[1]:
                raise ValueError('code outside image')
            for prev in found:
                other = prev['bbox']
                if prev['kind'] == kind and _intersection(box,other)/min(_area(box),_area(other))>.62:
                    prev['bbox'] = [min(x,y) if i<2 else max(x,y)
                                    for i,(x,y) in enumerate(zip(box,other))]
                    break
            else:
                # OpenCV exposes geometry, not calibrated confidence.
                found.append({'kind':kind,'bbox':box,'source':'opencv'})
        return sorted(found, key=lambda item:(item['bbox'][1],item['bbox'][0]))
    except Exception:
        raise RedactorError('code_detector', '二维码或条形码定位失败，请重新检查本页，已停止导出。') from None


def visual_issues(original, analysis):
    """Validate the actual output, including newly detected or moved codes and stamps.

    Allow a retained code only on its explicitly reviewed page/media and
    rectangle. A single exception cannot exempt multiple matches.
    """
    kinds = CODE_KINDS | {'seal','edge_seal'}
    exempt = [r for r in original.get('visual_regions', []) if
              r.get('kind') in kinds and r.get('reviewed') and r.get('enabled') is False]
    for region in analysis.get('validation_regions', analysis.get('visual_regions', [])):
        if region['kind'] not in kinds:
            continue
        for i, saved in enumerate(exempt):
            if any(saved.get(k) != region.get(k) for k in ('kind','page','media')):
                continue
            a,b = region['bbox'], saved['bbox']
            if _intersection(a,b)/max(_area(a),_area(b)) >= .75:
                exempt.pop(i)
                break
        else:
            where = f"第 {region['page']+1} 页" if 'page' in region else '内嵌图片'
            if region['kind'] not in CODE_KINDS:
                return [{'code':'seal_residual', 'blocking':True,
                         'message':f'导出复查在{where}发现未经明确保留的印章或骑缝章，请重新核对遮蔽范围。'}]
            return [{'code':'code_residual', 'blocking':True,
                     'message':f'导出复查在{where}发现未经明确保留的二维码或条形码，请重新遮蔽。'}]
    return []
