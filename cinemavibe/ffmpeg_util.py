"""ffmpeg の場所探しと、映画ファイルから音声を取り出す処理。"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from typing import Iterator

import numpy as np


class FFmpegError(RuntimeError):
    pass


def find_ffmpeg() -> str:
    """同梱 ffmpeg（imageio-ffmpeg）→ PATH 上の ffmpeg の順で探す。"""
    env = os.environ.get("CINEMAVIBE_FFMPEG")
    if env and os.path.exists(env):
        return env
    try:
        import imageio_ffmpeg  # 無料・ffmpeg 本体を同梱した pip パッケージ

        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and os.path.exists(exe):
            return exe
    except Exception:
        pass
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    raise FFmpegError(
        "ffmpeg が見つかりません。\n"
        "・配布版アプリには同梱されています。\n"
        "・ソースから動かす場合は `pip install imageio-ffmpeg` を実行するか、"
        "ffmpeg をインストールして PATH を通してください。"
    )


def _no_window_flags() -> dict:
    if sys.platform == "win32":
        return {"creationflags": 0x08000000}  # CREATE_NO_WINDOW
    return {}


def probe_duration(path: str) -> float:
    """ffmpeg -i の出力から長さ（秒）を読む。読めなければ 0。"""
    ff = find_ffmpeg()
    proc = subprocess.run(
        [ff, "-hide_banner", "-nostdin", "-i", path],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        **_no_window_flags(),
    )
    text = proc.stderr.decode("utf-8", errors="replace")
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", text)
    if not m:
        if "Invalid data" in text or "No such file" in text:
            raise FFmpegError(f"映画ファイルを読めませんでした: {path}\n\n--- ffmpeg の出力 ---\n{text}")
        return 0.0
    h, mi, s = m.groups()
    return int(h) * 3600 + int(mi) * 60 + float(s)


def iter_audio(path: str, sample_rate: int, chunk_seconds: float = 30.0) -> Iterator[np.ndarray]:
    """映画ファイルの音声をモノラル float32 (-1〜1) で少しずつ返す。"""
    ff = find_ffmpeg()
    cmd = [
        ff, "-hide_banner", "-nostdin", "-loglevel", "error",
        "-i", path,
        "-vn", "-sn", "-dn",
        "-ac", "1", "-ar", str(sample_rate),
        "-f", "s16le", "-acodec", "pcm_s16le", "-",
    ]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **_no_window_flags())
    chunk_bytes = int(sample_rate * chunk_seconds) * 2
    stderr_chunks: list[bytes] = []
    import threading

    def _drain():
        for line in iter(proc.stderr.readline, b""):
            stderr_chunks.append(line)

    t = threading.Thread(target=_drain, daemon=True)
    t.start()
    got_any = False
    try:
        while True:
            data = proc.stdout.read(chunk_bytes)
            if not data:
                break
            if len(data) % 2:
                data = data[:-1]
            got_any = True
            yield np.frombuffer(data, dtype="<i2").astype(np.float32) / 32768.0
    finally:
        try:
            proc.stdout.close()
        except Exception:
            pass
        rc = proc.wait()
        t.join(timeout=2)
    err = b"".join(stderr_chunks).decode("utf-8", errors="replace")
    if rc != 0 or not got_any:
        raise FFmpegError(
            f"ffmpeg で音声を取り出せませんでした（終了コード {rc}）。\n"
            f"ファイル: {path}\n"
            f"コマンド: {' '.join(cmd)}\n\n--- ffmpeg の出力 ---\n{err or '(出力なし。音声トラックが無い可能性があります)'}"
        )
