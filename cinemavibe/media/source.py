"""再生・解析する「映画」の窓口。普通のファイルと、ISO の中のタイトルを同じ扱いにする。"""
from __future__ import annotations

import hashlib
import os

from .iso import IsoInfo, IsoTitle, TitleReader, inspect

ISO_EXT = (".iso",)


class MediaSource:
    def __init__(self, path: str, iso: IsoInfo | None = None, title: IsoTitle | None = None):
        self.path = path
        self.iso = iso
        self.title = title
        self._cid: str | None = None

    @classmethod
    def open(cls, path: str, title_id: str | None = None) -> "MediaSource":
        if path.lower().endswith(ISO_EXT):
            info = inspect(path)
            title = info.main
            if title_id:
                title = next((t for t in info.titles if t.id == title_id), title)
            return cls(path, info, title)
        if not os.path.exists(path):
            raise FileNotFoundError(f"ファイルが見つかりません: {path}")
        return cls(path)

    @property
    def is_iso(self) -> bool:
        return self.iso is not None

    @property
    def file_name(self) -> str:
        return os.path.basename(self.path)

    @property
    def display(self) -> str:
        if self.is_iso:
            return f"{self.file_name} ／ {self.title.id}"
        return self.file_name

    def open_reader(self):
        if self.is_iso:
            return TitleReader(self.path, self.title)
        return open(self.path, "rb")

    def ffmpeg_input_args(self) -> list[str]:
        if self.is_iso:
            fmt = "mpeg" if self.title.kind == "dvd" else "mpegts"
            return ["-probesize", "50M", "-analyzeduration", "30M", "-f", fmt, "-i", "pipe:0"]
        return ["-i", self.path]

    def content_id(self) -> str:
        """同じ映画かどうかを見分ける値（ファイルの大きさ + 先頭と末尾 1MB のハッシュ）。"""
        if self._cid:
            return self._cid
        h = hashlib.sha1()
        r = self.open_reader()
        try:
            r.seek(0, 2)
            size = r.tell()
            h.update(str(size).encode())
            r.seek(0)
            h.update(r.read(1 << 20))
            if size > (2 << 20):
                r.seek(size - (1 << 20))
                h.update(r.read(1 << 20))
        finally:
            r.close()
        if self.is_iso:
            h.update(self.title.id.encode())
        self._cid = h.hexdigest()[:20]
        return self._cid

    def library_name(self) -> str:
        stem = os.path.splitext(self.file_name)[0]
        if self.is_iso:
            stem += "_" + self.title.id.replace(" ", "_")
        safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in stem)[:80]
        return f"{safe}_{self.content_id()[:8]}.cinemavibe.json"
