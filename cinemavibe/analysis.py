"""映画の音声を解析して「音の粒」（低音の塊・鋭いピーク・長く続く音・静寂・驚かし）を見つける。

音の種類分けは音響特徴（低音の量・ピークの鋭さ・持続時間・音量の変化）からの推定です。
場面の意味を理解するものではないので、誤判定は起こる前提です（相談と鑑賞後の修正で補います）。
"""
from __future__ import annotations

import os
from typing import Callable, Optional

import numpy as np


SR = 8000            # 解析用サンプリング周波数（低音とアタック検出には十分）
HOP = 160            # 20ms ごとに1コマ
FPS = SR / HOP       # 50 コマ/秒
WIN = 1024           # 低音帯域用 FFT 窓（128ms）
LOW_BAND = (20.0, 150.0)

PARAMS = {
    "sample_rate": SR,
    "frame_ms": 1000 * HOP / SR,
    "low_band_hz": list(LOW_BAND),
    "low_rise_db": 6.0,
    "low_dominance_db": -8.0,
    "low_percentile": 85,
    "low_max_s": 0.6,
    "low_min_s": 0.15,
    "peak_jump_db": 10.0,
    "peak_percentile": 90,
    "peak_s": 0.07,
    "sustain_min_s": 2.0,
    "sustain_max_std_db": 4.0,
    "silence_dbfs": -55.0,
    "quiet_percentile": 25,
    "quiet_min_s": 4.0,
    "scare_jump_db": 16.0,
    "scare_min_level": 0.6,
}

ProgressFn = Callable[[float, str], None]


class Cancelled(Exception):
    pass


def _db(x: np.ndarray) -> np.ndarray:
    return 10.0 * np.log10(np.maximum(x, 1e-12))


def compute_features(chunks, total_samples: int = 0, progress: Optional[ProgressFn] = None,
                     should_cancel: Optional[Callable[[], bool]] = None):
    """音声チャンク列から 20ms ごとの特徴量 (低音エネルギー, 全体RMS, 高域アタック) を求める。"""
    win = np.hanning(WIN).astype(np.float32)
    freqs = np.fft.rfftfreq(WIN, 1.0 / SR)
    band = (freqs >= LOW_BAND[0]) & (freqs <= LOW_BAND[1])
    half = WIN // 2
    buf = np.zeros(half, dtype=np.float32)  # 先頭の窓の左半分は無音で埋める
    prev_last = np.float32(0.0)
    low_l, rms_l, hf_l = [], [], []
    seen = 0

    def process(buf, final=False):
        nonlocal prev_last
        if len(buf) < WIN:
            return buf
        n = (len(buf) - WIN) // HOP + 1
        frames = np.lib.stride_tricks.sliding_window_view(buf, WIN)[::HOP][:n]
        spec = np.abs(np.fft.rfft(frames * win, axis=1)) ** 2
        low = spec[:, band].sum(axis=1) / (win.sum() ** 2)
        # コマ k の中身は buf[half + k*HOP : half + (k+1)*HOP]
        body = buf[half: half + n * HOP]
        if len(body) < n * HOP:
            body = np.pad(body, (0, n * HOP - len(body)))
        hops = body.reshape(n, HOP)
        rms = (hops ** 2).mean(axis=1)
        d = np.diff(np.concatenate([[prev_last], body])).reshape(n, HOP)
        hf = (d ** 2).mean(axis=1)
        prev_last = body[-1]
        low_l.append(low)
        rms_l.append(rms)
        hf_l.append(hf)
        return buf[n * HOP:]

    for chunk in chunks:
        if should_cancel and should_cancel():
            raise Cancelled()
        seen += len(chunk)
        buf = np.concatenate([buf, chunk])
        buf = process(buf)
        if progress and total_samples:
            progress(min(0.95, seen / total_samples), "音声を解析中")
    # 末尾：最後のコマが窓に収まるよう無音を足す
    if seen:
        need = half + HOP
        buf = np.concatenate([buf, np.zeros(need, dtype=np.float32)])
        buf = process(buf)
    n_frames = int(np.ceil(seen / HOP))
    low = np.concatenate(low_l)[:n_frames] if low_l else np.zeros(0)
    rms = np.concatenate(rms_l)[:n_frames] if rms_l else np.zeros(0)
    hf = np.concatenate(hf_l)[:n_frames] if hf_l else np.zeros(0)
    return _db(low), _db(rms), _db(hf)


def _trailing_mean(x: np.ndarray, n: int) -> np.ndarray:
    """各コマの「直前 n コマ」の平均（自分自身は含まない）。"""
    c = np.concatenate([[0.0], np.cumsum(x, dtype=np.float64)])
    idx = np.arange(len(x))
    lo = np.maximum(idx - n, 0)
    cnt = np.maximum(idx - lo, 1)
    out = (c[idx] - c[lo]) / cnt
    out[0] = x[0]
    return out


def _centered_mean_std(x: np.ndarray, n: int):
    c1 = np.concatenate([[0.0], np.cumsum(x, dtype=np.float64)])
    c2 = np.concatenate([[0.0], np.cumsum(x.astype(np.float64) ** 2)])
    idx = np.arange(len(x))
    lo = np.clip(idx - n // 2, 0, len(x))
    hi = np.clip(idx + n // 2 + 1, 0, len(x))
    cnt = hi - lo
    mean = (c1[hi] - c1[lo]) / cnt
    var = np.maximum((c2[hi] - c2[lo]) / cnt - mean ** 2, 0)
    return mean, np.sqrt(var)


def _norm_level(db: np.ndarray, audible: np.ndarray):
    if not audible.any():
        return np.zeros_like(db), (0.0, 1.0)
    lo = float(np.percentile(db[audible], 10))
    hi = float(np.percentile(db[audible], 99.5))
    return np.clip((db - lo) / max(hi - lo, 1e-6), 0, 1), (lo, hi)


def detect_atoms(low_db: np.ndarray, rms_db: np.ndarray, hf_db: np.ndarray, p: dict | None = None) -> dict:
    """特徴量 → 音の粒。時刻は秒。level は映画全体の中での相対的な大きさ 0〜1。"""
    p = dict(PARAMS, **(p or {}))
    n = len(rms_db)
    out = {"low": [], "peak": [], "sustain": [], "quiet": [], "scare": [], "fps": FPS, "frames": n}
    if n == 0:
        return out
    sec = lambda k: k / FPS  # noqa: E731
    audible = rms_db > p["silence_dbfs"]
    level, _ = _norm_level(_db(np.convolve(10 ** (rms_db / 10), np.ones(5) / 5, mode="same")), audible)
    rms_w = _db(np.convolve(10 ** (rms_db / 10), np.ones(7) / 7, mode="same"))
    dominance = low_db - rms_w
    low_ratio = np.clip((dominance + 20.0) / 20.0, 0, 1)  # 低音の割合 0〜1（-20dB→0, 0dB→1）
    out["level_curve"] = [round(float(x), 3) for x in level[:: int(FPS)]]  # 1秒ごと（シーン判定の補助）
    out["level_10hz"] = [round(float(x), 3) for x in level[:: int(FPS // 10)]]  # 0.1 秒ごと（映像との突き合わせ用）

    # ---- 低音の塊 ----
    low_thr = np.percentile(low_db[audible], p["low_percentile"]) if audible.any() else np.inf
    low_base = _trailing_mean(low_db, int(FPS))
    max_len = int(p["low_max_s"] * FPS)
    min_len = int(p["low_min_s"] * FPS)
    k = 0
    while k < n:
        if (audible[k] and low_db[k] >= low_thr and low_db[k] - low_base[k] >= p["low_rise_db"]
                and dominance[k:k + 5].mean() >= p["low_dominance_db"]):
            pk = low_db[k:k + 5].max()
            end = k + 1
            while end < n and end - k < max_len * 4 and low_db[end] >= pk - 8.0:
                end += 1
            length = max(end - k, min_len)
            out["low"].append({"t": sec(k), "dur": sec(length), "level": float(level[k:k + length].max()),
                               "low_ratio": float(low_ratio[k:k + length].mean()),
                               "strength": float(np.clip((pk - low_thr) / 12.0, 0, 1))})
            k += length + int(0.1 * FPS)
            continue
        k += 1
    low_on = np.zeros(n, dtype=bool)
    for a in out["low"]:
        o = int(a["t"] * FPS)
        low_on[max(0, o - 5):o + 10] = True

    # ---- 鋭いピーク ----
    hf_thr = np.percentile(hf_db[audible], p["peak_percentile"]) if audible.any() else np.inf
    jump = hf_db - _trailing_mean(hf_db, 10)
    refractory = int(0.06 * FPS)
    k = 1
    while k < n:
        if audible[k] and not low_on[k] and hf_db[k] >= hf_thr and jump[k] >= p["peak_jump_db"]:
            j = k + int(np.argmax(hf_db[k:k + 3]))
            out["peak"].append({"t": sec(j), "level": float(level[j]), "low_ratio": float(low_ratio[j]),
                                "sharp": float(np.clip((jump[k] - p["peak_jump_db"]) / 15.0, 0, 1))})
            k = j + refractory
            continue
        k += 1

    # ---- 驚かし（急な大音量） ----
    base2 = _trailing_mean(rms_db, int(2 * FPS))
    k = int(FPS)
    while k < n:
        if level[k] >= p["scare_min_level"] and rms_db[k] - base2[k] >= p["scare_jump_db"]:
            out["scare"].append({"t": sec(k), "level": float(level[k]), "jump": float(rms_db[k] - base2[k])})
            k += int(2 * FPS)
            continue
        k += 1

    # ---- 長く続く音 ----
    smooth, std = _centered_mean_std(rms_db, int(2 * FPS))
    lvl_lo = np.percentile(rms_db[audible], 40) if audible.any() else 0.0
    cond = audible & (smooth >= lvl_lo) & (std <= p["sustain_max_std_db"])
    min_run = int(p["sustain_min_s"] * FPS)
    k = 0
    while k < n:
        if not cond[k]:
            k += 1
            continue
        e = k
        while e < n and cond[e]:
            e += 1
        if e - k >= min_run:
            seg = smooth[k:e]
            q = max(1, len(seg) // 4)
            rise = float(seg[-q:].mean() - seg[:q].mean())
            out["sustain"].append({"start": sec(k), "end": sec(e), "level": float(level[k:e].mean()),
                                   "low_ratio": float(low_ratio[k:e].mean()), "rise_db": rise,
                                   "std_db": float(std[k:e].mean())})
        k = e

    # ---- 静寂（ホラーの「気配」や「無振動の間」に使う） ----
    q_thr = np.percentile(rms_db[audible], p["quiet_percentile"]) if audible.any() else -200
    quiet = (rms_db <= q_thr) | ~audible
    quiet_s = np.convolve(quiet.astype(float), np.ones(int(FPS)) / FPS, mode="same") > 0.8
    min_q = int(p["quiet_min_s"] * FPS)
    k = 0
    while k < n:
        if not quiet_s[k]:
            k += 1
            continue
        e = k
        while e < n and quiet_s[e]:
            e += 1
        if e - k >= min_q:
            out["quiet"].append({"start": sec(k), "end": sec(e)})
        k = e
    return out


def analyze_audio(chunks, total_samples: int = 0, progress: Optional[ProgressFn] = None,
                  should_cancel: Optional[Callable[[], bool]] = None, params: dict | None = None) -> dict:
    low, rms, hf = compute_features(chunks, total_samples, progress, should_cancel)
    atoms = detect_atoms(low, rms, hf, params)
    atoms["duration"] = len(rms) / FPS
    return atoms
