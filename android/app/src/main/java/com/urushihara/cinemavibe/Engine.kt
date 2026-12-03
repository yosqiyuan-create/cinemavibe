package com.urushihara.cinemavibe

import android.os.SystemClock

/**
 * 同期の考え方（Mac 版と同じ）: 動画プレーヤーの再生位置を「唯一の時計」とし、送信スレッドは毎回
 * 「いま何秒目か（+ ズレ補正）」から鳴らすべき振動を計算し直して送る。一時停止・シークにも自動で付いてくる。
 */
class MediaClock {
    private var pos = 0.0
    private var mono = SystemClock.elapsedRealtimeNanos()
    private var playing = false

    @Synchronized
    fun report(posS: Double, isPlaying: Boolean, hard: Boolean = false) {
        val now = SystemClock.elapsedRealtimeNanos()
        val predicted = pos + if (playing) (now - mono) / 1e9 else 0.0
        pos = if (hard || !isPlaying || !playing || Math.abs(predicted - posS) > 0.15) posS
        else predicted + 0.1 * (posS - predicted)
        mono = now
        playing = isPlaying
    }

    @Synchronized
    fun now(): Pair<Boolean, Double> =
        if (playing) true to pos + (SystemClock.elapsedRealtimeNanos() - mono) / 1e9 else false to pos
}

class HapticEngine(private val clock: MediaClock, private val onError: (String, String) -> Unit) {
    @Volatile var timeline: Timeline? = null
    @Volatile var sender: Sender? = null
    @Volatile var enabled = true   // false = 再生だけ（振動なし）
    @Volatile var offset = 0.0     // ズレ補正（秒）。+ で振動を遅らせる
    val gains = Gains()
    @Volatile var lastFrame: Map<String, DoubleArray> = emptyMap()
    @Volatile private var testUntil = 0L
    @Volatile private var testTimeline: Timeline? = null
    private var thread: Thread? = null
    @Volatile private var running = false
    private var wasActive = false

    fun start() {
        if (running) return
        running = true
        thread = Thread({ loop() }, "haptic-engine").also { it.isDaemon = true; it.start() }
    }

    fun stop() {
        running = false
        thread?.join(500)
        thread = null
        try { sender?.stopAll() } catch (_: Exception) {}
    }

    /** テスト振動（全デバイスを順番に）。 */
    fun runTest(tl: Timeline, seconds: Double) {
        testTimeline = tl
        testUntil = SystemClock.elapsedRealtime() + (seconds * 1000).toLong()
        testStart = SystemClock.elapsedRealtime()
    }

    @Volatile private var testStart = 0L

    private fun loop() {
        var errors = 0
        while (running) {
            val s = sender
            val tick = s?.tickMs ?: 50L
            try {
                val now = SystemClock.elapsedRealtime()
                val present = s?.presentDevices()
                val frames: Map<String, DoubleArray>
                val testTl = testTimeline
                if (testTl != null && now < testUntil) {
                    frames = testTl.frameAt((now - testStart) / 1000.0, Gains(), present)
                } else {
                    testTimeline = null
                    val (playing, pos) = clock.now()
                    val tl = timeline
                    frames = if (enabled && playing && tl != null) tl.frameAt(pos - offset, gains, present) else emptyMap()
                }
                lastFrame = frames
                val active = frames.values.any { f -> f.any { it > 0.5 } }
                if (s != null && s.isConnected()) {
                    if (active) s.send(frames)
                    else if (wasActive) s.stopAll()
                }
                wasActive = active
                errors = 0
            } catch (e: Exception) {
                errors++
                if (errors == 1 || errors % 200 == 0) {
                    onError("振動の送信でエラーが起きました（再生は続けます）", e.stackTraceToString())
                }
            }
            try { Thread.sleep(tick) } catch (_: InterruptedException) { break }
        }
    }

    companion object {
        const val TEST_SECONDS = 5.6

        /** テスト振動の台本: 胸 → 腹の下部 → 背中 → 左腕 → 右腕 → 左足 → 右足（各 0.8 秒、Mac 版と同じ順）。 */
        fun testScript(layout: Layout): Script {
            val evs = ArrayList<HapticEvent>()
            val steps = listOf("胸", "腹の下部", "背中", "左腕", "右腕", "左足", "右足")
            for ((i, region) in steps.withIndex()) {
                for ((dev, info) in layout.devices) for (m in info.motors) if (region in m.regions)
                    evs.add(HapticEvent(dev, m.index, i * 0.8, 0.7, 60, Script.SUSTAIN, emptySet()))
            }
            val counts = layout.devices.mapValues { it.value.motors.size }
            return Script(evs, "", TEST_SECONDS, "", "", counts)
        }
    }
}
