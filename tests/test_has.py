"""Deterministic tests of offline HaS plumbing. Base installations need no optional files."""
import importlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from local_redactor.errors import RedactorError
from local_redactor.has import HasScanner, WEIGHTS, _decode

ROOT = Path(__file__).resolve().parents[1]


def fake_scanner(tmp_path, monkeypatch, infer):
    scanner = HasScanner(tmp_path)
    monkeypatch.setattr(scanner, '_load', lambda: None)
    monkeypatch.setattr(scanner, '_infer', infer)
    return scanner


def test_unavailable_or_bad_model_fails_before_inference(tmp_path, monkeypatch):
    scanner = HasScanner(tmp_path)
    assert not scanner.status()['ready']
    with pytest.raises(RedactorError) as missing:
        scanner.scan([], [])
    assert missing.value.code == 'has_missing'
    scanner.path.parent.mkdir()
    scanner.path.write_bytes(b'invalid')
    monkeypatch.setattr(scanner, 'status', lambda: {'ready': True})
    with pytest.raises(RedactorError) as bad:
        scanner.scan([], [])
    assert bad.value.code == 'has_digest'
    assert scanner._model is None


def test_readonly_suggestions_and_exact_offsets(tmp_path, monkeypatch):
    text = '📝甲方雨岸中心，雨岸中心和许晴'
    findings = [dict(segment_id='one', kind='organization', start=3, end=7, enabled=False),
                dict(segment_id='one', kind='organization', start=8, end=10, enabled=True)]
    segments = [dict(id='one', text=text), dict(id='two', text='１２３４５６７８９０')]
    before = json.dumps([segments, findings])
    scanner = fake_scanner(tmp_path, monkeypatch, lambda _: {
        '组织': ['雨岸中心', '雨岸中心', '不存在的名字'], '人名': ['许晴']})
    result = scanner.scan(segments, findings)
    assert result['complete'] and result['skipped_numeric'] == 1 and result['unmatched'] == 1
    assert [(x['start'], x['end'], x['conflict']) for x in result['candidates']] == [(8, 12, True), (13, 15, False)]
    for item in result['candidates']:
        assert text[item['start']:item['end']] == item['original']
        assert 'entity_id' not in item and 'confidence' not in item
    assert before == json.dumps([segments, findings])


def test_ambiguous_candidates_and_duplicate_literal_retain_locations(tmp_path, monkeypatch):
    scanner = fake_scanner(tmp_path, monkeypatch, lambda _: {'组织':['红梅花园'], '人名':['红梅']})
    result = scanner.scan([dict(id=str(i), text='红梅花园') for i in range(2)], [])
    assert len(result['candidates']) == 4
    assert all(x['conflict'] for x in result['candidates'])


def test_long_windows_overlap_and_do_not_mix_pages_or_sheets(tmp_path, monkeypatch):
    seen = []
    def infer(text):
        seen.append(text)
        return {'人名':['陈舟'] if '陈舟' in text else []}
    scanner = fake_scanner(tmp_path, monkeypatch, infer)
    parts = [dict(id='a', text='字'*1060+'陈舟'+'字'*200, location={'page':0}),
             dict(id='b', text='乙方', location={'page':1}),
             dict(id='c', text='甲方', location={'sheet_index':2}),
             dict(id='d', text='甲方', location={'sheet_index':3})]
    log = []
    result = scanner.scan(parts, [], progress=lambda a,b:log.append((a,b)))
    assert len(seen) == 5 and log[-1] == (5,5)
    assert len(result['candidates']) == 1
    assert result['candidates'][0]['start'] == 1060


def test_truncated_reply_retries_with_overlap_or_fails(tmp_path, monkeypatch):
    def infer(text):
        if len(text) > 150:
            return None
        return {'人名':['陆意'] if '陆意' in text else []}
    scanner = fake_scanner(tmp_path, monkeypatch, infer)
    result = scanner.scan([dict(id='one', text='甲'*100+'陆意'+'乙'*100)], [])
    assert result['chunks'] == 2
    assert len(result['candidates']) == 1 and result['candidates'][0]['start'] == 100
    monkeypatch.setattr(scanner, '_infer', lambda _:None)
    with pytest.raises(RedactorError) as failed:
        scanner.scan([dict(id='one',text='短文本')], [])
    assert failed.value.code == 'has_truncated'


@pytest.mark.parametrize('bad', ['[]','{}','null','{"人名":null}', '{"人名":"保密内容"}',
                                 '{"组织":[],"组织":[]}', '{"人名":[{}]}','{"未知":[]}', '{"地址":'])
def test_invalid_predictions_do_not_escape_to_messages(bad):
    with pytest.raises(RedactorError) as error:
        _decode(bad)
    assert error.value.code == 'has_format' and '保密内容' not in str(error.value)


def test_scanner_uses_token_budget_and_close(tmp_path):
    tokens, closed = [], []
    def tokenize(data, *, special, add_bos):
        tokens.append((data, special))
        return [1] * len(data)
    def completion(**kwargs):
        assert isinstance(kwargs['prompt'], list)
        return {'choices':[{'finish_reason':'stop','text':'{"人名":["甲乙"]}'}]}
    scanner = HasScanner(tmp_path)
    scanner._model = SimpleNamespace(tokenize=tokenize, create_completion=completion,
                                     close=lambda:closed.append(True))
    assert scanner._infer('<|im_start|>甲乙') == {'人名':['甲乙']}
    assert [value for _,value in tokens] == [True,False,True]
    assert scanner._infer('超'*1000) is None
    scanner.close()
    scanner.close()
    assert closed == [True] and scanner._model is None


def test_benchmark_is_fixed_and_fully_annotated(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT/'scripts'))
    generator = importlib.import_module('has_cases')
    corpus = list(generator.cases())
    assert len(corpus) == 120 and len({x['text'] for x in corpus}) == len(corpus)
    assert len({x['genre'] for x in corpus}) == 6
    assert sum(len(x['entities']) for x in corpus) == 1140
    for case in corpus:
        end = 0
        for span in case['entities']:
            assert end <= span['start'] < span['end'] <= len(case['text'])
            end = span['end']


def test_build_helper_never_downloads_by_default(tmp_path,monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT/'scripts'))
    builder = importlib.import_module('prepare_has')
    monkeypatch.setattr(builder, 'CACHE', tmp_path)
    monkeypatch.setattr(builder, 'assets', lambda: {WEIGHTS: ('https://example.invalid', 'invalid')})
    monkeypatch.setattr(builder.urllib.request, 'urlopen', lambda *_:pytest.fail('attempted network access'))
    with pytest.raises(RuntimeError,match='Invalid HaS artifact'):
        builder.verify()
