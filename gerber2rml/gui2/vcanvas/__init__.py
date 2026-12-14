"""vcanvas: the vector-drawing canvas the laser pages share.

* view.CanvasView   zoom about the mouse, pan, Fit, tool dispatch
* tools             drawing tools and line / corner editing
* handles           resize and rotate handles round the selection
* snap              snapping points to a grid and to other parts (no Qt)
* fields            number fields that take simple sums ("40/2", "+5")

The page that uses it (the "host") owns the parts and the undo; the tools
call back into it. What a host provides is listed in tools.py.
"""
