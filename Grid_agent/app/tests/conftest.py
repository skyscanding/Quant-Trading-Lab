import os
import sys

import pytest

os.environ["QT_QPA_PLATFORM"] = "offscreen"


def load_fonts():
    from PySide6.QtGui import QFontDatabase

    if sys.platform != "win32" or QFontDatabase.families():
        return
    # The offscreen Windows plugin starts without a font database.
    import ctypes
    from ctypes import wintypes

    gdi = ctypes.windll.gdi32
    gdi.CreateCompatibleDC.restype = wintypes.HDC
    gdi.CreateFontW.restype = wintypes.HFONT
    gdi.SelectObject.restype = wintypes.HANDLE
    dc = wintypes.HDC(gdi.CreateCompatibleDC(None))
    for family, weight in [("Segoe UI", 400), ("Segoe UI", 700), ("Consolas", 400)]:
        font = wintypes.HFONT(gdi.CreateFontW(-13, 0, 0, 0, weight, 0, 0, 0, 1, 0, 0, 0, 0, family))
        old = wintypes.HANDLE(gdi.SelectObject(dc, font))
        size = gdi.GetFontData(dc, 0, 0, None, 0)
        if size > 0:
            data = ctypes.create_string_buffer(size)
            gdi.GetFontData(dc, 0, 0, data, size)
            QFontDatabase.addApplicationFontFromData(data.raw)
        gdi.SelectObject(dc, old)
        gdi.DeleteObject(font)
    gdi.DeleteDC(dc)


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication
    from gridapp.ui.theme import stylesheet

    app = QApplication.instance() or QApplication([])
    load_fonts()
    app.setStyleSheet(stylesheet())
    return app
