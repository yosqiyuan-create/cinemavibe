"""映画の音声を解析して振動台本を自動生成する。

音を3種類に分けます。
- low     : 低音の塊（爆発・地鳴り）  → 背中と腹の下部へ、強く短く
- peak    : 鋭い一瞬のピーク（銃声・打撃）→ 胸まわりへ、鋭く一瞬
- sustain : 長く続く音（雨・環境音）     → 全体へ、弱く長く

台本には「基準値」の強さを書き込みます。効きの調整は再生時のスライダーで行うので、
スライダーを動かしても台本を作り直す必要はありません。
"""
from __future__ import annotations

import os
from typing import Callable, Optional

import numpy as np

from . import layout
from .ffmpeg_util import iter_audio, probe_duration
from .script_format import Event, Script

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
    "sustain_chunk_s": 2.0,
    "sustain_max_std_db": 4.0,
    "silence_dbfs": -55.0,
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


def detect_events(low_db: np.ndarray, rms_db: np.ndarray, hf_db: np.ndarray, p: dict = PARAMS) -> list[Event]:
    events: list[Event] = []
    n = len(rms_db)
    if n == 0:
        return events
    sec = lambda k: k / FPS  # noqa: E731
    audible = rms_db > p["silence_dbfs"]

    # ---- 低音の塊（爆発・地鳴り） ----
    low_thr = np.percentile(low_db[audible], p["low_percentile"]) if audible.any() else np.inf
    low_base = _trailing_mean(low_db, int(FPS))  # 直前1秒
    max_len = int(p["low_max_s"] * FPS)
    min_len = int(p["low_min_s"] * FPS)
    # 低音側は 128ms 窓なので、全体音量も同じ幅でならしてから比べる
    rms_w = _db(np.convolve(10 ** (rms_db / 10), np.ones(7) / 7, mode="same"))
    dominance = low_db - rms_w  # 全体の音に占める低音の割合（銃声・雨の立ち上がりと区別する）
    low_onsets = []
    k = 0
    while k < n:
        if (audible[k] and low_db[k] >= low_thr and low_db[k] - low_base[k] >= p["low_rise_db"]
                and dominance[k:k + 5].mean() >= p["low_dominance_db"]):
            # 立ち上がり直後 0.1 秒の最大値を塊の強さとする
            pk = low_db[k:k + 5].max()
            end = k + 1
            while end < n and end - k < max_len and low_db[end] >= pk - 8.0:
                end += 1
            length = max(end - k, min_len)
            low_onsets.append(k)
            base = int(np.clip(55 + 4.0 * (pk - low_thr), 55, 100))
            for m in layout.ZONE_LOW:
                events.append(Event(m, sec(k), sec(length), int(round(base * layout.LOW_WEIGHT[m])), "low"))
            k += length + int(0.1 * FPS)
            continue
        k += 1

    # ---- 鋭い一瞬のピーク（銃声・打撃） ----
    hf_thr = np.percentile(hf_db[audible], p["peak_percentile"]) if audible.any() else np.inf
    hf_base = _trailing_mean(hf_db, 10)  # 直前0.2秒
    jump = hf_db - hf_base
    refractory = int(0.08 * FPS)
    near_low = np.zeros(n, dtype=bool)  # 爆発の立ち上がりの「バリッ」は胸に回さない
    for o in low_onsets:
        near_low[max(0, o - 5):o + 10] = True
    k = 1
    while k < n:
        if audible[k] and not near_low[k] and hf_db[k] >= hf_thr and jump[k] >= p["peak_jump_db"]:
            j = k + int(np.argmax(hf_db[k:k + 3]))
            base = int(np.clip(60 + 3.0 * (jump[k] - p["peak_jump_db"]) + 2.0 * (hf_db[j] - hf_thr), 60, 100))
            for m in layout.ZONE_PEAK:
                events.append(Event(m, sec(j), p["peak_s"], base, "peak"))
            k = j + refractory
            continue
        k += 1

    # ---- 長く続く音（雨・環境音） ----
    smooth, std = _centered_mean_std(rms_db, int(2 * FPS))
    if audible.any():
        lvl_lo = np.percentile(rms_db[audible], 40)
        lvl_hi = np.percentile(rms_db[audible], 95)
    else:
        lvl_lo, lvl_hi = 0.0, 1.0
    cond = audible & (smooth >= lvl_lo) & (std <= p["sustain_max_std_db"])
    min_run = int(p["sustain_min_s"] * FPS)
    chunk = int(p["sustain_chunk_s"] * FPS)
    k = 0
    while k < n:
        if not cond[k]:
            k += 1
            continue
        e = k
        while e < n and cond[e]:
            e += 1
        if e - k >= min_run:
            s = k
            while s < e:
                t = min(s + chunk, e)
                if e - t < chunk // 2:  # 端数は最後のかたまりに含める
                    t = e
                lvl = float(np.mean(smooth[s:t]))
                norm = np.clip((lvl - lvl_lo) / max(lvl_hi - lvl_lo, 1e-6), 0, 1)
                base = int(round(10 + 25 * norm))
                for m in layout.ZONE_SUSTAIN:
                    events.append(Event(m, sec(s), sec(t - s), base, "sustain"))
                s = t
        k = e
    events.sort(key=lambda ev: (ev.start, ev.motor))
    return events


def analyze_file(path: str, progress: Optional[ProgressFn] = None,
                 should_cancel: Optional[Callable[[], bool]] = None) -> Script:
    if progress:
        progress(0.0, "ffmpeg で音声を取り出しています")
    duration = probe_duration(path)
    total = int(duration * SR)
    low, rms, hf = compute_features(iter_audio(path, SR), total, progress, should_cancel)
    if progress:
        progress(0.96, "音を3種類に振り分け中")
    events = detect_events(low, rms, hf)
    if progress:
        progress(1.0, "完了")
    return Script(
        events=events,
        source_file=os.path.basename(path),
        duration=duration or len(rms) / FPS,
        analysis=dict(PARAMS),
    )
