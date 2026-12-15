"""Frozen independent paired benchmark. No external data, no saved page images.

There are 36 independent positive/control pairs (12 per geometry).
All 72 images are grayscale scans delivered to the detector as RGB.
No detector internals or labels are used for matching. One ground truth per positive.
The truth box tightly contains the visible pre-scan imprint, clipping at page edges.
Highest IoU >= 0.35 is a hit. Count all other returned boxes as false positives.
Also report >=85% coverage of the truth box and >=98% coverage of the visible stamp
ink by the matched prediction. These extra checks never change the hit decision.
"""
import math
import os
import sys
import random
from collections import Counter, defaultdict
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageFilter, ImageChops

FONT_DIR = Path(os.environ.get('WINDIR', 'C:/Windows')) / 'Fonts'
SEED = 619357
MIN_IOU, BOX_GOAL, INK_GOAL = .35, .85, .98
# width px, page template, seal angle, gray value on white, scan blur at width
# 1000, circular diameter mm, square side mm, visible width ratio (edge).
# The left/right alternation balances each paper layout and ink group.
SPECS = (
    (1130, 0,  -6,  43, .28, 39, 23, .56),
    ( 965, 1,  16, 115, .55, 41, 21, .67),
    (1350, 2, -27,  32, .84, 37, 26, .43),
    (1024, 3,   2, 159, .45, 40, 24, .52),
    (1296, 0,  31,  94, .63, 42, 25, .45),
    (1188, 1, -14,  19, .38, 38, 20, .57),
    ( 900, 2,   7, 147, .26, 39, 22, .70),
    (1485, 3, -22,  67, .95, 40, 27, .38),
    (1268, 0,  11, 170, .32, 38, 24, .64),
    (1044, 1,  -3, 127, .78, 42, 26, .41),
    (1160, 2,  24,  77, .59, 41, 22, .49),
    ( 935, 3,  -9,  29, .67, 36, 23, .58),
)
SIDE = ('L','R','R','L', 'R','L','L','R', 'R','L','L','R')
# Overlap is a design label for the target area, not a post-hoc classifier.
# (x,y) are fractions of page size. Edge placements use only the y component.
TARGETS = (
    (.72,.795, .786,'clear'),
    (.61,.440, .468,'grid'),
    (.74,.751, .758,'text'),
    (.71,.714, .662,'text'),
    (.65,.517, .497,'text'),
    (.72,.812, .811,'clear'),
    (.48,.475, .519,'grid'),
    (.63,.826, .833,'clear'),
    (.59,.301, .355,'text'),
    (.70,.611, .601,'grid'),
    (.76,.839, .865,'clear'),
    (.42,.369, .339,'text'),
)
FONTS = ('simkai.ttf','simfang.ttf','simsun.ttc','msyhbd.ttc','msyh.ttc','simhei.ttf')
HOUSES = ('岚桥印务服务中心','栖石办公设备有限公司','青藤园区管理服务部',
          '桥北展览策划有限公司','倚山图文制作有限公司','木川后勤服务中心')
NAMES = ('苏景文印','田小舟印','邵田之印','柳安之印','复核专用','林希之印')
GOODS = ('装订夹','展台布','双面胶','留言卡','展示立牌','整理盒','白板擦','资料袋',
         '插页册','记号笔','桌签','纸质标签','牛皮纸袋','索引贴','展示板')
L = Image.Resampling.LANCZOS
B = Image.Resampling.BICUBIC

@lru_cache(None)
def face(n, size):
    return ImageFont.truetype(str(FONT_DIR / FONTS[n]), size)

def noise(rng, size):
    count = size[0]*size[1]
    data = rng.getrandbits(count*8).to_bytes(count, 'little')
    return Image.frombytes('L', size, data)

def imprint(category, i, px, angle, rng):
    # Render ink independently of the document. Preserve the opacity mask, not
    # its rotated canvas, for both tight-box and foreground-pixel scoring.
    n = px * 4
    c = n/2
    mask = Image.new('L', (n,n))
    d = ImageDraw.Draw(mask)
    if category=='square':
        # Two inverse seals, others are single/double outline personal chops.
        inverse = i in (3,10)
        fg = 0 if inverse else 255
        d.rounded_rectangle((2,2,n-3,n-3),radius=round(n*(.01+.009*(i%4))),
            fill=255 if inverse else 0,outline=255,width=round(n*(.032+.007*(i%3))))
        if i in (2,5,9):
            m=round(n*.062)
            d.rectangle((m,m,n-1-m,n-1-m),outline=255,width=max(3,n//84))
        f = face((2,0,1,3,5,0)[i%6],round(.385*n))
        for j,word in enumerate(NAMES[i%6]):
            x = (.697 if j<2 else .303)*n
            y = (.292 if j%2==0 else .708)*n
            d.text((x,y),word,anchor='mm',font=f,fill=fg,stroke_width=max(1,n//176))
    else:
        d.ellipse((1,1,n-2,n-2),outline=255,width=round(n*(.014+.0029*(i%4))))
        if i in (2,7,11):
            m=round(n*.045)
            d.ellipse((m,m,n-1-m,n-1-m),outline=255,width=max(2,n//149))
        def curve(s,span,y,sz,fn,below=False):
            f=face(fn,round(n*sz))
            for j,t in enumerate(s):
                turn=(j/(len(s)-1)-.5)*span
                a=Image.new('L',(n,n))
                ImageDraw.Draw(a).text((c,n*y),t,font=f,anchor='mm',fill=255,stroke_width=max(1,n//410))
                a=a.rotate(turn if below else -turn,resample=B)
                mask.paste(255,mask=a)
        curve(HOUSES[(i+int(category=='edge')*3)%6],(214,232,247)[i%3],
              .15,.146,(2,1,5,3,0)[i%5])
        if i%4!=1:
            pts=[]
            for j in range(10):
                a=j*math.pi/5
                r=n*(.174 if j%2==0 else .069)
                pts.append((c+r*math.sin(a),c-r*math.cos(a)))
            d.polygon(pts,fill=255)
        else:
            d.text((c,c),'收讫',anchor='mm',fill=255,font=face(0,round(.171*n)),stroke_width=n//250)
        if i%4!=2:
            d.text((c,.743*n),('资料专用','财务专用章','办公室','业务专用')[i%4],
                   anchor='mm',fill=255,font=face(1 if i%2 else 5,round(n*.095)),stroke_width=n//370)
        if i%3!=1:
            curve('000'+str(38797012+i),79,.898,.057,4,True)
    mask=mask.rotate(angle,resample=B,expand=True)
    mask=mask.resize(tuple(round(q/4) for q in mask.size),L)
    mask=mask.crop(mask.point(lambda v: 255 if v>64 else 0).getbbox())
    # Uneven pressure and small ink dropouts. Preserve circular geometry.
    grain=noise(rng,mask.size).point(lambda p: 0 if p < (1+i%4) else 218+p//7)
    pressure=noise(rng,(7,7)).point(lambda p: 208+p//6).resize(mask.size,B)
    return ImageChops.multiply(mask,ImageChops.multiply(grain,pressure))

def document(w, h, idx, form, g):
    paper=Image.new('L',(w,h),250-idx%4)
    d=ImageDraw.Draw(paper)
    rng=random.Random(SEED+idx+g*29)
    family=(1,4,2,0)[(idx+g)%4]
    def put(x,y,text,size=.019,fn=None,anc='lm',tone=38):
        d.text((round(x*w),round(y*h)),text,font=face(family if fn is None else fn,
            round(w*size)),anchor=anc,fill=tone)
    def line(x,y,x2,y2,f=.0013):
        d.line((x*w,y*h,x2*w,y2*h),fill=54,width=max(1,round(w*f)))
    def grid(y,z,cols,head,rows):
        for x in cols: line(x,y,x,z)
        for j in range(len(rows)+2):
            yy=y+(z-y)*j/(len(rows)+1)
            line(cols[0],yy,cols[-1],yy)
            if j>len(rows): break
            for k,v in enumerate(head if j==0 else rows[j-1]):
                put((cols[k]+cols[k+1])*.5,yy+(z-y)*.5/(len(rows)+1),v,.017,
                    5 if j==0 else family,'mm')
    def para(start,items,leading):
        for j,t in enumerate(items): put(.109,start+j*leading,t,.019)
    serial='LQ-%04d-%02d'%(3021+idx*2+g,idx+3)
    put(.084,.056,('会务组     现场记录','后勤组     费用登记','仓储组     发货留存','行政组     函件存档')[form],.016,4)
    put(.913,.056,serial,.016,4,'rm')
    line(.08,.077,.92,.077,.0023)
    line(.08,.081,.92,.081,.0009)
    put(.50,.132,('展区协调会议纪要','临时采购费用报销单','展览用品出库明细','关于调整资料移交时间的函')[form],
        .034,(5,2,3,0)[form],'mm')
    if form==0:
        put(.116,.192,'地点　南区多功能厅               记录人　苏景文')
        put(.116,.229,'参加人员　会务组、接待组及展区各负责人')
        para(.292,(
            '一、场地准备与签到安排',
            '　　各组于周五上午分别领取工作牌，参会人员在入口处签到。',
            '　　如需增加展架和折叠桌椅，请于本周内填写物品申请表，',
            '并交给会务组汇总。临时变更请及时告知当日值班人员。',
            '二、材料交接与回收',
            '　　各组统一使用本月印制的登记单，活动结束后按区域整理。',
            '　　已归还的物品在清单上作好标记，损坏情况另行登记。',
            '三、后续安排',
            '　　各区域的负责人在下次会议前提交书面记录并附现场照片。',
            '　　如有其他问题，请联系接待处工作人员。'),.038)
        put(.12,.765,'记录人签字  _______________')
        put(.647,.895,'二〇二六年五月十日')
    elif form==1:
        put(.09,.212,'报销部门　会展服务部')
        put(.91,.212,'附件共 '+str(2+idx%5)+' 张',anc='rm')
        amounts=[rng.randrange(12,490) for j in range(8)]
        rows=[[str(j+1),'05 / %02d'%(7+j),s,('会场','前台','资料室')[j%3],
               '%d.00'%amounts[j],('已验收','已领取')[j%2]] for j,s in enumerate(rng.sample(GOODS,8))]
        rows.append(['','合计','','',str(sum(amounts))+'.00',''])
        grid(.247,.663,[.083,.17,.322,.513,.664,.807,.917],
             ['序号','日期','项目','使用地点','金额（元）','备注'],rows)
        put(.09,.716,'经办人  __________     部门负责人  __________     审核人  __________',.018)
        put(.09,.803,'付款方式      □ 现金        ☑ 转账',.018,4)
        put(.675,.903,'年          月          日')
    elif form==2:
        put(.09,.199,'发货仓库　西区三号库')
        put(.913,.199,'接收部门　布展组',anc='rm')
        rows=[[str(j+1),'W%03d'%(280+idx+j),s,('个','件','箱')[j%3],str(rng.randint(5,95)),
            str(rng.randint(1,4))+' 区'] for j,s in enumerate(rng.sample(GOODS,10))]
        grid(.238,.643,[.058,.155,.325,.58,.674,.807,.942],
             ['序号','货号','物品名称','单位','数量','存放位置'],rows)
        put(.081,.69,'说明　请核对实物和清单，签收后将第二联交库房存档。')
        put(.081,.752,'制单人  __________　　　保管人  __________　　　收货人  __________',.018)
        put(.081,.86,'留存联    □ 仓库    □ 接收部门',.017,4)
    else:
        put(.109,.217,'各协作单位：',.021,5)
        para(.273,(
            '　　因近期档案室整理，原定于下周的材料交接时间有所调整。',
            '现将有关安排函告如下，请提前做好准备。',
            '　　（一）各单位请于本月十五日前，将归档清单交至综合室，',
            '同时注明经办人员和联系电话。已移交的材料无需再次提交。',
            '　　（二）自本月十八日起，按清单顺序分批送交纸质资料。',
            '接收地点为一层服务台。交接时请双方核对并在清单上签字。',
            '　　（三）如需委托代办，请提前说明有关情况并附书面说明。',
            '　　感谢各单位对档案整理工作的支持与配合。'),.044)
        put(.698,.684,'资料管理办公室')
        put(.673,.733,'二〇二六年六月三日')
        put(.11,.861,'附　接收清单（样表）',.018)
    line(.083,.932,.917,.932)
    put(.5,.955,'第 '+str(idx%4+1)+' 页   /   共 4 页',.015,4,'mm',87)
    return paper

def pair(g,category,i):
    w,form,angle,gray,blur,mm,side,visible=SPECS[i]
    h=round(w*1.4142)
    rng=random.Random(SEED+g*123+i)
    paper=document(w,h,i,form,g)
    px=round(w*(side if category=='square' else mm)/210)
    mark=imprint(category,i,px,angle if g!=2 else -angle,rng)
    cx,cy,ey,label=TARGETS[i]
    x=round(cx*w-.5*mark.width)
    y=round(cy*h-.5*mark.height)
    pos_side='-'
    if category=='edge':
        pos_side=SIDE[i]
        x=round(mark.width*(visible-1)) if pos_side=='L' else w-round(mark.width*visible)
        y=round(ey*h-.5*mark.height)
    mask=Image.new('L',paper.size)
    mask.paste(mark,(x,y))
    ink=mask.point(lambda p:255 if p>=85 else 0)
    truth=ink.getbbox()
    assert truth is not None
    ink=ink.crop(truth)
    # Both variants share the same scanner field, grain, and blur. Dark printed
    # text remains dark under an overlapping impression.
    marked=ImageChops.multiply(paper,mask.point(lambda p:255-round(p*(255-gray)/255)))
    grain=noise(rng,paper.size).point(lambda p:125+p//39)
    def scan(p):
        return ImageChops.add(p.filter(ImageFilter.GaussianBlur(blur*w/1000)),grain,
            scale=1,offset=-128).convert('RGB')
    return scan(marked),scan(paper),truth,ink,pos_side,label,gray

def metrics(truth,ink,rect):
    x,y,r,b=truth
    l,t,u,v=map(int,rect)
    x1,y1,x2,y2=max(l,x),max(t,y),min(r,u),min(b,v)
    if x1>=x2 or y1>=y2: return (0.,0.,0.)
    overlap=(x2-x1)*(y2-y1)
    gt=(r-x)*(b-y)
    inter=ink.crop((x1-x,y1-y,x2-x,y2-y)).histogram()[255]
    return overlap/(gt+(u-l)*(v-t)-overlap),overlap/gt,inter/ink.histogram()[255]

def run():
    from local_redactor.visual_redaction import detect_stamps
    stats=defaultdict(Counter)
    def summary(preds):
        return '|'.join(str(p['kind'])+'@'+','.join(str(x) for x in p['bbox']) for p in preds) or '-'
    print('case side target gray truth hit iou box_cov ink_cov positive_predictions control_predictions',flush=True)
    for g,cat in enumerate(('round','square','edge')):
        for i in range(len(SPECS)):
            yes,no,truth,ink,side,target,gray=pair(g,cat,i)
            pos=list(detect_stamps(yes))
            neg=list(detect_stamps(no))
            iou,box,pixels=max((metrics(truth,ink,p['bbox']) for p in pos),default=(0.,0.,0.))
            hit=int(iou>=MIN_IOU)
            counts=dict(n=1,pred=len(pos),tp=hit,fn=1-hit,fp=len(pos)-hit,
                box85=int(hit and box>=BOX_GOAL),ink98=int(hit and pixels>=INK_GOAL),
                neg_fp=len(neg),neg_pages_fp=int(bool(neg)))
            tags=[cat,'ALL','target-'+target,'gray-'+('light' if gray>=140 else 'mid' if gray>=80 else 'dark')]
            if cat=='edge':tags.append('edge-'+side)
            for key in tags:stats[key].update(counts)
            print('%s-%02d'%(cat,i+1),side,target,gray,','.join(map(str,truth)),hit,
                  '%.3f %.3f %.3f'%(iou,box,pixels),summary(pos),summary(neg),flush=True)
    print('SUMMARY (n positive pages and n matched blank controls per row)')
    for key in ['round','square','edge','ALL']+sorted(set(stats)-{'round','square','edge','ALL'}):
        row=stats[key]
        print(key,' '.join(k+'='+str(v) for k,v in row.items()),
              'recall=%.1f%%'%(100*row['tp']/row['n']),flush=True)

if __name__=='__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'src'))
    missing = [name for name in FONTS if not (FONT_DIR/name).is_file()]
    if missing:
        raise SystemExit('This Windows benchmark requires installed fonts: '+', '.join(missing))
    run()
