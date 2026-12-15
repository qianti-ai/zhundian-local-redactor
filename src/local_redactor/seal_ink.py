"""Supplementary seal evidence in the original scan and independent output checks.

Coordinates always refer to the input bitmap. A page edge can be several
centimetres inside a scan. Test the ink's shape and separation from nearby
print instead of requiring contact with the outermost image pixel.
"""
import math

import cv2
import numpy as np


def _curved(patch):
    """Strong smooth arc along either outer envelope of a torn-off ring."""
    rows = np.flatnonzero(patch.any(axis=1))
    h, w = patch.shape
    if len(rows) < .7*h or w < 5:
        return False
    t = 2*rows / (h-1) - 1
    for side in (patch, patch[:, ::-1]):
        v = side[rows].argmax(axis=1) / h
        curve = np.polyfit(t, v, 2)
        # Clipped text and frame lines have no sustained circular ridge.
        err = np.abs(np.polyval(curve, t) - v)
        if .085 < curve[0] < .55 and np.mean(err < .036) > .76 and err.mean() < .045:
            return True
    return False


def _shape(mask, x, y, w, h, color, density):
    """Look for a compact frame or a peripheral, elongated slice of an imprint."""
    height, width = mask.shape
    unit = min(height, width)
    patch = mask[y:y+h, x:x+w]
    if not .022 < patch.mean() < .74:
        return
    short, long = sorted((w, h))
    if short > .69*long and color != 'gray':
        # A stamp-like coloured frame with ink around its perimeter. Reject
        # headings, solid logos and small isolated punctuation.
        if not .06*unit < short or long > unit*.36:
            return
        norm = cv2.resize(patch.astype(np.float32), (40, 40), interpolation=cv2.INTER_AREA)
        edges = [np.rot90(norm, i)[:8, 8:-8] for i in range(4)]
        if min((edge.max(axis=0) > .12).mean() for edge in edges) < .31:
            return
        if sum((edge.max(axis=0) > .12).mean() for edge in edges) < 2.35:
            return
        return 'seal'
    if not .07*unit <= long <= .32*unit or not .08*long <= short <= .70*long:
        return
    distance = min(x, width-x-w) if h > w else min(y, height-y-h)
    if distance > .16*unit:
        return
    if w > h:
        patch = patch.T
    if _curved(patch):
        return 'edge_seal'
    if color == 'gray' or (h > w) != (height > width):
        # Without an arc, accept only slices running parallel to a binding
        # edge. Coloured titles and footers often have this aspect ratio.
        return
    if color == 'blue':
        # A cool scan can tint every heading, footer and scanner shadow.
        # Without a clean arc require a side slice, clear of both corners.
        if (density > .065 or min(y, height-y-h) < .055*unit
                or min(x, width-x-w) > .115*unit or w >= h):
            return
    # Middle leaves frequently have no continuous arc. Require varying ink
    # density across the length. Avoid filled rules and rectangular sidebars.
    strip = patch.mean(axis=1)
    if (color == 'red' and .23*long < short < .60*long and distance < .10*unit
            and strip.mean() < .14 and (strip > 0).mean() > .60
            and (patch.any(axis=0)).mean() > .68):
        return 'edge_seal'
    if ((strip > 0).mean() > .42 and strip.std() > .085
            and np.count_nonzero(strip > .28) > .05*long
            and (strip > .88).mean() < .35
            and (patch.mean(axis=0) > .8).mean() < .18):
        return 'edge_seal'


def _coordinate(kind, ink, source, rect, mask_shape, size, pad):
    h, w = mask_shape
    width, height = size
    x, y, a, b = rect
    box = [max(0, math.floor((x-pad)*width/w)), max(0, math.floor((y-pad)*height/h)),
           min(width, math.ceil((x+a+pad)*width/w)), min(height, math.ceil((y+b+pad)*height/h))]
    return dict(kind=kind, ink=ink, bbox=box, source=source)


def _groups(mask, ink, size):
    unit = min(mask.shape)
    if cv2.countNonZero(mask) < max(15, .00006*unit*unit):
        return
    gap = round(unit*(.010 if ink == 'gray' else .023)) | 1
    blob = cv2.dilate(mask, np.ones((gap, gap), np.uint8))
    contours, _ = cv2.findContours(blob, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    density = mask.mean()
    for contour in contours:
        x, y, w, h = cv2.boundingRect(contour)
        if max(w, h) < .06*unit or max(w, h) > .4*unit:
            continue
        a, b, w, h = cv2.boundingRect(mask[y:y+h, x:x+w])
        x, y = x+a, y+b
        if min(w, h) < 3:
            continue
        kind = _shape(mask, x, y, w, h, ink, density)
        if kind:
            if ink == 'blue' and kind == 'seal' and density > .05:
                continue
            pad = max(3, round(max(w, h)*.09))
            yield _coordinate(kind, ink, 'ink_cluster', (x,y,w,h), mask.shape, size, pad)


def find_ink_clusters(rgb, size):
    """Separate faded pigment from local paper and isolate scanned edge slices."""
    if min(rgb.shape[:2]) < 120:
        return []
    r,g,b = [c.astype(np.int16) for c in cv2.split(rgb)]
    red = (r > 76) & (r-g > 9) & (r-b > 7)
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    blur = cv2.GaussianBlur(gray, (5,5), .9)
    k = round(min(gray.shape)*.035) | 1
    paper = cv2.dilate(blur, np.ones((k,k), np.uint8))
    blue = (b-r > 11) & (b-g > 5) & ((cv2.subtract(paper,blur) > 10) | (b-r > 42))
    dark = (gray < 188) & ~red
    result = []
    for ink, layer in [('red',red), ('blue',blue), ('gray',dark)]:
        result.extend(_groups(layer.astype(np.uint8), ink, size))
    return result

