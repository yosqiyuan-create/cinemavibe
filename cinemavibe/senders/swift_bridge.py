"""Mac の本筋ルート: bHaptics 公式 Swift SDK（bhaptics-ios）＋ 同じ Mac の bHaptics Player。

Swift SDK は Swift からしか呼べないため、小さな橋渡しプログラム（mac-bridge/ の CinemaVibeBridge）を
起動し、1行1件の JSON で命令を渡します。macOS では SDK は Bluetooth を使わず、Mac 版 bHaptics Player に
接続し、Player がスーツ・腕・足を動かします。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

from ..devices import SDK_TYPES, Layout
from .base import Sender

BRIDGE_NAME = "CinemaVibeBridge"


def find_bridge() -> Path | None:
    cands = []
    if os.environ.get("CINEMAVIBE_BRIDGE"):
        cands.append(Path(os.environ["CINEMAVIBE_BRIDGE"]))
    if getattr(sys, "frozen", False):
        exe = Path(sys.executable).resolve()
        cands += [exe.parent / BRIDGE_NAME, exe.parent.parent / "Resources" / BRIDGE_NAME,
                  Path(getattr(sys, "_MEIPASS", exe.parent)) / BRIDGE_NAME]
    root = Path(__file__).resolve().parents[2]
    cands += [root / "mac-bridge" / ".build" / "release" / BRIDGE_NAME,
              root / "mac-bridge" / ".build" / "debug" / BRIDGE_NAME]
    for c in cands:
        if c.exists() and os.access(c, os.X_OK):
            return c
    return None


def device_of(info: dict) -> str | None:
    """SDK が返す機器の種類名 → 台本のデバイス種別（名前から推定）。"""
    t = f"{info.get('type', '')} {info.get('name', '')}".lower()
    left = any(k in t for k in ("_l", " l", "left", "(l)")) and not any(k in t for k in ("_r", "right"))
    if any(k in t for k in ("vest", "suit", "tactot", "x40", "x16", "pro", "air")):
        return "vest"
    if any(k in t for k in ("sleeve", "forearm", "arm", "tactosy2", "tactosyh")):
        return "arm_l" if left else "arm_r"
    if any(k in t for k in ("feet", "foot", "tactosyf")):
        return "foot_l" if left else "foot_r"
    return None


class SwiftBridgeSender(Sender):
    name = "bHaptics 公式 Swift SDK（Mac 版 Player 経由）"
    tick_s = 0.025

    def __init__(self, app_id: str = "", api_key: str = "", frame_ms: int = 60, **_):
        self.app_id, self.api_key, self.frame_ms = app_id, api_key, int(frame_ms)
        self.proc: subprocess.Popen | None = None
        self.layout = Layout.load()
        self._replies: list[dict] = []
        self._cv = threading.Condition()
        self._present = {"vest"}
        self._errors: list[str] = []

    @property
    def is_connected(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def _reader(self):
        for raw in self.proc.stdout:
            try:
                msg = json.loads(raw.decode("utf-8", "replace"))
            except json.JSONDecodeError:
                continue
            if msg.get("event") == "devices":
                self._update(msg.get("devices", []))
                continue
            if msg.get("event"):
                continue
            with self._cv:
                self._replies.append(msg)
                self._cv.notify_all()

    def _ask(self, obj: dict, timeout=20) -> dict:
        with self._cv:
            self._replies.clear()
        self._write(obj)
        end = time.monotonic() + timeout
        with self._cv:
            while not self._replies:
                left = end - time.monotonic()
                if left <= 0 or not self.is_connected:
                    raise ConnectionError(f"橋渡しプログラムから返事がありません（命令: {obj.get('cmd')}）\n" + "\n".join(self._errors[-20:]))
                self._cv.wait(left)
            return self._replies.pop(0)

    def _write(self, obj: dict):
        if not self.is_connected:
            raise ConnectionError("橋渡しプログラム（CinemaVibeBridge）が止まっています。もう一度「接続」を押してください。")
        self.proc.stdin.write((json.dumps(obj) + "\n").encode())
        self.proc.stdin.flush()

    def _update(self, devices: list[dict]):
        found = {device_of(d) for d in devices if d.get("connected")}
        found.discard(None)
        self._present = found or {"vest"}
        self._suit = bool(found)

    def connect(self) -> str:
        exe = find_bridge()
        if exe is None:
            raise FileNotFoundError(
                "Mac 用の橋渡しプログラム（CinemaVibeBridge）が見つかりません。\n"
                "README の「Mac: 公式 Swift SDK の橋渡しを組み立てる」の手順で `scripts/build_mac.sh` を実行すると作られます。\n"
                "（Xcode 16 以上が必要です。ほかの方法として、公式 Python SDK ルートも選べます）")
        self.proc = subprocess.Popen([str(exe)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        threading.Thread(target=self._reader, daemon=True).start()
        threading.Thread(target=lambda: self._errors.extend(
            ln.decode("utf-8", "replace").rstrip() for ln in self.proc.stderr), daemon=True).start()
        r = self._ask({"cmd": "init", "appId": self.app_id, "apiKey": self.api_key}, timeout=30)
        if not r.get("player"):
            self.close()
            raise ConnectionError(
                "Mac 版 bHaptics Player に接続できませんでした（公式 Swift SDK）。\n"
                "・Mac 版 bHaptics Player（macOS 13 以降）を起動し、スーツを Player で接続してください。\n"
                "・settings.json の appId / apiKey（developer.bhaptics.com）を確認してください。\n"
                f"SDK の返事: {r}")
        d = self._ask({"cmd": "devices"})
        self._update(d.get("devices", []))

        def poll():
            while self.is_connected:
                time.sleep(3)
                try:
                    self._update(self._ask({"cmd": "devices"}, 5).get("devices", []))
                except Exception:
                    pass
        threading.Thread(target=poll, daemon=True).start()
        names = "、".join(f"{x.get('name')}({'接続' if x.get('connected') else '未接続'})" for x in d.get("devices", []))
        return f"Mac 版 bHaptics Player に公式 Swift SDK で接続しました。機器: {names or '（なし）'}"

    def suit_connected(self) -> bool | None:
        return getattr(self, "_suit", None)

    def present_devices(self) -> set:
        return set(self._present)

    def send(self, frames) -> None:
        for dev, f in frames.items():
            pos = SDK_TYPES.get(dev)
            if pos is None:
                continue
            ms = self.layout.motors.get(dev, [])
            vals = [0] * max(len(f), max((m.sdk.get("index", m.index) for m in ms), default=-1) + 1)
            for m in ms:
                if m.index < len(f):
                    vals[m.sdk.get("index", m.index)] = int(round(float(f[m.index])))
            self._write({"cmd": "dot", "position": pos, "duration": self.frame_ms, "values": vals})

    def stop_all(self) -> None:
        try:
            self._write({"cmd": "stop"})
        except Exception:
            pass

    def close(self) -> None:
        p, self.proc = self.proc, None
        if p is not None:
            try:
                p.stdin.write(b'{"cmd":"quit"}\n')
                p.stdin.flush()
                p.wait(timeout=2)
            except Exception:
                p.kill()
