"""Finger-jointed boxes, cut-outs and board helpers (engine/gcc_spirit/enclosure.py)."""
from pathlib import Path

import pytest
from shapely.geometry import LineString, Polygon, box

from gerber2rml.engine.gcc_spirit import enclosure as enc
from gerber2rml.engine.gcc_spirit import shapes
from gerber2rml.engine.gcc_spirit.geometry import bbox

T = 3.0


def panels(**k):
    return dict(enc.box_panels(100, 60, 40, T, finger=10, **k))


def test_finger_count_is_odd_and_close():
    for L in (30, 46, 100, 106):
        n = enc.finger_count(L, 10)
        assert n % 2 == 1 and n >= 3 and abs(L / n - 10) < 5


def test_panels_and_their_outer_sizes():
    p = panels()
    assert list(p) == ["bottom", "lid", "front", "back", "left", "right"]
    size = lambda name: tuple(round(v, 6) for v in (lambda b: (b[2] - b[0], b[3] - b[1]))(
        bbox(p[name])))
    assert size("bottom") == (106, 66) and size("front") == (106, 46) and size("left") == (66, 46)
    open_top = panels(lid=False)
    assert "lid" not in open_top
    # an open box's walls have a straight top edge
    front = Polygon(open_top["front"][0])
    assert front.intersection(LineString([(0, 0), (106, 0)])).length == pytest.approx(106)


def _edge_cover(poly, y0, y1, length):
    """How much of the strip y0..y1 along the edge the panel fills, per x."""
    return poly.intersection(box(-1, y0, length + 1, y1))


@pytest.mark.parametrize("fit", [0.0, 0.1])
def test_bottom_and_front_fingers_mesh(fit):
    p = dict(enc.box_panels(100, 60, 40, T, finger=10, fit=fit))
    W = 106
    bottom = Polygon(p["bottom"][0])
    front = Polygon(p["front"][0])
    # the bottom's front edge strip (y 63..66) and the front's bottom strip (y 43..46)
    b = _edge_cover(bottom, 66 - T, 66, W)
    f = _edge_cover(front, 46 - T, 46, W)
    assert b.intersection(f).area == pytest.approx(0, abs=1e-6)      # never both
    gap = W * T - b.area - f.area                                   # the play, all along
    n = enc.finger_count(W, 10)
    assert gap == pytest.approx((n - 1) * fit * T, abs=1e-6)


def test_walls_mesh_at_the_corners():
    p = panels()
    H = 46
    front = Polygon(p["front"][0])
    left = Polygon(p["left"][0])
    # front's left-edge strip against the left wall's right-edge strip (66 wide)
    f = front.intersection(box(0, -1, T, H + 1))
    lw = left.intersection(box(66 - T, -1, 66, H + 1))
    from shapely.affinity import translate
    lw = translate(lw, -(66 - T), 0)
    assert f.intersection(lw).area == pytest.approx(0, abs=1e-6)
    # with the bottom and lid owning the top and bottom corner cubes, the rest is filled
    assert f.area + lw.area == pytest.approx(T * (H - 2 * T), abs=1e-6)


def test_too_small_a_box():
    with pytest.raises(ValueError):
        enc.box_panels(5, 5, 5, 3, inner=False)


def test_hole_library_and_patterns():
    for name, prm in enc.HOLES.items():
        (pl,) = shapes.make(prm)
        assert shapes.is_closed(pl), name
    grid = enc.grid_positions(3, 2, 10, 5)
    assert grid == [(0, 0), (10, 0), (20, 0), (0, 5), (10, 5), (20, 5)]
    bc = enc.bolt_circle(4, 10)
    assert bc[0] == pytest.approx((0, -10)) and bc[1] == pytest.approx((10, 0))
    holes = enc.holes_at(enc.HOLES["M3 hole (3.4)"], [(0, 0), (20, 0)])
    x0, y0, x1, y1 = bbox(holes)
    assert (round(x0, 6), round(x1, 6)) == (-1.7, 21.7)


def test_tabs_fit_their_slots():
    edge = enc.tabbed_edge(60, T, n=2, tab=10)
    slots = enc.tab_slots(60, T, n=2, tab=10, fit=0.1)
    assert len(slots) == 2
    tabs = [Polygon([(a, 0), (a, -T), (b, -T), (b, 0)]) for a, b in ((10, 20), (40, 50))]
    for tab, sl in zip(tabs, slots):
        s = Polygon(sl)
        assert s.bounds[2] - s.bounds[0] == pytest.approx(10.1)
        assert abs(s.centroid.x - tab.centroid.x) < 1e-9
    assert edge[0] == (0, 0) and edge[-1] == (60, 0)
    t = enc.t_slot(T)
    assert t[0] == t[-1] and Polygon(t).is_valid


PRE = Path(__file__).parent.parent / "examples" / "preload_example"


@pytest.mark.skipif(not PRE.exists(), reason="example board not in this checkout")
def test_board_outline_and_mounting_holes():
    rings, holes = enc.board_outline_and_holes(PRE, min_hole=2.5)
    x0, y0, x1, y1 = bbox(rings)
    assert (round(x0, 6), round(y0, 6)) == (0, 0)
    for h in holes:
        hx0, hy0, hx1, hy1 = bbox([h])
        assert hx1 - hx0 >= 2.5 - 1e-6
        assert x0 - 1 <= hx0 and hx1 <= x1 + 1
    _, bigger = enc.board_outline_and_holes(PRE, min_hole=2.5, clearance=0.4)
    if holes:
        assert (bbox([bigger[0]])[2] - bbox([bigger[0]])[0]) == pytest.approx(
            bbox([holes[0]])[2] - bbox([holes[0]])[0] + 0.4, abs=0.01)


def test_board_without_outline(tmp_path):
    with pytest.raises(ValueError):
        enc.board_outline_and_holes(tmp_path)
