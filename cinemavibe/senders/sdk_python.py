"""公式ルート: bHaptics 公式 Python SDK（bhaptics-python）→ 同じパソコンの bHaptics Player → スーツ。

Windows・Mac どちらの bHaptics Player でも使えます（Player が Bluetooth 接続を受け持つ）。
appId / apiKey は developer.bhaptics.com で作った値をデータフォルダの settings.json に入れます
（リポジトリには入れません）。
"""
from __future__ import annotations

import asyncio
import threading
import time

import numpy as np

from ..devices import SDK_TYPES, Layout
from .base import Sender


class SdkPythonSender(Sender):
    name = "bHaptics 公式 SDK（Player 経由）"
    tick_s = 0.025

    def __init__(self, app_id: str = "", api_key: str = "", frame_ms: int = 60, **_):
        self.app_id, self.api_key, self.frame_ms = app_id, api_key, int(frame_ms)
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, name="bhaptics-sdk", daemon=True).start()
        self.b = None
        self._ok = False
        self._present: set = set()
        self._checked = 0.0
        self._pending = {}
        self.layout = Layout.load()

    def _run(self, coro_or_val, timeout=10):
        async def wrap():
            r = coro_or_val
            if asyncio.isfuture(r) or asyncio.iscoroutine(r):
                r = await r
            return r
        return asyncio.run_coroutine_threadsafe(wrap(), self.loop).result(timeout)

    @property
    def is_connected(self) -> bool:
        return self._ok

    def connect(self) -> str:
        try:
            import bhaptics_python as b
        except ImportError as ex:
            raise RuntimeError("公式 SDK（bhaptics-python）が入っていません。`pip install bhaptics-python` で入れてください。") from ex
        self.b = b
        running = self._run(self._call("is_bhaptics_player_running"))
        if running is False:
            try:
                self._run(self._call("run_bhaptics_player", True))
                time.sleep(3)
            except Exception:
                pass
        ok = self._run(self._call("registry_and_initialize", self.app_id, self.api_key, ""), timeout=20)
        if not ok:
            raise ConnectionError(
                "bHaptics Player に接続できませんでした（公式 SDK）。\n"
                "・bHaptics Player が起動しているか確認してください。\n"
                "・Player の画面でスーツが接続済みか確認してください。\n"
                "・データフォルダの settings.json に appId / apiKey（developer.bhaptics.com で作成）を入れると"
                "繋がる場合があります。\n"
                f"Player 起動確認の結果: {running}")
        self._ok = True
        self._refresh(force=True)

        def poll():  # 繋がっているデバイスを数秒ごとに確認（送信ループを止めないよう別スレッド）
            while self._ok:
                time.sleep(3)
                try:
                    self._refresh(force=True)
                except Exception:
                    pass
        threading.Thread(target=poll, name="bhaptics-poll", daemon=True).start()
        names = "、".join(sorted(self._present)) or "（デバイス未検出）"
        return f"bHaptics Player に公式 SDK で接続しました。繋がっているデバイス: {names}"

    async def _call(self, name, *args):
        r = getattr(self.b, name)(*args)
        if asyncio.isfuture(r) or asyncio.iscoroutine(r):
            r = await r
        return r

    def _refresh(self, force=False):
        now = time.monotonic()
        if not force and now - self._checked < 3.0:
            return
        self._checked = now
        found = set()
        for dev, pos in SDK_TYPES.items():
            try:
                if self._run(self._call("is_bhaptics_device_connected", pos), timeout=3):
                    found.add(dev)
            except Exception:
                pass
        self._present = found or {"vest"}
        self._suit = bool(found)

    def suit_connected(self) -> bool | None:
        return getattr(self, "_suit", None)

    def present_devices(self) -> set:
        return set(self._present)

    def _values(self, dev: str, frame: np.ndarray) -> list[int]:
        ms = self.layout.motors.get(dev, [])
        n = max([m.sdk.get("index", m.index) for m in ms] + [len(frame) - 1]) + 1
        vals = [0] * n
        for m in ms:
            if m.index < len(frame):
                vals[m.sdk.get("index", m.index)] = int(round(float(frame[m.index])))
        return vals

    def send(self, frames) -> None:
        for dev, f in frames.items():
            pos = SDK_TYPES.get(dev)
            if pos is None:
                continue
            fut = self._pending.get(dev)
            if fut is not None and not fut.done():
                continue  # 前の送信がまだなら、このコマは飛ばす（遅延を溜めない）
            if fut is not None and fut.exception():
                self._ok = False
                raise ConnectionError(f"bHaptics Player への送信に失敗しました: {fut.exception()}")
            self._pending[dev] = asyncio.run_coroutine_threadsafe(
                self._call("play_dot", pos, self.frame_ms, self._values(dev, f)), self.loop)

    def stop_all(self) -> None:
        if self._ok:
            try:
                self._run(self._call("stop_all"), timeout=2)
            except Exception:
                pass

    def close(self) -> None:
        if self.b is not None:
            try:
                self.stop_all()
                self._run(self._call("close"), timeout=3)
            except Exception:
                pass
        self._ok = False
