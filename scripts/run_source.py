"""Launch the local checkout using its existing environment, without packaging."""
import multiprocessing
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
# Resolve the checkout explicitly; neither the calling directory nor an editable
# installation determines which version of the application gets opened.
sys.path.insert(0, str(ROOT / 'src'))


def main():
    multiprocessing.freeze_support()
    os.chdir(ROOT)
    os.environ['ZD_REDACTOR_RESOURCES'] = str(ROOT / 'resources')
    os.environ['PYTHONNOUSERSITE'] = '1'
    try:
        if len(sys.argv) == 3 and sys.argv[1] == '--gui-smoke-test':
            from local_redactor.selftest import gui_smoke
            return gui_smoke(sys.argv[2])
        from local_redactor.ui import run
        return run()
    except Exception:
        # Startup errors must not open a terminal or expose document contents.
        if os.name == 'nt':
            import ctypes
            ctypes.windll.user32.MessageBoxW(
                None,
                '源码版未能启动，请检查本目录中的 .venv 和 resources 是否完整。\n'
                '请使用“启动源码版.cmd”或“准典脱敏源码版.lnk”启动。',
                '准典本地脱敏 · 启动未完成',
                0x10,
            )
        else:
            print('源码版未能启动，请检查 .venv 与 resources 是否完整；请先执行 build-macos.command。', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
