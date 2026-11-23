"""Local, non-synchronised defaults and platform-specific bundled assets."""
import os
from pathlib import Path
import sys


def app_home() -> Path:
    if sys.platform == 'darwin':
        base = Path.home() / 'Library' / 'Application Support'
    elif sys.platform == 'win32':
        base = Path(os.environ.get('LOCALAPPDATA', str(Path.home() / 'AppData' / 'Local')))
    else:
        base = Path(os.environ.get('XDG_DATA_HOME', str(Path.home() / '.local' / 'share')))
    return base / 'Zhundian' / 'LocalRedactor'


def cache_home() -> Path:
    if sys.platform == 'darwin':
        return Path.home() / 'Library' / 'Caches' / 'Zhundian' / 'LocalRedactor'
    # Preserve the established Windows scratch location.
    return app_home()


def bundled_resources() -> Path:
    if getattr(sys, 'frozen', False):
        if sys.platform == 'darwin':
            # PyInstaller's _MEIPASS is Frameworks; large resource trees are
            # deliberately installed in Resources after assembling the app.
            return Path(sys.executable).resolve().parent.parent / 'Resources' / 'resources'
        return Path(getattr(sys, '_MEIPASS', Path(sys.executable).resolve().parent)) / 'resources'
    return Path(__file__).resolve().parents[2] / 'resources'


def soffice_candidates(root: Path) -> tuple[Path, ...]:
    base = root / 'libreoffice'
    if sys.platform == 'darwin':
        return (base / 'LibreOffice.app' / 'Contents' / 'MacOS' / 'soffice',)
    if sys.platform == 'win32':
        return (base / 'program' / 'soffice.com', base / 'program' / 'soffice.exe',
                base / 'LibreOffice' / 'program' / 'soffice.com')
    return (base / 'program' / 'soffice',)
