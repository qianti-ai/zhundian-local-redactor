"""Local stamp candidates and readable replacement layout. No original is changed."""
import hashlib
import re
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .code_regions import detect_codes, visual_issues
from .gray_seals import detect_gray_seals
from .square_seals import detect_square_seals
from .seal_ink import find_ink_clusters
from .seal_audit import audit_ink
from .ocr_geometry import join_identifiers, join_wrapped_addresses, requires_line_mask


def _ring_seals(mask, minimum, original_scale, image):
    """Find complete rings even when other seals or black print break contours."""
    if cv2.countNonZero(mask) < minimum*3:
        return []
    scale = min(1., 960/max(mask.shape))
    if scale < 1:
        mask = cv2.resize(mask,None,fx=scale,fy=scale,interpolation=cv2.INTER_AREA)
    h,w = mask.shape
    if min(h,w)<32:
        return []
    # A seam seal's centre can lie outside the rendered page.
    margin = round(min(h,w)*.25)
    padded = cv2.copyMakeBorder(mask,margin,margin,margin,margin,cv2.BORDER_CONSTANT,value=0)
    rings = cv2.HoughCircles(cv2.GaussianBlur(padded,(5,5),0),cv2.HOUGH_GRADIENT,
                            dp=1.2,minDist=max(30,round(min(h,w)*.08)),param1=90,param2=48,
                            minRadius=max(16,round(minimum*scale*.5)),maxRadius=round(min(h,w)*.54))
    if rings is None:
        return []
    found=[]
    angles=np.linspace(0,2*np.pi,180,endpoint=False)
    radii=np.linspace(.79,1.22,27)[:,None]
    ux,uy=np.cos(angles)*radii,np.sin(angles)*radii
    for a,b,r in rings[0]:
        x,y=a-margin,b-margin
        xx,yy=np.rint(x+ux*r).astype(int),np.rint(y+uy*r).astype(int)
        visible=(xx>=0)&(xx<w)&(yy>=0)&(yy<h)
        valid=visible[13]
        if valid.sum()<43:
            continue
        ink=(mask[np.clip(yy,0,h-1),np.clip(xx,0,w-1)]>100)&visible
        support=ink[:,valid].mean(axis=1)
        # A continuous red ridge, not a line of red headings or a solid logo.
        if max(support[6:21])<.65 or support[:3].mean()>.45 or support[-3:].mean()>.45:
            continue
        radius=r*1.13+3
        edge=x-radius<=0 or x+radius>=w or y-radius<=0 or y+radius>=h
        ratio=scale*original_scale
        box=[max(0,int((x-radius)/ratio)), max(0,int((y-radius)/ratio)),
             min(image.width,int((x+radius)/ratio)+1),min(image.height,int((y+radius)/ratio)+1)]
        found.append({'kind':'edge_seal' if edge else 'seal','bbox':box,
                      'confidence':round(float(max(support[6:21])),3)})
    return found


def detect_stamps(image):
    rgb=np.asarray(image.convert('RGB'))
    scale=min(1.,1400/max(image.size))
    small=cv2.resize(rgb,(max(1,round(image.width*scale)),max(1,round(image.height*scale)))) if scale<1 else rgb
    r,g,b=[small[:,:,i].astype(np.int16) for i in range(3)]
    # Pale impressions often have a red/green ratio under 1.3. Still require
    # a genuine chromatic difference so grey handwriting isn't washed away.
    mask=((r>95)&(r-g>23)&(r-b>20)&(r>g*1.12)).astype(np.uint8)*255
    h,w=mask.shape; minimum=max(36,round(min(h,w)*.035))
    kernel=max(3,round(min(h,w)*.004))|1
    joined=cv2.morphologyEx(mask,cv2.MORPH_CLOSE,np.ones((kernel,kernel),np.uint8))
    contours,_=cv2.findContours(joined,cv2.RETR_EXTERNAL,cv2.CHAIN_APPROX_SIMPLE)
    found=_ring_seals(mask,minimum,scale,image)
    for contour in contours:
        x,y,bw,bh=cv2.boundingRect(contour)
        if bh<minimum or bw<max(12,minimum*.25): continue
        area=cv2.contourArea(contour); perimeter=cv2.arcLength(contour,True)
        density=cv2.countNonZero(mask[y:y+bh,x:x+bw])/max(1,bw*bh)
        fill=area/max(1,bw*bh); circularity=4*np.pi*area/max(1,perimeter*perimeter)
        edge=(x<=max(4,w*.012) or x+bw>=w-max(4,w*.012)
              or y<=max(4,h*.012) or y+bh>=h-max(4,h*.012))
        full=.6<=bw/bh<=1.65 and fill>.42 and circularity>.35
        partial=edge and min(bw,bh)/max(bw,bh)>=.12 and max(bw,bh)>=minimum*1.35 and fill>.17 and circularity>.12
        arc=False
        if len(contour)>=12:
            (cx,cy),(ew,eh),angle=cv2.fitEllipse(contour)
            if (min(ew,eh)>=minimum*1.5 and .65<=ew/max(1,eh)<=1.55
                    and max(ew,eh)<min(h,w)*1.2 and (edge or max(ew,eh) < 1.65*min(bw,bh))):
                points=contour[:,0,:].astype(float)-[cx,cy]
                theta=np.deg2rad(angle);cs,sn=np.cos(theta),np.sin(theta)
                u=(points[:,0]*cs+points[:,1]*sn)/(ew/2)
                v=(-points[:,0]*sn+points[:,1]*cs)/(eh/2)
                bins=np.histogram(np.arctan2(v,u),bins=12,range=(-np.pi,np.pi))[0]
                arc=np.median(np.abs(np.hypot(u,v)-1))<.13 and np.count_nonzero(bins)>=4
                if arc:
                    # Outer/inner arcs interrupted by black text still describe
                    # a stamp; fit the circle before clipping to page boundaries.
                    radius=max(ew,eh)/2+max(3,kernel)
                    x=max(0,int(cx-radius));y=max(0,int(cy-radius))
                    bw=min(w,int(cx+radius)+1)-x;bh=min(h,int(cy+radius)+1)-y
                    edge=(x<=max(4,w*.012) or x+bw>=w-max(4,w*.012)
                          or y<=max(4,h*.012) or y+bh>=h-max(4,h*.012))
                    density=cv2.countNonZero(mask[y:y+bh,x:x+bw])/max(1,bw*bh)
        if not(full or partial or arc) or not .025<density<.65: continue
        pad=max(4,kernel)
        box=[max(0,int((x-pad)/scale)),max(0,int((y-pad)/scale)),
             min(image.width,int((x+bw+pad)/scale)),min(image.height,int((y+bh+pad)/scale))]
        found.append({'kind':'edge_seal' if edge else 'seal','bbox':box,
                      'confidence':round(min(.94,.58+circularity*.25+fill*.12),3)})
    merged=[]
    for item in sorted(found,key=lambda i:-(i['bbox'][2]-i['bbox'][0])*(i['bbox'][3]-i['bbox'][1])):
        box=item['bbox'];area=(box[2]-box[0])*(box[3]-box[1])
        duplicate=False
        for old in merged:
            other=old['bbox'];overlap=max(0,min(box[2],other[2])-max(box[0],other[0]))*max(0,min(box[3],other[3])-max(box[1],other[1]))
            if overlap/max(1,area)>.65:
                # Preserve the full union. The bottom arc of a seam stamp
                # alone can otherwise suppress a larger interrupted top arc.
                old['bbox']=[(min if i<2 else max)(a,b) for i,(a,b) in enumerate(zip(box,other))]
                if item['kind']=='edge_seal':
                    old['kind']='edge_seal'
                duplicate=True
                break
        if not duplicate: merged.append(item)
    # Colour and geometry may describe the same faded impression. Merge
    # only substantially coincident boxes, never a small neighbouring seal.
    for item in detect_gray_seals(image) + detect_square_seals(image):
        box=item['bbox']
        for old in merged:
            other=old['bbox']
            if _overlap(box,other)/max(_area(box),_area(other)) >= .55:
                old['bbox']=[(min if i<2 else max)(a,b) for i,(a,b) in enumerate(zip(box,other))]
                break
        else:
            merged.append(item)
    _merge_ink(merged,find_ink_clusters(small,image.size))
    return sorted(merged,key=lambda item:(item['bbox'][1],item['bbox'][0]))


def _merge_ink(found, additions):
    for item in additions:
        box = item['bbox']
        for saved in found:
            other = saved['bbox']
            common = _overlap(box, other)
            small,large = sorted((_area(box), _area(other)))
            if common / large >= .47 or (common / small > .86 and (
                    saved['kind']==item['kind']=='edge_seal' or small > .42*large)):
                # Distinct close-by imprints should not be combined simply
                # because an overextended edge proposal reaches another box.
                if small > .40*large or common / small > .94:
                    saved['bbox'] = [(min if i < 2 else max)(x,y)
                                     for i,(x,y) in enumerate(zip(box,other))]
                    break
        else:
            found.append(item)


def prepare_ocr(image):
    candidates=detect_stamps(image)
    red_stamps=[c for c in candidates if c.get('ink')!='gray']
    if not red_stamps:
        return image,candidates
    rgb=np.array(image.convert('RGB'),copy=True)
    for candidate in red_stamps:
        x0,y0,x1,y1=candidate['bbox']; area=rgb[y0:y1,x0:x1]
        r,g,b=[area[:,:,i].astype(np.int16) for i in range(3)]
        if candidate.get('ink') == 'blue':
            colored = (b-r>14)&(b-g>7)&(r>80)
        else:
            colored = (r>80)&(r-g>12)&(r-b>10)
        area[colored]=255
    return Image.fromarray(rgb),candidates


def _overlap(a, b):
    return max(0, min(a[2], b[2])-max(a[0], b[0]))*max(0, min(a[3], b[3])-max(a[1], b[1]))


def _area(box):
    return max(1, (box[2]-box[0])*(box[3]-box[1]))


def _merge_stamp_ocr(original, cleaned, stamps):
    """Keep every non-overlapping line, compare both readings near stamp ink."""
    result = [dict(r, ocr_source='original') for r in original]
    for candidate in cleaned:
        box = candidate['bbox']
        if not any(_overlap(box, seal['bbox']) for seal in stamps):
            continue
        matches = [(i, _overlap(box, row['bbox']) / min(_area(box),_area(row['bbox'])))
                   for i,row in enumerate(result) if row.get('ocr_source') == 'original']
        index, ratio = max(matches, key=lambda item:item[1], default=(None,0))
        if ratio < .55:
            result.append(dict(candidate, ocr_source='cleaned'))
            continue
        primary = result[index]
        # Changed segmentation must not silently discard an entire neighbouring
        # clause. Keep both if one box covers only part of the other.
        if _overlap(box, primary['bbox']) / max(_area(box),_area(primary['bbox'])) < .58:
            primary['ocr_conflict'] = True
            result.append(dict(candidate,ocr_source='cleaned',ocr_conflict=True))
            continue
        secondary = dict(candidate, ocr_source='cleaned')
        if primary.get('confidence',0) < secondary.get('confidence',0):
            primary, secondary = secondary, primary
        if primary['text'] != secondary['text']:
            primary['ocr_conflict'] = True
            primary['ocr_alternative'] = secondary['text']
            primary['bbox'] = [(min if j<2 else max)(a,b)
                               for j,(a,b) in enumerate(zip(primary['bbox'],secondary['bbox']))]
        else:
            primary['ocr_source'] = 'both'
        result[index] = primary
    return sorted(result, key=lambda row:(row['bbox'][1], row['bbox'][0]))


def _visual_regions(stamps, codes):
    # A square finder pattern is not a second object. Require near-total
    # coincidence to avoid hiding a distinct stamp next to a QR code.
    return [s for s in stamps if not (s.get('shape')=='square' and any(
            c['kind']=='qr' and _overlap(s['bbox'],c['bbox'])/max(_area(s['bbox']),_area(c['bbox']))>.75
            for c in codes))] + codes


def read_image(image, runtime, *, returning=False, validation=False):
    """Only the raw bitmap may supply validation/return text. Always recheck codes on validation."""
    original = runtime.ocr(image)
    if returning and not validation:
        return original, []
    if validation:
        stamps = detect_stamps(image)
        # Do not enlarge a retained object with a differently padded second
        # estimate. New evidence elsewhere has its own, separately checked box.
        for item in audit_ink(image):
            box = item['bbox']
            if not any(_overlap(box,other['bbox']) >= .55*max(
                    _area(box),_area(other['bbox'])) for other in stamps):
                stamps.append(item)
    else:
        cleaned, stamps = prepare_ocr(image)
        red_stamps=[c for c in stamps if c.get('ink')!='gray']
        if red_stamps:
            original = _merge_stamp_ocr(original, runtime.ocr(cleaned), red_stamps)
    candidates = _visual_regions(stamps,detect_codes(image))
    if hasattr(runtime, 'recover_ocr'):
        original, gaps = runtime.recover_ocr(image, original, candidates)
        candidates.extend(g for g in gaps if not validation or g.get('recheck'))
    return join_wrapped_addresses(join_identifiers(original)), candidates


def visual_notices(regions, segments):
    messages = []
    if any(r['kind'] in ('seal','edge_seal') for r in regions):
        messages.append(('stamp_review','发现疑似印章或骑缝章。遮蔽会同时覆盖框内正文，请逐项检查范围。'))
    if any(r.get('ink')=='gray' for r in regions):
        messages.append(('gray_seal','黑白章与正文可能重叠，识别时保留原图。请检查章边、签名和浅色残印。'))
    if any(r['kind']=='ocr_gap' for r in regions):
        messages.append(('ocr_gap','有疑似文字未能可靠读出，请在风险清单中定位并决定是否遮蔽。'))
    recovered=sum(s['location'].get('ocr_source')=='recovered' for s in segments)
    if recovered:
        messages.append(('ocr_recovered',f'局部补读了 {recovered} 处文字，请对照原件确认。'))
    if any(r['kind'] in ('qr','barcode') for r in regions):
        messages.append(('code_review','发现疑似二维码或条形码，请选择遮蔽或明确保留。'))
    conflicts = sum(bool(s['location'].get('ocr_conflict')) for s in segments)
    if conflicts:
        messages.append(('ocr_conflict',f'原图与去章图有 {conflicts} 处识别差异，请对照原图复核。'))
    if any(s['location'].get('ocr_fallback') for s in segments):
        messages.append(('ocr_fallback','部分文字无法可靠定位到字符，替换时会整行重绘，请复核。'))
    return [{'code':code,'message':message,'blocking':False} for code,message in messages]


def visual_candidates(candidates, **location):
    result=[]
    for candidate in candidates:
        item={**candidate,**location,'enabled':True,'reviewed':False}
        key=repr((location,item['kind'],item['bbox'])).encode()
        item['id']='visual-'+hashlib.sha256(key).hexdigest()[:20]
        result.append(item)
    return result


def inspect_visuals(document, runtime=None, work_dir=None):
    found=[]
    for index,page in enumerate(document.get('pages',[])):
        if document['kind'] in {'docx','xlsx'} and not page.get('media'): continue
        with Image.open(page['path']) as image:
            candidates=_visual_regions(detect_stamps(image),detect_codes(image))
        location={'media':page['media']} if page.get('media') else {'page':index}
        found.extend(visual_candidates(candidates,**location))
    return found


def _layout(draw, text, font, x, y):
    draw.text((x,y),text,font=font,fill='black',anchor='lt')
    return {'text':text,'position':(x,y),'font_size':font.size,
            'baseline':y-font.getbbox(text,anchor='ls')[1],
            'width':draw.textlength(text,font=font),'layer':None}


def mask_box(image, item):
    """Use identical bounds for visible paint and suppression of hidden text."""
    x0,y0,x1,y1=item['bbox']
    if not (0<=x0<x1<=image.width and 0<=y0<y1<=image.height):
        from .errors import RedactorError
        raise RedactorError('image_bbox','图片文字超出当前页面，请重新识别。')
    pad = max(3, round((y1-y0)*.13)) if item.get('partial') else 3
    left = pad if not item.get('partial') or item.get('left_edge') else 0
    right = pad if not item.get('partial') or item.get('right_edge') else 0
    return [max(0,x0-left),max(0,y0-pad),min(image.width,x1+right),min(image.height,y1+pad)]


def render_replacements(image, items, regions, font_path, *, native_notes=False, marker_prefix=''):
    """Return modified image, exact text layouts, and numbered note records.

    Office always uses short image markers and native notes outside images so
    recovery never depends on OCR of placeholders, regardless of available space.
    PDFs keep fitting replacements in place and append overflow in a readable
    image footer; both placements have an exact native text layer.
    """
    image=image.convert('RGB').copy(); draw=ImageDraw.Draw(image)
    layouts={}; overflow=[]
    boxes = [mask_box(image,item) for item in items]
    for box in boxes:
        draw.rectangle(box,fill='white')
    for item,box in zip(items,boxes):
        if not item['text']:
            # Continuation of an identifier whose first line carries its token.
            continue
        x0,y0,x1,y1=item['bbox']
        if any(max(box[0],r[0])<min(box[2],r[2]) and max(box[1],r[1])<min(box[3],r[3]) for r in regions):
            # Never move partly covered text into a readable footer: the covered
            # characters may be exactly the sensitive content the reviewer hid.
            continue
        if 'tokens' in item and any(other['id']!=item['id'] and _overlap(box,b)
                                    for other,b in zip(items,boxes)):
            # OCR sometimes splits one physical line into two overlapping rows.
            # Never copy text covered by the adjacent edit into an image note.
            item=dict(item,text=item['tokens'])
        size=max(12,min(120,round((box[3]-box[1])*.72)))
        minimum=max(16,round((y1-y0)*.35)) if item.get('partial') else max(12,round(size*.65))
        font=ImageFont.truetype(str(font_path),size)
        while size>minimum and draw.textlength(item['text'],font=font)>box[2]-box[0]-4:
            size-=1; font=ImageFont.truetype(str(font_path),size)
        if not native_notes and draw.textlength(item['text'],font=font)<=box[2]-box[0]-4 and size<=box[3]-box[1]:
            height = font.getbbox(item['text'],anchor='lt')[3]
            top = max(0,(y0+y1-height)/2) if item.get('partial') else box[1]+1
            layouts.setdefault(item['id'],[]).append(_layout(draw,item['text'],font,box[0]+1,top))
        else:
            number=len(overflow)+1
            label=f'{marker_prefix}{number}'
            overflow.append({**item,'number':number,'label':label})
            marker=f'[{label}]'; marker_size=max(8,min(18,int(box[3]-box[1]-2)))
            marker_font=ImageFont.truetype(str(font_path),marker_size)
            while marker_size>7 and draw.textlength(marker,font=marker_font)>box[2]-box[0]-2:
                marker_size-=1;marker_font=ImageFont.truetype(str(font_path),marker_size)
            if draw.textlength(marker,font=marker_font)<=box[2]-box[0]-2:
                draw.text((box[0]+1,box[1]+1),marker,font=marker_font,fill='black',anchor='lt')
    for box in regions: draw.rectangle(box,fill='black')
    if overflow and not native_notes:
        font=ImageFont.truetype(str(font_path),max(18,min(40,image.width//45)))
        longest=max(draw.textlength(t,font=font) for item in overflow for t in re.findall(r'〔[^〕]+〕|.',item['text']))
        width=max(image.width,int(longest)+32,240)
        lines=[]
        for item in overflow:
            current=f"[{item['label']}] "
            for part in re.findall(r'〔[^〕]+〕|.',item['text']):
                if draw.textlength(current+part,font=font)>width-24 and current:
                    lines.append((item['id'],current));current=''
                current+=part
            if current: lines.append((item['id'],current))
        expanded=Image.new('RGB',(width,image.height+24+len(lines)*(font.size+8)),'white')
        expanded.paste(image,(0,0)); draw=ImageDraw.Draw(expanded)
        draw.line((0,image.height+5,width,image.height+5),fill='#9ca3af',width=2)
        y=image.height+14
        for ident,line in lines:
            layouts.setdefault(ident,[]).append(_layout(draw,line,font,12,y));y+=font.size+8
        image=expanded
    return image,layouts,overflow
