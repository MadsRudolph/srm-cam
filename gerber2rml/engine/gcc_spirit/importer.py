"""Reading SVG and DXF drawings for the CO2 laser, faithfully (no Qt).

What a CAD export needs before it is cut:

* **Size.** DXF units come from ``$INSUNITS``; a drawing without units is
  reported (``unitless``) so the page can ask once. SVG sizes follow the
  file's width/height and viewBox (mm, in, pt, px at 96 dpi), through every
  nested transform (svgelements does the reading).
* **Layers.** A DXF's layers, or an SVG's named groups (Inkscape layers, or
  ``<g id="CUT">``), name what the lines are for; without names, the stroke
  colour does (a filled shape without a stroke is keyed ``fill:#rrggbb``).
  ``default_op`` guesses cut / score / engrave / ignore from the name.
* **Text.** SVG ``<text>`` is turned into outlines by a ``text_rings``
  callback the page gives (it has the fonts), so labels drawn as text in
  the CAD program are engraved, not lost.
* **Clean-up.** CAD programs write outlines as loose pieces and sometimes
  draw a line twice (a double cut, a burnt edge). Pieces whose ends meet
  within ``JOIN_MM`` are joined, a path that comes back to its start is
  closed, exact repeats are dropped, and what was done is said in one line.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from pathlib import Path

Polyline = list[tuple[float, float]]
JOIN_MM = 0.01
OPS = ("cut", "score", "etch", "engrave", "ignore")   # etch: a traced line, deeper than score
FILLED = " (filled)"        # an SVG layer's filled shapes, kept apart from its outlines
UNITLESS_CHOICES = {"mm": 1.0, "inches": 25.4}


@dataclass
class Imported:
    raw: dict[str, list[Polyline]]
    units: str = "mm"                  # what the file said
    unitless: bool = False             # a DXF that did not say: the page asks
    fixes: list[str] = field(default_factory=list)
    skipped: dict[str, int] = field(default_factory=dict)
    stroked: set = field(default_factory=set)   # SVG keys of outlines only (no fill)

    @property
    def size(self) -> tuple[float, float]:
        pts = [p for pls in self.raw.values() for pl in pls for p in pl]
        if not pts:
            return 0.0, 0.0
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        return max(xs) - min(xs), max(ys) - min(ys)

    def summary(self, name: str = "") -> str:
        w, h = self.size
        bits = [f"{name + ': ' if name else ''}{w:.1f} × {h:.1f} mm"]
        if len(self.raw) > 1:
            bits.append(f"{len(self.raw)} layers/colours")
        bits += self.fixes
        if self.skipped:
            bits.append("skipped " + ", ".join(f"{n} {k}" for k, n in sorted(self.skipped.items())))
        return " · ".join(bits)


# ---------------------------------------------------------------- reading
def read(path, unitless_mm: float = 1.0, text_rings=None) -> Imported:
    """``path`` (.svg or .dxf) as an Imported drawing, cleaned up.
    ``unitless_mm``: what one unit of a DXF without units is, in mm."""
    path = Path(path)
    ext = path.suffix.lower()
    if ext == ".dxf":
        imp = read_dxf(path, unitless_mm)
    elif ext == ".svg":
        imp = read_svg(path, text_rings)
    else:
        raise ValueError(f"{path.name}: not a drawing this page reads (SVG or DXF)")
    raw, fixes = clean(imp.raw)
    imp.raw = raw
    imp.fixes = fixes + imp.fixes
    if not imp.raw:
        raise ValueError(f"{path.name}: no lines found")
    return imp


def read_dxf(path: Path, unitless_mm: float = 1.0) -> Imported:
    from gerber2rml.engine import dxf_traces as dt
    raw_bytes = path.read_bytes()
    if raw_bytes.startswith(b"AutoCAD Binary DXF"):
        raise ValueError(f"{path.name} is a binary DXF; save it as ASCII DXF")
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        text = raw_bytes.decode("cp1252", errors="replace")
    secs = dt._sections(text)
    if "ENTITIES" not in secs:
        raise ValueError(f"{path.name}: no drawing in it (no ENTITIES section)")
    code = dt._header_units(secs.get("HEADER", []))
    unitless = code == 0
    k = unitless_mm if unitless else dt._UNITS.get(code, 1.0)
    units = "unitless" if unitless else dt._UNIT_NAME.get(code, "mm")
    skipped: dict[str, int] = {}
    raw: dict[str, list[Polyline]] = {}
    for pc in dt._pieces(dt._entities(secs["ENTITIES"]), dt._blocks(secs.get("BLOCKS", [])),
                         skipped):
        pts = [(x * k, y * k) for x, y in pc.points]
        if pc.closed and pts and pts[0] != pts[-1]:
            pts.append(pts[0])
        if len(pts) > 1:
            raw.setdefault(pc.layer, []).append(pts)
    if raw:
        maxy = max(y for pls in raw.values() for pl in pls for _, y in pl)
        raw = {lay: [[(x, maxy - y) for x, y in pl] for pl in pls] for lay, pls in raw.items()}
    return Imported(raw, units=units, unitless=unitless, skipped=skipped)


_AUTO_ID = re.compile(r"^(g|group|layer|svg_?|path|id)[-_]?\d+$", re.I)


def _group_name(g) -> str | None:
    """An SVG group's layer name: its Inkscape label, or an id a person gave
    it ("CUT", "ENGRAVE_TEXT"), not one a program numbered ("g123", "layer1")."""
    for key, v in g.values.items():
        if str(key).endswith("label") and v:
            return str(v)
    gid = g.values.get("id")
    if gid and not _AUTO_ID.match(str(gid)):
        return str(gid)
    return None


def _has(paint) -> bool:
    return paint is not None and paint.value is not None


def _filled(el) -> bool:
    """A shape with a fill (a <line> has no inside, whatever its fill says)."""
    from svgelements import SimpleLine
    return _has(getattr(el, "fill", None)) and not isinstance(el, SimpleLine)


def _colour_key(el) -> str:
    stroke = getattr(el, "stroke", None)
    if stroke is not None and stroke.value is not None:
        return stroke.hex[:7].lower()
    fill = getattr(el, "fill", None)
    if fill is not None and fill.value is not None:
        return "fill:" + fill.hex[:7].lower()
    return "none"


def _flatten(seg, mm: float) -> list[complex]:
    from svgelements import Close, Line, Move
    if isinstance(seg, Move):
        return []
    if isinstance(seg, (Line, Close)):
        return [complex(seg.end.x, seg.end.y)]
    length = seg.length(error=1e-4) * mm
    # chords of at most 0.2 mm, and at least 8 a curve: within ~0.002 mm
    # of the true curve on a 3 mm radius, smooth on acrylic edges
    n = max(8, int(math.ceil(length / 0.2)))
    return [complex(*seg.point(i / n)) for i in range(1, n + 1)]


def read_svg(path: Path, text_rings=None) -> Imported:
    """Shapes keyed by their named group (layer) when they have one, else by
    stroke colour. ``text_rings(text, size, family, bold)`` -> (rings at the
    baseline origin in the same units as size, advance width) turns text
    into outlines; without it text is counted as skipped."""
    from svgelements import SVG, Group, Length, Matrix, Path as SPath, Shape, Text
    svg = SVG.parse(str(path), reify=True, ppi=96.0)
    mm = 1.0 / Length("1mm").value(ppi=96.0)
    raw: dict[str, list[Polyline]] = {}
    skipped: dict[str, int] = {}
    stroked: set = set()
    filled: set = set()

    def hidden(el):
        return el.values.get("visibility") == "hidden" or el.values.get("display") == "none"

    def key_of(el, layer):
        """A layer's filled shapes are kept apart from its outlines: a fill
        is rastered, an outline traced (as Illustrator sends them)."""
        if layer is None:
            key = _colour_key(el)
        else:
            key = layer + FILLED if _filled(el) else layer
        if not _filled(el) and key != "none":
            stroked.add(key)
        else:
            filled.add(key)
        return key

    def add_shape(el, layer):
        key = key_of(el, layer)
        if layer is None and key == "none":
            skipped["invisible shapes"] = skipped.get("invisible shapes", 0) + 1
            return
        p = SPath(el)
        p.reify()
        cur: list[complex] = []
        polys: list[list[complex]] = []
        from svgelements import Close, Move
        for seg in p.segments():
            if isinstance(seg, Move):
                if len(cur) > 1:
                    polys.append(cur)
                cur = [complex(seg.end.x, seg.end.y)]
                continue
            if not cur and seg.start is not None:
                cur = [complex(seg.start.x, seg.start.y)]
            cur.extend(_flatten(seg, mm))
            if isinstance(seg, Close):
                polys.append(cur)
                cur = []
        if len(cur) > 1:
            polys.append(cur)
        for pl in polys:
            raw.setdefault(key, []).append([(z.real * mm, z.imag * mm) for z in pl])

    def add_text(el, layer):
        if not el.text or not el.text.strip():
            return
        if text_rings is None:
            skipped["text"] = skipped.get("text", 0) + 1
            return
        size = float(el.font_size or 16.0)
        bold = str(el.font_weight).lower() in ("bold", "bolder", "600", "700", "800", "900")
        rings, advance = text_rings(el.text, size, str(el.font_family or ""), bold)
        anchor = (el.values.get("text-anchor") or "start").strip()
        dx = -advance / 2 if anchor == "middle" else -advance if anchor == "end" else 0.0
        m = Matrix(el.transform) if el.transform is not None else Matrix()
        key = key_of(el, layer)
        for r in rings:
            out = []
            for gx, gy in r:
                x, y = m.point_in_matrix_space((el.x + dx + gx, el.y + gy))
                out.append((x * mm, y * mm))
            raw.setdefault(key, []).append(out)

    def walk(group, layer):
        for c in group:
            if isinstance(c, Group):
                if hidden(c):
                    continue
                walk(c, _group_name(c) or layer)
            elif isinstance(c, Text):
                if not hidden(c):
                    add_text(c, layer)
            elif isinstance(c, Shape):
                if not hidden(c):
                    add_shape(c, layer)

    walk(svg, None)
    fixes = []
    return Imported(raw, units="from the file", fixes=fixes, skipped=skipped,
                    stroked=stroked - filled)


# ---------------------------------------------------------------- cleaning up
def _key(p, q=1e-6):
    return (round(p[0] / q), round(p[1] / q))


def dedupe(pls: list[Polyline]) -> tuple[list[Polyline], int]:
    """Each straight piece drawn once: a piece seen before (either way
    round) is dropped and the path split there. Returns (paths, how many
    paths had a repeat)."""
    seen = set()
    out, hit = [], 0
    for pl in pls:
        pieces, cur, lost = [], [pl[0]], False
        for a, b in zip(pl, pl[1:]):
            ka, kb = _key(a, 1e-3), _key(b, 1e-3)
            if ka == kb:
                continue                       # a zero-length piece
            k = (ka, kb) if ka <= kb else (kb, ka)
            if k in seen:
                lost = True
                if len(cur) > 1:
                    pieces.append(cur)
                cur = [b]
                continue
            seen.add(k)
            cur.append(b)
        if len(cur) > 1:
            pieces.append(cur)
        hit += lost
        out.extend(pieces)
    return out, hit


def join(pls: list[Polyline], tol: float = JOIN_MM) -> list[Polyline]:
    """Open paths whose ends meet within ``tol`` joined into longer ones; a
    path that comes back to its start (within ``tol``) is closed exactly."""
    def close(pl):
        if len(pl) > 2 and math.dist(pl[0], pl[-1]) <= tol:
            pl = list(pl)
            pl[-1] = pl[0]
        return pl

    closed = []
    open_ = []
    for pl in pls:
        pl = close(pl)
        (closed if len(pl) > 2 and pl[0] == pl[-1] else open_).append(list(pl))
    # endpoints in a grid of tol-sized cells; neighbours are checked too
    cell = lambda p: (math.floor(p[0] / tol), math.floor(p[1] / tol))   # noqa: E731
    grid: dict[tuple, set] = {}

    def put(i, p):
        grid.setdefault(cell(p), set()).add(i)

    def drop(i, p):
        s = grid.get(cell(p))
        if s:
            s.discard(i)

    def near(p, skip):
        cx, cy = cell(p)
        best, bd = None, tol
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for j in grid.get((cx + dx, cy + dy), ()):
                    if j == skip or paths[j] is None:
                        continue
                    for end in (0, -1):
                        d = math.dist(p, paths[j][end])
                        if d <= bd:
                            best, bd = (j, end), d
        return best

    paths: list = open_
    for i, pl in enumerate(paths):
        put(i, pl[0])
        put(i, pl[-1])
    out = []
    for i in range(len(paths)):
        if paths[i] is None:
            continue
        chain = paths[i]
        drop(i, chain[0])
        drop(i, chain[-1])
        paths[i] = None
        for _ in range(2):                    # grow at the tail, then at the head
            while math.dist(chain[0], chain[-1]) > tol or len(chain) < 3:
                got = near(chain[-1], i)
                if got is None:
                    break
                j, end = got
                other = paths[j]
                drop(j, other[0])
                drop(j, other[-1])
                paths[j] = None
                chain = chain + (other[1:] if end == 0 else other[-2::-1])
            chain.reverse()
        out.append(close(chain))
    return closed + out


def clean(raw: dict[str, list[Polyline]], tol: float = JOIN_MM):
    """(cleaned raw, notes): repeats dropped, touching ends joined, closed."""
    out, doubled, n_open_before, n_closed_before = {}, 0, 0, 0
    n_open_after, n_closed_after = 0, 0
    for k, pls in raw.items():
        pls = [pl for pl in pls if len(pl) > 1]
        n_open_before += sum(1 for pl in pls if math.dist(pl[0], pl[-1]) > tol)
        n_closed_before += sum(1 for pl in pls if math.dist(pl[0], pl[-1]) <= tol and len(pl) > 2)
        pls, hit = dedupe(pls)
        doubled += hit
        pls = join(pls, tol)
        n_open_after += sum(1 for pl in pls if pl[0] != pl[-1])
        n_closed_after += sum(1 for pl in pls if pl[0] == pl[-1] and len(pl) > 2)
        if pls:
            out[k] = pls
    notes = []
    made = n_closed_after - n_closed_before
    if n_open_before > n_open_after:
        notes.append(f"joined {n_open_before} loose lines into "
                     f"{n_open_after + max(0, made)} paths"
                     + (f" ({made} closed shapes)" if made > 0 else ""))
    if doubled:
        notes.append(f"removed lines drawn twice in {doubled} place(s)")
    return out, notes


# ---------------------------------------------------------------- what to do with each layer
_WORDS = (("ignore", ("ignore", "dim", "construction", "hidden", "defpoints", "guide", "ref",
                      "note", "border", "title", "not_for", "optional")),
          ("engrave", ("engrave", "etch", "raster", "fill", "text")),
          ("score", ("score", "mark", "bend", "fold", "line", "vector")),
          ("cut", ("cut", "outline", "contour", "profile", "edge", "hole")))


def default_op(key: str, paths: list[Polyline] | None = None, remembered: dict | None = None,
               stroked: bool = False):
    """What a layer / colour is for: remembered first, then its name, then
    its colour (red cut, blue score, black engrave; a fill-only shape is
    engraved). ``engrave`` fills (raster); outlines only (``stroked``, from
    an SVG) are traced instead (``etch``), as are open lines, which have no
    inside to fill."""
    if remembered and key in remembered and remembered[key] in OPS:
        return remembered[key]
    low = key.lower()
    op = None
    for name, words in _WORDS:
        if any(w in low for w in words):
            op = name
            break
    if op is None:
        if low.startswith("fill:"):
            op = "engrave"
        elif low in ("#0000ff", "blue"):
            op = "score"
        elif low in ("#000000", "black"):
            op = "engrave"
        elif low == "none":
            op = "ignore"
        else:
            op = "cut"
    if op == "engrave" and (stroked or (paths and not any(
            pl[0] == pl[-1] and len(pl) > 2 for pl in paths))):
        op = "etch"
    return op


# ---------------------------------------------------------------- splitting
def split(raw: dict[str, list[Polyline]]) -> list[dict[str, list[Polyline]]]:
    """One drawing as separate pieces: each outermost closed outline with
    everything inside it; anything outside every outline on its own."""
    from shapely.geometry import Point, Polygon
    items = [(k, pl) for k, pls in raw.items() for pl in pls]
    rings = []
    for i, (k, pl) in enumerate(items):
        if len(pl) > 3 and pl[0] == pl[-1]:
            poly = Polygon(pl)
            if poly.is_valid and poly.area > 0:
                rings.append((poly.area, i, poly))
    rings.sort(reverse=True)
    owner: dict[int, int] = {}
    tops: list[tuple[int, Polygon]] = []
    for _area, i, poly in rings:
        for t, tp in tops:
            if tp.contains(poly.representative_point()) and tp.buffer(1e-6).contains(poly):
                owner[i] = t
                break
        else:
            tops.append((i, poly))
            owner[i] = i
    for i, (k, pl) in enumerate(items):
        if i in owner:
            continue
        p = Point(pl[len(pl) // 2])
        for t, tp in tops:
            if tp.buffer(1e-6).contains(p):
                owner[i] = t
                break
        else:
            owner[i] = i
    groups: dict[int, dict[str, list[Polyline]]] = {}
    for i, (k, pl) in enumerate(items):
        groups.setdefault(owner[i], {}).setdefault(k, []).append(pl)
    return list(groups.values())
