"""台本生成（第6章）: 音声解析（＋映像解析）→ シーン切り出し → 音と映像の突き合わせ → パターン照合
→ 振動イベント → 台本ライブラリへ保存。"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import random
from typing import Callable, Optional

from . import analysis, av_sync, conditions, datastore, records, thinning, video_activity, vision
from .devices import Layout
from .logbus import log
from .media import ffmpeg_util
from .media import video_analysis
from .media.source import MediaSource
from .patterns import Renderer, choose
from .scenes import build_scenes
from .script_format import Event, Script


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
            progress(1.0, "音の解析（前回の結果を使います）")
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
        use_video = True  # 映像は常に解析する（映像の無いファイルだけ音で）
    has_video = any(st.kind == "video" for st in pr.streams)
    if use_video and not has_video:
        log.warn("変換", "映像が無いファイルなので、音だけで解析します")
        use_video = False
    a_share = 0.45 if use_video else 0.9
    log.info("変換", f"長さ {pr.duration:.1f} 秒。ffmpeg で音声を取り出して解析します")
    progress(0.0, "音の解析中")
    atoms = audio_atoms(source, pr, audio_index, lambda f, m: progress(f * a_share, m), should_cancel)
    progress(a_share, "場面を組み立てています")
    scenes = build_scenes(atoms, th)
    summary = {"video": False}
    if use_video:
        progress(a_share, "映像の解析を準備しています")
        stereo = "2d" if source.is_iso else ffmpeg_util.detect_3d(source.path, pr)[0]
        try:
            vf = video_analysis.analyze_video(source, pr.duration, atoms, stereo,
                                              lambda f, m: progress(a_share + f * 0.45, m), should_cancel, vcfg)
        except video_analysis.VideoCancelled:
            raise analysis.Cancelled()
        progress(0.91, "音と映像を突き合わせています")
        scenes, summary = vision.fuse(scenes, atoms, vf, th)
        summary["video"] = True
        # 映画ファイル自体の音と映像のズレ（同じ出来事の、音と映像の時刻の差）。直すのは台本を作る時
        summary["av_sync"] = av_sync.measure(atoms, vf, th)
        summary["_activity"] = video_activity.curve(vf)  # 映像の動きの大きさ（台本を作る時の判断に使う）
        log.info("変換", "映像との突き合わせ: " + vision.summary_text(summary))
        progress(0.92, "見つかった場面: " + vision.summary_text(summary))  # 検出の数は台本作りの途中で見せる
    else:
        log.info("変換", "映像解析は使いません（音だけの解析）")
        summary["av_sync"] = av_sync.estimate([], [], th)  # 比べる映像が無い → ズレ無し
    sync = summary["av_sync"]
    log.record(av_sync.record_line(sync))
    m = sync.get("measured")
    log.info("解析", "音と映像のズレ: " + (
        "比べられる出来事が無い・足りない・揃わないので、ズレ無しとします" if m is None else
        f"{m:+.3f} 秒（音が映像より{'遅い' if m > 0 else '早い'}）。"
        + ("台本を作る時に直します" if sync.get("applied") else "誤差の範囲なので直しません")))
    summary.update(created=_dt.datetime.now().isoformat(timespec="seconds"), audio_index=audio_index,
                   scenes=len(scenes))
    p = summary_path(source.content_id())
    p.write_text(json.dumps({k: v for k, v in summary.items() if not k.startswith("_")}, ensure_ascii=False),
                 encoding="utf-8")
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


# ---------------------------------------------------------------- 解析だけ（台本はまだ作らない）
ANALYSIS_FORMAT = 3  # 2: 音と映像のズレ（av_sync）／3: 映像の動きの大きさ（video_activity）を入れる（前の形の結果は解析し直す）


def analysis_path(cid: str):
    return _cache_dir() / f"{cid[:16]}_analysis.json"


def thresholds(preset_id: str = "general") -> dict:
    pdata = datastore.load("patterns.json")
    preset = load_preset(preset_id)
    return dict(pdata.get("thresholds", {}), **preset.get("rules", {}).get("thresholds", {}))


def _plain(o):
    """JSON にできない数（numpy など）を、ふつうの数にする。"""
    if hasattr(o, "item"):
        return o.item()
    if hasattr(o, "tolist"):
        return o.tolist()
    raise TypeError(f"JSON にできません: {type(o).__name__}")


def run_analysis(source: MediaSource, audio_index: int = 0, progress=None, should_cancel=None, probe_result=None,
                 use_video: bool | None = None) -> dict:
    """解析（場面の検出と数）だけを行い、結果を保存する。台本は作らない。
    後の generate はこの結果を使い、解析をやり直さない。"""
    prog = progress or (lambda f, m: None)
    th = thresholds()
    pr = probe_result or ffmpeg_util.probe(source)
    log.info("解析", f"開始: {source.display}（音声トラック {audio_index + 1}）")
    scenes, _, summary = analyze(source, audio_index, th, pr, prog, should_cancel, use_video)
    activity = summary.pop("_activity", None)
    res = {"format": ANALYSIS_FORMAT, "video_activity": activity, "audio_index": audio_index, "params": analysis.PARAMS, "thresholds": th, "scenes": scenes,
           "summary": summary, "created": _dt.datetime.now().isoformat(timespec="seconds")}
    p = analysis_path(source.content_id())
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(res, ensure_ascii=False, default=_plain), encoding="utf-8")
    tmp.replace(p)
    log.info("解析", f"完了: 場面 {len(scenes)} 個（台本はまだ作っていません）→ {p.name}")
    prog(1.0, "完了")
    return load_analysis(source, audio_index) or res


ANALYSIS_KINDS = ("_summary.json", "_audio_", "_analysis.", "_video_")  # 解析の保存（途中で止まった分も含む）


def analysis_files(cid: str) -> list:
    """その映画の解析の保存（場面・検出数・音の解析・映像の解析と、その途中結果）。画像字幕の保存は含まない。"""
    d = datastore.data_dir() / "cache"
    if not d.exists():
        return []
    pre = cid[:16]
    return sorted(p for p in d.glob(pre + "_*") if p.is_file() and any(p.name[len(pre):].startswith(k)
                                                                        for k in ANALYSIS_KINDS))


def delete_analysis(source: MediaSource) -> list:
    """その映画の解析結果（途中で止まった分も全部）と、その解析から作った台本を消す。消したファイルの一覧を返す。"""
    gone = []
    for p in analysis_files(source.content_id()) + [library_path(source)]:
        if p.exists():
            p.unlink()
            log.record(f"deleted: {p}")
            gone.append(p)
    log.info("解析", f"解析と台本を削除しました: {source.display}（{len(gone)} 個のファイル）")
    return gone


def load_analysis(source: MediaSource, audio_index: int | None = None) -> dict | None:
    """保存した解析結果（無い・音声トラックが違う・解析の設定が変わった時は None）。毎回新しく読むので、使っても壊れない。"""
    p = analysis_path(source.content_id())
    if not p.exists():
        return None
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None
    if audio_index is not None and d.get("audio_index") != audio_index:
        return None
    if d.get("format") != ANALYSIS_FORMAT:
        return None
    if json.dumps(d.get("params"), sort_keys=True) != json.dumps(json.loads(json.dumps(analysis.PARAMS)), sort_keys=True):
        return None
    if not isinstance(d.get("scenes"), list):
        return None
    return d


def library_path(source: MediaSource):
    return datastore.path("library") / source.library_name()


LIBRARY_SUFFIX = ".cinemavibe.json"


def list_library() -> list[dict]:
    """台本ライブラリに保存されている台本の一覧（映画名の順）。
    1 本ごとに path（ファイル）・movie（映画名。ISO は「ファイル名 ／ 作品」）・created（作った日時）を返す。"""
    lib = datastore.path("library")
    items = []
    for p in sorted(lib.glob("*" + LIBRARY_SUFFIX)) if lib.is_dir() else []:
        movie, created = "", ""
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            m = d.get("movie") or {}
            movie = str(m.get("file") or "")
            if m.get("iso_title"):
                movie += f" ／ {m['iso_title']}"
            created = str(d.get("created") or "")
        except (OSError, ValueError, AttributeError):
            pass  # 読めない台本も、一覧には出す（消せるように）
        items.append({"path": p, "movie": movie or p.name.removesuffix(LIBRARY_SUFFIX), "created": created})
    items.sort(key=lambda it: (it["movie"].lower(), it["created"]))
    return items


def delete_from_library(path) -> None:
    """台本ライブラリの台本を 1 本だけ削除する（ライブラリの外のファイル・台本以外のファイルは消さない）。
    映像・音声の解析結果（次に台本を作る時に使う途中結果）は残す。"""
    from pathlib import Path

    p = Path(path)
    lib = datastore.path("library").resolve()
    if p.resolve().parent != lib or not p.name.endswith(LIBRARY_SUFFIX):
        raise ValueError(f"台本ライブラリの台本ではありません: {p}")
    p.unlink()
    log.info("台本", f"台本ライブラリから削除しました: {p}")


# ---------------------------------------------------------------- 台本に入れる場面と強さ（v1.6.6）
SCRIPT_RULES = {
    "intensity_scale": 0.5,         # 振動の強さ（全体を今までの半分に）
    "min_level": 0.6,               # 音の場面は、映画の中で大きい方の音（0〜1）だけ
    "always_kinds": ["thunder", "approach", "scare"],          # はっきりした出来事（雷・何かが近づく・急な大音量）
    "sound_kinds": ["low", "burst", "periodic", "peak", "peaks"],  # 大きな音・衝撃（min_level 以上の時だけ）
    "impact_kinds": ["peak", "peaks", "burst", "periodic"],        # 鋭い衝撃音（銃声・打撃）は短くて音の大きさが出にくい
    "min_sharp": 0.5,               # 鋭さ（0〜1）がこれ以上の衝撃音は、音の大きさが足りなくても入れる
    "sustain_min_level": 0.85,      # 長く続く音は、とても大きい時だけ（ただの環境音は入れない）
    # 映像の動き（直前のコマとの明るさの差の平均, 0〜1。0.5 秒ごとの最大）での判断
    "video_still_motion": 0.004,    # 場面の前後を含めて、ずっとこれ未満 → 映像が止まっている（タイトル・ロゴ・静止画）: 振動させない
    "video_calm_motion": 0.012,     # 場面の間の平均がこれ未満 → 映像が静か: 弱める（長く続く音は振動させない）
    "video_calm_scale": 0.5,        # 映像が静かな時の強さの倍率
    "video_big_motion": 0.06,       # 映像の大きな変化（閃光・大きな動き・場面の切り替わり）
    "video_promote_ratio": 0.7,     # 映像が大きく変わる時は、音が min_level × これ 以上なら入れる
}


def script_rules(pdata: dict | None = None) -> dict:
    """patterns.json の "script_rules" で変えられる。"""
    return dict(SCRIPT_RULES, **((pdata or {}).get("script_rules") or {}))


def scene_weight(sc: dict, rules: dict, cond=None, enabled_kinds=(), activity=None) -> float:
    """その場面を台本に入れる強さの倍率（0 = 入れない・1 = そのまま）。音と映像の両方で決める。

    - はっきりした音の出来事でも、映像が止まっている（タイトル・ロゴ・静止画）なら 0。
    - 映像が静かなのに音だけ（環境音・音楽）なら弱める（長く続く音は 0）。
    - 映像が大きく変わる（閃光・大きな動き）所は、少し小さめの音でも入れる。
    - 映像で分かる出来事（雷・何かが近づく・爆発の閃光）と、相談文で触れた種類はそのまま。
    activity: video_activity.Activity（映像が無い映画は None → 音だけで今まで通り判断）。"""
    kind = sc.get("kind", "")
    if kind in enabled_kinds:
        return 1.0
    if cond is not None:
        f = cond.factor(kind)
        if f != 1.0 and f > 0:
            return 1.0
    if kind in ("thunder", "approach") or (sc.get("visual") == "flash" and kind != "flash"):
        return 1.0  # 映像でも見えている、はっきりした出来事
    clear = is_clear_event(sc, rules)
    if not activity:
        return 1.0 if clear else 0.0
    a, b = float(sc["start"]), float(sc["end"])
    peak = activity.max(a - 0.5, b + 0.5)
    avg = activity.mean(a, b + 0.25)
    if peak is None:  # その時刻の映像が分からない → 音だけで判断
        return 1.0 if clear else 0.0
    big = peak >= rules["video_big_motion"]
    if not clear:
        lv = float(sc.get("level", 0.0))
        if big and kind in rules["sound_kinds"] and lv >= rules["min_level"] * rules["video_promote_ratio"]:
            return 1.0  # 映像の大きな変化と、そこそこ大きな音が重なる
        return 0.0
    if peak < rules["video_still_motion"]:
        return 0.0  # 映像が止まっている（オープニングのタイトル・ロゴ・静止画）
    if not big and (avg if avg is not None else peak) < rules["video_calm_motion"]:
        return 0.0 if kind == "sustain" else float(rules["video_calm_scale"])  # 映像が静かで音だけ
    return 1.0


def is_clear_event(sc: dict, rules: dict, cond=None, enabled_kinds=()) -> bool:
    """台本に入れる、はっきりした出来事か（小さな動き・弱い音・ただの環境音は入れない）。
    相談文でその種類の強さを指定した時（「雨: 弱く」など。なし=0 は除く）や、相談で振動させると決めた種類
    （enabled_kinds: ろうそくの明かり など）は、その種類を入れる。"""
    kind = sc.get("kind", "")
    if kind in enabled_kinds:
        return True
    if cond is not None:
        f = cond.factor(kind)
        if f != 1.0 and f > 0:
            return True
    if kind in rules["always_kinds"]:
        return True
    if sc.get("visual") == "flash" and kind != "flash":  # 光と爆音が同時（爆発・閃光）
        return True
    lv = float(sc.get("level", 0.0))
    if kind in rules["impact_kinds"] and float(sc.get("sharp", 0.0)) >= rules["min_sharp"]:
        return True
    if kind in rules["sound_kinds"]:
        return lv >= rules["min_level"]
    if kind == "sustain":
        return lv >= rules["sustain_min_level"]
    return False  # 雨・明かりのゆらぎ・光だけ・静けさ など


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
             probe_result=None, use_video: bool | None = None, analysis_result: dict | None = None) -> Script:
    """台本を作る。analysis_result（run_analysis の結果）を渡すと、解析はやり直さずにそれを使う。
    相談記録は必須ではない: 無ければ映像解析と音の解析だけで作り、
    あればその条件（貼り付けた文章から読み取った強さ・なし・振動させる）を足して作る。
    ジャンルは選ばない（いつも汎用。前の版の相談記録に残るジャンルも使わない）。"""
    prog = progress or (lambda f, m: None)
    layout = Layout.load()
    pdata = datastore.load("patterns.json")
    pv = str(pdata.get("patterns_version", ""))
    cid = source.content_id()
    consult = records.find_consultation(cid, source.file_name)
    if consult:
        log.info("変換", f"相談記録（{consult.get('date', '')}）の条件を台本に反映します")
    else:
        log.info("変換", "相談記録はありません。映像解析と音の解析だけで台本を作ります（相談記録は後から足せます）")
    if consult and str(consult.get("patterns_version", "")) > pv:
        log.warn("変換", f"相談記録のパターン集の版 {consult.get('patterns_version')} より、今のパターン集 {pv} が古いです。"
                        "相談で決めた条件が足されているか確認してください。")
    preset = load_preset(preset_id)
    th = dict(pdata.get("thresholds", {}), **preset.get("rules", {}).get("thresholds", {}))
    log.info("変換", f"開始: {source.display}（音声トラック {audio_index + 1}、プリセット「{preset['name']}」、"
                    f"パターン集 {pv}、配置 {layout.id}）")

    prog(0.0, "映画を調べています")
    pr = probe_result or ffmpeg_util.probe(source)
    audio = pr.audio()
    lang = audio[audio_index].language if audio_index < len(audio) else ""
    if analysis_result is not None:
        # 解析は済んでいる（「解析」で 1 回だけ行い、保存した結果）。やり直さない
        scenes, summary = analysis_result["scenes"], analysis_result.get("summary") or {}
        activity = analysis_result.get("video_activity")
        th = dict(analysis_result.get("thresholds") or th)
        log.info("変換", f"保持した解析結果（{analysis_result.get('created', '')}）から台本を作ります（解析はやり直しません）")
    else:
        scenes, atoms, summary = analyze(source, audio_index, th, pr, prog, should_cancel, use_video)
        activity = summary.pop("_activity", None)
    # 映画ファイル自体の音と映像のズレを直す（解析で測った量だけ、音から取った時刻をずらす。誤差の範囲・測れない時は 0）
    offset = float((summary.get("av_sync") or {}).get("offset") or 0.0)
    if offset:
        scenes = av_sync.shift_scenes(scenes, offset)
        log.record(f"av_sync: shift_audio_events={-offset:+.3f}s")
        log.info("変換", f"音と映像のズレ {offset:+.3f} 秒を直して、振動を映像に合わせます")
    prog(0.93, "シーンをパターンと照合中")

    # 判断記録: 外れが多いパターンは慎重に（今回は使わない）
    skip = set()
    for pid, st in records.pattern_miss_stats().items():
        n = st["hit"] + st["miss"]
        if n >= 3 and st["miss"] / n > 0.6:
            skip.add(pid)
            log.warn("変換", f"パターン {pid} は外れが多い（当たり {st['hit']} / 外れ {st['miss']}）ため今回は使いません")

    # 相談記録に貼り付けた文章から読み取った条件（強さの倍率・振動させる「検出のみ」の物）
    cond = conditions.parse(str(consult.get("conditions", ""))) if consult else conditions.Conditions()
    # はっきりした出来事だけを台本に入れる（解析で見つけた場面はそのまま。選ぶのは台本を作る時）
    rules = script_rules(pdata)
    on = set(consult.get("enable_patterns") or []) if consult else set()
    on |= cond.enable
    enabled_kinds = {p.get("match", {}).get("kind") for p in pdata.get("patterns", []) if p.get("id") in on}
    act = video_activity.Activity(activity)
    weights = {id(s): scene_weight(s, rules, cond, enabled_kinds, act if act else None) for s in scenes}
    picked = [s for s in scenes if weights[id(s)] > 0]
    weakened = sum(1 for s in picked if weights[id(s)] < 1.0)
    log.record(f"script_rules: scenes={len(scenes)} kept={len(picked)} weakened={weakened} "
               f"dropped={len(scenes) - len(picked)} video={'yes' if act else 'no'} "
               f"min_level={rules['min_level']} intensity_scale={rules['intensity_scale']}")
    log.info("変換", f"はっきりした出来事だけを台本に入れます: 場面 {len(scenes)} 個 → {len(picked)} 個"
                    f"（小さな動き・弱い音・ただの環境音・映像が止まっている場面は入れません。映像が静かな {weakened} 個は弱めます）")
    choices = choose(picked, pdata, preset.get("groups", ["共通"]), skip)
    seed = int(cid[:8], 16)
    rng = random.Random(seed)  # 同じ映画・同じデータからは同じ台本
    rnd = Renderer(layout, rng)
    adjust = records.pattern_adjust()
    events: list[Event] = []
    judgments = []
    used: dict[str, int] = {}
    allowed = set(consult.get("enable_patterns") or []) if consult else set()
    allowed |= cond.enable
    if consult:
        log.info("変換", "相談記録から読み取った条件: " + (cond.summary() or "（読み取れた条件はありません）"))
    removed_by_cond = 0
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
        wgt = weights.get(id(sc), 1.0)
        if wgt != 1.0:  # 映像が静かな場面は弱める
            for e in evs:
                e.intensity = int(round(e.intensity * wgt))
            evs = [e for e in evs if e.intensity > 0]
        f = cond.factor(sc["kind"])
        if f != 1.0:  # 相談記録の条件で、この種類の場面の強さを変える（0 は消す）
            kept = []
            for e in evs:
                e.intensity = int(max(0, min(100, round(e.intensity * f))))
                if e.intensity > 0:
                    kept.append(e)
            removed_by_cond += len(evs) - len(kept)
            evs = kept
        events += evs
        j = {"scene": sc["id"], "start": sc["start"], "end": sc["end"], "kind": sc["kind"],
             "patterns": [p["id"] for p in ch.patterns] or [f"basic_{sc['kind']}"],
             "confidence": ch.confidence, "result": None, "source": sc.get("source", "音")}
        if f != 1.0:
            j["condition_factor"] = f  # 相談記録の条件で変えた強さの倍率
        if quiet_ids:
            j["detect_only"] = quiet_ids
            j["vibration"] = "なし（検出のみ。相談でこの映画に指定すると振動します）"
        # 映像で分かったこと（後から本人と Muse が当たり／外れを見直すため）
        for k in ("visual", "direction", "dir_vec", "dir_conf", "dir_object", "flash_level", "fire", "noise",
                  "thunder_delay"):
            if k in sc:
                j[k] = sc[k]
        judgments.append(j)
    # 台本に入れなかった場面も、判断の記録には残す（後から当たり／外れを見直せるように）
    picked_ids = {id(x) for x in picked}
    for sc in scenes:
        if id(sc) in picked_ids or sc.get("kind") == "quiet":
            continue
        j = {"scene": sc.get("id"), "start": sc["start"], "end": sc["end"], "kind": sc["kind"], "patterns": [],
             "confidence": None, "result": None, "source": sc.get("source", "音"), "level": sc.get("level"),
             "vibration": "なし（はっきりした出来事ではないので台本に入れない）"}
        for k in ("visual", "direction", "dir_vec", "dir_conf", "dir_object", "flash_level", "fire", "noise",
                  "thunder_delay"):
            if k in sc:
                j[k] = sc[k]
        judgments.append(j)
    judgments.sort(key=lambda x: (x["start"], str(x["kind"])))
    if preset.get("rules", {}).get("horror"):
        n0 = len(events)
        events = apply_horror(events, scenes, preset.get("horror_rules", {}))
        log.info("変換", f"ホラーの原則を適用（驚かし前の無振動・長く続く音を弱く）: {n0} → {len(events)} 件")
    events = [e for e in events if e.start < (pr.duration or 1e9)]
    # 振動の強さを全体に下げる（v1.6.6: 今までの半分）。0 になった物は消す
    k = float(rules["intensity_scale"])
    if k != 1.0:
        for e in events:
            e.intensity = int(max(0, min(100, round(e.intensity * k))))
        events = [e for e in events if e.intensity > 0]
    # 感じる振動を変えずに間引く（隠れているイベントを消し、同じ強さで続くイベントをまとめる）
    events, st = thinning.thin(events)
    log.info("変換", f"イベントを間引きました（感じる振動は変わりません）: {st['before']} → {st['after']} 件"
                    f"（隠れていた物 {st['hidden']}・続きをまとめた物 {st['merged']}）")
    prog(0.97, "台本を保存しています")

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
    if removed_by_cond:
        log.info("変換", f"相談記録の条件で消した振動: {removed_by_cond} 件")
    log.info("変換", f"完了: イベント {len(events)} 件 → {path}")
    prog(1.0, "完了")
    return script
