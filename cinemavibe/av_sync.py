"""映画ファイル自体の「音と映像のズレ」を、解析の時に測る（台本を作る時に、その分だけ振動の時刻をずらす）。

  音の出来事: 爆発・衝撃音など（音の粒の ピーク・低音・驚かし の時刻）
  映像の出来事: 閃光（明るさ・色の跳ね）・画面の大きな変化（場面の切り替わりなど、動きの量の跳ね）

映像の出来事ごとに、近くの音の出来事との時刻の差（音 − 映像）を取り、多くの組で揃う差をズレ量とする。
（雷の「光 → 遅れて音」のような、もともと揃わない組は、揃う差の多数決から外れる。）
比べられる出来事が足りない・差が揃わない時は「測れない」としてズレ無し。ズレが誤差の範囲なら直さない。
再生側の遅れ（プレイヤーやスーツの反応）は、ファイルからは測れないので対象外。
AI・機械学習は使わない（時刻の差の多数決だけ）。
"""
from __future__ import annotations

import numpy as np

from .media.video_analysis import COL

DEFAULTS = {
    "pair_window_s": 0.6,     # 同じ出来事とみなす、音と映像の時刻の差の上限（これより大きなズレは測らない）
    "agree_s": 0.08,          # 同じズレとみなす幅（映像の細かい取り出し 12 枚/秒 ≒ 0.083 秒）
    "min_pairs": 3,           # ズレを決めるのに要る、揃った組の数
    "min_share": 0.4,         # 揃った組が、比べた組の何割以上か
    "tolerance_s": 0.1,       # これより小さいズレは誤差の範囲（直さない）
    "dense_dt_s": 0.12,       # 直前のコマとの間がこれ以下の所（細かく取り出した所）だけ使う（時刻が正確な所）
    "cut_motion_min": 0.08,   # 画面の大きな変化: 動きの量の下限
    "cut_motion_ratio": 4.0,  # 画面の大きな変化: 直前 1 秒の動きの量の何倍か
    "refractory_s": 0.5,      # 映像の出来事どうしの間隔の下限
}


def settings(th: dict | None) -> dict:
    return dict(DEFAULTS, **((th or {}).get("av_sync") or {}))


def audio_times(atoms: dict) -> list[float]:
    ts = [float(a["t"]) for k in ("peak", "low", "scare") for a in (atoms.get(k) or [])]
    return sorted(set(round(t, 3) for t in ts))


def video_times(vf: np.ndarray, th: dict | None = None) -> list[float]:
    """閃光と画面の大きな変化の時刻（細かく取り出した所だけ）。"""
    from .vision import Fusion

    c = settings(th)
    if vf is None or len(vf) < 3:
        return []
    t = vf[:, COL["t"]]
    dense = np.concatenate([[False], np.diff(t) <= c["dense_dt_s"]])
    out = [fl["t"] for fl in Fusion(vf, {}, th or {}).flashes()
           if dense[int(np.searchsorted(t, fl["t"]))]]
    motion = vf[:, COL["motion"]]
    for i in range(1, len(vf)):
        if not dense[i]:
            continue
        prev = motion[(t >= t[i] - 1.0) & (t < t[i])]
        base = float(np.median(prev)) if len(prev) else 0.0
        if motion[i] >= c["cut_motion_min"] and motion[i] >= c["cut_motion_ratio"] * max(base, 1e-3):
            out.append(float(t[i]))
    out.sort()
    kept: list[float] = []
    for x in out:
        if not kept or x - kept[-1] >= c["refractory_s"]:
            kept.append(x)
    return kept


def estimate(audio: list[float], video: list[float], th: dict | None = None) -> dict:
    """音と映像の出来事の時刻から、ズレ量（秒。正 = 音が映像より遅い）を求める。

    戻り値: offset（直す量。誤差の範囲・測れない時は 0）, measured（測れたズレ。測れない時は None）,
    pairs（比べた組）, agreed（揃った組）, applied（直すか）, reason。"""
    c = settings(th)
    a = np.asarray(sorted(audio), dtype=float)
    diffs = []
    if len(a):
        for v in video:
            i = int(np.searchsorted(a, v))
            near = [a[j] for j in (i - 1, i) if 0 <= j < len(a)]
            d = min((x - v for x in near), key=abs)
            if abs(d) <= c["pair_window_s"]:
                diffs.append(float(d))
    res = {"offset": 0.0, "measured": None, "pairs": len(diffs), "agreed": 0, "applied": False,
           "audio_events": int(len(a)), "video_events": len(video), "tolerance": c["tolerance_s"]}
    if not diffs:
        res["reason"] = "no_events"
        return res
    d = np.asarray(diffs)
    best, best_n = 0.0, 0
    for x in d:  # 多数決: 一番多くの組が揃う差
        n = int((np.abs(d - x) <= c["agree_s"]).sum())
        if n > best_n or (n == best_n and abs(x) < abs(best)):
            best, best_n = float(x), n
    agree = d[np.abs(d - best) <= c["agree_s"]]
    res["agreed"] = int(len(agree))
    if len(agree) < c["min_pairs"] or len(agree) < c["min_share"] * len(d):
        res["reason"] = "not_enough_agreement"
        return res
    m = round(float(np.median(agree)), 3)
    res["measured"] = m
    if abs(m) < c["tolerance_s"]:
        res["reason"] = "within_tolerance"
        return res
    res.update(offset=m, applied=True, reason="applied")
    return res


def measure(atoms: dict, vf: np.ndarray, th: dict | None = None) -> dict:
    return estimate(audio_times(atoms), video_times(vf, th), th)


def record_line(res: dict) -> str:
    """ログ欄に出す記録（そのままの値）。"""
    m = res.get("measured")
    return (f"av_sync: measured={'none' if m is None else f'{m:+.3f}s'} applied_offset={res.get('offset', 0.0):+.3f}s "
            f"pairs={res.get('pairs', 0)} agreed={res.get('agreed', 0)} audio_events={res.get('audio_events', 0)} "
            f"video_events={res.get('video_events', 0)} tolerance={res.get('tolerance', DEFAULTS['tolerance_s'])}s "
            f"result={res.get('reason', '')}")


# ---------------------------------------------------------------- 台本を作る時の直し
def _sh(x: float, d: float) -> float:
    return round(max(0.0, float(x) - d), 3)


def shift_scenes(scenes: list[dict], offset: float) -> list[dict]:
    """音から取った時刻だけを offset 秒ずらした、新しい場面の一覧（映像から取った時刻はそのまま）。
    time_base: "audio"（既定）/ "video"（映像から見つけた場面）/ "mixed"（雷: 光は映像、雷鳴は音）。"""
    if not offset:
        return scenes
    out = []
    for s in scenes:
        s = dict(s)
        base = s.get("time_base", "audio")
        if base == "audio":
            s["start"], s["end"] = _sh(s["start"], offset), _sh(s["end"], offset)
            s["peaks"] = [_sh(t, offset) for t in s.get("peaks") or []]
        elif base == "mixed":
            pk = list(s.get("peaks") or [])
            s["peaks"] = pk[:1] + [max(pk[0] if pk else 0.0, _sh(t, offset)) for t in pk[1:]]
            s["end"] = max(s["start"] + 0.05, _sh(s["end"], offset))
            if "thunder_delay" in s and len(s["peaks"]) > 1:
                s["thunder_delay"] = round(s["peaks"][1] - s["peaks"][0], 3)
        s["end"] = max(s["end"], s["start"] + 0.05)
        s["duration"] = round(s["end"] - s["start"], 3)
        out.append(s)
    out.sort(key=lambda x: (x["start"], x["kind"]))
    return out
