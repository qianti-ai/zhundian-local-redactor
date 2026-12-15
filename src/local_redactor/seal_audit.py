"""A second pass operating solely on the actual output image.

Measure colour occupancy on a coarse grid to recover faint, disconnected
pigment. Check monochrome arcs separately. This pass does not use OCR,
input detections, the page's selected masks, or the primary seal finder.
"""
import cv2
import numpy as np


def _region(rect, size, grid, ink, kind):
    x,y,w,h = rect
    sx,sy = size[0]/grid[1], size[1]/grid[0]
    pad = max(2, round(.08*max(w*sx,h*sy)))
    box = [max(0,int(x*sx)-pad), max(0,int(y*sy)-pad),
           min(size[0],int((x+w)*sx)+pad+1), min(size[1],int((y+h)*sy)+pad+1)]
    return dict(kind=kind, ink=ink, bbox=box, source='ink_audit')


def _pigment(layer, size, ink):
    h,w = layer.shape
    tile = max(2, round(min(h,w)/105))
    density = cv2.resize(layer.astype(np.float32), (round(w/tile), round(h/tile)),
                         interpolation=cv2.INTER_AREA)
    # Dense tinted stock or a colour cast is not independent colour evidence.
    active = density >= (.12 if ink=='blue' else .075)
    if active.mean() > .16 or active.sum() < 6:
        return
    joined = cv2.morphologyEx(active.astype(np.uint8), cv2.MORPH_CLOSE,
                              np.ones((3,3),np.uint8))
    _, _, stats, _ = cv2.connectedComponentsWithStats(joined)
    height,width = density.shape
    unit = min(height,width)
    for x,y,a,b,_ in stats[1:].tolist():
        short,long = sorted((a,b))
        if short < 2 or long < .075*unit or long > .36*unit:
            continue
        patch = active[y:y+b, x:x+a]
        color = density[y:y+b, x:x+a]
        if not .034 <= color.mean() <= .67:
            continue
        if short >= .68*long:
            # Require distributed ink near the outer rim. A horizontal line,
            # a corner or a dense piece of a paragraph should not qualify.
            if short < 6 or long > .33*unit:
                continue
            ys,xs = np.nonzero(patch)
            u,v = (2*xs+1)/a-1, (2*ys+1)/b-1
            rim = (u*u+v*v) > .42
            bins = np.histogram(np.arctan2(v[rim],u[rim]), bins=12,
                                range=(-np.pi,np.pi))[0]
            if (bins > 0).sum() < 10 or (bins > 1).sum() < 6:
                continue
            if ink=='blue' and (active.mean() > .08 or patch.mean()>.86):
                continue
            kind = 'seal'
        else:
            distance = min(x,width-x-a) if b > a else min(y,height-y-b)
            corner = min(y,height-y-b) if b > a else min(x,width-x-a)
            if distance > .16*unit or corner < .05*unit or short < .1*long:
                continue
            if (a>b) != (width>height):
                continue
            if ink=='blue' and active.mean() > .05:
                continue
            profile = color if b>a else color.T
            if (profile.max(axis=1)>.15).mean()<.50 or profile.mean(axis=1).std()<.055:
                continue
            if (patch.mean(axis=0 if b>a else 1)>.92).mean() > .50:
                continue
            kind = 'edge_seal'
        yield _region((x,y,a,b),size,density.shape,ink,kind)


def _monochrome(gray, size):
    """Measure contour curvature using a circular chord and its sagitta."""
    h,w = gray.shape
    unit = min(h,w)
    # Use the print itself: white gaps and long frame strokes make poor
    # evidence. Remove flat solid masks from this analysis copy only.
    ink = cv2.inRange(gray,0,217)
    thick = max(7,round(unit*.014)|1)
    ink = cv2.subtract(ink,cv2.morphologyEx(ink,cv2.MORPH_OPEN,
                                           np.ones((thick,thick),np.uint8)))
    pen = max(3,round(unit*.005)|1)
    joined = cv2.morphologyEx(ink,cv2.MORPH_CLOSE,np.ones((pen,pen),np.uint8))
    contours,_ = cv2.findContours(joined,cv2.RETR_LIST,cv2.CHAIN_APPROX_SIMPLE)
    for path in contours:
        x,y,a,b = cv2.boundingRect(path)
        short,long = sorted((a,b))
        if not .085*unit <= long <= .31*unit or short < .12*long or len(path)<18:
            continue
        piece = ink[y:y+b,x:x+a] != 0
        if not .043 < piece.mean() < .66:
            continue
        if short > .81*long:
            # Circular ridge with interior strokes, distinct from discs,
            # circular bullets and plain unfilled rings.
            ys,xs = np.nonzero(piece)
            u,v = (2*xs+1)/a-1, (2*ys+1)/b-1
            radius = np.hypot(u,v)
            bins = np.histogram(np.arctan2(v[radius>.9],u[radius>.9]),
                                bins=48,range=(-np.pi,np.pi))[0]
            if (np.mean(bins>1) >= .90 and np.mean(radius < .75) > .095
                    and np.mean(radius>1.06)<.035 and np.mean(radius>.9) > .26):
                yield _region((x,y,a,b),size,gray.shape,'gray','seal')
        elif (min(x,w-x-a) if b>a else min(y,h-y-b)) < .18*unit:
            side = piece if b>a else piece.T
            if side.any(axis=1).mean() < .85:
                continue
            for oriented in (side, side[:,::-1]):
                outline = oriented.argmax(axis=1)
                sectors = np.array_split(outline, 7)
                profile = np.array([np.median(s) for s in sectors])
                bow = (profile[0]+profile[-1])/2-profile[3]
                # Each half of a circular rim is convex: intermediate points
                # stay inside the chord to the apex. Stepped text strokes can
                # satisfy symmetry and sagitta alone. Tolerate scan noise.
                chord = np.interp([1,2,4,5], [0,3,6], profile[[0,3,6]])
                curvature = chord - profile[[1,2,4,5]]
                if curvature.min() < -max(1.5, long*.045) or curvature.mean() <= bow*.05:
                    continue
                if (bow > long*.084 and abs(profile[0]-profile[-1]) < long*.09
                        and (np.diff(profile[:4])<=1).all() and (np.diff(profile[3:])>=-1).all()
                        and np.mean([np.std(s) for s in sectors]) < long*.05):
                    yield _region((x,y,a,b),size,gray.shape,'gray','edge_seal')
                    break


def audit_ink(image):
    if min(image.size) < 96:
        return []
    rgb = np.asarray(image.convert('RGB'))
    scale = min(1.,1120/max(image.size))
    if scale < 1:
        rgb = cv2.resize(rgb,None,fx=scale,fy=scale,interpolation=cv2.INTER_AREA)
    red,green,blue = (c.astype(np.int16) for c in cv2.split(rgb))
    warm = (2*red-green-blue > 31) & (red-blue>7) & (red-green>8)
    cool = (2*blue-red-green > 23) & (blue-green>4) & (blue-red>10) & (red<230)
    marks = list(_pigment(warm,image.size,'red'))
    marks.extend(_pigment(cool,image.size,'blue'))
    marks.extend(_monochrome(cv2.cvtColor(rgb,cv2.COLOR_RGB2GRAY),image.size))
    return marks

