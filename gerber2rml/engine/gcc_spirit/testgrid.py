"""A power / speed test grid for a new material: squares, each with its own
setting, and a scored label under each, all as Parts (no Qt). The page adds
the label text (it draws text with Qt fonts) through ``label_part``."""
from __future__ import annotations

from gerber2rml.engine.gcc_spirit import shapes
from gerber2rml.engine.gcc_spirit.layout import Part

MAX_CELLS = 14     # 15 pens for vector layers, one kept for the scored labels


def steps(a: float, b: float, n: int) -> list[float]:
    """``n`` values from ``a`` to ``b``, on the laser's 0.1 % steps."""
    if n <= 1:
        return [round(a, 1)]
    return [round(a + (b - a) * k / (n - 1), 1) for k in range(n)]


def grid_parts(op: str, power, speed, size: float = 10.0, gap: float = 4.0,
               label_h: float = 3.0, label_part=None, ppi: int = 400) -> list[Part]:
    """Squares cut (or scored, ``op``) with power stepped down the rows and
    speed across the columns: ``power`` / ``speed`` are (from, to, steps).
    ``label_part(text, height)`` -> Part or None makes the labels. Positions
    are relative to the grid's top-left (the page places the lot)."""
    ps = steps(*power)
    vs = steps(*speed)
    if len(ps) * len(vs) > MAX_CELLS:
        raise ValueError(f"{len(ps)} x {len(vs)} squares is more than the laser's "
                         f"{MAX_CELLS} settings in one job: use fewer steps")
    labels = {}
    if label_part:
        for pw in ps:
            for sp in vs:
                lab = label_part(f"{pw:g}/{sp:g}", label_h)
                if lab is not None:
                    labels[(pw, sp)] = lab
    lab_w = max((lab.size()[0] for lab in labels.values()), default=0.0)
    pitch_x = max(size, lab_w) + gap
    pitch_y = size + gap + (label_h + 1 if labels else 0)
    out = []
    for r, pw in enumerate(ps):
        for c, sp in enumerate(vs):
            prm = {"kind": "rect", "w": size, "h": size}
            sq = Part(f"test P{pw:g} S{sp:g}", shapes.shape_raw(prm), mode=op, params=prm,
                      pens={op: {"power": pw, "speed": sp, "ppi": ppi}}, tag="test")
            sq.x, sq.y = c * pitch_x, r * pitch_y
            out.append(sq)
            lab = labels.get((pw, sp))
            if lab is not None:
                lab.mode = "score"
                lab.tag = "test"
                w, _h = lab.size()
                lab.x, lab.y = sq.x + (size - w) / 2, sq.y + size + 1
                out.append(lab)
    return out
