"""再生時の自動全画面・集中モード連動（macOS の「ショートカット」は真似をして確かめる）。"""
import subprocess

import pytest

from cinemavibe import datastore, focus_mode as fm


def test_settings_default_on_and_switchable():
    assert fm.auto_fullscreen_enabled() is True and fm.focus_enabled() is True
    fm.set_auto_fullscreen(False)
    fm.set_focus_enabled(False)
    d = datastore.load("settings.json")
    assert d["playback"]["auto_fullscreen"] is False and d["focus"]["enabled"] is False
    assert fm.shortcut_names() == ("シネマバイブ 集中オン", "シネマバイブ 集中オフ")


def test_missing_shortcuts_and_guide(monkeypatch):
    out = "メモを作る\nシネマバイブ 集中オン\n".encode()
    monkeypatch.setattr(fm.subprocess, "run", lambda args, **k: subprocess.CompletedProcess(args, 0, out, b""))
    assert fm.missing() == ["シネマバイブ 集中オフ", "シネマバイブ 集中の状態"]
    g = fm.guide_text(fm.missing())
    for w in ("「ショートカット」アプリ", "集中モードを設定", "おやすみモード", "シネマバイブ 集中オン", "シネマバイブ 集中オフ",
              "シネマバイブ 集中の状態", "現在の集中モードを取得", "入れも切りもしません",
              "まだ見つからないショートカット", "確かめ直す"):
        assert w in g


def test_run_failure_is_explained_in_japanese(monkeypatch):
    monkeypatch.setattr(fm.subprocess, "run",
                        lambda args, **k: subprocess.CompletedProcess(args, 1, b"", b"Couldn't find shortcut"))
    with pytest.raises(fm.ShortcutError) as ex:
        fm.focus_on()
    assert "シネマバイブ 集中オン" in str(ex.value) and "Couldn't find shortcut" in str(ex.value)

    def nofile(*a, **k):
        raise FileNotFoundError("shortcuts")
    monkeypatch.setattr(fm.subprocess, "run", nofile)
    with pytest.raises(fm.ShortcutError) as ex:
        fm.missing()
    assert "macOS 12" in str(ex.value)


def test_is_active_reads_the_state_shortcut_output(monkeypatch):
    """「集中の状態」ショートカットの出力が空でなければ、集中モードが入っている。"""
    def fake(text, rc=0):
        def run(args, **k):
            assert args[:3] == ["shortcuts", "run", "シネマバイブ 集中の状態"] and "--output-path" in args
            path = args[args.index("--output-path") + 1]
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
            return subprocess.CompletedProcess(args, rc, b"", b"" if rc == 0 else b"Couldn't find shortcut")
        return run

    monkeypatch.setattr(fm.subprocess, "run", fake("おやすみモード\n"))
    assert fm.is_active() is True
    monkeypatch.setattr(fm.subprocess, "run", fake(""))
    assert fm.is_active() is False
    monkeypatch.setattr(fm.subprocess, "run", fake("", rc=1))
    with pytest.raises(fm.ShortcutError) as ex:
        fm.is_active()
    assert "シネマバイブ 集中の状態" in str(ex.value)
