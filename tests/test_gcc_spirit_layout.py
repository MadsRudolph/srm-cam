"""Parts on the GCC Spirit's bed: ported from the gcc-spirit project's
tests/test_layout.py. The box panels and the ESP32 stencil drawing of the
original are made here (a synthetic panel) or read from the repository's own
KiCad fixture (tests/fixtures/stencil_wroom), so nothing outside the repo is
needed. No laser is opened."""
import math
from pathlib import Path

import pytest

from gerber2rml.engine.gcc_spirit import geometry
from gerber2rml.engine.gcc_spirit.board import stencil_part
from gerber2rml.engine.gcc_spirit.decode import decode, merge_steps
from gerber2rml.engine.gcc_spirit.job import PenSetting
from gerber2rml.engine.gcc_spirit.layout import Part, arrange, load_gcc_parts, make_job

WROOM = Path(__file__).parent / "fixtures" / "stencil_wroom"
S = {"cut": PenSetting(100, 1.1, 400), "score": PenSetting(20, 20, 400)}
S2 = {"cut": PenSetting(45, 5, 200), "score": PenSetting(8, 30, 200)}


def rect(x0, y0, x1, y1):
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)]


def panel(name="panel", w=80, h=234):
    """A panel with a 13 mm square hole 24 mm up from its bottom edge."""
    return Part(name, {"#ff0000": [rect(0, 0, w, h), rect(4, h - 30.5, 17, h - 17.5)]})


def stencil():
    p, _notes = stencil_part(WROOM)
    return p


def test_rotate_swaps_size():
    p = panel()
    assert tuple(round(v, 3) for v in p.size()) == (80, 234)
    p.rot = 90
    assert tuple(round(v, 3) for v in p.size()) == (234, 80)


def test_arrange_on_bed_and_job_in_bounds():
    parts = [panel(f"p{i}", 80 + 10 * i, 120 + 20 * i) for i in range(5)]
    assert arrange(parts, 740, 460, 3)
    d = decode(make_job(parts, S))
    assert max(m[2] for m in d.moves) <= 740 and max(m[3] for m in d.moves) <= 460
    assert min(m[2] for m in d.moves) >= 0 and min(m[3] for m in d.moves) >= 0


def test_gcc_roundtrip_keeps_positions(tmp_path):
    a = panel("a"); a.x, a.y = 300, 50
    b = panel("b"); b.x, b.y = 400, 50
    f = tmp_path / "j.gcc"
    f.write_bytes(make_job([a, b], S))
    parts = load_gcc_parts(f)
    assert len(parts) == 2
    assert [(round(p.x, 2), round(p.y, 2)) for p in parts] == [(300, 50), (400, 50)]
    assert sum(len(pls) for pls in parts[0].raw.values()) == 2   # outline + hole stay together


def test_kerf_grows_outline_and_shrinks_hole():
    pls = geometry.kerf_offset(panel().local()["cut"], 0.2)
    outline = max(pls, key=lambda pl: geometry.bbox([pl])[2] - geometry.bbox([pl])[0])
    hole = min(pls, key=lambda pl: geometry.bbox([pl])[2] - geometry.bbox([pl])[0])
    x0, y0, x1, y1 = geometry.bbox([outline])
    assert (round(x1 - x0, 3), round(y1 - y0, 3)) == (80.2, 234.2)
    assert round(x0, 3) == -0.1                      # corners stay sharp
    hx0, _, hx1, _ = geometry.bbox([hole])
    assert abs((hx1 - hx0) - 12.8) < 0.02


def test_kerf_zero_is_identity():
    pls = [rect(0, 0, 1, 1)]
    assert geometry.kerf_offset(pls, 0) is pls


def test_kerf_stencil_apertures_shrink_when_outline_is_only_marked():
    outline = rect(0, 0, 50, 40)
    aperture = rect(10, 10, 11, 12)
    alone = geometry.kerf_offset([aperture], 0.1)
    with_ctx = geometry.kerf_offset([aperture], 0.1, context=[outline])
    w = lambda pls: round(geometry.bbox(pls)[2] - geometry.bbox(pls)[0], 3)
    assert w(alone) == 1.1        # no context: treated as a part, grows
    assert w(with_ctx) == 0.9     # inside the marked outline: a hole, shrinks


def test_spread_heat_never_cuts_neighbours_back_to_back():
    sq = lambda x: rect(x, 0, x + 1, 1)
    row = [sq(i * 1.27) for i in range(10)]
    out = geometry.spread_heat(row)
    xs = [pl[0][0] for pl in out]
    assert sorted(xs) == sorted(pl[0][0] for pl in row)
    assert all(abs(a - b) > 1.3 for a, b in zip(xs, xs[1:]))


def test_cut_free_frame_is_last_and_does_not_change_hole_kerf():
    p = stencil()
    p.x, p.y = 20, 20
    w, h = p.size()
    plain = decode(make_job([p], S2, kerf=0.2))
    freed = decode(make_job([p], S2, kerf=0.2, free_margin=5))
    burn = lambda d: [m for m in d.moves if m[1]]
    extra = burn(freed)[len(burn(plain)):]
    assert burn(freed)[:len(burn(plain))] == burn(plain)       # stencil unchanged
    xs = [m[2] for m in extra]; ys = [m[3] for m in extra]
    assert (round(min(xs), 2), round(max(xs), 2)) == (15, round(20 + w + 5, 2))
    assert (round(min(ys), 2), round(max(ys), 2)) == (15, round(20 + h + 5, 2))


def test_burn_out_holes_leaves_no_closed_aperture():
    p = stencil()
    p.x, p.y = 20, 20
    w, _h = p.size()
    d = decode(make_job([p], S2, kerf=0.2, burn_holes=0.15))
    plain = decode(make_job([p], S2, kerf=0.2))

    def burned_length(moves):
        tot, prev = 0.0, None
        for _pen, down, x, y in moves:
            if down and prev:
                tot += math.dist((x, y), prev)
            prev = (x, y)
        return tot
    cut_pen = max(m[0] for m in d.moves if m[1])       # score first, cut last
    runs, cur = [], 0
    for m in merge_steps(d.moves):
        if m[1] and m[0] != cut_pen:
            continue
        if not m[1]:
            if cur:
                runs.append(cur)
            cur = 0
        else:
            cur += 1
    runs.append(cur)
    assert set(runs) == {1}                      # filled, not traced
    assert len(runs) > 47                        # several lines per aperture
    assert burned_length(d.moves) > burned_length(plain.moves)
    xs = [m[2] for m in d.moves if m[1] and m[0] == cut_pen]
    assert min(xs) > 20 and max(xs) < 20 + w


def test_hole_narrower_than_kerf_becomes_centre_slot():
    outline = rect(0, 0, 20, 20)
    tiny = rect(5, 5, 5.15, 5.6)
    (line,) = geometry.kerf_offset([tiny], 0.2, context=[outline])
    assert {round(x, 3) for x, _ in line} == {5.075}
    assert abs(abs(line[-1][1] - line[0][1]) - 0.45) < 0.01


def test_spread_heat_applies_to_stencil_apertures():
    p = stencil()

    def starts(job):
        d = decode(job)
        cut_pen = max(m[0] for m in d.moves if m[1])
        out, last_up, prev_down = [], None, False
        for pen, down, x, y in d.moves:
            if not down:
                last_up, prev_down = (round(x, 3), round(y, 3)), False
            else:
                if pen == cut_pen and not prev_down:
                    out.append(last_up)
                prev_down = True
        return out
    a = starts(make_job([p], S2, kerf=0.2))
    b = starts(make_job([p], S2, kerf=0.2, spread=True))
    assert sorted(a) == sorted(b) and a != b
    assert sum(1 for u, v in zip(b, b[1:]) if math.dist(u, v) < 1.5) == 0


def test_make_job_with_nothing_refuses():
    with pytest.raises(ValueError, match="nothing to cut"):
        make_job([], S)


# ------------------------------------------------------------ scale, turn, mirror
def _L():
    """An L: tells mirrored and turned apart."""
    return Part("L", {"#ff0000": [[(0, 0), (10, 0), (10, 5), (5, 5), (5, 20), (0, 20), (0, 0)]]})


def test_scale_to_stretches_and_keeps_the_corner():
    p = _L()
    p.x, p.y = 30, 40
    p.scale_to(20, 10)
    assert [round(v, 6) for v in p.size()] == [20, 10]
    assert (p.x, p.y, p.sx, p.sy) == (30, 40, 2, 0.5)
    p.rot = 90
    p._cache.clear()
    p.scale_to(5, 20)                     # turned: bed W is the drawing's height
    assert [round(v, 6) for v in p.size()] == [5, 20]


def test_scale_to_redraws_a_drawn_shape():
    from gerber2rml.engine.gcc_spirit import shapes
    prm = {"kind": "rounded", "w": 10, "h": 10, "r": 2}
    p = Part("r", shapes.shape_raw(prm), params=prm)
    p.scale_to(40, 20)
    assert p.params == {"kind": "rounded", "w": 40, "h": 20, "r": 2}
    assert (p.sx, p.sy) == (1, 1)


def test_odd_angle_keeps_proportions_and_turn_keeps_the_centre():
    p = _L()
    p.x, p.y = 100, 100
    c0 = p.centre()
    p.turn_to(30)
    assert all(abs(a - b) < 1e-9 for a, b in zip(p.centre(), c0))
    w, h = p.size()
    p.scale_to(2 * w, 5)
    assert abs(p.size()[0] - 2 * w) < 1e-6 and abs(p.size()[1] - 2 * h) < 1e-6


def test_mirror_flips_on_the_bed():
    p = _L()
    p.mirror("h")
    pts = p.local()["cut"][0]
    assert (10, 20) in [(round(x, 6), round(y, 6)) for x, y in pts]   # foot now on the right
    assert [round(v, 6) for v in p.size()] == [10, 20]
    q = _L()
    q.turn_to(90)
    q.mirror("v")
    assert [round(v, 6) for v in q.size()] == [20, 10]
