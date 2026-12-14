"""Shapes drawn on the CO2 page, and editing the lines of any part (no Qt).

A drawn shape is a recipe, ``params``: ``{"kind": "rect", "w": 40, "h": 20}``
and so on (see KINDS). ``make(params)`` turns it into polylines with the
bounding box's top-left at (0, 0), y down, mm. The Part keeps the recipe, so
the shape can be given another size or corner radius after it is drawn; once
its lines are edited by hand the recipe no longer says what it is and is
dropped.

Line editing works on a part's ``raw`` drawing (colour -> polylines), any
part: drawn, a DXF/SVG, a stencil. A line is addressed by
``(colour, polyline index, segment index)``; segment ``i`` runs from point
``i`` to point ``i + 1``. Deleting one side of a closed shape leaves the rest
as ONE open path that starts and ends where the side was. Open paths can be
cut or scored; they enclose nothing, so they cannot be engraved (filled).
"""
from __future__ import annotations

import math

Point = tuple[float, float]
Polyline = list[Point]
CUT = "#ff0000"
CHORD_MM = 0.01           # how far a curve's straight pieces may stray from it

# kind -> (button words, the numbers its recipe takes)
KINDS = {
    "rect": ("Rectangle", ("w", "h")),
    "rounded": ("Rounded rectangle", ("w", "h", "r")),
    "ellipse": ("Circle / ellipse", ("w", "h")),
    "polygon": ("Polygon", ("w", "h", "sides")),
    "slot": ("Slot", ("w", "h")),
    "line": ("Line / polyline", ("points",)),
}


# ---------------------------------------------------------------- shapes
def arc_steps(r: float, sweep: float = 2 * math.pi, chord: float = CHORD_MM) -> int:
    """Straight pieces for an arc of radius ``r`` that stray < ``chord`` from it."""
    if r <= chord:
        return max(1, math.ceil(sweep / (math.pi / 2)))
    step = 2 * math.acos(max(-1.0, 1 - chord / r))
    return max(4, math.ceil(sweep / step))


def _arc(cx, cy, r, a0, a1) -> Polyline:
    n = arc_steps(r, abs(a1 - a0))
    return [(cx + r * math.cos(a0 + (a1 - a0) * k / n), cy + r * math.sin(a0 + (a1 - a0) * k / n))
            for k in range(n + 1)]


def rect(w: float, h: float) -> Polyline:
    return [(0.0, 0.0), (w, 0.0), (w, h), (0.0, h), (0.0, 0.0)]


def rounded_rect(w: float, h: float, r: float) -> Polyline:
    """Corners rounded to ``r`` (at most half the short side)."""
    r = max(0.0, min(r, w / 2, h / 2))
    if r <= 1e-9:
        return rect(w, h)
    # clockwise on the bed (y down): top edge left to right first
    pts: Polyline = []
    for cx, cy, a0 in ((w - r, r, -math.pi / 2), (w - r, h - r, 0.0),
                       (r, h - r, math.pi / 2), (r, r, math.pi)):
        arc = _arc(cx, cy, r, a0, a0 + math.pi / 2)
        if pts and _same(pts[-1], arc[0]):
            arc = arc[1:]
        pts.extend(arc)
    pts.append(pts[0])
    return _clean(pts)


def ellipse(w: float, h: float) -> Polyline:
    a, b = w / 2, h / 2
    n = -(-arc_steps(max(a, b)) // 4) * 4       # a corner at each extreme: fills w x h
    pts = [(a + a * math.cos(2 * math.pi * k / n), b + b * math.sin(2 * math.pi * k / n))
           for k in range(n)]
    return pts + [pts[0]]


def polygon(sides: int, w: float, h: float) -> Polyline:
    """A regular polygon with ``sides`` corners, a point at the top,
    stretched to fill ``w`` x ``h``."""
    n = max(3, int(sides))
    raw = [(math.sin(2 * math.pi * k / n), -math.cos(2 * math.pi * k / n)) for k in range(n)]
    x0, x1 = min(p[0] for p in raw), max(p[0] for p in raw)
    y0, y1 = min(p[1] for p in raw), max(p[1] for p in raw)
    pts = [((x - x0) / (x1 - x0) * w, (y - y0) / (y1 - y0) * h) for x, y in raw]
    return pts + [pts[0]]


def slot(w: float, h: float) -> Polyline:
    """A stadium: a rectangle with fully rounded ends along its long side."""
    return rounded_rect(w, h, min(w, h) / 2)


def make(params: dict) -> list[Polyline]:
    """The polylines of a recipe, bounding box top-left at (0, 0)."""
    kind = params.get("kind")
    w = max(0.01, float(params.get("w", 10)))
    h = max(0.01, float(params.get("h", 10)))
    if kind == "rect":
        return [rect(w, h)]
    if kind == "rounded":
        return [rounded_rect(w, h, float(params.get("r", 2)))]
    if kind == "ellipse":
        return [ellipse(w, h)]
    if kind == "polygon":
        return [polygon(int(params.get("sides", 6)), w, h)]
    if kind == "slot":
        return [slot(w, h)]
    if kind == "line":
        pts = [tuple(map(float, p)) for p in params.get("points", [])]
        if len(pts) < 2:
            raise ValueError("a line needs two points")
        x0, y0 = min(p[0] for p in pts), min(p[1] for p in pts)
        return [[(x - x0, y - y0) for x, y in pts]]
    raise ValueError(f"unknown shape {kind!r}")


def resized(params: dict, w: float, h: float) -> dict:
    """The same recipe at ``w`` x ``h`` (a line's points stretched to fit)."""
    out = dict(params)
    if params.get("kind") == "line":
        pts = make(params)[0]
        bw = max(p[0] for p in pts) or 1.0
        bh = max(p[1] for p in pts) or 1.0
        out["points"] = [(x * (w / bw if bw > 1e-9 else 1), y * (h / bh if bh > 1e-9 else 1))
                         for x, y in pts]
    else:
        out["w"], out["h"] = w, h
    return out


def describe(params: dict) -> str:
    kind = params.get("kind")
    label = KINDS.get(kind, (str(kind),))[0]
    if kind == "line":
        return f"{label}, {len(params.get('points', []))} points"
    text = f"{label} {float(params['w']):g} × {float(params['h']):g} mm"
    if kind == "rounded":
        text += f", r {float(params.get('r', 0)):g}"
    if kind == "polygon":
        text += f", {int(params.get('sides', 6))} sides"
    return text


def shape_raw(params: dict, colour: str = CUT) -> dict[str, list[Polyline]]:
    return {colour: make(params)}


# ---------------------------------------------------------------- lines
def _same(a: Point, b: Point, tol: float = 1e-6) -> bool:
    return abs(a[0] - b[0]) <= tol and abs(a[1] - b[1]) <= tol


def _clean(pl: Polyline) -> Polyline:
    """Repeated points dropped."""
    out = [pl[0]] if pl else []
    for p in pl[1:]:
        if not _same(p, out[-1]):
            out.append(p)
    return out


def is_closed(pl: Polyline, tol: float = 0.01) -> bool:
    return len(pl) >= 4 and math.hypot(pl[0][0] - pl[-1][0], pl[0][1] - pl[-1][1]) <= tol


def segments(pl: Polyline) -> int:
    return max(0, len(pl) - 1)


def delete_segments(pl: Polyline, idx) -> list[Polyline]:
    """``pl`` without the segments ``idx``: what is left, as open paths.

    A closed ring loses its join first: it is "unrolled" so the open path
    starts right after the first deleted segment and runs round to it, so
    deleting one side of a rectangle leaves ONE three-sided path."""
    idx = {i for i in idx if 0 <= i < segments(pl)}
    if not idx:
        return [list(pl)]
    n = segments(pl)
    if is_closed(pl):
        first = min(idx)
        # walk round from the point after the first deleted segment
        order = [(first + 1 + k) % n for k in range(n)]          # segment numbers
        pieces, cur = [], []
        for seg in order:
            a, b = pl[seg], pl[seg + 1]
            if seg in idx:
                if len(cur) >= 2:
                    pieces.append(cur)
                cur = []
                continue
            if not cur:
                cur = [a]
            cur.append(b)
        if len(cur) >= 2:
            pieces.append(cur)
        return pieces
    pieces, cur = [], [pl[0]]
    for seg in range(n):
        if seg in idx:
            if len(cur) >= 2:
                pieces.append(cur)
            cur = [pl[seg + 1]]
        else:
            cur.append(pl[seg + 1])
    if len(cur) >= 2:
        pieces.append(cur)
    return pieces


def delete_node(pl: Polyline, i: int) -> list[Polyline]:
    """``pl`` without point ``i``: its two neighbours are joined by a straight
    line (an end point of an open path just goes). A ring of three corners
    that loses one is left as the one open line between the other two."""
    closed = is_closed(pl)
    if closed:
        ring = pl[:-1]
        i %= len(ring)
        ring = ring[:i] + ring[i + 1:]
        if len(ring) < 3:
            return [ring] if len(ring) == 2 else []
        return [ring + [ring[0]]]
    out = pl[:i] + pl[i + 1:]
    return [out] if len(out) >= 2 else []


def move_node(pl: Polyline, i: int, to: Point) -> Polyline:
    """Point ``i`` moved to ``to`` (a ring's first and last point together)."""
    out = list(pl)
    out[i] = to
    if is_closed(pl) and i in (0, len(pl) - 1):
        out[0] = out[-1] = to
    return out


def point_segment_distance(p: Point, a: Point, b: Point) -> float:
    dx, dy = b[0] - a[0], b[1] - a[1]
    L2 = dx * dx + dy * dy
    t = 0.0 if L2 <= 1e-18 else max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / L2))
    return math.hypot(p[0] - (a[0] + t * dx), p[1] - (a[1] + t * dy))


def nearest_segment(lines: dict[str, list[Polyline]], p: Point, tol: float):
    """``(colour, polyline, segment)`` of the line nearest ``p`` within ``tol``,
    or None."""
    best, got = tol, None
    for col, pls in lines.items():
        for i, pl in enumerate(pls):
            xs = [q[0] for q in pl]
            ys = [q[1] for q in pl]
            if (p[0] < min(xs) - tol or p[0] > max(xs) + tol
                    or p[1] < min(ys) - tol or p[1] > max(ys) + tol):
                continue
            for k in range(len(pl) - 1):
                d = point_segment_distance(p, pl[k], pl[k + 1])
                if d <= best:
                    best, got = d, (col, i, k)
    return got


def nearest_node(lines: dict[str, list[Polyline]], p: Point, tol: float):
    """``(colour, polyline, point)`` of the corner nearest ``p`` within ``tol``."""
    best, got = tol, None
    for col, pls in lines.items():
        for i, pl in enumerate(pls):
            for k, q in enumerate(pl):
                d = math.hypot(q[0] - p[0], q[1] - p[1])
                if d <= best:
                    best, got = d, (col, i, k)
    return got


def run_of(pl: Polyline, seg: int, angle_deg: float = 1.0) -> list[int]:
    """The segments that carry on in a straight line through ``seg``: a curve
    is many short pieces, one side of a rectangle is one, and clicking one
    piece of a long straight side means the whole side."""
    n = segments(pl)
    if n == 0:
        return []

    def heading(k):
        a, b = pl[k], pl[k + 1]
        return math.atan2(b[1] - a[1], b[0] - a[0])

    def straight(k1, k2):
        d = abs((heading(k1) - heading(k2) + math.pi) % (2 * math.pi) - math.pi)
        return d <= math.radians(angle_deg)

    closed = is_closed(pl)
    out = [seg]
    k = seg
    while True:
        nk = k + 1 if k + 1 < n else (0 if closed else None)
        if nk is None or nk == seg or not straight(k, nk):
            break
        out.append(nk)
        k = nk
    k = seg
    while True:
        pk = k - 1 if k > 0 else (n - 1 if closed else None)
        if pk is None or pk in out or not straight(k, pk):
            break
        out.append(pk)
        k = pk
    return sorted(out)


def delete_lines(raw: dict[str, list[Polyline]], picks) -> dict[str, list[Polyline]]:
    """``raw`` without the segments ``picks`` ((colour, polyline, segment)),
    a new dict (``raw`` is left as it was)."""
    by: dict[tuple[str, int], set[int]] = {}
    for col, i, k in picks:
        by.setdefault((col, i), set()).add(k)
    out = {}
    for col, pls in raw.items():
        new = []
        for i, pl in enumerate(pls):
            if (col, i) in by:
                new.extend(delete_segments(pl, by[(col, i)]))
            else:
                new.append(pl)
        if new:
            out[col] = new
    return out


def delete_paths(raw: dict[str, list[Polyline]], picks) -> dict[str, list[Polyline]]:
    """``raw`` without the whole polylines ``picks`` ((colour, polyline, ...))."""
    gone = {(p[0], p[1]) for p in picks}
    out = {}
    for col, pls in raw.items():
        keep = [pl for i, pl in enumerate(pls) if (col, i) not in gone]
        if keep:
            out[col] = keep
    return out


def delete_nodes(raw: dict[str, list[Polyline]], picks) -> dict[str, list[Polyline]]:
    """``raw`` without the points ``picks`` ((colour, polyline, point))."""
    by: dict[tuple[str, int], set[int]] = {}
    for col, i, k in picks:
        by.setdefault((col, i), set()).add(k)
    out = {}
    for col, pls in raw.items():
        new = []
        for i, pl in enumerate(pls):
            ks = by.get((col, i))
            if not ks:
                new.append(pl)
                continue
            pieces = [pl]
            # highest index first, so the others keep their numbers
            for k in sorted(ks, reverse=True):
                pieces = [q for pc in pieces for q in delete_node(pc, k)] if len(pieces) == 1 \
                    else pieces
            new.extend(pieces)
        if new:
            out[col] = new
    return out


def set_node(raw: dict[str, list[Polyline]], pick, to: Point) -> dict[str, list[Polyline]]:
    col, i, k = pick
    out = dict(raw)
    pls = list(out[col])
    pls[i] = move_node(pls[i], k, to)
    out[col] = pls
    return out


def open_paths(raw: dict[str, list[Polyline]]) -> int:
    return sum(1 for pls in raw.values() for pl in pls if not is_closed(pl))


# ---------------------------------------------------------------- booleans, offset
def _closed_rings(pls):
    return [pl for pl in pls if is_closed(pl)]


def to_shape(pls):
    """Closed polylines as one shapely shape, filled even-odd (a ring in a
    ring is a hole). Open lines are left out."""
    from shapely.geometry import Polygon
    from shapely.ops import unary_union
    filled = None
    for r in _closed_rings(pls):
        p = Polygon(r).buffer(0)
        if p.is_empty:
            continue
        filled = p if filled is None else filled.symmetric_difference(p)
    if filled is None:
        from shapely.geometry import GeometryCollection
        return GeometryCollection()
    return unary_union([filled])


def rings_of(shape) -> list[Polyline]:
    """Every ring (outlines and holes) of a shapely (multi)polygon."""
    out = []
    for p in getattr(shape, "geoms", [shape]):
        if p.is_empty or p.geom_type != "Polygon":
            continue
        out.append([tuple(c) for c in p.exterior.coords])
        out.extend([tuple(c) for c in r.coords] for r in p.interiors)
    return out


def boolean(shapes_pls: list[list[Polyline]], op: str) -> list[Polyline]:
    """``op`` ("union", "difference", "intersection") of shapes given as
    lists of closed polylines (bed coordinates); difference takes the rest
    away from the first. Returns the rings of the result."""
    geoms = [to_shape(pls) for pls in shapes_pls]
    geoms = [g for g in geoms if not g.is_empty]
    if not geoms:
        return []
    out = geoms[0]
    for g in geoms[1:]:
        if op == "union":
            out = out.union(g)
        elif op == "difference":
            out = out.difference(g)
        elif op == "intersection":
            out = out.intersection(g)
        else:
            raise ValueError(op)
    return rings_of(out)


def offset(pls: list[Polyline], d: float, round_corners: bool = True) -> list[Polyline]:
    """Lines ``d`` mm outside the shape (inside when negative). An open line
    becomes the outline round it, ``abs(d)`` either side."""
    from shapely.geometry import LineString
    from shapely.ops import unary_union
    join = "round" if round_corners else "mitre"
    parts = []
    shape = to_shape(pls)
    if not shape.is_empty:
        parts.append(shape.buffer(d, join_style=join))
    for pl in pls:
        if not is_closed(pl) and len(pl) >= 2 and abs(d) > 0:
            parts.append(LineString(pl).buffer(abs(d), join_style=join))
    if not parts:
        return []
    return rings_of(unary_union(parts))
