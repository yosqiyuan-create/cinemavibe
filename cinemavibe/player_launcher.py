"""bHaptics Player の自動起動と、動いているかの確認。

- シネマバイブを立ち上げた時、Player が動いていなければ起動する（既に動いていれば何もしない）。
- 設定（settings.json の bhaptics.auto_start_player、既定 ON）で切れる。
- シネマバイブを閉じても Player は閉じない（Player の終了は本人の操作に任せる）。起動は切り離して行う。

確かめ方:
  1. OS の普通の方法（優先）: 動いているプログラムの一覧（Mac: pgrep、Windows: tasklist）と置き場所。
     Mac の置き場所は、よくある場所 → Spotlight でアプリの ID（com.bhaptics.player）の順に探す。
     実際の Mac 版 Player（3.7.1）は /Applications/bHapticsPlayer.app（名前に空白なし）、
     中のプログラム名は BhapticsPlayer。
  2. 公式 Python SDK（bhaptics-python）は、OS の方法で分からない時だけ使う。
     Mac 版の SDK は Player が動いていても「未インストール・停止中」と答えることがあるため。
"""
from __future__ import annotations

import asyncio
import glob
import os
import subprocess
import sys
import time
from dataclasses import dataclass, field

from . import datastore
from .logbus import log

MAC_BUNDLE_ID = "com.bhaptics.player"
MAC_APP_GLOBS = ["/Applications/bHapticsPlayer.app", "/Applications/bHaptics Player*.app",
                 "/Applications/bHapticsPlayer*.app", "/Applications/bHaptics*/bHaptics*Player*.app",
                 os.path.expanduser("~/Applications/bHapticsPlayer*.app"),
                 os.path.expanduser("~/Applications/bHaptics Player*.app")]
WIN_EXE_GLOBS = [r"%ProgramFiles%\bHaptics\bHaptics Player\*.exe", r"%ProgramFiles(x86)%\bHaptics\bHaptics Player\*.exe",
                 r"%LOCALAPPDATA%\Programs\bHaptics\*\*.exe", r"%LOCALAPPDATA%\bHaptics\*\*.exe",
                 r"%ProgramFiles%\bHaptics\*\*.exe"]
PROCESS_NAMES = ("bHaptics Player", "BhapticsPlayer", "bHapticsPlayer", "bhaptics-player", "bHaptics_Player")


@dataclass
class PlayerStatus:
    installed: bool | None = None   # None = 分からない
    running: bool | None = None
    path: str = ""
    how: str = ""                   # どの方法で確かめたか
    searched: list[str] = field(default_factory=list)
    evidence: str = ""              # 動いていると判断した根拠（ログ用）


def auto_start_enabled() -> bool:
    return bool(datastore.load("settings.json").get("bhaptics", {}).get("auto_start_player", True))


def set_auto_start(on: bool):
    d = datastore.load("settings.json")
    d.setdefault("bhaptics", {})["auto_start_player"] = bool(on)
    datastore.save("settings.json", d)


def _sdk():
    try:
        import bhaptics_python as b  # noqa: F401
        return b
    except Exception:  # noqa: BLE001
        return None


def _sdk_call(name, *args):
    b = _sdk()
    fn = getattr(b, name, None) if b else None
    if fn is None:
        return None

    async def call():
        # SDK の関数はイベントループの中で呼ぶ必要がある（外で呼ぶと「no running event loop」）
        r = fn(*args)
        if asyncio.isfuture(r) or asyncio.iscoroutine(r):
            r = await asyncio.wait_for(r, 5)
        return r

    return asyncio.run(call())


def _mac_find_by_bundle_id() -> str:
    """Spotlight でアプリの ID から探す（置き場所や名前が違っても見つかる）。"""
    try:
        r = subprocess.run(["mdfind", f"kMDItemCFBundleIdentifier == '{MAC_BUNDLE_ID}'"],
                           capture_output=True, timeout=5)
        for line in r.stdout.decode("utf-8", "replace").splitlines():
            if line.endswith(".app") and os.path.isdir(line):
                return line
    except Exception:  # noqa: BLE001
        pass
    return ""


def _expand(pattern: str) -> list[str]:
    return sorted(glob.glob(os.path.expandvars(pattern)))


def find_player() -> tuple[str, list[str]]:
    """Player の置き場所（見つからなければ ""）と、探した場所の一覧。"""
    custom = str(datastore.load("settings.json").get("bhaptics", {}).get("player_path", "") or "")
    searched = []
    if custom:
        searched.append(custom)
        if os.path.exists(custom):
            return custom, searched
    pats = MAC_APP_GLOBS if sys.platform == "darwin" else WIN_EXE_GLOBS if sys.platform == "win32" else []
    for p in pats:
        searched.append(os.path.expandvars(p))
        for hit in _expand(p):
            if sys.platform == "win32" and "unins" in os.path.basename(hit).lower():
                continue
            return hit, searched
    if sys.platform == "darwin":
        searched.append(f"Spotlight（アプリの ID {MAC_BUNDLE_ID}）")
        hit = _mac_find_by_bundle_id()
        if hit:
            return hit, searched
    return "", searched


_last_evidence = ""


def _running_by_process() -> bool | None:
    global _last_evidence
    _last_evidence = ""
    try:
        if sys.platform == "darwin":
            for n in PROCESS_NAMES:
                # プログラム名の完全一致（-x）で探す。-f（コマンド全体の部分一致）だと、Player のログを開いている
                # 画面や、名前を含むコマンドまで「Player が動いている」と誤って判断してしまう
                r = subprocess.run(["pgrep", "-ilx", n], capture_output=True, timeout=5)
                if r.returncode == 0:
                    _last_evidence = r.stdout.decode("utf-8", "replace").strip().splitlines()[0][:200]
                    return True
            return False
        if sys.platform == "win32":
            r = subprocess.run(["tasklist", "/fo", "csv", "/nh"], capture_output=True, timeout=10,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            out = r.stdout.decode("utf-8", "replace").lower()
            return any(n.lower().replace(" ", "") in out.replace(" ", "") for n in PROCESS_NAMES)
    except Exception:  # noqa: BLE001
        return None
    return None


def status() -> PlayerStatus:
    st = PlayerStatus()
    # OS の方法を優先（Mac 版の SDK は動いている Player を「停止中」と答えることがある）
    st.running = _running_by_process()
    st.how, st.evidence = "動いているプログラムの一覧", _last_evidence
    st.path, st.searched = find_player()
    if st.path:
        st.installed = True
    if st.running is None or not st.path:
        try:
            if st.running is None:
                r = _sdk_call("is_bhaptics_player_running")
                if r is not None:
                    st.running, st.how = bool(r), "公式 SDK"
            if not st.path and _sdk_call("is_bhaptics_player_installed"):
                st.installed = True
        except Exception as ex:  # noqa: BLE001
            log.warn("Player", f"公式 SDK での確認に失敗しました: {ex}")
    if st.installed is None and sys.platform in ("darwin", "win32"):
        st.installed = bool(st.running)
    return st


def launch(st: PlayerStatus) -> str:
    """Player を起動する（切り離して起動するので、シネマバイブを閉じても Player は動き続ける）。"""
    if st.path:
        if sys.platform == "darwin":
            log.cmd(["open", "-g", st.path])
            subprocess.Popen(["open", "-g", st.path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        elif sys.platform == "win32":
            log.cmd([st.path])
            flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            subprocess.Popen([st.path], cwd=os.path.dirname(st.path), creationflags=flags, close_fds=True)
        else:
            log.cmd([st.path])
            subprocess.Popen([st.path], start_new_session=True)
        return f"起動しました: {st.path}"
    r = _sdk_call("run_bhaptics_player", True)
    return f"公式 SDK で起動を頼みました（結果: {r}）"


class NotInstalled(RuntimeError):
    pass


def can_auto_start() -> bool:
    """自動起動を試せる OS か（Player は Mac / Windows 用）。"""
    return sys.platform in ("darwin", "win32")


def ensure_running(wait_s: float = 8.0, cancelled=lambda: False) -> str:
    """動いていなければ起動して、動き出すまで少し待つ。戻り値は画面・ログ用の説明。"""
    st = status()
    if st.running:
        return f"bHaptics Player は既に動いています（何もしません。確認: {st.how}{'・' + st.evidence if st.evidence else ''}）"
    if not st.installed and not st.path:
        raise NotInstalled(not_installed_text(st))
    msg = launch(st)
    log.info("Player", msg)
    t0 = time.monotonic()
    while time.monotonic() - t0 < wait_s and not cancelled():
        time.sleep(0.5)
        if status().running:
            return f"bHaptics Player を起動しました（{time.monotonic() - t0:.0f} 秒）"
    return "bHaptics Player の起動を頼みましたが、まだ動いているのを確かめられません（起動に時間がかかっている可能性があります）"


def status_text(st: PlayerStatus | None) -> str:
    """画面の状態表示用の短い文。"""
    if st is None:
        return "Player: 確認中…"
    if st.running:
        return "Player: 動いています"
    if st.running is None:
        return "Player: 確認できません"
    if not st.installed and not st.path:
        return "Player: 見つかりません"
    return "Player: 動いていません"


def not_installed_text(st: PlayerStatus) -> str:
    where = "\n".join(f"  ・{p}" for p in st.searched) or "  （この OS では自動で探せません）"
    os_name = "Mac" if sys.platform == "darwin" else "Windows" if sys.platform == "win32" else sys.platform
    return (f"bHaptics Player が見つかりません（{os_name}）。\n\n"
            "足りないもの: bHaptics Player（公式・無料）。シネマバイブはこれを通してスーツに振動を送ります。\n\n"
            "対処:\n"
            "  1. bHaptics の公式サイト（https://www.bhaptics.com/software/player/）から bHaptics Player を入れてください。\n"
            "  2. 別の場所に入れた場合は、データフォルダの settings.json の bhaptics.player_path に、その場所を書いてください。\n"
            "  3. 自動起動が要らない場合は、「振動スーツ」タブの「起動時に bHaptics Player を自動で起動」を外してください。\n\n"
            f"探した場所:\n{where}\n\n"
            f"公式 SDK での確認: {'使えません（bhaptics-python が入っていません）' if _sdk() is None else '使いました'}")
