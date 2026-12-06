"""振動の送信部分。OS によって変わるのはここだけです。

ルート（上から順に試す。手動で1つを選ぶこともできる）
  Windows : 公式 Python SDK（bHaptics Player 経由）→ 旧 WebSocket（Player 経由・予備）
  Mac     : 公式 Swift SDK（Mac 版 Player 経由・本筋）→ 公式 Python SDK（Mac 版 Player 経由）
            → BLE 直接送信（予備の実験ルート・公式保証外・ベストのみ）
どちらでも「送信なし」（画面のベスト図だけ）を選べます。
"""
from __future__ import annotations

import sys
import traceback

from .. import datastore
from ..logbus import log
from .base import NullSender, Sender

AUTO = "auto"
SWIFT = "swift"
SDK = "sdk"
WS = "ws"
BLE = "ble"
NONE = "none"

LABELS = {
    AUTO: "自動（この OS のおすすめ順に試す）",
    SWIFT: "Mac: 公式 Swift SDK ＋ Mac 版 Player（本筋）",
    SDK: "公式 Python SDK ＋ bHaptics Player",
    WS: "bHaptics Player 旧WebSocket（予備）",
    BLE: "BLE 直接（実験的・公式保証外・ベストのみ）",
    NONE: "送信なし（画面の表示だけ）",
}


def auto_order() -> list[str]:
    if sys.platform == "darwin":
        return [SWIFT, SDK, BLE]
    if sys.platform == "win32":
        return [SDK, WS]
    return [SDK, WS]


def _settings() -> dict:
    try:
        s = datastore.load("settings.json")
    except Exception:
        s = {}
    b = s.get("bhaptics", {})
    return {"app_id": b.get("app_id", ""), "api_key": b.get("api_key", ""),
            "frame_ms": b.get("frame_ms", 60)}


def create_one(kind: str) -> Sender:
    kw = _settings()
    if kind == SWIFT:
        from .swift_bridge import SwiftBridgeSender
        return SwiftBridgeSender(**kw)
    if kind == SDK:
        from .sdk_python import SdkPythonSender
        return SdkPythonSender(**kw)
    if kind == WS:
        from .player_ws import PlayerWebSocketSender
        return PlayerWebSocketSender()
    if kind == BLE:
        from .ble_direct import BleDirectSender
        return BleDirectSender()
    return NullSender()


def connect(kind: str) -> tuple[Sender, str]:
    """接続する。自動の場合は順に試し、全部失敗したら全ルートのエラー全文をまとめて例外にする。"""
    order = auto_order() if kind == AUTO else [kind]
    errors = []
    for k in order:
        s = None
        try:
            log.info("接続", f"{LABELS[k]} に接続を試みます")
            s = create_one(k)
            msg = s.connect()
            if getattr(s, "experimental", False):
                msg += "\n※ 実験的な実装です（公式保証外）。うまく動かない時は Windows ＋ bHaptics Player 経由に切り替えてください。"
            log.info("接続", msg)
            return s, msg
        except Exception as ex:  # noqa: BLE001
            text = "".join(traceback.format_exception(ex))
            log.error("接続", f"{LABELS[k]} に接続できません")  # 説明はログ窓だけ
            log.record(text, "error")  # エラーの全文をそのまま
            errors.append(f"■ {LABELS[k]}\n{text}")
            if s is not None:
                try:
                    s.close()
                except Exception:
                    pass
    raise ConnectionError("振動スーツへの送信ルートにすべて接続できませんでした。\n\n" + "\n".join(errors))
