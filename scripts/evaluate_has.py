"""Synthetic-only comparison of local rules, BERT and optional Q4 suggestions."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import platform
import sys
import subprocess
import tempfile
from collections import Counter
from pathlib import Path
from time import perf_counter

import psutil

from has_cases import VERSION, cases

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from local_redactor.detection import Detector, non_overlapping, rule_findings
from local_redactor.errors import RedactorError
from local_redactor.has import BINDING_VERSION, HasScanner, SHA256, TYPES


def metrics(counts):
    tp, fp, fn = (counts[k] for k in ('tp', 'fp', 'fn'))
    return dict(tp=tp, fp=fp, fn=fn, precision=tp/max(tp+fp, 1), recall=tp/max(tp+fn, 1))


def score(samples, key):
    totals, target = Counter(), Counter()
    by_type = {}
    by_genre = {}
    for sample in samples:
        def spans(items):
            return {(i['kind'], i['start'], i['end']) for i in items}
        gold = spans(sample['entities'])
        found = spans(sample[key])
        for metric, values in [('tp', gold & found), ('fp', found - gold), ('fn', gold - found)]:
            for kind, _, _ in values:
                totals[metric] += 1
                by_type.setdefault(kind, Counter())[metric] += 1
                by_genre.setdefault(sample['genre'], Counter())[metric] += 1
                if kind in TYPES.values():
                    target[metric] += 1
    return dict(overall=metrics(totals), target=metrics(target),
                by_type={k: metrics(v) for k, v in by_type.items()},
                by_genre={k: metrics(v) for k, v in by_genre.items()})


def evaluate(resources, enhanced_resources, output):
    corpus = list(cases())
    corpus_hash = hashlib.sha256(json.dumps(corpus, sort_keys=True).encode()).hexdigest()
    process = psutil.Process()
    detector = Detector(resources)
    for s in corpus:
        text = s['text']
        s['rules'] = non_overlapping(rule_findings(text, {}))
        s['basic'] = detector.find_many([{'id': s['id'], 'text': text}], {})[s['id']]
    scan = HasScanner(enhanced_resources)
    initial = process.memory_info().rss
    start = perf_counter()
    scan._load()
    cold_start = perf_counter() - start
    peak = max(initial, process.memory_info().rss)
    seconds, errors = [], []
    conflicts = unmatched = suggested = 0
    try:
        for i, sample in enumerate(corpus):
            text = sample['text']
            start = perf_counter()
            sample['enhanced'] = sample['basic'].copy()
            try:
                report = scan.scan([dict(id=sample['id'], text=text)],
                                   [dict(f, segment_id=sample['id']) for f in sample['basic']])
            except RedactorError as exc:
                errors.append(dict(id=sample['id'], code=exc.code))
            else:
                sample['enhanced'].extend(report['candidates'])
                conflicts += sum(c['conflict'] for c in report['candidates'])
                unmatched += report['unmatched']
                suggested += len(report['candidates'])
            seconds.append((perf_counter()-start)*1000/len(text))
            peak = max(peak, process.memory_info().rss)
            if i % 10 == 9:
                print(f'{i+1}/{len(corpus)} cases compared', flush=True)
    finally:
        scan.close()
    comparisons = {k: score(corpus, k) for k in ('rules', 'basic', 'enhanced')}
    b, h = comparisons['basic']['target'], comparisons['enhanced']['target']
    reduction = (b['fn']-h['fn']) / max(b['fn'], 1)
    precision_loss = b['precision']-h['precision']
    p95 = sorted(seconds)[math.ceil(.95*len(seconds))-1]
    report = dict(corpus_version=VERSION, corpus_sha256=corpus_hash, synthetic_documents=len(corpus),
                  entity_count=sum(len(s['entities']) for s in corpus), comparisons=comparisons,
                  interpretation='Exact spans. Enhanced is the union of unconfirmed Q4 suggestions and basic results. No auto-acceptance.',
                  model_sha256=SHA256, llama_cpp_python=BINDING_VERSION, python=platform.python_version(),
                  host=platform.platform(), cpu=platform.processor(), ram_gib=round(psutil.virtual_memory().total/2**30, 1),
                  load_seconds=cold_start, seconds_per_1000_chars_normalized_p95=p95,
                  seconds_per_1000_chars_normalized_p50=sorted(seconds)[len(seconds)//2],
                  sampled_process_peak_mib=peak/2**20, sampled_increment_mib=(peak-initial)/2**20,
                  new_candidates=suggested, conflicts=conflicts, unanchored=unmatched, errors=errors,
                  target_miss_reduction=reduction, target_precision_loss=precision_loss,
                  passes_text_quality_gate=not errors and reduction >= .20 and precision_loss <= .02,
                  limitations=['Synthetic texts from 24 templates, no images or production documents.',
                               'Warm timings normalized from short inputs, sampled worker RSS, not whole-app peaks.',
                               'This diagnostic alone does not authorize release.'])
    output.parent.mkdir(exist_ok=True, parents=True)
    output.write_text(json.dumps(report, indent=2, ensure_ascii=False)+'\n', encoding='utf-8')
    print(json.dumps({k: report[k] for k in ('entity_count','passes_text_quality_gate','target_miss_reduction',
                                             'target_precision_loss','seconds_per_1000_chars_normalized_p95',
                                             'sampled_increment_mib','errors')}))
    return 0 if report['passes_text_quality_gate'] else 1


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--resources', type=Path, default=ROOT/'resources')
    parser.add_argument('--enhanced-resources', type=Path, default=ROOT/'artifacts')
    parser.add_argument('--output', type=Path, default=ROOT/'artifacts'/'has-evaluation.json')
    parser.add_argument('--verified-child', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args()
    from prepare_has import extract
    if '--verified-child' in sys.argv:
        sys.exit(evaluate(args.resources, args.enhanced_resources, args.output))
    with tempfile.TemporaryDirectory() as temp:
        lib = Path(temp)/'has-python'
        extract(lib)
        # The Windows loader keeps native libraries open until process exit.
        import os
        sys.exit(subprocess.call([sys.executable, __file__, *sys.argv[1:], '--verified-child'],
                                 env={**os.environ, 'PYTHONPATH': str(lib)}))
