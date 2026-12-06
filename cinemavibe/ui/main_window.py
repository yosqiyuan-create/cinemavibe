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
from PySide6.QtWidgets import (QFileDialog, QHBoxLayout, QLabel, QMainWindow, QMessageBox,
                               QPushButton, QSlider, QSplitter, QVBoxLayout, QWidget)

import datetime as _dt

from .. import TITLE, __version__, claude_prompt, conditions, datastore, focus_mode, generator, player_launcher, records, senders
from ..devices import DEVICE_NAMES, Layout
from ..logbus import log
from ..media import ffmpeg_util
from ..media.source import MediaSource
from ..media import bitmap_subs
from ..media.subtitles import SubtitleTrack, load_srt, parse_srt
from ..playback import TEST_SECONDS, HapticEngine, MediaClock, test_pattern
from ..script_format import Script
from .audio_boost import MAX_VOLUME, AudioBooster
from .dialogs import ConsultDialog, FocusGuideDialog, MovieDialog
from .prompt_panel import PromptPanel
from .errors import env_info, set_error_sink, show_error, show_exception, show_notice
from .progress_panel import ProgressPanel
from .video_view import STEREO_PASS, IsoDevice, VideoView

MOVIE_FILTER = ("映画ファイル (*.mp4 *.mkv *.mov *.m4v *.avi *.webm *.ts *.m2ts *.mts *.wmv *.flv *.mpg *.mpeg *.vob *.iso);;"
                "ディスクイメージ (*.iso);;すべてのファイル (*)")


def find_data(combo, value) -> int:
    """選択肢の中から、値が等しい物を探す（無ければ -1）。
    QComboBox.findData は (種類, 番号) のような組を中身ではなく「同じ物か」で比べるため、使わない。"""
    for i in range(combo.count()):
        if combo.itemData(i) == value:
            return i
    return -1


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
        self._sub_job = None       # 画像字幕を取り出している仕事（(映画の id, 字幕の番号)）
        self._sub_worker = None
        self._row_owner = ""       # 進み具合の欄を今使っている仕事（"sub" = 画像字幕の用意）
        self._stereo = "2d"  # 映画を開いた時にアプリが判別した 2D / 3D の並び（2d / sbs / tab）。この通りに出す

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
        self._error: dict | None = None  # いまプロンプトの場所に出しているエラー（無ければ None）
        set_error_sink(self._on_error)   # エラーの全文は、メイン画面の「プロンプト」の場所に出す

        self.player = QMediaPlayer(self)
        self.audio = QAudioOutput(self)
        self.player.setAudioOutput(self.audio)
        self.booster = AudioBooster(self.player, self.audio, self)  # 100% を超える音量（増幅）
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
        self._connecting = False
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
        """流れは「映画を開く →（設定の窓で音声・字幕）→ 解析 →（相談と台本）台本を作る → 再生」だけ。判定は全部アプリがやる。"""
        central = QWidget()
        root = QVBoxLayout(central)
        self.header = QLabel(f"<b style='font-size:16px'>シネマバイブ</b> <span style='color:#888'>by Urushihara　v{__version__}</span>")
        head = QHBoxLayout()
        head.addWidget(self.header)
        top = QHBoxLayout()
        self.btn_open = QPushButton("映画を開く…")
        self.btn_open.clicked.connect(self.open_movie)
        self.btn_settings = QPushButton("映画の設定…")
        self.btn_settings.setToolTip("音声・字幕・解析の窓をもう一度開きます")
        self.btn_settings.setEnabled(False)  # 映画を開くまでは押せない
        self.btn_settings.clicked.connect(self.open_movie_settings)
        self.btn_consult = QPushButton("相談と台本")
        self.btn_consult.setToolTip("Claude への相談の文・相談文の欄・「台本を作る」の窓を開きます（解析の後に出ます）")
        self.btn_consult.clicked.connect(self.open_consult)
        self.btn_consult.hide()  # 解析が終わるまでは出さない
        self.btn_library = QPushButton("台本ライブラリ…")
        self.btn_library.setToolTip("保存されている台本の一覧です。1 本ずつ削除できます")
        self.btn_library.clicked.connect(self.show_library)
        head.addStretch(1)
        for b in (self.btn_open, self.btn_settings, self.btn_consult):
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
        # 映画を開いた時に前に出す設定の窓（音声・字幕・解析）。1 つだけ作って使い回す
        self.movie_dialog = MovieDialog(self)
        self.cmb_title, self.lbl_title = self.movie_dialog.cmb_title, self.movie_dialog.lbl_title
        self.cmb_audio, self.cmb_sub = self.movie_dialog.cmb_audio, self.movie_dialog.cmb_sub
        self.cmb_title.activated.connect(self._title_chosen)
        self.cmb_audio.activated.connect(self._audio_chosen)
        self.cmb_sub.activated.connect(self._sub_chosen)
        self.movie_dialog.finished.connect(self._movie_dialog_closed)
        # 解析の後に開く「相談と台本」の窓（Claude への相談・相談文・台本を作る）
        self.consult_dialog = ConsultDialog(self)
        self.consult_dialog.finished.connect(self._consult_dialog_closed)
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
        # 状態の表示の横: 「解析を削除」（その映画の解析がある時だけ出す）
        self.btn_del_analysis = QPushButton("解析を削除")
        self.btn_del_analysis.setToolTip("この映画の解析結果（途中で止まった分も含む）と、その解析から作った台本を消します")
        self.btn_del_analysis.clicked.connect(self.delete_analysis)
        self.btn_del_analysis.hide()
        self.prompt_panel.add_status_button(self.btn_del_analysis)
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
        self.vol.setRange(0, int(MAX_VOLUME * 100))  # 100 を超えると増幅する（大きな音は割れることがある）
        self.vol.setValue(80)
        self.vol.setMaximumWidth(150)
        self.vol.setToolTip("音量（100 を超えると増幅します。最大 200）")
        self.vol.valueChanged.connect(self._volume_changed)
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
        bar.addWidget(self.btn_full)
        self.transport = QWidget()
        self.transport.setLayout(bar)
        root.addWidget(self.transport)

        # 振動スーツ: 「テスト振動」だけ（接続はアプリが自動でする。送り方もアプリが自動で選ぶ）
        suit = QHBoxLayout()
        suit.addWidget(QLabel("振動スーツ"))
        self.btn_test = QPushButton("テスト振動")
        self.btn_test.setToolTip("胸 → 腹の下部 → 背中 → 左腕 → 右腕 → 左足 → 右足 の順に震わせます")
        self.btn_test.clicked.connect(self.test_vibration)
        suit.addWidget(self.btn_test)
        suit.addStretch(1)
        self.bottom = QWidget()
        self.bottom.setLayout(suit)
        root.addWidget(self.bottom)
        self.setCentralWidget(central)

        for key, fn in ((Qt.Key_Space, self.toggle_play), (Qt.Key_F, self.toggle_fullscreen),
                        (Qt.Key_Escape, self.exit_fullscreen), (Qt.Key_Left, lambda: self._skip(-5)),
                        (Qt.Key_Right, lambda: self._skip(+5))):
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
        for text, fn in (("集中モードの準備…", lambda: self.show_focus_guide(None)),):
            a = QAction(text, self)
            a.triggered.connect(fn)
            h.addAction(a)

    # ------------------------------------------------------------ 映画だけの画面（自動全画面・集中モード）
    def show_focus_guide(self, miss=None):
        FocusGuideDialog(self, miss).exec()

    def _begin_session(self):
        """再生を始めた時: 自動で全画面、カーソルを隠す、集中モードを入れる。"""
        self._session = True
        for dlg in (self.movie_dialog, self.consult_dialog):
            if dlg.isVisible():
                dlg.accept()  # 窓は閉じる（「閉じる」と同じ。台本は作らない）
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
                    if focus_mode.is_active():
                        # 再生の前から入っていた: 入れも切りもしない（アプリが入れた時だけ、終わりに切る）
                        self._focus_on = False
                        log.info("集中", "再生の前から集中モードが入っていたので、そのままにします（終えても切りません）")
                        return
                    focus_mode.focus_on()
                    self._focus_on = True
                    log.info("集中", "集中モード（おやすみモード）を入れました（再生を終えたら切ります）")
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
        """Player を（要れば）起動して、そのあと振動スーツに自動でつなぐ。"""
        try:
            if not player_launcher.auto_start_enabled():
                log.info("Player", "bHaptics Player の自動起動は切ってあります（設定で ON にできます）")
                self._auto_connect(quiet=True)
                return
        except Exception as ex:  # noqa: BLE001
            show_exception("設定を読めません", ex, self)
            return
        if not player_launcher.can_auto_start():
            log.info("Player", "この OS では bHaptics Player の自動起動はしません（Mac / Windows のみ）")
            self._auto_connect(quiet=True)
            return

        def job(w):
            return player_launcher.ensure_running(cancelled=lambda: w._cancel)

        def ok(msg):
            log.info("Player", msg)
            self.statusBar().showMessage(msg, 10000)
            self._auto_connect(quiet=True)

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
            "・「いいえ」: 再生しない（bHaptics Player でスーツを接続してください。アプリが自動でつなぎ直します）")
        if r == QMessageBox.Yes:
            return True
        self._suit_warned = False
        self._auto_connect(quiet=True)
        return False

    def prompt_movie(self) -> dict | None:
        """プロンプト（この映画の相談の文）に入れる、今開いている映画の様子（映画が無ければ None）。"""
        if not getattr(self, "source", None):
            return None
        return {"summary": generator.load_summary(self.cid),
                "consultation": records.find_consultation(self.cid, self.source.file_name)}

    def _load_settings(self):
        self.vol.setValue(int(self.settings.value("volume", 80)))
        self.booster.set_volume(self.vol.value() / 100)

    def _volume_changed(self, v: int):
        self.booster.set_volume(v / 100)
        self.vol.setToolTip(f"音量 {v}%（100 を超えると増幅します。最大 200）")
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
        self._cancel_sub_job()
        self._clear_subtitle()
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
        self._loading = True  # 選択肢を作っている間は、選び直しとして記録しない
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
        i = find_data(self.cmb_sub, tuple(sub_def))
        self.cmb_sub.setCurrentIndex(max(0, i))
        self._sub_index = self.cmb_sub.currentIndex()
        # 2D / 3D はアプリが判別した通りに出す（選ぶボタンは無い。3D の並び sbs / tab も判別の結果）
        self._stereo = stereo
        self.video.set_display(dar=pr.dar, stereo=stereo, stereo_view=STEREO_PASS, zoom=False, content=None)
        self._loading = False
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
        self._update_files_label()
        self._idle_status()
        self.prompt_panel.mark_done()
        self.open_movie_settings()  # 設定の窓を前に出す

    def _title_chosen(self):
        if self.source and self.source.is_iso:
            tid = self.cmb_title.currentData()
            if tid != self.source.title.id:
                self.load_movie(self.source.path, tid)

    def _update_files_label(self):
        self.refresh_prompt()
        has_movie = bool(getattr(self, "source", None))
        self.btn_settings.setEnabled(has_movie)
        # 「相談と台本」は解析が終わったら出す（台本を作った後も残る。開き直して作り直せる）
        ready = self._analysis_ready()
        self.btn_consult.setVisible(ready)
        self.btn_consult.setEnabled(ready and not self._analysing())
        if hasattr(self, "btn_del_analysis"):  # 解析（途中の分も）がある時だけ。解析・台本作りの最中は出さない
            has = has_movie and not self._analysing() and bool(generator.analysis_files(self.cid))
            self.btn_del_analysis.setVisible(has)
        if not self.source:
            return
        mv = self.source.display
        if self.script and not self._needs_script():
            c = self.script.counts()
            sc = (f"台本あり → 再生できます（場面 {len(self.script.scenes)}・振動 {len(self.script.events)}: "
                  f"低音 {c['low']} / ピーク {c['peak']} / 長い音 {c['sustain']}）")
        elif self.script:
            sc = "相談記録が台本より新しいので、「相談と台本」の「台本を作る」で条件を反映できます"
        elif ready:
            sc = "解析済み・台本なし → 「相談と台本」で台本を作ってください（相談文は任意）"
        else:
            sc = "解析も台本もまだ → 「映画の設定…」の「解析」を押してください"
        self.lbl_files.setText(f"映画: {mv}\n{sc}")

    def _analysing(self) -> bool:
        """解析・台本作りの最中か（画像字幕の用意は数えない。字幕の用意中でも「解析」は押せる）。"""
        return bool(getattr(self, "progress_row", None) and self.progress_row.running
                    and getattr(self, "_row_owner", "") != "sub")

    def _analysis_ready(self) -> bool:
        """今の映画・今の音声トラックの解析結果があるか（「解析」は 1 回だけ。結果は保持して使い回す）。"""
        if not getattr(self, "source", None):
            return False
        return generator.load_analysis(self.source, self._audio_index()) is not None

    def _audio_index(self) -> int:
        return self.cmb_audio.currentData() or 0

    def _needs_script(self) -> bool:
        """「台本を作る」を勧めるか: 台本が無い時と、台本を作った後に相談記録を付けた時（作り直しはいつでもできる）。"""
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
        elif not self.script and not self._analysis_ready():
            self.prompt_panel.set_status("待機中（「映画の設定…」の「解析」を押してください）")
        elif self._needs_script():
            self.prompt_panel.set_status("待機中（「相談と台本」で台本を作ってください）")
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
    def open_movie_settings(self):
        """設定の窓（作品・音声・字幕・解析）を前に出す。"""
        if not self.source:
            return
        self.movie_dialog.set_movie(self.source.display)
        self.movie_dialog.open_front()

    def _movie_dialog_closed(self, _result=None):
        """設定の窓を閉じた時: 「解析」で閉じたなら、メイン画面に戻って解析だけを行う。"""
        if self.movie_dialog.analyze_requested:
            self.movie_dialog.analyze_requested = False
            self.start_analysis()

    def open_consult(self):
        """「相談と台本」の窓（Claude への相談・相談文・台本を作る・閉じる）を前に出す。"""
        if not self.source or not self._analysis_ready():
            return
        prev = records.find_consultation(self.cid, self.source.file_name)
        self.consult_dialog.set_movie(self.source.display, str((prev or {}).get("conditions", "")))
        self.consult_dialog.open_front()

    def _consult_dialog_closed(self, _result=None):
        """「相談と台本」を閉じた時（「台本を作る」・「閉じる」・窓を閉じる）: 相談文を記録して、メイン画面に戻る。"""
        self._save_consultation(self.consult_dialog.consult_text())
        if self.consult_dialog.make_requested:
            self.consult_dialog.make_requested = False
            self.start_script()

    def _save_consultation(self, text: str):
        """相談文を、その映画の相談記録にする（前と同じ・空の時は何もしない）。"""
        if not self.source or not text:
            return
        prev = records.find_consultation(self.cid, self.source.file_name)
        if prev and str(prev.get("conditions", "")).strip() == text:
            return
        summary = generator.load_summary(self.cid)
        pv = str(datastore.load("patterns.json").get("patterns_version", ""))
        records.add_consultation(self.cid, self.source.file_name, "", text, [], "", pv,
                                 movie=self.source.display, analysis_summary=summary)
        got = conditions.parse(text).summary()
        log.info("相談", f"相談記録を付けました: {self.source.display}")
        log.info("相談", "台本に反映する条件: " + (got or "（読み取れた条件はありません）"))
        self.statusBar().showMessage(
            f"相談文を記録しました。反映する条件: {got or '（読み取れた条件はありません）'}。「相談と台本」の「台本を作る」で反映されます", 20000)
        self._error = None
        self._update_files_label()
        self._idle_status()

    def delete_analysis(self):
        """この映画の解析結果（途中で止まった分も全部）と、その解析から作った台本を、確かめてから消す。"""
        if not self.source or self._analysing():
            return
        ans = QMessageBox.question(
            self, "解析を削除",
            f"{self.source.display}\n\nこの映画の解析結果（途中で止まった分も含む）と、その解析から作った台本を消します。\n"
            "消した後は、もう一度「解析」を押すと一から解析します。\n（相談記録と字幕は消しません）\n\n消しますか？",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if ans != QMessageBox.Yes:
            return
        try:
            gone = generator.delete_analysis(self.source)
        except Exception as ex:  # noqa: BLE001
            show_exception("解析を削除できませんでした", ex, self)
            self._update_files_label()
            return
        if self.consult_dialog.isVisible():
            self.consult_dialog.make_requested = False
            self.consult_dialog.reject()
        self.set_script(None, None)  # 解析も台本も無い状態に戻す（「相談と台本」も隠れる）
        self._idle_status()
        self.statusBar().showMessage(f"解析と台本を削除しました（{len(gone)} 個のファイル）。「解析」で一から解析します", 10000)

    def show_library(self):
        """台本ライブラリ（保存されている台本の一覧。1 本ずつ削除できる）。"""
        from .dialogs import LibraryDialog

        LibraryDialog(self, on_deleted=self._script_deleted).exec()

    def _script_deleted(self, path):
        """台本ライブラリから台本を削除した後: 今開いている映画の台本だったら、台本なしに戻す。"""
        if self.script_path and Path(self.script_path).resolve() == Path(path).resolve():
            self.set_script(None, None)
            self._idle_status()
            log.info("台本", "開いている映画の台本を削除したので、台本なしに戻しました（「相談と台本」で作り直せます）")
            self.statusBar().showMessage("台本を削除しました（「相談と台本」で作り直せます）", 10000)
        else:
            self.statusBar().showMessage("台本を削除しました", 10000)

    def cancel_jobs(self):
        for w in list(self.workers):
            w.cancel()
        log.info("解析", "中断を指示しました（映像解析は途中まで保存し、次は続きから）")

    def start_analysis(self):
        """解析（場面の検出と数）だけを行う。台本はまだ作らない。解析は 1 回だけで、結果は保持して使い回す。"""
        if not self.source:
            show_notice("先に映画を開いてください", "「映画を開く…」で映画ファイル（または ISO）を選んでください。", self)
            return
        if self._analysing():
            return
        src, pr, audio = self.source, self.probe, self._audio_index()
        if generator.load_analysis(src, audio) is not None:
            log.info("解析", "この映画・この音声は解析済みです（保持した結果を使い、解析はやり直しません）")
            self.prompt_panel.set_status("終了（解析済みです。「相談と台本」で台本を作れます）", "done")
            self._update_files_label()
            return
        self._row_owner = "job"
        self.progress_row.start("解析", "映画を調べています")
        self.prompt_panel.set_status("解析しています（映画を調べています）", "busy")
        self._update_files_label()

        def job(w):
            return generator.run_analysis(src, audio, w.report, lambda: w._cancel, probe_result=pr)

        w = self._run(job, "解析（音声・映像）に失敗しました", self._analysis_done, self._job_failed)
        w.progress.connect(self.progress_row.update_progress)
        w.progress.connect(lambda f, m: self._job_progress("解析しています", f, m))

    def start_script(self):
        """保持した解析結果から台本を作る（解析はやり直さない）。台本が既にあれば作り直して置き換える。"""
        if not self.source:
            show_notice("先に映画を開いてください", "「映画を開く…」で映画ファイル（または ISO）を選んでください。", self)
            return
        if self._analysing():
            return
        src, pr, audio = self.source, self.probe, self._audio_index()
        res = generator.load_analysis(src, audio)
        if res is None:
            show_notice("先に解析してください", "「映画の設定…」の「解析」を押してから、台本を作ってください。", self)
            return
        if self.script:
            log.info("台本", "今の台本を作り直して置き換えます")
        self._row_owner = "job"
        self.progress_row.start("台本作り", "台本を作っています")
        self.prompt_panel.set_status("台本を作っています", "busy")
        self._update_files_label()

        def job(w):
            return generator.generate(src, audio, "general", w.report, lambda: w._cancel, probe_result=pr,
                                      analysis_result=res)

        w = self._run(job, "台本作りに失敗しました", self._script_done, self._job_failed)
        w.progress.connect(self.progress_row.update_progress)
        w.progress.connect(lambda f, m: self._job_progress("台本を作っています", f, m))

    def _job_progress(self, what: str, fraction: float, stage: str):
        if self.prompt_panel.status_kind == "busy":
            pct = min(99, int(round(fraction * 100)))
            self.prompt_panel.set_status(f"{what}（{stage}… {pct}%）", "busy")

    def _analysis_done(self, _res):
        self._error = None
        took = fmt_time(self.progress_row.elapsed())
        self._row_owner = ""
        self.progress_row.stop()
        self._update_files_label()
        self.prompt_panel.set_status(f"終了（解析ができました。「相談と台本」で台本を作れます。かかった時間 {took}）", "done")
        log.info("解析", f"解析にかかった時間: {took}")
        self.statusBar().showMessage(f"解析しました（かかった時間 {took}）。「相談と台本」で台本を作れます", 10000)
        if not self._session:  # 解析が終わったら「相談と台本」を自動で開く（再生中の全画面の上には出さない）
            self.open_consult()

    def _script_done(self, script):
        self._error = None
        took = fmt_time(self.progress_row.elapsed())
        self._row_owner = ""
        self.progress_row.stop()
        self.set_script(script, generator.library_path(self.source))
        self.prompt_panel.set_status(f"終了（台本ができました。再生できます。かかった時間 {took}）", "done")
        log.info("変換", f"台本作りにかかった時間: {took}")
        self.statusBar().showMessage(f"台本を作りました（ライブラリに保存・かかった時間 {took}）", 10000)

    def _job_failed(self, title, detail, ex):
        self._row_owner = ""
        self.progress_row.stop()
        self._update_files_label()
        if ex.__class__.__name__ == "Cancelled":
            self.prompt_panel.set_status("中断しました（もう一度「解析」で続きから）")
            log.info("変換", "中断しました（映像解析は途中まで保存。次は続きから）")
            self.statusBar().showMessage("中断しました（次は続きから）", 10000)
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
            self._update_files_label()  # 解析は音声ごと: 選び直した音声の解析が無ければ「相談と台本」は隠れる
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
        self._cancel_sub_job()  # 前に選んだ画像字幕の用意は止める（終わっても使わない）
        self._clear_subtitle()
        if kind == "none":
            return
        if kind == "srt":
            self.subtrack = self._srt
            return
        st = next((s for s in self.probe.subtitles() if s.type_index == idx), None)
        if st and st.bitmap:
            self._load_bitmap_subtitle(st)
            return
        src = self.source

        def job(w):
            return parse_srt(ffmpeg_util.extract_text_subtitle(src, idx))

        def ok(cues):
            self.subtrack = SubtitleTrack(cues, st.label() if st else "")
            log.info("字幕", f"字幕トラックを読み込みました: {st.label() if st else idx}（{len(cues)} 件）")

        self._run(job, "字幕トラックを読み込めませんでした", ok, lambda t, d, ex: show_error(t, d, self))

    def _cancel_sub_job(self):
        self._sub_job = None
        w, self._sub_worker = self._sub_worker, None
        if w is not None:
            w.cancel()
        if self._row_owner == "sub":
            self._row_owner = ""
            self.progress_row.stop()

    def _clear_subtitle(self):
        self.video.set_subtitle("")
        self.video.set_subtitle_image(None)

    def _load_bitmap_subtitle(self, st):
        """画像字幕（PGS / VobSub）の画像と時刻を取り出して、画像のまま重ねて出す。
        時間がかかる時は進み具合をログ欄の上に出す。失敗したらエラーの全文をログ欄に出して、字幕なしにする。"""
        src, pr, idx = self.source, self.probe, st.type_index
        job_id = (self.cid, idx)
        self._sub_job = job_id
        own_row = not self.progress_row.running  # 解析・台本作りの最中は、そちらの進み具合を優先
        if own_row:
            self._row_owner = "sub"
            self.progress_row.start("字幕の用意", "画像字幕を取り出しています")

        def job(w):
            return bitmap_subs.extract(src, idx, st.codec, pr.duration, (pr.width, pr.height), w.report,
                                       lambda: w._cancel)

        def release_row():
            if self._row_owner == "sub":
                self._row_owner = ""
                self.progress_row.stop()

        def ok(cues):
            if self._sub_job != job_id:  # 別の字幕・別の映画に変わった
                return
            release_row()
            self._sub_job, self._sub_worker = None, None
            self.subtrack = bitmap_subs.BitmapTrack(cues, st.label())
            log.info("字幕", f"画像字幕を読み込みました: {st.label()}（{len(cues)} 枚）")
            self.statusBar().showMessage(f"画像字幕を出します: {st.label()}（{len(cues)} 枚）", 10000)

        def ng(title, detail, ex):
            if self._sub_job != job_id:
                return
            release_row()
            self._sub_job, self._sub_worker = None, None
            if ex.__class__.__name__ == "Cancelled":
                log.info("字幕", "画像字幕の用意を中断しました（字幕なしで再生します）")
            else:
                log.record((detail or "").rstrip() or title, "error")  # エラーの全文をログ欄に
                log.error("字幕", f"{title}（字幕なしで再生します）")
                self.statusBar().showMessage(f"{title}。字幕なしで再生します（エラーの全文はログ欄にあります）", 20000)
            self.subtrack = None
            self._clear_subtitle()
            i = find_data(self.cmb_sub, ("none", -1))
            if i >= 0:  # 字幕なしに戻す（次に開いた時も失敗し続けないように）
                self.cmb_sub.setCurrentIndex(i)
                self._sub_index = i
                if self.cid:
                    records.set_movie_pref(self.cid, subtitle=["none", -1])

        w = self._run(job, "画像字幕を取り出せませんでした", ok, ng)
        self._sub_worker = w
        if own_row:
            w.progress.connect(lambda f, m: self.progress_row.update_progress(f, m)
                               if self._row_owner == "sub" else None)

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
        i = find_data(self.cmb_sub, ("srt", 0))
        if i < 0:
            at = max(0, find_data(self.cmb_sub, ("open_srt", -1)))
            self.cmb_sub.insertItem(at, f"字幕ファイル: {os.path.basename(path)}", ("srt", 0))
            i = at
        else:
            self.cmb_sub.setItemText(i, f"字幕ファイル: {os.path.basename(path)}")
        self.cmb_sub.setCurrentIndex(i)
        self._sub_index = i
        self.subtrack = self._srt
        log.info("字幕", f"字幕ファイルを読み込みました: {path}（{len(cues)} 件）")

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
            t = self.player.position() / 1000.0
            if isinstance(self.subtrack, bitmap_subs.BitmapTrack):
                self.video.set_subtitle_image(self.subtrack.cue_at(t))
            else:
                self.video.set_subtitle(self.subtrack.text_at(t))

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

    # ------------------------------------------------------------ 送信
    def _auto_connect(self, quiet: bool = True, then=None):
        """振動スーツに自動でつなぐ（「接続」ボタンは無い。送り方はアプリが自動で選ぶ）。
        quiet: つなげなかった時にエラーとして出さない（起動の時など）。then: つないだ後にすること。"""
        if self._connecting or self._closing:
            return
        self._connecting = True
        self.statusBar().showMessage("振動スーツに接続しています…", 10000)

        def job(w):
            return senders.connect(senders.AUTO)

        def ok(res):
            self._connecting = False
            s, msg = res
            self.engine.set_sender(s)
            self.statusBar().showMessage(msg, 15000)
            log.info("送信", msg)
            if then:
                then()

        def ng(title, detail, ex):
            self._connecting = False
            self.statusBar().clearMessage()
            if quiet:
                log.warn("送信", "振動スーツに自動でつなげませんでした（bHaptics Player とスーツを確かめてください）")
            else:
                show_error(title, detail, self)

        self._run(job, "振動スーツへの接続に失敗しました", ok, ng)

    def test_vibration(self):
        """テスト振動。まだつながっていなければ、先につないでから震わせる。"""
        s = self.engine.sender
        if s is None or not s.is_connected:
            self._auto_connect(quiet=False, then=lambda: self.engine.play_test(test_pattern, TEST_SECONDS))
            return
        self.engine.play_test(test_pattern, TEST_SECONDS)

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
        if getattr(self, "source", None):
            settings["映像"] = "2D" if self._stereo == "2d" else f"3D（{self._stereo}・アプリが判別）"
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
            text = claude_prompt.build_consult(self.prompt_movie())
            self.prompt_panel.show_prompt(text)

    def _on_error(self, title: str, full: str) -> bool:
        """エラーの全文を「プロンプト」の場所に出す。見えない時（全画面・窓が隠れている）は False（エラー窓で出す）。"""
        if not hasattr(self, "prompt_panel"):
            return False
        self._error = {"time": _dt.datetime.now().strftime("%H:%M:%S"), "title": title, "full": full}
        self.prompt_panel.set_status("エラー（全文は下に出ています）", "error")
        self.refresh_prompt()
        return self.isVisible() and not self.isFullScreen() and not self.isMinimized()

    def toggle_fullscreen(self):
        if self.isFullScreen():
            self.exit_fullscreen()
            return
        for wdg in (self.topbar, self.lbl_files, self.transport, self.bottom, self.prompt_panel,
                    self.menuBar(), self.statusBar()):
            wdg.hide()
        self.centralWidget().layout().setContentsMargins(0, 0, 0, 0)
        self.showFullScreen()
        log.info("映像", "全画面（Mac Virtual Display で Vision Pro に出す時も、この表示が仮想画面いっぱいに出ます）")

    def exit_fullscreen(self):
        self._auto_fs = False  # 手で戻した後は、終了時に触らない
        if not self.isFullScreen():
            return
        for wdg in (self.topbar, self.lbl_files, self.transport, self.bottom, self.prompt_panel,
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
            self.booster.close()
            self.engine.stop()
            self.movie_dialog.close()
            self.consult_dialog.close()
            self.prompt_panel.close_log()
            set_error_sink(None)
        finally:
            super().closeEvent(e)
