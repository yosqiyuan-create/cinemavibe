"""アプリが作るプロンプト（メイン画面の「プロンプト」の場所に全文で出す）。

説明文・作成日時・アプリの紹介は入れない。相談・報告に要る中身だけ。
映画の名前（ファイル名）も入れない。
- ふだん（build_consult）: この映画の振動の相談（普通の文章。答え方は決めない）。
  返ってきた文章を「相談記録を付ける」に貼れば、台本を作る時に conditions.py が言葉を読んで反映する。
- エラーの時（build_error）: エラーの全文と、台本・設定・最近のログ。
"""
from __future__ import annotations

import re


LOG_TAIL_LINES = 80


def log_tail(text: str, n: int = LOG_TAIL_LINES) -> str:
    lines = [ln for ln in text.splitlines() if ln.strip()]
    return "\n".join(lines[-n:])


def _summary_text(sm: dict) -> str:
    from .vision import summary_text

    if not sm.get("video"):
        return f"場面 {sm.get('scenes', 0)} 個（音だけで解析）"
    return re.sub(r"（映像 \d+ コマを解析）$", "", summary_text(sm))  # 数だけ残す


def build_consult(movie: dict | None) -> str:
    """この映画の振動の相談（普通の文章）。movie: summary / consultation。映画が無ければ空。
    映画の名前（ファイル名）・答え方の決まり・言葉の一覧は入れない。"""
    if not movie:
        return ""
    sm = movie.get("summary")
    if sm:
        lines = ["これから観る映画を、体に着けた振動スーツ（胸・お腹・背中・腕・足）と一緒に観ます。"
                 f"映像と音を解析したところ、{_summary_text(sm)}が見つかりました。",
                 "どの場面の振動を強くしたり、弱くしたり、無くしたりすると良いか、相談に乗ってください。"]
    else:
        lines = ["これから観る映画を、体に着けた振動スーツ（胸・お腹・背中・腕・足）と一緒に観ます。",
                 "どの場面の振動を強くしたり、弱くしたり、無くしたりすると良いか、相談に乗ってください。"]
    c = movie.get("consultation")
    if c and str(c.get("conditions", "")).strip():
        lines += ["", "前に決めた条件は次の通りです。", str(c["conditions"]).strip()]
    return "\n".join(lines) + "\n"


def build_error(state: dict, error: dict, log_text: str = "") -> str:
    """エラーの報告。error: title / full（エラーの全文。アプリと環境の行を含む）。"""
    lines = [
        "シネマバイブで次のエラーが出ました。原因と直し方を教えてください。",
        "",
        str(error.get("full", "")).rstrip(),
        "",
        f"台本: {state.get('script') or 'なし'}",
    ]
    for k, v in (state.get("settings") or {}).items():
        lines.append(f"{k}: {v}")
    tail = log_tail(log_text)
    if tail:
        lines += ["", "最近のログ:", tail]
    return "\n".join(lines) + "\n"
