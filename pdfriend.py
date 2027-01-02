#!/usr/bin/env python3
"""Complete GUI tool to sign, write, stamp, reorder/swap/rotate pages, print, and flatten PDFs."""

from __future__ import annotations

import base64
import copy
import datetime
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

import pymupdf as fitz
from PySide6.QtCore import (
    QBuffer,
    QEvent,
    QIODevice,
    QPointF,
    QRectF,
    QSettings,
    QSize,
    QStandardPaths,
    Qt,
    QThread,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import (
    QBrush,
    QColor,
    QDesktopServices,
    QFont,
    QFontMetrics,
    QIcon,
    QImage,
    QKeySequence,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPolygonF,
    QShortcut,
)
from PySide6.QtPrintSupport import QPrintDialog, QPrinter
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDockWidget,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QGraphicsItem,
    QGraphicsObject,
    QGraphicsPathItem,
    QGraphicsPixmapItem,
    QGraphicsRectItem,
    QGraphicsScene,
    QGraphicsView,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QProgressDialog,
    QPushButton,
    QRadioButton,
    QSizePolicy,
    QSpinBox,
    QStatusBar,
    QToolBar,
    QVBoxLayout,
    QWidget,
)

APP_VERSION = "1.0.6"
GITHUB_REPO = "innofadee/PDFriend"
GITHUB_RELEASES_API = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
GITHUB_RELEASES_URL = f"https://github.com/{GITHUB_REPO}/releases/latest"

RENDER_DPI = 216.0
RENDER_SCALE = RENDER_DPI / 72.0
RASTERIZE_DPI = 240.0
PRINT_DPI = 300.0
PAGE_GAP = 40.0
HANDLE_SIZE = 18.0
SELECT_PEN_WIDTH = 2.5
MAX_UNDO = 40


def default_desktop_dir() -> str:
    """Return the user's Desktop directory, falling back to Home."""
    desktop = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DesktopLocation)
    if desktop and Path(desktop).is_dir():
        return desktop
    home_desktop = Path.home() / "Desktop"
    if home_desktop.is_dir():
        return str(home_desktop)
    return str(Path.home())


def default_sign_path() -> str:
    sync_sign = Path.home() / "Sync" / "Pictures" / "sign.png"
    if sync_sign.is_file():
        return str(sync_sign)
    xdg_data = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share"))
    candidate = xdg_data / "pdfriend" / "sign.png"
    if candidate.is_file():
        return str(candidate)
    return ""


def _parse_version(tag: str) -> tuple[int, ...]:
    """Parse a release tag like 'v0.1.2' into a comparable tuple of ints."""
    nums = [int(n) for n in re.findall(r"\d+", tag or "")]
    return tuple(nums) if nums else (0,)


def _is_newer_version(latest_tag: str, current: str) -> bool:
    """Return True if latest_tag represents a strictly newer version than current."""
    a = list(_parse_version(latest_tag))
    b = list(_parse_version(current))
    length = max(len(a), len(b))
    a.extend([0] * (length - len(a)))
    b.extend([0] * (length - len(b)))
    return tuple(a) > tuple(b)


def make_color_swatch_icon(rgb: tuple[float, float, float], border_color: QColor, size: int = 14) -> QIcon:
    """Create a crisp rounded color swatch icon for the color selector."""
    dpr = 2
    pm = QPixmap(size * dpr, size * dpr)
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    r, g, b = (int(c * 255) for c in rgb)
    p.setPen(QPen(border_color, 1.2))
    p.setBrush(QColor(r, g, b))
    p.drawRoundedRect(QRectF(1.5, 1.5, size - 3.0, size - 3.0), 3.0, 3.0)
    p.end()
    return QIcon(pm)


def _find_asset(filename: str) -> Path | None:
    """Locate a bundled asset in PyInstaller _MEIPASS, source tree, or executable dir."""
    candidates: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / "assets" / filename)
    candidates.append(Path(__file__).resolve().parent / "assets" / filename)
    candidates.append(Path(sys.executable).resolve().parent / "assets" / filename)
    for cand in candidates:
        if cand.is_file():
            return cand
    return None


def make_app_icon() -> QIcon:
    """Load the bundled application icon, falling back to a QPainter vector icon."""
    for asset_name in ("logo.ico", "logo.png"):
        asset_path = _find_asset(asset_name)
        if asset_path is not None:
            icon = QIcon(str(asset_path))
            if not icon.isNull():
                return icon
    icon = QIcon()
    for size in (16, 32, 48, 64, 128):
        pm = QPixmap(size, size)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.scale(size / 64.0, size / 64.0)

        # Rounded blue background badge
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#2563EB"))
        p.drawRoundedRect(QRectF(4, 4, 56, 56), 14, 14)

        # White folded document sheet
        doc = QPainterPath()
        doc.moveTo(18, 12)
        doc.lineTo(39, 12)
        doc.lineTo(48, 21)
        doc.lineTo(48, 50)
        doc.arcTo(QRectF(44, 46, 4, 4), 0, -90)
        doc.lineTo(20, 50)
        doc.arcTo(QRectF(16, 46, 4, 4), 270, -90)
        doc.lineTo(16, 14)
        doc.arcTo(QRectF(16, 12, 4, 4), 180, -90)
        doc.closeSubpath()
        p.setBrush(QColor("#FFFFFF"))
        p.drawPath(doc)

        # Folded corner
        fold = QPainterPath()
        fold.moveTo(39, 12)
        fold.lineTo(39, 21)
        fold.lineTo(48, 21)
        fold.closeSubpath()
        p.setBrush(QColor("#BFDBFE"))
        p.drawPath(fold)

        # Subtle text lines
        p.setPen(QPen(QColor("#93C5FD"), 2.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(QPointF(23, 27), QPointF(38, 27))
        p.drawLine(QPointF(23, 33), QPointF(41, 33))

        # Blue signature flourish
        sig = QPainterPath()
        sig.moveTo(23, 43)
        sig.cubicTo(26, 36, 30, 36, 30, 42)
        sig.cubicTo(30, 45, 34, 39, 36, 41.5)
        sig.cubicTo(37.5, 43, 39, 42.5, 42, 42)
        p.setPen(QPen(QColor("#1D4ED8"), 2.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(sig)

        p.end()
        icon.addPixmap(pm)
    return icon


def make_toolbar_logo_pixmap(size: int = 28) -> QPixmap:
    """Render the PDFriend logo for the top-left toolbar corner with crisp HiDPI scaling."""
    dpr = 2
    logo_path = _find_asset("logo.png")
    if logo_path is not None:
        src = QPixmap(str(logo_path))
        if not src.isNull():
            out = QPixmap(size * dpr, size * dpr)
            out.setDevicePixelRatio(dpr)
            out.fill(Qt.GlobalColor.transparent)
            p = QPainter(out)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            clip = QPainterPath()
            radius = size * 0.22
            clip.addRoundedRect(QRectF(0, 0, size, size), radius, radius)
            p.setClipPath(clip)
            scaled = src.scaled(
                size * dpr,
                size * dpr,
                Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                Qt.TransformationMode.SmoothTransformation,
            )
            p.drawPixmap(QRectF(0, 0, size, size), scaled, QRectF(scaled.rect()))
            p.end()
            return out
    return make_app_icon().pixmap(size, size)


def make_icon(name: str, color: QColor | str, size: int = 18) -> QIcon:
    """Draw a crisp 24x24-viewbox vector icon using QPainter (no external assets needed)."""
    dpr = 2
    pm = QPixmap(size * dpr, size * dpr)
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.GlobalColor.transparent)

    c = QColor(color)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    scale = size / 24.0
    p.scale(scale, scale)

    pen = QPen(c, 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)

    if name == "open":
        path = QPainterPath()
        path.moveTo(3, 7)
        path.lineTo(3, 18)
        path.arcTo(QRectF(3, 16, 4, 4), 180, 90)
        path.lineTo(19, 20)
        path.arcTo(QRectF(17, 16, 4, 4), 270, 90)
        path.lineTo(21, 9)
        path.arcTo(QRectF(17, 7, 4, 4), 0, 90)
        path.lineTo(11.5, 7)
        path.lineTo(9.5, 4.5)
        path.lineTo(5, 4.5)
        path.arcTo(QRectF(3, 4.5, 4, 4), 90, 90)
        path.closeSubpath()
        p.drawPath(path)

    elif name == "signature_file":
        p.drawRoundedRect(QRectF(3, 4, 18, 16), 2.5, 2.5)
        p.drawEllipse(QPointF(8.5, 9.5), 1.8, 1.8)
        path = QPainterPath()
        path.moveTo(5.5, 17)
        path.lineTo(10, 12.5)
        path.lineTo(13, 15.5)
        path.lineTo(16, 12)
        path.lineTo(19, 17)
        p.drawPath(path)

    elif name == "pages":
        p.drawRoundedRect(QRectF(3, 4, 18, 16), 2.0, 2.0)
        p.drawLine(QPointF(9, 4), QPointF(9, 20))
        p.drawLine(QPointF(5.5, 8.5), QPointF(7, 8.5))
        p.drawLine(QPointF(5.5, 12), QPointF(7, 12))
        p.drawLine(QPointF(5.5, 15.5), QPointF(7, 15.5))

    elif name == "prev":
        p.drawPolyline(QPolygonF([QPointF(15, 6), QPointF(9, 12), QPointF(15, 18)]))

    elif name == "next":
        p.drawPolyline(QPolygonF([QPointF(9, 6), QPointF(15, 12), QPointF(9, 18)]))

    elif name == "zoom_out":
        p.drawEllipse(QPointF(10.5, 10.5), 6.5, 6.5)
        p.drawLine(QPointF(15.5, 15.5), QPointF(20.5, 20.5))
        p.drawLine(QPointF(7.8, 10.5), QPointF(13.2, 10.5))

    elif name == "zoom_in":
        p.drawEllipse(QPointF(10.5, 10.5), 6.5, 6.5)
        p.drawLine(QPointF(15.5, 15.5), QPointF(20.5, 20.5))
        p.drawLine(QPointF(7.8, 10.5), QPointF(13.2, 10.5))
        p.drawLine(QPointF(10.5, 7.8), QPointF(10.5, 13.2))

    elif name == "fit_width":
        p.drawLine(QPointF(3.5, 6), QPointF(3.5, 18))
        p.drawLine(QPointF(20.5, 6), QPointF(20.5, 18))
        p.drawLine(QPointF(7, 12), QPointF(17, 12))
        p.drawPolyline(QPolygonF([QPointF(9.5, 9.5), QPointF(7, 12), QPointF(9.5, 14.5)]))
        p.drawPolyline(QPolygonF([QPointF(14.5, 9.5), QPointF(17, 12), QPointF(14.5, 14.5)]))

    elif name == "fit_page":
        p.drawPolyline(QPolygonF([QPointF(4, 9), QPointF(4, 4), QPointF(9, 4)]))
        p.drawPolyline(QPolygonF([QPointF(15, 4), QPointF(20, 4), QPointF(20, 9)]))
        p.drawPolyline(QPolygonF([QPointF(20, 15), QPointF(20, 20), QPointF(15, 20)]))
        p.drawPolyline(QPolygonF([QPointF(9, 20), QPointF(4, 20), QPointF(4, 15)]))
        p.drawRoundedRect(QRectF(8.5, 7.5, 7, 9), 1.0, 1.0)

    elif name == "undo":
        path = QPainterPath()
        path.moveTo(7, 9)
        path.lineTo(14.5, 9)
        path.arcTo(QRectF(10, 9, 10, 10), 90, -180)
        path.lineTo(11, 19)
        p.drawPath(path)
        p.drawPolyline(QPolygonF([QPointF(9.5, 5.5), QPointF(5.5, 9), QPointF(9.5, 12.5)]))

    elif name == "redo":
        path = QPainterPath()
        path.moveTo(17, 9)
        path.lineTo(9.5, 9)
        path.arcTo(QRectF(4, 9, 10, 10), 90, 180)
        path.lineTo(13, 19)
        p.drawPath(path)
        p.drawPolyline(QPolygonF([QPointF(14.5, 5.5), QPointF(18.5, 9), QPointF(14.5, 12.5)]))

    elif name == "auto_crop":
        p.drawPolyline(QPolygonF([QPointF(6.5, 3), QPointF(6.5, 17.5), QPointF(21, 17.5)]))
        p.drawPolyline(QPolygonF([QPointF(3, 6.5), QPointF(17.5, 6.5), QPointF(17.5, 21)]))
        p.setPen(QPen(c, 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(QPointF(12, 10), QPointF(12, 14))
        p.drawLine(QPointF(10, 12), QPointF(14, 12))

    elif name == "print":
        p.drawRect(QRectF(7, 3.5, 10, 4.5))
        p.drawRoundedRect(QRectF(3.5, 8, 17, 8), 2.0, 2.0)
        p.setBrush(Qt.GlobalColor.transparent)
        p.drawRect(QRectF(7, 13.5, 10, 7))
        p.setPen(QPen(c, 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(QPointF(9.5, 16.5), QPointF(14.5, 16.5))
        p.drawLine(QPointF(9.5, 18.5), QPointF(13, 18.5))

    elif name == "save":
        path = QPainterPath()
        path.moveTo(4, 5.5)
        path.lineTo(16.5, 5.5)
        path.lineTo(20, 9)
        path.lineTo(20, 19)
        path.arcTo(QRectF(17, 17, 3, 3), 0, -90)
        path.lineTo(5, 20)
        path.arcTo(QRectF(4, 17, 3, 3), 270, -90)
        path.closeSubpath()
        p.drawPath(path)
        p.drawRect(QRectF(8, 5.5, 6.5, 4.5))
        p.drawRoundedRect(QRectF(7.5, 13.5, 9, 6.5), 1.0, 1.0)

    elif name == "theme_sun":
        p.drawEllipse(QPointF(12, 12), 4.0, 4.0)
        for i in range(8):
            angle = math.radians(i * 45)
            p.drawLine(
                QPointF(12 + 7.2 * math.cos(angle), 12 + 7.2 * math.sin(angle)),
                QPointF(12 + 9.6 * math.cos(angle), 12 + 9.6 * math.sin(angle)),
            )

    elif name == "theme_moon":
        path = QPainterPath()
        path.moveTo(19.5, 14.5)
        path.cubicTo(14.5, 16.2, 9.2, 11.8, 10.5, 5.2)
        path.cubicTo(6.0, 6.2, 3.8, 10.8, 5.0, 15.2)
        path.cubicTo(6.2, 19.8, 11.2, 22.0, 15.8, 20.2)
        path.cubicTo(17.6, 19.5, 19.0, 17.4, 19.5, 14.5)
        p.drawPath(path)

    elif name == "update":
        p.drawArc(QRectF(4, 4, 16, 16), 35 * 16, 260 * 16)
        p.drawPolyline(QPolygonF([QPointF(18, 4.5), QPointF(19.2, 8.8), QPointF(14.8, 9.5)]))
        p.drawLine(QPointF(12, 8.5), QPointF(12, 14.5))
        p.drawPolyline(QPolygonF([QPointF(9.5, 12), QPointF(12, 14.8), QPointF(14.5, 12)]))

    elif name == "select":
        poly = QPolygonF([
            QPointF(6, 3.5),
            QPointF(6, 19.5),
            QPointF(10.5, 15.2),
            QPointF(14.2, 20.5),
            QPointF(16.6, 19.2),
            QPointF(13.0, 14.0),
            QPointF(18.5, 13.5),
        ])
        p.setBrush(c)
        p.setPen(QPen(c, 1.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.drawPolygon(poly)

    elif name == "sign":
        path = QPainterPath()
        path.moveTo(3.5, 16.5)
        path.cubicTo(6.5, 7.5, 9.5, 7.5, 9.5, 15.5)
        path.cubicTo(9.5, 18.0, 12.2, 10.5, 14.0, 13.0)
        path.cubicTo(15.2, 14.8, 17.0, 14.5, 20.5, 14.0)
        p.drawPath(path)
        p.setPen(QPen(c, 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(QPointF(3.5, 19.5), QPointF(20.5, 19.5))

    elif name == "date":
        p.drawRoundedRect(QRectF(3.5, 5.5, 17, 15), 2.5, 2.5)
        p.drawLine(QPointF(3.5, 10.0), QPointF(20.5, 10.0))
        p.drawLine(QPointF(8, 3.5), QPointF(8, 7.2))
        p.drawLine(QPointF(16, 3.5), QPointF(16, 7.2))
        p.setBrush(c)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRect(QRectF(7.2, 13.0, 3.0, 2.6))
        p.drawRect(QRectF(13.8, 13.0, 3.0, 2.6))
        p.drawRect(QRectF(7.2, 16.4, 3.0, 2.2))

    elif name == "text":
        p.drawLine(QPointF(5, 5.5), QPointF(19, 5.5))
        p.drawLine(QPointF(12, 5.5), QPointF(12, 19.5))
        p.drawLine(QPointF(8.5, 19.5), QPointF(15.5, 19.5))
        p.drawLine(QPointF(5, 5.5), QPointF(5, 8.2))
        p.drawLine(QPointF(19, 5.5), QPointF(19, 8.2))

    elif name == "draw":
        path = QPainterPath()
        path.moveTo(4, 20)
        path.lineTo(5.5, 14.5)
        path.lineTo(15.5, 4.5)
        path.lineTo(19.5, 8.5)
        path.lineTo(9.5, 18.5)
        path.closeSubpath()
        p.drawPath(path)
        p.drawLine(QPointF(13.2, 6.8), QPointF(17.2, 10.8))

    elif name == "check":
        p.setPen(QPen(c, 2.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.drawPolyline(QPolygonF([QPointF(4.5, 12.5), QPointF(9.8, 18.0), QPointF(19.5, 6.5)]))

    elif name == "cross":
        p.setPen(QPen(c, 2.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(QPointF(6, 6), QPointF(18, 18))
        p.drawLine(QPointF(18, 6), QPointF(6, 18))

    elif name == "punct":
        f = QFont("Sans Serif")
        f.setPixelSize(16)
        f.setBold(True)
        p.setFont(f)
        p.drawText(QRectF(0, 0, 24, 24), Qt.AlignmentFlag.AlignCenter, "，。")

    elif name == "whiteout":
        poly = QPolygonF([QPointF(4, 15.5), QPointF(12.5, 5.5), QPointF(20.5, 12.0), QPointF(12.0, 20.0), QPointF(4, 15.5)])
        p.drawPolyline(poly)
        p.drawLine(QPointF(9.0, 9.8), QPointF(16.2, 15.8))
        p.drawLine(QPointF(12.0, 20.0), QPointF(20.5, 20.0))

    elif name == "highlight":
        p.drawLine(QPointF(5, 19.5), QPointF(19, 19.5))
        path = QPainterPath()
        path.moveTo(6.5, 16.5)
        path.lineTo(14.5, 5.0)
        path.lineTo(19.2, 8.8)
        path.lineTo(11.2, 16.5)
        path.closeSubpath()
        p.drawPath(path)

    elif name == "crop":
        p.drawPolyline(QPolygonF([QPointF(6.5, 3), QPointF(6.5, 17.5), QPointF(21, 17.5)]))
        p.drawPolyline(QPolygonF([QPointF(3, 6.5), QPointF(17.5, 6.5), QPointF(17.5, 21)]))

    elif name == "today":
        p.drawRoundedRect(QRectF(4, 6, 16, 14), 2.0, 2.0)
        p.drawLine(QPointF(4, 10.5), QPointF(20, 10.5))
        p.setBrush(c)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(QPointF(12, 15), 2.4, 2.4)

    elif name == "page_up":
        p.drawLine(QPointF(12, 19), QPointF(12, 5.5))
        p.drawPolyline(QPolygonF([QPointF(6.5, 11), QPointF(12, 5.5), QPointF(17.5, 11)]))

    elif name == "page_down":
        p.drawLine(QPointF(12, 5), QPointF(12, 18.5))
        p.drawPolyline(QPolygonF([QPointF(6.5, 13), QPointF(12, 18.5), QPointF(17.5, 13)]))

    elif name == "swap":
        p.drawLine(QPointF(5, 8.5), QPointF(19, 8.5))
        p.drawPolyline(QPolygonF([QPointF(15.5, 5), QPointF(19, 8.5), QPointF(15.5, 12)]))
        p.drawLine(QPointF(19, 15.5), QPointF(5, 15.5))
        p.drawPolyline(QPolygonF([QPointF(8.5, 12), QPointF(5, 15.5), QPointF(8.5, 19)]))

    elif name == "insert_pdf":
        p.drawRoundedRect(QRectF(5, 3.5, 14, 17), 2.0, 2.0)
        p.drawLine(QPointF(12, 8.5), QPointF(12, 15.5))
        p.drawLine(QPointF(8.5, 12), QPointF(15.5, 12))

    elif name == "rotate_ccw":
        p.drawArc(QRectF(4.5, 4.5, 15, 15), 140 * 16, -290 * 16)
        p.drawPolyline(QPolygonF([QPointF(5.0, 5.0), QPointF(4.5, 9.8), QPointF(9.2, 9.2)]))

    elif name == "rotate_cw":
        p.drawArc(QRectF(4.5, 4.5, 15, 15), 40 * 16, 290 * 16)
        p.drawPolyline(QPolygonF([QPointF(19.0, 5.0), QPointF(19.5, 9.8), QPointF(14.8, 9.2)]))

    elif name == "delete":
        p.drawLine(QPointF(4.5, 6.5), QPointF(19.5, 6.5))
        p.drawPolyline(QPolygonF([QPointF(9, 6.5), QPointF(9, 4), QPointF(15, 4), QPointF(15, 6.5)]))
        p.drawPolyline(QPolygonF([QPointF(6.5, 6.5), QPointF(7.5, 20), QPointF(16.5, 20), QPointF(17.5, 6.5)]))
        p.drawLine(QPointF(10.5, 10.5), QPointF(10.5, 16.5))
        p.drawLine(QPointF(13.5, 10.5), QPointF(13.5, 16.5))

    elif name == "text_select":
        p.drawLine(QPointF(6, 5), QPointF(12, 5))
        p.drawLine(QPointF(9, 5), QPointF(9, 19))
        p.drawLine(QPointF(6, 19), QPointF(12, 19))
        p.drawLine(QPointF(14, 8), QPointF(20, 8))
        p.drawLine(QPointF(14, 12), QPointF(20, 12))
        p.drawLine(QPointF(14, 16), QPointF(18, 16))

    elif name == "ocr":
        p.drawPolyline(QPolygonF([QPointF(4, 8), QPointF(4, 4), QPointF(8, 4)]))
        p.drawPolyline(QPolygonF([QPointF(16, 4), QPointF(20, 4), QPointF(20, 8)]))
        p.drawPolyline(QPolygonF([QPointF(4, 16), QPointF(4, 20), QPointF(8, 20)]))
        p.drawPolyline(QPolygonF([QPointF(16, 20), QPointF(20, 20), QPointF(20, 16)]))
        p.drawLine(QPointF(5, 12), QPointF(19, 12))
        p.drawLine(QPointF(9, 9), QPointF(12, 16))

    elif name == "form":
        p.drawRoundedRect(QRectF(4, 3.5, 16, 17), 2.0, 2.0)
        p.drawRect(QRectF(7, 7.5, 3.5, 3.5))
        p.drawLine(QPointF(12.5, 9.2), QPointF(17.5, 9.2))
        p.drawRect(QRectF(7, 13.5, 10, 3.5))
        p.drawLine(QPointF(15, 9), QPointF(12, 16))

    elif name == "export_md":
        p.drawRoundedRect(QRectF(4, 4, 16, 16), 2.5, 2.5)
        p.drawPolyline(QPolygonF([
            QPointF(7, 15.5), QPointF(7, 8.5), QPointF(10, 12.5), QPointF(13, 8.5), QPointF(13, 15.5)
        ]))
        p.drawLine(QPointF(16.5, 8.5), QPointF(16.5, 15.5))
        p.drawPolyline(QPolygonF([QPointF(14.5, 13.5), QPointF(16.5, 15.5), QPointF(18.5, 13.5)]))

    p.end()
    return QIcon(pm)


class UpdateCheckWorker(QThread):
    """Background worker that queries GitHub Releases API for the latest PDFriend release."""

    checkFinished = Signal(dict)
    checkFailed = Signal(str)

    def run(self) -> None:
        req = urllib.request.Request(
            GITHUB_RELEASES_API,
            headers={
                "Accept": "application/vnd.github+json",
                "User-Agent": f"PDFriend/{APP_VERSION}",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            self.checkFinished.emit(data)
        except urllib.error.HTTPError as exc:
            self.checkFailed.emit(f"GitHub API 回應錯誤（HTTP {exc.code}）")
        except Exception as exc:
            self.checkFailed.emit(f"無法連線至 GitHub：{exc}")


class UpdateDownloadWorker(QThread):
    """Background worker that downloads a release asset to a local file."""

    progressChanged = Signal(int, int)
    downloadFinished = Signal(str)
    downloadFailed = Signal(str)

    def __init__(self, url: str, dest_path: str, parent=None):
        super().__init__(parent)
        self.url = url
        self.dest_path = dest_path
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    def run(self) -> None:
        req = urllib.request.Request(
            self.url,
            headers={"User-Agent": f"PDFriend/{APP_VERSION}"},
        )
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                total = int(resp.headers.get("Content-Length") or 0)
                downloaded = 0
                with open(self.dest_path, "wb") as f:
                    while True:
                        if self._cancelled:
                            raise RuntimeError("下載已取消")
                        chunk = resp.read(65536)
                        if not chunk:
                            break
                        f.write(chunk)
                        downloaded += len(chunk)
                        self.progressChanged.emit(downloaded, total)
            self.downloadFinished.emit(self.dest_path)
        except Exception as exc:
            if os.path.exists(self.dest_path):
                try:
                    os.unlink(self.dest_path)
                except OSError:
                    pass
            self.downloadFailed.emit(str(exc))


def _is_cjk_ideograph(ch: str) -> bool:
    """Return True if ch is a CJK ideograph."""
    code = ord(ch)
    return (
        0x4E00 <= code <= 0x9FFF
        or 0x3400 <= code <= 0x4DBF
        or 0xF900 <= code <= 0xFAFF
    )


def _is_cjk_char(ch: str) -> bool:
    """Return True if ch is a CJK ideograph or full-width punctuation."""
    code = ord(ch)
    return (
        _is_cjk_ideograph(ch)
        or 0x3000 <= code <= 0x303F
        or 0xFF00 <= code <= 0xFFEF
    )


_NO_SPACE_AFTER = set("([{（「【『《〈")
_NO_SPACE_BEFORE = set(")]}.,;:!?）」】』》〉、。，；：！？")


def _smart_join_words(words: list[str], dehyphenate: bool = False) -> str:
    """Join words with spaces except between adjacent CJK characters or tight punctuation."""
    if not words:
        return ""
    parts = [words[0]]
    for w in words[1:]:
        if not w:
            continue
        prev = parts[-1]
        if (
            dehyphenate
            and len(prev) >= 2
            and prev.endswith("-")
            and prev[-2].isalpha()
            and w[0].islower()
        ):
            parts[-1] = prev[:-1] + w
        elif prev and (
            _is_cjk_char(prev[-1])
            or _is_cjk_char(w[0])
            or prev[-1] in _NO_SPACE_AFTER
            or w[0] in _NO_SPACE_BEFORE
        ):
            parts.append(w)
        else:
            parts.append(" " + w)
    return "".join(parts)


_BRACKET_PAIRS: dict[str, tuple[str, str, str]] = {
    # opener -> (group_name, half_open, half_close) or full-width handled by group
    "(": ("paren", "(", ")"),
    "（": ("paren", "（", "）"),
    "[": ("square", "[", "]"),
    "［": ("square", "［", "］"),
    "【": ("lenticular", "【", "】"),
    "{": ("curly", "{", "}"),
    "｛": ("curly", "｛", "｝"),
}
_CLOSER_TO_GROUP: dict[str, str] = {
    ")": "paren",
    "）": "paren",
    "]": "square",
    "］": "square",
    "】": "lenticular",
    "}": "curly",
    "｝": "curly",
}
_GROUP_FULL: dict[str, tuple[str, str]] = {
    "paren": ("（", "）"),
    "square": ("［", "］"),
    "lenticular": ("【", "】"),
    "curly": ("｛", "｝"),
}
_GROUP_HALF: dict[str, tuple[str, str]] = {
    "paren": ("(", ")"),
    "square": ("[", "]"),
    "lenticular": ("【", "】"),
    "curly": ("{", "}"),
}


def _normalize_brackets(text: str) -> str:
    """Fix mismatched half/full-width bracket pairs and clean inner/outer spacing."""
    # Strip spaces immediately inside common brackets
    text = re.sub(r"([(\[（［【「『《〈])\s+", r"\1", text)
    text = re.sub(r"\s+([)\]）］】」』》〉])", r"\1", text)

    chars = list(text)
    n = len(chars)
    stack: list[tuple[int, str]] = []  # (index, group_name)

    for i, ch in enumerate(chars):
        if ch in _BRACKET_PAIRS:
            grp = _BRACKET_PAIRS[ch][0]
            stack.append((i, grp))
        elif ch in _CLOSER_TO_GROUP:
            grp = _CLOSER_TO_GROUP[ch]
            # Find matching opener on stack (allow square <-> lenticular mismatch)
            match_pos = -1
            for s_idx in range(len(stack) - 1, -1, -1):
                s_grp = stack[s_idx][1]
                if s_grp == grp or {s_grp, grp} == {"square", "lenticular"}:
                    match_pos = s_idx
                    break
            if match_pos == -1:
                continue

            open_idx, open_grp = stack[match_pos]
            del stack[match_pos:]

            # Preserve Markdown links [text](url)
            if open_grp == "square" and i + 1 < n and chars[i + 1] == "(":
                continue
            if open_grp == "paren" and open_idx > 0 and chars[open_idx - 1] == "]":
                continue

            effective_grp = "lenticular" if (open_grp == "lenticular" or grp == "lenticular") else open_grp
            if effective_grp == "lenticular":
                open_ch, close_ch = _GROUP_FULL["lenticular"]
            else:
                inner = "".join(chars[open_idx + 1 : i])
                has_cjk_inner = any(_is_cjk_ideograph(c) for c in inner)
                left_cjk = open_idx > 0 and _is_cjk_ideograph(chars[open_idx - 1])
                right_cjk = i + 1 < n and _is_cjk_ideograph(chars[i + 1])
                if has_cjk_inner or left_cjk or right_cjk:
                    open_ch, close_ch = _GROUP_FULL[effective_grp]
                else:
                    open_ch, close_ch = _GROUP_HALF[effective_grp]

            chars[open_idx] = open_ch
            chars[i] = close_ch

    res = "".join(chars)
    # Remove spaces between CJK/full-width punctuation and full-width brackets
    res = re.sub(r"([\u4e00-\u9fff\u3400-\u4dbf\u3000-\u303f\uff00-\uffef])\s+([（［【「『《〈])", r"\1\2", res)
    res = re.sub(r"([）］】」』》〉])\s+([\u4e00-\u9fff\u3400-\u4dbf\u3000-\u303f\uff00-\uffef])", r"\1\2", res)
    return res


def _normalize_colons(text: str) -> str:
    """Normalize half/full-width colons and spacing around them while preserving URLs and times."""
    # Fix OCR full-width colons in URLs first, then protect URLs
    text = re.sub(r"(?i)\b(https?|ftp)：//", r"\1://", text)
    text = re.sub(r"(?i)\b(mailto)：", r"\1:", text)

    urls: list[str] = []

    def _stash_url(m: re.Match[str]) -> str:
        urls.append(m.group(0))
        return f"\x00URL{len(urls) - 1}\x00"

    text = re.sub(r"(?i)\b(?:https?|ftp)://\S+|\bmailto:\S+", _stash_url, text)

    # Fix OCR full-width colons between digits (e.g. 10：30 -> 10:30)
    text = re.sub(r"(?<=\d)：(?=\d)", ":", text)
    # Remove spaces before colons (unless preceded by list marker '-')
    text = re.sub(r"(?<=[^\s\-])[ \t]+([:：])", r"\1", text)

    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch in (":", "："):
            # Keep digit:digit (time/ratio) and Windows drive path (C:\)
            prev_ch = text[i - 1] if i > 0 else ""
            next_ch = text[i + 1] if i + 1 < n else ""
            if prev_ch.isdigit() and next_ch.isdigit():
                out.append(":")
                i += 1
                continue
            if i == 1 and prev_ch.isalpha() and next_ch == "\\":
                out.append(":")
                i += 1
                continue

            # Peek past spaces after colon
            j = i + 1
            while j < n and text[j] in (" ", "\t"):
                j += 1
            after_ch = text[j] if j < n else ""

            if (prev_ch and _is_cjk_char(prev_ch)) or (after_ch and _is_cjk_ideograph(after_ch)):
                out.append("：")
                i = j  # drop spaces immediately after full-width colon
                continue
            else:
                out.append(":")
                if after_ch and (after_ch.isalnum() or after_ch in "([\"'“‘"):
                    out.append(" ")
                    i = j
                    continue
                i += 1
                continue
        out.append(ch)
        i += 1

    res = "".join(out)
    for idx, url in enumerate(urls):
        res = res.replace(f"\x00URL{idx}\x00", url)
    return res


def _normalize_markdown_text(text: str) -> str:
    """Clean PDF/OCR artifacts, normalize brackets and colons, and collapse excess whitespace."""
    if not text:
        return ""
    text = text.replace("\u200b", "").replace("\ufeff", "").replace("\xad", "")
    text = text.replace("\xa0", " ").replace("\u3000", " ")
    text = re.sub(r"[ \t]+", " ", text).strip()

    code_spans: list[str] = []

    def _stash_code(m: re.Match[str]) -> str:
        code_spans.append(m.group(0))
        return f"\x00CODE{len(code_spans) - 1}\x00"

    text = re.sub(r"`[^`]+`", _stash_code, text)
    text = _normalize_brackets(text)
    text = _normalize_colons(text)
    for idx, code in enumerate(code_spans):
        text = text.replace(f"\x00CODE{idx}\x00", code)
    text = re.sub(r"[ \t]+", " ", text).strip()
    return text


_MONO_FONT_HINTS = (
    "mono",
    "courier",
    "consolas",
    "menlo",
    "fira",
    "source code",
    "jetbrains",
    "inconsolata",
)


def _is_valid_markdown_table(table_data: list[list[str | None]]) -> bool:
    """Reject 1-column boxed text or overly sparse layout grids from table extraction."""
    if not table_data or len(table_data) < 2:
        return False
    col_count = max(len(row) for row in table_data)
    if col_count < 2:
        return False
    total_cells = len(table_data) * col_count
    non_empty = sum(
        1
        for row in table_data
        for cell in row
        if cell is not None and str(cell).strip()
    )
    if non_empty < 2:
        return False
    return (non_empty / total_cells) >= 0.25


def _is_ocr_font(font_name: str) -> bool:
    """Return True if font_name looks like an invisible OCR glyphless font."""
    return "glyphless" in font_name.lower()


def _is_noise_ocr_text(text: str, bbox: tuple[float, float, float, float] | None = None, page_width: float = 0.0) -> bool:
    """Return True if an OCR line/block is scanner border/gutter noise."""
    stripped = text.strip()
    if not stripped:
        return True
    if not any("\u4e00" <= ch <= "\u9fff" or ch.isalnum() for ch in stripped):
        return len(stripped) <= 6
    # Single stray ASCII/symbol char near outer margins or center gutter (e.g. 'i', 'l', '1')
    if bbox is not None and page_width > 0 and len(stripped) <= 2 and all(ord(c) < 128 for c in stripped):
        cx = (bbox[0] + bbox[2]) * 0.5
        if cx < page_width * 0.06 or cx > page_width * 0.94 or abs(cx - page_width * 0.5) < page_width * 0.03:
            return True
    return False


def _format_line_spans(
    spans: list[dict],
    body_size: float,
) -> tuple[str, str, float, bool]:
    """Extract plain text, inline-styled Markdown text, weighted size, and bold flag from line spans."""
    raw_parts: list[str] = []
    runs: list[tuple[str, bool, bool, bool]] = []  # (text, bold, italic, mono)
    weighted_size = 0.0
    total_chars = 0
    bold_chars = 0

    for sp in spans:
        txt = sp.get("text", "")
        if not txt:
            continue
        raw_parts.append(txt)
        flags = int(sp.get("flags", 0))
        font_name = str(sp.get("font", "")).lower()
        is_ocr = "glyphless" in font_name
        is_bold = False if is_ocr else bool(flags & 16)
        is_italic = False if is_ocr else bool(flags & 2)
        is_mono = False if is_ocr else (bool(flags & 8) or any(h in font_name for h in _MONO_FONT_HINTS))

        stripped = txt.strip()
        if stripped:
            n = len(stripped)
            weighted_size += float(sp.get("size", body_size)) * n
            total_chars += n
            if is_bold:
                bold_chars += n

        style = (is_bold, is_italic, is_mono)
        if runs and runs[-1][1:] == style:
            runs[-1] = (runs[-1][0] + txt, *style)
        else:
            runs.append((txt, *style))

    raw_plain = _normalize_markdown_text("".join(raw_parts))
    avg_size = (weighted_size / total_chars) if total_chars else body_size
    line_is_bold = total_chars > 0 and (bold_chars / total_chars) >= 0.7

    styled_parts: list[str] = []
    for txt, is_bold, is_italic, is_mono in runs:
        if not txt:
            continue
        if not txt.strip() or not any(ch.isalnum() for ch in txt):
            styled_parts.append(txt)
            continue
        lead_len = len(txt) - len(txt.lstrip())
        trail_len = len(txt) - len(txt.rstrip())
        lead = txt[:lead_len]
        trail = txt[len(txt) - trail_len :] if trail_len else ""
        core = txt[lead_len : len(txt) - trail_len if trail_len else len(txt)]

        if is_mono and "`" not in core:
            core = f"`{core}`"
        elif is_bold and is_italic:
            core = f"***{core}***"
        elif is_bold:
            core = f"**{core}**"
        elif is_italic:
            core = f"*{core}*"
        styled_parts.append(f"{lead}{core}{trail}")

    styled_text = _normalize_markdown_text("".join(styled_parts))
    return raw_plain, styled_text, avg_size, line_is_bold


def _sort_blocks_reading_order(
    items: list[tuple[tuple[float, float, float, float], str]],
    page_width: float,
    page_height: float = 0.0,
) -> list[tuple[tuple[float, float, float, float], str]]:
    """Order extracted blocks/tables, handling 2-page spreads and 2-column layouts."""
    if not items or page_width <= 0:
        return sorted(items, key=lambda it: (it[0][1], it[0][0]))

    # Landscape 2-page book spread: read entire left page first, then entire right page.
    if page_height > 0 and page_width > page_height * 1.1:
        x_mid = page_width * 0.5
        left = [it for it in items if (it[0][0] + it[0][2]) * 0.5 < x_mid]
        right = [it for it in items if (it[0][0] + it[0][2]) * 0.5 >= x_mid]
        if left and right:
            left_sorted = sorted(left, key=lambda it: (it[0][1], it[0][0]))
            right_sorted = sorted(right, key=lambda it: (it[0][1], it[0][0]))
            return left_sorted + right_sorted

    if len(items) < 4:
        return sorted(items, key=lambda it: (it[0][1], it[0][0]))

    best_split: float | None = None
    best_score = -1
    tol = page_width * 0.02

    for frac in (0.45, 0.48, 0.50, 0.52, 0.55):
        x_split = page_width * frac
        left = [it for it in items if it[0][2] <= x_split + tol]
        right = [it for it in items if it[0][0] >= x_split - tol]
        spanning = [it for it in items if it[0][2] > x_split + tol and it[0][0] < x_split - tol]
        if len(left) >= 2 and len(right) >= 2 and len(spanning) <= max(2, len(items) // 3):
            # Ensure left and right columns actually overlap vertically
            l_top = min(it[0][1] for it in left)
            l_bot = max(it[0][3] for it in left)
            r_top = min(it[0][1] for it in right)
            r_bot = max(it[0][3] for it in right)
            if min(l_bot, r_bot) > max(l_top, r_top):
                score = len(left) + len(right) - len(spanning) * 2
                if score > best_score:
                    best_score = score
                    best_split = x_split

    if best_split is None:
        return sorted(items, key=lambda it: (it[0][1], it[0][0]))

    left = [it for it in items if it[0][2] <= best_split + tol]
    right = [it for it in items if it[0][0] >= best_split - tol]
    spanning = sorted(
        [it for it in items if it[0][2] > best_split + tol and it[0][0] < best_split - tol],
        key=lambda it: (it[0][1], it[0][0]),
    )

    ordered: list[tuple[tuple[float, float, float, float], str]] = []
    prev_y = -float("inf")
    for sp in spanning:
        sp_y = sp[0][1]
        band_left = sorted([it for it in left if prev_y <= it[0][1] < sp_y], key=lambda it: (it[0][1], it[0][0]))
        band_right = sorted([it for it in right if prev_y <= it[0][1] < sp_y], key=lambda it: (it[0][1], it[0][0]))
        ordered.extend(band_left)
        ordered.extend(band_right)
        ordered.append(sp)
        prev_y = sp[0][3]

    tail_left = sorted([it for it in left if it[0][1] >= prev_y], key=lambda it: (it[0][1], it[0][0]))
    tail_right = sorted([it for it in right if it[0][1] >= prev_y], key=lambda it: (it[0][1], it[0][0]))
    ordered.extend(tail_left)
    ordered.extend(tail_right)
    return ordered


_PAGE_NUM_RE = re.compile(
    r"^(?:"
    r"\d{1,4}"
    r"|[-–—]\s*\d{1,4}\s*[-–—]"
    r"|(?:page|p\.?)\s*\d{1,4}(?:\s*(?:of|/)\s*\d{1,4})?"
    r"|第\s*\d{1,4}\s*頁(?:\s*[（(]\s*共\s*\d{1,4}\s*頁\s*[）)])?"
    r"|\d{1,4}\s*/\s*\d{1,4}"
    r")$",
    re.IGNORECASE,
)

_CHAPTER_PREFIX_RE = re.compile(
    r"^(?:"
    r"第\s*[一二三四五六七八九十百千萬零〇\d]+\s*[章節篇回部講課]\s*[：:|｜·•\-–—]?\s*"
    r"|(?:chapter|ch\.?|part|section)\s+[ivxlcdm\d]+\s*[:|·•\-–—]?\s*"
    r")",
    re.IGNORECASE,
)

_PAGE_TAGGED_HEADER_LEAD_RE = re.compile(r"^\d{1,4}\s*[|｜/·•—–]\s*\S.+$")
_PAGE_TAGGED_HEADER_TRAIL_RE = re.compile(r"^.*\S\s*[|｜/·•—–]\s*\d{1,4}$")
_CHAPTER_WITH_TRAIL_PAGE_RE = re.compile(
    r"^第\s*[一二三四五六七八九十百千萬零〇\d]+\s*[章節篇回部講課]\s*.+\s+\d{1,4}$"
)
_NUMBERED_SECTION_RE = re.compile(r"^\d{1,3}(?:\.\d+)*[.、)]\s+\S")


def _strip_md_decor(line: str) -> str:
    """Strip leading Markdown heading markers and emphasis wrappers from a single line."""
    s = re.sub(r"^#{1,6}\s+", "", line.strip())
    s = re.sub(r"^[*_`]+|[*_`]+$", "", s).strip()
    return s


def _is_page_tagged_header(line: str) -> bool:
    """Return True if line is a standalone page number or a running header carrying a page number."""
    plain = _strip_md_decor(line)
    if not plain or len(plain) > 70:
        return False
    if plain[-1] in "。！？":
        return False
    if _PAGE_NUM_RE.match(plain):
        return True
    if _PAGE_TAGGED_HEADER_LEAD_RE.match(plain) or _PAGE_TAGGED_HEADER_TRAIL_RE.match(plain):
        return True
    if _CHAPTER_WITH_TRAIL_PAGE_RE.match(plain):
        return True
    return False


def _running_header_sigs(line: str) -> tuple[str, str]:
    """Return (full_sig, base_sig) canonical signatures for running header/footer matching."""
    plain = _strip_md_decor(line)
    if not plain:
        return "", ""
    core = re.sub(r"^\d{1,4}\s*[|｜/·•\-–—]\s*", "", plain)
    core = re.sub(r"\s*[|｜/·•\-–—]\s*\d{1,4}$", "", core)
    if _CHAPTER_WITH_TRAIL_PAGE_RE.match(core):
        core = re.sub(r"\s+\d{1,4}$", "", core)
    full_sig = re.sub(r"[\s|｜·•\-–—]+", "", core)
    no_chap = _CHAPTER_PREFIX_RE.sub("", core).strip()
    base_sig = re.sub(r"[\s|｜·•\-–—]+", "", no_chap)
    return full_sig, base_sig


def _strip_headers_footers(
    pages_items: list[list[tuple[tuple[float, float, float, float], str]]],
    page_heights: list[float],
) -> list[list[tuple[tuple[float, float, float, float], str]]]:
    """Remove isolated page numbers and repeated running headers/footers across pages."""
    if not pages_items:
        return pages_items

    def _sigs(text: str) -> set[str]:
        out: set[str] = set()
        num_sig = re.sub(r"\d+", "#", text.strip())
        if num_sig:
            out.add(num_sig)
        full_sig, base_sig = _running_header_sigs(text)
        if len(full_sig) >= 3:
            out.add(full_sig)
        if len(base_sig) >= 3:
            out.add(base_sig)
        return out

    top_counts: dict[str, int] = {}
    bot_counts: dict[str, int] = {}
    confirmed_top: set[str] = set()
    confirmed_bot: set[str] = set()
    num_pages = len(pages_items)

    if num_pages >= 2:
        for items, h in zip(pages_items, page_heights):
            if h <= 0:
                continue
            seen_top: set[str] = set()
            seen_bot: set[str] = set()
            for bbox, txt in items:
                clean = txt.strip()
                if not clean or len(clean) > 100:
                    continue
                if bbox[3] <= h * 0.13:
                    sigs = _sigs(clean)
                    seen_top.update(sigs)
                    if _is_page_tagged_header(clean):
                        confirmed_top.update(sigs)
                elif bbox[1] >= h * 0.87:
                    sigs = _sigs(clean)
                    seen_bot.update(sigs)
                    if _is_page_tagged_header(clean):
                        confirmed_bot.update(sigs)
            for s in seen_top:
                top_counts[s] = top_counts.get(s, 0) + 1
            for s in seen_bot:
                bot_counts[s] = bot_counts.get(s, 0) + 1

    min_repeat = max(2, num_pages // 3)
    repeated_top = confirmed_top | {s for s, c in top_counts.items() if c >= min_repeat}
    repeated_bot = confirmed_bot | {s for s, c in bot_counts.items() if c >= min_repeat}

    cleaned_pages: list[list[tuple[tuple[float, float, float, float], str]]] = []
    for items, h in zip(pages_items, page_heights):
        kept: list[tuple[tuple[float, float, float, float], str]] = []
        for bbox, txt in items:
            clean = txt.strip()
            if h > 0:
                in_top = bbox[3] <= h * 0.13
                in_bot = bbox[1] >= h * 0.87
                if (in_top or in_bot) and _is_page_tagged_header(clean):
                    continue
                if in_top and (_sigs(clean) & repeated_top):
                    continue
                if in_bot and (_sigs(clean) & repeated_bot):
                    continue
            kept.append((bbox, txt))
        cleaned_pages.append(kept)
    return cleaned_pages


_TERMINAL_PUNCT = set("。！？；：.!?;:")


def _classify_line_break(
    prev_bbox: tuple[float, float, float, float],
    curr_bbox: tuple[float, float, float, float],
    prev_text: str,
    left_margin: float,
    right_margin: float,
    content_width: float,
    body_size: float,
    normal_gap: float,
) -> str:
    """Classify the break between two consecutive lines as 'paragraph', 'hard', or 'wrap'."""
    gap = curr_bbox[1] - prev_bbox[3]
    indented_start = (
        (curr_bbox[0] - left_margin) > body_size * 1.2
        and (prev_bbox[0] - left_margin) <= body_size * 0.6
    )
    if gap > max(normal_gap * 1.6, body_size * 0.55) or indented_start:
        return "paragraph"

    short_prev_line = (right_margin - prev_bbox[2]) > max(body_size * 1.8, content_width * 0.12)
    ends_terminal = (
        bool(prev_text)
        and prev_text[-1] in _TERMINAL_PUNCT
        and (right_margin - prev_bbox[2]) > body_size * 0.6
    )
    if short_prev_line or ends_terminal:
        return "hard"

    return "wrap"


def _extract_quote_bars(
    drawings: list[dict],
    body_size: float,
    table_rects: list[tuple[float, float, float, float]],
    page_height: float = 0.0,
) -> list[tuple[float, float, float, float]]:
    """Extract thin vertical bars from page drawings that likely mark blockquotes."""
    bars: list[tuple[float, float, float, float]] = []
    max_w = max(6.0, body_size * 0.45)
    min_h = max(10.0, body_size * 0.9)
    for d in drawings:
        rect = d.get("rect")
        if rect is None:
            continue
        if isinstance(rect, (tuple, list)) and len(rect) == 4:
            bx0, by0, bx1, by1 = float(rect[0]), float(rect[1]), float(rect[2]), float(rect[3])
        else:
            bx0, by0, bx1, by1 = float(rect.x0), float(rect.y0), float(rect.x1), float(rect.y1)
        w = bx1 - bx0
        h = by1 - by0
        if not (0.0 <= w <= max_w and h >= min_h):
            continue
        if page_height > 0.0 and h >= page_height * 0.85:
            continue
        cx = (bx0 + bx1) / 2.0
        cy = (by0 + by1) / 2.0
        if any(tx0 - 2.0 <= cx <= tx1 + 2.0 and ty0 - 2.0 <= cy <= ty1 + 2.0 for tx0, ty0, tx1, ty1 in table_rects):
            continue
        bars.append((bx0, by0, bx1, by1))
    return bars


def _has_left_quote_bar(
    line_bbox: tuple[float, float, float, float],
    quote_bars: list[tuple[float, float, float, float]],
    body_size: float,
) -> bool:
    """Return True if a vertical quote bar sits immediately to the left of line_bbox."""
    if not quote_bars:
        return False
    lx0, ly0, _lx1, ly1 = line_bbox
    lh = max(1.0, ly1 - ly0)
    max_dist = body_size * 2.5
    for bx0, by0, bx1, by1 in quote_bars:
        if bx0 > lx0:
            continue
        if -2.0 <= (lx0 - bx1) <= max_dist:
            overlap = min(ly1, by1) - max(ly0, by0)
            if overlap >= lh * 0.4:
                return True
    return False


_QUOTE_WRAP_PAIRS = (
    ("「", "」"),
    ("『", "』"),
    ("“", "”"),
    ('"', '"'),
    ("‘", "’"),
)


def _is_sustained_quote_block(
    line_bboxes: list[tuple[float, float, float, float]],
    line_texts: list[str],
    left_margin: float,
    content_width: float,
    body_size: float,
) -> bool:
    """Detect whether a block of body lines is an indented blockquote."""
    if not line_bboxes or len(line_bboxes) != len(line_texts):
        return False
    min_indent = body_size * 1.2
    max_indent = min(body_size * 6.0, content_width * 0.25) if content_width > 0 else body_size * 6.0
    if max_indent <= min_indent:
        return False
    for bbox in line_bboxes:
        indent = bbox[0] - left_margin
        if indent < min_indent or indent > max_indent:
            return False
    if len(line_bboxes) >= 2:
        x0s = [b[0] for b in line_bboxes]
        return (max(x0s) - min(x0s)) <= body_size * 0.8
    txt = line_texts[0].strip()
    return any(txt.startswith(o) and txt.endswith(c) and len(txt) >= 2 for o, c in _QUOTE_WRAP_PAIRS)


def _format_blockquote(text: str) -> str:
    """Prefix each line of a block with Markdown blockquote markers."""
    out_lines: list[str] = []
    for line in text.splitlines():
        stripped = line.rstrip()
        out_lines.append(f"> {stripped}" if stripped else ">")
    return "\n".join(out_lines)


def _transform_src_rect_to_display(
    rect: fitz.Rect,
    src_rect: fitz.Rect,
    rotation: int,
    crop_margins: tuple[float, float, float, float],
) -> fitz.Rect:
    """Map a rect from source page display coordinates to rotated & cropped display coordinates."""
    rx0 = rect.x0 - src_rect.x0
    ry0 = rect.y0 - src_rect.y0
    rx1 = rect.x1 - src_rect.x0
    ry1 = rect.y1 - src_rect.y0
    w, h = src_rect.width, src_rect.height
    rot = rotation % 360
    if rot == 90:
        dx0, dy0, dx1, dy1 = h - ry1, rx0, h - ry0, rx1
    elif rot == 180:
        dx0, dy0, dx1, dy1 = w - rx1, h - ry1, w - rx0, h - ry0
    elif rot == 270:
        dx0, dy0, dx1, dy1 = ry0, w - rx1, ry1, w - rx0
    else:
        dx0, dy0, dx1, dy1 = rx0, ry0, rx1, ry1
    l, t, _r, _b = crop_margins
    return fitz.Rect(dx0 - l, dy0 - t, dx1 - l, dy1 - t)


def find_tessdata_dir() -> str | None:
    """Locate Tesseract tessdata directory via env vars, PyInstaller bundle, PyMuPDF, or common paths."""
    candidates: list[Path] = []
    env_td = os.environ.get("TESSDATA_PREFIX")
    if env_td:
        candidates.append(Path(env_td))
        candidates.append(Path(env_td) / "tessdata")
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / "tessdata")
    candidates.append(Path(sys.executable).resolve().parent / "tessdata")
    for cand in candidates:
        if cand.is_dir() and any(cand.glob("*.traineddata")):
            return str(cand)
    try:
        td = fitz.get_tessdata()
        if td and Path(td).is_dir():
            return td
    except Exception:
        pass
    system_candidates = [
        Path("/run/current-system/sw/share/tessdata"),
        Path("/usr/share/tesseract-ocr/5/tessdata"),
        Path("/usr/share/tesseract-ocr/4.00/tessdata"),
        Path("/usr/share/tesseract-ocr/tessdata"),
        Path("/usr/share/tessdata"),
        Path("/opt/homebrew/share/tessdata"),
        Path("/usr/local/share/tessdata"),
        Path("C:/Program Files/Tesseract-OCR/tessdata"),
        Path("C:/Program Files (x86)/Tesseract-OCR/tessdata"),
    ]
    for cand in system_candidates:
        if cand.is_dir() and any(cand.glob("*.traineddata")):
            return str(cand)
    return None


def list_tess_languages(tessdata_dir: str | None) -> list[str]:
    """Return available Tesseract language codes in tessdata_dir."""
    if not tessdata_dir:
        return []
    p = Path(tessdata_dir)
    if not p.is_dir():
        return []
    return sorted(f.stem for f in p.glob("*.traineddata") if f.stem != "osd")


def _preprocess_ocr_pixmap(pix: fitz.Pixmap) -> fitz.Pixmap:
    """Ensure RGB colorspace (required by PyMuPDF pdfocr_tobytes) and mildly enhance contrast."""
    rgb = fitz.Pixmap(fitz.csRGB, pix) if pix.colorspace != fitz.csRGB or pix.alpha else fitz.Pixmap(pix)
    rgb.gamma_with(1.15)
    return rgb


def _crop_pixmap(pix: fitz.Pixmap, x0: int, y0: int, x1: int, y1: int) -> fitz.Pixmap:
    """Crop a Pixmap to integer pixel bounds [x0, x1) x [y0, y1) and reset origin to (0, 0)."""
    sub = fitz.Pixmap(pix.colorspace, fitz.IRect(x0, y0, x1, y1), pix.alpha)
    sub.copy(pix, fitz.IRect(x0, y0, x1, y1))
    sub.set_origin(0, 0)
    return sub


class OcrWorker(QThread):
    """Background worker that runs PyMuPDF Tesseract OCR on rendered page PNGs."""

    progress = Signal(int, int, str)
    page_done = Signal(int, bytes)
    finished_ok = Signal(int)
    failed = Signal(str)

    def __init__(
        self,
        tasks: list[tuple[int, bytes, float, float]],
        language: str,
        tessdata: str | None,
    ):
        super().__init__()
        self.tasks = tasks
        self.language = language
        self.tessdata = tessdata

    def _ocr_single_region(
        self,
        pix: fitz.Pixmap,
        dest_page: fitz.Page,
        dest_rect: fitz.Rect,
    ) -> None:
        raw_pdf = pix.pdfocr_tobytes(
            compress=True,
            language=self.language,
            tessdata=self.tessdata,
        )
        ocr_doc = fitz.open("pdf", raw_pdf)
        try:
            dest_page.show_pdf_page(dest_rect, ocr_doc, 0)
        finally:
            ocr_doc.close()

    def run(self) -> None:
        total = len(self.tasks)
        done = 0
        try:
            for page_idx, png_bytes, target_w, target_h in self.tasks:
                if self.isInterruptionRequested():
                    break
                self.progress.emit(done, total, f"正在辨識第 {page_idx + 1} 頁...")
                pix = _preprocess_ocr_pixmap(fitz.Pixmap(png_bytes))
                norm_doc = fitz.open()
                new_page = norm_doc.new_page(width=target_w, height=target_h)

                # Split landscape 2-page book spreads so Tesseract OCRs each page cleanly.
                if target_w > target_h * 1.1 and pix.width >= 4:
                    mid_px = pix.width // 2
                    left_pix = _crop_pixmap(pix, 0, 0, mid_px, pix.height)
                    right_pix = _crop_pixmap(pix, mid_px, 0, pix.width, pix.height)
                    self._ocr_single_region(
                        left_pix, new_page, fitz.Rect(0.0, 0.0, target_w * 0.5, target_h)
                    )
                    self._ocr_single_region(
                        right_pix, new_page, fitz.Rect(target_w * 0.5, 0.0, target_w, target_h)
                    )
                else:
                    self._ocr_single_region(pix, new_page, new_page.rect)

                norm_bytes = norm_doc.tobytes(garbage=3, deflate=True)
                norm_doc.close()
                self.page_done.emit(page_idx, norm_bytes)
                done += 1
                self.progress.emit(done, total, f"已完成第 {page_idx + 1} 頁")
            self.finished_ok.emit(done)
        except Exception as exc:
            self.failed.emit(str(exc))


_VISION_MD_PROMPT = (
    "請將圖片中的書籍／文件頁面精確轉寫為繁體中文 Markdown。\n"
    "規則：\n"
    "1. 僅輸出正文與內文標題的 Markdown，不要加上 ```markdown 圍欄或任何多餘解說。\n"
    "2. 嚴格忽略頁面最上方與最下方的頁眉、頁尾、頁碼、分隔線與掃描邊緣雜訊（例如書名、章名、「第四章｜……」、含「|」或數字的頁眉列，皆完全不要輸出）。\n"
    "3. 嚴禁將一般正文段落或跨頁延續的第一段加上 `#`／`##`／`###` 標題符號；若本頁沒有任何內文標題，請直接輸出純正文段落。\n"
    "4. 僅對真正的內文標題使用固定層級：篇名／主標題用 `## `，帶編號小節（如 `1. 引言`、`2. ...`）一律用 `### ` 並務必保留原本編號，子小節用 `#### `。\n"
    "5. 合理合併同一段落內的視覺換行，保留原本分段；頁首接續上一頁未完句子的文字，直接照原字輸出為一般段落。\n"
    "6. 保留註腳編號並統一以 `[80]` 格式標示，中文語境下統一使用全形括號 `（）` 與繁體標點符號。\n"
    "7. 經文出處與章節數字務必逐字精確辨識：中文書卷章數（如「一、二、三、十、廿、卅、四十」）與緊接的阿拉伯數字節數不可混寫，亦須仔細區分相近筆畫的漢字與全半形標點（如「；」與「：」）。"
)


_VISION_SENTENCE_END_CHARS = set("。！？.!?")
_VISION_CLOSING_CHARS = set("」』”’\"')）】》〉")
_VISION_CONT_START_CHARS = set("，、；：。！？）」』”,.;:)")
_VISION_HR_RE = re.compile(r"^\s*(?:[-*_]\s*){3,}$")
_TOP_NUMBERED_HEADING_RE = re.compile(r"^\d{1,3}(?:\.(?!\d)|[、)])\s*\S")
_SUB_NUMBERED_HEADING_RE = re.compile(r"^\d{1,3}\.\d+(?:\.\d+)*\.?\s+\S")


def _is_fake_heading_text(text: str) -> bool:
    """Return True if a Markdown heading's text is actually a body paragraph."""
    plain = re.sub(r"[*_`]+", "", text).strip()
    if not plain:
        return True
    if "。" in plain:
        return True
    if plain[-1] in "，、；,;":
        return True
    if re.search(r"[！？!?]\s*[^」』”’\"')）】》〉\s]", plain):
        return True
    if plain.count("，") >= 2 or (any(ch in plain for ch in "，；") and len(plain) > 25):
        return True
    if re.search(r"[a-z]{3,}\.\s+[A-Z]", plain) and len(plain) > 40:
        return True
    cjk_count = sum(1 for ch in plain if _is_cjk_ideograph(ch))
    non_space = sum(1 for ch in plain if not ch.isspace())
    if non_space > 0 and (cjk_count / non_space) >= 0.3:
        return len(plain) > 45
    return len(plain) > 100


def _is_running_header_candidate(line: str) -> bool:
    """Return True if a top/bottom line could be a book running header or footer."""
    stripped = line.strip()
    if not stripped:
        return False
    if stripped.startswith(("- ", "* ", "+ ", "> ", "|", "```")):
        return False
    plain = _strip_md_decor(stripped)
    if not plain or len(plain) > 65:
        return False
    if plain[-1] in "。！？，、；,;":
        return False
    if "。" in plain or _ends_complete_sentence(plain, allow_colon=False):
        return False
    if _NUMBERED_SECTION_RE.match(plain):
        return False
    return True


def _is_markdown_block_line(line: str) -> bool:
    """Return True if line begins a structural Markdown block (heading, list, quote, table, code)."""
    s = line.lstrip()
    if not s:
        return False
    return s.startswith(("#", "- ", "* ", "+ ", "> ", "|", "```")) or bool(
        _NUMBERED_SECTION_RE.match(s)
    )


def _ends_complete_sentence(line: str, allow_colon: bool = True) -> bool:
    """Return True if a body line ends with sentence-ending punctuation (ignoring trailing quotes/footnotes)."""
    s = line.strip()
    if not s:
        return True
    # Strip trailing footnote markers like [87], ^87, ^87^
    s = re.sub(r"(?:\s*(?:\[\d{1,3}\]|\^\d{1,3}\^?))+$", "", s).strip()
    if not s:
        return True
    if allow_colon and s[-1] in "：:":
        return True
    if s[-1] in _VISION_SENTENCE_END_CHARS:
        return True
    # Check character immediately before trailing closing quotes (e.g. 「……。」)
    trimmed = s.rstrip("」』”’\"'")
    if trimmed and trimmed != s and trimmed[-1] in _VISION_SENTENCE_END_CHARS:
        return True
    return False


def _clean_vision_markdown_chunk(chunk: str) -> str:
    """Clean a single Vision Markdown page chunk (code fences, page numbers, fake headings, footnotes)."""
    text = chunk.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        return ""
    # Unwrap outer ```markdown ... ``` fence if model added one
    fence_m = re.match(r"^```(?:markdown|md)?\s*\n(.*?)\n```\s*$", text, re.DOTALL | re.IGNORECASE)
    if fence_m:
        text = fence_m.group(1).strip()

    lines = [ln.rstrip() for ln in text.splitlines()]

    # Drop leading/trailing blank lines, horizontal rules, and standalone page numbers
    while lines and (
        not lines[0].strip()
        or _VISION_HR_RE.match(lines[0])
        or _PAGE_NUM_RE.match(_strip_md_decor(lines[0]))
    ):
        lines.pop(0)
    while lines and (
        not lines[-1].strip()
        or _VISION_HR_RE.match(lines[-1])
        or _PAGE_NUM_RE.match(_strip_md_decor(lines[-1]))
    ):
        lines.pop()

    out_lines: list[str] = []
    in_code = False
    for ln in lines:
        stripped = ln.strip()
        if stripped.startswith("```"):
            in_code = not in_code
            out_lines.append(ln)
            continue
        if in_code:
            out_lines.append(ln)
            continue
        # Fix common double-period typo after closing CJK quote (e.g. 「……。」。 -> 「……。」)
        ln = re.sub(r"([。！？][」』”])。", r"\1", ln)
        # Normalize bare caret footnotes (e.g. 。^80 -> 。[80]) while leaving ^80^ intact
        ln = re.sub(
            r"(?<=[。！？，；：）」』”\u4e00-\u9fff])\s*\^(\d{1,3})\b(?!\^)",
            r"[\1]",
            ln,
        )
        # Demote fake headings that are actually body paragraphs
        hm = re.match(r"^(#{1,6})\s+(.+)$", stripped)
        if hm and _is_fake_heading_text(hm.group(2)):
            ln = hm.group(2).strip()
        out_lines.append(ln)

    cleaned = "\n".join(out_lines)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return cleaned


def _strip_vision_running_headers_footers(chunks: list[str]) -> list[str]:
    """Detect and strip running headers/footers across Vision Markdown page chunks."""
    if not chunks:
        return []

    split_chunks: list[list[str]] = [c.splitlines() for c in chunks]

    def _first_nonempty_idx(lines: list[str]) -> int | None:
        for idx, ln in enumerate(lines):
            if ln.strip():
                return idx
        return None

    def _last_nonempty_idx(lines: list[str]) -> int | None:
        for idx in range(len(lines) - 1, -1, -1):
            if lines[idx].strip():
                return idx
        return None

    def _next_nonempty_idx(lines: list[str], start: int) -> int | None:
        for idx in range(start + 1, len(lines)):
            if lines[idx].strip():
                return idx
        return None

    def _sig_set(line: str) -> set[str]:
        full_sig, base_sig = _running_header_sigs(line)
        s: set[str] = set()
        if len(full_sig) >= 2:
            s.add(full_sig)
        if len(base_sig) >= 3:
            s.add(base_sig)
        return s

    top_counts: dict[str, int] = {}
    bot_counts: dict[str, int] = {}
    confirmed_top: set[str] = set()
    confirmed_bot: set[str] = set()

    # Pass 1: gather repeated and page-number-tagged running headers/footers
    for lines in split_chunks:
        fi = _first_nonempty_idx(lines)
        if fi is not None:
            top_line = lines[fi]
            if _is_page_tagged_header(top_line):
                confirmed_top.update(_sig_set(top_line))
            elif _is_running_header_candidate(top_line):
                for s in _sig_set(top_line):
                    top_counts[s] = top_counts.get(s, 0) + 1
        li = _last_nonempty_idx(lines)
        if li is not None and li != fi:
            bot_line = lines[li]
            if _is_page_tagged_header(bot_line):
                confirmed_bot.update(_sig_set(bot_line))
            elif _is_running_header_candidate(bot_line):
                for s in _sig_set(bot_line):
                    bot_counts[s] = bot_counts.get(s, 0) + 1

    confirmed_top.update(s for s, c in top_counts.items() if c >= 2)
    confirmed_bot.update(s for s, c in bot_counts.items() if c >= 2)

    # Pass 2: detect running header sandwiched mid-sentence across a page break
    mid_sentence_strip: set[int] = set()
    for i in range(1, len(split_chunks)):
        prev_lines = split_chunks[i - 1]
        curr_lines = split_chunks[i]
        p_li = _last_nonempty_idx(prev_lines)
        c_fi = _first_nonempty_idx(curr_lines)
        if p_li is None or c_fi is None:
            continue
        prev_last = prev_lines[p_li].strip()
        if _is_markdown_block_line(prev_last) or _ends_complete_sentence(prev_last, allow_colon=True):
            continue
        top_line = curr_lines[c_fi].strip()
        c_ni = _next_nonempty_idx(curr_lines, c_fi)
        if c_ni is None:
            continue
        next_line = curr_lines[c_ni].strip()
        if _is_markdown_block_line(next_line):
            continue
        is_standalone_or_heading = top_line.startswith("#") or (c_ni - c_fi) >= 2
        if is_standalone_or_heading and (
            _is_page_tagged_header(top_line) or _is_running_header_candidate(top_line)
        ):
            mid_sentence_strip.add(i)
            confirmed_top.update(_sig_set(top_line))

    # Pass 3: strip confirmed headers/footers from each chunk
    cleaned_chunks: list[str] = []
    for idx, lines in enumerate(split_chunks):
        work = list(lines)
        stripped_once = False
        while work:
            fi = _first_nonempty_idx(work)
            if fi is None:
                work.clear()
                break
            top_line = work[fi]
            has_more = _next_nonempty_idx(work, fi) is not None
            is_match = (
                _is_page_tagged_header(top_line)
                or (idx in mid_sentence_strip and not stripped_once)
                or (_is_running_header_candidate(top_line) and bool(_sig_set(top_line) & confirmed_top))
            )
            if is_match and (has_more or _PAGE_NUM_RE.match(_strip_md_decor(top_line))):
                work = work[fi + 1 :]
                stripped_once = True
            else:
                break

        while work:
            li = _last_nonempty_idx(work)
            if li is None:
                work.clear()
                break
            bot_line = work[li]
            fi = _first_nonempty_idx(work)
            has_more = fi is not None and fi < li
            is_match = _is_page_tagged_header(bot_line) or (
                _is_running_header_candidate(bot_line) and bool(_sig_set(bot_line) & confirmed_bot)
            )
            if is_match and (has_more or _PAGE_NUM_RE.match(_strip_md_decor(bot_line))):
                work = work[:li]
            else:
                break

        chunk_text = re.sub(r"\n{3,}", "\n\n", "\n".join(work)).strip()
        if chunk_text:
            cleaned_chunks.append(chunk_text)
    return cleaned_chunks


def _normalize_vision_headings(md: str) -> str:
    """Normalize inconsistent heading levels produced independently across Vision pages."""
    lines = md.splitlines()
    headings: list[tuple[int, int, str]] = []  # (line_idx, level, text)
    in_code = False
    for idx, ln in enumerate(lines):
        s = ln.strip()
        if s.startswith("```"):
            in_code = not in_code
            continue
        if in_code:
            continue
        m = re.match(r"^(#{1,6})\s+(.+)$", s)
        if m:
            headings.append((idx, len(m.group(1)), m.group(2).strip()))

    if not headings:
        return md

    levels = [lvl for _idx, lvl, _txt in headings]
    top_num_positions = [
        pos for pos, (_idx, _lvl, txt) in enumerate(headings) if _TOP_NUMBERED_HEADING_RE.match(txt)
    ]

    if len(top_num_positions) >= 2:
        first_num_pos = top_num_positions[0]
        preceding_unnumbered = [
            pos for pos in range(first_num_pos) if not _TOP_NUMBERED_HEADING_RE.match(headings[pos][2])
        ]
        if preceding_unnumbered:
            target_num_level = 3
            min_pre_lvl = min(levels[pos] for pos in preceding_unnumbered)
            for pos in preceding_unnumbered:
                if levels[pos] == min_pre_lvl:
                    levels[pos] = 2
        else:
            freq: dict[int, int] = {}
            for pos in top_num_positions:
                freq[levels[pos]] = freq.get(levels[pos], 0) + 1
            target_num_level = max(freq.items(), key=lambda kv: (kv[1], -kv[0]))[0]
            if target_num_level > 3:
                target_num_level = 3

        for pos in top_num_positions:
            levels[pos] = target_num_level
        for pos, (_idx, _lvl, txt) in enumerate(headings):
            if _SUB_NUMBERED_HEADING_RE.match(txt):
                levels[pos] = min(6, target_num_level + 1)

    # Shift up if every heading in the document is ### or deeper
    min_level = min(levels)
    if min_level > 2:
        shift = min_level - 2
        levels = [max(1, lvl - shift) for lvl in levels]

    # Prevent heading levels from jumping down more than 1 level at a time
    for pos in range(1, len(levels)):
        if levels[pos] > levels[pos - 1] + 1:
            levels[pos] = levels[pos - 1] + 1

    for (line_idx, _old_lvl, txt), new_lvl in zip(headings, levels):
        lines[line_idx] = f"{'#' * new_lvl} {txt}"

    return "\n".join(lines)


def _join_vision_markdown_chunks(chunks: list[str]) -> str:
    """Clean, strip running headers, merge split sentences across page breaks, and normalize headings."""
    cleaned = [_clean_vision_markdown_chunk(c) for c in chunks if c and c.strip()]
    cleaned = [c for c in cleaned if c]
    cleaned = _strip_vision_running_headers_footers(cleaned)
    if not cleaned:
        return ""

    out = [cleaned[0]]
    for nxt in cleaned[1:]:
        prev = out[-1]
        prev_lines = [ln for ln in prev.splitlines() if ln.strip()]
        nxt_lines = [ln for ln in nxt.splitlines() if ln.strip()]
        if not prev_lines or not nxt_lines:
            out.append(f"\n\n{nxt}")
            continue
        prev_last = prev_lines[-1].strip()
        nxt_first = nxt_lines[0].strip()

        prev_is_block = _is_markdown_block_line(prev_last)
        nxt_is_block = _is_markdown_block_line(nxt_first)
        nxt_starts_cont = bool(nxt_first) and nxt_first[0] in _VISION_CONT_START_CHARS
        prev_incomplete = not _ends_complete_sentence(prev_last, allow_colon=True)

        if not prev_is_block and not nxt_is_block and (prev_incomplete or nxt_starts_cont):
            if (
                prev.endswith("-")
                and len(prev) >= 2
                and prev[-2].isalpha()
                and ord(prev[-2]) < 128
                and nxt[0].islower()
            ):
                out[-1] = f"{prev[:-1]}{nxt}"
            else:
                sep = (
                    " "
                    if (
                        ord(prev[-1]) < 128
                        and ord(nxt[0]) < 128
                        and prev[-1].isalnum()
                        and nxt[0].isalnum()
                    )
                    else ""
                )
                out[-1] = f"{prev}{sep}{nxt}"
        else:
            out.append(f"\n\n{nxt}")

    joined = _normalize_vision_headings("".join(out))
    return joined.rstrip() + "\n"


def _parse_page_range_spec(spec: str, total_pages: int) -> list[int]:
    """Parse 1-based page range strings like '1-3, 5' into sorted unique 0-based indices."""
    indices: set[int] = set()
    for part in re.split(r"[,，\s]+", spec.strip()):
        if not part:
            continue
        if "-" in part:
            bounds = part.split("-", 1)
            if len(bounds) == 2 and bounds[0].isdigit() and bounds[1].isdigit():
                lo, hi = int(bounds[0]), int(bounds[1])
                if lo > hi:
                    lo, hi = hi, lo
                for p in range(max(1, lo), min(total_pages, hi) + 1):
                    indices.add(p - 1)
        elif part.isdigit():
            p = int(part)
            if 1 <= p <= total_pages:
                indices.add(p - 1)
    return sorted(indices)


_MIXED_BIBLE_REF_RE = re.compile(
    r"[（(]([\u4e00-\u9fff]{1,3}[一二三四五六七八九十廿卅百]+\s*\d+(?:[-~–—、,，]\s*\d+)*)[）)]"
)
_PURE_ZH_BIBLE_REF_RE = re.compile(
    r"[（(]([創出利民申書士得撒王代拉尼斯伯詩箴傳歌賽耶哀結但何珥摩俄拿彌鴻哈番該亞瑪太可路約徒羅林加弗腓西帖提多門來雅彼猶啟][一二三四五六七八九十廿卅百]{2,})[）)]"
)


def _find_suspicious_bible_refs(md_text: str) -> list[str]:
    """Flag pure-Chinese-numeral Bible citations when the document uses mixed chapter+Arabic-verse style."""
    if not md_text or not _MIXED_BIBLE_REF_RE.search(md_text):
        return []
    seen: set[str] = set()
    hits: list[str] = []
    for m in _PURE_ZH_BIBLE_REF_RE.finditer(md_text):
        ref = m.group(1)
        if ref not in seen:
            seen.add(ref)
            hits.append(f"（{ref}）")
    return hits


def _describe_ollama_model(model_name: str) -> str:
    """Return a concise Traditional Chinese usage hint for common local Vision models."""
    low = model_name.strip().lower()
    if "qwen3-vl:8b-instruct" in low or "qwen3vl:8b-instruct" in low:
        return "建議首選：繁中書籍、版面符號、上標註腳與標點最細膩；若含經文數字，建議配合匯出後提示複核。"
    if "qwen3-vl:4b-instruct" in low or "qwen3vl:4b-instruct" in low:
        return "輕量快速版：比 8b 快約 25%，偶有極少數錯字或簡體字，適合快速轉寫。"
    if "qwen3-vl" in low and "instruct" not in low:
        return "警告：預設 qwen3-vl 為 thinking 模型，會耗盡輸出額度而回傳空白，請改用 -instruct 版本（如 qwen3-vl:8b-instruct）。"
    if "qwen2.5vl:7b" in low or "qwen2.5-vl:7b" in low:
        return "穩定備選：繁中書籍與經文數字準確率高。"
    if "qwen2.5vl:3b" in low or "qwen2.5-vl:3b" in low:
        return "輕量版：速度較快，但長篇繁中書籍偶爾會漏段或誤判清單，不建議用於精確轉寫。"
    if "glm-ocr" in low or "deepseek-ocr" in low:
        return "極速 OCR 草稿模型：速度約快 2.5 倍，但繁體中文易錯字或混入簡體字，不建議用於精確轉寫。"
    if "gemma4" in low:
        return "通用多模態模型：較適合一般問答，繁中書籍 OCR 容易改字，不建議用於精確轉寫。"
    if "minicpm" in low:
        return "輕量邊緣模型：省資源且 OCR 不錯，但長篇繁中排版穩定度略遜於 Qwen3-VL。"
    return "提示：繁體中文書籍／文件建議優先使用 qwen3-vl:8b-instruct（必須選 -instruct 版本）。"


def _ollama_base_url() -> str:
    """Return the local Ollama base URL from OLLAMA_HOST or default localhost."""
    host = os.environ.get("OLLAMA_HOST", "").strip().rstrip("/")
    if not host:
        return "http://127.0.0.1:11434"
    if not host.startswith(("http://", "https://")):
        return f"http://{host}"
    return host


def _list_ollama_models(base_url: str | None = None, timeout_sec: int = 3) -> list[str]:
    """Query local Ollama /api/tags and return installed model names."""
    url = f"{(base_url or _ollama_base_url()).rstrip('/')}/api/tags"
    try:
        with urllib.request.urlopen(url, timeout=timeout_sec) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return [str(m.get("name", "")).strip() for m in data.get("models", []) if m.get("name")]
    except Exception:
        return []


def _preprocess_vision_qimage(qimg: QImage, pad_px: int = 12, dark_thresh: int = 200) -> QImage:
    """Convert a page QImage to grayscale and trim empty margins or scanner borders (two-pass inner band)."""
    if qimg.isNull() or qimg.width() <= 8 or qimg.height() <= 8:
        return qimg
    gray = qimg.convertToFormat(QImage.Format.Format_Grayscale8)
    w, h = gray.width(), gray.height()
    bpl = gray.bytesPerLine()
    raw = gray.constBits()
    buf = bytes(raw) if not isinstance(raw, (bytes, bytearray, memoryview)) else raw

    # Pass 1: crop top/bottom using the central 60% horizontal band to ignore left/right scanner shadows.
    ix0, ix1 = int(w * 0.20), int(w * 0.80)
    iw = max(1, ix1 - ix0)

    def row_has_text(y: int) -> bool:
        off = y * bpl
        dark = 0
        for x in range(ix0, ix1):
            if buf[off + x] < dark_thresh:
                dark += 1
        return dark >= max(4, int(iw * 0.008)) and dark <= iw * 0.65

    top = 0
    while top < h - 1 and not row_has_text(top):
        top += 1
    bottom = h - 1
    while bottom > top and not row_has_text(bottom):
        bottom -= 1

    # Pass 2: crop left/right using the inner vertical band [top..bottom] to ignore top/bottom scanner shadows.
    rows = max(1, (bottom - top + 1 + 1) // 2)

    def col_has_text(x: int) -> bool:
        dark = 0
        for y in range(top, bottom + 1, 2):
            if buf[y * bpl + x] < dark_thresh:
                dark += 1
        return dark >= max(4, int(rows * 0.008)) and dark <= rows * 0.65

    left = 0
    while left < w - 1 and not col_has_text(left):
        left += 1
    right = w - 1
    while right > left and not col_has_text(right):
        right -= 1

    if right <= left or bottom <= top:
        return gray
    x0 = max(0, left - pad_px)
    y0 = max(0, top - pad_px)
    x1 = min(w, right + 1 + pad_px)
    y1 = min(h, bottom + 1 + pad_px)
    return gray.copy(x0, y0, x1 - x0, y1 - y0)


def _is_blank_vision_qimage(qimg: QImage, dark_thresh: int = 180) -> bool:
    """Return True if a page/half-page contains only empty paper or outer scanner borders."""
    if qimg.isNull() or qimg.width() <= 8 or qimg.height() <= 8:
        return True
    gray = qimg.convertToFormat(QImage.Format.Format_Grayscale8)
    w, h = gray.width(), gray.height()
    bpl = gray.bytesPerLine()
    raw = gray.constBits()
    buf = bytes(raw) if not isinstance(raw, (bytes, bytearray, memoryview)) else raw

    x0 = int(w * 0.22)
    x1 = int(w * 0.78)
    y0 = int(h * 0.06)
    y1 = int(h * 0.94)
    if x1 <= x0 or y1 <= y0:
        return False

    dark = 0
    total = 0
    for y in range(y0, y1, 2):
        off = y * bpl
        for x in range(x0, x1, 2):
            total += 1
            if buf[off + x] < dark_thresh:
                dark += 1
    if total == 0:
        return True
    return (dark / total) < 0.001


def _has_repetition_loop(text: str, window: int = 40, min_repeats: int = 6) -> bool:
    """Return True if the tail of text is stuck repeating the same phrase."""
    if len(text) < window * min_repeats:
        return False
    tail = text[-window:]
    if not tail.strip():
        return False
    return text.endswith(tail * min_repeats)


def _call_vision_markdown(
    img_bytes: bytes,
    model: str,
    base_url: str | None = None,
    timeout_sec: int = 600,
    on_progress=None,
    should_stop=None,
) -> str:
    """Send a page image to local Ollama /api/chat (streaming) and return Markdown."""
    b64_img = base64.b64encode(img_bytes).decode("ascii")
    url = f"{(base_url or _ollama_base_url()).rstrip('/')}/api/chat"
    payload = {
        "model": model,
        "stream": True,
        "think": False,
        "keep_alive": "15m",
        "options": {"temperature": 0.0, "num_ctx": 4096},
        "messages": [
            {"role": "system", "content": _VISION_MD_PROMPT},
            {"role": "user", "content": "請從圖片正文的第一行開始完整轉寫（包括任何小節標題上方的延續段落），不要遺漏任何文字。", "images": [b64_img]},
        ],
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    parts: list[str] = []
    char_count = 0
    last_reported = 0
    with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
        for raw_line in resp:
            if should_stop is not None and should_stop():
                break
            line = raw_line.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            data = json.loads(line)
            msg = data.get("message")
            if isinstance(msg, dict):
                chunk = str(msg.get("content", ""))
                if chunk:
                    parts.append(chunk)
                    char_count += len(chunk)
                    if on_progress is not None and char_count - last_reported >= 20:
                        on_progress(char_count)
                        last_reported = char_count
                    if char_count >= 240 and _has_repetition_loop("".join(parts[-16:])):
                        break
            if data.get("done"):
                break
    return "".join(parts).strip()


class AiVisionExportWorker(QThread):
    """Background worker that transcribes PDF pages to Markdown using local Ollama Vision."""

    progress = Signal(int, int, str)
    finished_md = Signal(str)
    failed = Signal(str)

    def __init__(
        self,
        page_images: list[tuple[int, str, bytes]],
        model: str,
        base_url: str,
        out_path: Path | None = None,
    ):
        super().__init__()
        self.page_images = page_images  # (page_idx, label, png_bytes)
        self.model = model
        self.base_url = base_url
        self.out_path = out_path
        self.completed_chunks = 0

    def run(self) -> None:
        total = len(self.page_images)
        chunks: list[str] = []
        try:
            for i, (_pno, label, png_bytes) in enumerate(self.page_images):
                if self.isInterruptionRequested():
                    return
                self.progress.emit(i, total, f"Ollama 正在辨識 {label}（{i + 1}/{total}）...")
                md = _call_vision_markdown(
                    png_bytes,
                    self.model,
                    self.base_url,
                    on_progress=lambda n, idx=i, lbl=label: self.progress.emit(
                        idx, total, f"Ollama 正在辨識 {lbl}（{idx + 1}/{total}，已生成 {n} 字）..."
                    ),
                    should_stop=self.isInterruptionRequested,
                )
                if self.isInterruptionRequested():
                    return
                if md:
                    chunks.append(md)
                    self.completed_chunks = len(chunks)
                    if self.out_path is not None:
                        self.out_path.write_text(
                            _join_vision_markdown_chunks(chunks), encoding="utf-8"
                        )
            self.progress.emit(total, total, "Ollama 辨識完成")
            result = _join_vision_markdown_chunks(chunks)
            self.finished_md.emit(result)
        except Exception as exc:
            self.failed.emit(str(exc))


def render_text_to_png_bytes(
    text: str,
    fontsize_pt: float,
    color_rgb: tuple[float, float, float],
    dpi: float = 300.0,
) -> tuple[bytes, float, float]:
    """Render arbitrary Unicode text to high-DPI transparent PNG bytes."""
    scale = dpi / 72.0
    font = QFont("Sans Serif")
    font.setPixelSize(max(1, round(fontsize_pt * scale)))
    metrics = QFontMetrics(font)
    lines = text.splitlines() or [""]
    line_height = metrics.height()
    width_px = max(1, max(metrics.horizontalAdvance(line) for line in lines) + 4)
    height_px = max(1, line_height * len(lines) + 4)

    img = QImage(width_px, height_px, QImage.Format.Format_RGBA8888)
    img.fill(Qt.GlobalColor.transparent)
    painter = QPainter(img)
    painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
    painter.setFont(font)
    r, g, b = (int(c * 255) for c in color_rgb)
    painter.setPen(QColor(r, g, b))
    for i, line in enumerate(lines):
        painter.drawText(2, 2 + metrics.ascent() + i * line_height, line)
    painter.end()

    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(buf, "PNG")
    return bytes(buf.data()), width_px / scale, height_px / scale


@dataclass
class PageState:
    """Tracks a single page in the working document (source origin, rotation, crop, and overlays)."""

    source_doc_idx: int
    source_page_idx: int
    rotation: int = 0
    crop_margins: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)
    items: list[dict] = field(default_factory=list)
    form_values: dict[int, object] = field(default_factory=dict)


def _widget_rect_to_disp(
    w_rect: fitz.Rect,
    src_rect: fitz.Rect,
    rotation: int,
    crop_margins: tuple[float, float, float, float],
) -> QRectF | None:
    """Map a PyMuPDF widget rect from source page coordinates to displayed page point coordinates."""
    W = src_rect.width
    H = src_rect.height
    rot = rotation % 360

    def _map_pt(x: float, y: float) -> tuple[float, float]:
        rx = x - src_rect.x0
        ry = y - src_rect.y0
        if rot == 90:
            return (H - ry, rx)
        if rot == 180:
            return (W - rx, H - ry)
        if rot == 270:
            return (ry, W - rx)
        return (rx, ry)

    pts = [
        _map_pt(w_rect.x0, w_rect.y0),
        _map_pt(w_rect.x1, w_rect.y1),
    ]
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    l, t, r, b = crop_margins
    disp_w = (H if rot in (90, 270) else W) - l - r
    disp_h = (W if rot in (90, 270) else H) - t - b
    dx0 = max(0.0, min(xs) - l)
    dy0 = max(0.0, min(ys) - t)
    dx1 = min(disp_w, max(xs) - l)
    dy1 = min(disp_h, max(ys) - t)
    if dx1 - dx0 < 2.0 or dy1 - dy0 < 2.0:
        return None
    return QRectF(dx0, dy0, dx1 - dx0, dy1 - dy0)


def _is_widget_checked(widget: fitz.Widget) -> bool:
    """Return whether a PDF checkbox or radio button widget is currently checked."""
    val = str(widget.field_value or "").strip()
    return bool(val) and val.lower() != "off"


class FormFieldItem(QGraphicsObject):
    """Interactive overlay for a native PDF AcroForm widget."""

    clicked = Signal(int, int)

    def __init__(
        self,
        page_idx: int,
        widget_idx: int,
        field_type: int,
        field_name: str,
        field_label: str,
        rect_sc: QRectF,
        current_value: object,
        is_modified: bool,
        fontsize_pt: float = 0.0,
        text_color: tuple[float, float, float] = (0.0, 0.0, 0.0),
        multiline: bool = False,
        highlight_mode: bool = False,
    ):
        super().__init__()
        self.page_idx = page_idx
        self.widget_idx = widget_idx
        self.field_type = field_type
        self.field_name = field_name
        self.field_label = field_label
        self._rect = rect_sc
        self.current_value = current_value
        self.is_modified = is_modified
        self.fontsize_pt = fontsize_pt
        self.text_color = text_color
        self.multiline = multiline
        self.highlight_mode = highlight_mode
        self._hovered = False
        self.setAcceptHoverEvents(True)
        self.setAcceptedMouseButtons(Qt.MouseButton.LeftButton)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        tip = field_label or field_name or "表單欄位"
        self.setToolTip(f"{tip}（點擊填寫）")

    def boundingRect(self) -> QRectF:
        return self._rect.adjusted(-2, -2, 2, 2)

    def set_value(self, value: object) -> None:
        self.current_value = value
        self.is_modified = True
        self.update()

    def set_highlight_mode(self, enabled: bool) -> None:
        if self.highlight_mode != enabled:
            self.highlight_mode = enabled
            self.update()

    def hoverEnterEvent(self, event) -> None:
        self._hovered = True
        self.update()
        super().hoverEnterEvent(event)

    def hoverLeaveEvent(self, event) -> None:
        self._hovered = False
        self.update()
        super().hoverLeaveEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            views = self.scene().views() if self.scene() else []
            place_mode = getattr(views[0], "place_mode", None) if views else None
            if place_mode in (None, "form"):
                self.clicked.emit(self.page_idx, self.widget_idx)
                event.accept()
                return
        super().mousePressEvent(event)

    def paint(self, painter: QPainter, option, widget=None) -> None:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        r = self._rect

        if self.is_modified:
            if self.field_type == fitz.PDF_WIDGET_TYPE_CHECKBOX:
                inner = r.adjusted(1.5, 1.5, -1.5, -1.5)
                painter.fillRect(inner, QColor(255, 255, 255, 240))
                if self.current_value:
                    pen = QPen(QColor(17, 24, 39), max(1.8, min(inner.width(), inner.height()) * 0.16))
                    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
                    painter.setPen(pen)
                    p1 = QPointF(inner.left() + inner.width() * 0.2, inner.top() + inner.height() * 0.55)
                    p2 = QPointF(inner.left() + inner.width() * 0.43, inner.top() + inner.height() * 0.78)
                    p3 = QPointF(inner.left() + inner.width() * 0.82, inner.top() + inner.height() * 0.24)
                    painter.drawPolyline(QPolygonF([p1, p2, p3]))
            elif self.field_type == fitz.PDF_WIDGET_TYPE_RADIOBUTTON:
                inner = r.adjusted(1.5, 1.5, -1.5, -1.5)
                painter.fillRect(inner, QColor(255, 255, 255, 240))
                d = min(inner.width(), inner.height()) * 0.82
                cx, cy = inner.center().x(), inner.center().y()
                painter.setPen(QPen(QColor(55, 65, 81), 1.4))
                painter.setBrush(QBrush(QColor(255, 255, 255)))
                painter.drawEllipse(QPointF(cx, cy), d / 2, d / 2)
                if self.current_value:
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.setBrush(QBrush(QColor(17, 24, 39)))
                    painter.drawEllipse(QPointF(cx, cy), d * 0.28, d * 0.28)
            else:
                painter.fillRect(r, QColor(255, 255, 255, 245))
                text = str(self.current_value or "")
                if text:
                    fs_pt = self.fontsize_pt if self.fontsize_pt and self.fontsize_pt > 0 else max(
                        8.0, min(14.0, (r.height() / RENDER_SCALE) * 0.68)
                    )
                    font = QFont()
                    font.setPointSizeF(fs_pt * RENDER_SCALE * 0.75)
                    painter.setFont(font)
                    col = self.text_color if len(self.text_color) == 3 else (0.0, 0.0, 0.0)
                    painter.setPen(QColor.fromRgbF(col[0], col[1], col[2]))
                    pad_rect = r.adjusted(3.0, 1.5, -3.0, -1.5)
                    if self.multiline:
                        painter.drawText(
                            pad_rect,
                            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap,
                            text,
                        )
                    else:
                        painter.drawText(
                            pad_rect,
                            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                            text,
                        )

        if self._hovered or self.highlight_mode:
            fill_alpha = 32 if self._hovered else 18
            border_alpha = 210 if self._hovered else 135
            painter.setBrush(QBrush(QColor(37, 99, 235, fill_alpha)))
            pen = QPen(
                QColor(37, 99, 235, border_alpha),
                1.6 if self._hovered else 1.1,
                Qt.PenStyle.SolidLine if self._hovered else Qt.PenStyle.DashLine,
            )
            painter.setPen(pen)
            painter.drawRoundedRect(r, 2.0, 2.0)


@dataclass
class PageLayoutInfo:
    """Scene layout geometry for a rendered page."""

    page_idx: int
    scene_rect: QRectF
    pdf_rect: fitz.Rect
    bg_item: QGraphicsPixmapItem | None = None
    rendered: bool = False


class SignStampItem(QGraphicsObject):
    """Draggable, proportionally resizable signature image stamp."""

    changed = Signal()

    def __init__(self, pixmap: QPixmap, width_sc: float, height_sc: float, sign_path: str, page_idx: int):
        super().__init__()
        self._pixmap = pixmap
        self._width = width_sc
        self._height = height_sc
        self._aspect = width_sc / height_sc if height_sc > 0 else 1.0
        self.sign_path = sign_path
        self.page_idx = page_idx
        self._resizing = False
        self._resize_start_pos = QPointF()
        self._resize_start_w = width_sc
        self.setFlags(
            QGraphicsItem.GraphicsItemFlag.ItemIsMovable
            | QGraphicsItem.GraphicsItemFlag.ItemIsSelectable
            | QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges
        )
        self.setAcceptHoverEvents(True)

    def set_fill_rgb(self, fill_rgb: tuple[float, float, float]) -> None:
        self.fill_rgb = fill_rgb
        self.update()

    def boundingRect(self) -> QRectF:
        pad = HANDLE_SIZE / 2.0 + 2.0
        return QRectF(-2.0, -2.0, self._width + pad + 2.0, self._height + pad + 2.0)

    def _handle_rect(self) -> QRectF:
        return QRectF(
            self._width - HANDLE_SIZE / 2.0,
            self._height - HANDLE_SIZE / 2.0,
            HANDLE_SIZE,
            HANDLE_SIZE,
        )

    def paint(self, painter: QPainter, option, widget=None) -> None:
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        painter.drawPixmap(QRectF(0.0, 0.0, self._width, self._height), self._pixmap, QRectF(self._pixmap.rect()))
        if self.isSelected():
            pen = QPen(QColor(37, 99, 235), SELECT_PEN_WIDTH, Qt.PenStyle.DashLine)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(QRectF(0.0, 0.0, self._width, self._height))
            painter.setPen(QPen(QColor(255, 255, 255), SELECT_PEN_WIDTH))
            painter.setBrush(QColor(37, 99, 235))
            painter.drawRect(self._handle_rect())

    def hoverMoveEvent(self, event) -> None:
        if self.isSelected() and self._handle_rect().contains(event.pos()):
            self.setCursor(Qt.CursorShape.SizeFDiagCursor)
        else:
            self.setCursor(Qt.CursorShape.SizeAllCursor)
        super().hoverMoveEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.isSelected() and self._handle_rect().contains(event.pos()):
            self._resizing = True
            self._resize_start_pos = event.scenePos()
            self._resize_start_w = self._width
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._resizing:
            dx = event.scenePos().x() - self._resize_start_pos.x()
            new_w = max(24.0, self._resize_start_w + dx)
            self.prepareGeometryChange()
            self._width = new_w
            self._height = new_w / self._aspect
            self.update()
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if self._resizing:
            self._resizing = False
            self.changed.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)
        self.changed.emit()


class TextStampItem(QGraphicsObject):
    """Draggable date or multi-line text stamp."""

    changed = Signal()
    editRequested = Signal(object)

    def __init__(
        self,
        text: str,
        fontsize_pt: float,
        color_rgb: tuple[float, float, float],
        page_idx: int,
        bg_rgb: tuple[float, float, float] | None = None,
        auto_bg: bool = False,
    ):
        super().__init__()
        self.text = text
        self.fontsize_pt = fontsize_pt
        self.color_rgb = color_rgb
        self.page_idx = page_idx
        self.bg_rgb = bg_rgb
        self.auto_bg = auto_bg
        self._rect = QRectF(0, 0, 100, 24)
        self._update_metrics()
        self.setFlags(
            QGraphicsItem.GraphicsItemFlag.ItemIsMovable
            | QGraphicsItem.GraphicsItemFlag.ItemIsSelectable
            | QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges
        )
        self.setCursor(Qt.CursorShape.SizeAllCursor)

    def _font(self) -> QFont:
        f = QFont("Helvetica" if self.text.isascii() else "Sans Serif")
        f.setPixelSize(max(1, round(self.fontsize_pt * RENDER_SCALE)))
        return f

    def _update_metrics(self) -> None:
        self.prepareGeometryChange()
        fm = QFontMetrics(self._font())
        lines = self.text.splitlines() or [" "]
        w = max(16.0, max(fm.horizontalAdvance(line) for line in lines) + 6.0)
        h = max(16.0, fm.height() * len(lines) + 4.0)
        self._rect = QRectF(0.0, 0.0, w, h)
        self.update()

    def set_properties(self, text: str, fontsize_pt: float, color_rgb: tuple[float, float, float]) -> None:
        self.text = text
        self.fontsize_pt = fontsize_pt
        self.color_rgb = color_rgb
        self._update_metrics()
        self.changed.emit()

    def set_bg_rgb(self, bg_rgb: tuple[float, float, float] | None) -> None:
        self.bg_rgb = bg_rgb
        self.update()

    def boundingRect(self) -> QRectF:
        return self._rect.adjusted(-2.0, -2.0, 2.0, 2.0)

    def paint(self, painter: QPainter, option, widget=None) -> None:
        if self.bg_rgb is not None:
            br, bg, bb = (int(c * 255) for c in self.bg_rgb)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(br, bg, bb))
            painter.drawRect(self._rect)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        font = self._font()
        painter.setFont(font)
        fm = QFontMetrics(font)
        r, g, b = (int(c * 255) for c in self.color_rgb)
        painter.setPen(QColor(r, g, b))
        lines = self.text.splitlines() or [""]
        for i, line in enumerate(lines):
            painter.drawText(2.0, 2.0 + fm.ascent() + i * fm.height(), line)

        if self.isSelected():
            painter.setPen(QPen(QColor(37, 99, 235), SELECT_PEN_WIDTH, Qt.PenStyle.DashLine))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(self._rect)

    def mouseDoubleClickEvent(self, event) -> None:
        self.editRequested.emit(self)
        event.accept()

    def mouseReleaseEvent(self, event) -> None:
        super().mouseReleaseEvent(event)
        self.changed.emit()


class RectStampItem(QGraphicsObject):
    """Draggable, resizable rectangle for whiteout or highlighting."""

    changed = Signal()

    def __init__(
        self,
        width_sc: float,
        height_sc: float,
        fill_rgb: tuple[float, float, float],
        opacity: float,
        page_idx: int,
        auto_bg: bool = False,
    ):
        super().__init__()
        self._width = max(12.0, width_sc)
        self._height = max(12.0, height_sc)
        self.fill_rgb = fill_rgb
        self.opacity = opacity
        self.page_idx = page_idx
        self.auto_bg = auto_bg
        self._resizing = False
        self._resize_start_pos = QPointF()
        self._resize_start_size = (self._width, self._height)
        self.setFlags(
            QGraphicsItem.GraphicsItemFlag.ItemIsMovable
            | QGraphicsItem.GraphicsItemFlag.ItemIsSelectable
            | QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges
        )
        self.setAcceptHoverEvents(True)

    def set_fill_rgb(self, fill_rgb: tuple[float, float, float]) -> None:
        self.fill_rgb = fill_rgb
        self.update()

    def boundingRect(self) -> QRectF:
        pad = HANDLE_SIZE / 2.0 + 2.0
        return QRectF(-2.0, -2.0, self._width + pad + 2.0, self._height + pad + 2.0)

    def _handle_rect(self) -> QRectF:
        return QRectF(
            self._width - HANDLE_SIZE / 2.0,
            self._height - HANDLE_SIZE / 2.0,
            HANDLE_SIZE,
            HANDLE_SIZE,
        )

    def paint(self, painter: QPainter, option, widget=None) -> None:
        r, g, b = (int(c * 255) for c in self.fill_rgb)
        a = int(self.opacity * 255)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(r, g, b, a))
        painter.drawRect(QRectF(0.0, 0.0, self._width, self._height))
        if self.isSelected():
            painter.setPen(QPen(QColor(37, 99, 235), SELECT_PEN_WIDTH, Qt.PenStyle.DashLine))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(QRectF(0.0, 0.0, self._width, self._height))
            painter.setPen(QPen(QColor(255, 255, 255), SELECT_PEN_WIDTH))
            painter.setBrush(QColor(37, 99, 235))
            painter.drawRect(self._handle_rect())

    def hoverMoveEvent(self, event) -> None:
        if self.isSelected() and self._handle_rect().contains(event.pos()):
            self.setCursor(Qt.CursorShape.SizeFDiagCursor)
        else:
            self.setCursor(Qt.CursorShape.SizeAllCursor)
        super().hoverMoveEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.isSelected() and self._handle_rect().contains(event.pos()):
            self._resizing = True
            self._resize_start_pos = event.scenePos()
            self._resize_start_size = (self._width, self._height)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._resizing:
            delta = event.scenePos() - self._resize_start_pos
            self.prepareGeometryChange()
            self._width = max(12.0, self._resize_start_size[0] + delta.x())
            self._height = max(12.0, self._resize_start_size[1] + delta.y())
            self.update()
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if self._resizing:
            self._resizing = False
            self.changed.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)
        self.changed.emit()


def _dedupe_points(points: list[tuple[float, float]], min_dist: float = 1e-3) -> list[tuple[float, float]]:
    """Remove consecutive points closer than min_dist."""
    if not points:
        return []
    cleaned = [points[0]]
    for pt in points[1:]:
        if math.hypot(pt[0] - cleaned[-1][0], pt[1] - cleaned[-1][1]) >= min_dist:
            cleaned.append(pt)
    return cleaned


def smooth_points_to_cubic_beziers(
    points: list[tuple[float, float]],
) -> list[tuple[tuple[float, float], tuple[float, float], tuple[float, float], tuple[float, float]]]:
    """Convert polyline points into C1-continuous centripetal Catmull-Rom cubic Bezier segments."""
    pts = _dedupe_points(points)
    n = len(pts)
    if n < 3:
        return []

    p_first = (2.0 * pts[0][0] - pts[1][0], 2.0 * pts[0][1] - pts[1][1])
    p_last = (2.0 * pts[-1][0] - pts[-2][0], 2.0 * pts[-1][1] - pts[-2][1])
    ext = [p_first, *pts, p_last]

    segments: list[tuple[tuple[float, float], tuple[float, float], tuple[float, float], tuple[float, float]]] = []
    eps = 1e-6
    for i in range(1, len(ext) - 2):
        p0, p1, p2, p3 = ext[i - 1], ext[i], ext[i + 1], ext[i + 2]
        d1 = max(eps, math.hypot(p1[0] - p0[0], p1[1] - p0[1]) ** 0.5)
        d2 = max(eps, math.hypot(p2[0] - p1[0], p2[1] - p1[1]) ** 0.5)
        d3 = max(eps, math.hypot(p3[0] - p2[0], p3[1] - p2[1]) ** 0.5)

        m1x = d2 * ((p1[0] - p0[0]) / d1 - (p2[0] - p0[0]) / (d1 + d2)) + (p2[0] - p1[0])
        m1y = d2 * ((p1[1] - p0[1]) / d1 - (p2[1] - p0[1]) / (d1 + d2)) + (p2[1] - p1[1])
        m2x = d2 * ((p3[0] - p2[0]) / d3 - (p3[0] - p1[0]) / (d2 + d3)) + (p2[0] - p1[0])
        m2y = d2 * ((p3[1] - p2[1]) / d3 - (p3[1] - p1[1]) / (d2 + d3)) + (p2[1] - p1[1])

        c1 = (p1[0] + m1x / 3.0, p1[1] + m1y / 3.0)
        c2 = (p2[0] - m2x / 3.0, p2[1] - m2y / 3.0)
        segments.append((p1, c1, c2, p2))
    return segments


def build_smooth_painter_path(points: list[tuple[float, float]]) -> QPainterPath:
    """Build a smooth QPainterPath from sampled stroke points."""
    pts = _dedupe_points(points)
    if not pts:
        return QPainterPath()
    path = QPainterPath(QPointF(pts[0][0], pts[0][1]))
    if len(pts) == 1:
        return path
    if len(pts) == 2:
        path.lineTo(pts[1][0], pts[1][1])
        return path
    for _p1, c1, c2, p2 in smooth_points_to_cubic_beziers(pts):
        path.cubicTo(c1[0], c1[1], c2[0], c2[1], p2[0], p2[1])
    return path


class DrawStrokeItem(QGraphicsPathItem):
    """Draggable vector freehand stroke."""

    def __init__(
        self,
        local_points: list[tuple[float, float]],
        color_rgb: tuple[float, float, float],
        width_pt: float,
        page_idx: int,
        on_changed=None,
    ):
        super().__init__()
        self.local_points = local_points
        self.color_rgb = color_rgb
        self.width_pt = width_pt
        self.page_idx = page_idx
        self._on_changed = on_changed

        self.setPath(build_smooth_painter_path(local_points))

        r, g, b = (int(c * 255) for c in color_rgb)
        pen = QPen(
            QColor(r, g, b),
            max(1.0, width_pt * RENDER_SCALE),
            Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.RoundCap,
            Qt.PenJoinStyle.RoundJoin,
        )
        self.setPen(pen)
        self.setFlags(
            QGraphicsItem.GraphicsItemFlag.ItemIsMovable
            | QGraphicsItem.GraphicsItemFlag.ItemIsSelectable
        )
        self.setCursor(Qt.CursorShape.SizeAllCursor)

    def mouseReleaseEvent(self, event) -> None:
        super().mouseReleaseEvent(event)
        if self._on_changed is not None:
            self._on_changed()


class PdfCanvasView(QGraphicsView):
    """Continuous-scroll graphics view with Spacebar panning, middle-drag panning, and drawing/placing."""

    canvasClicked = Signal(QPointF)
    strokeFinished = Signal(list)
    rectFinished = Signal(QRectF, str)
    textSelectStarted = Signal(QPointF)
    textSelectMoved = Signal(QPointF)
    textSelectFinished = Signal(QPointF)
    textDoubleClicked = Signal(QPointF)
    resized = Signal()
    viewportChanged = Signal()
    contextMenuRequested = Signal(QPointF, object)

    def __init__(self, scene: QGraphicsScene):
        super().__init__(scene)
        self.place_mode: str | None = None
        self.fit_mode: str = "width"  # "width" | "page" | "manual"
        self.pen_color: tuple[float, float, float] = (0.0, 0.0, 0.0)
        self.pen_width_pt: float = 2.5

        self._space_panning = False
        self._middle_panning = False
        self._pan_start = QPointF()
        self._text_selecting = False

        self._drawing_points: list[QPointF] = []
        self._last_draw_viewport_pos: QPointF | None = None
        self._tablet_drawing = False
        self._preview_path_item: QGraphicsPathItem | None = None
        self._rect_start: QPointF | None = None
        self._preview_rect_item: QGraphicsRectItem | None = None

        self.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        self.setBackgroundBrush(QColor(42, 44, 52))
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)

        self.verticalScrollBar().valueChanged.connect(lambda _v=0: self.viewportChanged.emit())
        self.horizontalScrollBar().valueChanged.connect(lambda _v=0: self.viewportChanged.emit())

    def _map_to_scene_f(self, viewport_pos: QPointF) -> QPointF:
        inv, ok = self.viewportTransform().inverted()
        return inv.map(viewport_pos) if ok else self.mapToScene(viewport_pos.toPoint())

    def _cancel_active_drawing(self) -> None:
        if self._preview_path_item is not None:
            if self._preview_path_item.scene() is self.scene():
                self.scene().removeItem(self._preview_path_item)
            self._preview_path_item = None
        self._drawing_points.clear()
        self._last_draw_viewport_pos = None
        self._tablet_drawing = False

    def _cancel_active_rect(self) -> None:
        if self._preview_rect_item is not None:
            if self._preview_rect_item.scene() is self.scene():
                self.scene().removeItem(self._preview_rect_item)
            self._preview_rect_item = None
        self._rect_start = None

    def _start_drawing(self, viewport_pos: QPointF) -> None:
        self._cancel_active_drawing()
        if not self.viewport().rect().contains(viewport_pos.toPoint()):
            return
        scene_pos = self._map_to_scene_f(viewport_pos)
        self._drawing_points = [scene_pos]
        self._last_draw_viewport_pos = QPointF(viewport_pos)
        path = QPainterPath(scene_pos)
        r, g, b = (int(c * 255) for c in self.pen_color)
        pen = QPen(
            QColor(r, g, b),
            max(1.0, self.pen_width_pt * RENDER_SCALE),
            Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.RoundCap,
            Qt.PenJoinStyle.RoundJoin,
        )
        self._preview_path_item = self.scene().addPath(path, pen)
        self._preview_path_item.setZValue(50)

    def _continue_drawing(self, viewport_pos: QPointF) -> None:
        if self._preview_path_item is None or not self._drawing_points:
            return
        if self._last_draw_viewport_pos is not None:
            dx = viewport_pos.x() - self._last_draw_viewport_pos.x()
            dy = viewport_pos.y() - self._last_draw_viewport_pos.y()
            if math.hypot(dx, dy) < 3.0:
                return
        scene_pos = self._map_to_scene_f(viewport_pos)
        self._drawing_points.append(scene_pos)
        self._last_draw_viewport_pos = QPointF(viewport_pos)
        raw_pts = [(p.x(), p.y()) for p in self._drawing_points]
        self._preview_path_item.setPath(build_smooth_painter_path(raw_pts))

    def _finish_drawing(self, viewport_pos: QPointF | None = None) -> None:
        if self._preview_path_item is None:
            return
        if viewport_pos is not None and self._drawing_points and self._last_draw_viewport_pos is not None:
            dx = viewport_pos.x() - self._last_draw_viewport_pos.x()
            dy = viewport_pos.y() - self._last_draw_viewport_pos.y()
            if math.hypot(dx, dy) >= 1.0:
                self._drawing_points.append(self._map_to_scene_f(viewport_pos))
        pts = list(self._drawing_points)
        self._cancel_active_drawing()
        if len(pts) >= 2:
            self.strokeFinished.emit(pts)

    def set_place_mode(self, mode: str | None) -> None:
        self._cancel_active_drawing()
        self._cancel_active_rect()
        self._text_selecting = False
        self.place_mode = mode
        if not self._space_panning:
            self._apply_mode_cursor()

    def _apply_mode_cursor(self) -> None:
        if self._space_panning or self._middle_panning:
            self.viewport().setCursor(Qt.CursorShape.OpenHandCursor)
        elif self.place_mode == "text_select":
            self.viewport().setCursor(Qt.CursorShape.IBeamCursor)
        elif self.place_mode in ("sign", "date", "text", "check", "cross", "punct", "draw", "whiteout", "highlight", "crop", "pick_color"):
            self.viewport().setCursor(Qt.CursorShape.CrossCursor)
        else:
            self.viewport().setCursor(Qt.CursorShape.ArrowCursor)

    def set_space_panning(self, active: bool) -> None:
        if self._space_panning == active:
            return
        self._space_panning = active
        if active:
            self._cancel_active_drawing()
            self._cancel_active_rect()
            self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
            self.viewport().setCursor(Qt.CursorShape.OpenHandCursor)
        else:
            self.setDragMode(QGraphicsView.DragMode.NoDrag)
            self._apply_mode_cursor()

    def focusOutEvent(self, event) -> None:
        self._cancel_active_drawing()
        self._cancel_active_rect()
        self.set_space_panning(False)
        super().focusOutEvent(event)

    def viewportEvent(self, event) -> bool:
        etype = event.type()
        if self.place_mode == "draw" and not self._space_panning and etype in (
            QEvent.Type.TabletPress,
            QEvent.Type.TabletMove,
            QEvent.Type.TabletRelease,
        ):
            if etype == QEvent.Type.TabletPress:
                if event.button() == Qt.MouseButton.LeftButton or bool(event.buttons() & Qt.MouseButton.LeftButton):
                    self._start_drawing(event.position())
                    self._tablet_drawing = self._preview_path_item is not None
                    event.accept()
                    return True
            elif etype == QEvent.Type.TabletMove:
                if self._tablet_drawing:
                    if not (event.buttons() & Qt.MouseButton.LeftButton):
                        self._finish_drawing(event.position())
                    else:
                        self._continue_drawing(event.position())
                    event.accept()
                    return True
            elif etype == QEvent.Type.TabletRelease:
                if self._tablet_drawing:
                    self._finish_drawing(event.position())
                    event.accept()
                    return True
        return super().viewportEvent(event)

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Space and not event.isAutoRepeat():
            self.set_space_panning(True)
            event.accept()
            return
        super().keyPressEvent(event)

    def keyReleaseEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Space and not event.isAutoRepeat():
            self.set_space_panning(False)
            event.accept()
            return
        super().keyReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        if self.place_mode == "text_select" and event.button() == Qt.MouseButton.LeftButton:
            self.textDoubleClicked.emit(self._map_to_scene_f(event.position()))
            event.accept()
            return
        if self.place_mode is not None and event.button() == Qt.MouseButton.LeftButton:
            self.mousePressEvent(event)
            return
        super().mouseDoubleClickEvent(event)

    def mousePressEvent(self, event) -> None:
        if self._space_panning:
            super().mousePressEvent(event)
            return

        if self._tablet_drawing:
            event.accept()
            return

        if event.button() == Qt.MouseButton.MiddleButton:
            self._middle_panning = True
            self._pan_start = event.position()
            self.viewport().setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return

        if event.button() == Qt.MouseButton.RightButton and self.place_mode in (None, "text_select"):
            scene_pos = self._map_to_scene_f(event.position())
            self.contextMenuRequested.emit(scene_pos, event.globalPosition().toPoint())
            event.accept()
            return

        if event.button() == Qt.MouseButton.LeftButton:
            scene_pos = self._map_to_scene_f(event.position())
            if self.place_mode == "text_select":
                self._text_selecting = True
                self.textSelectStarted.emit(scene_pos)
                event.accept()
                return
            if self.place_mode in ("sign", "date", "text", "check", "cross", "punct", "pick_color"):
                self.canvasClicked.emit(scene_pos)
                event.accept()
                return
            if self.place_mode == "draw":
                self._start_drawing(event.position())
                event.accept()
                return
            if self.place_mode in ("whiteout", "highlight", "crop"):
                self._cancel_active_rect()
                self._rect_start = scene_pos
                if self.place_mode == "whiteout":
                    color = QColor(255, 255, 255, 220)
                elif self.place_mode == "highlight":
                    color = QColor(255, 235, 59, 100)
                else:
                    color = QColor(37, 99, 235, 55)
                self._preview_rect_item = self.scene().addRect(
                    QRectF(scene_pos, scene_pos),
                    QPen(QColor(37, 99, 235), 2.0, Qt.PenStyle.DashLine),
                    QBrush(color),
                )
                self._preview_rect_item.setZValue(50)
                event.accept()
                return

        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._middle_panning:
            delta = event.position() - self._pan_start
            self._pan_start = event.position()
            self.horizontalScrollBar().setValue(int(self.horizontalScrollBar().value() - delta.x()))
            self.verticalScrollBar().setValue(int(self.verticalScrollBar().value() - delta.y()))
            event.accept()
            return

        if self._tablet_drawing:
            event.accept()
            return

        if self._text_selecting:
            self.textSelectMoved.emit(self._map_to_scene_f(event.position()))
            event.accept()
            return

        if self._preview_path_item is not None:
            if not (event.buttons() & Qt.MouseButton.LeftButton):
                self._finish_drawing(event.position())
                event.accept()
                return
            self._continue_drawing(event.position())
            event.accept()
            return

        if self._preview_rect_item is not None and self._rect_start is not None:
            scene_pos = self._map_to_scene_f(event.position())
            self._preview_rect_item.setRect(QRectF(self._rect_start, scene_pos).normalized())
            event.accept()
            return

        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if self._middle_panning and event.button() == Qt.MouseButton.MiddleButton:
            self._middle_panning = False
            self._apply_mode_cursor()
            event.accept()
            return

        if self._tablet_drawing:
            event.accept()
            return

        if self._text_selecting and event.button() == Qt.MouseButton.LeftButton:
            self._text_selecting = False
            self.textSelectFinished.emit(self._map_to_scene_f(event.position()))
            event.accept()
            return

        if self._preview_path_item is not None and event.button() == Qt.MouseButton.LeftButton:
            self._finish_drawing(event.position())
            event.accept()
            return

        if self._preview_rect_item is not None and self._rect_start is not None and event.button() == Qt.MouseButton.LeftButton:
            rect = self._preview_rect_item.rect()
            mode = self.place_mode or "whiteout"
            self._cancel_active_rect()
            if rect.width() >= 8.0 and rect.height() >= 8.0:
                self.rectFinished.emit(rect, mode)
            event.accept()
            return

        super().mouseReleaseEvent(event)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.resized.emit()
        self.viewportChanged.emit()

    def wheelEvent(self, event) -> None:
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.fit_mode = "manual"
            factor = 1.15 if event.angleDelta().y() > 0 else 1.0 / 1.15
            self.scale(factor, factor)
            self.viewportChanged.emit()
            event.accept()
            return
        super().wheelEvent(event)


class _BusyHandle:
    """Handle passed out by PDFriendWindow._busy_notice to update text/progress."""

    def __init__(
        self,
        window: PDFriendWindow,
        overlay: _BusyOverlay | None = None,
        dialog: QProgressDialog | None = None,
    ) -> None:
        self._window = window
        self._overlay = overlay
        self._dialog = dialog

    def update(self, message: str, value: int | None = None, maximum: int | None = None) -> None:
        self._window.statusBar().showMessage(message)
        if self._dialog is not None:
            if maximum is not None:
                self._dialog.setMaximum(maximum)
            if value is not None:
                self._dialog.setValue(value)
            self._dialog.setLabelText(message)
        elif self._overlay is not None:
            self._overlay.set_status(message, value=value, maximum=maximum)
        QApplication.processEvents()

    def was_canceled(self) -> bool:
        if self._dialog is not None:
            return self._dialog.wasCanceled()
        return False


class _BusyOverlay(QWidget):
    """Translucent themed overlay shown over the main window during heavy work."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("busyOverlay")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setVisible(False)

        outer = QVBoxLayout(self)
        outer.setAlignment(Qt.AlignmentFlag.AlignCenter)

        card = QFrame(self)
        card.setObjectName("busyCard")
        card.setMinimumWidth(300)
        card.setMaximumWidth(460)
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(24, 20, 24, 20)
        card_layout.setSpacing(12)

        self._label = QLabel("處理中，請稍候...", card)
        self._label.setObjectName("busyLabel")
        self._label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._label.setWordWrap(True)
        card_layout.addWidget(self._label)

        self._bar = QProgressBar(card)
        self._bar.setObjectName("busyProgressBar")
        self._bar.setTextVisible(False)
        self._bar.setRange(0, 0)
        self._bar.setFixedHeight(8)
        card_layout.addWidget(self._bar)

        outer.addWidget(card)

    def set_status(self, message: str, value: int | None = None, maximum: int | None = None) -> None:
        self._label.setText(message)
        if maximum is not None:
            self._bar.setRange(0, max(0, maximum))
        if value is not None and self._bar.maximum() > 0:
            self._bar.setValue(max(0, min(value, self._bar.maximum())))
        elif maximum == 0:
            self._bar.setRange(0, 0)

    def show_message(self, message: str, maximum: int = 0) -> None:
        self._bar.setRange(0, max(0, maximum))
        if maximum > 0:
            self._bar.setValue(0)
        self._label.setText(message)
        if self.parentWidget() is not None:
            self.setGeometry(self.parentWidget().rect())
        self.raise_()
        self.show()


class PDFriendWindow(QMainWindow):
    """Main window for signing, writing, stamping, managing pages, printing, and flattening PDFs."""

    COLORS = {
        "純黑": (0.0, 0.0, 0.0),
        "深藍": (0.05, 0.22, 0.55),
        "紅色": (0.78, 0.12, 0.12),
    }

    PUNCTUATIONS = ["，", "。", "、", "；", "：", "？", "！", "「", "」", "『", "』", "（", "）", "——", "……", "《", "》"]

    def __init__(self, initial_pdfs: list[str] | None = None):
        super().__init__()
        self.setWindowTitle(f"PDFriend v{APP_VERSION}")
        self.resize(1380, 900)

        self._settings = QSettings("PDFriend", "PDFriend")
        self._theme: str = str(self._settings.value("theme", "dark"))
        if self._theme not in ("dark", "light"):
            self._theme = "dark"
        self._update_check_worker: UpdateCheckWorker | None = None
        self._update_dl_worker: UpdateDownloadWorker | None = None
        self._update_progress_dlg: QProgressDialog | None = None
        self._current_mode: str | None = None

        self.source_docs: list[fitz.Document] = []
        self.pdf_path: Path | None = None
        self.page_states: list[PageState] = []
        self.page_layouts: list[PageLayoutInfo] = []
        self.current_page_idx: int = 0
        self.dirty: bool = False

        self.undo_stack: list[tuple[list[PageState], int]] = []
        self.redo_stack: list[tuple[list[PageState], int]] = []
        self.clipboard_items: list[dict] = []
        self._pick_target_rects: list[RectStampItem] = []

        self._page_words_cache: dict[int, list[tuple[QRectF, str, int, int, int]]] = {}
        self._text_sel_anchor: tuple[int, int] | None = None
        self._text_sel_end: tuple[int, int] | None = None
        self._text_sel_items: list[QGraphicsRectItem] = []
        self._selected_text: str = ""
        self._selected_word_rects: list[tuple[int, QRectF]] = []
        self._ocr_worker: OcrWorker | None = None
        self._ocr_progress_dlg: QProgressDialog | None = None
        self._busy_depth: int = 0
        self._busy_overlay = _BusyOverlay(self)

        self.sign_path: str = default_sign_path()
        self.sign_pixmap: QPixmap | None = QPixmap(self.sign_path) if self.sign_path else None
        self._syncing_controls = False
        self._syncing_page_ui = False
        self._shown_once = False
        self._render_timer = QTimer(self)
        self._render_timer.setSingleShot(True)
        self._render_timer.setInterval(30)
        self._render_timer.timeout.connect(self._render_visible_pages)

        self.scene = QGraphicsScene(self)
        self.scene.selectionChanged.connect(self._on_selection_changed)
        self.view = PdfCanvasView(self.scene)
        self.view.canvasClicked.connect(self._on_canvas_clicked)
        self.view.strokeFinished.connect(self._on_stroke_finished)
        self.view.rectFinished.connect(self._on_rect_finished)
        self.view.textSelectStarted.connect(self._on_text_select_started)
        self.view.textSelectMoved.connect(self._on_text_select_moved)
        self.view.textSelectFinished.connect(self._on_text_select_finished)
        self.view.textDoubleClicked.connect(self._on_text_double_clicked)
        self.view.resized.connect(self._on_view_resized)
        self.view.viewportChanged.connect(self._on_viewport_changed)
        self.view.contextMenuRequested.connect(self._on_context_menu)
        self.setCentralWidget(self.view)

        self._build_toolbars()
        self._build_page_dock()
        self._build_shortcuts()
        self.setStatusBar(QStatusBar(self))
        self._apply_stylesheet()
        self._update_ui_state()

        if initial_pdfs:
            valid = [Path(p) for p in initial_pdfs if Path(p).is_file()]
            if valid:
                self.open_pdf(valid[0])
                for extra in valid[1:]:
                    self._append_pdf(extra)

    def _apply_stylesheet(self) -> None:
        if self._theme == "light":
            bg_main = "#F3F4F6"
            bg_bar = "#FFFFFF"
            bg_ctrl = "#F9FAFB"
            bg_hover = "#E5E7EB"
            bg_press = "#D1D5DB"
            bg_input = "#FFFFFF"
            bg_canvas = "#D5D9E0"
            bg_list = "#FFFFFF"
            border = "#D1D5DB"
            border_strong = "#9CA3AF"
            sep = "#E5E7EB"
            fg_main = "#111827"
            fg_sub = "#374151"
            fg_muted = "#6B7280"
            disabled_bg = "#F3F4F6"
            disabled_fg = "#9CA3AF"
            disabled_border = "#E5E7EB"
            sel_bg = "#DBEAFE"
            sel_fg = "#1E3A8A"
            accent = "#2563EB"
            accent_hover = "#1D4ED8"
            accent_border = "#3B82F6"
            danger_hover_bg = "#FEE2E2"
            danger_hover_border = "#EF4444"
            danger_hover_fg = "#B91C1C"
            primary_disabled_bg = "#93C5FD"
            primary_disabled_fg = "#EFF6FF"
        else:
            bg_main = "#181B21"
            bg_bar = "#21252E"
            bg_ctrl = "#2B313D"
            bg_hover = "#363E4D"
            bg_press = "#232832"
            bg_input = "#181B21"
            bg_canvas = "#2A2D35"
            bg_list = "#1D2129"
            border = "#3A4252"
            border_strong = "#525D73"
            sep = "#343B49"
            fg_main = "#E5E7EB"
            fg_sub = "#D1D5DB"
            fg_muted = "#9CA3AF"
            disabled_bg = "#21252E"
            disabled_fg = "#6B7280"
            disabled_border = "#2C323E"
            sel_bg = "#1E3A8A"
            sel_fg = "#FFFFFF"
            accent = "#2563EB"
            accent_hover = "#1D4ED8"
            accent_border = "#3B82F6"
            danger_hover_bg = "#4C1D24"
            danger_hover_border = "#EF4444"
            danger_hover_fg = "#FCA5A5"
            primary_disabled_bg = "#1E3A8A"
            primary_disabled_fg = "#93C5FD"

        self.setStyleSheet(f"""
            QMainWindow, QDialog, QProgressDialog {{
                background-color: {bg_main};
                color: {fg_main};
            }}
            QToolBar {{
                background-color: {bg_bar};
                border: none;
                border-bottom: 1px solid {sep};
                padding: 5px 8px;
                spacing: 4px;
            }}
            QToolBar::separator {{
                background-color: {sep};
                width: 1px;
                margin: 4px 6px;
            }}
            QPushButton {{
                background-color: {bg_ctrl};
                color: {fg_main};
                border: 1px solid {border};
                border-radius: 6px;
                padding: 4px 9px;
                min-height: 22px;
                font-size: 12px;
            }}
            QPushButton:hover {{
                background-color: {bg_hover};
                border-color: {border_strong};
            }}
            QPushButton:pressed {{
                background-color: {bg_press};
            }}
            QPushButton:checked {{
                background-color: {accent};
                border-color: {accent_border};
                color: #FFFFFF;
                font-weight: 600;
            }}
            QPushButton:disabled {{
                background-color: {disabled_bg};
                color: {disabled_fg};
                border-color: {disabled_border};
            }}
            QPushButton#primaryButton {{
                background-color: {accent};
                border-color: {accent_border};
                color: #FFFFFF;
                font-weight: 600;
                padding: 4px 12px;
            }}
            QPushButton#primaryButton:hover {{
                background-color: {accent_hover};
            }}
            QPushButton#primaryButton:disabled {{
                background-color: {primary_disabled_bg};
                color: {primary_disabled_fg};
                border-color: {primary_disabled_bg};
            }}
            QPushButton#dangerButton:hover {{
                background-color: {danger_hover_bg};
                border-color: {danger_hover_border};
                color: {danger_hover_fg};
            }}
            QPushButton#iconButton {{
                padding: 4px 6px;
            }}
            QPushButton#updateButton {{
                background-color: {bg_ctrl};
                border: 1px solid {border};
                font-weight: 500;
            }}
            QPushButton#updateButton:hover {{
                border-color: {accent_border};
                color: {accent if self._theme == "light" else "#93C5FD"};
            }}
            QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox {{
                background-color: {bg_input};
                color: {fg_main};
                border: 1px solid {border};
                border-radius: 6px;
                padding: 3px 6px;
                min-height: 22px;
                font-size: 12px;
            }}
            QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus {{
                border-color: {accent_border};
            }}
            QComboBox QAbstractItemView {{
                background-color: {bg_bar};
                color: {fg_main};
                selection-background-color: {accent};
                selection-color: #FFFFFF;
                border: 1px solid {border};
            }}
            QCheckBox, QLabel {{
                color: {fg_sub};
                font-size: 12px;
            }}
            QDockWidget {{
                color: {fg_main};
                font-weight: 600;
            }}
            QDockWidget::title {{
                background-color: {bg_bar};
                padding: 6px 10px;
                border-bottom: 1px solid {sep};
                font-size: 12px;
            }}
            QListWidget {{
                background-color: {bg_list};
                border: 1px solid {sep};
                border-radius: 6px;
                padding: 4px;
                outline: none;
            }}
            QListWidget::item {{
                color: {fg_sub};
                border-radius: 6px;
                padding: 6px;
                margin: 2px;
            }}
            QListWidget::item:hover {{
                background-color: {bg_hover};
            }}
            QListWidget::item:selected {{
                background-color: {sel_bg};
                border: 1px solid {accent_border};
                color: {sel_fg};
                font-weight: 600;
            }}
            QGraphicsView {{
                border: none;
                background-color: {bg_canvas};
            }}
            QStatusBar {{
                background-color: {bg_bar};
                color: {fg_muted};
                border-top: 1px solid {sep};
                padding: 3px 10px;
                font-size: 12px;
            }}
            QWidget#busyOverlay {{
                background-color: {"rgba(255, 255, 255, 165)" if self._theme == "light" else "rgba(0, 0, 0, 125)"};
            }}
            QFrame#busyCard {{
                background-color: {bg_bar};
                border: 1px solid {border_strong};
                border-radius: 10px;
            }}
            QLabel#busyLabel {{
                color: {fg_main};
                font-size: 13px;
                font-weight: 600;
            }}
            QProgressBar#busyProgressBar {{
                background-color: {bg_ctrl};
                border: 1px solid {border};
                border-radius: 4px;
            }}
            QProgressBar#busyProgressBar::chunk {{
                background-color: {accent};
                border-radius: 3px;
            }}
        """)

    def _icon_color(self, active: bool = False) -> QColor:
        if active:
            return QColor("#FFFFFF")
        return QColor("#1F2937") if self._theme == "light" else QColor("#E5E7EB")

    def _refresh_icons(self) -> None:
        ic_size = QSize(16, 16)
        base = self._icon_color(False)
        white = self._icon_color(True)

        button_icons: list[tuple[QPushButton, str, bool]] = [
            (self.btn_open, "open", False),
            (self.btn_pick_sign, "signature_file", False),
            (self.btn_toggle_dock, "pages", self.btn_toggle_dock.isChecked()),
            (self.btn_prev, "prev", False),
            (self.btn_next, "next", False),
            (self.btn_zoom_out, "zoom_out", False),
            (self.btn_zoom_in, "zoom_in", False),
            (self.btn_fit_width, "fit_width", False),
            (self.btn_fit_page, "fit_page", False),
            (self.btn_undo, "undo", False),
            (self.btn_redo, "redo", False),
            (self.btn_auto_crop, "auto_crop", False),
            (self.btn_ocr, "ocr", False),
            (self.btn_print, "print", False),
            (self.btn_export_md, "export_md", False),
            (self.btn_save, "save", True),
            (self.btn_theme, "theme_sun" if self._theme == "dark" else "theme_moon", False),
            (self.btn_update, "update", False),
            (self.btn_reset_date, "today", False),
            (self.btn_page_up, "page_up", False),
            (self.btn_page_down, "page_down", False),
            (self.btn_swap_page, "swap", False),
            (self.btn_insert_pdf, "insert_pdf", False),
            (self.btn_rot_ccw, "rotate_ccw", False),
            (self.btn_rot_cw, "rotate_cw", False),
            (self.btn_del_page, "delete", False),
        ]
        for btn, icon_name, is_active in button_icons:
            btn.setIcon(make_icon(icon_name, white if is_active else base, 18))
            btn.setIconSize(ic_size)

        mode_icon_map = {
            None: "select",
            "text_select": "text_select",
            "form": "form",
            "sign": "sign",
            "date": "date",
            "text": "text",
            "draw": "draw",
            "check": "check",
            "cross": "cross",
            "punct": "punct",
            "whiteout": "whiteout",
            "highlight": "highlight",
            "crop": "crop",
        }
        for mode_key, btn in self.mode_buttons.items():
            icon_name = mode_icon_map[mode_key]
            btn.setIcon(make_icon(icon_name, white if btn.isChecked() else base, 18))
            btn.setIconSize(ic_size)

        swatch_border = QColor("#9CA3AF") if self._theme == "light" else QColor("#6B7280")
        for idx in range(self.combo_color.count()):
            name = self.combo_color.itemText(idx)
            if name in self.COLORS:
                self.combo_color.setItemIcon(idx, make_color_swatch_icon(self.COLORS[name], swatch_border, 14))

        if self._theme == "dark":
            self.btn_theme.setToolTip("切換為淺色主題")
        else:
            self.btn_theme.setToolTip("切換為深色主題")

    def _toggle_theme(self) -> None:
        self._theme = "light" if self._theme == "dark" else "dark"
        self._settings.setValue("theme", self._theme)
        self._apply_stylesheet()
        self._refresh_icons()

    def _build_toolbars(self) -> None:
        tb_file = QToolBar("檔案與頁面", self)
        tb_file.setMovable(False)
        self.addToolBar(Qt.ToolBarArea.TopToolBarArea, tb_file)

        self.lbl_logo = QLabel()
        self.lbl_logo.setPixmap(make_toolbar_logo_pixmap(28))
        self.lbl_logo.setFixedSize(34, 28)
        self.lbl_logo.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.lbl_logo.setToolTip(f"PDFriend v{APP_VERSION}")
        tb_file.addWidget(self.lbl_logo)

        self.btn_open = QPushButton("開啟")
        self.btn_open.setToolTip("開啟 PDF 檔案 (Ctrl+O)")
        self.btn_open.clicked.connect(self._prompt_open_pdf)
        tb_file.addWidget(self.btn_open)

        self.btn_pick_sign = QPushButton("簽名圖檔")
        self.btn_pick_sign.setToolTip("更換預載的透明簽名 PNG")
        self.btn_pick_sign.clicked.connect(self._prompt_sign_png)
        tb_file.addWidget(self.btn_pick_sign)

        self.btn_toggle_dock = QPushButton("頁面面板")
        self.btn_toggle_dock.setCheckable(True)
        self.btn_toggle_dock.setChecked(True)
        self.btn_toggle_dock.setToolTip("顯示或隱藏左側頁面縮圖與管理面板")
        self.btn_toggle_dock.toggled.connect(lambda _checked: self._refresh_icons())
        tb_file.addWidget(self.btn_toggle_dock)

        tb_file.addSeparator()

        self.btn_prev = QPushButton("")
        self.btn_prev.setObjectName("iconButton")
        self.btn_prev.setFixedWidth(30)
        self.btn_prev.setToolTip("上一頁")
        self.btn_prev.clicked.connect(lambda: self._scroll_to_page(self.current_page_idx - 1))
        tb_file.addWidget(self.btn_prev)

        self.spin_page = QSpinBox()
        self.spin_page.setMinimum(1)
        self.spin_page.setFixedWidth(54)
        self.spin_page.valueChanged.connect(self._on_page_spin_changed)
        tb_file.addWidget(self.spin_page)

        self.lbl_total_pages = QLabel(" / 0 ")
        tb_file.addWidget(self.lbl_total_pages)

        self.btn_next = QPushButton("")
        self.btn_next.setObjectName("iconButton")
        self.btn_next.setFixedWidth(30)
        self.btn_next.setToolTip("下一頁")
        self.btn_next.clicked.connect(lambda: self._scroll_to_page(self.current_page_idx + 1))
        tb_file.addWidget(self.btn_next)

        tb_file.addSeparator()

        self.btn_zoom_out = QPushButton("")
        self.btn_zoom_out.setObjectName("iconButton")
        self.btn_zoom_out.setFixedWidth(30)
        self.btn_zoom_out.setToolTip("縮小 (Ctrl+-)")
        self.btn_zoom_out.clicked.connect(lambda: self._zoom_by(1.0 / 1.2))
        tb_file.addWidget(self.btn_zoom_out)

        self.btn_zoom_in = QPushButton("")
        self.btn_zoom_in.setObjectName("iconButton")
        self.btn_zoom_in.setFixedWidth(30)
        self.btn_zoom_in.setToolTip("放大 (Ctrl+=)")
        self.btn_zoom_in.clicked.connect(lambda: self._zoom_by(1.2))
        tb_file.addWidget(self.btn_zoom_in)

        self.btn_fit_width = QPushButton("符合寬度")
        self.btn_fit_width.clicked.connect(self._fit_width)
        tb_file.addWidget(self.btn_fit_width)

        self.btn_fit_page = QPushButton("符合頁面")
        self.btn_fit_page.clicked.connect(self._fit_page)
        tb_file.addWidget(self.btn_fit_page)

        tb_file.addSeparator()

        self.btn_undo = QPushButton("復原")
        self.btn_undo.setToolTip("復原上一步 (Ctrl+Z)")
        self.btn_undo.clicked.connect(self._undo)
        tb_file.addWidget(self.btn_undo)

        self.btn_redo = QPushButton("重做")
        self.btn_redo.setToolTip("重做 (Ctrl+Y)")
        self.btn_redo.clicked.connect(self._redo)
        tb_file.addWidget(self.btn_redo)

        self.btn_auto_crop = QPushButton("去黑邊")
        self.btn_auto_crop.setToolTip("自動偵測並裁除所有掃描頁面的黑邊（純本機像素運算，支援 Ctrl+Z 復原）")
        self.btn_auto_crop.clicked.connect(self._auto_crop_all_pages)
        tb_file.addWidget(self.btn_auto_crop)

        self.btn_ocr = QPushButton("OCR")
        self.btn_ocr.setToolTip(
            "使用 Tesseract OCR 寫入可搜尋 PDF 隱形文字層（若需高精度轉寫為 Markdown，請使用「匯出 MD」的 Ollama Vision）"
        )
        self.btn_ocr.clicked.connect(self._run_ocr_dialog)
        tb_file.addWidget(self.btn_ocr)

        tb_file.addSeparator()

        self.btn_print = QPushButton("列印")
        self.btn_print.setToolTip("列印 PDF (Ctrl+P)")
        self.btn_print.clicked.connect(self._print_pdf)
        tb_file.addWidget(self.btn_print)

        self.btn_export_md = QPushButton("匯出 MD")
        self.btn_export_md.setToolTip("將文件匯出為 Markdown (.md) (Ctrl+Shift+M)")
        self.btn_export_md.clicked.connect(self._export_markdown)
        tb_file.addWidget(self.btn_export_md)

        self.chk_rasterize = QCheckBox("光柵化")
        self.chk_rasterize.setToolTip("勾選後將整份 PDF 轉為高解析影像再儲存，徹底防擷取與編輯")
        tb_file.addWidget(self.chk_rasterize)

        self.btn_save = QPushButton("儲存壓平 PDF")
        self.btn_save.setObjectName("primaryButton")
        self.btn_save.setToolTip("儲存並壓平 PDF (Ctrl+S)")
        self.btn_save.clicked.connect(self._save_flattened_pdf)
        tb_file.addWidget(self.btn_save)

        spacer = QWidget()
        spacer.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        tb_file.addWidget(spacer)

        self.btn_theme = QPushButton("")
        self.btn_theme.setObjectName("iconButton")
        self.btn_theme.setFixedWidth(32)
        self.btn_theme.clicked.connect(self._toggle_theme)
        tb_file.addWidget(self.btn_theme)

        self.btn_update = QPushButton("檢查更新")
        self.btn_update.setObjectName("updateButton")
        self.btn_update.setToolTip(f"從 GitHub ({GITHUB_REPO}) 檢查並下載最新版本（目前 v{APP_VERSION}）")
        self.btn_update.clicked.connect(self._check_for_updates)
        tb_file.addWidget(self.btn_update)

        self.addToolBarBreak(Qt.ToolBarArea.TopToolBarArea)

        tb_tools = QToolBar("書寫與蓋章工具", self)
        tb_tools.setMovable(False)
        self.addToolBar(Qt.ToolBarArea.TopToolBarArea, tb_tools)

        self.mode_buttons: dict[str | None, QPushButton] = {}
        mode_groups = [
            [
                (None, "選取", "選取 / 移動項目 (Esc)"),
                ("text_select", "選取文字", "選取頁面文字並複製 (V)"),
                ("form", "填寫表單", "點擊填寫 PDF 原生互動式表單欄位 (F)"),
            ],
            [
                ("sign", "簽名", "蓋簽名 (S)"),
                ("date", "日期", "蓋日期 (D)"),
                ("text", "文字", "寫文字 (T)"),
                ("draw", "手寫筆", "自由手寫筆 (P)"),
            ],
            [
                ("check", "", "勾選記號 ✓"),
                ("cross", "", "叉號記號 ✗"),
                ("punct", "標點", "蓋繁體中文標點符號 (C)"),
            ],
            [
                ("whiteout", "智慧遮蓋", "智慧遮蓋底色 (W)"),
                ("highlight", "螢光筆", "螢光筆標記 (H)"),
                ("crop", "裁切", "手動裁切頁面 (X)"),
            ],
        ]
        for group_idx, group in enumerate(mode_groups):
            if group_idx > 0:
                tb_tools.addSeparator()
            for mode_key, label, tooltip in group:
                btn = QPushButton(label)
                btn.setCheckable(True)
                btn.setChecked(mode_key is None)
                btn.setToolTip(tooltip)
                if not label:
                    btn.setObjectName("iconButton")
                    btn.setFixedWidth(32)
                btn.clicked.connect(lambda _=False, m=mode_key: self._set_mode(m))
                tb_tools.addWidget(btn)
                self.mode_buttons[mode_key] = btn

        self.combo_punct = QComboBox()
        self.combo_punct.addItems(self.PUNCTUATIONS)
        self.combo_punct.setFixedWidth(60)
        self.combo_punct.setToolTip("選擇繁體中文標點符號並進入蓋章模式")
        self.combo_punct.activated.connect(lambda _idx=0: self._set_mode("punct"))
        tb_tools.addWidget(self.combo_punct)

        tb_tools.addSeparator()

        tb_tools.addWidget(QLabel(" 文字/日期: "))
        self.edit_date = QLineEdit(datetime.date.today().strftime("%Y-%m-%d"))
        self.edit_date.setFixedWidth(130)
        self.edit_date.setToolTip("可修改日期或預設文字；選取頁面文字時會同步更新")
        self.edit_date.textChanged.connect(self._on_text_controls_changed)
        tb_tools.addWidget(self.edit_date)

        self.btn_reset_date = QPushButton("今天")
        self.btn_reset_date.setToolTip("重設為今日日期")
        self.btn_reset_date.clicked.connect(self._reset_date_text)
        tb_tools.addWidget(self.btn_reset_date)

        tb_tools.addWidget(QLabel(" 字級: "))
        self.spin_fontsize = QDoubleSpinBox()
        self.spin_fontsize.setRange(6.0, 72.0)
        self.spin_fontsize.setValue(12.0)
        self.spin_fontsize.setSingleStep(1.0)
        self.spin_fontsize.setFixedWidth(62)
        self.spin_fontsize.valueChanged.connect(self._on_text_controls_changed)
        tb_tools.addWidget(self.spin_fontsize)

        tb_tools.addWidget(QLabel(" 筆寬: "))
        self.spin_penwidth = QDoubleSpinBox()
        self.spin_penwidth.setRange(0.5, 12.0)
        self.spin_penwidth.setValue(2.5)
        self.spin_penwidth.setSingleStep(0.5)
        self.spin_penwidth.setFixedWidth(56)
        self.spin_penwidth.valueChanged.connect(self._on_pen_controls_changed)
        tb_tools.addWidget(self.spin_penwidth)

        self.combo_color = QComboBox()
        self.combo_color.setIconSize(QSize(14, 14))
        self.combo_color.addItems(list(self.COLORS.keys()))
        self.combo_color.setToolTip("文字與手寫筆顏色")
        self.combo_color.currentTextChanged.connect(self._on_text_controls_changed)
        self.combo_color.currentTextChanged.connect(self._on_pen_controls_changed)
        tb_tools.addWidget(self.combo_color)

    def _build_page_dock(self) -> None:
        self.dock_pages = QDockWidget("頁面縮圖與管理", self)
        self.dock_pages.setFeatures(QDockWidget.DockWidgetFeature.DockWidgetClosable)
        self.dock_pages.visibilityChanged.connect(self.btn_toggle_dock.setChecked)
        self.btn_toggle_dock.toggled.connect(self.dock_pages.setVisible)

        container = QWidget()
        layout = QVBoxLayout(container)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(6)

        row1 = QHBoxLayout()
        row1.setSpacing(4)
        self.btn_page_up = QPushButton("上移")
        self.btn_page_up.setToolTip("與上一頁交換 (Alt+Up)")
        self.btn_page_up.clicked.connect(lambda: self._move_current_page(-1))
        row1.addWidget(self.btn_page_up)

        self.btn_page_down = QPushButton("下移")
        self.btn_page_down.setToolTip("與下一頁交換 (Alt+Down)")
        self.btn_page_down.clicked.connect(lambda: self._move_current_page(1))
        row1.addWidget(self.btn_page_down)
        layout.addLayout(row1)

        row2 = QHBoxLayout()
        row2.setSpacing(4)
        self.btn_swap_page = QPushButton("交換頁面")
        self.btn_swap_page.setToolTip("指定兩頁交換順序...")
        self.btn_swap_page.clicked.connect(self._prompt_swap_page)
        row2.addWidget(self.btn_swap_page)

        self.btn_insert_pdf = QPushButton("插入 PDF")
        self.btn_insert_pdf.setToolTip("在目前頁面之後插入另一份 PDF")
        self.btn_insert_pdf.clicked.connect(self._prompt_insert_pdf)
        row2.addWidget(self.btn_insert_pdf)
        layout.addLayout(row2)

        row3 = QHBoxLayout()
        row3.setSpacing(4)
        self.btn_rot_ccw = QPushButton("左轉")
        self.btn_rot_ccw.setToolTip("逆時針旋轉 90°")
        self.btn_rot_ccw.clicked.connect(lambda: self._rotate_current_page(-90))
        row3.addWidget(self.btn_rot_ccw)

        self.btn_rot_cw = QPushButton("右轉")
        self.btn_rot_cw.setToolTip("順時針旋轉 90°")
        self.btn_rot_cw.clicked.connect(lambda: self._rotate_current_page(90))
        row3.addWidget(self.btn_rot_cw)

        self.btn_del_page = QPushButton("刪頁")
        self.btn_del_page.setObjectName("dangerButton")
        self.btn_del_page.setToolTip("刪除目前頁面")
        self.btn_del_page.clicked.connect(self._delete_current_page)
        row3.addWidget(self.btn_del_page)
        layout.addLayout(row3)

        self.list_thumbs = QListWidget()
        self.list_thumbs.setIconSize(QSize(130, 175))
        self.list_thumbs.setSpacing(4)
        self.list_thumbs.currentRowChanged.connect(self._on_thumb_selected)
        layout.addWidget(self.list_thumbs)

        self.dock_pages.setWidget(container)
        self.dock_pages.setMinimumWidth(216)
        self.dock_pages.setMaximumWidth(270)
        self.addDockWidget(Qt.DockWidgetArea.LeftDockWidgetArea, self.dock_pages)
        self._refresh_icons()

    def _check_for_updates(self) -> None:
        if self._update_check_worker is not None and self._update_check_worker.isRunning():
            return
        self.btn_update.setEnabled(False)
        self.btn_update.setText("檢查中...")
        self.statusBar().showMessage(f"正在從 GitHub ({GITHUB_REPO}) 檢查最新版本...")
        worker = UpdateCheckWorker(self)
        worker.checkFinished.connect(self._on_update_check_finished)
        worker.checkFailed.connect(self._on_update_check_failed)
        self._update_check_worker = worker
        worker.start()

    def _reset_update_button(self) -> None:
        self.btn_update.setEnabled(True)
        self.btn_update.setText("檢查更新")

    def _on_update_check_failed(self, error_msg: str) -> None:
        self._reset_update_button()
        self.statusBar().showMessage(f"檢查更新失敗：{error_msg}", 6000)
        QMessageBox.warning(self, "檢查更新失敗", f"無法取得最新版本資訊：\n{error_msg}")

    def _on_update_check_finished(self, data: dict) -> None:
        self._reset_update_button()
        latest_tag = str(data.get("tag_name") or "").strip()
        html_url = str(data.get("html_url") or GITHUB_RELEASES_URL)
        notes = str(data.get("body") or "").strip()
        assets = data.get("assets") or []

        if not latest_tag:
            QMessageBox.warning(self, "檢查更新失敗", "GitHub 回傳的 Release 資訊缺少版本標籤。")
            return

        if not _is_newer_version(latest_tag, APP_VERSION):
            self.statusBar().showMessage(f"目前已是最新版本（v{APP_VERSION}）", 5000)
            QMessageBox.information(
                self,
                "檢查更新",
                f"目前已是最新版本：v{APP_VERSION}\n（GitHub 最新 Release：{latest_tag}）",
            )
            return

        is_win_exe = sys.platform == "win32" and getattr(sys, "frozen", False)
        exe_asset = None
        for asset in assets:
            name = str(asset.get("name") or "")
            if name.lower() == "pdfriend.exe":
                exe_asset = asset
                break
        if exe_asset is None:
            for asset in assets:
                name = str(asset.get("name") or "")
                if name.lower().endswith(".exe"):
                    exe_asset = asset
                    break

        notes_preview = f"\n\n更新說明：\n{notes[:600]}" if notes else ""
        if is_win_exe and exe_asset and exe_asset.get("browser_download_url"):
            reply = QMessageBox.question(
                self,
                "發現新版本",
                f"發現新版本：{latest_tag}（目前版本：v{APP_VERSION}）{notes_preview}\n\n"
                "是否立即下載並自動替換更新 PDFriend.exe？\n"
                "（請先儲存尚未存檔的 PDF，更新完成後程式會自動重啟。）",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes,
            )
            if reply == QMessageBox.StandardButton.Yes:
                self._start_windows_update_download(
                    str(exe_asset["browser_download_url"]),
                    str(exe_asset.get("name") or "PDFriend.exe"),
                    latest_tag,
                )
        else:
            reason = (
                "目前並非 Windows 打包執行檔模式（PDFriend.exe），無法自動替換。"
                if not is_win_exe
                else "此 Release 尚未附加 Windows EXE 檔案。"
            )
            reply = QMessageBox.question(
                self,
                "發現新版本",
                f"發現新版本：{latest_tag}（目前版本：v{APP_VERSION}）{notes_preview}\n\n"
                f"{reason}\n是否開啟瀏覽器前往 GitHub Release 下載頁面？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes,
            )
            if reply == QMessageBox.StandardButton.Yes:
                QDesktopServices.openUrl(QUrl(html_url))

    def _start_windows_update_download(self, url: str, asset_name: str, latest_tag: str) -> None:
        tmp_dir = Path(tempfile.gettempdir()) / "pdfriend_update"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        dest_exe = str(tmp_dir / f"{latest_tag}_{asset_name}")

        dlg = QProgressDialog(f"正在下載 {asset_name} ({latest_tag})...", "取消", 0, 100, self)
        dlg.setWindowTitle("下載更新")
        dlg.setWindowModality(Qt.WindowModality.WindowModal)
        dlg.setMinimumDuration(0)
        dlg.setValue(0)
        self._update_progress_dlg = dlg

        worker = UpdateDownloadWorker(url, dest_exe, self)
        self._update_dl_worker = worker

        def on_progress(downloaded: int, total: int) -> None:
            if total > 0:
                dlg.setMaximum(100)
                dlg.setValue(min(100, int(downloaded * 100 / total)))
                mb_done = downloaded / (1024 * 1024)
                mb_total = total / (1024 * 1024)
                dlg.setLabelText(f"正在下載 {asset_name} ({latest_tag})… {mb_done:.1f} / {mb_total:.1f} MB")
            else:
                dlg.setMaximum(0)
                mb_done = downloaded / (1024 * 1024)
                dlg.setLabelText(f"正在下載 {asset_name} ({latest_tag})… {mb_done:.1f} MB")

        def on_finished(downloaded_path: str) -> None:
            dlg.close()
            self._update_progress_dlg = None
            self._apply_windows_update_and_restart(downloaded_path, latest_tag)

        def on_failed(msg: str) -> None:
            dlg.close()
            self._update_progress_dlg = None
            if msg == "下載已取消":
                self.statusBar().showMessage("已取消更新下載", 4000)
            else:
                QMessageBox.critical(self, "下載更新失敗", f"下載更新檔時發生錯誤：\n{msg}")

        dlg.canceled.connect(worker.cancel)
        worker.progressChanged.connect(on_progress)
        worker.downloadFinished.connect(on_finished)
        worker.downloadFailed.connect(on_failed)
        worker.start()

    def _apply_windows_update_and_restart(self, new_exe_path: str, latest_tag: str) -> None:
        current_exe = sys.executable
        pid = os.getpid()
        bat_path = Path(tempfile.gettempdir()) / f"pdfriend_apply_update_{pid}.bat"
        bat_content = (
            "@echo off\r\n"
            "setlocal\r\n"
            "chcp 65001 >nul\r\n"
            ":wait_loop\r\n"
            f'tasklist /FI "PID eq {pid}" 2>nul | find "{pid}" >nul\r\n'
            "if not errorlevel 1 (\r\n"
            "  ping 127.0.0.1 -n 2 >nul\r\n"
            "  goto wait_loop\r\n"
            ")\r\n"
            f'move /Y "{new_exe_path}" "{current_exe}" >nul\r\n'
            f'start "" "{current_exe}"\r\n'
            'del "%~f0" >nul 2>&1\r\n'
        )
        try:
            bat_path.write_text(bat_content, encoding="utf-8")
            creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
            subprocess.Popen(
                ["cmd.exe", "/C", str(bat_path)],
                creationflags=creation_flags,
                close_fds=True,
            )
        except Exception as exc:
            QMessageBox.critical(
                self,
                "套用更新失敗",
                f"已下載 {latest_tag} 至：\n{new_exe_path}\n\n但無法啟動自動替換程序：{exc}",
            )
            return

        self.statusBar().showMessage(f"正在套用更新 {latest_tag} 並重新啟動 PDFriend...")
        QApplication.quit()

    def _build_shortcuts(self) -> None:
        QShortcut(QKeySequence("Ctrl+O"), self, activated=self._prompt_open_pdf)
        QShortcut(QKeySequence("Ctrl+S"), self, activated=self._save_flattened_pdf)
        QShortcut(QKeySequence("Ctrl+Shift+M"), self, activated=self._export_markdown)
        QShortcut(QKeySequence("Ctrl+P"), self, activated=self._print_pdf)
        QShortcut(QKeySequence("Ctrl+Z"), self, activated=self._undo)
        QShortcut(QKeySequence("Ctrl+Y"), self, activated=self._redo)
        QShortcut(QKeySequence("Ctrl+Shift+Z"), self, activated=self._redo)
        QShortcut(QKeySequence("Ctrl+C"), self, activated=self._copy_selected)
        QShortcut(QKeySequence("Ctrl+V"), self, activated=self._paste_items)
        QShortcut(QKeySequence("Ctrl+="), self, activated=lambda: self._zoom_by(1.2))
        QShortcut(QKeySequence("Ctrl+-"), self, activated=lambda: self._zoom_by(1.0 / 1.2))
        QShortcut(QKeySequence("Alt+Up"), self, activated=lambda: self._move_current_page(-1))
        QShortcut(QKeySequence("Alt+Down"), self, activated=lambda: self._move_current_page(1))

    def keyPressEvent(self, event) -> None:
        focus_widget = QApplication.focusWidget()
        if isinstance(focus_widget, (QLineEdit, QDoubleSpinBox, QSpinBox)):
            if event.key() == Qt.Key.Key_Escape:
                focus_widget.clearFocus()
                self._set_mode(None)
                event.accept()
                return
            super().keyPressEvent(event)
            return

        key = event.key()
        if key == Qt.Key.Key_Space and not event.isAutoRepeat():
            self.view.set_space_panning(True)
            event.accept()
            return

        if not event.modifiers():
            mode_keys = {
                Qt.Key.Key_V: "text_select",
                Qt.Key.Key_F: "form",
                Qt.Key.Key_S: "sign",
                Qt.Key.Key_D: "date",
                Qt.Key.Key_T: "text",
                Qt.Key.Key_P: "draw",
                Qt.Key.Key_C: "punct",
                Qt.Key.Key_W: "whiteout",
                Qt.Key.Key_H: "highlight",
                Qt.Key.Key_X: "crop",
            }
            if key in mode_keys:
                self._set_mode(mode_keys[key])
                event.accept()
                return
            if key == Qt.Key.Key_Escape:
                if self._current_mode == "text_select" and self._selected_text:
                    self._clear_text_selection()
                    event.accept()
                    return
                self._set_mode(None)
                event.accept()
                return
            if key in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
                self._delete_selected()
                event.accept()
                return
            if key == Qt.Key.Key_PageUp:
                self._scroll_to_page(self.current_page_idx - 1)
                event.accept()
                return
            if key == Qt.Key.Key_PageDown:
                self._scroll_to_page(self.current_page_idx + 1)
                event.accept()
                return

        super().keyPressEvent(event)

    def keyReleaseEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Space and not event.isAutoRepeat():
            self.view.set_space_panning(False)
            event.accept()
            return
        super().keyReleaseEvent(event)

    def closeEvent(self, event) -> None:
        if self.dirty:
            ans = QMessageBox.question(
                self,
                "尚未儲存",
                "文件有未儲存的修改，確定要關閉嗎？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if ans != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
        for doc in self.source_docs:
            doc.close()
        super().closeEvent(event)

    def _set_mode(self, mode: str | None) -> None:
        if mode == "sign" and (self.sign_pixmap is None or self.sign_pixmap.isNull()):
            QMessageBox.warning(self, "尚未載入簽名圖", "請先點選「簽名圖檔」選擇你的透明簽名 PNG。")
            mode = None
        self._current_mode = mode
        if mode != "text_select":
            self._clear_text_selection()
        self.view.set_place_mode(mode)
        for key, btn in self.mode_buttons.items():
            btn.setChecked(key == mode)
        self._refresh_icons()

        for item in self.scene.items():
            if isinstance(item, FormFieldItem):
                item.set_highlight_mode(mode == "form")

        hints = {
            "text_select": "文字選取模式：拖曳或雙擊選取頁面文字，Ctrl+C 複製，右鍵可套用螢光筆（按 Esc 清除/結束）",
            "form": "表單填寫模式：點擊藍色框線欄位即可輸入文字、勾選核取方塊或選擇下拉選項（按 Esc 結束）",
            "sign": "簽名模式：點擊頁面放置簽名",
            "date": "日期模式：點擊頁面放置日期",
            "text": "文字模式：點擊頁面輸入並放置文字",
            "draw": "手寫筆模式：拖曳滑鼠自由繪製（按住空白鍵可移動畫布）",
            "check": "勾選記號模式：點擊頁面放置 ✓",
            "cross": "叉號記號模式：點擊頁面放置 ✗",
            "punct": "中文標點模式：點擊頁面連續蓋上所選標點符號（按 Esc 結束）",
            "whiteout": "智慧遮蓋模式：拖曳框選區域，自動取樣周圍文件底色進行遮蓋（純本機像素運算，無需 AI）",
            "highlight": "螢光筆模式：拖曳框選要標記的區域",
            "crop": "裁切模式：拖曳框選保留區域，放開後可選擇套用至全部頁面或僅此頁",
            "pick_color": "吸管取色模式：點擊頁面上任一位置以吸取該處顏色（按 Esc 取消）",
            None: "選取模式：拖曳移動項目、雙擊編輯文字、按住空白鍵拖曳畫布、Ctrl+滾輪縮放",
        }
        self.statusBar().showMessage(hints.get(mode, ""))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self._busy_overlay.isVisible():
            self._busy_overlay.setGeometry(self.rect())

    @contextmanager
    def _busy_notice(
        self,
        message: str,
        *,
        progress_title: str | None = None,
        total: int = 0,
        cancelable: bool = False,
    ):
        """Show a working notice (themed overlay or QProgressDialog) plus wait cursor."""
        self._busy_depth += 1
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        self.statusBar().showMessage(message)

        dlg: QProgressDialog | None = None
        show_overlay = False
        if progress_title is not None:
            cancel_text = "取消" if cancelable else ""
            dlg = QProgressDialog(message, cancel_text, 0, max(0, total), self)
            dlg.setWindowTitle(progress_title)
            dlg.setWindowModality(Qt.WindowModality.WindowModal)
            dlg.setMinimumDuration(0)
            dlg.setMinimumWidth(360)
            dlg.setAutoClose(False)
            dlg.setAutoReset(False)
            if not cancelable:
                dlg.setCancelButton(None)
            dlg.show()
            handle = _BusyHandle(self, dialog=dlg)
        else:
            if not self._busy_overlay.isVisible():
                self._busy_overlay.show_message(message, maximum=max(0, total))
                show_overlay = True
            else:
                self._busy_overlay.set_status(message, maximum=max(0, total))
            handle = _BusyHandle(self, overlay=self._busy_overlay)

        QApplication.processEvents()
        try:
            yield handle
        finally:
            if dlg is not None:
                dlg.close()
                dlg.deleteLater()
            if show_overlay:
                self._busy_overlay.hide()
            QApplication.restoreOverrideCursor()
            self._busy_depth = max(0, self._busy_depth - 1)
            QApplication.processEvents()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._shown_once:
            self._shown_once = True
            QTimer.singleShot(0, self._fit_width)

    def _on_view_resized(self) -> None:
        if self.view.fit_mode == "width":
            self._fit_width()
        elif self.view.fit_mode == "page":
            self._fit_page()

    def _push_undo(self) -> None:
        self._snapshot_all_pages_from_scene()
        self.undo_stack.append((copy.deepcopy(self.page_states), self.current_page_idx))
        if len(self.undo_stack) > MAX_UNDO:
            self.undo_stack.pop(0)
        self.redo_stack.clear()
        self.dirty = True
        self._update_ui_state()

    def _undo(self) -> None:
        if not self.undo_stack:
            return
        self._snapshot_all_pages_from_scene()
        self.redo_stack.append((copy.deepcopy(self.page_states), self.current_page_idx))
        states, page_idx = self.undo_stack.pop()
        self.page_states = states
        self.current_page_idx = min(page_idx, max(0, len(self.page_states) - 1))
        self._rebuild_scene_and_thumbs(scroll_to=self.current_page_idx)
        self._update_ui_state()

    def _redo(self) -> None:
        if not self.redo_stack:
            return
        self._snapshot_all_pages_from_scene()
        self.undo_stack.append((copy.deepcopy(self.page_states), self.current_page_idx))
        states, page_idx = self.redo_stack.pop()
        self.page_states = states
        self.current_page_idx = min(page_idx, max(0, len(self.page_states) - 1))
        self._rebuild_scene_and_thumbs(scroll_to=self.current_page_idx)
        self._update_ui_state()

    def _prompt_open_pdf(self) -> None:
        start_dir = str(self.pdf_path.parent) if self.pdf_path else default_desktop_dir()
        path, _ = QFileDialog.getOpenFileName(
            self,
            "選擇 PDF",
            start_dir,
            "PDF Files (*.pdf)",
        )
        if path:
            self.open_pdf(Path(path))

    def _prompt_insert_pdf(self) -> None:
        if not self.page_states:
            return
        start_dir = str(self.pdf_path.parent) if self.pdf_path else default_desktop_dir()
        path, _ = QFileDialog.getOpenFileName(
            self,
            "插入 PDF 頁面",
            start_dir,
            "PDF Files (*.pdf)",
        )
        if path:
            self._append_pdf(Path(path), insert_after=self.current_page_idx)

    def _prompt_sign_png(self) -> None:
        sync_pics = Path.home() / "Sync" / "Pictures"
        if self.sign_path:
            start_dir = str(Path(self.sign_path).parent)
        elif sync_pics.is_dir():
            start_dir = str(sync_pics)
        else:
            start_dir = default_desktop_dir()
        path, _ = QFileDialog.getOpenFileName(
            self,
            "選擇簽名圖片",
            start_dir,
            "Images (*.png *.jpg *.jpeg *.webp)",
        )
        if path:
            pix = QPixmap(path)
            if pix.isNull():
                QMessageBox.warning(self, "讀取失敗", "無法讀取所選圖片。")
                return
            self.sign_path = path
            self.sign_pixmap = pix
            self.statusBar().showMessage(f"已載入簽名圖檔：{path}", 5000)

    def open_pdf(self, path: Path) -> None:
        try:
            doc = fitz.open(str(path))
            if doc.page_count == 0:
                raise ValueError("PDF 沒有任何頁面")
        except Exception as exc:
            QMessageBox.critical(self, "開啟 PDF 失敗", str(exc))
            return

        for old in self.source_docs:
            old.close()
        self.source_docs = [doc]
        self.pdf_path = path
        self.page_states = [PageState(source_doc_idx=0, source_page_idx=i) for i in range(doc.page_count)]
        self.current_page_idx = 0
        self.undo_stack.clear()
        self.redo_stack.clear()
        self.dirty = False
        self.view.fit_mode = "width"
        self.setWindowTitle(f"PDFriend v{APP_VERSION} — {path.name}")
        with self._busy_notice(f"正在開啟 {path.name}...", total=doc.page_count) as notice:
            self._rebuild_scene_and_thumbs(scroll_to=0, notice=notice)
        QTimer.singleShot(0, self._fit_width)
        self._update_ui_state()
        form_cnt = self._count_fillable_widgets()
        if form_cnt > 0:
            self.statusBar().showMessage(
                f"已開啟 {path.name}（偵測到 {form_cnt} 個可填寫表單欄位，按 F 切換表單模式或直接點擊欄位填寫）",
                7000,
            )

    def _append_pdf(self, path: Path, insert_after: int | None = None) -> None:
        try:
            doc = fitz.open(str(path))
            if doc.page_count == 0:
                raise ValueError("PDF 沒有任何頁面")
        except Exception as exc:
            QMessageBox.critical(self, "插入 PDF 失敗", str(exc))
            return

        self._push_undo()
        doc_idx = len(self.source_docs)
        self.source_docs.append(doc)
        new_states = [PageState(source_doc_idx=doc_idx, source_page_idx=i) for i in range(doc.page_count)]
        if insert_after is None:
            self.page_states.extend(new_states)
            target = len(self.page_states) - len(new_states)
        else:
            pos = insert_after + 1
            self.page_states[pos:pos] = new_states
            target = pos
        with self._busy_notice(f"正在插入 {path.name}...", total=len(self.page_states)) as notice:
            self._rebuild_scene_and_thumbs(scroll_to=target, notice=notice)
        self._update_ui_state()
        self.statusBar().showMessage(f"已插入 {path.name}（{doc.page_count} 頁）", 5000)

    def _get_page_pdf_rect(self, state: PageState) -> fitz.Rect:
        src_page = self.source_docs[state.source_doc_idx].load_page(state.source_page_idx)
        rect = fitz.Rect(src_page.rect)
        w, h = (rect.height, rect.width) if state.rotation % 180 != 0 else (rect.width, rect.height)
        l, t, r, b = state.crop_margins
        return fitz.Rect(0, 0, max(36.0, w - l - r), max(36.0, h - t - b))

    def _render_state_qimage(self, state: PageState, scale: float) -> QImage:
        src_page = self.source_docs[state.source_doc_idx].load_page(state.source_page_idx)
        mat = fitz.Matrix(scale, scale)
        if state.rotation:
            mat = mat.prerotate(state.rotation)
        pix = src_page.get_pixmap(matrix=mat, alpha=False)
        qimg = QImage(pix.samples, pix.width, pix.height, pix.stride, QImage.Format.Format_RGB888).copy()
        if any(m > 0 for m in state.crop_margins):
            l, t, r, b = state.crop_margins
            cx = max(0, int(round(l * scale)))
            cy = max(0, int(round(t * scale)))
            cw = max(1, pix.width - int(round((l + r) * scale)))
            ch = max(1, pix.height - int(round((t + b) * scale)))
            qimg = qimg.copy(cx, cy, cw, ch)
        return qimg

    def _rebuild_scene_and_thumbs(
        self,
        scroll_to: int | None = None,
        notice: _BusyHandle | None = None,
    ) -> None:
        self._text_sel_items.clear()
        self._text_sel_anchor = None
        self._text_sel_end = None
        self._selected_text = ""
        self._selected_word_rects.clear()
        self._page_words_cache.clear()
        self.scene.clear()
        self.page_layouts.clear()
        if not self.page_states:
            return

        pdf_rects = [self._get_page_pdf_rect(st) for st in self.page_states]
        max_w_sc = max(r.width * RENDER_SCALE for r in pdf_rects)

        y_cursor = PAGE_GAP
        for idx, (state, pdf_rect) in enumerate(zip(self.page_states, pdf_rects)):
            w_sc = pdf_rect.width * RENDER_SCALE
            h_sc = pdf_rect.height * RENDER_SCALE
            x_sc = (max_w_sc - w_sc) / 2.0 + PAGE_GAP
            scene_rect = QRectF(x_sc, y_cursor, w_sc, h_sc)

            # Page shadow & white sheet
            shadow = self.scene.addRect(
                scene_rect.translated(6.0, 6.0),
                QPen(Qt.PenStyle.NoPen),
                QBrush(QColor(20, 22, 26, 160)),
            )
            shadow.setZValue(-2)
            sheet = self.scene.addRect(
                scene_rect,
                QPen(QColor(180, 184, 192), 1.0),
                QBrush(Qt.GlobalColor.white),
            )
            sheet.setZValue(-1)

            layout = PageLayoutInfo(page_idx=idx, scene_rect=scene_rect, pdf_rect=pdf_rect)
            self.page_layouts.append(layout)
            self._populate_page_items(idx)
            y_cursor += h_sc + PAGE_GAP

        total_w = max_w_sc + PAGE_GAP * 2.0
        self.scene.setSceneRect(0.0, 0.0, total_w, y_cursor)

        self._rebuild_thumbnails(notice=notice)
        self._render_visible_pages()

        if scroll_to is not None and 0 <= scroll_to < len(self.page_layouts):
            self._scroll_to_page(scroll_to)

    def _populate_page_items(self, page_idx: int) -> None:
        layout = self.page_layouts[page_idx]
        state = self.page_states[page_idx]
        ox, oy = layout.scene_rect.x(), layout.scene_rect.y()

        for it in state.items:
            t = it["type"]
            if t == "sign":
                pm = QPixmap(it["path"])
                if pm.isNull():
                    continue
                item = SignStampItem(pm, it["w"] * RENDER_SCALE, it["h"] * RENDER_SCALE, it["path"], page_idx)
                item.setPos(ox + it["x"] * RENDER_SCALE, oy + it["y"] * RENDER_SCALE)
                item.setZValue(10)
                item.changed.connect(self._on_item_mutated)
                self.scene.addItem(item)
            elif t in ("text", "date"):
                item = TextStampItem(
                    it["text"],
                    it["fontsize"],
                    tuple(it["color"]),
                    page_idx,
                    bg_rgb=tuple(it["bg_color"]) if it.get("bg_color") is not None else None,
                    auto_bg=it.get("auto_bg", False),
                )
                item.setPos(ox + it["x"] * RENDER_SCALE, oy + it["y"] * RENDER_SCALE)
                item.setZValue(11)
                item.changed.connect(lambda it_ref=item: self._on_text_mutated(it_ref))
                item.editRequested.connect(self._edit_text_item_dialog)
                self.scene.addItem(item)
            elif t == "rect":
                item = RectStampItem(
                    it["w"] * RENDER_SCALE,
                    it["h"] * RENDER_SCALE,
                    tuple(it["fill_color"]),
                    it["opacity"],
                    page_idx,
                    auto_bg=it.get("auto_bg", False),
                )
                item.setPos(ox + it["x"] * RENDER_SCALE, oy + it["y"] * RENDER_SCALE)
                item.setZValue(8 if it["opacity"] < 1.0 else 9)
                item.changed.connect(lambda it_ref=item: self._on_rect_mutated(it_ref))
                self.scene.addItem(item)
            elif t == "draw":
                local_pts = [(px * RENDER_SCALE, py * RENDER_SCALE) for px, py in it["points"]]
                item = DrawStrokeItem(
                    local_pts,
                    tuple(it["color"]),
                    it["width"],
                    page_idx,
                    on_changed=self._on_item_mutated,
                )
                item.setPos(ox, oy)
                item.setZValue(12)
                self.scene.addItem(item)

        self._populate_page_form_fields(page_idx)

    _FILLABLE_WIDGET_TYPES = {
        fitz.PDF_WIDGET_TYPE_TEXT,
        fitz.PDF_WIDGET_TYPE_CHECKBOX,
        fitz.PDF_WIDGET_TYPE_RADIOBUTTON,
        fitz.PDF_WIDGET_TYPE_COMBOBOX,
        fitz.PDF_WIDGET_TYPE_LISTBOX,
    }

    def _count_fillable_widgets(self) -> int:
        total = 0
        for st in self.page_states:
            src_page = self.source_docs[st.source_doc_idx].load_page(st.source_page_idx)
            for w in src_page.widgets():
                if w.field_type in self._FILLABLE_WIDGET_TYPES and not (w.field_flags & fitz.PDF_FIELD_IS_READ_ONLY):
                    total += 1
        return total

    def _populate_page_form_fields(self, page_idx: int) -> None:
        layout = self.page_layouts[page_idx]
        state = self.page_states[page_idx]
        ox, oy = layout.scene_rect.x(), layout.scene_rect.y()
        src_page = self.source_docs[state.source_doc_idx].load_page(state.source_page_idx)
        src_rect = src_page.rect

        for w_idx, w in enumerate(src_page.widgets()):
            if w.field_type not in self._FILLABLE_WIDGET_TYPES:
                continue
            if w.field_flags & fitz.PDF_FIELD_IS_READ_ONLY:
                continue
            disp_rect = _widget_rect_to_disp(w.rect, src_rect, state.rotation, state.crop_margins)
            if disp_rect is None:
                continue
            rect_sc = QRectF(
                ox + disp_rect.x() * RENDER_SCALE,
                oy + disp_rect.y() * RENDER_SCALE,
                disp_rect.width() * RENDER_SCALE,
                disp_rect.height() * RENDER_SCALE,
            )
            is_modified = w_idx in state.form_values
            if is_modified:
                val = state.form_values[w_idx]
            elif w.field_type in (fitz.PDF_WIDGET_TYPE_CHECKBOX, fitz.PDF_WIDGET_TYPE_RADIOBUTTON):
                val = _is_widget_checked(w)
            else:
                val = str(w.field_value or "")

            tc = tuple(float(c) for c in (w.text_color or (0.0, 0.0, 0.0)))
            if len(tc) != 3:
                tc = (0.0, 0.0, 0.0)
            multiline = bool(w.field_flags & fitz.PDF_TX_FIELD_IS_MULTILINE)
            ff_item = FormFieldItem(
                page_idx=page_idx,
                widget_idx=w_idx,
                field_type=w.field_type,
                field_name=w.field_name or "",
                field_label=w.field_label or "",
                rect_sc=rect_sc,
                current_value=val,
                is_modified=is_modified,
                fontsize_pt=float(w.text_fontsize or 0.0),
                text_color=tc,
                multiline=multiline,
                highlight_mode=(self._current_mode == "form"),
            )
            ff_item.setZValue(7)
            ff_item.clicked.connect(self._on_form_field_clicked)
            self.scene.addItem(ff_item)

    def _find_form_item(self, page_idx: int, widget_idx: int) -> FormFieldItem | None:
        for item in self.scene.items():
            if isinstance(item, FormFieldItem) and item.page_idx == page_idx and item.widget_idx == widget_idx:
                return item
        return None

    def _prompt_form_text(self, title: str, initial: str, multiline: bool) -> tuple[str, bool]:
        dlg = QDialog(self)
        dlg.setWindowTitle(title)
        dlg.setMinimumWidth(360)
        layout = QVBoxLayout(dlg)
        if multiline:
            editor = QPlainTextEdit(initial)
            editor.setMinimumHeight(110)
            layout.addWidget(editor)
        else:
            editor = QLineEdit(initial)
            editor.selectAll()
            layout.addWidget(editor)
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(dlg.accept)
        btns.rejected.connect(dlg.reject)
        layout.addWidget(btns)
        editor.setFocus()
        if dlg.exec() == QDialog.DialogCode.Accepted:
            return (editor.toPlainText() if multiline else editor.text()), True
        return initial, False

    def _on_form_field_clicked(self, page_idx: int, widget_idx: int) -> None:
        if not (0 <= page_idx < len(self.page_states)):
            return
        state = self.page_states[page_idx]
        src_page = self.source_docs[state.source_doc_idx].load_page(state.source_page_idx)
        widgets = list(src_page.widgets())
        if not (0 <= widget_idx < len(widgets)):
            return
        w = widgets[widget_idx]
        title = w.field_label or w.field_name or "填寫表單欄位"

        if w.field_type == fitz.PDF_WIDGET_TYPE_CHECKBOX:
            cur = bool(state.form_values[widget_idx]) if widget_idx in state.form_values else _is_widget_checked(w)
            new_val = not cur
            self._push_undo()
            state.form_values[widget_idx] = new_val
            ff_item = self._find_form_item(page_idx, widget_idx)
            if ff_item is not None:
                ff_item.set_value(new_val)
            self.dirty = True
            self._update_ui_state()

        elif w.field_type == fitz.PDF_WIDGET_TYPE_RADIOBUTTON:
            self._push_undo()
            group_name = w.field_name or ""
            for idx_other, other in enumerate(widgets):
                if other.field_type == fitz.PDF_WIDGET_TYPE_RADIOBUTTON and (other.field_name or "") == group_name:
                    is_target = idx_other == widget_idx
                    state.form_values[idx_other] = is_target
                    ff_other = self._find_form_item(page_idx, idx_other)
                    if ff_other is not None:
                        ff_other.set_value(is_target)
            self.dirty = True
            self._update_ui_state()

        elif w.field_type in (fitz.PDF_WIDGET_TYPE_COMBOBOX, fitz.PDF_WIDGET_TYPE_LISTBOX):
            choices = [str(c) for c in (w.choice_values or [])]
            cur = str(state.form_values[widget_idx]) if widget_idx in state.form_values else str(w.field_value or "")
            editable = bool(w.field_flags & fitz.PDF_CH_FIELD_IS_EDIT)
            if choices:
                cur_idx = choices.index(cur) if cur in choices else 0
                chosen, ok = QInputDialog.getItem(self, title, "請選擇項目：", choices, cur_idx, editable)
            else:
                chosen, ok = self._prompt_form_text(title, cur, multiline=False)
            if ok:
                self._push_undo()
                state.form_values[widget_idx] = chosen
                ff_item = self._find_form_item(page_idx, widget_idx)
                if ff_item is not None:
                    ff_item.set_value(chosen)
                self.dirty = True
                self._update_ui_state()

        elif w.field_type == fitz.PDF_WIDGET_TYPE_TEXT:
            cur = str(state.form_values[widget_idx]) if widget_idx in state.form_values else str(w.field_value or "")
            multiline = bool(w.field_flags & fitz.PDF_TX_FIELD_IS_MULTILINE)
            new_text, ok = self._prompt_form_text(title, cur, multiline=multiline)
            if ok:
                self._push_undo()
                state.form_values[widget_idx] = new_text
                ff_item = self._find_form_item(page_idx, widget_idx)
                if ff_item is not None:
                    ff_item.set_value(new_text)
                self.dirty = True
                self._update_ui_state()

    def _snapshot_all_pages_from_scene(self) -> None:
        if not self.page_layouts:
            return
        per_page: list[list[dict]] = [[] for _ in self.page_states]
        for item in self.scene.items():
            if not isinstance(item, (SignStampItem, TextStampItem, RectStampItem, DrawStrokeItem)):
                continue
            center = item.sceneBoundingRect().center()
            page_idx = self._page_idx_at_point(center)
            if page_idx is None:
                page_idx = min(max(0, item.page_idx), len(self.page_layouts) - 1)
            item.page_idx = page_idx
            layout = self.page_layouts[page_idx]
            ox, oy = layout.scene_rect.x(), layout.scene_rect.y()
            pos = item.pos()

            if isinstance(item, SignStampItem):
                per_page[page_idx].append({
                    "type": "sign",
                    "x": (pos.x() - ox) / RENDER_SCALE,
                    "y": (pos.y() - oy) / RENDER_SCALE,
                    "w": item._width / RENDER_SCALE,
                    "h": item._height / RENDER_SCALE,
                    "path": item.sign_path,
                })
            elif isinstance(item, TextStampItem):
                per_page[page_idx].append({
                    "type": "text",
                    "x": (pos.x() - ox) / RENDER_SCALE,
                    "y": (pos.y() - oy) / RENDER_SCALE,
                    "text": item.text,
                    "fontsize": item.fontsize_pt,
                    "color": item.color_rgb,
                    "bg_color": item.bg_rgb,
                    "auto_bg": item.auto_bg,
                })
            elif isinstance(item, RectStampItem):
                per_page[page_idx].append({
                    "type": "rect",
                    "x": (pos.x() - ox) / RENDER_SCALE,
                    "y": (pos.y() - oy) / RENDER_SCALE,
                    "w": item._width / RENDER_SCALE,
                    "h": item._height / RENDER_SCALE,
                    "fill_color": item.fill_rgb,
                    "opacity": item.opacity,
                    "auto_bg": item.auto_bg,
                })
            elif isinstance(item, DrawStrokeItem):
                dx = (pos.x() - ox) / RENDER_SCALE
                dy = (pos.y() - oy) / RENDER_SCALE
                pts = [(px / RENDER_SCALE + dx, py / RENDER_SCALE + dy) for px, py in item.local_points]
                per_page[page_idx].append({
                    "type": "draw",
                    "points": pts,
                    "color": item.color_rgb,
                    "width": item.width_pt,
                })

        for idx, items in enumerate(per_page):
            self.page_states[idx].items = items

    def _on_item_mutated(self) -> None:
        self._snapshot_all_pages_from_scene()
        self.dirty = True

    def _sample_background_color(self, page_idx: int, scene_rect: QRectF) -> tuple[float, float, float]:
        """Sample the surrounding paper background color around scene_rect using local pixel math (no AI)."""
        if not (0 <= page_idx < len(self.page_layouts)):
            return (1.0, 1.0, 1.0)
        layout = self.page_layouts[page_idx]
        if layout.bg_item is None:
            return (1.0, 1.0, 1.0)
        qimg = layout.bg_item.pixmap().toImage()
        w, h = qimg.width(), qimg.height()
        if w <= 0 or h <= 0:
            return (1.0, 1.0, 1.0)

        ox, oy = layout.scene_rect.x(), layout.scene_rect.y()
        x0 = max(0, min(w - 1, int(round(scene_rect.left() - ox))))
        y0 = max(0, min(h - 1, int(round(scene_rect.top() - oy))))
        x1 = max(0, min(w - 1, int(round(scene_rect.right() - ox))))
        y1 = max(0, min(h - 1, int(round(scene_rect.bottom() - oy))))

        ring = 4
        coords: list[tuple[int, int]] = []
        step_x = max(1, (x1 - x0) // 24)
        step_y = max(1, (y1 - y0) // 24)
        for px in range(max(0, x0 - ring), min(w, x1 + ring + 1), step_x):
            for dy in (y0 - ring, y0 - 2, y1 + 2, y1 + ring):
                if 0 <= dy < h:
                    coords.append((px, dy))
        for py in range(max(0, y0 - ring), min(h, y1 + ring + 1), step_y):
            for dx in (x0 - ring, x0 - 2, x1 + 2, x1 + ring):
                if 0 <= dx < w:
                    coords.append((dx, py))

        if not coords:
            return (1.0, 1.0, 1.0)

        samples = []
        for px, py in coords:
            c = qimg.pixelColor(px, py)
            r, g, b = c.red(), c.green(), c.blue()
            lum = 0.299 * r + 0.587 * g + 0.114 * b
            samples.append((lum, r, g, b))

        # Keep the brighter half of border pixels so dark text/lines touching the edge don't skew paper color
        samples.sort(key=lambda t: t[0])
        bright = samples[len(samples) // 2 :] or samples
        rs = sorted(t[1] for t in bright)
        gs = sorted(t[2] for t in bright)
        bs = sorted(t[3] for t in bright)
        mid = len(bright) // 2
        return (rs[mid] / 255.0, gs[mid] / 255.0, bs[mid] / 255.0)

    def _on_text_mutated(self, item: TextStampItem) -> None:
        if item.auto_bg:
            rect = QRectF(item.pos().x(), item.pos().y(), item._rect.width(), item._rect.height())
            page_idx = self._page_idx_at_point(rect.center())
            if page_idx is not None:
                item.page_idx = page_idx
                item.set_bg_rgb(self._sample_background_color(page_idx, rect))
        self._on_item_mutated()

    def _on_rect_mutated(self, item: RectStampItem) -> None:
        if item.auto_bg and item.opacity >= 1.0:
            rect = QRectF(item.pos().x(), item.pos().y(), item._width, item._height)
            page_idx = self._page_idx_at_point(rect.center())
            if page_idx is not None:
                item.page_idx = page_idx
                item.set_fill_rgb(self._sample_background_color(page_idx, rect))
        self._on_item_mutated()

    def _page_idx_at_point(self, scene_pos: QPointF) -> int | None:
        for layout in self.page_layouts:
            if layout.scene_rect.contains(scene_pos):
                return layout.page_idx
        return None

    def _on_viewport_changed(self) -> None:
        self._render_timer.start()
        self._sync_current_page_from_scroll()

    def _render_visible_pages(self) -> None:
        if not self.page_layouts:
            return
        vp_rect = self.view.mapToScene(self.view.viewport().rect()).boundingRect()
        margin = vp_rect.height() * 0.6
        expanded = vp_rect.adjusted(0, -margin, 0, margin)

        for layout in self.page_layouts:
            if layout.rendered or not layout.scene_rect.intersects(expanded):
                continue
            state = self.page_states[layout.page_idx]
            qimg = self._render_state_qimage(state, RENDER_SCALE)
            bg = QGraphicsPixmapItem(QPixmap.fromImage(qimg))
            bg.setTransformationMode(Qt.TransformationMode.SmoothTransformation)
            bg.setPos(layout.scene_rect.topLeft())
            bg.setZValue(0)
            self.scene.addItem(bg)
            layout.bg_item = bg
            layout.rendered = True

    def _sync_current_page_from_scroll(self) -> None:
        if not self.page_layouts or self._syncing_page_ui:
            return
        center_scene = self.view.mapToScene(self.view.viewport().rect().center())
        best_idx = 0
        best_dist = float("inf")
        for layout in self.page_layouts:
            cy = layout.scene_rect.center().y()
            dist = abs(cy - center_scene.y())
            if dist < best_dist:
                best_dist = dist
                best_idx = layout.page_idx
        if best_idx != self.current_page_idx:
            self.current_page_idx = best_idx
            self._update_page_indicators()

    def _update_page_indicators(self) -> None:
        self._syncing_page_ui = True
        total = len(self.page_states)
        self.spin_page.setMaximum(max(1, total))
        self.spin_page.setValue(self.current_page_idx + 1 if total else 1)
        self.lbl_total_pages.setText(f" / {total} ")
        self.btn_prev.setEnabled(total > 0 and self.current_page_idx > 0)
        self.btn_next.setEnabled(total > 0 and self.current_page_idx + 1 < total)
        if 0 <= self.current_page_idx < self.list_thumbs.count():
            self.list_thumbs.setCurrentRow(self.current_page_idx)
        self._syncing_page_ui = False

    def _scroll_to_page(self, idx: int) -> None:
        if not (0 <= idx < len(self.page_layouts)):
            return
        self.current_page_idx = idx
        self._update_page_indicators()
        rect = self.page_layouts[idx].scene_rect
        self.view.centerOn(rect.center().x(), rect.top() + min(rect.height() * 0.45, 300.0))
        self._render_visible_pages()

    def _on_page_spin_changed(self, value: int) -> None:
        if self._syncing_page_ui:
            return
        self._scroll_to_page(value - 1)

    def _on_thumb_selected(self, row: int) -> None:
        if self._syncing_page_ui or row < 0:
            return
        self._scroll_to_page(row)

    def _rebuild_thumbnails(self, notice: _BusyHandle | None = None) -> None:
        total = len(self.page_states)
        own_ctx = None
        if notice is None and total >= 8:
            own_ctx = self._busy_notice(f"正在產生縮圖 (0/{total})...", total=total)
            notice = own_ctx.__enter__()
        try:
            self._syncing_page_ui = True
            self.list_thumbs.clear()
            for idx, state in enumerate(self.page_states):
                if notice is not None and (idx == 0 or (idx + 1) % 2 == 0 or idx + 1 == total):
                    notice.update(f"正在產生頁面縮圖（{idx + 1}/{total}）...", value=idx + 1, maximum=total)
                qimg = self._render_state_qimage(state, 0.28)
                item = QListWidgetItem(QIcon(QPixmap.fromImage(qimg)), f"第 {idx + 1} 頁")
                self.list_thumbs.addItem(item)
            if 0 <= self.current_page_idx < self.list_thumbs.count():
                self.list_thumbs.setCurrentRow(self.current_page_idx)
            self._syncing_page_ui = False
        finally:
            if own_ctx is not None:
                own_ctx.__exit__(None, None, None)

    def _move_current_page(self, delta: int) -> None:
        if not self.page_states:
            return
        target = self.current_page_idx + delta
        if not (0 <= target < len(self.page_states)):
            return
        self._push_undo()
        self.page_states[self.current_page_idx], self.page_states[target] = (
            self.page_states[target],
            self.page_states[self.current_page_idx],
        )
        self.current_page_idx = target
        self._rebuild_scene_and_thumbs(scroll_to=target)
        self._update_ui_state()

    def _prompt_swap_page(self) -> None:
        total = len(self.page_states)
        if total < 2:
            return
        target_num, ok = QInputDialog.getInt(
            self,
            "交換頁面",
            f"將第 {self.current_page_idx + 1} 頁與哪一頁交換？(1 - {total})",
            value=min(total, self.current_page_idx + 2 if self.current_page_idx + 1 < total else 1),
            minValue=1,
            maxValue=total,
        )
        if not ok:
            return
        target = target_num - 1
        if target == self.current_page_idx:
            return
        self._push_undo()
        self.page_states[self.current_page_idx], self.page_states[target] = (
            self.page_states[target],
            self.page_states[self.current_page_idx],
        )
        self.current_page_idx = target
        self._rebuild_scene_and_thumbs(scroll_to=target)
        self._update_ui_state()

    def _rotate_current_page(self, delta_deg: int) -> None:
        if not self.page_states:
            return
        self._push_undo()
        state = self.page_states[self.current_page_idx]
        old_rect = self._get_page_pdf_rect(state)
        state.rotation = (state.rotation + delta_deg) % 360

        # Transform overlay coordinates to stay aligned with rotated page content
        w, h = old_rect.width, old_rect.height
        steps = (delta_deg // 90) % 4
        for _ in range(steps):
            l, t, r, b = state.crop_margins
            state.crop_margins = (b, l, t, r)
            for it in state.items:
                if it["type"] in ("sign", "rect"):
                    nx = h - (it["y"] + it["h"])
                    ny = it["x"]
                    it["x"], it["y"] = nx, ny
                    it["w"], it["h"] = it["h"], it["w"]
                elif it["type"] in ("text", "date"):
                    it["x"], it["y"] = h - it["y"], it["x"]
                elif it["type"] == "draw":
                    it["points"] = [(h - py, px) for px, py in it["points"]]
            w, h = h, w

        self._rebuild_scene_and_thumbs(scroll_to=self.current_page_idx)
        self._update_ui_state()

    def _delete_current_page(self) -> None:
        if len(self.page_states) <= 1:
            QMessageBox.information(self, "無法刪除", "PDF 至少需保留一頁。")
            return
        ans = QMessageBox.question(
            self,
            "刪除頁面",
            f"確定要刪除第 {self.current_page_idx + 1} 頁嗎？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        self._push_undo()
        self.page_states.pop(self.current_page_idx)
        self.current_page_idx = min(self.current_page_idx, len(self.page_states) - 1)
        self._rebuild_scene_and_thumbs(scroll_to=self.current_page_idx)
        self._update_ui_state()

    def _on_canvas_clicked(self, scene_pos: QPointF) -> None:
        page_idx = self._page_idx_at_point(scene_pos)
        if page_idx is None:
            return
        mode = self.view.place_mode
        layout = self.page_layouts[page_idx]

        if mode == "pick_color":
            if layout.bg_item is not None and self._pick_target_rects:
                qimg = layout.bg_item.pixmap().toImage()
                px = max(0, min(qimg.width() - 1, int(round(scene_pos.x() - layout.scene_rect.left()))))
                py = max(0, min(qimg.height() - 1, int(round(scene_pos.y() - layout.scene_rect.top()))))
                c = qimg.pixelColor(px, py)
                rgb = (c.redF(), c.greenF(), c.blueF())
                self._push_undo()
                for r_item in self._pick_target_rects:
                    r_item.auto_bg = False
                    r_item.set_fill_rgb(rgb)
                self._snapshot_all_pages_from_scene()
            self._pick_target_rects.clear()
            self._set_mode(None)
            return

        if mode == "sign" and self.sign_pixmap and not self.sign_pixmap.isNull():
            self._push_undo()
            default_w_pt = min(145.0, layout.pdf_rect.width * 0.28)
            aspect = self.sign_pixmap.width() / max(1, self.sign_pixmap.height())
            w_sc = default_w_pt * RENDER_SCALE
            h_sc = w_sc / aspect
            item = SignStampItem(self.sign_pixmap, w_sc, h_sc, self.sign_path, page_idx)
            item.setPos(scene_pos.x() - w_sc / 2.0, scene_pos.y() - h_sc / 2.0)
            item.setZValue(10)
            item.changed.connect(self._on_item_mutated)
            self.scene.addItem(item)
            self.scene.clearSelection()
            item.setSelected(True)
            self._snapshot_all_pages_from_scene()
            self._set_mode(None)
            return

        if mode in ("date", "text", "check", "cross", "punct"):
            color = self.COLORS.get(self.combo_color.currentText(), (0.0, 0.0, 0.0))
            size = self.spin_fontsize.value()
            if mode == "date":
                text = self.edit_date.text().strip() or datetime.date.today().strftime("%Y-%m-%d")
            elif mode == "check":
                text = "✓"
                size = max(size, 16.0)
            elif mode == "cross":
                text = "✗"
                size = max(size, 16.0)
            elif mode == "punct":
                text = self.combo_punct.currentText()
            else:
                text, ok = QInputDialog.getMultiLineText(self, "輸入文字", "輸入要寫入 PDF 的文字：", text="")
                if not ok or not text.strip():
                    return
                text = text.strip()

            self._push_undo()
            is_punct = mode == "punct"
            item = TextStampItem(text, size, color, page_idx, auto_bg=is_punct)
            if is_punct:
                pos_x = scene_pos.x() - item._rect.width() / 2.0
                pos_y = scene_pos.y() - item._rect.height() / 2.0
                item.setPos(pos_x, pos_y)
                bg_rgb = self._sample_background_color(
                    page_idx,
                    QRectF(pos_x, pos_y, item._rect.width(), item._rect.height()),
                )
                item.set_bg_rgb(bg_rgb)
            else:
                item.setPos(scene_pos.x(), scene_pos.y() - item._rect.height() / 2.0)
            item.setZValue(11)
            item.changed.connect(lambda it_ref=item: self._on_text_mutated(it_ref))
            item.editRequested.connect(self._edit_text_item_dialog)
            self.scene.addItem(item)
            self.scene.clearSelection()
            item.setSelected(True)
            self._snapshot_all_pages_from_scene()
            if mode in ("date", "text"):
                self._set_mode(None)

    def _on_stroke_finished(self, scene_points: list[QPointF]) -> None:
        page_idx = self._page_idx_at_point(scene_points[0])
        if page_idx is None:
            for pt in scene_points[1:]:
                page_idx = self._page_idx_at_point(pt)
                if page_idx is not None:
                    break
        if page_idx is None:
            return
        self._push_undo()
        layout = self.page_layouts[page_idx]
        ox, oy = layout.scene_rect.x(), layout.scene_rect.y()
        local_pts = [(p.x() - ox, p.y() - oy) for p in scene_points]
        color = self.COLORS.get(self.combo_color.currentText(), (0.0, 0.0, 0.0))
        width_pt = self.spin_penwidth.value()
        item = DrawStrokeItem(local_pts, color, width_pt, page_idx, on_changed=self._on_item_mutated)
        item.setPos(ox, oy)
        item.setZValue(12)
        self.scene.addItem(item)
        self._snapshot_all_pages_from_scene()

    def _apply_crop_delta(self, state: PageState, dl: float, dt: float, dr: float, db: float) -> None:
        old_l, old_t, old_r, old_b = state.crop_margins
        state.crop_margins = (old_l + dl, old_t + dt, old_r + dr, old_b + db)
        for it in state.items:
            if "x" in it and "y" in it:
                it["x"] -= dl
                it["y"] -= dt
            elif it["type"] == "draw":
                it["points"] = [(px - dl, py - dt) for px, py in it["points"]]

    def _detect_black_border_margins(self, state: PageState) -> tuple[float, float, float, float]:
        qimg = self._render_state_qimage(state, 1.0)
        w, h = qimg.width(), qimg.height()
        if w < 100 or h < 100:
            return (0.0, 0.0, 0.0, 0.0)

        def is_dark_line(coords: list[tuple[int, int]]) -> bool:
            bright = 0
            for px, py in coords:
                c = qimg.pixelColor(px, py)
                lum = 0.299 * c.red() + 0.587 * c.green() + 0.114 * c.blue()
                if lum > 120:
                    bright += 1
            return bright < len(coords) * 0.25

        xs = [int(w * (0.12 + 0.76 * i / 23)) for i in range(24)]
        ys = [int(h * (0.12 + 0.76 * i / 23)) for i in range(24)]
        max_x, max_y = int(w * 0.30), int(h * 0.30)

        top = 0
        while top < max_y and is_dark_line([(x, top) for x in xs]):
            top += 1
        bottom = 0
        while bottom < max_y and is_dark_line([(x, h - 1 - bottom) for x in xs]):
            bottom += 1
        left = 0
        while left < max_x and is_dark_line([(left, y) for y in ys]):
            left += 1
        right = 0
        while right < max_x and is_dark_line([(w - 1 - right, y) for y in ys]):
            right += 1

        pad = 2.0
        dl = min(left + pad, max_x) if left > 0 else 0.0
        dt = min(top + pad, max_y) if top > 0 else 0.0
        dr = min(right + pad, max_x) if right > 0 else 0.0
        db = min(bottom + pad, max_y) if bottom > 0 else 0.0
        if w - dl - dr < 72.0 or h - dt - db < 72.0:
            return (0.0, 0.0, 0.0, 0.0)
        return (dl, dt, dr, db)

    def _auto_crop_all_pages(self) -> None:
        if not self.page_states:
            return
        total = len(self.page_states)
        detected: list[tuple[PageState, tuple[float, float, float, float]]] = []
        canceled = False
        with self._busy_notice(
            f"正在偵測黑邊（0/{total}）...",
            progress_title="自動裁切黑邊",
            total=total,
            cancelable=True,
        ) as notice:
            for idx, state in enumerate(self.page_states):
                if notice.was_canceled():
                    canceled = True
                    break
                notice.update(f"正在偵測黑邊（第 {idx + 1}/{total} 頁）...", value=idx + 1)
                margins = self._detect_black_border_margins(state)
                if any(m > 0 for m in margins):
                    detected.append((state, margins))

        if canceled:
            self.statusBar().showMessage("已取消自動裁切黑邊", 4000)
            return
        if not detected:
            self.statusBar().showMessage("未偵測到明顯的黑邊需要裁切", 4000)
            return

        self._push_undo()
        for state, (dl, dt, dr, db) in detected:
            self._apply_crop_delta(state, dl, dt, dr, db)
        cropped_count = len(detected)
        with self._busy_notice("正在更新頁面顯示...", total=total) as notice:
            self._rebuild_scene_and_thumbs(scroll_to=self.current_page_idx, notice=notice)
        self._update_ui_state()
        self.statusBar().showMessage(f"已自動裁除 {cropped_count} 頁的黑邊（Ctrl+Z 可復原）", 6000)

    def _on_rect_finished(self, scene_rect: QRectF, mode: str) -> None:
        page_idx = self._page_idx_at_point(scene_rect.center())
        if page_idx is None:
            return
        if mode == "crop":
            layout = self.page_layouts[page_idx]
            sr = layout.scene_rect
            clipped = scene_rect.intersected(sr)
            if clipped.width() < 36.0 * RENDER_SCALE or clipped.height() < 36.0 * RENDER_SCALE:
                return
            dl = max(0.0, (clipped.left() - sr.left()) / RENDER_SCALE)
            dt = max(0.0, (clipped.top() - sr.top()) / RENDER_SCALE)
            dr = max(0.0, (sr.right() - clipped.right()) / RENDER_SCALE)
            db = max(0.0, (sr.bottom() - clipped.bottom()) / RENDER_SCALE)

            msg = QMessageBox(self)
            msg.setWindowTitle("套用裁切")
            msg.setText("要將此裁切範圍套用到哪裡？")
            btn_all = msg.addButton("套用到全部頁面", QMessageBox.ButtonRole.AcceptRole)
            btn_one = msg.addButton("僅裁切此頁", QMessageBox.ButtonRole.ActionRole)
            msg.addButton("取消", QMessageBox.ButtonRole.RejectRole)
            msg.setDefaultButton(btn_all)
            msg.exec()
            clicked = msg.clickedButton()
            if clicked not in (btn_all, btn_one):
                return
            self._push_undo()
            targets = self.page_states if clicked == btn_all else [self.page_states[page_idx]]
            for st in targets:
                pr = self._get_page_pdf_rect(st)
                if pr.width - dl - dr >= 36.0 and pr.height - dt - db >= 36.0:
                    self._apply_crop_delta(st, dl, dt, dr, db)
            self._rebuild_scene_and_thumbs(scroll_to=page_idx)
            self._set_mode(None)
            self._update_ui_state()
            return
        self._push_undo()
        is_cover = mode == "whiteout"
        fill_rgb = self._sample_background_color(page_idx, scene_rect) if is_cover else (1.0, 0.92, 0.23)
        opacity = 1.0 if is_cover else 0.40
        item = RectStampItem(scene_rect.width(), scene_rect.height(), fill_rgb, opacity, page_idx, auto_bg=is_cover)
        item.setPos(scene_rect.topLeft())
        item.setZValue(8 if opacity < 1.0 else 9)
        item.changed.connect(lambda it_ref=item: self._on_rect_mutated(it_ref))
        self.scene.addItem(item)
        self.scene.clearSelection()
        item.setSelected(True)
        self._snapshot_all_pages_from_scene()
        self._set_mode(None)

    def _on_selection_changed(self) -> None:
        selected = [i for i in self.scene.selectedItems() if isinstance(i, TextStampItem)]
        if len(selected) == 1:
            item = selected[0]
            self._syncing_controls = True
            self.edit_date.setText(item.text)
            self.spin_fontsize.setValue(item.fontsize_pt)
            for name, rgb in self.COLORS.items():
                if rgb == item.color_rgb:
                    self.combo_color.setCurrentText(name)
                    break
            self._syncing_controls = False

    def _reset_date_text(self) -> None:
        self.scene.clearSelection()
        self._syncing_controls = True
        self.edit_date.setText(datetime.date.today().strftime("%Y-%m-%d"))
        self._syncing_controls = False

    def _on_text_controls_changed(self) -> None:
        if self._syncing_controls:
            return
        selected = [i for i in self.scene.selectedItems() if isinstance(i, TextStampItem)]
        if not selected:
            return
        text = self.edit_date.text()
        size = self.spin_fontsize.value()
        color = self.COLORS.get(self.combo_color.currentText(), (0.0, 0.0, 0.0))
        for item in selected:
            item.set_properties(text, size, color)
        self._snapshot_all_pages_from_scene()
        self.dirty = True

    def _on_pen_controls_changed(self) -> None:
        self.view.pen_color = self.COLORS.get(self.combo_color.currentText(), (0.0, 0.0, 0.0))
        self.view.pen_width_pt = self.spin_penwidth.value()

    def _edit_text_item_dialog(self, item: TextStampItem) -> None:
        new_text, ok = QInputDialog.getMultiLineText(self, "編輯文字", "輸入日期或文字：", text=item.text)
        if ok and new_text.strip():
            self._push_undo()
            item.set_properties(new_text.strip(), item.fontsize_pt, item.color_rgb)
            self._syncing_controls = True
            self.edit_date.setText(new_text.strip())
            self._syncing_controls = False
            self._snapshot_all_pages_from_scene()

    def _delete_selected(self) -> None:
        if self.edit_date.hasFocus():
            return
        selected = [
            i for i in self.scene.selectedItems()
            if isinstance(i, (SignStampItem, TextStampItem, RectStampItem, DrawStrokeItem))
        ]
        if not selected:
            return
        self._push_undo()
        for item in selected:
            self.scene.removeItem(item)
        self._snapshot_all_pages_from_scene()

    def _copy_selected(self) -> None:
        if self._selected_text and (
            self._current_mode == "text_select" or not self.scene.selectedItems()
        ):
            QApplication.clipboard().setText(self._selected_text)
            self.statusBar().showMessage(f"已複製選取文字（{len(self._selected_text)} 字元）", 3000)
            return
        self._snapshot_all_pages_from_scene()
        copied: list[dict] = []
        for item in self.scene.selectedItems():
            if not isinstance(item, (SignStampItem, TextStampItem, RectStampItem, DrawStrokeItem)):
                continue
            page_idx = item.page_idx
            layout = self.page_layouts[page_idx]
            ox, oy = layout.scene_rect.x(), layout.scene_rect.y()
            pos = item.pos()
            if isinstance(item, SignStampItem):
                copied.append({
                    "type": "sign",
                    "x": (pos.x() - ox) / RENDER_SCALE,
                    "y": (pos.y() - oy) / RENDER_SCALE,
                    "w": item._width / RENDER_SCALE,
                    "h": item._height / RENDER_SCALE,
                    "path": item.sign_path,
                })
            elif isinstance(item, TextStampItem):
                copied.append({
                    "type": "text",
                    "x": (pos.x() - ox) / RENDER_SCALE,
                    "y": (pos.y() - oy) / RENDER_SCALE,
                    "text": item.text,
                    "fontsize": item.fontsize_pt,
                    "color": item.color_rgb,
                    "bg_color": item.bg_rgb,
                    "auto_bg": item.auto_bg,
                })
            elif isinstance(item, RectStampItem):
                copied.append({
                    "type": "rect",
                    "x": (pos.x() - ox) / RENDER_SCALE,
                    "y": (pos.y() - oy) / RENDER_SCALE,
                    "w": item._width / RENDER_SCALE,
                    "h": item._height / RENDER_SCALE,
                    "fill_color": item.fill_rgb,
                    "opacity": item.opacity,
                    "auto_bg": item.auto_bg,
                })
            elif isinstance(item, DrawStrokeItem):
                dx = (pos.x() - ox) / RENDER_SCALE
                dy = (pos.y() - oy) / RENDER_SCALE
                pts = [(px / RENDER_SCALE + dx, py / RENDER_SCALE + dy) for px, py in item.local_points]
                copied.append({
                    "type": "draw",
                    "points": pts,
                    "color": item.color_rgb,
                    "width": item.width_pt,
                })
        if copied:
            self.clipboard_items = copied
            self.statusBar().showMessage(f"已複製 {len(copied)} 個項目", 3000)

    def _paste_items(self) -> None:
        if not self.clipboard_items or not self.page_states:
            return
        self._push_undo()
        target_idx = self.current_page_idx
        for item_data in copy.deepcopy(self.clipboard_items):
            if "x" in item_data:
                item_data["x"] += 12.0
                item_data["y"] += 12.0
            self.page_states[target_idx].items.append(item_data)
        self._rebuild_scene_and_thumbs(scroll_to=target_idx)
        self._update_ui_state()

    def _on_context_menu(self, scene_pos: QPointF, global_pos) -> None:
        if self._current_mode == "text_select":
            menu = QMenu(self)
            act_copy_txt = menu.addAction("複製文字 (Ctrl+C)") if self._selected_text else None
            act_hl_txt = menu.addAction("套用螢光筆標記") if self._selected_word_rects else None
            if act_copy_txt or act_hl_txt:
                menu.addSeparator()
            act_sel_page = menu.addAction("選取本頁全部文字")
            act_clear_sel = menu.addAction("清除選取") if self._selected_text else None
            chosen = menu.exec(global_pos)
            if act_copy_txt is not None and chosen == act_copy_txt:
                self._copy_selected()
            elif act_hl_txt is not None and chosen == act_hl_txt:
                self._highlight_selected_text()
            elif chosen == act_sel_page:
                self._select_all_text_on_current_page(scene_pos)
            elif act_clear_sel is not None and chosen == act_clear_sel:
                self._clear_text_selection()
            return
        selected = [
            i for i in self.scene.selectedItems()
            if isinstance(i, (SignStampItem, TextStampItem, RectStampItem, DrawStrokeItem))
        ]
        if not selected:
            return
        menu = QMenu(self)
        act_copy = menu.addAction("複製 (Ctrl+C)")
        act_apply_all = menu.addAction("套用到全部頁面")
        cover_rects = [i for i in selected if isinstance(i, RectStampItem) and i.opacity >= 1.0]
        text_items = [i for i in selected if isinstance(i, TextStampItem)]
        act_resample = menu.addAction("依周圍底色自動取樣") if cover_rects else None
        act_eyedropper = menu.addAction("從頁面吸取顏色...") if cover_rects else None
        act_custom_color = menu.addAction("自訂顏色...") if cover_rects else None
        act_pure_white = menu.addAction("設為純白 (#FFFFFF)") if cover_rects else None
        act_text_auto_bg = menu.addAction("加上自動底色遮蓋") if text_items else None
        act_text_clear_bg = menu.addAction("移除底色背景") if any(t.bg_rgb is not None for t in text_items) else None
        act_delete = menu.addAction("刪除 (Delete)")
        chosen = menu.exec(global_pos)
        if chosen == act_copy:
            self._copy_selected()
        elif chosen == act_apply_all:
            self._apply_selected_to_all_pages()
        elif act_resample is not None and chosen == act_resample:
            self._push_undo()
            for r_item in cover_rects:
                r_item.auto_bg = True
                self._on_rect_mutated(r_item)
        elif act_eyedropper is not None and chosen == act_eyedropper:
            self._pick_target_rects = cover_rects
            self._set_mode("pick_color")
        elif act_custom_color is not None and chosen == act_custom_color:
            r0, g0, b0 = (int(c * 255) for c in cover_rects[0].fill_rgb)
            picked = QColorDialog.getColor(
                QColor(r0, g0, b0),
                self,
                "選擇遮蓋顏色",
                options=QColorDialog.ColorDialogOption.DontUseNativeDialog,
            )
            if picked.isValid():
                self._push_undo()
                rgb = (picked.redF(), picked.greenF(), picked.blueF())
                for r_item in cover_rects:
                    r_item.auto_bg = False
                    r_item.set_fill_rgb(rgb)
                self._on_item_mutated()
        elif act_pure_white is not None and chosen == act_pure_white:
            self._push_undo()
            for r_item in cover_rects:
                r_item.auto_bg = False
                r_item.set_fill_rgb((1.0, 1.0, 1.0))
            self._on_item_mutated()
        elif act_text_auto_bg is not None and chosen == act_text_auto_bg:
            self._push_undo()
            for t_item in text_items:
                t_item.auto_bg = True
                self._on_text_mutated(t_item)
        elif act_text_clear_bg is not None and chosen == act_text_clear_bg:
            self._push_undo()
            for t_item in text_items:
                t_item.auto_bg = False
                t_item.set_bg_rgb(None)
            self._on_item_mutated()
        elif chosen == act_delete:
            self._delete_selected()

    def _apply_selected_to_all_pages(self) -> None:
        self._copy_selected()
        if not self.clipboard_items or len(self.page_states) <= 1:
            return
        self._push_undo()
        for idx, state in enumerate(self.page_states):
            if idx == self.current_page_idx:
                continue
            for item_data in copy.deepcopy(self.clipboard_items):
                state.items.append(item_data)
        self._rebuild_scene_and_thumbs(scroll_to=self.current_page_idx)
        self.statusBar().showMessage("已將選取項目套用到全部頁面", 4000)

    def _zoom_by(self, factor: float) -> None:
        self.view.fit_mode = "manual"
        self.view.scale(factor, factor)
        self._render_visible_pages()

    def _fit_width(self) -> None:
        if not self.page_layouts:
            return
        self.view.fit_mode = "width"
        layout = self.page_layouts[min(self.current_page_idx, len(self.page_layouts) - 1)]
        vp_w = max(100, self.view.viewport().width() - 32)
        target_scale = vp_w / layout.scene_rect.width()
        self.view.resetTransform()
        self.view.scale(target_scale, target_scale)
        self._render_visible_pages()

    def _fit_page(self) -> None:
        if not self.page_layouts:
            return
        self.view.fit_mode = "page"
        layout = self.page_layouts[min(self.current_page_idx, len(self.page_layouts) - 1)]
        self.view.fitInView(layout.scene_rect.adjusted(-16, -16, 16, 16), Qt.AspectRatioMode.KeepAspectRatio)
        self._render_visible_pages()

    def _update_ui_state(self) -> None:
        has_doc = bool(self.page_states)
        total = len(self.page_states)
        self._update_page_indicators()
        for widget in (
            self.btn_fit_width,
            self.btn_fit_page,
            self.btn_zoom_in,
            self.btn_zoom_out,
            self.btn_auto_crop,
            self.btn_ocr,
            self.btn_print,
            self.btn_export_md,
            self.btn_save,
            self.btn_page_up,
            self.btn_page_down,
            self.btn_swap_page,
            self.btn_insert_pdf,
            self.btn_rot_ccw,
            self.btn_rot_cw,
            self.btn_del_page,
        ):
            widget.setEnabled(has_doc)
        for btn in self.mode_buttons.values():
            btn.setEnabled(has_doc)
        self.btn_undo.setEnabled(bool(self.undo_stack))
        self.btn_redo.setEnabled(bool(self.redo_stack))
        if has_doc:
            self.btn_page_up.setEnabled(self.current_page_idx > 0)
            self.btn_page_down.setEnabled(self.current_page_idx + 1 < total)
            self.btn_swap_page.setEnabled(total >= 2)
            self.btn_del_page.setEnabled(total >= 2)

    def _build_output_document(self) -> fitz.Document:
        """Assemble pages in current order/rotation and flatten all stamps, text, strokes, and rects."""
        self._snapshot_all_pages_from_scene()
        out_doc = fitz.open()
        for state in self.page_states:
            src_doc = self.source_docs[state.source_doc_idx]
            out_doc.insert_pdf(src_doc, from_page=state.source_page_idx, to_page=state.source_page_idx)
            page = out_doc.load_page(out_doc.page_count - 1)
            if state.rotation:
                page.set_rotation((page.rotation + state.rotation) % 360)
            if any(m > 0 for m in state.crop_margins):
                l, t, r, b = state.crop_margins
                pr = page.rect
                disp_crop = fitz.Rect(pr.x0 + l, pr.y0 + t, pr.x1 - r, pr.y1 - b)
                mb_crop = (disp_crop * page.derotation_matrix) & page.mediabox
                if not mb_crop.is_empty:
                    page.set_cropbox(mb_crop)

        cjk_form_overlays: list[tuple[int, fitz.Rect, str, float, tuple[float, float, float]]] = []
        for idx, state in enumerate(self.page_states):
            if not state.form_values:
                continue
            page = out_doc.load_page(idx)
            widgets = list(page.widgets())
            for w_idx, val in state.form_values.items():
                if not (0 <= w_idx < len(widgets)):
                    continue
                w = widgets[w_idx]
                if w.field_type in (fitz.PDF_WIDGET_TYPE_CHECKBOX, fitz.PDF_WIDGET_TYPE_RADIOBUTTON):
                    on_val = w.on_state() or "Yes"
                    w.field_value = on_val if val else "Off"
                    w.update()
                elif w.field_type in (
                    fitz.PDF_WIDGET_TYPE_TEXT,
                    fitz.PDF_WIDGET_TYPE_COMBOBOX,
                    fitz.PDF_WIDGET_TYPE_LISTBOX,
                ):
                    sval = str(val or "")
                    if sval.isascii():
                        w.field_value = sval
                        w.update()
                    else:
                        w.field_value = ""
                        w.update()
                        if sval:
                            tc = tuple(float(c) for c in (w.text_color or (0.0, 0.0, 0.0)))
                            if len(tc) != 3:
                                tc = (0.0, 0.0, 0.0)
                            fs = float(w.text_fontsize or 0.0)
                            if fs <= 0:
                                fs = max(8.0, min(14.0, w.rect.height * 0.68))
                            cjk_form_overlays.append((idx, fitz.Rect(w.rect), sval, fs, tc))

        if hasattr(out_doc, "bake"):
            out_doc.bake()

        for page_idx, w_rect, sval, fs, tc in cjk_form_overlays:
            page = out_doc.load_page(page_idx)
            png_bytes, w_pt, h_pt = render_text_to_png_bytes(sval, fs, tc)
            target_w = min(w_pt, max(1.0, w_rect.width - 2.0))
            target_h = min(h_pt, max(1.0, w_rect.height - 2.0))
            y_off = max(0.0, (w_rect.height - target_h) / 2.0)
            img_rect = fitz.Rect(
                w_rect.x0 + 2.0,
                w_rect.y0 + y_off,
                w_rect.x0 + 2.0 + target_w,
                w_rect.y0 + y_off + target_h,
            )
            page.insert_image(img_rect, stream=png_bytes, keep_proportion=True, overlay=True)

        helv_font = fitz.Font("helv")
        for idx, state in enumerate(self.page_states):
            if not state.items:
                continue
            page = out_doc.load_page(idx)
            p_rect = page.rect
            for it in state.items:
                t = it["type"]
                if t == "rect":
                    rect = fitz.Rect(
                        p_rect.x0 + it["x"],
                        p_rect.y0 + it["y"],
                        p_rect.x0 + it["x"] + it["w"],
                        p_rect.y0 + it["y"] + it["h"],
                    )
                    shape = page.new_shape()
                    shape.draw_rect(rect)
                    shape.finish(
                        color=None,
                        fill=tuple(it["fill_color"]),
                        fill_opacity=it["opacity"],
                    )
                    shape.commit(overlay=True)
                elif t == "sign":
                    rect = fitz.Rect(
                        p_rect.x0 + it["x"],
                        p_rect.y0 + it["y"],
                        p_rect.x0 + it["x"] + it["w"],
                        p_rect.y0 + it["y"] + it["h"],
                    )
                    page.insert_image(rect, filename=it["path"], keep_proportion=True, overlay=True)
                elif t in ("text", "date"):
                    text = it["text"]
                    if not text:
                        continue
                    fontsize = it["fontsize"]
                    color = tuple(it["color"])
                    bg_color = tuple(it["bg_color"]) if it.get("bg_color") is not None else None
                    if text.isascii() and "\n" not in text:
                        if bg_color is not None:
                            tw = helv_font.text_length(text, fontsize=fontsize) + 6.0 / RENDER_SCALE
                            th = fontsize * 1.3 + 4.0 / RENDER_SCALE
                            bg_rect = fitz.Rect(
                                p_rect.x0 + it["x"],
                                p_rect.y0 + it["y"],
                                p_rect.x0 + it["x"] + tw,
                                p_rect.y0 + it["y"] + th,
                            )
                            shape = page.new_shape()
                            shape.draw_rect(bg_rect)
                            shape.finish(color=None, fill=bg_color, fill_opacity=1.0)
                            shape.commit(overlay=True)
                        baseline_y = p_rect.y0 + it["y"] + helv_font.ascender * fontsize + 2.0 / RENDER_SCALE
                        text_x = p_rect.x0 + it["x"] + 2.0 / RENDER_SCALE
                        page.insert_text(
                            fitz.Point(text_x, baseline_y),
                            text,
                            fontsize=fontsize,
                            fontname="helv",
                            color=color,
                            overlay=True,
                        )
                    else:
                        png_bytes, w_pt, h_pt = render_text_to_png_bytes(text, fontsize, color)
                        rect = fitz.Rect(
                            p_rect.x0 + it["x"],
                            p_rect.y0 + it["y"],
                            p_rect.x0 + it["x"] + w_pt,
                            p_rect.y0 + it["y"] + h_pt,
                        )
                        if bg_color is not None:
                            shape = page.new_shape()
                            shape.draw_rect(rect)
                            shape.finish(color=None, fill=bg_color, fill_opacity=1.0)
                            shape.commit(overlay=True)
                        page.insert_image(rect, stream=png_bytes, keep_proportion=True, overlay=True)
                elif t == "draw":
                    raw_pts = [(p_rect.x0 + px, p_rect.y0 + py) for px, py in it["points"]]
                    pts = _dedupe_points(raw_pts)
                    if len(pts) >= 2:
                        shape = page.new_shape()
                        if len(pts) == 2:
                            shape.draw_line(fitz.Point(pts[0]), fitz.Point(pts[1]))
                        else:
                            for p1, c1, c2, p2 in smooth_points_to_cubic_beziers(pts):
                                shape.draw_bezier(
                                    fitz.Point(p1),
                                    fitz.Point(c1),
                                    fitz.Point(c2),
                                    fitz.Point(p2),
                                )
                        shape.finish(
                            color=tuple(it["color"]),
                            width=it["width"],
                            lineCap=1,
                            lineJoin=1,
                        )
                        shape.commit(overlay=True)
        return out_doc

    def _print_pdf(self) -> None:
        if not self.page_states:
            return
        printer = QPrinter(QPrinter.PrinterMode.HighResolution)
        dlg = QPrintDialog(printer, self)
        dlg.setWindowTitle("列印 PDF")
        dlg.setMinMax(1, len(self.page_states))
        if dlg.exec() != QPrintDialog.DialogCode.Accepted:
            return

        out_doc = None
        try:
            with self._busy_notice(
                "正在準備列印文件...",
                progress_title="列印 PDF",
                total=0,
                cancelable=True,
            ) as notice:
                out_doc = self._build_output_document()
                if printer.printRange() == QPrinter.PrintRange.PageRange:
                    start_p = max(1, printer.fromPage()) - 1
                    end_p = min(out_doc.page_count, printer.toPage()) - 1
                    page_indices = list(range(start_p, end_p + 1))
                else:
                    page_indices = list(range(out_doc.page_count))

                painter = QPainter(printer)
                if not painter.isActive():
                    QMessageBox.critical(self, "列印失敗", "無法初始化印表機繪圖裝置。")
                    return
                zoom = PRINT_DPI / 72.0
                mat = fitz.Matrix(zoom, zoom)
                target_rect = printer.pageRect(QPrinter.Unit.DevicePixel)
                total = len(page_indices)
                notice.update(f"正在產生列印頁面（0/{total}）...", value=0, maximum=total)

                canceled = False
                for i, pno in enumerate(page_indices):
                    if notice.was_canceled():
                        canceled = True
                        break
                    notice.update(f"正在送出列印（第 {i + 1}/{total} 頁）...", value=i + 1)
                    if i > 0:
                        printer.newPage()
                    pix = out_doc.load_page(pno).get_pixmap(matrix=mat, alpha=False)
                    qimg = QImage(pix.samples, pix.width, pix.height, pix.stride, QImage.Format.Format_RGB888)
                    scale = min(target_rect.width() / qimg.width(), target_rect.height() / qimg.height())
                    draw_w = qimg.width() * scale
                    draw_h = qimg.height() * scale
                    dx = (target_rect.width() - draw_w) / 2.0
                    dy = (target_rect.height() - draw_h) / 2.0
                    painter.drawImage(QRectF(dx, dy, draw_w, draw_h), qimg)
                if canceled:
                    printer.abort()
                    self.statusBar().showMessage("已取消列印", 4000)
                else:
                    painter.end()
                    self.statusBar().showMessage("已送出列印工作", 5000)
        except Exception as exc:
            QMessageBox.critical(self, "列印失敗", f"列印過程發生錯誤：\n{exc}")
        finally:
            if out_doc is not None:
                out_doc.close()

    def _save_flattened_pdf(self) -> None:
        if not self.page_states or self.pdf_path is None:
            return
        default_out = self.pdf_path.with_name(f"{self.pdf_path.stem}_signed.pdf")
        out_path_str, _ = QFileDialog.getSaveFileName(
            self,
            "儲存壓平 PDF",
            str(default_out),
            "PDF Files (*.pdf)",
        )
        if not out_path_str:
            return

        out_path = Path(out_path_str)
        if out_path.suffix.lower() != ".pdf":
            out_path = out_path.with_suffix(".pdf")
        tmp_path = out_path.with_name(f".{out_path.name}.tmp")
        try:
            with self._busy_notice(
                "正在建置壓平 PDF...",
                progress_title="儲存壓平 PDF",
                total=0,
                cancelable=False,
            ) as notice:
                out_doc = self._build_output_document()
                if self.chk_rasterize.isChecked():
                    flat_doc = fitz.open()
                    zoom = RASTERIZE_DPI / 72.0
                    mat = fitz.Matrix(zoom, zoom)
                    total = out_doc.page_count
                    notice.update(f"正在點陣化頁面（0/{total}）...", value=0, maximum=total)
                    for pno in range(total):
                        notice.update(f"正在點陣化頁面（{pno + 1}/{total}）...", value=pno + 1)
                        src_page = out_doc.load_page(pno)
                        pix = src_page.get_pixmap(matrix=mat, alpha=False)
                        new_page = flat_doc.new_page(width=src_page.rect.width, height=src_page.rect.height)
                        new_page.insert_image(new_page.rect, stream=pix.tobytes("png"))
                    out_doc.close()
                    notice.update("正在寫入檔案...", value=total, maximum=0)
                    flat_doc.save(str(tmp_path), garbage=4, deflate=True)
                    flat_doc.close()
                else:
                    notice.update("正在寫入壓平 PDF 檔案...")
                    out_doc.save(str(tmp_path), garbage=4, deflate=True)
                    out_doc.close()

            # Close any source doc pointing to out_path before replacing
            reopen_main = out_path.resolve() == self.pdf_path.resolve()
            if reopen_main:
                for doc in self.source_docs:
                    doc.close()
                self.source_docs.clear()

            os.replace(tmp_path, out_path)
            self.dirty = False
            if reopen_main:
                self.open_pdf(out_path)

            self.statusBar().showMessage(f"已儲存壓平 PDF：{out_path}", 8000)
            QMessageBox.information(self, "儲存成功", f"已將 PDF 壓平並儲存至：\n{out_path}")
        except Exception as exc:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
            QMessageBox.critical(self, "儲存失敗", f"儲存過程發生錯誤：\n{exc}")

    # ── Text Selection ──────────────────────────────────────────────────

    def _clear_text_selection(self) -> None:
        for item in self._text_sel_items:
            if item.scene() is self.scene:
                self.scene.removeItem(item)
        self._text_sel_items.clear()
        self._text_sel_anchor = None
        self._text_sel_end = None
        self._selected_text = ""
        self._selected_word_rects.clear()

    def _get_page_words(self, page_idx: int) -> list[tuple[QRectF, str, int, int, int]]:
        if page_idx in self._page_words_cache:
            return self._page_words_cache[page_idx]
        if not (0 <= page_idx < len(self.page_states)) or page_idx >= len(self.page_layouts):
            return []
        state = self.page_states[page_idx]
        layout = self.page_layouts[page_idx]
        src_page = self.source_docs[state.source_doc_idx].load_page(state.source_page_idx)
        src_rect = src_page.rect
        page_bounds = fitz.Rect(0.0, 0.0, layout.pdf_rect.width, layout.pdf_rect.height)
        ox, oy = layout.scene_rect.x(), layout.scene_rect.y()

        entries: list[tuple[float, float, QRectF, str, int, int, int]] = []
        for x0, y0, x1, y1, word, block_no, line_no, word_no in src_page.get_text("words"):
            if not word:
                continue
            d_rect = _transform_src_rect_to_display(
                fitz.Rect(x0, y0, x1, y1), src_rect, state.rotation, state.crop_margins
            )
            clipped = d_rect & page_bounds
            if clipped.is_empty or clipped.width <= 0.5 or clipped.height <= 0.5:
                continue
            sc_rect = QRectF(
                ox + clipped.x0 * RENDER_SCALE,
                oy + clipped.y0 * RENDER_SCALE,
                clipped.width * RENDER_SCALE,
                clipped.height * RENDER_SCALE,
            )
            entries.append((clipped.y0, clipped.x0, sc_rect, word, block_no, line_no, word_no))

        if state.rotation % 360 != 0:
            entries.sort(key=lambda e: (round(e[0] / 4.0), e[1]))
        else:
            entries.sort(key=lambda e: (e[4], e[5], e[6]))

        result = [(e[2], e[3], e[4], e[5], e[6]) for e in entries]
        self._page_words_cache[page_idx] = result
        return result

    def _find_word_at_point(self, scene_pos: QPointF) -> tuple[int, int] | None:
        if not self.page_layouts:
            return None
        page_idx = self._page_idx_at_point(scene_pos)
        if page_idx is None:
            best_dist = float("inf")
            for layout in self.page_layouts:
                dy = 0.0
                if scene_pos.y() < layout.scene_rect.top():
                    dy = layout.scene_rect.top() - scene_pos.y()
                elif scene_pos.y() > layout.scene_rect.bottom():
                    dy = scene_pos.y() - layout.scene_rect.bottom()
                if dy < best_dist:
                    best_dist = dy
                    page_idx = layout.page_idx
        if page_idx is None:
            return None
        words = self._get_page_words(page_idx)
        if not words:
            return None

        for idx, (rect, *_rest) in enumerate(words):
            if rect.adjusted(-4.0, -4.0, 4.0, 4.0).contains(scene_pos):
                return (page_idx, idx)

        best_idx = 0
        best_score = float("inf")
        for idx, (rect, *_rest) in enumerate(words):
            cx = min(max(scene_pos.x(), rect.left()), rect.right())
            cy = min(max(scene_pos.y(), rect.top()), rect.bottom())
            score = math.hypot(scene_pos.x() - cx, (scene_pos.y() - cy) * 3.0)
            if score < best_score:
                best_score = score
                best_idx = idx
        return (page_idx, best_idx)

    def _on_text_select_started(self, scene_pos: QPointF) -> None:
        self._clear_text_selection()
        hit = self._find_word_at_point(scene_pos)
        if hit is None:
            return
        self._text_sel_anchor = hit
        self._text_sel_end = hit

    def _on_text_select_moved(self, scene_pos: QPointF) -> None:
        if self._text_sel_anchor is None:
            return
        hit = self._find_word_at_point(scene_pos)
        if hit is None or hit == self._text_sel_end:
            return
        self._text_sel_end = hit
        self._update_text_selection()

    def _on_text_select_finished(self, scene_pos: QPointF) -> None:
        if self._text_sel_anchor is None:
            return
        hit = self._find_word_at_point(scene_pos)
        if hit is not None:
            self._text_sel_end = hit
        if self._text_sel_anchor == self._text_sel_end:
            # Single click without drag clears selection unless user hit a word intentionally
            if hit is not None:
                words = self._get_page_words(hit[0])
                if not words[hit[1]][0].adjusted(-2.0, -2.0, 2.0, 2.0).contains(scene_pos):
                    self._clear_text_selection()
                    return
        self._update_text_selection()
        if self._selected_text:
            self.statusBar().showMessage(f"已選取 {len(self._selected_text)} 字元（Ctrl+C 複製）", 4000)

    def _on_text_double_clicked(self, scene_pos: QPointF) -> None:
        self._clear_text_selection()
        hit = self._find_word_at_point(scene_pos)
        if hit is None:
            return
        words = self._get_page_words(hit[0])
        if words[hit[1]][0].adjusted(-6.0, -6.0, 6.0, 6.0).contains(scene_pos):
            self._text_sel_anchor = hit
            self._text_sel_end = hit
            self._update_text_selection()

    def _select_all_text_on_current_page(self, scene_pos: QPointF) -> None:
        page_idx = self._page_idx_at_point(scene_pos)
        if page_idx is None:
            page_idx = self.current_page_idx
        words = self._get_page_words(page_idx)
        if not words:
            self.statusBar().showMessage("此頁面沒有可選取的文字（若是掃描檔請先執行 OCR）", 4000)
            return
        self._text_sel_anchor = (page_idx, 0)
        self._text_sel_end = (page_idx, len(words) - 1)
        self._update_text_selection()

    def _update_text_selection(self) -> None:
        for item in self._text_sel_items:
            if item.scene() is self.scene:
                self.scene.removeItem(item)
        self._text_sel_items.clear()
        self._selected_text = ""
        self._selected_word_rects.clear()

        if self._text_sel_anchor is None or self._text_sel_end is None:
            return
        start = min(self._text_sel_anchor, self._text_sel_end)
        end = max(self._text_sel_anchor, self._text_sel_end)

        sel_brush = QBrush(QColor(59, 130, 246, 90))
        sel_pen = QPen(Qt.PenStyle.NoPen)
        page_texts: list[str] = []

        for p_idx in range(start[0], end[0] + 1):
            words = self._get_page_words(p_idx)
            if not words:
                continue
            w_start = start[1] if p_idx == start[0] else 0
            w_end = end[1] if p_idx == end[0] else len(words) - 1
            if w_start > w_end or w_start >= len(words):
                continue

            lines_by_key: dict[tuple[int, int], list[tuple[QRectF, str]]] = {}
            for w_idx in range(w_start, min(w_end + 1, len(words))):
                rect, word, block_no, line_no, _word_no = words[w_idx]
                lines_by_key.setdefault((block_no, line_no), []).append((rect, word))

            block_lines: dict[int, list[str]] = {}
            for (block_no, _line_no), line_words in lines_by_key.items():
                line_rect = QRectF(line_words[0][0])
                for r, _w in line_words[1:]:
                    line_rect = line_rect.united(r)
                hl = self.scene.addRect(line_rect, sel_pen, sel_brush)
                hl.setZValue(40)
                self._text_sel_items.append(hl)
                self._selected_word_rects.append((p_idx, line_rect))
                block_lines.setdefault(block_no, []).append(
                    _smart_join_words([w for _r, w in line_words])
                )

            blocks_text = ["\n".join(lines) for lines in block_lines.values() if lines]
            if blocks_text:
                page_texts.append("\n\n".join(blocks_text))

        self._selected_text = "\n\n".join(page_texts)

    def _highlight_selected_text(self) -> None:
        if not self._selected_word_rects:
            return
        self._push_undo()
        for page_idx, sc_rect in self._selected_word_rects:
            layout = self.page_layouts[page_idx]
            item = RectStampItem(
                sc_rect.width(),
                sc_rect.height(),
                (1.0, 0.92, 0.23),
                0.38,
                page_idx,
                auto_bg=False,
            )
            item.setPos(sc_rect.x(), sc_rect.y())
            item.setZValue(8)
            item.changed.connect(lambda it_ref=item: self._on_rect_mutated(it_ref))
            self.scene.addItem(item)
        self._snapshot_all_pages_from_scene()
        self._clear_text_selection()
        self.statusBar().showMessage("已為選取文字套用螢光筆標記", 4000)

    # ── OCR (PyMuPDF + Tesseract) ──────────────────────────────────────

    def _run_ocr_dialog(self) -> None:
        if not self.page_states:
            return
        tessdata_dir = find_tessdata_dir()
        if tessdata_dir is None:
            QMessageBox.warning(
                self,
                "找不到 Tesseract OCR",
                "系統未偵測到 Tesseract OCR 或語言包 (tessdata)。\n\n"
                "請安裝 Tesseract OCR 與所需語言包（例如 eng、chi_tra），\n"
                "或設定環境變數 TESSDATA_PREFIX 指向 tessdata 資料夾後再試。",
            )
            return

        avail_langs = list_tess_languages(tessdata_dir)
        saved_lang = str(self._settings.value("ocr_language", "")).strip()
        if not saved_lang:
            if "chi_tra" in avail_langs and "eng" in avail_langs:
                saved_lang = "chi_tra+eng"
            elif "chi_tra" in avail_langs:
                saved_lang = "chi_tra"
            elif "eng" in avail_langs:
                saved_lang = "eng"
            elif avail_langs:
                saved_lang = avail_langs[0]
            else:
                saved_lang = "eng"

        dlg = QDialog(self)
        dlg.setWindowTitle("執行 OCR 文字辨識")
        dlg.setMinimumWidth(380)
        layout = QVBoxLayout(dlg)

        lbl_info = QLabel("為掃描頁面寫入隱形文字層，使頁面可選取文字、匯出 Markdown 與儲存為可搜尋 PDF。")
        lbl_info.setWordWrap(True)
        layout.addWidget(lbl_info)

        row_lang = QHBoxLayout()
        row_lang.addWidget(QLabel("辨識語言："))
        edit_lang = QLineEdit(saved_lang)
        edit_lang.setPlaceholderText("例如 chi_tra+eng")
        row_lang.addWidget(edit_lang)
        layout.addLayout(row_lang)

        if avail_langs:
            lbl_avail = QLabel(f"可用語言包：{', '.join(avail_langs[:12])}{' ...' if len(avail_langs) > 12 else ''}")
            lbl_avail.setWordWrap(True)
            layout.addWidget(lbl_avail)

        radio_cur = QRadioButton(f"僅目前頁面（第 {self.current_page_idx + 1} 頁）")
        radio_all = QRadioButton(f"全部頁面（共 {len(self.page_states)} 頁）")
        if len(self.page_states) == 1:
            radio_cur.setChecked(True)
        else:
            radio_all.setChecked(True)
        layout.addWidget(radio_cur)
        layout.addWidget(radio_all)

        btn_go_ai = QPushButton("改用 Ollama Vision 匯出高品質 Markdown...")
        btn_go_ai.setToolTip("不修改原 PDF，直接以本機 Ollama Vision 模型將頁面轉寫為繁體中文 Markdown")
        switch_to_ai = False

        def on_go_ai() -> None:
            nonlocal switch_to_ai
            switch_to_ai = True
            dlg.reject()

        btn_go_ai.clicked.connect(on_go_ai)
        layout.addWidget(btn_go_ai)

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(dlg.accept)
        btns.rejected.connect(dlg.reject)
        layout.addWidget(btns)

        if dlg.exec() != QDialog.DialogCode.Accepted:
            if switch_to_ai:
                QTimer.singleShot(0, self._export_markdown)
            return

        lang = edit_lang.text().strip() or "eng"
        self._settings.setValue("ocr_language", lang)

        target_indices = [self.current_page_idx] if radio_cur.isChecked() else list(range(len(self.page_states)))
        ocr_scale = 300.0 / 72.0
        tasks: list[tuple[int, bytes, float, float]] = []
        for idx in target_indices:
            st = self.page_states[idx]
            pdf_rect = self._get_page_pdf_rect(st)
            qimg = self._render_state_qimage(st, ocr_scale)
            buf = QBuffer()
            buf.open(QIODevice.OpenModeFlag.WriteOnly)
            qimg.save(buf, "PNG")
            tasks.append((idx, bytes(buf.data()), pdf_rect.width, pdf_rect.height))

        self._ocr_results: dict[int, bytes] = {}
        progress_dlg = QProgressDialog("正在初始化 OCR...", "取消", 0, len(tasks), self)
        progress_dlg.setWindowTitle("OCR 文字辨識中")
        progress_dlg.setWindowModality(Qt.WindowModality.WindowModal)
        progress_dlg.setMinimumDuration(0)
        progress_dlg.setValue(0)
        self._ocr_progress_dlg = progress_dlg

        worker = OcrWorker(tasks, lang, tessdata_dir)
        self._ocr_worker = worker
        progress_dlg.canceled.connect(worker.requestInterruption)
        worker.progress.connect(self._on_ocr_progress)
        worker.page_done.connect(self._on_ocr_page_done)
        worker.finished_ok.connect(self._on_ocr_finished)
        worker.failed.connect(self._on_ocr_failed)
        worker.start()

    def _on_ocr_progress(self, done: int, total: int, msg: str) -> None:
        if self._ocr_progress_dlg is not None:
            self._ocr_progress_dlg.setMaximum(max(1, total))
            self._ocr_progress_dlg.setValue(done)
            self._ocr_progress_dlg.setLabelText(msg)

    def _on_ocr_page_done(self, page_idx: int, norm_pdf_bytes: bytes) -> None:
        self._ocr_results[page_idx] = norm_pdf_bytes

    def _on_ocr_finished(self, count: int) -> None:
        if self._ocr_progress_dlg is not None:
            self._ocr_progress_dlg.close()
            self._ocr_progress_dlg = None
        results = getattr(self, "_ocr_results", {})
        if not results:
            self.statusBar().showMessage("OCR 已取消", 4000)
            return

        self._push_undo()
        for page_idx, norm_bytes in results.items():
            if not (0 <= page_idx < len(self.page_states)):
                continue
            ocr_doc = fitz.open("pdf", norm_bytes)
            new_doc_idx = len(self.source_docs)
            self.source_docs.append(ocr_doc)
            st = self.page_states[page_idx]
            st.source_doc_idx = new_doc_idx
            st.source_page_idx = 0
            st.rotation = 0
            st.crop_margins = (0.0, 0.0, 0.0, 0.0)

        self.dirty = True
        self._rebuild_scene_and_thumbs(scroll_to=self.current_page_idx)
        self._update_ui_state()
        self.statusBar().showMessage(f"OCR 完成：已為 {len(results)} 頁寫入隱形文字層", 6000)
        QMessageBox.information(
            self,
            "OCR 完成",
            f"已成功為 {len(results)} 頁寫入可搜尋文字層。\n現在可使用「選取文字」、「匯出 MD」或「儲存壓平 PDF」。",
        )

    def _on_ocr_failed(self, err: str) -> None:
        if self._ocr_progress_dlg is not None:
            self._ocr_progress_dlg.close()
            self._ocr_progress_dlg = None
        QMessageBox.critical(self, "OCR 失敗", f"執行 Tesseract OCR 時發生錯誤：\n{err}")

    # ── Export to Markdown ─────────────────────────────────────────────

    @staticmethod
    def _estimate_body_font_size(doc: fitz.Document) -> float:
        size_weights: dict[float, int] = {}
        for page in doc:
            info = page.get_text("dict")
            for block in info.get("blocks", []):
                if block.get("type") != 0:
                    continue
                for line in block.get("lines", []):
                    for span in line.get("spans", []):
                        txt = span.get("text", "").strip()
                        if not txt:
                            continue
                        sz = round(float(span.get("size", 11.0)), 1)
                        size_weights[sz] = size_weights.get(sz, 0) + len(txt)
        if not size_weights:
            return 11.0
        return max(size_weights.items(), key=lambda kv: kv[1])[0]

    @staticmethod
    def _format_table_markdown(table_data: list[list[str | None]]) -> str:
        if not table_data:
            return ""
        col_count = max(len(row) for row in table_data)
        if col_count == 0:
            return ""
        lines: list[str] = []
        for r_idx, row in enumerate(table_data):
            cells = []
            for c_idx in range(col_count):
                val = row[c_idx] if c_idx < len(row) and row[c_idx] is not None else ""
                cell_text = _normalize_markdown_text(" ".join(str(val).splitlines()))
                cells.append(cell_text.replace("|", "\\|").strip())
            lines.append("| " + " | ".join(cells) + " |")
            if r_idx == 0:
                lines.append("| " + " | ".join(["---"] * col_count) + " |")
        return "\n".join(lines)

    def _page_to_markdown_items(
        self, page: fitz.Page, body_size: float
    ) -> list[tuple[tuple[float, float, float, float], str]]:
        table_entries: list[tuple[tuple[float, float, float, float], fitz.Rect, str]] = []
        try:
            tabs = page.find_tables()
            for tab in tabs.tables:
                extracted = tab.extract()
                if not _is_valid_markdown_table(extracted):
                    continue
                md_tab = self._format_table_markdown(extracted)
                if md_tab:
                    rect = fitz.Rect(tab.bbox)
                    table_entries.append(((rect.x0, rect.y0, rect.x1, rect.y1), rect, md_tab))
        except Exception:
            pass

        table_rects = [t[1] for t in table_entries]
        table_rect_tuples = [(tr.x0, tr.y0, tr.x1, tr.y1) for tr in table_rects]
        page_height = float(page.rect.height) if page.rect else 0.0
        quote_bars: list[tuple[float, float, float, float]] = []
        items: list[tuple[tuple[float, float, float, float], str]] = [
            (bbox, md) for bbox, _r, md in table_entries
        ]

        bullet_re = re.compile(r"^[•●◦▪▫◆▸▹·○■□✓✔➢➤\-\*]\s+")
        ordered_re = re.compile(r"^(\d{1,3})[.)]\s+")
        kv_re = re.compile(r"^[^:：\n]{1,28}[:：]\s*\S")

        info = page.get_text("dict", sort=True)
        text_blocks: list[tuple[fitz.Rect, list[dict]]] = []
        all_line_bboxes: list[tuple[float, float, float, float]] = []
        for block in info.get("blocks", []):
            if block.get("type") != 0:
                continue
            b_rect = fitz.Rect(block["bbox"])
            b_center = fitz.Point((b_rect.x0 + b_rect.x1) / 2.0, (b_rect.y0 + b_rect.y1) / 2.0)
            if any(tr.contains(b_center) for tr in table_rects):
                continue
            b_lines = [ln for ln in block.get("lines", []) if ln.get("spans")]
            if not b_lines:
                continue
            text_blocks.append((b_rect, b_lines))
            for ln in b_lines:
                lb = ln.get("bbox")
                if lb:
                    all_line_bboxes.append((float(lb[0]), float(lb[1]), float(lb[2]), float(lb[3])))

        if all_line_bboxes:
            x0_sorted = sorted(b[0] for b in all_line_bboxes)
            x1_sorted = sorted(b[2] for b in all_line_bboxes)
            left_margin = x0_sorted[max(0, int(len(x0_sorted) * 0.1))]
            right_margin = x1_sorted[min(len(x1_sorted) - 1, int(len(x1_sorted) * 0.9))]
            content_width = max(1.0, right_margin - left_margin)
            gaps: list[float] = []
            for _b_rect, b_lines in text_blocks:
                for idx in range(1, len(b_lines)):
                    pb = b_lines[idx - 1].get("bbox")
                    cb = b_lines[idx].get("bbox")
                    if pb and cb:
                        g = float(cb[1]) - float(pb[3])
                        if 0.0 <= g <= body_size * 1.5:
                            gaps.append(g)
            if gaps:
                gaps.sort()
                normal_gap = gaps[len(gaps) // 2]
            else:
                normal_gap = body_size * 0.25
        else:
            left_margin = 0.0
            right_margin = float(page.rect.width) if page.rect else 0.0
            content_width = max(1.0, right_margin)
            normal_gap = body_size * 0.25

        try:
            drawings = page.get_drawings()
            quote_bars = _extract_quote_bars(drawings, body_size, table_rect_tuples, page_height)
        except Exception:
            quote_bars = []

        page_width = float(page.rect.width) if page.rect else 0.0
        for b_rect, b_lines in text_blocks:
            parsed_lines: list[tuple[str, str, float, tuple[float, float, float, float], bool]] = []
            for line in b_lines:
                spans = line.get("spans", [])
                raw_plain, styled_text, avg_size, _is_bold = _format_line_spans(
                    spans, body_size
                )
                if not raw_plain:
                    continue
                line_is_ocr = bool(spans) and all(
                    _is_ocr_font(str(sp.get("font", ""))) for sp in spans if sp.get("text", "").strip()
                )
                lb = line.get("bbox")
                curr_bbox = (
                    (float(lb[0]), float(lb[1]), float(lb[2]), float(lb[3]))
                    if lb
                    else (b_rect.x0, b_rect.y0, b_rect.x1, b_rect.y1)
                )
                if line_is_ocr and _is_noise_ocr_text(raw_plain, curr_bbox, page_width):
                    continue
                parsed_lines.append((raw_plain, styled_text, avg_size, curr_bbox, line_is_ocr))

            if not parsed_lines:
                continue

            all_body_lines = all(
                not (
                    (not locr and (
                        avg_sz >= body_size * 1.55
                        or avg_sz >= body_size * 1.30
                        or (avg_sz >= body_size * 1.14 and len(rp) <= 80)
                    ))
                    or bullet_re.match(rp)
                    or ordered_re.match(rp)
                )
                for rp, _st, avg_sz, _cb, locr in parsed_lines
            )
            block_is_sustained_quote = all_body_lines and _is_sustained_quote_block(
                [cb for _rp, _st, _sz, cb, _locr in parsed_lines],
                [rp for rp, _st, _sz, _cb, _locr in parsed_lines],
                left_margin,
                content_width,
                body_size,
            )

            para_words: list[str] = []
            hard_lines: list[str] = []
            block_chunks: list[tuple[str, str]] = []  # (separator_before, text)
            prev_line_bbox: tuple[float, float, float, float] | None = None
            prev_raw_plain: str = ""
            pending_sep: str = "\n"
            para_is_quote: bool = False

            def flush_soft_line() -> None:
                if para_words:
                    joined = _normalize_markdown_text(
                        _smart_join_words(para_words, dehyphenate=True)
                    )
                    if joined:
                        hard_lines.append(joined)
                    para_words.clear()

            def flush_para(next_sep: str = "\n") -> None:
                nonlocal pending_sep, prev_line_bbox, prev_raw_plain, para_is_quote
                flush_soft_line()
                if hard_lines:
                    chunk_text = "  \n".join(hard_lines)
                    if para_is_quote:
                        chunk_text = _format_blockquote(chunk_text)
                    block_chunks.append((pending_sep, chunk_text))
                    hard_lines.clear()
                pending_sep = next_sep
                prev_line_bbox = None
                prev_raw_plain = ""
                para_is_quote = False

            def append_heading(prefix: str, text: str) -> None:
                flush_para("\n")
                if block_chunks and block_chunks[-1][1].startswith(prefix):
                    prev_sep, prev_chunk = block_chunks[-1]
                    prev_body = prev_chunk[len(prefix) :]
                    merged = _normalize_markdown_text(
                        _smart_join_words([prev_body, text], dehyphenate=True)
                    )
                    block_chunks[-1] = (prev_sep, f"{prefix}{merged}")
                else:
                    block_chunks.append((pending_sep, f"{prefix}{text}"))

            for raw_plain, styled_text, avg_size, curr_bbox, line_is_ocr in parsed_lines:
                line_is_quote = block_is_sustained_quote or _has_left_quote_bar(
                    curr_bbox, quote_bars, body_size
                )

                if not line_is_ocr and avg_size >= body_size * 1.55:
                    append_heading("# ", raw_plain)
                elif not line_is_ocr and avg_size >= body_size * 1.30:
                    append_heading("## ", raw_plain)
                elif not line_is_ocr and avg_size >= body_size * 1.14 and len(raw_plain) <= 80:
                    append_heading("### ", raw_plain)
                elif bullet_re.match(raw_plain):
                    flush_para("\n")
                    cleaned = bullet_re.sub("- ", styled_text)
                    chunk = _normalize_markdown_text(cleaned)
                    if line_is_quote:
                        chunk = _format_blockquote(chunk)
                    block_chunks.append((pending_sep, chunk))
                elif ordered_re.match(raw_plain):
                    flush_para("\n")
                    cleaned = ordered_re.sub(r"\1. ", styled_text)
                    chunk = _normalize_markdown_text(cleaned)
                    if line_is_quote:
                        chunk = _format_blockquote(chunk)
                    block_chunks.append((pending_sep, chunk))
                else:
                    if (para_words or hard_lines) and line_is_quote != para_is_quote:
                        flush_para("\n\n")
                    if (
                        para_words
                        and kv_re.match(para_words[-1].strip("*`"))
                        and kv_re.match(raw_plain)
                    ):
                        flush_para("\n")
                        para_is_quote = line_is_quote
                        para_words.append(styled_text)
                    elif prev_line_bbox is not None:
                        kind = _classify_line_break(
                            prev_line_bbox,
                            curr_bbox,
                            prev_raw_plain,
                            left_margin,
                            right_margin,
                            content_width,
                            body_size,
                            normal_gap,
                        )
                        if kind == "paragraph":
                            flush_para("\n\n")
                            para_is_quote = line_is_quote
                            para_words.append(styled_text)
                        elif kind == "hard" and not line_is_ocr:
                            flush_soft_line()
                            para_is_quote = line_is_quote
                            para_words.append(styled_text)
                        else:
                            para_is_quote = line_is_quote
                            para_words.append(styled_text)
                    else:
                        para_is_quote = line_is_quote
                        para_words.append(styled_text)
                    prev_line_bbox = curr_bbox
                    prev_raw_plain = raw_plain

            flush_para("\n")
            if block_chunks:
                parts = [block_chunks[0][1]]
                for sep, chunk in block_chunks[1:]:
                    parts.append(sep + chunk)
                items.append(
                    ((b_rect.x0, b_rect.y0, b_rect.x1, b_rect.y1), "".join(parts))
                )

        page_width = float(page.rect.width) if page.rect else 0.0
        return _sort_blocks_reading_order(items, page_width, page_height)

    def _page_to_markdown(self, page: fitz.Page, body_size: float) -> str:
        items = self._page_to_markdown_items(page, body_size)
        return "\n\n".join(text for _bbox, text in items if text.strip())

    def _export_markdown(self) -> None:
        if not self.page_states or self.pdf_path is None:
            return

        dlg = QDialog(self)
        dlg.setWindowTitle("匯出 Markdown")
        dlg.setMinimumWidth(440)
        layout = QVBoxLayout(dlg)

        radio_local = QRadioButton("快速本機匯出（PyMuPDF / Tesseract OCR 文字層）")
        radio_ai = QRadioButton("本機 Ollama Vision 高精度辨識")
        last_mode = str(self._settings.value("md_export_mode", "local"))
        if last_mode == "ai":
            radio_ai.setChecked(True)
        else:
            radio_local.setChecked(True)
        layout.addWidget(radio_local)
        layout.addWidget(radio_ai)

        base_url = _ollama_base_url()
        ollama_models = _list_ollama_models(base_url)
        ai_box = QWidget(dlg)
        ai_form = QVBoxLayout(ai_box)
        ai_form.setContentsMargins(20, 4, 0, 4)
        combo_model = QComboBox(ai_box)
        combo_model.setEditable(True)
        if ollama_models:
            combo_model.addItems(ollama_models)
        saved_model = str(self._settings.value("md_ollama_model", "")).strip()
        if saved_model and saved_model in ollama_models:
            combo_model.setCurrentText(saved_model)
        elif "qwen3-vl:8b-instruct" in ollama_models:
            combo_model.setCurrentText("qwen3-vl:8b-instruct")
        elif "qwen3-vl:4b-instruct" in ollama_models:
            combo_model.setCurrentText("qwen3-vl:4b-instruct")
        elif ollama_models:
            combo_model.setCurrentIndex(0)
        else:
            combo_model.setCurrentText(saved_model or "qwen3-vl:8b-instruct")

        chk_split = QCheckBox("自動將橫向雙頁展開切分為左右兩頁辨識")
        chk_split.setChecked(bool(self._settings.value("md_ai_split_spreads", True, type=bool)))

        row = QHBoxLayout()
        row.addWidget(QLabel("Ollama 模型："))
        row.addWidget(combo_model, 1)
        ai_form.addLayout(row)
        lbl_model_advice = QLabel(_describe_ollama_model(combo_model.currentText()))
        lbl_model_advice.setWordWrap(True)
        advice_color = "#4B5563" if self._theme == "light" else "#9CA3AF"
        lbl_model_advice.setStyleSheet(f"color: {advice_color}; font-size: 12px;")
        combo_model.currentTextChanged.connect(
            lambda txt: lbl_model_advice.setText(_describe_ollama_model(txt))
        )
        ai_form.addWidget(lbl_model_advice)
        lbl_status = QLabel(
            f"已偵測本機 Ollama（{base_url}，{len(ollama_models)} 個模型）"
            if ollama_models
            else f"未偵測到執行中的 Ollama（{base_url}）"
        )
        lbl_status.setWordWrap(True)
        ai_form.addWidget(lbl_status)
        ai_form.addWidget(chk_split)
        layout.addWidget(ai_box)
        ai_box.setEnabled(radio_ai.isChecked())
        radio_ai.toggled.connect(ai_box.setEnabled)

        total_pages = len(self.page_states)
        range_box = QWidget(dlg)
        range_layout = QVBoxLayout(range_box)
        range_layout.setContentsMargins(0, 6, 0, 2)
        radio_pg_all = QRadioButton(f"全部頁面（共 {total_pages} 頁）")
        radio_pg_cur = QRadioButton(f"僅目前頁面（第 {self.current_page_idx + 1} 頁）")
        radio_pg_custom = QRadioButton("指定頁碼：")
        edit_pg_custom = QLineEdit(f"1-{min(2, total_pages)}")
        edit_pg_custom.setPlaceholderText("例如 1-2, 4")
        edit_pg_custom.setEnabled(False)
        radio_pg_custom.toggled.connect(edit_pg_custom.setEnabled)
        radio_pg_all.setChecked(True)

        range_layout.addWidget(radio_pg_all)
        range_layout.addWidget(radio_pg_cur)
        row_custom = QHBoxLayout()
        row_custom.addWidget(radio_pg_custom)
        row_custom.addWidget(edit_pg_custom, 1)
        range_layout.addLayout(row_custom)
        layout.addWidget(range_box)

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(dlg.accept)
        btns.rejected.connect(dlg.reject)
        layout.addWidget(btns)

        if dlg.exec() != QDialog.DialogCode.Accepted:
            return

        if radio_pg_cur.isChecked():
            target_indices = [self.current_page_idx]
        elif radio_pg_custom.isChecked():
            target_indices = _parse_page_range_spec(edit_pg_custom.text(), total_pages)
            if not target_indices:
                QMessageBox.warning(self, "頁碼格式無效", f"請輸入有效的頁碼範圍（1–{total_pages}）。")
                return
        else:
            target_indices = list(range(total_pages))

        use_ai = radio_ai.isChecked()
        self._settings.setValue("md_export_mode", "ai" if use_ai else "local")

        default_out = self.pdf_path.with_suffix(".md")
        out_path_str, _ = QFileDialog.getSaveFileName(
            self,
            "匯出 Markdown",
            str(default_out),
            "Markdown Files (*.md)",
        )
        if not out_path_str:
            return

        out_path = Path(out_path_str)
        if out_path.suffix.lower() != ".md":
            out_path = out_path.with_suffix(".md")

        if use_ai:
            model = combo_model.currentText().strip() or "qwen3-vl:8b-instruct"
            split_spreads = chk_split.isChecked()
            self._settings.setValue("md_ollama_model", model)
            self._settings.setValue("md_ai_split_spreads", split_spreads)
            self._start_ai_vision_export(out_path, model, base_url, split_spreads, target_indices)
            return

        try:
            canceled = False
            with self._busy_notice(
                "正在分析文件結構...",
                progress_title="匯出 Markdown",
                total=0,
                cancelable=True,
            ) as notice:
                out_doc = self._build_output_document()
                try:
                    total = len(target_indices)
                    body_size = self._estimate_body_font_size(out_doc)
                    raw_pages_items: list[list[tuple[tuple[float, float, float, float], str]]] = []
                    page_heights: list[float] = []
                    notice.update(f"正在擷取文字與表格（0/{total}）...", value=0, maximum=total)
                    for step, pno in enumerate(target_indices):
                        if notice.was_canceled():
                            canceled = True
                            break
                        notice.update(f"正在匯出 Markdown（第 {pno + 1} 頁，{step + 1}/{total}）...", value=step + 1)
                        page = out_doc.load_page(pno)
                        raw_pages_items.append(self._page_to_markdown_items(page, body_size))
                        page_heights.append(float(page.rect.height) if page.rect else 0.0)
                finally:
                    out_doc.close()

            if canceled:
                self.statusBar().showMessage("已取消匯出 Markdown", 4000)
                return

            cleaned_pages = _strip_headers_footers(raw_pages_items, page_heights)
            pages_md = [
                "\n\n".join(text for _bbox, text in items if text.strip())
                for items in cleaned_pages
            ]
            pages_md = [p for p in pages_md if p]

            md_content = "\n\n---\n\n".join(pages_md) + ("\n" if pages_md else "")
            out_path.write_text(md_content, encoding="utf-8")

            if not pages_md:
                self.statusBar().showMessage(f"已匯出空白 Markdown（若為掃描檔請先執行 OCR）：{out_path}", 8000)
                QMessageBox.information(
                    self,
                    "匯出完成",
                    f"已匯出至：\n{out_path}\n\n（未偵測到文字內容，若是掃描 PDF 請先執行 OCR。）",
                )
            else:
                self.statusBar().showMessage(f"已匯出 Markdown：{out_path}", 8000)
                QMessageBox.information(self, "匯出成功", f"已將文件匯出為 Markdown：\n{out_path}")
        except Exception as exc:
            QMessageBox.critical(self, "匯出失敗", f"匯出 Markdown 發生錯誤：\n{exc}")

    def _start_ai_vision_export(
        self,
        out_path: Path,
        model: str,
        base_url: str,
        split_spreads: bool,
        target_indices: list[int] | None = None,
    ) -> None:
        render_scale = 120.0 / 72.0
        indices = target_indices if target_indices is not None else list(range(len(self.page_states)))
        page_images: list[tuple[int, str, bytes]] = []
        skipped_blank = 0
        for idx in indices:
            st = self.page_states[idx]
            qimg = self._render_state_qimage(st, render_scale)
            if split_spreads and qimg.width() > qimg.height() * 1.1:
                mid = qimg.width() // 2
                for side_name, x0, w in (("左頁", 0, mid), ("右頁", mid, qimg.width() - mid)):
                    raw_part = qimg.copy(x0, 0, w, qimg.height())
                    if _is_blank_vision_qimage(raw_part):
                        skipped_blank += 1
                        continue
                    part = _preprocess_vision_qimage(raw_part)
                    buf = QBuffer()
                    buf.open(QIODevice.OpenModeFlag.WriteOnly)
                    part.save(buf, "JPG", 85)
                    page_images.append((idx, f"第 {idx + 1} 頁（{side_name}）", bytes(buf.data())))
            else:
                if _is_blank_vision_qimage(qimg):
                    skipped_blank += 1
                    continue
                part = _preprocess_vision_qimage(qimg)
                buf = QBuffer()
                buf.open(QIODevice.OpenModeFlag.WriteOnly)
                part.save(buf, "JPG", 85)
                page_images.append((idx, f"第 {idx + 1} 頁", bytes(buf.data())))

        if not page_images:
            out_path.write_text("", encoding="utf-8")
            self.statusBar().showMessage(f"已略過 {skipped_blank} 個空白頁面，未執行 AI Vision", 6000)
            QMessageBox.information(self, "匯出完成", f"所選頁面皆為空白或僅含掃描邊框，已輸出空白檔案：\n{out_path}")
            return

        if skipped_blank > 0:
            self.statusBar().showMessage(f"已自動略過 {skipped_blank} 個空白／純雜訊半頁", 5000)

        progress_dlg = QProgressDialog("正在連線至本機 Ollama...", "取消", 0, len(page_images), self)
        progress_dlg.setWindowTitle("Ollama Vision 匯出 Markdown")
        progress_dlg.setWindowModality(Qt.WindowModality.WindowModal)
        progress_dlg.setMinimumDuration(0)
        progress_dlg.setValue(0)
        self._ai_progress_dlg = progress_dlg

        worker = AiVisionExportWorker(page_images, model, base_url, out_path=out_path)
        self._ai_worker = worker

        def on_canceled() -> None:
            worker.requestInterruption()
            if worker.completed_chunks > 0:
                self.statusBar().showMessage(f"已取消，前 {worker.completed_chunks} 張頁面已保留：{out_path}", 8000)
                QMessageBox.information(
                    self,
                    "已取消匯出",
                    f"已中止後續辨識，已完成的前 {worker.completed_chunks} 張頁面已保留於：\n{out_path}",
                )

        progress_dlg.canceled.connect(on_canceled)
        worker.progress.connect(
            lambda cur, tot, msg: (
                progress_dlg.setMaximum(max(1, tot)),
                progress_dlg.setValue(cur),
                progress_dlg.setLabelText(msg),
            )
        )

        def on_done(md_text: str) -> None:
            progress_dlg.close()
            out_path.write_text(md_text, encoding="utf-8")
            suspect_refs = _find_suspicious_bible_refs(md_text)
            msg = f"已將文件匯出為 Markdown：\n{out_path}"
            if suspect_refs:
                preview = "、".join(suspect_refs[:10])
                more = f" 等 {len(suspect_refs)} 處" if len(suspect_refs) > 10 else ""
                msg += f"\n\n建議人工複核以下經文出處（可能混寫中文章數與阿拉伯節數）：\n{preview}{more}"
            self.statusBar().showMessage(f"已透過 AI Vision 匯出 Markdown：{out_path}", 8000)
            QMessageBox.information(self, "匯出成功", msg)

        def on_fail(err: str) -> None:
            progress_dlg.close()
            QMessageBox.critical(self, "AI Vision 匯出失敗", f"發生錯誤：\n{err}")

        worker.finished_md.connect(on_done)
        worker.failed.connect(on_fail)
        worker.start()


def _cli_export_vision_md(
    pdf_paths: list[str],
    model: str | None = None,
    split_spreads: bool = True,
) -> int:
    """Headless CLI: transcribe one or more PDFs to adjacent .md files using local Ollama Vision."""
    base_url = _ollama_base_url()
    if not model:
        installed = _list_ollama_models(base_url)
        if "qwen3-vl:8b-instruct" in installed:
            model = "qwen3-vl:8b-instruct"
        elif "qwen3-vl:4b-instruct" in installed:
            model = "qwen3-vl:4b-instruct"
        elif installed:
            model = installed[0]
        else:
            model = "qwen3-vl:8b-instruct"

    scale = 120.0 / 72.0
    exit_code = 0
    for raw_path in pdf_paths:
        pdf_path = Path(raw_path).expanduser().resolve()
        if not pdf_path.is_file():
            print(f"[跳過] 找不到檔案：{pdf_path}", flush=True)
            exit_code = 1
            continue
        out_path = pdf_path.with_suffix(".md")
        print(f"\n==> {pdf_path.name} -> {out_path.name}（模型：{model}）", flush=True)
        doc = fitz.open(str(pdf_path))
        page_images: list[tuple[str, bytes]] = []
        skipped_blank = 0
        try:
            mat = fitz.Matrix(scale, scale)
            for idx in range(len(doc)):
                page = doc.load_page(idx)
                pix = page.get_pixmap(matrix=mat, colorspace=fitz.csRGB, alpha=False)
                qimg = QImage(
                    pix.samples, pix.width, pix.height, pix.stride, QImage.Format.Format_RGB888
                ).copy()
                if split_spreads and qimg.width() > qimg.height() * 1.1:
                    mid = qimg.width() // 2
                    parts = (
                        (f"第 {idx + 1} 頁（左頁）", qimg.copy(0, 0, mid, qimg.height())),
                        (f"第 {idx + 1} 頁（右頁）", qimg.copy(mid, 0, qimg.width() - mid, qimg.height())),
                    )
                else:
                    parts = ((f"第 {idx + 1} 頁", qimg),)
                for label, raw_part in parts:
                    if _is_blank_vision_qimage(raw_part):
                        skipped_blank += 1
                        continue
                    proc = _preprocess_vision_qimage(raw_part)
                    buf = QBuffer()
                    buf.open(QIODevice.OpenModeFlag.WriteOnly)
                    proc.save(buf, "JPG", 85)
                    page_images.append((label, bytes(buf.data())))
        finally:
            doc.close()

        if skipped_blank:
            print(f"  已自動略過 {skipped_blank} 個空白／純雜訊半頁", flush=True)
        if not page_images:
            out_path.write_text("", encoding="utf-8")
            print(f"  [完成] 無文字內容，已輸出空白檔：{out_path}", flush=True)
            continue

        chunks: list[str] = []
        total = len(page_images)
        try:
            for i, (label, img_bytes) in enumerate(page_images):
                print(f"  [{i + 1}/{total}] 辨識 {label}...", end="", flush=True)
                md = _call_vision_markdown(
                    img_bytes,
                    model,
                    base_url,
                    on_progress=lambda _n: print(".", end="", flush=True),
                )
                print(f" 完成（{len(md)} 字）", flush=True)
                if md:
                    chunks.append(md)
                    out_path.write_text(_join_vision_markdown_chunks(chunks), encoding="utf-8")
        except KeyboardInterrupt:
            print(f"\n  [已中止] 已完成的前 {len(chunks)} 張頁面保留於：{out_path}", flush=True)
            return 130
        except Exception as exc:
            print(f"\n  [失敗] {exc}", flush=True)
            exit_code = 1
            continue

        final_md = _join_vision_markdown_chunks(chunks)
        out_path.write_text(final_md, encoding="utf-8")
        suspect_refs = _find_suspicious_bible_refs(final_md)
        print(f"  [完成] 已匯出：{out_path}", flush=True)
        if suspect_refs:
            preview = "、".join(suspect_refs[:10])
            more = f" 等 {len(suspect_refs)} 處" if len(suspect_refs) > 10 else ""
            print(f"  [提醒] 建議複核經文出處：{preview}{more}", flush=True)
    return exit_code


def main() -> int:
    args = sys.argv[1:]
    if "--ocr-md" in args:
        model: str | None = None
        split_spreads = True
        pdf_args: list[str] = []
        i = 0
        while i < len(args):
            arg = args[i]
            if arg == "--ocr-md":
                i += 1
            elif arg == "--no-split":
                split_spreads = False
                i += 1
            elif arg == "--model" and i + 1 < len(args):
                model = args[i + 1]
                i += 2
            elif arg.startswith("--model="):
                model = arg.split("=", 1)[1]
                i += 1
            else:
                pdf_args.append(arg)
                i += 1
        if not pdf_args:
            print("用法：pdfriend --ocr-md [--model MODEL] [--no-split] <file.pdf ...>")
            return 2
        return _cli_export_vision_md(pdf_args, model=model, split_spreads=split_spreads)

    app = QApplication(sys.argv)
    app.setApplicationName("PDFriend")
    app.setApplicationDisplayName("PDFriend")
    app.setDesktopFileName("pdfriend")
    app.setWindowIcon(make_app_icon())
    win = PDFriendWindow(args)
    win.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
