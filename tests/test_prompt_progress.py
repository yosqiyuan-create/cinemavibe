"""進み具合の表示（画面なしの offscreen で確かめる）。"""
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets")

from cinemavibe import records  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def _wait(app, cond, timeout=60.0):
    import time
    t0 = time.monotonic()
    while not cond():
        app.processEvents()
        time.sleep(0.01)
        assert time.monotonic() - t0 < timeout, "時間切れ"


# ---------------------------------------------------------------- 進み具合
def test_progress_panel_percent_stage_elapsed_and_alive(app):
    from cinemavibe.ui.progress_panel import ProgressPanel, fmt_time, remaining_text

    now = [100.0]
    alive = [True]
    p = ProgressPanel(clock=lambda: now[0])
    p.alive = lambda: alive[0]
    p.start("台本作り", "映画を調べています")
    assert p.running and not p.isHidden()
    assert p.percent_label.text() == "0%" and "台本作り: 映画を調べています" in p.stage_label.text()
    now[0] += 10
    p.update_progress(0.42, "音の解析中")
    assert p.percent_label.text() == "42%" and p.bar.value() == 420
    assert "音の解析中" in p.stage_label.text() and "経過 00:10" in p.time_label.text()
    assert "残り" in p.time_label.text()
    # 経過時間は知らせが無くても画面の時計で進む・印が回る
    s0 = p.spinner.text()
    now[0] += 20
    p._on_tick()
    assert "経過 00:30" in p.time_label.text() and p.spinner.text() != s0
    assert "知らせがありません" in p.time_label.text() and "処理は動いています" in p.time_label.text()
    # 本当に止まっている時は「動いている」と言わない
    alive[0] = False
    p._on_tick()
    assert "処理が止まっています" in p.time_label.text() and "動いています" not in p.time_label.text()
    p.stop()
    assert not p.running and p.isHidden()
    assert fmt_time(3725) == "1:02:05" and fmt_time(65) == "01:05"
    assert remaining_text(0.01, 100) == "" and remaining_text(0.5, 600) == "残り およそ 10 分"


def test_worker_report_thins_out_but_keeps_stage_changes():
    from cinemavibe.ui.main_window import Worker

    w = Worker(lambda w: None, "t")
    got = []
    w.progress.connect(lambda f, m: got.append((f, m)))
    for i in range(1000):
        w.report(i / 1000, "音の解析中")
    w.report(0.5, "映像の解析中")
    w.report(1.0, "完了")
    assert len(got) < 50  # 細かすぎる知らせは間引く
    assert got[0] == (0.0, "音の解析中") and (0.5, "映像の解析中") in got and got[-1] == (1.0, "完了")


def test_make_script_shows_progress_stages(app, vision_sample, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from cinemavibe.ui import main_window

    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.No)
    errors = []
    monkeypatch.setattr(main_window, "show_error", lambda *a, **k: errors.append(a))
    w = main_window.MainWindow()
    w.load_movie(vision_sample)
    _wait(app, lambda: w.source is not None and w.probe is not None)
    seen = []
    orig = w.progress_row.update_progress
    monkeypatch.setattr(w.progress_row, "update_progress", lambda f, m: (seen.append((f, m)), orig(f, m)))
    w.start_analysis()
    assert w.progress_row.running and "解析" in w.progress_row.stage_label.text()
    _wait(app, lambda: (w._analysis_ready() and not w._analysing()) or errors)
    assert not errors and w.script is None
    stages = [m for _, m in seen]
    assert any(m.startswith("見つかった場面: ") for m in stages)  # 検出の数は解析の途中に出る
    for s in ("音の解析中", "場面を組み立てています", "映像の解析中", "音と映像を突き合わせています", "完了"):
        assert s in stages, s
    assert "シーンをパターンと照合中" not in stages  # 解析では台本は作らない
    assert all(b >= a - 1e-9 for (a, _), (b, _) in zip(seen, seen[1:]))  # 全体として後戻りしない
    assert not w.progress_row.running and w.progress_row.isHidden()
    seen.clear()
    w.start_script()
    assert w.progress_row.running and "台本作り" in w.progress_row.stage_label.text()
    _wait(app, lambda: w.script is not None or errors)
    assert not errors
    stages = [m for _, m in seen]
    assert "シーンをパターンと照合中" in stages and "完了" in stages
    assert "音の解析中" not in stages and "映像の解析中" not in stages  # 台本作りで解析をやり直さない
    from cinemavibe.logbus import log
    assert "解析にかかった時間" in log.text() and "台本作りにかかった時間" in log.text()  # ステータス欄は Player の知らせと入れ替わることがあるのでログで確かめる
    w.close()
