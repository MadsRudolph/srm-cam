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


def stencil_part(folder, side: str | None = None, name: str | None = None) -> tuple[Part, list[str]]:
    """The board's paste stencil as a Part (Y flipped to the bed's Y-down).

    ``side`` None: the bottom paste layer if there is one, else the top (as the
    F1 laser page does). Returns (part, notes)."""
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
    raw = {MARK: [flip(r) for r in _rings(art.outline)],
           CUT: [flip(r) for a in art.apertures for r in _rings(a)]}
    notes = [f"{len(art.apertures)} paste holes, {art.side} side"
             + (" (mirrored)" if art.mirrored else "")] + art.warnings()
    part = Part(name or f"{folder.name} stencil", raw, mode="colour")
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
