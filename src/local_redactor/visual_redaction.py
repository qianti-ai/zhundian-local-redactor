"""Local stamp candidates and readable replacement layout. No original is changed."""
import hashlib
import re
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont


def detect_stamps(image):
    rgb=np.asarray(image.convert('RGB'))
    scale=min(1.,1400/max(image.size))
    small=cv2.resize(rgb,None,fx=scale,fy=scale) if scale<1 else rgb
    r,g,b=[small[:,:,i].astype(np.int16) for i in range(3)]
    mask=((r>95)&(r-g>35)&(r-b>30)&(r>g*1.3)).astype(np.uint8)*255
    h,w=mask.shape; minimum=max(36,round(min(h,w)*.035))
    kernel=max(3,round(min(h,w)*.004))|1
    joined=cv2.morphologyEx(mask,cv2.MORPH_CLOSE,np.ones((kernel,kernel),np.uint8))
    contours,_=cv2.findContours(joined,cv2.RETR_EXTERNAL,cv2.CHAIN_APPROX_SIMPLE)
    found=[]
    for contour in contours:
        x,y,bw,bh=cv2.boundingRect(contour)
        if bh<minimum or bw<max(12,minimum*.25): continue
        area=cv2.contourArea(contour); perimeter=cv2.arcLength(contour,True)
        density=cv2.countNonZero(mask[y:y+bh,x:x+bw])/max(1,bw*bh)
        fill=area/max(1,bw*bh); circularity=4*np.pi*area/max(1,perimeter*perimeter)
        edge=x<=max(4,w*.012) or x+bw>=w-max(4,w*.012)
        full=.6<=bw/bh<=1.65 and fill>.42 and circularity>.35
        partial=edge and .12<=bw/bh<=1.4 and bh>=minimum*1.35 and fill>.17 and circularity>.12
        arc=False
        if len(contour)>=12:
            (cx,cy),(ew,eh),angle=cv2.fitEllipse(contour)
            if min(ew,eh)>=minimum*1.5 and .65<=ew/max(1,eh)<=1.55 and max(ew,eh)<min(h,w)*1.2:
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
                    edge=x<=max(4,w*.012) or x+bw>=w-max(4,w*.012)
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
            if overlap/max(1,area)>.65: duplicate=True;break
        if not duplicate: merged.append(item)
    return sorted(merged,key=lambda item:(item['bbox'][1],item['bbox'][0]))


def prepare_ocr(image):
    candidates=detect_stamps(image)
    rgb=np.array(image.convert('RGB'),copy=True)
    for candidate in candidates:
        x0,y0,x1,y1=candidate['bbox']; area=rgb[y0:y1,x0:x1]
        r,g,b=[area[:,:,i].astype(np.int16) for i in range(3)]
        red=(r>80)&(r-g>25)&(r-b>20)
        area[red]=255
    return Image.fromarray(rgb),candidates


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
            candidates=detect_stamps(image)
        location={'media':page['media']} if page.get('media') else {'page':index}
        found.extend(visual_candidates(candidates,**location))
    return found


def _layout(draw, text, font, x, y):
    draw.text((x,y),text,font=font,fill='black',anchor='lt')
    return {'text':text,'position':(x,y),'font_size':font.size,
            'baseline':y-font.getbbox(text,anchor='ls')[1],
            'width':draw.textlength(text,font=font),'layer':None}


def render_replacements(image, items, regions, font_path, *, native_notes=False, marker_prefix=''):
    """Return modified image, exact text layouts, and numbered note records.

    Office always uses short image markers and native notes outside images so
    recovery never depends on OCR of placeholders, regardless of available space.
    PDFs keep fitting replacements in place and append overflow in a readable
    image footer; both placements have an exact native text layer.
    """
    image=image.convert('RGB').copy(); draw=ImageDraw.Draw(image)
    layouts={}; overflow=[]
    for item in items:
        x0,y0,x1,y1=item['bbox']
        box=[max(0,x0-3),max(0,y0-3),min(image.width,x1+3),min(image.height,y1+3)]
        if any(r[0]<=box[0]+3 and r[1]<=box[1]+3 and r[2]>=box[2]-3 and r[3]>=box[3]-3 for r in regions):
            continue
        draw.rectangle(box,fill='white')
        if any(max(box[0],r[0])<min(box[2],r[2]) and max(box[1],r[1])<min(box[3],r[3]) for r in regions):
            # Never move partly covered text into a readable footer: the covered
            # characters may be exactly the sensitive content the reviewer hid.
            continue
        size=max(12,round((box[3]-box[1])*.72)); minimum=max(12,round(size*.65))
        font=ImageFont.truetype(str(font_path),size)
        while size>minimum and draw.textlength(item['text'],font=font)>box[2]-box[0]-4:
            size-=1; font=ImageFont.truetype(str(font_path),size)
        if not native_notes and draw.textlength(item['text'],font=font)<=box[2]-box[0]-4 and size<=box[3]-box[1]:
            layouts[item['id']]=[_layout(draw,item['text'],font,box[0]+1,box[1]+1)]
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
