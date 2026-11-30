"""Job/Tool parameter dataclasses and SRM-20 defaults (see docs/design.md §4)."""
import math
from dataclasses import dataclass

# The copper-clad the lab stocks: every sheet is 160 x 100 mm (W x H).
DEFAULT_STOCK_MM = (160.0, 100.0)


@dataclass
class TraceJob:
    bit_diameter: float = 0.4    # mm (1/64") — flat endmill cut width
    cut_depth: float = 0.15      # mm, single pass (validated on the SRM-20 with a
                                 # sharp flat endmill; 0.10 left thin copper bridges)
    offsets: int = 2             # isolation passes; -1 = clear all copper
    stepover: float = 0.5        # fraction of bit diameter
    cut_pinches: bool = False    # Sever gaps narrower than the cut width by
                                 # driving down the middle of them, trimming
                                 # both neighbours, instead of leaving the
                                 # short (see engine/pinch.py). Off by default:
                                 # it destroys pad on purpose, so it has to be
                                 # asked for.
    xy_feed: float = 4.0         # mm/s
    plunge_feed: float = 1.0     # mm/s
    travel_z: float = 2.0        # mm
    # --- V-bit (engraving bit) support -------------------------------------
    # A V-bit's cut width grows with depth, so for tight SMD traces we drive it
    # "width-first": the operator sets target_width and the depth is back-solved.
    # tool_type == "flat" keeps the original flat-endmill behaviour untouched.
    tool_type: str = "flat"      # "flat" | "vbit"
    tip_diameter: float = 0.1    # mm — flat at the very tip of the V (T)
    included_angle: float = 30.0  # deg — full included angle of the V (theta)
    target_width: float = 0.2    # mm — desired effective cut width for a V-bit (W)

    # -- V-bit geometry: W = T + 2*D*tan(theta/2), and its inverse ----------
    def width_at_depth(self, depth):
        """Effective cut width of the V-bit at cut depth ``depth`` (mm)."""
        half = math.radians(self.included_angle) / 2.0
        return self.tip_diameter + 2.0 * depth * math.tan(half)

    def depth_for_width(self, width):
        """Cut depth (mm) needed to reach effective width ``width``. Clamped at
        0: a width at or below the tip diameter is the tip alone (no plunge)."""
        half = math.radians(self.included_angle) / 2.0
        t = math.tan(half)
        if t <= 0:
            return 0.0
        return max(0.0, (width - self.tip_diameter) / (2.0 * t))

    def effective_cut_depth(self):
        """Depth the cut should plunge to. Flat: the configured ``cut_depth``.
        V-bit: the depth that yields ``target_width`` (width-first)."""
        if self.tool_type == "vbit":
            return self.depth_for_width(self.target_width)
        return self.cut_depth

    def effective_diameter(self):
        """Cut width the toolpath engine should isolate by. Flat: the bit
        diameter. V-bit: the width at the (derived) cut depth — i.e. the
        achievable ``target_width`` once depth is clamped to >= 0."""
        if self.tool_type == "vbit":
            return self.width_at_depth(self.effective_cut_depth())
        return self.bit_diameter

    def width_sensitivity(self):
        """How fast the cut width changes with depth: dW/dD = 2*tan(theta/2).
        For a flat endmill this is 0 (width is depth-independent). This is the
        amplification factor from a surface-height error to a trace-width error,
        which is why a V-bit must run over a dense bed-leveling mesh."""
        if self.tool_type != "vbit":
            return 0.0
        return 2.0 * math.tan(math.radians(self.included_angle) / 2.0)


@dataclass
class DrillJob:
    bit_diameter: float = 0.8    # mm — the drill bit / end mill in the spindle
    single_bit: bool = True      # DEFAULT: one bit for everything -> one file,
                                 #          plunge holes that fit, interpolate (circle
                                 #          out) larger ones. We almost always run a
                                 #          single bit. Set False to opt into one file
                                 #          per hole diameter, each plunged with a
                                 #          matching bit (multi-bit / bit-change run).
    cut_depth: float = 2.5       # mm per peck. Deeper than the board, so a plain
                                 # hole is ONE plunge: the drill ladder card
                                 # (2026-11-17) drilled 0.8 mm holes clean in
                                 # one plunge at up to 15 mm/s. Circled (larger) holes
                                 # still step down at most INTERP_MAX_STEP.
    total_depth: float = 2.0     # mm: 1.8 left the holes not quite through a
                                 # 1.6 mm board (drill ladder 2, 2026-11-17)
    peck_retract: float = 0.5    # mm above the surface to lift BETWEEN pecks of one
                                 # hole (chip clearing). The full travel_z retract
                                 # only happens when leaving the hole for the next.
    xy_feed: float = 4.0
    plunge_feed: float = 15.0    # mm/s: one plunge clean at 15 on ladder 2
    travel_z: float = 2.0


@dataclass
class CutoutJob:
    bit_diameter: float = 0.8    # mm (1/32")
    cut_depth: float = 1.0       # mm per pass: two passes. Cut-out ladder
                                 # (2026-11-17): 2 passes clean up to 12 mm/s;
                                 # 1 pass made the SRM-20 skip steps at 8 mm/s.
    total_depth: float = 2.0     # through a 1.6 mm board with room to spare
    tabs: int = 4
    tab_width: float = 1.5       # mm
    xy_feed: float = 6.0         # mm/s. The ladder's straight 10 mm slots were
                                 # clean to 12 and the default was 10, until a
                                 # student's bit broke on a real cut-out
                                 # (Nov 2026): a whole outline has corners, tab
                                 # re-entries and a bit that is no longer new.
    plunge_feed: float = 5.0
    travel_z: float = 2.0


# What a job field may hold, whoever set it. The inspector clamps what is
# typed; a setup file someone else wrote is not typed, so it is checked here.
# Generous on purpose - these catch a value that would hurt the machine
# (a rapid below the surface, a 3 mm trace plunge, NaN), not taste.
LIMITS = {
    "bit_diameter": (0.05, 6.0), "cut_depth": (0.01, 3.0),
    "total_depth": (0.05, 12.0), "offsets": (1, 20), "stepover": (0.05, 1.0),
    "xy_feed": (0.1, 60.0), "plunge_feed": (0.1, 30.0),
    "travel_z": (0.2, 20.0), "tip_diameter": (0.01, 2.0),
    "included_angle": (5.0, 120.0), "target_width": (0.01, 5.0),
    "peck_retract": (0.0, 5.0), "tabs": (0, 20), "tab_width": (0.0, 10.0),
}
CHOICES = {"tool_type": ("flat", "vbit")}


def checked_job(job, values):
    """``job`` with every acceptable field of ``values`` applied, and the
    names of the fields that were refused (unknown, wrong type, out of range,
    not finite). Nothing out of range is ever kept - not even clamped,
    because a clamped value is a value nobody chose."""
    from dataclasses import fields, replace
    known = {f.name: f for f in fields(job)}
    ok, refused = {}, []
    for k, v in (values or {}).items():
        f = known.get(k)
        if f is None:
            refused.append(k)
            continue
        cur = getattr(job, k)
        if isinstance(cur, bool):
            if isinstance(v, bool):
                ok[k] = v
            else:
                refused.append(k)
        elif k in CHOICES:
            (ok.__setitem__(k, v) if v in CHOICES[k] else refused.append(k))
        elif isinstance(cur, (int, float)):
            try:
                x = float(v)
            except (TypeError, ValueError):
                refused.append(k)
                continue
            lo, hi = LIMITS.get(k, (-math.inf, math.inf))
            if not math.isfinite(x) or not lo <= x <= hi or isinstance(v, bool):
                refused.append(k)
                continue
            ok[k] = int(x) if isinstance(cur, int) else x
        else:
            refused.append(k)
    return replace(job, **ok), refused


@dataclass
class BoardConfig:
    thickness: float = 1.6       # mm


def drill_first(trace, drill):
    """Whether the drill runs before the isolation traces.

    The lab drills first when one bit does both: the holes are in before the
    fine pass and nothing changes in the collet. With a different bit for the
    traces (a V-bit, another diameter) or one drill file per diameter, the
    traces stay first, because drilling first would add bit changes. The
    cut-out is last either way.
    """
    return (getattr(trace, "tool_type", "flat") == "flat" and drill.single_bit
            and round(trace.bit_diameter, 3) == round(drill.bit_diameter, 3))
