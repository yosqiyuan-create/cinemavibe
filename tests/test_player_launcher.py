"""bHaptics Player の自動起動（OS の部分は真似をして確かめる。実機の Player は使わない）。"""
import pytest

from cinemavibe import datastore, player_launcher as pl


def test_auto_start_setting_default_on_and_switchable():
    assert pl.auto_start_enabled() is True
    pl.set_auto_start(False)
    assert pl.auto_start_enabled() is False
    assert datastore.load("settings.json")["bhaptics"]["auto_start_player"] is False
    pl.set_auto_start(True)
    assert pl.auto_start_enabled() is True


def test_player_path_setting_is_used(tmp_path):
    exe = tmp_path / "bHaptics Player.exe"
    exe.write_text("")
    d = datastore.load("settings.json")
    d.setdefault("bhaptics", {})["player_path"] = str(exe)
    datastore.save("settings.json", d)
    path, searched = pl.find_player()
    assert path == str(exe) and searched[0] == str(exe)


def test_already_running_does_nothing(monkeypatch):
    launched = []
    monkeypatch.setattr(pl, "status", lambda: pl.PlayerStatus(installed=True, running=True, path="/x"))
    monkeypatch.setattr(pl, "launch", lambda st: launched.append(st) or "")
    assert "既に動いています" in pl.ensure_running()
    assert not launched


def test_not_running_is_launched_and_waited_for(monkeypatch):
    calls = []
    states = iter([False, False, True])
    monkeypatch.setattr(pl, "status", lambda: pl.PlayerStatus(installed=True, running=next(states), path="/x"))
    monkeypatch.setattr(pl, "launch", lambda st: calls.append(st.path) or "起動しました")
    monkeypatch.setattr(pl.time, "sleep", lambda s: None)
    assert "起動しました" in pl.ensure_running(wait_s=5)
    assert calls == ["/x"]


def test_not_installed_gives_full_japanese_explanation(monkeypatch):
    st = pl.PlayerStatus(installed=False, running=False, path="", searched=["/Applications/bHaptics Player*.app"])
    monkeypatch.setattr(pl, "status", lambda: st)
    with pytest.raises(pl.NotInstalled) as ex:
        pl.ensure_running()
    text = str(ex.value)
    for w in ("bHaptics Player が見つかりません", "https://www.bhaptics.com/software/player/", "player_path",
              "起動時に bHaptics Player を自動で起動", "/Applications/bHaptics Player*.app"):
        assert w in text


def test_launch_is_detached_and_never_closed(monkeypatch):
    seen = {}

    class P:
        def __init__(self, args, **kw):
            seen["args"], seen["kw"] = args, kw

    monkeypatch.setattr(pl.subprocess, "Popen", P)
    monkeypatch.setattr(pl.sys, "platform", "darwin")
    pl.launch(pl.PlayerStatus(path="/Applications/bHaptics Player.app"))
    assert seen["args"] == ["open", "-g", "/Applications/bHaptics Player.app"]
    monkeypatch.setattr(pl.sys, "platform", "win32")
    monkeypatch.setattr(pl.subprocess, "DETACHED_PROCESS", 8, raising=False)
    pl.launch(pl.PlayerStatus(path=r"C:\\bHaptics\\bHaptics Player.exe"))
    assert seen["kw"]["creationflags"] & 8


def test_status_text():
    assert pl.status_text(None) == "Player: 確認中…"
    assert pl.status_text(pl.PlayerStatus(installed=True, running=True)) == "Player: 動いています"
    assert pl.status_text(pl.PlayerStatus(installed=True, running=False, path="/x")) == "Player: 動いていません"
    assert pl.status_text(pl.PlayerStatus(installed=False, running=False)) == "Player: 見つかりません"
