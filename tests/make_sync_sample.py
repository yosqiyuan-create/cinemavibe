"""音と映像のズレを測る検証用のテスト映画を作る。

閃光（画面が橙に光る）と爆音を EVENTS の時刻に置き、音だけを offset 秒ずらす（正 = 音が遅い）。
使い方: python tests/make_sync_sample.py out.mp4 0.25
"""
import os
import subprocess
import sys
import tempfile
import wave

import numpy as np

SR = 48000
FPS = 24
W, H = 160, 96
DUR = 24.0
EVENTS = [3.0, 6.5, 10.0, 13.5, 17.0, 20.5]


def make_audio(offset: float, seed=0) -> np.ndarray:
    rng = np.random.default_rng(seed)
    n = int(SR * DUR)
    t = np.arange(n) / SR
    x = rng.normal(0, 0.002, n)
    for s in EVENTS:
        s += offset
        i0, i1 = int(s * SR), int((s + 0.8) * SR)
        tt = t[i0:i1] - s
        x[i0:i1] += 0.9 * np.sin(2 * np.pi * 45 * tt) * np.exp(-tt * 5) + 0.3 * rng.normal(0, 1, i1 - i0) * np.exp(-tt * 14)
    return np.clip(x, -1, 1)


def make_frames():
    yy, xx = np.mgrid[0:H, 0:W]
    base = (0.4 + 0.06 * np.sin(xx / 11.0) * np.cos(yy / 9.0))[..., None] * np.ones(3)
    for k in range(int(DUR * FPS)):
        t = k / FPS
        f = base
        if any(s <= t < s + 0.3 for s in EVENTS):
            f = base * 0.4 + np.array([1.0, 0.55, 0.1]) * 0.7
        yield (np.clip(f, 0, 1) * 255).astype(np.uint8)


def main(out, offset=0.0):
    from cinemavibe.media.ffmpeg_util import find_ffmpeg

    audio = (make_audio(offset) * 32767).astype("<i2")
    with tempfile.TemporaryDirectory() as td:
        wav = os.path.join(td, "a.wav")
        with wave.open(wav, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(SR)
            w.writeframes(audio.tobytes())
        cmd = [find_ffmpeg(), "-y", "-hide_banner", "-loglevel", "error",
               "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "pipe:0",
               "-i", wav, "-c:v", "libx264", "-crf", "14", "-pix_fmt", "yuv420p",
               "-c:a", "aac", "-b:a", "128k", "-shortest", out]
        p = subprocess.Popen(cmd, stdin=subprocess.PIPE)
        for fr in make_frames():
            p.stdin.write(fr.tobytes())
        p.stdin.close()
        if p.wait() != 0:
            raise RuntimeError("ffmpeg に失敗しました")
    return out


if __name__ == "__main__":
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
    main(sys.argv[1] if len(sys.argv) > 1 else "sample_sync.mp4", float(sys.argv[2]) if len(sys.argv) > 2 else 0.0)
