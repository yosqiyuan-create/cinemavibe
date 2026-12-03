"""相談記録・鑑賞後の感想・外部プレーヤー同期 の小窓。"""
from __future__ import annotations

import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QLabel,
                               QLineEdit, QPlainTextEdit, QPushButton, QVBoxLayout)

from .. import datastore, records


class ConsultDialog(QDialog):
    """Muse との相談（アプリの外で行う）の結果を相談記録に残す。"""

    def __init__(self, parent, movie_name: str, presets: list[dict], current_preset: str):
        super().__init__(parent)
        self.setWindowTitle("相談記録を付ける")
        self.resize(560, 440)
        lay = QVBoxLayout(self)
        info = QLabel(f"<b>{movie_name}</b><br>"
                      "Muse との相談はアプリの外で行い、決まった条件は共通のシーンパターン集（patterns.json）に足してください。"
                      "ここではその記録を残します（映画専用の上書き設定にはなりません）。")
        info.setWordWrap(True)
        lay.addWidget(info)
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
        pv = datastore.load("patterns.json").get("patterns_version", "")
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
            self.scene.addItem(f"{sc['start']:.1f}秒〜 {sc['kind']} → {', '.join(pats) or '基本'}", (sc["id"], pats, sc["start"]))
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
