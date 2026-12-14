"""Build a GCC LaserPro (Spirit) vector job: PJL + PCL wrapper around HPGL.

Format from the fellesverkstedet reverse engineering (fabmodules path_gcc.c,
verified cutting on a Spirit LS in 2014) and a dump from GCC's own Windows
driver (tests/illustrator-driver-dump.gcc):

    @PJL JOB NAME=...  ESC E  @PJL ENTER LANGUAGE=PCL  ESC%-12345X ESC E
    ESC&u254D  ESC*p100X ESC*p100Y  ESC!m<n>N<name>
    ESC!r<ppi>I  ESC!r<power>P                      raster defaults
    ESC!v64P<16 x 4 digits>  power per pen,  per mille (1000 = 100 %)
    ESC!v64V<16 x 4 digits>  speed per pen,  per mille
    ESC!v64I<16 x 4 digits>  PPI per pen
    ESC!v16R<16 x '1'>       (unknown; GCC's driver always sends ones)
    ESC!v16D<16 bytes>       per-pen flags: bit 0 auto focus, bit 1 air assist
                             (github.com/tmarkettos/gccspirit-lasercutter-pythondriver)
    ESC%1B ;SPn; PUx,y;PDx,y;...  ESC%1A           HPGL vector block
    ESC E ESC%-12345X @PJL EOJ

HPGL units are 1/1016 inch (0.025 mm). HPGL y=0 is the FRONT edge of the bed
and y grows toward the back (tested on DTU's Spirit 2026-12-13: a job at
y=10 mm landed front-left). Our geometry is y-down from the back-left 0 point,
so y is flipped against the bed depth. A pen must be selected (SP) before the first move,
or the laser fires on pen-up moves too.
"""
from __future__ import annotations

from dataclasses import dataclass, field

ESC = "\x1b"
UNIT_MM = 0.025  # one HPGL unit
BED_H_MM = 460.0  # Spirit bed depth, used to flip y
NPENS = 16


@dataclass
class PenSetting:
    power: float  # percent, 0-100
    speed: float  # percent, 0-100
    ppi: int      # pulses per inch, 1-1000

    def check(self) -> None:
        if not 0 <= self.power <= 100:
            raise ValueError(f"power {self.power} % outside 0-100")
        if not 0 < self.speed <= 100:
            raise ValueError(f"speed {self.speed} % outside 0-100")
        if not 1 <= self.ppi <= 1000:
            raise ValueError(f"ppi {self.ppi} outside 1-1000")
        for what, v in (("power", self.power), ("speed", self.speed)):
            if abs(v * 10 - round(v * 10)) > 1e-6:
                raise ValueError(f"{what} {v} %: the laser takes 0.1 % steps")


@dataclass
class Layer:
    """Polylines cut with one pen setting. Points in mm, origin top-left, y down."""
    name: str
    setting: PenSetting
    passes: int = 1
    air: bool = True  # SmartAIR air assist while this layer runs
    polylines: list[list[tuple[float, float]]] = field(default_factory=list)


def _pen_values(vals: list[int]) -> str:
    return "".join(f"{max(0, min(9999, v)):04d}" for v in vals)


def build_job(layers: list[Layer], name: str = "job", autofocus: bool = False,
              travel_only: bool = False, style: str = "gcc", **kw) -> bytes:
    """Build a job. style "gcc" (default): SmartCONTROL's layout, which moves
    fast to the start and starts by itself. style "pjl": our first format
    (GCC printer-driver layout), kept for reference; its move to the start crawls."""
    if style == "pjl":
        return build_job_pjl(layers, name=name, autofocus=autofocus, travel_only=travel_only, **kw)
    return build_job_gcc(layers, name=name, autofocus=autofocus, travel_only=travel_only)


def build_job_pjl(layers: list[Layer], name: str = "job", origin_mm=(0.0, 0.0),
              bed_h: float = BED_H_MM, autofocus: bool = False, travel_only: bool = False,
              start_cursor: bool = True, smartact: bool | None = None,
              head_speed: int | None = None, cambridge_preamble: bool = False) -> bytes:
    """Layers are cut in list order; layer i uses pen i+2 (SP2.. as GCC's driver
    does). Pen 1 is a fast 0 % travel pen for the move to each layer's start.
    Unused pens copy the first layer's values.
    """
    layers = [l for l in layers if l.polylines]
    if travel_only and any(l.setting.power != 0 for l in layers):
        raise ValueError("a travel-only job must have 0 % power")
    if not layers:
        raise ValueError("nothing to cut")
    if len(layers) > NPENS - 1:
        raise ValueError("too many layers")
    for l in layers:
        l.setting.check()

    power = [int(round(layers[0].setting.power * 10))] * NPENS
    speed = [int(round(layers[0].setting.speed * 10))] * NPENS
    ppi = [int(layers[0].setting.ppi)] * NPENS
    for i, l in enumerate(layers):
        idx = i + 1  # pen SP(i+2) -> array slot i+1
        power[idx] = int(round(l.setting.power * 10))
        speed[idx] = int(round(l.setting.speed * 10))
        ppi[idx] = int(l.setting.ppi)
    # per-pen flag bytes: bit 0 auto focus, bit 1 air assist. Like GCC's
    # driver, only the pens in use get flags; unused pens are 0.
    flags = [0] * NPENS
    for i, l in enumerate(layers):
        flags[i + 1] = (1 if autofocus else 0) | (2 if l.air else 0)
    # Pen 1 = travel pen: 0 % power, 100 % speed. The laser makes a pen-up
    # move at the selected pen's speed, so moving to the start of a 0.6 %
    # cut with the cut pen selected crawled across the bed (DTU, 2026-12-13).
    power[0], speed[0], ppi[0] = 0, 1000, 400
    flags[0] = 2 if any(l.air for l in layers) else 0  # don't toggle the compressor

    name = "".join(c for c in name if 32 <= ord(c) < 127)[:40] or "job"
    ox, oy = origin_mm
    out = [
        f"@PJL JOB NAME={name}\r\n{ESC}E@PJL ENTER LANGUAGE=PCL\r\n{ESC}%-12345X",
        f"{ESC}E",
        f"{ESC}&u254D",
        f"{ESC}*p100X{ESC}*p100Y" if start_cursor else "",
        # ESC!rnA: SmartACT (GCC motion control) 0 = off, 1 = on; GCC's driver always sends it
        "" if smartact is None else f"{ESC}!r{1 if smartact else 0}A",
        f"{ESC}!m{len(name)}N{name}",
        f"{ESC}!r{ppi[1]}I{ESC}!r{power[1]}P",
        f"{ESC}!v16R{'1' * NPENS}",
        f"{ESC}!v64P{_pen_values(power)}",
        f"{ESC}!v64V{_pen_values(speed)}",
        f"{ESC}!v64I{_pen_values(ppi)}",
        f"{ESC}!v16D" + "".join(chr(f) for f in flags),
        # ESC!rnI / ESC!rnK: head speed settings in per mille (Cambridge's
        # driver sends 1000/1000). EXPERIMENT: does this set the travel speed?
        f"{ESC}!r{head_speed}I{ESC}!r{head_speed}K" if head_speed else "",
        (f"{ESC}*t508R{ESC}&u508D{ESC}!r0N{ESC}%1A{ESC}!r1000I{ESC}!r1000K{ESC}!r500P"
         f"{ESC}*t508R{ESC}&u508D{ESC}!m0S{ESC}!s1S") if cambridge_preamble else "",
        f"{ESC}%1B",
    ]
    for i, l in enumerate(layers):
        first = True
        for _ in range(max(1, l.passes)):
            for pl in l.polylines:
                if len(pl) < 2:
                    continue
                pts = [(round((x + ox) / UNIT_MM), round((bed_h - (y + oy)) / UNIT_MM)) for x, y in pl]
                # kerf compensation can push a part on the bed edge a hair past it
                edge = round(0.5 / UNIT_MM)
                if any(x < -edge or y < -edge for x, y in pts):
                    raise ValueError("geometry outside the bed")
                pts = [(max(0, x), max(0, y)) for x, y in pts]
                if first:  # fast move to the layer's start with the travel pen
                    s = f";SP1;PU{pts[0][0]},{pts[0][1]};SP{i + 2};"
                    first = False
                else:
                    s = f"PU{pts[0][0]},{pts[0][1]};"
                prev = pts[0]
                for p in pts[1:]:
                    if p != prev:
                        s += f"{'PU' if travel_only else 'PD'}{p[0]},{p[1]};"
                        prev = p
                out.append(s + "\n")
    # GCC's driver ends every vector block with PU;ZS0;RS0; (not standard HPGL;
    # added after the air assist stayed on after a job on DTU's laser).
    out.append("PU;ZS0;RS0;")
    out.append(f"{ESC}%1A{ESC}E{ESC}%-12345X@PJL EOJ \r\n")
    return "".join(out).encode("ascii")


def build_travel_job(paths: list[list[tuple[float, float]]], name: str = "frame",
                     speed: float = 30.0, bed_h: float = BED_H_MM, **kw) -> bytes:
    """Move the head along paths WITHOUT firing: every move is pen-up and
    every pen has 0 % power. With the red pointer on, it shows where a job
    will land."""
    lay = Layer("travel", PenSetting(0, speed, 400), air=False, polylines=paths)
    return build_job([lay], name=name, travel_only=True, **kw)


def point_paths(x: float, y: float, r: float = 3.0, turns: int = 12) -> list[list[tuple[float, float]]]:
    """A small circle traced many times, so the red dot lingers at (x, y)."""
    import math
    ring = [(x + r * math.cos(a / 16 * 2 * math.pi), y + r * math.sin(a / 16 * 2 * math.pi)) for a in range(17)]
    return [[(x, y)] + ring * turns + [(x, y)]]


# --- GCC SmartCONTROL-style job (recorded 2026-12-13, tests/smartcontrol-square-20mm.gcc) ---
# SmartCONTROL's job moved the head FAST to the start and started without
# pressing Start. Differences from our old job: no @PJL, extra tables
# (!v64K, !v16C), a PCL preamble, the start set with ESC*p..X/Y (0.025 mm,
# y from the BACK edge), then HPGL in RELATIVE coordinates (PR), and a
# closing ESC*p park block.
STATUS_QUERY = bytes.fromhex("1a2469325 20d0000000032520000001176 54c0".replace(" ", ""))
RESET = f"{ESC}%1A{ESC}E{ESC}%-12345X".encode("ascii")


def build_job_gcc(layers: list[Layer], name: str = "job", autofocus: bool = False,
                  travel_only: bool = False, x_offset_mm: float = 0.0, park: bool = True) -> bytes:
    """Same layers/pens as build_job (layer i -> pen i+2, pen 1 = travel pen),
    in SmartCONTROL's job layout. x_offset_mm: added to the ESC*p start X
    (SmartCONTROL's start X looked 50 mm larger than its drawing; unconfirmed)."""
    layers = [l for l in layers if l.polylines]
    if not layers:
        raise ValueError("nothing to cut")
    if len(layers) > NPENS - 1:
        raise ValueError("too many layers")
    for l in layers:
        l.setting.check()
    if travel_only and any(l.setting.power != 0 for l in layers):
        raise ValueError("a travel-only job must have 0 % power")
    power = [int(round(layers[0].setting.power * 10))] * NPENS
    speed = [int(round(layers[0].setting.speed * 10))] * NPENS
    ppi = [int(layers[0].setting.ppi)] * NPENS
    flags = [0] * NPENS
    for i, l in enumerate(layers):
        power[i + 1] = int(round(l.setting.power * 10))
        speed[i + 1] = int(round(l.setting.speed * 10))
        ppi[i + 1] = int(l.setting.ppi)
        flags[i + 1] = (1 if autofocus else 0) | (2 if l.air else 0)
    power[0], speed[0], ppi[0] = 0, 1000, 400
    flags[0] = 2 if any(l.air for l in layers) else 0

    u = lambda mm: round(mm / UNIT_MM)
    paths = [[(u(x), u(y)) for x, y in pl] for l in layers for pl in l.polylines if len(pl) >= 2]
    for pl in paths:
        if any(x < -20 or y < -20 for x, y in pl):  # 0.5 mm kerf slack
            raise ValueError("geometry outside the bed")
    sx, sy = max(0, paths[0][0][0]), max(0, paths[0][0][1])
    px = sx + u(x_offset_mm)

    name = "".join(c for c in name if 32 <= ord(c) < 127)[:40] or "job"
    z16 = "\0" * NPENS
    out = [
        f"{ESC}%-12345X{ESC}E{ESC}!r10R{ESC}!r0A{ESC}!m{len(name)}N{name}",
        f"{ESC}!v64I{_pen_values(ppi)}{ESC}!v64K{'0000' * NPENS}",
        f"{ESC}!v64V{_pen_values(speed)}{ESC}!v64P{_pen_values(power)}",
        f"{ESC}!v16C{z16}{ESC}!v16D{''.join(chr(f) for f in flags)}{ESC}!v16C{z16}",
        f"{ESC}*t1016R{ESC}&u1016D{ESC}&s0S{ESC}%1A{ESC}!r500I{ESC}!r500K{ESC}!r500P",
        f"{ESC}*t1016R{ESC}&u1016D{ESC}!m1S",
        f"{ESC}*p{px}E{ESC}*p{sy}F{ESC}*p{px}X{ESC}*p{sy}Y{ESC}*r1A{ESC}*rC",
        f"{ESC}%1B;PR;",
    ]
    # HPGL relative moves; HPGL +y points to the back, our y points to the front
    cx, cy = sx, sy
    for i, l in enumerate(layers):
        first = True
        for _ in range(max(1, l.passes)):
            for pl in l.polylines:
                if len(pl) < 2:
                    continue
                pts = [(max(0, u(x)), max(0, u(y))) for x, y in pl]
                s = ""
                if pts[0] != (cx, cy):   # travel with the fast 0 % pen
                    s += f"SP1;PU{pts[0][0] - cx},{cy - pts[0][1]};SP{i + 2};"
                elif first:
                    s += f"SP{i + 2};"
                first = False
                cx, cy = pts[0]
                for p in pts[1:]:
                    if p != (cx, cy):
                        # SmartCONTROL splits lines into relative steps of <= 200 units (5 mm)
                        dx, dy = p[0] - cx, cy - p[1]
                        n = max(1, -(-max(abs(dx), abs(dy)) // 200))
                        done_x = done_y = 0
                        for k in range(1, n + 1):
                            tx, ty = round(dx * k / n), round(dy * k / n)
                            s += f"{'PU' if travel_only else 'PD'}{tx - done_x},{ty - done_y};"
                            done_x, done_y = tx, ty
                        cx, cy = p
                out.append(s + "\n")
    out.append("PU;ZS0;RS0;;")
    # park block exactly as SmartCONTROL wrote it (E = 29048 - start X in both recordings)
    if park:
        out.append(f"{ESC}%1A{ESC}*p{29048 - px}E{ESC}*p0F{ESC}*p22960X{ESC}*p0Y{ESC}*r1A{ESC}*rC{ESC}E{ESC}%-12345X")
    else:  # leave the head where the job ended (jogging)
        out.append(f"{ESC}%1A{ESC}E{ESC}%-12345X")
    return "".join(out).encode("latin-1")


def build_move_job(x: float, y: float) -> bytes:
    """Move the head to (x, y) mm and stay there; laser off (0 % power, PU only)."""
    lay = Layer("move", PenSetting(0, 100, 400), air=False, polylines=[[(x, y), (x, y)]])
    return build_job_gcc([lay], name="move", travel_only=True, park=False)
