"""ffmpeg の場所探しと、映画（普通のファイル / ISO 内のタイトル）の調査・音声の取り出し。"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import threading
from dataclasses import dataclass, field
from typing import Iterator

import numpy as np

from ..logbus import log
from .source import MediaSource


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
        "・ソースから動かす場合は `pip install imageio-ffmpeg` を実行するか、ffmpeg をインストールして PATH を通してください。"
    )


def _no_window() -> dict:
    return {"creationflags": 0x08000000} if sys.platform == "win32" else {}


def run(source: MediaSource, out_args: list[str], pre_args: list[str] | None = None, limit_bytes: int | None = None,
        start_fraction: float = 0.0, text: bool = False) -> subprocess.Popen:
    """ffmpeg を起動。ISO の場合は中身を標準入力から流し込む（展開しない）。"""
    ff = find_ffmpeg()
    in_args = source.ffmpeg_input_args()
    cmd = [ff, "-hide_banner", "-nostdin" if not source.is_iso else "-y"] + (pre_args or []) + in_args + out_args
    log.cmd(cmd)
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE if source.is_iso else subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, **_no_window())
    proc.cmdline = cmd  # type: ignore[attr-defined]
    if source.is_iso:
        def feed():
            reader = source.open_reader()
            try:
                if start_fraction:
                    reader.seek(int(reader.length * start_fraction) // 2048 * 2048)
                sent = 0
                while True:
                    chunk = reader.read(1 << 20)
                    if not chunk:
                        break
                    proc.stdin.write(chunk)
                    sent += len(chunk)
                    if limit_bytes and sent >= limit_bytes:
                        break
            except (BrokenPipeError, OSError, ValueError):
                pass
            finally:
                try:
                    proc.stdin.close()
                except Exception:
                    pass
                reader.close()

        threading.Thread(target=feed, name="iso-feed", daemon=True).start()
    return proc


def collect(proc: subprocess.Popen, timeout: float = 120) -> tuple[bytes, bytes]:
    """標準出力・エラーを読み切る（ISO の流し込み中に標準入力を閉じないよう communicate は使わない）。"""
    out: list[bytes] = []
    err: list[bytes] = []
    ts = [threading.Thread(target=lambda: out.append(proc.stdout.read()), daemon=True),
          threading.Thread(target=lambda: err.append(proc.stderr.read()), daemon=True)]
    for t in ts:
        t.start()
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
    for t in ts:
        t.join(timeout=5)
    err_b = err[0] if err else b""
    log.output(err_b, proc.returncode)  # ffmpeg の出力（標準エラー）をそのまま
    return (out[0] if out else b""), err_b


# ---------------------------------------------------------------- 調査（トラック・3D・長さ）
@dataclass
class Stream:
    index: int          # ファイル全体の通し番号 (0:N)
    kind: str           # video / audio / subtitle
    type_index: int     # 種類ごとの番号 (0:a:N)
    language: str
    codec: str
    title: str = ""
    default: bool = False
    forced: bool = False
    detail: str = ""

    @property
    def bitmap(self) -> bool:
        return self.codec in ("hdmv_pgs_subtitle", "dvd_subtitle", "dvb_subtitle", "xsub", "pgssub", "dvdsub")

    def label(self) -> str:
        lang = LANG_JA.get(self.language, self.language or "言語不明")
        s = f"#{self.type_index + 1} {lang}"
        if self.title:
            s += f"「{self.title}」"
        s += f"（{self.codec}）"
        if self.default:
            s += " 既定"
        if self.kind == "subtitle" and self.bitmap:
            s += " ※画像字幕"
        return s


LANG_JA = {"jpn": "日本語", "ja": "日本語", "eng": "英語", "en": "英語", "fre": "フランス語", "fra": "フランス語",
           "ger": "ドイツ語", "deu": "ドイツ語", "spa": "スペイン語", "ita": "イタリア語", "kor": "韓国語",
           "chi": "中国語", "zho": "中国語", "rus": "ロシア語", "und": "言語不明"}


@dataclass
class ProbeResult:
    duration: float = 0.0
    width: int = 0
    height: int = 0
    dar: float = 0.0
    streams: list[Stream] = field(default_factory=list)
    stereo3d: str = ""   # ファイル情報上の 3D 指定
    raw: str = ""

    def audio(self):
        return [s for s in self.streams if s.kind == "audio"]

    def subtitles(self):
        return [s for s in self.streams if s.kind == "subtitle"]


_STREAM = re.compile(r"Stream #0:(\d+)(?:\[0x[0-9a-f]+\])?(?:\((\w+)\))?: (Video|Audio|Subtitle): ([^\s,]+)(.*)")


def parse_probe(text: str) -> ProbeResult:
    r = ProbeResult(raw=text)
    # 読むのは入力（Input #0）の情報だけ。後ろの「Stream mapping:」「Output #0」の行は出力先の情報なので読まない
    cut = re.search(r"^(Stream mapping:|Output #)", text, re.M)
    if cut:
        text = text[:cut.start()]
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", text)
    if m:
        h, mi, s = m.groups()
        r.duration = int(h) * 3600 + int(mi) * 60 + float(s)
    counters = {"video": 0, "audio": 0, "subtitle": 0}
    lines = text.splitlines()
    for i, line in enumerate(lines):
        m = _STREAM.search(line)
        if not m:
            continue
        idx, lang, kind, codec, rest = m.groups()
        kind = kind.lower()
        st = Stream(int(idx), kind, counters[kind], (lang or "").lower(), codec.lower(), default="(default)" in rest,
                    forced="(forced)" in rest, detail=rest.strip())
        counters[kind] += 1
        # 直後の Metadata の title / stereo_mode / side data
        for j in range(i + 1, min(i + 12, len(lines))):
            nxt = lines[j]
            if _STREAM.search(nxt):
                break
            mt = re.match(r"\s+title\s*:\s*(.*)", nxt)
            if mt and not st.title:
                st.title = mt.group(1).strip()
            ms = re.match(r"\s+stereo_mode\s*:\s*(\S+)", nxt)
            if ms and kind == "video":
                r.stereo3d = ms.group(1)
            if "stereo3d" in nxt.lower() and kind == "video":
                r.stereo3d = nxt.split(":", 1)[-1].strip() or "stereo3d"
        if kind == "video" and not r.width:
            mv = re.search(r"(\d{2,5})x(\d{2,5})", rest)
            if mv:
                r.width, r.height = int(mv.group(1)), int(mv.group(2))
            md = re.search(r"DAR (\d+):(\d+)", rest)
            r.dar = int(md.group(1)) / int(md.group(2)) if md else (r.width / r.height if r.height else 0)
        r.streams.append(st)
    return r


# 情報を調べるだけの呼び出し: 出力先を null（何も書き出さない）にし、0 秒でやめる。
# 出力先なしで呼ぶと「At least one output file must be specified」（exit code 1）になるため。
# （同梱の imageio-ffmpeg には ffprobe が無いので、ffmpeg のまま正しい形で呼ぶ）
PROBE_ARGS = ["-map", "0:v?", "-map", "0:a?", "-map", "0:s?", "-c", "copy", "-t", "0", "-f", "null", "-"]


def probe(source: MediaSource) -> ProbeResult:
    proc = run(source, PROBE_ARGS, limit_bytes=48 << 20)
    _, err = collect(proc, 60)
    text = err.decode("utf-8", "replace")
    r = parse_probe(text)
    if not r.streams:
        raise FFmpegError(f"映画ファイルを読めませんでした: {source.display}\n\n--- ffmpeg の出力 ---\n{text}")
    if source.is_iso:
        r.duration = source.title.duration or estimate_iso_duration(source)
    return r


def estimate_iso_duration(source: MediaSource) -> float:
    """DVD など長さ情報が無いものは、先頭 40MB の再生時間から全体を見積もる。"""
    n = 40 << 20
    proc = run(source, ["-map", "0:v:0?", "-c", "copy", "-f", "null", "-"], limit_bytes=n)
    _, err = collect(proc, 120)
    times = re.findall(r"time=(\d+):(\d+):(\d+(?:\.\d+)?)", err.decode("utf-8", "replace"))
    if not times:
        return 0.0
    h, m, s = times[-1]
    secs = int(h) * 3600 + int(m) * 60 + float(s)
    size = source.title.size
    return secs * size / min(n, size) if secs > 0 else 0.0


# ---------------------------------------------------------------- 3D 判別
_SBS = re.compile(r"(?i)(?<![a-z])(h-?sbs|half[-_. ]?sbs|f-?sbs|full[-_. ]?sbs|sbs|side[-_. ]?by[-_. ]?side|3d[-_. ]?lr|lr[-_. ]?3d)(?![a-z])")
_TAB = re.compile(r"(?i)(?<![a-z])(h-?tab|h-?ou|half[-_. ]?(tab|ou)|f-?tab|tab|top[-_. ]?(and[-_. ]?)?bottom|over[-_. ]?under|ou)(?![a-z])")


def detect_3d(name: str, pr: ProbeResult) -> tuple[str, str]:
    """(形式, 理由)。形式は "2d" / "sbs" / "tab"。"""
    st = pr.stereo3d.lower()
    if st:
        if any(k in st for k in ("left_right", "side by side", "sbs", "right_left")):
            return "sbs", f"ファイル情報に 3D 指定あり（{pr.stereo3d}）"
        if any(k in st for k in ("top_bottom", "top and bottom", "bottom_top")):
            return "tab", f"ファイル情報に 3D 指定あり（{pr.stereo3d}）"
    base = os.path.basename(name)
    if _SBS.search(base):
        return "sbs", f"ファイル名に「{_SBS.search(base).group(0)}」"
    if _TAB.search(base):
        return "tab", f"ファイル名に「{_TAB.search(base).group(0)}」"
    if pr.dar >= 3.0:
        return "sbs", f"横長すぎる映像（縦横比 {pr.dar:.2f}:1 = 左右2画面分）"
    if pr.dar and pr.dar <= 1.0 and pr.width >= 1280:
        return "tab", f"縦長の映像（縦横比 {pr.dar:.2f}:1 = 上下2画面分）"
    return "2d", f"3D の手がかりなし（縦横比 {pr.dar:.2f}:1）"


# ---------------------------------------------------------------- 黒帯の検出
def cropdetect(source: MediaSource, duration: float) -> tuple[int, int, int, int] | None:
    """映画の3か所を数秒ずつ調べ、黒帯を除いた絵の範囲 (w, h, x, y) を返す。"""
    found: dict = {}
    for frac in (0.15, 0.45, 0.75):
        if source.is_iso:
            proc = run(source, ["-t", "4", "-vf", "cropdetect=24:2:0", "-an", "-sn", "-f", "null", "-"],
                       limit_bytes=24 << 20, start_fraction=frac)
        else:
            proc = run(source, ["-t", "4", "-vf", "cropdetect=24:2:0", "-an", "-sn", "-f", "null", "-"],
                       pre_args=["-ss", f"{duration * frac:.1f}"] if duration else None)
        _, err = collect(proc, 60)
        for m in re.findall(r"crop=(\d+):(\d+):(\d+):(\d+)", err.decode("utf-8", "replace")):
            k = tuple(int(x) for x in m)
            found[k] = found.get(k, 0) + 1
    if not found:
        return None
    return max(found.items(), key=lambda kv: kv[1])[0]


# ---------------------------------------------------------------- 音声・字幕の取り出し
def iter_audio(source: MediaSource, sample_rate: int, audio_index: int = 0,
               chunk_seconds: float = 30.0) -> Iterator[np.ndarray]:
    """選んだ音声トラックをモノラル float32 (-1〜1) で少しずつ返す。"""
    out = ["-map", f"0:a:{audio_index}", "-vn", "-sn", "-dn", "-ac", "1", "-ar", str(sample_rate),
           "-f", "s16le", "-acodec", "pcm_s16le", "-loglevel", "error", "-"]
    proc = run(source, out)
    chunk_bytes = int(sample_rate * chunk_seconds) * 2
    err_lines: list[bytes] = []
    t = threading.Thread(target=lambda: err_lines.extend(iter(proc.stderr.readline, b"")), daemon=True)
    t.start()
    got = False
    try:
        while True:
            data = proc.stdout.read(chunk_bytes)
            if not data:
                break
            if len(data) % 2:
                data = data[:-1]
            got = True
            yield np.frombuffer(data, dtype="<i2").astype(np.float32) / 32768.0
    finally:
        try:
            proc.stdout.close()
        except Exception:
            pass
        rc = proc.wait()
        t.join(timeout=2)
    err = b"".join(err_lines).decode("utf-8", "replace")
    log.output(err, rc)
    if rc != 0 or not got:
        hint = ""
        if source.is_iso:
            hint = ("\n※ ISO のディスクがコピーガードで暗号化されている場合は解析・再生できません。")
        raise FFmpegError(
            f"ffmpeg で音声を取り出せませんでした（終了コード {rc}）。\n"
            f"対象: {source.display}\n音声トラック: {audio_index + 1} 番目\n"
            f"コマンド: {' '.join(getattr(proc, 'cmdline', []))}\n\n--- ffmpeg の出力 ---\n"
            f"{err or '(出力なし。音声トラックが無い可能性があります)'}{hint}")


def extract_text_subtitle(source: MediaSource, sub_index: int) -> str:
    """ファイル内の文字字幕トラックを SRT 文字列として取り出す（画像字幕は不可）。"""
    proc = run(source, ["-map", f"0:s:{sub_index}", "-f", "srt", "-loglevel", "error", "-"])
    out, err = collect(proc, 600)
    if proc.returncode != 0 or not out:
        raise FFmpegError(f"字幕トラック {sub_index + 1} を取り出せませんでした: {source.display}\n\n"
                          f"--- ffmpeg の出力 ---\n{err.decode('utf-8', 'replace')}")
    return out.decode("utf-8", "replace")
