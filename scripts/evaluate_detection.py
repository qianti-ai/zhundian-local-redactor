"""Evaluate actual local rules/NER and OCR on fixed synthetic Chinese legal samples.

This is a reproducible diagnostic report, not an accuracy certification. False
positives and misses are retained in the report; a low score does not get hidden
behind a successful process exit code. No network or customer data is used.
"""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import sys
import time
from unittest.mock import patch

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont

from local_redactor.detection import Detector
from local_redactor.runtime import Runtime

BASE = Path(__file__).resolve().parents[1]
KINDS = ['person', 'organization', 'id_card', 'phone', 'email',
         'bank_account', 'credit_code', 'address', 'date', 'amount', 'region']


def digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def expected_spans(case):
    result = []
    for item in case['entities']:
        start = -1
        for _ in range(item.get('occurrence', 0) + 1):
            start = case['text'].find(item['text'], start + 1)
            if start < 0:
                raise ValueError(f"Invalid fixture annotation in {case['id']}")
        result.append({'kind': item['kind'], 'start': start,
                       'end': start + len(item['text']), 'original': item['text']})
    assert len({(x['kind'], x['start'], x['end']) for x in result}) == len(result)
    return result


def metrics(tp, fp, fn):
    precision = tp / (tp + fp) if tp + fp else None
    recall = tp / (tp + fn) if tp + fn else None
    return {'true_positives': tp, 'false_positives': fp, 'false_negatives': fn,
            'precision': round(precision, 4) if precision is not None else None,
            'recall': round(recall, 4) if recall is not None else None,
            'f1': round(2 * tp / (2 * tp + fp + fn), 4) if 2 * tp + fp + fn else None}


def score_case(case, predictions):
    expected = expected_spans(case)
    key = lambda x: (x['kind'], x['start'], x['end'])
    gold = {key(item): item for item in expected}
    found = {key(item): item for item in predictions}
    counts = {kind: metrics(sum(k in found and k[0] == kind for k in gold),
                           sum(k not in gold and k[0] == kind for k in found),
                           sum(k not in found and k[0] == kind for k in gold)) for kind in KINDS}
    preserve_checks = []
    for value in case.get('preserve', []):
        start = case['text'].index(value)
        overlaps = [p for p in predictions if p['start'] < start + len(value) and p['end'] > start]
        preserve_checks.append({'text': value, 'preserved': not overlaps, 'overlapping_predictions': overlaps})
    return {'id': case['id'], 'genre': case['genre'], 'text': case['text'], 'expected': expected,
            'predictions': predictions, 'by_type': counts,
            'false_positives': [p for k, p in found.items() if k not in gold],
            'false_negatives': [p for k, p in gold.items() if k not in found],
            'default_preservation_checks': preserve_checks}


def aggregate(reports):
    counts = {}
    for kind in KINDS:
        counts[kind] = metrics(*(sum(report['by_type'][kind][field] for report in reports)
                                 for field in ['true_positives', 'false_positives', 'false_negatives']))
    overall = metrics(*(sum(value[field] for value in counts.values())
                        for field in ['true_positives', 'false_positives', 'false_negatives']))
    return {'by_type': counts, 'micro_average': overall}


def edit_counts(reference, recognized):
    """Levenshtein S/D/I, keeping OCR errors separate from entity detection."""
    previous = [(i, 0, 0, i) for i in range(len(recognized) + 1)]
    for i, expected in enumerate(reference, 1):
        current = [(i, 0, i, 0)]
        for j, actual in enumerate(recognized, 1):
            if expected == actual:
                current.append(previous[j - 1])
            else:
                sub, delete, insert = previous[j - 1], previous[j], current[j - 1]
                current.append(min((sub[0] + 1, sub[1] + 1, sub[2], sub[3]),
                                   (delete[0] + 1, delete[1], delete[2] + 1, delete[3]),
                                   (insert[0] + 1, insert[1], insert[2], insert[3] + 1)))
        previous = current
    distance, substitutions, deletions, insertions = previous[-1]
    return {'reference_characters': len(reference), 'recognized_characters': len(recognized),
            'substitutions': substitutions, 'deletions': deletions, 'insertions': insertions,
            'edit_distance': distance, 'character_error_rate': round(distance / len(reference), 4)}


def render_scan(text, spec, font_path):
    font = ImageFont.truetype(str(font_path), spec['font_size'])
    lines, line = [], ''
    for character in text:
        if font.getlength(line + character) > 1050:
            lines.append(line)
            line = ''
        line += character
    if line:
        lines.append(line)
    image = Image.new('RGB', (1200, max(350, len(lines) * 65 + 120)), 'white')
    draw = ImageDraw.Draw(image)
    for i, value in enumerate(lines):
        draw.text((65, 50 + i * 65), value, font=font, fill='black')
    if spec['scale'] != 1:
        size = image.size
        image = image.resize(tuple(round(v * spec['scale']) for v in size), Image.Resampling.BILINEAR)
        image = image.resize(size, Image.Resampling.BILINEAR)
    if spec['blur_radius']:
        image = image.filter(ImageFilter.GaussianBlur(spec['blur_radius']))
    return ImageEnhance.Contrast(image).enhance(spec['contrast'])


def frozen_path_audit():
    bundle = BASE / 'dist' / 'ZhundianRedactor' / '_internal'
    if not bundle.is_dir():
        return {'method': 'static review', 'bundle_present': False,
                'result': 'Runtime defaults to sys._MEIPASS/resources when frozen; no repository absolute path.'}
    env = {k: v for k, v in os.environ.items() if k != 'ZD_REDACTOR_RESOURCES'}
    with patch.dict(os.environ, env, clear=True), patch.object(sys, '_MEIPASS', str(bundle), create=True):
        runtime = Runtime()
    return {'method': 'frozen-path simulation against existing bundle; not clean-VM execution',
            'bundle_present': True, 'resources_resolve_inside_bundle': runtime.root == bundle / 'resources',
            'office_resolves_inside_bundle': runtime._soffice().is_relative_to(bundle),
            'bundled_office_exists': runtime._soffice().is_file(),
            'bundled_font_exists': (runtime.root / 'fonts' / 'NotoSansSC-Regular.ttf').is_file(),
            'conversion_scratch_in_local_appdata': runtime._conversion_root.is_relative_to(Path(os.environ['LOCALAPPDATA'])),
            'result': 'Runtime resource selection and conversion scratch do not require the source repository.'}


def run(fixtures, output):
    started = time.perf_counter()
    corpus = json.loads(fixtures.read_text(encoding='utf-8'))
    runtime = Runtime()
    runtime._verify('ner')
    detector = Detector(runtime.root)
    policy = corpus['default_policy']
    reports = [score_case(case, detector.find(case['text'], policy)) for case in corpus['cases']]
    by_id = {case['id']: case for case in corpus['cases']}
    ocr_reports = []
    image_dir = BASE / 'build' / 'detection-evaluation'
    image_dir.mkdir(parents=True, exist_ok=True)
    for spec in corpus['ocr_cases']:
        case = by_id[spec['case_id']]
        image = render_scan(case['text'], spec, runtime.font_path())
        image.save(image_dir / (spec['id'] + '.png'))
        # Line wrapping is a rendering detail: compare whitespace-stripped strings.
        blocks = runtime.ocr(image)
        recognized = ''.join(''.join(block['text'].split()) for block in blocks)
        reference = ''.join(case['text'].split())
        expected_surfaces = Counter((e['kind'], ''.join(e['text'].split())) for e in case['entities'])
        detected_surfaces = Counter((p['kind'], ''.join(p['original'].split())) for p in detector.find(recognized, policy))
        surface_counts = {}
        for kind in KINDS:
            gold = Counter({k: v for k, v in expected_surfaces.items() if k[0] == kind})
            predicted = Counter({k: v for k, v in detected_surfaces.items() if k[0] == kind})
            surface_counts[kind] = metrics(sum((gold & predicted).values()), sum((predicted - gold).values()),
                                          sum((gold - predicted).values()))
        ocr_reports.append({'id': spec['id'], 'source_case': case['id'], 'render_parameters': spec,
                            'reference_text': reference, 'recognized_text': recognized,
                            'ocr_errors': edit_counts(reference, recognized),
                            'ocr_entity_surface_losses': [{'kind': kind, 'text': value,
                                                          'expected_count': count,
                                                          'recognized_count': recognized.count(value)}
                                                         for (kind, value), count in expected_surfaces.items()
                                                         if recognized.count(value) < count],
                            'end_to_end_surface_metrics': surface_counts})
    score = aggregate(reports)
    errors = [item['ocr_errors'] for item in ocr_reports]
    ocr_totals = {key: sum(x[key] for x in errors) for key in
                  ['reference_characters', 'recognized_characters', 'substitutions', 'deletions', 'insertions', 'edit_distance']}
    ocr_totals['character_error_rate'] = round(ocr_totals['edit_distance'] / ocr_totals['reference_characters'], 4)
    report = {'fixture_version': corpus['version'], 'fixture_sha256': digest(fixtures),
              'detector_source_sha256': digest(BASE / 'src' / 'local_redactor' / 'detection.py'),
              'scope': 'Small fixed synthetic legal corpus; descriptive baseline, not an accuracy guarantee.',
              'evaluation_completed': True, 'default_policy': policy,
              'method': 'Exact entity span and kind for source text; boundary errors count as both FP and FN. Actual Detector rules plus local ONNX NER, no mocks.',
              'ocr_method': 'Actual RapidOCR on deterministic clear and degraded rendered scans. Whitespace-stripped Levenshtein character errors reported separately; end-to-end metrics compare entity surface and kind multisets.',
              'source_text_evaluation': {**score, 'cases': reports},
              'ocr_evaluation': {'aggregate_character_errors': ocr_totals, 'cases': ocr_reports},
              'model_hashes': {name: digest(runtime.root / 'ner' / name) for name in ['model.onnx', 'tokenizer.json', 'config.json']},
              'dependency_versions': {name: importlib.metadata.version(name) for name in ['onnxruntime', 'tokenizers', 'rapidocr-onnxruntime', 'Pillow']},
              'runtime_path_audit': frozen_path_audit(),
              'elapsed_seconds': round(time.perf_counter() - started, 3)}
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({'report': str(output), 'source_metrics': score, 'ocr_errors': ocr_totals,
                      'seconds': report['elapsed_seconds']}, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--fixtures', type=Path, default=BASE / 'tests' / 'fixtures' / 'legal_detection.json')
    parser.add_argument('--output', type=Path, default=BASE / 'artifacts' / 'detection-evaluation.json')
    arguments = parser.parse_args()
    run(arguments.fixtures, arguments.output)
