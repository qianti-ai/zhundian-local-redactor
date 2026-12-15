"""Transient review hints. Only the worker can authorize a source edit."""
from collections import defaultdict
import hashlib

from .errors import RedactorError
from .validation import independent_number_findings


def _words(doc, entities):
    """Exact literals only. Multiple identities for one spelling require manual selection."""
    kinds = defaultdict(set)
    for f in doc['findings']:
        if f.get('enabled') and f.get('original','').strip() and f['segment_id'] != 'filename':
            kinds[f['original']].add((f['kind'], f['entity_id']))
    ambiguous = {e['original'] for e in entities if e.get('split') and not e.get('inactive')}
    trie = {}
    for word, targets in kinds.items():
        node = trie
        for char in word:
            node = node.setdefault(char, {})
        node[None] = None if len(targets) > 1 or word in ambiguous else next(iter(targets))[0]
    return trie


def _candidates(text, trie):
    """Greedy longest match, without regex alternations over a large ledger."""
    pos = 0
    while pos < len(text):
        node = trie
        stop = pos
        for end in range(pos, len(text)):
            node = node.get(text[end])
            if node is None:
                break
            if None in node:
                stop, kind = end + 1, node[None]
        if stop > pos:
            yield pos, stop, kind
            pos = stop
        else:
            pos += 1


def _row(doc, source, **item):
    # Re-identify a specific decision after the UI worker round trip.
    key = (doc['id'], doc['revision'], source, item.get('segment_id'), item.get('start'),
           item.get('end'), item.get('kind'), item.get('original'), item.get('page'),
           item.get('media'), item.get('bbox'), (doc.get('candidate') or {}).get('sha256'))
    return dict(item, source=source, id=hashlib.sha256(repr(key).encode()).hexdigest()[:32])


def _location(loc):
    return {k:loc[k] for k in ('media','page','bbox','sheet','cell','paragraph') if k in loc}


def _frame(doc, location):
    """Only map an output rectangle to the same original bitmap, never a reflowed page."""
    media = location.get('media')
    idx = location.get('page')
    pages = doc.get('pages', [])
    if media:
        page = next((p for p in pages if p.get('media') == media), None)
    elif doc['kind'] in ('pdf','image') and isinstance(idx, int) and 0 <= idx < len(pages):
        page = pages[idx]
    else:
        return {}
    box = location.get('bbox', [])
    if not page or len(box) != 4:
        return {}
    x,y,right,bottom = map(int, box)
    if not (0 <= x < right <= page['width'] and 0 <= y < bottom <= page['height']):
        return {}
    return {('media' if media else 'page'):media or idx, 'bbox':[x,y,right,bottom]}


def _repairs(doc, entities):
    candidate = doc.get('candidate') or {}
    issues = candidate.get('issues', [])
    codes = {i['code'] for i in issues}
    numbers = 'new_sensitive' in codes
    account_cells = set()
    if numbers and doc.get('kind')=='xlsx':
        from .export_checks import _contexts, unchecked_account_numbers
        account_cells = set(_contexts(doc))
    by_segment = defaultdict(list)
    trie = _words(doc, entities)
    for f in doc['findings']:
        if not f.get('superseded'):
            by_segment[f['segment_id']].append(f)
    count = 0
    for seg in doc['segments']:
        sid, text = seg['id'], seg['text']
        if sid == 'filename' or not text:
            continue
        loc = seg.get('location', {})
        opts = list(_candidates(text, trie))
        if numbers:
            opts += [(n['start'], n['end'], n['kind']) for n in independent_number_findings(text)]
        if sid in account_cells:
            opts += [(a,b,'bank_account') for a,b in unchecked_account_numbers(text)]
        prev = 0
        for a,b,kind in sorted(opts, key=lambda t:(t[0],-t[1])):
            if a < prev:
                continue
            prev = b
            hits = [f for f in by_segment[sid] if f['start'] < b and f['end'] > a]
            if any(f['start'] <= a and f['end'] >= b for f in hits):
                continue
            raw = text[a:b]
            if raw.isdigit() and ((a and text[a-1].isdigit()) or text[b:b+1].isdigit()):
                continue
            reason = ''
            if hits:
                reason = '与已有决定重叠，请手工核对选区'
            elif kind is None:
                reason = '涉及同名或多种类型，请手工指定主体'
            elif len(raw.strip()) <= 3 or kind in {'person','date','amount','region'}:
                reason = '请对照上下文逐项确认'
            context = text[max(0,a-13):a] + '【' + raw + '】' + text[b:b+13]
            count += 1
            yield _row(doc, 'literal', segment_id=sid, start=a, end=b, original=raw,
                       kind=kind, action='mark' if kind and not hits else None,
                       bulk=not reason, reason=reason or '同一原词还有未标记的位置',
                       context=context, **_location(loc))
    if not codes:
        return
    # A failed re-OCR can uncover a different line or a number absent in the source OCR.
    seen = set()
    if 'residual' in codes or numbers:
        from itertools import chain
        for seg in chain(candidate.get('segments', []),candidate.get('review_segments', [])):
            frame = _frame(doc, seg.get('location', {}))
            if not frame:
                continue
            s = seg['text']
            if (('residual' in codes and next(_candidates(s,trie), None))
                    or (numbers and next(independent_number_findings(s), None))):
                key = repr(frame)
                if key not in seen:
                    seen.add(key)
                    yield _row(doc, 'raster_text', action='frame', original='图像文字待核对',
                               context=s[:96], reason='成果图片中仍读到疑似敏感文字，核对后可遮蔽此行。', **frame)
    for problem in issues:
        loc = problem.get('location', {})
        frame = _frame(doc,loc)
        if frame:
            key = repr(frame)
            if key not in seen:
                seen.add(key)
                yield _row(doc, problem['code'], action='frame', original='图像残留',
                           reason=problem['message'], **frame)
        elif problem['code'] not in ('residual','new_sensitive') or (not count and not seen):
            yield _row(doc, problem['code'], action=None, original='导出检查',
                       reason=problem['message'], **_location(loc))


def checks(doc, entities):
    if doc.get('needs_detection') or not doc.get('id') or 'revision' not in doc or 'segments' not in doc or 'findings' not in doc:
        return []
    unique = {r['id']: r for r in _repairs(doc,entities)}
    return list(unique.values())


def repair(engine, doc, change):
    """Reject stale or forged coordinates before changing any selection."""
    state = engine._state()
    selected = change.get('ids') if isinstance(change, dict) else None
    if (not isinstance(selected, list) or not selected or not all(isinstance(k,str) for k in selected)
            or len(set(selected)) != len(selected) or change.get('revision') != doc['revision']):
        raise RedactorError('stale','复查位置已变化，请刷新后重新选择。')
    available = {r['id']:r for r in checks(doc,state['entities'])}
    chosen = [available.get(i) for i in selected]
    if any(not r or not r.get('action') for r in chosen):
        raise RedactorError('stale','复查位置已变化或需要手工调整，请核对原文。')
    spans = [{k:r[k] for k in ('segment_id','start','end','kind')} for r in chosen if r['action']=='mark']
    frames = [_frame(doc,r) for r in chosen if r['action']=='frame']
    if not all(frames):
        raise RedactorError('region','图片位置已改变，请重新框选。')
    created = engine._add_findings(doc,spans) if spans else []
    doc.setdefault('regions',[]).extend(frames)
    if created:
        from .ocr_geometry import requires_line_mask
        from .risks import risk
        src = {s['id']:s for s in doc['segments']}
        for f in created:
            seg = src[f['segment_id']]
            loc = seg.get('location', {})
            if (loc.get('ocr') or loc.get('media')) and requires_line_mask(seg,f['start'],f['end']):
                doc.setdefault('risks',[]).append(risk(
                    'ocr','新增选区无法逐字定位，请确认整行重排。',level='high',
                    finding_id=f['id'],action_label='确认整行处理',
                    **{k:f[k] for k in ('segment_id','start','end','original')}))
    engine._invalidate(doc)
    engine._save()
    return engine.snapshot()

