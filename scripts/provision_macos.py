"""Build-time Apple Silicon resources; the desktop never imports this module.

Run on native arm64 macOS. The DMG is mounted read-only and copied with ditto;
no system-wide Office/font installation or administrator access is required.
Adding our font changes LibreOffice's resource seal. The modified bundle is
ad-hoc signed here; build_macos.py can re-sign its copy for distribution.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import importlib.util
import json
from pathlib import Path
import platform
import plistlib
import shutil
import struct
import subprocess
import sys
import tempfile
import urllib.request


BASE = Path(__file__).resolve().parents[1]
LO_VERSION = '26.8.3'
LO_FILENAME = f'LibreOffice_{LO_VERSION}_MacOS_aarch64.dmg'
LO_URL = f'https://download.documentfoundation.org/libreoffice/stable/{LO_VERSION}/mac/aarch64/{LO_FILENAME}'
# Verified 2026-12-16 against the official .sha256 and .mirrorlist endpoints.
LO_SHA256 = '66524a2350123ab7dfd48c76be86f3e8e371fb2e2acb606cd0e734e9aa455454'
LO_CHECKSUM_URL = LO_URL + '.sha256'
FONT_REVISION = 'f8d157532fbfaeda587e826d4cd5b21a49186f7c'
FONT_URL = f'https://raw.githubusercontent.com/notofonts/noto-cjk/{FONT_REVISION}/Sans/Variable/TTF/Subset/NotoSansSC-VF.ttf'
FONT_SHA256 = 'd68bafcb48a2707749396aa12bbbd833cb70401f3a9a689fd2902c7e0d295964'
FONT_LICENSE_URL = f'https://raw.githubusercontent.com/notofonts/noto-cjk/{FONT_REVISION}/Sans/LICENSE'
FONT_LICENSE_SHA256 = '6a73f9541c2de74158c0e7cf6b0a58ef774f5a780bf191f2d7ec9cc53efe2bf2'


def digest(path: Path) -> str:
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def fetch(url: str, target: Path, expected: str, *, skip_download: bool = False) -> None:
    """Only use an asset after matching the source-controlled digest."""
    if target.is_file() and digest(target) == expected:
        return
    if skip_download:
        raise RuntimeError(f'固定资源缺失或校验失败：{target.name}。取消 --skip-download 后重试。')
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + '.part')
    try:
        with urllib.request.urlopen(url, timeout=300) as response, temporary.open('wb') as out:
            shutil.copyfileobj(response, out)
        if digest(temporary) != expected:
            raise RuntimeError(f'官方资源摘要不匹配，已拒绝使用：{target.name}')
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


def require_native_mac() -> None:
    if sys.platform != 'darwin' or platform.machine().lower() not in {'arm64', 'aarch64'}:
        raise RuntimeError('请在 Apple 芯片 Mac 上使用原生 arm64 Python 3.12 运行；不支持 Windows 或 Rosetta 构建。')
    if sys.version_info[:2] != (3, 12):
        raise RuntimeError('构建环境需要 Python 3.12。')


def macho_architectures(path: Path) -> set[int]:
    """Inspect thin/fat Mach-O without running an unvalidated executable."""
    with path.open('rb') as file:
        data = file.read(4096)
    if len(data) < 8:
        raise RuntimeError('LibreOffice 主程序不是完整的 Mach-O 文件。')
    thin = {b'\xcf\xfa\xed\xfe': '<', b'\xfe\xed\xfa\xcf': '>',
            b'\xce\xfa\xed\xfe': '<', b'\xfe\xed\xfa\xce': '>'}
    if data[:4] in thin:
        return {struct.unpack_from(thin[data[:4]] + 'I', data, 4)[0]}
    fat = {b'\xca\xfe\xba\xbe': ('>', 20), b'\xbe\xba\xfe\xca': ('<', 20),
           b'\xca\xfe\xba\xbf': ('>', 32), b'\xbf\xba\xfe\xca': ('<', 32)}
    if data[:4] in fat:
        order, stride = fat[data[:4]]
        count = struct.unpack_from(order + 'I', data, 4)[0]
        if 0 < count <= 32 and len(data) >= 8 + count * stride:
            return {struct.unpack_from(order + 'I', data, 8 + index * stride)[0]
                    for index in range(count)}
    raise RuntimeError('LibreOffice 主程序格式不受支持。')


def validate_app(app: Path) -> Path:
    executable = app / 'Contents' / 'MacOS' / 'soffice'
    if not executable.is_file() or not executable.resolve().is_relative_to(app.resolve()):
        raise RuntimeError('DMG 中未找到完整的 LibreOffice.app 主程序。')
    if 0x0100000C not in macho_architectures(executable):
        raise RuntimeError('LibreOffice 不是 Apple Silicon arm64 版本。')
    with (app / 'Contents' / 'Info.plist').open('rb') as file:
        info = plistlib.load(file)
    version = str(info.get('CFBundleShortVersionString', ''))
    if version != LO_VERSION and not version.startswith(LO_VERSION + '.'):
        raise RuntimeError('LibreOffice 版本与固定资源版本不一致。')
    # All bundled links must stay in the app; ditto preserves these links.
    for path in app.rglob('*'):
        if path.is_symlink() and not path.resolve().is_relative_to(app.resolve()):
            raise RuntimeError('LibreOffice 包含指向包外的链接，停止构建。')
    return executable


def extract_office(installer: Path, destination: Path, workspace: Path) -> None:
    if digest(installer) != LO_SHA256:
        raise RuntimeError('LibreOffice DMG 摘要不匹配，拒绝挂载。')
    if destination.exists():
        raise RuntimeError('提取目标必须为空目录。')
    workspace.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='lo-mount-', dir=workspace) as folder:
        mount = Path(folder) / 'volume'
        mount.mkdir()
        mounted = False
        try:
            result = subprocess.run(['/usr/bin/hdiutil', 'attach', '-readonly', '-nobrowse',
                                     '-noautoopen', '-mountpoint', str(mount), '-plist', str(installer)],
                                    check=True, capture_output=True, timeout=180)
            mounted = True
            info = plistlib.loads(result.stdout)
            entities = info.get('system-entities', [])
            if not any(Path(item.get('mount-point', '')).resolve() == mount.resolve()
                       for item in entities if item.get('mount-point')):
                raise RuntimeError('LibreOffice DMG 未挂载到指定临时目录。')
            source = mount / 'LibreOffice.app'
            validate_app(source)
            subprocess.run(['/usr/bin/ditto', '--rsrc', '--extattr', str(source), str(destination)],
                           check=True, capture_output=True, timeout=600)
            validate_app(destination)
        finally:
            if mounted:
                # Fail on detach errors; never force-unmount an unrelated volume.
                subprocess.run(['/usr/bin/hdiutil', 'detach', str(mount)], check=True,
                               capture_output=True, timeout=120)


def prepare_fonts(resources: Path, downloads: Path, skip_download: bool) -> Path:
    fonts = resources / 'fonts'
    fonts.mkdir(parents=True, exist_ok=True)
    fetch(FONT_LICENSE_URL, fonts / 'LICENSE.txt', FONT_LICENSE_SHA256, skip_download=skip_download)
    static_font = fonts / 'NotoSansSC-Regular.ttf'
    if not static_font.is_file():
        variable = downloads / 'NotoSansSC-VF.ttf'
        fetch(FONT_URL, variable, FONT_SHA256, skip_download=skip_download)
        from fontTools.ttLib import TTFont
        from fontTools.varLib.instancer import instantiateVariableFont
        with TTFont(variable, recalcTimestamp=False) as font:
            instantiateVariableFont(font, {'wght': 400}, inplace=True)
            font.save(static_font)
    from fontTools.ttLib import TTFont
    with TTFont(static_font, lazy=True) as font:
        cmap = font.getBestCmap() or {}
        if any(ord(character) not in cmap for character in '准典中文合同'):
            raise RuntimeError('中文字体不完整，停止构建。')
    return static_font


def prepare_ocr(resources: Path) -> dict[str, str]:
    if importlib.metadata.version('rapidocr-onnxruntime') != '1.4.4':
        raise RuntimeError('请先按 uv.lock 安装固定版本 rapidocr-onnxruntime 1.4.4。')
    spec = importlib.util.find_spec('rapidocr_onnxruntime')
    if not spec or not spec.origin:
        raise RuntimeError('构建环境缺少固定版本 OCR 组件。')
    models = Path(spec.origin).parent / 'models'
    files = sorted(models.glob('*.onnx'))
    if not all(any(kind in file.name for file in files) for kind in ('det', 'rec', 'cls')):
        raise RuntimeError('OCR 组件未包含完整的三个模型。')
    target = resources / 'ocr'
    target.mkdir(exist_ok=True)
    for file in files:
        shutil.copy2(file, target / file.name)
    return {file.name: digest(target / file.name) for file in files}


def sign_provisioned_app(app: Path) -> None:
    # Re-seal the changed resource bundle; nested original signatures stay intact.
    # Preserve entitlements, not the old identity requirements/runtime flags:
    # enabling library validation with an ad-hoc identity would conflict with
    # the nested libraries' original vendor identity. This is not notarization.
    subprocess.run(['/usr/bin/codesign', '--force', '--sign', '-', '--timestamp=none',
                    '--preserve-metadata=entitlements', str(app)], check=True,
                   capture_output=True, timeout=180)
    subprocess.run(['/usr/bin/codesign', '--verify', '--deep', '--strict', str(app)],
                   check=True, capture_output=True, timeout=180)


def provision(*, base: Path = BASE, skip_download: bool = False, dmg: Path | None = None) -> dict:
    require_native_mac()
    resources, workspace = base / 'resources', base / 'build'
    downloads = workspace / 'downloads'
    resources.mkdir(parents=True, exist_ok=True)
    downloads.mkdir(parents=True, exist_ok=True)
    office = resources / 'libreoffice'
    office.mkdir(exist_ok=True)
    app = office / 'LibreOffice.app'
    marker = office / 'macos-provision.json'
    allowed = {'LibreOffice.app', 'macos-provision.json'}
    if any(path.name not in allowed for path in office.iterdir()):
        raise RuntimeError('资源目录含有其他平台的 LibreOffice 文件；请使用干净的 Mac 构建目录。')
    if app.exists():
        if not marker.is_file() or json.loads(marker.read_text(encoding='utf-8')).get('sha256') != LO_SHA256:
            raise RuntimeError('现有 LibreOffice.app 缺少匹配的构建来源记录；请移出后重试。')
    installer = Path(dmg).resolve() if dmg else downloads / LO_FILENAME
    if dmg:
        if not installer.is_file() or digest(installer) != LO_SHA256:
            raise RuntimeError('--dmg 必须是与固定官方 SHA-256 匹配的 LibreOffice 26.8.3 arm64 安装文件。')
    else:
        fetch(LO_URL, installer, LO_SHA256, skip_download=skip_download)
    static_font = prepare_fonts(resources, downloads, skip_download)
    ocr_models = prepare_ocr(resources)
    with tempfile.TemporaryDirectory(prefix='lo-stage-', dir=workspace) as folder:
        staged = Path(folder) / 'LibreOffice.app'
        extract_office(installer, staged, workspace)
        # See upstream configure.ac LIBO_SHARE_FOLDER=Resources and
        # vcl/quartz/salgdi.cxx AddLocalTempFontDirs (macOS private fonts).
        fonts = staged / 'Contents' / 'Resources' / 'fonts' / 'truetype'
        fonts.mkdir(parents=True, exist_ok=True)
        shutil.copy2(static_font, fonts / static_font.name)
        shutil.copy2(resources / 'fonts' / 'LICENSE.txt', fonts / 'NotoSansSC-LICENSE.txt')
        sign_provisioned_app(staged)
        if app.exists():
            # Only replace this script's generated app, after the new one validated.
            if app.is_symlink() or app.resolve().parent != office.resolve():
                raise RuntimeError('LibreOffice 替换路径不安全。')
            shutil.rmtree(app)
        staged.replace(app)
    lo_metadata = {'version': LO_VERSION, 'url': LO_URL, 'sha256': LO_SHA256,
                   'checksum_url': LO_CHECKSUM_URL, 'platform': 'darwin', 'architecture': 'arm64',
                   'executable_sha256': digest(validate_app(app)),
                   'signature': 'ad-hoc; deep-strict verification passed', 'notarized': False}
    marker.write_text(json.dumps(lo_metadata, indent=2), encoding='utf-8')
    metadata = {'libreoffice': lo_metadata,
                'font': {'revision': FONT_REVISION, 'url': FONT_URL, 'source_sha256': FONT_SHA256,
                         'output_sha256': digest(static_font), 'license': 'SIL OFL 1.1'},
                'ocr': {'package': 'rapidocr-onnxruntime==1.4.4', 'models': ocr_models}}
    (resources / 'office-assets.json').write_text(json.dumps(metadata, indent=2), encoding='utf-8')
    return {'libreoffice': str(app), 'architecture': 'arm64', 'font': str(static_font),
            'ocr_models': len(ocr_models)}


def main() -> None:
    parser = argparse.ArgumentParser(description='在 Apple 芯片 Mac 上准备固定版本的离线构建资源')
    parser.add_argument('--skip-download', action='store_true', help='只使用已缓存并通过摘要校验的资源')
    parser.add_argument('--dmg', type=Path, help='手动下载的固定版本 LibreOffice arm64 DMG')
    args = parser.parse_args()
    try:
        print(json.dumps(provision(skip_download=args.skip_download, dmg=args.dmg), ensure_ascii=False))
    except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as error:
        if isinstance(error, subprocess.CalledProcessError) and error.stderr:
            print(error.stderr[-1500:].decode('utf8', errors='replace'), file=sys.stderr)
        raise SystemExit(f'Mac 资源准备失败：{error}') from None


if __name__ == '__main__':
    main()
