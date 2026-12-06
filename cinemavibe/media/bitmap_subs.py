"""画像字幕（Blu-ray の PGS = hdmv_pgs_subtitle、DVD の VobSub = dvd_subtitle）の画像と時刻を取り出す。

ffmpeg で字幕のデータだけを、そのままの形で書き出し（PGS → .sup、DVD → .vob。映画を読み通すので時間がかかる）、
その中身をここで読んで、画像（RGBA）と表示する時刻の一覧にする。画像は画面の上に画像のまま重ねて出す。
取り出した結果はデータフォルダの cache/ に保存し、同じ映画・同じ字幕は次から読み直さない。
"""
from __future__ import annotations

import bisect
import re
import struct
import tempfile
import zlib
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .. import datastore
from ..logbus import log
from . import ffmpeg_util
from .source import MediaSource

SUPPORTED = {"hdmv_pgs_subtitle": "pgs", "pgssub": "pgs", "dvd_subtitle": "dvd", "dvdsub": "dvd"}
LAST_CUE_MAX_S = 10.0      # 消す指示の無い最後の字幕を出しておく長さの上限
CACHE_VERSION = 1


class BitmapSubError(Exception):
    pass


class Cancelled(Exception):
    pass


@dataclass
class BitmapCue:
    start: float
    end: float
    x: int                 # 字幕の画面（canvas）の中の位置（画素）
    y: int
    w: int
    h: int
    canvas_w: int
    canvas_h: int
    data: bytes            # RGBA（zlib で縮めた物）

    def rgba(self) -> bytes:
        return zlib.decompress(self.data)


class BitmapTrack:
    """画像字幕の一覧。cue_at(秒) で、その時刻に出す字幕（無ければ None）。"""

    def __init__(self, cues: list[BitmapCue], name: str):
        self.cues = sorted(cues, key=lambda c: c.start)
        self.name = name
        self._starts = [c.start for c in self.cues]

    def cue_at(self, t: float) -> BitmapCue | None:
        i = bisect.bisect_right(self._starts, t) - 1
        while i >= 0:
            c = self.cues[i]
            if c.start <= t < c.end:
                return c
            if t - c.start > 60:
                break
            i -= 1
        return None

    def text_at(self, t: float) -> str:  # 文字字幕と同じ呼び方をされた時（文字は無い）
        return ""


# ---------------------------------------------------------------- 色
def _ycbcr_to_rgb(y, cr, cb, hd: bool):
    y = (np.asarray(y, dtype=np.float32) - 16.0) * 1.164
    cr = np.asarray(cr, dtype=np.float32) - 128.0
    cb = np.asarray(cb, dtype=np.float32) - 128.0
    if hd:  # BT.709
        r, g, b = y + 1.793 * cr, y - 0.213 * cb - 0.533 * cr, y + 2.112 * cb
    else:   # BT.601
        r, g, b = y + 1.596 * cr, y - 0.392 * cb - 0.813 * cr, y + 2.017 * cb
    return [np.clip(np.round(v), 0, 255).astype(np.uint8) for v in (r, g, b)]


def _pack(rgba: np.ndarray) -> bytes:
    return zlib.compress(np.ascontiguousarray(rgba, dtype=np.uint8).tobytes(), 3)


# ---------------------------------------------------------------- PGS（Blu-ray）
def _pgs_rle(data: bytes, w: int, h: int) -> np.ndarray:
    out = np.zeros(w * h, dtype=np.uint8)
    pos, n, line_start, x = 0, len(data), 0, 0
    while pos < n and line_start < w * h:
        b = data[pos]
        pos += 1
        if b:
            if x < w:
                out[line_start + x] = b
            x += 1
            continue
        if pos >= n:
            break
        f = data[pos]
        pos += 1
        if f == 0:  # 行の終わり
            line_start += w
            x = 0
            continue
        run = f & 0x3F
        if f & 0x40:
            run = (run << 8) | data[pos]
            pos += 1
        color = 0
        if f & 0x80:
            color = data[pos]
            pos += 1
        if color and x < w:
            out[line_start + x:line_start + min(w, x + run)] = color
        x += run
    return out.reshape(h, w)


def parse_pgs(sup: bytes) -> list[BitmapCue]:
    """.sup（PGS の生データ）を、字幕の画像と時刻の一覧にする。"""
    cues: list[BitmapCue] = []
    palettes: dict[int, np.ndarray] = {}     # palette_id → (256, 4) RGBA
    raw_pal: dict[int, dict[int, tuple]] = {}
    objects: dict[int, dict] = {}            # object_id → {w, h, data(bytearray), done}
    decoded: dict[tuple, np.ndarray] = {}
    pcs = None
    open_cue: BitmapCue | None = None
    pos, n = 0, len(sup)
    while pos + 13 <= n:
        if sup[pos:pos + 2] != b"PG":
            nxt = sup.find(b"PG", pos + 1)  # 壊れた所は次の区切りまで飛ばす
            if nxt < 0:
                break
            pos = nxt
            continue
        pts, _dts, kind, size = struct.unpack(">IIBH", sup[pos + 2:pos + 13])
        seg = sup[pos + 13:pos + 13 + size]
        pos += 13 + size
        t = pts / 90000.0
        if kind == 0x16 and len(seg) >= 11:  # PCS（画面の構成）
            cw, ch, _fr, _num, state, _pupd, pal_id, nobj = struct.unpack(">HHBHBBBB", seg[:11])
            if state & 0x80:  # 新しいまとまり（以前の絵と色は捨てる）
                objects.clear()
                decoded.clear()
            comps, p = [], 11
            for _ in range(nobj):
                if p + 8 > len(seg):
                    break
                oid, _wid, crop, ox, oy = struct.unpack(">HBBHH", seg[p:p + 8])
                p += 8
                c = None
                if crop & 0x80 and p + 8 <= len(seg):
                    c = struct.unpack(">HHHH", seg[p:p + 8])
                    p += 8
                comps.append((oid, ox, oy, c))
            pcs = {"t": t, "w": cw, "h": ch, "pal": pal_id, "comps": comps}
        elif kind == 0x14 and len(seg) >= 2:  # PDS（色）
            pid = seg[0]
            d = raw_pal.setdefault(pid, {})
            for i in range(2, len(seg) - 4, 5):
                d[seg[i]] = (seg[i + 1], seg[i + 2], seg[i + 3], seg[i + 4])
            palettes.pop(pid, None)
        elif kind == 0x15 and len(seg) >= 4:  # ODS（絵）
            oid, ver, seq = struct.unpack(">HBB", seg[:4])
            if seq & 0x80 and len(seg) >= 11:
                w, h = struct.unpack(">HH", seg[7:11])
                objects[oid] = {"w": w, "h": h, "data": bytearray(seg[11:]), "ver": ver, "done": bool(seq & 0x40)}
            elif oid in objects:
                objects[oid]["data"] += seg[4:]
                objects[oid]["done"] = bool(seq & 0x40)
            for k in [k for k in decoded if k[0] == oid]:
                del decoded[k]
        elif kind == 0x80 and pcs is not None:  # END（ひとまとまりの終わり → 画面を変える）
            if open_cue is not None:
                open_cue.end = max(open_cue.start + 0.01, pcs["t"])
                cues.append(open_cue)
                open_cue = None
            cue = _pgs_compose(pcs, objects, decoded, palettes, raw_pal)
            if cue is not None:
                open_cue = cue
            pcs = None
    if open_cue is not None:
        open_cue.end = open_cue.start + LAST_CUE_MAX_S
        cues.append(open_cue)
    return cues


def _pgs_palette(pid, palettes, raw_pal, hd) -> np.ndarray:
    if pid not in palettes:
        pal = np.zeros((256, 4), dtype=np.uint8)
        d = raw_pal.get(pid, {})
        if d:
            idx = np.array(list(d.keys()))
            v = np.array(list(d.values()), dtype=np.float32)
            r, g, b = _ycbcr_to_rgb(v[:, 0], v[:, 1], v[:, 2], hd)
            pal[idx, 0], pal[idx, 1], pal[idx, 2], pal[idx, 3] = r, g, b, v[:, 3].astype(np.uint8)
        palettes[pid] = pal
    return palettes[pid]


def _pgs_compose(pcs, objects, decoded, palettes, raw_pal) -> BitmapCue | None:
    parts = []
    hd = pcs["h"] > 576
    pal = _pgs_palette(pcs["pal"], palettes, raw_pal, hd)
    for oid, ox, oy, crop in pcs["comps"]:
        ob = objects.get(oid)
        if not ob or not ob["w"] or not ob["h"]:
            continue
        key = (oid, ob["ver"], len(ob["data"]))
        if key not in decoded:
            decoded[key] = _pgs_rle(bytes(ob["data"]), ob["w"], ob["h"])
        idx = decoded[key]
        if crop:
            cx, cy, cw, ch = crop
            idx = idx[cy:cy + ch, cx:cx + cw]
        if idx.size:
            parts.append((ox, oy, pal[idx]))
    return _compose(parts, pcs["t"], pcs["w"], pcs["h"])


def _compose(parts, t, cw, ch) -> BitmapCue | None:
    """いくつかの絵を、全部を囲む 1 枚の RGBA にまとめる（透明だけなら None）。"""
    parts = [(x, y, im) for x, y, im in parts if im.size and im[..., 3].any()]
    if not parts:
        return None
    x0 = min(x for x, _, _ in parts)
    y0 = min(y for _, y, _ in parts)
    x1 = max(x + im.shape[1] for x, _, im in parts)
    y1 = max(y + im.shape[0] for _, y, im in parts)
    out = np.zeros((y1 - y0, x1 - x0, 4), dtype=np.uint8)
    for x, y, im in parts:
        sl = out[y - y0:y - y0 + im.shape[0], x - x0:x - x0 + im.shape[1]]
        m = im[..., 3] > 0
        sl[m] = im[m]
    return BitmapCue(t, t + LAST_CUE_MAX_S, int(x0), int(y0), int(x1 - x0), int(y1 - y0),
                     int(cw or x1), int(ch or y1), _pack(out))


# ---------------------------------------------------------------- DVD（VobSub）
def _ps_packets(vob: bytes):
    """MPEG-2 PS（.vob）から、字幕（private stream 1, 0x20〜0x3F）の (PTS, 中身) を順に出す。"""
    pos, n = 0, len(vob)
    while pos + 4 <= n:
        if vob[pos:pos + 3] != b"\x00\x00\x01":
            nxt = vob.find(b"\x00\x00\x01", pos + 1)
            if nxt < 0:
                return
            pos = nxt
            continue
        sid = vob[pos + 3]
        if sid == 0xBA:  # pack header
            if pos + 14 > n:
                return
            if vob[pos + 4] & 0xC0 == 0x40:  # MPEG-2
                pos += 14 + (vob[pos + 13] & 0x07)
            else:  # MPEG-1
                pos += 12
            continue
        if sid == 0xB9:
            pos += 4
            continue
        if pos + 6 > n:
            return
        ln = struct.unpack(">H", vob[pos + 4:pos + 6])[0]
        body = vob[pos + 6:pos + 6 + ln]
        pos += 6 + ln
        if sid != 0xBD or len(body) < 3:
            continue
        hl = body[2]
        pts = None
        if body[1] & 0x80 and hl >= 5:
            p = body[3:8]
            pts = (((p[0] >> 1) & 0x07) << 30) | (p[1] << 22) | ((p[2] >> 1) << 15) | (p[3] << 7) | (p[4] >> 1)
        payload = body[3 + hl:]
        if payload and 0x20 <= payload[0] <= 0x3F:
            yield (None if pts is None else pts / 90000.0), payload[1:]


def _dvd_rle_field(data: bytes, start: int, w: int, rows: int) -> np.ndarray:
    out = np.zeros((rows, w), dtype=np.uint8)
    nib = start * 2
    limit = len(data) * 2

    def get():
        nonlocal nib
        if nib >= limit:
            return 0
        b = data[nib >> 1]
        v = (b >> 4) if not nib & 1 else (b & 0x0F)
        nib += 1
        return v

    for r in range(rows):
        x = 0
        while x < w and nib < limit:
            v = get()
            if v < 0x4:
                v = (v << 4) | get()
                if v < 0x10:
                    v = (v << 4) | get()
                    if v < 0x40:
                        v = (v << 4) | get()
            run, color = v >> 2, v & 3
            if run == 0:
                run = w - x
            out[r, x:min(w, x + run)] = color
            x += run
        if nib & 1:  # 行の終わりはバイトの区切りに揃える
            nib += 1
    return out


def _dvd_spu(spu: bytes, t0: float, clut: list[tuple] | None, cw: int, ch: int) -> list[BitmapCue]:
    if len(spu) < 4:
        return []
    dcsq = struct.unpack(">H", spu[2:4])[0]
    colors, alpha = [0, 1, 2, 3], [0, 15, 15, 15]
    x1 = y1 = x2 = y2 = 0
    top = bottom = 0
    start = stop = None
    off, seen = dcsq, set()
    while off + 4 <= len(spu) and off not in seen:
        seen.add(off)
        delay = struct.unpack(">H", spu[off:off + 2])[0] * 1024 / 90000.0
        nxt = struct.unpack(">H", spu[off + 2:off + 4])[0]
        p = off + 4
        while p < len(spu):
            cmd = spu[p]
            p += 1
            if cmd == 0xFF:
                break
            if cmd in (0x00, 0x01):
                start = delay if start is None else start
            elif cmd == 0x02:
                stop = delay
            elif cmd == 0x03 and p + 2 <= len(spu):
                colors = [spu[p + 1] & 0x0F, spu[p + 1] >> 4, spu[p] & 0x0F, spu[p] >> 4]
                p += 2
            elif cmd == 0x04 and p + 2 <= len(spu):
                alpha = [spu[p + 1] & 0x0F, spu[p + 1] >> 4, spu[p] & 0x0F, spu[p] >> 4]
                p += 2
            elif cmd == 0x05 and p + 6 <= len(spu):
                c = spu[p:p + 6]
                x1, x2 = (c[0] << 4) | (c[1] >> 4), ((c[1] & 0x0F) << 8) | c[2]
                y1, y2 = (c[3] << 4) | (c[4] >> 4), ((c[4] & 0x0F) << 8) | c[5]
                p += 6
            elif cmd == 0x06 and p + 4 <= len(spu):
                top, bottom = struct.unpack(">HH", spu[p:p + 4])
                p += 4
            else:
                break
        if nxt == off:
            break
        off = nxt
    w, h = x2 - x1 + 1, y2 - y1 + 1
    if start is None or w <= 0 or h <= 0 or w > 4096 or h > 4096:
        return []
    idx = np.zeros((h, w), dtype=np.uint8)
    idx[0::2] = _dvd_rle_field(spu, top, w, (h + 1) // 2)
    idx[1::2] = _dvd_rle_field(spu, bottom, w, h // 2)
    pal = np.zeros((4, 4), dtype=np.uint8)
    for i in range(4):
        if clut:
            r, g, b = clut[colors[i] % len(clut)]
        else:  # 色の表（IFO / idx）が無い時: 文字は白・縁取りは黒
            r = g = b = (255 if i == 1 else 0 if i in (0, 2) else 128)
        pal[i] = (r, g, b, round(alpha[i] * 255 / 15))
    cue = _compose([(x1, y1, pal[idx])], t0 + start, cw, ch)
    if cue is None:
        return []
    ok = stop is not None and start < stop <= start + 60  # 長すぎる（壊れた）消す時刻は使わない
    cue.end = t0 + stop if ok else cue.start + LAST_CUE_MAX_S
    return [cue]


def parse_dvd(vob: bytes, clut: list[tuple] | None, cw: int, ch: int) -> list[BitmapCue]:
    """.vob（字幕だけ）を、字幕の画像と時刻の一覧にする。clut: 16 色の表（RGB）。"""
    cues: list[BitmapCue] = []
    buf, t0, need = bytearray(), 0.0, 0
    for pts, data in _ps_packets(vob):
        if not buf:
            if len(data) < 2:
                continue
            need = struct.unpack(">H", data[:2])[0]
            t0 = pts if pts is not None else t0
        buf += data
        if need and len(buf) >= need:
            cues += _dvd_spu(bytes(buf[:need]), t0, clut, cw, ch)
            buf = bytearray()
    cues.sort(key=lambda c: c.start)
    for a, b in zip(cues, cues[1:]):  # 消す指示が無い字幕は、次の字幕まで
        if a.end > b.start:
            a.end = max(a.start + 0.01, b.start)
    return cues


def parse_idx_header(text: str) -> tuple[list[tuple] | None, tuple[int, int] | None]:
    """VobSub の idx（mkv では CodecPrivate）から、16 色の表と画面の大きさ。"""
    clut = size = None
    m = re.search(r"palette:\s*([0-9a-fA-F]{6}(?:\s*,\s*[0-9a-fA-F]{6}){15})", text)
    if m:
        clut = [tuple(int(h[i:i + 2], 16) for i in (0, 2, 4)) for h in re.split(r"\s*,\s*", m.group(1))]
    m = re.search(r"size:\s*(\d+)x(\d+)", text)
    if m:
        size = (int(m.group(1)), int(m.group(2)))
    return clut, size


# ---------------------------------------------------------------- 取り出し（ffmpeg）と保存
def _cache_path(source: MediaSource, sub_index: int) -> Path:
    d = datastore.data_dir() / "cache"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{source.content_id()[:16]}_bsub_{sub_index}_v{CACHE_VERSION}.npz"


def save_cache(path: Path, cues: list[BitmapCue]):
    meta = np.array([[c.start, c.end, c.x, c.y, c.w, c.h, c.canvas_w, c.canvas_h] for c in cues],
                    dtype=np.float64).reshape(-1, 8)
    sizes = np.array([len(c.data) for c in cues], dtype=np.int64)
    blob = np.frombuffer(b"".join(c.data for c in cues), dtype=np.uint8)
    tmp = path.with_name(path.stem + ".tmp.npz")
    np.savez(tmp, meta=meta, sizes=sizes, blob=blob)
    tmp.replace(path)


def load_cache(path: Path) -> list[BitmapCue] | None:
    if not path.exists():
        return None
    try:
        z = np.load(path, allow_pickle=False)
        meta, sizes, blob = z["meta"], z["sizes"], z["blob"].tobytes()
    except Exception:  # noqa: BLE001
        return None
    out, p = [], 0
    for m, s in zip(meta, sizes):
        out.append(BitmapCue(float(m[0]), float(m[1]), int(m[2]), int(m[3]), int(m[4]), int(m[5]), int(m[6]),
                             int(m[7]), blob[p:p + int(s)]))
        p += int(s)
    return out


def _run_ffmpeg(source: MediaSource, out_args: list[str], duration: float, progress, should_cancel):
    """ffmpeg を走らせ、進み具合（読んだ時刻 / 長さ）を知らせる。失敗したら ffmpeg の出力の全文で例外。"""
    import threading

    proc = ffmpeg_util.run(source, ["-progress", "pipe:1", "-nostats", "-loglevel", "error"] + out_args)
    err: list[bytes] = []
    th = threading.Thread(target=lambda: err.append(proc.stderr.read()), daemon=True)
    th.start()
    cancelled = False
    for raw in proc.stdout:
        line = raw.decode("utf-8", "replace").strip()
        if should_cancel and should_cancel():
            cancelled = True
            proc.kill()
            break
        if line.startswith("out_time_us=") and duration > 0:
            try:
                sec = int(line.split("=", 1)[1]) / 1e6
            except ValueError:
                continue
            progress(min(0.95, max(0.0, sec / duration) * 0.95), "画像字幕を取り出しています")
    proc.wait()
    th.join(timeout=5)
    err_b = err[0] if err else b""
    log.output(err_b, proc.returncode)
    if cancelled:
        raise Cancelled()
    if proc.returncode != 0:
        raise BitmapSubError(f"画像字幕を取り出せませんでした（ffmpeg 終了コード {proc.returncode}）: {source.display}\n\n"
                             f"--- ffmpeg の出力 ---\n{err_b.decode('utf-8', 'replace')}")


def extract(source: MediaSource, sub_index: int, codec: str, duration: float = 0.0,
            video_size: tuple[int, int] | None = None, progress=None, should_cancel=None) -> list[BitmapCue]:
    """画像字幕トラック（0:s:sub_index）の画像と時刻を取り出す。前に取り出した結果があればそれを使う。"""
    prog = progress or (lambda f, m: None)
    kind = SUPPORTED.get(codec)
    if kind is None:
        raise BitmapSubError(f"この画像字幕の形式（{codec}）には対応していません。対応: Blu-ray の PGS（hdmv_pgs_subtitle）・"
                             f"DVD の VobSub（dvd_subtitle）")
    cache = _cache_path(source, sub_index)
    got = load_cache(cache)
    if got is not None:
        log.info("字幕", f"前に取り出した画像字幕を使います（{len(got)} 枚）: {cache.name}")
        prog(1.0, "完了")
        return got
    prog(0.0, "画像字幕を取り出しています")
    with tempfile.TemporaryDirectory(prefix="cinemavibe_sub_") as td:
        if kind == "pgs":
            out = Path(td) / "sub.sup"
            _run_ffmpeg(source, ["-map", f"0:s:{sub_index}", "-c:s", "copy", "-f", "sup", "-y", str(out)],
                        duration, prog, should_cancel)
            data = out.read_bytes() if out.exists() else b""
            prog(0.96, "画像字幕の画像を作っています")
            cues = parse_pgs(data)
        else:
            out = Path(td) / "sub.vob"
            head = Path(td) / "head.mks"  # 16 色の表（mkv の CodecPrivate）を読むための、頭だけの写し
            _run_ffmpeg(source, ["-map", f"0:s:{sub_index}", "-c:s", "copy", "-muxdelay", "0", "-muxpreload", "0",
                                 "-f", "vob", "-y", str(out),
                                 "-map", f"0:s:{sub_index}", "-c:s", "copy", "-frames:s", "1", "-f", "matroska",
                                 "-y", str(head)], duration, prog, should_cancel)
            data = out.read_bytes() if out.exists() else b""
            clut, size = parse_idx_header(head.read_bytes().decode("latin-1") if head.exists() else "")
            if size is None:
                size = video_size if video_size and all(video_size) else (720, 480)
            if clut is None:
                log.warn("字幕", "DVD の字幕の色の表が見つからないので、白い文字・黒い縁で出します")
            prog(0.96, "画像字幕の画像を作っています")
            cues = parse_dvd(data, clut, size[0], size[1])
    log.record(f"bitmap_subtitle: track={sub_index + 1} codec={codec} bytes={len(data)} cues={len(cues)}")
    save_cache(cache, cues)
    prog(1.0, "完了")
    return cues
