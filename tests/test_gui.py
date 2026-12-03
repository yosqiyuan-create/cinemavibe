"""画面の簡易テスト（画面なしの offscreen で起動）。"""
import os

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
    log.error("テスト", "ログ窓の確認")
    w.log_window._copy()
    assert "ログ窓の確認" in QGuiApplication.clipboard().text()
    w.chk_haptics.setChecked(False)
    assert w.engine.enabled is False
    w.close()


def test_error_dialog_copy(app):
    from PySide6.QtGui import QGuiApplication

    from cinemavibe.ui.errors import ErrorDialog

    d = ErrorDialog("題", "詳細の全文")
    d._copy()
    assert "詳細の全文" in QGuiApplication.clipboard().text()


def test_editor_scale_and_delete(app):
    from cinemavibe.script_format import Event, Script
    from cinemavibe.ui.editor import ScriptEditor

    s = Script(events=[Event("vest", 0, 1.0, 0.1, 50, "peak", scene=1), Event("vest", 1, 1.0, 0.1, 50, "peak", scene=1),
                       Event("vest", 20, 5.0, 0.3, 80, "low", scene=2)],
               scenes=[{"id": 1, "kind": "peak"}, {"id": 2, "kind": "low"}])
    saved = {}
    ed = ScriptEditor(None, s, lambda t: None, lambda sc, edits: saved.update(edits=edits))
    ed.table.selectRow(0)
    ed.scale(1.2)
    assert [e.intensity for e in s.events[:2]] == [60, 60]
    ed.table.clearSelection()
    ed.table.selectRow(1)
    ed.delete()
    assert len(s.events) == 2
    ed.save()
    assert [e["action"] for e in saved["edits"]] == ["強く", "消す"]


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


def test_preview_then_consult_shows_detections(app, vision_sample, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from cinemavibe import generator
    from cinemavibe.ui import main_window
    from cinemavibe.ui.dialogs import ConsultDialog

    asked = []
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: asked.append(a[2]) or QMessageBox.No)
    errors = []
    monkeypatch.setattr(main_window, "show_error", lambda *a, **k: errors.append(a))
    w = main_window.MainWindow()
    assert w.chk_video.isChecked()
    w.load_movie(vision_sample)
    _wait(app, lambda: w.source is not None and w.probe is not None)
    w.start_preview()
    _wait(app, lambda: asked)
    assert not errors
    assert "雨の場面 1 箇所" in asked[0] and "雷らしき場面 1 箇所" in asked[0]
    d = ConsultDialog(w, "映画", list(w.presets.values()), "general", generator.load_summary(w.cid))
    assert "雷らしき場面 1 箇所" in d.summary_label.text()
    assert "光そのものは鳴らさない" in d.principle_label.text()
    assert "検出 1 箇所" in d.enable_boxes["candle_flicker"].text()
    d.enable_boxes["candle_flicker"].setChecked(True)
    assert d.enabled_patterns() == ["candle_flicker"]
    w.chk_video.setChecked(False)
    from cinemavibe.media import video_analysis
    assert video_analysis.settings()["enabled"] is False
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
    assert w.chk_autostart.isChecked()  # 既定は自動起動 ON
    assert w.suit_state()[0] is False and "スーツ未接続" in w.suit_state()[1]
    w._tick_ui()
    assert "スーツ未接続" in w.lbl_conn.text() and "Player" in w.lbl_conn.text()
    # 「いいえ」: 再生せず「振動スーツ」タブへ（無言で失敗しない）
    w.toggle_play()
    assert asked == ["スーツ未接続"] and not w._playing()
    assert w.tabs.tabText(w.tabs.currentIndex()) == "振動スーツ"
    # 「はい」: このまま再生。同じ映画では二度は聞かない
    answer[0] = QMessageBox.Yes
    w.toggle_play()
    assert len(asked) == 2
    w.player.pause()
    w.toggle_play()
    assert len(asked) == 2
    # 振動なし（再生だけ）なら聞かない
    w.load_movie(sample)
    _wait(app, lambda: w.source is not None)
    w.chk_haptics.setChecked(False)
    w.toggle_play()
    assert len(asked) == 2
    w.chk_autostart.setChecked(False)
    from cinemavibe import player_launcher
    assert player_launcher.auto_start_enabled() is False
    w.close()


def _session_window(app, sample, monkeypatch, missing=()):
    from PySide6.QtWidgets import QMessageBox

    from cinemavibe import focus_mode
    from cinemavibe.ui import main_window

    calls, guides = [], []
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.Yes)
    monkeypatch.setattr(focus_mode, "supported", lambda: True)
    monkeypatch.setattr(focus_mode, "missing", lambda: list(missing))
    monkeypatch.setattr(focus_mode, "focus_on", lambda: calls.append("on"))
    monkeypatch.setattr(focus_mode, "focus_off", lambda: calls.append("off"))
    monkeypatch.setattr(main_window.MainWindow, "show_focus_guide", lambda self, miss=None: guides.append(miss))
    w = main_window.MainWindow()
    w.load_movie(sample)
    _wait(app, lambda: w.source is not None and w.probe is not None)
    return w, calls, guides


def test_play_goes_fullscreen_with_focus_and_ends_back(app, sample, monkeypatch):
    w, calls, guides = _session_window(app, sample, monkeypatch)
    assert w.chk_autofs.isChecked() and w.chk_focus.isChecked()  # 既定は ON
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
    w.chk_autofs.setChecked(False)
    w.chk_focus.setChecked(False)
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
