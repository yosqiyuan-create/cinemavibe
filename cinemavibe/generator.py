"""台本生成（第6章）: 音声解析 → シーン切り出し → パターン照合 → 振動イベント → 台本ライブラリへ保存。"""
from __future__ import annotations

import datetime as _dt
import random
from typing import Callable, Optional

from . import analysis, datastore, records
from .devices import Layout
from .logbus import log
from .media import ffmpeg_util
from .media.source import MediaSource
from .patterns import Renderer, choose
from .scenes import build_scenes
from .script_format import Event, Script


class NotConsulted(Exception):
    pass


MSG_NOT_CONSULTED = ("この映画は未相談です。Muse と相談して条件をパターン集に足してから変換してください。\n"
                     "（相談が済んでいれば「相談記録を付ける」で記録してから、もう一度「台本を作る」を押してください）")


def load_preset(preset_id: str) -> dict:
    data = datastore.load("presets.json")
    for p in data.get("presets", []):
        if p["id"] == preset_id:
            return dict(p, horror_rules=data.get("horror_rules", {}))
    p = data["presets"][0]
    return dict(p, horror_rules=data.get("horror_rules", {}))


def library_path(source: MediaSource):
    return datastore.path("library") / source.library_name()


def apply_horror(events: list[Event], scenes: list[dict], rules: dict) -> list[Event]:
    """ホラーの原則: 驚かしの直前は振動ゼロの時間を残し、長く続く音は弱く（落差を大きく）。"""
    before = float(rules.get("silence_before_scare_s", 1.5))
    scale = float(rules.get("sustain_scale", 0.35))
    scares = [s["start"] for s in scenes if s["kind"] == "scare"]
    out = []
    for e in events:
        if e.type == "sustain":
            e.intensity = int(round(e.intensity * scale))
            if e.intensity <= 0:
                continue
        cut = False
        for t in scares:
            if t - before <= e.start < t:
                cut = True
                break
            if e.start < t - before < e.start + e.duration:  # 無音区間に食い込む分は切る
                e.duration = max(0.0, (t - before) - e.start)
        if not cut and e.duration > 0.0:
            out.append(e)
    return out


def generate(source: MediaSource, audio_index: int = 0, preset_id: str = "general",
             progress: Optional[Callable[[float, str], None]] = None,
             should_cancel: Optional[Callable[[], bool]] = None,
             probe_result=None, require_consultation: bool = True) -> Script:
    prog = progress or (lambda f, m: None)
    layout = Layout.load()
    pdata = datastore.load("patterns.json")
    pv = str(pdata.get("patterns_version", ""))
    cid = source.content_id()
    consult = records.find_consultation(cid, source.file_name)
    if require_consultation and not consult:
        log.warn("変換", f"未相談のため変換を始めません: {source.display}")
        raise NotConsulted(MSG_NOT_CONSULTED)
    if consult and str(consult.get("patterns_version", "")) > pv:
        log.warn("変換", f"相談記録のパターン集の版 {consult.get('patterns_version')} より、今のパターン集 {pv} が古いです。"
                        "相談で決めた条件が足されているか確認してください。")
    if consult and consult.get("preset"):
        preset_id = consult["preset"]
    preset = load_preset(preset_id)
    th = dict(pdata.get("thresholds", {}), **preset.get("rules", {}).get("thresholds", {}))
    log.info("変換", f"開始: {source.display}（音声トラック {audio_index + 1}、プリセット「{preset['name']}」、"
                    f"パターン集 {pv}、配置 {layout.id}）")

    prog(0.0, "映画を調べています")
    pr = probe_result or ffmpeg_util.probe(source)
    total = int(pr.duration * analysis.SR)
    audio = pr.audio()
    lang = audio[audio_index].language if audio_index < len(audio) else ""
    log.info("変換", f"長さ {pr.duration:.1f} 秒。ffmpeg で音声を取り出して解析します")
    atoms = analysis.analyze_audio(ffmpeg_util.iter_audio(source, analysis.SR, audio_index), total,
                                   lambda f, m: prog(f * 0.9, m), should_cancel)
    prog(0.92, "シーンを切り出してパターンと照合中")
    scenes = build_scenes(atoms, th)

    # 判断記録: 外れが多いパターンは慎重に（今回は使わない）
    skip = set()
    for pid, st in records.pattern_miss_stats().items():
        n = st["hit"] + st["miss"]
        if n >= 3 and st["miss"] / n > 0.6:
            skip.add(pid)
            log.warn("変換", f"パターン {pid} は外れが多い（当たり {st['hit']} / 外れ {st['miss']}）ため今回は使いません")

    choices = choose(scenes, pdata, preset.get("groups", ["共通"]), skip)
    seed = int(cid[:8], 16)
    rng = random.Random(seed)  # 同じ映画・同じデータからは同じ台本
    rnd = Renderer(layout, rng)
    adjust = records.pattern_adjust()
    events: list[Event] = []
    judgments = []
    used: dict[str, int] = {}
    for ch in choices:
        sc = ch.scene
        evs: list[Event] = []
        if ch.fallback:
            evs += rnd.render(pdata.get("fallback", {}).get(sc["kind"], []), sc, f"basic_{sc['kind']}")
        for p in ch.patterns:
            pe = rnd.render(p.get("steps", []), sc, p["id"])
            f = float(adjust.get(p["id"], 1.0))
            if f != 1.0:
                for e in pe:
                    e.intensity = int(max(0, min(100, round(e.intensity * f))))
            evs += pe
            used[p["id"]] = used.get(p["id"], 0) + 1
        events += evs
        judgments.append({"scene": sc["id"], "start": sc["start"], "end": sc["end"], "kind": sc["kind"],
                          "patterns": [p["id"] for p in ch.patterns] or [f"basic_{sc['kind']}"],
                          "confidence": ch.confidence, "result": None})
    if preset.get("rules", {}).get("horror"):
        n0 = len(events)
        events = apply_horror(events, scenes, preset.get("horror_rules", {}))
        log.info("変換", f"ホラーの原則を適用（驚かし前の無振動・長く続く音を弱く）: {n0} → {len(events)} 件")
    events = [e for e in events if e.start < (pr.duration or 1e9)]

    script = Script(events=events,
                    movie={"file": source.file_name, "duration": round(pr.duration, 3), "content_id": cid,
                           "iso_title": source.title.id if source.is_iso else None},
                    audio_track={"index": audio_index, "language": lang},
                    layout={"id": layout.id, "motors": layout.counts()},
                    created=_dt.datetime.now().isoformat(timespec="seconds"),
                    patterns_version=pv, preset=preset["id"], seed=seed,
                    scenes=[{k: s[k] for k in ("id", "kind", "start", "end", "count", "level", "envelope")} for s in scenes],
                    analysis={"params": analysis.PARAMS, "thresholds": th})
    script.renumber()
    path = library_path(source)
    script.save(path)
    records.save_decisions(cid, source.file_name, pv, judgments)
    kinds = {}
    for s in scenes:
        kinds[s["kind"]] = kinds.get(s["kind"], 0) + 1
    log.info("変換", f"シーン {len(scenes)} 個: " + "、".join(f"{k} {v}" for k, v in sorted(kinds.items())))
    log.info("変換", "使ったパターン: " + ("、".join(f"{k}×{v}" for k, v in sorted(used.items(), key=lambda kv: -kv[1]))
                                         or "（なし・基本の振り分けのみ）"))
    log.info("変換", f"完了: イベント {len(events)} 件 → {path}")
    prog(1.0, "完了")
    return script
