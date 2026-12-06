"""再生の音量: 100% を超えて増幅できる（大きな音は割れてよい）。"""
import os
import time

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtMultimedia import QAudioFormat  # noqa: E402

from cinemavibe.ui import audio_boost  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def test_amplify_each_sample_format():
    F = QAudioFormat.SampleFormat
    f = np.array([0.1, -0.2, 0.8], dtype=np.float32).tobytes()
    out = np.frombuffer(audio_boost.amplify(f, F.Float, 1.5), dtype=np.float32)
    assert out.tolist() == pytest.approx([0.15, -0.3, 1.0])  # 振り切れる所は上限で止める
    i = np.array([1000, -1000, 30000], dtype=np.int16).tobytes()
    assert np.frombuffer(audio_boost.amplify(i, F.Int16, 2.0), dtype=np.int16).tolist() == [2000, -2000, 32767]
    u = np.array([128, 138, 250], dtype=np.uint8).tobytes()
    assert np.frombuffer(audio_boost.amplify(u, F.UInt8, 2.0), dtype=np.uint8).tolist() == [128, 148, 255]
    assert audio_boost.amplify(f, F.Float, 1.0) == f


def test_volume_slider_goes_above_100_and_boosts(app, sample, monkeypatch):
    from cinemavibe.ui import main_window

    w = main_window.MainWindow()
    w.show()
    assert w.vol.maximum() == 200 and w.vol.minimum() == 0
    w.vol.setValue(80)
    assert not w.booster.boosting and w.audio.volume() == pytest.approx(0.8) and not w.audio.isMuted()
    w.vol.setValue(150)
    assert w.booster.boosting and w.booster.gain() == pytest.approx(1.5)
    assert w.audio.isMuted() and w.player.audioBufferOutput() is w.booster.buf_out
    assert w.settings.value("volume") in (150, "150")
    # 映画を流すと、増幅した音を別の出口へ書く（倍率が掛かっている）
    written = []
    real = audio_boost.amplify
    monkeypatch.setattr(audio_boost, "amplify", lambda d, f, g: written.append(g) or real(d, f, g))
    w.load_movie(sample)
    t0 = time.time()
    while w.source is None and time.time() - t0 < 20:
        app.processEvents()
        time.sleep(0.02)
    monkeypatch.setattr(w, "_begin_session", lambda: None)  # 全画面・集中モードの案内は出さない
    w.player.play()
    t0 = time.time()
    while not written and time.time() - t0 < 5:
        app.processEvents()
        time.sleep(0.02)
    w.player.pause()
    if written:  # 音の出口が無い環境では流れないことがある
        assert written[0] == pytest.approx(1.5)
    # 100 以下に戻すと、今まで通り（増幅しない）
    w.vol.setValue(100)
    assert not w.booster.boosting and not w.audio.isMuted() and w.audio.volume() == pytest.approx(1.0)
    assert w.booster.sink is None
    w.close()
