"""GCC Spirit raster engraving: ported from the gcc-spirit project's
tests/test_raster.py, plus engraving placed parts and a board's silkscreen.
Pure bytes, no laser: nothing here opens a device."""
from pathlib import Path

import numpy as np
import pytest
from shapely.geometry import Polygon, box

from gerber2rml.engine.gcc_spirit.board import silk_part
from gerber2rml.engine.gcc_spirit.job import PenSetting
from gerber2rml.engine.gcc_spirit.layout import ENGRAVE, GUIDE, Part, make_job
from gerber2rml.engine.gcc_spirit.raster import (
    UNIT_MM, bitmap_from_polygons, build_raster_job, engrave_box, engrave_job,
    fill_polygons, pack_rows, rle_row)

FIX = Path(__file__).parent / "fixtures" / "gcc_spirit"
MOSFET = Path(__file__).parent / "fixtures" / "mosfet_test"
ESC = b"\x1b"


def _unrle(c: bytes) -> bytes:
    assert c.endswith(b"\0\0")
    out = bytearray()
    for k in range(0, len(c) - 2, 2):
        out += bytes([c[k + 1]]) * c[k]
    return bytes(out)


def _rows(job: bytes) -> tuple[list[bytes], int, int]:
    """The packed rows of a raster job, and its *p X / Y start in units."""
    import re
    x = int(re.search(rb"\x1b\*p(\d+)X", job).group(1))
    y = int(re.search(rb"\x1b\*p(\d+)Y", job).group(1))
    rows, i = [], job.index(ESC + b"*r1A") + 5
    while job.startswith(ESC + b"*b", i):
        m = re.match(rb"\x1b\*b(\d+)W", job[i:])
        n = int(m.group(1))
        i += m.end()
        rows.append(_unrle(job[i:i + n]))
        i += n
    return rows, x, y


def test_rebuilds_the_drivers_job_byte_for_byte():
    bits = [[1] * 692 for _ in range(692)]
    job = build_raster_job(bits, 1254 * UNIT_MM, 254 * UNIT_MM, power=50, speed=50, ppi=400,
                           name="raster-test-60mm", end_move=(1592, -845))
    assert job == (FIX / "raster-test-60mm-driver.gcc").read_bytes()


def test_rebuilds_the_f_that_was_verified_on_the_laser():
    """The 'F' job came out the right way round at the right place: decoded
    back to pixels and rebuilt, it is the same bytes."""
    ref = (FIX / "raster-F-test.gcc").read_bytes()
    rows, x, y = _rows(ref)
    import re
    w = int(re.search(rb"\x1b\*p(\d+)A", ref).group(1))
    name = re.search(rb"\x1b!m(\d+)N", ref)
    name = ref[name.end():name.end() + int(name.group(1))].decode()
    bits = np.unpackbits(np.frombuffer(b"".join(rows), np.uint8).reshape(len(rows), -1),
                         axis=1)[:, :w]
    assert bits.sum() > 0
    job = build_raster_job(bits, x * UNIT_MM, y * UNIT_MM, power=50, speed=50, ppi=400,
                           name=name)
    assert job == ref


def test_rle_runs_cap_at_128_and_end_with_zero_pair():
    assert rle_row(b"\xff" * 130 + b"\x00") == bytes([128, 0xFF, 2, 0xFF, 1, 0, 0, 0])


def test_rows_are_msb_left_and_padded_to_32():
    rows, w, pw = pack_rows([[1, 0, 0, 0, 0, 0, 0, 1, 1]])
    assert (w, pw) == (9, 32)
    assert rows == [bytes([0x81, 0x80, 0, 0])]
    with pytest.raises(ValueError):
        pack_rows([])


def test_bitmap_is_trimmed_to_the_art():
    bits, x0, y0 = bitmap_from_polygons([box(10, 20, 11, 20.5)])
    assert (x0, y0) == (10, 20)
    assert len(bits) == 10 and len(bits[0]) == 20 and all(all(r) for r in bits)


def test_first_row_is_the_back():
    """A triangle with its wide edge at the back (small y): the first row is
    the widest."""
    bits, _, _ = bitmap_from_polygons([Polygon([(0, 0), (4, 0), (2, 4)])])
    assert bits[0].sum() > bits[-1].sum()


def test_fill_is_even_odd_and_skips_open_lines():
    outer = [(0, 0), (10, 0), (10, 10), (0, 10), (0, 0)]
    inner = [(3, 3), (7, 3), (7, 7), (3, 7), (3, 3)]
    line = [(0, 20), (10, 20)]
    polys = fill_polygons([outer, inner, line])
    assert len(polys) == 1 and polys[0].area == pytest.approx(100 - 16)


def _o_part(x=100.0, y=50.0, mode="engrave"):
    outer = [(0, 0), (10, 0), (10, 10), (0, 10), (0, 0)]
    inner = [(3, 3), (7, 3), (7, 7), (3, 7), (3, 3)]
    return Part("O", {"#000000": [outer, inner]}, mode=mode, x=x, y=y)


def test_engrave_job_places_the_bitmap_on_the_bed():
    job = engrave_job([_o_part()], PenSetting(40, 60, 300), name="O")
    rows, x, y = _rows(job)
    assert (x, y) == (round(100 / UNIT_MM), round(50 / UNIT_MM))
    assert len(rows) == 200                              # 10 mm of 0.05 mm rows
    mid = np.unpackbits(np.frombuffer(rows[100], np.uint8))[:200]
    assert mid[:60].all() and not mid[60:140].any() and mid[140:].all()   # the hole
    assert b"!v64P" + b"0400" * 16 in job and b"!v64V" + b"0600" * 16 in job
    assert b"!v64I" + b"0300" * 16 in job


def test_cut_parts_are_not_engraved_and_engraving_is_not_cut():
    cut = _o_part(mode="cut")
    assert engrave_job([cut], PenSetting(50, 50, 400)) is None
    assert engrave_box([cut]) is None
    s = {"cut": PenSetting(100, 1, 400), "score": PenSetting(20, 20, 400)}
    with pytest.raises(ValueError):
        make_job([_o_part()], s)                         # nothing to cut
    job = make_job([_o_part(), cut], s)
    assert job.count(b"PD") >= 2                         # only the cut part's two rings


def test_engrave_box_spans_every_engraving():
    a, b = _o_part(10, 10), _o_part(200, 100)
    assert engrave_box([a, b]) == pytest.approx((10, 10, 210, 110))


def test_guide_lines_are_drawn_never_burned():
    outline = [(0, 0), (30, 0), (30, 20), (0, 20), (0, 0)]
    dot = [(5, 5), (7, 5), (7, 7), (5, 7), (5, 5)]
    for mode in ("cut", "score", "engrave", "colour"):
        p = Part("b", {GUIDE: [outline], ENGRAVE: [dot]}, mode=mode)
        assert GUIDE in p.local()
        assert p.size() == pytest.approx((30, 20))       # placed by the outline
    p = Part("b", {GUIDE: [outline], ENGRAVE: [dot]}, mode="colour", x=50, y=60)
    rows, x, y = _rows(engrave_job([p], PenSetting(50, 50, 400)))
    assert (x, y) == (round(55 / UNIT_MM), round(65 / UNIT_MM)) and len(rows) == 40
    s = {"cut": PenSetting(100, 1, 400), "score": PenSetting(20, 20, 400)}
    with pytest.raises(ValueError):
        make_job([p], s)


def test_board_silkscreen_becomes_an_engraving():
    part, notes = silk_part(MOSFET, name="buck silk")
    assert part.mode == "colour" and part.name == "buck silk"
    ops = part.local()
    assert set(ops) == {ENGRAVE, GUIDE}
    assert "top side" in notes[0]
    w, h = part.size()
    part.x, part.y = 20, 30
    box_ = engrave_box([part])
    assert box_ is not None
    x0, y0, x1, y1 = box_
    assert 20 <= x0 and 30 <= y0 and x1 <= 20 + w + 1e-6 and y1 <= 30 + h + 1e-6
    job = engrave_job([part], PenSetting(50, 50, 400), name=part.name)
    assert job.startswith(ESC + b"%-12345X") and job.endswith(ESC + b"%-12345X")
