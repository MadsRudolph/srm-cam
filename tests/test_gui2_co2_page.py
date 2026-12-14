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
    texts = [p.problem_list.item(i).text() for i in range(p.problem_list.count())]
    assert any("ruler" in x for x in texts) and p.problem_list.isVisibleTo(p)
    assert id(p.items[0].part) in p._bad                  # tinted on the bed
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
    assert len(p.items) == 1                      # put there by itself on showing
    p.items[0].setSelected(True)
    p.delete()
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


# ------------------------------------------------------------ engraving
MOSFET = Path(__file__).parent / "fixtures" / "mosfet_test"


def _is_raster(job: bytes) -> bool:
    return b"\x1b*r1A" in job and b"\x1b*b1M" in job


def test_text_is_engraved_in_a_raster_job(app, laser, monkeypatch):
    p = page(app)
    part = p.add_text("AO", 10)
    assert part is not None and part.mode == "engrave"
    w, h = part.size()
    assert 9 < h < 12                                  # capitals 10 mm, O overshoots a bit
    assert p.problems() == []
    assert p.send_btn.text().startswith("Send to laser")        # one job only
    jobs = p.build_jobs()
    assert [w for w, _ in jobs] == ["engraving"] and _is_raster(jobs[0][1])
    assert p.build() is None                           # no cut job
    asked = []
    monkeypatch.setattr(co2_page.dialogs, "confirm",
                        lambda _w, _h, text, _l: asked.append(text) or True)
    p.send()
    assert "engrave: power 50 %" in asked[0] and "STARTS BY ITSELF" in asked[0]
    assert len(laser.sent) == 1 and _is_raster(laser.sent[0][0])
    p.close()


def test_text_button_asks_for_the_text(app, monkeypatch):
    monkeypatch.setattr(co2_page.QInputDialog, "getText", lambda *a, **k: ("Hej", True))
    monkeypatch.setattr(co2_page.QInputDialog, "getDouble", lambda *a, **k: (6.0, True))
    p = page(app)
    from PySide6.QtWidgets import QAbstractButton
    (btn,) = [b for b in p.findChildren(QAbstractButton) if b.text() == "Text…"]
    btn.click()
    assert len(p.items) == 1 and p.items[0].part.name == "Hej"
    p.close()


def test_engrave_then_cut_is_sent_in_two_steps(app, laser, monkeypatch):
    p = page(app)
    p.add_parts([square()])
    p.add_text("HI", 8)
    assert p.send_btn.text().startswith("Send engraving (1 of 2)")
    asked = []
    monkeypatch.setattr(co2_page.dialogs, "confirm",
                        lambda _w, _h, text, _l: asked.append(text) or True)
    p.send()
    assert "step 1 of 2" in asked[-1] and "click Send again" in asked[-1]
    assert len(laser.sent) == 1 and _is_raster(laser.sent[0][0])
    assert p.send_btn.text().startswith("Send cuts (2 of 2)")
    p.send()
    assert "step 2 of 2" in asked[-1]
    assert len(laser.sent) == 2 and decode(laser.sent[1][0]).moves
    assert not _is_raster(laser.sent[1][0])
    assert p.send_btn.text().startswith("Send engraving (1 of 2)")
    # moving a part after step 1 starts again from the engraving
    p.send()
    p.items[0].setPos(p.items[0].part.x + 10, p.items[0].part.y)
    assert p.send_btn.text().startswith("Send engraving (1 of 2)")
    p.close()


def test_engrave_and_cut_save_as_two_files(app, tmp_path, monkeypatch):
    p = page(app)
    p.add_parts([square()])
    p.add_text("X", 5)
    out = tmp_path / "j.gcc"
    monkeypatch.setattr(co2_page.QFileDialog, "getSaveFileName", lambda *a, **k: (str(out), ""))
    p.save_job()
    assert decode(out.read_bytes()).moves
    assert _is_raster((tmp_path / "j-engrave.gcc").read_bytes())
    assert "engraving first" in p.notes.text()
    p.close()


def test_lines_box_sets_a_part_to_engrave(app, laser):
    p = page(app)
    p.add_parts([square()])
    p.scene.clearSelection()
    p.items[0].setSelected(True)
    p.mode.setCurrentIndex(co2_page.MODES.index("engrave"))
    assert p.items[0].part.mode == "engrave"
    assert [w for w, _ in p.build_jobs()] == ["engraving"]
    p.close()


def test_engravings_far_apart_are_warned(app, laser):
    p = page(app)
    p.add_text("A", 5)
    p.add_text("B", 5)
    p.items[1].setPos(600, 400)
    assert any("sweeps" in s for s in p.problems())
    p.close()


def test_board_silk_is_engraved_with_its_outline_a_guide(app, laser):
    p = page(app, board=lambda: (MOSFET, "buck"))
    assert p.silk_btn.isEnabled()
    part = p.add_board_silk()
    assert part is not None and "silkscreen shapes" in p.notes.text()
    assert set(part.local()) == {"engrave", "guide"}
    assert p.problems() == []
    assert [w for w, _ in p.build_jobs()] == ["engraving"]
    p.close()


def test_board_silk_without_a_board(app):
    p = page(app)
    assert not p.silk_btn.isEnabled()
    assert p.add_board_silk() is None
    assert "Gerber folder" in p.notes.text()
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


def test_a_loaded_board_puts_its_stencil_on_the_bed_by_itself(app, laser, tmp_path):
    import shutil
    other = tmp_path / "other"
    shutil.copytree(WROOM, other)
    loaded = [(WROOM, "wroom")]
    p = page(app, board=lambda: loaded[0])
    assert [it.part.name for it in p.items] == ["wroom stencil"]
    assert p.material.currentText() == materials.STENCIL_MATERIAL
    p.refresh_status()                            # the same board: not added twice
    assert len(p.items) == 1
    loaded[0] = (other, "other")                  # another board: it takes the place
    p.refresh_status()
    assert [it.part.name for it in p.items] == ["other stencil"]
    p.items[0].setSelected(True)                  # deleted by hand: stays gone
    p.delete()
    p.refresh_status()
    assert p.items == []
    p.close()


def test_a_board_without_paste_adds_nothing(app, laser, tmp_path):
    import shutil
    bare = tmp_path / "bare"
    bare.mkdir()
    for f in WROOM.iterdir():
        if "Paste" not in f.name:
            shutil.copy(f, bare / f.name)
    p = page(app, board=lambda: (bare, "bare"))
    assert p.items == []
    assert p.stencil_btn.isEnabled()              # the button still says why, when pressed
    p.close()


def test_hidden_page_waits_until_shown(app, laser):
    p = co2_page.Co2Page(board=lambda: (WROOM, "wroom"))
    p.refresh_status()
    assert p.items == []
    p.show()
    app.processEvents()
    assert len(p.items) == 1
    p.close()


# ------------------------------------------------------------ zoom & pan
def test_wheel_zoom_about_the_cursor_and_fit(app):
    from PySide6.QtCore import QPoint
    p = page(app)
    v = p.view
    assert v.fit_mode
    z0 = v.zoom()
    spot = QPoint(200, 150)
    before = v.mapToScene(spot)
    v.zoom_by(3, spot)
    assert not v.fit_mode and abs(v.zoom() / z0 - 3) < 0.01
    after = v.mapToScene(spot)
    assert abs(after.x() - before.x()) < 1 and abs(after.y() - before.y()) < 1
    p.resize(1300, 850)                            # zoomed: a resize keeps the zoom
    app.processEvents()
    assert abs(v.zoom() / z0 - 3) < 0.01
    v.pan_by(50, 0)
    assert v.mapToScene(spot).x() > after.x()
    p.fit_btn.click()
    assert v.fit_mode and "100 %" in p.zoom_label.text()
    p.close()


# ------------------------------------------------------------ undo / redo
def test_undo_redo_add_move_delete_rotate(app):
    p = page(app)
    assert not p.undo_btn.isEnabled()
    p.add_parts([square()])
    p.items[0].setSelected(True)
    p.begin_drag()
    p.items[0].setPos(50, 60)
    p.end_drag()
    p.rotate()
    p.items[0].setSelected(True)
    p.delete()
    assert p.items == [] and p.undo_btn.isEnabled()
    p.do_undo()                                   # the delete
    assert len(p.items) == 1 and p.items[0].part.rot == 90
    p.do_undo()                                   # the turn
    assert p.items[0].part.rot == 0
    p.do_undo()                                   # the drag
    assert (p.items[0].part.x, p.items[0].part.y) != (50, 60)
    p.do_undo()                                   # the add
    assert p.items == []
    p.do_redo()
    p.do_redo()
    assert (p.items[0].part.x, p.items[0].part.y) == (50, 60)
    assert p.redo_btn.isEnabled()
    p.close()


def test_ctrl_z_on_the_page(app):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    p = page(app)
    p.add_parts([square()])
    p.view.setFocus()
    QTest.keyClick(p.view, Qt.Key_Z, Qt.ControlModifier)
    assert p.items == []
    QTest.keyClick(p.view, Qt.Key_Y, Qt.ControlModifier)
    assert len(p.items) == 1
    p.close()


# ------------------------------------------------------------ drawing
def _drag(view, a, b, mod=None):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    mod = mod or Qt.NoModifier
    pa, pb = view.mapFromScene(*a), view.mapFromScene(*b)
    QTest.mousePress(view.viewport(), Qt.LeftButton, mod, pa)
    QTest.mouseMove(view.viewport(), pb)
    QTest.mouseRelease(view.viewport(), Qt.LeftButton, mod, pb)


def test_drag_out_a_rectangle(app):
    p = page(app)
    p.pick_tool("rect")
    assert p.tool_buttons["rect"].isChecked()
    _drag(p.view, (100, 100), (140, 120))
    assert len(p.items) == 1
    part = p.items[0].part
    assert part.params["kind"] == "rect" and part.mode == "cut"
    w, h = part.size()
    assert abs(w - 40) < 1.5 and abs(h - 20) < 1.5          # snapped to 1 mm
    assert abs(part.x - 100) < 1.5 and abs(part.y - 100) < 1.5
    assert p.view.tool is None and p.tool_buttons["select"].isChecked()
    assert p.items[0].isSelected()
    p.do_undo()
    assert p.items == []
    p.close()


def test_shift_drag_makes_a_circle(app):
    from PySide6.QtCore import Qt
    p = page(app)
    p.pick_tool("ellipse")
    _drag(p.view, (100, 100), (140, 120), Qt.ShiftModifier)
    w, h = p.items[0].part.size()
    assert abs(w - h) < 0.01 and w > 35
    p.close()


def test_click_types_the_size_and_edit_shape_changes_it(app, monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from gerber2rml.gui2 import co2_dialogs
    monkeypatch.setattr(co2_dialogs, "ask_shape",
                        lambda _w, prm: dict(prm, w=30.0, h=12.0, r=4.0))
    p = page(app)
    p.pick_tool("rounded")
    QTest.mouseClick(p.view.viewport(), Qt.LeftButton, Qt.NoModifier,
                     p.view.mapFromScene(200, 200))
    part = p.items[0].part
    assert part.params == {"kind": "rounded", "w": 30.0, "h": 12.0, "r": 4.0}
    assert abs(part.size()[0] - 30) < 1e-6
    monkeypatch.setattr(co2_dialogs, "ask_shape", lambda _w, prm: dict(prm, w=50.0))
    assert p.shape_btn.isEnabled()
    p.edit_shape()
    assert abs(p.items[0].part.size()[0] - 50) < 1e-6
    p.do_undo()
    assert abs(p.items[0].part.size()[0] - 30) < 1e-6
    p.close()


def test_line_tool_clicks_points_double_click_ends(app):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    p = page(app)
    p.pick_tool("line")
    vp = p.view.viewport()
    for pt in ((50, 50), (90, 50)):
        QTest.mouseClick(vp, Qt.LeftButton, Qt.NoModifier, p.view.mapFromScene(*pt))
    last = p.view.mapFromScene(90, 80)
    QTest.mouseClick(vp, Qt.LeftButton, Qt.NoModifier, last)
    QTest.mouseDClick(vp, Qt.LeftButton, Qt.NoModifier, last)
    assert len(p.items) == 1
    (pl,) = p.items[0].part.raw["#ff0000"]
    assert len(pl) == 3 and pl[0] != pl[-1]                  # open
    p.close()


# ------------------------------------------------------------ editing lines
def test_delete_one_side_of_a_drawn_rectangle(app):
    p = page(app)
    part = p.add_drawn({"kind": "rect", "w": 40, "h": 20}, (100, 100))
    item = p.items[0]
    p.edit_lines(item)
    tool = p.view.tool
    assert isinstance(tool, co2_page.EditTool)
    # click the right side, half way down
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    QTest.mouseClick(p.view.viewport(), Qt.LeftButton, Qt.NoModifier,
                     p.view.mapFromScene(140, 110))
    assert len(tool.lines) == 1
    p.delete()                                   # the Delete key's action
    (pl,) = part.raw["#ff0000"]
    assert len(pl) == 4 and pl[0] != pl[-1]      # three sides, open
    assert part.params is None                   # no longer "a rectangle"
    assert (round(part.x, 6), round(part.y, 6)) == (100, 100)   # stays put
    assert p.build() is not None                 # an open path still cuts
    p.do_undo()
    assert len(p.items[0].part.raw["#ff0000"][0]) == 5
    p.close()


def test_shift_delete_drops_a_whole_path(app):
    p = page(app)
    part = Part("two", {"#ff0000": [rect(0, 0, 20, 20), rect(5, 5, 8, 8)]})
    p.add_parts([part])
    item = p.items[0]
    p.edit_lines(item)
    tool = p.view.tool
    tool.lines = [("#ff0000", 1, 0)]                 # a side of the small square
    tool.delete(whole=True)
    assert p.items[0].part.raw == {"#ff0000": [rect(0, 0, 20, 20)]}
    p.close()


def test_engraved_part_with_an_opened_shape_says_so(app):
    p = page(app)
    p.add_text("O", 10)
    item = p.items[0]
    p.edit_lines(item)
    p.view.tool.lines = [("engrave", 0, 0)]
    p.view.tool.delete()
    assert "open lines" in p.notes.text()
    p.close()


def test_drag_a_corner(app):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    p = page(app)
    p.view.zoom_by(4, p.view.mapFromScene(110, 110))
    p.add_drawn({"kind": "rect", "w": 20, "h": 20}, (100, 100))
    p.edit_lines(p.items[0])
    vp = p.view.viewport()
    QTest.mousePress(vp, Qt.LeftButton, Qt.NoModifier, p.view.mapFromScene(120, 120))
    QTest.mouseMove(vp, p.view.mapFromScene(125, 130))
    QTest.mouseRelease(vp, Qt.LeftButton, Qt.NoModifier, p.view.mapFromScene(125, 130))
    w, h = p.items[0].part.size()
    assert (round(w), round(h)) == (25, 30)
    assert (round(p.items[0].part.x), round(p.items[0].part.y)) == (100, 100)
    p.do_undo()
    assert [round(v) for v in p.items[0].part.size()] == [20, 20]
    p.close()


# ------------------------------------------------------------ size, angle, mirror
def test_size_fields_keep_proportions_and_take_sums(app):
    p = page(app)
    p.add_drawn({"kind": "rect", "w": 40, "h": 20}, (100, 100))
    assert p.lock.isChecked()
    p.sw.lineEdit().setText("80")
    p.sw.interpretText()
    part = p.items[0].part
    assert [round(v, 6) for v in part.size()] == [80, 40]
    assert part.params["w"] == 80                     # redrawn, not stretched
    p.lock.setChecked(False)
    p.sh.lineEdit().setText("+5")
    p.sh.interpretText()
    assert [round(v, 6) for v in part.size()] == [80, 45]
    p.do_undo()
    assert [round(v, 6) for v in p.items[0].part.size()] == [40, 20]
    p.close()


def test_angle_field_turns_about_the_centre(app):
    p = page(app)
    p.add_parts([square(s=20)])
    p.items[0].setPos(100, 100)
    part = p.items[0].part
    c0 = part.centre()
    p.sang.setValue(45)
    assert part.rot == 45
    assert all(abs(a - b) < 1e-6 for a, b in zip(part.centre(), c0))
    assert abs(part.size()[0] - 20 * 2 ** 0.5) < 1e-6
    p.rotate()                                         # +90 from there
    assert part.rot == 135
    p.close()


def test_mirror_button(app):
    p = page(app)
    p.add_drawn({"kind": "line", "points": [(0, 0), (10, 0), (10, 5)]}, (100, 100))
    p.mirror_h_btn.click()
    part = p.items[0].part
    assert part.sx == -1 and "mirrored" in p.sel_size.text()
    p.close()


def test_drag_the_corner_handle_and_the_knob(app):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    p = page(app)
    p.add_drawn({"kind": "rect", "w": 40, "h": 20}, (100, 100))
    grip = p.handles.grips["se"]
    assert grip.isVisible()
    vp = p.view.viewport()
    a = p.view.mapFromScene(140, 120)
    b = p.view.mapFromScene(160, 140)
    QTest.mousePress(vp, Qt.LeftButton, Qt.NoModifier, a)
    QTest.mouseMove(vp, b)
    QTest.mouseRelease(vp, Qt.LeftButton, Qt.NoModifier, b)
    w, h = p.items[0].part.size()
    assert abs(w - 60) < 2 and abs(h - 40) < 2
    p.do_undo()
    assert [round(v) for v in p.items[0].part.size()] == [40, 20]
    # the knob: a quarter turn round the centre
    p.items[0].setSelected(True)
    knob = p.handles.grips["rot"]
    centre = p.items[0].part.centre()
    start = knob.mapToScene(knob.rect().center())
    p.handles.grab("rot", start)
    from PySide6.QtCore import QPointF
    dx, dy = start.x() - centre[0], start.y() - centre[1]
    p.handles.drag(QPointF(centre[0] - dy, centre[1] + dx), Qt.ShiftModifier)
    p.handles.drop()
    assert round(p.items[0].part.rot) == 90
    p.close()


def test_send_button_and_confirm_show_a_rough_time(app, laser, monkeypatch):
    p = page(app)
    p.add_parts([square()])
    assert "about" in p.send_btn.text()
    asked = []
    monkeypatch.setattr(co2_page.dialogs, "confirm",
                        lambda _w, _h, text, _l: asked.append(text) or False)
    p.send()
    assert "time: about" in asked[0]
    p.close()


def test_part_name_is_not_drawn_on_the_bed(app):
    from PySide6.QtWidgets import QGraphicsSimpleTextItem
    p = page(app)
    p.add_parts([square("my part")])
    it = p.items[0]
    assert not any(isinstance(c, QGraphicsSimpleTextItem) for c in it.childItems())
    assert it.toolTip() == "my part"
    p.close()


# ------------------------------------------------------------ the panel, both-sides stencils
def both_sides(tmp_path):
    import shutil
    d = tmp_path / "both"
    shutil.copytree(WROOM, d)
    (d / "wroom_coupon-F_Paste.gtp").write_bytes((d / "wroom_coupon-B_Paste.gbp").read_bytes())
    return d


def test_the_panel_follows_the_selection(app):
    p = page(app)
    assert p.sheet_sec.isVisibleTo(p) and not p.part_sec.isVisibleTo(p)
    p.add_parts([square("a"), square("b")])
    p.scene.clearSelection()
    p.items[0].setSelected(True)
    assert p.part_sec.isVisibleTo(p) and not p.sheet_sec.isVisibleTo(p)
    p.items[1].setSelected(True)
    assert p.multi_sec.isVisibleTo(p) and "2 parts" in p.multi_label.text()
    # only the rows the job uses
    assert not p.pen_rows["cut"][1].isHidden() and p.pen_rows["engrave"][1].isHidden()
    p.close()


def test_problem_click_selects_the_part(app):
    p = page(app)
    p.add_parts([square("a"), square("b")])
    p.items[1].setPos(p.items[0].part.x, p.items[0].part.y)
    p.scene.clearSelection()
    rows = [p.problem_list.item(i) for i in range(p.problem_list.count())]
    (ov,) = [r for r in rows if "overlaps" in r.text()]
    p.on_problem_clicked(ov)
    assert len(p.selected()) == 1
    p.close()


def test_a_board_with_paste_on_both_sides(app, laser, tmp_path):
    d = both_sides(tmp_path)
    p = page(app, board=lambda: (d, "wroom"))
    names = sorted(it.part.name for it in p.items)       # both put there by themselves
    assert names == ["wroom bottom stencil", "wroom top stencil"]
    assert p.problems() == []                            # side by side, no overlap
    p._sync_stencil_menu()
    assert all(a.isEnabled() for a in p.stencil_menu.actions())
    # the panel shows the side and can switch it
    top = [it for it in p.items if "top" in it.part.name][0]
    p.scene.clearSelection()
    top.setSelected(True)
    assert p.stencil_box.isVisibleTo(p) and p.side_label.text() == "Top"
    p.switch_stencil_side()
    assert top.part.params["side"] == "bottom" and top.part.name == "wroom bottom stencil"
    p.do_undo()
    assert p.items[[i for i, it in enumerate(p.items) if "top" in it.part.name][0]].part \
        .params["side"] == "top"
    p.close()


def test_menu_picks_one_side_and_another_board_replaces_all(app, laser, tmp_path):
    d = both_sides(tmp_path)
    loaded = [(d, "wroom")]
    p = page(app, board=lambda: loaded[0])
    assert len(p.items) == 2
    loaded[0] = (WROOM, "plain")                         # bottom only
    p.refresh_status()
    assert [it.part.name for it in p.items] == ["plain stencil"]
    p.items[0].setSelected(True)
    p.delete()
    loaded[0] = (d, "wroom")
    p.refresh_status()                                   # a new board: both, by themselves
    assert len(p.items) == 2
    for it in p.items:
        it.setSelected(True)
    p.delete()
    p.add_board_stencil("top")
    assert [it.part.params["side"] for it in p.items] == ["top"]
    p.close()


def test_shrinking_a_selected_stencil(app, laser):
    from shapely.geometry import Polygon
    p = page(app, board=lambda: (WROOM, "wroom"))
    it = p.items[0]
    p.scene.clearSelection()
    it.setSelected(True)
    area = lambda: sum(Polygon(pl).area for pl in it.part.raw["#ff0000"])
    full = area()
    p.shrink_kind.setCurrentIndex(1)
    p.shrink_val.setValue(20)
    assert abs(area() / full - 0.64) < 0.01 and it.part.params["shrink_pct"] == 20
    p.close()


def test_stencil_size_is_locked_until_unlocked(app, laser):
    p = page(app, board=lambda: (WROOM, "wroom"))
    it = p.items[0]
    p.scene.clearSelection()
    it.setSelected(True)
    assert not p.sw.isEnabled() and not p.handles.grips["se"].isVisible()
    assert p.handles.grips["rot"].isVisible()          # turning is fine
    p.stencil_unlock.setChecked(True)
    assert p.sw.isEnabled() and p.handles.grips["se"].isVisible()
    p.close()


def test_imported_parts_scale_evenly(app):
    p = page(app)
    p.add_parts([Part("dxf", {"#ff0000": [rect(0, 0, 40, 20)]})])
    p.items[0].setSelected(True)
    assert p.lock.isChecked() and not p.lock.isEnabled()
    p.sw.setValue(80)
    assert [round(v, 6) for v in p.items[0].part.size()] == [80, 40]
    p.close()


def test_corner_radius_handle_and_field(app):
    from PySide6.QtCore import QPointF, Qt
    p = page(app)
    p.add_drawn({"kind": "rounded", "w": 40, "h": 20, "r": 3}, (100, 100))
    d = p.handles.grips["radius"]
    assert d.isVisible() and abs(d.pos().x() - 103) < 1e-6
    p.handles.grab("radius", d.pos())
    p.handles.drag(QPointF(108, 100), Qt.NoModifier)
    assert p.handles.readout.isVisible() and "corner" in p.handles.readout.text()
    p.handles.drop()
    assert p.items[0].part.params["r"] == 8 and p.sr.value() == 8
    p.sr.setValue(2)
    assert p.items[0].part.params["r"] == 2
    p.do_undo()
    assert p.items[0].part.params["r"] == 8
    p.close()


def test_deleting_a_side_says_plain_lines(app):
    p = page(app)
    p.add_drawn({"kind": "rect", "w": 40, "h": 20}, (100, 100))
    p.edit_lines(p.items[0])
    p.view.tool.lines = [("#ff0000", 0, 0)]
    p.view.tool.delete()
    assert "now plain lines" in p.notes.text()
    p.close()


def test_right_click_menu_on_parts(app):
    p = page(app)
    p.add_parts([square("a"), square("b")])
    for it in p.items:
        it.setSelected(True)
    m = p.build_part_menu(p.items[0])
    names = [a.text() for a in m.actions()]
    assert {"Duplicate", "Rotate 90°", "Mirror left-right", "Lines", "Delete"} <= set(names)
    assert "Edit lines" not in names                       # two picked: not one part's lines
    acts = m.actions()    # keep the actions: PySide6 6.11.1 drops a.menu() with them
    (lines,) = [a.menu() for a in acts if a.text() == "Lines"]
    [a for a in lines.actions() if a.text() == "Score"][0].trigger()
    assert all(it.part.mode == "score" for it in p.items)
    [a for a in m.actions() if a.text() == "Duplicate"][0].trigger()
    assert len(p.items) == 4
    p.close()


def test_nudge_with_arrows_when_parts_are_picked(app, laser):
    p = page(app)
    p.refresh_head()
    p.add_parts([square()])
    p.items[0].setPos(50, 50)
    p.items[0].setSelected(True)
    p.arrow(1, 0)
    p.arrow(0, 10)
    assert (p.items[0].part.x, p.items[0].part.y) == (51, 60)
    assert laser.sent == [] and not p.jog_timer.isActive()   # the head stays put
    p.scene.clearSelection()
    p.arrow(1, 0)
    assert p.jog_timer.isActive()                             # nothing picked: the head
    p.jog_timer.stop()
    p.close()


# ------------------------------------------------------------ second batch
def test_select_all_align_distribute_centre(app):
    p = page(app)
    p.add_parts([square("a", 10), square("b", 20), square("c", 10)])
    for it, (x, y) in zip(p.items, ((50, 50), (100, 80), (200, 60))):
        it.setPos(x, y)
    p.select_all()
    assert len(p.selected()) == 3
    p.align("top")
    assert {it.part.y for it in p.items} == {50}
    p.distribute("x")
    xs = sorted((it.part.x, it.part.size()[0]) for it in p.items)
    gaps = [b[0] - (a[0] + a[1]) for a, b in zip(xs, xs[1:])]
    assert abs(gaps[0] - gaps[1]) < 1e-6
    p.do_undo()
    p.do_undo()
    assert sorted(it.part.y for it in p.items) == [50, 60, 80]
    p.scene.clearSelection()
    p.items[0].setSelected(True)
    p.centre_on_sheet()
    c = p.items[0].part.centre()
    assert (round(c[0], 6), round(c[1], 6)) == (300, 200)
    p.close()


def test_dragging_snaps_to_other_parts_and_shows_guides(app):
    p = page(app)
    p.snap.setCurrentIndex(0)                         # grid off: only smart snapping
    p.add_parts([square("a", 20), square("b", 10)])
    p.items[0].setPos(100, 100)
    p.items[1].setPos(300, 300)
    p.scene.clearSelection()
    p.begin_drag()
    p.items[1].setPos(120.4, 200)                     # close to a's right edge
    assert p.items[1].part.x == 120
    assert not p.guides.path().isEmpty()
    p.end_drag()
    assert p.guides.path().isEmpty()
    p.close()


def test_layout_file_round_trip(app, tmp_path):
    p = page(app)
    p.add_drawn({"kind": "rounded", "w": 30, "h": 20, "r": 4}, (100, 100))
    p.add_text("Hi", 6)
    p.kerf.setValue(0.33)
    fn = p.save_layout(str(tmp_path / "x.co2.json"))
    p.close()
    q = page(app)
    assert q.open_layout(fn)
    assert len(q.items) == 2 and q.items[0].part.params["r"] == 4
    assert abs(q.kerf.value() - 0.33) < 1e-9
    q.do_undo()                                        # opening is one step
    assert q.items == []
    q.close()


def test_autosave_is_offered_back(app):
    p = page(app)
    p.add_drawn({"kind": "rect", "w": 10, "h": 10}, (100, 100))
    p.autosave()
    p.close()
    q = page(app)
    assert q.restore_btn.isVisibleTo(q) and "1 parts" in q.restore_btn.text()
    q.restore_session()
    assert [it.part.params["kind"] for it in q.items] == ["rect"]
    assert not q.restore_btn.isVisibleTo(q)
    q.close()


def test_a_part_with_its_own_settings(app):
    p = page(app)
    p.add_parts([square("a"), square("b")])
    p.scene.clearSelection()
    p.items[1].setSelected(True)
    p.own_on.setChecked(True)
    p.own_spins["cut"][0].setValue(42)
    assert p.items[1].part.pens["cut"]["power"] == 42
    assert "own power" in p.sel_size.text()
    d = decode(p.build())
    assert len({m[0] for m in d.moves if m[1]}) == 2          # two pens burn
    p.do_undo()
    p.do_undo()
    assert p.items[1].part.pens is None
    p.close()


# ------------------------------------------------------------ operation per path
def click(view, scene_pt, mod=None):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    pt = view.mapFromScene(*scene_pt)
    QTest.mouseClick(view.viewport(), Qt.LeftButton, mod or Qt.NoModifier, pt)


def lid_part():
    return Part("lid", {"CUT": [rect(0, 0, 60, 40), rect(10, 10, 20, 20),
                                [(30, 30), (50, 30)]]})


def test_click_a_selected_part_again_picks_one_path(app):
    from gerber2rml.gui2.vcanvas.tools import EditTool
    p = page(app)
    p.add_parts([lid_part()])
    it = p.items[0]
    p.scene.clearSelection()
    x0, y0 = it.pos().x(), it.pos().y()
    click(p.view, (x0 + 30, y0 + 25))                        # inside: the part
    assert p.selected() == [it] and p.view.tool is None
    assert "all 3 paths" in p.op_what.text()
    click(p.view, (x0 + 10, y0 + 15))                        # again, on the hole's side
    assert isinstance(p.view.tool, EditTool)
    assert p.view.tool.paths() == [("CUT", 1)]
    assert "1 path of lid" in p.op_what.text()
    p.close()


def test_keys_set_the_operation_of_the_picked_path_and_undo(app):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    p = page(app)
    p.add_parts([lid_part()])
    it = p.items[0]
    p.edit_lines(it)
    p.view.tool.pick_paths([("CUT", 1)])
    QTest.keyClick(p.view, Qt.Key_4)                          # Raster
    assert it.part.raw["CUT|engrave"] == [rect(10, 10, 20, 20)]
    assert p.view.tool.paths() == [("CUT|engrave", 0)]       # still picked where it went
    assert p.op_buttons["engrave"].isChecked()
    QTest.keyClick(p.view, Qt.Key_3)                          # Engrave (deeper line)
    assert "CUT|etch" in it.part.raw and "CUT|engrave" not in it.part.raw
    p.do_undo()
    assert "CUT|engrave" in p.items[0].part.raw
    p.do_undo()
    assert set(p.items[0].part.raw) == {"CUT"}
    p.close()


def test_raster_is_refused_for_an_open_path(app):
    p = page(app)
    p.add_parts([lid_part()])
    it = p.items[0]
    p.edit_lines(it)
    p.view.tool.pick_paths([("CUT", 2)])
    assert not p.op_buttons["engrave"].isEnabled()
    assert "open" in p.op_buttons["engrave"].toolTip()
    p.set_op("engrave")
    assert set(it.part.raw) == {"CUT"}
    assert "open path" in p.notes.text()
    p.close()


def test_whole_parts_menu_and_same_layer(app):
    p = page(app)
    p.add_parts([lid_part(), square("b")])
    p.select_all()
    p.set_op("score")
    assert all(set(i.part.local()) == {"score"} for i in p.items)
    p.scene.clearSelection()
    p.items[0].setSelected(True)
    m = p.build_part_menu(p.items[0])
    acts = m.actions()    # keep the actions: PySide6 6.11.1 drops a.menu() with them
    ops = [a for a in acts if a.text() == "Operation"][0].menu()
    score = [a for a in ops.actions() if a.text() == "Score"][0]
    assert score.isChecked()
    [a for a in ops.actions() if a.text().startswith("Back to")][0].trigger()
    assert set(p.items[0].part.raw) == {"CUT"}
    p.select_same_layer(p.items[0])
    assert len(p.view.tool.paths()) == 3
    p.close()


def test_mixed_operations_send_engrave_score_cut_in_order(app, laser, tmp_path):
    from gerber2rml.engine.gcc_spirit.layout import set_path_ops
    p = page(app)
    part = lid_part()
    raw = set_path_ops(part.raw, [("CUT", 2)], "etch")[0]
    part.set_raw(raw)
    p.add_parts([part])
    jobs = dict(p.build_jobs())
    assert set(jobs) == {"cuts"}
    names = [l.name for l in plan_layers_of(p)]
    assert names == ["etch", "cut"]
    p.close()


def plan_layers_of(p):
    from gerber2rml.engine.gcc_spirit.layout import plan_layers
    return plan_layers([it.part for it in p.items], p.settings())


# ------------------------------------------------------------ importing drawings
IMP = Path(__file__).parent / "fixtures" / "co2_import"


def test_import_says_size_and_fixes(app):
    p = page(app)
    p.add_files([str(IMP / "loose_rect_mm.dxf"), str(IMP / "shapes_mm.svg")])
    assert len(p.items) == 2
    text = p.notes.text()
    assert "loose_rect_mm.dxf: 40.0 × 20.0 mm" in text and "joined" in text
    assert "shapes_mm.svg: 100.0 × 50.0 mm" in text
    p.close()


def test_unitless_dxf_asks_once_and_inch_fix(app, monkeypatch):
    asked = []
    monkeypatch.setattr(co2_page, "ask_unitless", lambda parent, name: asked.append(name) or "mm")
    p = page(app)
    p.add_files([str(IMP / "rect_unitless.dxf")])
    p.add_files([str(IMP / "rect_unitless.dxf")])
    assert asked == ["rect_unitless.dxf"]                    # remembered after the first
    it = p.items[-1]
    p.scene.clearSelection()
    it.setSelected(True)
    assert p.units_box.isVisibleTo(p)
    p.inch_btn.click()
    w, h = it.part.size()
    assert (round(w, 3), round(h, 3)) == (25.4, 12.7)
    p.do_undo()
    assert round(p.items[-1].part.size()[0], 3) == 1.0
    p.close()


def test_layer_table_sets_and_remembers_operations(app):
    p = page(app)
    p.add_files([str(IMP / "curves_layers.dxf")])
    it = p.items[0]
    p.scene.clearSelection()
    it.setSelected(True)
    assert set(p.layer_boxes) == {"CUT", "ENGRAVE", "HOLES"}
    box = p.layer_boxes["HOLES"]
    box.setCurrentIndex(box.findData("guide"))
    assert p.items[0].part.op_of("HOLES") == "guide"
    assert p.layer_memory()["HOLES"] == "ignore"
    p.add_files([str(IMP / "curves_layers.dxf")])            # the next import remembers
    assert p.items[-1].part.op_of("HOLES") == "guide"
    p.close()


def test_split_into_separate_parts_from_the_menu(app):
    p = page(app)
    p.add_files([str(IMP / "blocks.dxf")])
    it = p.items[0]
    p.scene.clearSelection()
    it.setSelected(True)
    m = p.build_part_menu(it)
    [a for a in m.actions() if a.text() == "Split into separate parts"][0].trigger()
    assert len(p.items) == 2 and len(p.selected()) == 2
    p.do_undo()
    assert len(p.items) == 1
    p.close()


def test_open_recent_lists_imports(app):
    p = page(app)
    p.add_files([str(IMP / "px_96dpi.svg")])
    p.fill_recent()
    names = [a.text() for a in p.recent_menu.actions()]
    assert names[0] == "px_96dpi.svg"
    p.recent_menu.actions()[0].trigger()
    assert len(p.items) == 2
    p.close()


# ------------------------------------------------------------ the Make menu
def test_holes_one_grid_and_ring(app, monkeypatch):
    from gerber2rml.gui2 import co2_dialogs
    p = page(app)
    ans = {"name": "M3 hole (3.4)", "pattern": "grid", "cols": 3, "rows": 2, "dx": 10, "dy": 8,
           "n": 6, "radius": 20}
    monkeypatch.setattr(co2_dialogs, "ask_holes", lambda parent, names: dict(ans))
    p.add_holes()
    part = p.items[-1].part
    assert len(part.raw["#ff0000"]) == 6
    assert [round(v, 2) for v in part.size()] == [23.4, 11.4]
    ans["pattern"] = "ring"
    p.add_holes()
    assert len(p.items[-1].part.raw["#ff0000"]) == 6
    ans["pattern"] = "one"
    p.add_holes()
    assert p.items[-1].part.params["kind"] == "ellipse"
    p.close()


def test_test_grid_keeps_its_layout_and_settings(app, monkeypatch):
    from gerber2rml.gui2 import co2_dialogs
    p = page(app)
    monkeypatch.setattr(co2_dialogs, "ask_test_grid", lambda parent, ops: {
        "op": "cut", "power": (20, 60, 2), "speed": (1, 3, 3), "size": 10, "labels": True})
    p.add_test_grid()
    squares = [it.part for it in p.items if it.part.pens]
    assert len(squares) == 6
    xs = sorted({round(q.x, 3) for q in squares})
    assert len(xs) == 3 and len({round(b - a, 3) for a, b in zip(xs, xs[1:])}) == 1
    names = [l.name for l in plan_layers_of(p)]
    assert len([n for n in names if n.startswith("cut ")]) == 6
    p.close()


def test_grid_copy_offset_and_combine(app, monkeypatch):
    from gerber2rml.gui2 import co2_dialogs
    p = page(app)
    p.add_parts([square("a", 10)])
    monkeypatch.setattr(co2_dialogs, "ask_grid", lambda parent: (2, 2, 5, 5))
    p.grid_copy()
    assert len(p.items) == 4
    a, b = p.items[0], p.items[1]
    assert round(b.part.x - a.part.x, 6) == 15
    monkeypatch.setattr(co2_dialogs, "ask_number", lambda *a, **k: 2.0)
    p.scene.clearSelection()
    a.setSelected(True)
    p._placing = True
    a.setPos(100, 100)                                     # clear of the bed's edge
    p._placing = False
    p.offset_part()
    assert [round(v, 1) for v in p.items[-1].part.size()] == [14.0, 14.0]
    assert round(p.items[-1].part.x, 3) == round(a.part.x - 2, 3)
    # union of the 14 mm outline and the square inside it: just the outline
    p.scene.clearSelection()
    a.setSelected(True)
    p.items[-1].setSelected(True)
    n = len(p.items)
    p.combine("union")
    assert len(p.items) == n - 1
    assert [round(v, 1) for v in p.items[-1].part.size()] == [14.0, 14.0]
    p.do_undo()
    assert len(p.items) == n
    p.close()


def test_subtract_keeps_the_first_picked(app):
    p = page(app)
    p.add_parts([square("big", 20), square("small", 6)])
    big, small = p.items
    small.setPos(big.pos().x() + 7, big.pos().y() + 7)
    p.scene.clearSelection()
    big.setSelected(True)
    small.setSelected(True)
    p.combine("difference")
    part = p.items[-1].part
    assert len(part.raw["#ff0000"]) == 2 and part.name.startswith("big")
    p.close()


def test_picture_part_is_engraved(app, monkeypatch, tmp_path):
    from PySide6.QtGui import QColor, QImage
    from gerber2rml.gui2 import co2_dialogs
    img = QImage(40, 20, QImage.Format_RGB32)
    img.fill(QColor("white"))
    for x in range(20):
        for y in range(20):
            img.setPixelColor(x, y, QColor("black"))
    fn = tmp_path / "logo.png"
    img.save(str(fn))
    monkeypatch.setattr(co2_dialogs, "ask_image", lambda parent, w, h: {
        "w": 30, "threshold": 128, "dither": False, "invert": False})
    p = page(app)
    p.add_picture(str(fn))
    part = p.items[-1].part
    assert part.image is not None and [round(v, 3) for v in part.size()] == [30, 15]
    jobs = dict(p.build_jobs())
    assert "engraving" in jobs
    p.close()


def test_cut_order_numbers_holes_before_outlines(app):
    p = page(app)
    p.add_parts([lid_part()])
    p.order_btn.click()
    nums = [it for it in p._order_items if hasattr(it, "text") and it.text().isdigit()]
    assert [t.text() for t in nums] == ["1", "2", "3"]
    first = nums[0].pos() - p.items[0].pos()
    last = nums[-1].pos() - p.items[0].pos()
    assert (round(first.x()), round(first.y())) == (10, 10)      # the hole first
    assert (round(last.x()), round(last.y())) == (0, 0)          # the outline last
    assert "3 lines in burn order" in p.notes.text()
    p.order_btn.click()
    assert p._order_items == []
    p.close()


def test_stencil_frame_and_outline_from_the_panel(app, laser):
    p = page(app, board=lambda: (WROOM, "wroom"))
    it = p.items[0]
    p.scene.clearSelection()
    it.setSelected(True)
    p.frame_mm.setValue(10)
    assert [round(v, 2) for v in it.part.size()] == [60, 56]
    assert len(it.part.raw["#ff0000"]) == 47 + 5
    p.outline_kind.setCurrentIndex(1)
    assert "guide" in it.part.raw and it.part.params["frame_mm"] == 10
    p.pins.setChecked(False)
    assert len(it.part.raw["#ff0000"]) == 47 + 1
    p.close()


# ------------------------------------------------------------ polish
def test_material_thickness_tint_and_confirm_warnings(app, laser):
    p = page(app)
    p.material.setCurrentText("acrylic-5mm")
    assert p.thick.value() == 5
    tint = p.sheet_item.brush().color()
    p.material.setCurrentText("mdf-3mm")
    assert p.thick.value() == 3 and p.sheet_item.brush().color() != tint
    p.add_parts([square()])
    text = p.confirm_text()
    assert "3 mm thick" in text and "not tested" in text and "Never PVC" in text
    p.material.setCurrentText("acrylic-3mm")
    assert "not tested" not in p.confirm_text()
    p.close()


def test_rename_and_delete_own_material(app, monkeypatch):
    from PySide6.QtWidgets import QInputDialog
    from gerber2rml.gui2 import dialogs
    p = page(app)
    co2_page.save_material("my-ply-4mm", dict(p.mats["acrylic-3mm"], verified=False))
    p._reload_materials("my-ply-4mm")
    assert p.mat_delete.isEnabled() and p.thick.value() == 4
    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: ("ply-4mm", True))
    p.rename_material()
    assert "ply-4mm" in p.mats and "my-ply-4mm" not in p.mats
    monkeypatch.setattr(dialogs, "confirm", lambda *a, **k: True)
    p.delete_material()
    assert "ply-4mm" not in p.mats
    p.material.setCurrentText("acrylic-3mm")
    assert not p.mat_delete.isEnabled()
    p.close()


def test_shortcuts_overlay_lists_the_keys(app):
    p = page(app)
    html = p.shortcuts_html()
    for k in ("Ctrl+A", "Raster (fill)", "Shift+Delete", "Space + drag"):
        assert k in html
    p.show_shortcuts()
    assert p._shortcuts_dialog.isVisible()
    p._shortcuts_dialog.close()
    p.close()


def test_measure_tool(app):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from gerber2rml.gui2.vcanvas.tools import MeasureTool, measure_words
    assert measure_words((0, 0), (30, 40)).startswith("50.00 mm")
    p = page(app)
    QTest.keyClick(p.view, Qt.Key_M)
    assert isinstance(p.view.tool, MeasureTool)
    _drag(p.view, (100, 100), (130, 140))
    assert "Measured: 50.00 mm" in p.notes.text()
    QTest.keyClick(p.view, Qt.Key_Escape)
    assert p.view.tool is None
    p.close()
