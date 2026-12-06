"""メイン画面の中の「プロンプト」の場所: 状態の表示・全文の表示欄・「コピー」ボタン。

一番上の「状態」に、今アプリが何をしているか（映画を調べています・台本を作っています など）と、
終わった時の「終了」を出す（変換ソフトの状態表示と同じ考え方）。その下に進み具合のバーを置ける（add_progress）。

ふだんは、アプリが作るプロンプト（Claude に渡す、この映画の相談の文章）を全文で出す。
エラーが出た時は、同じ場所にエラーの全文（と、直してもらうためのお願い）を出す。
「コピー」は、いま表示している全文をそのままコピーする。長い時は右のスクロールバーで最後まで読める。
"""
from __future__ import annotations

import sys

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont, QGuiApplication
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget

# Mac の「スクロール中だけ出る」バーにせず、いつも見えるバーにする
SCROLLBAR_STYLE = """
QScrollBar:vertical { width: 14px; background: #eeeeee; margin: 0; }
QScrollBar::handle:vertical { background: #9a9a9a; min-height: 40px; border-radius: 5px; margin: 2px; }
QScrollBar::handle:vertical:hover { background: #707070; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: none; }
"""


# 状態の種類 → 文字の色
STATUS_COLORS = {"idle": "#555", "busy": "#0a5cc2", "done": "#1a7f37", "error": "#c00"}


class PromptPanel(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self._lay = lay
        self.status_label = QLabel("")
        self.status_label.setWordWrap(True)
        lay.addWidget(self.status_label)
        self.status_kind = "idle"
        self.set_status("待機中")
        self.heading = QLabel("プロンプト")
        self.heading.setStyleSheet("font-weight: bold;")
        lay.addWidget(self.heading)
        self.text = QPlainTextEdit()
        self.text.setReadOnly(True)
        self.text.setFont(QFont("Hiragino Sans" if sys.platform == "darwin" else "Meiryo"))
        self.text.setLineWrapMode(QPlainTextEdit.WidgetWidth)
        self.text.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOn)
        self.text.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.text.verticalScrollBar().setStyleSheet(SCROLLBAR_STYLE)
        lay.addWidget(self.text, 1)
        row = QHBoxLayout()
        self.state = QLabel("")
        self.state.setStyleSheet("color:#888")
        row.addWidget(self.state, 1)
        self.btn_copy = QPushButton("コピー")
        self.btn_copy.setToolTip("上に表示している全文を、そのままコピーします。")
        self.btn_copy.clicked.connect(self.copy)
        row.addWidget(self.btn_copy)
        lay.addLayout(row)
        self._full = ""
        self.error_mode = False

    def set_status(self, text: str, kind: str = "idle"):
        """状態の表示（kind: idle 待機・busy 作業中・done 終了・error エラー）。"""
        self.status_kind = kind
        self.status_label.setText(f"状態: {text}")
        self.status_label.setStyleSheet(
            f"font-weight: bold; font-size: 14px; color:{STATUS_COLORS.get(kind, '#555')};"
            "padding: 6px; border: 1px solid #ccc; border-radius: 4px;")

    def status_text(self) -> str:
        return self.status_label.text().removeprefix("状態: ")

    def add_progress(self, widget):
        """進み具合のバーを、状態の表示のすぐ下に置く。"""
        self._lay.insertWidget(1, widget)

    def show_prompt(self, text: str):
        """ふだんのプロンプトを出す。"""
        self.error_mode = False
        self.heading.setText("プロンプト")
        self.heading.setStyleSheet("font-weight: bold;")
        self._set(text)

    def show_error(self, title: str, text: str):
        """エラーの全文（を含む文）を出す。見出しを赤くして、エラーだと分かるようにする。"""
        self.error_mode = True
        self.heading.setText(f"エラーの全文 — {title}")
        self.heading.setStyleSheet("font-weight: bold; color:#c00;")
        self._set(text)

    def _set(self, text: str):
        self._full = text
        self.text.setPlainText(text)
        self.state.setText(f"全文 {len(text)} 文字")

    def full_text(self) -> str:
        return self._full

    def copy(self):
        QGuiApplication.clipboard().setText(self._full)
        self.state.setText(f"全文（{len(self._full)} 文字）をコピーしました")
