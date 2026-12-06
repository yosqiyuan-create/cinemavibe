"""映像の解析: 間引いて取り出したコマから、明るさ・動き・細かいノイズ・色の変化・動きの方向を数値にする。

- 取り出しは ffmpeg（無料）だけで行い、小さな画像（既定 96×54）にしてから numpy で計算します。
- 間引き: 映画全体は 1 秒に base_fps 枚（既定 2 枚）。音の大きな変化（低音・ピーク・驚かし）の前後
  event_window_s 秒（既定 ±2 秒）は event_fps 枚（既定 12 枚）と細かく記録します。
  動きの量・方向は、常に「直前のコマ（1/event_fps 秒前）」との差で計算するので、間引き方で値が変わりません。
- 途中で閉じても、data/cache/ に途中までの結果を残し、次は続きから再開します。
- 速さ（v1.4 で計測: 4K の HEVC 10bit 映画では、時間のほぼ全部が 4K の絵を ffmpeg で読み解く所でした）:
  映画を区間（既定 300 秒）に分け、ffmpeg を並べて同時に動かします（既定は最大 6 本）。
  Mac ではハードウェアの読み解き（VideoToolbox）を使います（使えない形式は ffmpeg が自動でソフトに戻します）。
  各区間は手前 2 秒から読み、直前のコマとの差・直前 1 秒の揺れを計算し直してから記録するので、
  区間に分けても 1 本で通した時と同じ時刻のコマ・同じ値になります。ISO（標準入力で流し込む）は区間に分けず 1 本で読みます。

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
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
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
    "piece_s": 300.0,       # 並べて読む区間の長さ（秒）
    "workers": 0,           # 同時に動かす ffmpeg の数（0 = 自動: コア数まで、最大 6）
    "hwaccel": True,        # Mac のハードウェアの読み解き（VideoToolbox）を使う
}
WARMUP_S = 2.0  # 区間の手前から読んで、差と揺れを計算し直す幅（記録はしない）
STALL_S = 60.0  # ffmpeg からこれだけ絵が届かなければ、止まったとみなして止め、読み直す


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
    out["piece_s"] = float(min(max(out["piece_s"], 2.0), 3600.0))
    out["workers"] = int(min(max(out["workers"], 0), 32))
    out["hwaccel"] = bool(out["hwaccel"])
    return out


def worker_count(cfg: dict) -> int:
    return cfg["workers"] or max(1, min(6, os.cpu_count() or 2))


def hw_args(cfg: dict) -> list[str]:
    """ハードウェアの読み解き。対応しない形式・機械では ffmpeg が自動でソフトの読み解きに戻る。"""
    return ["-hwaccel", "videotoolbox"] if cfg.get("hwaccel") and sys.platform == "darwin" else []


def pieces(duration: float, piece_s: float) -> list[tuple[float, float]]:
    """映画を区間 [a, b) に分ける（最後の区間は終わりの先まで）。"""
    n = max(1, int(math.ceil(max(duration, 0.0) / piece_s)))
    out = [(round(i * piece_s, 3), round((i + 1) * piece_s, 3)) for i in range(n)]
    out[-1] = (out[-1][0], max(out[-1][1], duration + 1.0))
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
                      stereo, hashlib.sha1(json.dumps(wins).encode()).hexdigest()[:10], 3])
    h = hashlib.sha1(key.encode()).hexdigest()[:12]
    d = datastore.data_dir() / "cache"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{cid[:16]}_video_{h}.npz"


def _save(path: Path, rows: list, done_until: float, complete: bool, done_pieces=()):
    """done_until: 済んだ秒数。done_pieces: 済んだ区間 [a, b) の一覧（区間に分けて読んだ時）。"""
    tmp = path.with_name(path.stem + ".tmp.npz")
    np.savez_compressed(tmp, rows=np.asarray(rows, dtype=np.float32).reshape(-1, len(COLUMNS)),
                        done_until=np.float64(done_until), complete=np.bool_(complete),
                        done_pieces=np.asarray(list(done_pieces), dtype=np.float64).reshape(-1, 2))
    tmp.replace(path)


def _load(path: Path):
    if not path.exists():
        return None, 0.0, False, []
    try:
        z = np.load(path)
        dp = [tuple(x) for x in z["done_pieces"].tolist()] if "done_pieces" in z.files else []
        return z["rows"].tolist(), float(z["done_until"]), bool(z["complete"]), dp
    except Exception as ex:  # noqa: BLE001 壊れた途中結果は捨ててやり直す
        log.warn("映像解析", f"途中結果を読めないのでやり直します: {path.name}（{ex}）")
        return None, 0.0, False, []


def load_cached(path: Path):
    rows, done, complete, _ = _load(path)
    return rows, done, complete


# ---------------------------------------------------------------- 本体
def analyze_video(source: MediaSource, duration: float, atoms: dict, stereo: str = "2d",
                  progress: Optional[Callable[[float, str], None]] = None,
                  should_cancel: Optional[Callable[[], bool]] = None, cfg: dict | None = None) -> np.ndarray:
    """映像の特徴（COLUMNS の列を持つ配列）を返す。途中結果は data/cache/ に残し、次回は続きから。
    ファイルは区間に分けて並べて読む。ISO（標準入力）は 1 本で読む。"""
    cfg = cfg or settings()
    if source.is_iso or not duration:
        return _analyze_stream(source, duration, atoms, stereo, progress, should_cancel, cfg)
    return _analyze_pieces(source, duration, atoms, stereo, progress, should_cancel, cfg)


def _features_from(proc, fm: FrameMath, size: int, w: int, h: int, cancelled, on_frame):
    """ffmpeg の出力を 1 コマずつ読んで特徴を計算し、on_frame(n, vals) に渡す。読めたコマ数を返す。"""
    n = 0
    while True:
        if cancelled():
            raise VideoCancelled()
        buf = proc.stdout.read(size)
        if len(buf) < size:
            if cancelled():  # 中断で ffmpeg を止めた時
                raise VideoCancelled()
            return n
        on_frame(n, fm.features(np.frombuffer(buf, dtype=np.uint8).reshape(h, w, 3)))
        n += 1


def _run_piece(source: MediaSource, a: float, b: float, cfg: dict, stereo: str, wins, hw: list[str],
               cancelled, seen: dict, key) -> tuple[list, int, str, bool]:
    """区間 [a, b) を読む。手前 WARMUP_S 秒は計算だけ（記録しない）。
    戻り値: (行, 読めたコマ数, ffmpeg のエラー, 止まったか)。
    見張り: 中断したら ffmpeg をすぐ止める。STALL_S 秒 絵が届かなければ ffmpeg を止めて「止まった」と返す
    （読み込みで待ち続けて、変換も中断もできなくなるのを防ぐ）。"""
    w, h, fps = cfg["width"], cfg["height"], cfg["event_fps"]
    base_every = max(1, int(round(fps / cfg["base_fps"])))
    start = math.floor(max(0.0, a - WARMUP_S) * fps) / fps  # コマの刻み（1/fps 秒）に合わせる
    length = b - start + 1.0 / fps
    vf = f"{_crop_filter(stereo)}fps={fps}:start_time=0,scale={w}:{h}:flags=area,format=rgb24"
    pre = hw + ["-ss", f"{start:.3f}", "-t", f"{length:.3f}"]
    out = ["-map", "0:v:0", "-an", "-sn", "-dn", "-vf", vf, "-f", "rawvideo", "-pix_fmt", "rgb24", "-loglevel", "error", "-"]
    proc = ffmpeg_util.run(source, out, pre_args=pre)
    err_lines: list[bytes] = []
    th = threading.Thread(target=lambda: err_lines.extend(iter(proc.stderr.readline, b"")), daemon=True)
    th.start()
    fm = FrameMath(w, h)
    fm.hist_len = max(4, int(round(fps)))
    rows: list = []
    widx = [0]
    last = [time.monotonic()]
    stalled = [False]
    finished = threading.Event()

    def watch():
        while not finished.wait(0.5):
            if cancelled() or time.monotonic() - last[0] > STALL_S:
                stalled[0] = not cancelled()
                if proc.poll() is None:
                    proc.kill()
                return

    threading.Thread(target=watch, daemon=True).start()

    def on_frame(n, vals):
        last[0] = time.monotonic()
        t = start + n / fps
        seen[key] = min(t, b) - a
        if a <= t < b and (int(round(t * fps)) % base_every == 0 or _in_windows(t, wins, widx)):
            rows.append([round(t, 3)] + [round(v, 5) for v in vals])

    try:
        n = _features_from(proc, fm, w * h * 3, w, h, cancelled, on_frame)
    finally:
        finished.set()
        try:
            proc.stdout.close()
        except Exception:
            pass
        if proc.poll() is None:
            proc.kill()
        rc = proc.wait()
        th.join(timeout=2)
    err = b"".join(err_lines).decode("utf-8", "replace").strip()
    log.output(err, rc)
    return rows, n, (f"終了コード {rc}: {err}" if rc not in (0, None) and err else ""), stalled[0]


def _analyze_pieces(source, duration, atoms, stereo, progress, should_cancel, cfg) -> np.ndarray:
    w, h, fps = cfg["width"], cfg["height"], cfg["event_fps"]
    wins = event_windows(atoms, cfg["event_window_s"], cfg["before_low_s"])
    cache = _cache_path(source.content_id(), cfg, stereo, wins)
    rows, _, complete, done_list = _load(cache)
    if complete and rows is not None:
        log.info("映像解析", f"前回の映像解析の結果を使います（{len(rows)} コマ）")
        return np.asarray(rows, dtype=np.float32).reshape(-1, len(COLUMNS))
    all_pieces = pieces(duration, cfg["piece_s"])
    done = {p for p in all_pieces if p in set(done_list)}
    piece_rows: dict = {p: [] for p in done}
    for r in rows or []:
        for p in done:
            if p[0] <= r[0] < p[1]:
                piece_rows[p].append(r)
                break
    todo = [p for p in all_pieces if p not in done]
    if done:
        log.info("映像解析", f"前回の続きから再開します（{len(done)} / {len(all_pieces)} 区間は済み）")
    nw = min(worker_count(cfg), len(todo)) or 1
    hw = hw_args(cfg)
    log.info("映像解析", f"開始: 全体 {cfg['base_fps']:g} 枚/秒・音の変化の前後 ±{cfg['event_window_s']:g} 秒は "
                        f"{fps:g} 枚/秒（{w}×{h}）、細かく取る区間 {len(wins)} か所。"
                        f"映画を {len(all_pieces)} 区間に分け、{nw} 本同時に読みます"
                        f"（{'ハードウェアの読み解き' if hw else 'ソフトの読み解き'}）")
    stop = threading.Event()
    cancelled = lambda: stop.is_set()  # noqa: E731
    seen: dict = {}
    errors: list[str] = []
    t_start = time.monotonic()

    def job(p):
        r, n, err, stalled = _run_piece(source, p[0], p[1], cfg, stereo, wins, hw, cancelled, seen, p)
        if stalled or (n == 0 and hw and p[0] < duration - 1.0):  # 止まった・読めなかった時は、ソフトで読み直す
            why = f"{STALL_S:.0f} 秒 絵が届かなかった" if stalled else "読めなかった"
            log.warn("映像解析", f"{p[0]:.0f} 秒からの区間を{'ハードウェアで' if hw else ''}{why}ので、ソフトで読み直します（{err[:200]}）")
            r, n, err, stalled = _run_piece(source, p[0], p[1], cfg, stereo, wins, [], cancelled, seen, p)
            if stalled:
                raise ffmpeg_util.FFmpegError(
                    f"映像の解析: {p[0]:.0f}〜{min(p[1], duration):.0f} 秒の区間で、ffmpeg から {STALL_S:.0f} 秒 絵が届かなくなりました"
                    f"（ハードウェア・ソフトの両方で）。\n\n{err}")
        if err:
            errors.append(f"{p[0]:.0f}〜{p[1]:.0f} 秒: {err[:300]}")
        return r, n

    done_s = sum(min(b, duration) - a for a, b in done)

    def save(final=False):
        rs = sorted((r for p in done for r in piece_rows[p]), key=lambda r: r[0])
        _save(cache, rs, sum(min(b, duration) - a for a, b in done), final, sorted(done))
        return rs

    got = any(piece_rows.values())
    ex = ThreadPoolExecutor(max_workers=nw, thread_name_prefix="video")
    futs = {ex.submit(job, p): p for p in todo}
    last_save = time.monotonic()
    try:
        pending = set(futs)
        while pending:
            if should_cancel and should_cancel():
                raise VideoCancelled()
            finished = [f for f in pending if f.done()]
            for f in finished:
                pending.discard(f)
                p = futs[f]
                r, n = f.result()  # 区間のエラーはここで上がる
                got = got or n > 0
                piece_rows[p] = r
                done.add(p)
                done_s += min(p[1], duration) - p[0]
            if finished and time.monotonic() - last_save > 10:
                save()
                last_save = time.monotonic()
            if progress:
                live = sum(v for k, v in seen.items() if k not in done)
                progress(min(0.99, (done_s + max(0.0, live)) / duration), "映像の解析中")
            if pending:
                time.sleep(0.2)
    except VideoCancelled:
        stop.set()
        ex.shutdown(wait=True, cancel_futures=True)
        save()
        log.info("映像解析", f"中断しました（{len(done)} / {len(all_pieces)} 区間を保存。次は続きから）")
        raise
    except BaseException:
        stop.set()
        ex.shutdown(wait=True, cancel_futures=True)
        save()
        raise
    ex.shutdown(wait=True)
    if not got:
        raise ffmpeg_util.FFmpegError(
            "映像を取り出せませんでした（映像の解析）。\n\n" + ("\n".join(errors) or "ffmpeg から絵が届きませんでした"))
    for e in errors:
        log.warn("映像解析", f"ffmpeg の警告: {e}")
    rs = save(final=True)
    log.info("映像解析", f"完了: {len(rs)} コマを記録（{duration:.0f} 秒・{len(all_pieces)} 区間・"
                        f"{nw} 本同時・{time.monotonic() - t_start:.0f} 秒）")
    return np.asarray(rs, dtype=np.float32).reshape(-1, len(COLUMNS))


def _analyze_stream(source, duration, atoms, stereo, progress, should_cancel, cfg) -> np.ndarray:
    """1 本の流れで読む（ISO 用。前の版と同じ読み方に、ハードウェアの読み解きを足した物）。"""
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
    proc = ffmpeg_util.run(source, out, pre_args=hw_args(cfg))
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
                progress(min(0.99, t / duration), "映像の解析中")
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
    log.output(err, rc)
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
