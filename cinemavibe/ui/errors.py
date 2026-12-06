"""エラーの全文表示（「全文をコピー」ボタン付き）。

ふだんは、メイン画面の「プロンプト」の場所にエラーの全文を出す（「コピー」でコピーできる）。
そこが見えない・使えない時（起動の途中・全画面・別の窓が操作を止めている間など）は、エラー窓（ErrorDialog）も出す。
"""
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


def error_full_text(title: str, detail: str) -> str:
    """エラーの全文（見出し・詳細・アプリと環境）。エラー窓・メイン画面のプロンプトの場所・コピーで同じ文を使う。"""
    return f"{title}\n\n{(detail or '（詳細なし）').rstrip()}\n\n---\n{env_info()}"


_sink = None  # エラーの全文を受け取る物（(title, full) → 見える所に出せたら True）


def set_error_sink(fn):
    """エラーの全文の出し先を登録する（None で外す）。"""
    global _sink
    _sink = fn


class ErrorDialog(QDialog):
    def __init__(self, title: str, detail: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("エラー - シネマバイブ by Urushihara")
        self.resize(760, 480)
        full = error_full_text(title, detail)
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

        log.error("エラー", title)  # 見出し（説明）はログ窓だけ
        log.record((detail or "").rstrip() or title, "error")  # エラーの全文をそのまま（ログ欄・ログ窓）
    except Exception:
        pass
    full = error_full_text(title, detail)
    if _sink is not None:
        try:
            shown = _sink(title, full)
        except Exception:  # noqa: BLE001  画面が閉じられた後など → 下のエラー窓で必ず見せる
            shown = False
        if shown:
            from PySide6.QtWidgets import QApplication

            # 別の窓が操作を止めている間は、メイン画面を触れないので、その上にエラー窓も出す
            if QApplication.activeModalWidget() is None:
                return
    ErrorDialog(title, detail or "（詳細なし）", parent).exec()


def show_notice(title: str, text: str = "", parent=None):
    """エラーではない案内（「先に映画を開いてください」など）。小さな知らせの窓だけを出す。
    メイン画面のプロンプトの場所（エラーの全文）には送らない。"""
    from PySide6.QtWidgets import QMessageBox

    try:
        from ..logbus import log

        log.info("案内", f"{title} {text}".strip())
    except Exception:
        pass
    QMessageBox.information(parent, title, text or title)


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
