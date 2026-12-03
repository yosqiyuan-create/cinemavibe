"""プロンプト窓（ログ窓）: 処理の記録とエラーを時刻・種類付きで表示。選択してコピペ・全文コピーができる。"""
from __future__ import annotations

import sys

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QFont, QGuiApplication, QTextCharFormat, QColor, QTextCursor
from PySide6.QtWidgets import (QCheckBox, QFileDialog, QHBoxLayout, QLabel, QPlainTextEdit,
                               QPushButton, QVBoxLayout, QWidget)

from ..logbus import log


class _Relay(QObject):
    line = Signal(str, str)


class LogWindow(QWidget):
    def __init__(self):
        super().__init__(None, Qt.Window)
        self.setWindowTitle("ログ窓（処理の記録とエラー） - シネマバイブ by Urushihara")
        self.resize(900, 520)
        lay = QVBoxLayout(self)
        self.text = QPlainTextEdit()
        self.text.setReadOnly(True)
        self.text.setMaximumBlockCount(20000)
        f = QFont("Menlo" if sys.platform == "darwin" else "Consolas")
        f.setStyleHint(QFont.Monospace)
        self.text.setFont(f)
        lay.addWidget(self.text, 1)
        row = QHBoxLayout()
        self.only_err = QCheckBox("警告・エラーだけ表示")
        self.only_err.toggled.connect(self._reload)
        self.note = QLabel("")
        copy = QPushButton("全文をコピー")
        copy.clicked.connect(self._copy)
        save = QPushButton("ファイルに保存…")
        save.clicked.connect(self._save)
        clear = QPushButton("表示を消す")
        clear.clicked.connect(self.text.clear)
        row.addWidget(self.only_err)
        row.addWidget(self.note)
        row.addStretch(1)
        for b in (copy, save, clear):
            row.addWidget(b)
        lay.addLayout(row)
        self.relay = _Relay()
        self.relay.line.connect(self._append, Qt.QueuedConnection)
        log.subscribe(lambda level, line: self.relay.line.emit(level, line))
        self._reload()

    def _visible(self, line: str) -> bool:
        return not self.only_err.isChecked() or "[警告]" in line or "[エラー]" in line

    def _append(self, level: str, line: str):
        if not self._visible(line):
            return
        fmt = QTextCharFormat()
        if level == "error":
            fmt.setForeground(QColor("#d33"))
        elif level == "warn":
            fmt.setForeground(QColor("#c80"))
        cur = self.text.textCursor()
        cur.movePosition(QTextCursor.End)
        if not self.text.document().isEmpty():
            cur.insertText("\n")
        cur.insertText(line, fmt)
        self.text.verticalScrollBar().setValue(self.text.verticalScrollBar().maximum())

    def _reload(self):
        self.text.clear()
        for line in log.text().splitlines():
            lvl = "error" if "[エラー]" in line else "warn" if "[警告]" in line else "info"
            self._append(lvl, line)

    def _copy(self):
        QGuiApplication.clipboard().setText(log.text())
        self.note.setText("全文をコピーしました")

    def _save(self):
        p, _ = QFileDialog.getSaveFileName(self, "ログを保存", "cinemavibe-log.txt", "テキスト (*.txt)")
        if p:
            with open(p, "w", encoding="utf-8") as f:
                f.write(log.text())
            self.note.setText(f"保存しました: {p}")
