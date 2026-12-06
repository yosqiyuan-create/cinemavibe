"""相談記録・好み記録・判断記録の読み書き（すべてデータフォルダの JSON）。

アプリが行うのは「記録する」「次の変換で読み込む」の2つだけです（自動学習はしません）。
"""
from __future__ import annotations

import datetime as _dt
import uuid
from pathlib import Path

from . import __version__, datastore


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


LIGHT_PRINCIPLE = ("光そのものは鳴らさない。雰囲気のための振動（気配・冷気・鼓動・きしみ等、体に届く物）は積極的に使う。"
                   "強い出来事の振動は、この雰囲気の層との落差で生きる。")


def principles(pdata: dict | None = None) -> list[str]:
    """パターン集の原則（patterns.json の principles。無ければ既定の一文）。"""
    try:
        pdata = datastore.load("patterns.json") if pdata is None else pdata
        pr = [str(x) for x in pdata.get("principles", []) if str(x).strip()]
    except Exception:  # noqa: BLE001
        pr = []
    return pr or [LIGHT_PRINCIPLE]


def detect_only_patterns(pdata: dict | None = None) -> list[dict]:
    """「検出のみ」のパターン（既定では振動なし。相談で映画ごとに許せる）。"""
    pdata = datastore.load("patterns.json") if pdata is None else pdata
    return [p for p in pdata.get("patterns", []) if p.get("detect_only")]


def add_consultation(content_id: str, file_name: str, highlights: str, conditions: str,
                     patterns_changed: list[str], preset: str, patterns_version: str, movie: str = "",
                     analysis_summary: dict | None = None, enable_patterns: list[str] | None = None) -> dict:
    d = datastore.load("consultations.json")
    rec = {"id": uuid.uuid4().hex[:12], "movie_id": content_id, "file": file_name, "movie": movie or file_name,
           "date": _now(), "consulted": True,
           "highlights": highlights, "conditions": conditions, "patterns_changed": patterns_changed,
           "preset": preset, "patterns_version": patterns_version, "reflected": False}
    if enable_patterns:
        rec["enable_patterns"] = list(enable_patterns)  # 「検出のみ」のうち、この映画では振動させる物
    if analysis_summary:
        rec["analysis_summary"] = analysis_summary  # 相談の時に見た解析の結果（雨○箇所・雷○箇所など）
    d.setdefault("records", []).append(rec)
    datastore.save("consultations.json", d)
    return rec


# ---------------------------------------------------------------- 相談の条件 → 共通パターン集への受け渡し
# アプリは文章の条件をパターンに変換しない（アプリ内に AI は入れない決まり）。
# 未反映の条件をテキストに書き出して Muse に渡し、Muse が作ったパターンを人が patterns.json に足す。
# 済んだら「反映済み」の印を付けて一覧から外す。

def _with_ids(d: dict) -> bool:
    """古い記録（id なし）に id を振る。振ったら True。"""
    changed = False
    for r in d.get("records", []):
        if not r.get("id"):
            r["id"] = uuid.uuid4().hex[:12]
            changed = True
    return changed


def consultation_records(include_reflected: bool = False) -> list[dict]:
    """決まった条件が書かれた相談記録（既定では未反映の物だけ）。古い順。"""
    d = datastore.load("consultations.json")
    if _with_ids(d):
        datastore.save("consultations.json", d)
    out = []
    for r in d.get("records", []):
        if not str(r.get("conditions", "")).strip():
            continue
        if r.get("reflected") and not include_reflected:
            continue
        out.append(r)
    return out


def pending_consultations() -> list[dict]:
    return consultation_records(False)


def mark_reflected(ids: list[str], reflected: bool = True, patterns_version: str = "") -> int:
    """相談記録に「反映済み」の印を付ける（reflected=False で外す）。変えた件数を返す。"""
    d = datastore.load("consultations.json")
    _with_ids(d)
    want, n = set(ids), 0
    for r in d.get("records", []):
        if r.get("id") in want:
            r["reflected"] = bool(reflected)
            if reflected:
                r["reflected_at"] = _now()
                if patterns_version:
                    r["reflected_patterns_version"] = patterns_version
            else:
                r.pop("reflected_at", None)
                r.pop("reflected_patterns_version", None)
            n += 1
    datastore.save("consultations.json", d)
    return n


def export_text(recs: list[dict]) -> str:
    """Muse に渡す書き出し文（映画名・見せ場・決まった条件・足したパターン ID）。"""
    pdata = datastore.load("patterns.json")
    pats = pdata.get("patterns", [])
    lines = [
        "# シネマバイブ 相談記録の書き出し（共通パターン集へ未反映の条件）",
        "",
        f"書き出し日時: {_now()}",
        f"アプリ: シネマバイブ v{__version__}",
        f"今のパターン集の版: {pdata.get('patterns_version', '')}（{len(pats)} 種）",
        f"件数: {len(recs)}",
        "",
        "## Muse へのお願い",
        "下の「決まった条件」を、共通シーンパターン集（patterns.json）に足せるパターンの形に直し、",
        "パターン集へ追加・修正する指示文を作ってください。既にあるパターンを直す方がよい時はその ID を挙げてください。",
        "",
        "## パターン集の原則（追加・既定の判定はこれに沿うこと）",
        *[f"- {x}" for x in principles(pdata)],
        "",
    ]
    for i, r in enumerate(recs, 1):
        pc = r.get("patterns_changed") or []
        lines += [
            f"## {i}. {r.get('movie') or r.get('file') or '（映画名なし）'}",
            f"- 記録 ID: {r.get('id', '')}",
            f"- 相談日: {r.get('date', '')}",
            f"- ファイル: {r.get('file', '')}",
            f"- 相談時のパターン集の版: {r.get('patterns_version', '')}",
            "- 見せ場:",
            *[f"    {ln}" for ln in (str(r.get("highlights", "")).strip() or "（記載なし）").splitlines()],
            "- 決まった条件:",
            *[f"    {ln}" for ln in str(r.get("conditions", "")).strip().splitlines()],
            f"- 足したパターン ID: {', '.join(pc) if pc else '（なし）'}",
            *([f"- この映画だけ振動を許した「検出のみ」のパターン: {', '.join(r['enable_patterns'])}"]
              if r.get("enable_patterns") else []),
            *([f"- 相談時の解析の結果: {_summary_text(r['analysis_summary'])}"] if r.get("analysis_summary") else []),
            "",
        ]
    groups: dict = {}
    for p in pats:
        groups.setdefault(p.get("group", ""), []).append(p["id"])
    lines += ["## 参考: 今のパターン集の ID（グループごと）"]
    lines += [f"- {g}: {', '.join(ids)}" for g, ids in groups.items()]
    return "\n".join(lines) + "\n"


def _summary_text(sm: dict) -> str:
    from .vision import summary_text

    return summary_text(sm) if sm.get("video") else f"音だけで解析（場面 {sm.get('scenes', 0)} 個）"


def save_export(text: str, prefix: str = "相談の条件_未反映") -> Path:
    """渡された文をそのまま（作り直さずに）データフォルダの exports/ に保存し、そのパスを返す。"""
    out_dir = datastore.data_dir() / "exports"
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{prefix}_{_dt.datetime.now():%Y%m%d-%H%M%S}.txt"
    path.write_text(text, encoding="utf-8")
    return path


def export_pending(recs: list[dict] | None = None) -> Path:
    """未反映の条件をデータフォルダの exports/ にテキストで書き出し、そのパスを返す。"""
    recs = pending_consultations() if recs is None else recs
    return save_export(export_text(recs))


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
