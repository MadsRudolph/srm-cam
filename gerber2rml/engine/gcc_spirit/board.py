"""KiCad boards as CO2 parts: the paste stencil, in mylar.

SRM-CAM's stencil builder (engine/stencil.py) reads the paste layer and the
outline. Here it is read with no kerf, because the CO2 job applies its own
(layout.make_job: each hole shrunk kerf/2 a side, the outline only marked),
and turned into a Part: apertures cut (red), outline marked (blue).
"""
from __future__ import annotations

from pathlib import Path

from gerber2rml.engine.gcc_spirit.layout import Part

CUT, MARK = "#ff0000", "#0000ff"


def _rings(geom):
    """Exterior and interior rings of a shapely (multi)polygon, as point lists."""
    polys = getattr(geom, "geoms", [geom])
    out = []
    for p in polys:
        if p.is_empty:
            continue
        out.append(list(p.exterior.coords))
        out.extend(list(r.coords) for r in p.interiors)
    return out


def paste_sides(folder) -> list[str]:
    """The sides ("top", "bottom") whose paste layer has openings in it.
    KiCad often plots an empty paste layer for a side with no SMD pads, so
    the file being there is not enough: its pads are read."""
    from gerbonara import GerberFile
    from gerber2rml.engine import stencil
    out = []
    for side in ("top", "bottom"):
        path = stencil.paste_layer_path(Path(folder), side)
        if path is None:
            continue
        try:
            pads = stencil._polygons(stencil._layer_to_shapely(GerberFile.open(str(path))))
        except Exception:               # noqa: BLE001 - an unreadable layer has no openings
            pads = []
        if pads:
            out.append(side)
    return out


def shrink_apertures(apertures, pct: float = 0.0, mm: float = 0.0):
    """Paste openings made smaller: ``pct`` % off each opening's size (about
    its middle), or ``mm`` off each side. Returns (kept, vanished count)."""
    from shapely.affinity import scale
    out, gone = [], 0
    for a in apertures:
        b = a
        if pct > 0:
            k = max(0.0, 1 - pct / 100)
            b = scale(a, xfact=k, yfact=k, origin="centroid") if k > 0 else None
        elif mm > 0:
            b = a.buffer(-mm, join_style="mitre")
        if b is None or b.is_empty or b.area < 1e-4:
            gone += 1
            continue
        out.append(b)
    return out, gone


MIN_OPENING_MM = 0.3     # narrower than this, a CO2 kerf closes it or paste won't release
MIN_WEB_MM = 0.2         # foil left between two openings thinner than this burns or tears
PIN_MM = 3.0             # registration pin holes in the frame (3 mm dowels or M3 screws)


def stencil_checks(apertures) -> list[str]:
    """Warnings in words: openings narrower than MIN_OPENING_MM, and foil
    between openings thinner than MIN_WEB_MM."""
    from shapely.strtree import STRtree
    out = []
    thin = [a for a in apertures if a.buffer(-MIN_OPENING_MM / 2).is_empty]
    if thin:
        x0, y0, x1, y1 = thin[0].bounds
        out.append(f"{len(thin)} opening(s) narrower than {MIN_OPENING_MM} mm (e.g. "
                   f"{x1 - x0:.2f} × {y1 - y0:.2f} mm at X{x0:.1f} Y{y0:.1f}): the laser may "
                   "close them up. Check those pads, or leave them out.")
    if len(apertures) > 1:
        tree = STRtree(apertures)
        webs = 0
        worst = None
        for i, a in enumerate(apertures):
            for j in tree.query(a.buffer(MIN_WEB_MM)):
                if j <= i:
                    continue
                d = a.distance(apertures[j])
                if d < MIN_WEB_MM:
                    webs += 1
                    if worst is None or d < worst[0]:
                        worst = (d, a.centroid)
        if webs:
            out.append(f"{webs} place(s) where the foil between two openings is under "
                       f"{MIN_WEB_MM} mm (thinnest {worst[0]:.2f} mm near X{worst[1].x:.1f} "
                       f"Y{worst[1].y:.1f}): it may burn through or tear. Shrink the openings "
                       "a little.")
    return out


def stencil_frame(w: float, h: float, margin: float, pins: bool = True) -> tuple[list, list]:
    """(frame outline, pin holes) round a ``w`` x ``h`` board (board top-left
    at 0, 0): a rectangle ``margin`` mm outside it, and a PIN_MM hole in each
    corner of the frame, half the margin in from its edge."""
    from gerber2rml.engine.gcc_spirit import shapes
    x0, y0, x1, y1 = -margin, -margin, w + margin, h + margin
    frame = [(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)]
    holes = []
    if pins and margin >= PIN_MM + 1:
        (circ,) = shapes.make({"kind": "ellipse", "w": PIN_MM, "h": PIN_MM})
        for cx, cy in ((x0 + margin / 2, y0 + margin / 2), (x1 - margin / 2, y0 + margin / 2),
                       (x1 - margin / 2, y1 - margin / 2), (x0 + margin / 2, y1 - margin / 2)):
            holes.append([(px - PIN_MM / 2 + cx, py - PIN_MM / 2 + cy) for px, py in circ])
    return frame, holes


def stencil_part(folder, side: str | None = None, name: str | None = None,
                 shrink_pct: float = 0.0, shrink_mm: float = 0.0, frame_mm: float = 0.0,
                 pins: bool = True, outline: str = "mark") -> tuple[Part, list[str]]:
    """The board's paste stencil as a Part (Y flipped to the bed's Y-down).

    ``side`` None: the bottom paste layer if there is one, else the top (as the
    F1 laser page does). The bottom is mirrored, the top as plotted.
    ``shrink_pct`` / ``shrink_mm`` make the openings smaller (less paste).
    Returns (part, notes). The part remembers where it came from
    (``params`` kind "stencil"), so it can be made again for the other side
    or another shrink. ``frame_mm`` > 0 cuts the foil out with a frame that
    much bigger than the board, with registration pin holes in its corners
    (``pins``); ``outline`` "mark" scores the board's outline on the foil,
    "guide" only shows it, to place the stencil by."""
    from gerber2rml.engine import stencil
    folder = Path(folder)
    if side is None:
        try:
            art = stencil.build_stencil(folder, side="bottom", kerf=0.0)
        except stencil.StencilError:
            art = stencil.build_stencil(folder, side="top", mirror=False, kerf=0.0)
    else:
        art = stencil.build_stencil(folder, side=side, kerf=0.0)
    _, _, _, h = art.outline.bounds
    flip = lambda pts: [(x, h - y) for x, y in pts]
    apertures, gone = shrink_apertures(art.apertures, shrink_pct, shrink_mm)
    from gerber2rml.engine.gcc_spirit.layout import GUIDE
    raw = {GUIDE if outline == "guide" else MARK: [flip(r) for r in _rings(art.outline)],
           CUT: [flip(r) for a in apertures for r in _rings(a)]}
    if frame_mm > 0:
        x0, y0, x1, y1 = art.outline.bounds
        frame, holes = stencil_frame(x1 - x0, y1 - y0, frame_mm, pins)
        sx = lambda pts: [(x + x0, y + (h - y1)) for x, y in pts]   # noqa: E731
        raw[CUT] = raw[CUT] + [sx(r) for r in holes] + [sx(frame)]
    notes = [f"{len(apertures)} paste holes, {art.side} side"
             + (" (mirrored)" if art.mirrored else "")] + art.warnings() + stencil_checks(
                 apertures)
    if frame_mm > 0:
        notes.append(f"cut out with a frame {frame_mm:g} mm round the board"
                     + (", pin holes in its corners" if pins and frame_mm >= PIN_MM + 1 else ""))
    if shrink_pct > 0 or shrink_mm > 0:
        notes.append(f"openings shrunk by {shrink_pct:g} %" if shrink_pct > 0
                     else f"openings shrunk by {shrink_mm:g} mm a side")
    if gone:
        notes.append(f"{gone} opening(s) shrank away to nothing: those pads get no paste")
    part = Part(name or f"{folder.name} stencil", raw, mode="colour",
                params={"kind": "stencil", "folder": str(folder), "side": art.side,
                        "shrink_pct": shrink_pct, "shrink_mm": shrink_mm,
                        "frame_mm": frame_mm, "pins": pins, "outline": outline},
                tag="stencil")
    return part, notes


def silk_part(folder, side: str = "top", name: str | None = None) -> tuple[Part, list[str]]:
    """The board's silkscreen as a Part to engrave: the artwork's shapes
    filled (raster), the board outline a guide to place it by (drawn on the
    bed, never burned). Read by SRM-CAM's silkscreen builder
    (engine/silkscreen.py), the top as KiCad plotted it, the bottom mirrored.
    Returns (part, notes); raises silkscreen.SilkError in words."""
    from gerber2rml.engine import silkscreen
    from gerber2rml.engine.gcc_spirit.layout import ENGRAVE, GUIDE
    folder = Path(folder)
    art = silkscreen.build_silk(folder, side=side)
    _, _, _, h = art.outline.bounds
    flip = lambda pts: [(x, h - y) for x, y in pts]
    raw = {GUIDE: [flip(r) for r in _rings(art.outline)],
           ENGRAVE: [flip(r) for s in art.shapes for r in _rings(s)]}
    notes = [f"{len(art.shapes)} silkscreen shapes, {art.side} side"
             + (" (mirrored)" if art.mirrored else "")
             + ": engraved; the board outline is only a guide"] + art.warnings()
    part = Part(name or f"{folder.name} silk", raw, mode="colour")
    return part, notes
