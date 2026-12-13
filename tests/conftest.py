"""Shared test setup: keep tests out of the user's real workspace.

The app keeps user data in Documents/SRM-CAM (dialog start dirs, the
tool-wear ledger, ...). SRM_CAM_HOME relocates all of it; pointing it at a
per-session temp dir means a test run never pollutes real mileage counters
or creates folders in Documents.

Nor does it reach the desktop: every window is drawn offscreen and no link
is opened in the browser. See the two notes below.
"""
import os

import pytest

# Offscreen, unconditionally. A desktop session sets QT_QPA_PLATFORM itself
# (Hyprland: "wayland;xcb"), and a setdefault left that in force: the whole
# suite opened and closed real windows on the developer's screen, both
# interfaces, one test after another. Set at import, before any test module
# makes its QApplication - the first interface's tests do that at import.
os.environ["QT_QPA_PLATFORM"] = "offscreen"


@pytest.fixture(autouse=True)
def _background_inline(monkeypatch):
    """The laser page's sums run where they are asked for, so a test sees the
    result the moment it makes the edit. test_gui2_background.py turns this
    off to test the thread pool itself."""
    from gerber2rml.gui2 import background
    monkeypatch.setattr(background, "INLINE", True)


@pytest.fixture(autouse=True)
def _no_desktop_urls(monkeypatch):
    """No test opens a browser tab or a file manager.

    The run sheet's feedback button, the update notice and Reveal all go
    through QDesktopServices.openUrl, and on a desktop that is the feedback
    page popping up in the developer's browser mid-run. A test that wants to
    see the call patches it again itself; that patch comes after this one.
    """
    try:
        from PySide6.QtGui import QDesktopServices
    except ImportError:
        return
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda *_a, **_k: True)


@pytest.fixture(autouse=True)
def _isolated_workspace(tmp_path_factory, monkeypatch):
    ws = tmp_path_factory.getbasetemp() / "srm-cam-workspace"
    monkeypatch.setenv("SRM_CAM_HOME", str(ws))
    yield


@pytest.fixture(autouse=True)
def _professional_mode(monkeypatch):
    """Run the suite against the FULL UI.

    Novice is the default mode on a fresh install (gerber2rml/gui/mode.py), and
    it hides most of what these tests assert on — job parameter forms, the
    double-sided controls, the machine dock. Pinning Professional here keeps
    every existing test meaning exactly what it says. The Novice behaviour has
    its own tests in test_mode.py, which opt back out of this fixture by
    setting the variable themselves.

    Using the env override rather than the stored preference is deliberate: it
    also keeps the test run from writing to the developer's real QSettings.
    """
    monkeypatch.setenv("SRM_CAM_MODE", "pro")


@pytest.fixture(scope="session", autouse=True)
def _isolated_qsettings(tmp_path_factory):
    """Keep every QSettings the suite touches out of the developer's registry.

    Both interfaces construct ``QSettings("SRM-CAM", ...)`` for the remembered
    folders, the tier and the mode. In the native format on Windows that is
    HKCU, and every test that loaded a fixture folder wrote it there as the
    last-used Gerber folder - so the next REAL export dialog opened in a pytest
    temp directory full of fixtures. Pointing the default format at INI files
    under the session's temp dir catches every construction in the process,
    with the product code untouched.
    """
    from PySide6.QtCore import QSettings
    d = tmp_path_factory.getbasetemp() / "qsettings"
    d.mkdir(parents=True, exist_ok=True)
    QSettings.setDefaultFormat(QSettings.IniFormat)
    QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, str(d))
    # The explicit (organization, application) constructor still uses Native
    # format, even after setDefaultFormat. Isolate that overload as well.
    QSettings.setPath(QSettings.NativeFormat, QSettings.UserScope, str(d))
    yield


@pytest.fixture(autouse=True)
def _let_closed_windows_die():
    """Delete the windows a test left behind, once it is over.

    A closed QMainWindow is not a deleted one, and every second-interface
    window schedules zero-delay timers whose callbacks hold it. Ninety such
    windows were alive by the time the first-interface tests ran, and its
    first test - which sets the APPLICATION stylesheet - then re-polished
    every widget in all of them: five minutes and more of one test.

    Pending timers are fired first, while the windows are still valid, so
    nothing runs later on a deleted object.
    """
    yield
    from PySide6.QtCore import QCoreApplication, QEvent
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance()
    if app is None:
        return
    for _ in range(3):
        app.processEvents()
    for w in app.topLevelWidgets():
        if not w.isVisible():
            w.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    app.processEvents()
    # What the test left in reference cycles is collected here, on the main
    # thread. Left to chance, the collector runs on whichever thread is
    # allocating - a laser page's worker - and a Qt object destroyed there
    # leaves the main thread's timers and filters pointing at freed memory
    # (an intermittent segfault, 2026-11-19).
    import gc
    gc.collect()


@pytest.fixture(scope="session")
def qt_app():
    """One offscreen QApplication for the whole session.

    Qt allows exactly one, and it must outlive every widget any test builds, so
    it is session-scoped and never torn down. Added for the gui2 tests; the
    older GUI tests make their own at module import and are unaffected.
    """
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    return app


@pytest.fixture(autouse=True)
def _pads_as_boxes(request, monkeypatch):
    """Run the suite on the pad shapes its fixtures were made with.

    The loader used to draw oval and rounded pads as their bounding boxes,
    which invents copper in the corners - and with it the thirteen "shorts"
    on tests/fixtures/mosfet_test that the narrow-gap tests are written
    around, and the golden files. The app now loads true shapes
    (gerber2rml.loader.PAD_SHAPES); these tests are about what is done with
    a short once there is one, so they keep the board that has them. Tests
    marked ``exact_pads`` see the loader as the app does.
    """
    if "exact_pads" in request.keywords:
        yield
        return
    from gerber2rml import loader
    monkeypatch.setattr(loader, "PAD_SHAPES", "boxes")
    yield


@pytest.fixture(autouse=True)
def _machine_link_present(request, monkeypatch):
    """Run the suite as if the host had the machine link.

    Same argument as ``_professional_mode`` above: the link is the default on
    the platform this program was written for, and hundreds of these tests
    call a machine-control handler directly and assert on what it did. Off
    Windows those handlers now stop at ``_no_link()``, which puts up a modal
    QMessageBox - and a modal with nobody to click it does not fail, it hangs.
    A whole afternoon of the suite timing out on Linux, one test at a time,
    is what this fixture is for.

    Pinning it here rather than skipping keeps every one of those tests
    meaning exactly what it says on any host, which is the same reason
    platform.py takes an injected platform instead of branching on
    sys.platform. An EXPLICIT platform still resolves honestly, so the tests
    that pass "linux" or "win32" are unaffected, and the ones that gate the UI
    monkeypatch capabilities themselves - after this fixture, so they win.
    """
    if "host_capabilities" in request.keywords:
        yield                      # this test is ABOUT the honest default
        return
    from gerber2rml import platform as plat
    real = plat.capabilities
    monkeypatch.setattr(
        plat, "capabilities",
        lambda platform=None: real(plat.WINDOWS if platform is None else platform))
    yield


@pytest.fixture(autouse=True)
def _no_real_co2_laser(monkeypatch):
    """No test reaches the GCC Spirit CO2 laser. On a machine with it plugged
    in, /dev/usb/lp0 IS the laser, and a stray byte can lock it up until it
    is power-cycled. Discovery finds nothing, and every function that opens
    a node fails the test instead. A test that wants a laser fakes one."""
    from gerber2rml.engine.gcc_spirit import device

    def refuse(*_a, **_k):
        raise AssertionError("a test tried to open the real CO2 laser")
    monkeypatch.setattr(device, "find_lasers", lambda: [])
    for name in ("_send", "_read_status", "machine_settings"):
        monkeypatch.setattr(device, name, refuse)
    monkeypatch.setattr(device.os, "open", _guarded_open(device.os.open))


def _guarded_open(real_open):
    def guarded(path, *a, **k):
        if str(path).startswith("/dev/usb/"):
            raise AssertionError(f"a test tried to open {path}")
        return real_open(path, *a, **k)
    return guarded
