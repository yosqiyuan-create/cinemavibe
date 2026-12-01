#!/bin/bash
# Mac 用: アプリを作ってデスクトップに置く
#   ターミナルで:  bash scripts/build_mac.sh
set -euo pipefail
cd "$(dirname "$0")/.."
PY=${PYTHON:-python3}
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
echo "完了: デスクトップに CinemaVibe.app を置きました。"
