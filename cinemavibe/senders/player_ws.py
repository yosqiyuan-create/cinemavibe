"""予備ルート: bHaptics Player の旧方式ローカル WebSocket（ws://127.0.0.1:15881/v2/feedbacks）。

appId / apiKey 不要。Windows の bHaptics Player が受け付けます。
ベストは VestFront / VestBack（各 20 点）、腕は ForearmL / ForearmR、足は FootL / FootR の点番号で送ります。
32 個ベストの点番号への対応は配置データ（layout.json の sdk.position / sdk.dot）で差し替えられます。
"""
from __future__ import annotations

import json
import threading

import numpy as np

from ..devices import Layout
from .base import Sender

DEFAULT_URLS = [
    "ws://127.0.0.1:15881/v2/feedbacks?app_id=com.cinemavibe.app&app_name=CinemaVibe",
    "ws://127.0.0.1:15881/v2/feedbacks",
]
FRAME_MS = 100
TURN_OFF = {"Register": [], "Submit": [{"Type": "turnOffAll", "Key": ""}]}


def build_message(frames: dict, layout: Layout, duration_ms: int = FRAME_MS) -> dict:
    """{デバイス: 強さ} → Player 用メッセージ。同じ Key で毎回上書きするので途切れない。"""
    dots: dict[str, list] = {}
    for dev, f in frames.items():
        for m in layout.motors.get(dev, []):
            pos = m.sdk.get("position")
            if not pos or m.index >= len(f):
                continue
            lst = dots.setdefault(pos, [])
            v = int(round(float(f[m.index])))
            if v > 0:
                lst.append({"Index": int(m.sdk.get("dot", m.index)), "Intensity": v})
    submits = [{"Type": "frame", "Key": f"cinemavibe_{pos}",
                "Frame": {"Position": pos, "PathPoints": [], "DotPoints": d, "DurationMillis": duration_ms}}
               for pos, d in dots.items()]
    return {"Register": [], "Submit": submits}


class PlayerWebSocketSender(Sender):
    name = "bHaptics Player 旧WebSocket（予備）"
    tick_s = 0.025

    def __init__(self, urls=None, **_):
        self.urls = list(urls or DEFAULT_URLS)
        self.ws = None
        self.url = None
        self._lock = threading.Lock()
        self.layout = Layout.load()

    @property
    def is_connected(self) -> bool:
        return self.ws is not None

    def present_devices(self) -> set:
        # 旧方式では接続中のデバイスを問い合わせられないため、配置データ上の全デバイスへ送る（無い物は Player が無視）
        return set(self.layout.motors)

    def connect(self) -> str:
        import websocket  # websocket-client

        errors = []
        for url in self.urls:
            try:
                ws = websocket.create_connection(url, timeout=3)
                ws.settimeout(1)
                self.ws, self.url = ws, url
                self._start_reader()
                return f"bHaptics Player（旧WebSocket）に接続しました（{url.split('?')[0]}）"
            except Exception as ex:  # noqa: BLE001
                errors.append(f"{url}\n  → {type(ex).__name__}: {ex}")
        raise ConnectionError(
            "bHaptics Player に接続できませんでした（旧WebSocket）。\n"
            "・bHaptics Player が起動しているか確認してください。\n"
            "・Player の画面で TactSuit が接続済みか確認してください。\n"
            "・ポート 15881 がファイアウォール等で塞がれていないか確認してください。\n\n"
            "試した接続先:\n" + "\n".join(errors))

    def _start_reader(self):
        ws = self.ws

        def run():
            while self.ws is ws:
                try:
                    ws.recv()
                except Exception as ex:  # noqa: BLE001
                    if type(ex).__name__ == "WebSocketTimeoutException":
                        continue
                    break

        threading.Thread(target=run, name="player-ws-reader", daemon=True).start()

    def _send_json(self, msg: dict):
        with self._lock:
            ws = self.ws
            if ws is None:
                return
            try:
                ws.send(json.dumps(msg))
            except Exception:
                self.ws = None
                raise ConnectionError("bHaptics Player との接続が切れました。もう一度「接続」を押してください。")

    def send(self, frames) -> None:
        self._send_json(build_message(frames, self.layout))

    def stop_all(self) -> None:
        if self.ws is not None:
            try:
                zero = {d: np.zeros(len(ms)) for d, ms in self.layout.motors.items()}
                self._send_json(build_message(zero, self.layout, 1))
                self._send_json(TURN_OFF)
            except Exception:
                pass

    def close(self) -> None:
        with self._lock:
            ws, self.ws = self.ws, None
        if ws is not None:
            try:
                ws.close()
            except Exception:
                pass
