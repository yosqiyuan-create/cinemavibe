"""音と映像を突き合わせて出来事を判別し、場面（シーン）に書き足す。

判断は特徴の組み合わせだけで行います（AI・機械学習は使いません）。しきい値は patterns.json の
thresholds.visual で変えられます。判別した結果は場面に書き足し、既存のパターン集で振動を割り当てます。

  明るさが急に跳ねる → 少し遅れて大きな低音   … 雷（光と音の両方を演出）       kind="thunder"
  明るさの跳ねと爆音が同時                     … 爆発・閃光                    visual="flash"
  細かいノイズが長く続き、音はかすか           … 雨                            kind="rain"
  動きの量と音が少しずつ大きくなる             … 何かが近づいてくる            kind="approach"
  暗い画面で明かりがちらつく                   … ろうそく・明かりのゆらぎ      kind="flicker"
  明るさの跳ねだけ（音が続かない）             … 光（稲光・フラッシュ）        kind="flash"
  ピーク等の瞬間の画面上の動きの向き           … 方向（右上→左下 など）        direction / dir_vec
"""
from __future__ import annotations

import math

import numpy as np

from .media.video_analysis import COL
from .scenes import _scene

VISUAL_DEFAULTS = {
    "flash_jump": 0.12,            # 明るさの跳ね（直前 1 秒の平均からの上がり幅, 0〜1）
    "flash_refractory_s": 0.6,
    "flash_color_jump": 0.2,       # 色の大きな変化（炎・爆発の光）も光として扱う
    "flash_fire_rise": 0.05,       # 炎らしい画素の割合の増え方
    "flash_sync_s": 0.3,           # 光と爆音が「同時」とみなす幅
    "thunder_delay_min_s": 0.25,   # 雷: 光から音までの遅れ
    "thunder_delay_max_s": 8.0,
    "rain_noise_min": 0.010,       # 雨: 細かいノイズの量（絶対値）
    "rain_noise_ratio": 2.5,       # 雨: 映画全体の中央値の何倍以上か
    "rain_noise_share": 0.35,      # 雨: 動きのうち細かい粒が占める割合
    "rain_min_s": 3.0,
    "rain_level_max": 0.7,         # 雨: 音はかすか（0〜1）
    "approach_window_s": 3.0,
    "approach_min_s": 2.0,
    "approach_motion_rise": 1.5,   # 接近: 動きの量が何倍に増えるか
    "approach_motion_min": 0.01,
    "approach_level_rise": 0.12,   # 接近: 音の大きさの上がり幅（0〜1）
    "approach_max_step": 0.25,     # 接近: 0.1 秒での急な上がりは「少しずつ」ではない（爆発などを除く）
    "flicker_dark_max": 0.3,       # ゆらぎ: 暗い画面（明るさの上限）
    "flicker_std_min": 0.006,      # ゆらぎ: 明るさの細かな揺れ
    "flicker_motion_max": 0.03,
    "flicker_crossings_min": 2.0,  # ゆらぎ: 明るさが上下に向きを変えた回数（直前 1 秒）
    "flicker_min_s": 3.0,
    "dir_before_s": 0.5,           # 方向: 出来事の前後どこまで見るか
    "dir_after_s": 0.3,
    "dir_min_move": 0.12,          # 方向: 動いた場所の移動量（画面幅=1）
    "dir_min_flow": 0.05,          # 方向: 画面全体のずれ（カメラの動き）
}

DIR_NAMES = {  # 画面上の動き（始まり→終わり）
    (1, 0): "左→右", (-1, 0): "右→左", (0, 1): "上→下", (0, -1): "下→上",
    (1, 1): "左上→右下", (-1, 1): "右上→左下", (1, -1): "左下→右上", (-1, -1): "右下→左上",
}
DIRECTIONS = list(DIR_NAMES.values())
KINDS_JA = {"thunder": "雷", "rain": "雨", "flash": "光", "approach": "接近", "flicker": "明かりのゆらぎ"}


def thresholds(th: dict) -> dict:
    return dict(VISUAL_DEFAULTS, **(th.get("visual") or {}))


def dir_name(dx: float, dy: float) -> str:
    ang = math.atan2(dy, dx)
    k = int(round(ang / (math.pi / 4))) % 8
    vec = [(1, 0), (1, 1), (0, 1), (-1, 1), (-1, 0), (-1, -1), (0, -1), (1, -1)][k]
    return DIR_NAMES[vec]


def _runs(mask: np.ndarray, t: np.ndarray, min_s: float, max_gap: float = 1.0) -> list[tuple[float, float]]:
    """mask が真の区間（途中の短い切れ目はつなぐ）。"""
    out: list[list[float]] = []
    for ti, m in zip(t, mask):
        if not m:
            continue
        if out and ti - out[-1][1] <= max_gap:
            out[-1][1] = ti
        else:
            out.append([ti, ti])
    return [(a, b) for a, b in out if b - a >= min_s]


def _overlap(a0, a1, b0, b1) -> float:
    return max(0.0, min(a1, b1) - max(a0, b0))


class Fusion:
    def __init__(self, vf: np.ndarray, atoms: dict, th: dict):
        self.v = vf
        self.t = vf[:, COL["t"]] if len(vf) else np.zeros(0)
        self.th = thresholds(th)
        self.atoms = atoms
        lv = atoms.get("level_10hz") or []
        self.level = np.asarray(lv, dtype=np.float32)

    def col(self, name):
        return self.v[:, COL[name]]

    def level_at(self, a: float, b: float) -> float:
        if len(self.level) == 0:
            return 0.0
        i0, i1 = int(max(0, a) * 10), int(max(0, b) * 10) + 1
        seg = self.level[i0:i1]
        return float(seg.mean()) if len(seg) else 0.0

    def rows(self, a: float, b: float) -> np.ndarray:
        i0, i1 = np.searchsorted(self.t, a), np.searchsorted(self.t, b, side="right")
        return self.v[i0:i1]

    # ---- 光（明るさの跳ね） ----
    def flashes(self) -> list[dict]:
        out = []
        if len(self.v) < 3:
            return out
        b, color, fire = self.col("bright"), self.col("color"), self.col("fire")
        last = -1e9
        for i in range(1, len(self.v)):
            t = self.t[i]
            prev = self.rows(t - 1.2, t - 0.1)
            if len(prev) == 0:
                continue
            jump = float(b[i] - prev[:, COL["bright"]].mean())
            fire_rise = float(fire[i] - prev[:, COL["fire"]].mean())
            colored = color[i] >= self.th["flash_color_jump"] and fire_rise >= self.th["flash_fire_rise"]
            if colored:
                jump = max(jump, float(color[i]))
            if (jump >= self.th["flash_jump"] or colored) and t - last >= self.th["flash_refractory_s"]:
                # 跳ねの頂上へ寄せる
                j = i
                while j + 1 < len(b) and self.t[j + 1] - t < 0.3 and b[j + 1] > b[j]:
                    j += 1
                out.append({"t": float(self.t[i]), "peak_t": float(self.t[j]), "jump": round(jump, 3),
                            "fire": float(self.v[j, COL["fire"]])})
                last = t
        return out

    # ---- 雨（細かいノイズが続き、音はかすか） ----
    def rain(self) -> list[tuple[float, float]]:
        if len(self.v) < 3:
            return []
        noise, motion = self.col("noise"), self.col("motion")
        med = float(np.median(noise)) if len(noise) else 0.0
        thr = max(self.th["rain_noise_min"], med * self.th["rain_noise_ratio"])
        mask = (noise >= thr) & (noise >= self.th["rain_noise_share"] * np.maximum(motion, 1e-6))
        out = []
        for a, b in _runs(mask, self.t, self.th["rain_min_s"]):
            if self.level_at(a, b) <= self.th["rain_level_max"]:
                out.append((a, b))
        return out

    # ---- 接近（動きの量と音が少しずつ大きくなる） ----
    def approach(self) -> list[tuple[float, float]]:
        W = self.th["approach_window_s"]
        if len(self.v) < 3 or not len(self.level):
            return []
        motion = self.col("motion")
        marks = []
        t = float(self.t[0])
        end = float(self.t[-1])
        while t + W <= end:
            seg = self.rows(t, t + W)
            if len(seg) >= 4:
                m = seg[:, COL["motion"]]
                k = max(1, len(m) // 3)
                m0, m1 = float(m[:k].mean()), float(m[-k:].mean())
                mm = float(m[k:-k].mean()) if len(m) > 2 * k else (m0 + m1) / 2
                l0, l1 = self.level_at(t, t + W / 3), self.level_at(t + 2 * W / 3, t + W)
                lm = self.level_at(t + W / 3, t + 2 * W / 3)
                lv = self.level[int(t * 10):int((t + W) * 10) + 1]
                bb = seg[:, COL["bright"]]
                gradual = (m0 * 1.05 <= mm <= m1 * 1.05 and l0 + 0.25 * (l1 - l0) <= lm <= l1 + 0.05
                           and (len(lv) < 2 or float(np.max(np.diff(lv))) <= self.th["approach_max_step"])
                           and float(np.max(np.abs(np.diff(bb)))) < self.th["flash_jump"])
                if (gradual and m1 >= self.th["approach_motion_min"] and m1 >= m0 * self.th["approach_motion_rise"]
                        and l1 - l0 >= self.th["approach_level_rise"]):
                    marks.append((t, t + W))
            t += 0.5
        out: list[list[float]] = []
        for a, b in marks:
            if out and a <= out[-1][1]:
                out[-1][1] = b
            else:
                out.append([a, b])
        del motion
        return [(a, b) for a, b in out if b - a >= self.th["approach_min_s"]]

    # ---- 明かりのゆらぎ（暗い画面で明かりがちらつく） ----
    def flicker(self) -> list[tuple[float, float]]:
        if len(self.v) < 3:
            return []
        b, motion = self.col("bright"), self.col("motion")
        flick, xing = self.col("flick"), self.col("xing")
        mask = ((b <= self.th["flicker_dark_max"]) & (motion <= self.th["flicker_motion_max"])
                & (flick >= self.th["flicker_std_min"]) & (xing >= self.th["flicker_crossings_min"]))
        return _runs(mask, self.t, self.th["flicker_min_s"])

    # ---- 方向（出来事の瞬間の画面上の動きの向き） ----
    def direction(self, t: float) -> dict | None:
        seg = self.rows(t - self.th["dir_before_s"], t + self.th["dir_after_s"])
        if len(seg) < 3:
            return None
        mass = seg[:, COL["mass"]]
        bb = seg[:, COL["bright"]]
        # 画面全体が光った・暗転したコマは、動いた場所が当てにならないので使わない
        ok = (mass > 0.002) & (mass < 0.4) & (np.abs(bb - np.median(bb)) < 0.08)
        if ok.sum() >= 3:
            tt, cx, cy, w = seg[ok, 0], seg[ok, COL["cx"]], seg[ok, COL["cy"]], mass[ok]
            span = float(tt[-1] - tt[0]) or 1e-3
            sx = np.polyfit(tt, cx, 1, w=np.sqrt(w))[0] * span
            sy = np.polyfit(tt, cy, 1, w=np.sqrt(w))[0] * span
            mag = math.hypot(sx, sy)
            if mag >= self.th["dir_min_move"]:
                return {"direction": dir_name(sx, sy), "dir_vec": [round(float(sx / mag), 3), round(float(sy / mag), 3)],
                        "dir_conf": round(min(1.0, mag / (3 * self.th["dir_min_move"])), 2), "dir_object": 1.0}
        fx, fy = float(seg[:, COL["fdx"]].sum()), float(seg[:, COL["fdy"]].sum())
        mag = math.hypot(fx, fy)
        if mag >= self.th["dir_min_flow"]:
            return {"direction": dir_name(fx, fy), "dir_vec": [round(fx / mag, 3), round(fy / mag, 3)],
                    "dir_conf": round(min(1.0, mag / (3 * self.th["dir_min_flow"])), 2), "dir_object": 0.0}
        return None


def fuse(scenes: list[dict], atoms: dict, vf: np.ndarray, th: dict) -> tuple[list[dict], dict]:
    """音から作った場面に、映像から分かったことを書き足す。戻り値: (場面, 検出数のまとめ)。"""
    fz = Fusion(vf, atoms, th)
    T = fz.th
    for s in scenes:
        s.setdefault("source", "音")
    summary = {"thunder": 0, "rain": 0, "flash_explosion": 0, "flash": 0, "approach": 0, "flicker": 0,
               "direction": 0, "frames": int(len(vf))}
    if len(vf) == 0:
        return scenes, summary
    new: list[dict] = []

    # 1) 光: 爆発・閃光（同時） / 雷（光 → 遅れて低音） / 光だけ
    for fl in fz.flashes():
        tf = fl["t"]

        def hit_times(s):
            return (s.get("peaks") or []) + [s["start"]]
        sync = [s for s in scenes if any(abs(x - tf) <= T["flash_sync_s"] for x in hit_times(s))
                and s["kind"] not in ("sustain", "quiet")]
        big = [s for s in sync if s["kind"] in ("low", "scare", "periodic", "burst") and not s.get("visual")]
        if big:  # 光と爆音が同時 → 爆発・閃光
            s = big[0]
            s.update(visual="flash", flash_level=fl["jump"], fire=round(fl["fire"], 3), source="音+映像")
            summary["flash_explosion"] += 1
            continue
        if sync:  # 銃口の光など、鋭い音と同時の小さな光（場面はそのまま。記録だけ）
            s = sync[0]
            s.setdefault("muzzle_flash", 0)
            s["muzzle_flash"] += 1
            s["source"] = "音+映像"
            continue
        later = [s for s in scenes if s.get("kind") in ("low", "sustain") and not s.get("visual")
                 and T["thunder_delay_min_s"] <= s["start"] - tf <= T["thunder_delay_max_s"]
                 and s.get("low_ratio", 0) >= 0.4]
        if later:
            s = later[0]
            boom = s["start"]
            s.update(kind="thunder", visual="thunder", start=round(tf, 3), peaks=[round(tf, 3), round(boom, 3)],
                     count=2, duration=round(s["end"] - tf, 3), flash_level=fl["jump"],
                     thunder_delay=round(boom - tf, 3), source="音+映像", time_base="mixed")
            summary["thunder"] += 1
            continue
        new.append(_scene("flash", tf, tf + 0.3, [{"t": tf}], min(1.0, fl["jump"] * 3), 0.0, "spike",
                          visual="flash", flash_level=fl["jump"], source="映像"))
        summary["flash"] += 1

    # 2) 雨
    for a, b in fz.rain():
        absorbed = [s for s in scenes if s["kind"] == "sustain" and s.get("low_ratio", 1) <= 0.35
                    and _overlap(a, b, s["start"], s["end"]) >= 0.5 * (s["end"] - s["start"])]
        for s in absorbed:
            scenes.remove(s)
        new.append(_scene("rain", a, b, None, fz.level_at(a, b), 0.0, "flat", visual="rain",
                          noise=round(float(fz.rows(a, b)[:, COL["noise"]].mean()), 4),
                          source="音+映像" if absorbed else "映像"))
        summary["rain"] += 1

    # 3) 接近
    for a, b in fz.approach():
        absorbed = [s for s in scenes if s["kind"] == "sustain" and s.get("envelope") == "rise"
                    and _overlap(a, b, s["start"], s["end"]) >= 0.5 * (s["end"] - s["start"])]
        lr = float(np.mean([s["low_ratio"] for s in absorbed])) if absorbed else 0.3
        for s in absorbed:
            scenes.remove(s)
        sc = _scene("approach", a, b, None, fz.level_at(b - 1.0, b), lr, "rise", visual="approach", source="音+映像")
        d = fz.direction(b - 0.5)
        if d:
            sc.update(d)
        new.append(sc)
        summary["approach"] += 1

    # 4) 明かりのゆらぎ
    for a, b in fz.flicker():
        new.append(_scene("flicker", a, b, None, fz.level_at(a, b), 0.0, "flat", visual="flicker", source="映像"))
        summary["flicker"] += 1

    # 映像から見つけた場面の時刻は映像の時刻（音と映像のズレを直す時に、ずらさない）
    for s in new:
        s["time_base"] = "video"

    # 5) 方向（瞬間的な出来事）
    out = scenes + new
    for s in out:
        if s["kind"] in ("peak", "peaks", "burst", "low", "scare", "thunder", "flash") and "direction" not in s:
            t = (s.get("peaks") or [s["start"]])[-1 if s["kind"] == "thunder" else 0]
            d = fz.direction(t)
            if d:
                s.update(d)
                if s.get("source") == "音":
                    s["source"] = "音+映像"
                summary["direction"] += 1
    out.sort(key=lambda s: (s["start"], s["kind"]))
    for i, s in enumerate(out, 1):
        s["id"] = i
    return out, summary


def summary_text(summary: dict | None) -> str:
    if not summary:
        return ""
    return (f"雨の場面 {summary.get('rain', 0)} 箇所、雷らしき場面 {summary.get('thunder', 0)} 箇所、"
            f"爆発・閃光 {summary.get('flash_explosion', 0)} 箇所、光だけ {summary.get('flash', 0)} 箇所、"
            f"何かが近づく {summary.get('approach', 0)} 箇所、明かりのゆらぎ {summary.get('flicker', 0)} 箇所、"
            f"方向が分かった動き {summary.get('direction', 0)} 箇所（映像 {summary.get('frames', 0)} コマを解析）")
