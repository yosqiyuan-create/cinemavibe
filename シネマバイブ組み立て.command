#!/bin/bash
# シネマバイブ by Urushihara - double-click builder for Mac.
# Double-click this file in Finder: Terminal opens and builds CinemaVibe.app
# onto the Desktop using scripts/build_mac.sh (unchanged).
# The window never closes by itself: it waits for Enter at the end,
# so the full error text can be copied when something goes wrong.

APP_LABEL="シネマバイブ by Urushihara"

wait_and_exit() {
  echo ""
  echo "------------------------------------------------------------"
  read -r -p "Enter を押すと閉じます" _ || true
  exit "${1:-0}"
}

fail() {
  echo ""
  echo "============================================================"
  echo "【組み立てに失敗しました】"
  echo "$1"
  echo ""
  echo "上の画面の文字を全部コピーして、Muse に渡してください。"
  echo "（⌘A で全部選んで ⌘C でコピーできます）"
  if [ -n "${LOG:-}" ] && [ -f "$LOG" ]; then
    echo "同じ内容をファイルにも残しました: $LOG"
  fi
  echo "============================================================"
  wait_and_exit 1
}

clear 2>/dev/null || true
echo "============================================================"
echo " $APP_LABEL の組み立て"
echo "============================================================"
echo ""

# 1) Move to the folder this file is in (the unzipped cinemavibe folder)
HERE="$(cd "$(dirname "$0")" 2>/dev/null && pwd)" || HERE=""
if [ -z "$HERE" ] || ! cd "$HERE"; then
  fail "このファイルが置かれているフォルダに移動できませんでした: $(dirname "$0")"
fi
echo "フォルダ: $HERE"

if [ ! -f "scripts/build_mac.sh" ]; then
  fail "scripts/build_mac.sh が見つかりません。
zip を解凍した cinemavibe フォルダの中（README.md と同じ場所）に、このファイルを置いたままダブルクリックしてください。"
fi

if [ "$(uname)" != "Darwin" ]; then
  fail "このファイルは Mac 専用です。"
fi

# 2) Python 3.10 or newer?
#    A double-clicked .command does not read ~/.zprofile, so Homebrew and
#    python.org locations are checked directly as well as the normal PATH.
echo ""
echo "== Python 3.10 以上を探しています =="
is_ok_python() {
  "$1" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' >/dev/null 2>&1
}
CANDIDATES=()
for c in python3.14 python3.13 python3.12 python3.11 python3.10 python3; do
  p="$(command -v "$c" 2>/dev/null || true)"
  [ -n "$p" ] && CANDIDATES+=("$p")
done
for d in /opt/homebrew/bin /usr/local/bin /Library/Frameworks/Python.framework/Versions/Current/bin; do
  for c in python3.14 python3.13 python3.12 python3.11 python3.10 python3; do
    [ -x "$d/$c" ] && CANDIDATES+=("$d/$c")
  done
done
for d in /Library/Frameworks/Python.framework/Versions/3.*/bin; do
  [ -x "$d/python3" ] && CANDIDATES+=("$d/python3")
done
# /usr/bin/python3 shows an install pop-up when the Command Line Tools are
# missing, so only try it when they are installed.
if xcode-select -p >/dev/null 2>&1 && [ -x /usr/bin/python3 ]; then
  CANDIDATES+=(/usr/bin/python3)
fi

PY=""
for c in "${CANDIDATES[@]}"; do
  if is_ok_python "$c"; then PY="$c"; break; fi
done

if [ -z "$PY" ]; then
  echo ""
  echo "============================================================"
  echo "【Python 3.10 以上が見つかりませんでした】"
  echo ""
  echo "シネマバイブの組み立てには Python 3.10 以上（無料）が必要です。"
  echo "次のページから「macOS 64-bit universal2 installer」を入れてください:"
  echo "  https://www.python.org/downloads/macos/"
  echo ""
  echo "入れ終わったら、もう一度このファイルをダブルクリックしてください。"
  echo "============================================================"
  wait_and_exit 1
fi
echo "使う Python: $PY（$("$PY" --version 2>&1)）"

# Command Line Tools: needed for the official Swift SDK bridge.
# build_mac.sh still builds without it (without the bridge), so only inform.
if ! xcode-select -p >/dev/null 2>&1; then
  echo ""
  echo "注意: Xcode コマンドラインツールが入っていません。"
  echo "  公式 Swift SDK の橋渡し（CinemaVibeBridge）無しで組み立てを続けます。"
  echo "  橋渡しも作るには、ターミナルで  xcode-select --install  を実行して入れてから、"
  echo "  もう一度このファイルをダブルクリックしてください。"
fi

# 3) Run the existing build script as it is (output also saved to a log)
LOG="$HERE/組み立てログ.txt"
echo ""
echo "== 組み立てを始めます（初回は部品のダウンロードで数分〜十数分かかります） =="
echo "   記録: $LOG"
echo ""
set -o pipefail
PYTHON="$PY" bash scripts/build_mac.sh 2>&1 | tee "$LOG"
STATUS=$?
set +o pipefail

if [ "$STATUS" -ne 0 ]; then
  fail "scripts/build_mac.sh が途中で止まりました（終了コード: $STATUS）。"
fi

# 4) Success
APP="$HOME/Desktop/CinemaVibe.app"
if [ ! -d "$APP" ]; then
  fail "組み立ては終わりましたが、デスクトップに CinemaVibe.app が見つかりません: $APP"
fi

echo ""
echo "============================================================"
echo "【完成しました】"
echo ""
echo "デスクトップに CinemaVibe.app（$APP_LABEL）ができました。"
echo ""
echo "開き方:"
echo "  1. デスクトップの CinemaVibe.app をダブルクリックします。"
echo "  2. 初回「Bluetooth の使用を許可しますか？」と出たら「許可」を押します。"
echo "  3. 開けないと言われた時は、アプリを右クリック（または control キーを押しながらクリック）→「開く」。"
echo "============================================================"
open -R "$APP" 2>/dev/null || true
wait_and_exit 0
