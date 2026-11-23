"""Export a source + portable-assets kit on Windows, not a macOS installer."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import stat
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parents[1]
UV_VERSION = '0.11.26'
UV_SHA256 = '8f7fbf1708399b921857bce71e1d60f0d3ccf52a30caebc1c1a2f175dce13ab6'
UV_NAME = 'uv-aarch64-apple-darwin.tar.gz'
KIT_NAME = 'ZhundianRedactor-Mac-arm64-build-kit'


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def kit_files(root):
    """Only application source and known portable assets; no user data or envs."""
    files = []
    for name in ('pyproject.toml', 'uv.lock', 'README.md', 'MACOS.md', 'Mac打包使用说明.txt',
                 'IMPLEMENTATION_CONTRACT.md', 'build-macos.command', 'launch-macos.command',
                 'LICENSE', 'NOTICE', 'SECURITY.md', 'CONTRIBUTING.md',
                 'BRANDING.md', 'THIRD_PARTY_NOTICES.md', 'CHANGELOG.md',
                 'resources/portable-assets.lock.json', 'resources/portable-manifest.json'):
        path = root / name
        if not path.is_file():
            raise RuntimeError(f'Required kit file missing: {name}')
        files.append(path)
    for directory in ('src', 'scripts', 'tests'):
        files.extend(p for p in (root/directory).rglob('*.py') if '__pycache__' not in p.parts)
    files.append(root/'src/local_redactor/assets/zhundian-logo.png')
    files.extend(p for p in (root/'docs').rglob('*') if p.is_file() and p.suffix in {'.md', '.txt', '.png', '.svg'})
    files.extend(p for p in (root/'tests/fixtures').rglob('*') if p.is_file())
    asset_manifest = json.loads((root/'resources/manifest.json').read_text(encoding='utf-8'))['files']
    for directory in ('ner', 'ocr', 'fonts', 'licenses'):
        for path in (root/'resources'/directory).rglob('*'):
            if not path.is_file():
                continue
            relative = path.relative_to(root/'resources').as_posix()
            expected = asset_manifest.get(relative)
            expected = expected.get('sha256') if isinstance(expected, dict) else expected
            if not expected or digest(path) != expected:
                raise RuntimeError(f'Portable resource failed existing manifest check: {relative}')
            files.append(path)
    for path in files:
        if path.is_symlink() or not path.resolve().is_relative_to(root.resolve()):
            raise RuntimeError('Kit must not follow external links.')
    return sorted(set(files))


def write_entry(archive, relative, content, executable=False):
    info = zipfile.ZipInfo(f'{KIT_NAME}/{relative}')
    info.create_system = 3
    info.external_attr = (stat.S_IFREG | (0o755 if executable else 0o644)) << 16
    info.compress_type = zipfile.ZIP_DEFLATED
    archive.writestr(info, content)


def build(output, root=ROOT):
    files = kit_files(root)
    download = root/'build/mac-bootstrap'/UV_NAME
    download.parent.mkdir(parents=True, exist_ok=True)
    if not download.is_file() or digest(download) != UV_SHA256:
        partial = download.with_suffix('.part')
        url = f'https://github.com/astral-sh/uv/releases/download/{UV_VERSION}/{UV_NAME}'
        with urllib.request.urlopen(url, timeout=180) as response, partial.open('wb') as stream:
            shutil.copyfileobj(response, stream)
        if digest(partial) != UV_SHA256:
            raise RuntimeError('Official uv bootstrap checksum mismatch.')
        partial.replace(download)
    output = Path(output).resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    manifest = {'kind':'source-transfer-kit-not-installer', 'target':'macOS 14+ arm64', 'files':{}}
    with zipfile.ZipFile(output, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for path in files:
            relative = path.relative_to(root).as_posix()
            # Mac wheels regenerate resources/licenses during prepare(). Keep
            # upstream license copies immutable and separate from build outputs
            # so retrying the build does not invalidate the transfer manifest.
            if relative.startswith('resources/licenses/'):
                relative = 'bootstrap/source-licenses/' + relative[len('resources/licenses/'):]
            data = path.read_bytes()
            if path.suffix == '.command':
                data = data.replace(b'\r\n', b'\n')
            write_entry(archive, relative, data, path.suffix == '.command')
            manifest['files'][relative] = hashlib.sha256(data).hexdigest()
        relative = f'bootstrap/{UV_NAME}'
        write_entry(archive, relative, download.read_bytes())
        manifest['files'][relative] = UV_SHA256
        write_entry(archive, 'mac-kit-manifest.json', json.dumps(manifest, ensure_ascii=False, indent=2).encode())
    with zipfile.ZipFile(output) as archive:
        bad = archive.testzip()
        if bad:
            raise RuntimeError(f'Archive CRC check failed: {bad}')
    checksum = digest(output)
    output.with_suffix('.zip.sha256').write_text(f'{checksum}  {output.name}\n', encoding='utf-8')
    print(json.dumps({'path':str(output), 'sha256':checksum, 'files':len(manifest['files']),
                      'bytes':output.stat().st_size, 'native_mac_build_executed':False}, ensure_ascii=False))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, default=ROOT/'dist/mac-transfer'/f'{KIT_NAME}.zip')
    build(parser.parse_args().output)
