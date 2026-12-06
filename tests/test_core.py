import io
import json
import struct
import threading
import time

import numpy as np
import pytest

from cinemavibe import datastore, generator, records
from cinemavibe.devices import Layout
from cinemavibe.media import ffmpeg_util
from cinemavibe.media.source import MediaSource
from cinemavibe.media.subtitles import SubtitleTrack, decode_bytes, parse_srt
from cinemavibe.playback import Gains, MediaClock, Timeline
from cinemavibe.script_format import Event, Script, ScriptError


def gen(path, preset="general"):
    src = MediaSource.open(path)
    records.add_consultation(src.content_id(), src.file_name, "テスト", "", [], preset, "0")
    return generator.generate(src, preset_id=preset)


# ---------------------------------------------------------------- 配置
def test_layout_32_motors_and_limbs():
    lay = Layout.load()
    assert lay.counts() == {"vest": 32, "arm_l": 3, "arm_r": 3, "foot_l": 3, "foot_r": 3}
    assert len([m for m in lay.motors["vest"] if m.side == "front"]) == 16
    assert {m.device for m in lay.resolve(["両足"])} == {"foot_l", "foot_r"}
    assert all(m.side == "front" for m in lay.resolve(["胸"]))
    assert sorted(m.ble_slot for m in lay.motors["vest"]) == sorted(set(m.ble_slot for m in lay.motors["vest"]))


# ---------------------------------------------------------------- 台本作り
def test_generates_without_consultation(sample):
    """相談記録は必須ではない: 無くても音（と映像）の解析だけで台本を作る。"""
    src = MediaSource.open(sample)
    assert records.find_consultation(src.content_id(), src.file_name) is None
    s = generator.generate(src)
    assert s.events and generator.library_path(src).exists()
    assert s.preset == "general"


def test_genre_is_not_used(sample):
    """ジャンルは使わない: 前の版の相談記録にジャンルが残っていても、いつも汎用で作る。"""
    src = MediaSource.open(sample)
    records.add_consultation(src.content_id(), src.file_name, "", "ホラーとして", [], "horror", "0")
    assert generator.generate(MediaSource.open(sample)).preset == "general"


def test_explosion_back_gunshot_chest_rain_all(sample):
    s = gen(sample)
    lay = Layout.load()
    near = lambda t0, t1: [e for e in s.events if t0 <= e.start <= t1]  # noqa: E731
    boom = [e for e in near(2.9, 3.4) if e.device == "vest"]
    regions = {e.region for e in boom}
    assert regions & {"背中下部"} and "腹の下部" in regions
    assert not {"胸"} & {e.region for e in boom if e.start < 3.15}  # 爆発の瞬間に胸は震えない
    assert any(e.device in ("foot_l", "foot_r") for e in near(2.9, 3.4))  # 足（床衝撃）
    for t in (6.0, 6.5, 7.0):
        shot = [e for e in near(t - 0.05, t + 0.05) if e.device == "vest"]
        assert shot and all(lay.motors["vest"][e.motor].side == "front" and e.region == "胸" for e in shot)
    rain = [e for e in near(10.0, 18.0) if e.device == "vest"]
    assert rain and max(e.intensity for e in rain) <= 35
    assert len({e.motor for e in rain}) > 10
    # 同じ映画・同じデータからは同じ台本
    s2 = generator.generate(MediaSource.open(sample))
    assert [e.to_dict() for e in s.events] == [e.to_dict() for e in s2.events]
    # ライブラリに保存され、判断記録が残る
    assert generator.library_path(MediaSource.open(sample)).exists()
    assert datastore.load("decisions.json")["movies"]


def test_horror_leaves_silence_before_scare():
    from cinemavibe.generator import apply_horror

    evs = [Event("vest", 20, 8.0, 0.2, 10, "sustain"), Event("vest", 20, 9.2, 0.2, 60, "low"),
           Event("vest", 0, 10.0, 0.3, 100, "peak")]
    out = apply_horror(evs, [{"kind": "scare", "start": 10.0}], {"silence_before_scare_s": 1.5, "sustain_scale": 0.5})
    assert [e.start for e in out] == [8.0, 10.0]
    assert out[0].intensity == 5


def test_horror_preset_patterns():
    from cinemavibe.patterns import Renderer, choose
    import random

    pdata = datastore.load("patterns.json")
    preset = generator.load_preset("horror")
    quiet = {"id": 1, "kind": "quiet", "start": 0.0, "end": 20.0, "duration": 20.0, "peaks": [], "count": 1,
             "interval": 0, "cv": 0, "level": 0.0, "low_ratio": 0.0, "envelope": "flat", "sharp": 0}
    scare = dict(quiet, id=2, kind="scare", start=21.0, end=21.3, duration=0.3, peaks=[21.0], level=1.0, envelope="spike")
    ch = choose([quiet, scare], pdata, preset["groups"], set())
    assert ch[0].patterns[0]["id"] == "horror_presence"
    assert ch[1].patterns[0]["id"] == "horror_scare"
    r = Renderer(Layout.load(), random.Random(1))
    pres = r.render(ch[0].patterns[0]["steps"], quiet, "horror_presence")
    assert pres and all(e.region.startswith("背中") and e.intensity <= 12 for e in pres)
    assert max(e.start for e in pres) < 20.0 - 2.0  # 終わり際は無振動を残す
    sc = r.render(ch[1].patterns[0]["steps"], scare, "horror_scare")
    assert any(e.region == "胸" and e.intensity == 100 for e in sc)


def test_all_patterns_render():
    """パターン集の全パターンが組み立てられ、強さ 0〜100・正しいデバイスになる。"""
    import random

    from cinemavibe.patterns import Renderer

    pdata = datastore.load("patterns.json")
    r = Renderer(Layout.load(), random.Random(0))
    sc = {"id": 1, "kind": "peaks", "start": 10.0, "end": 14.0, "duration": 4.0, "peaks": [10.0, 10.5, 11.0, 12.0],
          "count": 4, "interval": 0.6, "cv": 0.1, "level": 0.7, "low_ratio": 0.5, "envelope": "rise", "sharp": 0.5}
    ids = set()
    for p in pdata["patterns"]:
        assert p["id"] not in ids
        ids.add(p["id"])
        for e in r.render(p["steps"], sc, p["id"]):
            e.validate(Layout.load().counts())
    for name in ("セーバーを腕で受ける", "銃の反動", "ブロック（攻撃を腕で防ぐ）", "雨（腕）", "爆風（腕）",
                 "足音を足裏で受ける", "爆発の床衝撃", "足元からの接近", "水たまり", "ノック", "ゆっくり近づく足音"):
        assert any(p["name"] == name for p in pdata["patterns"]), name
    groups = {p["group"] for p in pdata["patterns"]}
    assert {"ジュラシック・パーク", "エクソシスト", "ゾンビ", "腕", "足"} <= groups


# ---------------------------------------------------------------- 台本形式
def test_script_roundtrip_and_validation(tmp_path):
    s = Script(events=[Event("vest", 22, 1.5, 0.2, 80, "low", "背中下部"), Event("arm_l", 2, 2.0, 0.07, 90, "peak", "左腕")],
               movie={"file": "a.mp4", "duration": 10}, layout={"id": Layout.load().id, "motors": Layout.load().counts()})
    p = tmp_path / "a.json"
    s.save(p)
    d = json.loads(p.read_text(encoding="utf-8"))
    assert d["version"] == 2 and d["events"][0]["device"] == "vest" and d["events"][1]["device"] == "arm_l"
    s2 = Script.load(p, Layout.load())
    assert [(e.device, e.motor) for e in s2.events] == [("vest", 22), ("arm_l", 2)]
    with pytest.raises(ScriptError):
        Script.from_dict({"format": "cinemavibe-script", "version": 2, "layout": {"motors": {"vest": 32}},
                          "events": [{"device": "vest", "motor": 32, "start": 0, "duration": 1, "intensity": 50}]})
    with pytest.raises(ScriptError, match="新しい"):
        Script.from_dict({"format": "cinemavibe-script", "version": 99, "events": []})


def test_v1_script_converted_to_32():
    v1 = {"format": "cinemavibe-script", "version": 1, "source": {"file": "x.mp4", "duration": 5},
          "events": [{"motor": 0, "start": 1, "duration": 0.1, "intensity": 90, "type": "peak"},
                     {"motor": 39, "start": 2, "duration": 0.3, "intensity": 80, "type": "low"}]}
    s = Script.from_dict(v1)
    assert [(e.device, e.motor, e.region) for e in s.events] == [("vest", 0, "胸"), ("vest", 31, "背中下部")]


def test_data_file_error_shows_line(tmp_path):
    p = tmp_path / "bad.json"
    p.write_text('{\n "a": 1,\n "b": \n}', encoding="utf-8")
    with pytest.raises(datastore.DataFileError, match="4 行目"):
        datastore.load_json(p)


# ---------------------------------------------------------------- 再生
def test_sliders_and_missing_devices():
    s = Script(events=[Event("vest", 20, 1.0, 1.0, 80, "low"), Event("vest", 1, 1.0, 1.0, 80, "peak"),
                       Event("vest", 5, 1.0, 1.0, 20, "sustain"), Event("arm_l", 0, 1.0, 1.0, 70, "peak"),
                       Event("vest", 30, 1.0, 1.0, 40, "peak", if_missing=["foot_l", "foot_r"])],
               layout={"motors": {"vest": 32, "arm_l": 3}})
    tl = Timeline(s)
    f = tl.frame_at(1.0, Gains(), {"vest"})
    assert "arm_l" not in f  # 繋がっていない腕への指示は無視
    assert f["vest"][20] == pytest.approx(80) and f["vest"][1] == 80 and f["vest"][5] == 20
    assert f["vest"][30] == 40  # 足が無いので代用イベントが鳴る
    f = tl.frame_at(1.0, Gains(), {"vest", "foot_l"})
    assert f["vest"][30] == 0
    f = tl.frame_at(1.0, Gains(low=0.5, peak=0.0, master=1.0), {"vest", "arm_l"})
    assert f["vest"][20] == pytest.approx(40) and f["vest"][1] == 0 and f["arm_l"][0] == 0 and f["vest"][5] == 20
    assert tl.frame_at(1.0, Gains(master=2.0), {"vest"})["vest"][1] == 100


def test_clock_pause_and_seek():
    c = MediaClock()
    c.report(10.0, True, hard=True)
    time.sleep(0.05)
    playing, t = c.now()
    assert playing and 10.03 < t < 10.2
    c.report(10.2, False)
    assert c.now() == (False, 10.2)
    c.report(100.0, True, hard=True)
    assert abs(c.now()[1] - 100.0) < 0.05


# ---------------------------------------------------------------- 送信
def test_player_ws_message_positions():
    from cinemavibe.senders.player_ws import build_message

    lay = Layout.load()
    frames = {"vest": np.zeros(32), "arm_r": np.array([0, 50, 0]), "foot_l": np.array([30, 0, 0])}
    frames["vest"][17] = 100
    msg = build_message(frames, lay)
    pos = {s["Frame"]["Position"]: s["Frame"]["DotPoints"] for s in msg["Submit"]}
    assert pos["VestBack"] == [{"Index": 1, "Intensity": 100}]
    assert pos["ForearmR"] == [{"Index": 1, "Intensity": 50}]
    assert pos["FootL"] == [{"Index": 0, "Intensity": 30}]


def test_sdk_values_order():
    from cinemavibe.senders.sdk_python import SdkPythonSender

    s = SdkPythonSender.__new__(SdkPythonSender)
    s.layout = Layout.load()
    f = np.zeros(32)
    f[16] = 77
    vals = s._values("vest", f)
    assert len(vals) == 32 and vals[16] == 77


def test_ble_packing():
    from cinemavibe.senders.ble_direct import pack, to_slots

    lay = Layout.load()
    f = np.zeros(32)
    f[3] = 100  # 前面 0段3列 → スロット0（上位4bit）
    data = pack(to_slots(f, lay))
    assert len(data) == 20 and data[0] == 0xF0 and sum(data[1:]) == 0


def test_swift_device_names():
    from cinemavibe.senders.swift_bridge import device_of

    assert device_of({"type": "TactSuitPro", "name": "TactSuit Pro"}) == "vest"
    assert device_of({"type": "Tactosy2_L", "name": "TactSleeve L"}) == "arm_l"
    assert device_of({"type": "TactosyF_R", "name": "Tactosy for Feet R"}) == "foot_r"


def test_ws_sender_against_fake_player():
    import asyncio

    import websockets

    from cinemavibe.senders.player_ws import PlayerWebSocketSender

    got, ready, holder = [], threading.Event(), {}

    async def handler(ws):
        async for m in ws:
            got.append(json.loads(m))

    def serve():
        async def main():
            async with websockets.serve(handler, "127.0.0.1", 0) as srv:
                holder["port"] = srv.sockets[0].getsockname()[1]
                ready.set()
                await asyncio.sleep(3)
        asyncio.run(main())

    threading.Thread(target=serve, daemon=True).start()
    ready.wait(5)
    s = PlayerWebSocketSender(urls=[f"ws://127.0.0.1:{holder['port']}/v2/feedbacks"])
    s.connect()
    f = {"vest": np.zeros(32)}
    f["vest"][0] = 70
    s.send(f)
    s.stop_all()
    time.sleep(0.3)
    s.close()
    assert got[0]["Submit"][0]["Frame"]["DotPoints"][0] == {"Index": 0, "Intensity": 70}
    assert got[-1]["Submit"][0]["Type"] == "turnOffAll"


# ---------------------------------------------------------------- 映像形式
def test_detect_3d():
    pr = ffmpeg_util.ProbeResult(width=1920, height=1080, dar=16 / 9)
    assert ffmpeg_util.detect_3d("Movie.2010.HSBS.mkv", pr)[0] == "sbs"
    assert ffmpeg_util.detect_3d("Movie 3D Top-Bottom.mp4", pr)[0] == "tab"
    assert ffmpeg_util.detect_3d("Movie.mp4", pr)[0] == "2d"
    assert ffmpeg_util.detect_3d("x.mp4", ffmpeg_util.ProbeResult(width=3840, height=1080, dar=32 / 9))[0] == "sbs"
    assert ffmpeg_util.detect_3d("x.mkv", ffmpeg_util.ProbeResult(dar=1.78, stereo3d="left_right"))[0] == "sbs"


def test_parse_probe_tracks():
    text = """Input #0, matroska,webm, from 'a.mkv':
  Duration: 01:02:03.50, start: 0.000000, bitrate: 5000 kb/s
  Stream #0:0: Video: h264 (High), yuv420p(progressive), 1920x800 [SAR 1:1 DAR 12:5], 23.98 fps (default)
  Stream #0:1(eng): Audio: dts (DTS), 48000 Hz, 5.1(side), fltp, 1536 kb/s (default)
    Metadata:
      title           : English
  Stream #0:2(jpn): Audio: ac3, 48000 Hz, stereo, fltp, 192 kb/s
  Stream #0:3(jpn): Subtitle: subrip
  Stream #0:4(eng): Subtitle: hdmv_pgs_subtitle
"""
    pr = ffmpeg_util.parse_probe(text)
    assert pr.duration == pytest.approx(3723.5) and pr.width == 1920 and pr.dar == pytest.approx(2.4)
    a = pr.audio()
    assert [x.language for x in a] == ["eng", "jpn"] and a[0].default and a[0].title == "English"
    s = pr.subtitles()
    assert s[0].language == "jpn" and not s[0].bitmap and s[1].bitmap


def test_parse_probe_reads_only_the_input_not_the_null_output():
    """映画を調べる時は出力先を null にして呼ぶので、後ろの Output #0 の行は読まない。"""
    text = """Input #0, mov,mp4,m4a,3gp,3g2,mj2, from 'a.mp4':
  Duration: 00:00:20.00, start: 0.000000, bitrate: 918 kb/s
  Stream #0:0[0x1](und): Video: h264 (High), yuv420p(progressive), 640x360 [SAR 1:1 DAR 16:9], 30 fps (default)
  Stream #0:1[0x2](und): Audio: aac (LC), 48000 Hz, mono, fltp, 128 kb/s (default)
Stream mapping:
  Stream #0:0 -> #0:0 (copy)
  Stream #0:1 -> #0:1 (copy)
Output #0, null, to 'pipe:':
  Stream #0:0(und): Video: h264 (High), yuv420p(progressive), 640x360 [SAR 1:1 DAR 16:9], q=2-31, 30 fps (default)
  Stream #0:1(und): Audio: aac (LC), 48000 Hz, mono, fltp, 128 kb/s (default)
"""
    pr = ffmpeg_util.parse_probe(text)
    assert len(pr.streams) == 2 and len(pr.audio()) == 1 and pr.width == 640


def test_probe_calls_ffmpeg_with_an_output(sample):
    """出力先なしで呼ぶと「At least one output file must be specified」（exit code 1）になる。"""
    from cinemavibe.media.source import MediaSource

    proc = ffmpeg_util.run(MediaSource.open(sample), ffmpeg_util.PROBE_ARGS)
    _, err = ffmpeg_util.collect(proc, 60)
    assert proc.returncode == 0 and b"At least one output file" not in err
    pr = ffmpeg_util.probe(MediaSource.open(sample))
    assert len(pr.streams) == 2 and pr.duration > 0


def test_srt_cp932_and_lookup():
    raw = "1\r\n00:00:01,000 --> 00:00:02,500\r\n<i>こんにちは</i>\r\n\r\n2\r\n00:00:03,000 --> 00:00:04,000\r\n二行\r\n目\r\n".encode("cp932")
    cues = parse_srt(decode_bytes(raw))
    tr = SubtitleTrack(cues, "x")
    assert tr.text_at(1.5) == "こんにちは" and tr.text_at(3.5) == "二行\n目" and tr.text_at(2.7) == ""


def _make_dvd_iso(path, vob: bytes):
    import pycdlib

    iso = pycdlib.PyCdlib()
    iso.new(interchange_level=3, udf="2.60")
    iso.add_directory("/VIDEO_TS", udf_path="/VIDEO_TS")
    half = len(vob) // 2 // 2048 * 2048
    for name, b in (("VTS_01_1.VOB", vob[:half]), ("VTS_01_2.VOB", vob[half:]), ("VTS_02_1.VOB", vob[:4096])):
        iso.add_fp(io.BytesIO(b), len(b), f"/VIDEO_TS/{name};1", udf_path=f"/VIDEO_TS/{name}")
    iso.write(str(path))
    iso.close()


def test_iso_dvd_analysis(sample, tmp_path):
    import subprocess

    vob = tmp_path / "m.vob"
    subprocess.run([ffmpeg_util.find_ffmpeg(), "-loglevel", "error", "-y", "-i", sample, "-c:v", "mpeg2video",
                    "-c:a", "ac3", "-f", "vob", str(vob)], check=True)
    iso = tmp_path / "movie.iso"
    _make_dvd_iso(iso, vob.read_bytes())
    src = MediaSource.open(str(iso))
    assert src.title.id == "DVD タイトル 1" and len(src.iso.titles) == 2
    r = src.open_reader()
    assert r.read(4) == b"\x00\x00\x01\xba" and r.length == vob.stat().st_size
    r.close()
    pr = ffmpeg_util.probe(src)
    assert pr.audio() and 18 < pr.duration < 22
    s = gen(str(iso))
    assert any(e.region == "胸" and 5.8 < e.start < 6.3 for e in s.events)
    # ISO でも映像を解析できる（標準入力から流し込み）
    assert generator.load_summary(src.content_id())["video"] is True
    assert any(sc.get("visual") == "flash" and 2.8 < sc["start"] < 3.3 for sc in s.scenes)


def test_bluray_mpls_parse():
    from cinemavibe.media.iso import _parse_mpls

    item = b"00001" + b"M2TS" + b"\x00\x00" + b"\x00" + struct.pack(">II", 0, 45000 * 60) + b"\x00" * 10
    pl = struct.pack(">IHHH", 0, 0, 1, 0) + struct.pack(">H", len(item)) + item
    data = b"MPLS0200" + struct.pack(">I", 40) + b"\x00" * 28 + pl
    clips, dur = _parse_mpls(data)
    assert clips == ["00001"] and dur == pytest.approx(60.0)
