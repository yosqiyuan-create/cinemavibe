"""台本 → 各瞬間の振動（40モーター分の強さ）への変換と、送信ループ。

同期の考え方:
  映画プレーヤーの再生位置を「唯一の時計」とします。送信ループは毎回
  「いま映画の何秒目か（+ ズレ補正）」を時計に問い合わせ、その瞬間に鳴っているべき
  振動を台本から計算して送るだけです。時刻から毎回計算し直すので、一時停止・再開・
  シーク（早送り/巻き戻し）をしても振動は映像に自動で付いてきます。
"""
from __future__ import annotations

import threading
import time
import traceback
from dataclasses import dataclass
from typing import Callable, Optional

import numpy as np

from .layout import NUM_MOTORS
from .script_format import Script, TYPES

TYPE_IDX = {t: i for i, t in enumerate(TYPES)}  # low=0, peak=1, sustain=2


@dataclass
class Gains:
    """再生時に台本の基準値へ掛けるスライダー値（1.0 = 100%）。"""
    low: float = 1.0
    peak: float = 1.0
    master: float = 1.0


class Timeline:
    def __init__(self, script: Script):
        ev = sorted(script.events, key=lambda e: e.start)
        self.starts = np.array([e.start for e in ev], dtype=np.float64)
        self.ends = np.array([e.start + e.duration for e in ev], dtype=np.float64)
        self.durs = np.array([e.duration for e in ev], dtype=np.float64)
        self.motors = np.array([e.motor for e in ev], dtype=np.int64)
        self.inten = np.array([e.intensity for e in ev], dtype=np.float64)
        self.types = np.array([TYPE_IDX[e.type] for e in ev], dtype=np.int64)
        self.max_dur = float(self.durs.max()) if len(ev) else 0.0

    def frame_at(self, t: float, gains: Gains) -> np.ndarray:
        """時刻 t（秒）に鳴らすべき 40 モーターの強さ (0〜100)。"""
        out = np.zeros(NUM_MOTORS, dtype=np.float64)
        if len(self.starts) == 0 or t < 0:
            return out
        lo = np.searchsorted(self.starts, t - self.max_dur, side="left")
        hi = np.searchsorted(self.starts, t, side="right")
        if hi <= lo:
            return out
        sl = slice(lo, hi)
        active = self.ends[sl] > t
        if not active.any():
            return out
        st = self.starts[sl][active]
        du = self.durs[sl][active]
        mo = self.motors[sl][active]
        it = self.inten[sl][active].copy()
        ty = self.types[sl][active]
        # 低音の塊は「ドン」と来て少し減衰させる（終わりで 60%）
        prog = np.clip((t - st) / du, 0, 1)
        it = np.where(ty == 0, it * (1.0 - 0.4 * prog), it)
        gain = np.choose(ty, [gains.low, gains.peak, 1.0]) * gains.master
        np.maximum.at(out, mo, it * gain)
        return np.clip(out, 0, 100)


class MediaClock:
    """映画プレーヤーの再生位置を、送信スレッドから安全に読めるようにする時計。

    プレーヤーの位置通知は数十ミリ秒おきなので、その間はパソコンの単調時計で補間します。
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._pos = 0.0
        self._mono = time.monotonic()
        self._playing = False
        self._rate = 1.0

    def report(self, pos_s: float, playing: bool, rate: float = 1.0, hard: bool = False):
        now = time.monotonic()
        with self._lock:
            predicted = self._pos + ((now - self._mono) * self._rate if self._playing else 0.0)
            if hard or not playing or not self._playing or abs(predicted - pos_s) > 0.15:
                self._pos = pos_s  # シーク・一時停止・大きなズレはそのまま合わせる
            else:
                self._pos = predicted + 0.1 * (pos_s - predicted)  # 小さな揺れはなめらかに
            self._mono = now
            self._playing = playing
            self._rate = rate

    def now(self) -> tuple[bool, float]:
        with self._lock:
            if self._playing:
                return True, self._pos + (time.monotonic() - self._mono) * self._rate
            return False, self._pos


class HapticEngine:
    """一定間隔で「時計 → 台本 → 送信」を回すスレッド。"""

    def __init__(self, clock: MediaClock, on_error: Callable[[str, str], None]):
        self.clock = clock
        self.on_error = on_error
        self.timeline: Optional[Timeline] = None
        self.gains = Gains()
        self.offset = 0.0  # ズレ補正（秒）。+ で振動を遅らせる
        self.sender = None
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self.last_frame = np.zeros(NUM_MOTORS)
        self._test_until = 0.0
        self._test_fn: Optional[Callable[[float], np.ndarray]] = None

    def set_sender(self, sender):
        with self._lock:
            old, self.sender = self.sender, sender
        if old is not None and old is not sender:
            try:
                old.stop_all()
                old.close()
            except Exception:
                pass

    def set_script(self, script: Optional[Script]):
        self.timeline = Timeline(script) if script else None

    def play_test(self, fn: Callable[[float], np.ndarray], seconds: float):
        self._test_fn = fn
        self._test_until = time.monotonic() + seconds
        self._test_start = time.monotonic()

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="haptic-engine", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)
        s = self.sender
        if s:
            try:
                s.stop_all()
                s.close()
            except Exception:
                pass

    def _run(self):
        was_silent = True
        last_error_at = 0.0
        while not self._stop.is_set():
            tick = 0.025
            try:
                with self._lock:
                    sender = self.sender
                if sender is not None:
                    tick = sender.tick_s
                frame = None
                now = time.monotonic()
                if self._test_fn is not None and now < self._test_until:
                    frame = self._test_fn(now - self._test_start)
                else:
                    self._test_fn = None
                    playing, t = self.clock.now()
                    if playing and self.timeline is not None:
                        frame = self.timeline.frame_at(t - self.offset, self.gains)
                if frame is None or not frame.any():
                    frame = np.zeros(NUM_MOTORS)
                    if not was_silent and sender is not None and sender.is_connected:
                        sender.stop_all()
                    was_silent = True
                else:
                    was_silent = False
                self.last_frame = frame
                if sender is not None and sender.is_connected and not was_silent:
                    sender.send(frame)
            except Exception as ex:  # 送信エラーは窓で全文表示（連発はしない）
                if time.monotonic() - last_error_at > 5:
                    last_error_at = time.monotonic()
                    self.on_error("振動の送信でエラーが起きました", "".join(traceback.format_exception(ex)))
            self._stop.wait(tick)


def test_pattern(t: float) -> np.ndarray:
    """テスト振動: 胸（0〜1秒）→ 腹の下部（1〜2秒）→ 背中（2〜3秒）。"""
    from . import layout

    f = np.zeros(NUM_MOTORS)
    if t < 1.0:
        f[layout.ZONE_PEAK] = 60
    elif t < 2.0:
        f[[m for m in layout.ZONE_LOW if m < 20]] = 60
    elif t < 3.0:
        f[layout.BACK] = 60
    return f
