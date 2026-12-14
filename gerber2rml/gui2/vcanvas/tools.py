"""What the mouse does on the CO2 bed besides selecting and dragging parts.

BedView hands its mouse and key events to the page's current tool first; a
tool that takes an event returns True. Two tools:

* DrawTool: drag out a shape (rubber band preview, Shift = square/circle),
  or click once to type its size; the line tool takes clicks, double-click or
  Enter ends it.
* EditTool ("Edit lines"): click a line of a part to pick it (a straight side
  is picked whole), Shift+click adds, Delete removes the picked lines,
  Shift+Delete the whole paths they are on; drag a corner to move it, or pick
  a corner and press Delete to take it out. Double-click a line: its whole
  path. A path the mouse is over is highlighted (what a click would pick).
  ``paths()`` are the paths anything is picked on (the page sets their
  operation: Cut, Score, Engrave, Raster, Guide).

The page (the "host") owns the parts and the undo; a tool asks it to make
changes. A host provides:

    scene, view                     the QGraphicsScene and the CanvasView
    snap_point(x, y) -> (x, y)      where a drawn point lands (grid, other parts)
    corner_radius(), polygon_sides()  defaults for the next shape
    add_drawn(params, (x, y))       put a drawn shape (shapes.make recipe) there
    draw_typed(kind, (x, y))        a click without a drag: ask for the size
    set_tool(tool_or_None)          change tools (None = Select)
    edit_raw(item, raw, remember=True)  give an item's part a new drawing
    begin_drag(), end_drag()        bracket a change made by dragging (one undo step)
    on_edit_picks(tool)             say what is picked

and its items have ``.part`` (engine.gcc_spirit.layout.Part).
"""
from __future__ import annotations

import math

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QPainterPath, QPen
from PySide6.QtWidgets import QGraphicsPathItem, QGraphicsSimpleTextItem

from gerber2rml.engine.gcc_spirit import shapes
from gerber2rml.gui2 import theme

CLICK_MM = 1.0       # a press and release closer than this is a click, not a drag
PICK_PX = 6          # how near (screen pixels) the mouse must be to pick a line


def _pen(colour, width=1.5, style=Qt.SolidLine):
    pen = QPen(QColor(colour), 0)
    pen.setCosmetic(True)
    pen.setWidthF(width)
    pen.setStyle(style)
    return pen


def _path(pls) -> QPainterPath:
    qp = QPainterPath()
    for pl in pls:
        if len(pl) < 2:
            continue
        qp.moveTo(*pl[0])
        for p in pl[1:]:
            qp.lineTo(*p)
    return qp


class Tool:
    cursor = Qt.CrossCursor

    def __init__(self, page):
        self.page = page

    def press(self, pt: QPointF, e) -> bool:
        return False

    def move(self, pt: QPointF, e) -> bool:
        return False

    def release(self, pt: QPointF, e) -> bool:
        return False

    def double_click(self, pt: QPointF, e) -> bool:
        return False

    def key(self, e) -> bool:
        return False

    def finish(self):
        """The tool is put away: take its marks off the bed."""


# ---------------------------------------------------------------- drawing
class DrawTool(Tool):
    def __init__(self, page, kind: str):
        super().__init__(page)
        self.kind = kind
        self.start = None
        self.points: list[tuple[float, float]] = []     # the line tool's clicks
        self.preview = QGraphicsPathItem()
        self.preview.setPen(_pen(theme.CAUTION, 1.5, Qt.DashLine))
        self.preview.setZValue(60)
        self.label = QGraphicsSimpleTextItem("")
        self.label.setBrush(QColor(theme.CAUTION))
        self.label.setScale(0.4)
        self.label.setZValue(60)
        page.scene.addItem(self.preview)
        page.scene.addItem(self.label)

    def _snap(self, pt: QPointF) -> tuple[float, float]:
        return self.page.snap_point(pt.x(), pt.y())

    def _box(self, a, b, square: bool):
        w, h = b[0] - a[0], b[1] - a[1]
        if square:
            s = max(abs(w), abs(h))
            w, h = math.copysign(s, w or 1), math.copysign(s, h or 1)
        x0, y0 = min(a[0], a[0] + w), min(a[1], a[1] + h)
        return x0, y0, abs(w), abs(h)

    def _show(self, pls, text, at):
        self.preview.setPath(_path(pls))
        self.label.setText(text)
        self.label.setPos(at[0] + 2, at[1] + 2)

    def press(self, pt, e):
        if e.button() != Qt.LeftButton:
            return False
        p = self._snap(pt)
        if self.kind == "line":
            if not self.points:
                self.start = p
            self.points.append(p)
            return True
        self.start = p
        return True

    def move(self, pt, e):
        p = self._snap(pt)
        if self.kind == "line":
            if not self.points:
                return False
            pts = self.points + [p]
            if self.start is not None and len(self.points) == 1 and (e.buttons() & Qt.LeftButton):
                pts = [self.points[0], p]                 # a drag: a straight line
            a, b = pts[-2], pts[-1]
            self._show([pts], f"{math.hypot(b[0] - a[0], b[1] - a[1]):.1f} mm", b)
            return True
        if self.start is None:
            return False
        x0, y0, w, h = self._box(self.start, p, bool(e.modifiers() & Qt.ShiftModifier))
        if w > 0 and h > 0:
            pls = [[(x + x0, y + y0) for x, y in pl]
                   for pl in shapes.make(self._params(w, h))]
            self._show(pls, f"{w:.1f} × {h:.1f} mm", (x0 + w, y0 + h))
        return True

    def _params(self, w, h):
        p = {"kind": self.kind, "w": w, "h": h}
        if self.kind == "rounded":
            p["r"] = min(self.page.corner_radius(), w / 2, h / 2)
        if self.kind == "polygon":
            p["sides"] = self.page.polygon_sides()
        return p

    def release(self, pt, e):
        if e.button() != Qt.LeftButton:
            return False
        p = self._snap(pt)
        if self.kind == "line":
            if len(self.points) == 1 and math.hypot(p[0] - self.points[0][0],
                                                    p[1] - self.points[0][1]) >= CLICK_MM:
                self.points.append(p)                     # dragged: a straight line
                self.end_line()
            self.start = None
            return True
        if self.start is None:
            return False
        a, self.start = self.start, None
        x0, y0, w, h = self._box(a, p, bool(e.modifiers() & Qt.ShiftModifier))
        self.preview.setPath(QPainterPath())
        self.label.setText("")
        if w < CLICK_MM and h < CLICK_MM:
            self.page.draw_typed(self.kind, a)            # a click: type the size
        else:
            self.page.add_drawn(self._params(max(w, 0.1), max(h, 0.1)), (x0, y0))
        return True

    def double_click(self, pt, e):
        if self.kind != "line":
            return False
        self.end_line()
        return True

    def key(self, e):
        if self.kind == "line" and e.key() in (Qt.Key_Return, Qt.Key_Enter):
            self.end_line()
            return True
        if e.key() == Qt.Key_Escape:
            self.points = []
            self.start = None
            self.preview.setPath(QPainterPath())
            self.label.setText("")
            self.page.set_tool(None)
            return True
        return False

    def end_line(self):
        pts = []
        for p in self.points:                             # a double-click adds its point twice
            if not pts or math.hypot(p[0] - pts[-1][0], p[1] - pts[-1][1]) > 1e-6:
                pts.append(p)
        self.points = []
        self.preview.setPath(QPainterPath())
        self.label.setText("")
        if len(pts) >= 2:
            x0, y0 = min(p[0] for p in pts), min(p[1] for p in pts)
            self.page.add_drawn({"kind": "line", "points": [(x - x0, y - y0) for x, y in pts]},
                                (x0, y0))

    def finish(self):
        for it in (self.preview, self.label):
            if it.scene():
                it.scene().removeItem(it)


# ---------------------------------------------------------------- line editing
class EditTool(Tool):
    """Pick lines and corners of ONE part and change them."""
    cursor = Qt.PointingHandCursor

    def __init__(self, page, item):
        super().__init__(page)
        self.item = item
        self.lines: list[tuple[str, int, int]] = []     # picked segments
        self.node = None                                 # picked corner
        self._drag = None                                # (pick, raw before) while a corner moves
        self.mark = QGraphicsPathItem(item)
        self.mark.setPen(_pen(theme.CAUTION, 3.0))
        self.mark.setZValue(5)
        self.nodes = QGraphicsPathItem(item)
        self.nodes.setPen(_pen(theme.TEXT_2, 1.0))
        self.nodes.setZValue(4)
        self.node_mark = QGraphicsPathItem(item)
        self.node_mark.setPen(_pen(theme.CAUTION, 1.5))
        self.node_mark.setBrush(QColor(theme.CAUTION))
        self.node_mark.setZValue(6)
        self.hover = QGraphicsPathItem(item)
        self.hover.setPen(_pen(theme.LIVE, 2.0))
        self.hover.setZValue(3)
        self.refresh()

    def paths(self) -> list[tuple[str, int]]:
        """Every path (colour, index) something is picked on, in order."""
        got = {(c, i) for c, i, _ in self.lines}
        if self.node is not None:
            got.add(self.node[:2])
        return sorted(got)

    def pick_paths(self, paths, add: bool = False):
        """Pick whole paths [(colour, index), ...] (every line of each)."""
        lines = self.item.part.local_by_colour()
        new = []
        for col, i in paths:
            try:
                pl = lines[col][i]
            except (KeyError, IndexError):
                continue
            new += [(col, i, k) for k in range(len(pl) - 1)]
        self.lines = (self.lines + [s for s in new if s not in self.lines]) if add else new
        self.node = None
        self.refresh()

    def double_click(self, pt, e):
        seg = shapes.nearest_segment(self.item.part.local_by_colour(), self._local(pt),
                                     self._tol())
        if seg is None:
            return False
        self.pick_paths([seg[:2]], add=bool(e.modifiers() & Qt.ShiftModifier))
        return True

    # coordinates: the item's local frame is the part's local frame
    def _local(self, pt: QPointF):
        q = self.item.mapFromScene(pt)
        return (q.x(), q.y())

    def _tol(self) -> float:
        z = self.page.view.zoom() or 1.0
        return PICK_PX / z

    def refresh(self):
        """Redraw the marks for what is picked, and the corners."""
        lines = self.item.part.local_by_colour()
        tol = self._tol()
        picked = []
        for col, i, k in self.lines:
            try:
                pl = lines[col][i]
                picked.append([pl[k], pl[k + 1]])
            except (KeyError, IndexError):
                continue
        self.mark.setPath(_path(picked))
        # corners of the paths that have a picked line (all of them, for a small part)
        on = {(c, i) for c, i, _ in self.lines}
        total = sum(len(pl) for pls in lines.values() for pl in pls)
        boxes = QPainterPath()
        r = 3.0 / (self.page.view.zoom() or 1.0)
        for col, pls in lines.items():
            for i, pl in enumerate(pls):
                if total > 400 and (col, i) not in on:
                    continue
                for p in pl:
                    boxes.addRect(p[0] - r, p[1] - r, 2 * r, 2 * r)
        self.nodes.setPath(boxes)
        nm = QPainterPath()
        if self.node is not None:
            col, i, k = self.node
            try:
                p = lines[col][i][k]
                nm.addRect(p[0] - 1.6 * r, p[1] - 1.6 * r, 3.2 * r, 3.2 * r)
            except (KeyError, IndexError):
                self.node = None
        self.node_mark.setPath(nm)
        self.page.on_edit_picks(self)

    def press(self, pt, e):
        if e.button() != Qt.LeftButton:
            return False
        p = self._local(pt)
        lines = self.item.part.local_by_colour()
        tol = self._tol()
        node = shapes.nearest_node(lines, p, tol)
        if node is not None:
            self.node = node
            self.lines = []
            self._drag = (node, self.item.part.raw, False)
            self.page.begin_drag()
            self.refresh()
            return True
        seg = shapes.nearest_segment(lines, p, tol)
        self.node = None
        if seg is None:
            if not self.item.contains(self.item.mapFromScene(pt)):
                self.page.set_tool(None)                 # a click off the part: done editing
                return False
            if not (e.modifiers() & Qt.ShiftModifier):
                self.lines = []
            self.refresh()
            return True
        col, i, k = seg
        run = [(col, i, j) for j in shapes.run_of(lines[col][i], k)]
        if e.modifiers() & Qt.ShiftModifier:
            if seg in self.lines:
                self.lines = [s for s in self.lines if s not in run]
            else:
                self.lines += [s for s in run if s not in self.lines]
        else:
            self.lines = run
        self.refresh()
        return True

    def move(self, pt, e):
        if self._drag is None:
            self._hover(pt)
            return False
        node, before, _moved = self._drag
        part = self.item.part
        _, inv = part.transform()
        q = self._local(pt)
        sq = self.page.snap_point(pt.x(), pt.y())
        q = (q[0] + sq[0] - pt.x(), q[1] + sq[1] - pt.y())
        to = inv(q)
        self.page.edit_raw(self.item, shapes.set_node(before, node, to), remember=False,
                           keep_place=True)
        self._drag = (node, before, True)
        self.refresh()
        return True

    def release(self, pt, e):
        if self._drag is None:
            return False
        self._drag = None
        self.page.end_drag()
        return True

    def key(self, e):
        if e.key() in (Qt.Key_Delete, Qt.Key_Backspace):
            self.delete(whole=bool(e.modifiers() & Qt.ShiftModifier))
            return True
        if e.key() == Qt.Key_Escape:
            if self.lines or self.node:
                self.lines, self.node = [], None
                self.refresh()
            else:
                self.page.set_tool(None)
            return True
        return False

    def delete(self, whole: bool = False):
        raw = self.item.part.raw
        if self.node is not None and not whole:
            new = shapes.delete_nodes(raw, [self.node])
        elif self.lines:
            new = (shapes.delete_paths(raw, self.lines) if whole
                   else shapes.delete_lines(raw, self.lines))
        elif self.node is not None:
            new = shapes.delete_paths(raw, [self.node])
        else:
            return
        self.lines, self.node = [], None
        self.page.edit_raw(self.item, new)
        if self.item.scene() is not None:
            self.refresh()

    def _hover(self, pt):
        lines = self.item.part.local_by_colour()
        seg = shapes.nearest_segment(lines, self._local(pt), self._tol())
        path = QPainterPath()
        if seg is not None:
            pl = lines[seg[0]][seg[1]]
            path = _path([pl])
        self.hover.setPath(path)

    def finish(self):
        for it in (self.mark, self.nodes, self.node_mark, self.hover):
            if it.scene():
                it.scene().removeItem(it)


# ---------------------------------------------------------------- measuring
def measure_words(a, b) -> str:
    """Distance from ``a`` to ``b`` in words: length, across, down, angle."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    ang = math.degrees(math.atan2(-dy, dx))
    return f"{math.hypot(dx, dy):.2f} mm  (across {dx:+.2f}, down {dy:+.2f}, {ang:.1f}°)"


class MeasureTool(Tool):
    """Drag between two points (they snap like drawn points) to read the
    distance; the reading stays until the next drag. Esc: back to Select."""
    kind = "measure"

    def __init__(self, page):
        super().__init__(page)
        self.start = None
        self.line = QGraphicsPathItem()
        self.line.setPen(_pen(theme.CAUTION, 1.5))
        self.line.setZValue(70)
        self.text = QGraphicsSimpleTextItem("")
        self.text.setBrush(QColor(theme.CAUTION))
        self.text.setFlag(self.text.GraphicsItemFlag.ItemIgnoresTransformations)
        self.text.setZValue(71)
        page.scene.addItem(self.line)
        page.scene.addItem(self.text)
        self.words = ""

    def _pt(self, pt, e):
        if e.modifiers() & Qt.ControlModifier:
            return (pt.x(), pt.y())
        return self.page.snap_point(pt.x(), pt.y())

    def press(self, pt, e):
        if e.button() != Qt.LeftButton:
            return False
        self.start = self._pt(pt, e)
        return True

    def move(self, pt, e):
        if self.start is None:
            return False
        b = self._pt(pt, e)
        self.line.setPath(_path([[self.start, b]]))
        self.words = measure_words(self.start, b)
        self.text.setText(self.words)
        self.text.setPos(b[0], b[1])
        return True

    def release(self, pt, e):
        if self.start is None:
            return False
        self.move(pt, e)
        self.start = None
        self.page.show_notes("Measured: " + self.words)
        return True

    def key(self, e):
        if e.key() == Qt.Key_Escape:
            self.page.set_tool(None)
            return True
        return False

    def finish(self):
        for it in (self.line, self.text):
            if it.scene():
                it.scene().removeItem(it)
