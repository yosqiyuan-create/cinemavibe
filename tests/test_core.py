import json
import os
import sys
import threading
import time

import numpy as np
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from cinemavibe import layout  # noqa: E402
from cinemavibe.analysis import analyze_file  # noqa: E402
from cinemavibe.playback import Gains, MediaClock, Timeline  # noqa: E402
from cinemavibe.script_format import Event, Script  # noqa: E402
from cinemavibe.senders.ble_direct import MOTOR_TO_SLOT, pack, to_slots  # noqa: E402
from cinemavibe.senders.player_ws import PlayerWebSocketSender, build_frame_message  # noqa: E402

HERE = os.path.dirname(__file__)


@pytest.fixture(scope="session")
def sample(tmp_path_factory):
    from make_sample import main

    out = str(tmp_path_factory.mktemp("m") / "sample.mp4")
    main(out)
    return out


def test_analysis_routes_sounds_to_body(sample):
    s = analyze_file(sample)
    lows = [e for e in s.events if e.type == "low"]
    peaks = [e for e in s.events if e.type == "peak"]
    sus = [e for e in s.events if e.type == "sustain"]
    # 爆発(3.0s) → 低音、背中・腹下部のみ
    assert lows and all(2.9 <= e.start <= 3.6 for e in lows)
    assert {e.motor for e in lows} == set(layout.ZONE_LOW)
    assert any(m >= 20 for m in {e.motor for e in lows})
    # 銃声(6.0/6.5/7.0s) → ピーク、胸のみ
    starts = sorted({round(e.start, 2) for e in peaks})
    assert len(starts) == 3 and all(abs(a - b) < 0.05 for a, b in zip(starts, [6.0, 6.5, 7.0]))
    assert {e.motor for e in peaks} == set(layout.ZONE_PEAK)
    # 雨(10〜18s) → 全体・弱く
    assert sus and all(10.0 <= e.start < 18.0 for e in sus)
    assert {e.motor for e in sus} == set(range(40))
    assert max(e.intensity for e in sus) <= 35


def test_script_roundtrip(tmp_path):
    s = Script(events=[Event(22, 1.5, 0.2, 80, "low"), Event(0, 2.0, 0.07, 90, "peak")],
               source_file="a.mp4", duration=10)
    p = tmp_path / "a.cinemavibe.json"
    s.save(p)
    d = json.loads(p.read_text(encoding="utf-8"))
    assert d["format"] == "cinemavibe-script" and d["events"][0] == {
        "motor": 22, "start": 1.5, "duration": 0.2, "intensity": 80, "type": "low"}
    s2 = Script.load(p)
    assert [(e.motor, e.type) for e in s2.events] == [(22, "low"), (0, "peak")]


def test_script_rejects_bad_motor():
    with pytest.raises(ValueError):
        Script.from_dict({"format": "cinemavibe-script", "version": 1,
                          "events": [{"motor": 40, "start": 0, "duration": 1, "intensity": 50}]})


def test_sliders_scale_without_rebuilding_script():
    s = Script(events=[Event(30, 1.0, 1.0, 80, "low"), Event(1, 1.0, 1.0, 80, "peak"),
                       Event(5, 1.0, 1.0, 20, "sustain")])
    tl = Timeline(s)
    f = tl.frame_at(1.0, Gains())
    assert f[30] == pytest.approx(80) and f[1] == 80 and f[5] == 20
    f = tl.frame_at(1.0, Gains(low=0.5, peak=1.0, master=1.0))
    assert f[30] == pytest.approx(40) and f[1] == 80
    f = tl.frame_at(1.0, Gains(low=1.0, peak=0.0, master=0.5))
    assert f[1] == 0 and f[5] == 10
    assert not tl.frame_at(2.5, Gains()).any()
    assert tl.frame_at(1.0, Gains(master=2.0))[1] == 100  # 上限 100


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


def test_player_message_layout():
    f = np.zeros(40)
    f[0] = 50
    f[25] = 100
    msg = build_frame_message(f)
    front, back = msg["Submit"]
    assert front["Frame"]["Position"] == "VestFront" and front["Frame"]["DotPoints"] == [{"Index": 0, "Intensity": 50}]
    assert back["Frame"]["Position"] == "VestBack" and back["Frame"]["DotPoints"] == [{"Index": 5, "Intensity": 100}]


def test_ble_packing():
    assert sorted(MOTOR_TO_SLOT) == list(range(40))
    f = np.zeros(40)
    f[3] = 100  # 前面ドット3 → スロット0（上位4bit）
    data = pack(to_slots(f))
    assert len(data) == 20 and data[0] == 0xF0 and sum(data[1:]) == 0
    assert pack(to_slots(np.zeros(40))) == bytes(20)


def test_player_sender_against_fake_player():
    import asyncio

    import websockets

    got = []
    ready = threading.Event()
    holder = {}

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
    f = np.zeros(40)
    f[layout.ZONE_PEAK] = 70
    s.send(f)
    s.stop_all()
    time.sleep(0.3)
    s.close()
    assert got[0]["Submit"][0]["Frame"]["DotPoints"][0] == {"Index": 0, "Intensity": 70}
    assert got[-1]["Submit"][0]["Type"] == "turnOffAll"
