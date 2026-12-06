"""映画ファイル自体の音と映像のズレ: 解析の時に測り、台本を作る時に直す。"""
import json

import pytest

from cinemavibe import av_sync, datastore, generator
from cinemavibe.logbus import log
from cinemavibe.media.source import MediaSource


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("CINEMAVIBE_DATA", str(tmp_path / "data"))
    datastore.ensure_data_dir()


# ---------------------------------------------------------------- 測り方
def test_offset_is_the_agreed_difference_and_outliers_are_ignored():
    video = [3.0, 6.5, 10.0, 13.5, 17.0]
    audio = [t + 0.3 for t in video] + [10.5, 30.0]  # 10.0 の光は 10.3 と 10.5（雷のように遅れる音）の両方が近い
    r = av_sync.estimate(audio, video + [40.0])      # 40.0 の光には近い音が無い（比べない）
    assert r["applied"] and r["offset"] == pytest.approx(0.3, abs=0.01)
    assert r["pairs"] == 5 and r["agreed"] == 5


def test_small_offset_is_within_tolerance_and_not_applied():
    video = [1.0, 2.0, 3.0, 4.0]
    r = av_sync.estimate([t + 0.05 for t in video], video)
    assert r["measured"] == pytest.approx(0.05) and r["offset"] == 0.0 and not r["applied"]
    assert r["reason"] == "within_tolerance"


def test_nothing_to_compare_means_no_offset():
    for audio, video in (([], []), ([1.0, 2.0], []), ([], [1.0]), ([1.0], [5.0])):
        r = av_sync.estimate(audio, video)
        assert r["offset"] == 0.0 and r["measured"] is None and not r["applied"]
    # 揃わない（ばらばらの差）・数が足りない時も、ズレ無し
    assert av_sync.estimate([1.1, 2.5, 3.0], [1.0, 2.0, 3.0])["offset"] == 0.0
    assert av_sync.estimate([1.3, 2.3], [1.0, 2.0])["offset"] == 0.0


def test_shift_moves_only_audio_times():
    scenes = [{"kind": "low", "start": 3.25, "end": 4.0, "peaks": [3.25]},
              {"kind": "rain", "start": 5.0, "end": 9.0, "peaks": [], "time_base": "video"},
              {"kind": "thunder", "start": 10.0, "end": 12.25, "peaks": [10.0, 11.25], "thunder_delay": 1.25,
               "time_base": "mixed"}]
    out = av_sync.shift_scenes(scenes, 0.25)
    assert out[0]["start"] == 3.0 and out[0]["peaks"] == [3.0] and out[0]["end"] == 3.75
    assert out[1]["start"] == 5.0 and out[1]["end"] == 9.0  # 映像から見つけた場面はそのまま
    assert out[2]["start"] == 10.0 and out[2]["peaks"] == [10.0, 11.0] and out[2]["thunder_delay"] == 1.0
    assert scenes[0]["start"] == 3.25  # 元の場面は変えない
    assert av_sync.shift_scenes(scenes, 0.0) is scenes


# ---------------------------------------------------------------- 解析 → 台本
def test_measured_at_analysis_and_corrected_when_making_the_script(sync_late_sample):
    from make_sync_sample import EVENTS

    src = MediaSource.open(sync_late_sample)
    log.records.clear()
    res = generator.run_analysis(src)
    sync = res["summary"]["av_sync"]
    assert sync["applied"] and sync["offset"] == pytest.approx(0.25, abs=0.06)  # 音が 0.25 秒遅い
    rec = [x for x in log.records_text().splitlines() if x.startswith("av_sync:")]
    assert rec and "applied_offset=+0.2" in rec[0] and "result=applied" in rec[0]  # ログ欄に記録として出す
    # 解析では台本を作らない。保持した解析結果の場面は、まだ直していない（音の時刻）
    assert not generator.library_path(src).exists()
    assert min(abs(s["start"] - (EVENTS[0] + 0.25)) for s in res["scenes"]) < 0.06
    script = generator.generate(src, analysis_result=generator.load_analysis(src, 0))
    assert "shift_audio_events=-0.2" in log.records_text()
    starts = sorted(s["start"] for s in script.scenes)
    for t in EVENTS:  # 台本の場面は映像の時刻（閃光）に合う
        assert min(abs(x - t) for x in starts) < 0.06, t
    first = min(e.start for e in script.events)
    assert abs(first - EVENTS[0]) < 0.1
    saved = json.loads(generator.library_path(src).read_text(encoding="utf-8"))
    assert "scenes" in saved and "events" in saved  # 台本の形式・保存先は変わらない


def test_in_sync_file_is_left_alone(vision_sample):
    src = MediaSource.open(vision_sample)
    res = generator.run_analysis(src)
    assert res["summary"]["av_sync"]["offset"] == 0.0  # ズレていないファイルは直さない
    log.records.clear()
    generator.generate(src, analysis_result=res)
    assert "shift_audio_events" not in log.records_text()


def test_movie_without_comparable_events_is_made_as_before(sample):
    src = MediaSource.open(sample)
    res = generator.run_analysis(src)
    assert res["summary"]["av_sync"]["offset"] == 0.0
    s = generator.generate(src, analysis_result=res)  # エラーにしない
    assert s.events


def test_old_analysis_without_sync_is_analyzed_again(sample):
    src = MediaSource.open(sample)
    generator.run_analysis(src)
    p = generator.analysis_path(src.content_id())
    d = json.loads(p.read_text(encoding="utf-8"))
    d.pop("format")
    d["summary"].pop("av_sync")
    p.write_text(json.dumps(d), encoding="utf-8")
    assert generator.load_analysis(src, 0) is None  # 前の版の解析結果（ズレを測っていない）は使わない
