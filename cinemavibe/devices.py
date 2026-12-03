"""モーター配置データ（layout.json）を読み、部位名 ⇔ モーター番号を変換する。

台本のイベントは「デバイス種別 + モーター番号」で場所を持ちます。
  vest   : ベスト（TactSuit Pro, 32個: 0〜15 前 / 16〜31 後ろ）
  arm_l  : 左腕（TactSleeve, 3個）    SDK デバイスタイプ 1
  arm_r  : 右腕（TactSleeve, 3個）    SDK デバイスタイプ 2
  foot_l : 左足（Tactosy for Feet, 3個） SDK デバイスタイプ 6
  foot_r : 右足（Tactosy for Feet, 3個） SDK デバイスタイプ 7
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from . import datastore

DEVICE_IDS = ("vest", "arm_l", "arm_r", "foot_l", "foot_r")
DEVICE_NAMES = {"vest": "ベスト", "arm_l": "左腕", "arm_r": "右腕", "foot_l": "左足", "foot_r": "右足"}
SDK_TYPES = {"vest": 0, "arm_l": 1, "arm_r": 2, "foot_l": 6, "foot_r": 7}


@dataclass
class Motor:
    device: str
    index: int
    x: float
    y: float
    z: float
    regions: list[str]
    sdk: dict = field(default_factory=dict)
    ble_slot: int | None = None
    side: str = ""
    row: int = 0
    col: int = 0
    name: str = ""

    @property
    def key(self):
        return (self.device, self.index)


# 軌跡の道筋（体の向き。x: 右が +、y: 下が +）。パターンの "path" に名前で書く
PATHS = {
    "slash_rd": (-1.0, 1.0),     # 右上 → 左下 の斜めの斬撃
    "slash_ld": (1.0, 1.0),      # 左上 → 右下 の斜めの斬撃
    "slash_ru": (-1.0, -1.0),    # 右下 → 左上（斬り上げ）
    "slash_lu": (1.0, -1.0),     # 左下 → 右上（斬り上げ）
    "left_to_right": (1.0, 0.0),  # 横の通過（左 → 右）
    "right_to_left": (-1.0, 0.0),  # 横の通過（右 → 左）
    "fall": (0.0, 1.0),          # 縦の落下（上 → 下）
    "rise": (0.0, -1.0),         # 縦の上昇（下 → 上）
}


class Layout:
    def __init__(self, data: dict):
        self.id = data.get("id", "unknown")
        self.devices: dict[str, dict] = {}
        self.motors: dict[str, list[Motor]] = {}
        for dev, d in data.get("devices", {}).items():
            self.devices[dev] = d
            ms = []
            for m in d.get("motors", []):
                ms.append(Motor(dev, int(m["index"]), float(m.get("x", 0)), float(m.get("y", 0)),
                                float(m.get("z", 0)), list(m.get("regions", [])), dict(m.get("sdk", {})),
                                m.get("ble_slot"), m.get("side", ""), int(m.get("row", 0)), int(m.get("col", 0)),
                                m.get("name", "")))
            ms.sort(key=lambda m: m.index)
            self.motors[dev] = ms

    @classmethod
    def load(cls) -> "Layout":
        return cls(datastore.load("layout.json"))

    def count(self, device: str) -> int:
        return len(self.motors.get(device, []))

    def counts(self) -> dict:
        return {d: len(m) for d, m in self.motors.items()}

    def all_motors(self) -> list[Motor]:
        return [m for ms in self.motors.values() for m in ms]

    def resolve(self, regions: list[str]) -> list[Motor]:
        """部位名（複数可）→ そこに含まれるモーター。「全体」はベスト全体。"""
        want = set(regions)
        out = [m for m in self.all_motors() if want & set(m.regions)]
        return out

    def region_of(self, m: Motor) -> str:
        for r in ("胸", "腹の下部", "腹", "背中上部", "背中下部", "左腕", "右腕", "左足", "右足"):
            if r in m.regions:
                return r
        return m.regions[0] if m.regions else ""

    def order(self, motors: list[Motor], path: str, rng=None, vec=None) -> list[list[Motor]]:
        """順番付きの動き（線・弧・広がり・軌跡）の順序を座標から計算。戻り値は「同時に鳴らす組」の列。
        座標: x は着ている人の右が +、y は下が +（前面も背面も同じ向き）。
        vec: 画面上の動きの向き (dx, dy)。画面の右 = 体の右、画面の下 = 体の下 として、その向きに並べる。"""
        if not motors:
            return []
        if vec is None and path in PATHS:
            vec = PATHS[path]
        if vec is not None:
            vx, vy = float(vec[0]), float(vec[1])
            key = lambda m: m.x * vx + m.y * 2.0 * vy  # noqa: E731  （y は 0〜1、x は -1〜1 なので縦を 2 倍）
        elif path == "diagonal":  # 右肩 → 左腰 の斜め
            key = lambda m: (-(m.x) + m.y * 1.2)  # noqa: E731
        elif path == "arc":
            cx = sum(m.x for m in motors) / len(motors)
            key = lambda m: math.atan2(m.y - 1.0, m.x - cx)  # noqa: E731
        elif path == "spread":
            cx = sum(m.x for m in motors) / len(motors)
            cy = sum(m.y for m in motors) / len(motors)
            key = lambda m: round(math.hypot(m.x - cx, m.y - cy), 1)  # noqa: E731
        elif path == "up":
            key = lambda m: -m.y  # noqa: E731
        elif path == "down":
            key = lambda m: m.y  # noqa: E731
        elif path == "left_right":
            key = lambda m: m.x  # noqa: E731
        else:
            key = lambda m: m.index  # noqa: E731
        groups: dict = {}
        for m in motors:
            groups.setdefault(round(key(m), 2), []).append(m)
        return [groups[k] for k in sorted(groups)]

    def remap(self, device: str, motor: int, region: str, old_counts: dict | None) -> list[tuple[str, int]]:
        """別の配置で作られた台本のイベントを、部位名で今の配置へ読み替える。"""
        if device not in self.motors:
            return []
        if region:
            cand = [m for m in self.motors[device] if region in m.regions]
            if cand:
                # 元の番号の相対位置に近いものを選ぶ
                n_old = (old_counts or {}).get(device) or len(cand)
                pos = motor / max(n_old - 1, 1)
                best = cand[min(len(cand) - 1, int(round(pos * (len(cand) - 1))))]
                return [(device, best.index)]
        if 0 <= motor < self.count(device):
            return [(device, motor)]
        return []
