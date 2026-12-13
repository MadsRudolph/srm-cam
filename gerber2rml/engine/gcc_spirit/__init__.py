"""GCC LaserPro Spirit (CO2) driver: jobs, status, moves. Ported from the
gcc-spirit project (Linux, DTU, Dec 2026).

The laser is a USB printer (0f0b:8101, ``/dev/usb/lp0`` on Linux). Jobs are
SmartCONTROL-style PCL + HPGL: they move fast to the start and start by
themselves. A status question answers the head's X/Y between jobs (not while
one runs). Every job ends with a beep.
"""
from gerber2rml.engine.gcc_spirit.job import Layer, PenSetting, build_job, build_move_job  # noqa: F401

BED_MM = (740.0, 460.0)      # X, Y; Y = 0 is the back edge, as on the panel
