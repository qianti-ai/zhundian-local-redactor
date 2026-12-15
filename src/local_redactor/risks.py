"""Local review queue. Risks never confer implicit permission to retain content."""
from collections import defaultdict
import copy
import uuid
import re
from .errors import RedactorError

_VISUAL={'qr':'二维码','barcode':'条形码','seal':'印章','edge_seal':'骑缝章'}

def risk(source,reason,*,level='medium',**fields):
    return dict(id=uuid.uuid4().hex,source=source,reason=reason,level=level,
                decision='pending',**fields)

def visual_label(region):
    kind=region['kind']
    if kind=='ocr_gap':
        return '未读文字'
    if region.get('ink')=='blue':
        return '蓝色骑缝章' if kind=='edge_seal' else '蓝色印章'
    if region.get('ink')=='gray':
        if kind=='edge_seal':return '黑白骑缝章'
        return '黑白方章' if region.get('shape')=='square' else '黑白章'
    return _VISUAL.get(kind,'视觉敏感区')

def from_visual(region):
    name=visual_label(region)
    reason=('此处疑似有文字未读出，请查看原图。含敏感信息时请遮蔽，否则请明确保留。'
            if region['kind']=='ocr_gap' else f'疑似{name}，请核对遮蔽范围，或明确保留。')
    entry=risk(region['kind'],reason,level='high',
               original=name,region_id=region['id'],
               **{k:region[k] for k in ('page','media','bbox','ink','shape') if k in region})
    if region.get('reviewed'):entry['decision']='mask' if region.get('enabled') else 'keep'
    return entry

def rebuild(doc):
    from .profiles import suggestions
    from .ocr_geometry import requires_line_mask
    entries=[from_visual(r) for r in doc.get('visual_regions',[])]
    entries.extend(doc.get('migration_risks',[]))
    by_id=defaultdict(list)
    for f in doc['findings']:
        if not f.get('superseded'):by_id[f['segment_id']].append(f)
    for seg in doc['segments']:
        loc=seg.get('location',{})
        sid=seg['id']
        for f in by_id[sid]:
            s,e=f['start'],f['end']
            if f.get('reviewed') or not f['enabled']:continue
            if f['kind']=='bank_account' and (loc.get('scalar_type') in ('int','float') and len(f['original'])>15
                    or f.get('confidence',1)<.9 and loc.get('cell')):
                entries.append(risk('excel','疑似账号或数值精度受损，请核对原始凭证。',level='high',
                                    segment_id=sid,start=s,end=e,original=f['original'],finding_id=f['id']))
            if (loc.get('ocr') or loc.get('media')) and requires_line_mask(seg,s,e):
                entries.append(risk('ocr','逐字定位不可靠，遮蔽时将整行擦除并重新排字。',level='high',
                                    segment_id=sid,start=s,end=e,original=f['original'],finding_id=f['id'],action_label='确认整行处理'))
        if (loc.get('ocr_conflict') or (loc.get('ocr') and loc.get('confidence',1)<.76)) and seg['text'].strip():
            entries.append(risk('dual_ocr','原图与去章图结果不同或文字模糊，请核对原图。'+
                         (('另一结果为“'+loc['ocr_alternative']+'”。') if loc.get('ocr_alternative') else ''),
                         original=seg['text'],segment_id=sid,start=0,end=len(seg['text']),kind='custom',action_label='遮蔽整行',
                         **{k:loc[k] for k in ('page','media','bbox') if k in loc}))
    for proposed in suggestions(doc):entries.append(risk(**proposed))
    doc['risks']=sorted(entries,key=lambda r: r['level']!='high')

def require_resolved(doc):
    if any(not r.get('reviewed') for r in doc.get('visual_regions',[])):
        raise RedactorError('seal_review','尚有图片区域未确认。请在风险清单勾选后遮蔽或明确保留。')
    if any(r['level']=='high' and r['decision']=='pending' for r in doc.get('risks',[])):
        raise RedactorError('risk_review','仍有高风险位置待核对。请先在风险清单中处理。')
    if doc.get('enhancement',{}).get('status') in ('running','incomplete'):
        raise RedactorError('enhance_incomplete','增强识别未完成，请重试或明确返回标准识别。')

def sync(doc):
    items={f['id']:f for f in doc['findings']}
    visual={r['id']:r for r in doc.get('visual_regions',[])}
    for r in doc.get('risks',[]):
        target=items.get(r.get('finding_id')) or visual.get(r.get('region_id'))
        if target and target.get('superseded'):
            r['decision']='mask'
        elif target and target.get('reviewed'):
            r['decision']='mask' if target['enabled'] else 'keep'

def _spans(doc,item):
    sid=item.get('segment_id')
    a,b=item.get('start'),item.get('end')
    text=next((s['text'] for s in doc['segments'] if s['id']==sid),None)
    if text is None or not 0<=a<b<=len(text) or text[a:b]!=item['original']:
        raise RedactorError('stale','原文已改变，请重新识别。')
    if item['source']=='boundary':
        return [(sid,a,item['cut'],'organization'),(sid,item['cut'],b,'organization')]
    if item['source']=='alias':
        full,short=item['full'],item['original']
        if not text.startswith(full,item['full_start']):raise RedactorError('stale','全称已改变，请重新识别。')
        if len(short)>=len(full):raise RedactorError('alias','请手工确认全称与简称。')
        found=[]
        pattern=re.compile(re.escape(full)+'|'+re.escape(short))
        for s in doc['segments']:
            if s['id']=='filename':continue
            for match in pattern.finditer(s['text']):
                if s['text'][match.end():].startswith(('分公司','分行','支行','总公司','子公司','分所')):continue
                found.append((s['id'],*match.span(),'organization'))
        return found
    return [(sid,a,b,item['kind'])]

def _undo(doc,state,item):
    before=item.get('undo')
    if not before:return
    affected={f['id']:f for f in doc['findings']}
    if any(affected.get(f['id'])!=f for f in before['after']):
        raise RedactorError('changed','该范围已有后续人工调整，请直接在原文中修改。')
    if before.get('groups'):
        if state.get('last_alias_action')!=item['id']:
            raise RedactorError('changed','已有其他关联变更，请重新核对关联关系。')
        for e in state['entities']:
            if e['id'] in before['groups']:e['group_id']=before['groups'][e['id']]
        state['last_alias_action']=before.get('previous_action')
    remove={f['id'] for f in before['after']}
    doc['findings']=[f for f in doc['findings'] if f['id'] not in remove]+before['prior']
    used={f['entity_id'] for d in state['documents'] for f in d['findings'] if f['enabled']}
    for e in state['entities']:
        if e['id'] in before.get('new_ids',[]) and e['id'] not in used:
            e['inactive']=True  # Preserve restore tokens without learning rejected suggestions.
    del item['undo']

def _adopt(engine,doc,state,item,approval=None):
    if item['source']=='dual_ocr' and item.get('bbox'):
        zone={k:item[k] for k in ('page','media','bbox') if k in item}
        zone['risk_id']=item['id']
        doc.setdefault('regions',[]).append(zone)
        return
    specs=_spans(doc,item)
    if item['source']=='has':
        from .has_boundaries import checked_spans
        specs=checked_spans(doc,state['entities'],item,approval)
    spans=defaultdict(list)
    for sid,a,b,kind in specs:spans[sid].append((a,b,kind))
    retire=[];existing={}
    for f in doc['findings']:
        if f.get('superseded'):continue
        for a,b,kind in spans.get(f['segment_id'],[]):
            if a>=f['end'] or b<=f['start']:continue
            if f['start']==a and f['end']==b and f['kind']==kind and f['enabled']:
                existing[f['segment_id'],a,b,kind]=f
                continue
            if f.get('manual') or f.get('reviewed') or not f['enabled'] or item['source'] not in {'boundary','alias','has'}:
                raise RedactorError('conflict','与已有选区或人工决定冲突，请在原文修正选区，或保留当前处理。')
            if item['source']=='has' and item.get('boundary_change'):
                # checked_spans verified the entire old selection and any newly visible text.
                retire.append(f)
                break
            if item['source']=='has' and (f['kind'] not in {'organization','person','address'}
                    or f['start']<a or f['end']>b or f.get('source')=='has'):
                raise RedactorError('conflict','建议会缩小保护范围或覆盖其他类型，请对照原文手工调整。')
            if item['source']=='boundary':
                if f['start']<item['start'] or f['end']>item['end']:
                    raise RedactorError('conflict','机构建议超出原有范围，请手工调整。')
            elif f['start']<a or f['end']>b:
                raise RedactorError('conflict','简称与另一机构重叠，请手工核对。')
            retire.append(f)
            break
    add=[dict(segment_id=s,start=a,end=b,kind=k) for s,a,b,k in specs if (s,a,b,k) not in existing]
    undo={'prior':copy.deepcopy(retire)}
    selected=engine._validated_additions(doc,add,ignore_ids={f['id'] for f in retire}) if add else []
    prior_ids={e['id'] for e in state['entities']}
    created=engine._commit_additions(doc,selected)
    undo['new_ids']=[e['id'] for e in state['entities'] if e['id'] not in prior_ids]
    for f in retire:
        f.update(enabled=False,superseded=True,superseded_by=[c['id'] for c in created if c['segment_id']==f['segment_id']])
    for f in created:f.update(reviewed=True,source=item['source'])
    created_ids={f['entity_id'] for f in created}
    for e in state['entities']:
        if e['id'] in created_ids:e.pop('inactive',None)
    undo['after']=copy.deepcopy(retire+created)
    if item['source']=='alias':
        ids={f['entity_id'] for f in created+list(existing.values())}
        members=[e for e in state['entities'] if e['id'] in ids]
        if len(ids)!=2 or any(e.get('split') for e in members) or len({e['group_id'] for e in members if e.get('group_id')})>1:
            raise RedactorError('ambiguous','存在同名拆分或其他主体关联，请手工核对。')
        group=next((e['group_id'] for e in members if e.get('group_id')),members[0]['id'])
        undo['groups']={e['id']:e.get('group_id') for e in members}
        for e in members:e['group_id']=group
        undo['previous_action']=state.get('last_alias_action')
        state['last_alias_action']=item['id']
    item['undo']=undo

def decide(engine,doc,change):
    if not isinstance(change,dict):raise RedactorError('risk','请选择复核项目。')
    ids=change.get('ids')
    decision=change.get('decision')
    risks={r['id']:r for r in doc.get('risks',[])}
    if (decision not in ('mask','keep','pending') or not isinstance(ids,list) or not ids
            or any(not isinstance(i,str) or i not in risks for i in ids)):
        raise RedactorError('risk','风险项目已失效，请刷新后重试。')
    state=engine._state()
    # Batch decisions are atomic. Unchanged original bytes, previews and page
    # metadata are never duplicated just to update a few flags.
    doc_keys=('findings','risks','regions','visual_regions','migration_risks')
    state_keys=('entities','counter','last_alias_action')
    saved={k:copy.deepcopy(doc[k]) for k in doc_keys if k in doc}
    previous={k:copy.deepcopy(state[k]) for k in state_keys if k in state}
    try:
        visual={r['id']:r for r in doc.get('visual_regions',[])}
        findings={f['id']:f for f in doc['findings']}
        for key in dict.fromkeys(ids):
            r=risks[key]
            if r['decision']==decision:continue
            if 'region_id' in r or 'finding_id' in r:
                target=visual.get(r.get('region_id')) or findings.get(r.get('finding_id'))
                if not target or target.get('superseded'):raise RedactorError('stale','选区已改变，请重新识别。')
                target.setdefault('initial_enabled',target['enabled'])
                if decision=='pending':
                    for other in risks.values():
                        if other.get('finding_id')==target['id'] or other.get('region_id')==target['id']:
                            other['decision']='pending'
                target.update(enabled=target['initial_enabled'] if decision=='pending' else decision=='mask',reviewed=decision!='pending')
            else:
                _undo(doc,state,r)
                doc['regions']=[zone for zone in doc.get('regions',[]) if zone.get('risk_id')!=key]
                if decision=='mask':
                    if r['source']=='migration':raise RedactorError('migration','请在原文中补标，再确认已核对原位置。')
                    _adopt(engine,doc,state,r,change.get('approved_boundary_id') if len(ids)==1 else None)
            r['decision']=decision
        engine._check_finding_overlaps([f for f in doc['findings'] if f['enabled']])
        sync(doc)
        doc['migration_risks']=[r for r in doc['risks'] if r['source']=='migration' and r['decision']=='pending']
    except Exception:
        for obj,keys,prior in ((doc,doc_keys,saved),(state,state_keys,previous)):
            for key in keys:
                if key not in prior:obj.pop(key,None)
            obj.update(prior)
        raise
    if any(risks[i]['source']=='alias' for i in ids):
        for other in state['documents']:
            if other is not doc:engine._invalidate(other)
