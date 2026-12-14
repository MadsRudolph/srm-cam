"""A vector-drawing canvas on QGraphicsView: zoom, pan, and tools.

Shared by the CO2 page and meant for the xTool laser page next. What it does
on its own:

* wheel zooms about the mouse; middle-drag, or Space + drag, pans; ``fit()``
  shows ``home`` (the bed) and keeps it fitted as the window resizes until
  the user zooms;
* mouse and key events go to the current ``tool`` first (vcanvas.tools); a
  tool that takes an event returns True, otherwise the view does its normal
  thing (select, drag, rubber band).

Units are the scene's (mm on the lasers).
"""
from __future__ import annotations

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QTransform
from PySide6.QtWidgets import QFrame, QGraphicsView

from gerber2rml.gui2 import theme

ZOOM_MIN, ZOOM_MAX = 0.2, 200.0      # pixels per scene unit


class CanvasView(QGraphicsView):
    zoom_changed = Signal(float)

    def __init__(self, scene, home: QRectF, pan_room: float = 400.0):
        super().__init__(scene)
        self.home = QRectF(home)
        self.setRenderHint(QPainter.Antialiasing)
        self.setDragMode(QGraphicsView.RubberBandDrag)
        self.setBackgroundBrush(QColor(theme.INK))
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setFrameShape(QFrame.NoFrame)
        # room round the work to pan into once zoomed in
        self.setSceneRect(self.home.adjusted(-pan_room, -pan_room, pan_room, pan_room))
        self.tool = None            # the current tool (vcanvas.tools.Tool), or None
        self.fit_mode = True        # refit on resize until the user zooms
        self._pan_from = None       # where a middle / Space drag started
        self.space_down = False

    # ---------- zoom & pan ----------
    def fit(self):
        """The whole of ``home`` in view; it stays fitted as the window resizes."""
        self.fit_mode = True
        # exactly fit_zoom (fitInView leaves a margin, so it read 99 %)
        z = self.fit_zoom()
        self.setTransform(QTransform.fromScale(z, z))
        self.centerOn(self.home.center())
        self.zoom_changed.emit(self.zoom())

    def fit_zoom(self) -> float:
        """Pixels per unit with ``home`` fitted (100 %)."""
        vp = self.viewport().rect()
        return max(1e-6, min(vp.width() / max(1e-6, self.home.width()),
                             vp.height() / max(1e-6, self.home.height())))

    def zoom(self) -> float:
        """Pixels per unit."""
        return self.transform().m11()

    def zoom_by(self, factor: float, anchor=None):
        """Zoom by ``factor`` keeping the scene point under ``anchor`` (view
        pixels; the centre when None) where it is."""
        z = self.zoom()
        factor = min(max(factor, ZOOM_MIN / z), ZOOM_MAX / z)
        if abs(factor - 1) < 1e-9:
            return
        if anchor is None:
            anchor = self.viewport().rect().center()
        before = self.mapToScene(anchor)
        self.fit_mode = False
        self.scale(factor, factor)
        now = self.mapFromScene(before)          # the anchored point has slid: slide it back
        self.pan_by(now.x() - anchor.x(), now.y() - anchor.y())
        self.zoom_changed.emit(self.zoom())

    def pan_by(self, dx_px: float, dy_px: float):
        h, v = self.horizontalScrollBar(), self.verticalScrollBar()
        h.setValue(round(h.value() + dx_px))
        v.setValue(round(v.value() + dy_px))

    def wheelEvent(self, e):
        dy = e.angleDelta().y() or e.angleDelta().x()
        if not dy:
            return
        self.zoom_by(1.0015 ** dy, e.position().toPoint())
        e.accept()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self.fit_mode:
            self.fit()

    def _panning(self, e) -> bool:
        return e.button() == Qt.MiddleButton or (
            e.button() == Qt.LeftButton and self.space_down)

    def _scene_pt(self, e):
        return self.mapToScene(e.position().toPoint())

    def _rest_cursor(self):
        if self.space_down:
            return Qt.OpenHandCursor
        return self.tool.cursor if self.tool is not None else Qt.ArrowCursor

    def mousePressEvent(self, e):
        if self._panning(e):
            self._pan_from = e.position()
            self.viewport().setCursor(Qt.ClosedHandCursor)
            e.accept()
            return
        if self.tool is not None and self.tool.press(self._scene_pt(e), e):
            e.accept()
            return
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        if self._pan_from is not None:
            d = e.position() - self._pan_from
            self._pan_from = e.position()
            self.fit_mode = False
            self.pan_by(-d.x(), -d.y())
            e.accept()
            return
        if self.tool is not None and self.tool.move(self._scene_pt(e), e):
            e.accept()
            return
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        if self._pan_from is not None:
            self._pan_from = None
            self.viewport().setCursor(self._rest_cursor())
            e.accept()
            return
        if self.tool is not None and self.tool.release(self._scene_pt(e), e):
            e.accept()
            return
        super().mouseReleaseEvent(e)

    def keyPressEvent(self, e):
        if self.tool is not None and self.tool.key(e):
            e.accept()
            return
        if e.key() == Qt.Key_Space and not e.isAutoRepeat():
            self.space_down = True
            self.viewport().setCursor(Qt.OpenHandCursor)
            e.accept()
            return
        super().keyPressEvent(e)

    def keyReleaseEvent(self, e):
        if e.key() == Qt.Key_Space and not e.isAutoRepeat():
            self.space_down = False
            self.viewport().setCursor(self._rest_cursor())
            e.accept()
            return
        super().keyReleaseEvent(e)
