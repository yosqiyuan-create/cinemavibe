package com.urushihara.cinemavibe

import org.json.JSONException
import org.json.JSONObject

/** 振動台本（JSON 形式バージョン 2）。Mac で作った台本をそのまま読む。形式の説明は cinemavibe/script_format.py。 */
class ScriptException(msg: String) : Exception(msg)

class HapticEvent(
    val device: String, val motor: Int, val start: Double, val duration: Double,
    val intensity: Int, val type: Int, val ifMissing: Set<String>,
)

class Script(
    val events: List<HapticEvent>,
    val movieFile: String,
    val duration: Double,
    val contentId: String,
    val preset: String,
    val motorCounts: Map<String, Int>,
) {
    companion object {
        const val FORMAT = "cinemavibe-script"
        const val VERSION = 2
        const val LOW = 0
        const val PEAK = 1
        const val SUSTAIN = 2
        private val TYPES = mapOf("low" to LOW, "peak" to PEAK, "sustain" to SUSTAIN)
        private val DEVICES = setOf("vest", "arm_l", "arm_r", "foot_l", "foot_r")

        fun parse(text: String, source: String = ""): Script {
            val root = try {
                JSONObject(text)
            } catch (e: JSONException) {
                throw ScriptException("台本ファイルの JSON が壊れています: ${e.message} $source")
            }
            if (root.optString("format") != FORMAT)
                throw ScriptException("シネマバイブの台本ファイルではありません (format=${root.opt("format")}) $source")
            val ver = root.optInt("version", 0)
            if (ver > VERSION)
                throw ScriptException("この台本の形式バージョン $ver はアプリより新しいため読めません（対応: $VERSION まで）。アプリを更新してください。")
            if (ver < 2)
                throw ScriptException("古い形式（バージョン $ver）の台本です。Mac / Windows 版で一度開いて保存し直すと読めます。")
            val movie = root.optJSONObject("movie") ?: JSONObject()
            val counts = HashMap<String, Int>()
            root.optJSONObject("layout")?.optJSONObject("motors")?.let { m ->
                for (k in m.keys()) counts[k] = m.getInt(k)
            }
            val arr = root.optJSONArray("events") ?: throw ScriptException("台本に events がありません。")
            val evs = ArrayList<HapticEvent>(arr.length())
            for (i in 0 until arr.length()) {
                val e = arr.getJSONObject(i)
                val dev = e.optString("device", "vest")
                if (dev !in DEVICES) throw ScriptException("${i + 1} 件目: デバイス種別が不正です: $dev")
                val type = TYPES[e.optString("type")]
                    ?: throw ScriptException("${i + 1} 件目: 種類が不正です: ${e.optString("type")}")
                val miss = HashSet<String>()
                e.optJSONArray("if_missing")?.let { a -> for (j in 0 until a.length()) miss.add(a.getString(j)) }
                val ev = HapticEvent(dev, e.getInt("motor"), e.getDouble("start"), e.getDouble("duration"),
                    e.getInt("intensity"), type, miss)
                if (ev.motor < 0 || ev.start < 0 || ev.duration <= 0 || ev.intensity !in 0..100)
                    throw ScriptException("${i + 1} 件目の値が範囲外です（motor/start/duration/intensity）。")
                evs.add(ev)
            }
            return Script(evs, movie.optString("file"), movie.optDouble("duration", 0.0),
                movie.optString("content_id"), root.optString("preset"), counts)
        }
    }
}

/** 再生時に掛けるスライダー値（1.0 = 100%）。 */
class Gains(@Volatile var low: Double = 1.0, @Volatile var peak: Double = 1.0, @Volatile var master: Double = 1.0)

/** 台本 → 時刻 t に各デバイスのモーターをどの強さ (0〜100) で鳴らすか。Python 版 playback.Timeline と同じ計算。 */
class Timeline(script: Script, layout: Layout) {
    private class Dev(val n: Int, evs: List<HapticEvent>) {
        val ev = evs.sortedBy { it.start }
        val starts = DoubleArray(ev.size) { ev[it].start }
        val maxDur = ev.maxOfOrNull { it.duration } ?: 0.0
    }

    private val devices = HashMap<String, Dev>()

    init {
        for ((d, evs) in script.events.groupBy { it.device }) {
            val n = maxOf(layout.count(d), script.motorCounts[d] ?: 0, evs.maxOf { it.motor } + 1)
            devices[d] = Dev(n, evs)
        }
    }

    val deviceIds: Set<String> get() = devices.keys

    /** present: 繋がっているデバイス（null なら全部とみなす）。 */
    fun frameAt(t: Double, g: Gains, present: Set<String>?): Map<String, DoubleArray> {
        val out = HashMap<String, DoubleArray>()
        for ((d, tl) in devices) {
            if (present != null && d !in present) continue
            val f = DoubleArray(tl.n)
            out[d] = f
            if (tl.ev.isEmpty() || t < 0) continue
            var i = upperBound(tl.starts, t) - 1
            val from = t - tl.maxDur
            while (i >= 0 && tl.starts[i] >= from) {
                val e = tl.ev[i--]
                if (e.start + e.duration <= t) continue
                // 代用イベントは「元のデバイスが繋がっていない時」だけ鳴らす
                if (e.ifMissing.isNotEmpty() && (present == null || e.ifMissing.any { it in present })) continue
                val prog = ((t - e.start) / e.duration).coerceIn(0.0, 1.0)
                var v = e.intensity.toDouble()
                if (e.type == Script.LOW && e.duration <= 1.0) v *= 1.0 - 0.4 * prog // 低音の塊は少し減衰
                v *= when (e.type) { Script.LOW -> g.low; Script.PEAK -> g.peak; else -> 1.0 } * g.master
                if (e.motor < f.size && v > f[e.motor]) f[e.motor] = v.coerceIn(0.0, 100.0)
            }
        }
        return out
    }

    private fun upperBound(a: DoubleArray, x: Double): Int {
        var lo = 0
        var hi = a.size
        while (lo < hi) {
            val mid = (lo + hi) ushr 1
            if (a[mid] <= x) lo = mid + 1 else hi = mid
        }
        return lo
    }
}
