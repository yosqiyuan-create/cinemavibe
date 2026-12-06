"""映画の設定（音声・字幕・解析）・相談と台本（Claude への相談・相談文・台本を作る）・集中モードの準備・台本ライブラリ の小窓。"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QDialog, QGridLayout, QHBoxLayout, QLabel, QListWidget,
                               QListWidgetItem, QMessageBox, QPlainTextEdit, QPushButton, QVBoxLayout)

from .. import focus_mode, generator


class LibraryDialog(QDialog):
    """台本ライブラリ: 保存されている台本の一覧（映画名）から 1 本を選んで「削除」する。一括削除はしない。"""

    def __init__(self, parent=None, on_deleted=None):
        super().__init__(parent)
        self.setWindowTitle("台本ライブラリ")
        self.resize(620, 440)
        self._on_deleted = on_deleted  # 削除した台本のファイルを受け取る（開いている映画の台本だった時のため）
        lay = QVBoxLayout(self)
        info = QLabel("保存されている台本の一覧です。1 本を選んで「削除」を押すと、確かめてから、その台本だけを削除します。")
        info.setWordWrap(True)
        lay.addWidget(info)
        self.list = QListWidget()
        self.list.setSelectionMode(QAbstractItemView.SingleSelection)  # 1 本ずつ（一括削除はしない）
        self.list.itemSelectionChanged.connect(self._update)
        lay.addWidget(self.list, 1)
        self.empty = QLabel("保存されている台本はありません。")
        self.empty.setStyleSheet("color:#888")
        lay.addWidget(self.empty)
        row = QHBoxLayout()
        row.addStretch(1)
        self.btn_delete = QPushButton("削除")
        self.btn_delete.clicked.connect(self.delete_selected)
        row.addWidget(self.btn_delete)
        close = QPushButton("閉じる")
        close.clicked.connect(self.accept)
        row.addWidget(close)
        lay.addLayout(row)
        self.reload()

    def reload(self):
        self.list.clear()
        for it in generator.list_library():
            when = it["created"].replace("T", " ")[:16]
            item = QListWidgetItem(it["movie"] + (f"　（{when} に作成）" if when else ""))
            item.setData(Qt.UserRole, it)
            item.setToolTip(str(it["path"]))
            self.list.addItem(item)
        self.empty.setVisible(self.list.count() == 0)
        self._update()

    def _update(self):
        self.btn_delete.setEnabled(len(self.list.selectedItems()) == 1)

    def delete_selected(self):
        items = self.list.selectedItems()
        if len(items) != 1:
            return
        it = items[0].data(Qt.UserRole)
        ans = QMessageBox.question(
            self, "台本を削除",
            f"次の台本を削除しますか？\n\n{it['movie']}\n\n削除した台本は元に戻せません"
            "（映画はそのまま残ります。もう一度「台本を作る」で作り直せます）。",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if ans != QMessageBox.Yes:
            return
        try:
            generator.delete_from_library(it["path"])
        except Exception as ex:  # noqa: BLE001
            from .errors import show_exception

            show_exception(f"台本を削除できませんでした: {it['movie']}", ex, self)
            self.reload()
            return
        if self._on_deleted:
            self._on_deleted(it["path"])
        self.reload()


class MovieDialog(QDialog):
    """映画を開いた時に前に出す窓（1 つ目の窓）: 作品（ISO の時だけ）・音声・字幕・「解析」だけ。

    「解析」を押すと窓を閉じてメイン画面に戻り、解析（場面の検出と数）だけを行う（台本はまだ作らない）。
    この窓は 1 つだけ作って使い回す（メイン画面が音声・字幕の選択をここから読む）。「映画の設定…」で開き直せる。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("映画の設定")
        self.resize(560, 220)
        self.analyze_requested = False  # 「解析」で閉じたか
        lay = QVBoxLayout(self)
        self.movie_label = QLabel("")
        self.movie_label.setStyleSheet("font-weight: bold; font-size: 15px;")
        self.movie_label.setWordWrap(True)
        lay.addWidget(self.movie_label)
        grid = QGridLayout()
        self.lbl_title = QLabel("作品")
        self.cmb_title = QComboBox()
        grid.addWidget(self.lbl_title, 0, 0)
        grid.addWidget(self.cmb_title, 0, 1)
        grid.addWidget(QLabel("音声"), 1, 0)
        self.cmb_audio = QComboBox()
        grid.addWidget(self.cmb_audio, 1, 1)
        grid.addWidget(QLabel("字幕"), 2, 0)
        self.cmb_sub = QComboBox()
        grid.addWidget(self.cmb_sub, 2, 1)
        grid.setColumnStretch(1, 1)
        lay.addLayout(grid)
        self.lbl_title.hide()
        self.cmb_title.hide()
        lay.addStretch(1)
        row = QHBoxLayout()
        row.addStretch(1)
        self.btn_analyze = QPushButton("解析")
        self.btn_analyze.setDefault(True)
        self.btn_analyze.clicked.connect(self._analyze)
        row.addWidget(self.btn_analyze)
        lay.addLayout(row)

    def set_movie(self, name: str):
        self.movie_label.setText(name)

    def open_front(self):
        """窓を前に出す。"""
        self.analyze_requested = False
        self.show()
        self.raise_()
        self.activateWindow()

    def _analyze(self):
        self.analyze_requested = True
        self.accept()


class ConsultDialog(QDialog):
    """「相談と台本」の窓: Claude への相談（解析の数が入った文。読むだけ）・相談文の欄・「台本を作る」「閉じる」。

    「台本を作る」を押すと窓を閉じてメイン画面に戻り、保持した解析結果から台本を作る。「閉じる」は台本を作らずに閉じる。
    どちらで閉じても、貼った相談文はその映画の相談記録になる（台本を作る時に conditions.py が言葉を読んで反映する）。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("相談と台本")
        self.resize(680, 620)
        self.make_requested = False  # 「台本を作る」で閉じたか
        lay = QVBoxLayout(self)
        self.movie_label = QLabel("")
        self.movie_label.setStyleSheet("font-weight: bold; font-size: 15px;")
        self.movie_label.setWordWrap(True)
        lay.addWidget(self.movie_label)
        lay.addWidget(QLabel("Claudeへの相談（選んで ⌘C でコピーできます）"))
        self.prompt = QPlainTextEdit()
        self.prompt.setReadOnly(True)
        self.prompt.setMaximumHeight(130)
        lay.addWidget(self.prompt)
        lay.addWidget(QLabel("相談文（Claude の返事を、ここに貼り付けてください）"))
        self.consult = QPlainTextEdit()
        self.consult.setPlaceholderText("Claude の返事をここに貼り付けてください（無くても、解析だけで台本を作れます）")
        lay.addWidget(self.consult, 1)
        row = QHBoxLayout()
        row.addStretch(1)
        self.btn_close = QPushButton("閉じる")
        self.btn_close.clicked.connect(self.accept)
        self.btn_make = QPushButton("台本を作る")
        self.btn_make.setDefault(True)
        self.btn_make.clicked.connect(self._make)
        row.addWidget(self.btn_close)
        row.addWidget(self.btn_make)
        lay.addLayout(row)

    def set_movie(self, name: str, prompt: str, consult: str):
        self.movie_label.setText(name)
        self.prompt.setPlainText(prompt)
        self.consult.setPlainText(consult)

    def set_prompt(self, prompt: str):
        if self.prompt.toPlainText() != prompt:
            self.prompt.setPlainText(prompt)

    def consult_text(self) -> str:
        return self.consult.toPlainText().strip()

    def open_front(self):
        self.make_requested = False
        self.show()
        self.raise_()
        self.activateWindow()

    def _make(self):
        self.make_requested = True
        self.accept()


class FocusGuideDialog(QDialog):
    """集中モード連動に要るショートカットの作り方の案内（日本語、全文コピー付き）。"""

    def __init__(self, parent=None, miss: list[str] | None = None):
        super().__init__(parent)
        self.setWindowTitle("集中モードの準備 - シネマバイブ by Urushihara")
        self.resize(720, 620)
        lay = QVBoxLayout(self)
        head = QLabel("再生中に通知が出ないようにする準備（Mac の「ショートカット」を 3 つ作ります）")
        head.setWordWrap(True)
        head.setStyleSheet("font-weight: bold; font-size: 14px;")
        lay.addWidget(head)
        self.text = QPlainTextEdit()
        self.text.setReadOnly(True)
        lay.addWidget(self.text, 1)
        self.state = QLabel("")
        self.state.setWordWrap(True)
        lay.addWidget(self.state)
        row = QHBoxLayout()
        b_check = QPushButton("確かめ直す")
        b_check.clicked.connect(self.check)
        b_copy = QPushButton("全文をコピー")
        b_copy.clicked.connect(lambda: (QGuiApplication.clipboard().setText(self.text.toPlainText()),
                                        self.state.setText("コピーしました")))
        b_close = QPushButton("閉じる")
        b_close.clicked.connect(self.accept)
        row.addWidget(b_check)
        row.addStretch(1)
        row.addWidget(b_copy)
        row.addWidget(b_close)
        lay.addLayout(row)
        self.text.setPlainText(focus_mode.guide_text(miss))

    def check(self) -> bool:
        if not focus_mode.supported():
            self.state.setText("この OS では集中モードの連動はできません（Mac のみ）。")
            return False
        try:
            miss = focus_mode.missing()
        except Exception as ex:  # noqa: BLE001
            self.state.setText(f"確かめられませんでした: {ex}")
            return False
        self.text.setPlainText(focus_mode.guide_text(miss))
        if miss:
            self.state.setText("まだ見つかりません: " + "、".join(f"「{n}」" for n in miss))
            return False
        self.state.setText("3 つとも見つかりました。次の再生から、集中モードが自動で入ります。")
        return True
