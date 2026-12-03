"""相談記録・鑑賞後の感想・外部プレーヤー同期 の小窓。"""
from __future__ import annotations

import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout,
                               QHBoxLayout, QHeaderView, QLabel, QMessageBox, QTableWidget, QTableWidgetItem,
                               QLineEdit, QPlainTextEdit, QPushButton, QVBoxLayout)

from .. import datastore, focus_mode, records
from .editor import KIND_JA


class ConsultDialog(QDialog):
    """Muse との相談（アプリの外で行う）の結果を相談記録に残す。"""

    def __init__(self, parent, movie_name: str, presets: list[dict], current_preset: str, summary: dict | None = None):
        super().__init__(parent)
        self.setWindowTitle("相談記録を付ける")
        self.resize(580, 600)
        lay = QVBoxLayout(self)
        info = QLabel(f"<b>{movie_name}</b><br>"
                      "Muse との相談はアプリの外で行い、決まった条件は共通のシーンパターン集（patterns.json）に足してください。"
                      "ここではその記録を残します（映画専用の上書き設定にはなりません。"
                      "例外は下の「検出のみ」の物を、この映画で振動させるかどうかだけです）。<br>"
                      "書いた「決まった条件」は「鑑賞後・データ」タブの「相談の条件をパターン集へ」に未反映として並び、"
                      "テキストに書き出して Muse に渡せます。")
        info.setWordWrap(True)
        lay.addWidget(info)
        from ..vision import summary_text
        if summary and summary.get("video"):
            st = "解析の結果（判断の材料）: " + summary_text(summary)
        elif summary:
            st = f"解析の結果: 音だけで解析済み（場面 {summary.get('scenes', 0)} 個）。映像解析は切ってあります。"
        else:
            st = "まだ下見をしていません。上の「下見（解析のみ）」を押すと、雨・雷などの検出数をここで見られます。"
        self.summary_label = QLabel(st)
        self.summary_label.setWordWrap(True)
        self.summary_label.setStyleSheet("background:#eef4ff; color:#123; padding:6px; border-radius:4px;")
        lay.addWidget(self.summary_label)
        pdata = datastore.load("patterns.json")
        self.principle_label = QLabel("<b>原則</b>: " + "<br>".join(records.principles(pdata)))
        self.principle_label.setWordWrap(True)
        self.principle_label.setStyleSheet("background:#fff6e5; color:#321; padding:6px; border-radius:4px;")
        lay.addWidget(self.principle_label)
        # 「検出のみ」のパターン: 既定は振動なし。相談でこの映画に指定した物だけ振動させる
        self.enable_boxes: dict[str, QCheckBox] = {}
        dops = records.detect_only_patterns(pdata)
        if dops:
            lay.addWidget(QLabel("検出のみ（既定は振動なし）。この映画で振動させると決めた物だけ印を付けてください:"))
            for p in dops:
                kind = p.get("match", {}).get("kind")
                n = summary.get(kind) if (summary and summary.get("video") and isinstance(kind, str)) else None
                cb = QCheckBox(f"{p.get('name', p['id'])}（{p['id']}）"
                               + (f" … この映画で検出 {n} 箇所" if n is not None else ""))
                cb.setToolTip(p.get("note", ""))
                self.enable_boxes[p["id"]] = cb
                lay.addWidget(cb)
        form = QFormLayout()
        self.highlights = QPlainTextEdit()
        self.highlights.setPlaceholderText("相談した見せ場（例: 冒頭の上陸シーン、ラストの爆発）")
        self.conditions = QPlainTextEdit()
        self.conditions.setPlaceholderText("決まった条件（例: 連射は胸と腹をバラバラに、強さは控えめに）")
        self.patterns = QLineEdit()
        self.patterns.setPlaceholderText("足した・直したパターン ID（カンマ区切り。例: gun_burst, rain）")
        self.preset = QComboBox()
        for p in presets:
            self.preset.addItem(p["name"], p["id"])
        i = self.preset.findData(current_preset)
        self.preset.setCurrentIndex(max(0, i))
        pv = pdata.get("patterns_version", "")
        form.addRow("見せ場", self.highlights)
        form.addRow("決まった条件", self.conditions)
        form.addRow("パターン", self.patterns)
        form.addRow("ジャンル", self.preset)
        form.addRow("パターン集の版", QLabel(str(pv)))
        lay.addLayout(form)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText("相談済みとして記録")
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self.patterns_version = str(pv)

    def enabled_patterns(self) -> list[str]:
        return [pid for pid, cb in self.enable_boxes.items() if cb.isChecked()]

    def values(self):
        pats = [x.strip() for x in self.patterns.text().split(",") if x.strip()]
        return (self.highlights.toPlainText().strip(), self.conditions.toPlainText().strip(), pats,
                self.preset.currentData(), self.patterns_version)


class FeedbackDialog(QDialog):
    """鑑賞後の感想・修正（ここは強く／弱く、判定の当たり／外れ）を記録。"""

    def __init__(self, parent, script, now_t: float, cid: str):
        super().__init__(parent)
        self.setWindowTitle("鑑賞後の感想・修正")
        self.resize(560, 360)
        self.cid = cid
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("場面を選んで「強く／弱く」と、判定が当たっていたかを記録します。次の変換から反映されます。"))
        form = QFormLayout()
        self.scene = QComboBox()
        scenes = script.scenes if script else []
        best = 0
        for i, sc in enumerate(scenes):
            pats = sorted({e.pattern for e in script.events if e.scene == sc["id"]})
            kind = KIND_JA.get(sc["kind"], sc["kind"]) + (f"・{sc['direction']}" if sc.get("direction") else "")
            self.scene.addItem(f"{sc['start']:.1f}秒〜 {kind} → {', '.join(pats) or '基本'}", (sc["id"], pats, sc["start"]))
            if sc["start"] <= now_t:
                best = i
        self.scene.setCurrentIndex(best)
        self.direction = QComboBox()
        self.direction.addItems(["（そのまま）", "強く", "弱く"])
        self.hit = QComboBox()
        self.hit.addItems(["（記録しない）", "当たり", "外れ"])
        self.actual = QLineEdit()
        self.actual.setPlaceholderText("外れの時: 本当は何の場面だったか（分かれば）")
        self.note = QPlainTextEdit()
        self.note.setPlaceholderText("感想（自由に）")
        form.addRow("場面", self.scene)
        form.addRow("強さ", self.direction)
        form.addRow("判定", self.hit)
        form.addRow("本当は", self.actual)
        form.addRow("感想", self.note)
        lay.addLayout(form)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText("記録する")
        bb.accepted.connect(self._save)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def _save(self):
        data = self.scene.currentData()
        if data:
            sid, pats, t = data
            d = self.direction.currentText()
            d = d if d in ("強く", "弱く") else ""
            h = self.hit.currentText()
            h = h if h in ("当たり", "外れ") else None
            for p in pats or [""]:
                records.add_feedback(self.cid, t, d, p, sid, self.note.toPlainText().strip(), h, self.actual.text().strip())
        self.accept()


class ExternalSyncDialog(QDialog):
    """Vision Pro 側のプレーヤー等で映像を流し、Mac は振動だけを進める時の時計（開始の手合わせ＋ズレ直し）。"""

    def __init__(self, parent, clock, duration: float):
        super().__init__(parent)
        self.setWindowTitle("外部プレーヤーと合わせる（振動のみ）")
        self.clock = clock
        self.duration = duration
        self.pos = 0.0
        self.started_at = None
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("映像は外部のプレーヤーで流し、ここでは台本の時計だけを進めます。\n"
                             "「3秒後に開始」を押し、カウントが 0 になる瞬間に外部プレーヤーの再生を押してください。\n"
                             "ずれたら下の ±0.1秒 / ±1秒 で合わせます。"))
        self.lbl = QLabel("0:00:00.0")
        self.lbl.setAlignment(Qt.AlignCenter)
        self.lbl.setStyleSheet("font-size: 28px;")
        lay.addWidget(self.lbl)
        row = QHBoxLayout()
        for text, fn in (("3秒後に開始", self.countdown), ("一時停止", self.pause), ("再開", self.resume),
                         ("−1秒", lambda: self.nudge(-1)), ("−0.1秒", lambda: self.nudge(-0.1)),
                         ("+0.1秒", lambda: self.nudge(0.1)), ("+1秒", lambda: self.nudge(1)),
                         ("先頭へ", self.reset)):
            b = QPushButton(text)
            b.clicked.connect(fn)
            row.addWidget(b)
        lay.addLayout(row)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)
        self.timer.start(50)
        self.count_until = None

    def _now(self):
        if self.started_at is None:
            return self.pos
        return self.pos + time.monotonic() - self.started_at

    def _tick(self):
        if self.count_until is not None:
            left = self.count_until - time.monotonic()
            if left > 0:
                self.lbl.setText(f"開始まで {left:.1f}")
                return
            self.count_until = None
            self.resume()
        t = self._now()
        self.lbl.setText(f"{int(t // 3600)}:{int(t // 60 % 60):02d}:{t % 60:04.1f}")
        self.clock.report(t, self.started_at is not None, hard=True)

    def countdown(self):
        self.count_until = time.monotonic() + 3

    def pause(self):
        self.pos = self._now()
        self.started_at = None

    def resume(self):
        if self.started_at is None:
            self.started_at = time.monotonic()

    def nudge(self, d):
        self.pos += d
        self.pos = max(0.0, self.pos)

    def reset(self):
        self.pos = 0.0
        self.started_at = None

    def done(self, r):
        self.timer.stop()
        self.clock.report(self._now(), False, hard=True)
        super().done(r)


class SdkSettingsDialog(QDialog):
    """bHaptics 公式 SDK の appId / apiKey（データフォルダの settings.json に保存。リポジトリには入らない）。"""

    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("SDK の設定（bHaptics）")
        self.resize(520, 220)
        self.data = datastore.load("settings.json")
        b = self.data.setdefault("bhaptics", {})
        lay = QVBoxLayout(self)
        info = QLabel("developer.bhaptics.com（無料）で作った appId / apiKey を入れます。"
                      "このパソコンのデータフォルダ（settings.json）にだけ保存されます。")
        info.setWordWrap(True)
        lay.addWidget(info)
        form = QFormLayout()
        self.app_id = QLineEdit(str(b.get("app_id", "")))
        self.api_key = QLineEdit(str(b.get("api_key", "")))
        self.api_key.setEchoMode(QLineEdit.PasswordEchoOnEdit)
        self.frame_ms = QLineEdit(str(b.get("frame_ms", 60)))
        form.addRow("appId", self.app_id)
        form.addRow("apiKey", self.api_key)
        form.addRow("1 回の振動の長さ（ミリ秒）", self.frame_ms)
        lay.addLayout(form)
        bb = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        bb.accepted.connect(self._save)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def _save(self):
        b = self.data.setdefault("bhaptics", {})
        b["app_id"] = self.app_id.text().strip()
        b["api_key"] = self.api_key.text().strip()
        try:
            b["frame_ms"] = max(20, min(500, int(self.frame_ms.text())))
        except ValueError:
            b["frame_ms"] = 60
        datastore.save("settings.json", self.data)
        self.accept()


class ReflectDialog(QDialog):
    """相談記録の「決まった条件」のうち、共通パターン集へまだ反映していない物の一覧・書き出し・反映済みの印。"""

    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("相談の条件をパターン集へ（未反映の一覧）")
        self.resize(1000, 520)
        lay = QVBoxLayout(self)
        info = QLabel("相談で決まった条件は、共通パターン集（patterns.json）に足されて初めて次の変換に効きます。\n"
                      "①「テキストに書き出す」→ ② その書き出しファイルを Muse に渡す → ③ Muse が作った指示どおりにパターン集へ足す → "
                      "④ 済んだ記録を選んで「反映済みにする」。アプリが文章を自動でパターンに変えることはしません。")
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
        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(["状態", "相談日", "映画", "ジャンル", "見せ場", "決まった条件", "足したパターン ID"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setWordWrap(True)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(4, QHeaderView.Stretch)
        hh.setSectionResizeMode(5, QHeaderView.Stretch)
        lay.addWidget(self.table, 1)
        row = QHBoxLayout()
        self.btn_export = QPushButton("テキストに書き出す（未反映をすべて）")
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
                    r.get("movie") or r.get("file", ""), r.get("preset", ""), r.get("highlights", ""),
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
        pend = [r for r in self.recs if not r.get("reflected")]
        path = records.export_pending(pend)
        self.last_export = path
        from ..logbus import log
        log.info("相談", f"未反映の相談条件 {len(pend)} 件を書き出しました: {path}")
        box = QMessageBox(self)
        box.setWindowTitle("書き出しました")
        box.setText(f"未反映の条件 {len(pend)} 件を書き出しました。このファイルを Muse に渡してください。\n\n{path}")
        open_btn = box.addButton("フォルダを開く", QMessageBox.ActionRole)
        copy_btn = box.addButton("中身をコピー", QMessageBox.ActionRole)
        box.addButton(QMessageBox.Ok)
        box.exec()
        if box.clickedButton() is open_btn:
            datastore.open_folder(path.parent)
        elif box.clickedButton() is copy_btn:
            QGuiApplication.clipboard().setText(path.read_text(encoding="utf-8"))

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
