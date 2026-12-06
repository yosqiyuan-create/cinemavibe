"""映像の動きの大きさ（0.5 秒ごと）。台本を作る時に「映像が止まっている・静かな場面では振動させない／弱める」判断に使う。

映像の解析（video_analysis）で取った各コマの「動きの量」（直前のコマとの明るさの差の平均, 0〜1）を、
0.5 秒ごとの一番大きな値にまとめる。解析の仕方は変えず、取った値をまとめて解析結果に残すだけ。
"""
from __future__ import annotations

import numpy as np

from .media.video_analysis import COL

STEP = 0.5


def curve(vf: np.ndarray, step: float = STEP) -> dict | None:
    """各コマの動きの量 → 0.5 秒ごとの最大（コマの無い所は -1 = 分からない）。"""
    if vf is None or len(vf) == 0:
        return None
    t = vf[:, COL["t"]]
    m = vf[:, COL["motion"]]
    n = int(np.ceil((float(t.max()) + 1e-6) / step)) + 1
    out = np.full(n, -1.0)
    idx = np.clip((t / step).astype(int), 0, n - 1)
    np.maximum.at(out, idx, m.astype(float))
    return {"step": step, "motion": [round(float(x), 4) for x in out]}


class Activity:
    def __init__(self, data: dict | None):
        self.step = float((data or {}).get("step", STEP))
        self.m = np.asarray((data or {}).get("motion") or [], dtype=float)

    def __bool__(self):
        return bool(len(self.m)) and bool((self.m >= 0).any())

    def _seg(self, a: float, b: float) -> np.ndarray:
        i0 = max(0, int(a / self.step))
        i1 = min(len(self.m), int(b / self.step) + 1)
        seg = self.m[i0:i1]
        return seg[seg >= 0]

    def max(self, a: float, b: float) -> float | None:
        seg = self._seg(a, b)
        return float(seg.max()) if len(seg) else None

    def mean(self, a: float, b: float) -> float | None:
        seg = self._seg(a, b)
        return float(seg.mean()) if len(seg) else None
