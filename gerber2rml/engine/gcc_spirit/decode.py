"""Read a GCC job back: pen tables and HPGL moves.

Works on our own jobs and on jobs printed to FILE from GCC's Windows driver,
which is how DTU's material settings can be copied over.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from gerber2rml.engine.gcc_spirit.job import BED_H_MM, UNIT_MM


@dataclass
class Decoded:
    name: str = ""
    pens: dict[str, list[int]] = field(default_factory=dict)  # 'P','V','I',... -> 16 values
    # (pen, pen_down, x_mm, y_mm) in order
    moves: list[tuple[int, bool, float, float]] = field(default_factory=list)


_PEN_TABLE = re.compile(rb"\x1b!v(\d+)([A-Z])")
_NAME = re.compile(rb"\x1b!m(\d+)N")


def decode(data: bytes, bed_h: float = BED_H_MM) -> Decoded:
    """Moves come back in our frame: mm from the back-left 0 point, y down."""
    d = Decoded()
    m = _NAME.search(data)
    if m:
        n = int(m.group(1))
        d.name = data[m.end():m.end() + n].decode("latin-1")
    for m in _PEN_TABLE.finditer(data):
        n, key = int(m.group(1)), m.group(2).decode()
        raw = data[m.end():m.end() + n]
        if n == 64 and re.fullmatch(rb"\d{64}", raw):
            d.pens[key] = [int(raw[i:i + 4]) for i in range(0, 64, 4)]
        elif n == 16 and re.fullmatch(rb"[0-9]{16}", raw):
            d.pens[key] = [int(c) for c in raw.decode()]
        elif n == 16 and key == "D":
            d.pens[key] = list(raw)  # flag bytes: bit 0 auto focus, bit 1 air

    pen, relative, x, y = 1, False, 0.0, 0.0
    for bm in re.finditer(rb"\x1b%1B(.*?)\x1b%1A", data, re.S):
        blk = bm.group(1)
        # SmartCONTROL-style jobs set the start with ESC*p..X / ..Y (0.025 mm, y from the back)
        before = data[:bm.start()]
        px = re.findall(rb"\x1b\*p(-?\d+)X", before)
        py = re.findall(rb"\x1b\*p(-?\d+)Y", before)
        if px and py:
            x, y = int(px[-1]) * UNIT_MM, bed_h - int(py[-1]) * UNIT_MM
            d.moves.append((pen, False, x, bed_h - y))
        for cmd in re.split(rb"[;\n]", blk):
            cmd = cmd.strip()
            if len(cmd) < 2:
                continue
            op, arg = cmd[:2].decode("latin-1"), cmd[2:].decode("latin-1")
            if op == "SP" and arg:
                pen = int(arg)
            elif op == "PR":
                relative = True
            elif op == "PA":
                relative = False
            elif op in ("PU", "PD"):
                nums = [float(v) for v in arg.split(",") if v.strip()]
                for i in range(0, len(nums) - 1, 2):
                    dx, dy = nums[i] * UNIT_MM, nums[i + 1] * UNIT_MM
                    x, y = (x + dx, y + dy) if relative else (dx, dy)
                    d.moves.append((pen, op == "PD", x, bed_h - y))
    return d


def to_svg(d: Decoded, bed=(740.0, 460.0)) -> str:
    """Burned segments per pen in colour, pen-up travel as thin grey dashes."""
    colours = ["#d00", "#00c", "#080", "#c80", "#808", "#088"]
    w, h = bed
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}mm" height="{h}mm" '
             f'viewBox="0 0 {w} {h}"><rect width="{w}" height="{h}" fill="#fafafa" stroke="#999" stroke-width="0.5"/>']
    px, py = 0.0, 0.0
    for pen, down, x, y in d.moves:
        if down:
            c = colours[(pen - 2) % len(colours)]
            parts.append(f'<line x1="{px:.3f}" y1="{py:.3f}" x2="{x:.3f}" y2="{y:.3f}" stroke="{c}" stroke-width="0.4"/>')
        else:
            parts.append(f'<line x1="{px:.3f}" y1="{py:.3f}" x2="{x:.3f}" y2="{y:.3f}" stroke="#bbb" '
                         f'stroke-width="0.2" stroke-dasharray="2,2"/>')
        px, py = x, y
    parts.append("</svg>")
    return "\n".join(parts)


def merge_steps(moves):
    """Join straight runs of moves split into steps (SmartCONTROL-style jobs
    cut lines into <= 5 mm relative steps) back into single moves."""
    out = []
    for m in moves:
        if len(out) >= 2 and out[-1][:2] == m[:2]:
            (_, _, ax, ay), (_, _, bx, by) = out[-2], out[-1]
            cross = (bx - ax) * (m[3] - by) - (by - ay) * (m[2] - bx)
            dot = (bx - ax) * (m[2] - bx) + (by - ay) * (m[3] - by)
            if abs(cross) < 1e-6 and dot > 0:
                out[-1] = m
                continue
        out.append(m)
    return out
