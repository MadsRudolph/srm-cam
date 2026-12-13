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
