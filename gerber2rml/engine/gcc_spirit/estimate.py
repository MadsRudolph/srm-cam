"""How long a job will take, roughly, before it is sent.

A vector layer: the length burned (times its passes) at its speed, plus the
moves between paths at travel speed. An engraving: one sweep per pixel row
(0.05 mm) across the trimmed bitmap and a little beyond, plus a turn at each
end.

TO BE MEASURED ON THE LASER: the constants below are the Spirit's published
top speed and guesses for the rest; nobody has timed a job on DTU's laser
yet. Time a known job (a 100 mm square at 10 % speed, and a 20 x 20 mm
engraving) and put the real numbers here. Until then the page calls the
result "about".
"""
from __future__ import annotations

import math

# --- calibration: TO BE MEASURED ON THE LASER --------------------------------
VECTOR_MM_S_AT_100 = 2032.0   # head speed at 100 % (GCC: 80 in/s); assumed linear in %
TRAVEL_MM_S = 1000.0          # pen-up moves between paths (the 0 % travel pen)
CORNER_S = 0.002              # slowing down for each corner of a cut
RASTER_MM_S_AT_100 = 2032.0   # engraving sweep speed at 100 %
RASTER_ROW_MM = 0.05          # one bitmap row (raster.UNIT_MM)
RASTER_OVERRUN_MM = 10.0      # the head runs past each end of a row to turn
RASTER_TURN_S = 0.03          # turning round at the end of a row
JOB_START_S = 5.0             # homing / getting going
# -----------------------------------------------------------------------------


def _length(pl) -> float:
    return sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(pl, pl[1:]))


def vector_seconds(layers) -> float:
    """Seconds for job.Layer objects (as layout.plan_layers gives them)."""
    t = 0.0
    pos = (0.0, 0.0)
    for lay in layers:
        v = max(1e-3, VECTOR_MM_S_AT_100 * lay.setting.speed / 100.0)
        for _ in range(max(1, lay.passes)):
            for pl in lay.polylines:
                if len(pl) < 2:
                    continue
                t += math.hypot(pl[0][0] - pos[0], pl[0][1] - pos[1]) / TRAVEL_MM_S
                t += _length(pl) / v + CORNER_S * (len(pl) - 1)
                pos = pl[-1]
    return t


def raster_seconds(box, speed_pct: float) -> float:
    """Seconds to engrave the bitmap ``box`` (x0, y0, x1, y1 mm) at ``speed_pct``."""
    if not box:
        return 0.0
    w, h = box[2] - box[0], box[3] - box[1]
    rows = max(1, math.ceil(h / RASTER_ROW_MM))
    v = max(1e-3, RASTER_MM_S_AT_100 * speed_pct / 100.0)
    return rows * ((w + 2 * RASTER_OVERRUN_MM) / v + RASTER_TURN_S)


def job_seconds(layers=(), engrave_box=None, engrave_speed: float = 50.0) -> float:
    t = vector_seconds(layers) + raster_seconds(engrave_box, engrave_speed)
    return t + JOB_START_S if t > 0 else 0.0


def words(seconds: float) -> str:
    """'about 40 s', 'about 3 min', 'about 1 h 20 min'."""
    if seconds <= 0:
        return ""
    if seconds < 60:
        return f"about {max(5, round(seconds / 5) * 5):.0f} s"
    m = round(seconds / 60)
    if m < 60:
        return f"about {m} min"
    return f"about {m // 60} h {m % 60:02d} min"
