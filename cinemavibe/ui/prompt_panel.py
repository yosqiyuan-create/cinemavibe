"""メイン画面の右の場所: 状態の表示・ログ欄・「プロンプトをコピー」「全コピー」ボタン（3D Converter の「ログ」欄と同じ作り）。

一番上の「状態」に、今アプリが何をしているか（映画を調べています・台本を作っています など）と、
終わった時の「終了」を出す。その下に進み具合のバーを置ける（add_progress）。

欄には、処理の記録そのもの（実行したコマンド・その出力・エラーの全文）を、説明文を付けずにそのまま 1 行ずつ足していき、
いつも一番新しい行が見えるよう自動でスクロールする。作業が終わったら「終了」の行を出す。
日本語の説明文は欄に出さない（「映画: …」のような説明付きの記録は、ログ窓にだけ出す）。
アプリが作るプロンプト（Claude に渡す相談の文・エラーの報告の文）も欄には出さず、「プロンプトをコピー」でコピーする。
「全コピー」は欄の全文をそのままコピーする。欄に出した内容は、ファイルにも自動で保存する
（データフォルダの logs/ に、起動ごとに 1 つ）。
"""
from __future__ import annotations

import datetime as _dt
import sys
import threading
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QGuiApplication, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget

# Mac の「スクロール中だけ出る」バーにせず、いつも見えるバーにする
SCROLLBAR_STYLE = """
QScrollBar:vertical { width: 14px; background: #1a1a2e; margin: 0; }
QScrollBar::handle:vertical { background: #6a6a80; min-height: 40px; border-radius: 5px; margin: 2px; }
QScrollBar::handle:vertical:hover { background: #8a8aa0; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: none; }
"""

# 状態の種類 → 文字の色
STATUS_COLORS = {"idle": "#555", "busy": "#0a5cc2", "done": "#1a7f37", "error": "#c00"}

# 欄の色（3D Converter のログ欄と同じ、暗い地に明るい文字）
BOX_BG = "#0a0a1e"
BOX_BG_COPIED = "#203050"
LINE_COLORS = {"info": "#d8d8e8", "warn": "#f0b040", "error": "#ff6b6b", "done": "#6ee07a"}



class _Relay(QObject):
    line = Signal(str, str)


class PromptPanel(QWidget):
    def __init__(self, parent=None, bus=None, log_dir: Path | None = None):
        """bus: LogBus。渡すと、処理の記録そのもの（log.record / cmd / output）を欄に 1 行ずつ足す。
        log_dir: 欄の内容を自動で保存するフォルダ（None なら保存しない）。"""
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self._lay = lay
        self.status_label = QLabel("")
        self.status_label.setWordWrap(True)
        lay.addWidget(self.status_label)
        self.status_kind = "idle"
        self._file_lock = threading.Lock()
        self._log_dir = Path(log_dir) if log_dir else None
        self._log_file = None
        self.log_path: Path | None = None
        self._last_prompt = ""
        self._last_block = ""
        self.error_mode = False

        head = QHBoxLayout()
        self.heading = QLabel("ログ")
        self.heading.setStyleSheet("font-weight: bold;")
        head.addWidget(self.heading)
        self.lbl_file = QLabel("")
        self.lbl_file.setStyleSheet("color:#888")
        head.addWidget(self.lbl_file, 1)
        self.btn_prompt = QPushButton("プロンプトをコピー")
        self.btn_prompt.setToolTip("Claude に渡すプロンプト（この映画の相談・エラーの報告）をコピーします。")
        self.btn_prompt.clicked.connect(self.copy_prompt)
        self.btn_prompt.setEnabled(False)
        head.addWidget(self.btn_prompt)
        self.btn_copy = QPushButton("全コピー")
        self.btn_copy.setToolTip("下のログ欄の全文を、そのままコピーします。")
        self.btn_copy.clicked.connect(self.copy)
        head.addWidget(self.btn_copy)
        lay.addLayout(head)

        self.text = QPlainTextEdit()
        self.text.setReadOnly(True)
        self.text.setMaximumBlockCount(100000)
        mono = QFont("Menlo" if sys.platform == "darwin" else "Consolas")
        mono.setStyleHint(QFont.Monospace)
        self.text.setFont(mono)
        self.text.setLineWrapMode(QPlainTextEdit.WidgetWidth)
        self.text.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOn)
        self.text.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.text.verticalScrollBar().setStyleSheet(SCROLLBAR_STYLE)
        self._set_box_bg(BOX_BG)
        lay.addWidget(self.text, 1)
        self.state = QLabel("")
        self.state.setStyleSheet("color:#888")
        lay.addWidget(self.state)

        self.set_status("待機中")
        # どのスレッドからの記録も、画面のスレッドで欄に足す
        self.relay = _Relay()
        self.relay.line.connect(self.append, Qt.QueuedConnection)
        self._bus = bus
        if bus is not None:
            for level, text in list(bus.records):  # 画面を作る前の記録（起動の途中など）も出す
                self.append(level, text)
            bus.subscribe_raw(self.post)

    # ------------------------------------------------------------ 状態
    def set_status(self, text: str, kind: str = "idle"):
        """状態の表示（kind: idle 待機・busy 作業中・done 終了・error エラー）。終了の時は欄にも「終了」の行を出す。"""
        self.status_kind = kind
        self.status_label.setText(f"状態: {text}")
        self.status_label.setStyleSheet(
            f"font-weight: bold; font-size: 14px; color:{STATUS_COLORS.get(kind, '#555')};"
            "padding: 6px; border: 1px solid #ccc; border-radius: 4px;")
        if kind == "done":
            self.mark_done()

    def status_text(self) -> str:
        return self.status_label.text().removeprefix("状態: ")

    def add_progress(self, widget):
        """進み具合のバーを、状態の表示のすぐ下に置く。"""
        self._lay.insertWidget(1, widget)

    def mark_done(self):
        """作業が終わった印の「終了」の行を欄に出す。"""
        self.append("done", "終了")

    # ------------------------------------------------------------ 欄に足す
    def post(self, level: str, line: str):
        """どのスレッドからでも呼べる「欄に 1 行足す」。画面のスレッドからは、順番が入れ替わらないよう、すぐ足す。"""
        try:
            if QThread.currentThread() is self.thread():
                self.append(level, line)
            else:
                self.relay.line.emit(level, line)
        except RuntimeError:  # 画面が閉じられた後
            pass

    def append(self, level: str, line: str):
        """欄の最後に足して、一番新しい行が見えるようスクロールする。ファイルにも同じ物を保存する。"""
        line = str(line)
        self._write_file(line)
        fmt = QTextCharFormat()
        fmt.setForeground(QColor(LINE_COLORS.get(level, LINE_COLORS["info"])))
        if level in ("error", "done"):
            fmt.setFontWeight(QFont.Bold)
        cur = QTextCursor(self.text.document())
        cur.movePosition(QTextCursor.End)
        if not self.text.document().isEmpty():
            cur.insertBlock()
        cur.insertText(line, fmt)
        self._scroll_to_end()
        self.state.setText(f"全文 {len(self.text.toPlainText())} 文字")

    def _scroll_to_end(self):
        self._scroll_now()
        # 折り返しの計算が後から済む時もあるので、少し後にもう一度一番下へ（欄が閉じられていたら何もしない）
        QTimer.singleShot(0, self, self._scroll_now)

    def _scroll_now(self):
        sb = self.text.verticalScrollBar()
        sb.setValue(sb.maximum())

    def show_prompt(self, text: str):
        """ふだんのプロンプト（この映画の相談）を「プロンプトをコピー」でコピーできるようにする（欄には出さない）。"""
        self.error_mode = False
        self.heading.setText("ログ")
        self.heading.setStyleSheet("font-weight: bold;")
        self._last_prompt = text or ""
        self._last_block = text or ""
        self.btn_prompt.setEnabled(bool(text))

    def show_error(self, title: str, text: str):
        """エラーの報告（直してもらうためのプロンプト）を「プロンプトをコピー」でコピーできるようにする。
        見出しを赤くして、エラーだと分かるようにする（エラーの全文そのものは、ログ欄に流れている）。"""
        self.error_mode = True
        self.heading.setText(f"エラーの全文 — {title}")
        self.heading.setStyleSheet("font-weight: bold; color:#c00;")
        self._last_prompt = ""
        self._last_block = text
        self.btn_prompt.setEnabled(bool(text))

    def last_block(self) -> str:
        """今の「プロンプトをコピー」でコピーされる文（相談のプロンプト、またはエラーの報告）。"""
        return self._last_block

    def copy_prompt(self):
        QGuiApplication.clipboard().setText(self._last_block)
        self.state.setText(f"プロンプト（{len(self._last_block)} 文字）をコピーしました")

    def full_text(self) -> str:
        return self.text.toPlainText()

    def copy(self):
        full = self.full_text()
        QGuiApplication.clipboard().setText(full)
        self.state.setText(f"全文（{len(full)} 文字）をコピーしました")
        # コピーしたことが分かるよう、欄の色を一瞬変える
        self._set_box_bg(BOX_BG_COPIED)
        QTimer.singleShot(300, self, self._restore_bg)

    def _restore_bg(self):
        self._set_box_bg(BOX_BG)

    def _set_box_bg(self, bg: str):
        self.text.setStyleSheet(f"QPlainTextEdit {{ background: {bg}; color: {LINE_COLORS['info']};"
                                " border: none; padding: 6px; selection-background-color: #2a2a48; }")

    # ------------------------------------------------------------ ファイルへの自動保存
    def _write_file(self, line: str):
        if self._log_dir is None:
            return
        with self._file_lock:
            if self._log_file is None:
                try:
                    self._log_dir.mkdir(parents=True, exist_ok=True)
                    path = self._log_dir / f"{_dt.datetime.now().strftime('%Y%m%d-%H%M%S')}_シネマバイブ.log"
                    self._log_file = open(path, "a", encoding="utf-8")
                    self.log_path = path
                except OSError:
                    self._log_dir = None
                    return
                self.lbl_file.setText(f"（自動保存: {path.name}）")
                self.lbl_file.setToolTip(str(path))
            try:
                self._log_file.write(line + "\n")
                self._log_file.flush()  # 途中で止まっても、そこまでの記録が残る
            except (OSError, ValueError):
                pass

    def close_log(self):
        """記録を受け取るのをやめて、保存ファイルを閉じる（画面を閉じる時）。"""
        if self._bus is not None:
            self._bus.unsubscribe_raw(self.post)
            self._bus = None
        with self._file_lock:
            if self._log_file is not None:
                try:
                    self._log_file.close()
                except OSError:
                    pass
                self._log_file = None

