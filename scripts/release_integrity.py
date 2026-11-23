"""Bind native acceptance to the exact source and bundled runtime bytes."""
import hashlib
import json
from pathlib import Path


def sha(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def digest_records(records):
    return hashlib.sha256(json.dumps(records, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def source_files(root):
    root = Path(root).resolve()
    paths = [p for p in (root/'src').rglob('*') if p.is_file()
             and '__pycache__' not in p.parts and p.suffix not in {'.pyc', '.pyo'}]
    paths += [root/'scripts/desktop_entry.py', root/'pyproject.toml', root/'uv.lock']
    return {p.relative_to(root).as_posix(): sha(p) for p in sorted(paths)}


def source_digest(root):
    return digest_records(source_files(root))


def runtime_digest(bundle):
    bundle = Path(bundle).resolve()
    paths = [bundle/'ZhundianRedactor.exe']
    internal = bundle/'_internal'
    if not paths[0].is_file() or not internal.is_dir():
        raise RuntimeError('Complete Windows runtime bundle not found.')
    paths += [p for p in internal.rglob('*') if p.is_file()]
    for path in paths:
        if path.is_symlink() or not path.resolve().is_relative_to(bundle):
            raise RuntimeError('Unexpected link in Windows runtime bundle.')
    return digest_records({p.relative_to(bundle).as_posix(): sha(p) for p in sorted(paths)})


def write_build_provenance(root, bundle):
    root, bundle = Path(root), Path(bundle)
    records = source_files(root)
    report = {'schema': 1, 'source_files': records,
              'source_sha256': digest_records(records),
              'dependency_lock_sha256': sha(root/'uv.lock'),
              'runtime_bundle_sha256': runtime_digest(bundle),
              'resources_manifest_sha256': sha(bundle/'_internal/resources/manifest.json')}
    path = root/'artifacts/windows-build-provenance.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    return report
