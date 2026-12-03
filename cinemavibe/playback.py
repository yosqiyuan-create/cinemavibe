"""台本 → 各瞬間の振動（デバイスごとのモーターの強さ）への変換と、送信ループ。

同期の考え方:
  映画プレーヤーの再生位置を「唯一の時計」とします。送信ループは毎回
  「いま映画の何秒目か（+ ズレ補正）」を時計に問い合わせ、その瞬間に鳴っているべき
  振動を台本から計算して送るだけです。時刻から毎回計算し直すので、一時停止・再開・
  シークをしても振動は映像に自動で付いてきます。
  持っていない・繋がっていないデバイス（腕・足）への指示は無視し、残りだけで再生します。
"""
from __future__ import annotations

import threading
import time
import traceback
from dataclasses import dataclass
from typing import Callable, Optional

import numpy as np

from .script_format import TYPES, Script

TYPE_IDX = {t: i for i, t in enumerate(TYPES)}  # low=0, peak=1, sustain=2


@dataclass
class Gains:
    """再生時に台本の基準値へ掛けるスライダー値（1.0 = 100%）。"""
    low: float = 1.0
    peak: float = 1.0
    master: float = 1.0


class _DevTimeline:
    def __init__(self, evs, n):
        evs = sorted(evs, key=lambda e: e.start)
        self.n = n
        self.starts = np.array([e.start for e in evs], dtype=np.float64)
        self.durs = np.array([e.duration for e in evs], dtype=np.float64)
        self.ends = self.starts + self.durs
        self.motors = np.array([e.motor for e in evs], dtype=np.int64)
        self.inten = np.array([e.intensity for e in evs], dtype=np.float64)
        self.types = np.array([TYPE_IDX[e.type] for e in evs], dtype=np.int64)
        self.cond = [tuple(e.if_missing) for e in evs]
        self.has_cond = np.array([bool(c) for c in self.cond], dtype=bool)
        self.max_dur = float(self.durs.max()) if len(evs) else 0.0


class Timeline:
    def __init__(self, script: Script, counts: dict | None = None):
        counts = dict(counts or {})
        for d, n in (script.layout.get("motors") or {}).items():
            counts.setdefault(d, n)
        by_dev: dict = {}
        for e in script.events:
            by_dev.setdefault(e.device, []).append(e)
        self.devices = {}
        for d, evs in by_dev.items():
            n = max(counts.get(d, 0), max(e.motor for e in evs) + 1)
            self.devices[d] = _DevTimeline(evs, n)

    def frame_at(self, t: float, gains: Gains, present: Optional[set] = None) -> dict[str, np.ndarray]:
        """時刻 t（秒）に鳴らすべき強さ (0〜100)。present: 繋がっているデバイス（None なら全部）。"""
        out = {}
        for d, tl in self.devices.items():
            if present is not None and d not in present:
                continue
            f = np.zeros(tl.n, dtype=np.float64)
            out[d] = f
            if len(tl.starts) == 0 or t < 0:
                continue
            lo = np.searchsorted(tl.starts, t - tl.max_dur, side="left")
            hi = np.searchsorted(tl.starts, t, side="right")
            if hi <= lo:
                continue
            idx = np.arange(lo, hi)
            idx = idx[tl.ends[idx] > t]
            if len(idx) == 0:
                continue
            if tl.has_cond[idx].any():
                # 代用イベントは「元のデバイスが繋がっていない時」だけ鳴らす
                keep = [i for i in idx if not tl.has_cond[i]
                        or (present is not None and not (set(tl.cond[i]) & present))]
                idx = np.array(keep, dtype=np.int64)
                if len(idx) == 0:
                    continue
            st, du, it, ty = tl.starts[idx], tl.durs[idx], tl.inten[idx].copy(), tl.types[idx]
            prog = np.clip((t - st) / du, 0, 1)
            it = np.where((ty == 0) & (du <= 1.0), it * (1.0 - 0.4 * prog), it)  # 低音の塊は少し減衰
            gain = np.choose(ty, [gains.low, gains.peak, 1.0]) * gains.master
            np.maximum.at(f, tl.motors[idx], it * gain)
            np.clip(f, 0, 100, out=f)
        return out


class MediaClock:
    """映画プレーヤーの再生位置を、送信スレッドから安全に読めるようにする時計。"""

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
                self._pos = pos_s
            else:
                self._pos = predicted + 0.1 * (pos_s - predicted)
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
        self.enabled = True  # False = 再生だけ（振動なし）
        self.sender = None
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self.last_frame: dict[str, np.ndarray] = {}
        self._test_until = 0.0
        self._test_fn = None
        self._test_start = 0.0

    def set_sender(self, sender):
        with self._lock:
            old, self.sender = self.sender, sender
        if old is not None and old is not sender:
            try:
                old.stop_all()
                old.close()
            except Exception:
                pass

    def set_script(self, script: Optional[Script], counts: dict | None = None):
        self.timeline = Timeline(script, counts) if script else None

    def play_test(self, fn, seconds: float):
        self._test_fn = fn
        self._test_start = time.monotonic()
        self._test_until = self._test_start + seconds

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
                present = None
                if sender is not None:
                    tick = sender.tick_s
                    present = sender.present_devices() if sender.is_connected else set()
                frames: dict = {}
                now = time.monotonic()
                if self._test_fn is not None and now < self._test_until:
                    frames = self._test_fn(now - self._test_start)
                    if present is not None:
                        frames = {d: f for d, f in frames.items() if d in present}
                else:
                    self._test_fn = None
                    playing, t = self.clock.now()
                    if self.enabled and playing and self.timeline is not None:
                        frames = self.timeline.frame_at(t - self.offset, self.gains, present)
                active = any(f.any() for f in frames.values())
                self.last_frame = frames
                if not active:
                    if not was_silent and sender is not None and sender.is_connected:
                        sender.stop_all()
                    was_silent = True
                else:
                    was_silent = False
                    if sender is not None and sender.is_connected:
                        sender.send(frames)
            except Exception as ex:  # 送信エラーは窓で全文表示（連発はしない）
                if time.monotonic() - last_error_at > 5:
                    last_error_at = time.monotonic()
                    self.on_error("振動の送信でエラーが起きました", "".join(traceback.format_exception(ex)))
            self._stop.wait(tick)


def test_pattern(t: float) -> dict:
    """テスト振動: 胸 → 腹の下部 → 背中 → 左腕 → 右腕 → 左足 → 右足（各0.8秒）。"""
    from .devices import Layout

    lay = Layout.load()
    steps = [["胸"], ["腹の下部"], ["背中"], ["左腕"], ["右腕"], ["左足"], ["右足"]]
    i = int(t / 0.8)
    frames = {d: np.zeros(lay.count(d)) for d in lay.motors}
    if i < len(steps):
        for m in lay.resolve(steps[i]):
            frames[m.device][m.index] = 60
    return frames


TEST_SECONDS = 0.8 * 7
