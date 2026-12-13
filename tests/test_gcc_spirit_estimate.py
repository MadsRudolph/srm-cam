"""Rough job times (engine/gcc_spirit/estimate.py)."""
import pytest

from gerber2rml.engine.gcc_spirit import estimate
from gerber2rml.engine.gcc_spirit.job import Layer, PenSetting
from gerber2rml.engine.gcc_spirit.layout import Part, plan_layers


def sq(s):
    return [(0, 0), (s, 0), (s, s), (0, s), (0, 0)]


def test_a_square_at_known_speed(monkeypatch):
    monkeypatch.setattr(estimate, "VECTOR_MM_S_AT_100", 1000.0)
    monkeypatch.setattr(estimate, "CORNER_S", 0.0)
    lay = Layer("cut", PenSetting(100, 10, 400), passes=2, polylines=[sq(100)])
    # 400 mm at 100 mm/s, twice
    assert estimate.vector_seconds([lay]) == pytest.approx(8.0)


def test_raster_rows():
    t = estimate.raster_seconds((0, 0, 20, 1), 100)
    rows = 20
    per = (20 + 2 * estimate.RASTER_OVERRUN_MM) / estimate.RASTER_MM_S_AT_100
    assert t == pytest.approx(rows * (per + estimate.RASTER_TURN_S))
    assert estimate.raster_seconds(None, 50) == 0


def test_plan_layers_feeds_the_estimate():
    p = Part("a", {"#ff0000": [sq(10)]})
    s = {"cut": PenSetting(100, 1, 400), "score": PenSetting(20, 20, 400)}
    layers = plan_layers([p], s)
    assert [l.name for l in layers] == ["cut"]
    assert estimate.job_seconds(layers) > estimate.JOB_START_S


@pytest.mark.parametrize("sec, want", [(0, ""), (12, "about 10 s"), (200, "about 3 min"),
                                       (4800, "about 1 h 20 min")])
def test_words(sec, want):
    assert estimate.words(sec) == want
