"""ログ（処理の記録とエラー）。ログ窓に表示し、ファイルにも残す。

どのスレッドからでも log.info(...) / log.warn(...) / log.error(...) で書けます（ログ窓に出る、説明付きの記録）。

log.record(...) / log.cmd(...) / log.output(...) は「処理の記録そのもの」（実行したコマンド・その出力・エラーの全文）。
説明文を付けずにそのまま、メイン画面の記録の欄に 1 行ずつ流す（3D Converter のログと同じ考え方）。ログ窓にも出る。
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
        self.records: list[tuple[str, str]] = []  # 処理の記録そのもの（level, 文）
        self._raw_listeners: list[Callable[[str, str], None]] = []
        self._file: Path | None = None

    def set_file(self, path: Path):
        self._file = path
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
        except OSError:
            self._file = None

    def subscribe(self, fn: Callable[[str, str], None]):
        self._listeners.append(fn)

    def unsubscribe(self, fn: Callable[[str, str], None]):
        try:
            self._listeners.remove(fn)
        except ValueError:
            pass

    # ------------------------------------------------------------ 処理の記録そのもの
    def subscribe_raw(self, fn: Callable[[str, str], None]):
        self._raw_listeners.append(fn)

    def unsubscribe_raw(self, fn: Callable[[str, str], None]):
        try:
            self._raw_listeners.remove(fn)
        except ValueError:
            pass

    def record(self, text: str, level: str = "info"):
        """処理の記録そのもの（説明文は付けない）。記録の欄にそのまま流し、ログ窓にも出す。"""
        text = str(text).rstrip("\n")
        with self._lock:
            self.records.append((level, text))
            if len(self.records) > self.max_lines:
                del self.records[: len(self.records) - self.max_lines]
        self.write(level, "記録", text)
        for fn in list(self._raw_listeners):
            try:
                fn(level, text)
            except Exception:
                pass

    def cmd(self, args):
        """実行したコマンド（そのまま）。"""
        import shlex

        self.record("$ " + " ".join(shlex.quote(str(a)) for a in args))

    def output(self, text, returncode=None):
        """コマンドの出力（そのまま）と終了コード。"""
        if isinstance(text, bytes):
            text = text.decode("utf-8", "replace")
        text = str(text or "").rstrip()
        if text:
            self.record(text, "info" if returncode in (0, None) else "warn")
        if returncode is not None:
            self.record(f"exit code {returncode}", "info" if returncode == 0 else "warn")

    def records_text(self) -> str:
        with self._lock:
            return "\n".join(t for _, t in self.records)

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
