"""The CO2 page: DTU's GCC LaserPro Spirit, beside the mill and the xTool.

Ported from the standalone ``spirit`` app (gcc-spirit/spirit/gui.py), which
was tested on the laser: place DXF parts (SVG with the optional svgelements)
on the 740 x 460 mm bed, pick a material, Send. A loaded KiCad board's paste
stencil goes on in one click (``Board stencil``), set up for 7 mil mylar.

Engraving: a part whose lines are set to "Engrave (fill)", a line of text, or
the loaded board's silkscreen (``Board silk``) is filled in a raster job
(engine/gcc_spirit/raster.py), trimmed to the art because the laser sweeps the
whole bitmap. It is a job of its own: with cuts as well, Send sends the
engraving first and the cuts as a second step, so the parts are still held
in the sheet while they are engraved.

Facts about the laser this page is built on (2026-12):

* Y = 0 is the BACK of the bed; the bed's rulers lie along the back and left
  edges, and a cut there lands on the ruler (the hatched no-cut zone).
* A job starts BY ITSELF the moment it arrives, and every job beeps - a jog is
  a job, so arrow presses in a row are collected into ONE move.
* The status question is answered between jobs, never during one: no answer
  means busy. It is asked quietly (``wait=False``) so it never waits for, or
  lands inside, a job being written (``device.LOCK``).
* On Windows GCC's own driver owns the USB device: there is no node here, so
  the page says so and a job is saved as a .gcc file instead.

Nothing talks to the laser while the page is hidden.
"""
from __future__ import annotations

import json
import math
import os
import threading
from pathlib import Path

from PySide6.QtCore import QObject, QPointF, QRectF, QSettings, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QBrush, QColor, QKeySequence, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QButtonGroup, QToolButton,
    QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout, QFrame, QGraphicsItem,
    QGraphicsPathItem, QGraphicsRectItem, QGraphicsScene, QGraphicsSimpleTextItem, QGraphicsView,
    QGridLayout, QGroupBox, QHBoxLayout, QInputDialog, QLabel, QListWidget, QListWidgetItem,
    QApplication, QMenu, QMessageBox, QPushButton,
    QScrollArea, QSpinBox, QVBoxLayout, QWidget,
)

from gerber2rml.engine.gcc_spirit import BED_MM, device, materials
from gerber2rml import platform as plat
from gerber2rml.engine.gcc_spirit import shapes
from gerber2rml.gui2 import co2_dialogs, dialogs, theme, widgets
from gerber2rml.gui2.vcanvas.tools import DrawTool, EditTool, MeasureTool
from gerber2rml.gui2.vcanvas.view import CanvasView
from gerber2rml.gui2.vcanvas.fields import ExprSpin
from gerber2rml.gui2.vcanvas.handles import Handles
from gerber2rml.gui2.vcanvas import snap
from gerber2rml.gui2.undo import PlacementUndo, install as install_undo
from gerber2rml.engine.gcc_spirit.job import (
    PenSetting, build_move_job, build_travel_job, point_paths)
from gerber2rml.engine.gcc_spirit.layout import (
    ENGRAVE, ETCH, GUIDE, OP_LABEL, OPS, VECTOR_OPS, Part, arrange, base_key, clear_path_ops,
    default_etch, frame_paths, import_part, key_op, open_raster_to_lines, load_gcc_parts, load_part, make_job,
    paths_on_layer, plan_layers, set_path_ops, split_part)
from gerber2rml.engine.gcc_spirit import estimate
from gerber2rml.engine.gcc_spirit.raster import DEFAULT_ENGRAVE, engrave_box, engrave_job

BED_W, BED_H = BED_MM
# The bed's own rulers lie along the back (Y = 0) and left (X = 0) edges: a
# cut there lands on the ruler, not the material (seen 2026-12-13). Measured
# on the laser: material pushed against them starts at X ~ -0.3, Y ~ 2.8 mm.
RULER_X, RULER_Y = 1.0, 3.5
OP_COLOUR = {"cut": QColor(theme.DANGER), "score": QColor(theme.LIVE),
             ETCH: QColor(theme.ETCH_LINE), ENGRAVE: QColor(theme.FIXTURE),
             GUIDE: QColor(theme.OUTLINE)}
OP_KEYS = {"cut": "1", "score": "2", ETCH: "3", ENGRAVE: "4", GUIDE: "5"}
OP_TIP = {"cut": "Cut through the material",
          "score": "A light line on the surface",
          ETCH: "A line traced deeper than a score (its own power and speed)",
          ENGRAVE: "Fill the inside (raster engraving): closed shapes only",
          GUIDE: "Shown on the bed to place things by, never burned"}
MODES = ["cut", "score", "colour", ENGRAVE]     # the Lines box, in its order
SETTINGS = ("SRM-CAM", "co2-laser")
HEAD_POLL_MS = 250
AUTOSAVE_MS = 1500
SNAP_PX = 6           # how close (screen pixels) a dragged part comes before it snaps
PANEL_W = 380          # the right-hand panel
LABEL_W = 64           # its field labels, one width so the fields line up
SPIN_W = 84
# the tools above the bed: key, button words, shortcut, tooltip
TOOLS = [
    ("select", "Select", "V", "Pick and drag parts; drag on the empty bed to pick several"),
    ("rect", "Rectangle", "R", "Drag out a rectangle (Shift: a square); click to type its size"),
    ("rounded", "Rounded", "U", "Drag out a rounded rectangle; the corner radius is beside the tools"),
    ("ellipse", "Circle", "O", "Drag out an ellipse (Shift: a circle); click to type its size"),
    ("polygon", "Polygon", "P", "Drag out a regular polygon; the number of sides is beside the tools"),
    ("slot", "Slot", "S", "Drag out a slot (a rectangle with round ends)"),
    ("line", "Line", "L", "Click point after point; double-click or Enter ends the line. "
                          "Drag for one straight line"),
    ("edit", "Edit lines", "E", "Pick lines or corners of the selected part: Delete removes "
                                "them (one side of a rectangle, say); Shift+Delete the whole "
                                "path; drag a corner to move it. Double-click a part also edits it"),
    ("measure", "Measure", "M", "Drag between two points to read the distance (they snap to "
                                "corners and the grid; Ctrl: free)"),
]
PAN_ROOM = 400.0                     # mm round the bed the view can pan into
JOG_COLLECT_MS = 700


def _writable(node: str) -> bool:
    return os.access(node, os.W_OK)


STATUS_HEAD = b"\x1b\x00\x1cHAAS"


def status_answer_ok(st: bytes | None) -> bool:
    """A status answer that is really one: another program asking the same
    node can read ours, or we theirs (an F/X answer is ASCII). Anything that
    is not a status frame with a good checksum is dropped, not parsed."""
    return bool(st) and st.startswith(STATUS_HEAD) and device.check_answer(st)


def shiboken_valid(obj) -> bool:
    try:
        import shiboken6
        return shiboken6.isValid(obj)
    except ImportError:                 # pragma: no cover
        return True


def _start(work) -> None:
    """Talk to the laser off the GUI thread (a write takes as long as the
    laser takes the bytes)."""
    threading.Thread(target=work, daemon=True).start()


# ---------------------------------------------------------------- materials
def load_materials() -> dict:
    """The built-in presets with the user's own (QSettings, JSON) on top."""
    mats = {k: dict(v) for k, v in materials.BUILTIN.items()}
    raw = QSettings(*SETTINGS).value("materials", "")
    try:
        user = json.loads(raw) if raw else {}
    except (TypeError, ValueError):
        user = {}
    if isinstance(user, dict):
        mats.update({k: v for k, v in user.items() if isinstance(v, dict) and "cut" in v})
    return mats


def save_material(name: str, preset: dict) -> None:
    cfg = QSettings(*SETTINGS)
    raw = cfg.value("materials", "")
    try:
        user = json.loads(raw) if raw else {}
    except (TypeError, ValueError):
        user = {}
    user[name] = preset
    cfg.setValue("materials", json.dumps(user))
    cfg.sync()


def delete_material(name: str) -> bool:
    """Take a preset of the user's away (built-in ones cannot be)."""
    cfg = QSettings(*SETTINGS)
    try:
        user = json.loads(cfg.value("materials", "") or "{}")
    except (TypeError, ValueError):
        return False
    if name not in user:
        return False
    del user[name]
    cfg.setValue("materials", json.dumps(user))
    cfg.sync()
    return True


def user_materials() -> set:
    try:
        return set(json.loads(QSettings(*SETTINGS).value("materials", "") or "{}"))
    except (TypeError, ValueError):
        return set()


HAZARD_WORDS = ("pvc", "vinyl", "polycarbonate", "lexan", "abs")


def material_thickness(name: str) -> float | None:
    """The thickness a preset's name says (acrylic-3mm -> 3), or None."""
    import re
    m = re.search(r"(\d+(?:[.,]\d+)?)\s*mm", name.lower())
    if m:
        return float(m.group(1).replace(",", "."))
    m = re.search(r"(\d+)\s*mil", name.lower())
    return float(m.group(1)) * 0.0254 if m else None


def sheet_tint(name: str) -> QColor:
    """The sheet drawn in the colour of what it is (see-through for clear plastics)."""
    low = name.lower()
    if any(w in low for w in ("acrylic", "pmma", "perspex", "plexi", "mylar", "pet")):
        c = QColor(theme.LIVE)
        c.setAlpha(28)
    elif any(w in low for w in ("mdf", "wood", "ply", "card", "paper")):
        c = QColor(theme.COPPER)
        c.setAlpha(55)
    else:
        c = QColor(theme.TEXT_3)
        c.setAlpha(30)
    return c


def text_part(text: str, height_mm: float) -> Part | None:
    """``text`` as closed outlines (bold sans, capitals ``height_mm`` tall),
    a Part set to engrave: the glyphs are filled even-odd, so the inside of
    an O stays."""
    from PySide6.QtGui import QFont, QFontMetricsF, QTransform
    font = QFont("Sans Serif")
    font.setPixelSize(200)
    font.setBold(True)
    path = QPainterPath()
    path.addText(0, 0, font, text)
    cap = QFontMetricsF(font).capHeight() or 140.0
    k = height_mm / cap
    rings = []
    for poly in path.toSubpathPolygons(QTransform.fromScale(k, k)):
        pts = [(q.x(), q.y()) for q in poly]
        if len(pts) < 3:
            continue
        if pts[0] != pts[-1]:
            pts.append(pts[0])
        rings.append(pts)
    if not rings:
        return None
    return Part(text[:30], {ENGRAVE: rings}, mode=ENGRAVE)


def text_rings(text: str, size: float, family: str = "", bold: bool = False):
    """SVG text as outlines for the importer: (rings with the baseline's
    start at (0, 0), in the units of ``size``; how far the text runs)."""
    from PySide6.QtGui import QFont, QFontMetricsF, QTransform
    fam = (family.split(",")[0].strip(" '\"") if family else "") or "Sans Serif"
    font = QFont(fam)
    font.setPixelSize(100)
    font.setBold(bold)
    path = QPainterPath()
    path.addText(0, 0, font, text)
    k = size / 100.0
    rings = []
    for poly in path.toSubpathPolygons(QTransform.fromScale(k, k)):
        pts = [(q.x(), q.y()) for q in poly]
        if len(pts) < 3:
            continue
        if pts[0] != pts[-1]:
            pts.append(pts[0])
        rings.append(pts)
    return rings, QFontMetricsF(font).horizontalAdvance(text) * k


def ask_unitless(parent, name: str) -> str | None:
    """A DXF that does not say its units: millimetres or inches? (None: cancel)."""
    box = QMessageBox(parent)
    box.setWindowTitle("Which units?")
    box.setText(f"{name} does not say what its units are.")
    box.setInformativeText("Was it drawn in millimetres or in inches? The answer is "
                           "remembered for the next drawing without units (you can still fix "
                           "a part's size with ×25.4 / ÷25.4 in its panel).")
    mm = box.addButton("Millimetres", QMessageBox.AcceptRole)
    inch = box.addButton("Inches", QMessageBox.AcceptRole)
    box.addButton(QMessageBox.Cancel)
    box.exec()
    return "mm" if box.clickedButton() is mm else "inches" if box.clickedButton() is inch else None


RECENT_MAX = 8
LAYER_CHOICES = ("cut", "score", ETCH, ENGRAVE, GUIDE)   # the Layers table's boxes


# ---------------------------------------------------------------- the bed
class PartItem(QGraphicsPathItem):
    def __init__(self, part: Part, page: "Co2Page"):
        super().__init__()
        self.part, self.page = part, page
        self.children_paths = []
        self.setFlags(QGraphicsItem.ItemIsMovable | QGraphicsItem.ItemIsSelectable
                      | QGraphicsItem.ItemSendsGeometryChanges)
        self.setAcceptHoverEvents(True)
        self.hovered = False
        self.rebuild()
        self.setPos(part.x, part.y)

    def rebuild(self):
        self.prepareGeometryChange()
        for c in self.children_paths:
            if self.scene():
                self.scene().removeItem(c)
        self.children_paths = []
        w, h = self.part.size()
        box = QPainterPath()
        box.addRect(0, 0, w, h)
        self.setPath(box)
        self.setBrush(QBrush(QColor(255, 255, 255, 1)))  # clickable inside
        self.setPen(QPen(Qt.NoPen))
        for op, pls in self.part.local().items():
            qp = QPainterPath()
            qp.setFillRule(Qt.OddEvenFill)          # engraving: the inside of an O stays clear
            for pl in pls:
                qp.moveTo(*pl[0])
                for pt in pl[1:]:
                    qp.lineTo(*pt)
            child = QGraphicsPathItem(qp, self)
            pen = QPen(OP_COLOUR[op], 0)
            pen.setCosmetic(True)
            pen.setWidthF(1.0 if op in (ENGRAVE, GUIDE) else 1.5)
            if op == GUIDE:
                pen.setStyle(Qt.DotLine)            # placed by, never burned
            if op == ENGRAVE:
                fill = QColor(OP_COLOUR[op])
                fill.setAlpha(150)
                child.setBrush(fill)
            child.setPen(pen)
            child.setAcceptedMouseButtons(Qt.NoButton)
            self.children_paths.append(child)
        if self.part.image:
            self._add_picture(w, h)
        self.setToolTip(self.part.name)      # the name: on hover, never over the artwork
        m = self.page.free_margin()
        if m > 0:
            fr = QGraphicsRectItem(-m, -m, w + 2 * m, h + 2 * m, self)
            pen = QPen(OP_COLOUR["cut"], 0)
            pen.setCosmetic(True)
            pen.setWidthF(1.0)
            pen.setStyle(Qt.DashLine)
            fr.setPen(pen)
            fr.setAcceptedMouseButtons(Qt.NoButton)
            self.children_paths.append(fr)

    def _add_picture(self, w, h):
        """What the picture will engrave, drawn as dark dots on the part."""
        from PySide6.QtGui import QImage, QPixmap
        from PySide6.QtWidgets import QGraphicsPixmapItem
        import numpy as np
        from gerber2rml.engine.gcc_spirit.raster import placed_image
        try:
            bits = placed_image(self.part)[0]
        except ValueError:
            return
        step = max(1, int(max(bits.shape) / 800))    # a preview, not every dot
        b = bits[::step, ::step]
        ink = QColor(theme.FIXTURE)
        rgba = np.zeros(b.shape + (4,), dtype=np.uint8)
        rgba[b > 0] = (ink.red(), ink.green(), ink.blue(), 200)
        rgba = np.ascontiguousarray(rgba)
        img = QImage(rgba.data, b.shape[1], b.shape[0], 4 * b.shape[1],
                     QImage.Format_RGBA8888).copy()
        pix = QGraphicsPixmapItem(QPixmap.fromImage(img), self)
        pix.setScale(w / max(1, b.shape[1]))
        pix.setTransformationMode(Qt.SmoothTransformation)
        pix.setAcceptedMouseButtons(Qt.NoButton)
        self.children_paths.append(pix)

    def paint(self, painter, option, widget=None):
        w, h = self.part.size()
        pen = QPen(QColor(theme.CAUTION) if self.isSelected() else
                   QColor(theme.TEXT_3) if self.hovered else Qt.transparent)
        pen.setCosmetic(True)
        pen.setWidthF(1.5)
        pen.setStyle(Qt.DashLine)
        painter.setPen(pen)
        if id(self.part) in self.page._bad:
            fill = QColor(theme.DANGER)
            fill.setAlpha(45)
        else:
            fill = QColor(theme.CAUTION)
            fill.setAlpha(40 if self.isSelected() else 0)
        painter.setBrush(fill)
        painter.drawRect(QRectF(0, 0, w, h))

    def hoverEnterEvent(self, e):
        self.hovered = True
        self.update()

    def hoverLeaveEvent(self, e):
        self.hovered = False
        self.page.hover_path(None, None)
        self.update()

    def hoverMoveEvent(self, e):
        self.page.hover_path(self, e.scenePos())
        super().hoverMoveEvent(e)

    def mousePressEvent(self, e):
        # pressed on the part that is already the only one selected: a click
        # (no drag) then picks the path under the mouse (Figma's click-to-enter)
        sel = self.page.selected()
        self._again = (e.button() == Qt.LeftButton and sel == [self]
                       and not (e.modifiers() & (Qt.ShiftModifier | Qt.ControlModifier)))
        self._press_at = e.scenePos()
        self.page.begin_drag()
        super().mousePressEvent(e)

    def mouseReleaseEvent(self, e):
        super().mouseReleaseEvent(e)
        self.page.end_drag()
        if getattr(self, "_again", False):
            d = e.scenePos() - self._press_at
            if math.hypot(d.x(), d.y()) * (self.page.view.zoom() or 1.0) < 3:
                self.page.drill(self, e.scenePos())
        self._again = False

    def itemChange(self, change, value):
        if change == QGraphicsItem.ItemPositionChange:
            p: QPointF = value
            free = self.page._placing or bool(
                QApplication.keyboardModifiers() & Qt.ControlModifier)   # Ctrl: no snapping
            snap = 0 if free else self.page.snap_mm()
            x, y = p.x(), p.y()
            if snap > 0:
                x, y = round(x / snap) * snap, round(y / snap) * snap
            if not free and self.page._drag_before is not None:
                x, y = self.page.smart_snap(self, x, y)
            w, h = self.part.size()
            x = min(max(x, 0.0), BED_W - w)
            y = min(max(y, 0.0), BED_H - h)
            return QPointF(x, y)
        if change == QGraphicsItem.ItemPositionHasChanged:
            self.part.x, self.part.y = self.pos().x(), self.pos().y()
            self.page.on_part_moved(self)
        return super().itemChange(change, value)


class BedView(CanvasView):
    """The CO2 bed: the canvas, plus dropped files and the head's menu."""
    files_dropped = Signal(list)
    point_requested = Signal(float, float)
    move_requested = Signal(float, float)

    def __init__(self, scene):
        super().__init__(scene, QRectF(-15, -15, BED_W + 30, BED_H + 30), PAN_ROOM)
        self.setAcceptDrops(True)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    dragMoveEvent = dragEnterEvent

    def dropEvent(self, e):
        self.files_dropped.emit([u.toLocalFile() for u in e.mimeData().urls()])

    part_menu = Signal(object, object)       # (part item, global position)

    def contextMenuEvent(self, e):
        p = self.mapToScene(e.pos())
        x, y = p.x(), p.y()
        it = self.itemAt(e.pos())
        while it is not None and it.parentItem() is not None:
            it = it.parentItem()
        if isinstance(it, PartItem):
            self.part_menu.emit(it, e.globalPos())
            return
        if not (0 <= x <= BED_W and 0 <= y <= BED_H):
            return
        m = QMenu(self)
        mv = m.addAction(f"Move head here  (X {x:.1f}, Y {y:.1f} mm)")
        a = m.addAction("Point laser here (small circle, laser off)")
        got = m.exec(e.globalPos())
        if got is mv:
            self.move_requested.emit(x, y)
        elif got is a:
            self.point_requested.emit(x, y)

    part_double_clicked = Signal(object)

    def mouseDoubleClickEvent(self, e):
        """Double-click on the empty bed: send the head there; on a part: edit its lines."""
        p = self.mapToScene(e.position().toPoint())
        if self.tool is not None and self.tool.double_click(p, e):
            e.accept()
            return
        it = self.itemAt(e.position().toPoint())
        while it is not None and it.parentItem() is not None:
            it = it.parentItem()
        if isinstance(it, PartItem):
            self.part_double_clicked.emit(it)
            e.accept()
            return
        on_part = it is not None and bool(
            it.flags() & QGraphicsItem.ItemIsSelectable
            or (it.parentItem() and it.parentItem().flags() & QGraphicsItem.ItemIsSelectable))
        if not on_part and 0 <= p.x() <= BED_W and 0 <= p.y() <= BED_H:
            self.move_requested.emit(p.x(), p.y())
            e.accept()
            return
        super().mouseDoubleClickEvent(e)


class _Sender(QObject):
    """Carries a worker thread's result back to the page's thread."""
    done = Signal(str, bool)
    info = Signal(str)


# ---------------------------------------------------------------- the page
class Co2Page(QWidget):
    """``board`` returns ``(gerber_folder, name)`` of the board loaded in the
    window, or None: what Board stencil cuts."""

    def __init__(self, parent=None, board=None):
        super().__init__(parent)
        self.board = board or (lambda: None)
        self.items: list[PartItem] = []
        self._syncing = False
        self.node: str | None = None
        self.node_note = ""
        self.head_pos = None      # last position the laser reported
        self.head_busy = False
        self.jog_target = None    # where the last move was sent
        self.sending = False
        self.last_message = ""
        self._engraved_for = None  # parts the engraving was sent for (step 1 of 2)
        self._eng_cache = (None, None)
        self._est_cache = (None, 0.0)
        self._auto_board = None    # the board whose stencil was put on the bed by itself
        self._paste_sides = {}     # folder -> sides with paste openings
        self._bad = set()          # id() of the parts a problem is about (tinted)
        self._drag_before = None   # the parts as they were when a drag began
        self._placing = False      # True while a part is put exactly somewhere (no snap)
        self.undo = PlacementUndo(self._sync_undo_buttons)

        self.scene = QGraphicsScene(-20, -20, BED_W + 40, BED_H + 40)
        self.draw_bed()
        self.view = BedView(self.scene)
        self.handles = Handles(self, self.scene)
        self.guides = QGraphicsPathItem()           # smart-snap lines while dragging
        gp = QPen(QColor(theme.LIVE), 0)
        gp.setCosmetic(True)
        gp.setStyle(Qt.DashLine)
        self.guides.setPen(gp)
        self.guides.setZValue(70)
        self.scene.addItem(self.guides)
        self.view.files_dropped.connect(self.add_files)
        self.view.point_requested.connect(self.point_here)
        self.view.move_requested.connect(lambda x, y: self.move_head(x, y))
        self.scene.selectionChanged.connect(self.on_selection)

        self._build_toolbar()
        self._build_panel()
        self._build_foot()
        right = QWidget()
        right.setObjectName("panel")
        rv = QVBoxLayout(right)
        rv.setContentsMargins(theme.GAP_M, theme.GAP_S, theme.GAP_M, theme.GAP_S)
        rv.setSpacing(theme.GAP_S)
        rv.addWidget(self.panel_scroll, 1)
        rv.addWidget(self.foot)
        right.setFixedWidth(PANEL_W)
        left = QVBoxLayout()
        left.setContentsMargins(0, 0, 0, 0)
        left.setSpacing(theme.GAP_XS)
        left.addWidget(self.toolbar_w)
        left.addWidget(self.view, 1)
        h = QHBoxLayout(self)
        h.setContentsMargins(theme.GAP_S, theme.GAP_S, theme.GAP_S, theme.GAP_S)
        h.setSpacing(theme.GAP_S)
        h.addLayout(left, 1)
        h.addWidget(right)
        self.view.part_double_clicked.connect(self.edit_lines)
        self.view.part_menu.connect(self.part_menu)
        self.view.zoom_changed.connect(
            lambda z: self.zoom_label.setText(f"{z / self.view.fit_zoom() * 100:.0f} %"))
        self._build_shortcuts()

        self.autosave_timer = QTimer(self)
        self.autosave_timer.setSingleShot(True)
        self.autosave_timer.timeout.connect(self.autosave)
        self._recover = self.read_autosave()
        self.restore_btn.setVisible(bool(self._recover))
        if self._recover:
            self.restore_btn.setText(f"Restore last session ({len(self._recover[0])} parts)")
        install_undo(self, self.do_undo, self.do_redo)
        self._sync_undo_buttons()

        # live head marker
        hp = QPainterPath()
        hp.addEllipse(QPointF(0, 0), 4, 4)
        for a, b in (((-9, 0), (-2, 0)), ((2, 0), (9, 0)), ((0, -9), (0, -2)), ((0, 2), (0, 9))):
            hp.moveTo(*a)
            hp.lineTo(*b)
        self.head = QGraphicsPathItem(hp)
        self.head.setPen(QPen(QColor(theme.TOOL), 0.8))
        self.head.setZValue(50)
        self.head.setVisible(False)
        self.scene.addItem(self.head)
        self.head_label = QGraphicsSimpleTextItem("")
        self.head_label.setBrush(QColor(theme.TOOL))
        self.head_label.setScale(0.35)
        self.head_label.setZValue(50)
        self.head_label.setVisible(False)
        self.scene.addItem(self.head_label)
        self.jog_marker = QGraphicsPathItem(hp)     # where the head is going
        self.jog_marker.setPen(QPen(QColor(theme.TOOL), 0.5, Qt.DashLine))
        self.jog_marker.setZValue(49)
        self.jog_marker.setVisible(False)
        self.scene.addItem(self.jog_marker)

        self.sender_obj = _Sender(self)
        self.sender_obj.done.connect(self.on_sent)
        self.sender_obj.info.connect(self.on_info)
        self.jog_timer = QTimer(self)
        self.jog_timer.setSingleShot(True)
        self.jog_timer.timeout.connect(self.send_move)
        # Both timers run only while the page is on screen.
        self.status_timer = QTimer(self)
        self.status_timer.timeout.connect(self.refresh_status)
        self.head_timer = QTimer(self)
        self.head_timer.timeout.connect(self.refresh_head)

        self.mats = load_materials()
        self.material.addItems(list(self.mats))
        self.material.setCurrentText("acrylic-3mm")
        self.update_sheet()
        self.on_selection()

    # ---------- building the page ----------
    def _tool_button(self, text, tip, fn=None, menu=None):
        b = QToolButton()
        b.setText(text)
        b.setToolTip(tip)
        b.setAutoRaise(True)
        b.setCursor(Qt.PointingHandCursor)
        if fn is not None:
            b.clicked.connect(lambda _=False: fn())
        if menu is not None:
            b.setMenu(menu)
            b.setPopupMode(QToolButton.MenuButtonPopup if fn else QToolButton.InstantPopup)
        return b

    def _build_toolbar(self):
        """Two slim rows over the bed: adding and changing parts, then the
        drawing tools and the view."""
        self.toolbar_w = QWidget()
        v = QVBoxLayout(self.toolbar_w)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(2)
        row1 = QHBoxLayout()
        row1.setSpacing(2)
        self.add_row = row1
        self.files_btn = self._tool_button(
            "Add files…", "DXF or SVG drawings, or a saved .gcc job (Ctrl+O). You can also "
            "drag files onto the bed.", self.open_files)
        self.text_btn = self._tool_button("Text…", "A line of text to engrave (T)",
                                          lambda: self.add_text())
        self.stencil_menu = QMenu(self)
        self.stencil_btn = self._tool_button(
            "Board stencil", "The loaded board's solder-paste stencil, set up for 7 mil mylar: "
            "paste holes cut, board outline marked, cut free. The arrow picks the side when "
            "the board has paste on both.", lambda: self.add_board_stencil(),
            self.stencil_menu)
        for text, side in (("Top side", "top"), ("Bottom side (mirrored)", "bottom"),
                           ("Both sides", "both")):
            act = self.stencil_menu.addAction(text)
            act.triggered.connect(lambda _=False, sd=side: self.add_board_stencil(sd))
        self.stencil_menu.aboutToShow.connect(self._sync_stencil_menu)
        self.silk_btn = self._tool_button(
            "Board silk", "The loaded board's top silkscreen, engraved (filled). Its outline is "
            "a dotted guide to place it by: never burned.", lambda: self.add_board_silk())
        for w in (self.files_btn, self.text_btn, self.stencil_btn, self.silk_btn):
            row1.addWidget(w)
        self.add_extras = QHBoxLayout()          # later additions (picture, test grid)
        self.add_extras.setSpacing(2)
        row1.addLayout(self.add_extras)
        mk = QMenu(self)
        for text, tip, fn in (
                ("Holes and cut-outs…", "Screw holes, sockets, switches: one, a grid or a ring",
                 self.add_holes),
                ("Plate for the board", "The loaded board's outline with its mounting holes: "
                 "a lid or base plate that fits it", self.add_board_plate),
                ("Picture to engrave…", "A photo or logo (PNG, JPG), engraved as dots",
                 self.add_picture),
                ("Power / speed test grid…", "Squares at stepped settings, labelled: find the "
                 "right setting for a new material", self.add_test_grid),
                (None, None, None),
                ("Grid copy…", "Copies of the selected parts in rows and columns",
                 self.grid_copy),
                ("Outline around (offset)…", "A new outline a set distance outside (or inside) "
                 "the selected part", self.offset_part),
                ("Combine (union)", "The selected closed shapes as one", lambda: self.combine("union")),
                ("Subtract", "The other selected shapes cut out of the first one picked",
                 lambda: self.combine("difference")),
                ("Overlap only (intersect)", "Only where the selected shapes overlap",
                 lambda: self.combine("intersection"))):
            if text is None:
                mk.addSeparator()
                continue
            a = mk.addAction(text)
            a.setToolTip(tip)
            a.triggered.connect(lambda _=False, fn=fn: fn())
        mk.setToolTipsVisible(True)
        self.make_btn = self._tool_button("Make", "Holes, a plate for the board, pictures, a "
                                          "test grid, copies, outlines and combining shapes",
                                          menu=mk)
        self.add_extras.addWidget(self.make_btn)
        row1.addSpacing(theme.GAP_M)
        self.edit_row = QHBoxLayout()
        self.edit_row.setSpacing(2)
        for text, tip, fn in (("Arrange", "Pack all parts onto the sheet", self.do_arrange),
                              ("Duplicate", "A copy beside each selected part (Ctrl+D)",
                               self.duplicate),
                              ("Delete", "Remove the selected parts (Delete)", self.delete)):
            self.edit_row.addWidget(self._tool_button(text, tip, fn))
        row1.addLayout(self.edit_row)
        row1.addSpacing(theme.GAP_M)
        self.undo_btn = self._tool_button("Undo", "Undo the last change to the parts (Ctrl+Z)",
                                          self.do_undo)
        self.redo_btn = self._tool_button("Redo", "Redo (Ctrl+Shift+Z or Ctrl+Y)", self.do_redo)
        row1.addWidget(self.undo_btn)
        row1.addWidget(self.redo_btn)
        row1.addStretch(1)
        self.restore_btn = self._tool_button("Restore last session", "Put back the parts that "
                                             "were on the bed when SRM-CAM last closed",
                                             self.restore_session)
        self.restore_btn.setVisible(False)
        row1.addWidget(self.restore_btn)
        lm = QMenu(self)
        for text, sc, fn in (("Open layout…", "Ctrl+Shift+O", self.open_layout),
                             ("Save layout…", "Ctrl+S", self.save_layout),
                             ("Clear the bed", "", self.clear_bed)):
            a = lm.addAction(text)
            if sc:
                a.setShortcut(QKeySequence(sc))
            a.triggered.connect(lambda _=False, fn=fn: fn())
        self.recent_menu = lm.addMenu("Open recent")
        self.recent_menu.aboutToShow.connect(self.fill_recent)
        self.layout_btn = self._tool_button(
            "Layout", "Save the whole bed (parts, places, settings) as a file, or open one "
            "(Ctrl+S, Ctrl+Shift+O). The bed is also kept as you go and offered back after a "
            "restart.", menu=lm)
        row1.addWidget(self.layout_btn)
        v.addLayout(row1)

        row2 = QHBoxLayout()
        row2.setSpacing(2)
        self.toolbar = row2
        self.tool_buttons = {}
        self.tool_group = QButtonGroup(self)
        self.tool_group.setExclusive(True)
        for key, text, sc, tip in TOOLS:
            b = self._tool_button(text, f"{tip}  ({sc})")
            b.setCheckable(True)
            b.clicked.connect(lambda _=False, k=key: self.pick_tool(k))
            self.tool_group.addButton(b)
            self.tool_buttons[key] = b
            row2.addWidget(b)
            a = QAction(self)
            a.setShortcut(QKeySequence(sc))
            a.setShortcutContext(Qt.WidgetWithChildrenShortcut)
            a.triggered.connect(lambda _=False, k=key: self.pick_tool(k))
            self.addAction(a)
        self.tool_buttons["select"].setChecked(True)
        self.radius_spin = ExprSpin()
        self.radius_spin.setRange(0, 200)
        self.radius_spin.setValue(3)
        self.radius_spin.setPrefix("corner ")
        self.radius_spin.setSuffix(" mm")
        self.radius_spin.setToolTip("Corner radius of the next rounded rectangle")
        self.sides_spin = QSpinBox()
        self.sides_spin.setRange(3, 64)
        self.sides_spin.setValue(6)
        self.sides_spin.setSuffix(" sides")
        self.sides_spin.setToolTip("Corners of the next polygon")
        for w in (self.radius_spin, self.sides_spin):
            w.setVisible(False)
            row2.addWidget(w)
        row2.addStretch(1)
        self.order_btn = self._tool_button(
            "Cut order", "Number every line in the order the laser burns it, with the moves "
            "between them dotted: engraving first, then engrave lines, scores, cuts (holes "
            "before outlines)", lambda: self.show_order(self.order_btn.isChecked()))
        self.order_btn.setCheckable(True)
        row2.addWidget(self.order_btn)
        self.zoom_label = QLabel("")
        self.zoom_label.setStyleSheet(f"color: {theme.TEXT_3}")
        row2.addWidget(self.zoom_label)
        self.fit_btn = self._tool_button(
            "Fit", "Show the whole bed (F). Wheel zooms about the mouse; drag with the middle "
            "button, or hold Space and drag, to pan.", lambda: self.view.fit())
        row2.addWidget(self.fit_btn)
        self.help_btn = self._tool_button("?", "Keyboard shortcuts (?)", self.show_shortcuts)
        row2.addWidget(self.help_btn)
        v.addLayout(row2)

    def _spin(self, lo, hi, value=0.0, suffix=" mm", decimals=1, tip=""):
        s = ExprSpin()
        s.setRange(lo, hi)
        s.setDecimals(decimals)
        s.setSuffix(suffix)
        s.setValue(value)
        s.setMinimumWidth(SPIN_W)
        if tip:
            s.setToolTip(tip)
        return s

    def _form(self):
        f = QFormLayout()
        f.setContentsMargins(0, 0, 0, 0)
        f.setHorizontalSpacing(theme.GAP_M)
        f.setVerticalSpacing(theme.GAP_S)
        f.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)
        f.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        return f

    def _label(self, text):
        lab = QLabel(text)
        lab.setFixedWidth(LABEL_W)
        lab.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        lab.setStyleSheet(f"color: {theme.TEXT_2}")
        return lab

    def _pair(self, a_text, a, b_text, b):
        row = QHBoxLayout()
        row.setSpacing(theme.GAP_XS)
        for t, w in ((a_text, a), (b_text, b)):
            lab = QLabel(t)
            lab.setStyleSheet(f"color: {theme.TEXT_3}")
            row.addWidget(lab)
            row.addWidget(w, 1)
        return row

    def _build_panel(self):
        """The right-hand panel: what applies to the selection, then the material."""
        sum_tip = " Type a number or a sum: 40/2, +5, *2."
        col = QVBoxLayout()
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(theme.GAP_L)

        # --- one part selected
        self.part_sec = widgets.Section("Part")
        self.sel_name = QLabel("–")
        self.sel_name.setFont(theme.font("head"))
        self.sel_name.setWordWrap(True)
        self.sel_size = QLabel("")
        self.sel_size.setWordWrap(True)
        self.sel_size.setStyleSheet(f"color: {theme.TEXT_3}")
        self.part_sec.add(self.sel_name)
        self.part_sec.add(self.sel_size)
        self.sx = self._spin(0, BED_W, tip="From the left edge of the bed." + sum_tip)
        self.sy = self._spin(0, BED_H, tip="From the back of the bed." + sum_tip)
        for w in (self.sx, self.sy):
            w.valueChanged.connect(self.on_xy_edit)
        self.sw = self._spin(0.1, BED_W, 1, decimals=2,
                             tip="Size on the bed. The handles round the part do the same."
                             + sum_tip)
        self.sh = self._spin(0.1, BED_H, 1, decimals=2, tip=self.sw.toolTip())
        self.sw.valueChanged.connect(lambda _v: self.on_size_edit("w"))
        self.sh.valueChanged.connect(lambda _v: self.on_size_edit("h"))
        self.lock = QCheckBox("Keep proportions")
        self.lock.setChecked(True)
        self.lock.setToolTip("Width and height change together (Shift on a handle does the same)")
        self.sang = self._spin(-360, 360, 0, " °", 1,
                               "Turn, clockwise, about the part's centre. Or drag the round "
                               "knob outside its corner (Shift: 15° steps)." + sum_tip)
        self.sang.setWrapping(True)
        self.sang.valueChanged.connect(self.on_angle_edit)
        self.mode = QComboBox()
        self.mode.addItems(["Cut everything", "Score everything", "By colour (blue = score)",
                            "Engrave (fill)"])
        self.mode.setToolTip("What the laser does with this part's lines. Open lines can be cut "
                             "or scored, not engraved (filled).")
        self.mode.currentIndexChanged.connect(self.on_mode)
        f = self._form()
        f.addRow(self._label("Position"), self._pair("X", self.sx, "Y", self.sy))
        f.addRow(self._label("Size"), self._pair("W", self.sw, "H", self.sh))
        f.addRow(self._label(""), self.lock)
        f.addRow(self._label("Angle"), self.sang)
        self.sr = self._spin(0, 230, 3, decimals=2, tip="Corner radius: it stays this size when "
                             "the rectangle is stretched." + sum_tip)
        self.sr.valueChanged.connect(lambda v: self.on_shape_field("r", v))
        self.sn = QSpinBox()
        self.sn.setRange(3, 64)
        self.sn.setToolTip("Number of corners")
        self.sn.valueChanged.connect(lambda v: self.on_shape_field("sides", v))
        self.r_row = QWidget()
        rl = QHBoxLayout(self.r_row)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.addWidget(self._label("Corners"))
        rl.addWidget(self.sr, 1)
        self.n_row = QWidget()
        nl = QHBoxLayout(self.n_row)
        nl.setContentsMargins(0, 0, 0, 0)
        nl.addWidget(self._label("Sides"))
        nl.addWidget(self.sn, 1)
        f.addRow(self.r_row)
        f.addRow(self.n_row)
        f.addRow(self._label("Lines"), self.mode)
        self.part_sec.add_layout(f)
        self.rot_btn = self._tool_button("Rotate 90°", "A quarter turn (Ctrl+R)", self.rotate)
        self.mirror_h_btn = self._tool_button("Mirror ↔", "Flip left-right (Shift+H)",
                                              lambda: self.mirror("h"))
        self.mirror_v_btn = self._tool_button("Mirror ↕", "Flip top-bottom (Shift+V)",
                                              lambda: self.mirror("v"))
        self.shape_btn = self._tool_button("Edit shape…", "Change a drawn shape's size, corner "
                                           "radius or sides", self.edit_shape)
        self.lines_btn = self._tool_button("Edit lines", "Pick lines or corners of this part to "
                                           "delete or move (E, or double-click the part)",
                                           lambda: self.pick_tool("edit"))
        row = QHBoxLayout()
        row.setSpacing(2)
        self.centre_btn = self._tool_button("Centre", "Put it in the middle of the sheet",
                                            self.centre_on_sheet)
        for b in (self.rot_btn, self.mirror_h_btn, self.mirror_v_btn, self.centre_btn,
                  self.shape_btn, self.lines_btn):
            row.addWidget(b)
        row.addStretch(1)
        self.part_sec.add_layout(row)
        # a stencil: its side, and smaller openings
        self.stencil_box = QWidget()
        sv = self._form()
        self.stencil_box.setLayout(sv)
        self.side_label = QLabel("")
        self.side_switch = self._tool_button("Switch side", "Make this the stencil for the "
                                             "board's other side", self.switch_stencil_side)
        self.side_add = self._tool_button("Add other side", "Put the other side's stencil on "
                                          "the bed too", self.add_other_side)
        srow = QHBoxLayout()
        srow.setSpacing(2)
        srow.addWidget(self.side_label)
        srow.addStretch(1)
        srow.addWidget(self.side_switch)
        srow.addWidget(self.side_add)
        sv.addRow(self._label("Side"), srow)
        self.shrink_kind = QComboBox()
        self.shrink_kind.addItems(["Full size", "Smaller by %", "Smaller by mm a side"])
        self.shrink_kind.setToolTip("Make the paste openings smaller than the pads: less paste, "
                                    "fewer solder bridges on fine-pitch parts")
        self.shrink_val = self._spin(0, 50, 10, "", 2)
        sh_row = QHBoxLayout()
        sh_row.setSpacing(theme.GAP_XS)
        sh_row.addWidget(self.shrink_kind, 1)
        sh_row.addWidget(self.shrink_val)
        sv.addRow(self._label("Openings"), sh_row)
        self.frame_mm = self._spin(0, 40, 0, " mm", 1)
        self.frame_mm.setSpecialValueText("none")
        self.frame_mm.setToolTip("Cut the stencil out of the sheet with a frame this much "
                                 "bigger than the board (none: cut nothing round it)")
        self.pins = QCheckBox("Pin holes")
        self.pins.setChecked(True)
        self.pins.setToolTip("3 mm holes in the frame's corners: drill the same pattern in a "
                             "jig board and pin stencil and board together")
        fr_row = QHBoxLayout()
        fr_row.setSpacing(theme.GAP_XS)
        fr_row.addWidget(self.frame_mm)
        fr_row.addWidget(self.pins)
        fr_row.addStretch(1)
        sv.addRow(self._label("Frame"), fr_row)
        self.outline_kind = QComboBox()
        self.outline_kind.addItems(["Scored on the foil", "Only shown (guide)"])
        self.outline_kind.setToolTip("The board's outline: a light line on the foil to line "
                                     "it up by, or only on the screen")
        sv.addRow(self._label("Outline"), self.outline_kind)
        for w in (self.frame_mm, self.pins, self.outline_kind):
            sig = getattr(w, "valueChanged", None) or getattr(w, "currentIndexChanged", None) \
                or w.toggled
            sig.connect(self.on_shrink_edit)
        self.stencil_unlock = QCheckBox("Let me resize it")
        self.stencil_unlock.setToolTip("A stencil is the board's size so its holes land on "
                                       "the pads. Resized, they no longer will.")
        self.stencil_unlock.toggled.connect(self.on_unlock)
        sv.addRow(self._label(""), self.stencil_unlock)
        self.shrink_kind.currentIndexChanged.connect(self.on_shrink_edit)
        self.shrink_val.valueChanged.connect(self.on_shrink_edit)
        self.part_sec.add(self.stencil_box)
        # an imported drawing: the wrong units fixed in one click
        self.units_box = QWidget()
        ub = QHBoxLayout(self.units_box)
        ub.setContentsMargins(0, 0, 0, 0)
        ub.setSpacing(2)
        lab = self._label("Units")
        ub.addWidget(lab)
        self.inch_btn = self._tool_button("×25.4 (it was inches)",
                                          "The drawing came in 25.4 times too small: it was "
                                          "drawn in inches. Makes it 25.4 times bigger.",
                                          lambda: self.scale_units(25.4))
        self.mm_btn = self._tool_button("÷25.4", "The drawing came in 25.4 times too big",
                                        lambda: self.scale_units(1 / 25.4))
        ub.addWidget(self.inch_btn)
        ub.addWidget(self.mm_btn)
        ub.addStretch(1)
        self.part_sec.add(self.units_box)
        # several layers / colours: what each one does
        self.layers_box = QWidget()
        self.layers_grid = QGridLayout(self.layers_box)
        self.layers_grid.setContentsMargins(0, 0, 0, 0)
        self.layers_grid.setHorizontalSpacing(theme.GAP_S)
        self.layers_grid.setVerticalSpacing(2)
        self.part_sec.add(self.layers_box)
        # its own power and speed
        self.own_fold = widgets.Disclosure("This part's own power and speed")
        self.own_on = QCheckBox("Use its own (not the material's)")
        self.own_on.setToolTip("Cut or score this part at its own setting: a test piece, or a "
                               "deeper score on one panel. Engraving always uses the "
                               "material's setting (one bitmap, one setting).")
        self.own_on.toggled.connect(self.on_own_toggled)
        self.own_fold.add(self.own_on)
        og = QGridLayout()
        og.setSpacing(theme.GAP_XS)
        for c, text in enumerate(("", "Power %", "Speed %", "PPI")):
            lab = QLabel(text)
            lab.setStyleSheet(f"color: {theme.TEXT_3}")
            og.addWidget(lab, 0, c)
        self.own_spins = {}
        for r, op in enumerate(VECTOR_OPS, 1):
            pw, sp, ppi = ExprSpin(), ExprSpin(), QSpinBox()
            pw.setRange(0, 100); pw.setDecimals(1)
            sp.setRange(0.1, 100); sp.setDecimals(1)
            ppi.setRange(1, 1000)
            lab = QLabel(OP_LABEL[op])
            lab.setStyleSheet(f"color: {OP_COLOUR[op].name()}; font-weight: bold")
            og.addWidget(lab, r, 0)
            for c, w in enumerate((pw, sp, ppi), 1):
                w.setMinimumWidth(64)
                og.addWidget(w, r, c)
                w.valueChanged.connect(self.on_own_edit)
            self.own_spins[op] = (pw, sp, ppi)
        self.own_fold.body.addLayout(og)
        self.part_sec.add(self.own_fold)
        col.addWidget(self.part_sec)

        # --- several parts selected
        self.multi_sec = widgets.Section("Selection")
        self.multi_label = QLabel("")
        self.multi_sec.add(self.multi_label)
        self.multi_tools = QHBoxLayout()
        self.multi_tools.setSpacing(2)
        for text, tip, fn in (("Rotate 90°", "A quarter turn each (Ctrl+R)", self.rotate),
                              ("Mirror ↔", "Flip left-right (Shift+H)", lambda: self.mirror("h")),
                              ("Mirror ↕", "Flip top-bottom (Shift+V)", lambda: self.mirror("v")),
                              ("Duplicate", "Copies beside them (Ctrl+D)", self.duplicate),
                              ("Delete", "Remove them (Delete)", self.delete)):
            self.multi_tools.addWidget(self._tool_button(text, tip, fn))
        self.multi_tools.addStretch(1)
        self.multi_sec.add_layout(self.multi_tools)
        al = QHBoxLayout()
        al.setSpacing(2)
        al.addWidget(QLabel("Line up"))
        for how, text, tip in (("left", "⇤", "Left edges"), ("centre", "↔", "Centres, across"),
                               ("right", "⇥", "Right edges"), ("top", "⤒", "Top edges"),
                               ("middle", "↕", "Middles, down"), ("bottom", "⤓", "Bottom edges")):
            al.addWidget(self._tool_button(text, f"Line up the selected parts: {tip}",
                                           lambda h=how: self.align(h)))
        al.addSpacing(theme.GAP_S)
        al.addWidget(self._tool_button("Spread ↔", "Equal gaps across (3 or more parts)",
                                       lambda: self.distribute("x")))
        al.addWidget(self._tool_button("Spread ↕", "Equal gaps down (3 or more parts)",
                                       lambda: self.distribute("y")))
        al.addStretch(1)
        self.multi_sec.add_layout(al)
        col.addWidget(self.multi_sec)

        # --- what the selected lines do (whole parts, or paths picked inside one)
        self.op_sec = widgets.Section("Operation")
        self.op_what = QLabel("")
        self.op_what.setWordWrap(True)
        self.op_what.setStyleSheet(f"color: {theme.TEXT_3}")
        self.op_sec.add(self.op_what)
        orow = QHBoxLayout()
        orow.setSpacing(2)
        self.op_buttons = {}
        for op in OPS:
            b = QToolButton()
            b.setText(OP_LABEL[op])
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            b.setToolTip(f"{OP_TIP[op]}  [{OP_KEYS[op]}]")
            b.setStyleSheet(f"QToolButton:checked {{ color: {OP_COLOUR[op].name()}; "
                            f"font-weight: bold; }}")
            b.clicked.connect(lambda _=False, op=op: self.set_op(op))
            orow.addWidget(b)
            self.op_buttons[op] = b
        orow.addStretch(1)
        self.op_sec.add_layout(orow)
        orow2 = QHBoxLayout()
        self.op_same = self._tool_button("Select same layer",
                                         "Pick every path of this part that came from the "
                                         "same layer or colour", self.select_same_layer)
        self.op_reset = self._tool_button("Back to the layer's own",
                                          "Forget the operations set by hand: the paths do "
                                          "what their layer or colour says", self.reset_ops)
        orow2.addWidget(self.op_same)
        orow2.addWidget(self.op_reset)
        orow2.addStretch(1)
        self.op_sec.add_layout(orow2)
        self.legend = QLabel(" ".join(
            f'<span style="color:{OP_COLOUR[op].name()}">■</span> {OP_LABEL[op]}' for op in OPS))
        self.legend.setStyleSheet(f"color: {theme.TEXT_3}")
        self.legend.setToolTip("What the colours on the bed mean")
        self.op_sec.add(self.legend)
        col.addWidget(self.op_sec)

        # --- nothing selected: the sheet
        self.sheet_sec = widgets.Section("Sheet")
        self.sheet_w = self._spin(10, BED_W, 600, decimals=0, tip="The material's width")
        self.sheet_h = self._spin(10, BED_H, 400, decimals=0, tip="The material's depth")
        for w in (self.sheet_w, self.sheet_h):
            w.valueChanged.connect(self.update_sheet)
        self.gap = self._spin(0, 50, 3, tip="Space between parts when arranging")
        self.snap = QComboBox()
        self.snap.addItems(["off", "0.5 mm", "1 mm", "5 mm", "10 mm"])
        self.snap.setCurrentIndex(2)
        self.snap.setToolTip("Parts dragged by hand land on this grid (hold Ctrl to place "
                             "freely)")
        f = self._form()
        f.addRow(self._label("Size"), self._pair("W", self.sheet_w, "H", self.sheet_h))
        self.thick = self._spin(0.05, 30, 3, decimals=2,
                                tip="How thick the material is: set the laser's focus to it "
                                "(the material's name gives it when it says, e.g. 3mm)")
        f.addRow(self._label("Gap"), self.gap)
        f.addRow(self._label("Snap"), self.snap)
        f.addRow(self._label("Thick"), self.thick)
        self.sheet_sec.add_layout(f)
        self.sheet_legend = QLabel(self.legend.text())
        self.sheet_legend.setStyleSheet(f"color: {theme.TEXT_3}")
        self.sheet_legend.setToolTip("What the colours on the bed mean")
        self.sheet_sec.add(self.sheet_legend)
        col.addWidget(self.sheet_sec)

        # --- the material, always
        self.mat_sec = widgets.Section("Material")
        self.material = QComboBox()
        self.material.currentTextChanged.connect(self.on_material)
        self.material.setToolTip("Presets for this laser. Tested ones have cut well on it.")
        self.verified = QLabel("")
        mrow = QHBoxLayout()
        mrow.setSpacing(theme.GAP_S)
        mrow.addWidget(self.material, 1)
        mrow.addWidget(self.verified)
        self.mat_sec.add_layout(mrow)
        self.settings_fold = widgets.Disclosure("Settings: power, speed")
        self.spins = {}
        pens = QGridLayout()
        pens.setHorizontalSpacing(theme.GAP_XS)
        pens.setVerticalSpacing(theme.GAP_XS)
        for c, text in enumerate(("", "Power %", "Speed %", "PPI")):
            lab = QLabel(text)
            lab.setStyleSheet(f"color: {theme.TEXT_3}")
            pens.addWidget(lab, 0, c)
        self.pen_rows = {}
        for r, op in enumerate(("cut", "score", ETCH, ENGRAVE), 1):
            pw, sp, ppi = ExprSpin(), ExprSpin(), QSpinBox()
            pw.setRange(0, 100); pw.setDecimals(1)
            sp.setRange(0.1, 100); sp.setDecimals(1)
            ppi.setRange(1, 1000)
            lab = QLabel(OP_LABEL[op])
            lab.setToolTip(OP_TIP[op])
            lab.setStyleSheet(f"color: {OP_COLOUR[op].name()}; font-weight: bold")
            pens.addWidget(lab, r, 0)
            for c, w in enumerate((pw, sp, ppi), 1):
                w.setMinimumWidth(64)
                pens.addWidget(w, r, c)
                w.valueChanged.connect(self.on_setting_edit)
            self.spins[op] = (pw, sp, ppi)
            self.pen_rows[op] = (lab, pw, sp, ppi)
        self.settings_fold.body.addLayout(pens)
        self.passes = QSpinBox()
        self.passes.setRange(1, 10)
        self.passes.setToolTip("Each cut and score line is run this many times")
        f = self._form()
        f.addRow(self._label("Passes"), self.passes)
        self.settings_fold.body.addLayout(f)
        self.mat_sec.add(self.settings_fold)

        self.adv_fold = widgets.Disclosure("Advanced")
        self.kerf = self._spin(0, 1, 0, decimals=2,
                               tip="Width of material the beam burns away. Outlines are cut half "
                               "of this further out and holes half of this further in, so parts "
                               "come out at the size you drew. 0 = cut exactly on the line.")
        self.kerf.setSingleStep(0.01)
        self.kerf.valueChanged.connect(self.on_setting_edit)
        self.free = QCheckBox("Cut each part free, border")
        self.free.setToolTip("Cuts a rectangle around each part, last, so it drops out of the "
                             "sheet (e.g. a stencil). The border is the distance from the "
                             "part's edge.")
        self.free_mm = self._spin(0.5, 50, 5)
        fr_row = QHBoxLayout()
        fr_row.addWidget(self.free, 1)
        fr_row.addWidget(self.free_mm)
        self.free.toggled.connect(self.on_free_changed)
        self.free_mm.valueChanged.connect(self.on_free_changed)
        self.burn = QCheckBox("Burn holes out instead of cutting round them")
        self.burn.setToolTip("Fills each hole with lines 0.15 mm apart. Tested on 7 mil mylar: "
                             "holes come out open. Masking tape on the back still gives the "
                             "cleanest stencil.")
        self.spread = QCheckBox("Spread the heat (thin film)")
        self.spread.setToolTip("For thin film like mylar stencils: each hole is followed by one "
                               "far away, so the thin bridges between holes don't melt.")
        self.air = QCheckBox("Air assist")
        self.air.setChecked(True)
        self.air.setToolTip("SmartAIR blows air at the cut: cleaner, faster cuts in acrylic "
                            "and wood.")
        self.autofocus = QCheckBox("Auto focus first (needs the pin)")
        f = self._form()
        f.addRow(self._label("Kerf"), self.kerf)
        self.adv_fold.body.addLayout(f)
        self.adv_fold.body.addLayout(fr_row)
        for w in (self.burn, self.spread, self.air, self.autofocus):
            self.adv_fold.add(w)
        sb = self._tool_button("Save as material…", "Keep these settings as a preset",
                               self.save_material)
        self.mat_rename = self._tool_button("Rename…", "Rename this preset of yours",
                                            self.rename_material)
        self.mat_delete = self._tool_button("Delete", "Delete this preset of yours (the "
                                            "built-in ones stay)", self.delete_material)
        mb = QHBoxLayout()
        mb.setSpacing(2)
        for w in (sb, self.mat_rename, self.mat_delete):
            mb.addWidget(w)
        mb.addStretch(1)
        self.adv_fold.body.addLayout(mb)
        self.mat_sec.add(self.adv_fold)
        col.addWidget(self.mat_sec)

        # --- the head
        self.head_fold = widgets.Disclosure("Move the head (laser off)")
        grid = QGridLayout()
        grid.setSpacing(theme.GAP_XS)
        self.jog_step = QComboBox()
        self.jog_step.addItems(["0.5", "1", "5", "10", "50", "100"])
        self.jog_step.setCurrentText("10")
        self.jog_buttons = []
        for text, r, c, dx, dy in (("↑", 0, 1, 0, -1), ("←", 1, 0, -1, 0),
                                   ("→", 1, 2, 1, 0), ("↓", 2, 1, 0, 1)):
            b = QPushButton(text)
            b.setFixedSize(40, 30)
            b.setToolTip("Move the head by the step (↑ = towards the back). With no part "
                         "selected the arrow keys do the same (Shift = 10x)")
            b.clicked.connect(lambda _=False, dx=dx, dy=dy: self.jog(dx, dy))
            grid.addWidget(b, r, c)
            self.jog_buttons.append(b)
        home = QPushButton("0,0")
        home.setFixedSize(40, 30)
        home.setToolTip("Move the head to the 0 point (back left)")
        home.clicked.connect(lambda: self.move_head(0, 0))
        grid.addWidget(home, 1, 1)
        self.jog_buttons.append(home)
        grid.addWidget(QLabel("step mm"), 0, 3)
        grid.addWidget(self.jog_step, 1, 3)
        self.head_text = QLabel("head: –")
        grid.addWidget(self.head_text, 2, 3)
        self.head_fold.body.addLayout(grid)
        self.head_fold.setToolTip("Double-click the bed, or right-click → Move head here, to "
                                  "send the head to that spot.")
        col.addWidget(self.head_fold)
        col.addStretch(1)

        panel = QWidget()
        panel.setLayout(col)
        self.panel_scroll = QScrollArea()
        self.panel_scroll.setWidget(panel)
        self.panel_scroll.setWidgetResizable(True)
        self.panel_scroll.setFrameShape(QFrame.NoFrame)
        self.panel_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)

    def _build_foot(self):
        """Fixed at the bottom: notes, problems, the laser's state, Send."""
        self.foot = QWidget()
        foot = QVBoxLayout(self.foot)
        foot.setContentsMargins(0, 0, 0, 0)
        foot.setSpacing(theme.GAP_S)
        self.notes = QLabel("")
        self.notes.setWordWrap(True)
        self.notes.setVisible(False)
        foot.addWidget(self.notes)
        self.problem_list = QListWidget()
        self.problem_list.setVisible(False)
        self.problem_list.setMaximumHeight(96)
        self.problem_list.setWordWrap(True)
        self.problem_list.setToolTip("Click a problem to select the part it is about")
        self.problem_list.itemClicked.connect(self.on_problem_clicked)
        self.problem_list.setStyleSheet(f"color: {theme.CAUTION}")
        foot.addWidget(self.problem_list)
        srow = QHBoxLayout()
        srow.setSpacing(theme.GAP_S)
        self.status_dot = widgets.Dot("idle")
        srow.addWidget(self.status_dot, 0, Qt.AlignTop)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        self.status.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.status.setStyleSheet(f"color: {theme.TEXT_2}")
        srow.addWidget(self.status, 1)
        foot.addLayout(srow)
        self.send_btn = widgets.button("Send to laser", kind="primary", on=self.send)
        self.send_btn.setMinimumHeight(40)
        foot.addWidget(self.send_btn)
        row = QHBoxLayout()
        row.setSpacing(theme.GAP_XS)
        fr = widgets.button("Frame", tip="Moves the head round each part's outline with the "
                            "laser off. Turn on the red pointer to see it on the material.",
                            on=self.frame)
        self.travel_buttons = [fr]
        self.save_btn = widgets.button("Save .gcc…", tip="The job as a file: works with or "
                                       "without the laser connected.", on=self.save_job)
        self.info_btn = widgets.button("Laser info", tip="Ask the laser for its settings line "
                                       "(firmware, interface, offsets).", on=self.ask_info)
        for w in (fr, self.save_btn, self.info_btn):
            row.addWidget(w)
        foot.addLayout(row)
        self.info = QLabel("")
        self.info.setWordWrap(True)
        self.info.setVisible(False)
        self.info.setTextInteractionFlags(Qt.TextSelectableByMouse)
        foot.addWidget(self.info)

    def _shortcut(self, key, fn):
        a = QAction(self)
        a.setShortcut(QKeySequence(key))
        a.setShortcutContext(Qt.WidgetWithChildrenShortcut)
        a.triggered.connect(lambda _=False: fn())
        self.addAction(a)
        return a

    def _build_shortcuts(self):
        # Arrow keys: with parts selected they nudge them (1 mm, Shift 10 mm);
        # with none, they jog the head (Shift = 10x the step), presses in a
        # row collected into one move. On this page only, never the mill's.
        for key, dx, dy in (("Left", -1, 0), ("Right", 1, 0), ("Up", 0, -1), ("Down", 0, 1)):
            for mod, k in (("", 1), ("Shift+", 10)):
                self._shortcut(mod + key, lambda dx=dx * k, dy=dy * k: self.arrow(dx, dy))
        for key, fn in ((QKeySequence.Delete, self.delete), ("Ctrl+R", self.rotate),
                        ("F", self.view.fit), ("Shift+H", lambda: self.mirror("h")),
                        ("Shift+V", lambda: self.mirror("v")), ("T", lambda: self.add_text()),
                        ("Ctrl+D", self.duplicate), ("Ctrl+O", self.open_files),
                        ("Ctrl+A", self.select_all), ("Ctrl+S", self.save_layout),
                        ("Ctrl+Shift+O", self.open_layout)):
            self._shortcut(key, fn)
        for op, key in OP_KEYS.items():
            self._shortcut(key, lambda op=op: self.set_op(op))
        self._shortcut("?", self.show_shortcuts)
        self._shortcut("Shift+/", self.show_shortcuts)

    SHORTCUTS = (
        ("Tools", (("V", "Select"), ("R", "Rectangle"), ("U", "Rounded rectangle"),
                   ("O", "Circle / ellipse"), ("P", "Polygon"), ("S", "Slot"), ("L", "Line"),
                   ("E", "Edit lines of the selected part"), ("T", "Text"),
                   ("M", "Measure"), ("Esc", "Back to Select / leave Edit lines"))),
        ("Drawing", (("Shift + drag", "Square / circle; keeps proportions on a handle"),
                     ("Alt + drag a handle", "Resize from the centre"),
                     ("Ctrl + drag", "No snapping"), ("Click once", "Type the size"))),
        ("Parts", (("Ctrl+A", "Select all"), ("Ctrl+D", "Duplicate"), ("Delete", "Delete"),
                   ("Ctrl+R", "Rotate 90°"), ("Shift+H / Shift+V", "Mirror"),
                   ("Arrows", "Nudge 1 mm (Shift: 10 mm); nothing selected: jog the head"),
                   ("Click a selected part", "Pick one path of it"),
                   ("Double-click a part", "Edit its lines"))),
        ("What lines do", (("1", "Cut"), ("2", "Score"), ("3", "Engrave (deeper line)"),
                           ("4", "Raster (fill)"), ("5", "Guide (never burned)"))),
        ("Edit lines", (("Click / Shift+click", "Pick a side / add more"),
                        ("Double-click", "The whole path"),
                        ("Delete", "Remove the picked lines"),
                        ("Shift+Delete", "Remove the whole paths"),
                        ("Drag a corner", "Move it"))),
        ("View and files", (("Wheel", "Zoom about the mouse"),
                            ("Middle drag / Space + drag", "Pan"), ("F", "Fit the bed"),
                            ("Ctrl+Z / Ctrl+Shift+Z", "Undo / redo"), ("Ctrl+O", "Add files"),
                            ("Ctrl+S / Ctrl+Shift+O", "Save / open the layout"))))

    def shortcuts_html(self) -> str:
        rows = []
        for group, keys in self.SHORTCUTS:
            rows.append(f'<tr><td colspan="2" style="padding-top:8px; color:{theme.TEXT_3}">'
                        f"<b>{group}</b></td></tr>")
            rows += [f"<tr><td style='padding-right:16px'><b>{k}</b></td><td>{v}</td></tr>"
                     for k, v in keys]
        return "<table>" + "".join(rows) + "</table>"

    def show_shortcuts(self):
        from PySide6.QtWidgets import QDialog, QVBoxLayout, QDialogButtonBox
        d = QDialog(self)
        d.setWindowTitle("CO2 laser: keyboard and mouse")
        v = QVBoxLayout(d)
        lab = QLabel(self.shortcuts_html())
        lab.setTextFormat(Qt.RichText)
        v.addWidget(lab)
        bb = QDialogButtonBox(QDialogButtonBox.Close)
        bb.rejected.connect(d.reject)
        v.addWidget(bb)
        d.open()
        self._shortcuts_dialog = d

    def part_menu(self, item, pos):
        """Right-click on a part: what can be done to it (and the others picked)."""
        if not item.isSelected():
            self.scene.clearSelection()
            item.setSelected(True)
        m = self.build_part_menu(item)
        m.exec(pos)

    def build_part_menu(self, item) -> QMenu:
        m = QMenu(self)
        n = len(self.selected())
        for text, sc, fn in (("Duplicate", "Ctrl+D", self.duplicate),
                             ("Rotate 90°", "Ctrl+R", self.rotate),
                             ("Mirror left-right", "Shift+H", lambda: self.mirror("h")),
                             ("Mirror top-bottom", "Shift+V", lambda: self.mirror("v"))):
            a = m.addAction(text)
            a.setShortcut(QKeySequence(sc))
            a.triggered.connect(lambda _=False, fn=fn: fn())
        lines = m.addMenu("Lines")
        for i, label in enumerate(("Cut", "Score", "By colour (blue = score)", "Engrave (fill)")):
            a = lines.addAction(label)
            a.setCheckable(True)
            a.setChecked(n == 1 and item.part.mode == MODES[i])
            a.triggered.connect(lambda _=False, i=i: self.set_mode(i))
        ops = m.addMenu("Operation")
        cur = self.current_ops()
        for op in OPS:
            a = ops.addAction(OP_LABEL[op])
            a.setShortcut(QKeySequence(OP_KEYS[op]))
            a.setCheckable(True)
            a.setChecked(cur == {op})
            a.setToolTip(OP_TIP[op])
            a.triggered.connect(lambda _=False, op=op: self.set_op(op))
        ops.addSeparator()
        ops.addAction("Back to the layer's own").triggered.connect(
            lambda _=False: self.reset_ops())
        if n == 1 and not item.part.image and self._splittable(item.part):
            m.addAction("Split into separate parts").triggered.connect(
                lambda _=False: self.split(item))
        if n == 1:
            m.addAction("Select same layer").triggered.connect(
                lambda _=False: self.select_same_layer(item))
            a = m.addAction("Edit lines")
            a.setShortcut(QKeySequence("E"))
            a.triggered.connect(lambda _=False: self.edit_lines(item))
            if (item.part.params or {}).get("kind") in shapes.KINDS:
                m.addAction("Edit shape…").triggered.connect(lambda _=False: self.edit_shape())
        self.extend_part_menu(m, item)
        m.addSeparator()
        a = m.addAction("Delete")
        a.setShortcut(QKeySequence.Delete)
        a.triggered.connect(lambda _=False: self.delete())
        return m

    def extend_part_menu(self, m, item):
        """More entries (booleans, grid copy, own settings) as they are added."""

    def set_mode(self, idx):
        """Cut / score / colour / engrave for every selected part."""
        sel = self.selected()
        if not sel:
            return
        self.remember()
        for it in sel:
            it.part.mode = MODES[idx]
            it.rebuild()
        self.on_selection()
        self.check()

    def select_all(self):
        for it in self.items:
            it.setSelected(True)

    def _move_to(self, pairs):
        """Put items at exact places (no snapping), one undo step."""
        self.remember()
        self._placing = True
        try:
            for it, (x, y) in pairs:
                it.setPos(x, y)
        finally:
            self._placing = False
        self.handles.place()
        self.check()

    def _boxes(self, items):
        return [(it.part.x, it.part.y, *it.part.size()) for it in items]

    def align(self, how):
        sel = self.selected()
        if len(sel) < 2:
            return
        self._move_to(zip(sel, snap.align(self._boxes(sel), how)))

    def distribute(self, axis):
        sel = self.selected()
        if len(sel) < 3:
            self.show_notes("Spreading needs three or more parts.", warn=True)
            return
        self._move_to(zip(sel, snap.distribute(self._boxes(sel), axis)))

    def centre_on_sheet(self):
        """The selection, as one block, in the middle of the sheet."""
        sel = self.selected()
        if not sel:
            return
        boxes = self._boxes(sel)
        x0, y0 = min(b[0] for b in boxes), min(b[1] for b in boxes)
        x1, y1 = max(b[0] + b[2] for b in boxes), max(b[1] + b[3] for b in boxes)
        dx = self.sheet_w.value() / 2 - (x0 + x1) / 2
        dy = self.sheet_h.value() / 2 - (y0 + y1) / 2
        self._move_to([(it, (it.part.x + dx, it.part.y + dy)) for it in sel])

    def arrow(self, dx, dy):
        """An arrow key: nudge the selected parts, or jog the head."""
        if self.selected() and self.view.tool is None:
            self.nudge(dx, dy)
        else:
            self.jog(dx, dy)

    def nudge(self, dx, dy):
        sel = self.selected()
        if not sel:
            return
        self.remember(merge="nudge")
        self._placing = True
        try:
            for it in sel:
                it.setPos(it.part.x + dx, it.part.y + dy)
        finally:
            self._placing = False

    def _sync_stencil_menu(self):
        got = self.board()
        sides = self.paste_sides(got[0]) if got else []
        acts = self.stencil_menu.actions()
        acts[0].setEnabled("top" in sides)
        acts[1].setEnabled("bottom" in sides)
        acts[2].setEnabled(len(sides) == 2)

    def on_problem_clicked(self, item):
        target = item.data(Qt.UserRole)
        if target is None:
            return
        for it in self.items:
            if id(it.part) == target:
                self.scene.clearSelection()
                it.setSelected(True)
                self.view.centerOn(it)
                return

    # ---------- visibility: no polling while hidden ----------
    def showEvent(self, e):
        super().showEvent(e)
        self.auto_board_stencil()
        self.refresh_status()
        self.status_timer.start(1500)
        self.head_timer.start(HEAD_POLL_MS)

    def hideEvent(self, e):
        self.status_timer.stop()
        self.head_timer.stop()
        super().hideEvent(e)

    # ---------- bed ----------
    def draw_bed(self):
        bed = QGraphicsRectItem(0, 0, BED_W, BED_H)
        bed.setBrush(QColor(theme.BED))
        bed.setPen(QPen(QColor(theme.BED_EDGE), 0))
        bed.setZValue(-10)
        self.scene.addItem(bed)
        for x in range(0, int(BED_W) + 1, 10):
            ln = self.scene.addLine(x, 0, x, BED_H, QPen(QColor(theme.RULE_HI) if x % 100 == 0
                                                         else QColor(theme.GRID), 0))
            ln.setZValue(-9)
        for y in range(0, int(BED_H) + 1, 10):
            ln = self.scene.addLine(0, y, BED_W, y, QPen(QColor(theme.RULE_HI) if y % 100 == 0
                                                         else QColor(theme.GRID), 0))
            ln.setZValue(-9)
        for x in range(0, int(BED_W) + 1, 100):
            t = self.scene.addSimpleText(str(x))
            t.setScale(0.5); t.setPos(x - 3, -12); t.setBrush(QColor(theme.TEXT_3))
        for y in range(100, int(BED_H) + 1, 100):
            t = self.scene.addSimpleText(str(y))
            t.setScale(0.5); t.setPos(-14, y - 4); t.setBrush(QColor(theme.TEXT_3))
        self.ruler_zones = []
        for rect in ((0, 0, BED_W, RULER_Y), (0, RULER_Y, RULER_X, BED_H - RULER_Y)):
            z = self.scene.addRect(*rect, QPen(Qt.NoPen),
                                   QBrush(QColor(200, 200, 200, 70), Qt.BDiagPattern))
            z.setZValue(-8)
            z.setToolTip("The laser's ruler: cuts here hit the ruler, not the material")
            self.ruler_zones.append(z)
        o = self.scene.addEllipse(-3, -3, 6, 6, QPen(QColor(theme.DANGER), 0), QBrush(QColor(theme.DANGER)))
        o.setToolTip("Laser 0 point (back left)")
        self.empty_hint = QGraphicsSimpleTextItem(
            "Drag a DXF or SVG here, draw a shape (R, O, P, L), or add text (T)")
        self.empty_hint.setBrush(QColor(theme.TEXT_4))
        self.empty_hint.setScale(1.1)
        r = self.empty_hint.boundingRect()
        self.empty_hint.setPos(BED_W / 2 - r.width() * 1.1 / 2, BED_H / 2 - r.height() * 1.1 / 2)
        self.empty_hint.setZValue(-7)
        self.empty_hint.setAcceptedMouseButtons(Qt.NoButton)
        self.scene.addItem(self.empty_hint)
        self.sheet_item = QGraphicsRectItem()
        self.sheet_item.setBrush(QColor(180, 118, 60, 50))
        self.sheet_item.setPen(QPen(QColor(theme.COPPER), 0, Qt.DashLine))
        self.sheet_item.setZValue(-8)
        self.scene.addItem(self.sheet_item)

    def update_sheet(self):
        self.sheet_item.setRect(0, 0, self.sheet_w.value(), self.sheet_h.value())
        self.check()

    def snap_mm(self) -> float:
        return [0, 0.5, 1, 5, 10][self.snap.currentIndex()]

    def snap_up(self, v: float) -> float:
        """``v`` on the snap grid, never below it: a part put just clear of
        the ruler must not snap back onto it."""
        s = self.snap_mm()
        return math.ceil(v / s - 1e-9) * s if s > 0 else v

    # ---------- parts ----------
    def open_files(self):
        files, _ = QFileDialog.getOpenFileNames(
            self, "Add parts", str(Path.home()), "Drawings and saved jobs (*.dxf *.svg *.gcc)")
        if not files:
            return
        self.add_files(files)

    def add_files(self, files):
        self.remember()
        errors, new, kept, said = [], [], [], []
        for fn in files:
            try:
                if Path(fn).suffix.lower() == ".gcc":
                    kept.extend(load_gcc_parts(Path(fn)))  # keep their bed positions
                elif str(fn).lower().endswith(".co2.json"):
                    self.open_layout(fn)
                    continue
                else:
                    part, imp = import_part(Path(fn), unitless_mm=self.unitless_mm(Path(fn)),
                                            text_rings=text_rings,
                                            remembered=self.layer_memory())
                    if imp is not None and imp.unitless:
                        said.append(f"{Path(fn).name}: no units in the file, read as "
                                    f"{self._unitless_word()}")
                    new.append(part)
                    said.append(imp.summary(Path(fn).name))
                self.add_recent(fn)
            except Exception as e:  # noqa: BLE001 - show any import problem to the user
                errors.append(f"{Path(fn).name}: {e}")
        for p in kept:
            self._add_item(p)
        self.add_parts(new, remember=False)
        if kept and not new:
            self.scene.clearSelection()
            self.items[-1].setSelected(True)
        if errors:
            self.show_notes("Could not import:\n" + "\n".join(errors + said), warn=True)
        elif said:
            self.show_notes("\n".join(said))
        self.check()

    # ---------- importing drawings ----------
    def _unitless_word(self) -> str:
        return "inches" if QSettings(*SETTINGS).value("unitless", "") == "inches" else "mm"

    def unitless_mm(self, path: Path) -> float:
        """What one unit of a DXF without units is: asked once, then remembered."""
        if path.suffix.lower() != ".dxf":
            return 1.0
        cfg = QSettings(*SETTINGS)
        got = cfg.value("unitless", "")
        if got not in ("mm", "inches"):
            from gerber2rml.engine import dxf_traces as dt
            try:
                secs = dt._sections(path.read_text(errors="replace"))
                code = dt._header_units(secs.get("HEADER", []))
            except Exception:  # noqa: BLE001 - the importer says what is wrong
                return 1.0
            if code != 0:
                return 1.0
            got = ask_unitless(self, path.name)
            if got is None:
                got = "mm"
            else:
                cfg.setValue("unitless", got)
                cfg.sync()
        return 25.4 if got == "inches" else 1.0

    def layer_memory(self) -> dict:
        try:
            got = json.loads(QSettings(*SETTINGS).value("layer_ops", "") or "{}")
        except (TypeError, ValueError):
            got = {}
        return got if isinstance(got, dict) else {}

    def remember_layer(self, name: str, op: str):
        mem = self.layer_memory()
        mem[name] = "ignore" if op == GUIDE else op
        cfg = QSettings(*SETTINGS)
        cfg.setValue("layer_ops", json.dumps(mem))
        cfg.sync()

    def fill_layers(self, item):
        """The Layers table: one row per layer / colour of the selected part."""
        g = self.layers_grid
        while g.count():
            w = g.takeAt(0).widget()
            if w is not None:
                w.hide()                    # now, not when Qt gets round to deleting it
                w.deleteLater()
        self.layer_boxes = {}
        self.layers_box.setVisible(item is not None)
        if item is None:
            return
        part = item.part
        head = QLabel("Layers / colours: what each one does")
        head.setStyleSheet(f"color: {theme.TEXT_3}")
        g.addWidget(head, 0, 0, 1, 3)
        counts: dict = {}
        for k, pls in part.raw.items():
            counts[base_key(k)] = counts.get(base_key(k), 0) + len(pls)
        for r, name in enumerate(sorted(counts), 1):
            op = part.op_of(name)
            dot = QLabel("■")
            dot.setStyleSheet(f"color: {OP_COLOUR[op].name()}")
            g.addWidget(dot, r, 0)
            short = name if len(name) <= 18 else name[:16] + "…"
            lab = QLabel(f"{short}  ({counts[name]})")
            lab.setToolTip(name)
            g.addWidget(lab, r, 1)
            box = QComboBox()
            for o in LAYER_CHOICES:
                box.addItem("Ignore" if o == GUIDE else OP_LABEL[o], o)
            box.setCurrentIndex(LAYER_CHOICES.index(op) if op in LAYER_CHOICES else 0)
            box.currentIndexChanged.connect(
                lambda _i, name=name, box=box, it=item: self.on_layer_op(it, name,
                                                                         box.currentData()))
            g.addWidget(box, r, 2)
            self.layer_boxes[name] = box

    def on_layer_op(self, item, name: str, op: str):
        if self._syncing or item not in self.items:
            return
        self.remember()
        part = item.part
        part.layers = dict(part.layers or {}, **{name: op})
        part.mode = "colour"
        part._cache.clear()
        n = open_raster_to_lines(part)
        if n:
            self.show_notes(f"{n} open line(s) on {name} have no inside to fill: they are "
                            "engraved as lines instead.")
        self.remember_layer(name, op)
        item.rebuild()
        self.check()
        QTimer.singleShot(0, self.on_selection)    # the row's dot, after the box's signal

    def scale_units(self, k: float):
        sel = self.selected()
        if len(sel) != 1:
            return
        it = sel[0]
        self.remember()
        q = it.part.copy()
        q.sx *= k
        q.sy *= k
        self.apply_part(it, q)
        w, h = it.part.size()
        self.show_notes(f"{it.part.name} is now {w:.1f} × {h:.1f} mm.")

    @staticmethod
    def _splittable(part) -> bool:
        from gerber2rml.engine.gcc_spirit import importer
        try:
            return len(importer.split(part.raw)) > 1
        except Exception:  # noqa: BLE001 - an odd drawing just isn't offered the split
            return False

    def split(self, item):
        """Split into separate parts: each outline with what is inside it."""
        if item not in self.items:
            return
        parts = split_part(item.part)
        if len(parts) < 2:
            self.show_notes("Nothing to split: it is one outline.", warn=True)
            return
        self.remember()
        self.set_tool(None)
        self.scene.removeItem(item)
        self.items.remove(item)
        self.scene.clearSelection()
        for q in parts:
            it = self._add_item(q)
        for it in self.items[-len(parts):]:
            it.setSelected(True)
        self.show_notes(f"Split into {len(parts)} parts.")
        self.check()

    def recent(self) -> list[str]:
        got = QSettings(*SETTINGS).value("recent", []) or []
        return [str(f) for f in (got if isinstance(got, list) else [got])]

    def add_recent(self, fn):
        fn = str(Path(fn))
        lst = [fn] + [f for f in self.recent() if f != fn]
        cfg = QSettings(*SETTINGS)
        cfg.setValue("recent", lst[:RECENT_MAX])
        cfg.sync()

    def fill_recent(self):
        self.recent_menu.clear()
        files = [f for f in self.recent() if Path(f).exists()]
        if not files:
            a = self.recent_menu.addAction("(nothing yet)")
            a.setEnabled(False)
            return
        for f in files:
            a = self.recent_menu.addAction(Path(f).name)
            a.setToolTip(f)
            a.triggered.connect(lambda _=False, f=f: self.add_files([f]))

    def add_parts(self, new: list[Part], remember: bool = True):
        """New parts go just below what is already on the bed, lined up with
        its left edge, clear of the rulers (and of the cut-free border)."""
        if not new:
            return
        if remember:
            self.remember()
        existing = [it.part for it in self.items]
        gap, m = self.gap.value(), self.free_margin()
        x0 = self.snap_up(min((p.x for p in existing), default=RULER_X + m))
        y0 = self.snap_up(max((p.y + p.size()[1] + m for p in existing),
                              default=RULER_Y - gap) + gap + m)
        arrange(new, BED_W - x0, BED_H - y0, gap + 2 * m)
        for p in new:
            w, h = p.size()
            p.x = min(p.x + x0, BED_W - w)
            p.y = min(p.y + y0, max(0.0, BED_H - h))
            self._add_item(p)
        self.scene.clearSelection()
        self.items[-1].setSelected(True)
        self.check()

    def add_group(self, parts: list[Part], remember: bool = True):
        """Parts placed relative to each other (a test grid, a pattern) go
        onto the bed together, below what is there, keeping their layout."""
        if not parts:
            return
        if remember:
            self.remember()
        existing = [it.part for it in self.items]
        gap, m = self.gap.value(), self.free_margin()
        x0 = self.snap_up(min((p.x for p in existing), default=RULER_X + m))
        y0 = self.snap_up(max((p.y + p.size()[1] + m for p in existing),
                              default=RULER_Y - gap) + gap + m)
        gx = min(p.x for p in parts)
        gy = min(p.y for p in parts)
        gw = max(p.x + p.size()[0] for p in parts) - gx
        gh = max(p.y + p.size()[1] for p in parts) - gy
        dx = min(x0, max(0.0, BED_W - gw)) - gx
        dy = min(y0, max(0.0, BED_H - gh)) - gy
        self.scene.clearSelection()
        for p in parts:
            p.x += dx
            p.y += dy
            self._add_item(p)
            self.items[-1].setSelected(True)
        self.check()

    # ---------- making things ----------
    def add_holes(self):
        from gerber2rml.engine.gcc_spirit import enclosure
        got = co2_dialogs.ask_holes(self, list(enclosure.HOLES))
        if got is None:
            return
        prm = enclosure.HOLES[got["name"]]
        if got["pattern"] == "one":
            part = Part(got["name"], shapes.shape_raw(dict(prm)), mode="cut", params=dict(prm))
        else:
            if got["pattern"] == "grid":
                centres = enclosure.grid_positions(got["cols"], got["rows"], got["dx"], got["dy"])
                name = f"{got['name']} ×{got['cols'] * got['rows']}"
            else:
                centres = enclosure.bolt_circle(got["n"], got["radius"])
                name = f"{got['name']} ring of {got['n']}"
            part = Part(name, {shapes.CUT: enclosure.holes_at(prm, centres)}, mode="cut")
        self.add_parts([part])
        self.show_notes(f"Added {part.name}. Drag it into place on its plate; Combine or "
                        "Subtract is not needed: holes inside an outline are cut first.")

    def add_board_plate(self):
        from gerber2rml.engine.gcc_spirit import enclosure
        got = self.board()
        if not got:
            self.show_notes("Load a board in the window first (its folder of Gerbers).",
                            warn=True)
            return
        folder, name = got
        try:
            rings, holes = enclosure.board_outline_and_holes(folder, clearance=0.2)
        except (OSError, ValueError) as e:
            self.show_notes(f"No plate: {e}", warn=True)
            return
        self.add_parts([Part(f"{name} plate", {shapes.CUT: rings + holes}, mode="cut")])
        self.show_notes(f"{name} plate: its outline and {len(holes)} mounting hole(s) "
                        "(each 0.2 mm bigger, holes from 2.5 mm). Draw or add the "
                        "connector cut-outs on it.")

    def add_picture(self, fn=None):
        from PySide6.QtGui import QImage
        import numpy as np
        if fn is None:
            fn, _ = QFileDialog.getOpenFileName(self, "Picture to engrave", str(Path.home()),
                                                "Pictures (*.png *.jpg *.jpeg *.bmp *.gif)")
        if not fn:
            return
        img = QImage(str(fn))
        if img.isNull():
            self.show_notes(f"{Path(fn).name} could not be read as a picture.", warn=True)
            return
        if max(img.width(), img.height()) > 1600:
            img = img.scaled(1600, 1600, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        g = img.convertToFormat(QImage.Format_Grayscale8)
        arr = np.frombuffer(g.constBits(), dtype=np.uint8).reshape(
            g.height(), g.bytesPerLine())[:, :g.width()].copy()
        if img.hasAlphaChannel():                 # transparent counts as white (not burned)
            a = img.convertToFormat(QImage.Format_Alpha8)
            alpha = np.frombuffer(a.constBits(), dtype=np.uint8).reshape(
                a.height(), a.bytesPerLine())[:, :a.width()]
            arr = np.where(alpha < 128, 255, arr).astype(np.uint8)
        w0 = 50.0
        h0 = w0 * arr.shape[0] / max(1, arr.shape[1])
        got = co2_dialogs.ask_image(self, w0, h0)
        if got is None:
            return
        w = got["w"]
        h = w * arr.shape[0] / max(1, arr.shape[1])
        part = Part(Path(fn).stem, {GUIDE: [shapes.rect(w, h)]}, mode="colour", tag="image",
                    image={"gray": arr, "w": w, "h": h, "threshold": got["threshold"],
                           "dither": got["dither"], "invert": got["invert"]})
        self.add_parts([part])

    def add_test_grid(self):
        from gerber2rml.engine.gcc_spirit import testgrid
        got = co2_dialogs.ask_test_grid(self, ["cut", "score"])
        if got is None:
            return
        lab = (lambda text, h: text_part(text, h)) if got["labels"] else None
        try:
            parts = testgrid.grid_parts(got["op"], got["power"], got["speed"], got["size"],
                                        label_part=lab)
        except ValueError as e:
            self.show_notes(str(e), warn=True)
            return
        self.add_group(parts)
        self.show_notes(f"Test grid: {sum(1 for p in parts if p.pens)} squares, power down "
                        "the rows, speed across, each square with its own setting. Cut it on a "
                        "scrap, then put the best one in the material's settings.")

    def grid_copy(self):
        sel = self.selected()
        if not sel:
            self.show_notes("Select the parts to copy first.", warn=True)
            return
        got = co2_dialogs.ask_grid(self)
        if got is None:
            return
        cols, rows, gx, gy = got
        x0 = min(it.part.x for it in sel)
        y0 = min(it.part.y for it in sel)
        w = max(it.part.x + it.part.size()[0] for it in sel) - x0
        h = max(it.part.y + it.part.size()[1] for it in sel) - y0
        if x0 + cols * w + (cols - 1) * gx > BED_W + 1e-6 or \
                y0 + rows * h + (rows - 1) * gy > BED_H + 1e-6:
            self.show_notes("That many copies do not fit on the bed from here: fewer, "
                            "or move the parts up and left first.", warn=True)
            return
        self.remember()
        for r in range(rows):
            for c in range(cols):
                if r == 0 and c == 0:
                    continue
                for it in sel:
                    q = it.part.copy()
                    q.tag = ""
                    q.x += c * (w + gx)
                    q.y += r * (h + gy)
                    self._add_item(q)
        self.check()
        self.show_notes(f"{cols * rows - 1} copies added.")

    def _bed_rings(self, it) -> list:
        """The closed outlines of a part as they lie on the bed."""
        return [pl for op, pls in it.part.placed().items() if op != GUIDE
                for pl in pls if shapes.is_closed(pl)]

    def offset_part(self):
        sel = self.selected()
        if len(sel) != 1:
            self.show_notes("Select one part to draw an outline around.", warn=True)
            return
        d = co2_dialogs.ask_number(self, "Outline around", "Distance (minus: inside)", 3.0,
                                   -100, 100)
        if d is None or d == 0:
            return
        it = sel[0]
        pls = [pl for op, ps in it.part.placed().items() if op != GUIDE for pl in ps]
        rings = shapes.offset(pls, d)
        self._add_bed_rings(rings, f"{it.part.name} {'+' if d > 0 else ''}{d:g} mm")

    def _add_bed_rings(self, rings, name):
        """A new part from rings in bed coordinates, exactly where they lie."""
        if not rings:
            self.show_notes("Nothing left: the result is empty.", warn=True)
            return
        xs = [p[0] for r in rings for p in r]
        ys = [p[1] for r in rings for p in r]
        x0, y0 = min(xs), min(ys)
        part = Part(name, {shapes.CUT: [[(x - x0, y - y0) for x, y in r] for r in rings]},
                    mode="cut")
        part.x, part.y = max(0.0, x0), max(0.0, y0)
        self.remember()
        self._placing = True
        try:
            self._add_item(part)
        finally:
            self._placing = False
        self.scene.clearSelection()
        self.items[-1].setSelected(True)
        self.check()

    def combine(self, how: str):
        """Union / difference / intersection of the selected parts' closed
        outlines: one new part, the originals go (one undo step)."""
        sel = self.selected()
        if len(sel) < 2:
            self.show_notes("Select two or more closed shapes to combine.", warn=True)
            return
        first = getattr(self, "_first_selected", None)
        if first in sel:                         # difference: the first one picked keeps
            sel = [first] + [it for it in sel if it is not first]
        groups = [self._bed_rings(it) for it in sel]
        if any(not g for g in groups):
            self.show_notes("Only closed shapes can be combined (open lines have no inside).",
                            warn=True)
            return
        rings = shapes.boolean(groups, how)
        if not rings:
            self.show_notes("Nothing left: the shapes do not overlap.", warn=True)
            return
        self.remember()
        for it in sel:
            self.scene.removeItem(it)
            self.items.remove(it)
        word = {"union": "combined", "difference": "cut out", "intersection": "overlap"}[how]
        xs = [p[0] for r in rings for p in r]
        ys = [p[1] for r in rings for p in r]
        x0, y0 = min(xs), min(ys)
        part = Part(f"{sel[0].part.name} {word}",
                    {shapes.CUT: [[(x - x0, y - y0) for x, y in r] for r in rings]}, mode="cut")
        part.x, part.y = x0, y0
        self._placing = True
        try:
            self._add_item(part)
        finally:
            self._placing = False
        self.scene.clearSelection()
        self.items[-1].setSelected(True)
        self.check()

    def paste_sides(self, folder) -> list[str]:
        """Sides of ``folder`` with paste openings (read once per folder)."""
        from gerber2rml.engine.gcc_spirit.board import paste_sides
        key = str(folder)
        if key not in self._paste_sides:
            try:
                self._paste_sides[key] = paste_sides(folder)
            except OSError:
                self._paste_sides[key] = []
        return self._paste_sides[key]

    def shrink(self) -> tuple[float, float]:
        """(pct, mm) the paste openings are made smaller by (the panel's setting)."""
        k, v = self.shrink_kind.currentIndex(), self.shrink_val.value()
        return (v if k == 1 else 0.0, v if k == 2 else 0.0)

    def make_stencils(self, sides, name=None):
        """Stencil parts for ``sides`` ([None] = whichever has paste) of the
        loaded board, and the notes. Raises the stencil's errors."""
        from gerber2rml.engine.gcc_spirit.board import stencil_part
        folder, bname = self.board()
        pct, mm = self.shrink()
        parts, notes = [], []
        for side in sides:
            if len(sides) > 1:
                nm = f"{bname} {side} stencil" if bname else None
            else:
                nm = f"{bname} stencil" if bname else None
            part, n = stencil_part(folder, side=side, name=name or nm, shrink_pct=pct,
                                   shrink_mm=mm, **self.stencil_opts())
            parts.append(part)
            notes += n
        return parts, notes

    def add_board_stencil(self, side: str | None = None, tag: str = "stencil"):
        """The loaded board's paste stencil, ready for mylar. ``side`` "top",
        "bottom" or "both"; None: every side that has paste openings (both
        when the board has paste on both). Returns the first part, or None."""
        from gerber2rml.engine.stencil import StencilError
        got = self.board()
        if not got:
            self.show_notes("Open a KiCad Gerber folder first (File → Open): the stencil is "
                            "made from its paste and Edge.Cuts layers.", warn=True)
            return None
        folder, _name = got
        if side is None:
            sides = self.paste_sides(folder) or [None]
        elif side == "both":
            sides = ["top", "bottom"]
        else:
            sides = [side]
        try:
            parts, notes = self.make_stencils(sides)
        except (StencilError, ValueError, OSError) as e:
            self.show_notes(str(e), warn=True)
            return None
        for part in parts:
            part.tag = tag
        if materials.STENCIL_MATERIAL in self.mats:
            self.material.setCurrentText(materials.STENCIL_MATERIAL)
        self.free.setChecked(True)
        self.add_parts(parts)
        self.show_notes("\n".join(notes), warn=len(notes) > len(parts))
        return parts[0]

    def _stencil_item(self):
        sel = self.selected()
        if len(sel) == 1 and (sel[0].part.params or {}).get("kind") == "stencil":
            return sel[0]
        return None

    def _restencil(self, it, side=None):
        """``it``'s stencil made again (another side, other openings), in place."""
        from gerber2rml.engine.gcc_spirit.board import stencil_part
        from gerber2rml.engine.stencil import StencilError
        prm = it.part.params
        side = side or prm["side"]
        pct, mm = self.shrink()
        name = it.part.name
        if side != prm["side"]:
            name = name.replace(f" {prm['side']} ", f" {side} ")
        try:
            new, notes = stencil_part(prm["folder"], side=side, name=name, shrink_pct=pct,
                                      shrink_mm=mm, **self.stencil_opts())
        except (StencilError, ValueError, OSError) as e:
            self.show_notes(str(e), warn=True)
            return
        self.remember(merge="shrink" if side == prm["side"] else None)
        q = it.part.copy()
        q.set_raw(new.raw)
        q.params, q.name = new.params, new.name
        self.apply_part(it, q)
        self.show_notes("\n".join(notes), warn=len(notes) > 1)

    def switch_stencil_side(self):
        it = self._stencil_item()
        if it is not None:
            prm = it.part.params
            self._restencil(it, "top" if prm["side"] == "bottom" else "bottom")

    def add_other_side(self):
        it = self._stencil_item()
        if it is None:
            return
        other = "top" if it.part.params["side"] == "bottom" else "bottom"
        self.add_board_stencil(other)

    def stencil_opts(self) -> dict:
        """The panel's frame, pin holes and outline for a stencil."""
        return {"frame_mm": self.frame_mm.value(), "pins": self.pins.isChecked(),
                "outline": "guide" if self.outline_kind.currentIndex() == 1 else "mark"}

    def on_shrink_edit(self, *_):
        if self._syncing:
            return
        self.shrink_val.setSuffix(" %" if self.shrink_kind.currentIndex() == 1 else " mm")
        self.shrink_val.setEnabled(self.shrink_kind.currentIndex() > 0)
        it = self._stencil_item()
        if it is not None:
            self._restencil(it)

    def add_board_silk(self):
        """The loaded board's top silkscreen, to engrave, its outline a guide."""
        from gerber2rml.engine.gcc_spirit.board import silk_part
        from gerber2rml.engine.silkscreen import SilkError
        got = self.board()
        if not got:
            self.show_notes("Open a KiCad Gerber folder first (File → Open): the silkscreen "
                            "is read from its F.Silkscreen and Edge.Cuts layers.", warn=True)
            return None
        folder, name = got
        try:
            part, notes = silk_part(folder, name=f"{name} silk" if name else None)
        except (SilkError, ValueError, OSError) as e:
            self.show_notes(str(e), warn=True)
            return None
        self.add_parts([part])
        self.show_notes("\n".join(notes), warn=len(notes) > 1)
        return part

    def add_text(self, text: str | None = None, height_mm: float | None = None):
        """A line of text to engrave: capitals ``height_mm`` tall."""
        if text is None:
            text, ok = QInputDialog.getText(self, "Engrave text", "Text:")
            if not ok:
                return None
        if not text.strip():
            return None
        if height_mm is None:
            height_mm, ok = QInputDialog.getDouble(self, "Engrave text",
                                                   "Height of the capitals (mm):", 8, 1, 200, 1)
            if not ok:
                return None
        part = text_part(text.strip(), height_mm)
        if part is None:
            self.show_notes("That text has no shapes to engrave.", warn=True)
            return None
        self.add_parts([part])
        return part

    def show_notes(self, text, warn=False):
        self.notes.setText(text)
        self.notes.setStyleSheet(f"color: {theme.CAUTION if warn else theme.TEXT_3}")
        self.notes.setVisible(bool(text))

    def _add_item(self, p):
        it = PartItem(p, self)
        self.scene.addItem(it)
        self.items.append(it)

    def selected(self) -> list[PartItem]:
        try:
            return [it for it in self.items if it.isSelected()]
        except RuntimeError:            # the scene's items die before it does
            return []

    def on_selection(self):
        if not shiboken_valid(self.sx):
            return                      # torn down
        sel = self.selected()
        one = len(sel) == 1
        if len(sel) < 2:
            self._first_selected = sel[0] if sel else None   # Subtract keeps this one
        self.part_sec.setVisible(one)
        self.multi_sec.setVisible(len(sel) > 1)
        self.sheet_sec.setVisible(not sel)
        for w in (self.sx, self.sy, self.mode, self.sang):
            w.setEnabled(one)
        resizable = one and self.can_resize(sel[0])
        for w in (self.sw, self.sh):
            w.setEnabled(resizable)
        self.lock.setEnabled(resizable and not self.keeps_aspect(sel[0]))
        if one and self.keeps_aspect(sel[0]):
            self.lock.setChecked(True)
        for b in (self.rot_btn, self.mirror_h_btn, self.mirror_v_btn):
            b.setEnabled(bool(sel))
        self.handles.attach(sel[0] if one and self.view.tool is None else None)
        drawn = one and (sel[0].part.params or {}).get("kind") in shapes.KINDS
        self.shape_btn.setVisible(bool(drawn))
        self.lines_btn.setEnabled(one)
        self.stencil_box.setVisible(self._stencil_item() is not None)
        imported = one and sel[0].part.tag == "import"
        self.units_box.setVisible(imported)
        self.fill_layers(sel[0] if one and sel[0].part.layers else None)
        self.sync_ops()
        if len(sel) > 1:
            self.multi_label.setText(f"{len(sel)} parts selected")
        self.sel_name.setText(sel[0].part.name if one else "")
        if not one:
            self.sel_size.setText("")
            self.shape_rows(None)
            return
        it = sel[0]
        self._syncing = True
        try:
            w, h = it.part.size()
            self.sel_size.setText(self.part_summary(it.part))
            self.sx.setValue(it.part.x)
            self.sy.setValue(it.part.y)
            self.sw.setValue(w)
            self.sh.setValue(h)
            ang = it.part.rot % 360
            self.sang.setValue(ang - 360 if ang > 180 else ang)
            self.mode.setCurrentIndex(MODES.index(it.part.mode))
            self.shape_rows(it.part)
            self.load_own(it.part)
            st = self._stencil_item()
            if st is not None:
                prm = st.part.params
                other = "top" if prm["side"] == "bottom" else "bottom"
                self.side_label.setText(prm["side"].capitalize()
                                        + (" (mirrored)" if prm["side"] == "bottom" else ""))
                there = other in self.paste_sides(prm["folder"])
                self.side_switch.setText(f"Switch to {other}")
                self.side_add.setText(f"Add {other} too")
                self.side_switch.setEnabled(there)
                self.side_add.setEnabled(there)
                pct, mm = prm.get("shrink_pct", 0), prm.get("shrink_mm", 0)
                self.shrink_kind.setCurrentIndex(1 if pct else 2 if mm else 0)
                if pct or mm:
                    self.shrink_val.setValue(pct or mm)
                self.shrink_val.setSuffix(" %" if pct else " mm")
                self.shrink_val.setEnabled(bool(pct or mm))
                self.stencil_unlock.setChecked(bool(prm.get("unlocked")))
                self.frame_mm.setValue(float(prm.get("frame_mm", 0)))
                self.pins.setChecked(bool(prm.get("pins", True)))
                self.pins.setEnabled(self.frame_mm.value() > 0)
                self.outline_kind.setCurrentIndex(1 if prm.get("outline") == "guide" else 0)
        finally:
            self._syncing = False

    def load_own(self, part):
        """The own-settings fields show the part's, or the material's to start from."""
        glob = self.settings()
        own = part.pens or {}
        self.own_on.setChecked(bool(own))
        for op, (pw, sp, ppi) in self.own_spins.items():
            v = own.get(op) or {"power": glob[op].power, "speed": glob[op].speed,
                                "ppi": glob[op].ppi}
            pw.setValue(float(v["power"]))
            sp.setValue(float(v["speed"]))
            ppi.setValue(int(v["ppi"]))
            for w in (pw, sp, ppi):
                w.setEnabled(bool(own))

    def _own_values(self) -> dict:
        return {op: {"power": pw.value(), "speed": sp.value(), "ppi": ppi.value()}
                for op, (pw, sp, ppi) in self.own_spins.items()}

    def on_own_toggled(self, on):
        if self._syncing:
            return
        sel = self.selected()
        if len(sel) != 1:
            return
        self.remember()
        sel[0].part.pens = self._own_values() if on else None
        for row in self.own_spins.values():
            for w in row:
                w.setEnabled(on)
        self.on_selection()
        self.check()

    def on_own_edit(self, *_):
        if self._syncing:
            return
        sel = self.selected()
        if len(sel) != 1 or not sel[0].part.pens:
            return
        self.remember(merge="own")
        sel[0].part.pens = self._own_values()
        self.check()

    def shape_rows(self, part):
        """The corner radius and sides fields: for a drawn shape that has them."""
        kind = ((part.params or {}).get("kind") if part is not None else None)
        self.r_row.setVisible(kind == "rounded")
        self.n_row.setVisible(kind == "polygon")
        if kind == "rounded":
            self.sr.setValue(float(part.params.get("r", 0)))
        if kind == "polygon":
            self.sn.setValue(int(part.params.get("sides", 6)))

    def on_shape_field(self, key, value):
        if self._syncing:
            return
        sel = self.selected()
        if len(sel) != 1 or not sel[0].part.params:
            return
        it = sel[0]
        self.remember(merge=key)
        q = it.part.copy()
        q.params = dict(q.params, **{key: value})
        colour = next(iter(q.raw), shapes.CUT)
        q.set_raw(shapes.shape_raw(q.params, colour))
        self.apply_part(it, q)

    def part_summary(self, part) -> str:
        """One line under the part's name: what it is."""
        bits = []
        kind = (part.params or {}).get("kind")
        if kind in shapes.KINDS:
            bits.append(shapes.describe(part.params))
        elif kind == "stencil":
            bits.append("paste stencil: size locked to the board")
        if part.sx < 0 or part.sy < 0:
            bits.append("mirrored")
        if part.pens:
            bits.append("own power and speed")
        n_open = shapes.open_paths(part.raw)
        if n_open:
            bits.append(f"{n_open} open line(s): cut or score only")
        return ", ".join(bits)

    def on_size_edit(self, which):
        if self._syncing:
            return
        sel = self.selected()
        if len(sel) != 1 or not self.can_resize(sel[0]):
            return
        it = sel[0]
        w0, h0 = it.part.size()
        w, h = self.sw.value(), self.sh.value()
        if self.lock.isChecked() or not it.part.quarter_turned():
            if which == "w" and w0 > 1e-9:
                h = h0 * w / w0
            elif which == "h" and h0 > 1e-9:
                w = w0 * h / h0
        self.remember(merge="size")
        q = it.part.copy()
        q.scale_to(w, h)
        self.apply_part(it, q)

    def on_angle_edit(self, v):
        if self._syncing:
            return
        sel = self.selected()
        if len(sel) != 1:
            return
        self.remember(merge="angle")
        q = sel[0].part.copy()
        q.turn_to(v)
        self.apply_part(sel[0], q)

    def mirror(self, axis):
        sel = self.selected()
        if not sel:
            return
        self.remember()
        for it in sel:
            q = it.part.copy()
            q.mirror(axis)
            self.apply_part(it, q)

    def can_resize(self, item) -> bool:
        """A stencil keeps the board's size (its pads must match) until unlocked."""
        prm = item.part.params or {}
        return not (prm.get("kind") == "stencil" and not prm.get("unlocked"))

    def keeps_aspect(self, item) -> bool:
        """Only a drawn shape stretches; an imported drawing scales evenly."""
        return (item.part.params or {}).get("kind") not in shapes.KINDS

    def on_unlock(self, on):
        if self._syncing:
            return
        it = self._stencil_item()
        if it is not None:
            self.remember()
            it.part.params = dict(it.part.params, unlocked=bool(on))
            self.on_selection()

    def apply_part(self, item, part):
        """``item`` takes on ``part`` (a resized / turned copy of its own)."""
        item.part.assign(part)
        item.rebuild()
        self._placing = True            # exactly there: the snap grid is for hand drags
        try:
            item.setPos(item.part.x, item.part.y)
        finally:
            self._placing = False
        item.update()
        self.handles.place()
        sel = self.selected()
        if len(sel) == 1 and sel[0] is item:
            self.on_selection()
        self.check()
    def on_part_moved(self, it):
        if hasattr(self, "handles"):
            self.handles.place()
        sel = self.selected()
        if len(sel) == 1 and sel[0] is it:
            self._syncing = True
            self.sx.setValue(it.part.x)
            self.sy.setValue(it.part.y)
            self._syncing = False
        self.check()

    def on_xy_edit(self):
        if self._syncing:
            return
        sel = self.selected()
        if len(sel) == 1:
            self.remember(merge="xy")
            sel[0].setPos(self.sx.value(), self.sy.value())

    def on_mode(self, idx):
        if self._syncing:
            return
        self.remember()
        for it in self.selected():
            it.part.mode = MODES[idx]
            it.rebuild()
        self.check()

    def rotate(self):
        if self.selected():
            self.remember()
        for it in self.selected():
            q = it.part.copy()
            q.turn_to(it.part.rot + 90)
            self.apply_part(it, q)
        self.on_selection()
        self.check()

    def duplicate(self):
        if self.selected():
            self.remember()
        for it in self.selected():
            p = it.part
            q = p.copy()
            q.tag = ""
            w, _h = q.size()
            q.x = min(p.x + w + self.gap.value() + 2 * self.free_margin(), BED_W - w)
            self._add_item(q)
        self.check()

    def delete(self):
        if isinstance(self.view.tool, EditTool):
            self.view.tool.delete()
            return
        if self.selected():
            self.remember()
        for it in self.selected():
            self.scene.removeItem(it)
            self.items.remove(it)
        self.on_selection()
        self.check()

    def do_arrange(self):
        if self.items:
            self.remember()
        parts = [it.part for it in self.items]
        m = self.free_margin()
        ox, oy = self.snap_up(RULER_X + m), self.snap_up(RULER_Y + m)   # clear of the rulers
        gap = self.gap.value() + 2 * m
        if not arrange(parts, self.sheet_w.value() - ox - m, self.sheet_h.value() - oy - m, gap):
            if not arrange(parts, BED_W - ox - m, BED_H - oy - m, gap):
                self.show_notes("The parts do not all fit on the bed.", warn=True)
        for p in parts:
            p.x += ox
            p.y += oy
        for it in self.items:
            it.rebuild()
            it.setPos(it.part.x, it.part.y)
        self.check()

    # ---------- drawing and line editing ----------
    def pick_tool(self, key: str):
        if key == "select":
            self.set_tool(None)
        elif key == "edit":
            sel = self.selected()
            if len(sel) != 1:
                self.show_notes("Select one part first, then Edit lines (or double-click "
                                "the part).", warn=True)
                self.set_tool(None)
                return
            self.edit_lines(sel[0])
        elif key == "measure":
            self.set_tool(MeasureTool(self))
        else:
            self.set_tool(DrawTool(self, key))

    def set_tool(self, tool):
        old = self.view.tool
        if old is not None:
            old.finish()
        self.view.tool = tool
        key = ("select" if tool is None else "edit" if isinstance(tool, EditTool)
               else tool.kind)
        if key in self.tool_buttons:
            self.tool_buttons[key].setChecked(True)
        self.handles.attach(None)
        if tool is None:
            self.on_selection()
        self.radius_spin.setVisible(key == "rounded")
        self.sides_spin.setVisible(key == "polygon")
        self.view.setDragMode(QGraphicsView.RubberBandDrag if tool is None
                              else QGraphicsView.NoDrag)
        self.view.viewport().setCursor(self.view._rest_cursor())
        if tool is None and isinstance(old, EditTool):
            self.show_notes("")
        if isinstance(tool, DrawTool):
            self.show_notes("Drag on the bed to draw; click once to type the size. "
                            "Esc: back to Select.")

    def corner_radius(self) -> float:
        return self.radius_spin.value()

    def polygon_sides(self) -> int:
        return self.sides_spin.value()

    def snap_point(self, x: float, y: float) -> tuple[float, float]:
        """A point drawn on the bed, on the snap grid."""
        g = self.snap_mm()
        if g > 0:
            x, y = round(x / g) * g, round(y / g) * g
        return x, y

    def draw_typed(self, kind: str, at):
        params = {"kind": kind, "w": 20.0, "h": 20.0}
        if kind == "rounded":
            params["r"] = self.corner_radius()
        if kind == "polygon":
            params["sides"] = self.polygon_sides()
        got = co2_dialogs.ask_shape(self, params)
        if got is not None:
            self.add_drawn(got, at)

    def add_drawn(self, params: dict, at) -> Part:
        """A drawn shape on the bed with its top-left at ``at``: cut, keeping
        its recipe so it can be edited later."""
        label = shapes.KINDS[params["kind"]][0].split(" /")[0]
        n = 1 + sum(1 for it in self.items if (it.part.params or {}).get("kind") == params["kind"])
        part = Part(f"{label} {n}", shapes.shape_raw(params), mode="cut", params=params)
        part.x, part.y = at
        self.remember()
        self._add_item(part)
        self.set_tool(None)
        self.scene.clearSelection()
        self.items[-1].setSelected(True)
        self.items[-1].setPos(part.x, part.y)           # onto the bed if drawn off it
        self.check()
        return part

    def edit_shape(self):
        """Change a drawn shape's numbers (Edit shape…)."""
        sel = self.selected()
        if len(sel) != 1 or not sel[0].part.params:
            return
        it = sel[0]
        got = co2_dialogs.ask_shape(self, it.part.params)
        if got is None:
            return
        self.remember()
        it.part.params = got
        it.part.set_raw(shapes.shape_raw(got, next(iter(it.part.raw), shapes.CUT)))
        it.rebuild()
        it.setPos(it.part.x, it.part.y)
        self.on_selection()
        self.check()

    def edit_lines(self, item):
        """Line editing on ``item``: pick lines and corners to delete or move."""
        if item not in self.items:
            return
        self.scene.clearSelection()
        item.setSelected(True)
        self.set_tool(EditTool(self, item))
        self.show_notes("Editing lines of " + item.part.name + ": click a line to pick it "
                        "(Shift+click: more), Delete removes it, Shift+Delete the whole path. "
                        "Drag a corner to move it. Esc when done.")

    def on_edit_picks(self, tool):
        self.sync_ops()
        n = len(tool.lines)
        if n or tool.node is not None:
            what = f"{n} line piece(s)" if n else "a corner"
            self.show_notes(f"Picked {what} of {tool.item.part.name}: Delete removes "
                            f"{'them' if n else 'it'}, Shift+Delete the whole path; 1–5 set "
                            "what the path does (Cut, Score, Engrave, Raster, Guide). Esc: done.")

    # ---------- what each path does ----------
    def op_targets(self) -> list:
        """[(item, [(key, index), ...])]: the paths picked inside a part when
        lines are being edited, else every path of the selected parts."""
        tool = self.view.tool
        if isinstance(tool, EditTool) and tool.item in self.items and tool.paths():
            return [(tool.item, tool.paths())]
        return [(it, [(k, i) for k, pls in it.part.raw.items() for i in range(len(pls))])
                for it in self.selected() if not it.part.image]

    def current_ops(self) -> set:
        return {it.part.op_of(k) for it, picks in self.op_targets() for k, _ in picks}

    def sync_ops(self):
        """The Operation row shows what the picked paths do now."""
        if not hasattr(self, "op_sec"):
            return
        targets = self.op_targets()
        self.op_sec.setVisible(bool(targets))
        if not targets:
            return
        cur = self.current_ops()
        for op, b in self.op_buttons.items():
            b.setChecked(op in cur)
        n = sum(len(p) for _, p in targets)
        tool = self.view.tool
        inside = isinstance(tool, EditTool) and bool(tool.paths())
        if inside:
            what = f"{n} path{'s' if n != 1 else ''} of {targets[0][0].part.name}"
        elif len(targets) == 1:
            what = f"all {n} path{'s' if n != 1 else ''} of {targets[0][0].part.name}"
        else:
            what = f"every path of {len(targets)} parts"
        mixed = " (mixed)" if len(cur) > 1 else ""
        self.op_what.setText(f"{what}{mixed}. Click a selected part again to pick one path.")
        can_raster = any(len(pl) > 3 and pl[0] == pl[-1]
                         for it, picks in targets for k, i in picks
                         for pl in [it.part.raw[k][i]])
        self.op_buttons[ENGRAVE].setEnabled(can_raster)
        self.op_buttons[ENGRAVE].setToolTip(
            f"{OP_TIP[ENGRAVE]}  [4]" if can_raster else
            "Raster fills the inside of closed shapes; these lines are open, so there is "
            "nothing to fill. Use Cut, Score or Engrave for them.")
        self.op_reset.setEnabled(any(key_op(k) is not None for it, picks in targets for k, _ in picks))

    def set_op(self, op: str):
        """Give the picked paths (or the selected parts' paths) operation ``op``:
        stored on each path, one undo step."""
        targets = self.op_targets()
        if not targets:
            return
        self.remember()
        refused = 0
        tool = self.view.tool
        for it, picks in targets:
            raw, n, where = set_path_ops(it.part.raw, picks, op)
            refused += n
            it.part.set_raw(raw)
            it.rebuild()
            if isinstance(tool, EditTool) and tool.item is it:
                tool.pick_paths(where)
        if refused:
            self.show_notes(f"{refused} open path(s) left as they were: Raster fills the "
                            "inside of a closed shape, and an open line has none. Use Cut, "
                            "Score or Engrave for open lines.", warn=True)
        self.sync_ops()
        self.check()

    def reset_ops(self):
        targets = self.op_targets()
        if not targets:
            return
        self.remember()
        for it, picks in targets:
            it.part.set_raw(clear_path_ops(it.part.raw, picks))
            it.rebuild()
        if isinstance(self.view.tool, EditTool):
            self.view.tool.lines, self.view.tool.node = [], None
            self.view.tool.refresh()
        self.sync_ops()
        self.check()

    def select_same_layer(self, item=None):
        """Pick every path of the part that came from the same layer/colour
        as what is picked (or as the part's first path)."""
        tool = self.view.tool
        if item is None:
            item = tool.item if isinstance(tool, EditTool) else (
                self.selected()[0] if len(self.selected()) == 1 else None)
        if item is None or item not in self.items:
            return
        tool = self.view.tool
        keys = ([k for k, _ in tool.paths()] if isinstance(tool, EditTool) and tool.item is item
                and tool.paths() else [next(iter(item.part.raw))])
        if not (isinstance(tool, EditTool) and tool.item is item):
            self.edit_lines(item)
            tool = self.view.tool
        picks = []
        for k in keys:
            picks += [q for q in paths_on_layer(item.part.raw, k) if q not in picks]
        tool.pick_paths(picks)

    def drill(self, item, scene_pt):
        """A click on the part that was already selected: pick the path under
        the mouse on its own (lines editing starts, Esc leaves)."""
        if self.view.tool is not None or item not in self.items:
            return
        q = item.mapFromScene(scene_pt)
        tol = 6 / (self.view.zoom() or 1.0)
        seg = shapes.nearest_segment(item.part.local_by_colour(), (q.x(), q.y()), tol)
        if seg is None:
            return
        self.edit_lines(item)
        tool = self.view.tool
        if isinstance(tool, EditTool):
            tool.pick_paths([seg[:2]])

    def hover_path(self, item, scene_pt):
        """Highlight the path a click would pick (on the part already selected)."""
        mark = getattr(self, "_hover_mark", None)
        if mark is None or not shiboken_valid(mark):
            mark = self._hover_mark = QGraphicsPathItem()
            pen = QPen(QColor(theme.LIVE), 0)
            pen.setCosmetic(True)
            pen.setWidthF(2.5)
            mark.setPen(pen)
            mark.setZValue(50)
            mark.setAcceptedMouseButtons(Qt.NoButton)
            self.scene.addItem(mark)
        path = QPainterPath()
        if (item is not None and self.view.tool is None and self.selected() == [item]
                and scene_pt is not None):
            q = item.mapFromScene(scene_pt)
            tol = 6 / (self.view.zoom() or 1.0)
            lines = item.part.local_by_colour()
            seg = shapes.nearest_segment(lines, (q.x(), q.y()), tol)
            if seg is not None:
                pl = lines[seg[0]][seg[1]]
                path.moveTo(item.mapToScene(QPointF(*pl[0])))
                for pt in pl[1:]:
                    path.lineTo(item.mapToScene(QPointF(*pt)))
        mark.setPath(path)

    def edit_raw(self, item, raw: dict, remember: bool = True, keep_place: bool = True):
        """Give ``item``'s part a new drawing. The lines left stay where they
        are on the bed (the part's box may shrink round them)."""
        part = item.part
        if remember:
            self.remember()
        if not raw:
            self.set_tool(None)
            self.scene.removeItem(item)
            self.items.remove(item)
            self.on_selection()
            self.check()
            return
        fwd_old, _ = part.transform()
        o_old = fwd_old((0.0, 0.0))
        part.set_raw(raw)
        was = (part.params or {}).get("kind")
        if was in shapes.KINDS:
            part.params = None              # no longer the shape it was drawn as
            self.show_notes(f"{part.name} is now plain lines: its size and corners are no "
                            "longer a shape's numbers. Ctrl+Z brings the shape back.")
        if keep_place:
            fwd_new, _ = part.transform()
            o_new = fwd_new((0.0, 0.0))
            part.x += o_old[0] - o_new[0]
            part.y += o_old[1] - o_new[1]
        item.rebuild()
        self._placing = True
        try:
            item.setPos(part.x, part.y)
        finally:
            self._placing = False
        if part.mode == ENGRAVE and shapes.open_paths(part.raw):
            self.show_notes(f"{part.name} now has open lines: they enclose nothing, so they "
                            "are not engraved. Set its Lines to Cut or Score to burn them.",
                            warn=True)
        self.on_selection()
        self.check()

    # ---------- layout files ----------
    def layout_settings(self) -> dict:
        s = self.settings()
        return {"material": self.material.currentText(),
                "sheet": [self.sheet_w.value(), self.sheet_h.value()], "gap": self.gap.value(),
                "snap": self.snap.currentIndex(), "passes": self.passes.value(),
                "kerf": self.kerf.value(), "free": self.free.isChecked(),
                "thick": self.thick.value(),
                "free_mm": self.free_mm.value(), "burn": self.burn.isChecked(),
                "spread": self.spread.isChecked(), "air": self.air.isChecked(),
                "autofocus": self.autofocus.isChecked(),
                "pens": {op: [v.power, v.speed, v.ppi] for op, v in s.items()}}

    def apply_layout_settings(self, st: dict):
        if st.get("material") in self.mats:
            self.material.setCurrentText(st["material"])
        self._syncing = True
        try:
            if "sheet" in st:
                self.sheet_w.setValue(st["sheet"][0])
                self.sheet_h.setValue(st["sheet"][1])
            for key, w in (("gap", self.gap), ("passes", self.passes), ("kerf", self.kerf),
                           ("free_mm", self.free_mm), ("thick", self.thick)):
                if key in st:
                    w.setValue(st[key])
            if "snap" in st:
                self.snap.setCurrentIndex(int(st["snap"]))
            for key, w in (("free", self.free), ("burn", self.burn), ("spread", self.spread),
                           ("air", self.air), ("autofocus", self.autofocus)):
                if key in st:
                    w.setChecked(bool(st[key]))
            for op, vals in (st.get("pens") or {}).items():
                if op in self.spins:
                    for w, v in zip(self.spins[op], vals):
                        w.setValue(v)
        finally:
            self._syncing = False

    def set_parts(self, parts, settings=None):
        """The bed holds exactly ``parts`` (one undo step)."""
        self.remember()
        self.set_tool(None)
        for it in self.items:
            self.scene.removeItem(it)
        self.items = []
        for p in parts:
            self._add_item(p)
        if settings:
            self.apply_layout_settings(settings)
        self.on_selection()
        self.check()

    def save_layout(self, fn=None):
        from gerber2rml.engine.gcc_spirit import project
        if fn is None:
            fn, _ = QFileDialog.getSaveFileName(self, "Save layout",
                                                str(Path.home() / f"layout{project.SUFFIX}"),
                                                f"CO2 layout (*{project.SUFFIX} *.json)")
        if not fn:
            return None
        Path(fn).write_text(project.dumps([it.part for it in self.items],
                                          self.layout_settings()))
        self.show_notes(f"Layout saved: {fn}")
        return fn

    def open_layout(self, fn=None):
        from gerber2rml.engine.gcc_spirit import project
        if fn is None:
            fn, _ = QFileDialog.getOpenFileName(self, "Open layout", str(Path.home()),
                                                f"CO2 layout (*{project.SUFFIX} *.json)")
        if not fn:
            return False
        try:
            parts, st = project.loads(Path(fn).read_text())
        except (OSError, ValueError) as e:
            dialogs.report_error(self, "The layout could not be opened", e,
                                 "Pick a .co2.json file saved from this page.")
            return False
        self.set_parts(parts, st)
        self.add_recent(fn)
        self.show_notes(f"Opened {Path(fn).name}: {len(parts)} part(s).")
        return True

    def clear_bed(self):
        if self.items:
            self.set_parts([])

    @staticmethod
    def autosave_path() -> Path:
        from gerber2rml.gui2 import workspace
        return workspace.workspace_root() / "sessions" / "co2-autosave.co2.json"

    def autosave(self):
        from gerber2rml.engine.gcc_spirit import project
        try:
            path = self.autosave_path()
            tmp = path.with_suffix(".tmp")
            tmp.write_text(project.dumps([it.part for it in self.items],
                                         self.layout_settings()))
            tmp.replace(path)
        except (OSError, RuntimeError):
            pass                            # keeping a copy must never get in the way

    def read_autosave(self):
        """(parts, settings) left from last time, or None."""
        from gerber2rml.engine.gcc_spirit import project
        try:
            parts, st = project.loads(self.autosave_path().read_text())
        except (OSError, ValueError, KeyError, TypeError):
            return None
        return (parts, st) if parts else None

    def restore_session(self):
        if not self._recover:
            return
        parts, st = self._recover
        self._recover = None
        self.restore_btn.setVisible(False)
        self.set_parts(parts, st)
        self.show_notes(f"Restored {len(parts)} part(s) from last time. Ctrl+Z puts the bed "
                        "back as it was.")

    # ---------- undo ----------
    def snapshot(self) -> tuple:
        """The parts as they are: copies sharing the drawings."""
        return tuple(it.part.copy() for it in self.items)

    def remember(self, merge=None):
        """Call just before a change to the parts: it becomes one Ctrl+Z step."""
        self.undo.push(self.snapshot(), merge=merge)

    def restore(self, snap):
        self.set_tool(None)
        self.undo.restoring = True
        try:
            for it in self.items:
                self.scene.removeItem(it)
            self.items = []
            for p in snap:
                self._add_item(p.copy())
            self._engraved_for = None
        finally:
            self.undo.restoring = False
        self.on_selection()
        self.check()

    def do_undo(self):
        snap = self.undo.undo(self.snapshot())
        if snap is not None:
            self.restore(snap)

    def do_redo(self):
        snap = self.undo.redo(self.snapshot())
        if snap is not None:
            self.restore(snap)

    def _sync_undo_buttons(self):
        if hasattr(self, "autosave_timer") and shiboken_valid(self.autosave_timer):
            self.autosave_timer.start(AUTOSAVE_MS)     # every change is kept, a moment later
        if hasattr(self, "undo_btn") and shiboken_valid(self.undo_btn):
            self.undo_btn.setEnabled(self.undo.can_undo())
            self.redo_btn.setEnabled(self.undo.can_redo())

    def begin_drag(self):
        self._drag_before = self.snapshot()

    def smart_snap(self, item, x, y):
        """A part dragged by hand lines up with the others' edges and centres
        when it comes close (a few pixels); the lines it meets are drawn."""
        w, h = item.part.size()
        others = [(it.part.x, it.part.y, *it.part.size()) for it in self.items
                  if it is not item and not it.isSelected()]
        others.append((0.0, 0.0, self.sheet_w.value(), self.sheet_h.value()))
        tol = SNAP_PX / (self.view.zoom() or 1.0)
        nx, ny, guides = snap.snap_box((x, y, w, h), others, tol)
        qp = QPainterPath()
        for axis, v in guides:
            if axis == "x":
                qp.moveTo(v, -10)
                qp.lineTo(v, BED_H + 10)
            else:
                qp.moveTo(-10, v)
                qp.lineTo(BED_W + 10, v)
        self.guides.setPath(qp)
        return nx, ny

    def end_drag(self):
        self.guides.setPath(QPainterPath())
        before, self._drag_before = self._drag_before, None
        if before is not None and before != self.snapshot():
            self.undo.push(before)

    # ---------- checks ----------
    def problems(self) -> list[str]:
        return [text for text, _ in self.problem_items()]

    def problem_items(self) -> list[tuple[str, list]]:
        """(words, the parts it is about) for everything to look at before
        sending."""
        out = []
        sw, sh = self.sheet_w.value(), self.sheet_h.value()
        rects = []
        m = self.free_margin()
        for it in self.items:
            part = it.part
            w, h = part.size()
            x, y = part.x - m, part.y - m
            w, h = w + 2 * m, h + 2 * m
            if x < -0.01 or y < -0.01:
                out.append((f"{part.name}: the cut-free border runs off the sheet edge", [part]))
            if x < RULER_X - 0.01 or y < RULER_Y - 0.01:
                out.append((f"{part.name} is over the laser's ruler "
                            f"(keep X ≥ {RULER_X:g}, Y ≥ {RULER_Y:g} mm)", [part]))
            if x + w > sw + 0.01 or y + h > sh + 0.01:
                out.append((f"{part.name} sticks out of the sheet", [part]))
            if ENGRAVE in part.local() and any(
                    not shapes.is_closed(pl) for pl in part.local()[ENGRAVE]):
                out.append((f"{part.name}: open lines can't be engraved (filled); they are "
                            "left out. Set its Lines to Cut or Score to burn them.", [part]))
            rects.append((part, x, y, x + w, y + h))
        for i, a in enumerate(rects):
            for b in rects[i + 1:]:
                if a[1] < b[3] - 0.01 and b[1] < a[3] - 0.01 and a[2] < b[4] - 0.01 \
                        and b[2] < a[4] - 0.01:
                    out.append((f"{a[0].name} overlaps {b[0].name}", [a[0], b[0]]))
        box = self.engrave_area()
        if box:
            # the laser sweeps the whole bitmap: engravings far apart take as
            # long as one the size of the box round them
            eng = [it.part for it in self.items if ENGRAVE in it.part.local()]
            drawn = sum(p.size()[0] * p.size()[1] for p in eng)
            bw, bh = box[2] - box[0], box[3] - box[1]
            if bw * bh > 4 * drawn + 100:
                out.append((f"the engraving sweeps {bw:.0f} × {bh:.0f} mm: engravings far "
                            f"apart take as long as one that big. Put them together, or "
                            f"engrave them one at a time.", eng))
        return out

    def show_problems(self, probs):
        """The problems as a short list (click one to select its part), and
        the parts they are about tinted on the bed."""
        bad = {id(p) for _, parts in probs for p in parts}
        if bad != self._bad:
            self._bad = bad
            for it in self.items:
                it.update()
        texts = [t for t, _ in probs]
        if texts == [self.problem_list.item(i).text() for i in range(self.problem_list.count())]:
            return
        self.problem_list.clear()
        for text, parts in probs:
            li = QListWidgetItem("⚠ " + text)
            li.setData(Qt.UserRole, id(parts[0]) if len(parts) else None)
            self.problem_list.addItem(li)
        self.problem_list.setVisible(bool(probs))

    def send_text(self) -> str:
        """The Send button's words: one job, or which of two comes next."""
        kinds = {op for it in self.items for op in it.part.local()}
        if ENGRAVE in kinds and (kinds & set(VECTOR_OPS) or self.free_margin() > 0):
            return ("Send cuts (2 of 2)" if self._engraved_for == self._signature()
                    else "Send engraving (1 of 2)")
        return "Send to laser"

    def check(self):
        if hasattr(self, "status"):
            self.refresh_status()
        if getattr(self, "order_btn", None) is not None and self.order_btn.isChecked():
            self.show_order(True)

    # ---------- the laser ----------
    def find_node(self):
        """(node or None, words for the status line). Reads sysfs only."""
        lasers = [l for l in device.find_lasers() if l["is_gcc"]]
        if not lasers:
            if plat.co2_laser_owned_by_vendor_driver():
                return None, ("Laser: not reachable from here on Windows (GCC's driver owns "
                              "it). Save a .gcc file instead.")
            return None, "Laser not connected (switch it on, USB in). Save .gcc still works."
        node = lasers[0]["node"]
        if not _writable(node):
            return None, (f"Laser found ({node}) but no permission to write it: install the "
                          f"udev rule ({device.UDEV_PATH}), then replug.")
        return node, f"Laser ready ({node})"

    def auto_board_stencil(self):
        """A board loaded in the window puts its paste stencil on the bed by
        itself, once per board, if it has a paste layer. A newly loaded board's
        stencil takes the place of the one put there for the board before."""
        got = self.board()
        if not got:
            return None
        folder, _name = got
        key = str(folder)
        if key == self._auto_board:
            return None
        self._auto_board = key
        for old in [it for it in self.items if it.part.tag == "auto-stencil"]:
            self.scene.removeItem(old)
            self.items.remove(old)
        if not self.paste_sides(folder):
            self.check()
            return None
        return self.add_board_stencil(tag="auto-stencil")

    ORDER_LABELS = 400        # numbers drawn at most (a big job is still dotted)

    def show_order(self, on: bool):
        """Draw (or take away) the burn order over the bed."""
        old = getattr(self, "_order_items", [])
        for it in old:
            if shiboken_valid(it) and it.scene() is not None:
                self.scene.removeItem(it)
        self._order_items = []
        if self.order_btn.isChecked() != on:
            self.order_btn.setChecked(on)
        if not on or not self.items:
            return
        try:
            layers = plan_layers([it.part for it in self.items], self.settings(),
                                 **self._job_args())
        except ValueError as e:
            self.show_notes(str(e), warn=True)
            return
        travel = QPainterPath()
        n = 0
        last = (0.0, 0.0)
        box = engrave_box([it.part for it in self.items])
        if box is not None:
            r = QGraphicsRectItem(QRectF(box[0], box[1], box[2] - box[0], box[3] - box[1]))
            pen = QPen(QColor(theme.FIXTURE), 0)
            pen.setCosmetic(True)
            pen.setStyle(Qt.DashDotLine)
            r.setPen(pen)
            r.setToolTip("Engraving (raster): burned first, the head sweeps this box")
            self._order_items.append(r)
        for lay in layers:
            for pl in lay.polylines:
                if not pl:
                    continue
                travel.moveTo(*last)
                travel.lineTo(*pl[0])
                last = pl[-1]
                n += 1
                if n <= self.ORDER_LABELS:
                    t = QGraphicsSimpleTextItem(str(n))
                    t.setBrush(QColor(theme.TEXT))
                    t.setFlag(QGraphicsItem.ItemIgnoresTransformations)
                    t.setPos(*pl[0])
                    t.setZValue(60)
                    t.setToolTip(f"{n}: {lay.name}")
                    self._order_items.append(t)
        tr = QGraphicsPathItem(travel)
        pen = QPen(QColor(theme.TRAVEL), 0)
        pen.setCosmetic(True)
        pen.setStyle(Qt.DotLine)
        tr.setPen(pen)
        tr.setZValue(55)
        self._order_items.append(tr)
        for it in self._order_items:
            it.setAcceptedMouseButtons(Qt.NoButton)
            self.scene.addItem(it)
        self.show_notes(f"{n} lines in burn order" + (
            f" (numbers on the first {self.ORDER_LABELS})" if n > self.ORDER_LABELS else "")
            + (", after the engraving" if box is not None else "") + ".")

    def refresh_status(self):
        self.node, self.node_note = self.find_node()
        probs = self.problem_items()
        self.status.setText(self.node_note)
        self.status_dot.set_state("live" if self.node else "idle")
        self.show_problems(probs)
        self.empty_hint.setVisible(not self.items)
        used = {op for it in self.items for op in it.part.local()} | (
            {"cut"} if self.free_margin() > 0 else set())
        for op, widgets_ in self.pen_rows.items():
            for w in widgets_:
                w.setVisible(not self.items or op in used)
        have = bool(self.items)
        self.send_btn.setEnabled(have and self.node is not None and not self.sending)
        if not self.sending:
            t = estimate.words(self.estimate_seconds()) if have else ""
            self.send_btn.setText(self.send_text() + (f"  ·  {t}" if t else ""))
            self.send_btn.setToolTip(
                "Rough time for the whole job, engraving and cuts (the laser's speeds "
                "are not measured yet: see engine/gcc_spirit/estimate.py)." if t else "")
        self.save_btn.setEnabled(have)
        self.info_btn.setEnabled(self.node is not None)
        for b in self.jog_buttons:
            b.setEnabled(self.node is not None)
        for b in self.travel_buttons:
            b.setEnabled(have and self.node is not None)
        self.stencil_btn.setEnabled(bool(self.board()))
        self.silk_btn.setEnabled(bool(self.board()))
        if self.isVisible():
            self.auto_board_stencil()
        if self.node is None:
            self.head.setVisible(False)
            self.head_label.setVisible(False)

    def refresh_head(self):
        """Ask where the head is, quietly: no answer (a job running, or one
        being written) keeps the last position."""
        if not self.node or self.sending:
            return
        try:
            raw = device.read_status(self.node, timeout=0.15, wait=False)
        except OSError:
            raw = None
        st = device.parse_status(raw) if status_answer_ok(raw) else None
        if st is None:
            self.head_busy = True if self.head_pos is not None else self.head_busy
            return
        self.head_pos, self.head_busy = (st["x"], st["y"]), st["moving"]
        self.head_text.setText(f"X {st['x']:.1f}\nY {st['y']:.1f}" + ("\nbusy" if st["moving"] else ""))
        self.head.setPos(st["x"], st["y"])
        if self.jog_target and not self.jog_timer.isActive() and \
                abs(st["x"] - self.jog_target[0]) < 0.1 and abs(st["y"] - self.jog_target[1]) < 0.1:
            self.jog_marker.setVisible(False)
        self.head_label.setText(f"head X {st['x']:.1f}  Y {st['y']:.1f}"
                                + ("  busy" if st["moving"] else ""))
        self.head_label.setPos(st["x"] + 6, st["y"] + 4)
        self.head.setVisible(True)
        self.head_label.setVisible(True)

    def jog(self, dx, dy):
        if not self.node:
            return
        base = self.jog_target if (self.jog_target and self.head_busy) else self.head_pos
        if self.jog_timer.isActive() and self.jog_target:
            base = self.jog_target          # presses in a row add up
        if base is None:
            self.status.setText(self.node_note + "\nNo head position from the laser yet.")
            return
        step = float(self.jog_step.currentText())
        self.move_head(base[0] + dx * step, base[1] + dy * step, wait=True)

    def move_head(self, x, y, wait=False):
        """wait: collect quick presses and send ONE move (each move is a job,
        and the laser beeps after every job; it can't run a job that is still open)."""
        if not self.node:
            return
        x = min(max(0.0, x), BED_W)
        y = min(max(0.0, y), BED_H)
        self.jog_target = (x, y)
        self.jog_marker.setPos(x, y)
        self.jog_marker.setVisible(True)
        if wait:
            self.jog_timer.start(JOG_COLLECT_MS)
        else:
            self.jog_timer.stop()
            self.send_move()

    def cancel_pending(self) -> bool:
        """Escape: drop a collected move not yet sent. True if there was one.
        (A job the laser has is stopped on its panel: there is no known
        USB stop.)"""
        if self.jog_timer.isActive():
            self.jog_timer.stop()
            self.jog_marker.setVisible(False)
            self.jog_target = self.head_pos
            return True
        return False

    def _in_thread(self, job: bytes, ok_msg: str | None):
        node = self.node

        def work():
            try:
                device.send(job, node)
                if ok_msg:
                    self.sender_obj.done.emit(ok_msg, True)
            except Exception as e:  # noqa: BLE001
                self.sender_obj.done.emit(str(e), False)

        _start(work)

    def send_move(self):
        if not self.node or not self.jog_target:
            return
        self._in_thread(build_move_job(*self.jog_target), None)

    def ask_info(self):
        if not self.node:
            return
        node = self.node
        self.info_btn.setEnabled(False)

        def work():
            try:
                fields = device.machine_settings(node)
                line = ", ".join(f for f in fields if f) if fields else ""
                if not fields:
                    text = "The laser did not answer (busy with a job?)."
                elif not all(32 <= ord(c) < 127 for c in line):
                    # somebody else's (binary) answer: not ours to show
                    text = "The answer was garbled (another program asking?). Try again."
                else:
                    text = "Laser: " + line
            except Exception as e:  # noqa: BLE001
                text = f"Laser info failed: {e}"
            self.sender_obj.info.emit(text)

        _start(work)

    def on_info(self, text):
        self.info.setText(text)
        self.info.setVisible(True)
        self.info_btn.setEnabled(self.node is not None)

    # ---------- settings ----------
    def on_material(self, name):
        m = self.mats.get(name)
        if not m:
            return
        self._syncing = True
        for op in ("cut", "score", ETCH, ENGRAVE):
            if m.get(op):
                s = m[op]
            elif op == ETCH:
                sc = m.get("score") or m["cut"]
                e = default_etch(PenSetting(float(sc["power"]), float(sc["speed"]), int(sc["ppi"])))
                s = {"power": e.power, "speed": e.speed, "ppi": e.ppi}
            else:
                s = DEFAULT_ENGRAVE if op == ENGRAVE else m["cut"]
            pw, sp, ppi = self.spins[op]
            pw.setValue(s["power"]); sp.setValue(s["speed"]); ppi.setValue(int(s["ppi"]))
        self.kerf.setValue(float(m.get("kerf", 0.0)))
        self.spread.setChecked(bool(m.get("spread", m.get("spread_heat", False))))
        t = m.get("thickness") or material_thickness(name)
        if t:
            self.thick.setValue(float(t))
        self._syncing = False
        if hasattr(self, "sheet_item"):
            self.sheet_item.setBrush(sheet_tint(name))
        mine = name in user_materials()
        self.mat_rename.setEnabled(mine)
        self.mat_delete.setEnabled(mine)
        self.verified.setText("✔ tested" if m.get("verified") else "⚠ untested")
        self.verified.setStyleSheet(f"color: {theme.VERIFIED if m.get('verified') else theme.CAUTION}")
        self.verified.setToolTip(
            ("" if m.get("verified") else "An untested guess: try it on a scrap first. ")
            + "Tested settings are for cutting and scoring." + (
                "" if m.get(ENGRAVE) else
                " Engraving has no tested setting for this material yet: the default "
                "(50 % power, 50 % speed, 400 ppi) is where the test 'F' was engraved. "
                "Try it on a scrap first."))

    def free_margin(self) -> float:
        free = getattr(self, "free", None)
        return self.free_mm.value() if free is not None and free.isChecked() else 0.0

    def on_free_changed(self, *_):
        for it in self.items:
            it.rebuild()
        self.check()

    def on_setting_edit(self):
        if not self._syncing:
            self.verified.setText("✎ edited")
            self.verified.setStyleSheet(f"color: {theme.TEXT_3}")

    def settings(self) -> dict[str, PenSetting]:
        return {op: PenSetting(pw.value(), sp.value(), ppi.value())
                for op, (pw, sp, ppi) in self.spins.items()}

    def _reload_materials(self, pick: str):
        self.mats = load_materials()
        self.material.blockSignals(True)
        self.material.clear()
        self.material.addItems(list(self.mats))
        self.material.blockSignals(False)
        self.material.setCurrentText(pick if pick in self.mats else next(iter(self.mats)))
        self.on_material(self.material.currentText())

    def rename_material(self):
        old = self.material.currentText()
        if old not in user_materials():
            return
        new, ok = QInputDialog.getText(self, "Rename material", "New name:", text=old)
        new = new.strip()
        if not ok or not new or new == old:
            return
        save_material(new, dict(self.mats[old]))
        delete_material(old)
        self._reload_materials(new)

    def delete_material(self):
        name = self.material.currentText()
        if name not in user_materials():
            return
        if not dialogs.confirm(self, "Delete material?", f"Delete your preset “{name}”?",
                               "Delete"):
            return
        delete_material(name)
        self._reload_materials("")

    def save_material(self):
        name, ok = QInputDialog.getText(self, "Save material", "Name (e.g. acrylic-4mm):",
                                        text=self.material.currentText())
        if not ok or not name.strip():
            return
        tested = dialogs.confirm(self, "Mark as tested?",
                                 "Have these settings cut well on this laser? Tested presets "
                                 "are shown with a tick.", "Yes, tested")
        s = self.settings()
        preset = {"verified": tested, "kerf": self.kerf.value(), "spread": self.spread.isChecked(),
                  "thickness": self.thick.value()}
        for op in ("cut", "score", ETCH, ENGRAVE):
            preset[op] = {"power": s[op].power, "speed": s[op].speed, "ppi": s[op].ppi}
        save_material(name.strip(), preset)
        self.mats = load_materials()
        self.material.blockSignals(True)
        self.material.clear()
        self.material.addItems(list(self.mats))
        self.material.blockSignals(False)
        self.material.setCurrentText(name.strip())
        self.on_material(name.strip())

    # ---------- output ----------
    def _signature(self) -> tuple:
        """What the jobs are made of: changes when a part is added, moved,
        turned or set to other lines."""
        return tuple((id(it.part), round(it.part.x, 3), round(it.part.y, 3), it.part.rot,
                      it.part.sx, it.part.sy, id(it.part.raw), it.part.mode,
                      repr(it.part.pens)) for it in self.items)

    def _job_args(self) -> dict:
        return dict(passes=self.passes.value(), air=self.air.isChecked(),
                    kerf=self.kerf.value(), spread=self.spread.isChecked(),
                    free_margin=self.free_margin(),
                    burn_holes=0.15 if self.burn.isChecked() else 0.0, bed=(BED_W, BED_H))

    def estimate_seconds(self) -> float:
        """Roughly how long the whole job (engraving and cuts) takes; kept
        until the parts or the settings change."""
        s = self.settings()
        key = (self._signature(), tuple(sorted((k, v.power, v.speed, v.ppi) for k, v in s.items())),
               tuple(sorted(self._job_args().items())))
        if self._est_cache[0] == key:
            return self._est_cache[1]
        parts = [it.part for it in self.items]
        try:
            layers = plan_layers(parts, s, **self._job_args()) if parts else []
        except Exception:               # noqa: BLE001 - a bad shape shows at build time
            layers = []
        t = estimate.job_seconds(layers, self.engrave_area(), s[ENGRAVE].speed)
        self._est_cache = (key, t)
        return t

    def engrave_area(self):
        """(x0, y0, x1, y1) of the bitmap the engraving would sweep, or None.
        Kept until the parts change: filling a silkscreen takes a moment."""
        sig = self._signature()
        if self._eng_cache[0] != sig:
            parts = [it.part for it in self.items if ENGRAVE in it.part.local()]
            try:
                box = engrave_box(parts) if parts else None
            except Exception:           # noqa: BLE001 - a bad shape shows at build time
                box = None
            self._eng_cache = (sig, box)
        return self._eng_cache[1]

    def build_jobs(self) -> list[tuple[str, bytes]] | None:
        """The jobs for the parts on the bed, in the order they are run:
        ``("engraving", raster)`` first, then ``("cuts", vector)``; each only
        when there is something for it. None (and says why) when nothing."""
        if not self.items:
            return None
        parts = [it.part for it in self.items]
        name = self.items[0].part.name[:30]
        s = self.settings()
        jobs = []
        try:
            eng = engrave_job(parts, s[ENGRAVE], name=name, air=self.air.isChecked())
            if eng is not None:
                jobs.append(("engraving", eng))
            if self.free_margin() > 0 or any(op in VECTOR_OPS for p in parts for op in p.local()):
                jobs.append(("cuts", make_job(
                    parts, s, name=name, autofocus=self.autofocus.isChecked(),
                    **self._job_args())))
        except ValueError as e:
            dialogs.report_error(self, "The job could not be built", e,
                                 "Check the parts and the laser settings.")
            return None
        if not jobs:
            self.show_notes("Nothing to burn: the parts have only guide lines, or open lines "
                            "set to Engrave (only closed shapes are filled).", warn=True)
            return None
        return jobs

    def build(self) -> bytes | None:
        """The cut/score job alone (None without one)."""
        return dict(self.build_jobs() or []).get("cuts")

    def next_jobs(self, jobs):
        """Which of ``jobs`` Send sends now, and the step words. Engraving
        and cuts are two jobs: the engraving goes first, the cuts once it
        has been sent for these same parts."""
        if len(jobs) < 2:
            return jobs, ""
        if self._engraved_for == self._signature():
            return jobs[1:], "step 2 of 2"
        return jobs[:1], "step 1 of 2"

    def save_job(self):
        jobs = self.build_jobs()
        if not jobs:
            return
        fn, _ = QFileDialog.getSaveFileName(self, "Save job", str(Path.home() / "job.gcc"),
                                            "GCC job (*.gcc)")
        if not fn:
            return
        out = Path(fn)
        written = []
        for what, job in jobs:
            # both: the cuts keep the name, the engraving gets "-engrave"
            path = out.with_name(f"{out.stem}-engrave{out.suffix or '.gcc'}") \
                if what == "engraving" and len(jobs) > 1 else out
            path.write_bytes(job)
            written.append(f"{what}: {path}")
        note = "Saved " + "; ".join(written)
        if len(jobs) > 1:
            note += "\nRun the engraving first, then the cuts."
        self.show_notes(note)

    def confirm_text(self, jobs=None, step="") -> str:
        jobs = jobs if jobs is not None else (self.build_jobs() or [])
        what = [w for w, _ in jobs]
        probs = self.problems()
        s = self.settings()
        ops = sorted({op for it in self.items for op in it.part.local()})
        text = f"{len(self.items)} part(s) → {self.node}\n"
        text += f"sending: {' and '.join(what)}" + (f" ({step})" if step else "") + "\n\n"
        mname = self.material.currentText()
        text += f"material: {mname}, {self.thick.value():g} mm thick (focus for it)\n"
        m = self.mats.get(mname, {})
        if not m.get("verified") or self.verified.text().startswith("✎"):
            text += ("⚠ These settings are not tested on this laser"
                     + (" (edited)" if self.verified.text().startswith("✎") else "")
                     + ": try them on a scrap first.\n")
        if any(w in mname.lower() for w in HAZARD_WORDS):
            text += ("⛔ PVC and vinyl give off chlorine gas when lasered (it ruins the "
                     "laser and your lungs); polycarbonate and ABS burn badly. Do not cut it.\n")
        if "engraving" in what:
            e = s[ENGRAVE]
            box = self.engrave_area()
            text += f"engrave: power {e.power:g} %, speed {e.speed:g} %, {e.ppi} ppi"
            if box:
                text += f", sweeps {box[2] - box[0]:.0f} × {box[3] - box[1]:.0f} mm"
            text += "\n"
        if "cuts" in what:
            for op in VECTOR_OPS:
                if op in ops:
                    text += (f"{OP_LABEL[op].lower()}: power {s[op].power:g} %, speed {s[op].speed:g} %, "
                             f"{s[op].ppi} ppi\n")
            text += f"passes: {self.passes.value()}\n"
        if step == "step 1 of 2":
            text += ("\nThe cuts are a second job: once the engraving is done (the laser "
                     "beeps), click Send again. Don't move the material in between.\n")
        elif step == "step 2 of 2":
            text += "\nThe engraving was sent first. Is it finished (the laser beeped)?\n"
        t = estimate.words(self.estimate_seconds())
        if t:
            text += f"time: {t} for the whole job (rough)\n"
        if probs:
            text += "\nWarnings:\n" + "\n".join(probs) + "\n"
        text += ("\n⚠ The laser STARTS BY ITSELF as soon as the job arrives.\n"
                 "Before you click Yes: material in, focused, exhaust on, lid closed.\n"
                 "Never PVC or vinyl (chlorine gas).")
        return text

    def send(self):
        if not self.node:
            return
        jobs = self.build_jobs()
        if not jobs:
            return
        now, step = self.next_jobs(jobs)
        if not dialogs.confirm(self, "Send to the CO2 laser?", self.confirm_text(now, step),
                               "Send: it starts by itself"):
            return
        (what, job), = now
        self.sending = True
        self.send_btn.setEnabled(False)
        self.send_btn.setText("Sending…")
        if step == "step 1 of 2":
            self._engraved_for = self._signature()
            msg = ("Engraving sent: the laser starts by itself. When it beeps, click "
                   "Send again for the cuts.")
        else:
            self._engraved_for = None
            msg = "Sent. The laser starts by itself."
        self._in_thread(job, msg)

    def send_travel(self, job: bytes, what: str):
        if not self.node:
            self.show_notes("The laser is not connected.", warn=True)
            return
        self._in_thread(job, f"{what} sent: the head moves by itself, laser off. "
                             "Turn the red pointer on to see it.")

    def point_here(self, x, y):
        self.send_travel(build_travel_job(point_paths(x, y), name="point"),
                         f"Point at X {x:.0f}, Y {y:.0f} mm")

    def frame(self):
        if not self.items:
            return
        parts = [it.part for it in self.selected()] or [it.part for it in self.items]
        paths = frame_paths(parts, self.free_margin())
        self.send_travel(build_travel_job(paths + paths, name="frame"),
                         f"Frame of {len(parts)} part(s)")

    def on_sent(self, msg, ok):
        self.sending = False
        if not ok:
            self._engraved_for = None       # nothing ran: start again from step 1
        self.last_message = msg
        self.refresh_status()
        if ok:
            self.show_notes(msg)
        else:
            dialogs.report_error(self, "Sending to the CO2 laser failed", msg,
                                 "Is the laser switched on and the USB cable in? "
                                 "A job can also be saved as a .gcc file.")
