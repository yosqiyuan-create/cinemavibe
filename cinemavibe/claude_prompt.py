"""アプリが作るプロンプト（メイン画面の「プロンプト」の場所に全文で出す）。

説明文・作成日時・アプリの紹介は入れない。相談・報告に要る中身だけ。
映画の名前（ファイル名）も入れない。
- ふだん（build_consult）: この映画の振動の相談（普通の文章。答え方は決めない）。
  返ってきた文章を「相談記録を付ける」に貼れば、台本を作る時に conditions.py が言葉を読んで反映する。
- エラーの時（build_error）: エラーの全文と、台本・設定・最近のログ。
"""
from __future__ import annotations



LOG_TAIL_LINES = 80


def log_tail(text: str, n: int = LOG_TAIL_LINES) -> str:
    lines = [ln for ln in text.splitlines() if ln.strip()]
    return "\n".join(lines[-n:])


SUIT = "これから観る映画を、体に着けた振動スーツ（胸・お腹・背中）と一緒に観ます。"
ASK = "どの場面をどう振動させると良いか、条件を決めてください。"

# プロンプトに出す解析結果の項目（この順）。「光だけ」（flash）は出さない（光だけの場面は振動させない決まりのため）
SUMMARY_ITEMS = (("rain", "雨"), ("thunder", "雷"), ("flash_explosion", "爆発・閃光"), ("flicker", "明かりのゆらぎ"),
                 ("approach", "何かが近づく"), ("direction", "動き"))


def _summary_text(sm: dict) -> str:
    """解析結果の実数（例: 雨 1箇所、雷 0箇所、…、動き 2箇所）。"""
    return "、".join(f"{name} {int(sm.get(key, 0) or 0)}箇所" for key, name in SUMMARY_ITEMS)


def build_consult(movie: dict | None) -> str:
    """この映画の振動の相談（普通の文章）。movie: summary / consultation。映画が無ければ空。
    映画の名前（ファイル名）・答え方の決まり・言葉の一覧は入れない。"""
    if not movie:
        return ""
    sm = movie.get("summary")
    if sm:
        lines = [f"{SUIT}映画を解析したところ、{_summary_text(sm)}が見つかりました。{ASK}"]
    else:  # まだ解析していない時は、解析結果の文を入れない
        lines = [f"{SUIT}{ASK}"]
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
