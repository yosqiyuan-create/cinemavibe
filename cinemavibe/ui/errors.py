"""エラーを全文で表示する窓（「全文をコピー」ボタン付き）。"""
from __future__ import annotations

import platform
import sys
import traceback

import threading

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QFont, QGuiApplication
from PySide6.QtWidgets import (QDialog, QHBoxLayout, QLabel, QPlainTextEdit,
                               QPushButton, QVBoxLayout)


def env_info() -> str:
    from .. import __version__

    try:
        import PySide6

        qt = PySide6.__version__
    except Exception:
        qt = "?"
    return (f"シネマバイブ by Urushihara {__version__} / Python {platform.python_version()} / Qt {qt} / "
            f"{platform.system()} {platform.release()} ({platform.machine()})")


class ErrorDialog(QDialog):
    def __init__(self, title: str, detail: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("エラー - シネマバイブ by Urushihara")
        self.resize(760, 480)
        full = f"{title}\n\n{detail.rstrip()}\n\n---\n{env_info()}"
        lay = QVBoxLayout(self)
        head = QLabel(title)
        head.setWordWrap(True)
        head.setStyleSheet("font-weight: bold; font-size: 14px;")
        lay.addWidget(head)
        self.text = QPlainTextEdit(full)
        self.text.setReadOnly(True)
        mono = QFont("Menlo" if sys.platform == "darwin" else "Consolas")
        mono.setStyleHint(QFont.Monospace)
        self.text.setFont(mono)
        lay.addWidget(self.text, 1)
        row = QHBoxLayout()
        self.copied = QLabel("")
        row.addWidget(self.copied)
        row.addStretch(1)
        copy = QPushButton("全文をコピー")
        copy.clicked.connect(self._copy)
        row.addWidget(copy)
        close = QPushButton("閉じる")
        close.clicked.connect(self.accept)
        row.addWidget(close)
        lay.addLayout(row)
        self._full = full

    def _copy(self):
        QGuiApplication.clipboard().setText(self._full)
        self.copied.setText("コピーしました")


def show_error(title: str, detail: str = "", parent=None):
    try:
        from ..logbus import log

        log.error("エラー", f"{title}\n{(detail or '').rstrip()}")
    except Exception:
        pass
    ErrorDialog(title, detail or "（詳細なし）", parent).exec()


def show_exception(title: str, ex: BaseException, parent=None):
    show_error(title, "".join(traceback.format_exception(ex)), parent)


class _Bridge(QObject):
    """別スレッドで起きたエラーも、画面のスレッドで窓を出すための中継。"""
    error = Signal(str, str)


_bridge: _Bridge | None = None


def report_error(title: str, detail: str):
    """どのスレッドからでも呼べる「エラー窓を出す」。"""
    if _bridge is not None:
        _bridge.error.emit(title, detail)
    elif sys.__stderr__:
        sys.__stderr__.write(f"{title}\n{detail}\n")


def install_excepthook():
    """想定外のエラー（画面の処理中・別スレッド中とも）もすべて全文の窓で出す。
    QApplication を作った後、画面のスレッドで呼ぶこと。"""
    global _bridge
    _bridge = _Bridge()
    _bridge.error.connect(lambda t, d: show_error(t, d), Qt.QueuedConnection)

    def hook(exc_type, exc, tb):
        text = "".join(traceback.format_exception(exc_type, exc, tb))
        if sys.__stderr__:
            sys.__stderr__.write(text)
        report_error("予期しないエラーが起きました", text)

    def thread_hook(args):
        if args.exc_type is SystemExit:
            return
        text = "".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback))
        name = args.thread.name if args.thread else "?"
        report_error(f"予期しないエラーが起きました（処理: {name}）", text)

    sys.excepthook = hook
    threading.excepthook = thread_hook
