#!/bin/bash
# Build-time bootstrap only. The installed application never invokes this file.
set -euo pipefail
cd "$(dirname "$0")"
ROOT="$PWD"
on_exit() {
  code=$?
  if [ "$code" -ne 0 ]; then
    printf '\n打包未完成（退出码 %s）。请保留终端错误和 build/macos-build.log，勿将中间产物当成安装包。\n' "$code"
  fi
  if [ -t 0 ]; then read -r -p '按回车关闭窗口…' _ || true; fi
}
trap on_exit EXIT
if [ "$(uname -s)" != Darwin ] || [ "$(uname -m)" != arm64 ]; then
  echo '请在 Apple 芯片 Mac 的原生终端运行；不要使用 Rosetta 终端。'; exit 1
fi
MAC_MAJOR="$(sw_vers -productVersion | cut -d. -f1)"
if [ "$MAC_MAJOR" -lt 14 ]; then
  echo '当前固定依赖需要 macOS 14 或更高版本。'; exit 1
fi
mkdir -p build/bootstrap
exec > >(tee -a "$ROOT/build/macos-build.log") 2>&1
echo '准典本地脱敏 · Apple 芯片 Mac 打包'
echo '构建阶段会下载 Python、固定依赖与 LibreOffice；安装后的程序不需要这些下载步骤。'
UV_VERSION=0.11.26
UV_SHA256=8f7fbf1708399b921857bce71e1d60f0d3ccf52a30caebc1c1a2f175dce13ab6
ARCHIVE="$ROOT/build/bootstrap/uv-aarch64-apple-darwin.tar.gz"
if [ -f "$ROOT/bootstrap/uv-aarch64-apple-darwin.tar.gz" ]; then
  cp "$ROOT/bootstrap/uv-aarch64-apple-darwin.tar.gz" "$ARCHIVE"
elif [ ! -f "$ARCHIVE" ]; then
  curl --fail --location --retry 3 --connect-timeout 20 \
    "https://github.com/astral-sh/uv/releases/download/$UV_VERSION/uv-aarch64-apple-darwin.tar.gz" \
    -o "$ARCHIVE.part"
  mv "$ARCHIVE.part" "$ARCHIVE"
fi
printf '%s  %s\n' "$UV_SHA256" "$ARCHIVE" | shasum -a 256 -c -
tar -xzf "$ARCHIVE" -C "$ROOT/build/bootstrap"
UV="$ROOT/build/bootstrap/uv-aarch64-apple-darwin/uv"
export UV_PYTHON_PREFERENCE=only-managed
export PYTHONNOUSERSITE=1
unset PYTHONPATH PYTHONHOME QT_PLUGIN_PATH QT_QPA_PLATFORM_PLUGIN_PATH QML2_IMPORT_PATH ZD_REDACTOR_RESOURCES || true
"$UV" python install 3.12.12
"$UV" sync --frozen --no-group model-build --python 3.12.12
PYTHON="$ROOT/.venv/bin/python"
"$PYTHON" scripts/verify_mac_kit.py
"$PYTHON" scripts/provision_portable.py
"$PYTHON" scripts/provision_macos.py
if [ "${1:-}" = '--prepare-only' ]; then
  "$PYTHON" scripts/build_release.py --assets-only
  echo '源码运行环境已就绪，可执行 launch-macos.command。'
  exit 0
fi
"$PYTHON" scripts/build_macos.py
echo '构建与内置自检已完成，安装包位于 dist/macos。请继续进行真实桌面与断网验收。'
if [ "${CI:-}" != true ]; then open "$ROOT/dist/macos"; fi
