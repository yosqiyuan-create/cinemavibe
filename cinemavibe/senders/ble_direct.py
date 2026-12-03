"""予備の実験ルート: Bluetooth (BLE) で TactSuit に直接送る【実験的・公式保証外】。

本筋は bHaptics 公式 SDK ＋ bHaptics Player 経由です。このルートは Player が使えない時の予備で、
ベストのみ対応です（腕・足は対象外）。ドングルは使わず、パソコン内蔵の Bluetooth を使います。


bHaptics 公式は Mac 版 Player を提供していないため、有志が解析した BLE 通信
（Linux 向け bhaptics-linux / SenseShift などで公開されている内容）を参考に、
通信の決まりごと（UUID・データの詰め方）だけを独自に実装しています。
bHaptics 社の公式サポート対象ではなく、ファームウェア更新などで動かなくなる可能性があります。

決まりごと（参考実装で公開されている値）:
- 名前が "TactSuit" または "Tactot" で始まる機器を探して接続（ペアリング不要）
- モーター書き込み先キャラクタリスティック: 6e40000a-b5a3-f393-e0a9-e50e24dcca9e
- 20 バイト = 40 スロット。1 バイトに 2 スロット分（上位4bit=偶数番, 下位4bit=奇数番）、各 0〜15
- 応答なし書き込み（write without response）、約 20ms ごと
- 全部 0 を送ると停止
- 電池残量: 6e400008-...（1 バイト, 0〜100%）
"""
from __future__ import annotations

import asyncio
import threading
import time
from concurrent.futures import Future

import numpy as np

from ..devices import Layout
from .base import Sender

NAME_PREFIXES = ("TactSuit", "Tactot")
MOTOR_CHAR = "6e40000a-b5a3-f393-e0a9-e50e24dcca9e"
BATTERY_CHAR = "6e400008-b5a3-f393-e0a9-e50e24dcca9e"

def to_slots(frame: np.ndarray, layout) -> list[int]:
    """ベストの強さ (0〜100, 配置データの番号順) → 通信スロット 40 個 (0〜15)。対応表は layout.json の ble_slot。"""
    slots = [0] * 40
    for m in layout.motors.get("vest", []):
        if m.ble_slot is None or m.index >= len(frame):
            continue
        v = int(round(float(frame[m.index]) * 15.0 / 100.0))
        if frame[m.index] > 0 and v == 0:
            v = 1
        slots[m.ble_slot] = max(slots[m.ble_slot], min(15, v))
    return slots


def pack(slots: list[int]) -> bytes:
    return bytes(((min(slots[2 * i], 15) & 0xF) << 4) | (min(slots[2 * i + 1], 15) & 0xF) for i in range(20))


class BleDirectSender(Sender):
    name = "BLE 直接（実験的・公式保証外）"
    via_player = False
    tick_s = 0.02
    experimental = True

    def __init__(self, scan_timeout: float = 12.0, **_):
        self.layout = Layout.load()
        self.scan_timeout = scan_timeout
        self.loop = asyncio.new_event_loop()
        self.loop.set_exception_handler(self._loop_error)
        self.thread = threading.Thread(target=self.loop.run_forever, name="ble-loop", daemon=True)
        self.thread.start()
        self.client = None
        self.device_name = ""
        self.battery = None
        self._pending: Future | None = None
        self._last = None
        self._last_sent_at = 0.0
        self._error = None

    @staticmethod
    def _loop_error(loop, ctx):
        from ..ui.errors import report_error

        ex = ctx.get("exception")
        detail = ctx.get("message", "")
        if ex is not None:
            import traceback

            detail += "\n\n" + "".join(traceback.format_exception(ex))
        report_error("Bluetooth（BLE）通信でエラーが起きました", detail)

    @property
    def is_connected(self) -> bool:
        c = self.client
        return c is not None and c.is_connected

    def suit_connected(self) -> bool | None:
        return self.is_connected

    def present_devices(self) -> set:
        return {"vest"}

    def _run(self, coro, timeout=None):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    def connect(self) -> str:
        try:
            import bleak  # noqa: F401
        except ImportError as ex:
            raise RuntimeError("BLE 用ライブラリ bleak が入っていません（pip install bleak）") from ex
        return self._run(self._connect(), timeout=self.scan_timeout + 40)

    async def _connect(self) -> str:
        from bleak import BleakClient, BleakScanner

        found = []

        def match(d, adv):
            name = d.name or (adv.local_name if adv else "") or ""
            if name:
                found.append(name)
            return name.startswith(NAME_PREFIXES)

        dev = await BleakScanner.find_device_by_filter(match, timeout=self.scan_timeout)
        if dev is None:
            seen = ", ".join(sorted(set(found))[:20]) or "（なし）"
            raise ConnectionError(
                "TactSuit が見つかりませんでした。\n"
                "・スーツの電源を入れて、青く点滅（接続待ち）していることを確認してください。\n"
                "・bHaptics Player やスマホアプリなど、他の機器とつながっていたら切ってください"
                "（スーツは同時に1台としか接続できません）。\n"
                "・Mac の「システム設定 > プライバシーとセキュリティ > Bluetooth」で"
                "このアプリ（またはターミナル）を許可してください。\n\n"
                f"見つかった BLE 機器名: {seen}"
            )
        client = BleakClient(dev, timeout=20.0)
        await client.connect()
        self.client = client
        self.device_name = dev.name or ""
        try:
            data = await client.read_gatt_char(BATTERY_CHAR)
            self.battery = int(data[0]) if data else None
        except Exception:
            self.battery = None
        bat = f"、電池 {self.battery}%" if self.battery is not None else ""
        return f"{self.device_name} に BLE で直接接続しました（実験的・公式保証外{bat}。ベストのみ）"

    async def _write(self, data: bytes):
        await self.client.write_gatt_char(MOTOR_CHAR, data, response=False)

    def send(self, frames) -> None:
        frame = frames.get("vest")
        if frame is None:
            return
        if not self.is_connected:
            raise ConnectionError("TactSuit との BLE 接続が切れました。もう一度「接続」を押してください。")
        if self._pending is not None:
            if not self._pending.done():
                return  # 前の書き込みが終わっていなければ、このコマは飛ばす（遅延を溜めない）
            exc = self._pending.exception()
            self._pending = None
            if exc:
                raise exc
        data = pack(to_slots(frame, self.layout))
        now = time.monotonic()
        if data == self._last and now - self._last_sent_at < 0.2:
            return
        self._last = data
        self._last_sent_at = now
        self._pending = asyncio.run_coroutine_threadsafe(self._write(data), self.loop)

    def stop_all(self) -> None:
        if self.is_connected:
            try:
                self._run(self._write(bytes(20)), timeout=2)
                self._last = bytes(20)
            except Exception:
                pass

    def close(self) -> None:
        c, self.client = self.client, None
        if c is not None:
            try:
                self._run(c.write_gatt_char(MOTOR_CHAR, bytes(20), response=False), timeout=2)
            except Exception:
                pass
            try:
                self._run(c.disconnect(), timeout=5)
            except Exception:
                pass
