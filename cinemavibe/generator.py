"""台本生成（第6章）: 音声解析（＋映像解析）→ シーン切り出し → 音と映像の突き合わせ → パターン照合
→ 振動イベント → 台本ライブラリへ保存。"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import random
from typing import Callable, Optional

from . import analysis, datastore, records, vision
from .devices import Layout
from .logbus import log
from .media import ffmpeg_util
from .media import video_analysis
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


def _cache_dir():
    d = datastore.data_dir() / "cache"
    d.mkdir(parents=True, exist_ok=True)
    return d


def summary_path(cid: str):
    return _cache_dir() / f"{cid[:16]}_summary.json"


def load_summary(cid: str) -> dict | None:
    """「下見」や前回の変換で分かった検出数（相談記録の材料）。無ければ None。"""
    p = summary_path(cid)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None


def audio_atoms(source: MediaSource, pr, audio_index: int, progress, should_cancel) -> dict:
    """音声の解析結果（音の粒）。同じ映画・同じ音声・同じ設定なら前回の結果を使う。"""
    key = hashlib.sha1(json.dumps([audio_index, analysis.PARAMS, 2], sort_keys=True).encode()).hexdigest()[:10]
    cache = _cache_dir() / f"{source.content_id()[:16]}_audio_{key}.json"
    if cache.exists():
        try:
            atoms = json.loads(cache.read_text(encoding="utf-8"))
            log.info("変換", "前回の音声解析の結果を使います")
            progress(1.0, "音声の解析（前回の結果）")
            return atoms
        except Exception:  # noqa: BLE001
            pass
    total = int(pr.duration * analysis.SR)
    atoms = analysis.analyze_audio(ffmpeg_util.iter_audio(source, analysis.SR, audio_index), total,
                                   progress, should_cancel)
    tmp = cache.with_suffix(".tmp")
    tmp.write_text(json.dumps(atoms), encoding="utf-8")
    tmp.replace(cache)
    return atoms


def analyze(source: MediaSource, audio_index: int, th: dict, pr, progress, should_cancel,
            use_video: bool | None = None) -> tuple[list[dict], dict, dict]:
    """音（＋映像）を解析して場面を作る。戻り値: (場面, 音の粒, 検出数のまとめ)。"""
    vcfg = video_analysis.settings()
    if use_video is None:
        use_video = bool(vcfg["enabled"])
    has_video = any(st.kind == "video" for st in pr.streams)
    if use_video and not has_video:
        log.warn("変換", "映像が無いファイルなので、音だけで解析します")
        use_video = False
    a_share = 0.45 if use_video else 0.9
    log.info("変換", f"長さ {pr.duration:.1f} 秒。ffmpeg で音声を取り出して解析します")
    atoms = audio_atoms(source, pr, audio_index, lambda f, m: progress(f * a_share, m), should_cancel)
    scenes = build_scenes(atoms, th)
    summary = {"video": False}
    if use_video:
        stereo = "2d" if source.is_iso else ffmpeg_util.detect_3d(source.path, pr)[0]
        try:
            vf = video_analysis.analyze_video(source, pr.duration, atoms, stereo,
                                              lambda f, m: progress(a_share + f * 0.45, m), should_cancel, vcfg)
        except video_analysis.VideoCancelled:
            raise analysis.Cancelled()
        progress(0.91, "音と映像を突き合わせています")
        scenes, summary = vision.fuse(scenes, atoms, vf, th)
        summary["video"] = True
        log.info("変換", "映像との突き合わせ: " + vision.summary_text(summary))
    else:
        log.info("変換", "映像解析は使いません（音だけの解析）")
    summary.update(created=_dt.datetime.now().isoformat(timespec="seconds"), audio_index=audio_index,
                   scenes=len(scenes))
    p = summary_path(source.content_id())
    p.write_text(json.dumps(summary, ensure_ascii=False), encoding="utf-8")
    return scenes, atoms, summary


def preview(source: MediaSource, audio_index: int = 0, progress=None, should_cancel=None, probe_result=None) -> dict:
    """下見（相談の材料）: 台本は作らず、解析と検出数のまとめだけ行う（相談記録が無くてもできる）。"""
    prog = progress or (lambda f, m: None)
    pdata = datastore.load("patterns.json")
    pr = probe_result or ffmpeg_util.probe(source)
    log.info("下見", f"開始: {source.display}")
    _, _, summary = analyze(source, audio_index, dict(pdata.get("thresholds", {})), pr, prog, should_cancel)
    prog(1.0, "完了")
    return summary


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
             probe_result=None, require_consultation: bool = True, use_video: bool | None = None) -> Script:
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
    audio = pr.audio()
    lang = audio[audio_index].language if audio_index < len(audio) else ""
    scenes, atoms, summary = analyze(source, audio_index, th, pr, prog, should_cancel, use_video)
    prog(0.93, "シーンをパターンと照合中")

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
    allowed = set(consult.get("enable_patterns") or []) if consult else set()
    detected_only: dict[str, int] = {}
    for ch in choices:
        sc = ch.scene
        evs: list[Event] = []
        if ch.fallback:
            evs += rnd.render(pdata.get("fallback", {}).get(sc["kind"], []), sc, f"basic_{sc['kind']}")
        quiet_ids = []
        for p in ch.patterns:
            if p.get("detect_only") and p["id"] not in allowed:
                # 検出のみ（光そのものは鳴らさない原則）。相談でこの映画に指定された時だけ振動させる
                quiet_ids.append(p["id"])
                detected_only[p["id"]] = detected_only.get(p["id"], 0) + 1
                continue
            pe = rnd.render(p.get("steps", []), sc, p["id"])
            f = float(adjust.get(p["id"], 1.0))
            if f != 1.0:
                for e in pe:
                    e.intensity = int(max(0, min(100, round(e.intensity * f))))
            evs += pe
            used[p["id"]] = used.get(p["id"], 0) + 1
        events += evs
        j = {"scene": sc["id"], "start": sc["start"], "end": sc["end"], "kind": sc["kind"],
             "patterns": [p["id"] for p in ch.patterns] or [f"basic_{sc['kind']}"],
             "confidence": ch.confidence, "result": None, "source": sc.get("source", "音")}
        if quiet_ids:
            j["detect_only"] = quiet_ids
            j["vibration"] = "なし（検出のみ。相談でこの映画に指定すると振動します）"
        # 映像で分かったこと（後から本人と Muse が当たり／外れを見直すため）
        for k in ("visual", "direction", "dir_vec", "dir_conf", "dir_object", "flash_level", "fire", "noise",
                  "thunder_delay"):
            if k in sc:
                j[k] = sc[k]
        judgments.append(j)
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
                    scenes=[{k: s[k] for k in ("id", "kind", "start", "end", "count", "level", "envelope",
                                               "source", "visual", "direction") if k in s} for s in scenes],
                    analysis={"params": analysis.PARAMS, "thresholds": th, "video": summary})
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
    if detected_only:
        log.info("変換", "検出のみ（振動なし・光そのものは鳴らさない原則）: "
                 + "、".join(f"{k}×{v}" for k, v in sorted(detected_only.items())))
    if allowed:
        log.info("変換", "相談でこの映画に振動を許したパターン: " + "、".join(sorted(allowed)))
    log.info("変換", f"完了: イベント {len(events)} 件 → {path}")
    prog(1.0, "完了")
    return script
