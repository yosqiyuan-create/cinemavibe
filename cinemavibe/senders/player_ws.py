"""Windows 本命ルート: bHaptics Player の公式ローカル受け口（WebSocket）へ送る。

bHaptics Player はパソコン内 (127.0.0.1:15881) で WebSocket を待ち受けています。
公式 JavaScript SDK (tact-js) などと同じ「frame（ドット指定）」形式のメッセージを送ります。
Player が TactSuit との Bluetooth 接続を受け持つので、こちらは Player が起動していて
スーツが Player に接続済みであれば動きます。外部へは一切通信しません。
"""
from __future__ import annotations

import json
import threading

import numpy as np

from .base import Sender

DEFAULT_URLS = [
    "ws://127.0.0.1:15881/v2/feedbacks?app_id=com.cinemavibe.app&app_name=CinemaVibe",
    "ws://127.0.0.1:15881/v2/feedbacks",
]
FRAME_MS = 100  # 1回の指示の持続時間。毎回同じ Key で上書きするので途切れない


def build_frame_message(frame: np.ndarray, duration_ms: int = FRAME_MS) -> dict:
    """40 モーター分の強さ → Player 用メッセージ。0〜19 は VestFront、20〜39 は VestBack。"""
    submits = []
    for pos, key, rng in (("VestFront", "cinemavibe_front", range(0, 20)),
                          ("VestBack", "cinemavibe_back", range(20, 40))):
        dots = [
            {"Index": m - rng.start, "Intensity": int(round(float(frame[m])))}
            for m in rng
            if frame[m] >= 0.5
        ]
        submits.append({
            "Type": "frame",
            "Key": key,
            "Frame": {
                "Position": pos,
                "PathPoints": [],
                "DotPoints": dots,
                "DurationMillis": duration_ms,
            },
        })
    return {"Register": [], "Submit": submits}


TURN_OFF = {"Register": [], "Submit": [{"Type": "turnOffAll", "Key": ""}]}


class PlayerWebSocketSender(Sender):
    name = "bHaptics Player"
    tick_s = 0.025

    def __init__(self, urls=None):
        self.urls = list(urls or DEFAULT_URLS)
        self.ws = None
        self.url = None
        self._lock = threading.Lock()
        self._last = None

    @property
    def is_connected(self) -> bool:
        return self.ws is not None

    def connect(self) -> str:
        import websocket  # websocket-client

        errors = []
        for url in self.urls:
            try:
                ws = websocket.create_connection(url, timeout=3)
                ws.settimeout(1)
                self.ws, self.url = ws, url
                self._start_reader()
                return f"bHaptics Player に接続しました（{url.split('?')[0]}）"
            except Exception as ex:  # noqa: BLE001
                errors.append(f"{url}\n  → {type(ex).__name__}: {ex}")
        raise ConnectionError(
            "bHaptics Player に接続できませんでした。\n"
            "・bHaptics Player が起動しているか確認してください。\n"
            "・Player の画面で TactSuit が接続済み（緑）になっているか確認してください。\n"
            "・Player の WebSocket ポート 15881 がファイアウォール等で塞がれていないか確認してください。\n\n"
            "試した接続先:\n" + "\n".join(errors)
        )

    def _start_reader(self):
        # Player からの状態通知を読み捨てる（溜まると詰まるため）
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

    def send(self, frame: np.ndarray) -> None:
        self._send_json(build_frame_message(frame))
        self._last = frame

    def stop_all(self) -> None:
        if self.ws is not None:
            try:
                self._send_json(build_frame_message(np.zeros(40), 1))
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
