"""Load SVG / DXF into polylines in mm (y down), grouped by stroke colour."""
from __future__ import annotations

import math
from pathlib import Path

TOL_MM = 0.01  # DXF curve flattening tolerance (max deviation)

Polyline = list[tuple[float, float]]


def _flatten_segment(seg, mm_per_unit: float) -> list[complex]:
    """Points along one svgelements segment (excluding its start)."""
    from svgelements import Line, Move, Close
    if isinstance(seg, Move):
        return []
    if isinstance(seg, (Line, Close)):
        return [complex(seg.end.x, seg.end.y)]
    length = seg.length(error=1e-3) * mm_per_unit
    # <= 0.25 mm chords: chord error L^2/(8r) is 0.003 mm even on a 3 mm radius
    n = max(2, int(math.ceil(length / 0.25)))
    return [complex(*seg.point(i / n)) for i in range(1, n + 1)]


def load_svg(path: Path) -> dict[str, list[Polyline]]:
    from svgelements import SVG, Shape, Path as SPath, Move, Close, Color

    from svgelements import Length
    svg = SVG.parse(str(path), reify=True, ppi=96.0)
    mm = 1.0 / Length("1mm").value(ppi=96.0)  # the library's own mm, so 368 mm stays 368
    out: dict[str, list[Polyline]] = {}
    for el in svg.elements():
        if not isinstance(el, Shape):
            continue
        if el.values.get("visibility") == "hidden" or el.values.get("display") == "none":
            continue
        stroke = el.stroke
        colour = stroke.hex[:7].lower() if stroke is not None and stroke.value is not None else None
        if colour is None:
            fill = el.fill
            colour = ("fill:" + fill.hex[:7].lower()) if fill is not None and fill.value is not None else "none"
        p = SPath(el)
        p.reify()
        cur: list[complex] = []
        polys: list[list[complex]] = []
        for seg in p.segments():
            if isinstance(seg, Move):
                if len(cur) > 1:
                    polys.append(cur)
                cur = [complex(seg.end.x, seg.end.y)]
                continue
            if not cur and seg.start is not None:
                cur = [complex(seg.start.x, seg.start.y)]
            cur.extend(_flatten_segment(seg, mm))
            if isinstance(seg, Close):
                polys.append(cur)
                cur = []
        if len(cur) > 1:
            polys.append(cur)
        for pl in polys:
            out.setdefault(colour, []).append([(z.real * mm, z.imag * mm) for z in pl])
    return out


def load_dxf(path: Path) -> dict[str, list[Polyline]]:
    """All drawn paths, grouped by layer name, read with SRM-CAM's own DXF
    reader (engine/dxf_traces.py, no ezdxf). DXF Y-up is flipped to Y-down."""
    from gerber2rml.engine import dxf_traces as dt
    path = Path(path)
    raw_bytes = path.read_bytes()
    if raw_bytes.startswith(b"AutoCAD Binary DXF"):
        raise ValueError(f"{path.name} is a binary DXF; save it as ASCII DXF")
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        text = raw_bytes.decode("cp1252", errors="replace")
    secs = dt._sections(text)
    if "ENTITIES" not in secs:
        return {}
    k = dt._UNITS.get(dt._header_units(secs.get("HEADER", [])), 1.0)
    raw: dict[str, list[Polyline]] = {}
    for pc in dt._pieces(dt._entities(secs["ENTITIES"]), dt._blocks(secs.get("BLOCKS", [])), {}):
        pts = [(x * k, y * k) for x, y in pc.points]
        if pc.closed and pts and pts[0] != pts[-1]:
            pts.append(pts[0])
        if len(pts) > 1:
            raw.setdefault(pc.layer, []).append(pts)
    if not raw:
        return {}
    maxy = max(y for pls in raw.values() for pl in pls for _, y in pl)
    return {k: join_chains([[(x, maxy - y) for x, y in pl] for pl in pls]) for k, pls in raw.items()}


def join_chains(polys: list[Polyline], tol: float = 1e-3) -> list[Polyline]:
    """Join polylines whose ends touch (DXF rectangles are four loose LINEs)
    into continuous paths, so the laser cuts each outline in one go."""
    def key(p):
        return (round(p[0] / tol), round(p[1] / tol))
    pending = [list(pl) for pl in polys]
    out: list[Polyline] = []
    while pending:
        chain = pending.pop()
        grew = True
        while grew and key(chain[0]) != key(chain[-1]):
            grew = False
            for i, pl in enumerate(pending):
                if key(pl[0]) == key(chain[-1]):
                    chain += pl[1:]
                elif key(pl[-1]) == key(chain[-1]):
                    chain += pl[-2::-1]
                elif key(pl[-1]) == key(chain[0]):
                    chain = pl[:-1] + chain
                elif key(pl[0]) == key(chain[0]):
                    chain = pl[:0:-1] + chain
                else:
                    continue
                pending.pop(i)
                grew = True
                break
        out.append(chain)
    return out


def load(path: Path) -> dict[str, list[Polyline]]:
    ext = path.suffix.lower()
    if ext == ".svg":
        try:
            import svgelements  # noqa: F401 - optional: not an SRM-CAM dependency
        except ImportError:
            raise ValueError("SVG files need the svgelements package; use a DXF") from None
        return load_svg(path)
    if ext == ".dxf":
        return load_dxf(path)
    raise ValueError(f"unsupported file type {ext} (svg or dxf)")


def bbox(polys: list[Polyline]):
    xs = [x for pl in polys for x, _ in pl]
    ys = [y for pl in polys for _, y in pl]
    return min(xs), min(ys), max(xs), max(ys)


def inner_first(polys: list[Polyline]) -> list[Polyline]:
    """Holes before outlines (smaller bbox first), so a part never drops
    out of the sheet before its inner features are cut."""
    def area(pl):
        x0, y0, x1, y1 = bbox([pl])
        return (x1 - x0) * (y1 - y0)
    return sorted(polys, key=area)


def kerf_offset(polys: list[Polyline], kerf: float, context: list[Polyline] = ()) -> list[Polyline]:
    """Compensate for the material the beam burns away (kerf = full cut width, mm).

    Each closed path is offset on its own: by even-odd nesting it is either an
    outline (grows by kerf/2) or a hole (shrinks by kerf/2), so the finished
    part has the drawn size. `context` paths (e.g. a marked stencil outline)
    count for the nesting but are not returned. Corners stay sharp (mitred);
    open paths are returned unchanged.
    """
    if kerf <= 0:
        return polys
    from shapely.geometry import Polygon

    def closed(pl):
        return len(pl) >= 4 and math.dist(pl[0], pl[-1]) < 1e-3

    rings = [Polygon(pl) for pl in polys if closed(pl)]
    ctx = [Polygon(pl) for pl in context if closed(pl)]
    every = rings + ctx
    out: list[Polyline] = []
    for r in rings:
        pt = r.representative_point()
        depth = sum(1 for o in every if o is not r and o.area > r.area and o.contains(pt))
        d = kerf / 2 if depth % 2 == 0 else -kerf / 2
        g = r.buffer(d, join_style="mitre", mitre_limit=4.0)
        if g.is_empty or g.area < 1e-6:
            # a hole narrower than the kerf: cut one line down its middle,
            # which burns a slot about one beam wide
            out.append(_centre_line(r))
            continue
        for piece in getattr(g, "geoms", [g]):
            if not piece.is_empty:
                out.append([tuple(p) for p in piece.exterior.coords])
    return out + [pl for pl in polys if not closed(pl)]


def spread_heat(polys: list[Polyline]) -> list[Polyline]:
    """Order paths so each one is cut far from the last few: heat from one
    cut has time to leave before its neighbour is cut (thin film stencils).
    Greedy: next = the path whose centre is farthest from the nearest of the
    last three cut."""
    if len(polys) < 3:
        return polys
    cen = [((min(x for x, _ in pl) + max(x for x, _ in pl)) / 2,
            (min(y for _, y in pl) + max(y for _, y in pl)) / 2) for pl in polys]
    left = list(range(len(polys)))
    order = [left.pop(0)]
    while left:
        recent = [cen[i] for i in order[-3:]]
        best = max(left, key=lambda i: min(math.dist(cen[i], r) for r in recent))
        left.remove(best)
        order.append(best)
    return [polys[i] for i in order]


def hatch_fill(pl: Polyline, spacing: float, inset: float = 0.0) -> list[Polyline]:
    """Fill a closed path with back-and-forth lines along its long axis,
    `spacing` mm apart, so the laser burns the whole area away instead of
    leaving a piece to poke out. `inset` keeps the lines that far inside."""
    from shapely.geometry import LineString, Polygon
    poly = Polygon(pl)
    if inset:
        poly = poly.buffer(-inset, join_style="mitre")
    if poly.is_empty:
        return []
    x0, y0, x1, y1 = poly.bounds
    along_x = (x1 - x0) >= (y1 - y0)
    lo, hi = (y0, y1) if along_x else (x0, x1)
    n = max(1, int((hi - lo) / spacing))
    step = (hi - lo) / n
    lines: list[Polyline] = []
    for k in range(n + 1):
        c = lo + k * step
        c = min(max(c, lo + 1e-4), hi - 1e-4)
        seg = LineString([(x0 - 1, c), (x1 + 1, c)] if along_x else [(c, y0 - 1), (c, y1 + 1)])
        cut = poly.intersection(seg)
        for part in getattr(cut, "geoms", [cut]):
            if part.is_empty or part.length < 1e-3:
                continue
            pts = [tuple(p) for p in part.coords]
            if k % 2:
                pts.reverse()
            lines.append(pts)
    return lines


def split_holes(polys: list[Polyline], context: list[Polyline] = ()) -> tuple[list[Polyline], list[Polyline]]:
    """(holes, rest): closed paths at odd even-odd nesting depth are holes.
    `context` paths count for the nesting but are not returned."""
    from shapely.geometry import Polygon

    def closed(pl):
        return len(pl) >= 4 and math.dist(pl[0], pl[-1]) < 1e-3

    rings = [(pl, Polygon(pl)) for pl in polys if closed(pl)]
    every = [r for _, r in rings] + [Polygon(pl) for pl in context if closed(pl)]
    holes, rest = [], [pl for pl in polys if not closed(pl)]
    for pl, r in rings:
        pt = r.representative_point()
        depth = sum(1 for o in every if o is not r and o.area > r.area and o.contains(pt))
        (holes if depth % 2 else rest).append(pl)
    return holes, rest


def burn_out(holes: list[Polyline], spacing: float, kerf: float) -> list[Polyline]:
    """Replace each hole by fill lines, so no cut-out piece is left in it.
    The fill stays kerf/2 + 0.05 mm inside the drawn edge (the beam widens it
    back to the drawn size), as in the mylar test that worked (cell 4)."""
    out: list[Polyline] = []
    for h in holes:
        out.extend(hatch_fill(h, spacing, inset=kerf / 2 + 0.05))
    return out


def _centre_line(poly) -> Polyline:
    """Line along the long axis of a small shape's bounding box (a point for squares)."""
    x0, y0, x1, y1 = poly.bounds
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    if (x1 - x0) >= (y1 - y0):
        h = max(0.0, (x1 - x0) - (y1 - y0)) / 2
        return [(cx - h, cy), (cx + h + 1e-3, cy)]
    h = max(0.0, (y1 - y0) - (x1 - x0)) / 2
    return [(cx, cy - h), (cx, cy + h + 1e-3)]
