"""映像の解析: 間引いて取り出したコマから、明るさ・動き・細かいノイズ・色の変化・動きの方向を数値にする。

- 取り出しは ffmpeg（無料）だけで行い、小さな画像（既定 96×54）にしてから numpy で計算します。
- 間引き: 映画全体は 1 秒に base_fps 枚（既定 2 枚）。音の大きな変化（低音・ピーク・驚かし）の前後
  event_window_s 秒（既定 ±2 秒）は event_fps 枚（既定 12 枚）と細かく記録します。
  動きの量・方向は、常に「直前のコマ（1/event_fps 秒前）」との差で計算するので、間引き方で値が変わりません。
- 途中で閉じても、data/cache/ に途中までの結果を残し、次は続きから再開します。

1 コマの記録（列）:
  t        映画の先頭からの秒
  bright   画面全体の明るさ 0〜1
  motion   直前のコマとの動きの量（明るさの差の平均）0〜1
  noise    細かいノイズの量（差のうち細かい粒の成分: 雨・雪・水しぶき）0〜1
  color    色の大きな変化（平均の色の変わり方）0〜1
  fire     炎・爆発の光らしい画素（明るく赤〜橙）の割合 0〜1
  cx, cy   動いた場所の重心（画面の左上 0,0 〜 右下 1,1）
  mass     動いた画素の割合 0〜1
  fdx, fdy 画面全体の動きの向き（位相相関。右・下が +、画面幅に対する割合/コマ）
  flick    直前 1 秒の明るさの細かな揺れ（傾きを除いた標準偏差。間引きに関係なく全コマから計算）
  xing     直前 1 秒に明るさが上下に向きを変えた回数（ちらつきの速さ）
"""
from __future__ import annotations

import hashlib
import json
import math
import threading
import time
from pathlib import Path
from typing import Callable, Optional

import numpy as np

from .. import datastore
from ..logbus import log
from . import ffmpeg_util
from .source import MediaSource

COLUMNS = ("t", "bright", "motion", "noise", "color", "fire", "cx", "cy", "mass", "fdx", "fdy", "flick", "xing")
COL = {c: i for i, c in enumerate(COLUMNS)}

DEFAULTS = {
    "enabled": True,
    "base_fps": 2.0,        # 映画全体の取り出し（1 秒あたりの枚数）
    "event_fps": 12.0,      # 音の大きな変化の前後（方向・時刻を画面に合わせるため細かく）
    "event_window_s": 2.0,  # その「前後」の幅（秒）
    "width": 96,
    "height": 54,
    "before_low_s": 8.0,    # 低音の前を細かく取る幅（雷の光を逃さないため）
}


class VideoCancelled(Exception):
    pass


def settings() -> dict:
    s = datastore.load("settings.json").get("video_analysis", {})
    out = dict(DEFAULTS)
    out.update({k: v for k, v in s.items() if k in DEFAULTS})
    out["base_fps"] = float(min(max(out["base_fps"], 0.5), 10.0))
    out["event_fps"] = float(min(max(out["event_fps"], out["base_fps"]), 30.0))
    out["event_window_s"] = float(min(max(out["event_window_s"], 0.0), 10.0))
    out["width"] = int(min(max(out["width"], 32), 320))
    out["height"] = int(min(max(out["height"], 18), 180))
    out["before_low_s"] = float(min(max(out["before_low_s"], 0.0), 20.0))
    return out


def set_enabled(on: bool):
    d = datastore.load("settings.json")
    d.setdefault("video_analysis", dict(DEFAULTS))["enabled"] = bool(on)
    datastore.save("settings.json", d)


# ---------------------------------------------------------------- 1 コマの計算
def _blur(a: np.ndarray, r: int = 2) -> np.ndarray:
    """箱型のぼかし（(2r+1)×(2r+1)）。"""
    p = np.pad(a, r, mode="edge")
    c = p.cumsum(0).cumsum(1)
    c = np.pad(c, ((1, 0), (1, 0)))
    k = 2 * r + 1
    h, w = a.shape
    s = c[k:k + h, k:k + w] - c[:h, k:k + w] - c[k:k + h, :w] + c[:h, :w]
    return s / (k * k)


class FrameMath:
    def __init__(self, w: int, h: int):
        self.w, self.h = w, h
        self.prev_y: Optional[np.ndarray] = None
        self.prev_rgb: Optional[np.ndarray] = None
        self.prev_f: Optional[np.ndarray] = None
        wy = np.hanning(h)[:, None] * np.hanning(w)[None, :]
        self.win = wy.astype(np.float32)
        self.gx, self.gy = np.meshgrid((np.arange(w) + 0.5) / w, (np.arange(h) + 0.5) / h)
        self.hist: list[float] = []
        self.hist_len = 8

    def _flicker(self, bright: float) -> tuple[float, float]:
        self.hist.append(bright)
        if len(self.hist) > self.hist_len:
            del self.hist[0]
        if len(self.hist) < 4:
            return 0.0, 0.0
        b = np.asarray(self.hist)
        x = np.arange(len(b))
        res = b - np.polyval(np.polyfit(x, b, 1), x)
        d = np.diff(b)
        d = d[np.abs(d) >= 0.002]  # 圧縮のゆらぎ程度の差・変化なしのコマは数えない
        xing = float(np.sum(np.sign(d[1:]) * np.sign(d[:-1]) < 0)) if len(d) > 1 else 0.0
        return float(res.std()), xing

    def features(self, rgb: np.ndarray) -> list[float]:
        rgb = rgb.astype(np.float32) / 255.0
        y = 0.299 * rgb[..., 0] + 0.587 * rgb[..., 1] + 0.114 * rgb[..., 2]
        mean_rgb = rgb.reshape(-1, 3).mean(0)
        bright = float(y.mean())
        r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
        fire = float(((r > 0.6) & (r > g * 1.15) & (g >= b) & (y > 0.45)).mean())
        f = np.fft.rfft2((y - y.mean()) * self.win)
        flick, xing = self._flicker(bright)
        if self.prev_y is None:
            vals = [bright, 0.0, 0.0, 0.0, fire, 0.5, 0.5, 0.0, 0.0, 0.0, flick, xing]
        else:
            d = y - self.prev_y
            ad = np.abs(d)
            motion = float(ad.mean())
            noise = float(np.abs(d - _blur(d, 2)).mean())  # 細かい粒の変化（大きな動きはぼかしで消える）
            color = float(np.linalg.norm(mean_rgb - self.prev_rgb) / np.sqrt(3))
            moved = ad > max(0.04, float(ad.mean() + 2 * ad.std()))
            mass = float(moved.mean())
            if moved.any():
                wgt = ad * moved
                cx = float((wgt * self.gx).sum() / wgt.sum())
                cy = float((wgt * self.gy).sum() / wgt.sum())
            else:
                cx = cy = 0.5
            # 位相相関で画面全体のずれ（前のコマ → 今のコマ）
            cross = f * np.conj(self.prev_f)
            cross /= np.maximum(np.abs(cross), 1e-9)
            corr = np.fft.irfft2(cross, s=y.shape)
            iy, ix = np.unravel_index(int(np.argmax(corr)), corr.shape)
            dy = iy if iy <= self.h // 2 else iy - self.h
            dx = ix if ix <= self.w // 2 else ix - self.w
            if corr.max() < 0.08:  # はっきりしないずれは 0 とする
                dx = dy = 0
            vals = [bright, motion, noise, color, fire, cx, cy, mass, dx / self.w, dy / self.h, flick, xing]
        self.prev_y, self.prev_rgb, self.prev_f = y, mean_rgb, f
        return vals


# ---------------------------------------------------------------- 取り出しの範囲
def event_windows(atoms: dict, window: float, before_low: float = 8.0) -> list[tuple[float, float]]:
    """音の大きな変化（低音・ピーク・驚かし・長く続く音の始まり）の前後。重なりはまとめる。
    低音の前は before_low 秒まで細かく取る（雷: 光が先に来て、音が遅れて来るため）。"""
    ts = [a["t"] for a in atoms.get("peak", [])]
    ts += [a["t"] for a in atoms.get("scare", [])] + [s["start"] for s in atoms.get("sustain", [])]
    spans = [(max(0.0, t - window), t + window) for t in ts]
    spans += [(max(0.0, a["t"] - max(window, before_low)), a["t"] + window) for a in atoms.get("low", [])]
    spans.sort()
    out: list[list[float]] = []
    for a, b in spans:
        if out and a <= out[-1][1]:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return [(a, b) for a, b in out]


def _in_windows(t: float, wins: list[tuple[float, float]], idx: list[int]) -> bool:
    i = idx[0]
    while i < len(wins) and wins[i][1] < t:
        i += 1
    idx[0] = i
    return i < len(wins) and wins[i][0] <= t <= wins[i][1]


def _crop_filter(stereo: str) -> str:
    if stereo == "sbs":
        return "crop=iw/2:ih:0:0,"   # 3D は左目の絵だけで解析
    if stereo == "tab":
        return "crop=iw:ih/2:0:0,"
    return ""


def _cache_path(cid: str, cfg: dict, stereo: str, wins: list) -> Path:
    key = json.dumps([cfg["base_fps"], cfg["event_fps"], cfg["event_window_s"], cfg["width"], cfg["height"],
                      cfg["before_low_s"],
                      stereo, hashlib.sha1(json.dumps(wins).encode()).hexdigest()[:10], 2])
    h = hashlib.sha1(key.encode()).hexdigest()[:12]
    d = datastore.data_dir() / "cache"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{cid[:16]}_video_{h}.npz"


def _save(path: Path, rows: list, done_until: float, complete: bool):
    tmp = path.with_name(path.stem + ".tmp.npz")
    np.savez_compressed(tmp, rows=np.asarray(rows, dtype=np.float32).reshape(-1, len(COLUMNS)),
                        done_until=np.float64(done_until), complete=np.bool_(complete))
    tmp.replace(path)


def load_cached(path: Path):
    if not path.exists():
        return None, 0.0, False
    try:
        z = np.load(path)
        return z["rows"].tolist(), float(z["done_until"]), bool(z["complete"])
    except Exception as ex:  # noqa: BLE001 壊れた途中結果は捨ててやり直す
        log.warn("映像解析", f"途中結果を読めないのでやり直します: {path.name}（{ex}）")
        return None, 0.0, False


# ---------------------------------------------------------------- 本体
def analyze_video(source: MediaSource, duration: float, atoms: dict, stereo: str = "2d",
                  progress: Optional[Callable[[float, str], None]] = None,
                  should_cancel: Optional[Callable[[], bool]] = None, cfg: dict | None = None) -> np.ndarray:
    """映像の特徴（COLUMNS の列を持つ配列）を返す。途中結果は data/cache/ に残し、次回は続きから。"""
    cfg = cfg or settings()
    w, h = cfg["width"], cfg["height"]
    fps = cfg["event_fps"]
    base_every = max(1, int(round(fps / cfg["base_fps"])))
    wins = event_windows(atoms, cfg["event_window_s"], cfg["before_low_s"])
    cache = _cache_path(source.content_id(), cfg, stereo, wins)
    rows, done_until, complete = load_cached(cache)
    if complete and rows is not None:
        log.info("映像解析", f"前回の映像解析の結果を使います（{len(rows)} コマ）")
        return np.asarray(rows, dtype=np.float32).reshape(-1, len(COLUMNS))
    rows = rows or []
    # 再開: 済んだ所の少し手前から取り出し直す（直前のコマとの差・直前 1 秒の揺れを正しく計算し直すため、
    # 手前 2 秒は計算だけして記録しない）
    keep_from = max(0.0, done_until - 0.5) if rows else 0.0
    start = max(0.0, keep_from - 2.0) if rows else 0.0
    start = math.floor(start * fps) / fps  # コマの刻みに合わせる（最初からやった時と同じ時刻のコマになる）
    if rows:
        rows = [r for r in rows if r[0] < keep_from]
        log.info("映像解析", f"前回の続き（{keep_from:.0f} 秒）から再開します")
    vf = f"{_crop_filter(stereo)}fps={fps},scale={w}:{h}:flags=area,format=rgb24"
    # 再開時は「出力側」で飛ばす（先頭から読み、済んだ所は ffmpeg の中で捨てる）。コマの選ばれ方が
    # 最初からやった時と全く同じになり、続きからでも結果が変わらない。ISO（標準入力）でも同じ方法で動く。
    skip = ["-ss", f"{start:.3f}"] if start else []
    out = ["-map", "0:v:0", "-an", "-sn", "-dn", "-vf", vf] + skip + ["-f", "rawvideo", "-pix_fmt", "rgb24",
                                                                     "-loglevel", "error", "-"]
    log.info("映像解析", f"開始: 全体 {cfg['base_fps']:g} 枚/秒・音の変化の前後 ±{cfg['event_window_s']:g} 秒は "
                        f"{fps:g} 枚/秒（{w}×{h}）、細かく取る区間 {len(wins)} か所")
    proc = ffmpeg_util.run(source, out)
    err_lines: list[bytes] = []
    th = threading.Thread(target=lambda: err_lines.extend(iter(proc.stderr.readline, b"")), daemon=True)
    th.start()
    fm = FrameMath(w, h)
    fm.hist_len = max(4, int(round(fps)))  # 1 秒分
    size = w * h * 3
    n = 0
    t0 = start
    widx = [0]
    last_save = time.monotonic()
    last_t = start
    got = False
    try:
        while True:
            if should_cancel and should_cancel():
                raise VideoCancelled()
            buf = proc.stdout.read(size)
            if len(buf) < size:
                break
            got = True
            t = t0 + n / fps
            n += 1
            vals = fm.features(np.frombuffer(buf, dtype=np.uint8).reshape(h, w, 3))
            if t < keep_from:  # 済んだ所は記録しない（ISO は先頭から流れてくる。直前のコマの計算だけ行う）
                continue
            last_t = t
            if int(round(t * fps)) % base_every == 0 or _in_windows(t, wins, widx):
                rows.append([round(t, 3)] + [round(v, 5) for v in vals])
            if progress and duration:
                progress(min(0.99, t / duration), "映像を解析中")
            if time.monotonic() - last_save > 20:
                _save(cache, rows, last_t, False)
                last_save = time.monotonic()
    except VideoCancelled:
        _save(cache, rows, last_t, False)
        log.info("映像解析", f"中断しました（{last_t:.0f} 秒まで保存。次は続きから）")
        raise
    finally:
        try:
            proc.stdout.close()
        except Exception:
            pass
        if proc.poll() is None:
            proc.kill()
        rc = proc.wait()
        th.join(timeout=2)
    err = b"".join(err_lines).decode("utf-8", "replace").strip()
    if not got and not rows:
        raise ffmpeg_util.FFmpegError(
            "映像を取り出せませんでした（映像の解析）。\n"
            "対処: 映像の無いファイルの場合は「映像も解析する」を外すと音だけで台本を作れます。\n\n"
            f"ffmpeg の終了コード: {rc}\n{err}\n\nコマンド: {' '.join(getattr(proc, 'cmdline', []))}")
    if rc not in (0, None) and err:
        log.warn("映像解析", f"ffmpeg の警告（終了コード {rc}）: {err[:500]}")
    _save(cache, rows, last_t, True)
    log.info("映像解析", f"完了: {len(rows)} コマを記録（{last_t:.0f} 秒まで）")
    return np.asarray(rows, dtype=np.float32).reshape(-1, len(COLUMNS))
