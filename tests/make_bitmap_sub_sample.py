"""画像字幕（Blu-ray の PGS）入りのテスト映画を作る（ffmpeg は PGS を作れないので、.sup を自分で書く）。

CUES の時刻に、四角い字幕の画像（白い帯＋黒い縁）を出す。DVD の画像字幕（dvd_subtitle）入りも、
ffmpeg で PGS → dvdsub に変換して作れる（kind="dvd"）。
使い方: python tests/make_bitmap_sub_sample.py out.mkv [pgs|dvd]
"""
import os
import struct
import subprocess
import sys
import tempfile

W, H = 1920, 1080
CUES = [(1.0, 2.5, (760, 900, 400, 60)), (3.0, 4.0, (660, 880, 600, 80)), (5.0, 6.5, (860, 920, 200, 50))]
DUR = 8.0


def _seg(kind: int, pts: float, data: bytes) -> bytes:
    p = int(round(pts * 90000))
    return b"PG" + struct.pack(">IIBH", p, 0, kind, len(data)) + data


def _rle(w: int, h: int) -> bytes:
    """白い帯（色 1）と黒い縁（色 2）の絵を PGS の RLE で。"""
    out = bytearray()

    def run(color, n):
        while n > 0:
            k = min(n, 16383)
            if color == 0:
                out.extend([0, k] if k < 64 else [0, 0x40 | (k >> 8), k & 0xFF])
            elif k < 3:
                out.extend([color] * k)
            else:
                out.extend([0, 0x80 | k, color] if k < 64 else [0, 0xC0 | (k >> 8), k & 0xFF, color])
            n -= k

    for y in range(h):
        if y < 4 or y >= h - 4:
            run(2, w)
        else:
            run(2, 4)
            run(1, w - 8)
            run(2, 4)
        out.extend([0, 0])
    return bytes(out)


def make_sup() -> bytes:
    out = bytearray()
    # 0 秒に空の画面（字幕の時刻が、映画の頭からの時刻のまま入るように）
    empty = struct.pack(">HHBHBBBB", W, H, 0x10, 999, 0x80, 0, 0, 0)
    for kind, data in ((0x16, empty), (0x17, struct.pack(">BBHHHH", 1, 0, 0, 0, 1, 1)), (0x80, b"")):
        out += _seg(kind, 0.0, data)
    for n, (a, b, (x, y, w, h)) in enumerate(CUES):
        pcs = struct.pack(">HHBHBBBB", W, H, 0x10, n * 2, 0x80, 0, 0, 1) + struct.pack(">HBBHH", 0, 0, 0, x, y)
        wds = struct.pack(">BBHHHH", 1, 0, x, y, w, h)
        pds = bytes([0, 0]) + bytes([0, 16, 128, 128, 0]) + bytes([1, 235, 128, 128, 255]) + bytes([2, 16, 128, 128, 255])
        rle = _rle(w, h)
        ods = struct.pack(">HBB", 0, 0, 0xC0) + struct.pack(">I", len(rle) + 4)[1:] + struct.pack(">HH", w, h) + rle
        for kind, data in ((0x16, pcs), (0x17, wds), (0x14, pds), (0x15, ods), (0x80, b"")):
            out += _seg(kind, a, data)
        clear = struct.pack(">HHBHBBBB", W, H, 0x10, n * 2 + 1, 0x00, 0, 0, 0)
        for kind, data in ((0x16, clear), (0x17, wds), (0x80, b"")):
            out += _seg(kind, b, data)
    return bytes(out)


def main(out, kind="pgs"):
    from cinemavibe.media.ffmpeg_util import find_ffmpeg

    ff = find_ffmpeg()
    with tempfile.TemporaryDirectory() as td:
        sup = os.path.join(td, "s.sup")
        with open(sup, "wb") as f:
            f.write(make_sup())
        cmd = [ff, "-y", "-hide_banner", "-loglevel", "error",
               "-f", "lavfi", "-i", f"color=c=gray:s=320x180:r=24:d={DUR}",
               "-f", "lavfi", "-i", f"sine=frequency=220:sample_rate=48000:duration={DUR}",
               "-i", sup, "-map", "0:v", "-map", "1:a", "-map", "2:s",
               "-c:v", "libx264", "-c:a", "aac",
               "-c:s", "copy" if kind == "pgs" else "dvdsub", "-metadata:s:s:0", "language=jpn", out]
        subprocess.run(cmd, check=True)
    return out


if __name__ == "__main__":
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
    main(sys.argv[1] if len(sys.argv) > 1 else "sample_pgs.mkv", sys.argv[2] if len(sys.argv) > 2 else "pgs")
