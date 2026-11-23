"""Check the source-transfer archive before native build; never run by the app."""
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def verify(root=ROOT):
    manifest = root / 'mac-kit-manifest.json'
    if not manifest.exists():
        print('Source checkout: no transfer manifest. Build will verify runtime assets separately.')
        return
    for name, expected in json.loads(manifest.read_text(encoding='utf-8'))['files'].items():
        path = (root / name).resolve()
        if not path.is_relative_to(root.resolve()) or not path.is_file():
            raise RuntimeError(f'Transfer file missing or outside kit: {name}')
        with path.open('rb') as stream:
            actual = hashlib.file_digest(stream, 'sha256').hexdigest()
        if actual != expected:
            raise RuntimeError(f'Transfer file checksum mismatch: {name}')
    print('Mac source-transfer files verified.')


if __name__ == '__main__':
    verify()
