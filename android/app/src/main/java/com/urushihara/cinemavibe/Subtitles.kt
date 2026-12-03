package com.urushihara.cinemavibe

import java.nio.charset.Charset

/** 外部字幕（SRT）。画面の内側の安全な位置に重ねて表示する。 */
class Srt(private val cues: List<Triple<Double, Double, String>>) {
    fun textAt(t: Double): String = cues.firstOrNull { t >= it.first && t < it.second }?.third ?: ""
    val size get() = cues.size

    companion object {
        fun decode(b: ByteArray): String {
            if (b.size >= 3 && b[0] == 0xEF.toByte() && b[1] == 0xBB.toByte() && b[2] == 0xBF.toByte())
                return String(b, 3, b.size - 3, Charsets.UTF_8)
            if (b.size >= 2 && b[0] == 0xFF.toByte() && b[1] == 0xFE.toByte()) return String(b, Charsets.UTF_16LE).drop(1)
            if (b.size >= 2 && b[0] == 0xFE.toByte() && b[1] == 0xFF.toByte()) return String(b, Charsets.UTF_16BE).drop(1)
            for (cs in listOf("UTF-8", "Shift_JIS", "EUC-JP")) {
                val dec = Charset.forName(cs).newDecoder()
                try { return dec.decode(java.nio.ByteBuffer.wrap(b)).toString() } catch (_: Exception) {}
            }
            return String(b, Charsets.UTF_8)
        }

        private val TIME = Regex("""(\d+):(\d+):(\d+)[,.](\d+)\s*-->\s*(\d+):(\d+):(\d+)[,.](\d+)""")

        fun parse(text: String): Srt {
            val out = ArrayList<Triple<Double, Double, String>>()
            for (block in text.replace("\r\n", "\n").replace("\r", "\n").split(Regex("\n\\s*\n"))) {
                val lines = block.trim().lines()
                val i = lines.indexOfFirst { TIME.containsMatchIn(it) }
                if (i < 0) continue
                val m = TIME.find(lines[i])!!.groupValues
                fun sec(h: String, mi: String, s: String, ms: String) =
                    h.toInt() * 3600 + mi.toInt() * 60 + s.toInt() + ("0.$ms").toDouble()
                val body = lines.drop(i + 1).joinToString("\n").replace(Regex("<[^>]+>"), "").trim()
                if (body.isNotEmpty()) out.add(Triple(sec(m[1], m[2], m[3], m[4]), sec(m[5], m[6], m[7], m[8]), body))
            }
            return Srt(out.sortedBy { it.first })
        }
    }
}
