"""振動台本（JSON）の読み書き。Mac / Windows / Android 共通の形式です（形式バージョン 2）。

{
  "format": "cinemavibe-script",
  "version": 2,
  "app": "1.0.0",
  "movie": {"file": "movie.mkv", "duration": 7200.0, "content_id": "…", "iso_title": null},
  "audio_track": {"index": 0, "language": "eng"},
  "layout": {"id": "tactsuit-pro-32+sleeve+feet-v1", "motors": {"vest": 32, "arm_l": 3, ...}},
  "created": "2026-12-03T12:00:00",
  "patterns_version": "2026.12.03-1",
  "preset": "horror",
  "seed": 12345,
  "events": [
    {"id": 1, "device": "vest", "motor": 20, "start": 12.345, "duration": 0.26,
     "intensity": 85, "type": "low", "region": "背中下部", "scene": 3, "pattern": "explosion_normal"}
  ]
}

- device    : vest（ベスト）/ arm_l（左腕）/ arm_r（右腕）/ foot_l（左足）/ foot_r（右足）
- motor     : そのデバイス内のモーター番号（配置データ layout.json の番号）
- start     : 映画の先頭からの秒（小数3桁）
- duration  : 長さ（秒、小数3桁）
- intensity : 強さ 0〜100 の整数（基準値。スライダーは再生時に掛ける）
- type      : low（低音の塊）/ peak（鋭いピーク）/ sustain（長く続く音）
- region    : 部位名（配置が変わった時の読み替え用）
- scene / pattern : どの判定シーンから、どのパターンで作ったか（任意）
- if_missing : （任意）ここに書いたデバイスが「繋がっていない時だけ」鳴らす代用イベント

旧形式（バージョン 1: ベスト 40 個前提）も読み込めます（読み込み時に 32 個配置へ読み替え）。
"""
from __future__ import annotations

import datetime as _dt
import json
from dataclasses import dataclass, field
from pathlib import Path

from .logbus import log

FORMAT_NAME = "cinemavibe-script"
FORMAT_VERSION = 2
TYPES = ("low", "peak", "sustain")
DEVICES = ("vest", "arm_l", "arm_r", "foot_l", "foot_r")


class ScriptError(ValueError):
    pass


@dataclass
class Event:
    device: str
    motor: int
    start: float
    duration: float
    intensity: int
    type: str
    region: str = ""
    scene: int | None = None
    pattern: str = ""
    id: int = 0
    if_missing: list = field(default_factory=list)  # このデバイスが無い時だけ鳴らす代用イベント

    def validate(self, counts: dict | None = None) -> None:
        if self.device not in DEVICES:
            raise ScriptError(f"デバイス種別が不正です: {self.device}")
        n = (counts or {}).get(self.device)
        if self.motor < 0 or (n is not None and self.motor >= n):
            raise ScriptError(f"モーター番号が範囲外です: {self.device} {self.motor}")
        if self.start < 0 or self.duration <= 0:
            raise ScriptError(f"開始時刻または長さが不正です: start={self.start}, duration={self.duration}")
        if not (0 <= self.intensity <= 100):
            raise ScriptError(f"強さが範囲外です (0〜100): {self.intensity}")
        if self.type not in TYPES:
            raise ScriptError(f"種類が不正です: {self.type}")

    def to_dict(self) -> dict:
        d = {"id": self.id, "device": self.device, "motor": self.motor,
             "start": round(self.start, 3), "duration": round(self.duration, 3),
             "intensity": int(self.intensity), "type": self.type}
        if self.region:
            d["region"] = self.region
        if self.scene is not None:
            d["scene"] = self.scene
        if self.pattern:
            d["pattern"] = self.pattern
        if self.if_missing:
            d["if_missing"] = list(self.if_missing)
        return d


@dataclass
class Script:
    events: list[Event] = field(default_factory=list)
    movie: dict = field(default_factory=dict)
    audio_track: dict = field(default_factory=dict)
    layout: dict = field(default_factory=dict)
    created: str = ""
    patterns_version: str = ""
    preset: str = ""
    seed: int = 0
    scenes: list[dict] = field(default_factory=list)
    analysis: dict = field(default_factory=dict)
    app: str = ""

    @property
    def duration(self) -> float:
        return float(self.movie.get("duration", 0.0))

    def renumber(self):
        self.events.sort(key=lambda e: (e.start, e.device, e.motor))
        for i, e in enumerate(self.events, 1):
            e.id = i

    def to_dict(self) -> dict:
        from . import __version__

        self.renumber()
        return {
            "format": FORMAT_NAME,
            "version": FORMAT_VERSION,
            "app": self.app or __version__,
            "movie": self.movie,
            "audio_track": self.audio_track,
            "layout": self.layout,
            "created": self.created or _dt.datetime.now().isoformat(timespec="seconds"),
            "patterns_version": self.patterns_version,
            "preset": self.preset,
            "seed": self.seed,
            "analysis": self.analysis,
            "scenes": self.scenes,
            "events": [e.to_dict() for e in self.events],
        }

    def save(self, path: str | Path) -> None:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        # 文字列にしてから一度に書く（json.dump で少しずつ書くより何倍も速い。大きな台本で数秒の差）
        text = json.dumps(self.to_dict(), ensure_ascii=False, separators=(",", ":"))
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
        tmp.replace(path)

    @classmethod
    def from_dict(cls, d: dict, layout=None, source: str = "") -> "Script":
        if d.get("format") != FORMAT_NAME:
            raise ScriptError(f"シネマバイブの台本ファイルではありません (format={d.get('format')!r}) {source}")
        ver = int(d.get("version", 0))
        if ver > FORMAT_VERSION:
            raise ScriptError(f"この台本の形式バージョン {ver} はアプリより新しいため読めません（対応: {FORMAT_VERSION} まで）。"
                              f"アプリを更新してください。{source}")
        if ver <= 1:
            return cls._from_v1(d, source)
        counts = (d.get("layout") or {}).get("motors")
        events = []
        for i, raw in enumerate(d.get("events", [])):
            try:
                e = Event(device=str(raw.get("device", "vest")), motor=int(raw["motor"]),
                          start=float(raw["start"]), duration=float(raw["duration"]),
                          intensity=int(raw["intensity"]), type=str(raw.get("type", "sustain")),
                          region=str(raw.get("region", "")), scene=raw.get("scene"),
                          pattern=str(raw.get("pattern", "")), id=int(raw.get("id", i + 1)),
                          if_missing=list(raw.get("if_missing", []) or []))
                e.validate(counts)
            except (KeyError, TypeError, ValueError) as ex:
                raise ScriptError(f"台本の {i} 番目のイベントが不正です: {raw!r}\n理由: {ex}\n{source}") from ex
            events.append(e)
        s = cls(events=events, movie=dict(d.get("movie") or {}), audio_track=dict(d.get("audio_track") or {}),
                layout=dict(d.get("layout") or {}), created=str(d.get("created", "")),
                patterns_version=str(d.get("patterns_version", "")), preset=str(d.get("preset", "")),
                seed=int(d.get("seed", 0)), scenes=list(d.get("scenes") or []),
                analysis=dict(d.get("analysis") or {}), app=str(d.get("app", "")))
        if layout is not None:
            s.adapt_to(layout)
        return s

    @classmethod
    def _from_v1(cls, d: dict, source: str) -> "Script":
        """旧形式（ベスト 40 個 = 4列x5段 x 前後）→ 32 個配置（4列x4段 x 前後）へ読み替え。"""
        events = []
        for raw in d.get("events", []):
            m = int(raw["motor"])
            back = m >= 20
            i = m % 20
            row, col = i // 4, i % 4
            new_row = min(3, int(round(row * 3 / 4)))
            new = (16 if back else 0) + new_row * 4 + col
            t = str(raw.get("type", "sustain"))
            region = ("背中上部" if new_row <= 1 else "背中下部") if back else ("胸" if new_row <= 1 else "腹の下部")
            events.append(Event("vest", new, float(raw["start"]), float(raw["duration"]),
                                int(raw["intensity"]), t, region))
        # 同じ場所・同じ時刻の重複をまとめる
        seen = {}
        for e in events:
            k = (e.motor, round(e.start, 3), round(e.duration, 3), e.type)
            if k not in seen or seen[k].intensity < e.intensity:
                seen[k] = e
        src = d.get("source", {}) or {}
        log.warn("台本", f"旧形式（v1・40モーター）の台本を 32 モーター配置へ読み替えました {source}")
        s = cls(events=list(seen.values()),
                movie={"file": src.get("file", ""), "duration": float(src.get("duration", 0.0))},
                layout={"id": "legacy-40", "motors": {"vest": 32}}, created=str(d.get("created", "")))
        s.renumber()
        return s

    def adapt_to(self, layout) -> None:
        """台本の配置 ID が今の配置データと違えば、部位情報で読み替える（ログに出す）。"""
        if not self.layout or self.layout.get("id") == layout.id:
            return
        old_counts = self.layout.get("motors") or {}
        new_events = []
        for e in self.events:
            for dev, mi in layout.remap(e.device, e.motor, e.region, old_counts):
                new_events.append(Event(dev, mi, e.start, e.duration, e.intensity, e.type, e.region, e.scene,
                                        e.pattern, 0, list(e.if_missing)))
        log.warn("台本", f"台本の配置 {self.layout.get('id')} を現在の配置 {layout.id} へ部位名で読み替えました"
                         f"（{len(self.events)} → {len(new_events)} 件）")
        self.events = new_events
        self.layout = {"id": layout.id, "motors": layout.counts()}
        self.renumber()

    @classmethod
    def load(cls, path, layout=None) -> "Script":
        try:
            with open(path, "r", encoding="utf-8-sig") as f:
                d = json.load(f)
        except json.JSONDecodeError as ex:
            raise ScriptError(f"台本ファイルの書き方に誤りがあります: {path}\n{ex.lineno} 行目 {ex.colno} 文字目: {ex.msg}") from ex
        return cls.from_dict(d, layout, source=f"（ファイル: {path}）")

    def counts(self) -> dict:
        c = {t: 0 for t in TYPES}
        for e in self.events:
            c[e.type] = c.get(e.type, 0) + 1
        return c

    def devices_used(self) -> set:
        return {e.device for e in self.events}
