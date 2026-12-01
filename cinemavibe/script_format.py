"""振動台本（JSON）の読み書き。Mac / Windows 共通の形式です。

{
  "format": "cinemavibe-script",
  "version": 1,
  "source": {"file": "movie.mp4", "duration": 7200.0},
  "created": "2026-12-01T12:00:00",
  "layout": "tactsuit-40 (0-19 前面 / 20-39 背面, 4列x5段)",
  "analysis": {...解析パラメータ...},
  "events": [
     {"motor": 22, "start": 12.34, "duration": 0.25, "intensity": 85, "type": "low"},
     ...
  ]
}

- motor     : モーター番号 0〜39（layout.py 参照）
- start     : 映画の先頭からの開始時刻（秒）
- duration  : 長さ（秒）
- intensity : 強さ 0〜100（基準値。再生時にスライダーを掛けます）
- type      : "low"（低音の塊）/ "peak"（鋭いピーク）/ "sustain"（長く続く音）
"""
from __future__ import annotations

import datetime as _dt
import json
from dataclasses import dataclass, field, asdict
from pathlib import Path

FORMAT_NAME = "cinemavibe-script"
FORMAT_VERSION = 1
TYPES = ("low", "peak", "sustain")


@dataclass
class Event:
    motor: int
    start: float
    duration: float
    intensity: int
    type: str

    def validate(self) -> None:
        if not (0 <= self.motor <= 39):
            raise ValueError(f"モーター番号が範囲外です (0〜39): {self.motor}")
        if self.start < 0 or self.duration <= 0:
            raise ValueError(f"開始時刻または長さが不正です: start={self.start}, duration={self.duration}")
        if not (0 <= self.intensity <= 100):
            raise ValueError(f"強さが範囲外です (0〜100): {self.intensity}")
        if self.type not in TYPES:
            raise ValueError(f"種類が不正です: {self.type}")


@dataclass
class Script:
    events: list[Event] = field(default_factory=list)
    source_file: str = ""
    duration: float = 0.0
    analysis: dict = field(default_factory=dict)
    created: str = ""

    def to_dict(self) -> dict:
        return {
            "format": FORMAT_NAME,
            "version": FORMAT_VERSION,
            "source": {"file": self.source_file, "duration": round(self.duration, 3)},
            "created": self.created or _dt.datetime.now().isoformat(timespec="seconds"),
            "layout": "tactsuit-40 (0-19 前面 / 20-39 背面, 4列x5段)",
            "analysis": self.analysis,
            "events": [
                {
                    "motor": e.motor,
                    "start": round(e.start, 3),
                    "duration": round(e.duration, 3),
                    "intensity": int(e.intensity),
                    "type": e.type,
                }
                for e in sorted(self.events, key=lambda e: (e.start, e.motor))
            ],
        }

    def save(self, path: str | Path) -> None:
        path = Path(path)
        tmp = path.with_suffix(path.suffix + ".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.to_dict(), f, ensure_ascii=False, separators=(",", ":"))
        tmp.replace(path)

    @classmethod
    def from_dict(cls, d: dict) -> "Script":
        if d.get("format") != FORMAT_NAME:
            raise ValueError("シネマバイブの台本ファイルではありません (format が違います)")
        if int(d.get("version", 0)) > FORMAT_VERSION:
            raise ValueError(f"新しすぎる台本形式です (version={d.get('version')})")
        events = []
        for i, raw in enumerate(d.get("events", [])):
            try:
                e = Event(
                    motor=int(raw["motor"]),
                    start=float(raw["start"]),
                    duration=float(raw["duration"]),
                    intensity=int(raw["intensity"]),
                    type=str(raw.get("type", "sustain")),
                )
                e.validate()
            except (KeyError, TypeError, ValueError) as ex:
                raise ValueError(f"台本の {i} 番目のイベントが不正です: {raw!r} ({ex})") from ex
            events.append(e)
        src = d.get("source", {}) or {}
        return cls(
            events=events,
            source_file=str(src.get("file", "")),
            duration=float(src.get("duration", 0.0)),
            analysis=dict(d.get("analysis", {}) or {}),
            created=str(d.get("created", "")),
        )

    @classmethod
    def load(cls, path: str | Path) -> "Script":
        with open(path, "r", encoding="utf-8") as f:
            return cls.from_dict(json.load(f))

    def counts(self) -> dict:
        c = {t: 0 for t in TYPES}
        for e in self.events:
            c[e.type] = c.get(e.type, 0) + 1
        return c


def default_script_path(movie_path: str | Path) -> Path:
    p = Path(movie_path)
    return p.with_name(p.stem + ".cinemavibe.json")
