"""Entry point.

Two things happen here that are easy to leave out and expensive to debug
without:

**A log file, opened before anything else is imported.** The installed
launcher is a ``pythonw`` GUI script with no console attached, so a traceback
raised while importing PySide6 or matplotlib goes to a stream nobody is
reading and the application simply fails to appear. Redirecting first means
every startup failure lands in ``Documents/SRM-CAM/gui2.log`` where it can be
read.

**A last-resort message box.** If the window cannot be built at all, the user
gets a dialog naming the log rather than nothing at all happening when they
double-click the shortcut.
"""
import os
import sys
import traceback
from pathlib import Path


def _log_path():
    env = os.environ.get("SRM_CAM_HOME")
    if env:
        root = Path(env)
    else:
        from gerber2rml import platform as plat
        root = plat.documents_dir() / "SRM-CAM"
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    return root / "gui2.log"


def _redirect_output():
    """Send stdout/stderr to the log when there is no console to write to."""
    try:
        interactive = sys.stdout is not None and sys.stdout.isatty()
    except (ValueError, OSError):
        interactive = False        # a closed stdout: the launcher case
    if interactive:
        return None
    path = _log_path()
    if path is None:
        return None
    try:
        f = open(path, "a", encoding="utf-8", buffering=1)
    except OSError:
        return None
    sys.stdout = sys.stderr = f
    # A crash in Qt or a driver kills the process before Python can say
    # anything; faulthandler still writes every thread's stack to the log.
    import datetime
    import faulthandler
    f.write("\n=== SRM-CAM started %s ===\n"
            % datetime.datetime.now().isoformat(timespec="seconds"))
    faulthandler.enable(file=f, all_threads=True)
    return path


def main(argv=None, *, start_on=None, start_dxf=None):
    """``start_on``: a laser job ("traces", "mask", "silk", "stencil") to
    open the window on, beside the rail - how ``srm-cam-laser`` starts - or
    "co2", the CO2 laser's page (``srm-cam-co2``).
    ``start_dxf``: a DXF of copper traces to open on the laser page."""
    log = _redirect_output()
    try:
        from PySide6.QtWidgets import QApplication
        from PySide6.QtGui import QFont
        from PySide6.QtCore import Qt, QTimer

        from gerber2rml import glconfig
        from gerber2rml.gui2 import theme, style
        from gerber2rml.gui2.window import MainWindow
    except Exception:
        traceback.print_exc()
        _panic("SRM-CAM could not start because a dependency failed to "
               "import.", log)
        return 1

    # Before the QApplication, not after: Qt reads these while it starts up.
    # Without it the 3D simulator opens blank on Windows and raises on Linux.
    if QApplication.instance() is None:
        glconfig.configure()

    app = QApplication.instance() or QApplication(list(argv or sys.argv))
    # The wheel scrolls the page; it never changes a value by accident.
    from gerber2rml.gui2 import wheelguard
    wheelguard.install(app)
    app.setApplicationName("SRM-CAM")
    app.setApplicationDisplayName("SRM-CAM")
    app.setOrganizationName("SRM-CAM")
    # The base font is the prose face; every other role is set through
    # theme.font() at the point of use, so the scale is applied rather than
    # inherited from whatever Qt picked.
    base = QFont(theme.BODY_FAMILY[0])
    base.setFamilies(theme.BODY_FAMILY)
    base.setPointSizeF(theme.SIZE_BODY * 0.75)
    app.setFont(base)

    # A board or setup on the command line goes to a window that is already
    # up, if there is one: that is how the KiCad plugin's button and a second
    # double-click both land in the copy that holds the serial port.
    from gerber2rml.gui2 import handoff
    wanted = handoff.paths_in(list(argv or sys.argv))
    if wanted:
        try:
            if handoff.forward(wanted[0]) is not None:
                return 0
        except Exception:                       # noqa: BLE001 - start anyway
            traceback.print_exc()

    from gerber2rml import platform as plat
    if plat.qt_style():
        app.setStyle(plat.qt_style())
    app.setStyleSheet(style.STYLESHEET + _arrow_rules(style))

    try:
        w = MainWindow()
        w.remember_board_choices = True
        w.project_ctl.restore_last()       # the project left open last time
        w.show()
        w.raise_()
        w.activateWindow()
    except Exception:
        traceback.print_exc()
        _panic("SRM-CAM could not build its window.", log)
        return 1
    # After the first paint, not before: a lab PC behind a captive portal
    # takes the whole timeout to fail, and that must never delay the window.
    # The KiCad offer first, once per plugin version and only where KiCad
    # is; the update probe after it, so the two never stack.
    # A setup or Gerber folder named on the command line opens as File ▸
    # Load or Open would.
    if wanted:
        QTimer.singleShot(0, lambda: w.open_from_outside(wanted[0]))
    if start_on or start_dxf:
        def _laser():
            if start_dxf:
                w.open_laser_dxf(start_dxf)
                return
            if start_on == "co2":
                w.show_mode("co2")          # srm-cam-co2: the GCC Spirit
                return
            key = f"laser_{start_on}"
            if w.plan is not None and w.plan.by_key(key) is not None:
                w.select_step(key)
            else:
                w.show_mode("laser")
        QTimer.singleShot(100, _laser)
    try:
        w._handoff = handoff.Server(w.open_from_outside, parent=w)
        w._handoff.listen()
    except Exception:                           # noqa: BLE001 - a nicety
        traceback.print_exc()
    QTimer.singleShot(800, w.maybe_offer_kicad_plugin)
    if not os.environ.get("SRM_CAM_NO_UPDATE_CHECK"):
        QTimer.singleShot(1500, w.start_update_check)
    return app.exec()


def _arrow_rules(style):
    """The drop-down and spin-box arrows as images, or "" if they cannot be
    written. Qt draws the stylesheet's CSS-border triangles as bars."""
    try:
        from PySide6.QtCore import QStandardPaths
        cache = QStandardPaths.writableLocation(
            QStandardPaths.CacheLocation) or ""
        return style.arrow_rules(Path(cache) / "arrows") if cache else ""
    except Exception:                           # noqa: BLE001 - cosmetic
        traceback.print_exc()
        return ""


def _panic(headline, log):
    """Say something, even when the application itself did not come up."""
    try:
        from PySide6.QtWidgets import QApplication, QMessageBox
        app = QApplication.instance() or QApplication([])
        box = QMessageBox(QMessageBox.Critical, "SRM-CAM", headline)
        box.setInformativeText(
            f"The details were written to:\n{log}" if log else
            "No log file could be opened either — run it from a terminal with "
            "`python -m gerber2rml.gui2` to see the error.")
        box.exec()
    except Exception:
        pass


if __name__ == "__main__":
    raise SystemExit(main())
