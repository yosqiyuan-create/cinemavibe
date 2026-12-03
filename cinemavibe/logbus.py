"""ログ（処理の記録とエラー）。ログ窓に表示し、ファイルにも残す。

どのスレッドからでも log.info(...) / log.warn(...) / log.error(...) で書けます。
"""
from __future__ import annotations

import datetime as _dt
import threading
from pathlib import Path
from typing import Callable

LEVELS = {"info": "情報", "warn": "警告", "error": "エラー"}


class LogBus:
    def __init__(self, max_lines: int = 20000):
        self._lock = threading.Lock()
        self.lines: list[str] = []
        self.max_lines = max_lines
        self._listeners: list[Callable[[str, str], None]] = []
        self._file: Path | None = None

    def set_file(self, path: Path):
        self._file = path
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
        except OSError:
            self._file = None

    def subscribe(self, fn: Callable[[str, str], None]):
        self._listeners.append(fn)

    def write(self, level: str, category: str, message: str):
        ts = _dt.datetime.now().strftime("%H:%M:%S.%f")[:-3]
        line = f"{ts} [{LEVELS.get(level, level)}] {category}: {message}"
        with self._lock:
            self.lines.append(line)
            if len(self.lines) > self.max_lines:
                del self.lines[: len(self.lines) - self.max_lines]
            if self._file:
                try:
                    with open(self._file, "a", encoding="utf-8") as f:
                        f.write(line + "\n")
                except OSError:
                    pass
        for fn in list(self._listeners):
            try:
                fn(level, line)
            except Exception:
                pass

    def info(self, category: str, message: str):
        self.write("info", category, message)

    def warn(self, category: str, message: str):
        self.write("warn", category, message)

    def error(self, category: str, message: str):
        self.write("error", category, message)

    def text(self) -> str:
        with self._lock:
            return "\n".join(self.lines)


log = LogBus()
