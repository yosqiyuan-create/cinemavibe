"""相談記録に貼り付けた文章から、台本に反映する条件を読み取る（AI は使わない。決まった言葉だけを読む）。

読む物:
  - 対象（何の振動か）: 爆発・銃声・連射・足音・雨・雷・驚かし・接近・長く続く音・光・ろうそく・全体 など
  - 強さ: 強く（×1.3）・もっと強く（×1.6）・弱く（×0.6）・かすかに（×0.35）・なし（消す）
  - 光（稲光・フラッシュ）とろうそく・明かりのゆらぎは、既定では振動しない。「振動させる」「強く」などと書くと振動する。
1 文（「。」・改行・「、」で区切る）ごとに「対象」と「強さ」を探す。強さの無い文の対象は、次の文の強さに続ける
（例:「爆発は、もっと強く」）。同じ対象が何度も出たら、後の物を使う。読み取れなかった文は、そのまま無視する。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

# 対象の言葉 → 場面の種類（"*" は全体）。長い言葉から先に探す
TARGETS: list[tuple[str, tuple[str, ...], str]] = [
    # (言葉, 場面の種類, 表示名)
    ("ろうそく", ("flicker",), "ろうそく・明かりのゆらぎ"),
    ("明かりのゆらぎ", ("flicker",), "ろうそく・明かりのゆらぎ"),
    ("ゆらぎ", ("flicker",), "ろうそく・明かりのゆらぎ"),
    ("ちらつき", ("flicker",), "ろうそく・明かりのゆらぎ"),
    ("稲光", ("flash",), "光（稲光・フラッシュ）"),
    ("フラッシュ", ("flash",), "光（稲光・フラッシュ）"),
    ("閃光", ("flash",), "光（稲光・フラッシュ）"),
    ("光", ("flash",), "光（稲光・フラッシュ）"),
    ("マシンガン", ("burst",), "連射・乱射"),
    ("機関銃", ("burst",), "連射・乱射"),
    ("連射", ("burst",), "連射・乱射"),
    ("乱射", ("burst",), "連射・乱射"),
    ("銃声", ("peak", "peaks"), "銃声・打撃"),
    ("銃撃", ("peak", "peaks"), "銃声・打撃"),
    ("発砲", ("peak", "peaks"), "銃声・打撃"),
    ("打撃", ("peak", "peaks"), "銃声・打撃"),
    ("パンチ", ("peak", "peaks"), "銃声・打撃"),
    ("爆発", ("low",), "爆発・低音"),
    ("爆音", ("low",), "爆発・低音"),
    ("地鳴り", ("low",), "爆発・低音"),
    ("衝撃", ("low",), "爆発・低音"),
    ("低音", ("low",), "爆発・低音"),
    ("足音", ("periodic",), "足音・繰り返し"),
    ("鼓動", ("periodic",), "足音・繰り返し"),
    ("心臓", ("periodic",), "足音・繰り返し"),
    ("繰り返し", ("periodic",), "足音・繰り返し"),
    ("雨", ("rain",), "雨"),
    ("雷", ("thunder",), "雷"),
    ("驚かし", ("scare",), "驚かし"),
    ("ジャンプスケア", ("scare",), "驚かし"),
    ("接近", ("approach",), "何かが近づく"),
    ("近づ", ("approach",), "何かが近づく"),
    ("エンジン", ("sustain",), "長く続く音"),
    ("長く続く", ("sustain",), "長く続く音"),
    ("環境音", ("sustain",), "長く続く音"),
    ("風", ("sustain",), "長く続く音"),
    ("全体", ("*",), "全体"),
    ("すべて", ("*",), "全体"),
    ("全部", ("*",), "全体"),
]

OFF, ON = 0.0, -1.0  # ON は「強さは変えずに振動させる」
# (言葉, 強さ, 表示)。否定を先に（「振動させない」を「振動させ」と読まないため）。長い言葉から先に
STRENGTHS: list[tuple[str, float, str]] = [
    ("振動させない", OFF, "なし"), ("鳴らさない", OFF, "なし"), ("震わせない", OFF, "なし"),
    ("いらない", OFF, "なし"), ("要らない", OFF, "なし"), ("不要", OFF, "なし"), ("消す", OFF, "なし"),
    ("無し", OFF, "なし"), ("なし", OFF, "なし"), ("切る", OFF, "なし"), ("オフ", OFF, "なし"),
    ("もっと強く", 1.6, "もっと強く"), ("かなり強く", 1.6, "もっと強く"), ("最大", 1.6, "もっと強く"),
    ("ごく弱く", 0.35, "かすかに"), ("かすか", 0.35, "かすかに"), ("ほんの少し", 0.35, "かすかに"),
    ("強め", 1.3, "強く"), ("強く", 1.3, "強く"), ("強い", 1.3, "強く"), ("激しく", 1.3, "強く"),
    ("弱め", 0.6, "弱く"), ("弱く", 0.6, "弱く"), ("弱い", 0.6, "弱く"), ("控えめ", 0.6, "弱く"),
    ("抑えめ", 0.6, "弱く"), ("やさしく", 0.6, "弱く"), ("優しく", 0.6, "弱く"), ("穏やか", 0.6, "弱く"),
    ("振動させる", ON, "振動させる"), ("鳴らす", ON, "振動させる"), ("震わせる", ON, "振動させる"),
    ("あり", ON, "振動させる"), ("使う", ON, "振動させる"), ("入れる", ON, "振動させる"),
]

# 既定では振動しない「検出のみ」の場面 → 振動を許す時のパターン ID
DETECT_ONLY = {"flash": "flash_light", "flicker": "candle_flicker"}

@dataclass
class Conditions:
    scale: dict[str, float] = field(default_factory=dict)   # 場面の種類 → 強さの倍率（0 は消す）
    enable: set[str] = field(default_factory=set)           # 振動を許す「検出のみ」のパターン ID
    understood: list[str] = field(default_factory=list)     # 読み取れた条件（画面・ログ用）

    def factor(self, kind: str) -> float:
        return self.scale.get("*", 1.0) * self.scale.get(kind, 1.0)

    def summary(self) -> str:
        return "、".join(self.understood)


def _clauses(text: str) -> list[str]:
    return [c.strip() for c in re.split(r"[。\n\r；;、,]+", text or "") if c.strip()]


def _find_targets(clause: str) -> list[tuple[tuple[str, ...], str]]:
    found, rest = [], clause
    for word, kinds, label in TARGETS:
        if word in rest:
            if all(lab != label for _, lab in found):
                found.append((kinds, label))
            rest = rest.replace(word, "　")  # 「稲光」を読んだ後で「光」をもう一度読まない
    return found


def _find_strength(clause: str) -> tuple[float, str] | None:
    for word, value, label in STRENGTHS:
        if word in clause:
            return value, label
    return None


def parse(text: str) -> Conditions:
    cond = Conditions()
    picked: dict[str, tuple[tuple[str, ...], float, str]] = {}  # 表示名 → (種類, 強さ, 強さの表示)
    pending: list[tuple[tuple[str, ...], str]] = []
    for clause in _clauses(text):
        targets = _find_targets(clause)
        strength = _find_strength(clause)
        if strength is None:
            pending = targets or pending
            continue
        for kinds, label in (targets or pending):
            picked[label] = (kinds, strength[0], strength[1])
        pending = []
    for label, (kinds, value, slabel) in picked.items():
        for k in kinds:
            if k in DETECT_ONLY:
                if value == OFF:
                    cond.enable.discard(DETECT_ONLY[k])
                else:
                    cond.enable.add(DETECT_ONLY[k])
            if value != ON:
                cond.scale[k] = value
        cond.understood.append(f"{label}: {slabel}")
    return cond
