"""Build-time only. Fetch or verify pinned optional artifacts; never used by the app."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import platform
import shutil
import sys
import tempfile
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / 'artifacts' / 'has'
sys.path.insert(0, str(ROOT / 'src'))
from local_redactor.has import BINDING_VERSION, MODEL, REVISION, SHA256, WEIGHTS

LLAMA_REV = 'c0159f9c1f874da15e94f371d136f5920b4b5335'
BINARY_WHEELS = {
    ('win32', 'amd64'): (
        'win_amd64', '1843b30d90e35296dbd9bd0b2b753b42f0fafa6aec6d2b1c0fff352f801bc89b',
        'aa/5b/bec5aa9bbbb2c946ca2733ef9c4ca91c91b6a24580193e891b5f7dbe8e1e',
        '26a5784ded40c9e318cfc2bdb30fe164bdb8665ded9cd64d500a34fb42067b1c'),
    ('darwin', 'arm64'): (
        'macosx_11_0_arm64', 'c997d898bee28999c0f885f9a8eae31c3a2e28cd98c94873cf47e92468463c2a',
        '9a/81/7e4e08678a1f98521201c3079f77db69fb552acd56067661f8c2f534a718',
        '1872df69a4de6aead3491198eaf13810b565bdbeec3ae2dc8780f14458ec73ce'),
}


def assets():
    target = (sys.platform, platform.machine().lower())
    if target not in BINARY_WHEELS or sys.version_info[:2] != (3, 12):
        raise RuntimeError('HaS requires Windows x64 or macOS arm64 and Python 3.12.')
    tag, wheel_digest, markup_dir, markup_digest = BINARY_WHEELS[target]
    wheel = f'llama_cpp_python-{BINDING_VERSION}-cp312-cp312-{tag}.whl'
    markup = f'markupsafe-3.0.3-cp312-cp312-{tag}.whl'
    pypi = 'https://files.pythonhosted.org/packages/'
    return {
        WEIGHTS: (f'https://huggingface.co/{MODEL}/resolve/{REVISION}/{WEIGHTS}', SHA256),
        'llama.cpp-LICENSE': (f'https://raw.githubusercontent.com/ggml-org/llama.cpp/{LLAMA_REV}/LICENSE',
                              '94f29bbed6a22c35b992c5c6ebf0e7c92f13b836b90f36f461c9cf2f0f1d010d'),
        'wheels/'+wheel: (f'https://github.com/abetlen/llama-cpp-python/releases/download/v{BINDING_VERSION}/{wheel}', wheel_digest),
        'wheels/'+markup: (f'{pypi}{markup_dir}/{markup}', markup_digest),
        'wheels/jinja2-3.1.6-py3-none-any.whl': (
            pypi+'62/a1/3d680cbfd5f4b8f15abc1d571870c5fc3e594bb582bc3b64ea099db13e56/jinja2-3.1.6-py3-none-any.whl',
            '85ece4451f492d0c13c5dd7c13a64681a86afae63a5f347908daf103ce6d2f67'),
        'wheels/diskcache-5.6.3-py3-none-any.whl': (
            pypi+'3f/27/4570e78fc0bf5ea0ca45eb1de3818a23787af9b390c0b0a0033a1b8236f9/diskcache-5.6.3-py3-none-any.whl',
            '5e31b2d5fbad117cc363ebaf6b689474db18a1f6438bc82358b024abd4c2ca19'),
    }


def _verified(path, expected):
    if not path.is_file():
        return False
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest() == expected


def verify(download=False):
    for key, (url, expected) in assets().items():
        target = CACHE / key
        if _verified(target, expected):
            continue
        if not download:
            raise RuntimeError(f'Invalid HaS artifact {key}. Run scripts/prepare_has.py --download separately.')
        target.parent.mkdir(exist_ok=True, parents=True)
        with tempfile.TemporaryDirectory(dir=target.parent) as temp:
            partial = Path(temp) / 'download'
            with urllib.request.urlopen(url, timeout=180) as response, partial.open('wb') as stream:
                if not response.geturl().startswith('https://'):
                    raise RuntimeError('HaS downloads require HTTPS.')
                shutil.copyfileobj(response, stream)
            if not _verified(partial, expected):
                raise RuntimeError(f'Unexpected digest for {key}.')
            partial.replace(target)


def extract(directory):
    """Extract only the checked wheels to a fresh staging directory; never pip-install into the standard venv."""
    verify()
    directory.mkdir(parents=True)
    for key in assets():
        if key.endswith('.whl'):
            with zipfile.ZipFile(CACHE/key) as wheel:
                for member in wheel.namelist():
                    if member.startswith(('bin/', 'include/', 'lib/', 'llama_cpp/server/')):
                        continue
                    if not (directory / member).resolve().is_relative_to(directory.resolve()):
                        raise RuntimeError('Invalid optional wheel member.')
                    wheel.extract(member, directory)


def pyinstaller_args(directory):
    libs = directory/'llama_cpp'/'lib'
    binaries = [p for p in libs.iterdir() if p.suffix.lower() in ('.dll', '.dylib', '.so')]
    if not binaries:
        raise RuntimeError('No CPU runtime found in optional wheel.')
    args = ['--paths', str(directory), '--hidden-import', 'llama_cpp', '--exclude-module', 'llama_cpp.server']
    for lib in sorted(binaries):
        args.extend(('--add-binary', f'{lib}:llama_cpp/lib'))
    return args


def bundle(resources, directory):
    verify()
    model_dir = resources / 'has'
    model_dir.mkdir(parents=True)
    shutil.copy2(CACHE/WEIGHTS, model_dir/WEIGHTS)
    if not _verified(model_dir/WEIGHTS, SHA256):
        raise RuntimeError('Copied model failed verification.')
    licenses = resources / 'licenses' / 'has'
    licenses.mkdir(parents=True)
    shutil.copy2(ROOT/'LICENSE', licenses/'Apache-2.0.txt')
    shutil.copy2(ROOT/'docs'/'HaS增强识别.md', licenses/'NOTICE.md')
    shutil.copy2(CACHE/'llama.cpp-LICENSE', licenses)
    for package in directory.glob('*.dist-info'):
        files = [p for p in package.rglob('*') if p.is_file() and p.name.lower().startswith(('license','copying','notice'))]
        if not files:
            raise RuntimeError('Missing license in optional wheel '+package.name)
        for src in files:
            dest = licenses / src.relative_to(directory)
            dest.parent.mkdir(exist_ok=True, parents=True)
            shutil.copy2(src, dest)
    (licenses/'verified-sources.json').write_text(json.dumps(
        {k: dict(source=url, sha256=digest) for k, (url, digest) in assets().items()}, indent=2), encoding='utf-8')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--download', action='store_true', help='Explicitly allow downloads from the pinned upstreams.')
    args = parser.parse_args()
    verify(args.download)
    print('HaS CPU model, runtime wheels and license verified.')
