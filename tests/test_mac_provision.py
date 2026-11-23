"""Build resource integrity and mount lifecycle, runnable on Windows as well."""
import importlib.util
from pathlib import Path
import plistlib
import struct
import subprocess
from types import SimpleNamespace
import io

import pytest


SCRIPT = Path(__file__).resolve().parents[1] / 'scripts' / 'provision_macos.py'
spec = importlib.util.spec_from_file_location('provision_macos_test', SCRIPT)
mac = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mac)


def make_app(app, cpu=0x0100000C, version=None):
    exe = app / 'Contents' / 'MacOS' / 'soffice'
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b'\xcf\xfa\xed\xfe' + struct.pack('<I', cpu) + b'\x00' * 24)
    (app / 'Contents' / 'Info.plist').write_bytes(plistlib.dumps(
        {'CFBundleShortVersionString': version or mac.LO_VERSION + '.2'}))
    return exe


def test_non_mac_rejected_before_any_provisioning(monkeypatch, tmp_path):
    monkeypatch.setattr(mac.sys, 'platform', 'win32')
    with pytest.raises(RuntimeError, match='Apple'):
        mac.provision(base=tmp_path)
    assert not (tmp_path / 'resources').exists()


def test_rosetta_python_rejected(monkeypatch):
    monkeypatch.setattr(mac.sys, 'platform', 'darwin')
    monkeypatch.setattr(mac.platform, 'machine', lambda: 'x86_64')
    with pytest.raises(RuntimeError, match='Rosetta'):
        mac.require_native_mac()


def test_download_checksum_failure_never_publishes(monkeypatch, tmp_path):
    monkeypatch.setattr(mac.urllib.request, 'urlopen', lambda *a, **kw: io.BytesIO(b'wrong artifact'))
    target = tmp_path / 'download.dmg'
    with pytest.raises(RuntimeError, match='摘要不匹配'):
        mac.fetch('https://example.invalid/fixture', target, 'a' * 64)
    assert not target.exists()
    assert not target.with_name('download.dmg.part').exists()


def test_valid_offline_cache_does_not_download(monkeypatch, tmp_path):
    target = tmp_path / 'cache.dmg'
    target.write_bytes(b'verified')
    monkeypatch.setattr(mac.urllib.request, 'urlopen', lambda *a, **kw: pytest.fail('network used'))
    mac.fetch('https://example.invalid/fixture', target, mac.digest(target), skip_download=True)
    with pytest.raises(RuntimeError, match='校验失败'):
        mac.fetch('https://example.invalid/fixture', target, 'b' * 64, skip_download=True)


def test_validate_rejects_wrong_architecture_and_version(tmp_path):
    arm = tmp_path / 'arm.app'
    make_app(arm)
    assert mac.validate_app(arm).name == 'soffice'
    intel = tmp_path / 'intel.app'
    make_app(intel, cpu=0x01000007)
    with pytest.raises(RuntimeError, match='arm64'):
        mac.validate_app(intel)
    old = tmp_path / 'old.app'
    make_app(old, version='7.6.0')
    with pytest.raises(RuntimeError, match='版本'):
        mac.validate_app(old)


def test_fat_macho_parsing_and_truncation(tmp_path):
    file = tmp_path / 'binary'
    file.write_bytes(b'\xca\xfe\xba\xbe' + struct.pack('>I', 2)
                     + struct.pack('>IIIII', 0x01000007, 0, 0, 0, 0)
                     + struct.pack('>IIIII', 0x0100000C, 0, 0, 0, 0))
    assert mac.macho_architectures(file) == {0x01000007, 0x0100000C}
    file.write_bytes(file.read_bytes()[:12])
    with pytest.raises(RuntimeError, match='格式'):
        mac.macho_architectures(file)


def test_bad_dmg_hash_never_mounts(monkeypatch, tmp_path):
    dmg = tmp_path / 'input.dmg'
    dmg.write_bytes(b'bad')
    monkeypatch.setattr(mac.subprocess, 'run', lambda *a, **kw: pytest.fail('mounted bad dmg'))
    with pytest.raises(RuntimeError, match='摘要不匹配'):
        mac.extract_office(dmg, tmp_path / 'Office.app', tmp_path / 'build')


@pytest.mark.parametrize('failure', ['copy', 'plist', 'mountpoint'])
def test_dmg_detached_when_extraction_fails(monkeypatch, tmp_path, failure):
    dmg = tmp_path / 'input.dmg'
    dmg.write_bytes(b'fixture')
    monkeypatch.setattr(mac, 'LO_SHA256', mac.digest(dmg))
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        if 'attach' in command:
            mount = Path(command[command.index('-mountpoint') + 1])
            make_app(mount / 'LibreOffice.app')
            stdout = b'invalid plist' if failure == 'plist' else plistlib.dumps({'system-entities': [
                {'mount-point': str(mount if failure != 'mountpoint' else tmp_path)}]})
            return SimpleNamespace(stdout=stdout)
        if command[0].endswith('ditto'):
            raise subprocess.CalledProcessError(1, command)
        return SimpleNamespace(stdout=b'')

    monkeypatch.setattr(mac.subprocess, 'run', run)
    with pytest.raises((RuntimeError, plistlib.InvalidFileException, subprocess.CalledProcessError)):
        mac.extract_office(dmg, tmp_path / 'Office.app', tmp_path / 'build')
    assert calls[-1][1] == 'detach'
    assert 'force' not in calls[-1]


def test_windows_office_tree_is_not_accepted_or_deleted(monkeypatch, tmp_path):
    monkeypatch.setattr(mac, 'require_native_mac', lambda: None)
    old = tmp_path / 'resources/libreoffice/program/soffice.exe'
    old.parent.mkdir(parents=True)
    old.write_bytes(b'windows')
    with pytest.raises(RuntimeError, match='其他平台'):
        mac.provision(base=tmp_path)
    assert old.read_bytes() == b'windows'


def test_unknown_existing_app_is_preserved(monkeypatch, tmp_path):
    monkeypatch.setattr(mac, 'require_native_mac', lambda: None)
    app = tmp_path / 'resources/libreoffice/LibreOffice.app'
    make_app(app)
    with pytest.raises(RuntimeError, match='来源记录'):
        mac.provision(base=tmp_path)
    assert (app / 'Contents/MacOS/soffice').is_file()


def test_failed_signature_prevents_success(monkeypatch, tmp_path):
    def run(command, **kwargs):
        if '--verify' in command:
            raise subprocess.CalledProcessError(1, command)
        return SimpleNamespace(stdout=b'')

    monkeypatch.setattr(mac.subprocess, 'run', run)
    with pytest.raises(subprocess.CalledProcessError):
        mac.sign_provisioned_app(tmp_path / 'LibreOffice.app')


def test_failed_signing_preserves_previous_provision(monkeypatch, tmp_path):
    monkeypatch.setattr(mac, 'require_native_mac', lambda: None)
    dmg = tmp_path / 'fixture.dmg'
    dmg.write_bytes(b'fixture')
    monkeypatch.setattr(mac, 'LO_SHA256', mac.digest(dmg))
    old = tmp_path / 'resources/libreoffice/LibreOffice.app'
    exe = make_app(old)
    old_bytes = exe.read_bytes()
    (old.parent / 'macos-provision.json').write_text(mac.json.dumps({'sha256': mac.LO_SHA256}))
    fonts = tmp_path / 'resources/fonts'
    fonts.mkdir()
    font = fonts / 'NotoSansSC-Regular.ttf'
    font.write_bytes(b'font')
    (fonts / 'LICENSE.txt').write_text('fixture')
    monkeypatch.setattr(mac, 'prepare_fonts', lambda *a: font)
    monkeypatch.setattr(mac, 'prepare_ocr', lambda *a: {})
    monkeypatch.setattr(mac, 'extract_office', lambda installer, target, workspace: make_app(target))

    def fail_signing(app):
        raise RuntimeError('signature failed')

    monkeypatch.setattr(mac, 'sign_provisioned_app', fail_signing)
    with pytest.raises(RuntimeError, match='signature failed'):
        mac.provision(base=tmp_path, dmg=dmg)
    assert exe.read_bytes() == old_bytes
    assert not (tmp_path / 'resources/office-assets.json').exists()
