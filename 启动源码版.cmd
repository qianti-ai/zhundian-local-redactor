@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
if not exist "%~dp0.venv\Scripts\pythonw.exe" (
  echo 本机运行环境缺失，请保留本目录中的 .venv 文件夹。
  pause
  exit /b 1
)
if not exist "%~dp0resources\manifest.json" (
  echo 本地模型和转换组件缺失，请保留 resources 文件夹。
  pause
  exit /b 1
)
start "" "%~dp0.venv\Scripts\pythonw.exe" "%~dp0scripts\run_source.py" %*
