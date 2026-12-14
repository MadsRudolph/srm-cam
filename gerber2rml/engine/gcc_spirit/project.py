"""The CO2 page's layout as a file: every part (its drawing, place, turn,
size, recipe, own settings, picture) and the page's settings, as JSON.

``.co2.json`` files are plain text and can be opened again on any machine
running SRM-CAM. ``dumps`` / ``loads`` do the work; the page adds the
dialogs, and keeps an autosave copy so a crash loses nothing.
"""
from __future__ import annotations

import base64
import json
import zlib

from gerber2rml.engine.gcc_spirit.layout import Part

VERSION = 1
SUFFIX = ".co2.json"


def _image_out(img):
    if not img:
        return None
    import numpy as np
    out = {k: v for k, v in img.items() if k != "gray"}
    g = np.asarray(img["gray"], dtype=np.uint8)
    out["gray"] = {"shape": list(g.shape),
                   "data": base64.b64encode(zlib.compress(g.tobytes(), 6)).decode("ascii")}
    return out


def _image_in(d):
    if not d:
        return None
    import numpy as np
    out = dict(d)
    g = d["gray"]
    out["gray"] = np.frombuffer(zlib.decompress(base64.b64decode(g["data"])),
                                dtype=np.uint8).reshape(g["shape"]).copy()
    return out


def part_to_dict(p: Part) -> dict:
    return {"name": p.name, "raw": {k: [[list(pt) for pt in pl] for pl in v]
                                    for k, v in p.raw.items()},
            "mode": p.mode, "x": p.x, "y": p.y, "rot": p.rot, "sx": p.sx, "sy": p.sy,
            "params": p.params, "pens": p.pens, "tag": p.tag, "image": _image_out(p.image),
            "layers": p.layers}


def part_from_dict(d: dict) -> Part:
    raw = {k: [[tuple(pt) for pt in pl] for pl in v] for k, v in d["raw"].items()}
    params = d.get("params")
    if params and "points" in params:
        params = dict(params, points=[tuple(p) for p in params["points"]])
    return Part(d["name"], raw, d.get("mode", "cut"), float(d.get("x", 0)), float(d.get("y", 0)),
                float(d.get("rot", 0)), float(d.get("sx", 1)), float(d.get("sy", 1)), params,
                d.get("pens"), d.get("tag", ""), _image_in(d.get("image")), d.get("layers"))


def dumps(parts: list[Part], settings: dict | None = None) -> str:
    return json.dumps({"app": "SRM-CAM CO2 layout", "version": VERSION,
                       "parts": [part_to_dict(p) for p in parts],
                       "settings": settings or {}}, indent=1)


def loads(text: str) -> tuple[list[Part], dict]:
    """(parts, settings). Raises ValueError for a file that is not a layout."""
    try:
        d = json.loads(text)
    except json.JSONDecodeError as e:
        raise ValueError(f"not a layout file: {e}") from e
    if not isinstance(d, dict) or "parts" not in d:
        raise ValueError("not a CO2 layout file (no parts in it)")
    if int(d.get("version", 1)) > VERSION:
        raise ValueError("this layout was saved by a newer SRM-CAM")
    return [part_from_dict(p) for p in d["parts"]], dict(d.get("settings") or {})
