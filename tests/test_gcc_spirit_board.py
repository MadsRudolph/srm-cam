"""A KiCad board's paste stencil as a CO2 part, and the two lasers' and the
mill's USB discovery kept apart. Fake sysfs trees only: nothing is opened."""
import sys
from pathlib import Path

import pytest

from gerber2rml.engine import rmlspool
from gerber2rml.engine.gcc_spirit import device, materials
from gerber2rml.engine.gcc_spirit.board import CUT, MARK, stencil_part
from gerber2rml.engine.gcc_spirit.decode import decode
from gerber2rml.engine.gcc_spirit.job import PenSetting
from gerber2rml.engine.gcc_spirit.layout import make_job

WROOM = Path(__file__).parent / "fixtures" / "stencil_wroom"
posix = pytest.mark.skipif(sys.platform == "win32", reason="POSIX sysfs")
# conftest stubs discovery out for every test; this module's own copy is the
# real one, used only with the sysfs glob faked below
_REAL_FIND_LASERS = device.find_lasers


def test_stencil_part_from_kicad_folder():
    part, notes = stencil_part(WROOM)
    assert len(part.raw[CUT]) == 47 and len(part.raw[MARK]) == 1
    assert part.mode == "colour"
    assert "47 paste holes" in notes[0] and "bottom" in notes[0]
    w, h = part.size()
    assert (round(w, 2), round(h, 2)) == (40, 36)
    ops = part.local()
    assert set(ops) == {"cut", "score"}          # holes cut, outline only marked


def test_stencil_empty_side_says_why():
    from gerber2rml.engine.stencil import StencilError
    with pytest.raises(StencilError, match="no pad"):
        stencil_part(WROOM, side="top")      # the fixture's F.Paste is empty


def test_stencil_job_with_the_stencil_material():
    m = materials.BUILTIN[materials.STENCIL_MATERIAL]
    assert m["verified"]
    s = {op: PenSetting(m[op]["power"], m[op]["speed"], m[op]["ppi"]) for op in ("cut", "score")}
    part, _ = stencil_part(WROOM)
    part.x, part.y = 30, 30
    d = decode(make_job([part], s, kerf=m["kerf"], spread=m["spread"], free_margin=5))
    burned = [mv for mv in d.moves if mv[1]]
    assert burned
    assert all(25 - 1e-6 <= x <= 30 + 40 + 5 + 1e-6 for _p, _d, x, _y in burned)


def _sysfs(root, name, vendor, product, maker, ieee=""):
    """/sys/class/usbmisc/<name> -> .../<usbdev>/<usbdev>:1.0/usbmisc/<name>,
    as the kernel lays it out for a usblp printer."""
    usb = root / "devices" / f"usb-{name}"
    intf = usb / f"usb-{name}:1.0"
    node = intf / "usbmisc" / name
    node.mkdir(parents=True)
    (usb / "idVendor").write_text(vendor + "\n")
    (usb / "idProduct").write_text(product + "\n")
    (usb / "manufacturer").write_text(maker + "\n")
    (usb / "product").write_text(maker + " USB-PRINTER\n")
    (intf / "ieee1284_id").write_text(ieee + "\n")
    cls = root / "usbmisc"
    cls.mkdir(exist_ok=True)
    (cls / name).symlink_to(node)
    # rmlspool reads <class>/<name>/device -> the interface
    (node / "device").symlink_to(intf)
    return cls


@posix
def test_gcc_laser_is_never_taken_as_the_mill(tmp_path):
    cls = _sysfs(tmp_path, "lp0", "0f0b", "8101", "GCC",
                 "MFG:GCC;MDL:LaserPro Spirit;CMD:PCL;")
    assert rmlspool.usblp_nodes(sys_root=cls, dev_dir="/dev/usb") == []


@posix
def test_mill_found_next_to_the_gcc_laser(tmp_path, monkeypatch):
    cls = _sysfs(tmp_path, "lp0", "0f0b", "8101", "GCC")
    _sysfs(tmp_path, "lp1", "0b75", "0006", "Roland DG",
           "MFG:Roland;CMD:RML-1;MDL:SRM-20;")
    assert [n for n, _ in rmlspool.usblp_nodes(sys_root=cls, dev_dir="/dev/usb")] == ["/dev/usb/lp1"]
    # ...and the CO2 driver's discovery takes the GCC only
    real_glob = device.glob.glob
    monkeypatch.setattr(device.glob, "glob",
                        lambda pat: sorted(str(p) for p in cls.glob("lp*"))
                        if pat == "/sys/class/usbmisc/lp*" else real_glob(pat))
    monkeypatch.setattr(device, "find_lasers", _REAL_FIND_LASERS)
    lasers = device.find_lasers()
    assert [(l["node"], l["is_gcc"]) for l in lasers] == [("/dev/usb/lp0", True),
                                                          ("/dev/usb/lp1", False)]
    assert device.default_node() == "/dev/usb/lp0"


def test_windows_leaves_the_co2_laser_to_gccs_driver():
    from gerber2rml import platform as plat
    assert plat.co2_laser_owned_by_vendor_driver("win32")
    assert not plat.co2_laser_owned_by_vendor_driver("linux")


# ------------------------------------------------------------ sides and shrink
def both_sides(tmp_path):
    """The wroom coupon with its bottom paste copied to the top too."""
    import shutil
    d = tmp_path / "both"
    shutil.copytree(WROOM, d)
    (d / "wroom_coupon-F_Paste.gtp").write_bytes((d / "wroom_coupon-B_Paste.gbp").read_bytes())
    return d


def test_paste_sides_reads_the_openings(tmp_path):
    from gerber2rml.engine.gcc_spirit.board import paste_sides
    assert paste_sides(WROOM) == ["bottom"]          # F.Paste is there but empty
    assert paste_sides(both_sides(tmp_path)) == ["top", "bottom"]
    pre = Path(__file__).parent.parent / "examples" / "preload_example"
    if pre.exists():
        assert paste_sides(pre) == []                 # both layers plotted, both empty


def test_top_and_bottom_stencils(tmp_path):
    d = both_sides(tmp_path)
    top, notes_t = stencil_part(d, side="top")
    bot, notes_b = stencil_part(d, side="bottom")
    assert "top side" in notes_t[0] and "mirrored" not in notes_t[0]
    assert "(mirrored)" in notes_b[0]
    assert top.params["side"] == "top" and bot.params["side"] == "bottom"
    # mirror images of each other
    xs_t = sorted(round(p[0], 3) for pl in top.raw[CUT] for p in pl)
    w = top.size()[0]
    xs_b = sorted(round(w - p[0], 3) for pl in bot.raw[CUT] for p in pl)
    assert xs_t == xs_b


def test_shrunk_openings():
    from shapely.geometry import Polygon
    full, _ = stencil_part(WROOM)
    small, notes = stencil_part(WROOM, shrink_pct=20)
    area = lambda part: sum(Polygon(pl).area for pl in part.raw[CUT])
    assert abs(area(small) / area(full) - 0.64) < 0.01     # 0.8 x 0.8
    assert "shrunk by 20 %" in notes[-1]
    mm, _ = stencil_part(WROOM, shrink_mm=0.05)
    assert area(full) > area(mm) > area(small) * 0.5
    gone, notes = stencil_part(WROOM, shrink_mm=5)
    assert CUT not in gone.raw or not gone.raw[CUT]
    assert "shrank away" in notes[-1]


def test_stencil_frame_pins_and_outline_as_guide():
    from gerber2rml.engine.gcc_spirit.layout import GUIDE
    part, notes = stencil_part(WROOM, frame_mm=10, outline="guide")
    assert GUIDE in part.raw and MARK not in part.raw
    assert len(part.raw[CUT]) == 47 + 4 + 1                    # openings, pins, frame
    w, h = part.size()
    assert (round(w, 2), round(h, 2)) == (60, 56)              # 10 mm all round
    assert any("frame 10 mm" in n and "pin holes" in n for n in notes)
    assert part.params["frame_mm"] == 10 and part.params["outline"] == "guide"
    part, _ = stencil_part(WROOM, frame_mm=3, pins=True)       # no room for pins
    assert len(part.raw[CUT]) == 47 + 1


def test_stencil_checks_small_openings_and_thin_webs():
    from shapely.geometry import box
    from gerber2rml.engine.gcc_spirit.board import stencil_checks
    got = stencil_checks([box(0, 0, 0.2, 1), box(0.3, 0, 1.3, 1), box(5, 5, 6, 6)])
    assert any("narrower than 0.3 mm" in g for g in got)
    assert any("under 0.2 mm" in g and "0.10 mm" in g for g in got)
    assert stencil_checks([box(0, 0, 1, 1), box(2, 0, 3, 1)]) == []
