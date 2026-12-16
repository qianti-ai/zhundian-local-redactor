"""On-demand, offline HaS NER. Suggestions never mutate a document or dictionary."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import time
import uuid

from .errors import RedactorError

MODEL = 'xuanwulab/HaS_Text_0209_0.6B_Q4'
REVISION = '24fa20ec46069e3355a5bef30879b616e3585fa6'
WEIGHTS = 'HaS_Text_0209_0.6B_Q4_K_M.gguf'
SHA256 = 'f23a575154489bb41ad7ce5c50686f9426fd3c3a6ca350a1236da577204f940f'
BINDING_VERSION = '0.3.19'
TYPES = {'组织': 'organization', '地址': 'address', '人名': 'person',
         '产品名称': 'product', '药品名称': 'drug'}
PREFIX = ('<|im_start|>user\nRecognize the following entity types in the text.\n'
          'Specified types:' + json.dumps(list(TYPES), ensure_ascii=False, separators=(',', ':')) +
          '\n<text>')
SUFFIX = '</text><|im_end|>\n<|im_start|>assistant\n'
CONTEXT = 3072
OUTPUT_BUDGET = 1024
OVERLAP = 64
SEGMENT_LIMIT = 1100


# Only classify whole candidate strings. A province at the beginning of a
# company name or street address must never be stripped from that entity.
_REGION_NAMES = frozenset("""
    北京 天津 上海 重庆 河北 山西 辽宁 吉林 黑龙江 江苏 浙江 安徽 福建 江西 山东 河南 湖北 湖南
    广东 海南 四川 贵州 云南 陕西 甘肃 青海 台湾 内蒙古 内蒙 广西 西藏 宁夏 新疆 香港 澳门
    石家庄 太原 沈阳 长春 哈尔滨 南京 杭州 合肥 福州 南昌 济南 郑州 武汉 长沙 广州 海口
    成都 贵阳 昆明 西安 兰州 西宁 台北 呼和浩特 南宁 拉萨 银川 乌鲁木齐
    深圳 厦门 青岛 大连 宁波 苏州 无锡 珠海
""".split())
_REGION_LEVELS = re.compile(
    r'(?:[\u4e00-\u9fff]{2,8}(?:省|自治区|特别行政区))?'
    r'(?:[\u4e00-\u9fff]{2,8}(?:市|自治州|盟|地区))?'
    r'(?:[\u4e00-\u9fff]{1,8}(?:区|县|旗))?'
)
_MORE_THAN_REGION = re.compile(
    r'街|巷|弄|大道|路(?![南北桥]区)|村|门牌|号|栋|室|大厦|广场|小区|社区|园区|校区|'
    r'景区|厂区|开发区|工业区|办公区|度假区|超市|公司|集团|银行|商行|中心|医院|'
    r'法院|学校|大学|学院|事务所|办事处|营业部'
)


def _one_region(value):
    if not value or len(value) > 32 or _MORE_THAN_REGION.search(value):
        return False
    # A model sometimes includes the sales territory qualifier in the span.
    bare = re.sub(r'(?:市场区域|市场|区域|地区)$', '', value)
    return bool(bare and (bare in _REGION_NAMES or _REGION_LEVELS.fullmatch(bare)
                          or _REGION_LEVELS.fullmatch(value)))


def standalone_region(value: str) -> bool:
    """Require every element in a list to be a bare administrative area."""
    return all(_one_region(re.sub(r'\s+', '', part))
               for part in re.split(r'[、，,；;/]', value))


def within_token(text, start, end):
    """Keep a short Latin product name out of an unrelated longer identifier."""
    def latin(c):
        return c.isascii() and (c.isalnum() or c == '_')
    return (start > 0 and latin(text[start-1]) and latin(text[start])
            or end < len(text) and latin(text[end-1]) and latin(text[end]))


@dataclass(frozen=True)
class Part:
    identifier: str
    offset: int
    text: str


def _scope(segment):
    loc = segment.get('location', {})
    # Avoid borrowing context from other sheets, pages, images or Word stories.
    return tuple(loc.get(k) for k in ('sheet_index', 'page', 'media', 'part', 'filename'))


def _windows(segments):
    windows, current = [], []
    scope, length, skipped = None, 0, 0
    for segment in segments:
        text = segment['text']
        if not text.strip():
            continue
        if not any(c.isalpha() for c in text):
            skipped += 1
            continue
        key = _scope(segment)
        if current and (key != scope or length + len(text) > SEGMENT_LIMIT):
            windows.append(current)
            current, length = [], 0
        scope = key
        start = 0
        while start + SEGMENT_LIMIT < len(text):
            end = start + SEGMENT_LIMIT
            windows.append([Part(segment['id'], start, text[start:end])])
            start = end - OVERLAP
        current.append(Part(segment['id'], start, text[start:]))
        length += len(text) - start + 1
    if current:
        windows.append(current)
    return windows, skipped


def _split(parts):
    if len(parts) > 1:
        mid = len(parts) // 2
        return parts[:mid], parts[mid:]
    part, = parts
    if len(part.text) <= 64:
        raise RedactorError('has_truncated', '增强识别结果不完整，请缩短材料或重试。')
    mid = len(part.text) // 2
    overlap = min(OVERLAP // 2, mid // 2)
    return ([Part(part.identifier, part.offset, part.text[:mid + overlap])],
            [Part(part.identifier, part.offset + mid - overlap, part.text[mid - overlap:])])


def _unique_object(pairs):
    result = {}
    for k, v in pairs:
        if k in result:
            raise ValueError('duplicate field')
        result[k] = v
    return result


def _decode(payload):
    try:
        result = json.loads(payload, object_pairs_hook=_unique_object)
        if not isinstance(result, dict) or not result or set(result) - TYPES.keys():
            raise ValueError
        for values in result.values():
            if not isinstance(values, list) or any(not isinstance(v, str) or not v.strip() for v in values):
                raise ValueError
        return result
    except (TypeError, ValueError, RecursionError):
        raise RedactorError('has_format', '增强识别返回格式异常，未采纳本次结果，请重试。') from None


def _suggest(pending, by_id, key, literal):
    sid, start, end, kind = key
    existing = by_id[sid]
    if key in pending or any(f['start'] == start and f['end'] == end
                             and (f['kind'] == kind or not f.get('enabled', True)
                                  or f.get('manual') or f.get('superseded')) for f in existing):
        return
    overlaps = [f for f in existing if start < f['end'] and f['start'] < end]
    if kind == 'region' and overlaps:
        # Repeated literals are anchored at every occurrence. Never split a
        # company, a more detailed address or an existing review into regions.
        return
    for old in overlaps:
        old_key = (sid, old['start'], old['end'], old['kind'])
        if old.get('source') == 'has' and old_key in pending:
            pending[old_key]['conflict'] = True
    item = dict(id=uuid.uuid4().hex, segment_id=sid, start=start, end=end,
                original=literal, kind=kind, source='has', conflict=bool(overlaps))
    pending[key] = item
    existing.append(item)


class HasScanner:
    """Single-worker local inference, released when the application locks a matter."""

    def __init__(self, resource_root):
        self.path = Path(resource_root) / 'has' / WEIGHTS
        self._model = None

    def status(self):
        try:
            ready = self.path.is_file() and importlib.util.find_spec('llama_cpp') is not None
        except (ImportError, OSError, ValueError):
            ready = False
        return {'ready': ready, 'message': ('HaS Q4 已安装，启用时校验。' if ready else
                                          '增强识别需要完整增强包。标准识别可继续使用。')}

    def close(self):
        model, self._model = self._model, None
        if model is not None:
            model.close()

    def _load(self):
        if self._model is not None:
            return
        if not self.status()['ready']:
            raise RedactorError('has_missing', self.status()['message'])
        try:
            with self.path.open('rb') as stream:
                digest = hashlib.file_digest(stream, 'sha256').hexdigest()
            if digest != SHA256:
                raise RedactorError('has_digest', '增强模型校验失败，请重新获取完整增强包。')
            import llama_cpp
            if llama_cpp.__version__ != BINDING_VERSION:
                raise RedactorError('has_version', '推理组件版本不匹配，请重新获取完整增强包。')
            threads = min(4, max(1, (os.cpu_count() or 2) // 2))
            self._model = llama_cpp.Llama(
                model_path=str(self.path), n_ctx=CONTEXT, n_batch=256, n_threads=threads,
                n_threads_batch=threads, n_gpu_layers=0, verbose=False, use_mmap=True,
            )
        except RedactorError:
            raise
        except Exception:
            raise RedactorError('has_start', '无法启动本地增强识别，请检查组件和剩余内存。') from None

    def _infer(self, text):
        model = self._model
        # Only our fixed prompt may introduce model control tokens.
        tokens = (model.tokenize(PREFIX.encode(), add_bos=False, special=True)
                  + model.tokenize(text.encode(), add_bos=False, special=False)
                  + model.tokenize(SUFFIX.encode(), add_bos=False, special=True))
        if len(tokens) + OUTPUT_BUDGET >= CONTEXT:
            return None
        deadline = time.monotonic() + 120
        reply = model.create_completion(
            prompt=tokens, max_tokens=OUTPUT_BUDGET, temperature=0.0, stop=['<|im_end|>'],
            stopping_criteria=lambda *_: time.monotonic() > deadline,
        )['choices'][0]
        if time.monotonic() > deadline:
            raise RedactorError('has_timeout', '增强识别超时，请重试。')
        if reply['finish_reason'] == 'length':
            return None
        if reply['finish_reason'] != 'stop':
            raise RedactorError('has_incomplete', '增强识别未完成，请重试。')
        return _decode(reply['text'])

    def scan(self, segments, findings, progress=None, *, policy=None):
        self._load()
        by_id = defaultdict(list)
        for finding in findings:
            by_id[finding['segment_id']].append(finding)
        segments = tuple(segments)
        originals = {s['id']: s['text'] for s in segments}
        windows, skipped = _windows(segments)
        pending, regions, unmatched, chunks = {}, {}, 0, 0
        include_regions = bool((policy or {}).get('regions'))
        queue = windows[::-1]
        while queue:
            parts = queue.pop()
            try:
                result = self._infer('\n'.join(p.text for p in parts))
            except RedactorError:
                raise
            except Exception:
                raise RedactorError('has_failed', '本地增强识别失败，未保存部分结果，请重试。') from None
            if result is None:
                left, right = _split(parts)
                queue.extend((right, left))
                continue
            chunks += 1
            for tag, values in result.items():
                for literal in dict.fromkeys(values):
                    kind = TYPES[tag]
                    if kind in {'address', 'organization'} and standalone_region(literal):
                        kind = 'region'
                    anchored = False
                    for part in parts:
                        for match in re.finditer(re.escape(literal), part.text):
                            start = part.offset + match.start()
                            end = start + len(literal)
                            if kind in {'product', 'drug'} and within_token(originals[part.identifier], start, end):
                                continue
                            anchored = True
                            key = part.identifier, start, end, kind
                            if kind == 'region':
                                if include_regions:
                                    regions[key] = literal
                            else:
                                _suggest(pending, by_id, key, literal)
                    if not anchored:
                        unmatched += 1
            if progress:
                progress(chunks, chunks + len(queue))
        # Defer these until even overlapping windows have contributed larger
        # spans. The JSON field order is not a precedence rule.
        for key, literal in sorted(regions.items(), key=lambda x: -len(x[1])):
            _suggest(pending, by_id, key, literal)
        return dict(candidates=list(pending.values()), chunks=chunks, unmatched=unmatched,
                    skipped_numeric=skipped, complete=True)



def self_test(folder):
    """Only a built-in fictional sample. The report never includes material or paths."""
    from .platform_paths import bundled_resources
    scanner = HasScanner(bundled_resources())
    report = {'model_sha256': SHA256, 'passed': False, 'ready': scanner.status()['ready']}
    start = time.monotonic()
    try:
        text = '原告杭州晨岚信息技术有限公司（以下简称“晨岚信息”），委托代理人周小晴，地址为杭州市上城区朝晖路12号。被告林子安。'
        result = scanner.scan([dict(id='fixed', text=text)], [])
        expected = {'杭州晨岚信息技术有限公司', '晨岚信息', '周小晴', '杭州市上城区朝晖路12号', '林子安'}
        found = {item['original'] for item in result['candidates']}
        report.update(passed=expected <= found, matched=len(expected & found), expected=len(expected))
    except RedactorError as exc:
        report['code'] = exc.code
    finally:
        scanner.close()
    report['elapsed_seconds'] = time.monotonic() - start
    Path(folder).mkdir(exist_ok=True, parents=True)
    with (Path(folder)/'has-self-test.json').open('x', encoding='utf8') as out:
        json.dump(report, out, indent=2)
    return int(not report['passed'])
