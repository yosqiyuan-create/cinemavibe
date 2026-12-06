"""台本作り・下見の進み具合の表示。

Mac の標準の進捗バーは「%」の文字を描かないので、パーセント・作業の名前・経過時間は別の文字で出す。
画面の時計（0.25 秒ごと）で回る印と経過時間が動き続けるので、解析の途中で知らせが途切れても
「止まっていない」ことが目で見て分かる。しばらく知らせが無い時は、その事も正直に出す。
"""
from __future__ import annotations

import time

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QHBoxLayout, QLabel, QProgressBar, QPushButton, QVBoxLayout, QWidget

SPINNER = "◐◓◑◒"
QUIET_S = 15.0  # これより長く知らせが無い時は「時間のかかる所」と表示する


def fmt_time(sec: float) -> str:
    sec = max(0, int(sec))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def remaining_text(fraction: float, elapsed: float) -> str:
    """残りのおおよその時間（進み始めの当てにならない間は出さない）。"""
    if fraction < 0.03 or elapsed < 5 or fraction >= 1.0:
        return ""
    rest = elapsed * (1.0 - fraction) / fraction
    if rest < 60:
        return "残り 1 分以内"
    return f"残り およそ {int(round(rest / 60))} 分"


class ProgressPanel(QWidget):
    def __init__(self, parent=None, clock=time.monotonic):
        super().__init__(parent)
        self._clock = clock
        self._t0 = 0.0
        self._last_update = 0.0
        self._fraction = 0.0
        self._stage = ""
        self._tick = 0
        self.job = ""
        self.alive = None  # 処理が本当に動いているかを確かめる関数（画面側が渡す）
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)
        top = QHBoxLayout()
        self.spinner = QLabel(SPINNER[0])
        self.spinner.setFixedWidth(18)
        self.stage_label = QLabel("")
        self.stage_label.setStyleSheet("font-weight: bold;")
        self.stage_label.setWordWrap(True)  # 「見つかった場面: 雨の場面 1 箇所…」のように長い時も、狭い所で折り返す
        self.percent_label = QLabel("0%")
        self.percent_label.setMinimumWidth(48)
        self.percent_label.setStyleSheet("font-weight: bold; font-size: 14px;")
        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        self.bar.setTextVisible(False)  # Mac では描かれないので、% は横の文字で出す
        self.btn_cancel = QPushButton("中断")
        self.btn_cancel.setToolTip("解析を止めます。映像解析は途中まで保存され、次は続きから始まります。")
        top.addWidget(self.spinner)
        top.addWidget(self.bar, 1)
        top.addWidget(self.percent_label)
        top.addWidget(self.btn_cancel)
        lay.addLayout(top)
        lay.addWidget(self.stage_label)
        self.time_label = QLabel("")
        self.time_label.setStyleSheet("color:#666")
        self.time_label.setWordWrap(True)
        lay.addWidget(self.time_label)
        self.timer = QTimer(self)
        self.timer.setInterval(250)
        self.timer.timeout.connect(self._on_tick)
        self.hide()

    # ---------------------------------------------------------------- 外から呼ぶ
    def start(self, job: str, stage: str = "準備しています"):
        self.job = job
        self._t0 = self._last_update = self._clock()
        self._fraction, self._stage, self._tick = 0.0, stage, 0
        self.bar.setValue(0)
        self._render()
        self.show()
        self.timer.start()

    def update_progress(self, fraction: float, stage: str):
        fraction = max(0.0, min(1.0, float(fraction)))
        if fraction < self._fraction and stage == self._stage:
            fraction = self._fraction  # 同じ作業の中で戻って見えないように
        self._fraction = fraction
        if stage:
            self._stage = stage
        self._last_update = self._clock()
        self.bar.setValue(int(fraction * 1000))
        self._render()

    def stop(self):
        self.timer.stop()
        self.hide()

    def elapsed(self) -> float:
        return self._clock() - self._t0

    @property
    def running(self) -> bool:
        return self.timer.isActive()

    # ---------------------------------------------------------------- 表示
    def _on_tick(self):
        self._tick += 1
        self._render()

    def _render(self):
        now = self._clock()
        elapsed = now - self._t0
        self.spinner.setText(SPINNER[self._tick % len(SPINNER)])
        pct = int(round(self._fraction * 100))
        if pct >= 100 and self._fraction < 1.0:
            pct = 99  # 終わる前に 100% とは出さない
        self.percent_label.setText(f"{pct}%")
        self.stage_label.setText(f"{self.job}: {self._stage}…" if self.job else f"{self._stage}…")
        parts = [f"経過 {fmt_time(elapsed)}"]
        rest = remaining_text(self._fraction, elapsed)
        if rest:
            parts.append(rest)
        alive = self.alive() if self.alive else None
        if alive is False:
            self.spinner.setText("■")
            parts.append("処理が止まっています（ログ窓を見てください）")
        else:
            quiet = now - self._last_update
            if quiet >= QUIET_S:
                parts.append(f"この作業は {fmt_time(quiet)} 進み具合の知らせがありません（時間のかかる所です。"
                             + ("処理は動いています）" if alive else "）"))
        self.time_label.setText("　".join(parts))
