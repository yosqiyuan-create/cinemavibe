"""データフォルダ（アプリ本体の外に置く、人が読んで直せる JSON）。

既定の場所: ホーム/CinemaVibe/data （環境変数 CINEMAVIBE_DATA で変更可）
  layout.json         モーター配置データ
  patterns.json       シーンパターン集
  presets.json        ジャンル別プリセット
  consultations.json  相談記録（Muse との相談の結果）
  preferences.json    好み記録（スライダー・ズレ・表示設定・鑑賞後の修正）
  decisions.json      判断記録（場面判定と当たり/外れ）
  settings.json       接続設定（bHaptics の appId/apiKey など。リポジトリには入れない）
  library/            台本ライブラリ
  logs/               ログ

初回起動時、無いファイルだけ初期値（default_data）をコピーします。既にあるファイルは上書きしません。
変換・再生のたびに読み直すので、アプリを再起動しなくても編集が反映されます。
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import threading
from pathlib import Path

from .logbus import log

DEFAULT_DIR = Path(__file__).with_name("default_data")
SEED_FILES = ("layout.json", "patterns.json", "presets.json")
EMPTY_FILES = {
    "consultations.json": {"format": "cinemavibe-consultations", "version": 1, "records": []},
    "preferences.json": {"format": "cinemavibe-preferences", "version": 1, "movies": {}, "slider_log": [], "feedback": [], "pattern_adjust": {}},
    "decisions.json": {"format": "cinemavibe-decisions", "version": 1, "movies": {}},
    "settings.json": {"format": "cinemavibe-settings", "version": 1,
                      "bhaptics": {"app_id": "", "api_key": "", "note": "developer.bhaptics.com で作成した値を入れてください（空でも動く場合があります）"},
                      "routes": {}},
}
_lock = threading.Lock()


class DataFileError(Exception):
    """データファイルが壊れている・読めない（どのファイルの何行目かを含む）。"""


def data_dir() -> Path:
    env = os.environ.get("CINEMAVIBE_DATA")
    base = Path(env) if env else Path.home() / "CinemaVibe" / "data"
    return base


def ensure_data_dir() -> Path:
    d = data_dir()
    d.mkdir(parents=True, exist_ok=True)
    (d / "library").mkdir(exist_ok=True)
    (d / "logs").mkdir(exist_ok=True)
    for name in SEED_FILES:
        if not (d / name).exists():
            shutil.copyfile(DEFAULT_DIR / name, d / name)
            log.info("データ", f"初期データを作成: {d / name}")
    for name, content in EMPTY_FILES.items():
        if not (d / name).exists():
            save_json(d / name, content)
    return d


def load_json(path: Path, expect_format: str | None = None, max_version: int | None = None) -> dict:
    try:
        text = Path(path).read_text(encoding="utf-8-sig")
    except OSError as ex:
        raise DataFileError(f"データファイルを読めません: {path}\n{type(ex).__name__}: {ex}") from ex
    try:
        d = json.loads(text)
    except json.JSONDecodeError as ex:
        lines = text.splitlines()
        near = lines[ex.lineno - 1] if 0 < ex.lineno <= len(lines) else ""
        raise DataFileError(
            f"データファイルの書き方に誤りがあります: {path}\n"
            f"{ex.lineno} 行目 {ex.colno} 文字目: {ex.msg}\n"
            f"その行: {near}") from ex
    if expect_format and d.get("format") != expect_format:
        raise DataFileError(f"{path} は {expect_format} 形式ではありません（format={d.get('format')!r}）")
    if max_version is not None and int(d.get("version", 0)) > max_version:
        raise DataFileError(f"{path} の形式バージョン {d.get('version')} はこのアプリより新しく、読めません（対応: {max_version} まで）")
    return d


def save_json(path: Path, data: dict, compact: bool = False):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with _lock:
        with open(tmp, "w", encoding="utf-8") as f:
            if compact:
                json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
            else:
                json.dump(data, f, ensure_ascii=False, indent=1)
        tmp.replace(path)


def path(name: str) -> Path:
    return data_dir() / name


def load(name: str) -> dict:
    """データファイルを毎回読み直す（無ければ初期値を作る）。"""
    p = path(name)
    if not p.exists():
        ensure_data_dir()
    fmt = {"layout.json": "cinemavibe-layout", "patterns.json": "cinemavibe-patterns",
           "presets.json": "cinemavibe-presets"}.get(name) or EMPTY_FILES.get(name, {}).get("format")
    return load_json(p, fmt, 1)


def save(name: str, data: dict):
    save_json(path(name), data)


def open_folder(p: Path):
    import subprocess

    if sys.platform == "win32":
        log.cmd(["start", str(p)])
        os.startfile(str(p))  # noqa: S606
    elif sys.platform == "darwin":
        log.cmd(["open", str(p)])
        subprocess.Popen(["open", str(p)])
    else:
        log.cmd(["xdg-open", str(p)])
        subprocess.Popen(["xdg-open", str(p)])
