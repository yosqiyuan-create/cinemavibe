"""相談記録の窓（貼り付けた文章 → 台本の条件）と、メイン画面の中の「プロンプト」の場所（全文・コピー・エラーの全文）。"""
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets")

from cinemavibe import conditions, datastore, generator, records  # noqa: E402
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
    assert boom0 > 0 and gun0 > 0 and rain0 > 0
    s = _gen_with(sample, "爆発: なし\n銃声: もっと強く\n長く続く音: 弱く")
    assert _sum(s, 2.9, 3.4) == 0                       # 爆発は消えた
    assert _sum(s, 5.9, 7.2) > gun0                     # 銃声は強くなった
    assert 0 < _sum(s, 10, 18) < rain0                  # 長く続く音（この見本の雨の音）は弱くなった


def test_rain_condition_works_on_rain_found_in_the_picture(vision_sample):
    base = _gen_with(vision_sample, None)
    rain0 = _sum(base, 12, 18)
    assert rain0 > 0
    s = _gen_with(vision_sample, "雨: 弱く")
    assert 0 < _sum(s, 12, 18) < rain0


def test_pasted_text_turns_on_detect_only_vibration(vision_sample):
    s = _gen_with(vision_sample, None)
    assert not [e for e in s.events if e.pattern == "candle_flicker"]
    s = _gen_with(vision_sample, "ろうそく: 振動させる")
    assert [e for e in s.events if e.pattern == "candle_flicker"]


# ---------------------------------------------------------------- 相談記録の窓
def test_consult_dialog_is_only_name_paste_and_record(app):
    from PySide6.QtWidgets import QCheckBox, QComboBox, QLabel, QLineEdit, QPlainTextEdit, QPushButton

    from cinemavibe.ui.dialogs import ConsultDialog

    d = ConsultDialog(None, "エイリアン", "")
    assert [x.text() for x in d.findChildren(QLabel)] == ["エイリアン"]  # 説明文もジャンルも無い
    for w in ("patterns.json", "detect_only", "Muse", "パターン集"):
        assert w not in d.text.placeholderText()
    assert len(d.findChildren(QPlainTextEdit)) == 1 and not d.findChildren(QComboBox)
    assert [b.text() for b in d.findChildren(QPushButton)] == ["記録"]
    assert not d.findChildren(QCheckBox) and not d.findChildren(QLineEdit)
    assert not d.btn_record.isEnabled()  # 何も貼っていない時は記録できない
    d.text.setPlainText("爆発はもっと強くしたいです")
    assert d.btn_record.isEnabled() and d.value() == "爆発はもっと強くしたいです"


def test_record_from_main_window_saves_and_reports(app, sample, monkeypatch):
    from cinemavibe.ui import dialogs, main_window

    def fake_exec(self):
        assert self.text.toPlainText() == ""  # 初めての映画は空
        self.text.setPlainText("爆発の場面は振動なしで、雨は弱くしましょう。")
        return 1

    monkeypatch.setattr(dialogs.ConsultDialog, "exec", fake_exec)
    w = main_window.MainWindow()
    w.load_movie(sample)
    _wait(app, lambda: w.source is not None and w.probe is not None)
    w.btn_consult.click()
    c = records.find_consultation(w.cid, w.source.file_name)
    assert c["conditions"] == "爆発の場面は振動なしで、雨は弱くしましょう。"
    msg = w.statusBar().currentMessage()
    assert "爆発・低音: なし" in msg and "雨: 弱く" in msg  # 普通の文章からも言葉を読む
    # もう一度開くと、前に貼った文章が入っている（直して記録し直せる）
    seen = []
    monkeypatch.setattr(dialogs.ConsultDialog, "exec", lambda self: seen.append(self.text.toPlainText()) or 0)
    w.btn_consult.click()
    assert seen == ["爆発の場面は振動なしで、雨は弱くしましょう。"]
    w.close()


def test_make_script_only_when_needed(app, sample, monkeypatch):
    """作り直しのボタンは無い: 「台本を作る」は台本が無い時と、台本の後に相談記録を付けた時だけ押せる。"""
    import time

    from cinemavibe.ui import dialogs, main_window

    errors = []
    monkeypatch.setattr(main_window, "show_error", lambda *a, **k: errors.append(a))
    w = main_window.MainWindow()
    assert not w.btn_analyze.isEnabled()  # 映画を開く前
    w.load_movie(sample)
    _wait(app, lambda: w.source is not None and w.probe is not None)
    assert w.btn_analyze.isEnabled() and "「台本を作る」を押してください" in w.prompt_panel.status_text()
    w.start_analysis()
    assert w.prompt_panel.status_kind == "busy" and "台本を作っています" in w.prompt_panel.status_text()
    _wait(app, lambda: w.script is not None or errors)
    assert not errors
    assert w.prompt_panel.status_kind == "done" and w.prompt_panel.status_text().startswith("終了")
    assert not w.btn_analyze.isEnabled() and "再生できます" in w.lbl_files.text()
    time.sleep(1.1)  # 相談記録の時刻（秒まで）が台本より後になるように
    monkeypatch.setattr(dialogs.ConsultDialog, "exec", lambda self: self.text.setPlainText("雷: なし") or 1)
    w.btn_consult.click()
    assert w.btn_analyze.isEnabled()  # 条件を反映するために、もう一度だけ作れる
    w.close()


# ---------------------------------------------------------------- メイン画面
def test_main_screen_has_only_the_simple_flow(app, sample):
    from PySide6.QtWidgets import QCheckBox, QPushButton, QSlider, QTabWidget

    from cinemavibe.ui import main_window

    w = main_window.MainWindow()
    w.show()
    buttons = {b.text() for b in w.findChildren(QPushButton) if b.isVisibleTo(w)}
    for gone in ("下見（解析のみ）", "台本の手直し…", "台本を作り直す", "−0.1秒", "+0.1秒", "0に戻す",
                 "外部プレーヤーと合わせる…", "SDK の設定…", "鑑賞後の感想・修正…"):
        assert gone not in buttons, gone
    for kept in ("映画を開く…", "相談記録を付ける…", "条件をパターン集へ…", "台本を作る", "▶ 再生", "■ 終了",
                 "全コピー", "接続", "テスト振動"):
        assert kept in buttons, kept
    assert not w.findChildren(QTabWidget)  # タブ（強さ・鑑賞後・データ など）は無い
    assert {c.text() for c in w.findChildren(QCheckBox)} == {"振動あり"}  # 「映像も解析する」なども無い
    assert len(w.findChildren(QSlider)) == 2  # 再生位置と音量だけ（強さのスライダーは無い）
    assert not hasattr(w, "vest") and not hasattr(w, "cmb_preset") and not hasattr(w, "cmb_sender")
    # 音声・字幕・2D/3D はメイン画面にあり、映画を開くとすぐ選べる
    assert w.media_row.isVisible() and not w.cmb_audio.isEnabled()
    assert [w.cmb_3d.itemText(i) for i in range(w.cmb_3d.count())] == ["2D", "3D"]
    w.load_movie(sample)
    _wait(app, lambda: w.source is not None and w.probe is not None)
    assert w.cmb_audio.isEnabled() and w.cmb_sub.isEnabled() and w.cmb_3d.isEnabled()
    assert w.cmb_audio.count() >= 1 and w.cmb_sub.itemText(0) == "字幕なし"
    assert w.cmb_3d.currentText() == "2D"
    w.cmb_3d.setCurrentIndex(1)
    w._stereo_chosen()
    assert records.movie_prefs(w.cid)["stereo"][0] in ("sbs", "tab")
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
    assert [b.text() for b in p.findChildren(QPushButton) if b.isVisibleTo(p)] == ["プロンプトをコピー", "全コピー"]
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
    text = p.last_block()
    assert "条件を決めてください" not in p.full_text()  # プロンプトは欄に出さない（「プロンプトをコピー」でコピー）
    QGuiApplication.clipboard().setText("")
    p.btn_prompt.click()
    assert QGuiApplication.clipboard().text() == text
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

    monkeypatch.setattr(generator, "generate", boom)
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
    w.btn_consult.click()
    w.start_analysis()
    assert notices == ["先に映画を開いてください"] * 2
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
