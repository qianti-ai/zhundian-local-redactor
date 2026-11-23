"""Zhundian's supplied artwork and its sampled blue/gold application palette."""
from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication, QIcon, QPixmap

BLUE = '#193B52'
GOLD = '#AD8555'
BACKGROUND = '#F4F7F8'
LOGO_PATH = Path(__file__).with_name('assets') / 'zhundian-logo.png'


@lru_cache(maxsize=1)
def _logo_source():
    # Keep the supplied PNG byte-for-byte. The display viewport omits only its
    # transparent outer padding; it does not recolor or redraw the brand artwork.
    pixmap = QPixmap(str(LOGO_PATH))
    if pixmap.isNull():
        raise RuntimeError('Bundled Zhundian logo is missing')
    return pixmap.copy(243, 240, 960, 1213)


def logo_pixmap(width, height):
    screen = QGuiApplication.primaryScreen()
    ratio = screen.devicePixelRatio() if screen else 1.0
    result = _logo_source().scaled(round(width*ratio), round(height*ratio),
                                  Qt.AspectRatioMode.KeepAspectRatio,
                                  Qt.TransformationMode.SmoothTransformation)
    result.setDevicePixelRatio(ratio)
    return result


def app_icon():
    return QIcon(_logo_source())
