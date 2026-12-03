from __future__ import annotations

import numpy as np


class Sender:
    """送信部の共通の形。

    frames は {デバイス種別: 強さの配列(0〜100)}。デバイス種別は vest / arm_l / arm_r / foot_l / foot_r。
    本体からは「この瞬間、どのデバイスのどのモーターをどれだけ」だけを渡す。
    """

    name = "base"
    tick_s = 0.025       # 送信間隔（秒）
    experimental = False  # 公式保証外の実験的ルートか
    via_player = True     # bHaptics Player を通して送るか

    @property
    def is_connected(self) -> bool:
        return False

    def suit_connected(self) -> bool | None:
        """スーツ類が Player に繋がっているか。True / False / None（このルートでは分からない）。"""
        return None

    def present_devices(self) -> set:
        """いま繋がっているデバイス。繋がっていないデバイスへの指示は本体側で捨てる。"""
        return {"vest"}

    def connect(self) -> str:
        """接続する（画面とは別スレッドから呼ばれる）。成功時は状態の説明を返す。失敗時は理由付きで例外。"""
        raise NotImplementedError

    def send(self, frames: dict[str, np.ndarray]) -> None:
        raise NotImplementedError

    def stop_all(self) -> None:
        """全モーター停止。"""

    def close(self) -> None:
        pass


class NullSender(Sender):
    name = "送信なし"

    def __init__(self, **_):
        self._ok = False

    @property
    def is_connected(self) -> bool:
        return self._ok

    def present_devices(self) -> set:
        return {"vest", "arm_l", "arm_r", "foot_l", "foot_r"}

    def connect(self) -> str:
        self._ok = True
        return "送信なし（画面のベスト図だけで確認）"

    def send(self, frames):
        pass
