"""シーンパターン集（patterns.json）の照合と、パターン → 振動イベントへの組み立て。

パターンの中身はすべてデータ側にあり、ここは「書かれた手順を実行する」だけです。
使える効果 (effect):
  hit        部位全体（focus=point なら1点）を一定の強さで
  echo       余韻: count 回、interval 秒おきに decay 倍ずつ弱く
  crescendo  from → to へだんだん強く（弱く）
  wave       うねり: intensity を depth の幅で period 秒周期に揺らす
  flicker    パラパラ・不規則: rate 回/秒の弱い粒（ランダム、種は映画ごとに固定）
  per_peak   シーン中の各ピークに合わせて1発ずつ（alternate で部位を交互に、double で2拍）
  scatter    バラバラ: 1発ごとに場所も強さも変える（連射・乱射、火花）
  sweep      順番に走る: path=diagonal(斜めの線) / arc(弧) / spread(広がり) / up / down
  pulse      周期的な拍動（period → period_end へ変化、fade_to へ弱まる）
"""
from __future__ import annotations

import math
import random
from dataclasses import dataclass

from .devices import Layout, Motor
from .script_format import Event

CHUNK = 0.2  # 変化する振動を刻む細かさ（秒）


@dataclass
class Choice:
    scene: dict
    patterns: list[dict]
    fallback: bool
    confidence: float


ALIASES = {"dur": "duration"}


def _within(v, lo, hi):
    return (lo is None or v >= lo) and (hi is None or v <= hi)


def match(pattern: dict, sc: dict) -> tuple[bool, int]:
    """パターンの見分け方の手がかりとシーンを照合。(合うか, 使った条件の数)"""
    m = pattern.get("match", {})
    kinds = m.get("kind")
    if kinds is not None:
        kinds = [kinds] if isinstance(kinds, str) else kinds
        if sc["kind"] not in kinds:
            return False, 0
    n = 0
    # 数値の手がかり: <名前>_min / <名前>_max。音の特徴（dur・level・count・interval・low_ratio・sharp）と
    # 映像の特徴（flash_level・fire・noise・dir_conf・dir_object・thunder_delay など）を同じ書き方で使える
    names = sorted({k[:-4] for k in m if k.endswith(("_min", "_max"))})
    for key in names:
        field = ALIASES.get(key, key)
        lo, hi = m.get(key + "_min"), m.get(key + "_max")
        v = sc.get(field, 0.0)
        if not isinstance(v, (int, float)) or not _within(v, lo, hi):
            return False, 0
        n += 1
    # 文字の手がかり: visual（映像で分かった出来事）・direction（画面上の動きの向き）・source
    for key in ("visual", "direction", "source"):
        if key in m:
            want = m[key]
            want = [want] if isinstance(want, str) else want
            have = sc.get(key)
            if have is None or (have not in want and "any" not in want):
                return False, 0
            n += 1
    if "envelope" in m:
        env = m["envelope"]
        env = [env] if isinstance(env, str) else env
        if sc["envelope"] not in env:
            return False, 0
        n += 1
    if m.get("regular") and sc.get("cv", 1) > 0.3:
        return False, 0
    return True, n


def choose(scenes: list[dict], data: dict, groups: list[str], skip: set) -> list[Choice]:
    pats = [p for p in data.get("patterns", []) if p.get("group") in groups and p["id"] not in skip]
    out = []
    for sc in scenes:
        front, base = None, []
        best_n = 0
        for p in pats:
            ok, n = match(p, sc)
            if not ok:
                continue
            if p.get("layer", "front") == "base":
                base.append(p)
            elif front is None or (p.get("priority", 0), n) > (front.get("priority", 0), best_n):
                front, best_n = p, n
        chosen = ([front] if front else []) + base
        if chosen:
            conf = min(0.95, 0.45 + 0.12 * best_n + (0.1 if front else 0))
            out.append(Choice(sc, chosen, False, round(conf, 2)))
        else:
            out.append(Choice(sc, [], True, 0.3))
    return out


def event_type(sc: dict, step: dict) -> str:
    if "type" in step:
        return step["type"]
    k = sc["kind"]
    if k == "low":
        return "low"
    if k in ("sustain", "quiet"):
        return "sustain"
    if k == "periodic" and sc.get("low_ratio", 0) >= 0.5:
        return "low"
    return "peak"


class Renderer:
    def __init__(self, layout: Layout, rng: random.Random):
        self.layout = layout
        self.rng = rng

    # ---- 共通の小道具 ----
    def _motors(self, regions) -> list[Motor]:
        return self.layout.resolve(list(regions))

    def _point(self, motors: list[Motor]) -> list[Motor]:
        if not motors:
            return []
        cx = sum(m.x for m in motors) / len(motors)
        cy = sum(m.y for m in motors) / len(motors)
        motors = sorted(motors, key=lambda m: math.hypot(m.x - cx, m.y - cy))
        return [self.rng.choice(motors[: min(3, len(motors))])]

    def _ev(self, out, m: Motor, t, dur, inten, typ, sc, pid, if_missing=None):
        inten = int(round(max(0, min(100, inten))))
        if inten <= 0 or dur <= 0:
            return
        out.append(Event(m.device, m.index, max(0.0, t), dur, inten, typ, self.layout.region_of(m),
                         sc.get("id"), pid, 0, list(if_missing or [])))

    def _intensity(self, step, sc, key="intensity"):
        v = step.get(key, 50)
        if v == "level":
            lo, hi = step.get("intensity_min", 10), step.get("intensity_max", 35)
            return lo + (hi - lo) * sc["level"]
        v = float(v)
        if step.get("scale_by_level", True):
            v *= 0.65 + 0.35 * sc["level"]
        return v

    def _dur(self, val, sc, at=0.0):
        if val == "scene":
            return max(0.05, sc["duration"] - at)
        if val == "rest":
            return max(0.05, sc["duration"] - at)
        return float(val)

    # ---- 本体 ----
    def render(self, steps: list[dict], sc: dict, pid: str) -> list[Event]:
        out: list[Event] = []
        for step in steps:
            at = step.get("at", 0)
            at = sc["duration"] / 2 if at == "half" else float(at)
            if "at_peak" in step:  # 場面の中の何番目の出来事に合わせるか（雷: 0=光, 1=音）
                pk = sc.get("peaks") or [sc["start"]]
                i = int(step["at_peak"])
                if not -len(pk) <= i < len(pk):
                    continue
                at += pk[i] - sc["start"]
            fn = getattr(self, "fx_" + step["effect"], None)
            if fn is None:
                raise ValueError(f"パターン {pid} に未知の効果 {step['effect']!r} があります")
            if step.get("only_if_envelope") and sc["envelope"] != step["only_if_envelope"]:
                continue
            fn(out, step, sc, pid, sc["start"] + at, at)
        return out

    def fx_hit(self, out, st, sc, pid, t0, at):
        ms = self._motors(st["regions"])
        if st.get("focus") == "point":
            ms = self._point(ms)
        dur = self._dur(st.get("duration", 0.2), sc, at)
        dur = max(st.get("min_duration", 0), min(st.get("max_duration", 1e9), dur))
        inten = self._intensity(st, sc)
        typ = event_type(sc, st)
        chunk = st.get("chunk")
        if chunk and dur > chunk:
            t = 0.0
            while t < dur - 1e-6:
                d = min(chunk, dur - t)
                for m in ms:
                    self._ev(out, m, t0 + t, d, inten, typ, sc, pid)
                t += chunk
            return
        for m in ms:
            self._ev(out, m, t0, dur, inten, typ, sc, pid)

    def fx_echo(self, out, st, sc, pid, t0, at):
        ms = self._motors(st["regions"])
        inten = self._intensity(st, sc)
        for i in range(int(st.get("count", 2))):
            v = inten * (st.get("decay", 0.6) ** i)
            for m in ms:
                self._ev(out, m, t0 + i * st.get("interval", 0.4), float(st.get("duration", 0.3)), v, event_type(sc, st), sc, pid)

    def fx_crescendo(self, out, st, sc, pid, t0, at):
        ms = self._motors(st["regions"])
        if st.get("focus") == "point":
            ms = self._point(ms)
        dur = self._dur(st.get("duration", "scene"), sc, at)
        k = max(1, int(math.ceil(dur / CHUNK)))
        lvl = 0.65 + 0.35 * sc["level"] if st.get("scale_by_level", True) else 1.0
        for i in range(k):
            v = (st["from"] + (st["to"] - st["from"]) * (i + 0.5) / k) * lvl
            for m in ms:
                self._ev(out, m, t0 + i * CHUNK, min(CHUNK, dur - i * CHUNK), v, event_type(sc, st), sc, pid)

    def fx_wave(self, out, st, sc, pid, t0, at):
        ms = self._motors(st["regions"])
        dur = self._dur(st.get("duration", "scene"), sc, at)
        base = self._intensity(st, sc)
        k = max(1, int(math.ceil(dur / CHUNK)))
        phase = self.rng.random() * 2 * math.pi
        for i in range(k):
            t = i * CHUNK
            v = base * (1 + st.get("depth", 0.3) * math.sin(2 * math.pi * t / st.get("period", 1.0) + phase))
            for m in ms:
                self._ev(out, m, t0 + t, min(CHUNK, dur - t), v, event_type(sc, st), sc, pid)

    def fx_flicker(self, out, st, sc, pid, t0, at):
        ms = self._motors(st["regions"])
        if not ms:
            return
        span = self._dur(st.get("span", "scene"), sc, at)
        span -= float(st.get("leave_silence", 0))
        if span <= 0:
            return
        rate = float(st.get("rate", 3))
        t = self.rng.expovariate(rate)
        while t < span:
            ramp = (0.4 + 0.6 * t / span) if st.get("ramp") else 1.0
            v = self.rng.uniform(st.get("intensity_min", 5), st.get("intensity_max", 20)) * ramp
            for m in self.rng.sample(ms, k=min(len(ms), self.rng.choice((1, 1, 2)))):
                self._ev(out, m, t0 + t, float(st.get("duration", 0.06)), v, event_type(sc, st), sc, pid)
            t += self.rng.expovariate(rate)

    def _peak_times(self, sc):
        return sc["peaks"] or [sc["start"]]

    def fx_per_peak(self, out, st, sc, pid, t0, at):
        regions = st["regions"]
        times = self._peak_times(sc)
        alt = st.get("alternate")
        typ = event_type(sc, st)
        base = self._intensity(st, sc)
        fb = st.get("fallback_regions")
        primary_devs = sorted({m.device for m in self._motors(regions)})
        for i, t in enumerate(times):
            regs = [regions[i % len(regions)]] if alt else regions
            ms = self._motors(regs)
            if st.get("focus") == "point":
                ms = self._point(ms)
            ramp = (0.5 + 0.5 * i / max(len(times) - 1, 1)) if st.get("ramp") else 1.0
            for m in ms:
                self._ev(out, m, t + (t0 - sc["start"]), float(st.get("duration", 0.08)), base * ramp, typ, sc, pid)
                if st.get("double"):
                    self._ev(out, m, t + (t0 - sc["start"]) + st["double"], float(st.get("duration", 0.08)),
                             base * ramp * 0.6, typ, sc, pid)
            if fb:  # 足などが無い時の代用
                for m in self._point(self._motors(fb)) if st.get("focus") == "point" else self._motors(fb):
                    self._ev(out, m, t + (t0 - sc["start"]), float(st.get("duration", 0.08)), base * ramp, typ,
                             sc, pid, if_missing=primary_devs)

    def fx_scatter(self, out, st, sc, pid, t0, at):
        ms = self._motors(st["regions"])
        if not ms:
            return
        if st.get("per_peak"):
            times = [t + (t0 - sc["start"]) for t in self._peak_times(sc)]
        else:
            cnt = st.get("count", 4)
            iv = float(st.get("interval", 0.05))
            if cnt == "scene":
                cnt = max(1, int(sc["duration"] / iv))
            times = [t0 + i * iv for i in range(int(cnt))]
        typ = event_type(sc, st)
        lvl = 0.75 + 0.25 * sc["level"]
        for t in times:
            k = self.rng.randint(int(st.get("motors_min", 2)), int(st.get("motors_max", 5)))
            for m in self.rng.sample(ms, k=min(k, len(ms))):
                v = self.rng.uniform(st.get("intensity_min", 40), st.get("intensity_max", 100)) * lvl
                self._ev(out, m, t, float(st.get("duration", 0.07)), v, typ, sc, pid)

    def fx_sweep(self, out, st, sc, pid, t0, at):
        """軌跡: モーターを道筋の順に時間差で鳴らし、振動が体を移動する感覚を作る。
        path: 道筋の名前（devices.PATHS）、または "screen"（映像で分かった画面上の向きをそのまま体へ）。
        travel: 端から端までの秒数（速さ）。step: モーター間の時間差（travel より優先度低）。
        intensity → intensity_end: 道筋に沿って強さを変える。"""
        path, vec = st.get("path", "diagonal"), None
        if path == "screen":
            vec = sc.get("dir_vec")
            if not vec:
                if st.get("path_fallback"):
                    path = st["path_fallback"]
                else:
                    return
        groups = self.layout.order(self._motors(st["regions"]), path, vec=vec)
        if not groups:
            return
        step = st.get("step", 0.03)
        if "travel" in st:
            step = float(st["travel"]) / max(len(groups) - 1, 1)
        if step == "spread_scene":
            step = sc["duration"] / len(groups)
        step = float(step)
        dur = float(st.get("duration", max(step * 1.5, 0.05)))
        starts = [t + (t0 - sc["start"]) for t in self._peak_times(sc)] if st.get("per_peak") else [t0]
        inten = self._intensity(st, sc)
        inten_end = self._intensity(st, sc, "intensity_end") if "intensity_end" in st else inten
        for s0 in starts:
            for i, g in enumerate(groups):
                f = i / max(len(groups) - 1, 1)
                for m in g:
                    self._ev(out, m, s0 + i * step, dur, inten + (inten_end - inten) * f, event_type(sc, st), sc, pid)

    def fx_pulse(self, out, st, sc, pid, t0, at):
        ms = self._motors(st["regions"])
        n = int(st.get("count", 8))
        p0, p1 = float(st.get("period", 0.8)), float(st.get("period_end", st.get("period", 0.8)))
        v0 = self._intensity(st, sc)
        v1 = float(st.get("fade_to", v0))
        t = 0.0
        for i in range(n):
            f = i / max(n - 1, 1)
            for m in ms:
                self._ev(out, m, t0 + t, float(st.get("duration", 0.12)), v0 + (v1 - v0) * f, event_type(sc, st), sc, pid)
            t += p0 + (p1 - p0) * f
