"""音の粒 → シーン（時間的にまとまった音の並び）への切り出しと、その特徴量。

シーンの種類 (kind)
  low      : 低音の塊（爆発・衝撃）
  peak     : 単発の鋭いピーク（銃声・打撃）
  peaks    : 少数のピークの並び（ノック・セーバーを振る等）
  burst    : 短時間に鋭いピークが連続（連射・乱射）
  periodic : ほぼ等間隔の繰り返し（足音・鼓動・キック）
  sustain  : 長く続く音（雨・エンジン・環境音）
  quiet    : 静寂
  scare    : 急な大音量（驚かし）
"""
from __future__ import annotations

import numpy as np


def _cluster(items: list, key, gap: float) -> list[list]:
    out: list[list] = []
    for it in sorted(items, key=key):
        if out and key(it) - key(out[-1][-1]) <= gap:
            out[-1].append(it)
        else:
            out.append([it])
    return out


def _scene(kind, start, end, hits=None, level=0.0, low_ratio=0.0, envelope="flat", **extra) -> dict:
    hits = hits or []
    times = [h["t"] for h in hits]
    iv = np.diff(times) if len(times) > 1 else np.array([])
    d = {
        "kind": kind,
        "start": round(float(start), 3),
        "end": round(float(max(end, start + 0.05)), 3),
        "peaks": [round(float(t), 3) for t in times],
        "count": len(times) if times else 1,
        "interval": round(float(iv.mean()), 3) if len(iv) else 0.0,
        "cv": round(float(iv.std() / iv.mean()), 3) if len(iv) and iv.mean() > 0 else 0.0,
        "level": round(float(level), 3),
        "low_ratio": round(float(low_ratio), 3),
        "envelope": envelope,
    }
    d["duration"] = round(d["end"] - d["start"], 3)
    d["sharp"] = round(float(np.mean([h.get("sharp", 0.0) for h in hits])) if hits else 0.0, 3)
    d.update(extra)
    return d


def _is_periodic(hits: list, th: dict) -> bool:
    if len(hits) < th["periodic_min_count"]:
        return False
    iv = np.diff([h["t"] for h in hits])
    m = iv.mean()
    return (th["periodic_min_interval_s"] <= m <= th["periodic_max_interval_s"]
            and iv.std() / m <= th["periodic_max_cv"])


def build_scenes(atoms: dict, th: dict) -> list[dict]:
    scenes: list[dict] = []
    peaks = [dict(p, src="peak") for p in atoms.get("peak", [])]
    lows = [dict(lw, src="low") for lw in atoms.get("low", [])]
    # 爆発（低音が主役の塊）と重なる「急な大音」は驚かしではなく爆発として扱う
    scares = [s for s in atoms.get("scare", [])
              if not any(abs(lw["t"] - s["t"]) <= 0.3 and lw["low_ratio"] >= 0.7 for lw in lows)]
    scare_t = [s["t"] for s in scares]

    def near_scare(t):
        return any(abs(t - s) <= 0.3 for s in scare_t)

    # 1) 連射・乱射
    rest_peaks = []
    for cl in _cluster(peaks, lambda h: h["t"], th["burst_gap_s"]):
        if len(cl) >= th["burst_min_peaks"]:
            scenes.append(_scene("burst", cl[0]["t"], cl[-1]["t"] + 0.1, cl,
                                 max(h["level"] for h in cl), np.mean([h["low_ratio"] for h in cl]), "flat"))
        else:
            rest_peaks += cl

    # 2) 等間隔の繰り返し（ピークと低音の両方から）
    hits = [h for h in rest_peaks + lows if not near_scare(h["t"])]
    used = set()
    for cl in _cluster(hits, lambda h: h["t"], th["periodic_max_interval_s"] * 1.3):
        for src in ("low", "peak", None):
            seq = [h for h in cl if src is None or h["src"] == src]
            if _is_periodic(seq, th) and not any(id(h) in used for h in seq):
                lv = [h["level"] for h in seq]
                env = "rise" if lv[-1] - lv[0] > 0.15 else ("fall" if lv[0] - lv[-1] > 0.15 else "flat")
                scenes.append(_scene("periodic", seq[0]["t"], seq[-1]["t"] + 0.3, seq, max(lv),
                                     np.mean([h["low_ratio"] for h in seq]), env))
                used.update(id(h) for h in seq)
                break

    # 3) 残りの低音の塊
    rest_lows = [h for h in lows if id(h) not in used and not near_scare(h["t"])]
    for cl in _cluster(rest_lows, lambda h: h["t"], th["low_merge_gap_s"]):
        end = max(h["t"] + h["dur"] for h in cl)
        scenes.append(_scene("low", cl[0]["t"], end, cl, max(h["level"] for h in cl),
                             np.mean([h["low_ratio"] for h in cl]), "spike",
                             strength=round(max(h.get("strength", 0.5) for h in cl), 3)))

    # 4) 残りのピーク
    rest = [h for h in rest_peaks if id(h) not in used and not near_scare(h["t"])]
    for cl in _cluster(rest, lambda h: h["t"], th["peaks_gap_s"]):
        kind = "peak" if len(cl) == 1 else "peaks"
        scenes.append(_scene(kind, cl[0]["t"], cl[-1]["t"] + 0.1, cl, max(h["level"] for h in cl),
                             np.mean([h["low_ratio"] for h in cl]), "spike"))

    # 5) 長く続く音
    for s in atoms.get("sustain", []):
        env = "rise" if s["rise_db"] >= th["rise_db"] else ("fall" if s["rise_db"] <= -th["rise_db"] else "flat")
        if env == "flat" and s["end"] - s["start"] < 3 and s["level"] > 0.7:
            env = "spike"
        scenes.append(_scene("sustain", s["start"], s["end"], None, s["level"], s["low_ratio"], env))

    # 6) 静寂（音の粒の前後 1 秒は除く）・驚かし
    hit_t = sorted([h["t"] for h in peaks + lows] + scare_t)
    for q in atoms.get("quiet", []):
        a = q["start"]
        for t in [x for x in hit_t if q["start"] - 1 <= x <= q["end"] + 1] + [q["end"] + 1]:
            b = min(q["end"], t - 1.0)
            if b - a >= th.get("quiet_min_s", 4.0):
                scenes.append(_scene("quiet", a, b, None, 0.0, 0.0, "flat"))
            a = max(a, t + 1.0)
    for s in scares:
        scenes.append(_scene("scare", s["t"], s["t"] + 0.3, [{"t": s["t"]}], s["level"], 0.0, "spike"))

    scenes.sort(key=lambda s: (s["start"], s["kind"]))
    for i, s in enumerate(scenes, 1):
        s["id"] = i
    return scenes
