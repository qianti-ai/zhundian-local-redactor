#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
if [ "$(uname -s)" != Darwin ] || [ "$(uname -m)" != arm64 ]; then
  echo '此入口用于 Apple 芯片 Mac。'; exit 1
fi
if [ ! -x .venv/bin/python ] || [ ! -f resources/manifest.json ]; then
  echo '请先运行 build-macos.command 准备本机环境。'
  read -r -p '按回车关闭窗口…' _ || true
  exit 1
fi
unset PYTHONPATH PYTHONHOME QT_PLUGIN_PATH QT_QPA_PLATFORM_PLUGIN_PATH QML2_IMPORT_PATH || true
if ! .venv/bin/python scripts/run_source.py; then
  echo '启动失败，请检查构建日志和离线资源。'
  read -r -p '按回车关闭窗口…' _ || true
  exit 1
fi
