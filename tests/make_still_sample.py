"""映像が止まっている（タイトル・ロゴのような静止画）のに、大きな音が鳴るテスト映画を作る。

音は make_sample と同じ（3 秒に爆発、6〜7 秒に銃声、10〜18 秒にかすかな雨の音）。映像は 1 枚の絵のまま。
moving_from を渡すと、その秒からは映像が動く（testsrc2）。
"""
import os
import subprocess
import sys
import tempfile
import wave

from make_sample import DUR, SR, make_audio


def main(out, moving_from=None):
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
        still = f"color=c=0x203040:s=640x360:r=30:d={DUR},drawbox=x=160:y=140:w=320:h=80:color=white:t=fill"
        if moving_from is None:
            vin = ["-f", "lavfi", "-i", still]
            vf = []
        else:
            vin = ["-f", "lavfi", "-i", still, "-f", "lavfi", "-i", f"testsrc2=size=640x360:rate=30:duration={DUR}"]
            vf = ["-filter_complex", f"[0:v][1:v]overlay=enable='gte(t,{moving_from})'[v]", "-map", "[v]", "-map", "2:a"]
        cmd = [ff, "-y", "-hide_banner", "-loglevel", "error"] + vin + ["-i", wav] + vf + [
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", "-shortest", out]
        subprocess.run(cmd, check=True)
    return out


if __name__ == "__main__":
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
    main(sys.argv[1] if len(sys.argv) > 1 else "sample_still.mp4")
