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
    w.chk_video.setChecked(False)
    from cinemavibe.media import video_analysis
    assert video_analysis.settings()["enabled"] is False
    w.close()
