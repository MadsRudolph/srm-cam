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


def stencil_part(folder, side: str | None = None, name: str | None = None,
                 shrink_pct: float = 0.0, shrink_mm: float = 0.0) -> tuple[Part, list[str]]:
    """The board's paste stencil as a Part (Y flipped to the bed's Y-down).

    ``side`` None: the bottom paste layer if there is one, else the top (as the
    F1 laser page does). The bottom is mirrored, the top as plotted.
    ``shrink_pct`` / ``shrink_mm`` make the openings smaller (less paste).
    Returns (part, notes). The part remembers where it came from
    (``params`` kind "stencil"), so it can be made again for the other side
    or another shrink."""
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
    raw = {MARK: [flip(r) for r in _rings(art.outline)],
           CUT: [flip(r) for a in apertures for r in _rings(a)]}
    notes = [f"{len(apertures)} paste holes, {art.side} side"
             + (" (mirrored)" if art.mirrored else "")] + art.warnings()
    if shrink_pct > 0 or shrink_mm > 0:
        notes.append(f"openings shrunk by {shrink_pct:g} %" if shrink_pct > 0
                     else f"openings shrunk by {shrink_mm:g} mm a side")
    if gone:
        notes.append(f"{gone} opening(s) shrank away to nothing: those pads get no paste")
    part = Part(name or f"{folder.name} stencil", raw, mode="colour",
                params={"kind": "stencil", "folder": str(folder), "side": art.side,
                        "shrink_pct": shrink_pct, "shrink_mm": shrink_mm},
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
