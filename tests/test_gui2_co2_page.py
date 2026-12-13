"""The CO2 page (GCC Spirit) offscreen, with a FAKE laser: discovery returns
a made-up node and every send / status question is recorded, never written.
conftest's _no_real_co2_laser stands behind this: anything that slipped past
the fakes would fail the test, not reach /dev/usb."""
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication

from gerber2rml.engine.gcc_spirit import device, materials
from gerber2rml.engine.gcc_spirit.decode import decode
from gerber2rml.engine.gcc_spirit.layout import Part
from gerber2rml.gui2 import co2_page

WROOM = Path(__file__).parent / "fixtures" / "stencil_wroom"
FAKE = "/fake/usb/lp9"


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


def status_frame(st: bytearray) -> bytes:
    """A 28-byte status answer as the laser frames it: 1b 00 1c HAAS ... crc."""
    st[0:7] = b"\x1b\x00\x1cHAAS"
    st[24:28] = device.gcc_crc(bytes(st[:24])).to_bytes(4, "big")
    return bytes(st)


class FakeLaser:
    def __init__(self):
        self.sent = []
        self.asked = 0
        self.pos = (100.0, 50.0)
        self.answer = True

    def status(self, node, timeout=1.0, wait=True):
        assert node == FAKE and wait is False and timeout <= 0.2
        self.asked += 1
        if not self.answer:
            return None
        st = bytearray(28)
        st[15:19] = int(self.pos[0] * 120).to_bytes(4, "big", signed=True)
        st[19:23] = int((460 - self.pos[1]) * 120).to_bytes(4, "big", signed=True)
        return status_frame(st)


@pytest.fixture
def laser(monkeypatch):
    fake = FakeLaser()
    monkeypatch.setattr(device, "find_lasers",
                        lambda: [{"node": FAKE, "vid": "0f0b", "pid": "8101",
                                  "maker": "GCC", "product": "fake", "is_gcc": True}])
    monkeypatch.setattr(co2_page, "_writable", lambda node: node == FAKE)
    monkeypatch.setattr(device, "send", lambda job, node: fake.sent.append((job, node)))
    monkeypatch.setattr(device, "read_status", fake.status)
    # the page's sends run on a thread: run them inline here
    monkeypatch.setattr(co2_page, "_start", lambda work: work())
    return fake


def rect(x0, y0, x1, y1):
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)]


def square(name="sq", s=20):
    return Part(name, {"#ff0000": [rect(0, 0, s, s)]})


def page(app, board=None):
    p = co2_page.Co2Page(board=board)
    p.resize(1200, 800)
    p.show()
    app.processEvents()
    return p


def test_no_laser_says_so_and_still_saves(app, tmp_path, monkeypatch):
    p = page(app)
    assert p.node is None
    assert "not connected" in p.status.text() or "Windows" in p.status.text()
    p.add_parts([square()])
    assert not p.send_btn.isEnabled()
    assert p.save_btn.isEnabled()
    out = tmp_path / "j.gcc"
    monkeypatch.setattr(co2_page.QFileDialog, "getSaveFileName", lambda *a, **k: (str(out), ""))
    p.save_job()
    assert decode(out.read_bytes()).moves
    p.close()


def test_part_job_and_send_with_fake_laser(app, laser, monkeypatch):
    p = page(app)
    assert p.node == FAKE and "ready" in p.status.text()
    p.add_parts([square()])
    p.do_arrange()
    part = p.items[0].part
    assert part.x >= co2_page.RULER_X and part.y >= co2_page.RULER_Y
    assert p.problems() == []
    job = p.build()
    d = decode(job)
    xs = [m[2] for m in d.moves if m[1]]
    assert min(xs) >= co2_page.RULER_X - 0.2
    asked = []
    monkeypatch.setattr(co2_page.dialogs, "confirm",
                        lambda _w, _h, text, _l: asked.append(text) or True)
    p.send()
    assert "STARTS BY ITSELF" in asked[0]
    assert len(laser.sent) == 1 and laser.sent[0][1] == FAKE
    assert decode(laser.sent[0][0]).moves == d.moves
    p.close()


def test_send_refused_at_the_dialog_sends_nothing(app, laser, monkeypatch):
    p = page(app)
    p.add_parts([square()])
    monkeypatch.setattr(co2_page.dialogs, "confirm", lambda *_a: False)
    p.send()
    assert laser.sent == []
    p.close()


def test_ruler_warning(app, laser):
    p = page(app)
    p.add_parts([square()])
    p.items[0].setPos(0.5, 40)
    assert any("ruler" in s for s in p.problems())
    assert "ruler" in p.status.text()
    p.items[0].setPos(40, 40)
    assert not any("ruler" in s for s in p.problems())
    p.close()


def test_head_marker_follows_status_and_no_answer_is_busy(app, laser):
    p = page(app)
    p.refresh_head()
    assert p.head_pos == (100, 50) and p.head.isVisible()
    assert (p.head.pos().x(), p.head.pos().y()) == (100, 50)
    laser.answer = False
    p.refresh_head()
    assert p.head_pos == (100, 50) and p.head_busy
    p.close()


def test_foreign_answers_are_dropped(app, laser, monkeypatch):
    p = page(app)
    p.refresh_head()
    assert p.head_pos == (100, 50)
    good = laser.status(FAKE, 0.15, False)
    laser.pos = (300.0, 300.0)
    bad_crc = bytearray(laser.status(FAKE, 0.15, False))
    bad_crc[-1] ^= 0xFF
    for wrong in (bytes(bad_crc), b"H1.0,03.09-04,25,500,", good[:20]):
        monkeypatch.setattr(device, "read_status", lambda *a, w=wrong, **k: w)
        p.refresh_head()
        assert p.head_pos == (100, 50)            # kept, not parsed
    assert co2_page.status_answer_ok(good)


def test_jog_presses_collect_into_one_move(app, laser):
    p = page(app)
    p.refresh_head()
    p.jog_step.setCurrentText("10")
    p.jog(1, 0)
    p.jog(1, 0)
    p.jog(0, 1)
    assert laser.sent == []                       # still collecting
    assert p.jog_timer.isActive() and p.jog_marker.isVisible()
    assert p.jog_target == (120, 60)
    p.jog_timer.stop()
    p.jog_timer.timeout.emit()                    # the collect timer ran out
    assert len(laser.sent) == 1
    d = decode(laser.sent[0][0])
    assert not any(m[1] for m in d.moves)         # laser off: a move only
    assert (round(d.moves[-1][2], 2), round(d.moves[-1][3], 2)) == (120, 60)
    p.close()


def test_escape_drops_a_collected_move(app, laser):
    p = page(app)
    p.refresh_head()
    p.jog(1, 0)
    assert p.cancel_pending()
    assert not p.jog_timer.isActive() and laser.sent == []
    assert not p.cancel_pending()
    p.close()


def test_no_polling_while_hidden(app, laser):
    p = page(app)
    assert p.head_timer.isActive()
    p.hide()
    assert not p.head_timer.isActive() and not p.status_timer.isActive()
    p.close()


def test_board_stencil_from_the_loaded_folder(app, laser):
    p = page(app, board=lambda: (WROOM, "wroom"))
    assert p.stencil_btn.isEnabled()
    part = p.add_board_stencil()
    assert part is not None and len(p.items) == 1
    assert p.material.currentText() == materials.STENCIL_MATERIAL
    assert p.free.isChecked() and p.spread.isChecked()
    assert "47 paste holes" in p.notes.text()
    assert p.problems() == []                     # clear of the rulers, border included
    d = decode(p.build())
    assert any(m[1] for m in d.moves)
    p.close()


def test_board_stencil_without_a_board(app):
    p = page(app)
    assert not p.stencil_btn.isEnabled()
    assert p.add_board_stencil() is None
    assert "Gerber folder" in p.notes.text()
    p.close()


def test_saved_material_comes_back(app, monkeypatch):
    monkeypatch.setattr(co2_page.QInputDialog, "getText", lambda *a, **k: ("my-mylar", True))
    monkeypatch.setattr(co2_page.dialogs, "confirm", lambda *_a: True)
    p = page(app)
    p.spins["cut"][0].setValue(33)
    p.save_material()
    assert co2_page.load_materials()["my-mylar"]["cut"]["power"] == 33
    assert "acrylic-3mm" in co2_page.load_materials()     # built-ins stay
    assert p.material.currentText() == "my-mylar"
    p.close()


def test_laser_info_shows_the_settings_line(app, laser, monkeypatch):
    monkeypatch.setattr(device, "machine_settings", lambda node: ["H1.0", "03.09-04", "Common USB"])
    p = page(app)
    p.ask_info()
    app.processEvents()
    assert "03.09-04" in p.info.text()
    p.close()


# ------------------------------------------------------------ in the window
@pytest.fixture
def win(app, monkeypatch, tmp_path):
    from gerber2rml import platform as plat
    from gerber2rml.gui2.window import MainWindow
    monkeypatch.setattr(plat, "documents_dir", lambda *a, **k: tmp_path)
    monkeypatch.setenv("SRM_CAM_MODE", "pro")
    w = MainWindow()
    w.resize(1400, 900)
    yield w
    w.close()


def test_co2_switch_hides_the_mill_and_keeps_its_keys(win, laser, monkeypatch):
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtGui import QKeyEvent
    (btn,) = [b for b, k in win.mode_switch._keys.items() if k == "co2"]
    assert btn.text() == "CO2"
    assert win.co2_view is None                       # made when first shown
    btn.click()
    assert win.mode() == "co2" and win.modes.currentWidget() is win.co2_view
    assert all(w.isHidden() for w in win._cnc_header)
    assert win.bar.isHidden()
    # arrows on this page never jog the mill, Escape never stops it for nothing
    ev = QKeyEvent(QEvent.KeyPress, Qt.Key_Left, Qt.NoModifier)
    assert win._jog_key(ev) is False
    stops = []
    monkeypatch.setattr(win.bar, "_stop", lambda: stops.append(1))
    win.eventFilter(win, QKeyEvent(QEvent.KeyPress, Qt.Key_Escape, Qt.NoModifier))
    win.eventFilter(win, QKeyEvent(QEvent.KeyRelease, Qt.Key_Escape, Qt.NoModifier))
    assert stops == []
    win.show_mode("cnc")
    assert win.mode() == "cnc" and not win.co2_view.head_timer.isActive()


def test_board_stencil_from_the_window_board(win, laser):
    win.load_folder(str(WROOM))
    win.show_mode("co2")
    page = win.co2_view
    folder, _name = win._co2_board()
    assert Path(folder) == WROOM
    assert page.add_board_stencil() is not None
    assert "47 paste holes" in page.notes.text()
