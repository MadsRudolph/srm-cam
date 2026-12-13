"""Raster engraving jobs for the GCC Spirit, as GCC's Windows driver makes them.

Ported from the gcc-spirit project (spirit/raster.py). Decoded 2026-12-13 from
tests/fixtures/gcc_spirit/raster-test-60mm-driver.gcc (driver Spirit 4.25-01,
printed from Paint) and an engraving measured on the bed:

* Units: ``ESC&u508D`` / ``ESC*t508R`` = 1/508 inch (0.05 mm) for positions
  AND pixels. The 692-pixel square came out 35 mm; ``*p1254X`` = 62.7 mm
  from the left edge (measured ~62), ``*p254Y`` = 12.7 mm from the back.
* ``*r{T}T`` = rows, ``*r{S}S`` = row width in pixels (padded to 32);
  ``*p{w}A *p{h}B`` = the image's width/height in pixels.
* ``ESC*b1M`` = this compression, ``ESC*r1A`` = start raster.
* Each row: ``ESC*b{n}W`` + n bytes of (count, byte) pairs, count 1..128,
  ended by ``00 00``. Bits MSB first, **1 = fire**.
* The laser engraves the whole bitmap it is sent: blank margins are swept
  too (a page-sized bitmap engraved a 43 cm stripe), so the bitmap is ALWAYS
  trimmed to the art.
* Pen tables as in vector jobs (P power, V speed per mille, I PPI) plus Z
  and T, copied as the driver sends them (meaning unknown).

Verified on the laser 2026-12-13 with our own job
(tests/fixtures/gcc_spirit/raster-F-test.gcc): an 'F' came out the right way
round at the right place, so the first row is the back edge and the first
pixel of a row the left. Not yet known: what Z/T/``!h2500T`` do, and the
closing relative ``*p`` move (kept only for the byte-exact test; omitted by
default).

A raster job is a job of its own: nothing here mixes it with the cut/score
vector job (layout.make_job), which is sent separately.
"""
from __future__ import annotations

import math

import numpy as np

ESC = "\x1b"
NPENS = 16
UNIT_MM = 25.4 / 508          # 0.05 mm: one position unit and one pixel
# The default engraving setting: what the verified 'F' test ran at. Its
# orientation and place were checked, not the depth on any material.
DEFAULT_ENGRAVE = {"power": 50, "speed": 50, "ppi": 400}
# A bitmap bigger than this (pixels) is refused: the bed at 508 dpi is
# 136 M pixels, and the laser sweeps every one of them.
MAX_PIXELS = 40_000_000


def _table(vals: list[int]) -> str:
    return "".join(f"{max(0, min(9999, v)):04d}" for v in vals)


def rle_row(row: bytes) -> bytes:
    """GCC's row compression: (count 1..128, byte) pairs, then 00 00."""
    out = bytearray()
    i = 0
    n = len(row)
    while i < n:
        j = i
        b = row[i]
        while j < n and row[j] == b and j - i < 128:
            j += 1
        out += bytes([j - i, b])
        i = j
    return bytes(out) + b"\0\0"


def pack_rows(bits) -> tuple[list[bytes], int, int]:
    """Rows of 0/1 pixels -> packed rows padded to 32 pixels, (rows, w, padded w).
    MSB = the leftmost pixel."""
    arr = np.asarray(bits, dtype=np.uint8)
    if arr.ndim != 2 or arr.shape[0] == 0 or arr.shape[1] == 0:
        raise ValueError("an engraving needs at least one pixel")
    h, w = arr.shape
    pw = (w + 31) // 32 * 32
    padded = np.zeros((h, pw), dtype=np.uint8)
    padded[:, :w] = arr != 0
    packed = np.packbits(padded, axis=1)
    return [r.tobytes() for r in packed], w, pw


def build_raster_job(bits, x_mm: float, y_mm: float, *, power: float = 50,
                     speed: float = 50, ppi: int = 400, name: str = "engrave",
                     air: bool = True, end_move: tuple[int, int] | None = None,
                     _pad_rows: list[bytes] | None = None) -> bytes:
    """Engrave ``bits`` (rows of 0/1, 1 = fire, one pixel = 0.05 mm, first row at
    the back, verified) with its top-left corner at (x_mm, y_mm) from the back-left corner.
    power/speed in %, all pens set alike (the driver's black pen = pen 1)."""
    if _pad_rows is None:
        rows, w, pw = pack_rows(bits)
    else:
        rows, w, pw = _pad_rows, len(bits[0]), len(_pad_rows[0]) * 8
    h = len(rows)
    x, y = round(x_mm / UNIT_MM), round(y_mm / UNIT_MM)
    P = [round(power * 10)] * NPENS
    V = [round(speed * 10)] * NPENS
    head = (
        f"{ESC}%-12345X{ESC}E{ESC}!r0A{ESC}!m{len(name)}N{name}"
        f"{ESC}!v16R{'1' * NPENS}"
        f"{ESC}!v64I{_table([ppi] * NPENS)}{ESC}!v64V{_table(V)}{ESC}!v64P{_table(P)}"
        f"{ESC}!v16D" + chr(2 if air else 0) * NPENS +
        f"{ESC}!v64Z{_table([500] * NPENS)}{ESC}!v64T{_table([50] * NPENS)}"
        f"{ESC}!h0A{ESC}!h2500T{ESC}*t508R{ESC}&u508D{ESC}!r0N{ESC}!r0E{ESC}%1A"
        f"{ESC}*p{w}A{ESC}*p{h}B{ESC}*p-0C{ESC}*p-0D{ESC}*p{x}E{ESC}*p{y}F{ESC}*v1M"
        f"{ESC}*p{x}X{ESC}*p{y}Y{ESC}*t1Y{ESC}!r0B{ESC}!r1M{ESC}!r0V"
        f"{ESC}!r500I{ESC}!r500K{ESC}!r500P{ESC}*t508R{ESC}&u508D{ESC}!m0S{ESC}!s0S{ESC}!r2D"
        f"{ESC}*r{h}T{ESC}*r{pw}S{ESC}*b1M{ESC}*r1A"
    ).encode("latin1")
    body = bytearray()
    for r in rows:
        c = rle_row(r)
        body += f"{ESC}*b{len(c)}W".encode() + c
    tail = f"{ESC}*rC{ESC}!r0D{ESC}*r1A{ESC}*rC{ESC}%1A"
    if end_move:
        tail += f"{ESC}*p{end_move[0]:+d}X{ESC}*p{end_move[1]:+d}Y{ESC}*r1A{ESC}*rC"
    tail += f"{ESC}E{ESC}%-12345X"
    return head + bytes(body) + tail.encode()


def bitmap_from_polygons(polys, px_mm: float = UNIT_MM):
    """Filled shapely polygons (mm, y down) -> (bits, x0_mm, y0_mm), trimmed to
    their bounding box. A pixel fires when its centre is inside (even-odd).
    ``bits`` is a numpy array of 0/1, rows from the back."""
    from shapely.geometry import LineString
    from shapely.ops import unary_union
    shape = unary_union(list(polys))
    if shape.is_empty:
        raise ValueError("nothing to engrave: no filled shapes")
    x0, y0, x1, y1 = shape.bounds
    # 1e-6: 10 mm is 200 pixels, not 201 for a float's last bit
    w = max(1, math.ceil((x1 - x0) / px_mm - 1e-6))
    h = max(1, math.ceil((y1 - y0) / px_mm - 1e-6))
    if w * h > MAX_PIXELS:
        raise ValueError(
            f"the engraving is {(x1 - x0):.0f} x {(y1 - y0):.0f} mm: too big for one "
            f"bitmap (the laser sweeps all of it). Engrave the parts one at a time.")
    bits = np.zeros((h, w), dtype=np.uint8)
    for j in range(h):
        yc = y0 + (j + 0.5) * px_mm
        seg = shape.intersection(LineString([(x0 - 1, yc), (x1 + 1, yc)]))
        for part in getattr(seg, "geoms", [seg]):
            if part.is_empty or part.geom_type != "LineString":
                continue
            a, b = sorted((part.coords[0][0], part.coords[-1][0]))
            i0 = max(0, math.ceil((a - x0) / px_mm - 0.5))
            i1 = min(w, math.floor((b - x0) / px_mm - 0.5) + 1)
            if i1 > i0:
                bits[j, i0:i1] = 1
    return bits, x0, y0


def fill_polygons(rings) -> list:
    """Closed polylines -> shapely polygons, filled even-odd: a ring inside
    another is a hole (the inside of an O), one inside that is filled again.
    Open polylines are not shapes and are left out."""
    from shapely.geometry import Polygon
    from shapely.ops import unary_union
    filled = None
    for r in rings:
        if len(r) < 3:
            continue
        (ax, ay), (bx, by) = r[0], r[-1]
        if math.hypot(ax - bx, ay - by) > 0.01:
            continue                        # open: a line, not a shape
        p = Polygon(r).buffer(0)
        if p.is_empty:
            continue
        filled = p if filled is None else filled.symmetric_difference(p)
    if filled is None or filled.is_empty:
        return []
    filled = unary_union([filled])
    return list(getattr(filled, "geoms", [filled]))


def engrave_job(parts, setting, *, name: str = "engrave", air: bool = True) -> bytes | None:
    """One raster job for every part's ``engrave`` lines, placed on the bed,
    or None when no part has any. ``setting``: a job.PenSetting (power %,
    speed %, ppi). The bitmap is trimmed to the box round all of them: parts
    far apart make a big box the head sweeps across."""
    polys = []
    for p in parts:
        rings = p.placed().get("engrave", [])
        polys.extend(fill_polygons(rings))
    if not polys:
        return None
    bits, x0, y0 = bitmap_from_polygons(polys)
    return build_raster_job(bits, x0, y0, power=setting.power, speed=setting.speed,
                            ppi=int(setting.ppi), name=name[:30], air=air)


def engrave_box(parts) -> tuple[float, float, float, float] | None:
    """(x0, y0, x1, y1) mm of the bitmap engrave_job would send, or None."""
    from shapely.ops import unary_union
    polys = [q for p in parts for q in fill_polygons(p.placed().get("engrave", []))]
    if not polys:
        return None
    return unary_union(polys).bounds
