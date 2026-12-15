"""Propose monochrome name seals by frame geometry and interior strokes.

A square by itself could be a table cell, checkbox, QR finder or a previous
redaction. Only propose frames that also have varied stroke texture inside.
The source image is never modified. Proposals are for human review.
"""
import math

import cv2
import numpy as np


def _qr_corners(mask, corners):
    # A QR finder is seven modules wide: a dark outer frame around one
    # white ring and a dark 3x3 centre. Never read the payload.
    target = np.float32([[0, 0], [195, 0], [195, 195], [0, 195]])
    patch = cv2.warpPerspective(mask, cv2.getPerspectiveTransform(corners, target), (196, 196))
    pattern = np.ones((7, 7), dtype=bool)
    pattern[1:-1, 1:-1] = False
    pattern[2:-2, 2:-2] = True
    # Versions start at 21 modules, then add four per side. Three corners
    # must match the same finder size.
    for size in sorted({round(7 * 196 / n) for n in range(21, 178, 4)}, reverse=True):
        hits = 0
        for i in range(4):
            probe = np.rot90(patch, i)[:size, :size]
            sampled = cv2.resize(probe, (7, 7), interpolation=cv2.INTER_AREA) > 127
            hits += int(np.count_nonzero(sampled == pattern) >= 39)
        if hits >= 3:
            return True
    return False


def _frame_score(mask, corners):
    # Normalize rotation, size and moderate distortion before checking each
    # side independently. The margin also captures grid lines outside a cell.
    target = np.float32([[16, 16], [79, 16], [79, 79], [16, 79]])
    transform = cv2.getPerspectiveTransform(corners, target)
    # Preserve relative ink area while reducing large frames. Sampling a
    # one-pixel table rule directly onto the grid can make it look thick.
    scale = max(1, math.ceil(np.linalg.norm(corners[1]-corners[0]) / 64))
    if scale > 1:
        transform[:2] *= scale
        grid = cv2.warpPerspective(mask, transform, (96 * scale, 96 * scale))
        patch = cv2.resize(grid, (96, 96), interpolation=cv2.INTER_AREA) > 100
    else:
        patch = cv2.warpPerspective(mask, transform, (96, 96)) > 100
    coverage = []
    alignment = []
    continuations = 0
    for i in range(4):
        side = np.rot90(patch, i)
        border = side[13:21, 20:76]
        # A near-continuous line and clear separation from the background.
        if border.mean() < .105 or side[5:13, 20:76].mean() > .16:
            return 0.
        # Collinear strokes extending beyond corners are usually a grid.
        for end in (side[13:21, 2:13], side[13:21, 83:94]):
            if end.mean(axis=1).max() > .70:
                continuations += 1
        # Scattered blocks may cover the whole band after closing. A
        # genuine frame also has a mostly continuous unbroken stroke.
        alignment.append(float(border.mean(axis=1).max()))
        coverage.append(float(border.any(axis=0).mean()))
    if continuations >= 2 or min(coverage) < .62 or np.mean(alignment) < .80:
        return 0.

    core = patch[23:73, 23:73]
    if not .10 < core.mean() < .83:
        return 0.
    # Several independent strokes along *both* axes. Simple ticks, solid
    # squares, QR locator patterns and parallel lines lack this texture.
    texture = []
    for plane in (core, core.T):
        transitions = np.count_nonzero(plane[1:] != plane[:-1], axis=0)
        texture.append(float(transitions.mean()))
        if np.count_nonzero(transitions) < 25:
            return 0.
        if np.count_nonzero(plane.mean(axis=0) > .93) >= 4:
            return 0.
    if min(texture) < 1.6 or sum(texture) < 8.5:
        return 0.
    quadrants = core.reshape(2, 25, 2, 25).mean(axis=(1, 3))
    if np.count_nonzero(quadrants > .055) < 3:
        return 0.
    if _qr_corners(mask, corners):
        return 0.
    return round(.9 * float(np.mean(coverage)), 3)


def detect_square_seals(image):
    """Find tilted, gray square impressions in source pixel coordinates."""
    if min(image.size) < 32:
        return []
    scale = min(1., 1800 / max(image.size))
    rgb = np.asarray(image.convert('RGB'))
    if scale < 1:
        rgb = cv2.resize(rgb, (max(1, round(image.width * scale)),
                               max(1, round(image.height * scale))),
                         interpolation=cv2.INTER_AREA)
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    short = min(gray.shape)
    if short < 32 or np.ptp(gray) < 16:
        return []

    # Use local contrast, rather than a fixed black level on faded scans.
    mask = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_MEAN_C,
                                 cv2.THRESH_BINARY_INV, max(31, short // 20 | 1), 13)
    # Colored ink goes through the separate color detector.
    r, g, b = cv2.split(rgb)
    chroma = cv2.max(r, cv2.max(g, b)) - cv2.min(r, cv2.min(g, b))
    mask[chroma > 30] = 0
    kernel = max(3, round(short * .003) | 1)
    closed = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((kernel, kernel), np.uint8))
    minimum = max(32, short * .035)
    contours, _ = cv2.findContours(closed, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    # If a narrow rule or signature crosses a seal, its contour can
    # include an entire table. A second proposal pass removes thin ink,
    # then reconnects the thicker frame. Always score on the unmodified
    # mask to avoid inventing a frame by merging nearby letters.
    thickness = max(3, round(short * .004) | 1)
    thin = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (thickness, thickness))
    opened = cv2.morphologyEx(mask, cv2.MORPH_OPEN, thin)
    gap = thickness + 2
    repaired = cv2.morphologyEx(opened, cv2.MORPH_CLOSE, np.ones((gap, gap), np.uint8))
    recovered, _ = cv2.findContours(repaired, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    contours = list(contours) + list(recovered)
    proposals = []
    for contour in contours:
        x, y, w, h = cv2.boundingRect(contour)
        if min(w, h) < minimum or max(w, h) > short:
            continue
        rect = cv2.minAreaRect(contour)
        (cx, cy), (a, b), _ = rect
        if min(a, b) < max(minimum, .75 * max(a, b)):
            continue
        corners = cv2.boxPoints(rect)
        confidence = _frame_score(mask, corners)
        if confidence:
            proposals.append((w*h, float(cx), float(cy), x, y, w, h, confidence))

    # Inner and outer contours of the same frame may both qualify. Keep the
    # outer envelope with an additional margin for blurred ink and scan noise.
    accepted = []
    result = []
    for _, cx, cy, x, y, w, h, confidence in sorted(proposals, reverse=True):
        if any(math.hypot(cx-px, cy-py) < min(w, h) * .20 for px, py in accepted):
            continue
        accepted.append((cx, cy))
        pad = max(3, round(max(w, h) * .06))
        box = [max(0, math.floor((x-pad)/scale)), max(0, math.floor((y-pad)/scale)),
               min(image.width, math.ceil((x+w+pad)/scale)),
               min(image.height, math.ceil((y+h+pad)/scale))]
        result.append({'kind': 'seal', 'ink': 'gray', 'shape': 'square',
                       'bbox': box, 'confidence': confidence})
    return sorted(result, key=lambda item: (item['bbox'][1], item['bbox'][0]))
