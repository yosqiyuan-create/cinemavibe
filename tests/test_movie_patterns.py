"""映画別の専用パターン（2026-12-03 追加分）が、その映画のジャンル設定で選ばれ、振動になることを確かめる。"""
import random

import pytest

from cinemavibe import datastore
from cinemavibe.devices import Layout
from cinemavibe.generator import apply_horror, load_preset
from cinemavibe.patterns import Renderer, choose
from cinemavibe.scenes import _scene


def hits(start, n, iv, sharp=0.1):
    return [{"t": start + i * iv, "sharp": sharp} for i in range(n)]


CASES = [
    # (preset, 期待するパターン, シーン)
    ("jurassic_park", "jp_gallimimus_herd", _scene("burst", 10, 14, hits(10, 16, 0.25), 0.5, 0.3, "flat")),
    ("jurassic_park", "jp_dilophosaurus", _scene("peaks", 10, 10.8, hits(10, 2, 0.6, sharp=0.6), 0.6, 0.1, "spike")),
    ("jurassic_park", "jp_electric_fence", _scene("sustain", 10, 11.5, None, 0.8, 0.1, "flat")),
    ("exorcist", "ex_head_turn", _scene("peaks", 10, 13, hits(10, 8, 0.4, sharp=0.2), 0.3, 0.2, "flat")),
    ("exorcist", "ex_spider_walk", _scene("burst", 10, 12, hits(10, 10, 0.2), 0.6, 0.2, "flat")),
    ("exorcist", "ex_merrin_heart", _scene("periodic", 10, 18, hits(10, 9, 0.9), 0.3, 0.6, "fall")),
    ("exorcist", "ex_holy_water", _scene("sustain", 10, 14, None, 0.4, 0.1, "flat")),
    ("exorcist", "ex_stairs_fall", _scene("low", 10, 10.5, hits(10, 1, 0.1), 0.85, 0.8, "spike")),
    ("zombie", "zombie_moan_chorus", _scene("sustain", 10, 16, None, 0.4, 0.5, "flat")),
    ("zombie", "zombie_fast_steps", _scene("periodic", 10, 13, hits(10, 10, 0.3), 0.7, 0.3, "flat")),
    ("zombie", "zombie_barricade", _scene("periodic", 10, 16, hits(10, 7, 1.0), 0.6, 0.5, "rise")),
    ("zombie", "zombie_barricade_break", _scene("low", 16.2, 16.6, hits(16.2, 1, 0.1), 0.9, 0.7, "spike")),
    ("zombie", "zombie_spasm", _scene("sustain", 10, 13, None, 0.7, 0.2, "flat")),
]


@pytest.mark.parametrize("preset_id,pid,sc", CASES, ids=[c[1] for c in CASES])
def test_movie_pattern_chosen_and_rendered(preset_id, pid, sc):
    sc = dict(sc, id=1)
    data = datastore.load("patterns.json")
    preset = load_preset(preset_id)
    ch = choose([sc], data, preset["groups"], set())[0]
    assert not ch.fallback
    assert ch.patterns[0]["id"] == pid
    evs = Renderer(Layout.load(), random.Random(1)).render(ch.patterns[0]["steps"], sc, pid)
    if preset.get("horror"):
        evs = apply_horror(evs, [sc], preset.get("horror_rules", {}))
    assert evs, f"{pid} から振動が 1 つも作られませんでした"
    assert all(0 < e.intensity <= 100 for e in evs)


def test_patterns_count_and_version():
    data = datastore.load("patterns.json")
    ids = [p["id"] for p in data["patterns"]]
    assert len(ids) == len(set(ids)) == 73
    assert data["patterns_version"] == "2026.12.03-2"


def test_head_turn_goes_around_upper_body():
    """首が回る: 胸上部を左→右、背中の肩を右→左（上半身を一周）。"""
    lay = Layout.load()
    sc = dict(CASES[3][2], id=1)
    p = next(p for p in datastore.load("patterns.json")["patterns"] if p["id"] == "ex_head_turn")
    evs = [e for e in Renderer(lay, random.Random(1)).render(p["steps"], sc, p["id"]) if e.device == "vest"]
    m = {mm.index: mm for mm in lay.motors["vest"]}
    first = sorted((e for e in evs if e.start < sc["start"] + 1.2), key=lambda e: e.start)
    front = [m[e.motor].x for e in first if "胸上部" in m[e.motor].regions]
    back = [m[e.motor].x for e in first if "肩" in m[e.motor].regions]
    assert front == sorted(front) and back == sorted(back, reverse=True)
