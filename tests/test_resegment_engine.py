"""Atomic correction of merged findings; all data and predictions are synthetic."""
import copy
from types import SimpleNamespace

import pytest

from local_redactor.engine import Engine
from local_redactor.errors import RedactorError
from local_redactor.mapping import entity_for, restore_text


MERGED = '示例理工大学星海知库'
PARTS = [{'start': 0, 'end': 6, 'kind': 'organization'},
         {'start': 6, 'end': 10, 'kind': 'organization'}]


def make_engine(original=MERGED, prefix='😀申请单位：'):
    state = {'id': 'a' * 32, 'revision': 3, 'counter': 0, 'entities': [], 'documents': [], 'policy': {}}
    entity = entity_for(state, original, 'organization')
    text = prefix + original + '申请公开资料。'
    old = {'id': 'merged', 'segment_id': 's', 'start': len(prefix), 'end': len(prefix) + len(original),
           'original': original, 'kind': 'organization', 'entity_id': entity['id'], 'enabled': True}
    doc = {'id': 'd', 'kind': 'text', 'segments': [{'id': 's', 'text': text, 'location': {}}],
           'findings': [old], 'issues': [], 'regions': [], 'confirmed': True, 'needs_detection': False,
           'candidate': {'valid': True, 'text': '旧版虚构成果'}, 'revision': 5, 'status': 'ready'}
    state['documents'].append(doc)
    engine = Engine.__new__(Engine)
    engine.vault = SimpleNamespace(data=state, save=lambda: None)
    engine.runtime = SimpleNamespace(_verify=lambda _: None)
    engine.snapshot = lambda: copy.deepcopy(state)
    prediction = {k: old[k] for k in ('start', 'end', 'original', 'kind')}
    engine.detector = SimpleNamespace(find_many=lambda segments, policy: {
        segment['id']: [{**prediction, 'confidence': .9}] for segment in segments})
    return engine, state, doc, old


def replace(engine, parts=PARTS):
    return engine.update_review('d', {'replace_finding': {'finding_id': 'merged', 'parts': copy.deepcopy(parts)}})


@pytest.mark.parametrize('enabled', [True, False])
def test_resegment_merged_organizations_even_after_cancellation(enabled):
    engine, state, doc, old = make_engine()
    old['enabled'] = enabled
    previous_entity = copy.deepcopy(state['entities'][0])
    replace(engine)
    assert old['enabled'] is False and old['superseded'] is True
    children = [f for f in doc['findings'] if f['id'] in old['superseded_by']]
    assert [f['original'] for f in children] == ['示例理工大学', '星海知库']
    assert [(f['start'], f['end']) for f in children] == [(6, 12), (12, 16)]
    assert all(f['manual'] and f['enabled'] and f['replaces_finding_id'] == old['id'] for f in children)
    assert state['entities'][0] == previous_entity
    assert len(state['entities']) == 3
    assert doc['candidate'] is None and not doc['confirmed'] and doc['revision'] == 6


def test_resegment_can_leave_public_connector_outside_new_ranges():
    engine, state, doc, old = make_engine('示例理工大学与星海知库')
    replace(engine, [{'start': 0, 'end': 6, 'kind': 'organization'},
                     {'start': 7, 'end': 11, 'kind': 'organization'}])
    edits = engine._edits(doc)
    from local_redactor.textops import apply_edits
    transformed = apply_edits(doc['segments'][0]['text'], edits)
    assert '〕与〔' in transformed and '示例理工大学' not in transformed


@pytest.mark.parametrize('parts', [
    [], [{'start': 0, 'end': 0}], [{'start': -1, 'end': 6}],
    [{'start': 0, 'end': 6}, {'start': 5, 'end': 10}],
    [{'start': 0, 'end': 6}, {'start': 6, 'end': 11}],
    [{'start': 0, 'end': 6}, {'start': 6, 'end': 10, 'kind': 'not-a-kind'}],
    [{'start': 0, 'end': 6}, {'start': True, 'end': 10}],
    [{'start': 0, 'end': 6}, {'start': '6', 'end': 10}],
    [{'start': 0, 'end': 6}, {'start': 6, 'end': 10, 'segment_id': 'another-segment'}],
])
def test_invalid_replacement_parts_leave_all_state_untouched(parts):
    engine, state, _, _ = make_engine()
    before = copy.deepcopy(state)
    with pytest.raises(RedactorError):
        replace(engine, parts)
    assert state == before


def test_stale_source_cannot_resegment_and_does_not_invalidate_candidate():
    engine, state, doc, _ = make_engine()
    doc['segments'][0]['text'] = doc['segments'][0]['text'].replace('星海知库', '中国出版')
    before = copy.deepcopy(state)
    with pytest.raises(RedactorError):
        replace(engine)
    assert state == before


def test_old_and_new_dictionary_tokens_still_restore_exact_originals():
    engine, state, _, _ = make_engine()
    old_token = state['entities'][0]['token']
    replace(engine)
    tokens = [e['token'] for e in state['entities']]
    restored, edits, issues = restore_text('；'.join(tokens), state['entities'])
    assert not issues and len(edits) == 3
    assert restored == MERGED + '；示例理工大学；星海知库'
    assert tokens[0] == old_token


@pytest.mark.parametrize('old_manual', [False, True])
def test_redetection_keeps_parts_and_superseded_history_instead_of_merged_span(old_manual):
    engine, _, doc, old = make_engine()
    old['manual'] = old_manual
    replace(engine)
    previous = copy.deepcopy(doc['findings'])
    engine.detect('d')
    engine.detect('d')
    assert doc['findings'] == previous
    assert [f['original'] for f in doc['findings'] if f['enabled']] == ['示例理工大学', '星海知库']
    first = old['superseded_by'][0]
    engine.update_review('d', {'finding_id': first, 'enabled': False})
    engine.detect('d')
    assert [f['original'] for f in doc['findings'] if f['enabled']] == ['星海知库']


@pytest.mark.parametrize('mode', ['single', 'batch', 'entity_document', 'entity_project'])
def test_restoring_merged_span_cannot_overlap_parts_and_is_atomic_for_entire_scope(mode):
    engine, state, doc, old = make_engine()
    other = copy.deepcopy(doc)
    other['id'] = 'other'
    other['findings'][0]['id'] = 'other-merged'
    other['findings'][0]['enabled'] = False
    state['documents'].insert(0, other)
    replace(engine)
    if mode == 'single':
        update = {'finding_id': old['id'], 'enabled': True}
    elif mode == 'batch':
        update = {'finding_ids': [old['id']], 'enabled': True}
    else:
        update = {'entity_toggle': {'entity_id': old['entity_id'], 'scope': mode.split('_')[1], 'enabled': True}}
    before = copy.deepcopy(state)
    with pytest.raises(RedactorError) as error:
        engine.update_review('d', update)
    assert error.value.code == 'overlap'
    assert state == before  # The non-conflicting earlier document also stays unchanged.


def test_disabled_batch_members_are_validated_against_each_other_before_restoring():
    engine, state, doc, old = make_engine()
    replace(engine)
    children = old['superseded_by']
    engine.update_review('d', {'finding_ids': children, 'enabled': False})
    before = copy.deepcopy(state)
    with pytest.raises(RedactorError):
        engine.update_review('d', {'finding_ids': [old['id'], children[0]], 'enabled': True})
    assert state == before
    engine.update_review('d', {'finding_id': old['id'], 'enabled': True})
    assert old['enabled'] and not old['superseded'] and old['manual']
    engine.detect('d')
    assert [f['id'] for f in doc['findings'] if f['enabled']] == [old['id']]


def test_cancel_then_add_many_supports_split_and_keeps_old_token():
    engine, state, doc, old = make_engine()
    old_token = state['entities'][0]['token']
    engine.update_review('d', {'finding_id': old['id'], 'enabled': False})
    engine.update_review('d', {'add_many': [
        {'segment_id': 's', 'start': old['start'] + p['start'], 'end': old['start'] + p['end'], 'kind': p['kind']}
        for p in PARTS]})
    assert old['superseded'] and len(old['superseded_by']) == 2
    engine.detect('d')
    assert [f['original'] for f in doc['findings'] if f['enabled']] == ['示例理工大学', '星海知库']
    assert restore_text(old_token, state['entities'])[0] == MERGED


def test_add_many_overlap_failure_does_not_modify_dictionary_or_candidate():
    engine, state, _, old = make_engine()
    engine.update_review('d', {'finding_id': old['id'], 'enabled': False})
    before = copy.deepcopy(state)
    with pytest.raises(RedactorError):
        engine.update_review('d', {'add_many': [
            {'segment_id': 's', 'start': old['start'], 'end': old['start'] + 6},
            {'segment_id': 's', 'start': old['start'] + 5, 'end': old['end']}]})
    assert state == before


@pytest.mark.parametrize('workflow', ['replace', 'cancel_add', 'legacy_cancel_add'])
def test_reclassified_same_text_cannot_use_cancelled_old_record_to_exempt_residual(tmp_path, workflow):
    engine, _, doc, old = make_engine()
    if workflow == 'replace':
        replace(engine, [{'start': 0, 'end': len(MERGED), 'kind': 'custom'}])
    else:
        engine.update_review('d', {'finding_id': old['id'], 'enabled': False})
        engine.update_review('d', {'add': {'segment_id': 's', 'start': old['start'], 'end': old['end'], 'kind': 'custom'}})
        if workflow == 'legacy_cancel_add':
            old.pop('superseded')  # Persisted matters from before the new history flag.
    errors = engine._validate(doc, tmp_path / 'synthetic.txt', {'segments': [{'text': MERGED}], 'issues': []})
    assert any(error['code'] == 'residual' for error in errors)


def test_separate_cancelled_occurrence_remains_a_legitimate_public_exemption(tmp_path):
    engine, _, doc, old = make_engine()
    source = doc['segments'][0]
    source['text'] += MERGED
    other_start = source['text'].rindex(MERGED)
    engine.update_review('d', {'finding_id': old['id'], 'enabled': False})
    engine.update_review('d', {'add': {'segment_id': 's', 'start': other_start,
                                     'end': other_start + len(MERGED), 'kind': 'organization'}})
    assert not old.get('superseded')
    assert engine._validate(doc, tmp_path / 'synthetic.txt', {'segments': [{'text': MERGED}], 'issues': []}) == []
