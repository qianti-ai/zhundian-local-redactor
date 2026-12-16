"""Compare local HaS suggestions with current selections, without changing the dictionary."""
from collections import defaultdict

from .errors import RedactorError


_SUGGESTED_LABEL = {'product': '产品名称', 'drug': '药品名称', 'region': '行政区划'}


def _protected_words(entities):
    return {e['original'] for e in entities
            if (e.get('split') or e.get('group_id')) and not e.get('inactive')}


def _protected(f, protected):
    return (not f.get('enabled') or f.get('reviewed') or f.get('manual') or
            f.get('source') == 'has' or f['original'] in protected)


def _high_risks(doc):
    # Retiring the old finding would otherwise silently resolve its OCR safety check.
    return {r['finding_id'] for r in doc.get('risks', []) if r.get('finding_id')
            and r['level'] == 'high' and r['decision'] == 'pending'}


def _manual_adjustment(item, old, protected):
    # Product labels can include a supplier's name. A single approval must
    # not absorb another entity into an unrelated dictionary entry.
    if old and item['kind'] in _SUGGESTED_LABEL:
        return True
    return item['original'] in protected or any(
        _protected(f, protected) or f['kind'] not in {'organization', 'address', 'person'}
        or f['start'] < item['start'] or f['end'] > item['end'] for f in old)


def _compare(text, old, spans, protected):
    """Create a JSON-safe, source-anchored preview. The ranges are contiguous on the new side."""
    first, last = spans[0][0], spans[-1][1]
    a, b = min(first, old[0]['start']), max(last, old[-1]['end'])

    def marked(ranges):
        cursor, output = a, []
        for left, right in ranges:
            output.extend([text[cursor:left], '【', text[left:right], '】'])
            cursor = right
        return ''.join(output) + text[cursor:b]

    previous = [[f['start'], f['end']] for f in old]
    exposed = []
    for left, right in previous:
        if left < first:
            exposed.append(text[left:first])
        if right > last:
            exposed.append(text[last:right])
    locked = (any(_protected(f, protected) or f['kind'] != 'organization' for f in old)
              or any(text[l:r] in protected for l, r in spans)
              or b - a > 120 or '\n' in text[a:b] or '\r' in text[a:b])
    return dict(before=marked(previous), after=marked(spans), exposed=exposed, spans=spans,
                targets=[[f['id'], f['entity_id']] for f in old], locked=locked)


def _groups(candidates, findings):
    """Merge an unambiguous, complete partition of a glued name into one reversible action."""
    orgs = sorted((c for c in candidates if c['kind'] == 'organization'), key=lambda c: c['start'])
    splits, consumed = {}, set()
    for old in findings:
        if old['kind'] != 'organization':
            continue
        parts = [c for c in orgs if old['start'] <= c['start'] and c['end'] <= old['end']]
        if (len(parts) > 1 and parts[0]['start'] == old['start'] and parts[-1]['end'] == old['end']
                and all(x['end'] == y['start'] for x, y in zip(parts, parts[1:]))):
            splits[parts[0]['id']] = parts
            consumed.update(p['id'] for p in parts[1:])
    for c in candidates:
        if c['id'] not in consumed:
            yield c, [[p['start'], p['end']] for p in splits.get(c['id'], [c])]


def review_suggestions(doc, entities, candidates):
    """Use only the original segments. A proposal stays pending until a user reviews it."""
    segments = {s['id']: s['text'] for s in doc['segments']}
    by_segment, proposals = defaultdict(list), defaultdict(list)
    protected = _protected_words(entities)
    high = _high_risks(doc)
    for f in doc['findings']:
        if not f.get('superseded'):
            by_segment[f['segment_id']].append(f)
    for c in candidates:
        sid, a, b = c['segment_id'], c['start'], c['end']
        text = segments.get(sid, '')
        if not 0 <= a < b <= len(text) or text[a:b] != c['original']:
            raise RedactorError('has_anchor', '无法验证增强识别位置，请重试。')
        proposals[sid].append(c)
    pending = []
    for sid, local in proposals.items():
        text = segments[sid]
        current = sorted(by_segment[sid], key=lambda f: f['start'])
        for c, spans in _groups(local, current):
            first, last = spans[0][0], spans[-1][1]
            old = [f for f in current if f['start'] < last and f['end'] > first]
            item = dict(c, source='has', level='medium', decision='pending',
                        action_label='采纳并脱敏', reason='增强识别建议补标，请核对原文。')
            if c['kind'] in _SUGGESTED_LABEL:
                item['reason'] = f"增强识别建议标注为{_SUGGESTED_LABEL[c['kind']]}，请核对原文。"
            if c.get('conflict'):
                item['reason'] = '存在重叠的选区或建议，请对照原文核查。'
            if old and c['kind'] == 'organization' and any(f['kind'] == 'organization' for f in old):
                change = _compare(text, old, spans, protected)
                item.update(end=last, original=text[first:last], boundary_change=change, conflict=True,
                            action_label='核对边界' if change['exposed'] else '采用边界',
                            reason='【】内为脱敏范围，请确认每个机构的边界。')
                if change['locked']:
                    item['manual_only'] = True
            elif _manual_adjustment(item, old, protected):
                item['manual_only'] = True
            if any(f['id'] in high for f in old):
                item.update(manual_only=True, reason='请先处理该位置的高风险提示，再在原文手动核对范围。',
                            action_label='请手动调整')
            elif item.get('manual_only'):
                item.update(reason='涉及已复核、同名关联或不宜直接替换的范围，请在原文手动处理。',
                            action_label='请手动调整')
            pending.append(item)
    return sorted(pending, key=lambda x: (not x.get('boundary_change'), bool(x.get('manual_only'))))


def checked_spans(doc, entities, item, approval):
    """Re-check the exact proposal against the current source before a change or batch decision."""
    if item.get('manual_only'):
        raise RedactorError('conflict', '该处请在原文中手动调整。')
    sid, first, last = item['segment_id'], item['start'], item['end']
    protected = _protected_words(entities)
    old = sorted((f for f in doc['findings'] if f['segment_id'] == sid and not f.get('superseded')
                  and f['start'] < last and f['end'] > first), key=lambda f: f['start'])
    if old and _high_risks(doc).intersection(f['id'] for f in old):
        raise RedactorError('conflict', '该处高风险提示尚未处理，请先核对原文。')
    change = item.get('boundary_change')
    if not change:
        text = next((s['text'] for s in doc['segments'] if s['id'] == sid), '')
        if not 0 <= first < last <= len(text) or text[first:last] != item['original']:
            raise RedactorError('has_anchor', '原文已变化，请重新增强识别。')
        if _manual_adjustment(item, old, protected):
            raise RedactorError('conflict', '所选位置涉及人工处理或同名关联，请手动核对。')
        return [(sid, first, last, item['kind'])]
    spans = change['spans']
    text = next(s['text'] for s in doc['segments'] if s['id'] == sid)
    if (not old or change['locked'] or not spans or spans[0][0] != first or spans[-1][1] != last
            or any(a >= b for a, b in spans)
            or any(x[1] != y[0] for x, y in zip(spans, spans[1:]))
            or _compare(text, old, spans, protected) != change):
        raise RedactorError('stale', '机构标记已调整，请重新增强识别或在原文手动处理。')
    if change['exposed'] and approval != item['id']:
        raise RedactorError('boundary_review', '调整后部分文字将不再遮蔽，请逐项核对并确认。')
    return [(sid, a, b, 'organization') for a, b in spans]
