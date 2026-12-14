"""Small forms for the CO2 page: a shape's numbers, a part's size, a grid of
copies. Each is one function that returns the answer, or None for Cancel,
so a test can stand in for it with a lambda."""
from __future__ import annotations

from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout, QLabel,
    QSpinBox, QVBoxLayout,
)

from gerber2rml.engine.gcc_spirit import shapes


def _spin(value, lo, hi, suffix=" mm", decimals=2, step=1.0):
    s = QDoubleSpinBox()
    s.setRange(lo, hi)
    s.setDecimals(decimals)
    s.setSingleStep(step)
    s.setSuffix(suffix)
    s.setValue(value)
    return s


def _form(parent, title, intro=""):
    d = QDialog(parent)
    d.setWindowTitle(title)
    v = QVBoxLayout(d)
    if intro:
        lab = QLabel(intro)
        lab.setWordWrap(True)
        v.addWidget(lab)
    f = QFormLayout()
    v.addLayout(f)
    bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
    bb.accepted.connect(d.accept)
    bb.rejected.connect(d.reject)
    v.addWidget(bb)
    return d, f


def ask_shape(parent, params: dict) -> dict | None:
    """The numbers of a drawn shape (size, corner radius, sides)."""
    kind = params["kind"]
    label, keys = shapes.KINDS[kind]
    d, f = _form(parent, label, "Type the size; the shape can be changed again later "
                                "(select it, Edit shape…).")
    fields = {}
    if "w" in keys:
        fields["w"] = _spin(float(params.get("w", 20)), 0.1, 740)
        fields["h"] = _spin(float(params.get("h", 20)), 0.1, 460)
        f.addRow("Width", fields["w"])
        f.addRow("Height", fields["h"])
    if "r" in keys:
        fields["r"] = _spin(float(params.get("r", 3)), 0, 230)
        f.addRow("Corner radius", fields["r"])
    if "sides" in keys:
        s = QSpinBox()
        s.setRange(3, 64)
        s.setValue(int(params.get("sides", 6)))
        fields["sides"] = s
        f.addRow("Sides", s)
    if d.exec() != QDialog.Accepted:
        return None
    out = dict(params)
    for k, w in fields.items():
        out[k] = w.value()
    return out


def ask_grid(parent) -> tuple[int, int, float, float] | None:
    """(columns, rows, x spacing, y spacing) for Grid copy."""
    d, f = _form(parent, "Grid copy", "Copies of the selected parts in columns and rows. "
                                      "Spacing is the gap between copies.")
    cols, rows = QSpinBox(), QSpinBox()
    for s, v in ((cols, 3), (rows, 2)):
        s.setRange(1, 50)
        s.setValue(v)
    gx, gy = _spin(3, 0, 200), _spin(3, 0, 200)
    f.addRow("Columns", cols)
    f.addRow("Rows", rows)
    f.addRow("Gap across", gx)
    f.addRow("Gap down", gy)
    if d.exec() != QDialog.Accepted:
        return None
    return cols.value(), rows.value(), gx.value(), gy.value()


def ask_number(parent, title, label, value, lo, hi, suffix=" mm", decimals=2):
    d, f = _form(parent, title)
    s = _spin(value, lo, hi, suffix, decimals)
    f.addRow(label, s)
    if d.exec() != QDialog.Accepted:
        return None
    return s.value()


def ask_test_grid(parent, op_names) -> dict | None:
    """The power and speed steps of a test grid for a new material."""
    d, f = _form(parent, "Power / speed test grid",
                 "Squares cut (or scored) at stepped power (down) and speed (across), "
                 "each labelled. Cut it on a scrap of the new material and pick the "
                 "best square.")
    op = QComboBox()
    op.addItems(op_names)
    p0, p1 = _spin(20, 1, 100, " %", 1), _spin(100, 1, 100, " %", 1)
    s0, s1 = _spin(0.5, 0.1, 100, " %", 1), _spin(5, 0.1, 100, " %", 1)
    rows, cols = QSpinBox(), QSpinBox()
    rows.setRange(1, 7)
    rows.setValue(3)
    cols.setRange(1, 7)
    cols.setValue(4)
    size = _spin(10, 3, 50)
    labels = QCheckBox("Label each square (scored text)")
    labels.setChecked(True)
    for text, w in (("Lines", op), ("Power from", p0), ("Power to", p1), ("Power steps", rows),
                    ("Speed from", s0), ("Speed to", s1), ("Speed steps", cols),
                    ("Square", size), ("", labels)):
        f.addRow(text, w)
    if d.exec() != QDialog.Accepted:
        return None
    return {"op": op.currentText(), "power": (p0.value(), p1.value(), rows.value()),
            "speed": (s0.value(), s1.value(), cols.value()), "size": size.value(),
            "labels": labels.isChecked()}


def ask_image(parent, w_mm: float, h_mm: float) -> dict | None:
    """Width (height follows), threshold or dither for an engraved picture."""
    d, f = _form(parent, "Engrave a picture",
                 "Dark parts are engraved. Dither turns greys into dots; without it, "
                 "everything darker than the threshold is engraved solid.")
    w = _spin(w_mm, 1, 700)
    hl = QLabel("")
    ratio = h_mm / w_mm if w_mm else 1.0
    w.valueChanged.connect(lambda v: hl.setText(f"{v * ratio:.1f} mm"))
    hl.setText(f"{w_mm * ratio:.1f} mm")
    dith = QCheckBox("Dither (shades as dots)")
    thr = QSpinBox()
    thr.setRange(1, 254)
    thr.setValue(128)
    inv = QCheckBox("Invert (engrave the light parts)")
    f.addRow("Width", w)
    f.addRow("Height", hl)
    f.addRow("Threshold (0-255)", thr)
    f.addRow("", dith)
    f.addRow("", inv)
    if d.exec() != QDialog.Accepted:
        return None
    return {"w": w.value(), "threshold": thr.value(), "dither": dith.isChecked(),
            "invert": inv.isChecked()}


def ask_holes(parent, names) -> dict | None:
    """A hole or cut-out from the library, once, in a grid or on a circle."""
    d, f = _form(parent, "Holes and cut-outs",
                 "Screw holes, sockets and switches at their usual sizes (clearance included). "
                 "One, a grid of them, or a ring.")
    kind = QComboBox()
    kind.addItems(names)
    pattern = QComboBox()
    pattern.addItems(["One", "Grid", "Ring"])
    cols, rows, n = QSpinBox(), QSpinBox(), QSpinBox()
    for s, v in ((cols, 2), (rows, 2), (n, 6)):
        s.setRange(1, 50)
        s.setValue(v)
    dx, dy, rad = _spin(20, 1, 700), _spin(20, 1, 700), _spin(20, 1, 350)
    for text, w in (("Hole", kind), ("Pattern", pattern), ("Columns", cols), ("Rows", rows),
                    ("Across (centre to centre)", dx), ("Down (centre to centre)", dy),
                    ("How many on the ring", n), ("Ring radius", rad)):
        f.addRow(text, w)

    def show(*_):
        p = pattern.currentIndex()
        for w, on in ((cols, p == 1), (rows, p == 1), (dx, p == 1), (dy, p == 1),
                      (n, p == 2), (rad, p == 2)):
            w.setEnabled(on)
    pattern.currentIndexChanged.connect(show)
    show()
    if d.exec() != QDialog.Accepted:
        return None
    return {"name": kind.currentText(), "pattern": ["one", "grid", "ring"][pattern.currentIndex()],
            "cols": cols.value(), "rows": rows.value(), "dx": dx.value(), "dy": dy.value(),
            "n": n.value(), "radius": rad.value()}


def ask_unitless(parent, name: str) -> str | None:
    """"mm" or "inches" for a DXF that does not say its units (None: cancel)."""
    from PySide6.QtWidgets import QPushButton
    d = QDialog(parent)
    d.setWindowTitle("Which units?")
    v = QVBoxLayout(d)
    lab = QLabel(f"{name} does not say what its units are. Was it drawn in millimetres or "
                 "in inches? The answer is remembered for the next drawing without units "
                 "(a part's size can still be fixed with ×25.4 / ÷25.4 in its panel).")
    lab.setWordWrap(True)
    v.addWidget(lab)
    got = {}
    bb = QDialogButtonBox()
    for text, val in (("Millimetres", "mm"), ("Inches", "inches")):
        b = QPushButton(text)
        b.clicked.connect(lambda _=False, val=val: (got.setdefault("u", val), d.accept()))
        bb.addButton(b, QDialogButtonBox.AcceptRole)
    bb.addButton(QDialogButtonBox.Cancel)
    bb.rejected.connect(d.reject)
    v.addWidget(bb)
    if d.exec() != QDialog.Accepted:
        return None
    return got.get("u")
