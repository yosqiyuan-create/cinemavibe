"""TactSuit Pro / X40 のモーター配置（台本で使う番号）。

台本のモーター番号は OS や送信方式に関係なく共通です。

- 0〜19  : 前面（胸〜腹）。4列 x 5段、左上から右へ、上の段から下の段へ。
- 20〜39 : 背面。4列 x 5段、同じく上の段から下の段へ。

これは bHaptics Player の VestFront / VestBack の Index (0〜19) と同じ並びです。
BLE 直接送信では ble_direct.py の対応表で実機の通信スロットへ変換します。
"""

NUM_MOTORS = 40
COLS = 4
ROWS = 5
FRONT = list(range(0, 20))
BACK = list(range(20, 40))


def front(row: int, col: int) -> int:
    return row * COLS + col


def back(row: int, col: int) -> int:
    return 20 + row * COLS + col


def _rows(side, rows):
    return [side(r, c) for r in rows for c in range(COLS)]


# 低音の塊（爆発・地鳴り）: 背中の中〜下部 と 腹の下部
ZONE_LOW = _rows(back, [2, 3, 4]) + _rows(front, [3, 4])
# 鋭い一瞬のピーク（銃声・打撃）: 胸まわり（前面の上2段）
ZONE_PEAK = _rows(front, [0, 1])
# 長く続く音（雨・環境音）: 全体
ZONE_SUSTAIN = FRONT + BACK

# 低音ゾーンの中でも、背中下部を少し強めにする重み
LOW_WEIGHT = {m: 1.0 for m in ZONE_LOW}
for _m in _rows(back, [2]) + _rows(front, [3]):
    LOW_WEIGHT[_m] = 0.8


def describe(motor: int) -> str:
    side = "前" if motor < 20 else "後"
    idx = motor % 20
    return f"{side}{idx // COLS + 1}段{idx % COLS + 1}列"
