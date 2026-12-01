"""振動の送信部分。ここだけが OS によって変わります。

- Windows : bHaptics Player の公式受け口（WebSocket）経由 … 本命
- Mac     : Bluetooth (BLE) で TactSuit に直接送信 … 公式保証外の実験的実装
- どちらの OS でも「送信なし」（台本の確認用）を選べます。
"""
from __future__ import annotations

import sys

from .base import Sender, NullSender

AUTO = "auto"
PLAYER = "player"
BLE = "ble"
NONE = "none"

LABELS = {
    AUTO: "自動（Windows→bHaptics Player / Mac→BLE直接）",
    PLAYER: "bHaptics Player 経由（Windows・公式）",
    BLE: "Bluetooth 直接（実験的・公式保証外）",
    NONE: "送信なし（画面の表示だけ）",
}


def resolve(kind: str) -> str:
    if kind != AUTO:
        return kind
    if sys.platform == "win32":
        return PLAYER
    if sys.platform == "darwin":
        return BLE
    return PLAYER  # Linux など: Player 互換ソフト（bhaptics-linux 等）がある想定


def create(kind: str, **kw) -> Sender:
    kind = resolve(kind)
    if kind == PLAYER:
        from .player_ws import PlayerWebSocketSender

        return PlayerWebSocketSender(**kw)
    if kind == BLE:
        from .ble_direct import BleDirectSender

        return BleDirectSender(**kw)
    return NullSender()
