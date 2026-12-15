"""Propose monochrome seal regions using only local image geometry.

A complete seal has both a circular/elliptical ink ridge and interior marks.
A seam impression may show only the middle of the design, so it needs an
independent test in the outer margins, allowing for the scanner's gutter.
All coordinates refer to the unmodified image and require human review.
"""
import math

import cv2
import numpy as np


def _proposals(blur, ink):
    unit = min(ink.shape)
    radius = max(16, round(unit * .035))
    # Circles survive crossing text and signatures better than whole contours.
    # The alternate Hough operator votes by gradient directions, avoiding a
    # quadratic number of dense candidates in small printed text.
    circles = cv2.HoughCircles(
        blur, cv2.HOUGH_GRADIENT_ALT, 1.25, max(22, radius),
        param1=45, param2=.40, minRadius=radius, maxRadius=round(unit * .2))
    if circles is not None:
        for x, y, r in circles[0][:100]:
            yield float(x), float(y), float(r), float(r), 0.

    # Include tilted ellipses, and close-up images where the ring fills most
    # of the frame. Use both inner and outer contours, retaining the best fit.
    joined = cv2.morphologyEx(ink, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    contours, _ = cv2.findContours(joined, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    for contour in contours:
        if len(contour) < 14:
            continue
        _, _, w, h = cv2.boundingRect(contour)
        if min(w, h) < 2 * radius or not .55 < cv2.contourArea(contour) / (w * h) < .89:
            continue
        (x, y), (d1, d2), degrees = cv2.fitEllipse(contour)
        if not 2 * radius <= d1 <= d2 <= unit or d1 < .52 * d2:
            continue
        yield x, y, d1 / 2, d2 / 2, math.radians(degrees)


def _ring(ink, sharp, x, y, rx, ry, angle):
    h, w = ink.shape
    sin, cos = math.sin(angle), math.cos(angle)
    radial = np.arange(12, 147)[:, None] * .01
    theta = np.arange(240) * (math.pi / 120)
    u, v = rx * np.cos(theta), ry * np.sin(theta)
    xs = np.rint(x + radial * (cos * u - sin * v)).astype(np.int32)
    ys = np.rint(y + radial * (sin * u + cos * v)).astype(np.int32)
    inside = (xs >= 0) & (ys >= 0) & (xs < w) & (ys < h)
    if inside[88].mean() < .90:
        return
    samples = (ink[ys.clip(0, h - 1), xs.clip(0, w - 1)] != 0) & inside
    profile = samples.mean(axis=1)
    # Test a band rather than one contour. A few missing sectors are normal
    # under overprinting, but a solid disc, empty ring or paragraph is not.
    k = 77 + int(profile[77:100].argmax())
    # A second, equally continuous concentric rim belongs to the imprint.
    # Prefer the outer ridge when measuring separation from the paper.
    outer = np.flatnonzero(profile[k+6:k+19] >= max(.72, .88 * profile[k]))
    if outer.size:
        k += 6 + int(outer[-1])
    peak = profile[k]
    sectors = samples[k-4:k+5].any(axis=0).reshape(12, -1).mean(axis=1)
    outside = profile[k+8:k+17].mean()
    if (peak < .57 or sectors.mean() < .81 or (sectors > .45).sum() < 10
            or peak - outside < .24 or not .035 < profile[38:74].mean() < .79
            or profile[:35].mean() > .92):
        return
    # Smoothing can join neighbouring glyphs into one apparent ellipse.
    # Require evidence along the same rim in the unsmoothed image, too.
    band = slice(k-4, k+5)
    detail = sharp[ys[band].clip(0, h-1), xs[band].clip(0, w-1)] & inside[band]
    if detail.any(axis=0).mean() < .70:
        return
    margin = max(1., radial[k, 0]) * 1.11
    dx = math.hypot(rx * cos, ry * sin) * margin + 2
    dy = math.hypot(rx * sin, ry * cos) * margin + 2
    return [x - dx, y - dy, x + dx, y + dy], min(.93, .6 * peak + .33 * sectors.mean())


def _runs(active, gap):
    indexes = np.flatnonzero(active)
    if indexes.size:
        for group in np.split(indexes, np.flatnonzero(np.diff(indexes) > gap) + 1):
            yield int(group[0]), int(group[-1]) + 1


def _rim_strength(patch):
    """Curvature of the left or right envelope of a clipped circular rim."""
    rows = np.flatnonzero(patch.any(axis=1))
    h = len(patch)
    if len(rows) < h * .32:
        return 0.
    u = 2 * rows / (h - 1) - 1
    best = 0.
    for oriented in (patch, patch[:, ::-1]):
        v = oriented[rows].argmax(axis=1) / h
        curve = np.polyfit(u, v, 2)
        error = np.sqrt(np.mean((np.polyval(curve, u) - v) ** 2))
        best = max(best, abs(curve[0]) - error)
    return best


def _margin(ink):
    """Yield boxes in a temporary frame with the page edge to the left."""
    h, w = ink.shape
    unit = min(h, w)
    roi = ink[:, :round(.18 * unit)].copy()
    # Remove long, nearly vertical scanner borders from the grouping mask.
    projection = (roi != 0).sum(axis=0) / h
    line = (projection > .24).astype(np.uint8)
    for first, last in _runs(projection > .10, 1):
        if last - first < unit * .012 and projection[first:last].max() > .15:
            line[first:last] = 1
    pad = max(1, round(.004 * unit))
    border = cv2.dilate(line[:, None], np.ones((2 * pad + 1, 1), np.uint8))
    roi[:, border[:, 0] != 0] = 0
    _, labels, stats, _ = cv2.connectedComponentsWithStats(roi)
    keep = stats[:, cv2.CC_STAT_AREA] > max(5, int(unit ** 2 * .000015))
    keep[0] = False
    mask = keep[labels]
    # The star and lettering can be detached from both ends of the ring.
    projection = mask[:, :round(.115 * unit)].any(axis=1)
    for a, b in _runs(projection, round(.063 * unit)):
        if not .07 * unit <= b-a <= .32 * unit or min(a, h-b) < .05 * unit:
            continue
        start, end = next(_runs(mask[a:b].any(axis=0), round(.017 * unit)))
        if start > .065 * unit or end > roi.shape[1] - .01 * unit:
            continue
        ys = np.flatnonzero(mask[a:b, start:end].any(axis=1))
        top, bottom = a + int(ys[0]), a + int(ys[-1]) + 1
        length, width = bottom - top, end - start
        if length < .06 * unit or not .012 * unit <= width <= .72 * length:
            continue
        patch = mask[top:bottom, start:end]
        if not .04 < patch.mean() < .70:
            continue
        coverage = patch.any(axis=1).mean()
        arc = _rim_strength(patch)
        # A central slice may lack either long arc. Look for a substantial
        # broken motif with separated bands, not a rule or uniform text run.
        bands = list(_runs(patch.any(axis=1), max(2, round(length * .025))))
        motif = (.06 * length < width and coverage > .45 and len(bands) >= 2
                 and max(b-a for a, b in bands) >= .24 * length
                 and patch.sum(axis=1).max() > width * .56)
        # A detached page number or header may have a similar aspect ratio.
        # Only accept weak geometry close to the paper edge or a scanned gutter.
        gutter = bool(line[:start+1].any())
        if arc < .08 and start > .005 * unit and coverage > .87 and patch.mean() > .51:
            continue
        if arc < .08 and not (gutter or start < .022 * unit):
            continue
        if arc < (.026 if gutter else .045) and not motif:
            continue
        # Faint extremities and paper margins can disappear during grouping.
        # Cover up to the actual edge rather than trimming to the detected arc.
        long_pad = max(.018 * unit, .19 * length)
        yield [0, top - long_pad, end + .013 * unit, bottom + long_pad], min(.86, .54 + arc + coverage * .10)


def _edge_arcs(blur, ink, sharp):
    """Find partial rings over printed text when no whitespace isolates the seal.

    Work in a narrow strip, padded on the outside so even off-page circle
    centres can vote. Verify with the actual visible arc, never with padding.
    """
    h, w = ink.shape
    unit = min(h, w)
    margin = round(.06 * unit)
    if cv2.countNonZero(ink[:, :margin]) < .0005 * unit**2:
        return
    strip = blur[:, :round(.24 * unit)]
    scale = min(1., 760 / unit)
    if scale < 1:
        strip = cv2.resize(strip, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    size = round(unit * scale)
    pad = round(.12 * size)
    extended = cv2.copyMakeBorder(strip, 0, 0, pad, 0, cv2.BORDER_CONSTANT, value=255)
    circles = cv2.HoughCircles(
        extended, cv2.HOUGH_GRADIENT, 1, max(12, round(.04 * size)),
        param1=42, param2=23, minRadius=max(12, round(.045 * size)),
        maxRadius=round(.155 * size))
    if circles is None:
        return
    for a, b, radius in circles[0][:60]:
        x, y, r = (float(a)-pad)/scale, float(b)/scale, float(radius)/scale
        if not -.66*r <= x <= .77*r or not .8*r < y < h-.8*r:
            continue
        # Test only the arc facing the body of the page. Sample equal angles
        # and compare to paper outside the putative rim to reject table lines.
        angle = math.acos((2-x)/r)
        theta = np.linspace(-angle, angle, 150)
        factor = np.arange(47, 147, 2)[:, None] * .01
        xs = np.rint(x + r * factor * np.cos(theta)).astype(int)
        ys = np.rint(y + r * factor * np.sin(theta)).astype(int)
        valid = (xs >= 0) & (xs < w) & (ys >= 0) & (ys < h)
        samples = ink[ys.clip(0, h-1), xs.clip(0, w-1)].astype(bool) & valid
        levels = samples.mean(axis=1)
        k = levels[23:32].argmax() + 23
        outer = np.flatnonzero(levels[k+3:k+10] >= max(.76, .88 * levels[k]))
        if outer.size:
            k += 3 + int(outer[-1])
        peak = levels[k]
        band = slice(k-2, k+3)
        support = sharp[ys[band].clip(0, h-1), xs[band].clip(0, w-1)] & valid[band]
        sectors = support.any(axis=0).reshape(10, -1).mean(axis=1)
        outside = levels[k+4:k+9].mean()
        if (peak < .72 or peak - outside < .31 or sectors.mean() < .83
                or (sectors > .58).sum() < 8 or levels[:20].mean() < .035):
            continue
        extent = max(1., factor[k, 0]) * r * 1.10 + 2
        yield [0, y - extent, x + extent, y + extent], min(.92, peak * .6 + .32 * sectors.mean())


def detect_gray_seals(image):
    """Return full and partial neutral-ink seal candidates, in source pixels."""
    w, h = image.size
    scale = min(1., 1400 / max(h, w, 1))
    if min(w, h) * scale < 128:
        return []
    rgb = np.asarray(image.convert('RGB'))
    # A large, solid black mask produces a thin false "rim" when estimating
    # paper brightness. Ignore only its flat interior in the detection copy.
    # Do this before resampling so adjacent residual ink remains testable.
    span = max(7,round(min(w,h)*.01)|1)
    solid = cv2.morphologyEx(cv2.inRange(rgb,(0,0,0),(10,10,10)),cv2.MORPH_OPEN,
                             cv2.getStructuringElement(cv2.MORPH_RECT,(span,span)))
    if cv2.countNonZero(solid):
        rgb = rgb.copy()
        rgb[solid!=0] = 255
    if scale < 1:
        rgb = cv2.resize(rgb, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    # Red seals have their own detector. Do not reinterpret their warm ink as
    # a second, overlapping grayscale impression.
    red = cv2.subtract(rgb[:, :, 0], rgb[:, :, 1])
    gray = cv2.add(gray, cv2.add(red, red))
    blur = cv2.GaussianBlur(gray, (5, 5), 1)
    side = max(9, round(min(gray.shape) * .03)) | 1
    paper = cv2.dilate(blur, np.ones((side, side), np.uint8))
    ink = cv2.compare(cv2.subtract(paper, blur), 11, cv2.CMP_GE)
    if cv2.countNonZero(ink) < 60:
        return []

    height, width = ink.shape
    found = []

    def add(box, strength, kind):
        l, t, r, b = box
        box = [max(0, math.floor(l * w / width)), max(0, math.floor(t * h / height)),
               min(w, math.ceil(r * w / width)), min(h, math.ceil(b * h / height))]
        found.append(dict(kind=kind, ink='gray', bbox=box, confidence=round(float(strength), 3)))

    sharp = cv2.subtract(paper, gray) >= 10
    for proposal in _proposals(blur, ink):
        ring = _ring(ink, sharp, *proposal)
        if ring:
            add(*ring, 'seal')
    for transpose in (False, True):
        side = ink.T if transpose else ink
        for flip in (False, True):
            def oriented(a):
                frame = a.T if transpose else a
                return frame[:, ::-1] if flip else frame
            frame = oriented(ink)
            candidates = list(_margin(frame))
            candidates.extend(_edge_arcs(oriented(blur), frame, oriented(sharp)))
            for (x1, y1, x2, y2), score in candidates:
                if flip:
                    x1, x2 = side.shape[1] - x2, side.shape[1] - x1
                add([y1, x1, y2, x2] if transpose else [x1, y1, x2, y2], score, 'edge_seal')

    # Suppress multiple gradient/contour hypotheses for the same physical ring.
    result = []
    for candidate in sorted(found, key=lambda f: -f['confidence']):
        x1, y1, x2, y2 = candidate['bbox']
        for old in result:
            l, t, r, b = old['bbox']
            overlap = max(0, min(x2, r) - max(x1, l)) * max(0, min(y2, b) - max(y1, t))
            if overlap > .65 * min((x2 - x1) * (y2 - y1), (r - l) * (b - t)):
                break
        else:
            result.append(candidate)
    return sorted(result, key=lambda f: (f['bbox'][1], f['bbox'][0]))

