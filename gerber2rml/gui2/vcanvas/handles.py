"""Resize and rotate handles round the selected part, as in Figma.

Eight squares on the corners and edges resize (Shift keeps the proportions,
Alt resizes about the centre); the round knob just outside the top-right
corner turns the part (Shift: 15 degree steps). The handles keep their size
on screen whatever the zoom.

The host provides ``begin_drag()``, ``end_drag()``, ``apply_part(item, part)``
(make ``item`` take on ``part``, a worked-out copy) and the items' ``.part``
(layout.Part: ``copy``, ``size``, ``scale_to``, ``turn_to``).
"""
from __future__ import annotations

import math

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QPen
from PySide6.QtWidgets import QGraphicsEllipseItem, QGraphicsItem, QGraphicsRectItem

from gerber2rml.gui2 import theme

SIZE_PX = 8
KNOB_PX = 16           # the rotate knob sits this far out from the corner, diagonally
MIN_MM = 0.1
ROLES = {"nw": (0, 0), "n": (0.5, 0), "ne": (1, 0), "e": (1, 0.5), "se": (1, 1),
         "s": (0.5, 1), "sw": (0, 1), "w": (0, 0.5)}
CURSORS = {"nw": Qt.SizeFDiagCursor, "se": Qt.SizeFDiagCursor, "ne": Qt.SizeBDiagCursor,
           "sw": Qt.SizeBDiagCursor, "n": Qt.SizeVerCursor, "s": Qt.SizeVerCursor,
           "e": Qt.SizeHorCursor, "w": Qt.SizeHorCursor}


def resize_box(box, role, dx, dy, keep=False, centre=False):
    """The box ``(x, y, w, h)`` after its ``role`` handle moved by
    (dx, dy). Pure: the handles' sums, tested on their own."""
    x, y, w, h = box
    fx, fy = ROLES[role]
    k = 2 if centre else 1
    nw = w + k * dx * (1 if fx == 1 else -1 if fx == 0 else 0)
    nh = h + k * dy * (1 if fy == 1 else -1 if fy == 0 else 0)
    nw, nh = max(MIN_MM, nw), max(MIN_MM, nh)
    if keep and w > 0 and h > 0:
        if fx == 0.5:                         # top / bottom edge: height leads
            s = nh / h
        elif fy == 0.5:                       # side edge: width leads
            s = nw / w
        else:
            s = max(nw / w, nh / h)
        nw, nh = max(MIN_MM, w * s), max(MIN_MM, h * s)
    if centre:
        nx, ny = x + (w - nw) / 2, y + (h - nh) / 2
    else:
        nx = x + w - nw if fx == 0 else x if fx == 1 else x + (w - nw) / 2
        ny = y + h - nh if fy == 0 else y if fy == 1 else y + (h - nh) / 2
    return nx, ny, nw, nh


def turn_angle(centre, start, now, snap=False) -> float:
    """Degrees (clockwise on a y-down bed) from ``start`` to ``now`` round ``centre``."""
    a0 = math.atan2(start[1] - centre[1], start[0] - centre[0])
    a1 = math.atan2(now[1] - centre[1], now[0] - centre[0])
    d = math.degrees(a1 - a0)
    if snap:
        d = round(d / 15) * 15
    return d


class _Grip:
    def _init_grip(self, owner, role):
        self.owner, self.role = owner, role
        self.setFlag(QGraphicsItem.ItemIgnoresTransformations)
        self.setAcceptedMouseButtons(Qt.LeftButton)
        self.setAcceptHoverEvents(True)
        self.setZValue(80)
        self.setCursor(CURSORS.get(role, Qt.CrossCursor))
        self.setToolTip("Drag to turn (Shift: 15° steps)" if role == "rot" else
                        "Drag to resize (Shift: keep proportions, Alt: from the centre)")

    def mousePressEvent(self, e):
        self.owner.grab(self.role, e.scenePos())
        e.accept()

    def mouseMoveEvent(self, e):
        self.owner.drag(e.scenePos(), e.modifiers())
        e.accept()

    def mouseReleaseEvent(self, e):
        self.owner.drop()
        e.accept()


class _Square(_Grip, QGraphicsRectItem):
    def __init__(self, owner, role):
        QGraphicsRectItem.__init__(self, -SIZE_PX / 2, -SIZE_PX / 2, SIZE_PX, SIZE_PX)
        self._init_grip(owner, role)
        self.setBrush(QBrush(QColor(theme.PRIMARY)))
        pen = QPen(QColor(theme.CAUTION), 0)
        pen.setCosmetic(True)
        self.setPen(pen)


class _Knob(_Grip, QGraphicsEllipseItem):
    def __init__(self, owner):
        QGraphicsEllipseItem.__init__(self, KNOB_PX * 0.7 - 5, -KNOB_PX * 0.7 - 5, 10, 10)
        self._init_grip(owner, "rot")
        self.setBrush(QBrush(QColor(theme.CAUTION)))
        pen = QPen(QColor(theme.PRIMARY), 0)
        pen.setCosmetic(True)
        self.setPen(pen)


class Handles:
    def __init__(self, host, scene):
        self.host = host
        self.item = None
        self._start = None
        self.grips = {r: _Square(self, r) for r in ROLES}
        self.grips["rot"] = _Knob(self)
        for g in self.grips.values():
            g.setVisible(False)
            scene.addItem(g)

    def attach(self, item):
        """Handles on ``item`` (a part item), or none."""
        self.item = item
        self.place()

    def place(self):
        it = self.item
        ok = it is not None and it.scene() is not None
        for role, g in self.grips.items():
            g.setVisible(ok)
            if not ok:
                continue
            p = it.part
            w, h = p.size()
            fx, fy = ROLES.get(role, (1, 0))
            g.setPos(p.x + fx * w, p.y + fy * h)

    def grab(self, role, pt):
        if self.item is None:
            return
        self.host.begin_drag()
        p = self.item.part
        w, h = p.size()
        self._start = (role, (pt.x(), pt.y()), p.copy(), (p.x, p.y, w, h), p.centre())

    def drag(self, pt, mods):
        if self._start is None or self.item is None:
            return
        role, (sx, sy), part0, box, centre = self._start
        q = part0.copy()
        if role == "rot":
            d = turn_angle(centre, (sx, sy), (pt.x(), pt.y()),
                           snap=bool(mods & Qt.ShiftModifier))
            q.turn_to(part0.rot + d)
        else:
            nx, ny, nw, nh = resize_box(box, role, pt.x() - sx, pt.y() - sy,
                                        keep=bool(mods & Qt.ShiftModifier),
                                        centre=bool(mods & Qt.AltModifier))
            q.scale_to(nw, nh)
            q.x, q.y = nx, ny
        self.host.apply_part(self.item, q)
        self.place()

    def drop(self):
        if self._start is not None:
            self._start = None
            self.host.end_drag()
