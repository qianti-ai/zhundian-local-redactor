"""Controlled OCR gap experiment. No case inputs, external services or OCR transcripts.

Hide one known bounding box per synthetic page, retaining the pixels. Also
run with every box present to measure duplication on the same layouts.
This tests the recovery stage in isolation, not overall document accuracy.
"""
import io
import json
import random
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'src'))
from local_redactor.runtime import Runtime
from local_redactor.visual_redaction import detect_stamps


def samples(runtime):
    rng=random.Random(887023)
    descriptions=('请检查货物数量及包装','联系邮箱已变更','本次配送凭证共三份',
                  '经办人员已核验原件','配送中心接收登记','小型设备安装记录',
                  '交货时限为十五个工作日','本年度的入库记录')
    for i in range(32):
        size=rng.choice([16,21,26,30,34,41])
        shade=rng.choice([20,77,133,172])
        font=ImageFont.truetype(str(runtime.font_path()),size)
        page=Image.new('RGB',(1030,720),(247,247,247))
        d=ImageDraw.Draw(page)
        if i%2:
            for y in range(50,672,89):
                d.line((33,y,976,y),fill='#777777',width=2)
            for x in (33,216,976):
                d.line((x,50,x,584),fill='#555555',width=1)
        hidden=rng.randint(0,5)
        records=[]
        for n in range(6):
            xy=(rng.randrange(236,351),64+n*89)
            word=descriptions[i%len(descriptions)] if n==hidden else f'第{n+1}组材料检查清单'
            d.text(xy,word,font=font,fill=(shade,)*3 if n==hidden else '#222222')
            x,y,a,b=d.textbbox(xy,word,font=font)
            records.append(dict(bbox=[x-3,y-3,a+3,b+3],text=word,confidence=1.))
        if i%3==0:
            page=page.filter(ImageFilter.GaussianBlur(.8))
        if i%4 in (1,2):
            stream=io.BytesIO()
            page.save(stream,'JPEG',quality=56)
            stream.seek(0)
            page=Image.open(stream).convert('RGB')
        yield page,records,hidden


def main():
    runtime=Runtime(ROOT/'resources')
    # Initialize the same pinned local OCR components as the desktop application.
    runtime.ocr(Image.new('RGB',(320,130),'white'))
    report=dict(pages=0,exact=0,located=0,uncertain=0,unlocated=0,additional_on_full=0,
                suspected_gaps_on_full=0,stamp_candidates_on_unstamped=0)
    for page,records,hidden in samples(runtime):
        report['pages']+=1
        report['stamp_candidates_on_unstamped']+=len(detect_stamps(page))
        full,risks=runtime.recover_ocr(page,records,[])
        report['additional_on_full']+=len(full)-len(records)
        report['suspected_gaps_on_full']+=len(risks)
        rows,gaps=runtime.recover_ocr(page,records[:hidden]+records[hidden+1:],[])
        x,y,a,b=records[hidden]['bbox']
        def covers_midpoint(row):
            l,t,r,u=row['bbox']
            return l<(x+a)/2<r and t<(y+b)/2<u
        hits=[row for row in rows if row.get('ocr_source')=='recovered' and covers_midpoint(row)]
        if hits:
            report['located']+=1
            report['exact']+=int(len(hits)==1 and hits[0]['text']==records[hidden]['text'])
        elif any(covers_midpoint(row) for row in gaps):
            report['uncertain']+=1
        else:
            report['unlocated']+=1
    print(json.dumps(report))


if __name__=='__main__':
    main()
