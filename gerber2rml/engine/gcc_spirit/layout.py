"""Parts placed on the bed: the model behind the GUI (no Qt here)."""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path

from gerber2rml.engine.gcc_spirit import geometry
from gerber2rml.engine.gcc_spirit.job import Layer, PenSetting, build_job

Polyline = list[tuple[float, float]]
SCORE_COLOURS = {"#0000ff"}
# Layer names a part can carry whatever its mode: "engrave" lines are filled
# (raster.engrave_job), "guide" lines are drawn on the bed to place the part
# by (a board's outline under its silkscreen) and never burned.
ENGRAVE, GUIDE = "engrave", "guide"
# A traced line burned deeper than a score (its own power/speed row). Called
# "Engrave" on the page; the filled (raster) engraving keeps the id "engrave"
# that material presets and saved layouts already use, and is called "Raster".
ETCH = "etch"
VECTOR_OPS = ("etch", "score", "cut")          # the order they run in
OPS = ("cut", "score", ETCH, ENGRAVE, GUIDE)   # every operation a path can have
OP_LABEL = {"cut": "Cut", "score": "Score", ETCH: "Engrave", ENGRAVE: "Raster",
            GUIDE: "Guide"}
OP_SEP = "|"            # raw key "CUT|score": the paths of layer CUT set to score by hand


def base_key(key: str) -> str:
    """The layer / colour a raw key came from (without a by-hand operation)."""
    return key.split(OP_SEP, 1)[0]


def key_op(key: str) -> str | None:
    """The operation set by hand on the paths under this raw key, if any."""
    if OP_SEP in key:
        op = key.split(OP_SEP, 1)[1]
        return op if op in OPS else None
    return None


def _closed(pl) -> bool:
    return len(pl) > 3 and math.dist(pl[0], pl[-1]) < 1e-6


def set_path_ops(raw: dict, picks, op: str) -> tuple[dict, int, list]:
    """A new raw where the paths ``picks`` [(key, index), ...] have operation
    ``op``, stored on the paths themselves (they move to key "layer|op", so
    the choice survives undo, copies and saving). Raster fills, so an open
    path cannot be rastered: those are left as they were. Returns (raw, how
    many open paths were refused, where the picked paths are now)."""
    if op not in OPS:
        raise ValueError(f"unknown operation {op!r}")
    picks = {(k, i) for k, i in picks}
    out: dict = {}
    refused = 0
    moved: dict = {}
    stay = []
    for key, pls in raw.items():
        for i, pl in enumerate(pls):
            if (key, i) in picks:
                if op == ENGRAVE and not _closed(pl):
                    refused += 1
                    out.setdefault(key, []).append(pl)
                    stay.append((key, len(out[key]) - 1))
                    continue
                moved.setdefault(base_key(key) + OP_SEP + op, []).append(pl)
            else:
                out.setdefault(key, []).append(pl)
    where = list(stay)
    for key, pls in moved.items():
        start = len(out.get(key, []))
        out.setdefault(key, []).extend(pls)
        where += [(key, start + j) for j in range(len(pls))]
    return out, refused, where


def paths_on_layer(raw: dict, key: str) -> list[tuple[str, int]]:
    """Every path that came from the same layer / colour as ``key``."""
    b = base_key(key)
    return [(k, i) for k, pls in raw.items() if base_key(k) == b for i in range(len(pls))]


def clear_path_ops(raw: dict, picks=None) -> dict:
    """Paths back on their layer's own operation (all of them, or ``picks``)."""
    picks = None if picks is None else {(k, i) for k, i in picks}
    out: dict = {}
    for key, pls in raw.items():
        for i, pl in enumerate(pls):
            back = OP_SEP in key and (picks is None or (key, i) in picks)
            out.setdefault(base_key(key) if back else key, []).append(pl)
    return out


def default_etch(score: PenSetting) -> PenSetting:
    """An untested starting point for Engrave lines when the material has
    none: the score setting, burned more slowly."""
    return PenSetting(score.power, max(0.1, score.speed / 2), score.ppi)


def _cos_sin(deg: float) -> tuple[float, float]:
    """cos and sin of ``deg``, exact at the quarter turns (a part turned 90
    degrees keeps its corners on whole millimetres)."""
    q = deg % 360
    exact = {0: (1.0, 0.0), 90: (0.0, 1.0), 180: (-1.0, 0.0), 270: (0.0, -1.0)}
    for k, cs in exact.items():
        if abs(q - k) < 1e-9:
            return cs
    r = math.radians(q)
    return math.cos(r), math.sin(r)


@dataclass
class Part:
    """A part on the bed. ``raw`` is treated as read-only: an edit puts a new
    dict in its place (``set_raw``), so a copy (undo, duplicate) can share it."""
    name: str
    raw: dict[str, list[Polyline]]   # colour/layer -> polylines, file coordinates (mm, y down)
    mode: str = "cut"                # "cut" | "score" | "engrave" | "colour"
                                     # (colour: blue = score, "engrave" = engrave, rest = cut)
    x: float = 0.0                   # bed position of the part's top-left corner, mm
    y: float = 0.0
    rot: float = 0                   # degrees, clockwise on the bed (any angle)
    sx: float = 1.0                  # scale along the drawing's x and y; negative = mirrored
    sy: float = 1.0
    params: dict | None = None       # a drawn shape's recipe (shapes.make): kind, w, h, r, sides
    pens: dict | None = None         # this part's own settings: op -> {power, speed, ppi}
    tag: str = ""                    # what put it here ("auto-stencil", "stencil", "image")
    image: dict | None = None        # a picture to engrave (raster.image_part)
    layers: dict | None = None       # mode "colour": layer/colour -> cut|score|engrave|ignore
    _cache: dict = field(default_factory=dict, repr=False, compare=False)

    @property
    def has_blue(self) -> bool:
        return any(k in SCORE_COLOURS for k in self.raw)

    def copy(self) -> "Part":
        """The same part, sharing the (read-only) drawing."""
        return Part(self.name, self.raw, self.mode, self.x, self.y, self.rot, self.sx, self.sy,
                    dict(self.params) if self.params else None,
                    {k: dict(v) for k, v in self.pens.items()} if self.pens else None,
                    self.tag, dict(self.image) if self.image else None,
                    dict(self.layers) if self.layers else None)

    def set_raw(self, raw: dict[str, list[Polyline]]) -> None:
        self.raw = {k: v for k, v in raw.items() if v}
        self._cache.clear()

    def op_of(self, colour: str) -> str:
        """What a colour's lines do in this part's mode (a path's own
        operation, set by hand, wins: see set_path_ops)."""
        op = key_op(colour)
        if op is not None:
            return op
        colour = base_key(colour)
        if self.mode == "colour" and self.layers and colour in self.layers:
            op = self.layers[colour]
            return GUIDE if op == "ignore" else op
        if colour in (ENGRAVE, GUIDE) and self.mode == "colour":
            return colour
        if colour == GUIDE:
            return GUIDE                     # never burned, whatever the mode
        if self.mode == "colour":
            return "score" if colour in SCORE_COLOURS else "cut"
        return self.mode

    def _key(self):
        return (self.mode, round(self.rot, 9), self.sx, self.sy, id(self.raw),
                tuple(sorted(self.layers.items())) if self.layers else None)

    def transform(self):
        """(forward, inverse): drawing coordinates -> local (scaled, turned,
        bounding box top-left at 0, 0), and back."""
        key = ("tf",) + self._key()
        got = self._cache.get(key)
        if got is not None:
            return got
        c, s = _cos_sin(self.rot)
        sx, sy = self.sx, self.sy

        def turn(p):
            x, y = p[0] * sx, p[1] * sy
            return (x * c - y * s, x * s + y * c)

        pts = [turn(pt) for pls in self.raw.values() for pl in pls for pt in pl]
        mx = min((q[0] for q in pts), default=0.0)
        my = min((q[1] for q in pts), default=0.0)

        def fwd(p):
            x, y = p[0] * sx, p[1] * sy
            return (x * c - y * s - mx, x * s + y * c - my)

        def inv(q):
            xr, yr = q[0] + mx, q[1] + my
            x, y = xr * c + yr * s, -xr * s + yr * c
            return (x / sx if sx else 0.0, y / sy if sy else 0.0)

        self._cache[key] = (fwd, inv)
        return fwd, inv

    def local_by_colour(self) -> dict[str, list[Polyline]]:
        """colour -> polylines in local coordinates, in ``raw``'s order (the
        index of a line here is its index in ``raw``: what line editing uses)."""
        key = ("bycol",) + self._key()
        if key not in self._cache:
            fwd, _ = self.transform()
            self._cache[key] = {col: [[fwd(p) for p in pl] for pl in pls]
                                for col, pls in self.raw.items()}
        return self._cache[key]

    def local(self) -> dict[str, list[Polyline]]:
        """op -> polylines, scaled and turned, top-left of the bounding box at (0, 0)."""
        key = ("local",) + self._key()
        if key in self._cache:
            return self._cache[key]
        ops: dict[str, list[Polyline]] = {}
        for colour, pls in self.local_by_colour().items():
            ops.setdefault(self.op_of(colour), []).extend(pls)
        if len(self._cache) > 12:            # old turns and sizes
            self._cache.clear()
            self.local_by_colour()
        self._cache[key] = ops
        return ops

    def size(self) -> tuple[float, float]:
        x0, y0, x1, y1 = geometry.bbox([pl for pls in self.local().values() for pl in pls])
        return x1 - x0, y1 - y0

    def centre(self) -> tuple[float, float]:
        w, h = self.size()
        return self.x + w / 2, self.y + h / 2

    def assign(self, other: "Part") -> None:
        """Take on ``other``'s drawing, transform and place (a resize or a
        turn worked out on a copy)."""
        for f in ("name", "raw", "mode", "x", "y", "rot", "sx", "sy", "params", "pens", "tag",
                  "image", "layers"):
            setattr(self, f, getattr(other, f))
        self._cache.clear()

    def quarter_turned(self) -> bool:
        c, s = _cos_sin(self.rot)
        return abs(c) < 1e-9 or abs(s) < 1e-9

    def scale_to(self, w: float, h: float) -> None:
        """Make the part ``w`` x ``h`` mm on the bed, its top-left where it is.
        A part turned to an odd angle keeps its proportions (``w`` decides).
        A drawn shape is drawn again at the new size, so a rounded corner
        keeps its radius; anything else is stretched."""
        cw, ch = self.size()
        fx = w / cw if cw > 1e-9 else 1.0
        fy = h / ch if ch > 1e-9 else 1.0
        if not self.quarter_turned():
            fy = fx
        c, _s = _cos_sin(self.rot)
        dx, dy = (fy, fx) if abs(c) < 1e-9 else (fx, fy)   # 90/270: drawing x runs down the bed
        if self.params and self.params.get("kind") in ("rect", "rounded", "ellipse", "polygon",
                                                       "slot", "line"):
            from gerber2rml.engine.gcc_spirit import shapes
            x0, y0, x1, y1 = geometry.bbox([pl for pls in self.raw.values() for pl in pls])
            self.params = shapes.resized(self.params, max(0.01, (x1 - x0) * dx),
                                         max(0.01, (y1 - y0) * dy))
            colour = next(iter(self.raw), shapes.CUT)
            self.set_raw(shapes.shape_raw(self.params, colour))
        else:
            self.sx *= dx
            self.sy *= dy
            self._cache.clear()

    def turn_to(self, deg: float) -> None:
        """Turn to ``deg`` (clockwise), about the part's centre."""
        cx, cy = self.centre()
        self.rot = deg % 360
        w, h = self.size()
        self.x, self.y = cx - w / 2, cy - h / 2

    def mirror(self, axis: str) -> None:
        """Flip on the bed: ``"h"`` left-right, ``"v"`` top-bottom, in place."""
        cx, cy = self.centre()
        if axis == "h":
            self.sx = -self.sx
        else:
            self.sy = -self.sy
        self.rot = (-self.rot) % 360
        w, h = self.size()
        self.x, self.y = cx - w / 2, cy - h / 2

    def placed(self) -> dict[str, list[Polyline]]:
        return {op: [[(x + self.x, y + self.y) for x, y in pl] for pl in pls]
                for op, pls in self.local().items()}


def load_part(path: Path) -> Part:
    return import_part(path)[0]


def import_part(path: Path, unitless_mm: float = 1.0, text_rings=None,
                remembered: dict | None = None):
    """(Part, importer.Imported) for an SVG or DXF: cleaned up (loose lines
    joined, repeats dropped), each layer / colour given an operation from
    ``remembered`` (name -> op), its name or its colour. Raises ValueError."""
    from gerber2rml.engine.gcc_spirit import importer
    imp = importer.read(Path(path), unitless_mm=unitless_mm, text_rings=text_rings)
    p = Part(Path(path).stem, imp.raw, tag="import")
    ops = {k: importer.default_op(k, v, remembered, stroked=k in imp.stroked)
           for k, v in imp.raw.items()}
    if len(ops) > 1 or set(ops.values()) != {"cut"}:
        p.mode = "colour"
        p.layers = {k: (GUIDE if op == "ignore" else op) for k, op in ops.items()}
    n = open_raster_to_lines(p)
    if n:
        imp.fixes.append(f"{n} open line(s) on a raster layer engraved as lines")
    return p, imp


def open_raster_to_lines(part: Part) -> int:
    """Open paths whose operation is Raster have no inside to fill: they are
    set to Engrave (a traced line) instead, so they are not lost. Returns
    how many."""
    picks = [(k, i) for k, pls in part.raw.items() if part.op_of(k) == ENGRAVE
             for i, pl in enumerate(pls) if not _closed(pl)]
    if picks:
        part.set_raw(set_path_ops(part.raw, picks, ETCH)[0])
    return len(picks)


def scale_about_place(part: Part, k: float) -> None:
    """Scale the whole part by ``k`` (inches -> mm: 25.4), its top-left
    corner staying where it is."""
    part.sx *= k
    part.sy *= k


def split_part(part: Part) -> list[Part]:
    """The part as separate parts: each outermost closed outline with what
    is inside it (importer.split). Each new part keeps the part's turn,
    scale, mode, layers and settings, and its lines stay where they were."""
    from gerber2rml.engine.gcc_spirit import importer
    groups = importer.split(part.raw)
    if len(groups) < 2:
        return [part]
    fwd, _ = part.transform()
    out = []
    for n, raw in enumerate(groups, 1):
        q = part.copy()
        q.name = f"{part.name} {n}"
        q.params = None
        q.set_raw(raw)
        fq, _ = q.transform()
        r0 = next(iter(raw.values()))[0][0]
        a, b = fwd(r0), fq(r0)
        q.x, q.y = part.x + a[0] - b[0], part.y + a[1] - b[1]
        out.append(q)
    return out


def arrange(parts: list[Part], width: float, height: float, gap: float = 3.0,
            rotate: bool = True) -> bool:
    """Shelf-pack parts into width x height, biggest first, trying both
    orientations and keeping the packed height low. False if they don't fit."""
    x, y, shelf = 0.0, 0.0, 0.0
    ok = True
    for p in sorted(parts, key=lambda p: -(p.size()[0] * p.size()[1])):
        base = p.rot
        best = None
        for r in ([base, (base + 90) % 360] if rotate else [base]):
            p.rot = r
            w, h = p.size()
            if w > width + 1e-6:
                continue
            if x + w <= width + 1e-6:      # same shelf
                cand = (y + max(shelf, h), 0, r, x, y, max(shelf, h))
            else:                          # new shelf
                ny = y + shelf + gap
                cand = (ny + h, 1, r, 0.0, ny, h)
            if best is None or cand[:2] < best[:2]:
                best = cand
        if best is None:
            p.rot, ok = base, False
            continue
        _, new_shelf, p.rot, p.x, p.y, shelf = best
        if new_shelf:
            y = p.y
        w, h = p.size()
        x = p.x + w + gap
        if p.y + h > height + 1e-6:
            ok = False
    return ok


def make_job(parts: list[Part], settings: dict[str, PenSetting], passes: int = 1, name: str = "job",
             autofocus: bool = False, air: bool = True, kerf: float = 0.0,
             spread: bool = False, free_margin: float = 0.0, burn_holes: float = 0.0,
             bed: tuple[float, float] = (740.0, 460.0)) -> bytes:
    """The cut/score (vector) job. kerf: full cut width in mm; cut outlines
    are offset per part so parts come out at their drawn size (scoring lines
    are not offset). Engrave and guide lines are not in it: an engraving is a
    raster job of its own (raster.engrave_job). Raises ValueError when there
    is nothing to cut or score."""
    layers = plan_layers(parts, settings, passes, air=air, kerf=kerf, spread=spread,
                         free_margin=free_margin, burn_holes=burn_holes, bed=bed)
    return build_job(layers, name=name, autofocus=autofocus)


def plan_layers(parts: list[Part], settings: dict[str, PenSetting], passes: int = 1,
                air: bool = True, kerf: float = 0.0, spread: bool = False,
                free_margin: float = 0.0, burn_holes: float = 0.0,
                bed: tuple[float, float] = (740.0, 460.0)) -> list[Layer]:
    """The layers make_job sends, in the order they run (score, then cut;
    holes before outlines; the cut-free frames last)."""
    # per (op, setting): holes (cut first) and the rest (outlines, after the holes).
    # A part with its own settings (``pens``) gets layers of its own.
    holes_by: dict[tuple, list[Polyline]] = {}
    rest_by: dict[tuple, list[Polyline]] = {}
    setting_of: dict[tuple, PenSetting] = {}
    for p in parts:
        placed = {op: pls for op, pls in p.placed().items() if op in VECTOR_OPS}
        marks = placed.get("score", []) + placed.get(ETCH, [])
        for op, pls in placed.items():
            own = (p.pens or {}).get(op)
            st = PenSetting(float(own["power"]), float(own["speed"]), int(own["ppi"])) \
                if own else _pen(settings, op)
            key = (op, None if not own else (st.power, st.speed, st.ppi))
            setting_of[key] = st
            if op != "cut":
                rest_by.setdefault(key, []).extend(pls)
                continue
            # marked/scored outlines of the same part decide what is a hole
            holes, rest = geometry.split_holes(pls, context=marks)
            if burn_holes > 0:
                # burn holes away with fill lines instead of tracing them
                holes = geometry.burn_out(holes, burn_holes, kerf)
            elif kerf > 0:
                holes = geometry.kerf_offset(holes, kerf, context=rest + marks)
            if kerf > 0:
                rest = geometry.kerf_offset(rest, kerf, context=marks)
            holes_by.setdefault(key, []).extend(holes)
            rest_by.setdefault(key, []).extend(rest)
    layers = []
    for op in VECTOR_OPS:  # engraved lines, then scoring, cutting last
        keys = [k for k in setting_of if k[0] == op]
        keys.sort(key=lambda k: (k[1] is not None, k[1] or ()))   # the page's own first
        if op == "cut" and free_margin > 0 and (op, None) not in keys:
            keys.insert(0, (op, None))
            setting_of[(op, None)] = settings[op]
        for key in keys:
            holes = holes_by.get(key, [])
            holes = geometry.spread_heat(holes) if spread else geometry.inner_first(holes)
            pls = holes + geometry.inner_first(rest_by.get(key, []))
            if key == ("cut", None) and free_margin > 0:
                # cut each part free of the sheet, last of all
                pls += free_frames(parts, free_margin, bed)
            if pls:
                layers.append(Layer(op if key[1] is None else f"{op} {key[1][0]:g}/{key[1][1]:g}",
                                    setting_of[key], passes=passes, air=air, polylines=pls))
    if len(layers) > 15:
        raise ValueError(f"{len(layers)} different settings in one job: the laser has 15. "
                         "Give fewer parts their own settings.")
    # the default cut layer (with the free frames) runs last of the cuts
    cut_default = [l for l in layers if l.name == "cut"]
    if cut_default and free_margin > 0:
        layers = [l for l in layers if l.name != "cut"] + cut_default
    return layers


def _pen(settings: dict, op: str) -> PenSetting:
    if op == ETCH and ETCH not in settings:
        return default_etch(settings["score"])
    return settings[op]


def free_frames(parts: list[Part], margin: float, bed=(740.0, 460.0)) -> list[Polyline]:
    """A rectangle `margin` mm outside each part, clamped to the bed."""
    out = []
    for p in parts:
        w, h = p.size()
        x0, y0 = max(0.0, p.x - margin), max(0.0, p.y - margin)
        x1, y1 = min(bed[0], p.x + w + margin), min(bed[1], p.y + h + margin)
        out.append([(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)])
    return out


def frame_paths(parts: list[Part], margin: float = 0.0) -> list[Polyline]:
    """Outline of each part (or of its cut-free rectangle), for a pen-up frame trace."""
    return free_frames(parts, margin)


def load_gcc_parts(path: Path) -> list[Part]:
    """Parts back out of a saved job, at the same bed positions: every
    burned path, grouped so holes stay with the outline around them."""
    from .decode import decode
    d = decode(Path(path).read_bytes())
    polys, cur = [], []
    for _pen, down, x, y in d.moves:
        if not down:
            if len(cur) > 1:
                polys.append(cur)
            cur = [(x, y)]
        else:
            cur.append((x, y))
    if len(cur) > 1:
        polys.append(cur)
    if not polys:
        raise ValueError(f"{Path(path).name}: no cuts in the job")
    boxes = [geometry.bbox([pl]) for pl in polys]
    area = [(b[2] - b[0]) * (b[3] - b[1]) for b in boxes]
    order = sorted(range(len(polys)), key=lambda i: -area[i])
    groups: list[list[int]] = []
    for i in order:
        bx = boxes[i]
        for g in groups:
            ob = boxes[g[0]]
            if ob[0] <= bx[0] and ob[1] <= bx[1] and bx[2] <= ob[2] and bx[3] <= ob[3]:
                g.append(i)
                break
        else:
            groups.append([i])
    stem = Path(path).stem
    parts = []
    for n, g in enumerate(sorted(groups, key=lambda g: (boxes[g[0]][0], boxes[g[0]][1])), 1):
        pls = [polys[i] for i in g]
        x0, y0, _, _ = geometry.bbox(pls)
        p = Part(f"{stem}-{n}", {"#ff0000": pls})
        p.x, p.y = x0, y0
        parts.append(p)
    return parts

