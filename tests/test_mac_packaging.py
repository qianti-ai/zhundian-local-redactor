"""Cross-host packaging invariants; native macOS acceptance is gated by the builder."""
import hashlib
import importlib.util
import json
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def builder(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / 'scripts'))
    spec = importlib.util.spec_from_file_location('mac_builder_under_test', ROOT / 'scripts/build_macos.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_foreign_host_rejected_before_any_build(builder, monkeypatch):
    monkeypatch.setattr(sys, 'platform', 'win32')
    monkeypatch.setattr(builder, 'run', lambda *_a, **_k: pytest.fail('must reject before any external command'))
    with pytest.raises(RuntimeError, match='Mac'):
        builder.main([])


def test_rosetta_and_old_macos_rejected(builder, monkeypatch):
    monkeypatch.setattr(sys, 'platform', 'darwin')
    monkeypatch.setattr(builder.platform, 'machine', lambda: 'x86_64')
    with pytest.raises(RuntimeError, match='Rosetta'):
        builder.preflight()
    monkeypatch.setattr(builder.platform, 'machine', lambda: 'arm64')
    monkeypatch.setattr(builder.platform, 'mac_ver', lambda: ('13.7', (), ''))
    with pytest.raises(RuntimeError, match='14'):
        builder.preflight()


def test_isolated_environment_cannot_find_development_resources(builder, monkeypatch):
    for key in ('PYTHONPATH', 'PYTHONHOME', 'ZD_REDACTOR_RESOURCES', 'QT_PLUGIN_PATH',
                'QT_QPA_PLATFORM_PLUGIN_PATH', 'DYLD_LIBRARY_PATH', '_PYI_APPLICATION_HOME_DIR'):
        monkeypatch.setenv(key, '/unrelated/development/files')
    monkeypatch.setenv('PATH', '/homebrew/bin:/development/venv/bin')
    environment = builder.isolated_environment()
    assert environment['PATH'] == '/usr/bin:/bin:/usr/sbin:/sbin'
    assert environment['PYTHONNOUSERSITE'] == '1'
    assert not any(value == '/unrelated/development/files' for value in environment.values())


def test_resources_hashed_after_nested_signature_before_outer_signature(builder, tmp_path, monkeypatch):
    source = tmp_path / 'source-resources'
    executable = source / 'libreoffice/LibreOffice.app/Contents/MacOS/soffice'
    executable.parent.mkdir(parents=True)
    executable.write_bytes(b'unsigned-executable')
    (source / 'font.ttf').write_bytes(b'font')
    (source / 'manifest.json').write_text('{"obsolete":"windows"}')
    app = tmp_path / 'ZhundianRedactor.app'
    (app / 'Contents').mkdir(parents=True)
    (app / 'Contents/Info.plist').write_bytes(plistlib.dumps({'CFBundleExecutable': 'ZhundianRedactor'}))

    def copy(command, **kwargs):
        assert str(command[0]) == '/usr/bin/ditto'
        shutil.copytree(command[1], command[2], symlinks=True)

    def nested_sign(path, identity=None):
        (path / 'Contents/MacOS/soffice').write_bytes(b'signed-executable')

    sealed = []

    def outer_sign(path, identity=None, entitlements=None):
        resources = path / 'Contents/Resources/resources'
        manifest = json.loads((resources / 'manifest.json').read_text())
        assert manifest['files']['libreoffice/LibreOffice.app/Contents/MacOS/soffice'] == hashlib.sha256(b'signed-executable').hexdigest()
        assert manifest['files']['font.ttf'] == hashlib.sha256(b'font').hexdigest()
        info = plistlib.loads((path / 'Contents/Info.plist').read_bytes())
        assert info['LSMinimumSystemVersion'] == '14.0'
        assert info['CFBundleDisplayName'] == '准典本地脱敏 · 开源版'
        sealed.append(path)

    monkeypatch.setattr(builder, 'run', copy)
    monkeypatch.setattr(builder, 'sign_office', nested_sign)
    monkeypatch.setattr(builder, 'sign', outer_sign)
    monkeypatch.setattr(builder, 'verify_signature', lambda p: None)
    builder.finalize_app(app, source, '0.1.0')
    assert sealed == [app]
    assert executable.read_bytes() == b'unsigned-executable'  # Source inputs stay intact.


def test_architecture_audit_rejects_incompatible_copied_converter(builder, tmp_path, monkeypatch):
    executable = tmp_path / 'Contents/Resources/resources/libreoffice/LibreOffice.app/Contents/MacOS/soffice'
    executable.parent.mkdir(parents=True)
    executable.write_bytes(b'\xcf\xfa\xed\xfe' + b'intel-only')
    def lipo(command, **kwargs):
        assert command == ['/usr/bin/lipo', executable, '-verify_arch', 'arm64']
        raise subprocess.CalledProcessError(1, command, stderr=b'missing arm64')
    monkeypatch.setattr(builder, 'run', lipo)
    with pytest.raises(subprocess.CalledProcessError):
        builder.audit_architecture(tmp_path)


def test_final_signature_does_not_rewrite_nested_resource_hashes(builder, monkeypatch):
    commands = []
    monkeypatch.setattr(builder, 'run', lambda command, **kwargs: commands.append(command))
    builder.sign(Path('/app/ZhundianRedactor.app'))
    builder.verify_signature(Path('/app/ZhundianRedactor.app'))
    assert '--deep' not in commands[0]
    assert '--deep' in commands[1]
    assert '--verify' in commands[1]


@pytest.mark.parametrize('failure', ['image-verification', 'developer-signing'])
def test_failed_image_never_appears_as_final_dmg(builder, tmp_path, monkeypatch, failure):
    app = tmp_path / 'ZhundianRedactor.app'
    manifest = app / 'Contents/Resources/resources/manifest.json'
    manifest.parent.mkdir(parents=True)
    manifest.write_text('{"files":{}}')
    work, destination = tmp_path / 'work', tmp_path / 'dist'
    work.mkdir(); destination.mkdir()
    mounted = []

    def command(parts, **kwargs):
        if str(parts[0]) == '/usr/bin/ditto':
            shutil.copytree(parts[1], parts[2])
        elif str(parts[0]) == '/usr/bin/hdiutil':
            if parts[1] == 'create':
                Path(parts[-1]).write_bytes(b'dmg-candidate')
            elif parts[1] == 'verify' and failure == 'image-verification':
                raise subprocess.CalledProcessError(1, parts)
            elif parts[1] == 'attach':
                mount = Path(parts[parts.index('-mountpoint') + 1])
                shutil.copytree(app, mount / app.name)
                mounted.append(mount)
            elif parts[1] == 'detach':
                mounted.remove(Path(parts[-1]))
        elif str(parts[0]) == '/usr/bin/codesign' and '--sign' in parts:
            raise subprocess.CalledProcessError(1, parts)

    monkeypatch.setattr(builder, 'run', command)
    monkeypatch.setattr(builder, 'verify_signature', lambda path: None)
    monkeypatch.setattr(builder.os.path, 'ismount', lambda path: Path(path) in mounted)
    # A fake link avoids requiring Windows symlink privileges for this regression.
    monkeypatch.setattr(Path, 'symlink_to', lambda path, target, **kwargs: path.write_text(str(target)))
    with pytest.raises(subprocess.CalledProcessError):
        builder.create_dmg(app, destination, work, '0.1.0', identity='Developer ID Application: Test')
    assert not list(destination.glob('*.dmg'))
    assert (work / 'candidate.dmg').exists()
    assert not mounted


def test_architecture_audit_disambiguates_java_and_universal_macho(builder, tmp_path):
    target = tmp_path / 'nested'
    target.write_bytes(bytes.fromhex('cafebabe00000034'))
    assert not builder.is_macho(target)
    target.write_bytes(bytes.fromhex('cafebabe00000002'))
    assert builder.is_macho(target)
