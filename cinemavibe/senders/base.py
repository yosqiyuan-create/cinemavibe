from __future__ import annotations

import numpy as np


class Sender:
    """送信部の共通の形。frame は 40 要素・各 0〜100（台本と同じモーター番号）。"""

    name = "base"
    tick_s = 0.025  # 送信間隔（秒）

    @property
    def is_connected(self) -> bool:
        return False

    def connect(self) -> str:
        """接続する（時間がかかるので画面とは別スレッドから呼ばれる）。成功時は状態の説明を返す。"""
        raise NotImplementedError

    def send(self, frame: np.ndarray) -> None:
        raise NotImplementedError

    def stop_all(self) -> None:
        """全モーター停止。"""

    def close(self) -> None:
        pass


class NullSender(Sender):
    name = "送信なし"

    def __init__(self):
        self._ok = False

    @property
    def is_connected(self) -> bool:
        return self._ok

    def connect(self) -> str:
        self._ok = True
        return "送信なし（画面の表示だけ）"

    def send(self, frame):
        pass
