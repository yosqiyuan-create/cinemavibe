package com.urushihara.cinemavibe

import android.annotation.SuppressLint
import android.app.Activity
import android.bluetooth.BluetoothDevice
import android.bluetooth.BluetoothGatt
import android.bluetooth.BluetoothGattCallback
import android.bluetooth.BluetoothGattCharacteristic
import android.bluetooth.BluetoothManager
import android.bluetooth.BluetoothProfile
import android.bluetooth.le.ScanCallback
import android.bluetooth.le.ScanResult
import android.bluetooth.le.ScanSettings
import android.content.Context
import android.os.Build
import android.os.Handler
import android.os.Looper
import java.lang.reflect.Method
import java.util.UUID
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

/** 振動の送り先。接続は connect() で（時間がかかるので UI スレッド以外から呼ぶ）。 */
interface Sender {
    val label: String
    val tickMs: Long
    val experimental: Boolean
    fun connect()
    fun isConnected(): Boolean
    /** 繋がっているデバイス（vest/arm_l/…）。null なら「分からないので全部送る」。 */
    fun presentDevices(): Set<String>?
    fun send(frames: Map<String, DoubleArray>)
    fun stopAll()
    fun close()
}

class SenderException(msg: String) : Exception(msg)

object Routes {
    const val AUTO = 0
    const val SDK = 1
    const val BLE = 2
    const val NONE = 3
    val LABELS = listOf(
        "自動（公式 SDK → だめなら BLE 直接）",
        "公式 SDK（bHaptics Player for Android 経由）",
        "BLE 直接（実験的・公式保証外・ベストのみ）",
        "振動なし（再生だけ）",
    )

    /** 選んだ経路で接続する。失敗したら全経路の理由をまとめた例外。 */
    fun connect(route: Int, activity: Activity, layout: Layout, appId: String, apiKey: String, frameMs: Int): Sender? {
        val order = when (route) {
            AUTO -> listOf(SDK, BLE)
            SDK, BLE -> listOf(route)
            else -> return null
        }
        val fails = StringBuilder()
        for (r in order) {
            val s: Sender = if (r == SDK) OfficialSdkSender(activity, layout, appId, apiKey, frameMs)
            else BleDirectSender(activity.applicationContext, layout)
            try {
                LogBus.info("接続を試します: ${s.label}")
                s.connect()
                LogBus.info("接続しました: ${s.label}")
                return s
            } catch (e: Exception) {
                try { s.close() } catch (_: Exception) {}
                LogBus.warn("${s.label} に接続できませんでした: ${e.message}")
                fails.append("■ ${s.label}\n${e.message}\n\n詳細:\n${e.stackTraceToString()}\n\n")
            }
        }
        throw SenderException("振動スーツに接続できませんでした。\n\n$fails")
    }
}

/**
 * 本筋: bHaptics 公式 Android SDK（tact-android）。タブレットに「bHaptics Player」アプリ（公式・無料）を入れ、
 * そこでスーツとペアリングしておく必要がある（SDK はその Player を通して振動を送る仕組み）。
 * SDK（AAR）はリポジトリに含めないため、無くてもビルドできるようリフレクションで呼び出している。
 */
class OfficialSdkSender(
    private val activity: Activity, private val layout: Layout,
    private val appId: String, private val apiKey: String, private val frameMs: Int,
) : Sender {
    override val label = "公式 SDK（bHaptics Player for Android 経由）"
    override val tickMs = 50L
    override val experimental = false
    private var handler: Any? = null
    private var playMotors: Method? = null
    @Volatile private var present: Set<String> = emptySet()
    @Volatile private var connected = false
    private var poller: Thread? = null

    private fun method(name: String, argc: Int): Method? =
        handler?.javaClass?.methods?.firstOrNull { it.name == name && it.parameterTypes.size == argc }

    private fun call(name: String, vararg args: Any?): Any? {
        val m = method(name, args.size) ?: throw SenderException("公式 SDK に $name(${args.size}引数) が見つかりません。SDK の版が想定と違う可能性があります。")
        return m.invoke(handler, *args)
    }

    override fun connect() {
        val cls = try {
            Class.forName("com.bhaptics.bhapticsmanger.SdkRequestHandler")
        } catch (e: ClassNotFoundException) {
            throw SenderException("公式 SDK（bhaptics_manager.aar）が組み込まれていません。\n" +
                "README の「Android 版のビルド」にある scripts/fetch_bhaptics_android_sdk.sh を実行してからビルドし直してください。")
        }
        try {
            activity.packageManager.getPackageInfo("com.bhaptics.player", 0)
        } catch (e: Exception) {
            throw SenderException("タブレットに「bHaptics Player」アプリが入っていません。\n" +
                "Google Play から bHaptics Player（無料・公式）を入れ、スーツをペアリングしてからもう一度「接続」を押してください。")
        }
        if (appId.isBlank())
            LogBus.warn("bHaptics の appId が空です（設定で入力できます）。空のまま動くかは未確認です。")
        // SDK はサービスへの接続を行うので UI スレッドで作る
        val latch = CountDownLatch(1)
        var err: Throwable? = null
        Handler(Looper.getMainLooper()).post {
            try {
                val ctor = cls.constructors.firstOrNull { c ->
                    c.parameterTypes.size == 1 && c.parameterTypes[0].isAssignableFrom(activity.javaClass)
                } ?: throw SenderException("公式 SDK の作り方（コンストラクタ）が想定と違います。")
                handler = ctor.newInstance(activity)
            } catch (e: Throwable) { err = e } finally { latch.countDown() }
        }
        latch.await(10, TimeUnit.SECONDS)
        err?.let { throw it }
        if (handler == null) throw SenderException("公式 SDK の準備が 10 秒以内に終わりませんでした。")
        call("initialize", appId, apiKey, "")
        playMotors = method("playMotors", 4) ?: throw SenderException("公式 SDK に playMotors が見つかりません。")
        // Player とスーツの接続を最大 8 秒待つ
        val until = System.currentTimeMillis() + 8000
        while (System.currentTimeMillis() < until) {
            refreshDevices()
            if (present.isNotEmpty()) break
            Thread.sleep(400)
        }
        if (present.isEmpty())
            throw SenderException("bHaptics Player は見つかりましたが、繋がっているスーツがありません。\n" +
                "スーツの電源を入れ、bHaptics Player アプリでペアリング・接続してから、もう一度「接続」を押してください。\n" +
                "（このアプリの「機器を探す」ボタンでも Player のペアリング画面を呼び出せます）")
        connected = true
        LogBus.info("繋がっているデバイス: " + present.joinToString("・") { Layout.DEVICE_NAMES[it] ?: it })
        poller = Thread({
            while (connected) {
                try { refreshDevices() } catch (e: Exception) { LogBus.warn("デバイス一覧の取得に失敗: ${e.message}") }
                try { Thread.sleep(2000) } catch (_: InterruptedException) { break }
            }
        }, "sdk-devices").also { it.isDaemon = true; it.start() }
    }

    private fun refreshDevices() {
        val list = call("getDeviceList") as? Iterable<*> ?: return
        val now = HashSet<String>()
        for (d in list) {
            if (d == null) continue
            val conn = d.javaClass.methods.firstOrNull { it.name == "isConnected" && it.parameterTypes.isEmpty() }
                ?.invoke(d) as? Boolean ?: true
            if (!conn) continue
            val pos = d.javaClass.methods.firstOrNull { it.name == "getPosition" && it.parameterTypes.isEmpty() }?.invoke(d)
            val dev = when (pos) {
                is Number -> Layout.SDK_TO_DEVICE[pos.toInt()]
                is Enum<*> -> Layout.SDK_TO_DEVICE[pos.ordinal] ?: nameToDevice(pos.name)
                null -> null
                else -> nameToDevice(pos.toString())
            }
            if (dev != null) now.add(dev)
        }
        if (now != present) {
            LogBus.info("デバイスの接続状態が変わりました: " + now.joinToString("・") { Layout.DEVICE_NAMES[it] ?: it }.ifEmpty { "なし" })
            present = now
        }
    }

    private fun nameToDevice(n: String): String? = when (n.lowercase()) {
        "vest", "tactsuit", "vestfront", "vestback" -> "vest"
        "forearml", "forearm_l" -> "arm_l"
        "forearmr", "forearm_r" -> "arm_r"
        "footl", "foot_l" -> "foot_l"
        "footr", "foot_r" -> "foot_r"
        else -> null
    }

    override fun isConnected() = connected
    override fun presentDevices(): Set<String> = present

    override fun send(frames: Map<String, DoubleArray>) {
        val m = playMotors ?: return
        for ((dev, f) in frames) {
            val info = layout.devices[dev] ?: continue
            if (info.sdkType < 0) continue
            val n = maxOf(info.motors.maxOfOrNull { it.sdkIndex + 1 } ?: 0, f.size)
            val vals = IntArray(n)
            for (mi in info.motors) if (mi.index < f.size) vals[mi.sdkIndex] = Math.round(f[mi.index]).toInt()
            val p = m.parameterTypes
            val args = arrayOf<Any>(appId, info.sdkType, frameMs, vals)
            // 引数の型（int / long など）を SDK に合わせる
            for (i in p.indices) {
                if (p[i] == java.lang.Long.TYPE) args[i] = (args[i] as Int).toLong()
            }
            m.invoke(handler, *args)
        }
    }

    override fun stopAll() {
        try {
            if (method("stopAll", 1) != null) call("stopAll", appId) else call("stopAll")
        } catch (e: Exception) { LogBus.warn("停止の送信に失敗: ${e.message}") }
    }

    /** bHaptics Player のペアリング（機器を探す）を呼び出す。 */
    fun refreshPairing() { call("refreshPairing") }

    override fun close() {
        connected = false
        poller?.interrupt()
        if (handler != null) {
            try { stopAll() } catch (_: Exception) {}
            try { call("quit") } catch (_: Exception) {}
        }
        handler = null
    }
}

/**
 * 予備ルート: タブレット内蔵の Bluetooth で TactSuit に直接送る【実験的・公式保証外】。ベストのみ。
 * 有志の解析（Mac/PC 版 ble_direct.py と同じ決まりごと）に基づく独自実装で、bHaptics 社の保証外です。
 */
@SuppressLint("MissingPermission")
class BleDirectSender(private val ctx: Context, private val layout: Layout) : Sender {
    override val label = "BLE 直接（実験的・公式保証外・ベストのみ）"
    override val tickMs = 20L
    override val experimental = true
    private var gatt: BluetoothGatt? = null
    private var motorChar: BluetoothGattCharacteristic? = null
    @Volatile private var connected = false
    private var last: ByteArray? = null
    private var lastAt = 0L

    companion object {
        val PREFIXES = listOf("TactSuit", "Tactot")
        val MOTOR_CHAR: UUID = UUID.fromString("6e40000a-b5a3-f393-e0a9-e50e24dcca9e")

        fun toSlots(frame: DoubleArray, layout: Layout): IntArray {
            val slots = IntArray(40)
            for (m in layout.devices["vest"]?.motors ?: emptyList()) {
                val s = m.bleSlot ?: continue
                if (m.index >= frame.size || s !in 0 until 40) continue
                var v = Math.rint(frame[m.index] * 15.0 / 100.0).toInt()  // Python 版と同じ丸め方
                if (frame[m.index] > 0 && v == 0) v = 1
                slots[s] = maxOf(slots[s], minOf(15, v))
            }
            return slots
        }

        fun pack(slots: IntArray) = ByteArray(20) { i ->
            (((slots[2 * i] and 0xF) shl 4) or (slots[2 * i + 1] and 0xF)).toByte()
        }
    }

    override fun connect() {
        val bm = ctx.getSystemService(Context.BLUETOOTH_SERVICE) as? BluetoothManager
            ?: throw SenderException("このタブレットは Bluetooth に対応していません。")
        val adapter = bm.adapter ?: throw SenderException("このタブレットは Bluetooth に対応していません。")
        if (!adapter.isEnabled) throw SenderException("Bluetooth がオフです。設定で Bluetooth をオンにしてください。")
        val scanner = adapter.bluetoothLeScanner ?: throw SenderException("Bluetooth の検索機能が使えません。")
        // 1) スーツを探す（最大 12 秒）
        var found: BluetoothDevice? = null
        val seen = CountDownLatch(1)
        val cb = object : ScanCallback() {
            override fun onScanResult(type: Int, r: ScanResult) {
                val name = r.scanRecord?.deviceName ?: r.device.name ?: return
                if (PREFIXES.any { name.startsWith(it) } && found == null) {
                    found = r.device
                    LogBus.info("見つけました: $name (${r.device.address})")
                    seen.countDown()
                }
            }

            override fun onScanFailed(errorCode: Int) {
                LogBus.error("Bluetooth の検索に失敗しました（コード $errorCode）")
                seen.countDown()
            }
        }
        scanner.startScan(null, ScanSettings.Builder().setScanMode(ScanSettings.SCAN_MODE_LOW_LATENCY).build(), cb)
        seen.await(12, TimeUnit.SECONDS)
        try { scanner.stopScan(cb) } catch (_: Exception) {}
        val dev = found ?: throw SenderException("近くに TactSuit が見つかりませんでした（12 秒間探しました）。\n" +
            "スーツの電源が入っているか、他の機器（bHaptics Player など）に繋がったままになっていないか確認してください。")
        // 2) 接続して書き込み先を探す
        val ready = CountDownLatch(1)
        var failMsg: String? = null
        val gcb = object : BluetoothGattCallback() {
            override fun onConnectionStateChange(g: BluetoothGatt, status: Int, newState: Int) {
                if (newState == BluetoothProfile.STATE_CONNECTED) {
                    g.discoverServices()
                } else if (newState == BluetoothProfile.STATE_DISCONNECTED) {
                    if (connected) LogBus.warn("TactSuit との Bluetooth 接続が切れました。")
                    connected = false
                    failMsg = failMsg ?: "接続が切れました（状態コード $status）"
                    ready.countDown()
                }
            }

            override fun onServicesDiscovered(g: BluetoothGatt, status: Int) {
                motorChar = g.services.flatMap { it.characteristics }.firstOrNull { it.uuid == MOTOR_CHAR }
                if (motorChar == null) failMsg = "振動の書き込み先（$MOTOR_CHAR）が見つかりません。対応していない機種かファームウェアです。"
                ready.countDown()
            }
        }
        gatt = dev.connectGatt(ctx, false, gcb, BluetoothDevice.TRANSPORT_LE)
        if (!ready.await(15, TimeUnit.SECONDS)) throw SenderException("TactSuit への接続が 15 秒以内に終わりませんでした。")
        if (motorChar == null) throw SenderException(failMsg ?: "TactSuit への接続に失敗しました。")
        connected = true
    }

    override fun isConnected() = connected
    override fun presentDevices(): Set<String> = setOf("vest")

    override fun send(frames: Map<String, DoubleArray>) {
        val f = frames["vest"] ?: DoubleArray(32)
        write(pack(toSlots(f, layout)))
    }

    @Suppress("DEPRECATION")
    private fun write(data: ByteArray) {
        val g = gatt ?: return
        val c = motorChar ?: return
        val now = System.currentTimeMillis()
        if (last != null && last!!.contentEquals(data) && now - lastAt < 1000) return
        last = data
        lastAt = now
        if (Build.VERSION.SDK_INT >= 33) {
            g.writeCharacteristic(c, data, BluetoothGattCharacteristic.WRITE_TYPE_NO_RESPONSE)
        } else {
            c.writeType = BluetoothGattCharacteristic.WRITE_TYPE_NO_RESPONSE
            c.value = data
            g.writeCharacteristic(c)
        }
    }

    override fun stopAll() { if (connected) write(ByteArray(20)) }

    override fun close() {
        try { stopAll() } catch (_: Exception) {}
        connected = false
        try { gatt?.disconnect(); gatt?.close() } catch (_: Exception) {}
        gatt = null
    }
}
