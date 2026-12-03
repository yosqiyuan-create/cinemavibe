package com.urushihara.cinemavibe

import android.os.Handler
import android.os.Looper
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

/** アプリ全体の記録（ログ窓に出して、全文コピーできる）。どのスレッドからでも呼べる。 */
object LogBus {
    private val lines = ArrayList<String>()
    private val listeners = ArrayList<(String) -> Unit>()
    private val main = Handler(Looper.getMainLooper())
    private val fmt = SimpleDateFormat("HH:mm:ss", Locale.JAPAN)

    @Synchronized
    private fun add(level: String, msg: String) {
        val line = "${fmt.format(Date())} [$level] $msg"
        lines.add(line)
        if (lines.size > 3000) lines.subList(0, 1000).clear()
        val ls = listeners.toList()
        main.post { ls.forEach { it(line) } }
    }

    fun info(msg: String) = add("情報", msg)
    fun warn(msg: String) = add("注意", msg)
    fun error(msg: String) = add("エラー", msg)

    @Synchronized
    fun text(): String = lines.joinToString("\n")

    @Synchronized
    fun subscribe(fn: (String) -> Unit) { listeners.add(fn) }

    @Synchronized
    fun unsubscribe(fn: (String) -> Unit) { listeners.remove(fn) }
}
