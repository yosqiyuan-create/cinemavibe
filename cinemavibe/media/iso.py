"""ISO ファイル（DVD / Blu-ray のディスクイメージ）を展開せずにそのまま読む。

- DVD : VIDEO_TS/VTS_xx_1.VOB, VTS_xx_2.VOB ... を1本のタイトルとしてつなぐ。最も大きいタイトルを本編とする。
- Blu-ray : BDMV/PLAYLIST/*.mpls（プレイリスト）から再生順のクリップ（BDMV/STREAM/*.m2ts）を求め、
            最も長いプレイリストを本編とする。
- ディスクメニューは再現しません（本編の再生と解析が目的）。
- コピーガード（CSS / AACS）で暗号化されたディスクは読めません（その旨をエラー表示します）。
"""
from __future__ import annotations

import io
import re
import struct
import threading
from dataclasses import dataclass, field

DVD_VOB = re.compile(r"^VTS_(\d\d)_([1-9])\.VOB$", re.I)


class IsoError(Exception):
    pass


@dataclass
class IsoTitle:
    id: str
    kind: str  # "dvd" | "bluray"
    files: list[str]
    size: int
    duration: float = 0.0  # 秒（Blu-ray はプレイリストから。DVD は不明なら 0）
    note: str = ""

    def label(self) -> str:
        size = f"{self.size / 1e9:.1f}GB" if self.size >= 1e9 else f"{self.size / 1e6:.0f}MB"
        mins = f"{self.duration / 60:.0f}分・{size}" if self.duration else size
        return f"{self.id}（{mins}・ファイル{len(self.files)}個）{self.note}"


@dataclass
class IsoInfo:
    path: str
    kind: str
    titles: list[IsoTitle] = field(default_factory=list)

    @property
    def main(self) -> IsoTitle | None:
        return self.titles[0] if self.titles else None


def _open(path: str):
    try:
        import pycdlib
    except ImportError as ex:
        raise IsoError("ISO を読むためのライブラリ pycdlib が入っていません（pip install pycdlib）") from ex
    iso = pycdlib.PyCdlib()
    try:
        iso.open(path)
    except Exception as ex:  # noqa: BLE001
        raise IsoError(f"ISO ファイルを開けませんでした: {path}\n{type(ex).__name__}: {ex}\n"
                       "壊れているか、対応していない形式（UDF 2.50 の一部の Blu-ray 等）の可能性があります。") from ex
    return iso


class _Fs:
    """UDF を優先し、無ければ ISO9660 で読む小さな窓口。"""

    def __init__(self, iso):
        self.iso = iso
        self.udf = iso.has_udf()

    def _kw(self, p):
        if self.udf:
            return {"udf_path": p}
        return {"iso_path": p}

    def listdir(self, p: str) -> dict[str, int]:
        out = {}
        try:
            children = self.iso.list_children(**self._kw(p))
        except Exception:
            return out
        for ch in children:
            if ch is None:
                continue
            try:
                if ch.is_dir():
                    continue
                name = ch.file_identifier().decode("utf-8", "replace")
            except Exception:
                continue
            name = name.split(";")[0]
            out[name.upper()] = ch.get_data_length()
        return out

    def real(self, d: str, name: str) -> str:
        return f"{d}/{name}" if self.udf else f"{d}/{name};1"

    def open(self, p: str):
        return self.iso.open_file_from_iso(**self._kw(p))


def _parse_mpls(data: bytes) -> tuple[list[str], float]:
    if data[:4] != b"MPLS":
        raise ValueError("MPLS ではありません")
    pl = struct.unpack(">I", data[8:12])[0]
    n_items = struct.unpack(">H", data[pl + 6: pl + 8])[0]
    pos = pl + 10
    clips, total = [], 0.0
    for _ in range(n_items):
        ln = struct.unpack(">H", data[pos: pos + 2])[0]
        name = data[pos + 2: pos + 7].decode("ascii", "replace")
        t_in, t_out = struct.unpack(">II", data[pos + 14: pos + 22])
        clips.append(name)
        total += max(0, t_out - t_in) / 45000.0
        pos += 2 + ln
    return clips, total


def inspect(path: str) -> IsoInfo:
    iso = _open(path)
    try:
        fs = _Fs(iso)
        vts = fs.listdir("/VIDEO_TS")
        if vts:
            groups: dict[str, list[tuple[int, str, int]]] = {}
            for name, size in vts.items():
                m = DVD_VOB.match(name)
                if m:
                    groups.setdefault(m.group(1), []).append((int(m.group(2)), name, size))
            titles = []
            for num, parts in groups.items():
                parts.sort()
                titles.append(IsoTitle(f"DVD タイトル {int(num)}", "dvd",
                                       [fs.real("/VIDEO_TS", n) for _, n, _ in parts], sum(s for *_, s in parts)))
            titles.sort(key=lambda t: -t.size)
            if not titles:
                raise IsoError(f"DVD の ISO ですが本編の映像ファイル（VTS_xx_1.VOB 等）が見つかりません: {path}\n"
                               f"VIDEO_TS の中身: {', '.join(sorted(vts))}")
            return IsoInfo(path, "dvd", titles)
        streams = fs.listdir("/BDMV/STREAM")
        if streams:
            titles = []
            for name, _ in sorted(fs.listdir("/BDMV/PLAYLIST").items()):
                if not name.endswith(".MPLS"):
                    continue
                try:
                    with fs.open(fs.real("/BDMV/PLAYLIST", name)) as f:  # noqa: SIM117
                        clips, dur = _parse_mpls(f.read())
                except Exception:
                    continue
                files = [f"{c}.M2TS" for c in clips if f"{c}.M2TS" in streams]
                if files:
                    titles.append(IsoTitle(f"Blu-ray {name}", "bluray", [fs.real("/BDMV/STREAM", f) for f in files],
                                           sum(streams[f] for f in files), dur))
            if not titles:  # プレイリストが読めない時は大きい m2ts を1本ずつ候補にする
                for name, size in sorted(streams.items(), key=lambda kv: -kv[1]):
                    titles.append(IsoTitle(f"Blu-ray {name}", "bluray", [fs.real("/BDMV/STREAM", name)], size,
                                           note="（プレイリストなし）"))
            # 同じクリップ並びの重複をまとめ、長い順に
            uniq = {}
            for t in titles:
                uniq.setdefault(tuple(t.files), t)
            titles = sorted(uniq.values(), key=lambda t: (-t.duration, -t.size))
            return IsoInfo(path, "bluray", titles)
        top = fs.listdir("/")
        raise IsoError(f"DVD（VIDEO_TS）も Blu-ray（BDMV）も見つからない ISO です: {path}\n"
                       f"最上位のファイル: {', '.join(sorted(top)) or '（なし）'}")
    finally:
        try:
            iso.close()
        except Exception:
            pass


class TitleReader(io.RawIOBase):
    """ISO 内の複数ファイルを1本の連続したデータとして読む（シーク可）。利用者ごとに1つ作る。"""

    def __init__(self, iso_path: str, title: IsoTitle):
        super().__init__()
        self.iso = _open(iso_path)
        self.fs = _Fs(self.iso)
        self.parts = []
        off = 0
        for p in title.files:
            f = self.fs.open(p).__enter__()  # pycdlib のファイルは with で開く作りなので、手で開く
            n = f.length()
            self.parts.append((off, n, f))
            off += n
        self.length = off
        self.pos = 0
        self._lock = threading.Lock()

    def readable(self):
        return True

    def seekable(self):
        return True

    def seek(self, pos, whence=0):
        with self._lock:
            if whence == 1:
                pos += self.pos
            elif whence == 2:
                pos += self.length
            self.pos = max(0, min(self.length, pos))
            return self.pos

    def tell(self):
        return self.pos

    def read(self, n=-1):
        with self._lock:
            if n is None or n < 0:
                n = self.length - self.pos
            out = bytearray()
            while n > 0 and self.pos < self.length:
                for off, size, f in self.parts:
                    if off <= self.pos < off + size:
                        f.seek(self.pos - off)
                        chunk = f.read(min(n, off + size - self.pos))
                        if not chunk:
                            n = 0
                            break
                        out += chunk
                        self.pos += len(chunk)
                        n -= len(chunk)
                        break
                else:
                    break
            return bytes(out)

    def readinto(self, b):
        data = self.read(len(b))
        b[: len(data)] = data
        return len(data)

    def close(self):
        for *_, f in self.parts:
            try:
                f.__exit__(None, None, None)
            except Exception:
                pass
        try:
            self.iso.close()
        except Exception:
            pass
        super().close()


def looks_encrypted(sample: bytes, kind: str) -> bool:
    """暗号化の簡易判定: DVD の MPEG-PS は 2048 バイトごとに pack header (00 00 01 BA) が並ぶ。"""
    if kind == "dvd" and len(sample) >= 2048 * 8:
        packs = sum(1 for i in range(0, 2048 * 8, 2048) if sample[i:i + 4] == b"\x00\x00\x01\xba")
        if packs < 6:
            return False  # 形式自体が違う
        # スクランブルされたセクタは PES ヘッダのフラグ (byte 0x14 の 0x30) が立つ
        scr = sum(1 for i in range(0, 2048 * 8, 2048) if sample[i + 0x14] & 0x30)
        return scr >= 4
    return False
