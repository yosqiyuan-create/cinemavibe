#!/bin/bash
# bHaptics 公式 Android SDK（tact-android の bhaptics_manager.aar）を android/app/libs/ に取得する。
# SDK はbHaptics 社の配布物なのでリポジトリには含めない（.gitignore 済み）。利用条件は bHaptics の規約に従う。
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p android/app/libs
for br in master main; do
  url="https://github.com/bhaptics/tact-android/raw/$br/libs/bhaptics_manager.aar"
  if curl -fsSL -o android/app/libs/bhaptics_manager.aar "$url"; then
    echo "取得しました: $url"
    exit 0
  fi
done
echo "取得できませんでした。https://github.com/bhaptics/tact-android の libs/ から bhaptics_manager.aar を" >&2
echo "手で android/app/libs/ に置いてください（無くてもビルドはでき、その場合は BLE 直接ルートだけ使えます）。" >&2
exit 1
