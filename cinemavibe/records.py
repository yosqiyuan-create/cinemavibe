"""相談記録・好み記録・判断記録の読み書き（すべてデータフォルダの JSON）。

アプリが行うのは「記録する」「次の変換で読み込む」の2つだけです（自動学習はしません）。
"""
from __future__ import annotations

import datetime as _dt

from . import datastore


def _now():
    return _dt.datetime.now().isoformat(timespec="seconds")


# ---------------------------------------------------------------- 相談記録
def find_consultation(content_id: str, file_name: str = "") -> dict | None:
    d = datastore.load("consultations.json")
    hit = None
    for r in d.get("records", []):
        if r.get("movie_id") == content_id or (file_name and r.get("file") == file_name and not r.get("movie_id")):
            hit = r  # 最新を使う
    return hit


def add_consultation(content_id: str, file_name: str, highlights: str, conditions: str,
                     patterns_changed: list[str], preset: str, patterns_version: str) -> dict:
    d = datastore.load("consultations.json")
    rec = {"movie_id": content_id, "file": file_name, "date": _now(), "consulted": True,
           "highlights": highlights, "conditions": conditions, "patterns_changed": patterns_changed,
           "preset": preset, "patterns_version": patterns_version}
    d.setdefault("records", []).append(rec)
    datastore.save("consultations.json", d)
    return rec


# ---------------------------------------------------------------- 好み記録
def movie_prefs(content_id: str) -> dict:
    return datastore.load("preferences.json").get("movies", {}).get(content_id, {})


def set_movie_pref(content_id: str, **kv):
    d = datastore.load("preferences.json")
    m = d.setdefault("movies", {}).setdefault(content_id, {})
    m.update(kv)
    m["updated"] = _now()
    datastore.save("preferences.json", d)


def log_slider(content_id: str, t: float, name: str, value: int):
    d = datastore.load("preferences.json")
    lst = d.setdefault("slider_log", [])
    lst.append({"movie_id": content_id, "time": round(t, 2), "slider": name, "value": value, "at": _now()})
    del lst[:-5000]
    datastore.save("preferences.json", d)


def add_feedback(content_id: str, t: float, direction: str, pattern: str, scene: int | None, note: str,
                 hit: str | None = None, actual: str = ""):
    """鑑賞後の修正。direction: "強く" / "弱く" / ""。hit: "当たり" / "外れ" / None"""
    d = datastore.load("preferences.json")
    d.setdefault("feedback", []).append({"movie_id": content_id, "time": round(t, 2), "direction": direction,
                                         "pattern": pattern, "scene": scene, "note": note, "at": _now()})
    if pattern and direction in ("強く", "弱く"):
        adj = d.setdefault("pattern_adjust", {})
        f = float(adj.get(pattern, 1.0)) * (1.1 if direction == "強く" else 0.9)
        adj[pattern] = round(max(0.3, min(2.0, f)), 3)
    datastore.save("preferences.json", d)
    if hit and scene is not None:
        mark_decision(content_id, scene, hit, actual)


def pattern_adjust() -> dict:
    return datastore.load("preferences.json").get("pattern_adjust", {})


# ---------------------------------------------------------------- 判断記録
def save_decisions(content_id: str, file_name: str, patterns_version: str, judgments: list[dict]):
    d = datastore.load("decisions.json")
    d.setdefault("movies", {})[content_id] = {"file": file_name, "created": _now(),
                                             "patterns_version": patterns_version, "judgments": judgments}
    datastore.save("decisions.json", d)


def mark_decision(content_id: str, scene: int, result: str, actual: str = ""):
    d = datastore.load("decisions.json")
    mv = d.get("movies", {}).get(content_id)
    if not mv:
        return
    for j in mv.get("judgments", []):
        if j.get("scene") == scene:
            j["result"] = result
            if actual:
                j["actual"] = actual
    datastore.save("decisions.json", d)


def pattern_miss_stats() -> dict:
    """パターンごとの {当たり, 外れ} 件数（次の変換で判定を慎重にする材料）。"""
    stats: dict = {}
    for mv in datastore.load("decisions.json").get("movies", {}).values():
        for j in mv.get("judgments", []):
            for pid in j.get("patterns", []):
                s = stats.setdefault(pid, {"hit": 0, "miss": 0})
                if j.get("result") == "当たり":
                    s["hit"] += 1
                elif j.get("result") == "外れ":
                    s["miss"] += 1
    return stats
