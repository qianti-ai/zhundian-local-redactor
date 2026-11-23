"""Prepare pinned OCR/NER/font assets at build time; never imported by the app."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import tempfile
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parents[1]
COMPONENTS = frozenset({'ner', 'ocr', 'fonts', 'licenses'})
REQUIRED = frozenset({'ner/model.onnx', 'ner/tokenizer.json', 'ner/config.json',
                      'ner/provenance.json', 'ner/MODEL_CARD.md',
                      'fonts/NotoSansSC-Regular.ttf', 'fonts/LICENSE.txt'})
MAX_ARCHIVE = 512 * 1024 * 1024
MAX_EXTRACTED = 1024 * 1024 * 1024
MAX_FILES = 4000
MANIFEST_NAME = 'portable-manifest.json'
SHA256 = re.compile(r'[0-9a-f]{64}')


def digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def read_lock(path):
    lock = json.loads(Path(path).read_text(encoding='utf-8'))
    if lock.get('version') != 1:
        raise RuntimeError('资源锁文件版本不受支持。')
    expected_url = ('https://github.com/yanzcc/zhundian-local-redactor/releases/download/'
                    + str(lock.get('release', '')) + '/portable-assets.zip')
    if not re.fullmatch(r'v[0-9][0-9A-Za-z._-]*', lock.get('release', '')) or lock.get('url') != expected_url:
        raise RuntimeError('资源锁文件必须使用本项目的固定 GitHub Release 地址。')
    for name in ('sha256', 'manifest_sha256'):
        if not isinstance(lock.get(name), str) or not SHA256.fullmatch(lock[name]):
            raise RuntimeError('资源锁文件的 SHA-256 不完整。')
    return lock


def safe_name(name):
    if not isinstance(name, str) or not name or '\\' in name or ':' in name or '\x00' in name:
        raise RuntimeError('资源包包含非法路径。')
    path = PurePosixPath(name)
    if path.is_absolute() or path.as_posix() != name or any(part in {'', '.', '..'} for part in path.parts):
        raise RuntimeError('资源包包含越界路径。')
    if path.parts[0] not in COMPONENTS:
        raise RuntimeError('资源包包含未声明的组件。')
    for part in path.parts:
        if part.endswith(('.', ' ')) or part.split('.')[0].upper() in {
            'CON', 'PRN', 'AUX', 'NUL', *(f'COM{i}' for i in range(1, 10)), *(f'LPT{i}' for i in range(1, 10))
        }:
            raise RuntimeError('资源包路径无法安全用于 Windows。')
    return path


def read_manifest(raw, expected_digest):
    if len(raw) > 1024 * 1024 or hashlib.sha256(raw).hexdigest() != expected_digest:
        raise RuntimeError('可移植资源清单摘要校验失败。')
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise RuntimeError('可移植资源清单无效。')
    files = value.get('files')
    if value.get('version') != 1 or not isinstance(files, dict) or not 0 < len(files) <= MAX_FILES:
        raise RuntimeError('可移植资源清单无效。')
    for name, checksum in files.items():
        safe_name(name)
        if not isinstance(checksum, str) or not SHA256.fullmatch(checksum):
            raise RuntimeError('资源文件摘要无效。')
    if len({name.casefold() for name in files}) != len(files):
        raise RuntimeError('资源路径存在大小写冲突。')
    if not REQUIRED <= files.keys():
        raise RuntimeError('资源包缺少 NER 模型、中文字体或来源说明。')
    for kind in ('det', 'rec', 'cls'):
        if not any(name.startswith('ocr/') and name.endswith('.onnx') and kind in PurePosixPath(name).name
                   for name in files):
            raise RuntimeError('资源包缺少 OCR 检测、识别或方向模型。')
    if not any(name.startswith('licenses/') for name in files):
        raise RuntimeError('资源包缺少组件许可。')
    return value


def verified_local(resources, lock):
    manifest = resources / MANIFEST_NAME
    if not manifest.is_file():
        return None
    try:
        value = read_manifest(manifest.read_bytes(), lock['manifest_sha256'])
        # Build scripts regenerate wheel licenses for the host platform. Those
        # may change on macOS; immutable inference inputs must remain exact.
        for name, checksum in value['files'].items():
            if name.startswith('licenses/'):
                continue
            path = resources / name
            if not path.is_file() or path.is_symlink() or not path.resolve().is_relative_to(resources.resolve()):
                return None
            if digest(path) != checksum:
                return None
        return value
    except (OSError, ValueError, RuntimeError):
        return None


def download(lock, target):
    if target.is_file() and target.stat().st_size <= MAX_ARCHIVE and digest(target) == lock['sha256']:
        return
    partial = target.with_suffix('.part')
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        request = urllib.request.Request(lock['url'], headers={'User-Agent': 'Zhundian-local-redactor-build'})
        with urllib.request.urlopen(request, timeout=180) as response, partial.open('wb') as output:
            total = 0
            while chunk := response.read(1024 * 1024):
                total += len(chunk)
                if total > MAX_ARCHIVE:
                    raise RuntimeError('资源下载超过允许大小。')
                output.write(chunk)
        if digest(partial) != lock['sha256']:
            raise RuntimeError('下载资源摘要不匹配，已拒绝使用。')
        partial.replace(target)
    finally:
        partial.unlink(missing_ok=True)


def extract_verified(archive_path, destination, lock):
    archive_path = Path(archive_path)
    if archive_path.stat().st_size > MAX_ARCHIVE or digest(archive_path) != lock['sha256']:
        raise RuntimeError('资源 ZIP 的 SHA-256 不匹配，未解压任何文件。')
    with zipfile.ZipFile(archive_path) as archive:
        entries = archive.infolist()
        if len(entries) > MAX_FILES + 20 or sum(entry.file_size for entry in entries) > MAX_EXTRACTED:
            raise RuntimeError('资源 ZIP 文件数量或展开大小超过限制。')
        files = {}
        names = set()
        for entry in entries:
            name = entry.filename.rstrip('/') if entry.is_dir() else entry.filename
            if name.casefold() in names:
                raise RuntimeError('资源 ZIP 存在重复路径。')
            names.add(name.casefold())
            mode = (entry.external_attr >> 16) & 0o170000
            if mode not in (0, stat.S_IFREG, stat.S_IFDIR) or entry.flag_bits & 1:
                raise RuntimeError('资源 ZIP 不允许链接、特殊文件或加密条目。')
            if name == MANIFEST_NAME:
                if entry.is_dir() or entry.file_size > 1024 * 1024:
                    raise RuntimeError('资源清单大小或格式无效。')
            else:
                safe_name(name)
            if not entry.is_dir():
                files[name] = entry
        if MANIFEST_NAME not in files:
            raise RuntimeError('资源 ZIP 缺少清单。')
        raw = archive.read(files[MANIFEST_NAME])
        manifest = read_manifest(raw, lock['manifest_sha256'])
        if files.keys() - {MANIFEST_NAME} != manifest['files'].keys():
            raise RuntimeError('ZIP 文件与资源清单不一致。')
        destination.mkdir(parents=True, exist_ok=True)
        for name, checksum in manifest['files'].items():
            path = destination / name
            path.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(files[name]) as source, path.open('wb') as target:
                shutil.copyfileobj(source, target)
            if digest(path) != checksum:
                raise RuntimeError('资源内容与文件摘要不匹配。')
        (destination / MANIFEST_NAME).write_bytes(raw)
    return manifest


def publish_resources(staged, resources, workspace, manifest):
    resources.mkdir(parents=True, exist_ok=True)
    backup = workspace / 'backup'
    backup.mkdir()
    published = []
    moved = []
    metadata_before = {name: (resources/name).read_bytes() if (resources/name).is_file() else None
                       for name in (MANIFEST_NAME, 'manifest.json')}
    try:
        for name in sorted(COMPONENTS):
            target = resources / name
            if target.exists():
                if target.is_symlink() or not target.resolve().is_relative_to(resources.resolve()):
                    raise RuntimeError('已有资源目录指向项目外，停止替换。')
                target.replace(backup / name)
                moved.append(name)
            (staged / name).replace(target)
            published.append(name)
        shutil.copy2(staged / MANIFEST_NAME, resources / MANIFEST_NAME)
        # Retain already prepared LibreOffice records. Runtime verification
        # still checks those separately; fresh clones remain not-ready until
        # their native Office component has been provisioned.
        runtime_manifest = resources / 'manifest.json'
        previous = json.loads(runtime_manifest.read_text(encoding='utf-8'))['files'] if runtime_manifest.is_file() else {}
        retained = {name: checksum for name, checksum in previous.items()
                    if name.split('/')[0] not in COMPONENTS}
        retained.update(manifest['files'])
        runtime_manifest.write_text(json.dumps({'version': 1, 'files': retained}, ensure_ascii=False, indent=2), encoding='utf-8')
    except Exception:
        for name in reversed(published):
            target = resources / name
            if target.resolve().parent != resources.resolve() or target.is_symlink():
                raise RuntimeError('资源回滚路径异常，停止清理。')
            shutil.rmtree(target)
        for name in reversed(moved):
            (backup / name).replace(resources / name)
        for name, previous in metadata_before.items():
            target = resources / name
            if previous is None:
                target.unlink(missing_ok=True)
            else:
                target.write_bytes(previous)
        raise


def provision(base=ROOT, archive=None):
    base = Path(base).resolve()
    resources, build = base / 'resources', base / 'build'
    for folder in (resources, build):
        if folder.is_symlink() or not folder.resolve().is_relative_to(base):
            raise RuntimeError('构建资源目录必须位于项目内。')
    lock = read_lock(resources / 'portable-assets.lock.json')
    existing = verified_local(resources, lock)
    if archive is None and existing:
        if not (resources / 'manifest.json').exists():
            (resources / 'manifest.json').write_text(json.dumps(existing, ensure_ascii=False, indent=2), encoding='utf-8')
        print('本地 OCR、NER 和字体已通过固定摘要校验，无需重复下载。')
        return
    archive_path = Path(archive).resolve() if archive else build / 'downloads/portable-assets.zip'
    if not archive:
        print('准备固定版本的本地模型与字体（约 100 MB，仅构建时下载）…', flush=True)
        download(lock, archive_path)
    build.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='portable-assets-', dir=build) as folder:
        workspace = Path(folder)
        staged = workspace / 'verified'
        manifest = extract_verified(archive_path, staged, lock)
        publish_resources(staged, resources, workspace, manifest)
    print('可移植资源准备完成；请继续准备本机 LibreOffice 并生成完整资源清单。')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--archive', type=Path, help='使用已下载的 portable-assets.zip；同样校验固定摘要')
    args = parser.parse_args()
    try:
        provision(archive=args.archive)
    except (OSError, ValueError, RuntimeError, zipfile.BadZipFile) as error:
        raise SystemExit(f'资源准备失败：{error}') from None
