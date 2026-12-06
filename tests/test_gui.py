"""画面の簡易テスト（画面なしの offscreen で起動）。"""
import os
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets")


@pytest.fixture(scope="module")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def test_main_window_title_and_log(app):
    from PySide6.QtGui import QGuiApplication

    from cinemavibe import __version__
    from cinemavibe.logbus import log
    from cinemavibe.ui.main_window import MainWindow

    w = MainWindow()
    assert "by Urushihara" in w.windowTitle() and __version__ in w.windowTitle()
    assert "by Urushihara" in w.header.text()
    log.record("ログ欄の確認")
    w.prompt_panel.copy()
    assert "ログ欄の確認" in QGuiApplication.clipboard().text()
    assert not hasattr(w, "log_window") and not hasattr(w, "chk_haptics") and w.engine.enabled is True
    w.close()


def test_error_dialog_copy(app):
    from PySide6.QtGui import QGuiApplication

    from cinemavibe.ui.errors import ErrorDialog

    d = ErrorDialog("題", "詳細の全文")
    d._copy()
    assert "詳細の全文" in QGuiApplication.clipboard().text()


def test_video_view_left_eye_and_zoom(app):
    from PySide6.QtCore import QSizeF

    from cinemavibe.ui.video_view import STEREO_LEFT, VideoView

    v = VideoView()
    v.resize(1600, 900)
    v.item.nativeSize = lambda: QSizeF(1920, 1080)  # 実映像の代わり
    v.set_display(dar=16 / 9, stereo="sbs", stereo_view=STEREO_LEFT, zoom=False)
    r = v.visible_rect
    assert r.width() / r.height() == pytest.approx(16 / 9, rel=0.02)  # ハーフ SBS の左目を 16:9 に伸ばす
    v.set_display(stereo="2d", zoom=True, content=(1920, 816, 0, 132))  # シネスコの黒帯
    assert v.visible_rect.height() == pytest.approx(v.viewport().height(), abs=1)


def _wait(app, cond, timeout=120):
    import time

    t0 = time.time()
    while not cond() and time.time() - t0 < timeout:
        app.processEvents()
        time.sleep(0.02)
    assert cond()


def test_detections_show_while_making_the_script_and_in_the_prompt(app, vision_sample, monkeypatch):
    """下見のボタンは無い: 検出の数は台本作りの途中（状態と進み具合）とプロンプトに出る。映像は常に解析する。"""
    from cinemavibe.ui import main_window

    errors = []
    monkeypatch.setattr(main_window, "show_error", lambda *a, **k: errors.append(a))
    w = main_window.MainWindow()
    w.load_movie(vision_sample)
    _wait(app, lambda: w.source is not None and w.probe is not None)
    states = []
    orig = w.prompt_panel.set_status
    monkeypatch.setattr(w.prompt_panel, "set_status", lambda t, k="idle": (states.append(t), orig(t, k)))
    w.start_analysis()  # 解析だけ（台本は作らない）
    _wait(app, lambda: (w._analysis_ready() and not w._analysing()) or errors)
    assert not errors and w.script is None
    found = [t for t in states if "見つかった場面" in t]
    assert found and "雨の場面 1 箇所" in found[0] and "雷らしき場面 1 箇所" in found[0]
    assert "雨 1箇所" in w.prompt_panel.last_block() and "雷 1箇所" in w.prompt_panel.last_block()
    assert states[-1].startswith("終了")
    w.close()


def test_suit_not_connected_warns_before_playback(app, sample, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from cinemavibe.ui import main_window

    asked = []
    answer = [QMessageBox.No]
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: asked.append(a[1]) or answer[0])
    w = main_window.MainWindow()
    w.load_movie(sample)
    _wait(app, lambda: w.source is not None)
    assert w.suit_state()[0] is False and "スーツ未接続" in w.suit_state()[1]
    w._tick_ui()
    assert "スーツ未接続" in w.lbl_conn.text() and "Player" in w.lbl_conn.text()
    # 「いいえ」: 再生しない（無言で失敗しない）
    w.toggle_play()
    assert asked == ["スーツ未接続"] and not w._playing()
    # 「はい」: このまま再生。同じ映画では二度は聞かない
    answer[0] = QMessageBox.Yes
    w.toggle_play()
    assert len(asked) == 2
    w.player.pause()
    w.toggle_play()
    assert len(asked) == 2
    w.close()


def _session_window(app, sample, monkeypatch, missing=(), already=False):
    from PySide6.QtWidgets import QMessageBox

    from cinemavibe import focus_mode
    from cinemavibe.ui import main_window

    calls, guides = [], []
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.Yes)
    monkeypatch.setattr(focus_mode, "supported", lambda: True)
    monkeypatch.setattr(focus_mode, "missing", lambda: list(missing))
    monkeypatch.setattr(focus_mode, "focus_on", lambda: calls.append("on"))
    monkeypatch.setattr(focus_mode, "focus_off", lambda: calls.append("off"))
    monkeypatch.setattr(focus_mode, "is_active", lambda: bool(already))
    monkeypatch.setattr(main_window.MainWindow, "show_focus_guide", lambda self, miss=None: guides.append(miss))
    w = main_window.MainWindow()
    w.load_movie(sample)
    _wait(app, lambda: w.source is not None and w.probe is not None)
    return w, calls, guides


def test_play_goes_fullscreen_with_focus_and_ends_back(app, sample, monkeypatch):
    w, calls, guides = _session_window(app, sample, monkeypatch)
    from cinemavibe import focus_mode
    assert focus_mode.auto_fullscreen_enabled() and focus_mode.focus_enabled()  # 既定は ON
    w.toggle_play()
    _wait(app, lambda: w._playing())
    assert w.isFullScreen() and w.transport.isHidden()
    _wait(app, lambda: calls == ["on"])
    w.video.cursor_hide_ms = 50
    w.video.set_cursor_auto_hide(True)
    _wait(app, lambda: w.video.cursor_hidden())
    # 一時停止では戻さない
    w.toggle_play()
    _wait(app, lambda: not w._playing())
    assert w.isFullScreen() and calls == ["on"] and not w.video.cursor_hidden()
    # 終了で全画面も集中モードも元に戻す
    w.stop_playback()
    assert not w.isFullScreen() and not w.transport.isHidden()
    _wait(app, lambda: calls == ["on", "off"])
    assert not guides
    w.close()


def test_manual_fullscreen_is_left_alone_and_setting_off(app, sample, monkeypatch):
    w, calls, guides = _session_window(app, sample, monkeypatch)
    w.toggle_fullscreen()  # 本人が手で全画面に
    w.toggle_play()
    _wait(app, lambda: w._playing())
    w.stop_playback()
    assert w.isFullScreen()  # 手動の全画面には触らない
    w.exit_fullscreen()
    # 設定で切ると、全画面にも集中モードにもしない
    from cinemavibe import focus_mode
    focus_mode.set_auto_fullscreen(False)
    focus_mode.set_focus_enabled(False)
    n = len(calls)
    w.toggle_play()
    _wait(app, lambda: w._playing())
    assert not w.isFullScreen()
    w.stop_playback()
    assert len(calls) == n
    w.close()


def test_focus_shortcuts_missing_shows_guide_once(app, sample, monkeypatch):
    w, calls, guides = _session_window(app, sample, monkeypatch, missing=["シネマバイブ 集中オン"])
    w.toggle_play()
    _wait(app, lambda: guides)
    w.stop_playback()
    w.toggle_play()
    _wait(app, lambda: w._playing())
    w.stop_playback()
    _wait(app, lambda: not w._focus_lock.locked())
    assert guides == [["シネマバイブ 集中オン"]] and calls == []  # 未登録の間は案内だけ（一度だけ）
    from cinemavibe.ui.dialogs import FocusGuideDialog
    d = FocusGuideDialog(w, ["シネマバイブ 集中オン"])
    assert "集中モードを設定" in d.text.toPlainText() and d.check() is False
    w.close()


def test_make_script_without_consultation_from_the_window(app, sample, monkeypatch):
    """相談記録が無い映画でも「台本を作る」で台本ができる（未相談の窓は出ない）。"""
    from PySide6.QtWidgets import QMessageBox

    from cinemavibe.ui import main_window

    asked, errors = [], []
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: asked.append(a[1]) or QMessageBox.No)
    monkeypatch.setattr(main_window, "show_error", lambda *a, **k: errors.append(a))
    w = main_window.MainWindow()
    w.load_movie(sample)
    _wait(app, lambda: w.source is not None and w.probe is not None)
    assert "「解析」を押してください" in w.lbl_files.text()
    w.start_analysis()
    _wait(app, lambda: (w._analysis_ready() and not w._analysing()) or errors)
    w.start_script()
    _wait(app, lambda: w.script is not None or errors)
    assert not errors and not asked
    assert w.script.events
    w.close()


def test_focus_already_on_before_playback_is_left_on(app, sample, monkeypatch):
    """再生の前から集中モードが入っていた時は、入れも切りもしない（アプリが入れた時だけ、終わりに切る）。"""
    w, calls, guides = _session_window(app, sample, monkeypatch, already=True)
    w.toggle_play()
    _wait(app, lambda: w._playing())
    time.sleep(0.3)
    app.processEvents()
    _wait(app, lambda: not w._focus_lock.locked())
    w.stop_playback()
    _wait(app, lambda: not w._focus_lock.locked())
    time.sleep(0.2)
    assert calls == [] and not w._focus_on
    w.close()
