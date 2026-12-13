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
    QGridLayout, QGroupBox, QHBoxLayout, QInputDialog, QLabel, QMenu, QPushButton,
    QScrollArea, QSpinBox, QVBoxLayout, QWidget,
)

from gerber2rml.engine.gcc_spirit import BED_MM, device, materials
from gerber2rml import platform as plat
from gerber2rml.engine.gcc_spirit import shapes
from gerber2rml.gui2 import co2_dialogs, dialogs, theme
from gerber2rml.gui2.vcanvas.tools import DrawTool, EditTool
from gerber2rml.gui2.vcanvas.view import CanvasView
from gerber2rml.gui2.vcanvas.fields import ExprSpin
from gerber2rml.gui2.vcanvas.handles import Handles
from gerber2rml.gui2.undo import PlacementUndo, install as install_undo
from gerber2rml.engine.gcc_spirit.job import (
    PenSetting, build_move_job, build_travel_job, point_paths)
from gerber2rml.engine.gcc_spirit.layout import (
    ENGRAVE, GUIDE, VECTOR_OPS, Part, arrange, frame_paths, load_gcc_parts, load_part,
    make_job, plan_layers)
from gerber2rml.engine.gcc_spirit import estimate
from gerber2rml.engine.gcc_spirit.raster import DEFAULT_ENGRAVE, engrave_box, engrave_job

BED_W, BED_H = BED_MM
# The bed's own rulers lie along the back (Y = 0) and left (X = 0) edges: a
# cut there lands on the ruler, not the material (seen 2026-12-13). Measured
# on the laser: material pushed against them starts at X ~ -0.3, Y ~ 2.8 mm.
RULER_X, RULER_Y = 1.0, 3.5
OP_COLOUR = {"cut": QColor(theme.DANGER), "score": QColor(theme.LIVE),
             ENGRAVE: QColor(theme.FIXTURE), GUIDE: QColor(theme.OUTLINE)}
MODES = ["cut", "score", "colour", ENGRAVE]     # the Lines box, in its order
SETTINGS = ("SRM-CAM", "co2-laser")
HEAD_POLL_MS = 250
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


# ---------------------------------------------------------------- the bed
class PartItem(QGraphicsPathItem):
    def __init__(self, part: Part, page: "Co2Page"):
        super().__init__()
        self.part, self.page = part, page
        self.children_paths = []
        self.setFlags(QGraphicsItem.ItemIsMovable | QGraphicsItem.ItemIsSelectable
                      | QGraphicsItem.ItemSendsGeometryChanges)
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

    def paint(self, painter, option, widget=None):
        w, h = self.part.size()
        pen = QPen(QColor(theme.CAUTION) if self.isSelected() else QColor(0, 0, 0, 0))
        pen.setCosmetic(True)
        pen.setWidthF(1.5)
        pen.setStyle(Qt.DashLine)
        painter.setPen(pen)
        painter.setBrush(QColor(240, 163, 60, 40) if self.isSelected() else QColor(0, 0, 0, 0))
        painter.drawRect(QRectF(0, 0, w, h))

    def mousePressEvent(self, e):
        self.page.begin_drag()
        super().mousePressEvent(e)

    def mouseReleaseEvent(self, e):
        super().mouseReleaseEvent(e)
        self.page.end_drag()

    def itemChange(self, change, value):
        if change == QGraphicsItem.ItemPositionChange:
            p: QPointF = value
            snap = 0 if self.page._placing else self.page.snap_mm()
            x, y = p.x(), p.y()
            if snap > 0:
                x, y = round(x / snap) * snap, round(y / snap) * snap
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

    def contextMenuEvent(self, e):
        p = self.mapToScene(e.pos())
        x, y = p.x(), p.y()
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
        self._drag_before = None   # the parts as they were when a drag began
        self._placing = False      # True while a part is put exactly somewhere (no snap)
        self.undo = PlacementUndo(self._sync_undo_buttons)

        self.scene = QGraphicsScene(-20, -20, BED_W + 40, BED_H + 40)
        self.draw_bed()
        self.view = BedView(self.scene)
        self.handles = Handles(self, self.scene)
        self.view.files_dropped.connect(self.add_files)
        self.view.point_requested.connect(self.point_here)
        self.view.move_requested.connect(lambda x, y: self.move_head(x, y))
        self.scene.selectionChanged.connect(self.on_selection)

        side = QVBoxLayout()
        side.setSpacing(8)
        title = QLabel("GCC Spirit CO2 laser · 740 × 460 mm")
        title.setStyleSheet("font-weight: bold")
        side.addWidget(title)
        b = QPushButton("Add files…")
        b.setToolTip("DXF parts (SVG needs the svgelements package), or a saved .gcc job. "
                     "You can also drag files onto the bed.")
        b.clicked.connect(self.open_files)
        self.stencil_btn = QPushButton("Board stencil")
        self.stencil_btn.setToolTip("The loaded board's solder-paste stencil, set up for 7 mil "
                                    "mylar: paste holes cut, board outline marked, cut free.")
        self.stencil_btn.clicked.connect(self.add_board_stencil)
        self.silk_btn = QPushButton("Board silk")
        self.silk_btn.setToolTip("The loaded board's top silkscreen, engraved (filled). Its "
                                 "outline is a dotted guide to place it by: never burned.")
        self.silk_btn.clicked.connect(lambda _=False: self.add_board_silk())
        text_btn = QPushButton("Text…")
        text_btn.setToolTip("A line of text to engrave (filled).")
        text_btn.clicked.connect(lambda _=False: self.add_text())
        row = QHBoxLayout()
        row.addWidget(b)
        row.addWidget(text_btn)
        side.addLayout(row)
        row = QHBoxLayout()
        row.addWidget(self.stencil_btn)
        row.addWidget(self.silk_btn)
        side.addLayout(row)
        row = QHBoxLayout()
        for text, fn in (("Arrange", self.do_arrange), ("Duplicate", self.duplicate),
                         ("Delete", self.delete)):
            bb = QPushButton(text)
            bb.clicked.connect(fn)
            row.addWidget(bb)
        side.addLayout(row)
        self.notes = QLabel("")
        self.notes.setWordWrap(True)
        self.notes.setVisible(False)
        side.addWidget(self.notes)

        # selected part
        g = QGroupBox("Selected part")
        f = QFormLayout(g)
        self.sel_name = QLabel("–")
        sum_tip = " Type a number or a sum: 40/2, +5, *2."
        self.sx, self.sy = ExprSpin(), ExprSpin()
        for s, mx in ((self.sx, BED_W), (self.sy, BED_H)):
            s.setRange(0, mx)
            s.setDecimals(1)
            s.setSuffix(" mm")
            s.setToolTip("Where the part's top-left corner is." + sum_tip)
            s.valueChanged.connect(self.on_xy_edit)
        self.sw, self.sh = ExprSpin(), ExprSpin()
        for s, mx in ((self.sw, BED_W), (self.sh, BED_H)):
            s.setRange(0.1, mx)
            s.setDecimals(2)
            s.setSuffix(" mm")
            s.setToolTip("The part's size on the bed. The handles round it do the same." + sum_tip)
        self.sw.valueChanged.connect(lambda _v: self.on_size_edit("w"))
        self.sh.valueChanged.connect(lambda _v: self.on_size_edit("h"))
        self.lock = QCheckBox("Keep proportions")
        self.lock.setChecked(True)
        self.lock.setToolTip("Width and height change together (Shift on a handle does the same)")
        self.sang = ExprSpin()
        self.sang.setRange(-360, 360)
        self.sang.setDecimals(1)
        self.sang.setSuffix(" °")
        self.sang.setWrapping(True)
        self.sang.setToolTip("Turn, clockwise, about the part's centre. Or drag the round knob "
                             "outside its corner (Shift: 15° steps)." + sum_tip)
        self.sang.valueChanged.connect(self.on_angle_edit)
        self.rot_btn = QPushButton("Rotate 90°")
        self.rot_btn.setToolTip("Turn the selected parts a quarter turn (Ctrl+R)")
        self.rot_btn.clicked.connect(self.rotate)
        self.mirror_h_btn = QPushButton("Mirror ↔")
        self.mirror_h_btn.setToolTip("Flip left-right (Shift+H)")
        self.mirror_h_btn.clicked.connect(lambda: self.mirror("h"))
        self.mirror_v_btn = QPushButton("Mirror ↕")
        self.mirror_v_btn.setToolTip("Flip top-bottom (Shift+V)")
        self.mirror_v_btn.clicked.connect(lambda: self.mirror("v"))
        self.mode = QComboBox()
        self.mode.addItems(["Cut everything", "Score everything", "By colour (blue = score)",
                            "Engrave (fill)"])
        self.mode.currentIndexChanged.connect(self.on_mode)
        self.sel_size = QLabel("")
        f.addRow("Part", self.sel_name)
        f.addRow(self.sel_size)
        xy = QHBoxLayout()
        xy.addWidget(QLabel("X"))
        xy.addWidget(self.sx, 1)
        xy.addWidget(QLabel("Y"))
        xy.addWidget(self.sy, 1)
        f.addRow("Place", xy)
        wh = QHBoxLayout()
        wh.addWidget(QLabel("W"))
        wh.addWidget(self.sw, 1)
        wh.addWidget(QLabel("H"))
        wh.addWidget(self.sh, 1)
        f.addRow("Size", wh)
        f.addRow("", self.lock)
        f.addRow("Angle", self.sang)
        row = QHBoxLayout()
        for b in (self.rot_btn, self.mirror_h_btn, self.mirror_v_btn):
            row.addWidget(b)
        f.addRow(row)
        self.shape_btn = QPushButton("Edit shape…")
        self.shape_btn.setToolTip("Change a drawn shape's size, corner radius or sides")
        self.shape_btn.clicked.connect(self.edit_shape)
        self.lines_btn = QPushButton("Edit lines")
        self.lines_btn.setToolTip("Pick lines or corners of this part to delete or move (E, or "
                                  "double-click the part)")
        self.lines_btn.clicked.connect(lambda: self.pick_tool("edit"))
        row = QHBoxLayout()
        row.addWidget(self.shape_btn)
        row.addWidget(self.lines_btn)
        f.addRow(row)
        f.addRow("Lines", self.mode)
        side.addWidget(g)

        # sheet + snap
        g = QGroupBox("Sheet")
        f = QFormLayout(g)
        self.sheet_w, self.sheet_h = QDoubleSpinBox(), QDoubleSpinBox()
        for s, v, mx in ((self.sheet_w, 600, BED_W), (self.sheet_h, 400, BED_H)):
            s.setRange(10, mx)
            s.setValue(v)
            s.setDecimals(0)
            s.setSuffix(" mm")
            s.valueChanged.connect(self.update_sheet)
        self.gap = QDoubleSpinBox()
        self.gap.setRange(0, 50)
        self.gap.setValue(3)
        self.gap.setSuffix(" mm")
        self.snap = QComboBox()
        self.snap.addItems(["off", "0.5 mm", "1 mm", "5 mm", "10 mm"])
        self.snap.setCurrentIndex(2)
        f.addRow("Width", self.sheet_w)
        f.addRow("Height", self.sheet_h)
        f.addRow("Gap when arranging", self.gap)
        f.addRow("Snap", self.snap)
        side.addWidget(g)

        # laser settings
        g = QGroupBox("Laser settings")
        f = QFormLayout(g)
        self.material = QComboBox()
        self.material.currentTextChanged.connect(self.on_material)
        self.verified = QLabel("")
        f.addRow("Material", self.material)
        f.addRow(self.verified)
        self.spins = {}
        pens = QGridLayout()
        pens.setHorizontalSpacing(4)
        for c, text in enumerate(("", "Power %", "Speed %", "PPI")):
            pens.addWidget(QLabel(text), 0, c)
        for row, op in enumerate(("cut", "score", ENGRAVE), 1):
            pw, sp, ppi = QDoubleSpinBox(), QDoubleSpinBox(), QSpinBox()
            pw.setRange(0, 100); pw.setDecimals(1)
            sp.setRange(0.1, 100); sp.setDecimals(1)
            ppi.setRange(1, 1000)
            lab = QLabel(op.capitalize())
            lab.setStyleSheet(f"color: {OP_COLOUR[op].name()}; font-weight: bold")
            pens.addWidget(lab, row, 0)
            for c, w in enumerate((pw, sp, ppi), 1):
                w.setMinimumWidth(70)
                pens.addWidget(w, row, c)
                w.valueChanged.connect(self.on_setting_edit)
            self.spins[op] = (pw, sp, ppi)
        f.addRow(pens)
        self.passes = QSpinBox()
        self.passes.setRange(1, 10)
        f.addRow("Passes", self.passes)
        self.kerf = QDoubleSpinBox()
        self.kerf.setRange(0, 1)
        self.kerf.setDecimals(2)
        self.kerf.setSingleStep(0.01)
        self.kerf.setSuffix(" mm")
        self.kerf.setToolTip("Width of material the beam burns away. Outlines are cut half of this "
                             "further out and holes half of this further in, so parts come out at "
                             "the size you drew. 0 = cut exactly on the line.")
        self.kerf.valueChanged.connect(self.on_setting_edit)
        f.addRow("Kerf", self.kerf)
        fr_row = QHBoxLayout()
        self.free = QCheckBox("Cut free, border")
        self.free.setToolTip("Cuts a rectangle around each part, last, so it drops out of the sheet "
                             "(e.g. a stencil). The border is the distance from the part's edge.")
        self.free_mm = QDoubleSpinBox()
        self.free_mm.setRange(0.5, 50)
        self.free_mm.setValue(5)
        self.free_mm.setSuffix(" mm")
        fr_row.addWidget(self.free)
        fr_row.addWidget(self.free_mm)
        self.free.toggled.connect(self.on_free_changed)
        self.free_mm.valueChanged.connect(self.on_free_changed)
        f.addRow(fr_row)
        self.burn = QCheckBox("Burn out holes")
        self.burn.setToolTip("Fills each hole with lines 0.15 mm apart instead of cutting round it. "
                             "Tested on 7 mil mylar: holes come out open. Masking tape on the back "
                             "still gives the cleanest stencil.")
        f.addRow(self.burn)
        self.spread = QCheckBox("Spread heat (thin film)")
        self.spread.setToolTip("For thin film like mylar stencils: each hole is followed by one far "
                               "away, so the thin bridges between holes don't melt.")
        f.addRow(self.spread)
        self.air = QCheckBox("Air assist (SmartAIR)")
        self.air.setChecked(True)
        self.air.setToolTip("Blows air at the cut: cleaner, faster cuts in acrylic and wood.")
        f.addRow(self.air)
        self.autofocus = QCheckBox("Auto focus first (needs the pin)")
        f.addRow(self.autofocus)
        sb = QPushButton("Save as material…")
        sb.clicked.connect(self.save_material)
        f.addRow(sb)
        side.addWidget(g)

        # move the head (laser off)
        g = QGroupBox("Move head (laser off)")
        grid = QGridLayout(g)
        self.jog_step = QComboBox()
        self.jog_step.addItems(["0.5", "1", "5", "10", "50", "100"])
        self.jog_step.setCurrentText("10")
        self.jog_buttons = []
        for text, r, c, dx, dy in (("↑", 0, 1, 0, -1), ("←", 1, 0, -1, 0),
                                   ("→", 1, 2, 1, 0), ("↓", 2, 1, 0, 1)):
            b = QPushButton(text)
            b.setFixedSize(44, 34)
            b.setToolTip("Move the head by the step (↑ = towards the back)")
            b.clicked.connect(lambda _=False, dx=dx, dy=dy: self.jog(dx, dy))
            grid.addWidget(b, r, c)
            self.jog_buttons.append(b)
        home = QPushButton("0,0")
        home.setFixedSize(44, 34)
        home.setToolTip("Move the head to the 0 point (back left)")
        home.clicked.connect(lambda: self.move_head(0, 0))
        grid.addWidget(home, 1, 1)
        self.jog_buttons.append(home)
        grid.addWidget(QLabel("step mm"), 0, 3)
        grid.addWidget(self.jog_step, 1, 3)
        self.head_text = QLabel("head: –")
        g.setToolTip("Arrow keys move the head (Shift = 10x); presses in a row are sent as "
                     "one move. Double-click the bed, or right-click → Move head here, to send "
                     "it to that spot.")
        grid.addWidget(self.head_text, 2, 3)
        side.addWidget(g)

        side.addStretch(1)
        panel = QWidget()
        panel.setLayout(side)
        scroll = QScrollArea()
        scroll.setWidget(panel)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)

        # the always-visible foot: status, Send, Frame, Save
        foot = QVBoxLayout()
        self.status = QLabel("")
        self.status.setWordWrap(True)
        self.status.setTextInteractionFlags(Qt.TextSelectableByMouse)
        foot.addWidget(self.status)
        self.send_btn = QPushButton("Send to laser")
        self.send_btn.setMinimumHeight(40)
        self.send_btn.setStyleSheet("font-weight: bold")
        self.send_btn.clicked.connect(self.send)
        foot.addWidget(self.send_btn)
        row = QHBoxLayout()
        fr = QPushButton("Frame (laser off)")
        fr.setToolTip("Sends a job that only moves the head around each part's outline, "
                      "with 0 % power. Turn on the red pointer to see it on the material.")
        fr.clicked.connect(self.frame)
        self.travel_buttons = [fr]
        sv = QPushButton("Save .gcc file…")
        sv.setToolTip("The job as a file: works with or without the laser connected.")
        sv.clicked.connect(self.save_job)
        self.save_btn = sv
        info = QPushButton("Laser info")
        info.setToolTip("Ask the laser for its settings line (firmware, interface, offsets).")
        info.clicked.connect(self.ask_info)
        self.info_btn = info
        for w in (fr, sv, info):
            row.addWidget(w)
        foot.addLayout(row)
        self.info = QLabel("")
        self.info.setWordWrap(True)
        self.info.setVisible(False)
        self.info.setTextInteractionFlags(Qt.TextSelectableByMouse)
        foot.addWidget(self.info)

        right = QWidget()
        rv = QVBoxLayout(right)
        rv.setContentsMargins(0, 0, 0, 0)
        rv.addWidget(scroll, 1)
        rv.addLayout(foot)
        right.setFixedWidth(400)
        # above the bed: the tools bar (drawing tools, zoom)
        self.toolbar = QHBoxLayout()
        self.toolbar.setSpacing(4)
        self.undo_btn = QPushButton("Undo")
        self.undo_btn.setToolTip("Undo the last change to the parts (Ctrl+Z)")
        self.undo_btn.clicked.connect(self.do_undo)
        self.redo_btn = QPushButton("Redo")
        self.redo_btn.setToolTip("Redo (Ctrl+Shift+Z or Ctrl+Y)")
        self.redo_btn.clicked.connect(self.do_redo)
        self.tool_buttons = {}
        self.tool_group = QButtonGroup(self)
        self.tool_group.setExclusive(True)
        for key, text, sc, tip in TOOLS:
            b = QToolButton()
            b.setText(text)
            b.setCheckable(True)
            b.setToolTip(f"{tip}  ({sc})")
            b.clicked.connect(lambda _=False, k=key: self.pick_tool(k))
            self.tool_group.addButton(b)
            self.tool_buttons[key] = b
            self.toolbar.addWidget(b)
            a = QAction(self)
            a.setShortcut(QKeySequence(sc))
            a.setShortcutContext(Qt.WidgetWithChildrenShortcut)
            a.triggered.connect(lambda _=False, k=key: self.pick_tool(k))
            self.addAction(a)
        self.tool_buttons["select"].setChecked(True)
        self.radius_spin = QDoubleSpinBox()
        self.radius_spin.setRange(0, 200)
        self.radius_spin.setValue(3)
        self.radius_spin.setPrefix("r ")
        self.radius_spin.setSuffix(" mm")
        self.radius_spin.setToolTip("Corner radius of the next rounded rectangle")
        self.sides_spin = QSpinBox()
        self.sides_spin.setRange(3, 64)
        self.sides_spin.setValue(6)
        self.sides_spin.setSuffix(" sides")
        self.sides_spin.setToolTip("Corners of the next polygon")
        for w in (self.radius_spin, self.sides_spin):
            w.setVisible(False)
            self.toolbar.addWidget(w)
        self.toolbar.addSpacing(12)
        self.toolbar.addWidget(self.undo_btn)
        self.toolbar.addWidget(self.redo_btn)
        self.toolbar.addStretch(1)
        self.zoom_label = QLabel("")
        self.zoom_label.setStyleSheet(f"color: {theme.TEXT_3}")
        self.toolbar.addWidget(self.zoom_label)
        self.fit_btn = QPushButton("Fit")
        self.fit_btn.setToolTip("Show the whole bed (F). Wheel zooms about the mouse; drag "
                                "with the middle button, or hold Space and drag, to pan.")
        self.fit_btn.clicked.connect(self.view.fit)
        self.toolbar.addWidget(self.fit_btn)
        self.view.part_double_clicked.connect(self.edit_lines)
        self.view.zoom_changed.connect(
            lambda z: self.zoom_label.setText(f"{z / self.view.fit_zoom() * 100:.0f} %"))
        left = QVBoxLayout()
        left.setContentsMargins(0, 0, 0, 0)
        left.addLayout(self.toolbar)
        left.addWidget(self.view, 1)
        h = QHBoxLayout(self)
        h.setContentsMargins(6, 6, 6, 6)
        h.addLayout(left, 1)
        h.addWidget(right)

        # Arrow keys jog the head (Shift = 10x the step), collected into one
        # move; on this page only (WidgetWithChildren), never the mill's.
        for key, dx, dy in (("Left", -1, 0), ("Right", 1, 0), ("Up", 0, -1), ("Down", 0, 1)):
            for mod, k in (("", 1), ("Shift+", 10)):
                a = QAction(self)
                a.setShortcut(QKeySequence(mod + key))
                a.setShortcutContext(Qt.WidgetWithChildrenShortcut)
                a.triggered.connect(lambda _=False, dx=dx * k, dy=dy * k: self.jog(dx, dy))
                self.addAction(a)
        for key, fn in ((QKeySequence.Delete, self.delete), (QKeySequence("Ctrl+R"), self.rotate),
                        (QKeySequence("F"), self.view.fit),
                        (QKeySequence("Shift+H"), lambda: self.mirror("h")),
                        (QKeySequence("Shift+V"), lambda: self.mirror("v")),
                        (QKeySequence("T"), lambda: self.add_text())):
            a = QAction(self)
            a.setShortcut(key)
            a.setShortcutContext(Qt.WidgetWithChildrenShortcut)
            a.triggered.connect(fn)
            self.addAction(a)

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
        self.add_files(files)

    def add_files(self, files):
        self.remember()
        errors, new, kept = [], [], []
        for fn in files:
            try:
                if Path(fn).suffix.lower() == ".gcc":
                    kept.extend(load_gcc_parts(Path(fn)))  # keep their bed positions
                else:
                    new.append(load_part(Path(fn)))
            except Exception as e:  # noqa: BLE001 - show any import problem to the user
                errors.append(f"{Path(fn).name}: {e}")
        for p in kept:
            self._add_item(p)
        self.add_parts(new, remember=False)
        if kept and not new:
            self.scene.clearSelection()
            self.items[-1].setSelected(True)
        if errors:
            self.show_notes("Could not import:\n" + "\n".join(errors), warn=True)
        self.check()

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

    def add_board_stencil(self):
        """The loaded board's paste stencil, ready for mylar."""
        from gerber2rml.engine.gcc_spirit.board import stencil_part
        from gerber2rml.engine.stencil import StencilError
        got = self.board()
        if not got:
            self.show_notes("Open a KiCad Gerber folder first (File → Open): the stencil is "
                            "made from its paste and Edge.Cuts layers.", warn=True)
            return None
        folder, name = got
        try:
            part, notes = stencil_part(folder, name=f"{name} stencil" if name else None)
        except (StencilError, ValueError, OSError) as e:
            self.show_notes(str(e), warn=True)
            return None
        if materials.STENCIL_MATERIAL in self.mats:
            self.material.setCurrentText(materials.STENCIL_MATERIAL)
        self.free.setChecked(True)
        self.add_parts([part])
        self.show_notes("\n".join(notes), warn=len(notes) > 1)
        return part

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
        enabled = len(sel) == 1
        for w in (self.sx, self.sy, self.mode, self.sw, self.sh, self.sang, self.lock):
            w.setEnabled(enabled)
        self.rot_btn.setEnabled(bool(sel))
        self.mirror_h_btn.setEnabled(bool(sel))
        self.mirror_v_btn.setEnabled(bool(sel))
        self.handles.attach(sel[0] if enabled and self.view.tool is None else None)
        self.shape_btn.setEnabled(enabled and bool(sel[0].part.params))
        self.lines_btn.setEnabled(enabled)
        if not enabled:
            self.sel_name.setText(f"{len(sel)} selected" if sel else "– (click a part)")
            self.sel_size.setText("")
            return
        it = sel[0]
        self._syncing = True
        self.sel_name.setText(it.part.name)
        w, h = it.part.size()
        self.sel_size.setText(self.part_summary(it.part))
        self.sx.setValue(it.part.x)
        self.sy.setValue(it.part.y)
        self.sw.setValue(w)
        self.sh.setValue(h)
        ang = it.part.rot % 360
        self.sang.setValue(ang - 360 if ang > 180 else ang)
        self.mode.setCurrentIndex(MODES.index(it.part.mode))
        self._syncing = False

    def part_summary(self, part) -> str:
        """One line under the part's name: what it is."""
        bits = []
        if part.params:
            bits.append(shapes.describe(part.params))
        if part.sx < 0 or part.sy < 0:
            bits.append("mirrored")
        n_open = shapes.open_paths(part.raw)
        if n_open:
            bits.append(f"{n_open} open line(s): cut or score only")
        return ", ".join(bits)

    def on_size_edit(self, which):
        if self._syncing:
            return
        sel = self.selected()
        if len(sel) != 1:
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
        it.part.set_raw(shapes.shape_raw(got))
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
        n = len(tool.lines)
        if n or tool.node is not None:
            what = f"{n} line piece(s)" if n else "a corner"
            self.show_notes(f"Picked {what} of {tool.item.part.name}: Delete removes "
                            f"{'them' if n else 'it'}, Shift+Delete the whole path. Esc: done.")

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
        part.params = None                  # no longer the shape it was drawn as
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
        if hasattr(self, "undo_btn") and shiboken_valid(self.undo_btn):
            self.undo_btn.setEnabled(self.undo.can_undo())
            self.redo_btn.setEnabled(self.undo.can_redo())

    def begin_drag(self):
        self._drag_before = self.snapshot()

    def end_drag(self):
        before, self._drag_before = self._drag_before, None
        if before is not None and before != self.snapshot():
            self.undo.push(before)

    # ---------- checks ----------
    def problems(self) -> list[str]:
        out = []
        sw, sh = self.sheet_w.value(), self.sheet_h.value()
        rects = []
        m = self.free_margin()
        for it in self.items:
            w, h = it.part.size()
            x, y = it.part.x - m, it.part.y - m
            w, h = w + 2 * m, h + 2 * m
            if x < -0.01 or y < -0.01:
                out.append(f"{it.part.name}: the cut-free border runs off the sheet edge")
            if x < RULER_X - 0.01 or y < RULER_Y - 0.01:
                out.append(f"{it.part.name} is over the laser's ruler "
                           f"(keep X ≥ {RULER_X:g}, Y ≥ {RULER_Y:g} mm)")
            if x + w > sw + 0.01 or y + h > sh + 0.01:
                out.append(f"{it.part.name} sticks out of the sheet")
            rects.append((it.part.name, x, y, x + w, y + h))
        for i, a in enumerate(rects):
            for b in rects[i + 1:]:
                if a[1] < b[3] - 0.01 and b[1] < a[3] - 0.01 and a[2] < b[4] - 0.01 \
                        and b[2] < a[4] - 0.01:
                    out.append(f"{a[0]} overlaps {b[0]}")
        box = self.engrave_area()
        if box:
            # the laser sweeps the whole bitmap: engravings far apart take as
            # long as one the size of the box round them
            drawn = sum(it.part.size()[0] * it.part.size()[1] for it in self.items
                        if ENGRAVE in it.part.local())
            bw, bh = box[2] - box[0], box[3] - box[1]
            if bw * bh > 4 * drawn + 100:
                out.append(f"the engraving sweeps {bw:.0f} × {bh:.0f} mm: engravings far "
                           f"apart take as long as one that big. Put them together, or "
                           f"engrave them one at a time.")
        return out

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
        from gerber2rml.engine.stencil import paste_layer_path
        try:
            if not (paste_layer_path(folder, "bottom") or paste_layer_path(folder, "top")):
                return None
        except OSError:
            return None
        for old in [it for it in self.items if it.part.tag == "auto-stencil"]:
            self.scene.removeItem(old)
            self.items.remove(old)
        part = self.add_board_stencil()
        if part is not None:
            part.tag = "auto-stencil"
        return part

    def refresh_status(self):
        self.node, self.node_note = self.find_node()
        probs = self.problems()
        msg = self.node_note
        if not self.items:
            msg += "\nAdd parts, or Board stencil, to start."
        if probs:
            msg += "\n⚠ " + "\n⚠ ".join(probs[:5])
        self.status.setText(msg)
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
        for op in ("cut", "score", ENGRAVE):
            s = m.get(op) or (DEFAULT_ENGRAVE if op == ENGRAVE else m["cut"])
            pw, sp, ppi = self.spins[op]
            pw.setValue(s["power"]); sp.setValue(s["speed"]); ppi.setValue(int(s["ppi"]))
        self.kerf.setValue(float(m.get("kerf", 0.0)))
        self.spread.setChecked(bool(m.get("spread", m.get("spread_heat", False))))
        self._syncing = False
        self.verified.setText("✔ tested settings" if m.get("verified") else
                              "⚠ untested guess: try on a scrap first")
        self.verified.setStyleSheet(f"color: {theme.VERIFIED if m.get('verified') else theme.CAUTION}")
        self.verified.setToolTip(
            "Tested settings are for cutting and scoring." + (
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
            self.verified.setText("✎ edited (not saved)")
            self.verified.setStyleSheet(f"color: {theme.TEXT_3}")

    def settings(self) -> dict[str, PenSetting]:
        return {op: PenSetting(pw.value(), sp.value(), ppi.value())
                for op, (pw, sp, ppi) in self.spins.items()}

    def save_material(self):
        name, ok = QInputDialog.getText(self, "Save material", "Name (e.g. acrylic-4mm):",
                                        text=self.material.currentText())
        if not ok or not name.strip():
            return
        tested = dialogs.confirm(self, "Mark as tested?",
                                 "Have these settings cut well on this laser? Tested presets "
                                 "are shown with a tick.", "Yes, tested")
        s = self.settings()
        preset = {"verified": tested, "kerf": self.kerf.value(), "spread": self.spread.isChecked()}
        for op in ("cut", "score", ENGRAVE):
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
        text += f"material: {self.material.currentText()}\n"
        if "engraving" in what:
            e = s[ENGRAVE]
            box = self.engrave_area()
            text += f"engrave: power {e.power:g} %, speed {e.speed:g} %, {e.ppi} ppi"
            if box:
                text += f", sweeps {box[2] - box[0]:.0f} × {box[3] - box[1]:.0f} mm"
            text += "\n"
        if "cuts" in what:
            for op in ("score", "cut"):
                if op in ops:
                    text += (f"{op}: power {s[op].power:g} %, speed {s[op].speed:g} %, "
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
                 "Before you click Yes: material in, focused, exhaust on, lid closed.")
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
