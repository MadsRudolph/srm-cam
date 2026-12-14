"""The shared drawing canvas (gerber2rml/gui2/vcanvas)."""
import pytest
from PySide6.QtWidgets import QApplication

from gerber2rml.gui2.vcanvas import fields


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


@pytest.mark.parametrize("text, cur, want", [
    ("40/2", 0, 20), ("+5", 10, 15), ("-5", 10, 5), ("*2", 7, 14), ("/4", 8, 2),
    ("12.5 mm", 0, 12.5), ("3,5", 0, 3.5), ("2x3", 0, 6), ("(1+2)*3", 0, 9), ("45°", 0, 45),
    ("0-5", 10, -5),
])
def test_sums(text, cur, want):
    assert fields.eval_expr(text, cur) == pytest.approx(want)


@pytest.mark.parametrize("text", ["", "abc", "__import__('os')", "1/0", "2**8", "1+"])
def test_not_sums(text):
    assert fields.eval_expr(text, 1) is None


def test_expr_spin_takes_a_sum(app):
    s = fields.ExprSpin()
    s.setRange(0, 1000)
    s.setSuffix(" mm")
    s.setValue(10)
    s.lineEdit().setText("+5")
    s.interpretText()
    assert s.value() == 15
    s.lineEdit().setText("100/4 mm")
    s.interpretText()
    assert s.value() == 25


def test_plus_twice_adds_twice(app):
    s = fields.ExprSpin()
    s.setRange(0, 1000)
    s.setValue(10)
    for want in (15, 20):
        s.lineEdit().setText("+5")
        s.interpretText()
        s.editingFinished.emit()
        assert s.value() == want


# ------------------------------------------------------------ handles' sums
from gerber2rml.gui2.vcanvas import handles  # noqa: E402


def test_resize_box_corner_edge_keep_and_centre():
    box = (10, 10, 20, 10)
    assert handles.resize_box(box, "se", 5, 5) == (10, 10, 25, 15)
    assert handles.resize_box(box, "nw", 5, 5) == (15, 15, 15, 5)
    assert handles.resize_box(box, "e", 10, 99) == (10, 10, 30, 10)
    assert handles.resize_box(box, "se", 20, 0, keep=True) == (10, 10, 40, 20)
    assert handles.resize_box(box, "e", 5, 0, centre=True) == (5, 10, 30, 10)
    x, y, w, h = handles.resize_box(box, "w", 100, 0)
    assert w == handles.MIN_MM and x + w == 30


def test_turn_angle_clockwise_and_snapped():
    assert handles.turn_angle((0, 0), (10, 0), (0, 10)) == 90        # y down: clockwise
    assert handles.turn_angle((0, 0), (10, 0), (10, 2.5), snap=True) == 15


# ------------------------------------------------------------ snapping, aligning
from gerber2rml.gui2.vcanvas import snap  # noqa: E402


def test_snap_box_to_edges_and_centres():
    others = [(100, 100, 50, 20)]
    x, y, g = snap.snap_box((151.5, 300, 10, 10), others, 2)     # left edge to their right
    assert (x, y) == (150, 300) and g == [("x", 150)]
    x, y, g = snap.snap_box((119, 104, 10, 10), others, 2)      # centres line up
    assert (x, y) == (120, 105) and ("x", 125) in g and ("y", 110) in g
    x, y, g = snap.snap_box((300, 300, 10, 10), others, 2)
    assert (x, y, g) == (300, 300, [])


def test_align_and_distribute():
    boxes = [(0, 0, 10, 10), (30, 5, 20, 10), (100, 50, 10, 30)]
    assert [p[0] for p in snap.align(boxes, "left")] == [0, 0, 0]
    assert [p[0] for p in snap.align(boxes, "right")] == [100, 90, 100]
    assert [p[1] for p in snap.align(boxes, "middle")] == [35, 35, 25]
    assert snap.align(boxes, "left", to=(5, 0, 600, 400))[0] == (5, 0)
    xs = [p[0] for p in snap.distribute(boxes, "x")]
    # gaps equal: 0..10, gap, then 20 wide, gap, then 100..110
    assert xs[0] == 0 and xs[2] == 100 and abs((xs[1] - 10) - (100 - xs[1] - 20)) < 1e-9
