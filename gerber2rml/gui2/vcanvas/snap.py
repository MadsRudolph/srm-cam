"""Snapping, aligning and spreading boxes (no Qt: plain numbers, tested alone).

A box is ``(x, y, w, h)``. Smart snapping looks at the moving box's left
edge, centre and right edge (and top, middle, bottom) against the same
lines of the other boxes, and pulls it onto the nearest one within
``tol``. It answers the corrected position and the guide lines to draw
while dragging: ``("x", 120.0)`` is a vertical line at x = 120.
"""
from __future__ import annotations


def _lines(x, w):
    return (x, x + w / 2, x + w)


def snap_box(box, others, tol: float):
    """``(x, y, guides)``: ``box`` moved onto the nearest edge or centre line
    of ``others`` within ``tol`` on each axis (or where it was)."""
    x, y, w, h = box
    out = []
    best_x = None
    best_y = None
    for ox, oy, ow, oh in others:
        for mine_k, mine in enumerate(_lines(x, w)):
            for theirs in _lines(ox, ow):
                d = theirs - mine
                if abs(d) <= tol and (best_x is None or abs(d) < abs(best_x[0])):
                    best_x = (d, theirs)
        for mine in _lines(y, h):
            for theirs in _lines(oy, oh):
                d = theirs - mine
                if abs(d) <= tol and (best_y is None or abs(d) < abs(best_y[0])):
                    best_y = (d, theirs)
    if best_x is not None:
        x += best_x[0]
        out.append(("x", best_x[1]))
    if best_y is not None:
        y += best_y[0]
        out.append(("y", best_y[1]))
    return x, y, out


def snap_point(pt, others, tol: float):
    """A point pulled onto the nearest edge or centre line of ``others``."""
    x, y, guides = snap_box((pt[0], pt[1], 0.0, 0.0), others, tol)
    return (x, y), guides


def align(boxes, how: str, to=None):
    """New ``(x, y)`` for each box, lined up. ``how``: left, centre, right,
    top, middle, bottom. ``to``: a box to line up with (the sheet, say);
    None = the boxes' own bounds."""
    if not boxes:
        return []
    if to is None:
        x0 = min(b[0] for b in boxes)
        y0 = min(b[1] for b in boxes)
        x1 = max(b[0] + b[2] for b in boxes)
        y1 = max(b[1] + b[3] for b in boxes)
    else:
        x0, y0, x1, y1 = to[0], to[1], to[0] + to[2], to[1] + to[3]
    out = []
    for x, y, w, h in boxes:
        if how == "left":
            x = x0
        elif how == "centre":
            x = (x0 + x1) / 2 - w / 2
        elif how == "right":
            x = x1 - w
        elif how == "top":
            y = y0
        elif how == "middle":
            y = (y0 + y1) / 2 - h / 2
        elif how == "bottom":
            y = y1 - h
        else:
            raise ValueError(how)
        out.append((x, y))
    return out


def distribute(boxes, axis: str):
    """New ``(x, y)`` for each box with equal gaps between them along
    ``axis`` ("x" or "y"), the first and last staying put."""
    n = len(boxes)
    if n < 3:
        return [(b[0], b[1]) for b in boxes]
    k = 0 if axis == "x" else 1
    order = sorted(range(n), key=lambda i: boxes[i][k])
    first, last = boxes[order[0]], boxes[order[-1]]
    span = last[k] + last[k + 2] - first[k]
    total = sum(b[k + 2] for b in boxes)
    gap = (span - total) / (n - 1)
    out = [(b[0], b[1]) for b in boxes]
    pos = first[k]
    for i in order:
        b = boxes[i]
        out[i] = (pos, b[1]) if k == 0 else (b[0], pos)
        pos += b[k + 2] + gap
    return out
