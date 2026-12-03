"""字幕（SRT）の読み込みと、時刻 → 表示する文の検索。"""
from __future__ import annotations

import bisect
import re
from dataclasses import dataclass

_TIME = re.compile(r"(\d+):(\d+):(\d+)[,.](\d+)\s*-->\s*(\d+):(\d+):(\d+)[,.](\d+)")
_TAG = re.compile(r"<[^>]+>|\{\\[^}]*\}")


@dataclass
class Cue:
    start: float
    end: float
    text: str


def decode_bytes(data: bytes) -> str:
    for enc in ("utf-8-sig", "utf-16", "cp932", "euc-jp", "latin-1"):
        try:
            text = data.decode(enc)
            if enc == "utf-16" and not (data[:2] in (b"\xff\xfe", b"\xfe\xff")):
                continue
            return text
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "replace")


def parse_srt(text: str) -> list[Cue]:
    cues = []
    blocks = re.split(r"\r?\n\s*\r?\n", text.replace("\r\n", "\n").strip())
    for b in blocks:
        lines = [ln for ln in b.split("\n") if ln.strip() != ""]
        for i, ln in enumerate(lines):
            m = _TIME.search(ln)
            if m:
                g = [int(x) for x in m.groups()]
                s = g[0] * 3600 + g[1] * 60 + g[2] + g[3] / (1000 if len(m.group(4)) == 3 else 10 ** len(m.group(4)))
                e = g[4] * 3600 + g[5] * 60 + g[6] + g[7] / (1000 if len(m.group(8)) == 3 else 10 ** len(m.group(8)))
                body = "\n".join(_TAG.sub("", x) for x in lines[i + 1:]).strip()
                if body:
                    cues.append(Cue(s, e, body))
                break
    cues.sort(key=lambda c: c.start)
    return cues


def load_srt(path: str) -> list[Cue]:
    with open(path, "rb") as f:
        cues = parse_srt(decode_bytes(f.read()))
    if not cues:
        raise ValueError(f"字幕ファイルから字幕を読み取れませんでした（SRT 形式か確認してください）: {path}")
    return cues


class SubtitleTrack:
    def __init__(self, cues: list[Cue], name: str):
        self.cues = cues
        self.name = name
        self._starts = [c.start for c in cues]

    def text_at(self, t: float) -> str:
        i = bisect.bisect_right(self._starts, t) - 1
        out = []
        while i >= 0 and len(out) < 3:
            c = self.cues[i]
            if c.start <= t < c.end:
                out.append(c.text)
            if t - c.start > 30:
                break
            i -= 1
        return "\n".join(reversed(out))
