"""画像字幕（Blu-ray の PGS・DVD の VobSub）を、画像のまま画面に重ねて出す。"""
import os
import struct
import time

import numpy as np
import pytest
from make_bitmap_sub_sample import CUES

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from cinemavibe import datastore
from cinemavibe.logbus import log
from cinemavibe.media import bitmap_subs, ffmpeg_util
from cinemavibe.media.source import MediaSource


@pytest.fixture(scope="module")
def app():
    from PySide6 import QtWidgets

    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("CINEMAVIBE_DATA", str(tmp_path / "data"))
    datastore.ensure_data_dir()


def _image(c):
    return np.frombuffer(c.rgba(), np.uint8).reshape(c.h, c.w, 4)


# ---------------------------------------------------------------- 取り出し
def test_pgs_images_and_times(pgs_sample):
    src = MediaSource.open(pgs_sample)
    pr = ffmpeg_util.probe(src)
    st = pr.subtitles()[0]
    assert st.bitmap and st.codec == "hdmv_pgs_subtitle"
    seen = []
    cues = bitmap_subs.extract(src, 0, st.codec, pr.duration, None, lambda f, m: seen.append((f, m)))
    assert [(c.start, c.end) for c in cues] == [(a, b) for a, b, _ in CUES]
    for c, (_, _, (x, y, w, h)) in zip(cues, CUES):
        assert (c.x, c.y, c.w, c.h, c.canvas_w, c.canvas_h) == (x, y, w, h, 1920, 1080)
        im = _image(c)
        assert im[h // 2, w // 2].tolist() == [255, 255, 255, 255]  # 白い文字の所
        assert im[1, 1].tolist() == [0, 0, 0, 255]                # 黒い縁
    assert seen and seen[-1] == (1.0, "完了")  # 進み具合を知らせる
    assert "bitmap_subtitle: track=1 codec=hdmv_pgs_subtitle" in log.records_text()  # ログ欄に記録
    # 2 回目は前に取り出した結果を使う（ffmpeg を走らせない）
    called = []
    orig = ffmpeg_util.run
    ffmpeg_util.run = lambda *a, **k: called.append(1) or orig(*a, **k)
    try:
        again = bitmap_subs.extract(src, 0, st.codec, pr.duration)
    finally:
        ffmpeg_util.run = orig
    assert not called and [(c.start, c.x) for c in again] == [(c.start, c.x) for c in cues]


def test_dvd_vobsub_images_and_times(dvdsub_sample):
    src = MediaSource.open(dvdsub_sample)
    pr = ffmpeg_util.probe(src)
    st = pr.subtitles()[0]
    assert st.bitmap and st.codec == "dvd_subtitle"
    cues = bitmap_subs.extract(src, 0, st.codec, pr.duration, (pr.width, pr.height))
    assert [c.start for c in cues] == [a for a, _, _ in CUES]
    for c, (_, _, (x, y, w, h)) in zip(cues, CUES):
        assert (c.x, c.y, c.w, c.h) == (x, y, w, h)
        assert _image(c)[h // 2, w // 2, 3] == 255


def _spu(stop_delay_ticks=None):
    """手で作った DVD の字幕 1 枚（2×2 画素・色 1、表示開始と消す指示つき）。"""
    rle_top = bytes([0x90])     # nibble 9 = 2 画素・色 1（行の終わり）
    rle_bottom = bytes([0x90])
    data_start = 4
    pix_off_top = data_start
    pix_off_bot = data_start + 1
    cmds = bytes([0x03, 0x00, 0x10,     # 色: p=1（白）
                  0x04, 0x00, 0xF0,     # 透明度: p=15
                  0x05, 0x00, 0x00, 0x01, 0x00, 0x00, 0x01,  # x 0〜1, y 0〜1
                  0x06]) + struct.pack(">HH", pix_off_top, pix_off_bot) + bytes([0x01, 0xFF])
    dcsq = data_start + 2
    first = struct.pack(">HH", 0, 0) + cmds  # 次の位置は後で入れる
    seqs = [first]
    if stop_delay_ticks is not None:
        seqs.append(struct.pack(">HH", stop_delay_ticks, 0) + bytes([0x02, 0xFF]))
    offs, p = [], dcsq
    for s in seqs:
        offs.append(p)
        p += len(s)
    body = b""
    for i, s in enumerate(seqs):
        nxt = offs[i + 1] if i + 1 < len(offs) else offs[i]
        body += s[:2] + struct.pack(">H", nxt) + s[4:]
    spu = struct.pack(">HH", 0, dcsq) + rle_top + rle_bottom + body
    return struct.pack(">H", len(spu)) + spu[2:]


def test_dvd_spu_start_and_stop_commands():
    clut = [(0, 0, 0)] + [(255, 255, 255)] * 15
    c = bitmap_subs._dvd_spu(_spu(stop_delay_ticks=176), 10.0, clut, 720, 480)[0]  # 176×1024/90000 ≒ 2.0 秒
    assert c.start == 10.0 and c.end == pytest.approx(10.0 + 176 * 1024 / 90000)
    assert (c.w, c.h) == (2, 2) and _image(c)[:, :, 3].tolist() == [[255, 255], [255, 255]]
    c2 = bitmap_subs._dvd_spu(_spu(), 5.0, None, 720, 480)[0]  # 消す指示も色の表も無い
    assert c2.end == 5.0 + bitmap_subs.LAST_CUE_MAX_S and _image(c2)[0, 0].tolist() == [255, 255, 255, 255]


def test_idx_palette_is_read():
    clut, size = bitmap_subs.parse_idx_header("size: 720x480\npalette: " + ", ".join(["ff0000"] + ["000000"] * 15))
    assert size == (720, 480) and clut[0] == (255, 0, 0) and len(clut) == 16


def test_cue_lookup():
    tr = bitmap_subs.BitmapTrack([bitmap_subs.BitmapCue(1.0, 2.0, 0, 0, 1, 1, 10, 10, b""),
                                  bitmap_subs.BitmapCue(3.0, 4.0, 0, 0, 1, 1, 10, 10, b"")], "t")
    assert tr.cue_at(0.5) is None and tr.cue_at(1.5).start == 1.0 and tr.cue_at(2.5) is None
    assert tr.cue_at(3.0).start == 3.0 and tr.cue_at(4.0) is None


def test_unsupported_codec_is_an_error_with_text():
    with pytest.raises(bitmap_subs.BitmapSubError, match="dvb_subtitle"):
        bitmap_subs.extract(None, 0, "dvb_subtitle")


# ---------------------------------------------------------------- 画面
def _wait(app, cond, t=60):
    t0 = time.time()
    while not cond() and time.time() - t0 < t:
        app.processEvents()
        time.sleep(0.02)
    return cond()


def _open(app, w, path):
    w.load_movie(path)
    assert _wait(app, lambda: w.source is not None and w.probe is not None and w.movie_dialog.isVisible())


def _choose_bitmap(app, w):
    i = next(i for i in range(w.cmb_sub.count()) if (w.cmb_sub.itemData(i) or ("",))[0] == "track")
    w.cmb_sub.setCurrentIndex(i)
    w.cmb_sub.activated.emit(i)
    assert _wait(app, lambda: isinstance(w.subtrack, bitmap_subs.BitmapTrack))


def test_bitmap_subtitle_is_shown_over_the_video(app, pgs_sample, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from cinemavibe.ui import main_window

    notices = []
    monkeypatch.setattr(main_window, "show_notice", lambda *a, **k: notices.append(a))
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: notices.append(a))
    w = main_window.MainWindow()
    w.resize(1280, 800)
    w.show()
    _open(app, w, pgs_sample)
    assert "画像字幕" in w.cmb_sub.itemText(1)
    _choose_bitmap(app, w)
    assert not notices  # 「表示できません」のお知らせは出さない
    v = w.video
    v.relayout()
    v.set_subtitle_image(w.subtrack.cue_at(1.2))  # 1.0〜2.5 秒の字幕
    assert v.sub_img.isVisible() and not v.sub.isVisible()
    g = v.sub_img.geometry()
    vw, vh = v.viewport().width(), v.viewport().height()
    vis = v.visible_rect
    if vis.isEmpty():  # 画面なしのテストでは映像の大きさが出ないので、字幕の画面（16:9）を収めた範囲
        from PySide6.QtCore import QRectF

        H = min(vh, vw * 1080 / 1920)
        vis = QRectF((vw - H * 1920 / 1080) / 2, (vh - H) / 2, H * 1920 / 1080, H)
    assert vis.contains(g.center().toPointF()) and g.width() > 0 and g.height() > 0
    # 2D は字幕の位置のまま: 横は真ん中（760〜1160 / 1920）、縦は下の方（900〜960 / 1080）
    assert abs(g.center().x() - (vis.left() + vis.width() * 960 / 1920)) < 4
    assert vis.top() + vis.height() * 0.8 < g.center().y() < vis.bottom()
    # 全画面でも出す
    w.toggle_fullscreen()
    for _ in range(20):
        app.processEvents()
        time.sleep(0.01)
    v.set_subtitle_image(w.subtrack.cue_at(3.5))
    assert v.sub_img.isVisible() and v.sub_img.geometry().width() > 0
    w.exit_fullscreen()
    # 3D（SBS・上下）は文字の字幕と同じく、見えている映像の下の真ん中
    v.set_display(stereo="sbs")
    v.set_subtitle_image(w.subtrack.cue_at(1.2))
    g, vw = v.sub_img.geometry(), v.viewport().width()
    assert abs(g.center().x() - vw / 2) <= 2 and g.bottom() <= v.viewport().height()
    v.set_display(stereo="2d")
    # 字幕の無い時刻は消す
    v.set_subtitle_image(w.subtrack.cue_at(2.7))
    assert not v.sub_img.isVisible()
    w.close()


def test_tick_shows_and_hides_by_playback_time(app, pgs_sample, monkeypatch):
    from cinemavibe.ui import main_window

    w = main_window.MainWindow()
    w.show()
    _open(app, w, pgs_sample)
    _choose_bitmap(app, w)
    pos = [1500]
    monkeypatch.setattr(w.player, "position", lambda: pos[0])
    w._tick_ui()
    assert w.video.sub_img.isVisible()
    pos[0] = 2700
    w._tick_ui()
    assert not w.video.sub_img.isVisible()
    # 字幕なしに戻すと消える
    w.cmb_sub.setCurrentIndex(0)
    w.cmb_sub.activated.emit(0)
    pos[0] = 1500
    w._tick_ui()
    assert w.subtrack is None and not w.video.sub_img.isVisible()
    w.close()


def test_extraction_failure_logs_full_error_and_plays_without_subtitles(app, pgs_sample, monkeypatch):
    from cinemavibe.ui import main_window

    errors = []
    monkeypatch.setattr(main_window, "show_error", lambda *a, **k: errors.append(a))

    def boom(*a, **k):
        raise bitmap_subs.BitmapSubError("画像字幕を取り出せませんでした（ffmpeg 終了コード 1）\n--- ffmpeg の出力 ---\n壊れた字幕の全文")

    monkeypatch.setattr(bitmap_subs, "extract", boom)
    w = main_window.MainWindow()
    w.show()
    _open(app, w, pgs_sample)
    log.records.clear()
    i = 1
    w.cmb_sub.setCurrentIndex(i)
    w.cmb_sub.activated.emit(i)
    assert _wait(app, lambda: w.cmb_sub.currentData() == ("none", -1))
    text = log.records_text()
    assert "壊れた字幕の全文" in text and "Traceback" in text  # エラーの全文をログ欄に
    assert w.subtrack is None and not w.video.sub_img.isVisible()
    assert not w.progress_row.running and not errors  # 窓は出さず、アプリは落ちない
    assert w.source is not None and w.btn_play.isEnabled()  # 字幕なしで、そのまま再生できる
    w.close()
    log.records.clear()  # この試しのエラーの記録を、後の試しに残さない


def test_subtitle_preparation_shows_progress_and_does_not_block_analysis(app, pgs_sample, monkeypatch):
    import threading

    from cinemavibe.ui import main_window

    gate = threading.Event()
    real = bitmap_subs.extract

    def slow(*a, **k):
        gate.wait(10)
        return real(*a, **k)

    monkeypatch.setattr(bitmap_subs, "extract", slow)
    w = main_window.MainWindow()
    w.show()
    _open(app, w, pgs_sample)
    w.cmb_sub.setCurrentIndex(1)
    w.cmb_sub.activated.emit(1)
    assert w.progress_row.running and "字幕の用意" in w.progress_row.stage_label.text()  # 進み具合はログ欄の上
    assert not w._analysing()  # 字幕の用意中でも「解析」は押せる
    gate.set()
    assert _wait(app, lambda: isinstance(w.subtrack, bitmap_subs.BitmapTrack))
    assert not w.progress_row.running
    w.close()
