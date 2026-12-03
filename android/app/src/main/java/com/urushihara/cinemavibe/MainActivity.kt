package com.urushihara.cinemavibe

import android.Manifest
import android.app.Activity
import android.app.AlertDialog
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Color
import android.media.MediaPlayer
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.text.InputType
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.view.WindowInsets
import android.view.WindowInsetsController
import android.widget.AdapterView
import android.widget.ArrayAdapter
import android.widget.Button
import android.widget.CheckBox
import android.widget.EditText
import android.widget.FrameLayout
import android.widget.HorizontalScrollView
import android.widget.LinearLayout
import android.widget.MediaController
import android.widget.ScrollView
import android.widget.SeekBar
import android.widget.Spinner
import android.widget.TextView
import android.widget.VideoView
import java.io.File
import java.util.Locale

/**
 * シネマバイブ Android 版（追加のプレイヤー）。Mac で作った台本（JSON）を読み、動画の再生位置に合わせて振動を送る。
 * 台本づくり（音声の解析）は Mac / Windows 版で行う。
 */
class MainActivity : Activity() {
    private val main = Handler(Looper.getMainLooper())
    private lateinit var layoutData: Layout
    private val clock = MediaClock()
    private lateinit var engine: HapticEngine
    private var script: Script? = null
    private var srt: Srt? = null
    private var player: MediaPlayer? = null
    private var sender: Sender? = null

    private lateinit var video: VideoView
    private lateinit var subView: TextView
    private lateinit var status: TextView
    private lateinit var scriptInfo: TextView
    private lateinit var offsetLabel: TextView
    private lateinit var routeSpin: Spinner
    private lateinit var panels: List<View>
    private var fullscreen = false

    private val prefs by lazy { getSharedPreferences("cinemavibe", Context.MODE_PRIVATE) }

    companion object {
        const val REQ_VIDEO = 11
        const val REQ_SCRIPT = 12
        const val REQ_SRT = 13
        const val REQ_PERM = 21
        const val CRASH_FILE = "last_crash.txt"
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        installCrashHandler()
        engine = HapticEngine(clock) { title, detail -> main.post { showError(title, detail) } }
        buildUi()
        try {
            layoutData = Layout.parse(assets.open("layout.json").bufferedReader(Charsets.UTF_8).readText())
            LogBus.info("配置データ: ${layoutData.id}（" + layoutData.devices.values.joinToString("・") { "${it.name} ${it.motors.size}個" } + "）")
        } catch (e: Exception) {
            layoutData = Layout("", emptyMap())
            showError("配置データ（layout.json）を読めませんでした", e.stackTraceToString())
        }
        engine.start()
        main.post(clockTick)
        File(filesDir, CRASH_FILE).takeIf { it.exists() }?.let {
            val text = it.readText()
            it.delete()
            showError("前回、アプリが異常終了しました（内容をコピーして報告できます）", text)
        }
        // 前回の動画・台本を開き直す
        prefs.getString("script", null)?.let { loadScript(Uri.parse(it), quiet = true) }
        prefs.getString("video", null)?.let { openVideo(Uri.parse(it)) }
    }

    override fun onPause() {
        super.onPause()
        if (video.isPlaying) video.pause()
    }

    override fun onDestroy() {
        main.removeCallbacksAndMessages(null)
        engine.stop()
        sender?.close()
        super.onDestroy()
    }

    // ───────────── 画面 ─────────────
    private fun dp(v: Int) = (v * resources.displayMetrics.density).toInt()

    private fun button(text: String, fn: () -> Unit) = Button(this).apply {
        this.text = text
        isAllCaps = false
        setOnClickListener { guard(text) { fn() } }
    }

    private fun row(vararg views: View): View {
        val ll = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL; gravity = Gravity.CENTER_VERTICAL }
        views.forEach { ll.addView(it) }
        return HorizontalScrollView(this).apply { addView(ll) }
    }

    private fun slider(label: String, init: Int, onChange: (Double) -> Unit): View {
        val tv = TextView(this).apply { text = "$label $init%"; minWidth = dp(110) }
        val sb = SeekBar(this).apply {
            max = 200
            progress = init
            layoutParams = LinearLayout.LayoutParams(dp(220), ViewGroup.LayoutParams.WRAP_CONTENT)
            setOnSeekBarChangeListener(object : SeekBar.OnSeekBarChangeListener {
                override fun onProgressChanged(s: SeekBar, p: Int, fromUser: Boolean) {
                    tv.text = "$label $p%"
                    onChange(p / 100.0)
                }
                override fun onStartTrackingTouch(s: SeekBar) {}
                override fun onStopTrackingTouch(s: SeekBar) {}
            })
        }
        return LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL; addView(tv); addView(sb) }
    }

    private fun buildUi() {
        val root = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL; setBackgroundColor(Color.BLACK) }
        val ver = try { packageManager.getPackageInfo(packageName, 0).versionName } catch (_: Exception) { "?" }
        val title = TextView(this).apply {
            text = "シネマバイブ  by Urushihara  v$ver"
            textSize = 20f
            setTextColor(Color.WHITE)
            setPadding(dp(12), dp(8), dp(12), dp(4))
        }
        status = TextView(this).apply { setTextColor(Color.LTGRAY); text = "振動: 未接続"; setPadding(dp(12), 0, dp(12), 0) }
        scriptInfo = TextView(this).apply { setTextColor(Color.LTGRAY); text = "台本: 未読み込み"; setPadding(dp(12), 0, dp(12), 0) }

        val top = row(
            button("動画を選ぶ") { pick(REQ_VIDEO, arrayOf("video/*", "application/octet-stream")) },
            button("台本を選ぶ") { pick(REQ_SCRIPT, arrayOf("application/json", "text/plain", "application/octet-stream")) },
            button("字幕(SRT)") { pick(REQ_SRT, arrayOf("*/*")) },
            button("音声の切替") { chooseAudio() },
            button("全画面") { setFullscreen(true) },
            button("ログ窓") { showLog() },
            button("設定") { showSettings() },
        )
        routeSpin = Spinner(this).apply {
            adapter = ArrayAdapter(this@MainActivity, android.R.layout.simple_spinner_dropdown_item, Routes.LABELS)
            setSelection(prefs.getInt("route", Routes.AUTO))
            onItemSelectedListener = object : AdapterView.OnItemSelectedListener {
                override fun onItemSelected(p: AdapterView<*>?, v: View?, pos: Int, id: Long) {
                    prefs.edit().putInt("route", pos).apply()
                }
                override fun onNothingSelected(p: AdapterView<*>?) {}
            }
        }
        val vib = CheckBox(this).apply {
            text = "振動あり"
            isChecked = true
            setTextColor(Color.WHITE)
            setOnCheckedChangeListener { _, on ->
                engine.enabled = on
                LogBus.info(if (on) "振動あり に戻しました" else "再生だけ（振動なし）にしました")
            }
        }
        val conn = row(routeSpin, button("接続") { connect() }, button("テスト振動") { testVibration() },
            button("機器を探す（Player）") { refreshPairing() }, vib)
        offsetLabel = TextView(this).apply { setTextColor(Color.WHITE); minWidth = dp(150) }
        engine.offset = prefs.getFloat("offset", 0f).toDouble()
        updateOffset()
        val sliders = row(
            slider("低音", 100) { engine.gains.low = it }, slider("ピーク", 100) { engine.gains.peak = it },
            slider("全体", 100) { engine.gains.master = it },
            button("−0.1秒") { nudge(-0.1) }, offsetLabel, button("+0.1秒") { nudge(0.1) },
        )
        listOf(top, conn, sliders).forEach { (it as ViewGroup).getChildAt(0).let { c -> recolor(c as ViewGroup) } }

        val frame = FrameLayout(this)
        video = VideoView(this)
        frame.addView(video, FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT,
            ViewGroup.LayoutParams.MATCH_PARENT, Gravity.CENTER))
        subView = TextView(this).apply {
            setTextColor(Color.WHITE)
            setBackgroundColor(Color.argb(150, 0, 0, 0))
            setPadding(dp(12), dp(4), dp(12), dp(4))
            gravity = Gravity.CENTER
            textSize = 22f
            visibility = View.GONE
        }
        // 字幕は常に画面の内側（下から 6%）に置く
        frame.addView(subView, FrameLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT,
            ViewGroup.LayoutParams.WRAP_CONTENT, Gravity.BOTTOM or Gravity.CENTER_HORIZONTAL).apply {
            bottomMargin = (resources.displayMetrics.heightPixels * 0.06).toInt()
        })
        val mc = MediaController(this)
        mc.setAnchorView(video)
        video.setMediaController(mc)
        video.setOnPreparedListener { mp ->
            player = mp
            LogBus.info("動画を開きました（長さ ${fmt(mp.duration / 1000.0)}）")
            checkDuration()
            selectDefaultAudio(mp)
        }
        video.setOnErrorListener { _, what, extra ->
            showError("動画を再生できませんでした",
                "この動画の形式は、このタブレットでは再生できない可能性があります。\n" +
                    "対処: Mac 版で再生するか、動画を mp4（映像 H.264/H.265 + 音声 AAC）に変換してから選び直してください。\n" +
                    "ISO（DVD/Blu-ray）は Android 版では開けません（Mac / Windows 版で開けます）。\n\n" +
                    "詳細コード: what=$what extra=$extra")
            true
        }
        video.setOnCompletionListener { clock.report(video.duration / 1000.0, false, hard = true) }
        frame.setOnClickListener { if (fullscreen) setFullscreen(false) }
        frame.setOnLongClickListener { setFullscreen(!fullscreen); true }

        root.addView(title)
        root.addView(top)
        root.addView(conn)
        root.addView(sliders)
        root.addView(status)
        root.addView(scriptInfo)
        root.addView(frame, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f))
        panels = listOf(title, top, conn, sliders, status, scriptInfo)
        setContentView(root)
    }

    private fun recolor(g: ViewGroup) {
        for (i in 0 until g.childCount) {
            val v = g.getChildAt(i)
            if (v is TextView && v !is Button) v.setTextColor(Color.WHITE)
            if (v is ViewGroup) recolor(v)
        }
    }

    private fun setFullscreen(on: Boolean) {
        fullscreen = on
        panels.forEach { it.visibility = if (on) View.GONE else View.VISIBLE }
        if (Build.VERSION.SDK_INT >= 30) {
            window.insetsController?.let {
                if (on) {
                    it.hide(WindowInsets.Type.systemBars())
                    it.systemBarsBehavior = WindowInsetsController.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
                } else it.show(WindowInsets.Type.systemBars())
            }
        }
        if (on) LogBus.info("全画面にしました（画面を長押し、または一度タップで戻ります）")
    }

    // ───────────── 時計 ─────────────
    private val clockTick = object : Runnable {
        override fun run() {
            try {
                val pos = video.currentPosition / 1000.0
                clock.report(pos, video.isPlaying)
                srt?.let { s ->
                    val txt = s.textAt(pos)
                    if (txt.isEmpty()) subView.visibility = View.GONE
                    else {
                        if (subView.text != txt) subView.text = txt
                        subView.maxWidth = (video.width * 0.86).toInt().coerceAtLeast(dp(200))
                        subView.visibility = View.VISIBLE
                    }
                }
                val s = sender
                val f = engine.lastFrame
                val on = f.values.sumOf { a -> a.count { it > 0.5 } }
                status.text = if (s == null || !s.isConnected()) "振動: 未接続（${Routes.LABELS[routeSpin.selectedItemPosition]}）"
                else "振動: ${s.label} に接続中 / 繋がっている機器: " +
                    (s.presentDevices()?.joinToString("・") { Layout.DEVICE_NAMES[it] ?: it } ?: "不明") +
                    " / いま鳴っているモーター $on 個" + if (!engine.enabled) "（再生だけモード）" else ""
            } catch (_: Exception) {
            }
            main.postDelayed(this, 100)
        }
    }

    private fun nudge(d: Double) {
        engine.offset = Math.round((engine.offset + d) * 10) / 10.0
        prefs.edit().putFloat("offset", engine.offset.toFloat()).apply()
        updateOffset()
        LogBus.info("ズレ補正: ${offsetText()}")
    }

    private fun offsetText() = String.format(Locale.JAPAN, "%+.1f 秒", engine.offset)
    private fun updateOffset() { offsetLabel.text = "ズレ補正 ${offsetText()}" }
    private fun fmt(t: Double) = String.format(Locale.JAPAN, "%d:%02d:%02d", (t / 3600).toInt(), (t / 60 % 60).toInt(), (t % 60).toInt())

    // ───────────── ファイル ─────────────
    @Suppress("DEPRECATION")
    private fun pick(req: Int, types: Array<String>) {
        val i = Intent(Intent.ACTION_OPEN_DOCUMENT).apply {
            addCategory(Intent.CATEGORY_OPENABLE)
            type = "*/*"
            putExtra(Intent.EXTRA_MIME_TYPES, types)
        }
        startActivityForResult(i, req)
    }

    @Deprecated("Activity の標準 API を使用")
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        val uri = data?.data ?: return
        if (resultCode != RESULT_OK) return
        try {
            contentResolver.takePersistableUriPermission(uri, Intent.FLAG_GRANT_READ_URI_PERMISSION)
        } catch (_: Exception) {
        }
        guard("ファイルを開く") {
            when (requestCode) {
                REQ_VIDEO -> { prefs.edit().putString("video", uri.toString()).apply(); openVideo(uri) }
                REQ_SCRIPT -> loadScript(uri, quiet = false)
                REQ_SRT -> loadSrt(uri)
            }
        }
    }

    private fun openVideo(uri: Uri) {
        player = null
        video.setVideoURI(uri)
        video.requestFocus()
        LogBus.info("動画: $uri")
    }

    private fun loadScript(uri: Uri, quiet: Boolean) {
        scriptInfo.text = "台本: 読み込み中…"
        Thread {
            try {
                val text = contentResolver.openInputStream(uri)!!.use { it.readBytes().toString(Charsets.UTF_8) }
                val s = Script.parse(text, uri.lastPathSegment ?: "")
                val tl = Timeline(s, layoutData)
                main.post {
                    script = s
                    engine.timeline = tl
                    prefs.edit().putString("script", uri.toString()).apply()
                    val devs = s.events.map { it.device }.distinct().joinToString("・") { Layout.DEVICE_NAMES[it] ?: it }
                    scriptInfo.text = "台本: ${s.movieFile}（${fmt(s.duration)}・イベント ${s.events.size} 件・$devs・ジャンル ${s.preset.ifEmpty { "-" }}）"
                    LogBus.info("台本を読み込みました: ${s.movieFile} / ${s.events.size} 件")
                    checkDuration()
                }
            } catch (e: Exception) {
                main.post {
                    scriptInfo.text = "台本: 読み込めませんでした"
                    if (!quiet) showError("台本を読み込めませんでした",
                        (if (e is ScriptException) e.message + "\n\n" else "") + e.stackTraceToString())
                    else LogBus.warn("前回の台本を開き直せませんでした: ${e.message}")
                }
            }
        }.start()
    }

    private fun loadSrt(uri: Uri) {
        val bytes = contentResolver.openInputStream(uri)!!.use { it.readBytes() }
        val s = Srt.parse(Srt.decode(bytes))
        if (s.size == 0) throw ScriptException("字幕ファイルに字幕が 1 件も見つかりませんでした（SRT 形式か確認してください）。")
        srt = s
        LogBus.info("外部字幕を読み込みました（${s.size} 件）")
    }

    /** 台本と動画の長さが大きく違えば、別の映画の台本の可能性を知らせる。 */
    private fun checkDuration() {
        val s = script ?: return
        val mp = player ?: return
        val d = mp.duration / 1000.0
        if (s.duration > 0 && d > 0 && Math.abs(s.duration - d) > 3.0) {
            showError("動画と台本の長さが違います",
                "動画: ${fmt(d)} / 台本: ${fmt(s.duration)}（台本の元: ${s.movieFile}）\n\n" +
                    "別の映画の台本か、編集版が違う可能性があります。このまま再生はできますが、振動がずれるかもしれません。")
        }
    }

    // ───────────── 音声トラック ─────────────
    private fun audioTracks(mp: MediaPlayer): List<Pair<Int, String>> = try {
        mp.trackInfo.withIndex().filter { it.value.trackType == MediaPlayer.TrackInfo.MEDIA_TRACK_TYPE_AUDIO }
            .map { it.index to (it.value.language ?: "und") }
    } catch (_: Exception) { emptyList() }

    private fun selectDefaultAudio(mp: MediaPlayer) {
        val tracks = audioTracks(mp)
        if (tracks.size > 1) LogBus.info("音声が ${tracks.size} 本あります（" + tracks.joinToString { it.second } +
            "）。既定は 1 本目（通常は元の言語）。「音声の切替」で選べます。")
    }

    private fun chooseAudio() {
        val mp = player ?: throw ScriptException("先に動画を選んでください。")
        val tracks = audioTracks(mp)
        if (tracks.isEmpty()) throw ScriptException("この動画の音声トラック情報を取得できませんでした。")
        AlertDialog.Builder(this).setTitle("音声トラック")
            .setItems(tracks.mapIndexed { i, t -> "${i + 1}: ${langName(t.second)}" }.toTypedArray()) { _, w ->
                guard("音声の切替") { mp.selectTrack(tracks[w].first); LogBus.info("音声を ${langName(tracks[w].second)} にしました") }
            }.show()
    }

    private fun langName(code: String) = try {
        val n = Locale.forLanguageTag(code).getDisplayLanguage(Locale.JAPAN)
        if (n.isNullOrEmpty() || code == "und") "言語不明" else "$n ($code)"
    } catch (_: Exception) { code }

    // ───────────── 振動 ─────────────
    private fun needBlePermissions(): Array<String> {
        val perms = if (Build.VERSION.SDK_INT >= 31)
            arrayOf(Manifest.permission.BLUETOOTH_SCAN, Manifest.permission.BLUETOOTH_CONNECT)
        else arrayOf(Manifest.permission.ACCESS_FINE_LOCATION)
        return perms.filter { checkSelfPermission(it) != PackageManager.PERMISSION_GRANTED }.toTypedArray()
    }

    private fun connect() {
        val route = routeSpin.selectedItemPosition
        if (route == Routes.NONE) {
            sender?.close(); sender = null; engine.sender = null
            LogBus.info("振動なし（再生だけ）にしました")
            return
        }
        if (route == Routes.AUTO || route == Routes.BLE) {
            val need = needBlePermissions()
            if (need.isNotEmpty()) {
                LogBus.info("Bluetooth の使用許可を求めます")
                requestPermissions(need, REQ_PERM)
                return
            }
        }
        status.text = "振動: 接続中…（最大 30 秒ほどかかります）"
        val old = sender
        engine.sender = null
        sender = null
        Thread {
            try { old?.close() } catch (_: Exception) {}
            try {
                val s = Routes.connect(route, this, layoutData, prefs.getString("app_id", "") ?: "",
                    prefs.getString("api_key", "") ?: "", prefs.getInt("frame_ms", 60))
                main.post {
                    sender = s
                    engine.sender = s
                    if (s?.experimental == true)
                        showError("実験的なルートで接続しました",
                            "${s.label} は有志の解析に基づく実験的な実装で、bHaptics 公式の保証外です。\n" +
                                "ベストだけが振動します（腕・足は公式 SDK ルートのみ）。うまく動かない時は公式 SDK ルートをお使いください。")
                }
            } catch (e: Exception) {
                main.post { showError("振動スーツに接続できませんでした", e.message ?: e.stackTraceToString()) }
            }
        }.start()
    }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, grantResults: IntArray) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode != REQ_PERM) return
        if (grantResults.isNotEmpty() && grantResults.all { it == PackageManager.PERMISSION_GRANTED }) connect()
        else if (routeSpin.selectedItemPosition == Routes.AUTO) {
            LogBus.warn("Bluetooth の許可が無いので、公式 SDK ルートだけで接続します")
            routeSpin.setSelection(Routes.SDK)
            connect()
        } else showError("Bluetooth の使用が許可されませんでした",
            "BLE 直接ルートには「付近のデバイス」（Bluetooth）の許可が必要です。\n設定 → アプリ → シネマバイブ → 権限 から許可できます。")
    }

    private fun testVibration() {
        if (sender?.isConnected() != true) throw ScriptException("先に「接続」を押して振動スーツに繋いでください。")
        engine.runTest(Timeline(HapticEngine.testScript(layoutData), layoutData), HapticEngine.TEST_SECONDS)
        LogBus.info("テスト振動: 胸 → 腹の下部 → 背中 → 左腕 → 右腕 → 左足 → 右足（無い機器は飛ばします）")
    }

    private fun refreshPairing() {
        val s = sender as? OfficialSdkSender
            ?: throw ScriptException("「機器を探す」は公式 SDK ルートで接続した後に使えます。\n" +
                "まだ繋がらない場合は、bHaptics Player アプリを開いてスーツをペアリングしてください。")
        s.refreshPairing()
        LogBus.info("bHaptics Player に機器の検索を頼みました")
    }

    // ───────────── 設定・ログ・エラー ─────────────
    private fun showSettings() {
        val box = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL; setPadding(dp(16), dp(8), dp(16), 0) }
        fun field(label: String, value: String, number: Boolean = false): EditText {
            box.addView(TextView(this).apply { text = label })
            return EditText(this).apply {
                setText(value)
                inputType = if (number) InputType.TYPE_CLASS_NUMBER else InputType.TYPE_CLASS_TEXT
                box.addView(this)
            }
        }
        val app = field("bHaptics appId（bHaptics 開発者サイトで無料発行。タブレット内にだけ保存）", prefs.getString("app_id", "") ?: "")
        val key = field("bHaptics apiKey", prefs.getString("api_key", "") ?: "")
        val ms = field("1 回の振動の長さ（ミリ秒、通常 60）", prefs.getInt("frame_ms", 60).toString(), number = true)
        AlertDialog.Builder(this).setTitle("設定").setView(ScrollView(this).apply { addView(box) })
            .setPositiveButton("保存") { _, _ ->
                prefs.edit().putString("app_id", app.text.toString().trim()).putString("api_key", key.text.toString().trim())
                    .putInt("frame_ms", ms.text.toString().toIntOrNull()?.coerceIn(20, 500) ?: 60).apply()
                LogBus.info("設定を保存しました（次の「接続」から反映）")
            }.setNegativeButton("閉じる", null).show()
    }

    private fun copy(text: String) {
        (getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager).setPrimaryClip(ClipData.newPlainText("シネマバイブ", text))
        LogBus.info("クリップボードにコピーしました")
    }

    private fun textDialog(title: String, body: String, onLive: ((TextView) -> Unit)? = null) {
        val tv = TextView(this).apply {
            text = body
            setTextIsSelectable(true)
            setPadding(dp(16), dp(8), dp(16), dp(8))
            typeface = android.graphics.Typeface.MONOSPACE
        }
        onLive?.invoke(tv)
        val dlg = AlertDialog.Builder(this).setTitle(title).setView(ScrollView(this).apply { addView(tv) })
            .setNeutralButton("全文をコピー", null).setPositiveButton("閉じる", null).create()
        dlg.setOnShowListener {
            dlg.getButton(AlertDialog.BUTTON_NEUTRAL).setOnClickListener { copy("$title\n\n${tv.text}") }
        }
        dlg.show()
    }

    /** エラーは全文を窓に出し、「全文をコピー」できるようにする。 */
    fun showError(title: String, detail: String) {
        LogBus.error("$title\n$detail")
        if (isFinishing) return
        textDialog(title, detail)
    }

    private fun showLog() {
        var listener: ((String) -> Unit)? = null
        textDialog("ログ", LogBus.text()) { tv ->
            listener = { line: String -> tv.append("\n" + line) }
            LogBus.subscribe(listener!!)
            tv.addOnAttachStateChangeListener(object : View.OnAttachStateChangeListener {
                override fun onViewAttachedToWindow(v: View) {}
                override fun onViewDetachedFromWindow(v: View) { listener?.let { LogBus.unsubscribe(it) } }
            })
        }
    }

    private inline fun guard(what: String, fn: () -> Unit) {
        try {
            fn()
        } catch (e: ScriptException) {
            showError(what, e.message ?: "")
        } catch (e: Exception) {
            showError("「$what」でエラーが起きました", e.stackTraceToString())
        }
    }

    private fun installCrashHandler() {
        val prev = Thread.getDefaultUncaughtExceptionHandler()
        Thread.setDefaultUncaughtExceptionHandler { t, e ->
            try {
                File(filesDir, CRASH_FILE).writeText("スレッド: ${t.name}\n\n${e.stackTraceToString()}\n\n--- ログ ---\n${LogBus.text()}")
            } catch (_: Exception) {
            }
            prev?.uncaughtException(t, e)
        }
    }
}
