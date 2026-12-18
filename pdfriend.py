#!/usr/bin/env python3
"""Complete GUI tool to sign, write, stamp, reorder/swap/rotate pages, print, and flatten PDFs."""

from __future__ import annotations

import copy
import datetime
import math
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

import pymupdf as fitz
from PySide6.QtCore import QBuffer, QEvent, QIODevice, QPointF, QRectF, QSize, QStandardPaths, Qt, QTimer, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QFontMetrics,
    QIcon,
    QImage,
    QKeySequence,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QShortcut,
)
from PySide6.QtPrintSupport import QPrintDialog, QPrinter
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDockWidget,
    QDoubleSpinBox,
    QFileDialog,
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
    QPushButton,
    QSpinBox,
    QStatusBar,
    QToolBar,
    QVBoxLayout,
    QWidget,
)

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
        self.place_mode = mode
        if not self._space_panning:
            self._apply_mode_cursor()

    def _apply_mode_cursor(self) -> None:
        if self._space_panning or self._middle_panning:
            self.viewport().setCursor(Qt.CursorShape.OpenHandCursor)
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

        if event.button() == Qt.MouseButton.RightButton and self.place_mode is None:
            scene_pos = self._map_to_scene_f(event.position())
            self.contextMenuRequested.emit(scene_pos, event.globalPosition().toPoint())
            event.accept()
            return

        if event.button() == Qt.MouseButton.LeftButton:
            scene_pos = self._map_to_scene_f(event.position())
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
        self.setWindowTitle("PDFriend")
        self.resize(1340, 900)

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
        self.setStyleSheet("""
            QMainWindow, QDialog {
                background-color: #1B1E24;
                color: #E5E7EB;
            }
            QToolBar {
                background-color: #232730;
                border: none;
                border-bottom: 1px solid #323846;
                padding: 4px 6px;
                spacing: 4px;
            }
            QToolBar::separator {
                background-color: #3A4150;
                width: 1px;
                margin: 4px 6px;
            }
            QPushButton {
                background-color: #2D3340;
                color: #E5E7EB;
                border: 1px solid #3B4252;
                border-radius: 6px;
                padding: 5px 10px;
                min-height: 20px;
            }
            QPushButton:hover {
                background-color: #384050;
                border-color: #4C566A;
            }
            QPushButton:pressed {
                background-color: #252A34;
            }
            QPushButton:checked {
                background-color: #2563EB;
                border-color: #3B82F6;
                color: #FFFFFF;
                font-weight: 600;
            }
            QPushButton:disabled {
                background-color: #232730;
                color: #6B7280;
                border-color: #2E3440;
            }
            QPushButton#primaryButton {
                background-color: #2563EB;
                border-color: #3B82F6;
                color: #FFFFFF;
                font-weight: 600;
                padding: 5px 12px;
            }
            QPushButton#primaryButton:hover {
                background-color: #1D4ED8;
            }
            QPushButton#primaryButton:disabled {
                background-color: #1E3A8A;
                color: #93C5FD;
            }
            QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox {
                background-color: #1B1E24;
                color: #F3F4F6;
                border: 1px solid #3B4252;
                border-radius: 6px;
                padding: 4px 6px;
                min-height: 20px;
            }
            QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus {
                border-color: #3B82F6;
            }
            QComboBox QAbstractItemView {
                background-color: #232730;
                color: #E5E7EB;
                selection-background-color: #2563EB;
                border: 1px solid #3B4252;
            }
            QCheckBox, QLabel {
                color: #D1D5DB;
            }
            QDockWidget {
                color: #E5E7EB;
                font-weight: 600;
            }
            QDockWidget::title {
                background-color: #232730;
                padding: 6px 8px;
                border-bottom: 1px solid #323846;
            }
            QListWidget {
                background-color: #1F232B;
                border: 1px solid #323846;
                border-radius: 6px;
                padding: 4px;
                outline: none;
            }
            QListWidget::item {
                color: #D1D5DB;
                border-radius: 6px;
                padding: 6px;
                margin: 2px;
            }
            QListWidget::item:hover {
                background-color: #2D3340;
            }
            QListWidget::item:selected {
                background-color: #1E3A8A;
                border: 1px solid #3B82F6;
                color: #FFFFFF;
            }
            QGraphicsView {
                border: none;
                background-color: #2A2C34;
            }
            QStatusBar {
                background-color: #232730;
                color: #9CA3AF;
                border-top: 1px solid #323846;
                padding: 2px 8px;
            }
        """)

    def _build_toolbars(self) -> None:
        tb_file = QToolBar("檔案與頁面", self)
        tb_file.setMovable(False)
        self.addToolBar(Qt.ToolBarArea.TopToolBarArea, tb_file)

        self.btn_open = QPushButton("開啟")
        self.btn_open.clicked.connect(self._prompt_open_pdf)
        tb_file.addWidget(self.btn_open)

        self.btn_pick_sign = QPushButton("簽名圖檔...")
        self.btn_pick_sign.setToolTip("更換預載的透明簽名 PNG")
        self.btn_pick_sign.clicked.connect(self._prompt_sign_png)
        tb_file.addWidget(self.btn_pick_sign)

        self.btn_toggle_dock = QPushButton("頁面管理")
        self.btn_toggle_dock.setCheckable(True)
        self.btn_toggle_dock.setChecked(True)
        tb_file.addWidget(self.btn_toggle_dock)

        tb_file.addSeparator()

        self.btn_prev = QPushButton("◀")
        self.btn_prev.setFixedWidth(30)
        self.btn_prev.clicked.connect(lambda: self._scroll_to_page(self.current_page_idx - 1))
        tb_file.addWidget(self.btn_prev)

        self.spin_page = QSpinBox()
        self.spin_page.setMinimum(1)
        self.spin_page.setFixedWidth(56)
        self.spin_page.valueChanged.connect(self._on_page_spin_changed)
        tb_file.addWidget(self.spin_page)

        self.lbl_total_pages = QLabel(" / 0 ")
        tb_file.addWidget(self.lbl_total_pages)

        self.btn_next = QPushButton("▶")
        self.btn_next.setFixedWidth(30)
        self.btn_next.clicked.connect(lambda: self._scroll_to_page(self.current_page_idx + 1))
        tb_file.addWidget(self.btn_next)

        tb_file.addSeparator()

        self.btn_zoom_out = QPushButton("－")
        self.btn_zoom_out.setFixedWidth(30)
        self.btn_zoom_out.clicked.connect(lambda: self._zoom_by(1.0 / 1.2))
        tb_file.addWidget(self.btn_zoom_out)

        self.btn_zoom_in = QPushButton("＋")
        self.btn_zoom_in.setFixedWidth(30)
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
        self.btn_undo.setToolTip("Ctrl+Z")
        self.btn_undo.clicked.connect(self._undo)
        tb_file.addWidget(self.btn_undo)

        self.btn_redo = QPushButton("重做")
        self.btn_redo.setToolTip("Ctrl+Y")
        self.btn_redo.clicked.connect(self._redo)
        tb_file.addWidget(self.btn_redo)

        self.btn_auto_crop = QPushButton("全頁去黑邊")
        self.btn_auto_crop.setToolTip("自動偵測並裁除所有掃描頁面的黑邊（純本機像素運算，支援 Ctrl+Z 復原）")
        self.btn_auto_crop.clicked.connect(self._auto_crop_all_pages)
        tb_file.addWidget(self.btn_auto_crop)

        tb_file.addSeparator()

        self.btn_print = QPushButton("列印 (Ctrl+P)")
        self.btn_print.clicked.connect(self._print_pdf)
        tb_file.addWidget(self.btn_print)

        self.chk_rasterize = QCheckBox("全頁光柵化")
        self.chk_rasterize.setToolTip("勾選後將整份 PDF 轉為高解析影像再儲存，徹底防擷取與編輯")
        tb_file.addWidget(self.chk_rasterize)

        self.btn_save = QPushButton("儲存壓平 PDF (Ctrl+S)")
        self.btn_save.setObjectName("primaryButton")
        self.btn_save.clicked.connect(self._save_flattened_pdf)
        tb_file.addWidget(self.btn_save)

        self.addToolBarBreak(Qt.ToolBarArea.TopToolBarArea)

        tb_tools = QToolBar("書寫與蓋章工具", self)
        tb_tools.setMovable(False)
        self.addToolBar(Qt.ToolBarArea.TopToolBarArea, tb_tools)

        self.mode_buttons: dict[str | None, QPushButton] = {}
        mode_specs = [
            (None, "選取/移動 (Esc)"),
            ("sign", "蓋簽名 (S)"),
            ("date", "蓋日期 (D)"),
            ("text", "寫文字 (T)"),
            ("draw", "手寫筆 (P)"),
            ("check", "✓"),
            ("cross", "✗"),
            ("punct", "標點 (C)"),
            ("whiteout", "智慧遮蓋 (W)"),
            ("highlight", "螢光筆 (H)"),
            ("crop", "裁切 (X)"),
        ]
        for mode_key, label in mode_specs:
            btn = QPushButton(label)
            btn.setCheckable(True)
            btn.setChecked(mode_key is None)
            btn.clicked.connect(lambda _=False, m=mode_key: self._set_mode(m))
            tb_tools.addWidget(btn)
            self.mode_buttons[mode_key] = btn

        self.combo_punct = QComboBox()
        self.combo_punct.addItems(self.PUNCTUATIONS)
        self.combo_punct.setFixedWidth(64)
        self.combo_punct.setToolTip("選擇繁體中文標點符號並進入蓋章模式")
        self.combo_punct.activated.connect(lambda _idx=0: self._set_mode("punct"))
        tb_tools.addWidget(self.combo_punct)

        tb_tools.addSeparator()

        tb_tools.addWidget(QLabel(" 文字/日期: "))
        self.edit_date = QLineEdit(datetime.date.today().strftime("%Y-%m-%d"))
        self.edit_date.setFixedWidth(135)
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
        self.spin_fontsize.setFixedWidth(64)
        self.spin_fontsize.valueChanged.connect(self._on_text_controls_changed)
        tb_tools.addWidget(self.spin_fontsize)

        tb_tools.addWidget(QLabel(" 筆寬: "))
        self.spin_penwidth = QDoubleSpinBox()
        self.spin_penwidth.setRange(0.5, 12.0)
        self.spin_penwidth.setValue(2.5)
        self.spin_penwidth.setSingleStep(0.5)
        self.spin_penwidth.setFixedWidth(58)
        self.spin_penwidth.valueChanged.connect(self._on_pen_controls_changed)
        tb_tools.addWidget(self.spin_penwidth)

        self.combo_color = QComboBox()
        self.combo_color.addItems(list(self.COLORS.keys()))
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
        self.btn_page_up = QPushButton("↑ 上移")
        self.btn_page_up.setToolTip("與上一頁交換 (Alt+Up)")
        self.btn_page_up.clicked.connect(lambda: self._move_current_page(-1))
        row1.addWidget(self.btn_page_up)

        self.btn_page_down = QPushButton("↓ 下移")
        self.btn_page_down.setToolTip("與下一頁交換 (Alt+Down)")
        self.btn_page_down.clicked.connect(lambda: self._move_current_page(1))
        row1.addWidget(self.btn_page_down)
        layout.addLayout(row1)

        row2 = QHBoxLayout()
        self.btn_swap_page = QPushButton("⇄ 交換頁面...")
        self.btn_swap_page.clicked.connect(self._prompt_swap_page)
        row2.addWidget(self.btn_swap_page)

        self.btn_insert_pdf = QPushButton("＋ 插入 PDF")
        self.btn_insert_pdf.clicked.connect(self._prompt_insert_pdf)
        row2.addWidget(self.btn_insert_pdf)
        layout.addLayout(row2)

        row3 = QHBoxLayout()
        self.btn_rot_ccw = QPushButton("↺ 左轉")
        self.btn_rot_ccw.clicked.connect(lambda: self._rotate_current_page(-90))
        row3.addWidget(self.btn_rot_ccw)

        self.btn_rot_cw = QPushButton("↻ 右轉")
        self.btn_rot_cw.clicked.connect(lambda: self._rotate_current_page(90))
        row3.addWidget(self.btn_rot_cw)

        self.btn_del_page = QPushButton("🗑 刪頁")
        self.btn_del_page.clicked.connect(self._delete_current_page)
        row3.addWidget(self.btn_del_page)
        layout.addLayout(row3)

        self.list_thumbs = QListWidget()
        self.list_thumbs.setIconSize(QSize(130, 175))
        self.list_thumbs.setSpacing(4)
        self.list_thumbs.currentRowChanged.connect(self._on_thumb_selected)
        layout.addWidget(self.list_thumbs)

        self.dock_pages.setWidget(container)
        self.dock_pages.setMinimumWidth(210)
        self.dock_pages.setMaximumWidth(260)
        self.addDockWidget(Qt.DockWidgetArea.LeftDockWidgetArea, self.dock_pages)

    def _build_shortcuts(self) -> None:
        QShortcut(QKeySequence("Ctrl+O"), self, activated=self._prompt_open_pdf)
        QShortcut(QKeySequence("Ctrl+S"), self, activated=self._save_flattened_pdf)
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
            QMessageBox.warning(self, "尚未載入簽名圖", "請先點選「簽名圖檔...」選擇你的透明簽名 PNG。")
            mode = None
        self.view.set_place_mode(mode)
        for key, btn in self.mode_buttons.items():
            btn.setChecked(key == mode)

        hints = {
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
        self.setWindowTitle(f"PDFriend — {path.name}")
        self._rebuild_scene_and_thumbs(scroll_to=0)
        QTimer.singleShot(0, self._fit_width)
        self._update_ui_state()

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
        self._rebuild_scene_and_thumbs(scroll_to=target)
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

    def _rebuild_scene_and_thumbs(self, scroll_to: int | None = None) -> None:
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

        self._rebuild_thumbnails()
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

    def _rebuild_thumbnails(self) -> None:
        self._syncing_page_ui = True
        self.list_thumbs.clear()
        for idx, state in enumerate(self.page_states):
            qimg = self._render_state_qimage(state, 0.28)
            item = QListWidgetItem(QIcon(QPixmap.fromImage(qimg)), f"第 {idx + 1} 頁")
            self.list_thumbs.addItem(item)
        if 0 <= self.current_page_idx < self.list_thumbs.count():
            self.list_thumbs.setCurrentRow(self.current_page_idx)
        self._syncing_page_ui = False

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
        self._push_undo()
        cropped_count = 0
        for state in self.page_states:
            dl, dt, dr, db = self._detect_black_border_margins(state)
            if dl > 0 or dt > 0 or dr > 0 or db > 0:
                self._apply_crop_delta(state, dl, dt, dr, db)
                cropped_count += 1
        if cropped_count == 0:
            self.undo_stack.pop()
            self.dirty = bool(self.undo_stack)
            self.statusBar().showMessage("未偵測到明顯的黑邊需要裁切", 4000)
            return
        self._rebuild_scene_and_thumbs(scroll_to=self.current_page_idx)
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
            self.btn_print,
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

        if hasattr(out_doc, "bake"):
            out_doc.bake()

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

        out_doc = self._build_output_document()
        try:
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

            for i, pno in enumerate(page_indices):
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
            painter.end()
            self.statusBar().showMessage("已送出列印工作", 5000)
        except Exception as exc:
            QMessageBox.critical(self, "列印失敗", f"列印過程發生錯誤：\n{exc}")
        finally:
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
            out_doc = self._build_output_document()
            if self.chk_rasterize.isChecked():
                flat_doc = fitz.open()
                zoom = RASTERIZE_DPI / 72.0
                mat = fitz.Matrix(zoom, zoom)
                for pno in range(out_doc.page_count):
                    src_page = out_doc.load_page(pno)
                    pix = src_page.get_pixmap(matrix=mat, alpha=False)
                    new_page = flat_doc.new_page(width=src_page.rect.width, height=src_page.rect.height)
                    new_page.insert_image(new_page.rect, stream=pix.tobytes("png"))
                out_doc.close()
                flat_doc.save(str(tmp_path), garbage=4, deflate=True)
                flat_doc.close()
            else:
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


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("PDFriend")
    app.setApplicationDisplayName("PDFriend")
    app.setDesktopFileName("pdfriend")
    win = PDFriendWindow(sys.argv[1:])
    win.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
