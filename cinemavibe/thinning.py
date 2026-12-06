"""台本のイベントを間引く（感じる振動は 1 つも変えない）。

再生（Mac の playback.py・Android の Script.kt）は、同じモーターに重なったイベントのうち一番強い物を鳴らす。
低音（low）で 1 秒以下のイベントは、鳴っている間に 40% まで弱まる。強さのスライダー（Android）は種類ごとに掛かる。
この決まりの下で、次の 2 つは消しても・まとめても、どの時刻のどのモーターの強さも変わらない:

1. 隠れているイベント: 同じモーター・同じ種類の別のイベントが、その時間を丸ごと覆い、覆っている間ずっと
   それ以上の強さで鳴る時（例: 背中では「乗り物」の弱い波が「地鳴り」の強い波に隠れている）。
   種類が同じ物同士だけを比べるので、種類ごとのスライダーをどう動かしても結果は同じ。
2. 続いているイベント: 同じモーター・同じ種類・同じ強さ・同じ場面とパターンのイベントが、隙間なく続く（または重なる）時は、
   1 つの長いイベントにまとめる。低音は長さで弱まり方が変わるのでまとめない。

計算の誤差で生まれる 1 マイクロ秒未満の隙間・はみ出し（例: 1.0 + 3×0.2 = 1.6000000000000001）は、無い物として扱う。
再生は 25 ミリ秒ごとなので、その 2 万分の 1 より短い隙間を感じることはない。

代用イベント（足が無い時だけ鳴らす物 if_missing）は、鳴るかどうかが繋がっている機器で変わるので、どちらにも使わない。
"""
from __future__ import annotations

from collections import defaultdict

import numpy as np

from .script_format import Event

TINY = 1e-6  # 1 マイクロ秒（計算の誤差の隙間・はみ出し）

def _decays(e: Event) -> bool:
    return e.type == "low" and e.duration <= 1.0


def _value_at(e: Event, t: float) -> float:
    """再生の決まりどおりの、時刻 t のこのイベントの強さ（スライダーを掛ける前）。"""
    if _decays(e):
        prog = min(1.0, max(0.0, (t - e.start) / e.duration))
        return e.intensity * (1.0 - 0.4 * prog)
    return float(e.intensity)


def _covers(o: Event, e: Event) -> bool:
    """o が e の時間を丸ごと覆い、その間ずっと e の一番強い所以上か。"""
    if o.start > e.start + TINY or o.start + o.duration < e.start + e.duration - TINY:
        return False
    e_max = float(e.intensity)  # 弱まるイベントでも、一番強いのは鳴り始め
    a, b = e.start, e.start + e.duration
    o_min = min(_value_at(o, a), _value_at(o, b)) if _decays(o) else float(o.intensity)
    return o_min >= e_max


def _drop_hidden(evs: list[Event]) -> list[Event]:
    """同じモーター・同じ種類で、隠れているイベントを消す。"""
    evs = sorted(evs, key=lambda e: (e.start, -(e.start + e.duration), -e.intensity))
    max_dur = max((e.duration for e in evs), default=0.0)
    keep = [True] * len(evs)
    starts = [e.start for e in evs]
    for i, e in enumerate(evs):
        j = i - 1
        while j >= 0 and starts[j] >= e.start + e.duration - max_dur - 1e-3:  # e より前に始まる候補
            if keep[j] and _covers(evs[j], e):
                keep[i] = False
                break
            j -= 1
        if not keep[i]:
            continue
        j = i + 1
        while j < len(evs) and starts[j] <= e.start + TINY:  # 同じ時刻に始まる候補
            o = evs[j]
            if keep[j] and _covers(o, e) and not _covers(e, o):
                keep[i] = False
                break
            j += 1
    return [e for e, k in zip(evs, keep) if k]


def _merge_runs(evs: list[Event]) -> list[Event]:
    """同じ強さ・同じ場面とパターンで隙間なく続くイベントを 1 つにまとめる（低音は除く）。"""
    groups: dict = defaultdict(list)
    out: list[Event] = []
    for e in evs:
        if e.type == "low":
            out.append(e)
        else:
            groups[(e.intensity, e.scene, e.pattern, e.region)].append(e)
    for g in groups.values():
        g.sort(key=lambda e: e.start)
        cur = g[0]
        for e in g[1:]:
            if e.start <= cur.start + cur.duration + TINY:  # 隙間なく続く・重なる
                end = max(cur.start + cur.duration, e.start + e.duration)
                dur = end - cur.start
                if cur.start + dur < end:  # 足し算の誤差で終わりが手前にならないように
                    dur = float(np.nextafter(dur, 1e9))
                cur = Event(cur.device, cur.motor, cur.start, dur, cur.intensity, cur.type,
                            cur.region, cur.scene, cur.pattern)
            else:
                out.append(cur)
                cur = e
        out.append(cur)
    return out


def thin(events: list[Event]) -> tuple[list[Event], dict]:
    """戻り値: (間引いたイベント, {"before", "hidden", "merged", "after"})。"""
    by: dict = defaultdict(list)
    fixed: list[Event] = []
    for e in events:
        if e.if_missing:
            fixed.append(e)
        else:
            by[(e.device, e.motor, e.type)].append(e)
    hidden = merged = 0
    out = list(fixed)
    for evs in by.values():
        visible = _drop_hidden(evs)
        hidden += len(evs) - len(visible)
        runs = _merge_runs(visible)
        merged += len(visible) - len(runs)
        out += runs
    out.sort(key=lambda e: (e.start, e.device, e.motor))
    return out, {"before": len(events), "hidden": hidden, "merged": merged, "after": len(out)}
