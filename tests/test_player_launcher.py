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


def test_mac_finds_the_real_player_name(tmp_path, monkeypatch):
    """実際の Mac 版 Player は /Applications/bHapticsPlayer.app（名前に空白なし）。"""
    assert "/Applications/bHapticsPlayer.app" in pl.MAC_APP_GLOBS
    app = tmp_path / "bHapticsPlayer.app"
    app.mkdir()
    monkeypatch.setattr(pl.sys, "platform", "darwin")
    monkeypatch.setattr(pl, "MAC_APP_GLOBS", [str(tmp_path / "bHaptics Player*.app"), str(tmp_path / "bHapticsPlayer.app")])
    assert pl.find_player()[0] == str(app)


def test_mac_falls_back_to_bundle_id(tmp_path, monkeypatch):
    app = tmp_path / "どこか別の名前.app"
    app.mkdir()

    class R:
        stdout = (str(app) + "\n").encode()

    seen = []
    monkeypatch.setattr(pl.sys, "platform", "darwin")
    monkeypatch.setattr(pl, "MAC_APP_GLOBS", [str(tmp_path / "無い*.app")])
    monkeypatch.setattr(pl.subprocess, "run", lambda args, **kw: seen.append(args) or R())
    path, searched = pl.find_player()
    assert path == str(app) and "com.bhaptics.player" in seen[0][1] and "Spotlight" in searched[-1]


def test_os_check_wins_over_the_sdk(monkeypatch):
    """Mac 版の SDK は動いている Player を「停止中・未インストール」と答えることがある → OS の確認を信じる。"""
    monkeypatch.setattr(pl, "_running_by_process", lambda: True)
    monkeypatch.setattr(pl, "find_player", lambda: ("/Applications/bHapticsPlayer.app", []))
    sdk = []
    monkeypatch.setattr(pl, "_sdk_call", lambda n, *a: sdk.append(n) or False)
    st = pl.status()
    assert st.running and st.installed and st.path == "/Applications/bHapticsPlayer.app"
    assert not sdk  # OS で分かった時は SDK に聞かない


def test_sdk_is_called_inside_an_event_loop(monkeypatch):
    import asyncio
    import types

    def fake():
        fut = asyncio.get_running_loop().create_future()  # ループの外だと「no running event loop」
        fut.set_result(True)
        return fut

    monkeypatch.setattr(pl, "_sdk", lambda: types.SimpleNamespace(is_bhaptics_player_running=fake))
    assert pl._sdk_call("is_bhaptics_player_running") is True


def test_mac_process_check_uses_exact_names(monkeypatch):
    """名前を含むだけの別のプロセス（ログを開いた画面など）を Player と間違えない。"""
    seen = []

    class R:
        returncode = 1
        stdout = b""

    monkeypatch.setattr(pl.sys, "platform", "darwin")
    monkeypatch.setattr(pl.subprocess, "run", lambda args, **kw: seen.append(args) or R())
    assert pl._running_by_process() is False
    assert "BhapticsPlayer" in pl.PROCESS_NAMES
    assert all(a[0] == "pgrep" and "x" in a[1] and "f" not in a[1] for a in seen)
