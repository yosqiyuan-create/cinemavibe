"""映像解析の検証用テスト映画（音と映像を突き合わせる出来事入り）を作る。

使い方: python tests/make_vision_sample.py sample_vision.mp4
  -  4.0 秒: 稲光（画面が白く光る）→ 5.5 秒: 雷鳴（低音）     … 雷（光と音の両方）
  -  9.0 秒: 橙色の閃光と爆音が同時                          … 爆発・閃光（中心から広がる衝撃）
  - 12〜18 秒: 画面に細かい雨粒（音はかすかなサー）           … 雨（音だけでは弱すぎる）
  - 20.2〜20.5 秒: 明るい物が右上→左下へ動き、20.5 秒に「シュッ」… 斜めの斬撃（右上→左下）
  - 23〜27 秒: 四角が大きくなり、音も少しずつ大きくなる        … 何かが近づいてくる
  - 28〜33 秒: 暗い画面で明かりがちらつく（音なし）           … ろうそく・明かりのゆらぎ
"""
import os
import subprocess
import sys
import tempfile
import wave

import numpy as np

SR = 48000
FPS = 24
W, H = 320, 180
DUR = 33.0
THUNDER_FLASH, THUNDER_BOOM = 4.0, 5.5
EXPLOSION = 9.0
RAIN = (12.0, 18.0)
SLASH = (20.2, 20.5)
APPROACH = (23.0, 27.0)
FLICKER = (28.0, 33.0)


def make_audio(seed=0) -> np.ndarray:
    rng = np.random.default_rng(seed)
    n = int(SR * DUR)
    t = np.arange(n) / SR
    x = rng.normal(0, 0.002, n)

    def boom(s, amp=0.8, length=0.9):
        i0, i1 = int(s * SR), int((s + length) * SR)
        tt = t[i0:i1] - s
        x[i0:i1] += amp * np.sin(2 * np.pi * 45 * tt) * np.exp(-tt * 4) + 0.2 * rng.normal(0, 1, i1 - i0) * np.exp(-tt * 12)

    boom(THUNDER_BOOM, 0.7, 1.2)
    boom(EXPLOSION, 0.9)
    a, b = int(RAIN[0] * SR), int(RAIN[1] * SR)  # かすかな雨音
    x[a:b] += np.convolve(rng.normal(0, 1, b - a), np.ones(4) / 4, mode="same") * 0.012
    i0, i1 = int(SLASH[1] * SR), int((SLASH[1] + 0.05) * SR)  # 斬撃の「シュッ」
    x[i0:i1] += 0.6 * rng.normal(0, 1, i1 - i0) * np.exp(-(t[i0:i1] - SLASH[1]) * 90)
    a, b = int(APPROACH[0] * SR), int(APPROACH[1] * SR)  # 近づく音（だんだん大きく）
    ramp = np.linspace(0.02, 0.5, b - a) ** 1.0
    x[a:b] += ramp * (0.6 * np.sin(2 * np.pi * 90 * t[a:b]) + 0.4 * np.sin(2 * np.pi * 140 * t[a:b]))
    return np.clip(x, -1, 1)


def make_frames(seed=1):
    rng = np.random.default_rng(seed)
    yy, xx = np.mgrid[0:H, 0:W]
    base = (0.45 + 0.08 * np.sin(xx / 17.0) * np.cos(yy / 13.0))[..., None] * np.ones(3)
    flicker_phase = rng.uniform(0, 1, 1000)
    for k in range(int(DUR * FPS)):
        t = k / FPS
        f = base.copy()
        if THUNDER_FLASH <= t < THUNDER_FLASH + 0.15:
            f = np.clip(f + 0.45, 0, 1)
        if EXPLOSION <= t < EXPLOSION + 0.4:
            f = f * 0.4 + np.array([1.0, 0.55, 0.1]) * 0.7
        if RAIN[0] <= t < RAIN[1]:
            drops = rng.random((H, W)) < 0.04
            f[drops] = np.clip(f[drops] + 0.35, 0, 1)
        if SLASH[0] <= t <= SLASH[1] + 0.05:
            p = min(1.0, (t - SLASH[0]) / (SLASH[1] - SLASH[0]))
            cx, cy = int(W * (0.85 - 0.7 * p)), int(H * (0.15 + 0.7 * p))
            f[max(0, cy - 10):cy + 10, max(0, cx - 10):cx + 10] = 1.0
        if APPROACH[0] <= t < APPROACH[1]:
            p = (t - APPROACH[0]) / (APPROACH[1] - APPROACH[0])
            r = int(6 + 60 * p ** 1.5)
            jx, jy = rng.integers(-1 - int(3 * p), 2 + int(3 * p), 2)
            cx, cy = W // 2 + jx, H // 2 + jy
            f[max(0, cy - r):cy + r, max(0, cx - r):cx + r] = [0.15, 0.15, 0.2]
        if FLICKER[0] <= t < FLICKER[1]:
            j = int((t - FLICKER[0]) * 7)
            f = base * 0.25 + (0.05 * flicker_phase[j % 1000]) * np.array([1.0, 0.8, 0.5])
        yield (np.clip(f, 0, 1) * 255).astype(np.uint8)


def main(out):
    from cinemavibe.media.ffmpeg_util import find_ffmpeg

    ff = find_ffmpeg()
    audio = (make_audio() * 32767).astype("<i2")
    with tempfile.TemporaryDirectory() as td:
        wav = os.path.join(td, "a.wav")
        with wave.open(wav, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(SR)
            w.writeframes(audio.tobytes())
        cmd = [ff, "-y", "-hide_banner", "-loglevel", "error",
               "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "pipe:0",
               "-i", wav, "-c:v", "libx264", "-crf", "12", "-pix_fmt", "yuv420p",
               "-c:a", "aac", "-b:a", "128k", "-shortest", out]
        p = subprocess.Popen(cmd, stdin=subprocess.PIPE)
        for fr in make_frames():
            p.stdin.write(fr.tobytes())
        p.stdin.close()
        if p.wait() != 0:
            raise RuntimeError("ffmpeg に失敗しました")
    print(out)


if __name__ == "__main__":
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
    main(sys.argv[1] if len(sys.argv) > 1 else "sample_vision.mp4")
