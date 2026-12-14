"""Drawn shapes and line editing for the CO2 page (engine/gcc_spirit/shapes.py)."""
import math

import pytest

from gerber2rml.engine.gcc_spirit import shapes
from gerber2rml.engine.gcc_spirit.geometry import bbox


def box(pls):
    x0, y0, x1, y1 = bbox(pls)
    return round(x0, 6), round(y0, 6), round(x1, 6), round(y1, 6)


@pytest.mark.parametrize("params", [
    {"kind": "rect", "w": 40, "h": 20},
    {"kind": "rounded", "w": 40, "h": 20, "r": 5},
    {"kind": "ellipse", "w": 30, "h": 30},
    {"kind": "polygon", "w": 25, "h": 25, "sides": 6},
    {"kind": "slot", "w": 40, "h": 8},
])
def test_closed_shapes_fill_their_box(params):
    (pl,) = shapes.make(params)
    assert shapes.is_closed(pl)
    assert box([pl]) == (0, 0, params["w"], params["h"])


def test_circle_is_round_enough():
    (pl,) = shapes.make({"kind": "ellipse", "w": 100, "h": 100})
    for x, y in pl:
        assert abs(math.hypot(x - 50, y - 50) - 50) < 1e-6
    # the middle of each piece strays less than the chord tolerance
    for a, b in zip(pl, pl[1:]):
        mid = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
        assert 50 - math.hypot(mid[0] - 50, mid[1] - 50) < shapes.CHORD_MM + 1e-9


def test_rounded_corner_radius_is_capped():
    (pl,) = shapes.make({"kind": "rounded", "w": 10, "h": 4, "r": 50})
    assert box([pl]) == (0, 0, 10, 4)
    (sl,) = shapes.make({"kind": "slot", "w": 10, "h": 4})
    assert len(pl) == len(sl)


def test_line_is_open_and_moved_to_the_corner():
    (pl,) = shapes.make({"kind": "line", "points": [(5, 5), (25, 5), (25, 15)]})
    assert pl == [(0, 0), (20, 0), (20, 10)] and not shapes.is_closed(pl)
    with pytest.raises(ValueError):
        shapes.make({"kind": "line", "points": [(1, 1)]})


def test_resized_keeps_the_recipe():
    p = shapes.resized({"kind": "rounded", "w": 10, "h": 10, "r": 2}, 30, 20)
    assert p == {"kind": "rounded", "w": 30, "h": 20, "r": 2}
    q = shapes.resized({"kind": "line", "points": [(0, 0), (10, 5)]}, 20, 20)
    assert shapes.make(q)[0][-1] == (20, 20)
    assert "Rounded rectangle 30 × 20 mm, r 2" == shapes.describe(p)


# ------------------------------------------------------------ editing
def square():
    return shapes.rect(10, 10)          # (0,0) (10,0) (10,10) (0,10) (0,0)


def test_deleting_one_side_of_a_square_leaves_one_open_path():
    (path,) = shapes.delete_segments(square(), {1})       # the right side
    assert path == [(10, 10), (0, 10), (0, 0), (10, 0)]
    assert not shapes.is_closed(path)


def test_deleting_two_opposite_sides_leaves_two_lines():
    pieces = shapes.delete_segments(square(), {0, 2})
    assert sorted(map(sorted, pieces)) == [[(0, 0), (0, 10)], [(10, 0), (10, 10)]]


def test_deleting_from_an_open_path_splits_it():
    pl = [(0, 0), (1, 0), (2, 0), (3, 0)]
    assert shapes.delete_segments(pl, {1}) == [[(0, 0), (1, 0)], [(2, 0), (3, 0)]]
    assert shapes.delete_segments(pl, {0}) == [[(1, 0), (2, 0), (3, 0)]]
    assert shapes.delete_segments(pl, {0, 1, 2}) == []


def test_delete_and_move_nodes():
    (tri,) = shapes.delete_node(square(), 2)              # corner (10, 10) goes
    assert tri == [(0, 0), (10, 0), (0, 10), (0, 0)] and shapes.is_closed(tri)
    (line,) = shapes.delete_node([(0, 0), (5, 0), (9, 0)], 0)
    assert line == [(5, 0), (9, 0)]
    moved = shapes.move_node(square(), 0, (-1, -1))
    assert moved[0] == moved[-1] == (-1, -1)


def test_nearest_segment_and_node():
    lines = {"#ff0000": [square()], "#0000ff": [[(20, 0), (30, 0)]]}
    assert shapes.nearest_segment(lines, (10.2, 5), 0.5) == ("#ff0000", 0, 1)
    assert shapes.nearest_segment(lines, (25, 0.3), 0.5) == ("#0000ff", 0, 0)
    assert shapes.nearest_segment(lines, (5, 5), 0.5) is None
    assert shapes.nearest_node(lines, (9.9, 9.8), 0.5) == ("#ff0000", 0, 2)


def test_a_straight_run_is_picked_whole():
    side = [(0, 0), (5, 0), (10, 0), (10, 10), (0, 10), (0, 0)]
    assert shapes.run_of(side, 0) == [0, 1]
    assert shapes.run_of(side, 2) == [2]
    (circle,) = shapes.make({"kind": "ellipse", "w": 10, "h": 10})
    assert shapes.run_of(circle, 3) == [3]


def test_raw_level_edits_leave_the_original_alone():
    raw = {"#ff0000": [square(), shapes.rect(3, 3)]}
    out = shapes.delete_lines(raw, [("#ff0000", 0, 3)])
    assert len(raw["#ff0000"][0]) == 5                    # untouched
    assert shapes.open_paths(out) == 1 and shapes.open_paths(raw) == 0
    assert shapes.delete_paths(raw, [("#ff0000", 1, 0)]) == {"#ff0000": [square()]}
    assert shapes.delete_paths(raw, [("#ff0000", 0, 0), ("#ff0000", 1, 0)]) == {}
    moved = shapes.set_node(raw, ("#ff0000", 1, 2), (4, 4))
    assert moved["#ff0000"][1][2] == (4, 4) and raw["#ff0000"][1][2] == (3, 3)
    (tri,) = shapes.delete_nodes(raw, [("#ff0000", 0, 2)])["#ff0000"][:1]
    assert len(tri) == 4


# ------------------------------------------------------------ booleans, offset
def _area(rings):
    from shapely.geometry import Polygon
    from gerber2rml.engine.gcc_spirit import raster
    return sum(p.area for p in raster.fill_polygons(rings))


def test_booleans():
    a = [shapes.rect(10, 10)]
    b = [[(x + 5, y) for x, y in shapes.rect(10, 10)]]
    assert _area(shapes.boolean([a, b], "union")) == pytest.approx(150)
    assert _area(shapes.boolean([a, b], "difference")) == pytest.approx(50)
    assert _area(shapes.boolean([a, b], "intersection")) == pytest.approx(50)
    hole = [[(x + 3, y + 3) for x, y in shapes.rect(4, 4)]]
    ring = shapes.boolean([a, hole], "difference")
    assert len(ring) == 2 and _area(ring) == pytest.approx(84)
    assert shapes.boolean([[[(0, 0), (1, 1)]]], "union") == []      # open lines: no shape


def test_offset_out_and_in_and_round_a_line():
    out = shapes.offset([shapes.rect(10, 10)], 1, round_corners=False)
    assert _area(out) == pytest.approx(144)
    inn = shapes.offset([shapes.rect(10, 10)], -1)
    assert _area(inn) == pytest.approx(64)
    slot = shapes.offset([[(0, 0), (10, 0)]], 1)
    assert _area(slot) == pytest.approx(20 + math.pi, rel=1e-3)
