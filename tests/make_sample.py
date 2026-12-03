"""検証用の短いテスト映画（爆発・銃声・雨の音入り）を作る。

使い方: python tests/make_sample.py sample_action.mp4
  - 3.0 秒: 爆発（低音の塊）     → 背中・腹の下部が強く短く
  - 6.0 / 6.5 / 7.0 秒: 銃声（鋭いピーク） → 胸が鋭く一瞬
  - 10〜18 秒: 雨（長く続く音）  → 全体が弱く長く
画面にも経過時間と「BOOM」「BANG」の文字が出るので、ズレの確認に使えます。
"""
import os
import subprocess
import sys
import tempfile
import wave

import numpy as np

SR = 48000
DUR = 20.0
EXPLOSIONS = [3.0]
SHOTS = [6.0, 6.5, 7.0]
RAIN = (10.0, 18.0)


def make_audio(seed=0) -> np.ndarray:
    rng = np.random.default_rng(seed)
    n = int(SR * DUR)
    t = np.arange(n) / SR
    x = rng.normal(0, 0.002, n)  # ごく小さな背景ノイズ
    for s in EXPLOSIONS:
        i0, i1 = int(s * SR), int((s + 0.8) * SR)
        tt = t[i0:i1] - s
        env = np.exp(-tt * 5)
        boom = 0.8 * np.sin(2 * np.pi * 45 * tt) * env + 0.25 * rng.normal(0, 1, i1 - i0) * np.exp(-tt * 12)
        x[i0:i1] += boom
    for s in SHOTS:
        i0, i1 = int(s * SR), int((s + 0.06) * SR)
        tt = t[i0:i1] - s
        x[i0:i1] += 0.7 * rng.normal(0, 1, i1 - i0) * np.exp(-tt * 80)
    a, b = int(RAIN[0] * SR), int(RAIN[1] * SR)
    rain = rng.normal(0, 1, b - a)
    rain = np.convolve(rain, np.ones(4) / 4, mode="same") * 0.06
    fade = np.minimum(1, np.minimum(np.arange(b - a), np.arange(b - a)[::-1]) / (0.3 * SR))
    x[a:b] += rain * fade
    return np.clip(x, -1, 1)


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
        labels = ",".join(
            [f"drawbox=x=0:y=0:w=iw:h=ih:color=red@0.6:t=fill:enable='between(t,{s},{s+0.4})'" for s in EXPLOSIONS]
            + [f"drawbox=x=0:y=0:w=iw:h=ih:color=white@0.8:t=fill:enable='between(t,{s},{s+0.08})'" for s in SHOTS]
        )
        vf = f"{labels}"
        cmd = [ff, "-y", "-hide_banner", "-loglevel", "error",
               "-f", "lavfi", "-i", f"testsrc2=size=640x360:rate=30:duration={DUR}",
               "-i", wav, "-vf", vf, "-c:v", "libx264", "-pix_fmt", "yuv420p",
               "-c:a", "aac", "-b:a", "128k", "-shortest", out]
        subprocess.run(cmd, check=True)
    print(out)


if __name__ == "__main__":
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
    main(sys.argv[1] if len(sys.argv) > 1 else "sample_action.mp4")
