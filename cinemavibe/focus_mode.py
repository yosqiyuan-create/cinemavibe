"""再生中の自動全画面と、Mac の集中モード（おやすみモード）の連動。

- 集中モードは、アプリから直接切り替える公式の方法が無いため、macOS の「ショートカット」アプリに
  本人が作った 2 つのショートカット（入れる・切る）を、標準のコマンド `shortcuts run` で呼んで切り替える。
- ショートカットが登録されていない間は、作り方の案内を出すだけ（勝手には何もしない）。
- 設定は settings.json の "playback"（auto_fullscreen）と "focus"（enabled・ショートカット名・案内を出したか）。
"""
from __future__ import annotations

import subprocess
import sys

from . import datastore

ON_NAME = "シネマバイブ 集中オン"
OFF_NAME = "シネマバイブ 集中オフ"


# ---------------------------------------------------------------- 設定
def _settings() -> dict:
    return datastore.load("settings.json")


def _set(section: str, key: str, value):
    d = _settings()
    d.setdefault(section, {})[key] = value
    datastore.save("settings.json", d)


def auto_fullscreen_enabled() -> bool:
    return bool(_settings().get("playback", {}).get("auto_fullscreen", True))


def set_auto_fullscreen(on: bool):
    _set("playback", "auto_fullscreen", bool(on))


def focus_enabled() -> bool:
    return bool(_settings().get("focus", {}).get("enabled", True))


def set_focus_enabled(on: bool):
    _set("focus", "enabled", bool(on))


def shortcut_names() -> tuple[str, str]:
    f = _settings().get("focus", {})
    return str(f.get("on_shortcut") or ON_NAME), str(f.get("off_shortcut") or OFF_NAME)


def guide_shown() -> bool:
    return bool(_settings().get("focus", {}).get("guide_shown", False))


def set_guide_shown(on: bool = True):
    _set("focus", "guide_shown", bool(on))


# ---------------------------------------------------------------- ショートカット
def supported() -> bool:
    """集中モード連動ができる OS か（macOS 12 以降の「ショートカット」が要る）。"""
    return sys.platform == "darwin"


class ShortcutError(RuntimeError):
    pass


def _cli(args: list[str], timeout: float) -> subprocess.CompletedProcess:
    from .logbus import log

    log.cmd(["shortcuts", *args])
    try:
        r = subprocess.run(["shortcuts", *args], capture_output=True, timeout=timeout)
        log.output(r.stdout + r.stderr, r.returncode)
        return r
    except FileNotFoundError as ex:
        raise ShortcutError(
            "macOS の「ショートカット」のコマンド（shortcuts）が見つかりません。\n"
            "集中モードの連動には macOS 12（Monterey）以降が必要です。\n"
            "要らない場合は「映像・音声・字幕」タブの「再生中は集中モード（おやすみモード）を入れる」を外してください。") from ex
    except subprocess.TimeoutExpired as ex:
        raise ShortcutError(f"ショートカットのコマンドが {timeout:.0f} 秒以内に終わりませんでした: shortcuts {' '.join(args)}") from ex


def installed() -> set[str]:
    """登録されているショートカットの名前。"""
    r = _cli(["list"], 15)
    if r.returncode != 0:
        raise ShortcutError("ショートカットの一覧を取れませんでした。\n"
                            f"返事: {r.stderr.decode('utf-8', 'replace').strip() or r.returncode}")
    return {ln.strip() for ln in r.stdout.decode("utf-8", "replace").splitlines() if ln.strip()}


def missing() -> list[str]:
    """足りないショートカットの名前（全部あれば空）。"""
    have = installed()
    return [n for n in shortcut_names() if n not in have]


def run(name: str):
    r = _cli(["run", name], 30)
    if r.returncode != 0:
        raise ShortcutError(
            f"ショートカット「{name}」を実行できませんでした。\n"
            f"返事: {r.stderr.decode('utf-8', 'replace').strip() or f'終了コード {r.returncode}'}\n\n"
            "・「ショートカット」アプリで、そのショートカットを一度手で実行して動くか確かめてください（初回は許可を求められることがあります）。\n"
            "・名前が一字でも違うと見つかりません。「集中モードの準備…」の案内の名前と同じにしてください。\n"
            "・要らない場合は「映像・音声・字幕」タブの「再生中は集中モード（おやすみモード）を入れる」を外してください。")


def focus_on():
    run(shortcut_names()[0])


def focus_off():
    run(shortcut_names()[1])


def guide_text(miss: list[str] | None = None) -> str:
    on, off = shortcut_names()
    head = ("再生中に通知が映画の上に出ないよう、シネマバイブは再生を始めた時に Mac の集中モード（おやすみモード）を入れ、"
            "再生を終えた時に切ります。\n"
            "アプリから集中モードを直接切り替える公式の方法が無いため、macOS の「ショートカット」アプリに"
            "次の 2 つのショートカットを作ってもらい、それを呼び出します（最初の 1 回だけの準備です）。\n")
    if miss:
        head += "\nまだ見つからないショートカット: " + "、".join(f"「{n}」" for n in miss) + "\n"
    return head + f"""
■ 1 つ目: 集中モードを入れる
  1. 「ショートカット」アプリを開く（Launchpad または「アプリケーション」フォルダの「ショートカット」）。
  2. 上の「＋」を押して、新しいショートカットを作る。
  3. 右側の検索欄に「集中モード」と入れ、「集中モードを設定」（英語表示では Set Focus）を左へドラッグして追加する。
  4. 追加した行を「おやすみモード を オン にする」にし、「オフにするまで」を選ぶ
     （初期値が「オフにする」の場合は、その言葉を押して「オン」に変えます）。
  5. 一番上のショートカットの名前を、次の通り一字も違えずに付ける:
       {on}
  6. 一度、上の ▶ を押して実行し、メニューバーに月のマークが出る（おやすみモードが入る）ことを確かめる。

■ 2 つ目: 集中モードを切る
  1. もう一度「＋」で新しいショートカットを作る。
  2. 同じように「集中モードを設定」を追加し、「おやすみモード を オフ にする」にする。
  3. 名前を次の通りに付ける:
       {off}
  4. ▶ で実行し、月のマークが消えることを確かめる。

■ 作った後
  ・この窓の「確かめ直す」を押すと、見つかったかどうかを確かめます。
  ・初めて呼び出す時に、macOS が「シネマバイブ（またはターミナル・Python）がショートカットを実行しようとしています」と
    許可を求めることがあります。許可してください。
  ・名前を変えたい時は、データフォルダの settings.json の "focus" に "on_shortcut" / "off_shortcut" で書けます。
  ・集中モード連動が要らない時は、「映像・音声・字幕」タブの「再生中は集中モード（おやすみモード）を入れる」を外してください。

■ 知っておくこと
  ・再生を終えると「切る」ショートカットを実行するので、再生の前から自分でおやすみモードを入れていた場合も切れます。
  ・一時停止では切りません（全画面もそのまま）。終わるのは、映画の最後まで行った時・「■ 終了」を押した時・
    別の映画を開いた時・シネマバイブを閉じた時です。
"""
