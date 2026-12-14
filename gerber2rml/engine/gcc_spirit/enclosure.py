"""Acrylic (or wood) enclosures for the CO2 laser: no Qt, plain geometry.

* ``box_panels`` makes a finger-jointed box: bottom, four walls and an
  optional lid, each a closed outline (mm, y down, top-left at 0, 0).
* ``HOLES`` is a small library of cut-outs (screw clearance holes, common
  connectors, LEDs, switches) as shape recipes (shapes.make), so they stay
  editable on the page; ``grid_positions`` / ``bolt_circle`` place many.
* ``tabbed_edge`` / ``tab_slots`` / ``t_slot`` join two panels without
  fingers along the whole edge.
* ``board_outline_and_holes`` reads a KiCad Gerber folder's outline and
  mounting holes, for a lid or base plate that fits the board.

Kerf is not drawn in here: the page's kerf setting offsets every cut when
the job is made, so the parts come out at the size drawn. ``fit`` is the
joint's own play on top of that: 0 is a press fit in a well-set kerf; a
little more (0.05-0.1 mm) makes it go together by hand.

How the corners are shared out (so every corner cube belongs to exactly
one panel): the bottom and lid keep their corners (fingers out at the
ends of every edge); the walls' bottom and top edges are notched at the
ends; the front and back keep the corners of their side edges and the left
and right walls are notched there.
"""
from __future__ import annotations

import math
from pathlib import Path

Polyline = list[tuple[float, float]]

MAKE_FIT = {"press": 0.0, "snug": 0.05, "loose": 0.1}


def finger_count(length: float, finger: float) -> int:
    """An odd number of fingers and gaps (at least 3), each close to ``finger`` wide."""
    f = max(finger, 0.1)
    n = max(3, round(length / f))
    if n % 2 == 0:
        up, down = n + 1, n - 1
        n = up if down < 3 or abs(length / up - f) < abs(length / down - f) else down
    return n


def _panel(w, h, t, edges, fingers, fit):
    """A panel ``w`` x ``h`` with each edge ("top", "right", "bottom",
    "left") "male" (fingers out at the ends), "female" (notched at the ends)
    or "flat"."""
    from shapely.geometry import box
    from shapely.ops import unary_union
    shape = box(0, 0, w, h)
    cuts = []
    for edge, kind in edges.items():
        if kind == "flat":
            continue
        horiz = edge in ("top", "bottom")
        length = w if horiz else h
        n = finger_count(length, fingers)
        seg = length / n
        for i in range(n):
            out = (i % 2 == 0) if kind == "male" else (i % 2 == 1)
            if out:
                continue
            a = i * seg - (fit / 2 if i > 0 else 0) - (1 if i == 0 else 0)
            b = (i + 1) * seg + (fit / 2 if i < n - 1 else 0) + (1 if i == n - 1 else 0)
            if horiz:
                y0, y1 = (-1, t) if edge == "top" else (h - t, h + 1)
                cuts.append(box(a, y0, b, y1))
            else:
                x0, x1 = (-1, t) if edge == "left" else (w - t, w + 1)
                cuts.append(box(x0, a, x1, b))
    if cuts:
        shape = shape.difference(unary_union(cuts))
    return [[(round(x, 6), round(y, 6)) for x, y in shape.exterior.coords]]


def box_panels(w: float, d: float, h: float, t: float, finger: float = 10.0, fit: float = 0.0,
               inner: bool = True, lid: bool = True) -> list[tuple[str, list[Polyline]]]:
    """The panels of a finger-jointed box ``w`` wide, ``d`` deep, ``h`` high
    (inside sizes when ``inner``), in material ``t`` thick. Returns
    ``[(name, outlines)]``: bottom, (lid), front, back, left, right."""
    if t <= 0 or min(w, d, h) <= 2 * t:
        raise ValueError("the box must be bigger than twice the material")
    if inner:
        W, D, H = w + 2 * t, d + 2 * t, h + t + (t if lid else 0)
    else:
        W, D, H = w, d, h
    top = "female" if lid else "flat"
    out = [("bottom", _panel(W, D, t, dict(top="male", right="male", bottom="male", left="male"),
                             finger, fit))]
    if lid:
        out.append(("lid", _panel(W, D, t, dict(top="male", right="male", bottom="male",
                                                  left="male"), finger, fit)))
    for name in ("front", "back"):
        out.append((name, _panel(W, H, t, dict(top=top, bottom="female", left="male",
                                               right="male"), finger, fit)))
    for name in ("left", "right"):
        out.append((name, _panel(D, H, t, dict(top=top, bottom="female", left="female",
                                               right="female"), finger, fit)))
    return out


# ---------------------------------------------------------------- holes
# name -> shape recipe (shapes.make). Clearance holes for screws, and the
# panel cut-outs of common parts (check the part's own drawing for a tight fit).
HOLES = {
    "M2 hole (2.4)": {"kind": "ellipse", "w": 2.4, "h": 2.4},
    "M2.5 hole (2.9)": {"kind": "ellipse", "w": 2.9, "h": 2.9},
    "M3 hole (3.4)": {"kind": "ellipse", "w": 3.4, "h": 3.4},
    "M4 hole (4.5)": {"kind": "ellipse", "w": 4.5, "h": 4.5},
    "USB-C socket": {"kind": "rounded", "w": 9.4, "h": 3.6, "r": 1.6},
    "Micro-USB socket": {"kind": "rounded", "w": 8.2, "h": 3.4, "r": 0.8},
    "DC barrel jack (panel, 11)": {"kind": "ellipse", "w": 11.0, "h": 11.0},
    "3.5 mm audio jack (6)": {"kind": "ellipse", "w": 6.2, "h": 6.2},
    "Toggle switch (6)": {"kind": "ellipse", "w": 6.3, "h": 6.3},
    "LED 3 mm": {"kind": "ellipse", "w": 3.1, "h": 3.1},
    "LED 5 mm": {"kind": "ellipse", "w": 5.1, "h": 5.1},
    "Rectangular cut-out": {"kind": "rounded", "w": 20.0, "h": 10.0, "r": 1.0},
    "Slot": {"kind": "slot", "w": 10.0, "h": 3.4},
}


def grid_positions(cols: int, rows: int, dx: float, dy: float) -> list[tuple[float, float]]:
    """Centres of a ``cols`` x ``rows`` grid, pitch ``dx`` x ``dy``, top-left at 0, 0."""
    return [(c * dx, r * dy) for r in range(rows) for c in range(cols)]


def bolt_circle(n: int, radius: float, start_deg: float = -90.0) -> list[tuple[float, float]]:
    """Centres of ``n`` holes on a circle round (0, 0), the first at ``start_deg``
    (-90 = straight up on the bed)."""
    return [(radius * math.cos(math.radians(start_deg + 360 * k / n)),
             radius * math.sin(math.radians(start_deg + 360 * k / n))) for k in range(n)]


def holes_at(params: dict, centres) -> list[Polyline]:
    """One hole shape (a recipe) at each centre."""
    from gerber2rml.engine.gcc_spirit import shapes
    (pl,) = shapes.make(params)
    w, h = float(params.get("w", 0)), float(params.get("h", 0))
    if params.get("kind") == "line":
        xs, ys = [p[0] for p in pl], [p[1] for p in pl]
        w, h = max(xs), max(ys)
    return [[(x - w / 2 + cx, y - h / 2 + cy) for x, y in pl] for cx, cy in centres]


# ---------------------------------------------------------------- tabs and slots
def tabbed_edge(length: float, t: float, n: int = 2, tab: float = 10.0) -> Polyline:
    """An edge ``length`` long (along x, from 0, 0) with ``n`` tabs ``tab``
    wide standing ``t`` out (towards -y): it goes into ``tab_slots``."""
    pitch = length / n
    pts = [(0.0, 0.0)]
    for k in range(n):
        c = pitch * (k + 0.5)
        a, b = c - tab / 2, c + tab / 2
        pts += [(a, 0.0), (a, -t), (b, -t), (b, 0.0)]
    pts.append((length, 0.0))
    return pts


def tab_slots(length: float, t: float, n: int = 2, tab: float = 10.0,
              fit: float = 0.0) -> list[Polyline]:
    """The slots (holes) for ``tabbed_edge``, along x from 0, 0, centred on y = 0."""
    pitch = length / n
    out = []
    for k in range(n):
        c = pitch * (k + 0.5)
        a, b = c - tab / 2 - fit / 2, c + tab / 2 + fit / 2
        y0, y1 = -t / 2 - fit / 2, t / 2 + fit / 2
        out.append([(a, y0), (b, y0), (b, y1), (a, y1), (a, y0)])
    return out


def t_slot(t: float, screw: float = 3.0, nut_w: float = 5.6, nut_h: float = 2.5,
           depth: float = 12.0) -> Polyline:
    """A T-slot cut into a panel edge for a screw and a square nut: the
    screw's slot runs ``depth`` in from the edge (at y = 0, into +y) and the
    nut sits across it ``t`` + 1 mm from the edge (past the panel it holds)."""
    s, nw = screw / 2, nut_w / 2
    y_nut = t + 1.0
    return [(-s, 0.0), (-s, y_nut), (-nw, y_nut), (-nw, y_nut + nut_h), (-s, y_nut + nut_h),
            (-s, depth), (s, depth), (s, y_nut + nut_h), (nw, y_nut + nut_h), (nw, y_nut),
            (s, y_nut), (s, 0.0), (-s, 0.0)]


# ---------------------------------------------------------------- the board
def board_outline_and_holes(folder, min_hole: float = 2.5, clearance: float = 0.0):
    """(outline rings, hole rings) of a KiCad board, y down, the outline's
    top-left at 0, 0, as seen from the top. Holes at least ``min_hole`` mm
    across (mounting holes, not vias), each ``clearance`` mm bigger in
    diameter. Raises ValueError in words."""
    from gerber2rml.engine.gcc_spirit import shapes
    from gerber2rml.engine.soldermask import _read_outline
    from gerber2rml.loader import _find_layer, select_drill_holes
    folder = Path(folder)
    edge = _find_layer(folder, "*-Edge_Cuts.*", "*.gm1")
    if edge is None:
        raise ValueError(f"No board outline (Edge.Cuts) Gerber in {folder}.")
    outline = _read_outline(edge)
    if outline.is_empty:
        raise ValueError(f"{edge.name} has no outline in it.")
    x0, y0, x1, y1 = outline.bounds
    flip = lambda x, y: (x - x0, y1 - y)
    rings = []
    for p in getattr(outline, "geoms", [outline]):
        rings.append([flip(x, y) for x, y in p.exterior.coords])
    holes = []
    for x, y, dia in select_drill_holes(folder, outline):
        if dia + 1e-9 < min_hole:
            continue
        dd = dia + clearance
        cx, cy = flip(x, y)
        (pl,) = shapes.make({"kind": "ellipse", "w": dd, "h": dd})
        holes.append([(px - dd / 2 + cx, py - dd / 2 + cy) for px, py in pl])
    return rings, holes
