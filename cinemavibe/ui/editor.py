"""台本の手直し（段階2）: イベント一覧を場面ごとに見て、個別に強くする・弱くする・消す。"""
from __future__ import annotations

import copy

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QDialog, QHBoxLayout, QHeaderView, QLabel,
                               QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout)

from ..devices import DEVICE_NAMES

KIND_JA = {"low": "低音の塊", "peak": "単発ピーク", "peaks": "ピークの並び", "burst": "連射・乱射",
           "periodic": "繰り返し", "sustain": "長く続く音", "quiet": "静寂", "scare": "驚かし",
           "thunder": "雷（光→音）", "rain": "雨（映像）", "flash": "光（映像）", "approach": "接近（映像＋音）",
           "flicker": "明かりのゆらぎ（映像）"}


def group_events(script):
    """場面（シーン ID）ごとにイベントをまとめる。シーン ID が無い台本は 1 秒ごとにまとめる。"""
    groups: dict = {}
    for e in script.events:
        key = ("s", e.scene) if e.scene is not None else ("t", int(e.start))
        groups.setdefault(key, []).append(e)
    kinds = {sc["id"]: sc["kind"] for sc in (script.scenes or [])}
    rows = []
    for key, evs in groups.items():
        rows.append({"key": key, "events": evs, "start": min(e.start for e in evs),
                     "end": max(e.start + e.duration for e in evs),
                     "kind": kinds.get(key[1], "") if key[0] == "s" else "",
                     "patterns": sorted({e.pattern for e in evs if e.pattern}),
                     "devices": sorted({e.device for e in evs})})
    rows.sort(key=lambda r: r["start"])
    return rows


class ScriptEditor(QDialog):
    def __init__(self, parent, script, on_seek, on_save):
        super().__init__(parent)
        self.setWindowTitle("台本の手直し（場面ごとに 強く／弱く／消す）")
        self.resize(980, 600)
        self.script = script
        self.original = copy.deepcopy(script.events)
        self.on_seek, self.on_save = on_seek, on_save
        self.edits: list[dict] = []
        lay = QVBoxLayout(self)
        top = QHBoxLayout()
        top.addWidget(QLabel("絞り込み:"))
        self.filter = QComboBox()
        self.filter.addItem("すべて", "")
        for k, v in KIND_JA.items():
            self.filter.addItem(v, k)
        self.filter.currentIndexChanged.connect(self.reload)
        top.addWidget(self.filter)
        top.addStretch(1)
        self.info = QLabel()
        top.addWidget(self.info)
        lay.addLayout(top)
        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(["開始", "終了", "場面の種類", "パターン", "デバイス", "イベント数", "最大の強さ"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.Stretch)
        self.table.doubleClicked.connect(lambda _: self.seek())
        lay.addWidget(self.table, 1)
        row = QHBoxLayout()
        for text, fn in (("この場面へ移動", self.seek), ("強くする（+20%）", lambda: self.scale(1.2)),
                         ("弱くする（−20%）", lambda: self.scale(0.8)), ("消す", self.delete),
                         ("すべて元に戻す", self.revert)):
            b = QPushButton(text)
            b.clicked.connect(fn)
            row.addWidget(b)
        row.addStretch(1)
        save = QPushButton("保存して閉じる")
        save.setDefault(True)
        save.clicked.connect(self.save)
        cancel = QPushButton("保存せず閉じる")
        cancel.clicked.connect(self.cancel)
        row.addWidget(save)
        row.addWidget(cancel)
        lay.addLayout(row)
        self.reload()

    def reload(self):
        f = self.filter.currentData()
        self.rows = [r for r in group_events(self.script) if not f or r["kind"] == f]
        self.table.setRowCount(len(self.rows))
        for i, r in enumerate(self.rows):
            vals = [f"{r['start']:.2f}", f"{r['end']:.2f}", KIND_JA.get(r["kind"], r["kind"] or "-"),
                    ", ".join(r["patterns"]) or "基本の振り分け",
                    "・".join(DEVICE_NAMES.get(d, d) for d in r["devices"]),
                    str(len(r["events"])), str(max(e.intensity for e in r["events"]))]
            for j, v in enumerate(vals):
                it = QTableWidgetItem(v)
                if j in (0, 1, 5, 6):
                    it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                self.table.setItem(i, j, it)
        self.info.setText(f"場面 {len(self.rows)} 個 / イベント {len(self.script.events)} 件")

    def _selected(self):
        idx = sorted({i.row() for i in self.table.selectedIndexes()})
        return [self.rows[i] for i in idx if i < len(self.rows)]

    def seek(self):
        sel = self._selected()
        if sel:
            self.on_seek(max(0.0, sel[0]["start"] - 1.0))

    def scale(self, f):
        for r in self._selected():
            for e in r["events"]:
                e.intensity = int(max(1, min(100, round(e.intensity * f))))
            self.edits.append({"start": r["start"], "action": "強く" if f > 1 else "弱く", "patterns": r["patterns"]})
        self._keep_selection(self.reload)

    def delete(self):
        sel = self._selected()
        dead = {id(e) for r in sel for e in r["events"]}
        self.script.events = [e for e in self.script.events if id(e) not in dead]
        for r in sel:
            self.edits.append({"start": r["start"], "action": "消す", "patterns": r["patterns"]})
        self.reload()

    def revert(self):
        self.script.events = copy.deepcopy(self.original)
        self.edits.clear()
        self.reload()

    def _keep_selection(self, fn):
        rows = sorted({i.row() for i in self.table.selectedIndexes()})
        fn()
        for r in rows:
            self.table.selectRow(r)

    def save(self):
        self.on_save(self.script, self.edits)
        self.accept()

    def cancel(self):
        self.script.events = self.original
        self.reject()
