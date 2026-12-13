"""Material presets for the GCC Spirit (CO2, DTU). Power/speed in %, ppi.

``verified`` marks settings proven on DTU's Spirit (2026-12); the rest are
starting points, scaled from 3 mm acrylic (this laser needs 0.6 % speed
there, much slower than published 40 W settings). kerf = full cut width in mm. User presets are stored by the
page (QSettings, JSON) on top of these.
"""
BUILTIN = {
    "acrylic-3mm": {"verified": True, "kerf": 0.15, "spread": False,
                    "cut": {"power": 100, "speed": 0.6, "ppi": 400},
                    "score": {"power": 25, "speed": 20, "ppi": 400}},
    "acrylic-4mm": {"verified": False, "kerf": 0.18, "spread": False,
                    "cut": {"power": 100, "speed": 0.4, "ppi": 400},
                    "score": {"power": 25, "speed": 20, "ppi": 400}},
    # Verified 2026-12: cut through 5 mm cleanly; maybe slightly slow, try 0.35.
    "acrylic-5mm": {"verified": True, "kerf": 0.2, "spread": False,
                    "cut": {"power": 100, "speed": 0.3, "ppi": 400},
                    "score": {"power": 25, "speed": 20, "ppi": 400}},
    # Solder paste stencils: 7 mil (0.18 mm) mylar. Masking tape on the back
    # makes the slugs come away with it; burn-out holes (0.15 mm fill) is the
    # tape-free option.
    "mylar-7mil": {"verified": True, "kerf": 0.2, "spread": True,
                   "cut": {"power": 45, "speed": 5, "ppi": 200},
                   "score": {"power": 8, "speed": 30, "ppi": 200}},
    "cardboard-3mm": {"verified": False, "kerf": 0.2, "spread": False,
                      "cut": {"power": 50, "speed": 5, "ppi": 400},
                      "score": {"power": 20, "speed": 20, "ppi": 400}},
    "mdf-3mm": {"verified": False, "kerf": 0.2, "spread": False,
                "cut": {"power": 100, "speed": 0.5, "ppi": 400},
                "score": {"power": 30, "speed": 20, "ppi": 400}},
}
STENCIL_MATERIAL = "mylar-7mil"
