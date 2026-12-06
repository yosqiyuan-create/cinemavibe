"""シネマバイブ 本体の画面（Mac / Windows 共通）。"""
from __future__ import annotations

import os
import threading
import time
import traceback
from pathlib import Path

from PySide6.QtCore import QObject, QSettings, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QAction, QKeySequence, QShortcut
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFileDialog, QHBoxLayout, QLabel, QMainWindow, QMessageBox,
                               QPushButton, QSlider, QSplitter, QVBoxLayout, QWidget)

import datetime as _dt

from .. import TITLE, __version__, claude_prompt, conditions, datastore, focus_mode, generator, player_launcher, records, senders
from ..devices import DEVICE_NAMES, Layout
from ..logbus import log
from ..media import ffmpeg_util
from ..media.source import MediaSource
from ..media.subtitles import SubtitleTrack, load_srt, parse_srt
from ..playback import TEST_SECONDS, HapticEngine, MediaClock, test_pattern
from ..script_format import Script
from .dialogs import ConsultDialog, FocusGuideDialog, ReflectDialog
from .prompt_panel import PromptPanel
from .errors import env_info, set_error_sink, show_error, show_exception, show_notice
from .log_window import LogWindow
from .progress_panel import ProgressPanel
from .video_view import STEREO_PASS, IsoDevice, VideoView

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

    def report(self, fraction: float, stage: str):
        """進み具合を画面へ（細かすぎる知らせは 0.1 秒に 1 回へ間引く。作業の名前が変わった時と完了は必ず送る）。"""
        now = time.monotonic()
        last = getattr(self, "_last_report", None)
        if last is None or stage != last[1] or fraction >= 1.0 or now - last[0] >= 0.1:
            self._last_report = (now, stage)
            self.progress.emit(fraction, stage)

    def run(self):
        try:
            self.done.emit(self.fn(self))
        except Exception as ex:  # noqa: BLE001
            self.failed.emit(self.title, "".join(traceback.format_exception(ex)), ex)


class ErrorBridge(QObject):
    error = Signal(str, str)
    focus_guide = Signal(object)  # 集中モードの案内を画面のスレッドで出す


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
        self._stereo_found = "2d"  # 映画を開いた時に見つけた 3D の並び（sbs / tab）。「3D」を選ぶとこれで出す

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
        self._error: dict | None = None  # いまプロンプトの場所に出しているエラー（無ければ None）
        set_error_sink(self._on_error)   # エラーの全文は、メイン画面の「プロンプト」の場所に出す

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
        self.refresh_prompt()  # 起動した時から「プロンプト」の場所に全文を出す
        self._idle_status()
        QTimer.singleShot(300, self._startup_checks)
        self.ui_timer = QTimer(self)
        self.ui_timer.timeout.connect(self._tick_ui)
        self.ui_timer.start(40)
        log.info("起動", f"{TITLE} を起動しました。データフォルダ: {datastore.data_dir()}")

    # ------------------------------------------------------------ UI 構築
    def _build_ui(self):
        """流れは「映画を開く → （相談記録） → 台本を作る → 再生」だけ。判定は全部アプリがやる。"""
        central = QWidget()
        root = QVBoxLayout(central)
        self.header = QLabel(f"<b style='font-size:16px'>シネマバイブ</b> <span style='color:#888'>by Urushihara　v{__version__}</span>")
        head = QHBoxLayout()
        head.addWidget(self.header)
        top = QHBoxLayout()
        self.btn_open = QPushButton("映画を開く…")
        self.btn_open.clicked.connect(self.open_movie)
        self.btn_consult = QPushButton("相談記録を付ける…")
        self.btn_consult.clicked.connect(self.add_consultation)
        self.btn_reflect = QPushButton("条件をパターン集へ…")
        self.btn_reflect.setToolTip("相談記録の条件を、これから観るほかの映画にも効くよう、パターン集へ足す時に使います")
        self.btn_reflect.clicked.connect(self.reflect_consultations)
        self.btn_analyze = QPushButton("台本を作る")
        self.btn_analyze.setEnabled(False)  # 映画を開くまでは押せない
        self.btn_analyze.clicked.connect(self.start_analysis)
        self.btn_library = QPushButton("台本ライブラリ…")
        self.btn_library.setToolTip("保存されている台本の一覧です。1 本ずつ削除できます")
        self.btn_library.clicked.connect(self.show_library)
        self.btn_log = QPushButton("ログ窓")
        self.btn_log.clicked.connect(self.show_log)
        head.addStretch(1)
        head.addWidget(self.btn_log)
        for b in (self.btn_open, self.btn_consult, self.btn_reflect, self.btn_analyze):
            top.addWidget(b)
        top.addStretch(1)
        top.addWidget(self.btn_library)
        self.topbar = QWidget()
        tb = QVBoxLayout(self.topbar)
        tb.setContentsMargins(0, 0, 0, 0)
        tb.addLayout(head)
        tb.addLayout(top)
        root.addWidget(self.topbar)
        self.lbl_files = QLabel("映画が選ばれていません（mp4 / mkv / mov / avi / ISO など）")
        self.lbl_files.setWordWrap(True)
        root.addWidget(self.lbl_files)
        # 映画を開いたらすぐ選べるように、音声・字幕・2D/3D はメイン画面に出す（タブに隠さない）
        self.media_row = self._media_row()
        root.addWidget(self.media_row)
        self.video.setMinimumHeight(280)
        # 映像の右に「プロンプト」の場所（状態・進み具合・全文・コピー。エラーの全文もここに出る）
        self.prompt_panel = PromptPanel(bus=log, log_dir=datastore.data_dir() / "logs")
        self.prompt_panel.setMinimumWidth(300)
        self.progress_row = ProgressPanel(self)
        self.progress_row.alive = lambda: any(w.isRunning() for w in self.workers)
        self.progress = self.progress_row.bar
        self.btn_cancel = self.progress_row.btn_cancel
        self.btn_cancel.clicked.connect(self.cancel_jobs)
        self.prompt_panel.add_progress(self.progress_row)
        self.video_split = QSplitter(Qt.Horizontal)
        self.video_split.addWidget(self.video)
        self.video_split.addWidget(self.prompt_panel)
        self.video_split.setStretchFactor(0, 3)
        self.video_split.setStretchFactor(1, 1)
        self.video_split.setSizes([860, 380])
        root.addWidget(self.video_split, 1)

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
        self.vol.valueChanged.connect(self._volume_changed)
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

        # 振動スーツ: 「接続」と「テスト振動」だけ（送り方はアプリが自動で選ぶ）
        suit = QHBoxLayout()
        suit.addWidget(QLabel("振動スーツ"))
        self.btn_connect = QPushButton("接続")
        self.btn_connect.clicked.connect(self.connect_sender)
        self.btn_test = QPushButton("テスト振動")
        self.btn_test.setToolTip("胸 → 腹の下部 → 背中 → 左腕 → 右腕 → 左足 → 右足 の順に震わせます")
        self.btn_test.clicked.connect(lambda: self.engine.play_test(test_pattern, TEST_SECONDS))
        suit.addWidget(self.btn_connect)
        suit.addWidget(self.btn_test)
        suit.addStretch(1)
        self.bottom = QWidget()
        self.bottom.setLayout(suit)
        root.addWidget(self.bottom)
        self.setCentralWidget(central)

        for key, fn in ((Qt.Key_Space, self.toggle_play), (Qt.Key_F, self.toggle_fullscreen),
                        (Qt.Key_Escape, self.exit_fullscreen), (Qt.Key_Left, lambda: self._skip(-5)),
                        (Qt.Key_Right, lambda: self._skip(+5)), (Qt.Key_L, self.show_log)):
            sc = QShortcut(QKeySequence(key), self)
            sc.setContext(Qt.ApplicationShortcut)
            sc.activated.connect(fn)

        m = self.menuBar().addMenu("ファイル")
        for text, fn in (("映画を開く…", self.open_movie), ("字幕ファイル（SRT）を読む…", self.open_srt),
                         ("台本ライブラリ（一覧・削除）…", self.show_library),
                         ("データフォルダを開く", lambda: datastore.open_folder(datastore.data_dir()))):
            a = QAction(text, self)
            a.triggered.connect(fn)
            m.addAction(a)
        h = self.menuBar().addMenu("ヘルプ")
        for text, fn in (("ログ窓を開く", self.show_log), ("集中モードの準備…", lambda: self.show_focus_guide(None))):
            a = QAction(text, self)
            a.triggered.connect(fn)
            h.addAction(a)

    def _media_row(self) -> QWidget:
        """音声・字幕・2D/3D（ISO の時だけ作品）を 1 行で。映画を開くまでは選べない。"""
        w = QWidget()
        row = QHBoxLayout(w)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(QLabel("音声"))
        self.cmb_audio = QComboBox()
        self.cmb_audio.setMinimumWidth(220)
        self.cmb_audio.activated.connect(self._audio_chosen)
        row.addWidget(self.cmb_audio)
        row.addSpacing(12)
        row.addWidget(QLabel("字幕"))
        self.cmb_sub = QComboBox()
        self.cmb_sub.setMinimumWidth(220)
        self.cmb_sub.activated.connect(self._sub_chosen)
        row.addWidget(self.cmb_sub)
        row.addSpacing(12)
        self.cmb_3d = QComboBox()
        self.cmb_3d.addItem("2D", "2d")
        self.cmb_3d.addItem("3D", "3d")
        self.cmb_3d.activated.connect(self._stereo_chosen)
        row.addWidget(self.cmb_3d)
        row.addSpacing(12)
        self.lbl_title = QLabel("作品")
        self.cmb_title = QComboBox()
        self.cmb_title.activated.connect(self._title_chosen)
        row.addWidget(self.lbl_title)
        row.addWidget(self.cmb_title)
        self.lbl_title.hide()
        self.cmb_title.hide()
        row.addStretch(1)
        for c in (self.cmb_audio, self.cmb_sub, self.cmb_3d):
            c.setEnabled(False)
        return w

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
                show_error(title, detail, self)

        self._run(job, "bHaptics Player を起動できませんでした", ok, ng)

    def suit_state(self) -> tuple[bool | None, str]:
        """(スーツが使えるか True/False/None=分からない, 画面用の文)。"""
        s = self.engine.sender
        if s is None or not s.is_connected:
            return False, "Player との接続: 未接続 ・ スーツ未接続"
        if isinstance(s, senders.NullSender):
            return None, "送信なし"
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
            "このまま再生すると、振動は出ません（映画だけ再生します）。\n\n"
            "・「はい」: このまま再生する\n"
            "・「いいえ」: 再生しない（bHaptics Player でスーツを接続してから、下の「接続」を押してください）")
        if r == QMessageBox.Yes:
            return True
        self.btn_connect.setFocus()
        self._suit_warned = False
        return False

    def reflect_consultations(self):
        ReflectDialog(self).exec()

    def prompt_movie(self) -> dict | None:
        """プロンプト（この映画の相談の文）に入れる、今開いている映画の様子（映画が無ければ None）。"""
        if not getattr(self, "source", None):
            return None
        return {"summary": generator.load_summary(self.cid),
                "consultation": records.find_consultation(self.cid, self.source.file_name)}

    def _load_settings(self):
        self.vol.setValue(int(self.settings.value("volume", 80)))
        self.audio.setVolume(self.vol.value() / 100)

    def _volume_changed(self, v: int):
        self.audio.setVolume(v / 100)
        self.settings.setValue("volume", v)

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

    # ------------------------------------------------------------ 映画を開く
    def open_movie(self):
        start = self.settings.value("last_dir", str(Path.home()))
        path, _ = QFileDialog.getOpenFileName(self, "映画ファイルを選ぶ", start, MOVIE_FILTER)
        if path:
            self.load_movie(path)

    def load_movie(self, path: str, title_id: str | None = None):
        self.settings.setValue("last_dir", os.path.dirname(path))
        self._error = None  # 新しい映画を開いたら、エラーの表示はプロンプトに戻す
        self.player.stop()
        self._end_session()
        self._suit_warned = False
        self.set_script(None, None)
        self.subtrack = None
        self.video.set_subtitle("")
        log.info("映画", f"開きます: {path}")
        self.lbl_files.setText(f"調べています… {os.path.basename(path)}")
        self.prompt_panel.set_status("映画を調べています", "busy")

        def job(w):
            src = MediaSource.open(path, title_id)
            pr = ffmpeg_util.probe(src)
            cid = src.content_id()
            stereo, why = ffmpeg_util.detect_3d(path, pr)
            return src, pr, cid, stereo, why

        self._run(job, "映画を開けませんでした", self._movie_ready,
                  lambda t, d, ex: show_error(t, d, self))

    def _movie_ready(self, res):
        src, pr, cid, stereo, why = res
        self.source, self.probe, self.cid = src, pr, cid
        prefs = records.movie_prefs(cid)
        log.info("映画", f"{src.display}: {pr.width}x{pr.height} 縦横比 {pr.dar:.2f}、長さ {fmt_time(pr.duration)}、"
                       f"音声 {len(pr.audio())} 本、字幕 {len(pr.subtitles())} 本")
        log.info("映画", f"2D/3D 判別: {stereo.upper()}（{why}）")
        # ISO（作品が選べる時だけ「作品」を出す）
        self.cmb_title.clear()
        if src.is_iso:
            for t in src.iso.titles:
                self.cmb_title.addItem(t.label(), t.id)
            self.cmb_title.setCurrentIndex(max(0, self.cmb_title.findData(src.title.id)))
            log.info("ISO", f"{src.iso.kind}: 本編として「{src.title.label()}」を選びました（タイトル {len(src.iso.titles)} 個。"
                           "「作品」で選び直せます。ディスクメニューは再現しません）")
        self.lbl_title.setVisible(src.is_iso)
        self.cmb_title.setVisible(src.is_iso)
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
        self._srt = None
        self.cmb_sub.clear()
        self.cmb_sub.addItem("字幕なし", ("none", -1))
        for s in pr.subtitles():
            self.cmb_sub.addItem(s.label(), ("track", s.type_index))
        self.cmb_sub.addItem("字幕ファイル（SRT）を読む…", ("open_srt", -1))
        sub_def = prefs.get("subtitle")
        if sub_def is None or tuple(sub_def)[0] == "srt":
            ja = next((s for s in pr.subtitles() if s.language in ("jpn", "ja") and not s.bitmap), None)
            sub_def = ["track", ja.type_index] if ja else ["none", -1]
        i = self.cmb_sub.findData(tuple(sub_def))
        self.cmb_sub.setCurrentIndex(max(0, i))
        self._sub_index = self.cmb_sub.currentIndex()
        # 2D / 3D（初めは自動判別の結果。3D の並び sbs / tab はアプリが判別した物を使う）
        self._stereo_found = stereo if stereo != "2d" else "sbs"
        saved = prefs.get("stereo")
        is3d = (saved[0] != "2d") if saved else stereo != "2d"
        self.cmb_3d.setCurrentIndex(1 if is3d else 0)
        if saved and saved[0] != "2d":
            self._stereo_found = saved[0]
        self.video.set_display(dar=pr.dar, stereo=self._stereo_found if is3d else "2d", stereo_view=STEREO_PASS,
                               zoom=False, content=None)
        for c in (self.cmb_audio, self.cmb_sub, self.cmb_3d):
            c.setEnabled(True)
        self.engine.offset = 0.0  # 台本のタイミングは解析の結果そのものを使う（ズレ直しはしない）
        self._sub_chosen()
        # 台本ライブラリ（台本があれば解析せずにすぐ再生）
        lib = generator.library_path(src)
        if lib.exists():
            try:
                self.set_script(Script.load(lib, Layout.load()), lib)
                log.info("台本", f"台本ライブラリから読み込みました（解析なしで再生できます）: {lib.name}")
            except Exception as ex:  # noqa: BLE001
                show_exception(f"台本を読み込めませんでした: {lib}", ex, self)
        if not self.script and not records.find_consultation(cid, src.file_name):
            log.info("相談", "相談記録はありません。このまま「台本を作る」で映像と音の解析から台本を作れます"
                            "（条件を足したい時は「相談記録を付ける」）")
        self._update_files_label()
        self._idle_status()
        self.prompt_panel.mark_done()

    def _title_chosen(self):
        if self.source and self.source.is_iso:
            tid = self.cmb_title.currentData()
            if tid != self.source.title.id:
                self.load_movie(self.source.path, tid)

    def _update_files_label(self):
        self.refresh_prompt()
        self.btn_analyze.setEnabled(self._needs_script() and not self._analysing())
        if not self.source:
            return
        mv = self.source.display
        if self.script and not self._needs_script():
            c = self.script.counts()
            sc = (f"台本あり → 再生できます（場面 {len(self.script.scenes)}・振動 {len(self.script.events)}: "
                  f"低音 {c['low']} / ピーク {c['peak']} / 長い音 {c['sustain']}）")
        elif self.script:
            sc = "相談記録が台本より新しいので、「台本を作る」で条件を反映できます"
        else:
            consult = records.find_consultation(self.cid, self.source.file_name)
            sc = "台本なし → 「台本を作る」を押してください" + (
                "（相談記録の条件を反映します）" if consult else "（映像と音の解析で作ります。相談記録は任意）")
        self.lbl_files.setText(f"映画: {mv}\n{sc}")

    def _analysing(self) -> bool:
        return bool(getattr(self, "progress_row", None) and self.progress_row.running)

    def _needs_script(self) -> bool:
        """「台本を作る」が要るか: 台本が無い時と、台本を作った後に相談記録を付けた時だけ（作り直しのボタンは無い）。"""
        if not getattr(self, "source", None):
            return False
        if not self.script:
            return True
        c = records.find_consultation(self.cid, self.source.file_name)
        if not c or not self.script_path or not Path(self.script_path).exists():
            return False
        try:
            return _dt.datetime.fromisoformat(str(c.get("date"))).timestamp() > Path(self.script_path).stat().st_mtime
        except (TypeError, ValueError):
            return False

    def _idle_status(self):
        if not self.source:
            self.prompt_panel.set_status("待機中（「映画を開く…」で映画を選んでください）")
        elif self._needs_script():
            self.prompt_panel.set_status("待機中（「台本を作る」を押してください）")
        else:
            self.prompt_panel.set_status("待機中（台本があります。再生できます）")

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
            show_notice("先に映画を開いてください", "相談記録は映画ごとに付けます。", self)
            return
        summary = generator.load_summary(self.cid)
        prev = records.find_consultation(self.cid, self.source.file_name)
        dlg = ConsultDialog(self, self.source.display, str((prev or {}).get("conditions", "")))
        if dlg.exec():
            text = dlg.value()
            pv = str(datastore.load("patterns.json").get("patterns_version", ""))
            records.add_consultation(self.cid, self.source.file_name, "", text, [], "", pv,
                                     movie=self.source.display, analysis_summary=summary)
            got = conditions.parse(text).summary()
            log.info("相談", f"相談記録を付けました: {self.source.display}")
            log.info("相談", "台本に反映する条件: " + (got or "（読み取れた条件はありません）"))
            self.statusBar().showMessage(
                f"相談記録を付けました。反映する条件: {got or '（読み取れた条件はありません）'}。「台本を作る」で反映されます", 20000)
            self._error = None
            self._update_files_label()
            self._idle_status()

    def show_library(self):
        """台本ライブラリ（保存されている台本の一覧。1 本ずつ削除できる）。"""
        from .dialogs import LibraryDialog

        LibraryDialog(self, on_deleted=self._script_deleted).exec()

    def _script_deleted(self, path):
        """台本ライブラリから台本を削除した後: 今開いている映画の台本だったら、台本なしに戻す。"""
        if self.script_path and Path(self.script_path).resolve() == Path(path).resolve():
            self.set_script(None, None)
            self._idle_status()
            log.info("台本", "開いている映画の台本を削除したので、台本なしに戻しました（「台本を作る」で作り直せます）")
            self.statusBar().showMessage("台本を削除しました（「台本を作る」で作り直せます）", 10000)
        else:
            self.statusBar().showMessage("台本を削除しました", 10000)

    def cancel_jobs(self):
        for w in list(self.workers):
            w.cancel()
        log.info("解析", "中断を指示しました（映像解析は途中まで保存し、次は続きから）")

    def start_analysis(self):
        if not self.source:
            show_notice("先に映画を開いてください", "「映画を開く…」で映画ファイル（または ISO）を選んでください。", self)
            return
        if not self._needs_script() or self._analysing():
            return
        src, pr = self.source, self.probe
        audio = self.cmb_audio.currentData() or 0
        self.btn_analyze.setEnabled(False)
        self.progress_row.start("台本作り", "映画を調べています")
        self.prompt_panel.set_status("台本を作っています（映画を調べています）", "busy")

        def job(w):
            return generator.generate(src, audio, "general", w.report, lambda: w._cancel, probe_result=pr)

        w = self._run(job, "台本作り（音声・映像の解析）に失敗しました", self._analysis_done, self._analysis_failed)
        w.progress.connect(self.progress_row.update_progress)
        w.progress.connect(self._analysis_progress)

    def _analysis_progress(self, fraction: float, stage: str):
        if self.prompt_panel.status_kind == "busy":
            pct = min(99, int(round(fraction * 100)))
            self.prompt_panel.set_status(f"台本を作っています（{stage}… {pct}%）", "busy")

    def _analysis_done(self, script):
        self._error = None
        took = fmt_time(self.progress_row.elapsed())
        self.progress_row.stop()
        self.set_script(script, generator.library_path(self.source))
        self.prompt_panel.set_status(f"終了（台本ができました。再生できます。かかった時間 {took}）", "done")
        log.info("変換", f"台本作りにかかった時間: {took}")
        self.statusBar().showMessage(f"台本を作りました（ライブラリに保存・かかった時間 {took}）", 10000)

    def _analysis_failed(self, title, detail, ex):
        self.progress_row.stop()
        self._update_files_label()
        if ex.__class__.__name__ == "Cancelled":
            self.prompt_panel.set_status("中断しました（もう一度「台本を作る」で続きから）")
            log.info("変換", "中断しました（映像解析は途中まで保存。次は続きから）")
            self.statusBar().showMessage("解析を中断しました（次は続きから）", 10000)
            return
        show_error(title, detail, self)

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
            log.info("音声", "台本は別の音声トラックで作られています（振動は台本の通りに出します）")

    def _sub_chosen(self):
        data = self.cmb_sub.currentData()
        if not data or not self.source:
            return
        kind, idx = data
        if kind == "open_srt":  # 「字幕ファイル（SRT）を読む…」
            self.cmb_sub.setCurrentIndex(getattr(self, "_sub_index", 0))
            self.open_srt()
            return
        self._sub_index = self.cmb_sub.currentIndex()
        if self.cid:
            records.set_movie_pref(self.cid, subtitle=list(data))
        self.subtrack = None
        self.video.set_subtitle("")
        if kind == "none":
            return
        if kind == "srt":
            self.subtrack = self._srt
            return
        st = next((s for s in self.probe.subtitles() if s.type_index == idx), None)
        if st and st.bitmap:
            show_notice("この字幕は画像字幕のため表示できません",
                       f"{st.label()}\nDVD / Blu-ray の画像字幕（{st.codec}）は文字として取り出せないため、アプリ側で描画できません。\n"
                       "同じ映画の字幕ファイル（SRT）があれば、字幕の「字幕ファイル（SRT）を読む…」で読み込んでください。", self)
            return
        src = self.source

        def job(w):
            return parse_srt(ffmpeg_util.extract_text_subtitle(src, idx))

        def ok(cues):
            self.subtrack = SubtitleTrack(cues, st.label() if st else "")
            log.info("字幕", f"字幕トラックを読み込みました: {st.label() if st else idx}（{len(cues)} 件）")

        self._run(job, "字幕トラックを読み込めませんでした", ok, lambda t, d, ex: show_error(t, d, self))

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
            at = max(0, self.cmb_sub.findData(("open_srt", -1)))
            self.cmb_sub.insertItem(at, f"字幕ファイル: {os.path.basename(path)}", ("srt", 0))
            i = at
        else:
            self.cmb_sub.setItemText(i, f"字幕ファイル: {os.path.basename(path)}")
        self.cmb_sub.setCurrentIndex(i)
        self._sub_index = i
        self.subtrack = self._srt
        log.info("字幕", f"字幕ファイルを読み込みました: {path}（{len(cues)} 件）")

    def _stereo_chosen(self):
        is3d = self.cmb_3d.currentData() == "3d"
        st = self._stereo_found if is3d else "2d"
        self.video.set_display(stereo=st, stereo_view=STEREO_PASS)
        if self.cid:
            records.set_movie_pref(self.cid, stereo=[st, STEREO_PASS])
        log.info("映像", f"表示: {'3D' if is3d else '2D'}")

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
        conn = player_launcher.status_text(self._player_st) + " ・ " + self.suit_state()[1]
        if conn != self.lbl_conn.text():
            self.lbl_conn.setText(conn)
        if self.subtrack is not None and self.source:
            self.video.set_subtitle(self.subtrack.text_at(self.player.position() / 1000.0))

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
                    "「作品」で別のタイトルを選ぶと再生できる場合があります。")
        show_error("映画を再生できませんでした",
                   f"{text}\n\n対象: {self.source.display if self.source else '?'}\nエラー種別: {err}\n"
                   f"形式: {self.probe.raw.splitlines()[0] if self.probe and self.probe.raw else '不明'}{hint}\n\n"
                   "※ 音声解析（台本作り）はこのファイルでも行える場合があります。", self)

    def _set_haptics(self, on: bool):
        self.engine.enabled = on
        log.info("再生", "振動あり" if on else "再生だけ（振動なし）")

    # ------------------------------------------------------------ 調整
    # ------------------------------------------------------------ 送信
    def connect_sender(self):
        """振動スーツにつなぐ（送り方はアプリが自動で選ぶ）。"""
        self.engine.set_sender(None)
        self.btn_connect.setEnabled(False)
        self.statusBar().showMessage("振動スーツに接続しています…")

        def job(w):
            return senders.connect(senders.AUTO)

        def ok(res):
            s, msg = res
            self.engine.set_sender(s)
            self.btn_connect.setEnabled(True)
            self.statusBar().showMessage(msg, 15000)
            log.info("送信", msg)

        def ng(title, detail, ex):
            self.btn_connect.setEnabled(True)
            self.statusBar().clearMessage()
            show_error(title, detail, self)

        self._run(job, "振動スーツへの接続に失敗しました", ok, ng)

    # ------------------------------------------------------------ 共通
    def _run(self, fn, title, ok, ng=None) -> Worker:
        w = Worker(fn, title)
        w.done.connect(ok)
        w.failed.connect(ng or (lambda t, d, ex: (self.progress_row.stop(), show_error(t, d, self))))
        w.finished.connect(lambda: self.workers.remove(w) if w in self.workers else None)
        self.workers.append(w)
        w.start()
        return w

    def claude_state(self) -> dict:
        """Claude に渡すプロンプトに入れる、アプリの今の様子。"""
        st = {"app": env_info(), "data_dir": str(datastore.data_dir())}
        src = getattr(self, "source", None)
        if src:
            st["movie"] = src.display
        sc = getattr(self, "script", None)
        if sc:
            c = sc.counts()
            st["script"] = (f"{self.script_path.name if self.script_path else '未保存'}（場面 {len(sc.scenes)}・イベント "
                            f"{len(sc.events)}: 低音 {c['low']} / ピーク {c['peak']} / 長い音 {c['sustain']}）")
        settings = {}
        if hasattr(self, "cmb_3d"):
            settings["映像"] = self.cmb_3d.currentText()
        try:
            settings["bHaptics Player"] = (player_launcher.status_text(self._player_st) + "・自動起動 "
                                           + ("入" if player_launcher.auto_start_enabled() else "切"))
            settings["スーツ"] = self.suit_state()[1]
        except Exception:  # noqa: BLE001
            pass
        st["settings"] = settings
        return st

    def refresh_prompt(self):
        """「プロンプト」の場所を今の様子で書き直す（エラーを出している間は、エラーの全文のまま）。"""
        if not hasattr(self, "prompt_panel"):
            return
        if self._error:
            if not self._error.get("shown"):  # エラーの報告は 1 回だけ欄に足す
                self._error["shown"] = True
                self.prompt_panel.show_error(self._error["title"],
                                             claude_prompt.build_error(self.claude_state(), self._error, log.records_text()))
        else:
            self.prompt_panel.show_prompt(claude_prompt.build_consult(self.prompt_movie()))

    def _on_error(self, title: str, full: str) -> bool:
        """エラーの全文を「プロンプト」の場所に出す。見えない時（全画面・窓が隠れている）は False（エラー窓で出す）。"""
        if not hasattr(self, "prompt_panel"):
            return False
        self._error = {"time": _dt.datetime.now().strftime("%H:%M:%S"), "title": title, "full": full}
        self.prompt_panel.set_status("エラー（全文は下に出ています）", "error")
        self.refresh_prompt()
        return self.isVisible() and not self.isFullScreen() and not self.isMinimized()

    def show_log(self):
        self.log_window.show()
        self.log_window.raise_()
        self.log_window.activateWindow()

    def toggle_fullscreen(self):
        if self.isFullScreen():
            self.exit_fullscreen()
            return
        for wdg in (self.topbar, self.lbl_files, self.media_row, self.transport, self.bottom, self.prompt_panel,
                    self.menuBar(), self.statusBar()):
            wdg.hide()
        self.centralWidget().layout().setContentsMargins(0, 0, 0, 0)
        self.showFullScreen()
        log.info("映像", "全画面（Mac Virtual Display で Vision Pro に出す時も、この表示が仮想画面いっぱいに出ます）")

    def exit_fullscreen(self):
        self._auto_fs = False  # 手で戻した後は、終了時に触らない
        if not self.isFullScreen():
            return
        for wdg in (self.topbar, self.lbl_files, self.media_row, self.transport, self.bottom, self.prompt_panel,
                    self.menuBar(), self.statusBar()):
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
            self.prompt_panel.close_log()
            set_error_sink(None)
        finally:
            super().closeEvent(e)
