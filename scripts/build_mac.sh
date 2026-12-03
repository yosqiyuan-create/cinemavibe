#!/bin/bash
# Mac 用: アプリを作ってデスクトップに置く（macOS 13 以上）
#   ターミナルで:  bash scripts/build_mac.sh
# 1) 公式 Swift SDK の橋渡し（CinemaVibeBridge）を作る … Xcode（またはコマンドラインツール）が必要
# 2) テスト → 3) .app を作る → 4) デスクトップに置く
set -euo pipefail
cd "$(dirname "$0")/.."
PY=${PYTHON:-python3}

if command -v swift >/dev/null 2>&1; then
  echo "== 公式 Swift SDK の橋渡しを作っています =="
  (cd mac-bridge && swift build -c release) || {
    echo "注意: 橋渡しの組み立てに失敗しました。公式 Python SDK / BLE 直接ルートだけでアプリを作ります。" >&2; }
else
  echo "注意: swift が見つかりません（xcode-select --install で入ります）。橋渡し無しで作ります。" >&2
fi

$PY -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements-dev.txt
python -m pytest -q tests
pyinstaller --noconfirm cinemavibe.spec
rm -rf "$HOME/Desktop/CinemaVibe.app"
cp -R dist/CinemaVibe.app "$HOME/Desktop/"
# ダウンロード扱いの印を外す（自分でビルドしたアプリなので）
xattr -dr com.apple.quarantine "$HOME/Desktop/CinemaVibe.app" 2>/dev/null || true
echo ""
echo "完了: デスクトップに CinemaVibe.app（シネマバイブ）を置きました。"
