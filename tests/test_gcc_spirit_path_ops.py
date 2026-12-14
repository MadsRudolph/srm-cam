"""Each path of a part can have its own operation (Cut, Score, Engrave, Raster,
Guide): stored on the path, survives copies and saving, and the jobs are
built from it. No laser is opened."""
from gerber2rml.engine.gcc_spirit import project
from gerber2rml.engine.gcc_spirit.job import PenSetting
from gerber2rml.engine.gcc_spirit.layout import (
    ENGRAVE, ETCH, GUIDE, Part, base_key, clear_path_ops, key_op, paths_on_layer, plan_layers,
    set_path_ops)
from gerber2rml.engine.gcc_spirit.raster import engrave_box

S = {"cut": PenSetting(100, 1.1, 400), "score": PenSetting(20, 20, 400),
     ETCH: PenSetting(40, 10, 400), ENGRAVE: PenSetting(50, 50, 400)}


def rect(x0, y0, x1, y1):
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)]


def lid():
    """An outline, a hole, a closed logo and an open line, all on layer CUT."""
    return Part("lid", {"CUT": [rect(0, 0, 100, 60), rect(10, 10, 20, 20),
                                rect(40, 20, 60, 40), [(70, 10), (90, 10)]]})


def test_set_ops_on_single_paths():
    p = lid()
    raw, refused, where = set_path_ops(p.raw, [("CUT", 2)], ENGRAVE)
    assert refused == 0 and where == [("CUT|engrave", 0)]
    raw, refused, where = set_path_ops(raw, [("CUT", 2)], ETCH)        # the open line now
    assert where == [("CUT|etch", 0)]
    p.set_raw(raw)
    ops = p.local()
    assert len(ops["cut"]) == 2 and len(ops[ENGRAVE]) == 1 and len(ops[ETCH]) == 1
    assert key_op("CUT|etch") == ETCH and base_key("CUT|etch") == "CUT"
    assert paths_on_layer(p.raw, "CUT|etch") == [("CUT", 0), ("CUT", 1), ("CUT|engrave", 0),
                                                 ("CUT|etch", 0)]


def test_an_open_path_cannot_be_rastered():
    p = lid()
    raw, refused, where = set_path_ops(p.raw, [("CUT", 3), ("CUT", 1)], ENGRAVE)
    assert refused == 1
    assert raw["CUT|engrave"] == [rect(10, 10, 20, 20)]
    assert [(70, 10), (90, 10)] in raw["CUT"]
    assert len(where) == 2


def test_path_ops_beat_the_part_mode_and_layer_map():
    p = lid()
    p.mode = "colour"
    p.layers = {"CUT": "score"}
    p.set_raw(set_path_ops(p.raw, [("CUT", 0)], "cut")[0])
    ops = p.local()
    assert len(ops["cut"]) == 1 and len(ops["score"]) == 3
    p.mode = "engrave"                       # the part's mode is the default only
    assert len(p.local()["cut"]) == 1
    p.set_raw(clear_path_ops(p.raw))
    assert set(p.raw) == {"CUT"} and len(p.raw["CUT"]) == 4


def test_guide_paths_are_never_burned():
    p = lid()
    p.set_raw(set_path_ops(p.raw, [("CUT", 1)], GUIDE)[0])
    layers = plan_layers([p], S)
    burned = [pl for lay in layers for pl in lay.polylines]
    assert rect(10, 10, 20, 20) not in burned and len(burned) == 3
    assert GUIDE in p.local()


def test_mixed_ops_in_one_part_run_in_order():
    p = lid()
    raw = set_path_ops(p.raw, [("CUT", 2)], ENGRAVE)[0]         # the logo is filled
    raw = set_path_ops(raw, [("CUT", 2)], ETCH)[0]              # the line (moved up one)
    p.set_raw(raw)
    layers = plan_layers([p], S)
    assert [l.name for l in layers] == ["etch", "cut"]          # deeper line first, cut last
    assert layers[0].setting == S[ETCH]
    cut = layers[1].polylines
    assert cut[0] == rect(10, 10, 20, 20) and cut[-1] == rect(0, 0, 100, 60)  # hole first
    assert engrave_box([p]) is not None                        # the raster job has the logo


def test_engrave_has_a_default_from_score_when_the_material_has_none():
    p = lid()
    p.set_raw(set_path_ops(p.raw, [("CUT", 3)], ETCH)[0])
    s = {k: v for k, v in S.items() if k != ETCH}
    lay = plan_layers([p], s)[0]
    assert lay.name == "etch" and lay.setting.power == 20 and lay.setting.speed == 10


def test_path_ops_survive_copy_and_layout_file(tmp_path):
    p = lid()
    p.set_raw(set_path_ops(p.raw, [("CUT", 3)], "score")[0])
    q = p.copy()
    assert "CUT|score" in q.raw
    text = project.dumps([p], {})
    back, _ = project.loads(text)
    assert back[0].raw == p.raw and len(back[0].local()["score"]) == 1
