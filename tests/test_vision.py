"""映像解析: 音と映像の突き合わせ（雷・爆発の閃光・雨・斬撃の向き・接近・明かりのゆらぎ）と軌跡型パターン。"""
import numpy as np
import pytest

from cinemavibe import datastore, generator, vision
from cinemavibe.devices import Layout
from cinemavibe.media import ffmpeg_util, video_analysis
from cinemavibe.media.source import MediaSource


def gen(path, **kw):
    return generator.generate(MediaSource.open(path), **kw)


def scene(s, kind, t0, t1):
    hit = [sc for sc in s.scenes if sc["kind"] == kind and sc["end"] >= t0 and sc["start"] <= t1]
    assert hit, f"{kind} が {t0}〜{t1} 秒に見つかりません: {s.scenes}"
    return hit[0]


def test_events_found_and_vibrations_follow_the_picture(vision_sample):
    s = gen(vision_sample)
    lay = Layout.load()
    vest = {m.index: m for m in lay.motors["vest"]}
    ev = lambda pid: [e for e in s.events if e.pattern == pid]  # noqa: E731

    # 雷: 光（4.0 秒）で雷と分かるが、光そのものは鳴らさない。遅れて来る雷鳴（5.5 秒）だけ背中に
    th = scene(s, "thunder", 3.9, 4.2)
    assert abs(th["start"] - 4.0) < 0.2
    t = ev("thunder")
    assert not [e for e in s.events if 3.8 < e.start < 5.3]  # 稲光の瞬間〜雷鳴の前は何も鳴らない
    assert any(abs(e.start - 5.5) < 0.2 and e.type == "low" and e.region.startswith("背中") for e in t)

    # 爆発・閃光: 光と爆音が同時 → 背中から広がる衝撃（胸は震えない）
    ex = scene(s, "low", 8.9, 9.2)
    assert ex.get("visual") == "flash"
    boom = ev("explosion_flash")
    assert boom and all(abs(e.start - 9.0) < 0.5 for e in boom)
    assert "胸" not in {e.region for e in boom}

    # 雨: 音はかすかでも、画面に雨が映っている間ずっと弱く
    rain = scene(s, "rain", 12.0, 18.0)
    assert rain["start"] <= 12.6 and rain["end"] >= 17.4
    r = ev("rain_seen")
    assert r and max(e.intensity for e in r) <= 30 and min(e.start for e in r) < 13 and max(e.start for e in r) > 17

    # 斬撃: 画面で右上→左下 → 体の右肩から左腰へ、画面の動きに合わせて走る
    sl = scene(s, "peak", 20.4, 20.6)
    assert sl["direction"] == "右上→左下"
    slash = sorted((e for e in ev("traj_slash_rd") if e.device == "vest"), key=lambda e: e.start)
    assert slash and all(vest[e.motor].side == "front" for e in slash)
    first, last = slash[0], slash[-1]
    assert vest[first.motor].x > 0 and vest[first.motor].y < 0.5  # 右上から
    assert vest[last.motor].x < 0 and vest[last.motor].y > 0.5    # 左下へ
    assert 20.2 <= first.start <= 20.5 and last.start <= 20.6

    # 接近: 少しずつ強く
    ap = ev("approach_seen")
    scene(s, "approach", 23.5, 27.0)
    early = [e.intensity for e in ap if e.start < 25]
    late = [e.intensity for e in ap if e.start > 26]
    assert early and late and max(late) > max(early)

    # 明かりのゆらぎ: 検出のみ（場面は見つけるが、既定では振動なし）
    fl = scene(s, "flicker", 28.0, 33.0)
    assert not ev("candle_flicker")
    assert not [e for e in s.events if fl["start"] <= e.start <= fl["end"]]

    # 判断の記録に映像の判断も残る（後から当たり／外れを見直せる）
    j = datastore.load("decisions.json")["movies"][s.movie["content_id"]]["judgments"]
    kinds = {x["kind"] for x in j}
    assert {"thunder", "rain", "approach", "flicker"} <= kinds
    assert any(x.get("direction") == "右上→左下" for x in j)
    assert any(x.get("visual") == "flash" and x.get("source") == "音+映像" for x in j)
    fj = [x for x in j if x["kind"] == "flicker"]
    assert fj and fj[0]["patterns"] == ["candle_flicker"] and fj[0]["detect_only"] == ["candle_flicker"]
    assert "検出のみ" in fj[0]["vibration"]

    # 相談の材料: 検出数のまとめ
    sm = generator.load_summary(s.movie["content_id"])
    assert sm["video"] and sm["thunder"] == 1 and sm["rain"] == 1 and sm["flash_explosion"] == 1
    assert "雨の場面 1 箇所" in vision.summary_text(sm) and "雷らしき場面 1 箇所" in vision.summary_text(sm)


def test_video_is_always_analysed(vision_sample):
    """映像は常に解析する（前の版で「映像も解析する」を切った設定が残っていても）。"""
    video_analysis.set_enabled(False)
    s = gen(vision_sample)
    kinds = {sc["kind"] for sc in s.scenes}
    assert kinds & {"thunder", "rain"}
    assert generator.load_summary(s.movie["content_id"])["video"] is True


def test_preview_without_consultation(vision_sample):
    src = MediaSource.open(vision_sample)
    sm = generator.preview(src)
    assert sm["video"] and sm["rain"] == 1
    assert not generator.library_path(src).exists()  # 下見では台本は作らない
    s = generator.generate(src)  # 相談記録が無くても、下見の後にそのまま台本を作れる
    assert s.events and generator.library_path(src).exists()


def _small_pieces(piece_s=3.0, workers=2):
    d = datastore.load("settings.json")
    d.setdefault("video_analysis", {}).update(piece_s=piece_s, workers=workers)
    datastore.save("settings.json", d)


def test_resume_after_interrupt(vision_sample):
    """区間に分けて読む途中で止めても、済んだ区間は残り、続きから読んだ結果は最初から読んだ時と同じ。"""
    _small_pieces(workers=1)
    src = MediaSource.open(vision_sample)
    pr = ffmpeg_util.probe(src)
    atoms = generator.audio_atoms(src, pr, 0, lambda f, m: None, None)
    seen = {"f": 0.0}

    with pytest.raises(video_analysis.VideoCancelled):
        video_analysis.analyze_video(src, pr.duration, atoms, progress=lambda f, m: seen.update(f=f),
                                     should_cancel=lambda: seen["f"] > 0.4)
    cfg = video_analysis.settings()
    wins = video_analysis.event_windows(atoms, cfg["event_window_s"], cfg["before_low_s"])
    rows, done, complete = video_analysis.load_cached(video_analysis._cache_path(src.content_id(), cfg, "2d", wins))
    assert rows and 5 < done < pr.duration - 1 and not complete
    resumed = video_analysis.analyze_video(src, pr.duration, atoms)
    for p in datastore.data_dir().glob("cache/*video*"):
        p.unlink()
    fresh = video_analysis.analyze_video(src, pr.duration, atoms)
    assert len(resumed) == len(fresh)
    assert np.array_equal(resumed, fresh)


def test_pieces_give_the_same_frames_as_one_stream(vision_sample):
    """映画を区間に分けて並べて読んでも、1 本で通して読んだ時と同じ時刻のコマ・同じ値になる（検出の質は同じ）。"""
    src = MediaSource.open(vision_sample)
    pr = ffmpeg_util.probe(src)
    atoms = generator.audio_atoms(src, pr, 0, lambda f, m: None, None)
    cfg = video_analysis.settings()
    one = video_analysis._analyze_stream(src, pr.duration, atoms, "2d", None, None, dict(cfg, hwaccel=False))
    for p in datastore.data_dir().glob("cache/*video*"):
        p.unlink()
    split = video_analysis._analyze_pieces(src, pr.duration, atoms, "2d", None, None, dict(cfg, piece_s=3.0, workers=4))
    assert len(video_analysis.pieces(pr.duration, 3.0)) >= 6
    assert np.array_equal(one, split)


def test_screen_direction_maps_to_body():
    lay = Layout.load()
    front = [m for m in lay.motors["vest"] if m.side == "front"]
    for vec, first_xy, last_xy in (((-1, 1), (1, 0), (-1, 1)), ((1, 1), (-1, 0), (1, 1)),
                                   ((1, 0), (-1, None), (1, None)), ((0, 1), (None, 0), (None, 1))):
        g = lay.order(front, "screen", vec=vec)
        for m in g[0]:
            assert (first_xy[0] is None or m.x == first_xy[0]) and (first_xy[1] is None or m.y == first_xy[1])
        for m in g[-1]:
            assert (last_xy[0] is None or m.x == last_xy[0]) and (last_xy[1] is None or m.y == last_xy[1])
    assert vision.dir_name(-0.7, 0.7) == "右上→左下" and vision.dir_name(1, 0) == "左→右"


def test_match_uses_visual_features():
    from cinemavibe.patterns import match

    p = {"match": {"kind": "low", "visual": "flash", "flash_level_min": 0.2, "dir_object_min": 1}}
    sc = {"kind": "low", "visual": "flash", "flash_level": 0.3, "dir_object": 1.0, "envelope": "spike"}
    assert match(p, sc)[0]
    assert not match(p, dict(sc, visual=None))[0]
    assert not match(p, dict(sc, flash_level=0.1))[0]
    assert not match({"match": {"direction": "右上→左下"}}, {"kind": "peak", "envelope": "spike"})[0]
    assert match({"match": {"direction": "any"}}, {"kind": "peak", "direction": "上→下", "envelope": "spike"})[0]


def test_detect_only_vibrates_only_when_the_consultation_says_so(vision_sample):
    from cinemavibe import records
    src = MediaSource.open(vision_sample)
    cid = src.content_id()
    pv = datastore.load("patterns.json")["patterns_version"]
    # 相談記録が無い → 検出のみは振動なし（解析だけで作る）
    s = generator.generate(src)
    assert not [e for e in s.events if e.pattern == "candle_flicker"]
    # 相談はしたが、ゆらぎを振動させるとは決めていない → 振動なし
    records.add_consultation(cid, src.file_name, "", "", [], "general", pv)
    s = generator.generate(src)
    assert not [e for e in s.events if e.pattern == "candle_flicker"]
    # 相談でこの映画に指定 → この映画だけ、ごく弱く、終わりは無振動
    records.add_consultation(cid, src.file_name, "", "ろうそくの場面は胸でかすかに", [], "general", pv,
                             enable_patterns=["candle_flicker"])
    s = generator.generate(MediaSource.open(vision_sample))
    fl = scene(s, "flicker", 28.0, 33.0)
    c = [e for e in s.events if e.pattern == "candle_flicker"]
    assert c and max(e.intensity for e in c) <= 12 and max(e.start for e in c) <= fl["end"] - 1.4
    assert "candle_flicker" in records.export_text(records.consultation_records(True))


def test_principles_are_in_the_pattern_collection_and_export():
    from cinemavibe import records
    pdata = datastore.load("patterns.json")
    text = "光そのものは鳴らさない。雰囲気のための振動（気配・冷気・鼓動・きしみ等、体に届く物）は積極的に使う。強い出来事の振動は、この雰囲気の層との落差で生きる。"
    assert text in pdata["principles"]
    assert text in records.export_text([])
    ids = {p["id"] for p in records.detect_only_patterns(pdata)}
    assert {"candle_flicker", "flash_light"} <= ids
    # 光だけに鳴る振動は既定で残っていない（稲光の胸・基本の振り分けの光）
    th = next(p for p in pdata["patterns"] if p["id"] == "thunder")
    assert all(st.get("at_peak") != 0 for st in th["steps"])
    assert pdata["fallback"]["flash"] == [] and pdata["fallback"]["flicker"] == []
    assert all(st.get("at_peak") != 0 for st in pdata["fallback"]["thunder"])


def _stalling_run(real_run):
    """「-hwaccel」付きの時だけ、絵を 1 枚も出さずに止まる ffmpeg の代わり（ハードウェアの読み解きが固まった状態）。"""
    import subprocess

    def run(source, out_args, pre_args=None, **kw):
        if pre_args and "-hwaccel" in pre_args:
            p = subprocess.Popen(["sleep", "300"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            p.cmdline = ["sleep"]
            return p
        return real_run(source, out_args, pre_args=pre_args, **kw)
    return run


def test_stalled_ffmpeg_is_stopped_and_read_again(vision_sample, monkeypatch):
    """ffmpeg が絵を出さずに止まっても待ち続けない: 見張りが止めて、ソフトの読み解きで読み直す（結果は同じ）。"""
    import sys
    import time

    src = MediaSource.open(vision_sample)
    pr = ffmpeg_util.probe(src)
    atoms = generator.audio_atoms(src, pr, 0, lambda f, m: None, None)
    cfg = dict(video_analysis.settings(), piece_s=8.0, workers=3, hwaccel=False)
    ref = video_analysis._analyze_pieces(src, pr.duration, atoms, "2d", None, None, cfg)
    for p in datastore.data_dir().glob("cache/*video*"):
        p.unlink()
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(video_analysis, "STALL_S", 1.0)
    monkeypatch.setattr(ffmpeg_util, "run", _stalling_run(ffmpeg_util.run))
    t0 = time.monotonic()
    got = video_analysis._analyze_pieces(src, pr.duration, atoms, "2d", None, None, dict(cfg, hwaccel=True))
    assert time.monotonic() - t0 < 30
    assert np.array_equal(got, ref)


def test_cancel_stops_a_stalled_ffmpeg_at_once(vision_sample, monkeypatch):
    import sys
    import time

    src = MediaSource.open(vision_sample)
    pr = ffmpeg_util.probe(src)
    atoms = generator.audio_atoms(src, pr, 0, lambda f, m: None, None)
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(ffmpeg_util, "run", _stalling_run(ffmpeg_util.run))
    cfg = dict(video_analysis.settings(), piece_s=8.0, workers=3, hwaccel=True)
    t0 = time.monotonic()
    with pytest.raises(video_analysis.VideoCancelled):
        video_analysis._analyze_pieces(src, pr.duration, atoms, "2d", None,
                                       lambda: time.monotonic() - t0 > 1.0, cfg)
    assert time.monotonic() - t0 < 5  # 止まった ffmpeg を待たずに、すぐ中断できる
