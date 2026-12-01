"""シネマバイブ 本体の画面（Mac / Windows 共通）。"""
from __future__ import annotations

import os
import sys
import traceback
from pathlib import Path

from PySide6.QtCore import QObject, QSettings, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QAction, QColor, QKeySequence, QPainter, QShortcut
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (QApplication, QComboBox, QFileDialog, QGridLayout,
                               QGroupBox, QHBoxLayout, QLabel, QMainWindow,
                               QProgressBar, QPushButton, QSlider, QVBoxLayout,
                               QWidget)

from . import __version__, analysis, senders
from .errors import install_excepthook, show_error, show_exception
from .layout import COLS, ROWS
from .playback import Gains, HapticEngine, MediaClock, test_pattern
from .script_format import Script, default_script_path

MOVIE_FILTER = "映画ファイル (*.mp4 *.mkv *.mov *.m4v *.avi *.webm *.ts *.m2ts);;すべてのファイル (*)"


def fallback_script_dir() -> Path:
    d = Path.home() / "Documents" / "CinemaVibe"
    d.mkdir(parents=True, exist_ok=True)
    return d


def fmt_time(s: float) -> str:
    s = max(0, int(s))
    return f"{s // 3600:d}:{s // 60 % 60:02d}:{s % 60:02d}"


# ---------------------------------------------------------------- 別スレッド処理
class AnalyzeWorker(QThread):
    progress = Signal(float, str)
    done = Signal(object)
    failed = Signal(str, str)

    def __init__(self, path: str):
        super().__init__()
        self.path = path
        self._cancel = False

    def cancel(self):
        self._cancel = True

    def run(self):
        try:
            script = analysis.analyze_file(self.path, lambda f, m: self.progress.emit(f, m),
                                           lambda: self._cancel)
            self.done.emit(script)
        except analysis.Cancelled:
            self.failed.emit("", "")
        except Exception as ex:  # noqa: BLE001
            self.failed.emit("台本作り（音声解析）に失敗しました", "".join(traceback.format_exception(ex)))


class ConnectWorker(QThread):
    done = Signal(object, str)
    failed = Signal(str, str)

    def __init__(self, kind: str):
        super().__init__()
        self.kind = kind

    def run(self):
        sender = None
        try:
            sender = senders.create(self.kind)
            msg = sender.connect()
            self.done.emit(sender, msg)
        except Exception as ex:  # noqa: BLE001
            if sender is not None:
                try:
                    sender.close()
                except Exception:
                    pass
            self.failed.emit("振動スーツへの接続に失敗しました", "".join(traceback.format_exception(ex)))


class ErrorBridge(QObject):
    error = Signal(str, str)


# ---------------------------------------------------------------- 画面部品
class VestView(QWidget):
    """いま送っている振動をベストの形で表示（前・後ろ 各 4列x5段）。"""

    def __init__(self, engine: HapticEngine):
        super().__init__()
        self.engine = engine
        self.setMinimumSize(200, 120)
        self.setToolTip("いま送っている振動（左: 前面 / 右: 背面）")

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        frame = self.engine.last_frame
        w, h = self.width(), self.height()
        panel_w = (w - 30) / 2
        cell = min(panel_w / COLS, (h - 20) / ROWS)
        for side in range(2):
            x0 = 10 + side * (panel_w + 10) + (panel_w - cell * COLS) / 2
            p.setPen(QColor("#888"))
            p.drawText(int(x0), 12, "前" if side == 0 else "後ろ")
            for r in range(ROWS):
                for c in range(COLS):
                    v = float(frame[side * 20 + r * COLS + c]) / 100.0
                    col = QColor.fromRgbF(0.15 + 0.85 * v, 0.2 + 0.3 * v, 0.25 * (1 - v) + 0.1, 1.0)
                    p.setBrush(col)
                    p.setPen(Qt.NoPen)
                    p.drawEllipse(int(x0 + c * cell + 2), int(16 + r * cell + 2), int(cell - 4), int(cell - 4))


class VideoView(QVideoWidget):
    def __init__(self, on_double):
        super().__init__()
        self._on_double = on_double

    def mouseDoubleClickEvent(self, e):
        self._on_double()


def make_slider(label: str, tip: str):
    box = QWidget()
    lay = QHBoxLayout(box)
    lay.setContentsMargins(0, 0, 0, 0)
    name = QLabel(label)
    name.setMinimumWidth(80)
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
        self.setWindowTitle(f"シネマバイブ {__version__}")
        self.resize(1100, 760)
        self.settings = QSettings("CinemaVibe", "CinemaVibe")
        self.movie_path: str | None = None
        self.script: Script | None = None
        self.script_path: Path | None = None
        self.analyze_worker: AnalyzeWorker | None = None
        self.connect_worker: ConnectWorker | None = None

        self.clock = MediaClock()
        self.bridge = ErrorBridge()
        self.bridge.error.connect(lambda t, d: show_error(t, d, self))
        self.engine = HapticEngine(self.clock, lambda t, d: self.bridge.error.emit(t, d))
        self.engine.start()

        self.player = QMediaPlayer(self)
        self.audio = QAudioOutput(self)
        self.player.setAudioOutput(self.audio)
        self.video = VideoView(self.toggle_fullscreen)
        self.player.setVideoOutput(self.video)
        self.player.positionChanged.connect(self._on_position)
        self.player.durationChanged.connect(self._on_duration)
        self.player.playbackStateChanged.connect(self._on_state)
        self.player.errorOccurred.connect(self._on_player_error)

        self._build_ui()
        self._load_settings()

        QTimer.singleShot(300, self._check_ffmpeg)

        self.ui_timer = QTimer(self)
        self.ui_timer.timeout.connect(self.vest.update)
        self.ui_timer.start(40)

    # ------------------------------------------------------------ UI 構築
    def _build_ui(self):
        central = QWidget()
        root = QVBoxLayout(central)

        top = QHBoxLayout()
        self.btn_open = QPushButton("映画を開く…")
        self.btn_open.clicked.connect(self.open_movie)
        self.btn_analyze = QPushButton("台本を作る（音声解析）")
        self.btn_analyze.clicked.connect(self.start_analysis)
        self.btn_analyze.setEnabled(False)
        self.btn_load_script = QPushButton("台本を開く…")
        self.btn_load_script.clicked.connect(self.open_script)
        self.lbl_files = QLabel("映画が選ばれていません")
        self.lbl_files.setWordWrap(True)
        for b in (self.btn_open, self.btn_analyze, self.btn_load_script):
            top.addWidget(b)
        top.addWidget(self.lbl_files, 1)
        root.addLayout(top)

        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.hide()
        root.addWidget(self.progress)

        self.video.setMinimumHeight(300)
        self.video.setStyleSheet("background: black;")
        root.addWidget(self.video, 1)

        # 再生操作
        bar = QHBoxLayout()
        self.btn_play = QPushButton("▶ 再生")
        self.btn_play.clicked.connect(self.toggle_play)
        self.btn_play.setEnabled(False)
        self.seek = QSlider(Qt.Horizontal)
        self.seek.setRange(0, 0)
        self.seek.sliderMoved.connect(self._seek_to)
        self.seek.sliderReleased.connect(lambda: self._seek_to(self.seek.value()))
        self.lbl_time = QLabel("0:00:00 / 0:00:00")
        self.btn_full = QPushButton("全画面")
        self.btn_full.clicked.connect(self.toggle_fullscreen)
        bar.addWidget(self.btn_play)
        bar.addWidget(self.seek, 1)
        bar.addWidget(self.lbl_time)
        bar.addWidget(self.btn_full)
        root.addLayout(bar)

        bottom = QHBoxLayout()

        # 強さ調整
        g_adj = QGroupBox("強さの調整（台本はそのまま・再生時に掛けます）")
        la = QVBoxLayout(g_adj)
        w1, self.sl_low = make_slider("低音の効き", "爆発・地鳴り（背中と腹の下部）の強さ")
        w2, self.sl_peak = make_slider("ピークの効き", "銃声・打撃（胸まわり）の強さ")
        w3, self.sl_master = make_slider("全体の強さ", "すべての振動に掛かる強さ")
        for w in (w1, w2, w3):
            la.addWidget(w)
        for s in (self.sl_low, self.sl_peak, self.sl_master):
            s.valueChanged.connect(self._apply_gains)
        bottom.addWidget(g_adj, 3)

        # ズレ直し
        g_off = QGroupBox("ズレ直し")
        lo = QGridLayout(g_off)
        self.btn_early = QPushButton("−0.1秒")
        self.btn_early.setToolTip("振動を 0.1 秒早める（振動が遅れて感じるとき）  ショートカット: [")
        self.btn_late = QPushButton("+0.1秒")
        self.btn_late.setToolTip("振動を 0.1 秒遅らせる（振動が先に来るとき）  ショートカット: ]")
        self.btn_off0 = QPushButton("0に戻す")
        self.lbl_offset = QLabel()
        self.btn_early.clicked.connect(lambda: self._nudge(-0.1))
        self.btn_late.clicked.connect(lambda: self._nudge(+0.1))
        self.btn_off0.clicked.connect(lambda: self._set_offset(0.0))
        lo.addWidget(self.btn_early, 0, 0)
        lo.addWidget(self.btn_late, 0, 1)
        lo.addWidget(self.btn_off0, 0, 2)
        lo.addWidget(self.lbl_offset, 1, 0, 1, 3)
        bottom.addWidget(g_off, 2)

        # 送信
        g_send = QGroupBox("振動スーツ")
        ls = QVBoxLayout(g_send)
        self.cmb_sender = QComboBox()
        for k in (senders.AUTO, senders.PLAYER, senders.BLE, senders.NONE):
            self.cmb_sender.addItem(senders.LABELS[k], k)
        row = QHBoxLayout()
        self.btn_connect = QPushButton("接続")
        self.btn_connect.clicked.connect(self.connect_sender)
        self.btn_test = QPushButton("テスト振動")
        self.btn_test.setToolTip("胸 → 腹の下部 → 背中 の順に1秒ずつ震わせます")
        self.btn_test.clicked.connect(lambda: self.engine.play_test(test_pattern, 3.0))
        row.addWidget(self.btn_connect)
        row.addWidget(self.btn_test)
        self.lbl_sender = QLabel("未接続")
        self.lbl_sender.setWordWrap(True)
        ls.addWidget(self.cmb_sender)
        ls.addLayout(row)
        ls.addWidget(self.lbl_sender)
        bottom.addWidget(g_send, 3)

        self.vest = VestView(self.engine)
        bottom.addWidget(self.vest, 2)
        root.addLayout(bottom)
        self.setCentralWidget(central)

        # ショートカット
        for key, fn in (
            (Qt.Key_Space, self.toggle_play),
            (Qt.Key_F, self.toggle_fullscreen),
            (Qt.Key_Escape, self.exit_fullscreen),
            (Qt.Key_BracketLeft, lambda: self._nudge(-0.1)),
            (Qt.Key_BracketRight, lambda: self._nudge(+0.1)),
            (Qt.Key_Left, lambda: self._skip(-5)),
            (Qt.Key_Right, lambda: self._skip(+5)),
        ):
            sc = QShortcut(QKeySequence(key), self)
            sc.setContext(Qt.ApplicationShortcut)
            sc.activated.connect(fn)

        m = self.menuBar().addMenu("ファイル")
        a = QAction("映画を開く…", self)
        a.triggered.connect(self.open_movie)
        m.addAction(a)
        a = QAction("台本を開く…", self)
        a.triggered.connect(self.open_script)
        m.addAction(a)
        a = QAction("台本を別名で保存…", self)
        a.triggered.connect(self.save_script_as)
        m.addAction(a)
        h = self.menuBar().addMenu("ヘルプ")
        a = QAction("エラー窓を試しに表示", self)
        a.triggered.connect(lambda: show_error(
            "（テスト）エラー窓の表示確認です",
            "実際のエラーではありません。\n「全文をコピー」を押すと、この内容がコピーされます。", self))
        h.addAction(a)

    def _load_settings(self):
        s = self.settings
        self.sl_low.setValue(int(s.value("gain_low", 100)))
        self.sl_peak.setValue(int(s.value("gain_peak", 100)))
        self.sl_master.setValue(int(s.value("gain_master", 100)))
        self._set_offset(float(s.value("offset", 0.0)))
        idx = self.cmb_sender.findData(s.value("sender", senders.AUTO))
        self.cmb_sender.setCurrentIndex(max(0, idx))
        self._apply_gains()

    def _check_ffmpeg(self):
        from .ffmpeg_util import find_ffmpeg

        try:
            find_ffmpeg()
        except Exception as ex:  # noqa: BLE001
            show_exception("ffmpeg が見つかりません（台本作りができません）", ex, self)

    # ------------------------------------------------------------ 映画・台本
    def open_movie(self):
        start = self.settings.value("last_dir", str(Path.home()))
        path, _ = QFileDialog.getOpenFileName(self, "映画ファイルを選ぶ", start, MOVIE_FILTER)
        if path:
            self.load_movie(path)

    def load_movie(self, path: str):
        self.settings.setValue("last_dir", os.path.dirname(path))
        self.movie_path = path
        self.player.stop()
        self.player.setSource(QUrl.fromLocalFile(path))
        self.btn_analyze.setEnabled(True)
        self.btn_play.setEnabled(True)
        self.set_script(None, None)
        for cand in (default_script_path(path), fallback_script_dir() / default_script_path(path).name):
            if cand.exists():
                try:
                    self.set_script(Script.load(cand), cand)
                except Exception as ex:  # noqa: BLE001
                    show_exception(f"台本を読み込めませんでした: {cand}", ex, self)
                break
        self._update_files_label()

    def set_script(self, script: Script | None, path: Path | None):
        self.script, self.script_path = script, path
        self.engine.set_script(script)
        self._update_files_label()

    def _update_files_label(self):
        movie = os.path.basename(self.movie_path) if self.movie_path else "（映画なし）"
        if self.script:
            c = self.script.counts()
            sc = (f"台本: {self.script_path.name if self.script_path else '未保存'}"
                  f"（低音 {c['low'] // 20 if c['low'] else 0} 回・ピーク {c['peak'] // 8 if c['peak'] else 0} 回・"
                  f"長い音 {c['sustain'] // 40 if c['sustain'] else 0} 区間）")
        else:
            sc = "台本なし →「台本を作る」を押してください"
        self.lbl_files.setText(f"映画: {movie}\n{sc}")

    def open_script(self):
        start = os.path.dirname(self.movie_path) if self.movie_path else str(Path.home())
        path, _ = QFileDialog.getOpenFileName(self, "台本を選ぶ", start, "シネマバイブ台本 (*.json);;すべて (*)")
        if not path:
            return
        try:
            self.set_script(Script.load(path), Path(path))
        except Exception as ex:  # noqa: BLE001
            show_exception(f"台本を読み込めませんでした: {path}", ex, self)

    def save_script_as(self):
        if not self.script:
            show_error("保存する台本がありません", "先に「台本を作る」か「台本を開く」を行ってください。", self)
            return
        start = str(self.script_path or (default_script_path(self.movie_path) if self.movie_path else "script.json"))
        path, _ = QFileDialog.getSaveFileName(self, "台本を保存", start, "シネマバイブ台本 (*.json)")
        if path:
            try:
                self.script.save(path)
                self.set_script(self.script, Path(path))
            except Exception as ex:  # noqa: BLE001
                show_exception("台本を保存できませんでした", ex, self)

    def start_analysis(self):
        if not self.movie_path or (self.analyze_worker and self.analyze_worker.isRunning()):
            return
        self.btn_analyze.setEnabled(False)
        self.progress.setValue(0)
        self.progress.setFormat("準備中… %p%")
        self.progress.show()
        w = AnalyzeWorker(self.movie_path)
        w.progress.connect(lambda f, m: (self.progress.setValue(int(f * 1000)), self.progress.setFormat(f"{m}… %p%")))
        w.done.connect(self._analysis_done)
        w.failed.connect(self._analysis_failed)
        self.analyze_worker = w
        w.start()

    def _analysis_done(self, script: Script):
        self.progress.hide()
        self.btn_analyze.setEnabled(True)
        target = default_script_path(self.movie_path)
        try:
            script.save(target)
        except OSError:
            target = fallback_script_dir() / target.name
            try:
                script.save(target)
            except Exception as ex:  # noqa: BLE001
                show_exception("台本を保存できませんでした", ex, self)
                target = None
        self.set_script(script, target)
        self.statusBar().showMessage(f"台本を作りました: {target}", 10000)

    def _analysis_failed(self, title: str, detail: str):
        self.progress.hide()
        self.btn_analyze.setEnabled(True)
        if title:
            show_error(title, detail, self)

    # ------------------------------------------------------------ 再生と時計
    def toggle_play(self):
        if not self.movie_path:
            return
        if self.player.playbackState() == QMediaPlayer.PlayingState:
            self.player.pause()
        else:
            self.player.play()

    def _playing(self) -> bool:
        return self.player.playbackState() == QMediaPlayer.PlayingState

    def _on_position(self, ms: int):
        self.clock.report(ms / 1000.0, self._playing(), self.player.playbackRate())
        if not self.seek.isSliderDown():
            self.seek.setValue(ms)
        self.lbl_time.setText(f"{fmt_time(ms / 1000)} / {fmt_time(self.player.duration() / 1000)}")

    def _on_duration(self, ms: int):
        self.seek.setRange(0, ms)

    def _on_state(self, state):
        playing = state == QMediaPlayer.PlayingState
        # 一時停止・再開は映像と振動を必ず一緒に（時計を即座に合わせる）
        self.clock.report(self.player.position() / 1000.0, playing, self.player.playbackRate(), hard=True)
        self.btn_play.setText("❚❚ 一時停止" if playing else "▶ 再生")

    def _seek_to(self, ms: int):
        self.player.setPosition(ms)
        self.clock.report(ms / 1000.0, self._playing(), self.player.playbackRate(), hard=True)

    def _skip(self, sec: float):
        if self.movie_path:
            self._seek_to(max(0, min(self.player.duration(), self.player.position() + int(sec * 1000))))

    def _on_player_error(self, err, text):
        if err != QMediaPlayer.NoError:
            show_error("映画を再生できませんでした",
                       f"{text}\n\nファイル: {self.movie_path}\nエラー種別: {err}\n\n"
                       "※ 音声解析（台本作り）はこのファイルでも行える場合があります。", self)

    # ------------------------------------------------------------ 調整
    def _apply_gains(self):
        self.engine.gains = Gains(self.sl_low.value() / 100, self.sl_peak.value() / 100,
                                  self.sl_master.value() / 100)
        self.settings.setValue("gain_low", self.sl_low.value())
        self.settings.setValue("gain_peak", self.sl_peak.value())
        self.settings.setValue("gain_master", self.sl_master.value())

    def _nudge(self, d: float):
        self._set_offset(self.engine.offset + d)

    def _set_offset(self, v: float):
        v = round(max(-5.0, min(5.0, v)), 1)
        self.engine.offset = v
        self.settings.setValue("offset", v)
        if v > 0:
            hint = "振動を遅らせています"
        elif v < 0:
            hint = "振動を早めています"
        else:
            hint = "補正なし"
        self.lbl_offset.setText(f"現在: {v:+.1f} 秒（{hint}）")

    # ------------------------------------------------------------ 送信
    def connect_sender(self):
        if self.connect_worker and self.connect_worker.isRunning():
            return
        kind = self.cmb_sender.currentData()
        self.settings.setValue("sender", kind)
        self.engine.set_sender(None)
        self.btn_connect.setEnabled(False)
        real = senders.resolve(kind)
        self.lbl_sender.setText("接続中…（BLE は探すのに十数秒かかります）" if real == senders.BLE else "接続中…")
        w = ConnectWorker(kind)
        w.done.connect(self._connected)
        w.failed.connect(self._connect_failed)
        self.connect_worker = w
        w.start()

    def _connected(self, sender, msg: str):
        self.engine.set_sender(sender)
        self.btn_connect.setEnabled(True)
        self.lbl_sender.setText(msg)

    def _connect_failed(self, title, detail):
        self.btn_connect.setEnabled(True)
        self.lbl_sender.setText("未接続（接続に失敗）")
        show_error(title, detail, self)

    # ------------------------------------------------------------ 全画面
    def toggle_fullscreen(self):
        if self.video.isFullScreen():
            self.exit_fullscreen()
        else:
            self.video.setFullScreen(True)

    def exit_fullscreen(self):
        if self.video.isFullScreen():
            self.video.setFullScreen(False)

    def closeEvent(self, e):
        try:
            if self.analyze_worker and self.analyze_worker.isRunning():
                self.analyze_worker.cancel()
                self.analyze_worker.wait(3000)
            self.player.stop()
            self.engine.stop()
        finally:
            super().closeEvent(e)


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("CinemaVibe")
    app.setApplicationDisplayName("シネマバイブ")
    install_excepthook()
    try:
        w = MainWindow()
        w.show()
        if len(sys.argv) > 1 and os.path.exists(sys.argv[1]):
            w.load_movie(sys.argv[1])
    except Exception as ex:  # 起動時のエラーも全文の窓で出す
        show_exception("シネマバイブを起動できませんでした", ex)
        sys.exit(1)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
