"""Build and verify an Apple Silicon .app and drag-install DMG on a Mac.

Run after provision_macos.py with the project's locked Python 3.12 environment.
No customer files, source checkout, or development Python are needed by the app.
This builder is never imported by the desktop application.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import platform
import plistlib
import subprocess
import sys
import tempfile
import time
import tomllib
import uuid

ROOT = Path(__file__).resolve().parents[1]
APP_NAME = 'ZhundianRedactor'
MINIMUM_MACOS = (14, 0)
MACHO_MAGIC = {b'\xfe\xed\xfa\xce', b'\xce\xfa\xed\xfe',
               b'\xfe\xed\xfa\xcf', b'\xcf\xfa\xed\xfe',
               b'\xca\xfe\xba\xbe', b'\xbe\xba\xfe\xca',
               b'\xca\xfe\xba\xbf', b'\xbf\xba\xfe\xca'}


def run(command, **kwargs):
    return subprocess.run([str(part) for part in command], check=True, **kwargs)


def preflight():
    if sys.platform != 'darwin':
        raise RuntimeError('macOS 安装包必须在 Mac 上构建，不能在 Windows 上交叉打包。')
    if platform.machine() != 'arm64':
        raise RuntimeError('请使用 Apple 芯片 Mac 的原生 ARM64 Python，不能在 Intel 或 Rosetta 下构建。')
    if sys.version_info[:2] != (3, 12):
        raise RuntimeError('请使用项目锁定的 Python 3.12 构建。')
    version = platform.mac_ver()[0]
    if tuple(int(x) for x in version.split('.')[:2]) < MINIMUM_MACOS:
        raise RuntimeError('当前锁定的原生依赖要求 macOS 14 或更高版本。')
    for tool in ('codesign', 'hdiutil', 'ditto', 'lipo'):
        if not Path('/usr/bin', tool).is_file():
            raise RuntimeError(f'缺少 Mac 构建工具：{tool}')
    return {'platform': sys.platform, 'machine': platform.machine(),
            'macos': version, 'python': platform.python_version(),
            'minimum_macos': '14.0'}


def build_environment():
    blocked = {'ZD_REDACTOR_RESOURCES', 'QT_PLUGIN_PATH', 'QT_QPA_PLATFORM_PLUGIN_PATH',
               'QT_QPA_PLATFORM', 'QML2_IMPORT_PATH'}
    environment = {k: v for k, v in os.environ.items()
                   if k not in blocked and not k.startswith(('PYTHON', 'DYLD_', '_PYI_'))}
    environment['PYTHONNOUSERSITE'] = '1'
    environment['PATH'] = os.pathsep.join((str(Path(sys.executable).parent),
                                          '/usr/bin', '/bin', '/usr/sbin', '/sbin'))
    environment['MACOSX_DEPLOYMENT_TARGET'] = '14.0'
    return environment


def isolated_environment():
    environment = build_environment()
    environment['PATH'] = '/usr/bin:/bin:/usr/sbin:/sbin'
    return environment


def pyinstaller_command(work, destination, identity=None, entitlements=None, optional=None):
    command = [sys.executable, '-m', 'PyInstaller', '--noconfirm', '--clean',
               '--windowed', '--onedir', '--noupx', '--target-arch', 'arm64',
               '--name', APP_NAME, '--osx-bundle-identifier', 'com.zhundian.localredactor',
               '--specpath', str(work), '--workpath', str(work / 'pyinstaller'),
               '--distpath', str(destination), '--paths', str(ROOT / 'src'),
               '--icon', str(ROOT / 'src/local_redactor/assets/zhundian-logo.png'),
               '--collect-data', 'local_redactor', '--collect-all', 'pypdfium2',
               '--collect-all', 'rapidocr_onnxruntime', '--collect-all', 'tokenizers',
               '--collect-binaries', 'onnxruntime', '--collect-data', 'onnxruntime']
    command.extend(optional or ['--exclude-module','llama_cpp'])
    for name in ('torch', 'transformers', 'onnx', 'onnxruntime.quantization', 'pytest'):
        command.extend(('--exclude-module', name))
    if identity:
        command.extend(('--codesign-identity', identity))
    if entitlements:
        command.extend(('--osx-entitlements-file', str(entitlements)))
    command.append(str(ROOT / 'scripts/desktop_entry.py'))
    return command


def is_macho(path):
    if path.is_symlink() or not path.is_file():
        return False
    with path.open('rb') as stream:
        header = stream.read(8)
    # Java class files start with the same magic as big-endian fat Mach-O.
    if header[:4] == b'\xca\xfe\xba\xbe' and int.from_bytes(header[4:], 'big') > 32:
        return False
    return header[:4] in MACHO_MAGIC


def audit_architecture(app):
    """Check every actual Mach-O, including the separately copied LibreOffice."""
    count = 0
    for path in app.rglob('*'):
        if is_macho(path):
            # -verify_arch consumes all following arguments as architecture names.
            run(['/usr/bin/lipo', path, '-verify_arch', 'arm64'])
            count += 1
    if not count:
        raise RuntimeError('没有找到可验证的 ARM64 程序。')
    return {'checked_macho_files': count, 'required_architecture': 'arm64', 'passed': True}


def sign(path, identity=None, entitlements=None, preserve_entitlements=False):
    # Explicit inside-out signing; never --deep --force signing.
    command = ['/usr/bin/codesign', '--force', '--sign', identity or '-']
    if identity:
        command.extend(('--options', 'runtime', '--timestamp'))
    else:
        command.append('--timestamp=none')
    if entitlements:
        command.extend(('--entitlements', str(entitlements)))
    elif preserve_entitlements:
        # Do not preserve hardened-runtime flags on an ad-hoc internal build:
        # third-party libraries retain their original Team ID.
        command.append('--preserve-metadata=entitlements')
    command.append(str(path))
    run(command)


def verify_signature(path):
    run(['/usr/bin/codesign', '--verify', '--deep', '--strict', '--verbose=2', path])


def sign_office(office, identity=None):
    """Seal font changes before the resource hashes and outer app are sealed.

    For ad-hoc internal builds, upstream signed nested code remains unchanged.
    A supplied Developer ID also re-signs inner Mach-O files and nested bundles
    so hardened runtime does not mix the app's and LibreOffice's Team IDs.
    """
    if identity:
        for path in sorted(office.rglob('*'), key=lambda p: len(p.parts), reverse=True):
            if is_macho(path):
                sign(path, identity, preserve_entitlements=True)
        bundles = [p for p in office.rglob('*') if p.is_dir() and not p.is_symlink()
                   and p.suffix in {'.app', '.framework', '.xpc', '.appex', '.plugin'}]
        for bundle in sorted(bundles, key=lambda p: len(p.parts), reverse=True):
            sign(bundle, identity, preserve_entitlements=True)
    sign(office, identity, preserve_entitlements=True)
    verify_signature(office)


def finalize_app(app, source_resources, version, identity=None, entitlements=None, has_staging=None):
    from build_release import write_manifest

    resources = app / 'Contents/Resources/resources'
    # ditto retains executable modes, framework symlinks, and the .app structure.
    run(['/usr/bin/ditto', source_resources, resources])
    if has_staging is not None:
        import prepare_has
        prepare_has.bundle(resources, has_staging)
    office = resources / 'libreoffice/LibreOffice.app'
    if not (office / 'Contents/MacOS/soffice').is_file():
        raise RuntimeError('Mac LibreOffice 未完整复制到应用内。')
    sign_office(office, identity)
    write_manifest(resources)
    info_file = app / 'Contents/Info.plist'
    info = plistlib.loads(info_file.read_bytes())
    info.update(CFBundleDisplayName='准典本地脱敏 · 开源版', CFBundleShortVersionString=version,
                CFBundleVersion=version, LSMinimumSystemVersion='14.0',
                NSHighResolutionCapable=True,
                NSHumanReadableCopyright='准典 · 本地脱敏开源版；Apache-2.0，第三方组件另见许可')
    info_file.write_bytes(plistlib.dumps(info))
    sign(app, identity, entitlements)
    verify_signature(app)
    return resources


def run_native_tests(destination):
    report = destination / 'native-regression-tests.xml'
    run([sys.executable, '-m', 'pytest', '-q', 'tests/test_mac_runtime.py',
         'tests/test_core.py', 'tests/test_office.py', f'--junitxml={report}'],
        cwd=ROOT, env=build_environment())
    if not report.is_file():
        raise RuntimeError('Mac 原生回归测试没有生成结果报告。')
    return {'passed': True, 'junit_xml': str(report),
            'scope': 'Native process cancellation, local storage, encryption, mappings and Office handling'}


def run_diagnostic(executable, flag, destination, report_name, logs, timeout=1800):
    """Run the frozen app outside the checkout with no development search paths."""
    import psutil

    members = {}
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix='zhundian-mac-diagnostic-') as cwd:
        with logs.with_suffix('.stdout.log').open('wb') as stdout, logs.with_suffix('.stderr.log').open('wb') as stderr:
            process = subprocess.Popen([str(executable), flag, str(destination)],
                                       cwd=cwd, env=isolated_environment(),
                                       stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr,
                                       start_new_session=True)
            root = psutil.Process(process.pid)
            members[(root.pid, root.create_time())] = root
            timed_out = False
            try:
                while process.poll() is None:
                    for member in list(members.values()):
                        try:
                            for child in member.children(recursive=True):
                                members[(child.pid, child.create_time())] = child
                        except psutil.NoSuchProcess:
                            pass
                    if time.monotonic() - started > timeout:
                        timed_out = True
                        break
                    time.sleep(0.1)
            finally:
                # Python's resource tracker can exit a fraction after its parent.
                # Allow orderly shutdown before deciding this build leaks workers.
                if not timed_out and process.poll() is not None:
                    deadline = time.monotonic() + 3
                    while time.monotonic() < deadline:
                        running = []
                        for (pid, created), member in members.items():
                            try:
                                if member.is_running() and member.create_time() == created and member.status() != psutil.STATUS_ZOMBIE:
                                    running.append(member)
                            except psutil.NoSuchProcess:
                                pass
                        if not running:
                            break
                        time.sleep(0.1)
                lingering = []
                for (pid, created), member in reversed(list(members.items())):
                    try:
                        if member.is_running() and member.create_time() == created and member.status() != psutil.STATUS_ZOMBIE:
                            lingering.append(pid)
                            member.kill()
                    except psutil.NoSuchProcess:
                        pass
                code = process.wait(timeout=10)
    result_file = destination / report_name
    result = json.loads(result_file.read_text(encoding='utf-8')) if result_file.is_file() else {}
    passed = code == 0 and not timed_out and not lingering and result.get('passed') is True and result.get('frozen') is True
    diagnostic = {'passed': bool(passed), 'exit_code': code, 'timed_out': timed_out,
                  'lingering_pids_at_exit': lingering, 'result': result,
                  'seconds': round(time.monotonic() - started, 3)}
    if not passed:
        raise RuntimeError(f'{flag} 未通过；请查看 {logs.parent} 的报告和日志。详情：{json.dumps(diagnostic, ensure_ascii=False)}')
    return diagnostic


def create_dmg(app, destination, work, version, identity=None):
    stage = work / 'dmg-content'
    stage.mkdir()
    run(['/usr/bin/ditto', app, stage / app.name])
    (stage / 'Applications').symlink_to('/Applications', target_is_directory=True)
    (stage / '安装说明.txt').write_text(
        '准典本地脱敏 · 开源版（Apple 芯片 Mac）\n\n'
        '需要 macOS 14 或更高版本。将 ZhundianRedactor.app 拖到 Applications，再从应用程序打开。\n'
        '依赖、字体、OCR/NER 模型及转换器已经随包提供，日常处理可离线完成。\n'
        '此版本默认使用临时签名，未完成 Apple 公证。请先核对官方发布页上的 SHA-256 校验值。\n'
        '事项和字典保存在本机 Application Support 中，原始材料不会写入应用包。\n', encoding='utf-8')
    for name in ('LICENSE', 'NOTICE', 'THIRD_PARTY_NOTICES.md'):
        (stage / name).write_bytes((ROOT / name).read_bytes())
    # Keep an unverified image in the build workspace. No apparent deliverable
    # is published until remount verification and optional signing both pass.
    candidate = work / 'candidate.dmg'
    dmg = destination / f'{APP_NAME}-{version}-macOS-arm64.dmg'
    if candidate.exists() or dmg.exists():
        raise RuntimeError('安装镜像目标已存在，请使用新的构建目录。')
    run(['/usr/bin/hdiutil', 'create', '-volname', '准典本地脱敏', '-srcfolder', stage,
         '-format', 'UDZO', '-fs', 'HFS+', candidate])
    run(['/usr/bin/hdiutil', 'verify', candidate])
    mount = work / 'verify-mount'
    mount.mkdir()
    try:
        run(['/usr/bin/hdiutil', 'attach', '-readonly', '-nobrowse', '-mountpoint', mount, candidate])
        mounted_app = mount / app.name
        verify_signature(mounted_app)
        relative = Path('Contents/Resources/resources/manifest.json')
        if (mounted_app / relative).read_bytes() != (app / relative).read_bytes():
            raise RuntimeError('DMG 内资源清单与已验收应用不一致。')
    finally:
        if os.path.ismount(mount):
            run(['/usr/bin/hdiutil', 'detach', mount])
    if identity:
        run(['/usr/bin/codesign', '--sign', identity, '--timestamp', candidate])
        run(['/usr/bin/codesign', '--verify', '--verbose=2', candidate])
    candidate.replace(dmg)
    return dmg


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--preflight-only', action='store_true')
    parser.add_argument('--with-has', action='store_true', help='Internal HaS evaluation build only.')
    parser.add_argument('--codesign-identity', help='Optional Developer ID Application identity already in the Mac keychain')
    parser.add_argument('--entitlements', type=Path)
    args = parser.parse_args(argv)
    host = preflight()
    if args.entitlements and not args.entitlements.is_file():
        raise RuntimeError('指定的签名权限文件不存在。')
    if args.preflight_only:
        print(json.dumps(host, ensure_ascii=False, indent=2))
        return 0
    from build_release import prepare

    run_id = datetime.now().strftime('%Y%m%d-%H%M%S-') + uuid.uuid4().hex[:6]
    work = ROOT / 'build/macos' / run_id
    destination = ROOT / ('dist/enhanced/macos' if args.with_has else 'dist/macos') / run_id
    work.mkdir(parents=True)
    destination.mkdir(parents=True)
    report_file = destination / 'macos-build-report.json'
    report = {'schema': 1, 'started_utc': datetime.now(timezone.utc).isoformat(),
              'host': host, 'passed': False, 'stage': 'resources',
              'signing': 'Developer ID' if args.codesign_identity else 'ad-hoc',
              'notarized': False, 'network_disabled_during_tests': False,
              'not_executed': ['Clean Mac with no Python/Office and disconnected network',
                               'Finder interactive launch and document review',
                               'Apple notarization and Gatekeeper distribution approval',
                               'Independent test on minimum macOS 14']}

    def save():
        report_file.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')

    try:
        print('1/6 准备离线模型、字体、转换器和许可清单。', flush=True)
        resources = prepare()
        if (resources/'has').exists():
            raise RuntimeError('Optional HaS assets must be staged outside shared resources.')
        optional = has_staging = None
        if args.with_has:
            import prepare_has
            has_staging = work/'has-python'
            prepare_has.extract(has_staging)
            optional = prepare_has.pyinstaller_args(has_staging)
            report['internal_only'] = True
        version = tomllib.loads((ROOT / 'pyproject.toml').read_text(encoding='utf-8'))['project']['version']
        report['stage'] = 'native-regression'; save()
        print('执行 Mac 原生回归测试（含取消进程和本地加密存储）。', flush=True)
        report['native_regression'] = run_native_tests(destination)
        report['stage'] = 'pyinstaller'; save()
        print('2/6 构建 Apple Silicon 应用。', flush=True)
        run(pyinstaller_command(work, destination, args.codesign_identity, args.entitlements, optional),
            cwd=ROOT, env=build_environment())
        app = destination / f'{APP_NAME}.app'
        print('3/6 嵌入资源、校验 ARM64 架构并完成应用签名。', flush=True)
        report['stage'] = 'signing'; save()
        finalize_app(app, resources, version, args.codesign_identity, args.entitlements, has_staging)
        report['architecture'] = audit_architecture(app)
        # Test a relocated copy, not an app that can accidentally use the checkout.
        with tempfile.TemporaryDirectory(prefix='zhundian-mac-install-') as temp:
            relocated = Path(temp) / app.name
            run(['/usr/bin/ditto', app, relocated])
            executable = relocated / 'Contents/MacOS' / APP_NAME
            report['stage'] = 'packaged-selftest'; save()
            print('4/6 使用实际安装包执行虚构材料脱敏、导出、还原及界面自检。', flush=True)
            report['selftest'] = run_diagnostic(executable, '--self-test', destination / 'selftest',
                                              'packaged-selftest.json', destination / 'selftest-launch')
            if args.with_has:
                diagnostic = destination / 'has-test'
                run([executable, '--has-self-test', diagnostic], cwd=temp,
                    env=isolated_environment(), timeout=180)
                result = json.loads((diagnostic/'has-self-test.json').read_text(encoding='utf-8'))
                if not result.get('passed') or result.get('model_sha256') != prepare_has.SHA256:
                    raise RuntimeError('增强识别自检未通过。')
                report['has_selftest'] = result
            report['gui_smoke'] = run_diagnostic(executable, '--gui-smoke-test', destination / 'gui-smoke',
                                               'gui-smoke.json', destination / 'gui-launch', timeout=180)
        verify_signature(app)
        report['stage'] = 'dmg'; save()
        print('5/6 创建并重新挂载验证 DMG 安装镜像。', flush=True)
        dmg = create_dmg(app, destination, work, version, args.codesign_identity)
        with dmg.open('rb') as stream:
            dmg_hash = hashlib.file_digest(stream, 'sha256').hexdigest()
        report.update(passed=True, stage='complete', app=str(app), dmg=str(dmg),
                      dmg_sha256=dmg_hash)
        save()
        (destination.parent / 'latest-build.json').write_text(json.dumps(
            {'app': str(app), 'dmg': str(dmg), 'report': str(report_file)}, ensure_ascii=False, indent=2), encoding='utf-8')
        print(f'6/6 构建及自动自检通过。安装镜像：{dmg}', flush=True)
        print('尚未执行的真机人工验收与签名状态见 macos-build-report.json。', flush=True)
        return 0
    except (Exception, SystemExit) as exc:
        report['error'] = {'type': type(exc).__name__, 'message': str(exc)}
        save()
        raise


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (RuntimeError, subprocess.CalledProcessError) as exc:
        print(f'构建失败：{exc}', file=sys.stderr)
        raise SystemExit(1)
