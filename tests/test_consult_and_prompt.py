"""映画の設定の窓（音声・字幕・相談文 → 台本の条件・台本を作る）と、メイン画面の中のログ欄（全文・全コピー・エラーの全文）。"""
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets")

from cinemavibe import claude_prompt, conditions, datastore, generator, records  # noqa: E402
from cinemavibe.media.source import MediaSource  # noqa: E402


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


# ---------------------------------------------------------------- 貼り付けた文章の読み取り
def test_parse_conditions_from_pasted_text():
    c = conditions.parse("爆発: もっと強く\n雨: 弱く\nろうそく: かすかに")
    assert c.scale == {"low": 1.6, "rain": 0.6, "flicker": 0.35} and c.enable == {"candle_flicker"}
    c = conditions.parse("銃声は弱めで、雷はなし。光そのものは鳴らさない")
    assert c.scale["peak"] == 0.6 and c.scale["thunder"] == 0.0 and not c.enable
    assert conditions.parse("爆発は、もっと強く").scale == {"low": 1.6}  # 強さが次の文にある時
    c = conditions.parse("全体: 弱く\n光: 振動させる")
    assert c.factor("rain") == 0.6 and c.enable == {"flash_light"}
    assert conditions.parse("特に希望なし").understood == []
    assert conditions.parse("爆発: 強く\n爆発: なし").scale["low"] == 0.0  # 後に書いた方


def _gen_with(sample, text):
    src = MediaSource.open(sample)
    if text is not None:
        records.add_consultation(src.content_id(), src.file_name, "", text, [], "general", "0")
    return generator.generate(MediaSource.open(sample))


def _sum(s, t0, t1):
    return sum(e.intensity for e in s.events if t0 <= e.start <= t1)


def test_pasted_conditions_change_the_script(sample):
    base = _gen_with(sample, None)
    boom0, gun0, rain0 = _sum(base, 2.9, 3.4), _sum(base, 5.9, 7.2), _sum(base, 10, 18)
    assert boom0 > 0 and gun0 > 0
    assert rain0 == 0                                   # ただの環境音（かすかな雨の音）は、既定では振動させない
    s = _gen_with(sample, "爆発: なし\n銃声: もっと強く\n長く続く音: 弱く")
    assert _sum(s, 2.9, 3.4) == 0                       # 爆発は消えた
    assert _sum(s, 5.9, 7.2) > gun0                     # 銃声は強くなった
    assert _sum(s, 10, 18) > 0                          # 相談で触れた長く続く音（この見本の雨の音）は、弱く入る


def test_rain_condition_works_on_rain_found_in_the_picture(vision_sample):
    base = _gen_with(vision_sample, None)
    assert _sum(base, 12, 18) == 0  # 雨（環境）は、既定では振動させない
    s = _gen_with(vision_sample, "雨: 弱く")
    assert _sum(s, 12, 18) > 0      # 相談で雨に触れたら、弱く入る


def test_pasted_text_turns_on_detect_only_vibration(vision_sample):
    s = _gen_with(vision_sample, None)
    assert not [e for e in s.events if e.pattern == "candle_flicker"]
    s = _gen_with(vision_sample, "ろうそく: 振動させる")
    assert [e for e in s.events if e.pattern == "candle_flicker"]


# ---------------------------------------------------------------- 映画の設定の窓
def _open(app, w, sample):
    w.load_movie(sample)
    _wait(app, lambda: w.source is not None and w.probe is not None and w.movie_dialog.isVisible())


def _analyze(app, w):
    """1 つ目の窓の「解析」→ 窓を閉じてメイン画面で解析だけ。"""
    w.movie_dialog.btn_analyze.click()
    _wait(app, lambda: w._analysis_ready() and not w._analysing())


def test_first_window_has_only_audio_sub_and_analyze(app, sample):
    from PySide6.QtWidgets import QCheckBox, QComboBox, QPlainTextEdit, QPushButton

    from cinemavibe.ui import main_window

    w = main_window.MainWindow()
    w.show()
    assert not w.movie_dialog.isVisible()  # 映画を開く前は出ない
    _open(app, w, sample)  # 映画を開いたら、1 つ目の窓が前に出る
    d = w.movie_dialog
    combos = [c for c in d.findChildren(QComboBox) if c.isVisibleTo(d)]
    assert combos == [d.cmb_audio, d.cmb_sub]  # 音声と字幕（ISO の時だけ作品も）。2D/3D は無い
    assert d.cmb_audio.count() >= 1 and d.cmb_sub.itemText(0) == "字幕なし"
    assert [b.text() for b in d.findChildren(QPushButton)] == ["解析"]  # 「台本を作る」は無い
    assert not d.findChildren(QPlainTextEdit) and not d.findChildren(QCheckBox)  # プロンプト・相談文の欄も無い
    assert not w.btn_consult.isVisible()  # 「相談と台本」は解析の後に出る
    w.close()


def test_analyze_only_then_consult_and_script(app, sample, monkeypatch):
    """「解析」は解析だけ（台本は作らない）。「相談と台本」から、保持した解析結果で台本を作る（解析はやり直さない）。"""
    import time

    from cinemavibe.ui import main_window

    errors = []
    monkeypatch.setattr(main_window, "show_error", lambda *a, **k: errors.append(a))
    w = main_window.MainWindow()
    w.show()
    _open(app, w, sample)
    w.movie_dialog.btn_analyze.click()  # 窓を閉じて、メイン画面で解析
    assert not w.movie_dialog.isVisible()
    assert w.prompt_panel.status_kind == "busy" and "解析しています" in w.prompt_panel.status_text()
    assert w.progress_row.isVisible()  # 進み具合はメイン画面のログ欄（の上）に出る
    _wait(app, lambda: (w._analysis_ready() and not w._analysing()) or errors)
    assert not errors
    assert w.script is None and not generator.library_path(w.source).exists()  # 台本はまだ作らない
    assert w.prompt_panel.status_text().startswith("終了")
    assert w.btn_consult.isVisible() and w.btn_consult.text() == "相談と台本"
    assert w.consult_dialog.isVisible()  # 解析が終わったら「相談と台本」が自動で開く
    w.consult_dialog.close()
    assert not w.consult_dialog.isVisible() and w.script is None  # 閉じても台本は作らない
    # 解析は 1 回だけ。もう一度「解析」を押しても、やり直さない
    calls = []
    monkeypatch.setattr(generator, "analyze", lambda *a, **k: calls.append(1) or (_ for _ in ()).throw(AssertionError))
    w.start_analysis()
    assert not w._analysing() and not calls
    # 「相談と台本」
    w.btn_consult.click()
    c = w.consult_dialog
    assert c.isVisible()
    assert [b.text() for b in c.findChildren(QtWidgets.QPushButton)] == ["閉じる", "台本を作る"]
    # 残すのは相談文の欄・「台本を作る」・「閉じる」だけ（Claude への相談の文は出さない）
    assert c.findChildren(QtWidgets.QPlainTextEdit) == [c.consult] and not c.consult.isReadOnly()
    assert not [x for x in c.findChildren(QtWidgets.QLabel) if x.isVisibleTo(c)]
    assert not hasattr(c, "prompt")
    assert w.source.display in c.windowTitle()
    assert c.consult.toPlainText() == ""
    # 「閉じる」: 台本は作らない。貼った相談文は記録する
    c.consult.setPlainText("爆発の場面は振動なしで、雨は弱くしましょう。")
    c.btn_close.click()
    assert not c.isVisible() and not w._analysing() and w.script is None
    assert records.find_consultation(w.cid, w.source.file_name)["conditions"] == "爆発の場面は振動なしで、雨は弱くしましょう。"
    msg = w.statusBar().currentMessage()
    assert "爆発・低音: なし" in msg and "雨: 弱く" in msg  # 普通の文章からも言葉を読む
    # 開き直すと、前に貼った文章が入っている。「台本を作る」で、保持した解析結果から台本を作る
    w.btn_consult.click()
    assert c.consult.toPlainText() == "爆発の場面は振動なしで、雨は弱くしましょう。"
    c.btn_make.click()
    assert not c.isVisible() and w.prompt_panel.status_kind == "busy"
    _wait(app, lambda: w.script is not None or errors)
    assert not errors and not calls  # 解析はやり直していない
    assert w.prompt_panel.status_text().startswith("終了") and "再生できます" in w.lbl_files.text()
    assert w.btn_consult.isVisible() and w.btn_consult.isEnabled()  # 台本を作った後も残る
    # 開き直して作り直す（台本を置き換える）
    path = w.script_path
    first = path.stat().st_mtime
    time.sleep(1.1)
    old = w.script
    w.btn_consult.click()
    c.btn_make.click()
    _wait(app, lambda: (w.script is not None and w.script is not old) or errors)
    assert not errors and not calls and w.script_path == path and path.stat().st_mtime > first
    w.close()


def test_script_without_consult_text_uses_analysis_only(app, sample):
    from cinemavibe.ui import main_window

    w = main_window.MainWindow()
    w.show()
    _open(app, w, sample)
    _analyze(app, w)
    w.btn_consult.click()
    w.consult_dialog.btn_make.click()
    _wait(app, lambda: w.script is not None)
    assert records.find_consultation(w.cid, w.source.file_name) is None  # 相談文が無ければ解析だけで作る
    assert w.script.events
    w.close()


def test_japanese_text_subtitle_is_chosen_first(app, tmp_path, sample):
    """日本語の文字字幕があれば、初めから選んでおく（(種類, 番号) の組の選択肢も正しく選べる）。"""
    import subprocess

    from cinemavibe.media import ffmpeg_util
    from cinemavibe.ui import main_window

    srt = tmp_path / "a.srt"
    srt.write_text("1\n00:00:01,000 --> 00:00:02,000\nこんにちは\n", encoding="utf-8")
    mkv = tmp_path / "ja.mkv"
    subprocess.run([ffmpeg_util.find_ffmpeg(), "-y", "-loglevel", "error", "-i", sample, "-i", str(srt), "-map", "0",
                    "-map", "1", "-c", "copy", "-c:s", "srt", "-metadata:s:s:0", "language=jpn", str(mkv)], check=True)
    w = main_window.MainWindow()
    w.show()
    _open(app, w, str(mkv))
    assert w.cmb_sub.currentData() == ("track", 0) and "日本語" in w.cmb_sub.currentText()
    w.close()


# ---------------------------------------------------------------- メイン画面
def test_main_screen_has_only_the_simple_flow(app, sample):
    from PySide6.QtWidgets import QCheckBox, QComboBox, QPushButton, QSlider, QTabWidget

    from cinemavibe.ui import main_window

    w = main_window.MainWindow()
    w.show()
    main = w.centralWidget()
    buttons = {b.text() for b in main.findChildren(QPushButton) if b.isVisibleTo(w)}
    for gone in ("下見（解析のみ）", "台本の手直し…", "台本を作り直す", "−0.1秒", "+0.1秒", "0に戻す",
                 "外部プレーヤーと合わせる…", "SDK の設定…", "鑑賞後の感想・修正…", "相談記録を付ける…",
                 "条件をパターン集へ…", "ログ窓", "接続", "プロンプトをコピー"):
        assert gone not in buttons, gone
    for kept in ("映画を開く…", "映画の設定…", "台本ライブラリ…", "▶ 再生", "■ 終了", "全コピー", "テスト振動"):
        assert kept in buttons, kept
    assert "台本を作る" not in buttons  # 台本作りは「相談と台本」の窓からだけ
    assert "相談と台本" not in buttons  # 解析の後に出る
    assert not main.findChildren(QTabWidget)  # タブ（強さ・鑑賞後・データ など）は無い
    assert not main.findChildren(QCheckBox)  # 「振動あり」も無い
    assert not main.findChildren(QComboBox)  # 音声・字幕・2D/3D の選択はメイン画面に無い（設定の窓へ）
    assert len(main.findChildren(QSlider)) == 2  # 再生位置と音量だけ（強さのスライダーは無い）
    assert not hasattr(w, "vest") and not hasattr(w, "cmb_preset") and not hasattr(w, "cmb_sender")
    assert not hasattr(w, "cmb_3d") and not hasattr(w, "log_window") and not hasattr(w, "chk_haptics")
    menus = [a.text() for top in w.menuBar().actions() for a in top.menu().actions()]
    assert "ログ窓を開く" not in menus and "映画を開く…" in menus
    _open(app, w, sample)
    assert w._stereo == "2d" and w.engine.enabled  # 2D/3D はアプリが判別する。振動はいつも出す
    w.close()


# ---------------------------------------------------------------- メイン画面の中の「プロンプト」の場所
def test_prompt_area_is_inside_the_main_screen_with_only_text_and_copy(app, sample):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtWidgets import QComboBox, QPlainTextEdit, QPushButton

    from cinemavibe.ui import main_window

    w = main_window.MainWindow()
    w.show()
    p = w.prompt_panel
    assert p.window() is w and p.isVisible()  # 別の窓ではなく、メイン画面の中
    assert [b.text() for b in p.findChildren(QPushButton) if b.isVisibleTo(p)] == ["全コピー"]  # コピーは全コピーだけ
    assert not p.findChildren(QComboBox) and len(p.findChildren(QPlainTextEdit)) == 1
    assert "条件を決めてください" not in p.full_text()  # 映画が無い時はプロンプトを出さない
    assert "[情報]" not in p.full_text() and "起動:" not in p.full_text()  # 説明付きの記録は出さない（ログ窓だけ）
    assert p.status_text().startswith("待機中")
    w.load_movie(sample)
    _wait(app, lambda: w.source is not None and w.probe is not None)
    _wait(app, lambda: "\n終了" in p.full_text())  # 作業が終わったら「終了」
    lines = p.full_text().split("\n")
    assert "終了" in lines
    assert any(ln.startswith("$ ") and "ffmpeg" in ln and sample in ln for ln in lines)  # 実行した処理そのもの
    assert any(ln.startswith("Input #0") for ln in lines)  # その出力そのもの（ffmpeg の出力の行）
    assert any(ln.startswith("exit code ") for ln in lines)
    import re as _re

    japanese = [ln for ln in lines if _re.search(r"[\u3040-\u30ff\u4e00-\u9fff]", ln) and ln != "終了"]
    assert not japanese, japanese  # 日本語の説明文は作って出さない（「終了」だけ）
    assert "At least one output file must be specified" not in p.full_text()  # 映画を調べる ffmpeg は正しく呼ぶ
    assert "exit code 1" not in lines and "exit code 0" in lines
    text = claude_prompt.build_consult(w.prompt_movie())  # Claude への相談の文（もう窓には出さない）
    assert "条件を決めてください" not in p.full_text()  # ログ欄には出さない
    assert "条件を決めてください" in text  # 普通の文章
    src = MediaSource.open(sample)
    for unwanted in (src.display, src.file_name, "sample", "対象: 強さ", "1 行に 1 つ", "もっと強く、強く",
                     "ジャンル", "シネマバイブは", "作成日時", "#"):
        assert unwanted not in text, unwanted  # 映画の名前・答え方の決め付け・言葉の一覧・ジャンルは入れない
    assert p.text.toPlainText() == p.full_text()
    QGuiApplication.clipboard().setText("")
    p.copy()
    assert QGuiApplication.clipboard().text() == p.full_text()
    assert p.text.verticalScrollBarPolicy() == Qt.ScrollBarAlwaysOn
    # 欄に出した内容は、ファイルにも自動で保存される
    assert p.log_path and p.log_path.parent == datastore.data_dir() / "logs"
    w.close()
    assert p.log_path.read_text(encoding="utf-8") == p.full_text() + "\n"


def test_long_text_scrolls_to_the_end(app):
    from cinemavibe.ui.prompt_panel import PromptPanel

    p = PromptPanel()
    p.resize(380, 300)
    p.show()
    long = "\n".join(f"{i} 行目" for i in range(3000))
    p.show_error("長いエラー", long)
    app.processEvents()
    sb = p.text.verticalScrollBar()
    assert p.last_block() == long and long not in p.full_text()  # エラーの報告は欄に出さず、コピーできる
    for i in range(3000):
        p.append("info", f"{i} 行目")
    app.processEvents()
    sb = p.text.verticalScrollBar()
    assert sb.isVisible() and sb.maximum() > 0
    assert sb.value() == sb.maximum()  # 一番新しい行が見えている
    for i in range(50):
        p.post("info", f"追加 {i}")  # 別のスレッドからでも足せる
    app.processEvents()
    assert p.full_text().endswith("追加 49") and sb.value() == sb.maximum()
    p.set_status("終了（できました）", "done")
    assert p.full_text().endswith("\n終了")  # 欄には「終了」だけ
    p.close()


def test_error_full_text_shows_in_the_prompt_area_and_copies(app, sample, monkeypatch):
    from PySide6.QtGui import QGuiApplication

    from cinemavibe.ui import main_window
    from cinemavibe.ui.errors import ErrorDialog

    def boom(*a, **k):
        raise RuntimeError("ffmpeg が途中で止まりました: 長い説明の最後の行まで")

    monkeypatch.setattr(generator, "run_analysis", boom)
    dialogs = []
    monkeypatch.setattr(ErrorDialog, "exec", lambda self: dialogs.append(self))
    w = main_window.MainWindow()
    w.show()
    w.load_movie(sample)
    _wait(app, lambda: w.source is not None and w.probe is not None)
    p = w.prompt_panel
    w.start_analysis()
    _wait(app, lambda: p.error_mode)
    full = p.last_block()
    assert full.startswith("シネマバイブで次のエラーが出ました。原因と直し方を教えてください。")
    assert "作成日時" not in full and "##" not in full
    assert "\n映画: " not in full and "ジャンル" not in full  # 映画の名前の行・ジャンルは入れない
    assert "Traceback" in full and "長い説明の最後の行まで" in full and "シネマバイブ by Urushihara" in full
    assert "エラーの全文" in p.heading.text()
    raw = p.full_text()
    assert "\nTraceback (most recent call last):" in raw and "長い説明の最後の行まで" in raw  # エラーの全文をそのまま
    assert "[エラー]" not in raw and "台本作り（音声・映像の解析）に失敗しました" not in raw  # 説明の見出しは出さない
    assert "シネマバイブで次のエラーが出ました" not in raw  # エラーの報告（プロンプト）も欄には出さない
    QGuiApplication.clipboard().setText("")
    p.copy()
    assert QGuiApplication.clipboard().text() == p.full_text()
    assert not dialogs  # 別の窓は出さない
    assert not w.progress_row.running
    assert p.status_kind == "error" and "エラー" in p.status_text()
    w.load_movie(sample)  # 次に映画を開くと、プロンプトに戻る
    _wait(app, lambda: not p.error_mode and p.status_kind == "idle")  # 「映画を調べています」が終わるまで
    assert "条件を決めてください" in p.last_block()
    w.close()


def test_error_while_main_screen_is_not_visible_uses_error_dialog(app, monkeypatch):
    from cinemavibe.ui import errors, main_window

    shown = []
    monkeypatch.setattr(errors.ErrorDialog, "exec", lambda self: shown.append(self.text.toPlainText()))
    w = main_window.MainWindow()  # まだ表示していない（起動の途中と同じ）
    errors.show_error("起動の途中のエラー", "詳細の全文")
    assert shown and "詳細の全文" in shown[0]
    assert w.prompt_panel.error_mode  # 画面が出れば、同じ場所でも読める
    w.close()


def test_notice_is_not_an_error(app, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from cinemavibe.ui import main_window

    notices = []
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: notices.append(a[1]))
    w = main_window.MainWindow()
    w.show()
    assert not w.btn_settings.isEnabled()
    w.start_analysis()
    assert notices == ["先に映画を開いてください"]
    assert not w.prompt_panel.error_mode
    w.close()


def test_consult_prompt_wording():
    """部位は胸・お腹・背中だけ。解析結果の実数を入れる。「光だけ」は出さない。"""
    from cinemavibe import claude_prompt

    sm = {"video": True, "rain": 2, "thunder": 1, "flash_explosion": 3, "flash": 7, "approach": 4, "flicker": 5,
          "direction": 6, "frames": 999}
    text = claude_prompt.build_consult({"summary": sm})
    assert text == ("これから観る映画を、体に着けた振動スーツ（胸・お腹・背中）と一緒に観ます。"
                    "映画を解析したところ、雨 2箇所、雷 1箇所、爆発・閃光 3箇所、明かりのゆらぎ 5箇所、"
                    "何かが近づく 4箇所、動き 6箇所が見つかりました。"
                    "どの場面をどう振動させると良いか、条件を決めてください。\n")
    assert "腕" not in text and "足" not in text and "光だけ" not in text and "7" not in text
    before = claude_prompt.build_consult({"summary": None})
    assert before == ("これから観る映画を、体に着けた振動スーツ（胸・お腹・背中）と一緒に観ます。"
                      "どの場面をどう振動させると良いか、条件を決めてください。\n")
    with_cond = claude_prompt.build_consult({"summary": sm, "consultation": {"conditions": "雨は弱く"}})
    assert with_cond.startswith(text.rstrip("\n")) and with_cond.rstrip().endswith("雨は弱く")


def test_delete_analysis_removes_analysis_and_script_then_analyzes_from_scratch(app, sample, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from cinemavibe.ui import main_window

    errors = []
    monkeypatch.setattr(main_window, "show_error", lambda *a, **k: errors.append(a))
    w = main_window.MainWindow()
    w.show()
    _open(app, w, sample)
    assert not w.btn_del_analysis.isVisible()  # 解析が無い時は出さない
    _analyze(app, w)
    w.consult_dialog.btn_make.click()
    _wait(app, lambda: w.script is not None or errors)
    assert not errors
    script = generator.library_path(w.source)
    files = generator.analysis_files(w.cid)
    assert script.exists() and any(p.name.endswith("_analysis.json") for p in files)
    # 途中で止まった分の保存も消す対象
    partial = files[0].parent / f"{w.cid[:16]}_video_partial.tmp.npz"
    partial.write_bytes(b"x")
    other = files[0].parent / f"{w.cid[:16]}_bsub_0_v1.npz"  # 画像字幕の保存は解析ではない
    other.write_bytes(b"x")
    w._update_files_label()
    assert w.btn_del_analysis.isVisible() and w.btn_del_analysis.text() == "解析を削除"
    # 「いいえ」なら何も消さない
    asked = []
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: asked.append(a[2]) or QMessageBox.No)
    w.btn_del_analysis.click()
    assert asked and script.exists() and partial.exists() and w.script is not None
    # 「はい」で解析（途中の分も）と台本の両方を消す
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.Yes)
    w.btn_del_analysis.click()
    assert not script.exists() and not partial.exists() and generator.analysis_files(w.cid) == []
    assert other.exists()
    assert w.script is None and not w._analysis_ready()
    assert not w.btn_consult.isVisible() and not w.btn_del_analysis.isVisible()
    assert "解析も台本もまだ" in w.lbl_files.text() and "「解析」を押してください" in w.prompt_panel.status_text()
    from cinemavibe.logbus import log
    assert any(x.startswith("deleted: ") for x in log.records_text().splitlines())
    # 次の「解析」は一から（音の解析もやり直す）
    calls = []
    real = generator.analyze
    monkeypatch.setattr(generator, "analyze", lambda *a, **k: calls.append(1) or real(*a, **k))
    w.start_analysis()
    _wait(app, lambda: (w._analysis_ready() and not w._analysing()) or errors)
    assert calls and not errors and w.btn_consult.isVisible()
    w.close()


def test_script_vibration_is_half_as_strong_and_only_clear_events(sample, monkeypatch):
    """v1.6.6: 振動の強さは全体に今までの半分。はっきりした出来事だけを台本に入れる。"""
    full = dict(generator.SCRIPT_RULES, intensity_scale=1.0)
    monkeypatch.setattr(generator, "SCRIPT_RULES", full)
    before = generator.generate(MediaSource.open(sample))
    monkeypatch.setattr(generator, "SCRIPT_RULES", dict(full, intensity_scale=0.5))
    now = generator.generate(MediaSource.open(sample))
    a, b = sum(e.intensity for e in before.events), sum(e.intensity for e in now.events)
    assert 0.4 * a <= b <= 0.6 * a  # 全体に半分
    assert max(e.intensity for e in now.events) <= 50
    assert generator.SCRIPT_RULES["intensity_scale"] == 0.5
    rules = generator.script_rules()
    clear = generator.is_clear_event
    assert clear({"kind": "low", "level": 0.9}, rules)                  # 大きな音
    assert not clear({"kind": "low", "level": 0.3}, rules)              # 弱い音
    assert clear({"kind": "peaks", "level": 0.3, "sharp": 0.9}, rules)  # 鋭い衝撃（銃声）
    assert not clear({"kind": "peak", "level": 0.3, "sharp": 0.1}, rules)
    assert clear({"kind": "thunder", "level": 0.2}, rules) and clear({"kind": "approach", "level": 0.2}, rules)
    assert clear({"kind": "low", "level": 0.3, "visual": "flash"}, rules)  # 爆発（光と爆音）
    for k in ("rain", "flicker", "flash", "quiet"):
        assert not clear({"kind": k, "level": 0.9}, rules), k             # 環境・光だけ
    assert not clear({"kind": "sustain", "level": 0.5}, rules)            # ただの環境音
    cond = conditions.parse("雨: 弱く")
    assert clear({"kind": "rain", "level": 0.1}, rules, cond)              # 相談で触れた種類は入れる
    assert not clear({"kind": "rain", "level": 0.1}, rules, conditions.parse("雨: なし"))


def test_no_vibration_while_the_picture_is_still_like_an_opening_title(title_then_action_sample):
    """v1.6.6: 映像が止まっている場面（タイトル・ロゴ）は、大きな音があっても振動させない。映像が動き出したら振動させる。"""
    from cinemavibe.logbus import log

    src = MediaSource.open(title_then_action_sample)
    res = generator.run_analysis(src)
    assert res["video_activity"] and res["video_activity"]["step"] == 0.5
    assert any(s["kind"] == "low" and abs(s["start"] - 3.0) < 0.2 for s in res["scenes"])  # 解析では見つける
    s = generator.generate(src, analysis_result=res)
    assert not [e for e in s.events if e.start < 4.5]          # タイトルの間の大きな音では振動しない
    assert [e for e in s.events if 5.9 <= e.start <= 7.2]       # 映像が動いている所の銃声は振動する
    assert "video=yes" in log.records_text()


def test_scene_weight_uses_picture_and_sound():
    from cinemavibe import video_activity

    rules = generator.script_rules()

    def act(values):
        return video_activity.Activity({"step": 0.5, "motion": values})

    loud = {"kind": "low", "start": 1.0, "end": 1.5, "level": 0.9}
    assert generator.scene_weight(loud, rules, activity=act([0.0] * 10)) == 0.0         # 止まった映像
    assert generator.scene_weight(loud, rules, activity=act([0.008] * 10)) == 0.5       # 静かな映像: 弱める
    assert generator.scene_weight(loud, rules, activity=act([0.03] * 10)) == 1.0        # 動いている映像
    music = {"kind": "sustain", "start": 1.0, "end": 4.0, "level": 0.95}
    assert generator.scene_weight(music, rules, activity=act([0.008] * 10)) == 0.0      # 映像が静かで音だけ続く
    mid = {"kind": "low", "start": 1.0, "end": 1.5, "level": 0.5}
    assert generator.scene_weight(mid, rules, activity=act([0.01] * 10)) == 0.0         # そこそこの音だけ
    assert generator.scene_weight(mid, rules, activity=act([0.01, 0.01, 0.2] + [0.01] * 7)) == 1.0  # 映像の大きな変化と重なる
    thunder = {"kind": "thunder", "start": 1.0, "end": 2.0, "level": 0.2}
    assert generator.scene_weight(thunder, rules, activity=act([0.0] * 10)) == 1.0      # 映像で分かる出来事
    assert generator.scene_weight(loud, rules, activity=None) == 1.0                    # 映像の無いファイルは音だけで判断
    assert generator.scene_weight(loud, rules, cond=conditions.parse("爆発: 弱く"), activity=act([0.0] * 10)) == 1.0
