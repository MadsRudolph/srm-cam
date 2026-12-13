"""The GCC Spirit (CO2) job writer: ported from the gcc-spirit project's
tests/test_job.py. Pure bytes, no laser: nothing here opens a device."""
import math
import re
from pathlib import Path

import pytest

from gerber2rml.engine.gcc_spirit import geometry
from gerber2rml.engine.gcc_spirit.decode import decode, merge_steps
from gerber2rml.engine.gcc_spirit.job import (
    Layer, PenSetting, build_job, build_job_pjl as build_pjl, build_move_job,
    build_travel_job, point_paths)

FIX = Path(__file__).parent / "fixtures" / "gcc_spirit"


def _dxf_box(path):
    """An 80 x 234 mm panel with a 13 mm round hole 24 mm up from its bottom
    edge, 10.5 mm in: four loose LINEs and a CIRCLE, as a CAD export has it."""
    def line(a, b):
        return f"0\nLINE\n8\nCUT\n10\n{a[0]}\n20\n{a[1]}\n11\n{b[0]}\n21\n{b[1]}\n"
    pts = [(0, 0), (80, 0), (80, 234), (0, 234)]
    ents = "".join(line(pts[i], pts[(i + 1) % 4]) for i in range(4))
    ents += "0\nCIRCLE\n8\nCUT\n10\n10.5\n20\n24\n40\n6.5\n"
    path.write_text("0\nSECTION\n2\nHEADER\n9\n$INSUNITS\n70\n4\n0\nENDSEC\n"
                    "0\nSECTION\n2\nENTITIES\n" + ents + "0\nENDSEC\n0\nEOF\n")
    return path


def test_header_matches_fabmodules_known_good():
    job = build_pjl([Layer("cut", PenSetting(15, 45, 300), polylines=[[(0, 0), (10, 0)]])], name="t")
    assert job.startswith(b"@PJL JOB NAME=t\r\n\x1bE@PJL ENTER LANGUAGE=PCL\r\n\x1b%-12345X\x1bE")
    assert b"\x1b!v64P" + b"0000" + b"0150" * 15 in job   # pen 1 = 0 % travel pen
    assert b"\x1b!v64V" + b"1000" + b"0450" * 15 in job
    assert b"\x1b!v64I" + b"0400" + b"0300" * 15 in job
    assert b"\x1b!v16D" + b"\x02\x02" + b"\x00" * 14 in job   # air: used pen + travel pen
    assert job.endswith(b"PU;ZS0;RS0;\x1b%1A\x1bE\x1b%-12345X@PJL EOJ \r\n")


def test_pen_selected_before_first_move():
    job = build_pjl([Layer("cut", PenSetting(50, 5, 400), polylines=[[(1, 1), (2, 2)]])])
    body = job.split(b"\x1b%1B", 1)[1]
    assert body.startswith(b";SP1;PU40,18360;SP2;PD")


def test_two_layers_use_their_own_pens():
    lay = [Layer("score", PenSetting(20, 30, 400), polylines=[[(0, 0), (1, 0)]]),
           Layer("cut", PenSetting(100, 1.1, 400), polylines=[[(0, 5), (1, 5)]])]
    d = decode(build_job(lay))
    assert d.pens["P"][1] == 200 and d.pens["V"][1] == 300
    assert d.pens["P"][2] == 1000 and d.pens["V"][2] == 11
    assert [m[0] for m in d.moves if m[1]] == [2, 3]


def test_roundtrip_coordinates():
    sq = [(10, 20), (110, 20), (110, 70), (10, 70), (10, 20)]
    d = decode(build_job([Layer("cut", PenSetting(50, 5, 400), polylines=[sq])]))
    assert [(round(x, 3), round(y, 3)) for _, _, x, y in merge_steps(d.moves)] == \
        [(float(a), float(b)) for a, b in sq]


def test_dxf_panel_hole_and_outline(tmp_path):
    polys = geometry.load(_dxf_box(tmp_path / "panel.dxf"))["CUT"]
    assert len(polys) == 2                      # outline + hole
    x0, y0, x1, y1 = geometry.bbox(polys)
    assert (round(x1 - x0, 3), round(y1 - y0, 3)) == (80, 234)
    hole = min(polys, key=lambda p: geometry.bbox([p])[2] - geometry.bbox([p])[0])
    hx0, hy0, hx1, hy1 = geometry.bbox([hole])
    assert math.isclose(hx1 - hx0, 13, abs_tol=0.02)
    assert math.isclose((hx0 + hx1) / 2, 10.5, abs_tol=0.02)
    assert math.isclose((hy0 + hy1) / 2, 234 - 24, abs_tol=0.02)   # Y flipped to Y-down
    assert geometry.inner_first(polys)[0] is hole


def test_dxf_rectangle_becomes_one_closed_path(tmp_path):
    polys = geometry.load(_dxf_box(tmp_path / "panel.dxf"))["CUT"]
    outline = [p for p in polys if len(p) == 5][0]
    assert outline[0] == outline[-1]


def test_svg_without_svgelements_says_so(tmp_path, monkeypatch):
    import builtins
    real = builtins.__import__

    def no_svgelements(name, *a, **k):
        if name == "svgelements":
            raise ImportError(name)
        return real(name, *a, **k)
    monkeypatch.setattr(builtins, "__import__", no_svgelements)
    f = tmp_path / "a.svg"
    f.write_text("<svg/>")
    with pytest.raises(ValueError, match="svgelements"):
        geometry.load(f)


def test_join_chains_reversed_pieces():
    segs = [[(0, 0), (1, 0)], [(1, 1), (1, 0)], [(1, 1), (0, 1)], [(0, 0), (0, 1)]]
    (chain,) = geometry.join_chains(segs)
    assert len(chain) == 5 and chain[0] == chain[-1]


def test_y_is_flipped_front_is_zero():
    job = build_pjl([Layer("cut", PenSetting(50, 5, 400), polylines=[[(10, 10), (30, 10)]])])
    assert b"PU400,18000;SP2;PD1200,18000;" in job


def test_flags_table_air_and_autofocus():
    lay = lambda air=True: [Layer("cut", PenSetting(50, 5, 400), air=air, polylines=[[(1, 1), (2, 2)]])]
    assert b"\x1b!v16D\x02\x02" + b"\x00" * 14 in build_pjl(lay())
    assert b"\x1b!v16D\x02\x03" + b"\x00" * 14 in build_pjl(lay(), autofocus=True)
    assert b"\x1b!v16D" + b"\x00" * 16 in build_pjl(lay(air=False))
    assert b"\x1b!v16R" + b"1" * 16 in build_pjl(lay())


def test_travel_job_never_fires():
    job = build_travel_job(point_paths(100, 50) + [[(0, 0), (10, 0), (10, 10)]])
    body = job.split(b"\x1b%1B", 1)[1]
    assert b"PD" not in body
    d = decode(job)
    assert all(v == 0 for v in d.pens["P"])
    assert not any(m[1] for m in d.moves)
    assert (round(d.moves[0][2], 3), round(d.moves[0][3], 3)) == (100, 50)


def test_move_job_never_fires():
    job = build_move_job(120, 80)
    assert b"PD" not in job.split(b"\x1b%1B", 1)[-1]
    d = decode(job)
    assert all(v == 0 for v in d.pens["P"])


def test_travel_only_refuses_power():
    with pytest.raises(ValueError):
        build_job([Layer("x", PenSetting(10, 5, 400), polylines=[[(0, 0), (1, 1)]])], travel_only=True)


def test_rejects_finer_than_0_1_percent():
    with pytest.raises(ValueError):
        build_job([Layer("c", PenSetting(100, 0.65, 400), polylines=[[(0, 0), (1, 1)]])])


def test_travel_pen_is_zero_power_full_speed():
    lay = [Layer("a", PenSetting(100, 0.6, 400), polylines=[[(0, 0), (1, 0)], [(5, 0), (6, 0)]]),
           Layer("b", PenSetting(100, 3.0, 400), polylines=[[(0, 9), (1, 9)]])]
    job = build_job(lay)
    d = decode(job)
    assert d.pens["P"][0] == 0 and d.pens["V"][0] == 1000
    body = job.split(b"\x1b%1B", 1)[1]
    assert body.count(b"SP1;") == 2
    assert all(m[0] != 1 for m in d.moves if m[1])


def test_gcc_style_matches_smartcontrol_recording():
    """Our SmartCONTROL-style job reproduces the recorded one (moves, setup, park block)."""
    rec = (FIX / "smartcontrol-square-20mm.gcc").read_bytes()
    rec = next(b"\x1b%-12345X" + j for j in rec.split(b"\x1b%-12345X\x1b%-12345X") if b"*p9600X" in j)
    x0, y0 = 240, 205
    sq = [(x0, y0), (x0, y0 - 15), (x0 + 20, y0 - 15), (x0 + 20, y0 + 5), (x0, y0 + 5), (x0, y0)]
    j = build_job([Layer("cut", PenSetting(50, 50, 400), air=False, polylines=[sq])], name="SmartCONTROL1")
    moves = lambda b: re.findall(rb"P[UD]-?\d+,-?\d+", b)
    assert moves(j) == moves(rec)
    strip = lambda b: re.sub(rb"SP\d;", b"", re.sub(rb"\x1b!v(64[PVIK]|16[CD]).{16,64}", b"", b,
                                                     flags=re.S)).replace(b"\n", b"")
    assert strip(rec).startswith(strip(j))


def test_gcc_style_start_and_flags():
    j = build_job([Layer("cut", PenSetting(45, 5, 200), air=True, polylines=[[(140, 225), (140, 215)]])],
                  autofocus=True)
    assert b"\x1b*p5600X\x1b*p9000Y" in j
    d = decode(j)
    assert d.pens["D"][:3] == [2, 3, 0]
    assert (d.moves[0][2], d.moves[0][3]) == (140, 225)


def test_gcc_style_travel_never_fires():
    assert b"PD" not in build_travel_job([[(100, 50), (200, 50), (200, 90)]])


def test_status_answer_decodes_head_position():
    from gerber2rml.engine.gcc_spirit import device
    st = bytearray(28)
    st[3:7] = b"HAAS"
    st[14] = 0x10
    st[15:19] = (100 * 120).to_bytes(4, "big", signed=True)
    st[19:23] = (60 * 120).to_bytes(4, "big", signed=True)     # from the front
    got = device.parse_status(bytes(st))
    assert (got["x"], got["y"], got["moving"]) == (100, 400, True)
    assert device.parse_status(None) is None
    assert device.parse_status(b"junk") is None


def test_inquiry_refuses_the_registers_that_silence_the_laser():
    from gerber2rml.engine.gcc_spirit import device
    for reg in device.SILENCING:
        with pytest.raises(ValueError):
            device.build_inquiry(reg)
    assert device.build_inquiry("2") == device.STATUS_QUERY


def _status_answer():
    from gerber2rml.engine.gcc_spirit import device
    body = b"\x1b\x00\x1cHAAS" + bytes(17)
    return body + device.gcc_crc(body).to_bytes(4, "big")


def test_answer_fits_tells_status_from_text():
    from gerber2rml.engine.gcc_spirit import device
    st = _status_answer()
    assert len(st) == 28 and device.check_answer(st)
    assert device.answer_fits("2", st) and device.answer_fits("0", st)
    assert not device.answer_fits("F", st) and not device.answer_fits("X", st)
    text = b"H1.0,03.09-04,25,"
    assert device.answer_fits("X", text) and not device.answer_fits("2", text)
    bad = st[:-1] + bytes([st[-1] ^ 1])                 # CRC broken: not a status
    assert not device.answer_fits("2", bad)


def test_ask_skips_an_answer_meant_for_another_program(monkeypatch):
    """Two programs polling one laser can swap answers: ask() keeps asking
    until the answer is the kind its register gives. Faked: nothing opened."""
    from gerber2rml.engine.gcc_spirit import device
    answers = [b"H1.0,03.09-04,", _status_answer()]
    monkeypatch.setattr(device, "_read_status", lambda node, t, q: answers.pop(0))
    assert device.ask("/dev/usb/fake", "2") == _status_answer()
    assert answers == []
    answers[:] = [_status_answer(), b"GCC Spirit"]
    assert device.ask("/dev/usb/fake", "F") == b"GCC Spirit"
