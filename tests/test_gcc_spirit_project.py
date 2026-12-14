"""Layout files, the test grid, pictures and per-part settings for the CO2 page."""
import numpy as np
import pytest

from gerber2rml.engine.gcc_spirit import project, raster, shapes, testgrid
from gerber2rml.engine.gcc_spirit.decode import decode
from gerber2rml.engine.gcc_spirit.job import PenSetting
from gerber2rml.engine.gcc_spirit.layout import Part, make_job, plan_layers

S = {"cut": PenSetting(100, 1, 400), "score": PenSetting(20, 20, 400),
     "engrave": PenSetting(50, 50, 400)}


def test_layout_round_trip():
    prm = {"kind": "line", "points": [(0, 0), (5, 5)]}
    a = Part("a", shapes.shape_raw(prm), "score", 10, 20, 30, -1, 2, prm,
             {"cut": {"power": 50, "speed": 2, "ppi": 300}}, "tag")
    img = Part("pic", {"guide": [shapes.rect(4, 2)]}, "colour",
               image={"gray": np.arange(6, dtype=np.uint8).reshape(2, 3), "w": 4, "h": 2,
                      "threshold": 100})
    parts, st = project.loads(project.dumps([a, img], {"material": "acrylic-3mm"}))
    assert st == {"material": "acrylic-3mm"}
    b, im = parts
    assert (b.name, b.mode, b.x, b.y, b.rot, b.sx, b.sy, b.tag) == ("a", "score", 10, 20, 30, -1, 2,
                                                                     "tag")
    assert b.raw == a.raw and b.params == prm and b.pens == a.pens
    assert (im.image["gray"] == img.image["gray"]).all() and im.image["threshold"] == 100
    with pytest.raises(ValueError):
        project.loads("{}")
    with pytest.raises(ValueError):
        project.loads("not json")


def test_test_grid_cells_have_their_own_settings():
    parts = testgrid.grid_parts("cut", (20, 100, 3), (1, 5, 4))
    assert len(parts) == 12
    assert {tuple(sorted(p.pens["cut"].items())) for p in parts} == {
        (("power", pw), ("ppi", 400), ("speed", sp)) for pw in (20, 60, 100)
        for sp in (1, 2.3, 3.7, 5)}
    layers = plan_layers(parts, S)
    assert len(layers) == 12 and all(l.name.startswith("cut ") for l in layers)
    assert decode(make_job(parts, S)).moves
    with pytest.raises(ValueError):
        testgrid.grid_parts("cut", (10, 100, 5), (1, 5, 5))


def test_labels_do_not_overlap():
    lab = lambda text, h: Part(text, {"#ff0000": [shapes.rect(len(text) * h, h)]})
    parts = testgrid.grid_parts("score", (20, 100, 2), (1, 5, 3), label_part=lab)
    boxes = [(p.x, p.y, p.x + p.size()[0], p.y + p.size()[1]) for p in parts]
    for i, a in enumerate(boxes):
        for b in boxes[i + 1:]:
            assert not (a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3])


def test_a_part_with_its_own_settings_gets_its_own_layer():
    a = Part("a", {"#ff0000": [shapes.rect(10, 10)]})
    b = Part("b", {"#ff0000": [shapes.rect(10, 10)]}, pens={"cut": {"power": 30, "speed": 5,
                                                                      "ppi": 200}})
    b.x = 20
    layers = plan_layers([a, b], S, free_margin=2)
    assert [l.name for l in layers] == ["cut 30/5", "cut"]          # the frames' layer last
    assert layers[0].setting == PenSetting(30.0, 5.0, 200)


def test_picture_bits_threshold_dither_invert():
    g = np.array([[0, 255], [100, 200]], dtype=np.uint8)
    bits = raster.image_bits(g, 0.1, 0.1, threshold=128)         # 2 x 2 pixels
    assert bits.tolist() == [[1, 0], [1, 0]]
    assert raster.image_bits(g, 0.1, 0.1, invert=True).tolist() == [[0, 1], [0, 1]]
    grey = np.full((10, 10), 128, dtype=np.uint8)
    d = raster.image_bits(grey, 2, 2, dither=True)
    assert 0.4 < d.mean() < 0.6                                  # half the dots


def test_picture_in_the_engraving_turned_and_mirrored():
    g = np.zeros((2, 4), dtype=np.uint8)
    g[:, 2:] = 255                                     # left half dark
    p = Part("pic", {"guide": [shapes.rect(4, 2)]}, "colour",
             image={"gray": g, "w": 4, "h": 2, "threshold": 128})
    p.x, p.y = 50, 60
    bits, x0, y0 = raster.placed_image(p)
    assert bits.shape == (40, 80) and bits[:, :40].all() and not bits[:, 40:].any()
    p.sx = -1
    bits, *_ = raster.placed_image(p)
    assert bits[:, 40:].all()
    p.sx, p.rot = 1, 90
    bits, *_ = raster.placed_image(p)
    assert bits.shape == (80, 40) and bits[:40].all()             # dark half now on top
    p.rot = 45
    with pytest.raises(ValueError):
        raster.placed_image(p)
    p.rot = 0
    job = raster.engrave_job([p], S["engrave"])
    assert job and b"\x1b*r1A" in job
    assert raster.engrave_box([p]) == (50, 60, 54, 62)
