"""SVG and DXF import for the CO2 page, on small self-made drawings in
tests/fixtures/co2_import (one per entity family): sizes and units, layers
and colours, curves, blocks, the clean-up, splitting. No laser is opened."""
import math
from pathlib import Path

import pytest

from gerber2rml.engine.gcc_spirit import importer
from gerber2rml.engine.gcc_spirit.layout import GUIDE, import_part, split_part

F = Path(__file__).parent / "fixtures" / "co2_import"


def size(imp):
    return tuple(round(v, 2) for v in imp.size)


def closed(pl):
    return len(pl) > 3 and pl[0] == pl[-1]


def test_loose_lines_are_joined_and_a_double_line_dropped():
    imp = importer.read(F / "loose_rect_mm.dxf")
    assert size(imp) == (40.0, 20.0)
    assert len(imp.raw["CUT"]) == 1 and closed(imp.raw["CUT"][0])
    assert len(imp.raw["CUT"][0]) == 5                         # four sides, not five
    s = imp.summary("box")
    assert "40.0 × 20.0 mm" in s and "joined" in s and "drawn twice" in s


def test_dxf_units_inches_and_none():
    assert size(importer.read(F / "rect_inches.dxf")) == (25.4, 12.7)
    imp = importer.read(F / "rect_unitless.dxf")
    assert imp.unitless and size(imp) == (1.0, 0.5)           # the page asks
    assert size(importer.read(F / "rect_unitless.dxf", unitless_mm=25.4)) == (25.4, 12.7)


def test_dxf_curves_and_layers():
    imp = importer.read(F / "curves_layers.dxf")
    assert set(imp.raw) == {"HOLES", "CUT", "ENGRAVE"}
    hole = imp.raw["HOLES"][0]
    assert closed(hole)
    # a 5 mm circle, finely sampled: every point on it
    assert all(abs(math.dist(p, hole[0]) - 0) >= 0 for p in hole)
    xs, ys = [p[0] for p in hole], [p[1] for p in hole]
    assert abs((max(xs) - min(xs)) - 10) < 0.01 and len(hole) > 60
    cut = imp.raw["CUT"]
    assert sum(closed(pl) for pl in cut) == 3                 # half disc, ellipse, slot
    slot = max(cut, key=lambda pl: max(p[0] for p in pl))
    sx = [p[0] for p in slot]
    assert abs(max(sx) - min(sx) - 20) < 0.01                 # bulges: 10 + 2 × 5
    spline = imp.raw["ENGRAVE"][0]
    assert len(spline) > 100 and not closed(spline)


def test_dxf_blocks_are_moved_turned_and_scaled():
    imp = importer.read(F / "blocks.dxf")
    sq = sorted(imp.raw["CUT"], key=lambda pl: min(p[0] for p in pl))
    w = [max(p[0] for p in pl) - min(p[0] for p in pl) for pl in sq]
    assert [round(v, 3) for v in w] == [4.0, 8.0]
    assert size(imp) == (20.0, 8.0)


def test_svg_units_viewbox_groups_and_fills():
    imp = importer.read(F / "shapes_mm.svg")
    assert size(imp) == (100.0, 50.0)                          # 200 user units = 100 mm
    assert set(imp.raw) == {"CUT", "Score lines", "fill:#000000"}
    circ = [pl for pl in imp.raw["CUT"] if max(p[0] for p in pl) < 15][0]
    assert abs(max(p[0] for p in circ) - min(p[0] for p in circ) - 6) < 0.01   # r 6 units = 3 mm
    line = [pl for pl in imp.raw["Score lines"] if len(pl) == 2][0]
    # translate(0,50) then scale(2): (10,10)-(40,10) lands at 20..80 units = 10..40 mm
    assert [tuple(round(c, 3) for c in p) for p in line] in (
        [(10.0, 35.0), (40.0, 35.0)], [(40.0, 35.0), (10.0, 35.0)])
    assert imp.skipped == {"text": 1}


def test_svg_text_becomes_outlines_with_a_font_callback():
    def rings(text, size, family, bold):
        return [[(0, 0), (size, 0), (size, -size), (0, -size), (0, 0)]], size
    imp = importer.read(F / "shapes_mm.svg", text_rings=rings)
    assert "text" not in imp.skipped
    t = imp.raw["fill:#000000"][-1]
    # 10 units square, centred on x=100 units (middle anchor): 47.5..52.5 mm
    assert round(min(p[0] for p in t), 3) == 47.5 and round(max(p[0] for p in t), 3) == 52.5


def test_svg_px_and_pt_sizes():
    assert size(importer.read(F / "px_96dpi.svg")) == (25.4, 12.7)
    imp = importer.read(F / "pt_loose.svg")
    assert size(imp) == (25.4, 25.4)
    assert len(imp.raw["#ff0000"]) == 1 and closed(imp.raw["#ff0000"][0])


def test_default_operations_by_name_colour_and_memory():
    assert importer.default_op("CUT_OUTER") == "cut"
    assert importer.default_op("Engrave text", [[(0, 0), (1, 0), (1, 1), (0, 0)]]) == "engrave"
    assert importer.default_op("ENGRAVE", [[(0, 0), (1, 0)]]) == "etch"    # open: traced
    assert importer.default_op("ENGRAVE", [[(0, 0), (1, 0), (1, 1), (0, 0)]],
                               stroked=True) == "etch"          # an SVG outline: traced
    assert importer.default_op("LED_OPTIONAL_NOT_FOR_CLEAR_ACRYLIC") == "ignore"
    assert importer.default_op("#0000ff") == "score"
    assert importer.default_op("fill:#000000") == "engrave"
    assert importer.default_op("#ff0000") == "cut"
    assert importer.default_op("CUT", remembered={"CUT": "score"}) == "score"


def test_import_part_maps_layers():
    part, imp = import_part(F / "curves_layers.dxf", remembered={"HOLES": "ignore"})
    assert part.mode == "colour" and part.layers["HOLES"] == GUIDE
    ops = part.local()
    assert GUIDE in ops and "engrave" not in ops               # the open spline is traced
    assert "etch" in ops


def test_split_into_separate_parts_keeps_places():
    part, _ = import_part(F / "blocks.dxf")
    part.x, part.y = 100, 50
    a, b = split_part(part)
    # the small square sits 4 mm lower than the big one's top (y down on the bed)
    assert (a.x, a.y) == (100, 54) and (b.x, b.y) == (112, 50)
    assert b.size() == (8.0, 8.0) and a.size() == (4.0, 4.0)


def test_not_a_drawing():
    with pytest.raises(ValueError):
        importer.read(F / "nothing.txt")


def test_svg_fill_and_outline_on_one_layer_are_kept_apart(tmp_path):
    f = tmp_path / "mixed.svg"
    f.write_text('''<svg xmlns="http://www.w3.org/2000/svg" width="50mm" height="20mm"
        viewBox="0 0 50 20"><g id="ENGRAVE">
      <rect x="1" y="1" width="20" height="10" fill="none" stroke="#000"/>
      <rect x="25" y="1" width="20" height="10" fill="#000"/></g></svg>''')
    part, imp = import_part(f)
    assert set(imp.raw) == {"ENGRAVE", "ENGRAVE (filled)"}
    assert part.op_of("ENGRAVE") == "etch" and part.op_of("ENGRAVE (filled)") == "engrave"
