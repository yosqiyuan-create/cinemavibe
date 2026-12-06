"""相談記録・相談の条件をパターン集へ・集中モードの準備・台本ライブラリ（一覧と削除） の小窓。"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QDialog, QHBoxLayout, QHeaderView, QLabel, QListWidget,
                               QListWidgetItem, QMessageBox, QPlainTextEdit, QPushButton, QTableWidget,
                               QTableWidgetItem, QVBoxLayout)

from .. import datastore, focus_mode, generator, records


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


class ConsultDialog(QDialog):
    """相談記録を付ける: 映画の名前・相談の文章の貼り付け欄・「記録」だけの窓。
    貼り付けた文章はその映画の相談記録になり、台本を作る時に条件として反映される（conditions.py が読む）。"""

    def __init__(self, parent, movie_name: str, text: str = ""):
        super().__init__(parent)
        self.setWindowTitle("相談記録を付ける")
        self.resize(640, 560)
        lay = QVBoxLayout(self)
        self.movie_label = QLabel(movie_name)
        self.movie_label.setStyleSheet("font-weight: bold; font-size: 15px;")
        self.movie_label.setWordWrap(True)
        lay.addWidget(self.movie_label)
        self.text = QPlainTextEdit(text)
        self.text.setPlaceholderText("相談の文章をここに貼り付けてください")
        self.text.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        lay.addWidget(self.text, 1)
        row = QHBoxLayout()
        row.addStretch(1)
        self.btn_record = QPushButton("記録")
        self.btn_record.setDefault(True)
        self.btn_record.clicked.connect(self.accept)
        row.addWidget(self.btn_record)
        lay.addLayout(row)
        self.text.textChanged.connect(self._update)
        self._update()

    def _update(self):
        self.btn_record.setEnabled(bool(self.text.toPlainText().strip()))

    def value(self) -> str:
        """貼り付けた文章"""
        return self.text.toPlainText().strip()


class ReflectDialog(QDialog):
    """相談記録の「決まった条件」のうち、共通パターン集へまだ反映していない物の一覧・書き出し・反映済みの印。"""

    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("相談の条件をパターン集へ（未反映の一覧）")
        self.resize(1000, 520)
        lay = QVBoxLayout(self)
        info = QLabel("相談記録の条件は、その映画の台本にそのまま効きます。これから観るほかの映画にも効かせたい条件だけ、"
                      "パターン集へ足します。\n"
                      "①「未反映の条件をコピー」→ ② それを Muse に渡す → "
                      "③ Muse が作った指示どおりにパターン集へ足す → "
                      "④ 済んだ記録を選んで「反映済みにする」。")
        info.setWordWrap(True)
        lay.addWidget(info)
        pr = QLabel("原則（パターンの追加・既定の判定はこれに沿う）: " + " ".join(records.principles()))
        pr.setWordWrap(True)
        pr.setStyleSheet("background:#fff6e5; color:#321; padding:6px; border-radius:4px;")
        lay.addWidget(pr)
        top = QHBoxLayout()
        self.show_done = QCheckBox("反映済みも表示する")
        self.show_done.toggled.connect(self.reload)
        top.addWidget(self.show_done)
        top.addStretch(1)
        self.count = QLabel()
        top.addWidget(self.count)
        lay.addLayout(top)
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["状態", "相談日", "映画", "見せ場", "決まった条件", "足したパターン ID"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setWordWrap(True)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(3, QHeaderView.Stretch)
        hh.setSectionResizeMode(4, QHeaderView.Stretch)
        lay.addWidget(self.table, 1)
        row = QHBoxLayout()
        self.btn_export = QPushButton("未反映の条件をコピー")
        self.btn_export.setToolTip("未反映の条件をまとめた書き出しの文を、そのままコピーします。")
        self.btn_export.setDefault(True)
        self.btn_export.clicked.connect(self.export)
        self.btn_mark = QPushButton("選んだ記録を反映済みにする")
        self.btn_mark.clicked.connect(lambda: self.mark(True))
        self.btn_unmark = QPushButton("選んだ記録を未反映に戻す")
        self.btn_unmark.clicked.connect(lambda: self.mark(False))
        close = QPushButton("閉じる")
        close.clicked.connect(self.accept)
        for b in (self.btn_export, self.btn_mark, self.btn_unmark):
            row.addWidget(b)
        row.addStretch(1)
        row.addWidget(close)
        lay.addLayout(row)
        self.last_export = None
        self.reload()

    def reload(self):
        self.recs = records.consultation_records(include_reflected=self.show_done.isChecked())
        self.table.setRowCount(len(self.recs))
        for i, r in enumerate(self.recs):
            vals = ["反映済み" if r.get("reflected") else "未反映", str(r.get("date", "")).replace("T", " "),
                    r.get("movie") or r.get("file", ""), r.get("highlights", ""),
                    r.get("conditions", ""), ", ".join(r.get("patterns_changed") or [])]
            for j, v in enumerate(vals):
                self.table.setItem(i, j, QTableWidgetItem(str(v)))
        self.table.resizeRowsToContents()
        pending = sum(1 for r in self.recs if not r.get("reflected"))
        self.count.setText(f"未反映 {pending} 件")
        self.btn_export.setEnabled(pending > 0)
        self.btn_unmark.setVisible(self.show_done.isChecked())

    def _selected_ids(self):
        rows = sorted({i.row() for i in self.table.selectedIndexes()})
        return [self.recs[i]["id"] for i in rows if i < len(self.recs)]

    def export(self):
        """未反映の条件の書き出し（パターン集へ足す相談用の文）を、そのままコピーする（別の窓は開かない）。"""
        pend = [r for r in self.recs if not r.get("reflected")]
        text = records.export_text(pend)
        QGuiApplication.clipboard().setText(text)
        self.last_export = text
        self.count.setText(f"未反映 {len(pend)} 件 ・ 条件の書き出し（{len(text)} 文字）をコピーしました")

    def mark(self, done: bool):
        ids = self._selected_ids()
        if not ids:
            QMessageBox.information(self, "相談記録", "一覧から記録を選んでください（複数選べます）。")
            return
        if done and QMessageBox.question(
                self, "反映済みにする",
                f"選んだ {len(ids)} 件を「反映済み」にして、未反映の一覧から外しますか？\n"
                "（パターン集への追加が済んでいることを確認してから押してください。後で未反映に戻せます）") != QMessageBox.Yes:
            return
        pv = str(datastore.load("patterns.json").get("patterns_version", ""))
        n = records.mark_reflected(ids, done, pv)
        from ..logbus import log
        log.info("相談", f"{n} 件を{'反映済み' if done else '未反映'}にしました（パターン集の版 {pv}）")
        self.reload()


class FocusGuideDialog(QDialog):
    """集中モード連動に要るショートカットの作り方の案内（日本語、全文コピー付き）。"""

    def __init__(self, parent=None, miss: list[str] | None = None):
        super().__init__(parent)
        self.setWindowTitle("集中モードの準備 - シネマバイブ by Urushihara")
        self.resize(720, 620)
        lay = QVBoxLayout(self)
        head = QLabel("再生中に通知が出ないようにする準備（Mac の「ショートカット」を 2 つ作ります）")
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
        self.state.setText("2 つとも見つかりました。次の再生から、集中モードが自動で入ります。")
        return True
