"""イベントの間引き: 感じる振動（どの時刻・どのモーターの強さ）は 1 つも変えずに件数を減らす。"""
import random

import numpy as np

from cinemavibe import thinning
from cinemavibe.playback import Gains, Timeline
from cinemavibe.script_format import Event, Script

LAYOUT = {"motors": {"vest": 32, "arm_l": 3, "arm_r": 3, "foot_l": 3, "foot_r": 3}}


def _frames_equal(a, b, times):
    ta, tb = Timeline(Script(events=a, layout=LAYOUT)), Timeline(Script(events=b, layout=LAYOUT))
    worst = 0.0
    for g in (Gains(), Gains(low=0.3, peak=1.7, master=0.8), Gains(low=2.0, peak=0.0, master=1.2)):
        for t in times:
            for present in (None, {"vest", "arm_l", "arm_r"}):
                fa, fb = ta.frame_at(t, g, present), tb.frame_at(t, g, present)
                for k in fa:
                    worst = max(worst, float(np.abs(fa[k] - fb[k]).max()))
    return worst


def test_hidden_and_continuous_events_are_thinned_without_changing_the_feel():
    evs = []
    for i in range(10):  # 「乗り物」の弱い波（0.2 秒刻み）が、「地鳴り」の強い波に隠れている
        evs.append(Event("vest", 20, 1.0 + i * 0.2, 0.2, 25 + (i % 3), "sustain", pattern="vehicle", scene=1))
        evs.append(Event("vest", 20, 1.0 + i * 0.2, 0.2, 40, "sustain", pattern="rumble", scene=1))
    for i in range(5):  # 同じ強さで隙間なく続く
        evs.append(Event("vest", 3, 5.0 + i * 0.2, 0.2, 30, "sustain", pattern="vehicle", scene=2))
    out, st = thinning.thin(evs)
    assert st["hidden"] == 10 and st["merged"] == 13 and len(out) == 2
    assert _frames_equal(evs, out, [x / 100 for x in range(0, 800)]) == 0.0


def test_low_and_different_types_and_fallback_events_are_kept():
    evs = [Event("vest", 1, 0.0, 0.5, 100, "low"),            # 弱まっていく低音
           Event("vest", 1, 0.3, 0.2, 70, "low"),              # 弱まった後で上に出る → 残す
           Event("vest", 1, 0.0, 1.0, 90, "sustain"),
           Event("vest", 1, 0.2, 0.2, 50, "peak"),             # 種類が違う（スライダーが別）→ 残す
           Event("vest", 30, 0.0, 1.0, 40, "peak", if_missing=["foot_l"]),  # 代用イベントは触らない
           Event("vest", 2, 0.0, 0.2, 30, "low"), Event("vest", 2, 0.2, 0.2, 30, "low")]  # 低音はまとめない
    out, st = thinning.thin(evs)
    assert len(out) == len(evs) and st["hidden"] == 0 and st["merged"] == 0


def test_random_scripts_feel_exactly_the_same():
    rng = random.Random(7)
    evs = []
    for _ in range(3000):
        t = round(rng.uniform(0, 30) / 0.05) * 0.05
        evs.append(Event("vest", rng.randrange(4), t, rng.choice([0.05, 0.2, 0.2, 0.35, 0.5, 1.2]),
                         rng.choice([10, 25, 25, 40, 60, 100]), rng.choice(["low", "peak", "sustain", "sustain"]),
                         pattern=rng.choice(["a", "b"]), scene=rng.randrange(3)))
    out, st = thinning.thin(evs)
    assert st["after"] < st["before"]
    times = [rng.uniform(0, 32) for _ in range(3000)]
    times += [e.start + k for e in evs for k in (2e-6, -2e-6)] + [e.start + e.duration + k for e in evs for k in (2e-6, -2e-6)]
    assert _frames_equal(evs, out, times) == 0.0
