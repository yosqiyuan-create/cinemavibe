"""映像解析: 音と映像の突き合わせ（雷・爆発の閃光・雨・斬撃の向き・接近・明かりのゆらぎ）と軌跡型パターン。"""
import numpy as np
import pytest

from cinemavibe import datastore, generator, vision
from cinemavibe.devices import Layout
from cinemavibe.media import ffmpeg_util, video_analysis
from cinemavibe.media.source import MediaSource


def gen(path, **kw):
    return generator.generate(MediaSource.open(path), require_consultation=False, **kw)


def scene(s, kind, t0, t1):
    hit = [sc for sc in s.scenes if sc["kind"] == kind and sc["end"] >= t0 and sc["start"] <= t1]
    assert hit, f"{kind} が {t0}〜{t1} 秒に見つかりません: {s.scenes}"
    return hit[0]


def test_events_found_and_vibrations_follow_the_picture(vision_sample):
    s = gen(vision_sample)
    lay = Layout.load()
    vest = {m.index: m for m in lay.motors["vest"]}
    ev = lambda pid: [e for e in s.events if e.pattern == pid]  # noqa: E731

    # 雷: 光の瞬間（4.0 秒）と、遅れて来る音（5.5 秒）の両方
    th = scene(s, "thunder", 3.9, 4.2)
    assert abs(th["start"] - 4.0) < 0.2
    t = ev("thunder")
    assert any(abs(e.start - 4.0) < 0.2 and e.type == "peak" for e in t)
    assert any(abs(e.start - 5.5) < 0.2 and e.type == "low" and e.region.startswith("背中") for e in t)
    assert not [e for e in t if 4.3 < e.start < 5.3]  # 光と音の間は何もしない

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

    # 明かりのゆらぎ: ごく弱く、終わりは無振動
    fl = scene(s, "flicker", 28.0, 33.0)
    c = ev("candle_flicker")
    assert c and max(e.intensity for e in c) <= 12 and max(e.start for e in c) <= fl["end"] - 1.4

    # 判断の記録に映像の判断も残る（後から当たり／外れを見直せる）
    j = datastore.load("decisions.json")["movies"][s.movie["content_id"]]["judgments"]
    kinds = {x["kind"] for x in j}
    assert {"thunder", "rain", "approach", "flicker"} <= kinds
    assert any(x.get("direction") == "右上→左下" for x in j)
    assert any(x.get("visual") == "flash" and x.get("source") == "音+映像" for x in j)

    # 相談の材料: 検出数のまとめ
    sm = generator.load_summary(s.movie["content_id"])
    assert sm["video"] and sm["thunder"] == 1 and sm["rain"] == 1 and sm["flash_explosion"] == 1
    assert "雨の場面 1 箇所" in vision.summary_text(sm) and "雷らしき場面 1 箇所" in vision.summary_text(sm)


def test_video_analysis_can_be_switched_off(vision_sample):
    video_analysis.set_enabled(False)
    s = gen(vision_sample)
    kinds = {sc["kind"] for sc in s.scenes}
    assert not kinds & {"thunder", "rain", "approach", "flicker", "flash"}
    assert not any(sc.get("direction") for sc in s.scenes)
    assert generator.load_summary(s.movie["content_id"])["video"] is False


def test_preview_without_consultation(vision_sample):
    src = MediaSource.open(vision_sample)
    sm = generator.preview(src)
    assert sm["video"] and sm["rain"] == 1
    assert not generator.library_path(src).exists()  # 下見では台本は作らない
    with pytest.raises(generator.NotConsulted):
        generator.generate(src)


def test_resume_after_interrupt(vision_sample):
    src = MediaSource.open(vision_sample)
    pr = ffmpeg_util.probe(src)
    atoms = generator.audio_atoms(src, pr, 0, lambda f, m: None, None)
    calls = {"n": 0}

    def cancel_midway():
        calls["n"] += 1
        return calls["n"] == 220

    with pytest.raises(video_analysis.VideoCancelled):
        video_analysis.analyze_video(src, pr.duration, atoms, should_cancel=cancel_midway)
    cfg = video_analysis.settings()
    wins = video_analysis.event_windows(atoms, cfg["event_window_s"], cfg["before_low_s"])
    rows, done, complete = video_analysis.load_cached(video_analysis._cache_path(src.content_id(), cfg, "2d", wins))
    assert rows and 5 < done < pr.duration - 1 and not complete
    resumed = video_analysis.analyze_video(src, pr.duration, atoms)
    for p in datastore.data_dir().glob("cache/*video*"):
        p.unlink()
    fresh = video_analysis.analyze_video(src, pr.duration, atoms)
    assert len(resumed) == len(fresh)
    assert np.allclose(resumed[:, 0], fresh[:, 0])
    assert np.allclose(resumed[:, 1:], fresh[:, 1:], atol=0.02)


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
