import hashlib
import importlib.util
import json
from pathlib import Path
import zipfile

import pytest

ROOT = Path(__file__).resolve().parents[1]


def script(name):
    spec = importlib.util.spec_from_file_location(name, ROOT/'scripts'/f'{name}.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_archive_preserves_command_execute_mode_and_utf8(tmp_path):
    kit = script('make_mac_kit')
    archive_path = tmp_path/'transfer.zip'
    with zipfile.ZipFile(archive_path, 'w') as archive:
        kit.write_entry(archive, 'build-macos.command', b'#!/bin/bash\necho ok\n', executable=True)
        kit.write_entry(archive, '说明.txt', '准备构建'.encode())
    with zipfile.ZipFile(archive_path) as archive:
        entry = archive.getinfo(f'{kit.KIT_NAME}/build-macos.command')
        assert entry.external_attr >> 16 & 0o777 == 0o755
        assert archive.read(f'{kit.KIT_NAME}/说明.txt').decode() == '准备构建'


def test_transfer_manifest_rejects_changed_file_and_escape(tmp_path):
    verifier = script('verify_mac_kit')
    source = tmp_path/'source.py'
    source.write_bytes(b'original')
    manifest = tmp_path/'mac-kit-manifest.json'
    manifest.write_text(json.dumps({'files':{'source.py':hashlib.sha256(b'original').hexdigest()}}))
    verifier.verify(tmp_path)
    source.write_bytes(b'changed')
    with pytest.raises(RuntimeError, match='checksum mismatch'):
        verifier.verify(tmp_path)
    manifest.write_text(json.dumps({'files':{'../outside': 'ignored'}}))
    with pytest.raises(RuntimeError, match='outside kit'):
        verifier.verify(tmp_path)


def test_kit_omits_windows_binaries_and_unrelated_private_files():
    kit = script('make_mac_kit')
    # The real tree contains Windows dependencies and prior build outputs.
    selected = [p.relative_to(ROOT).as_posix() for p in kit.kit_files(ROOT)]
    assert 'resources/ner/model.onnx' in selected
    assert 'src/local_redactor/assets/zhundian-logo.png' in selected
    assert {'LICENSE', 'NOTICE', 'SECURITY.md', 'CONTRIBUTING.md',
            'BRANDING.md', 'THIRD_PARTY_NOTICES.md', 'CHANGELOG.md'} <= set(selected)
    assert not any(p.startswith(('resources/libreoffice/', '.venv/', 'dist/', 'artifacts/')) for p in selected)
    assert not any(p.endswith(('.zdv', '.zdbackup', '.env')) for p in selected)
