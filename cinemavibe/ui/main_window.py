"""シネマバイブ 本体の画面（Mac / Windows 共通）。"""
from __future__ import annotations

import os
import threading
import time
import traceback
from pathlib import Path

from PySide6.QtCore import QObject, QSettings, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QAction, QColor, QKeySequence, QPainter, QShortcut
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFileDialog, QGridLayout, QGroupBox, QHBoxLayout,
                               QInputDialog, QLabel, QMainWindow, QMessageBox, QProgressBar, QPushButton,
                               QSlider, QTabWidget, QVBoxLayout, QWidget)

from .. import TITLE, __version__, datastore, focus_mode, generator, player_launcher, records, senders, vision
from ..devices import DEVICE_NAMES, Layout
from ..logbus import log
from ..media import ffmpeg_util, video_analysis
from ..media.source import MediaSource
from ..media.subtitles import SubtitleTrack, load_srt, parse_srt
from ..playback import TEST_SECONDS, Gains, HapticEngine, MediaClock, test_pattern
from ..script_format import Script
from .dialogs import (ConsultDialog, ExternalSyncDialog, FeedbackDialog, FocusGuideDialog, ReflectDialog,
                      SdkSettingsDialog)
from .editor import ScriptEditor
from .errors import show_error, show_exception
from .log_window import LogWindow
from .video_view import STEREO_LEFT, STEREO_PASS, IsoDevice, VideoView

MOVIE_FILTER = ("映画ファイル (*.mp4 *.mkv *.mov *.m4v *.avi *.webm *.ts *.m2ts *.mts *.wmv *.flv *.mpg *.mpeg *.vob *.iso);;"
                "ディスクイメージ (*.iso);;すべてのファイル (*)")


def fmt_time(s: float) -> str:
    s = max(0, int(s))
    return f"{s // 3600:d}:{s // 60 % 60:02d}:{s % 60:02d}"


# ---------------------------------------------------------------- 別スレッド処理
class Worker(QThread):
    progress = Signal(float, str)
    done = Signal(object)
    failed = Signal(str, str, object)

    def __init__(self, fn, title: str):
        super().__init__()
        self.fn, self.title = fn, title
        self._cancel = False

    def cancel(self):
        self._cancel = True

    def run(self):
        try:
            self.done.emit(self.fn(self))
        except Exception as ex:  # noqa: BLE001
            self.failed.emit(self.title, "".join(traceback.format_exception(ex)), ex)


class ErrorBridge(QObject):
    error = Signal(str, str)
    focus_guide = Signal(object)  # 集中モードの案内を画面のスレッドで出す


class VestView(QWidget):
    """いま送っている振動を表示（ベスト前・後ろ、左右の腕、左右の足）。"""

    def __init__(self, engine: HapticEngine):
        super().__init__()
        self.engine = engine
        self.layout_data = Layout.load()
        self.setMinimumSize(260, 140)
        self.setToolTip("いま送っている振動（ベスト前・後ろ／腕／足）")

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        frames = self.engine.last_frame
        w, h = self.width(), self.height()
        cell = min(w / 12.5, (h - 30) / 6.2)
        x0 = (w - cell * 12.5) / 2
        top = 16

        def dot(x, y, v, small=False):
            v = max(0.0, min(1.0, v / 100.0))
            p.setBrush(QColor.fromRgbF(0.15 + 0.85 * v, 0.2 + 0.3 * v, 0.25 * (1 - v) + 0.1, 1.0))
            p.setPen(Qt.NoPen)
            pad = cell * (0.22 if small else 0.08)
            p.drawEllipse(int(x + pad), int(y + pad), int(cell - 2 * pad), int(cell - 2 * pad))

        def val(dev, i):
            f = frames.get(dev)
            return float(f[i]) if f is not None and i < len(f) else 0.0

        p.setPen(QColor("#888"))
        cols = {"arm_r": 0.0, "front": 1.5, "back": 6.5, "arm_l": 11.5}  # 前は着用者と向き合う向き
        for text, cx in (("右腕", cols["arm_r"]), ("前", cols["front"] + 1.6), ("後ろ", cols["back"] + 1.5), ("左腕", cols["arm_l"])):
            p.drawText(int(x0 + cx * cell), 12, text)
        for m in self.layout_data.motors.get("vest", []):
            ox = cols["front"] if m.side == "front" else cols["back"]
            dot(x0 + (ox + m.col) * cell, top + m.row * cell, val("vest", m.index))
        for dev in ("arm_r", "arm_l"):
            for m in self.layout_data.motors.get(dev, []):
                dot(x0 + cols[dev] * cell, top + (0.5 + m.index) * cell, val(dev, m.index), small=True)
        fy = top + 4.2 * cell  # 足（つま先・土踏まず・かかと を横に並べる）
        for dev, ox, lab in (("foot_r", 2.0, "右足"), ("foot_l", 7.0, "左足")):
            p.setPen(QColor("#888"))
            p.drawText(int(x0 + (ox - 1.2) * cell), int(fy + cell * 0.65), lab)
            for m in self.layout_data.motors.get(dev, []):
                dot(x0 + (ox + m.index) * cell, fy, val(dev, m.index), small=True)


def make_slider(label: str, tip: str):
    box = QWidget()
    lay = QHBoxLayout(box)
    lay.setContentsMargins(0, 0, 0, 0)
    name = QLabel(label)
    name.setMinimumWidth(84)
    name.setToolTip(tip)
    s = QSlider(Qt.Horizontal)
    s.setRange(0, 200)
    s.setValue(100)
    s.setToolTip(tip)
    val = QLabel("100%")
    val.setMinimumWidth(42)
    s.valueChanged.connect(lambda v: val.setText(f"{v}%"))
    lay.addWidget(name)
    lay.addWidget(s, 1)
    lay.addWidget(val)
    return box, s


# ---------------------------------------------------------------- 本体
class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(TITLE)
        self.resize(1200, 820)
        self.settings = QSettings("CinemaVibe", "CinemaVibe")
        self.source: MediaSource | None = None
        self.probe: ffmpeg_util.ProbeResult | None = None
        self.cid = ""
        self.script: Script | None = None
        self.script_path: Path | None = None
        self.subtrack: SubtitleTrack | None = None
        self.workers: list[Worker] = []
        self.iso_device = None
        self._loading = False
        self._srt: SubtitleTrack | None = None
        self.presets: dict = {}

        self.clock = MediaClock()
        self.bridge = ErrorBridge()
        self.bridge.error.connect(lambda t, d: show_error(t, d, self))
        self.bridge.focus_guide.connect(self.show_focus_guide)
        self._session = False      # 再生中の「映画だけの画面」（全画面・集中モード）の最中か
        self._auto_fs = False      # 全画面は自動で入れた物か（手動の全画面には触らない）
        self._focus_on = False     # 集中モードをこちらで入れたか
        self._focus_lock = threading.Lock()
        self.engine = HapticEngine(self.clock, lambda t, d: self.bridge.error.emit(t, d))
        self.engine.start()
        self.log_window = LogWindow()

        self.player = QMediaPlayer(self)
        self.audio = QAudioOutput(self)
        self.player.setAudioOutput(self.audio)
        self.video = VideoView(self.toggle_fullscreen)
        self.player.setVideoOutput(self.video.item)
        self.player.positionChanged.connect(self._on_position)
        self.player.durationChanged.connect(lambda ms: self.seek.setRange(0, ms))
        self.player.playbackStateChanged.connect(self._on_state)
        self.player.errorOccurred.connect(self._on_player_error)
        self.player.tracksChanged.connect(self._on_tracks)
        self.player.mediaStatusChanged.connect(self._on_media_status)

        self._build_ui()
        self._load_settings()
        self._player_st = None
        self._suit_warned = False
        self._closing = False
        self.lbl_conn = QLabel("")
        self.lbl_conn.setToolTip("bHaptics Player とスーツの状態（数秒おきに確かめます）")
        self.statusBar().addPermanentWidget(self.lbl_conn)
        threading.Thread(target=self._watch_player, daemon=True).start()
        QTimer.singleShot(300, self._startup_checks)
        self.ui_timer = QTimer(self)
        self.ui_timer.timeout.connect(self._tick_ui)
        self.ui_timer.start(40)
        log.info("起動", f"{TITLE} を起動しました。データフォルダ: {datastore.data_dir()}")

    # ------------------------------------------------------------ UI 構築
    def _build_ui(self):
        central = QWidget()
        root = QVBoxLayout(central)
        self.header = QLabel(f"<b style='font-size:16px'>シネマバイブ</b> <span style='color:#888'>by Urushihara　v{__version__}</span>")
        top = QHBoxLayout()
        top.addWidget(self.header)
        self.btn_open = QPushButton("映画を開く…")
        self.btn_open.clicked.connect(self.open_movie)
        self.btn_preview = QPushButton("下見（解析のみ）")
        self.btn_preview.setToolTip("台本は作らず、音と映像を解析して「雨○箇所・雷○箇所」などを出します（相談の材料）。\n"
                                    "結果は残るので、相談の後の「台本を作る」は解析をやり直さずに済みます。")
        self.btn_preview.clicked.connect(self.start_preview)
        self.chk_video = QCheckBox("映像も解析する")
        self.chk_video.setToolTip("切ると今まで通り音だけで解析します。映像解析は時間がかかりますが、雨・雷・動きの向きが分かります。")
        self.chk_video.setChecked(bool(video_analysis.settings()["enabled"]))
        self.chk_video.toggled.connect(self._video_toggled)
        self.btn_consult = QPushButton("相談記録を付ける…")
        self.btn_consult.clicked.connect(self.add_consultation)
        self.btn_analyze = QPushButton("台本を作る")
        self.btn_analyze.clicked.connect(self.start_analysis)
        self.btn_edit = QPushButton("台本の手直し…")
        self.btn_edit.clicked.connect(self.open_editor)
        self.btn_log = QPushButton("ログ窓")
        self.btn_log.clicked.connect(self.show_log)
        for b in (self.btn_open, self.btn_preview, self.btn_consult, self.btn_analyze, self.chk_video, self.btn_edit,
                  self.btn_log):
            top.addWidget(b)
        top.addStretch(1)
        self.topbar = QWidget()
        self.topbar.setLayout(top)
        root.addWidget(self.topbar)
        self.lbl_files = QLabel("映画が選ばれていません（mp4 / mkv / mov / avi / ISO など）")
        self.lbl_files.setWordWrap(True)
        root.addWidget(self.lbl_files)
        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.btn_cancel = QPushButton("中断（続きは次回）")
        self.btn_cancel.setToolTip("解析を止めます。映像解析は途中まで保存され、次は続きから始まります。")
        self.btn_cancel.clicked.connect(self.cancel_jobs)
        prow = QHBoxLayout()
        prow.setContentsMargins(0, 0, 0, 0)
        prow.addWidget(self.progress, 1)
        prow.addWidget(self.btn_cancel)
        self.progress_row = QWidget()
        self.progress_row.setLayout(prow)
        self.progress_row.hide()
        root.addWidget(self.progress_row)
        self.video.setMinimumHeight(280)
        root.addWidget(self.video, 1)

        bar = QHBoxLayout()
        self.btn_play = QPushButton("▶ 再生")
        self.btn_play.clicked.connect(self.toggle_play)
        self.seek = QSlider(Qt.Horizontal)
        self.seek.sliderMoved.connect(self._seek_to)
        self.seek.sliderReleased.connect(lambda: self._seek_to(self.seek.value()))
        self.lbl_time = QLabel("0:00:00 / 0:00:00")
        self.vol = QSlider(Qt.Horizontal)
        self.vol.setRange(0, 100)
        self.vol.setValue(80)
        self.vol.setMaximumWidth(110)
        self.vol.setToolTip("音量")
        self.vol.valueChanged.connect(lambda v: self.audio.setVolume(v / 100))
        self.chk_haptics = QCheckBox("振動あり")
        self.chk_haptics.setChecked(True)
        self.chk_haptics.setToolTip("外すと「再生だけ」（振動なしで映画だけ）")
        self.chk_haptics.toggled.connect(self._set_haptics)
        self.btn_full = QPushButton("全画面")
        self.btn_full.clicked.connect(self.toggle_fullscreen)
        self.btn_stop = QPushButton("■ 終了")
        self.btn_stop.setToolTip("再生を終えて先頭に戻す（自動で入れた全画面と集中モードも元に戻す）")
        self.btn_stop.clicked.connect(self.stop_playback)
        bar.addWidget(self.btn_play)
        bar.addWidget(self.btn_stop)
        bar.addWidget(self.seek, 1)
        bar.addWidget(self.lbl_time)
        bar.addWidget(QLabel("音量"))
        bar.addWidget(self.vol)
        bar.addWidget(self.chk_haptics)
        bar.addWidget(self.btn_full)
        self.transport = QWidget()
        self.transport.setLayout(bar)
        root.addWidget(self.transport)

        bottom = QHBoxLayout()
        self.tabs = QTabWidget()
        self.tabs.addTab(self._tab_strength(), "強さ・ズレ直し")
        self.tabs.addTab(self._tab_media(), "映像・音声・字幕")
        self.tabs.addTab(self._tab_suit(), "振動スーツ")
        self.tabs.addTab(self._tab_after(), "鑑賞後・データ")
        bottom.addWidget(self.tabs, 4)
        self.vest = VestView(self.engine)
        bottom.addWidget(self.vest, 2)
        self.bottom = QWidget()
        self.bottom.setLayout(bottom)
        root.addWidget(self.bottom)
        self.setCentralWidget(central)

        for key, fn in ((Qt.Key_Space, self.toggle_play), (Qt.Key_F, self.toggle_fullscreen),
                        (Qt.Key_Escape, self.exit_fullscreen), (Qt.Key_BracketLeft, lambda: self._nudge(-0.1)),
                        (Qt.Key_BracketRight, lambda: self._nudge(+0.1)), (Qt.Key_Left, lambda: self._skip(-5)),
                        (Qt.Key_Right, lambda: self._skip(+5)), (Qt.Key_L, self.show_log)):
            sc = QShortcut(QKeySequence(key), self)
            sc.setContext(Qt.ApplicationShortcut)
            sc.activated.connect(fn)

        m = self.menuBar().addMenu("ファイル")
        for text, fn in (("映画を開く…", self.open_movie), ("字幕ファイル（SRT）を読む…", self.open_srt),
                         ("台本を開く…", self.open_script), ("台本を別名で保存…", self.save_script_as),
                         ("データフォルダを開く", lambda: datastore.open_folder(datastore.data_dir()))):
            a = QAction(text, self)
            a.triggered.connect(fn)
            m.addAction(a)
        h = self.menuBar().addMenu("ヘルプ")
        for text, fn in (("ログ窓を開く", self.show_log),
                         ("エラー窓を試しに表示", lambda: show_error("（テスト）エラー窓の表示確認です",
                                                               "実際のエラーではありません。\n「全文をコピー」を押すと、この内容がコピーされます。", self))):
            a = QAction(text, self)
            a.triggered.connect(fn)
            h.addAction(a)

    def _tab_strength(self):
        w = QWidget()
        g = QGridLayout(w)
        w1, self.sl_low = make_slider("低音の効き", "低音の塊（爆発・地鳴り）の強さ")
        w2, self.sl_peak = make_slider("ピークの効き", "鋭いピーク（銃声・打撃）の強さ")
        w3, self.sl_master = make_slider("全体の強さ", "すべての振動に掛かる強さ")
        for i, x in enumerate((w1, w2, w3)):
            g.addWidget(x, i, 0, 1, 3)
        for s, name in ((self.sl_low, "低音の効き"), (self.sl_peak, "ピークの効き"), (self.sl_master, "全体の強さ")):
            s.valueChanged.connect(self._apply_gains)
            s.sliderReleased.connect(lambda s=s, name=name: self._record_slider(name, s.value()))
        g.addWidget(QLabel("ジャンル"), 3, 0)
        self.cmb_preset = QComboBox()
        self.cmb_preset.setToolTip("効き具合の初期値と、台本作りで使うパターンの種類")
        self.cmb_preset.activated.connect(self._preset_chosen)
        g.addWidget(self.cmb_preset, 3, 1, 1, 2)
        self.lbl_preset = QLabel()
        self.lbl_preset.setWordWrap(True)
        self.lbl_preset.setStyleSheet("color:#888")
        g.addWidget(self.lbl_preset, 4, 0, 1, 3)
        off = QGroupBox("ズレ直し（台本は書き換えず再生時に掛ける）")
        lo = QGridLayout(off)
        for i, (t, fn, tip) in enumerate((("−0.1秒", lambda: self._nudge(-0.1), "振動を早める（振動が遅れて感じる時） [ キー"),
                                          ("+0.1秒", lambda: self._nudge(0.1), "振動を遅らせる（振動が先に来る時） ] キー"),
                                          ("0に戻す", lambda: self._set_offset(0.0), ""))):
            b = QPushButton(t)
            b.setToolTip(tip)
            b.clicked.connect(fn)
            lo.addWidget(b, 0, i)
        self.lbl_offset = QLabel()
        lo.addWidget(self.lbl_offset, 1, 0, 1, 3)
        g.addWidget(off, 0, 3, 5, 1)
        return w

    def _tab_media(self):
        w = QWidget()
        g = QGridLayout(w)
        g.addWidget(QLabel("音声"), 0, 0)
        self.cmb_audio = QComboBox()
        self.cmb_audio.activated.connect(self._audio_chosen)
        g.addWidget(self.cmb_audio, 0, 1)
        g.addWidget(QLabel("字幕"), 1, 0)
        self.cmb_sub = QComboBox()
        self.cmb_sub.activated.connect(self._sub_chosen)
        g.addWidget(self.cmb_sub, 1, 1)
        b = QPushButton("字幕ファイル（SRT）…")
        b.clicked.connect(self.open_srt)
        g.addWidget(b, 1, 2)
        g.addWidget(QLabel("3D"), 2, 0)
        self.cmb_3d = QComboBox()
        for text, data in (("2D（普通の映像）", ("2d", STEREO_PASS)),
                           ("3D 左右（SBS）そのまま出す（3Dテレビ・VR向け）", ("sbs", STEREO_PASS)),
                           ("3D 左右（SBS）→ 左目だけ 2D で見る", ("sbs", STEREO_LEFT)),
                           ("3D 上下（TAB）そのまま出す", ("tab", STEREO_PASS)),
                           ("3D 上下（TAB）→ 上だけ 2D で見る", ("tab", STEREO_LEFT))):
            self.cmb_3d.addItem(text, data)
        self.cmb_3d.activated.connect(self._stereo_chosen)
        g.addWidget(self.cmb_3d, 2, 1)
        self.lbl_3d = QLabel("")
        self.lbl_3d.setStyleSheet("color:#888")
        g.addWidget(self.lbl_3d, 2, 2)
        self.chk_zoom = QCheckBox("黒帯を消す拡大表示（この映画で使う）")
        self.chk_zoom.toggled.connect(self._zoom_toggled)
        g.addWidget(self.chk_zoom, 3, 0, 1, 2)
        self.chk_burned = QCheckBox("この映画は字幕が焼き付け")
        self.chk_burned.toggled.connect(self._burned_toggled)
        g.addWidget(self.chk_burned, 3, 2)
        self.lbl_zoom = QLabel("シネスコ（2.35:1）の映画を 16:9 の画面で帯を消すと、左右が各約12% 切れます。")
        self.lbl_zoom.setWordWrap(True)
        self.lbl_zoom.setStyleSheet("color:#888")
        g.addWidget(self.lbl_zoom, 4, 0, 1, 3)
        g.addWidget(QLabel("ISO の作品"), 5, 0)
        self.cmb_title = QComboBox()
        self.cmb_title.setEnabled(False)
        self.cmb_title.activated.connect(self._title_chosen)
        g.addWidget(self.cmb_title, 5, 1, 1, 2)
        self.chk_autofs = QCheckBox("再生を始めたら自動で全画面（映画だけの画面）")
        self.chk_autofs.setToolTip("Vision Pro の Mac Virtual Display や TV で、デスクトップや通知が映画に入らないように。"
                                   "終えると元に戻します（手動で全画面にしていた時は触りません）")
        self.chk_focus = QCheckBox("再生中は集中モード（おやすみモード）を入れる（Mac）")
        self.chk_focus.setToolTip("macOS の「ショートカット」経由で切り替えます。最初に「集中モードの準備…」が必要です")
        try:
            self.chk_autofs.setChecked(focus_mode.auto_fullscreen_enabled())
            self.chk_focus.setChecked(focus_mode.focus_enabled())
        except Exception:  # noqa: BLE001
            self.chk_autofs.setChecked(True)
            self.chk_focus.setChecked(True)
        self.chk_autofs.toggled.connect(lambda on: self._save_view_setting(focus_mode.set_auto_fullscreen, on,
                                                                          "再生を始めたら自動で全画面"))
        self.chk_focus.toggled.connect(lambda on: self._save_view_setting(focus_mode.set_focus_enabled, on,
                                                                         "再生中は集中モードを入れる"))
        btn_guide = QPushButton("集中モードの準備…")
        btn_guide.clicked.connect(lambda: self.show_focus_guide(None))
        g.addWidget(self.chk_autofs, 6, 0, 1, 3)
        g.addWidget(self.chk_focus, 7, 0, 1, 2)
        g.addWidget(btn_guide, 7, 2)
        return w

    def _save_view_setting(self, fn, on: bool, name: str):
        try:
            fn(on)
            log.info("映像", f"{name}: {'する' if on else 'しない'}")
        except Exception as ex:  # noqa: BLE001
            show_exception("設定を保存できませんでした", ex, self)

    # ------------------------------------------------------------ 映画だけの画面（自動全画面・集中モード）
    def show_focus_guide(self, miss=None):
        FocusGuideDialog(self, miss).exec()

    def _begin_session(self):
        """再生を始めた時: 自動で全画面、カーソルを隠す、集中モードを入れる。"""
        self._session = True
        try:
            auto_fs, focus = focus_mode.auto_fullscreen_enabled(), focus_mode.focus_enabled()
        except Exception as ex:  # noqa: BLE001
            show_exception("設定を読めません", ex, self)
            auto_fs = focus = False
        if auto_fs and not self.isFullScreen():
            self.toggle_fullscreen()
            self._auto_fs = True
            log.info("映像", "再生を始めたので自動で全画面にしました（終えると元に戻します）")
        if focus:
            if focus_mode.supported():
                threading.Thread(target=self._focus_job, args=(True,), daemon=True).start()
            else:
                log.info("集中", "この OS では集中モードの連動はしません（Mac のみ）")

    def _end_session(self, wait: bool = False):
        """再生を終えた時: 自動で入れた全画面と集中モードを元に戻す。"""
        if not self._session:
            return
        self._session = False
        if self._auto_fs:
            self.exit_fullscreen()
            log.info("映像", "再生を終えたので全画面を元に戻しました")
        self._auto_fs = False
        if self._focus_on or self._focus_lock.locked():
            t = threading.Thread(target=self._focus_job, args=(False,), daemon=True)
            t.start()
            if wait:
                t.join(10)

    def _focus_job(self, on: bool):
        with self._focus_lock:
            try:
                if on:
                    if not self._session:
                        return
                    miss = focus_mode.missing()
                    if miss:
                        log.warn("集中", "集中モード用のショートカットが未登録です（案内だけ出します）: " + "、".join(miss))
                        if not focus_mode.guide_shown():
                            focus_mode.set_guide_shown(True)
                            self.bridge.focus_guide.emit(miss)
                        return
                    focus_mode.focus_on()
                    self._focus_on = True
                    log.info("集中", "集中モード（おやすみモード）を入れました")
                elif self._focus_on:
                    focus_mode.focus_off()
                    self._focus_on = False
                    log.info("集中", "集中モード（おやすみモード）を切りました")
            except Exception as ex:  # noqa: BLE001
                self.bridge.error.emit("集中モードを切り替えられませんでした" if on is False else
                                       "集中モードを入れられませんでした（映画はそのまま再生します）",
                                       str(ex) if isinstance(ex, focus_mode.ShortcutError)
                                       else traceback.format_exc())

    def stop_playback(self):
        if not self.source:
            return
        self.player.stop()
        self._end_session()

    def _tab_suit(self):
        w = QWidget()
        g = QGridLayout(w)
        self.cmb_sender = QComboBox()
        for k in (senders.AUTO, senders.SWIFT, senders.SDK, senders.WS, senders.BLE, senders.NONE):
            self.cmb_sender.addItem(senders.LABELS[k], k)
        g.addWidget(QLabel("送信ルート"), 0, 0)
        g.addWidget(self.cmb_sender, 0, 1, 1, 3)
        self.btn_connect = QPushButton("接続")
        self.btn_connect.clicked.connect(self.connect_sender)
        self.btn_test = QPushButton("テスト振動")
        self.btn_test.setToolTip("胸 → 腹の下部 → 背中 → 左腕 → 右腕 → 左足 → 右足 の順に震わせます")
        self.btn_test.clicked.connect(lambda: self.engine.play_test(test_pattern, TEST_SECONDS))
        self.btn_ext = QPushButton("外部プレーヤーと合わせる…")
        self.btn_ext.setToolTip("Vision Pro 側のプレーヤー等で映像を流し、Mac は振動だけを送る時に使います")
        self.btn_ext.clicked.connect(self.external_sync)
        g.addWidget(self.btn_connect, 1, 0)
        g.addWidget(self.btn_test, 1, 1)
        g.addWidget(self.btn_ext, 1, 2)
        btn_sdk = QPushButton("SDK の設定…")
        btn_sdk.setToolTip("bHaptics の appId / apiKey（このパソコンの中にだけ保存）")
        btn_sdk.clicked.connect(self.sdk_settings)
        g.addWidget(btn_sdk, 1, 3)
        self.lbl_sender = QLabel("未接続")
        self.lbl_sender.setWordWrap(True)
        g.addWidget(self.lbl_sender, 2, 0, 1, 4)
        self.lbl_devices = QLabel("")
        self.lbl_devices.setStyleSheet("color:#888")
        g.addWidget(self.lbl_devices, 3, 0, 1, 4)
        self.chk_autostart = QCheckBox("起動時に bHaptics Player を自動で起動")
        self.chk_autostart.setToolTip("Player が動いていなければ、シネマバイブを立ち上げた時に起動します（既に動いていれば何もしません）。"
                                      "シネマバイブを閉じても Player は閉じません。")
        try:
            self.chk_autostart.setChecked(player_launcher.auto_start_enabled())
        except Exception:  # noqa: BLE001
            self.chk_autostart.setChecked(True)
        self.chk_autostart.toggled.connect(self._autostart_toggled)
        g.addWidget(self.chk_autostart, 4, 0, 1, 4)
        return w

    def _autostart_toggled(self, on: bool):
        try:
            player_launcher.set_auto_start(on)
            log.info("Player", "起動時に bHaptics Player を自動で起動: " + ("する" if on else "しない"))
        except Exception as ex:  # noqa: BLE001
            show_exception("設定を保存できませんでした", ex, self)

    # ------------------------------------------------------------ bHaptics Player
    def _watch_player(self):
        """Player が動いているかを数秒おきに確かめる（画面とは別の裏方で。結果は _tick_ui が表示）。"""
        while not self._closing:
            try:
                self._player_st = player_launcher.status()
            except Exception:  # noqa: BLE001
                pass
            for _ in range(40):
                if self._closing:
                    return
                time.sleep(0.1)

    def _start_player(self):
        try:
            if not player_launcher.auto_start_enabled():
                log.info("Player", "bHaptics Player の自動起動は切ってあります（設定で ON にできます）")
                return
        except Exception as ex:  # noqa: BLE001
            show_exception("設定を読めません", ex, self)
            return
        if not player_launcher.can_auto_start():
            log.info("Player", "この OS では bHaptics Player の自動起動はしません（Mac / Windows のみ）")
            return

        def job(w):
            return player_launcher.ensure_running(cancelled=lambda: w._cancel)

        def ok(msg):
            log.info("Player", msg)
            self.statusBar().showMessage(msg, 10000)

        def ng(title, detail, ex):
            if isinstance(ex, player_launcher.NotInstalled):
                show_error("bHaptics Player が見つかりません", str(ex), self)
            else:
                show_error(title, detail + "\n\n" + "自動起動が要らない場合は、「振動スーツ」タブの"
                           "「起動時に bHaptics Player を自動で起動」を外してください。", self)

        self._run(job, "bHaptics Player を起動できませんでした", ok, ng)

    def suit_state(self) -> tuple[bool | None, str]:
        """(スーツが使えるか True/False/None=分からない, 画面用の文)。"""
        s = self.engine.sender
        if s is None or not s.is_connected:
            return False, "Player との接続: 未接続 ・ スーツ未接続"
        if isinstance(s, senders.NullSender):
            return None, "送信なし（画面のベスト図だけ）"
        head = "Player との接続: 接続済み" if getattr(s, "via_player", True) else "BLE 直接（Player を通さない）: 接続済み"
        sc = s.suit_connected()
        if sc is False:
            return False, f"{head} ・ スーツ未接続"
        if sc is None:
            return None, f"{head} ・ スーツ: このルートでは確かめられません"
        names = "・".join(DEVICE_NAMES.get(d, d) for d in sorted(s.present_devices()))
        return True, f"{head} ・ スーツ: 接続済み（{names}）"

    def _confirm_suit(self) -> bool:
        """振動ありで再生を始める前に、スーツが繋がっていなければ知らせる（無言で失敗しない）。"""
        if not self.engine.enabled or self._suit_warned:
            return True
        ok, text = self.suit_state()
        if ok is not False:
            return True
        self._suit_warned = True
        log.warn("再生", f"スーツが繋がっていないまま再生しようとしました（{text}）")
        r = QMessageBox.question(
            self, "スーツ未接続",
            f"振動スーツが繋がっていません。\n{text}\n\n"
            "このまま再生すると、振動は出ません（画面のベスト図だけ動きます）。\n\n"
            "・「はい」: このまま再生する\n"
            "・「いいえ」: 再生せずに「振動スーツ」タブを開く（bHaptics Player でスーツを接続してから「接続」を押してください）")
        if r == QMessageBox.Yes:
            return True
        self.tabs.setCurrentIndex(2)
        self._suit_warned = False
        return False

    def reflect_consultations(self):
        ReflectDialog(self).exec()

    def sdk_settings(self):
        if SdkSettingsDialog(self).exec():
            log.info("設定", "bHaptics の設定を保存しました（次の「接続」から反映）")

    def _tab_after(self):
        w = QWidget()
        g = QGridLayout(w)
        for i, (text, fn) in enumerate((("鑑賞後の感想・修正…", self.feedback),
                                        ("台本を開く…", self.open_script),
                                        ("台本を作り直す", lambda: self.start_analysis(force=True)),
                                        ("データフォルダを開く", lambda: datastore.open_folder(datastore.data_dir())),
                                        ("相談の条件をパターン集へ…", self.reflect_consultations))):
            b = QPushButton(text)
            b.clicked.connect(fn)
            g.addWidget(b, i // 2, i % 2)
        lab = QLabel("パターン集・配置・プリセット・各記録はデータフォルダの JSON です。編集すると次の変換・再生から反映されます。")
        lab.setWordWrap(True)
        lab.setStyleSheet("color:#888")
        g.addWidget(lab, 3, 0, 1, 2)
        return w

    def _load_settings(self):
        s = self.settings
        self.vol.setValue(int(s.value("volume", 80)))
        idx = self.cmb_sender.findData(s.value("sender", senders.AUTO))
        self.cmb_sender.setCurrentIndex(max(0, idx))
        self._reload_presets(s.value("preset", "general"))
        self.sl_low.setValue(int(s.value("gain_low", 100)))
        self.sl_peak.setValue(int(s.value("gain_peak", 100)))
        self.sl_master.setValue(int(s.value("gain_master", 100)))
        self._set_offset(0.0, save=False)
        self._apply_gains()

    def _startup_checks(self):
        try:
            datastore.ensure_data_dir()
            log.set_file(datastore.path("logs") / "cinemavibe.log")
            for name in ("layout.json", "patterns.json", "presets.json"):
                datastore.load(name)
            log.info("データ", "配置・パターン集・プリセットを読み込みました")
        except Exception as ex:  # noqa: BLE001
            show_exception("データファイルを読めません", ex, self)
        try:
            log.info("起動", f"ffmpeg: {ffmpeg_util.find_ffmpeg()}")
        except Exception as ex:  # noqa: BLE001
            show_exception("ffmpeg が見つかりません（台本作りができません）", ex, self)
        self._start_player()

    def _reload_presets(self, select=None):
        try:
            presets = datastore.load("presets.json").get("presets", [])
        except Exception as ex:  # noqa: BLE001
            show_exception("プリセットを読めません", ex, self)
            presets = []
        cur = select or self.cmb_preset.currentData()
        self.cmb_preset.clear()
        for p in presets:
            self.cmb_preset.addItem(p["name"], p["id"])
        self.presets = {p["id"]: p for p in presets}
        i = self.cmb_preset.findData(cur)
        self.cmb_preset.setCurrentIndex(max(0, i))
        self._show_preset_note()

    def _show_preset_note(self):
        p = self.presets.get(self.cmb_preset.currentData() or "", {})
        g = p.get("gains", {})
        self.lbl_preset.setText(f"使うパターン群: {'・'.join(p.get('groups', []))}　"
                                f"初期値: 低音{int(g.get('low', 1) * 100)}% ピーク{int(g.get('peak', 1) * 100)}% "
                                f"全体{int(g.get('master', 1) * 100)}%　{p.get('note', '')}")

    # ------------------------------------------------------------ 映画を開く
    def open_movie(self):
        start = self.settings.value("last_dir", str(Path.home()))
        path, _ = QFileDialog.getOpenFileName(self, "映画ファイルを選ぶ", start, MOVIE_FILTER)
        if path:
            self.load_movie(path)

    def load_movie(self, path: str, title_id: str | None = None):
        self.settings.setValue("last_dir", os.path.dirname(path))
        self.player.stop()
        self._end_session()
        self._suit_warned = False
        self.set_script(None, None)
        self.subtrack = None
        self.video.set_subtitle("")
        log.info("映画", f"開きます: {path}")
        self.lbl_files.setText(f"調べています… {os.path.basename(path)}")

        def job(w):
            src = MediaSource.open(path, title_id)
            pr = ffmpeg_util.probe(src)
            cid = src.content_id()
            stereo, why = ffmpeg_util.detect_3d(path, pr)
            return src, pr, cid, stereo, why

        self._run(job, "映画を開けませんでした", self._movie_ready)

    def _movie_ready(self, res):
        src, pr, cid, stereo, why = res
        self.source, self.probe, self.cid = src, pr, cid
        prefs = records.movie_prefs(cid)
        log.info("映画", f"{src.display}: {pr.width}x{pr.height} 縦横比 {pr.dar:.2f}、長さ {fmt_time(pr.duration)}、"
                       f"音声 {len(pr.audio())} 本、字幕 {len(pr.subtitles())} 本")
        log.info("映画", f"2D/3D 判別: {stereo.upper()}（{why}）")
        # ISO
        self.cmb_title.clear()
        if src.is_iso:
            for t in src.iso.titles:
                self.cmb_title.addItem(t.label(), t.id)
            self.cmb_title.setCurrentIndex(max(0, self.cmb_title.findData(src.title.id)))
            self.cmb_title.setEnabled(True)
            log.info("ISO", f"{src.iso.kind}: 本編として「{src.title.label()}」を選びました（タイトル {len(src.iso.titles)} 個。"
                           "「映像・音声・字幕」タブで選び直せます。ディスクメニューは再現しません）")
        else:
            self.cmb_title.setEnabled(False)
        # 再生部へ
        if self.iso_device is not None:
            self.iso_device.close()
            self.iso_device = None
        if src.is_iso:
            from PySide6.QtCore import QIODevice

            self.iso_device = IsoDevice(src.open_reader())
            self.iso_device.open(QIODevice.ReadOnly)
            hint = "movie.vob" if src.title.kind == "dvd" else "movie.m2ts"
            self.player.setSourceDevice(self.iso_device, QUrl(hint))
        else:
            self.player.setSource(QUrl.fromLocalFile(src.path))
        # 音声・字幕の選択肢（原語音声＋日本語字幕を初期選択）
        self.cmb_audio.clear()
        for s in pr.audio():
            self.cmb_audio.addItem(s.label(), s.type_index)
        a_def = prefs.get("audio_track")
        if a_def is None:
            a_def = next((s.type_index for s in pr.audio() if s.default), 0)
        self.cmb_audio.setCurrentIndex(max(0, self.cmb_audio.findData(a_def)))
        self.cmb_sub.clear()
        self.cmb_sub.addItem("字幕なし", ("none", -1))
        for s in pr.subtitles():
            self.cmb_sub.addItem(s.label(), ("track", s.type_index))
        sub_def = prefs.get("subtitle")
        if sub_def is None:
            ja = next((s for s in pr.subtitles() if s.language in ("jpn", "ja") and not s.bitmap), None)
            sub_def = ["track", ja.type_index] if ja else ["none", -1]
        i = self.cmb_sub.findData(tuple(sub_def))
        self.cmb_sub.setCurrentIndex(max(0, i))
        # 3D・黒帯
        mode = tuple(prefs.get("stereo", (stereo, STEREO_PASS)))
        self.cmb_3d.setCurrentIndex(max(0, self.cmb_3d.findData(mode)))
        self.lbl_3d.setText(f"自動判別: {stereo.upper()}（{why}）")
        self._loading = True
        self.chk_burned.setChecked(bool(prefs.get("burned_subs", False)))
        self.chk_zoom.setChecked(bool(prefs.get("zoom", False)))
        self._loading = False
        self.video.set_display(dar=pr.dar, stereo=mode[0], stereo_view=mode[1], zoom=self.chk_zoom.isChecked(),
                               content=tuple(prefs["crop"]) if prefs.get("crop") else None)
        if self.chk_zoom.isChecked() and not prefs.get("crop"):
            self._detect_crop()
        # 好み記録: ズレ量・プリセット
        self._set_offset(float(prefs.get("offset", 0.0)), save=False)
        if prefs.get("preset"):
            self.cmb_preset.setCurrentIndex(max(0, self.cmb_preset.findData(prefs["preset"])))
            self._show_preset_note()
        self._sub_chosen()
        # 台本ライブラリ（2回目以降は解析せず即再生）
        lib = generator.library_path(src)
        if lib.exists():
            try:
                self.set_script(Script.load(lib, Layout.load()), lib)
                log.info("台本", f"台本ライブラリから読み込みました（解析なしで再生できます）: {lib.name}")
            except Exception as ex:  # noqa: BLE001
                show_exception(f"台本を読み込めませんでした: {lib}", ex, self)
        consult = records.find_consultation(cid, src.file_name)
        if not consult and not self.script:
            log.warn("相談", "この映画は未相談です。Muse と相談してから「相談記録を付ける」→「台本を作る」の順に進めてください")
        self._update_files_label()

    def _title_chosen(self):
        if self.source and self.source.is_iso:
            tid = self.cmb_title.currentData()
            if tid != self.source.title.id:
                self.load_movie(self.source.path, tid)

    def _update_files_label(self):
        if not self.source:
            return
        mv = self.source.display
        if self.script:
            c = self.script.counts()
            devs = "・".join(DEVICE_NAMES.get(d, d) for d in sorted(self.script.devices_used()))
            sc = (f"台本: {self.script_path.name if self.script_path else '未保存'}（場面 {len(self.script.scenes)}・"
                  f"イベント {len(self.script.events)}: 低音 {c['low']} / ピーク {c['peak']} / 長い音 {c['sustain']}。{devs}）")
        else:
            consult = records.find_consultation(self.cid, self.source.file_name)
            sc = "台本なし → " + ("「台本を作る」を押してください" if consult else "未相談です。「下見（解析のみ）」で検出数を見て、相談記録を付けてから「台本を作る」")
        self.lbl_files.setText(f"映画: {mv}\n{sc}")

    def set_script(self, script: Script | None, path: Path | None):
        self.script, self.script_path = script, path
        try:
            counts = Layout.load().counts()
        except Exception:
            counts = None
        self.engine.set_script(script, counts)
        self._update_files_label()

    # ------------------------------------------------------------ 台本
    def add_consultation(self):
        if not self.source:
            show_error("先に映画を開いてください", "相談記録は映画ごとに付けます。", self)
            return
        summary = generator.load_summary(self.cid)
        dlg = ConsultDialog(self, self.source.display, list(self.presets.values()), self.cmb_preset.currentData(),
                            summary)
        if dlg.exec():
            h, c, pats, preset, pv = dlg.values()
            enable = dlg.enabled_patterns()
            records.add_consultation(self.cid, self.source.file_name, h, c, pats, preset, pv, movie=self.source.display,
                                     analysis_summary=summary, enable_patterns=enable)
            if enable:
                log.info("相談", "検出のみのうち、この映画では振動させる物: " + "、".join(enable))
            records.set_movie_pref(self.cid, preset=preset)
            self.cmb_preset.setCurrentIndex(max(0, self.cmb_preset.findData(preset)))
            log.info("相談", f"相談記録を付けました（ジャンル {preset}、パターン集 {pv}）: {self.source.display}")
            self._update_files_label()

    def cancel_jobs(self):
        for w in list(self.workers):
            w.cancel()
        log.info("解析", "中断を指示しました（映像解析は途中まで保存し、次は続きから）")

    def _video_toggled(self, on: bool):
        video_analysis.set_enabled(on)
        log.info("設定", "映像も解析します（音と映像を突き合わせる）" if on else "映像解析を切りました（音だけで解析）")

    def start_preview(self):
        if not self.source:
            show_error("先に映画を開いてください", "「映画を開く…」で映画ファイル（または ISO）を選んでください。", self)
            return
        src, pr = self.source, self.probe
        audio = self.cmb_audio.currentData() or 0
        self.btn_preview.setEnabled(False)
        self.btn_analyze.setEnabled(False)
        self.progress.setValue(0)
        self.progress_row.show()

        def job(w):
            return generator.preview(src, audio, lambda f, m: w.progress.emit(f, m), lambda: w._cancel, probe_result=pr)

        def done(summary):
            self.progress_row.hide()
            self.btn_preview.setEnabled(True)
            self.btn_analyze.setEnabled(True)
            text = vision.summary_text(summary) if summary.get("video") else "映像解析は切ってあります（音だけで解析しました）。"
            log.info("下見", text)
            r = QMessageBox.question(self, "下見が終わりました",
                                     f"{text}\n\n場面の数: {summary.get('scenes', 0)}\n\n"
                                     "この結果を見ながら相談記録を付けますか？")
            if r == QMessageBox.Yes:
                self.add_consultation()

        def failed(title, detail, ex):
            self.progress_row.hide()
            self.btn_preview.setEnabled(True)
            self.btn_analyze.setEnabled(True)
            if ex.__class__.__name__ == "Cancelled":
                log.info("下見", "中断しました（映像解析は途中まで保存。次は続きから）")
                return
            show_error(title, detail, self)

        w = self._run(job, "下見（解析）に失敗しました", done, failed)
        w.progress.connect(lambda f, m: (self.progress.setValue(int(f * 1000)), self.progress.setFormat(f"{m}… %p%")))

    def start_analysis(self, force: bool = False):
        if not self.source:
            show_error("先に映画を開いてください", "「映画を開く…」で映画ファイル（または ISO）を選んでください。", self)
            return
        if self.script and not force:
            r = QMessageBox.question(self, "台本があります", "この映画の台本はライブラリにあります。作り直しますか？")
            if r != QMessageBox.Yes:
                return
        src, pr = self.source, self.probe
        audio = self.cmb_audio.currentData() or 0
        preset = self.cmb_preset.currentData() or "general"
        self.btn_analyze.setEnabled(False)
        self.progress.setValue(0)
        self.progress_row.show()

        def job(w):
            return generator.generate(src, audio, preset, lambda f, m: w.progress.emit(f, m),
                                      lambda: w._cancel, probe_result=pr)

        w = self._run(job, "台本作り（音声・映像の解析）に失敗しました", self._analysis_done, self._analysis_failed)
        w.progress.connect(lambda f, m: (self.progress.setValue(int(f * 1000)), self.progress.setFormat(f"{m}… %p%")))

    def _analysis_done(self, script):
        self.progress_row.hide()
        self.btn_analyze.setEnabled(True)
        self.set_script(script, generator.library_path(self.source))
        self.statusBar().showMessage("台本を作りました（ライブラリに保存）", 10000)

    def _analysis_failed(self, title, detail, ex):
        self.progress_row.hide()
        self.btn_analyze.setEnabled(True)
        if ex.__class__.__name__ == "Cancelled":
            log.info("変換", "中断しました（映像解析は途中まで保存。次は続きから）")
            self.statusBar().showMessage("解析を中断しました（次は続きから）", 10000)
            return
        if isinstance(ex, generator.NotConsulted):
            r = QMessageBox.question(self, "未相談です", f"{ex}\n\n今ここで相談記録を付けますか？")
            if r == QMessageBox.Yes:
                self.add_consultation()
            return
        show_error(title, detail, self)

    def open_script(self):
        start = str(datastore.path("library"))
        path, _ = QFileDialog.getOpenFileName(self, "台本を選ぶ", start, "シネマバイブ台本 (*.json);;すべて (*)")
        if path:
            try:
                self.set_script(Script.load(path, Layout.load()), Path(path))
                log.info("台本", f"台本を開きました: {path}")
            except Exception as ex:  # noqa: BLE001
                show_exception(f"台本を読み込めませんでした: {path}", ex, self)

    def save_script_as(self):
        if not self.script:
            show_error("保存する台本がありません", "先に「台本を作る」か「台本を開く」を行ってください。", self)
            return
        path, _ = QFileDialog.getSaveFileName(self, "台本を保存", str(self.script_path or "script.cinemavibe.json"),
                                              "シネマバイブ台本 (*.json)")
        if path:
            try:
                self.script.save(path)
                log.info("台本", f"保存しました: {path}")
            except Exception as ex:  # noqa: BLE001
                show_exception("台本を保存できませんでした", ex, self)

    def open_editor(self):
        if not self.script:
            show_error("台本がありません", "先に「台本を作る」か「台本を開く」を行ってください。", self)
            return

        def on_save(script, edits):
            path = self.script_path or (generator.library_path(self.source) if self.source else None)
            if path:
                script.save(path)
            self.set_script(script, path)
            if edits and self.cid:
                d = datastore.load("preferences.json")
                d.setdefault("edits", []).extend(dict(e, movie_id=self.cid) for e in edits)
                datastore.save("preferences.json", d)
            log.info("台本", f"台本を手直ししました（{len(edits)} か所）: {path}")

        ScriptEditor(self, self.script, lambda t: self._seek_to(int(t * 1000)), on_save).exec()

    def feedback(self):
        if not self.script or not self.cid:
            show_error("台本がありません", "感想は台本のある映画で記録できます。", self)
            return
        FeedbackDialog(self, self.script, self.player.position() / 1000, self.cid).exec()
        log.info("好み", "鑑賞後の感想・修正を記録しました（次の変換から反映）")

    # ------------------------------------------------------------ 映像・音声・字幕
    def _on_tracks(self):
        self._audio_chosen()
        self.player.setActiveSubtitleTrack(-1)  # 字幕はアプリ側で描画（安全な位置に置き直すため）

    def _on_media_status(self, st):
        if st == QMediaPlayer.EndOfMedia:
            self._end_session()
        if st == QMediaPlayer.InvalidMedia:
            self._on_player_error(QMediaPlayer.FormatError, "この形式は再生できません")

    def _audio_chosen(self):
        i = self.cmb_audio.currentData()
        if i is None:
            return
        if i < len(self.player.audioTracks()):
            self.player.setActiveAudioTrack(i)
        if self.cid and not self._loading:
            records.set_movie_pref(self.cid, audio_track=i)
        if self.script and self.script.audio_track.get("index", 0) != i:
            log.info("音声", "台本は別の音声トラックで作られています。このトラックで作り直す場合は「台本を作り直す」")

    def _sub_chosen(self):
        data = self.cmb_sub.currentData()
        if not data or not self.source:
            return
        kind, idx = data
        if self.cid:
            records.set_movie_pref(self.cid, subtitle=list(data))
        self.subtrack = None
        self.video.set_subtitle("")
        if kind == "none":
            self._zoom_warning()
            return
        if kind == "srt":
            self.subtrack = self._srt
            self._zoom_warning()
            return
        st = next((s for s in self.probe.subtitles() if s.type_index == idx), None)
        if st and st.bitmap:
            show_error("この字幕は画像字幕のため表示できません",
                       f"{st.label()}\nDVD / Blu-ray の画像字幕（{st.codec}）は文字として取り出せないため、アプリ側で描画できません。\n"
                       "同じ映画の字幕ファイル（SRT）があれば「字幕ファイル（SRT）…」で読み込んでください。", self)
            return
        src = self.source

        def job(w):
            return parse_srt(ffmpeg_util.extract_text_subtitle(src, idx))

        def ok(cues):
            self.subtrack = SubtitleTrack(cues, st.label() if st else "")
            log.info("字幕", f"字幕トラックを読み込みました: {st.label() if st else idx}（{len(cues)} 件）")
            self._zoom_warning()

        self._run(job, "字幕トラックを読み込めませんでした", ok)

    def open_srt(self):
        start = os.path.dirname(self.source.path) if self.source else str(Path.home())
        path, _ = QFileDialog.getOpenFileName(self, "字幕ファイルを選ぶ", start, "字幕 (*.srt);;すべて (*)")
        if not path:
            return
        try:
            cues = load_srt(path)
        except Exception as ex:  # noqa: BLE001
            show_exception(f"字幕ファイルを読めませんでした: {path}", ex, self)
            return
        self._srt = SubtitleTrack(cues, os.path.basename(path))
        i = self.cmb_sub.findData(("srt", 0))
        if i < 0:
            self.cmb_sub.addItem(f"字幕ファイル: {os.path.basename(path)}", ("srt", 0))
            i = self.cmb_sub.count() - 1
        else:
            self.cmb_sub.setItemText(i, f"字幕ファイル: {os.path.basename(path)}")
        self.cmb_sub.setCurrentIndex(i)
        self.subtrack = self._srt
        log.info("字幕", f"字幕ファイルを読み込みました: {path}（{len(cues)} 件）")
        self._zoom_warning()

    def _stereo_chosen(self):
        st, view = self.cmb_3d.currentData()
        self.video.set_display(stereo=st, stereo_view=view)
        if self.cid:
            records.set_movie_pref(self.cid, stereo=[st, view])
        log.info("映像", f"表示を切り替え: {self.cmb_3d.currentText()}")

    def _zoom_toggled(self, on):
        if self._loading:
            return
        self.video.set_display(zoom=on)
        if self.cid:
            records.set_movie_pref(self.cid, zoom=on)
        log.info("映像", f"黒帯を消す拡大表示: {'使う' if on else '使わない'}")
        if on and self.video.content is None and self.source:
            self._detect_crop()
        self._zoom_warning()

    def _burned_toggled(self, on):
        if self._loading:
            return
        if self.cid:
            records.set_movie_pref(self.cid, burned_subs=on)
        self._zoom_warning()

    def _zoom_warning(self):
        if not self.chk_zoom.isChecked():
            self.lbl_zoom.setText("シネスコ（2.35:1）の映画を 16:9 の画面で帯を消すと、左右が各約12% 切れます。")
            return
        msg = "拡大表示中: シネスコ（2.35:1）を 16:9 で帯を消すと左右が各約12% 切れます。"
        if self.subtrack is not None:
            msg += " 字幕はアプリが画面内の安全な位置に置き直して表示します。"
        elif self.chk_burned.isChecked() or self.cmb_sub.currentData() == ("none", -1):
            msg += " ⚠ 焼き付け字幕が切れる可能性があります。"
        self.lbl_zoom.setText(msg)
        if self.chk_burned.isChecked() and self.subtrack is None:
            log.warn("映像", "焼き付け字幕の映画で黒帯を消すと、字幕が切れる可能性があります")

    def _detect_crop(self):
        src, dur = self.source, self.probe.duration if self.probe else 0

        def job(w):
            return ffmpeg_util.cropdetect(src, dur)

        def ok(crop):
            if crop:
                self.video.set_display(content=crop)
                records.set_movie_pref(self.cid, crop=list(crop))
                log.info("映像", f"黒帯を除いた絵の範囲: 幅{crop[0]} 高さ{crop[1]}（位置 {crop[2]},{crop[3]}）")
            else:
                log.warn("映像", "黒帯の範囲を検出できませんでした（画面に合わせて拡大します）")

        self._run(job, "黒帯の検出に失敗しました", ok)

    # ------------------------------------------------------------ 再生と時計
    def toggle_play(self):
        if not self.source:
            return
        if self.player.playbackState() == QMediaPlayer.PlayingState:
            self.player.pause()
        elif self._confirm_suit():
            self.player.play()

    def _playing(self) -> bool:
        return self.player.playbackState() == QMediaPlayer.PlayingState

    def _on_position(self, ms: int):
        self.clock.report(ms / 1000.0, self._playing(), self.player.playbackRate())
        if not self.seek.isSliderDown():
            self.seek.setValue(ms)
        self.lbl_time.setText(f"{fmt_time(ms / 1000)} / {fmt_time(self.player.duration() / 1000)}")

    def _tick_ui(self):
        self.vest.update()
        conn = player_launcher.status_text(self._player_st) + " ・ " + self.suit_state()[1]
        if conn != self.lbl_conn.text():
            self.lbl_conn.setText(conn)
        if self.subtrack is not None and self.source:
            self.video.set_subtitle(self.subtrack.text_at(self.player.position() / 1000.0))
        if self.engine.sender is not None and self.engine.sender.is_connected:
            pres = self.engine.sender.present_devices()
            self.lbl_devices.setText("繋がっているデバイス: " + "・".join(DEVICE_NAMES.get(d, d) for d in sorted(pres))
                                     + "（無いデバイスへの指示は無視して再生）")

    def _on_state(self, state):
        playing = state == QMediaPlayer.PlayingState
        self.clock.report(self.player.position() / 1000.0, playing, self.player.playbackRate(), hard=True)
        self.btn_play.setText("❚❚ 一時停止" if playing else "▶ 再生")
        self.video.set_cursor_auto_hide(playing)
        if playing and not self._session:
            self._begin_session()
        log.info("再生", f"{'再生' if playing else '一時停止'}（{fmt_time(self.player.position() / 1000)}）")

    def _seek_to(self, ms: int):
        self.player.setPosition(ms)
        self.clock.report(ms / 1000.0, self._playing(), self.player.playbackRate(), hard=True)
        if not self.seek.isSliderDown():
            log.info("再生", f"シーク → {fmt_time(ms / 1000)}")

    def _skip(self, sec: float):
        if self.source:
            self._seek_to(max(0, min(self.player.duration(), self.player.position() + int(sec * 1000))))

    def _on_player_error(self, err, text):
        if err == QMediaPlayer.NoError:
            return
        hint = ""
        if self.source and self.source.is_iso:
            hint = ("\n※ ISO の場合: コピーガードで暗号化されたディスクは再生できません。"
                    "「映像・音声・字幕」タブで別のタイトルを選ぶと再生できる場合があります。")
        show_error("映画を再生できませんでした",
                   f"{text}\n\n対象: {self.source.display if self.source else '?'}\nエラー種別: {err}\n"
                   f"形式: {self.probe.raw.splitlines()[0] if self.probe and self.probe.raw else '不明'}{hint}\n\n"
                   "※ 音声解析（台本作り）はこのファイルでも行える場合があります。", self)

    def _set_haptics(self, on: bool):
        self.engine.enabled = on
        log.info("再生", "振動あり" if on else "再生だけ（振動なし）")

    # ------------------------------------------------------------ 調整
    def _apply_gains(self):
        self.engine.gains = Gains(self.sl_low.value() / 100, self.sl_peak.value() / 100, self.sl_master.value() / 100)
        self.settings.setValue("gain_low", self.sl_low.value())
        self.settings.setValue("gain_peak", self.sl_peak.value())
        self.settings.setValue("gain_master", self.sl_master.value())
        self.settings.setValue("volume", self.vol.value())

    def _record_slider(self, name, value):
        if self.cid:
            try:
                records.log_slider(self.cid, self.player.position() / 1000, name, value)
            except Exception:
                pass
        log.info("好み", f"{name} を {value}% に（{fmt_time(self.player.position() / 1000)}）")

    def _preset_chosen(self):
        p = self.presets.get(self.cmb_preset.currentData(), {})
        g = p.get("gains", {})
        self.sl_low.setValue(int(g.get("low", 1) * 100))
        self.sl_peak.setValue(int(g.get("peak", 1) * 100))
        self.sl_master.setValue(int(g.get("master", 1) * 100))
        self.settings.setValue("preset", p.get("id", "general"))
        if self.cid:
            records.set_movie_pref(self.cid, preset=p.get("id"))
        self._show_preset_note()
        log.info("プリセット", f"ジャンル「{p.get('name')}」: 効き具合を初期値に。台本のパターン群は次の「台本を作る」から反映")

    def _nudge(self, d: float):
        self._set_offset(self.engine.offset + d)

    def _set_offset(self, v: float, save: bool = True):
        v = round(max(-5.0, min(5.0, v)), 1)
        self.engine.offset = v
        hint = "振動を遅らせています" if v > 0 else "振動を早めています" if v < 0 else "補正なし"
        self.lbl_offset.setText(f"現在のズレ量: {v:+.1f} 秒（{hint}）")
        if save and self.cid:
            records.set_movie_pref(self.cid, offset=v)
        if save:
            log.info("再生", f"ズレ直し: {v:+.1f} 秒")

    # ------------------------------------------------------------ 送信
    def connect_sender(self):
        kind = self.cmb_sender.currentData()
        self.settings.setValue("sender", kind)
        self.engine.set_sender(None)
        self.btn_connect.setEnabled(False)
        self.lbl_sender.setText("接続中…")

        def job(w):
            return senders.connect(kind)

        def ok(res):
            s, msg = res
            self.engine.set_sender(s)
            self.btn_connect.setEnabled(True)
            self.lbl_sender.setText(msg)

        def ng(title, detail, ex):
            self.btn_connect.setEnabled(True)
            self.lbl_sender.setText("未接続（接続に失敗。詳しくはエラー窓・ログ窓）")
            show_error(title, detail, self)

        self._run(job, "振動スーツへの接続に失敗しました", ok, ng)

    def external_sync(self):
        dur = self.probe.duration if self.probe else 0
        if self._playing():
            self.player.pause()
        ExternalSyncDialog(self, self.clock, dur).exec()

    # ------------------------------------------------------------ 共通
    def _run(self, fn, title, ok, ng=None) -> Worker:
        w = Worker(fn, title)
        w.done.connect(ok)
        w.failed.connect(ng or (lambda t, d, ex: (self.progress_row.hide(), show_error(t, d, self))))
        w.finished.connect(lambda: self.workers.remove(w) if w in self.workers else None)
        self.workers.append(w)
        w.start()
        return w

    def show_log(self):
        self.log_window.show()
        self.log_window.raise_()
        self.log_window.activateWindow()

    def toggle_fullscreen(self):
        if self.isFullScreen():
            self.exit_fullscreen()
            return
        for wdg in (self.topbar, self.lbl_files, self.transport, self.bottom, self.menuBar(), self.statusBar()):
            wdg.hide()
        self.centralWidget().layout().setContentsMargins(0, 0, 0, 0)
        self.showFullScreen()
        log.info("映像", "全画面（Mac Virtual Display で Vision Pro に出す時も、この表示が仮想画面いっぱいに出ます）")

    def exit_fullscreen(self):
        self._auto_fs = False  # 手で戻した後は、終了時に触らない
        if not self.isFullScreen():
            return
        for wdg in (self.topbar, self.lbl_files, self.transport, self.bottom, self.menuBar(), self.statusBar()):
            wdg.show()
        self.centralWidget().layout().setContentsMargins(9, 9, 9, 9)
        self.showNormal()

    def closeEvent(self, e):
        # bHaptics Player は閉じない（終了は本人の操作に任せる）。起動は切り離してあるので巻き添えにもならない。
        self._closing = True
        try:
            self._end_session(wait=True)
            for w in list(self.workers):
                w.cancel()
                w.wait(2000)
            self.player.stop()
            self.engine.stop()
            self.log_window.close()
        finally:
            super().closeEvent(e)
