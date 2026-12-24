@file:OptIn(ExperimentalMaterial3Api::class)

package dev.homelab.phone

import androidx.compose.foundation.gestures.detectDragGestures
import androidx.compose.ui.input.pointer.pointerInput
import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.AudioTrack
import android.media.MediaRecorder
import android.speech.tts.TextToSpeech
import java.util.Locale
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.OutlinedTextField
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.core.content.ContextCompat
import androidx.navigation.NavHostController
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import kotlin.math.abs
import kotlin.math.sqrt

private val P get() = ThemeState.palette

/**
 * Own surround sound (owner request 2026-11-21). A 3-D room of speakers with real positions/distance, objects,
 * automatic calibration by walking the room with the phone microphone, and music played to several outputs at
 * once (Google Home/Chromecast AND a connected Bluetooth speaker) so sound is not stuck on one side.
 */
@Composable
fun SurroundScreen(id: String, nav: NavHostController) {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    var state by keptState<JSONObject?>("SurroundUi.SurroundScreen.state:$id", null)
    var msg by remember { mutableStateOf<String?>(null) }
    var toneLabel by remember { mutableStateOf<String?>(null) }
    var busy by remember { mutableStateOf(false) }
    var query by remember { mutableStateOf("") }
    var items by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var measuring by remember { mutableStateOf(false) }
    var objLabel by remember { mutableStateOf("") }
    var objAbsorb by remember { mutableStateOf("") }

    val settings = state?.optJSONObject("settings") ?: state

    fun reload() {
        scope.launch {
            runCatching { state = Repo.surroundState(id) }
                .onFailure { msg = it.message ?: "Could not reach the server" }
        }
    }
    fun act(block: suspend () -> Unit) {
        busy = true
        scope.launch {
            runCatching { block() }.onFailure { msg = it.message ?: "That didn't work" }
            busy = false
            reload()
        }
    }

    LaunchedEffect(id) { reload() }
    DisposableEffect(Unit) { onDispose { TestTone.dispose() } }   // no tone survives leaving the screen
    LaunchedEffect(id, query) {
        val term = query.trim()
        if (term.length < 2) { items = emptyList(); return@LaunchedEffect }
        delay(450)
        attempt {   // typing on cancels this search; that is not an error to show
            items = Repo.jfItems(id, "", term, "Audio", 0, "SortName")?.optJSONArray("items").objects().take(30)
        }.onFailure { msg = it.message ?: "Could not search Jellyfin" }
    }

    val micPermission = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
        if (!granted) msg = "Microphone permission is needed to calibrate by walking the room."
    }

    /** Play a chirp and listen with the phone mic; return arrival ms (+ cross-correlation) and level dB. */
    fun measureWithMic(speaker: String) {
        if (ContextCompat.checkSelfPermission(ctx, Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
            micPermission.launch(Manifest.permission.RECORD_AUDIO); return
        }
        measuring = true
        msg = "Recording calibration chirp… hold the phone still at the listening spot."
        scope.launch {
            val result = runCatching { withContext(Dispatchers.Default) { MicCal.measure() } }.getOrElse {
                JSONObject().put("error", it.message ?: "Mic measurement failed")
            }
            measuring = false
            if (result.has("error")) {
                msg = "Mic: ${result.optString("error")}"
            } else {
                val body = JSONObject().put("measurements", JSONArray().put(
                    JSONObject().put("speaker", speaker)
                        .put("arrival_ms", result.optDouble("arrival_ms"))
                        .put("level_db", result.optDouble("level_db"))
                        .put("confidence", result.optDouble("confidence"))))
                act { Repo.surroundCalibrate(id, body); msg = "Calibrated $speaker from the phone mic." }
            }
        }
    }

    Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(horizontal = 16.dp)) {
        HlBackHeader("Surround sound", { nav.popBackStack() }, kicker = "ROOM · SPEAKERS")
        Spacer(Modifier.height(4.dp))
        msg?.let { Text(it, fontSize = 12.sp, color = P.text) }

        // ---- room map: top-down, speakers + objects + listener, sized from the room dimensions
        GroupLbl("Room · top-down (metres)")
        Panel {
            val room = state?.optJSONObject("room")
            val w = (room?.optDouble("width") ?: 5.0).toFloat().coerceIn(1f, 30f)
            val d = (room?.optDouble("depth") ?: 4.5).toFloat().coerceIn(1f, 30f)
            val metrics = state?.optJSONArray("metrics").objects()
            val objects = state?.optJSONArray("objects").objects()
            RoomMap(w, d, metrics, objects) { sid, pos ->
                act { Repo.surroundSpeaker(id, JSONObject().put("id", sid).put("position", pos)) }
            }
            Lbl("Room $w × $d m · front is up · drag a speaker to move it · coloured dots are calibrated speakers", mono = true)
        }

        // ---- layout presets
        GroupLbl("Speaker layout")
        Panel {
            PanelHead("Arrangement", state?.optString("layout") ?: "…", P.acc)
            ChipRow {
                (state?.optJSONArray("layouts").strings()
                    .ifEmpty { listOf("stereo", "5.0", "5.1", "7.1", "5.1.2") }).forEach { l ->
                    HlChip(l, l == state?.optString("layout")) { act { Repo.surroundLayout(id, l) } }
                }
            }
            Lbl("Seeds real x/y/z positions you can then drag/tune. 5.1.2 adds height speakers.", mono = true)
        }

        // ---- per-speaker distance / delay / gain + phone-mic calibration
        GroupLbl("Speakers · distance & calibration")
        if ((state?.optJSONArray("metrics")?.length() ?: 0) == 0) Hint("Pick a layout above to place speakers around the room.")
        Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
            state?.optJSONArray("metrics").objects().forEach { m ->
                val sid = m.optString("id")
                val calibrated = m.optBoolean("measured")
                Panel {
                    PanelHead("${m.optString("label")} (${m.optString("role")})",
                        if (calibrated) "mic ✓" else "auto", if (calibrated) P.good else P.mute, small = true)
                    Lbl("${m.optDouble("distance_m")} m · ${m.optDouble("azimuth_deg")}° · delay ${m.optDouble("delay_ms")} ms · gain ${m.optDouble("gain_db")} dB", mono = true)
                    Row(Modifier.fillMaxWidth().sideScroll(),
                        horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        HlButton("Calibrate with mic", small = true, enabled = !measuring) {
                            measureWithMic(sid)
                        }
                        HlButton("Move", small = true) {
                            act {
                                // nudge 0.25 m toward the back - fine-tune by repeating
                                val cur = m.optJSONArray("position")
                                val next = JSONArray()
                                for (i in 0 until (cur?.length() ?: 3)) next.put(cur!!.optDouble(i))
                                next.put(1, next.optDouble(1) + 0.25)
                                Repo.surroundSpeaker(id, JSONObject().put("id", sid).put("position", next))
                            }
                        }
                        HlButton("Remove", small = true) { act { Repo.surroundSpeaker(id, JSONObject().put("id", sid).put("action", "remove")) } }
                    }
                }
            }
        }
        if (measuring) Lbl("Listening for chirp…", color = P.acc)

        // ---- tone generator: quick way to check wiring / levels without a calibration walk
        GroupLbl("Test tones")
        Panel {
            Lbl("Continuous tones and a channel sweep. Phone volume sets the level; Stop cuts any tone at once.", mono = true)
            Row(Modifier.fillMaxWidth().sideScroll(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                HlButton("80 Hz", small = true) { TestTone.play(ctx, TestTone.Kind.SINE_80) { toneLabel = it } }
                HlButton("440 Hz", small = true) { TestTone.play(ctx, TestTone.Kind.SINE_440) { toneLabel = it } }
                HlButton("1 kHz", small = true) { TestTone.play(ctx, TestTone.Kind.SINE_1K) { toneLabel = it } }
                HlButton("Pink noise", small = true) { TestTone.play(ctx, TestTone.Kind.PINK) { toneLabel = it } }
            }
            Spacer(Modifier.height(6.dp))
            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                HlButton("Channel sweep", small = true) { TestTone.sweep(ctx) { toneLabel = it } }
                HlButton("Stop", small = true) { TestTone.stop(); toneLabel = "Tone stopped" }
            }
            toneLabel?.let { Lbl(it, color = P.acc) }
            Lbl("Sweep tries 5.1; if the phone cannot open it, it falls back to stereo and speaks the channel name.", mono = true)
        }

        // ---- objects (reflectors/absorbers) for the 3-D model
        GroupLbl("Objects in the room")
        Panel {
            Lbl("Walls, curtains, a sofa: absorb sound between a speaker and the listener.", mono = true)
            Row(verticalAlignment = Alignment.CenterVertically) {
                OutlinedTextField(objLabel, { objLabel = it }, label = { Text("Label") }, singleLine = true,
                    modifier = Modifier.weight(1f))
                Spacer(Modifier.width(6.dp))
                OutlinedTextField(objAbsorb, { objAbsorb = it }, label = { Text("Absorb dB") }, singleLine = true,
                    modifier = Modifier.width(88.dp))
            }
            HlButton("Add object at room centre", small = true) {
                val a = objAbsorb.toDoubleOrNull() ?: 6.0
                act {
                    Repo.surroundObject(id, JSONObject().put("label", objLabel.ifBlank { "Object" })
                        .put("position", JSONArray(listOf(0, 0, 1.2)))
                        .put("size", JSONArray(listOf(1.5, 0.3, 1.5))).put("absorption", a))
                    objLabel = ""; objAbsorb = ""
                }
            }
            Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                state?.optJSONArray("objects").objects().forEach { o ->
                    ListRow(o.optString("label"), "${o.optDouble("absorption")} dB absorb") {
                        act { Repo.surroundObject(id, JSONObject().put("id", o.optString("id")).put("action", "remove")) }
                    }
                }
            }
        }

        // ---- DSP plan from the server
        GroupLbl("DSP plan")
        Panel {
            val plan = state?.optJSONObject("plan")
            Lbl("Channels: ${plan?.optInt("channels") ?: 0} · ffmpeg: ${if (state?.optJSONObject("capabilities")?.optBoolean("ffmpeg") == true) "ready" else "missing"}", mono = true)
            plan?.optString("filter").orEmpty().takeIf { it.isNotBlank() }?.let { Lbl(it, mono = true) }
            state?.optJSONObject("capabilities")?.optString("hint").orEmpty().takeIf { it.isNotBlank() }?.let { Lbl(it, mono = true) }
        }

        // ---- multi-output music: Google Home AND Bluetooth speaker together
        GroupLbl("Play music to every speaker")
        Panel {
            val devices = state?.optJSONArray("devices").objects()
            if (devices.isNullOrEmpty()) Hint("No audio device online. Open Jellyfin on the Google Home / Bluetooth speaker once, then check again.")
            devices?.forEach { d ->
                val kind = d.optString("audio_kind")
                val icon = if (kind == "google_home") "🔊" else if (kind == "speaker") "🔈" else "▫"
                Text("$icon ${d.optString("name")} · ${kind.replace('_', ' ')}", fontSize = 12.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
            }
            Lbl("Tick devices on the server page; the phone sends the same song to all of them at once.", mono = true)
        }

        GroupLbl("Choose a song")
        SearchField(query, { query = it }, label = { Text("Search music on Jellyfin") }, singleLine = true,
            modifier = Modifier.fillMaxWidth())
        Column(verticalArrangement = Arrangement.spacedBy(2.dp)) {
            items.take(12).forEach { itm ->
                ListRow(itm.optString("name"), itm.optString("album") ) {
                    act {
                        val all = JSONArray()
                        state?.optJSONArray("devices").objects().forEach { d -> all.put(d.optString("id")) }
                        Repo.surroundPlay(id, JSONObject().put("item", itm.optString("id"))
                            .put("title", itm.optString("name")).put("devices", all))
                        msg = "Playing “${itm.optString("name")}” on ${all.length()} device(s)."
                    }
                }
            }
        }

        val playing = state?.optJSONObject("now_playing")
        if ((playing?.length() ?: 0) > 0 && playing?.optString("item")?.isNotBlank() == true) {
            GroupLbl("Now playing")
            Panel {
                PanelHead(playing.optString("title").ifBlank { "Music" }, "${playing.optJSONArray("devices")?.length() ?: 0} devices", P.good)
                Row(Modifier.fillMaxWidth().sideScroll(),
                    horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    HlButton("Pause", small = true) { act { Repo.surroundControl(id, JSONObject().put("command", "pause")) } }
                    HlButton("Resume", small = true) { act { Repo.surroundControl(id, JSONObject().put("command", "resume")) } }
                    HlButton("Vol −", small = true) { act { Repo.surroundControl(id, JSONObject().put("command", "volume").put("value", 35)) } }
                    HlButton("Vol +", small = true) { act { Repo.surroundControl(id, JSONObject().put("command", "volume").put("value", 70)) } }
                    HlButton("Stop all", small = true) { act { Repo.surroundOff(id) } }
                }
            }
        }
        if (busy) Lbl("Working…", color = P.acc)
        Spacer(Modifier.height(20.dp))
    }
}

@Composable
private fun RoomMap(width: Float, depth: Float, speakers: List<JSONObject>, objects: List<JSONObject>,
                    onMove: (String, JSONArray) -> Unit = { _, _ -> }) {
    // 2026-12-07 (owner: "add dragging the positions"): press a speaker dot and drag it; it is saved when you let go.
    var dragId by remember { mutableStateOf<String?>(null) }
    var dragAt by remember { mutableStateOf(Offset.Zero) }
    val accent = P.acc
    val good = P.good
    val warn = P.warn
    val line = P.line
    val mute = P.mute
    Canvas(Modifier.fillMaxWidth().height(210.dp).pointerInput(speakers, width, depth) {
        val pad = 18.dp.toPx()
        val sx = (size.width - pad * 2) / width
        val sy = (size.height - pad * 2) / depth
        fun at(s: JSONObject): Offset? = s.optJSONArray("position")?.let { p ->
            Offset(pad + (p.optDouble(0).toFloat() + width / 2) * sx, pad + (depth / 2 - p.optDouble(1).toFloat()) * sy)
        }
        detectDragGestures(
            onDragStart = { start ->
                val hit = speakers.mapNotNull { s -> at(s)?.let { s to (it - start).getDistance() } }.minByOrNull { it.second }
                if (hit != null && hit.second < 36.dp.toPx()) { dragId = hit.first.optString("id"); dragAt = at(hit.first)!! }
            },
            onDrag = { change, amount -> if (dragId != null) { change.consume(); dragAt += amount } },
            onDragEnd = {
                val sid = dragId ?: return@detectDragGestures
                val sp = speakers.firstOrNull { it.optString("id") == sid }
                val old = sp?.optJSONArray("position")
                val x = ((dragAt.x - pad) / sx - width / 2).coerceIn(-width / 2, width / 2)
                val y = (depth / 2 - (dragAt.y - pad) / sy).coerceIn(-depth / 2, depth / 2)
                val next = JSONArray().put(Math.round(x * 100) / 100.0).put(Math.round(y * 100) / 100.0)
                for (i in 2 until (old?.length() ?: 0)) next.put(old!!.optDouble(i))   // keep the height
                dragId = null
                onMove(sid, next)
            },
            onDragCancel = { dragId = null },
        )
    }) {
        val pad = 18.dp.toPx()
        val sx = (size.width - pad * 2) / width
        val sy = (size.height - pad * 2) / depth
        fun px(x: Double) = pad + (x.toFloat() + width / 2) * sx
        fun py(y: Double) = pad + (depth / 2 - y.toFloat()) * sy   // front (-y) at top
        // room boundary
        drawRect(line, Offset(pad, pad), androidx.compose.ui.geometry.Size(width * sx, depth * sy), style = androidx.compose.ui.graphics.drawscope.Stroke(2.dp.toPx()))
        // listener at centre
        val cx = px(0.0); val cy = py(0.0)
        drawCircle(good, radius = 9.dp.toPx(), center = Offset(cx, cy))
        drawLine(good, Offset(cx, cy), Offset(cx, cy - 22.dp.toPx()), strokeWidth = 2.dp.toPx())
        // objects
        objects.forEach { o ->
            val p = o.optJSONArray("position") ?: return@forEach
            drawRect(warn.copy(alpha = 0.35f), Offset(px(p.optDouble(0)) - 10.dp.toPx(), py(p.optDouble(1)) - 10.dp.toPx()),
                androidx.compose.ui.geometry.Size(20.dp.toPx(), 20.dp.toPx()))
        }
        // speakers + a line to the listener
        speakers.forEach { s ->
            val p = s.optJSONArray("position") ?: return@forEach
            val dragged = s.optString("id") == dragId
            val x = if (dragged) dragAt.x else px(p.optDouble(0)); val y = if (dragged) dragAt.y else py(p.optDouble(1))
            val c = if (s.optBoolean("measured")) good else accent
            drawLine(c.copy(alpha = 0.35f), Offset(x, y), Offset(cx, cy), strokeWidth = 1.dp.toPx())
            drawCircle(c, radius = 7.dp.toPx(), center = Offset(x, y))
            drawCircle(Color.Black, radius = 2.dp.toPx(), center = Offset(x, y))
        }
    }
}

/** Real phone-mic calibration: play a linear chirp, record it, cross-correlate for arrival time and level. */
private object MicCal {
    private const val RATE = 48000
    private const val DUR_MS = 500
    private const val N = RATE * DUR_MS / 1000

    fun measure(): JSONObject {
        val chirp = FloatArray(N) { i ->
            val t = i.toFloat() / RATE
            val secs = DUR_MS / 1000f
            kotlin.math.sin(2 * kotlin.math.PI * (300f * t + (3200f - 300f) * t * t / (2 * secs))).toFloat() * 0.5f
        }
        val pcm = ShortArray(N) { i -> (chirp[i] * 32767).toInt().toShort() }
        val player = AudioTrack.Builder()
            .setAudioFormat(AudioFormat.Builder().setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                .setSampleRate(RATE).setChannelMask(AudioFormat.CHANNEL_OUT_MONO).build())
            .setBufferSizeInBytes(N * 2).setTransferMode(AudioTrack.MODE_STATIC).build()
        player.write(pcm, 0, N)
        val minBuf = AudioRecord.getMinBufferSize(RATE, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT)
        val rec = AudioRecord(MediaRecorder.AudioSource.MIC, RATE, AudioFormat.CHANNEL_IN_MONO,
            AudioFormat.ENCODING_PCM_16BIT, maxOf(minBuf, N * 2))
        try {
            rec.startRecording()
            player.play()
            val captured = ShortArray(N)
            var read = 0
            val deadline = System.currentTimeMillis() + DUR_MS + 1200
            while (read < N && System.currentTimeMillis() < deadline) {
                val n = rec.read(captured, read, N - read)
                if (n <= 0) break
                read += n
            }
            player.stop()
            rec.stop()
            if (read < N / 2) throw IllegalStateException("microphone didn't capture enough audio")
            // cross-correlate the first 6000 samples of chirp against the capture to find the lag (arrival)
            val ref = chirp.copyOfRange(0, minOf(6000, chirp.size))
            var bestLag = 0; var best = -1f
            val window = minOf(read - ref.size, 12000).coerceAtLeast(1)
            for (lag in 0 until window) {
                var sum = 0f
                var i = 0
                while (i < ref.size) { sum += ref[i] * captured[lag + i]; i++ }
                if (sum > best) { best = sum; bestLag = lag }
            }
            val arrivalMs = bestLag.toDouble() / RATE * 1000.0
            var power = 0.0
            var j = 0
            while (j < read) { power += captured[j].toDouble() * captured[j]; j++ }
            val rms = sqrt(power / read)
            val levelDb = 20 * kotlin.math.log10((rms / 32767.0).coerceAtLeast(1e-6))
            val norm = (best / (ref.indices.sumOf { (chirp[it] * chirp[it]).toDouble() }.coerceAtLeast(1e-6))).toFloat()
            return JSONObject().put("arrival_ms", arrivalMs)
                .put("level_db", levelDb)
                .put("confidence", norm.toDouble().coerceIn(0.0, 1.0))
        } finally {
            try { rec.release() } catch (_: Exception) {}
            try { player.release() } catch (_: Exception) {}
        }
    }
}

/**
 * Speaker wiring / level test tones, generated as PCM in the app (no files, no server). Continuous tones loop until
 * Stop; the sweep plays one short burst per channel. 5.1 is tried first and stereo is the honest fallback; an Android
 * downmix may still send a "surround" channel to the stereo speakers, so the sweep also speaks each channel name.
 */
private object TestTone {
    enum class Kind { SINE_80, SINE_440, SINE_1K, PINK }

    private const val RATE = 48000
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    @Volatile private var running = false
    private var job: Job? = null
    private var track: AudioTrack? = null
    private var tts: TextToSpeech? = null
    private var pendingLabel: String? = null

    private fun sine(hz: Int): ShortArray {
        val n = RATE   // one second
        return ShortArray(n) { i -> (kotlin.math.sin(2.0 * Math.PI * hz * i / RATE) * 12000.0).toInt().toShort() }
    }

    /** Pink-ish noise: a sum of leaky integrators (Voss-McCartney style) with a sane peak. */
    private fun pink(): ShortArray {
        val n = RATE
        val out = ShortArray(n)
        var b0 = 0f; var b1 = 0f; var b2 = 0f; var b3 = 0f; var b4 = 0f; var b5 = 0f; var b6 = 0f
        for (i in 0 until n) {
            val w = kotlin.random.Random.nextFloat() * 2f - 1f
            b0 = 0.99886f * b0 + w * 0.0555179f
            b1 = 0.99332f * b1 + w * 0.0750759f
            b2 = 0.96900f * b2 + w * 0.1538520f
            b3 = 0.86650f * b3 + w * 0.3104856f
            b4 = 0.55000f * b4 + w * 0.5329522f
            b5 = -0.7616f * b5 - w * 0.0168980f
            val v = (b0 + b1 + b2 + b3 + b4 + b5 + b6 + w * 0.5362f) * 0.11f
            b6 = w * 0.115926f
            out[i] = (v.coerceIn(-1f, 1f) * 12000f).toInt().toShort()
        }
        return out
    }

    private fun build(mask: Int, frames: Int): AudioTrack {
        val t = AudioTrack.Builder()
            .setAudioFormat(AudioFormat.Builder().setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                .setSampleRate(RATE).setChannelMask(mask).build())
            .setBufferSizeInBytes(frames * 2 * (if (mask == AudioFormat.CHANNEL_OUT_5POINT1) 6 else if (mask == AudioFormat.CHANNEL_OUT_STEREO) 2 else 1))
            .setTransferMode(AudioTrack.MODE_STREAM).build()
        if (t.state != AudioTrack.STATE_INITIALIZED) { t.release(); throw IllegalStateException("audio output unavailable") }
        return t
    }

    /** A label is useful even when no TTS engine is installed - the UI shows it too. */
    private fun ensureTts(ctx: Context) {
        if (tts != null) return
        try {
            tts = TextToSpeech(ctx.applicationContext) { status ->
                if (status == TextToSpeech.SUCCESS) {
                    runCatching { tts?.setLanguage(Locale.getDefault()) }
                    pendingLabel?.let { say(it) }
                }
            }
        } catch (_: Exception) { tts = null }
    }

    private fun say(label: String) {
        pendingLabel = label
        runCatching { tts?.speak(label, TextToSpeech.QUEUE_FLUSH, null, "homelab-tone") }
    }

    /** Continuous tone or pink noise, looping a one-second buffer until Stop. */
    fun play(ctx: Context, kind: Kind, onStep: (String) -> Unit) {
        stop()
        val pcm = when (kind) {
            Kind.SINE_80 -> sine(80)
            Kind.SINE_440 -> sine(440)
            Kind.SINE_1K -> sine(1000)
            Kind.PINK -> pink()
        }
        val label = when (kind) {
            Kind.SINE_80 -> "80 Hz tone"; Kind.SINE_440 -> "440 Hz tone"
            Kind.SINE_1K -> "1 kHz tone"; Kind.PINK -> "Pink noise"
        }
        onStep("$label playing")
        running = true
        val t = runCatching { build(AudioFormat.CHANNEL_OUT_MONO, pcm.size) }.getOrElse {
            running = false; onStep("Audio output unavailable: ${it.message ?: "no output"}"); return
        }
        track = t
        t.play()
        job = scope.launch {
            try {
                while (isActive && running) t.write(pcm, 0, pcm.size)
            } catch (_: Exception) {
                withContext(kotlinx.coroutines.Dispatchers.Main) { onStep("Tone stopped (audio output closed)") }
            }
        }
    }

    /** Left, Right, Center, LFE, Left surround, Right surround - one burst each. */
    fun sweep(ctx: Context, onStep: (String) -> Unit) {
        stop()
        ensureTts(ctx)
        val names = listOf("Left", "Right", "Center", "LFE", "Left surround", "Right surround")
        val hz = listOf(440, 440, 440, 80, 440, 440)
        running = true
        job = scope.launch {
            var surround = true
            val t = runCatching { build(AudioFormat.CHANNEL_OUT_5POINT1, RATE * 6) }.getOrElse {
                surround = false
                runCatching { build(AudioFormat.CHANNEL_OUT_STEREO, RATE * 2) }.getOrElse {
                    running = false
                    withContext(Dispatchers.Main) { onStep("Audio output unavailable: ${it.message ?: "no output"}") }
                    return@launch
                }
            }
            track = t
            t.play()
            names.forEachIndexed { ch, name ->
                if (!isActive || !running) return@forEachIndexed
                val label = name + if (surround) "" else " (stereo fallback)"
                withContext(Dispatchers.Main) { onStep("$label — listen now") }
                say(if (surround) name else "$name, stereo fallback")
                val one = sine(hz[ch])
                val frames = if (surround) ShortArray(one.size * 6) else ShortArray(one.size * 2)
                for (i in one.indices) {
                    if (surround) frames[i * 6 + ch] = one[i]
                    else {
                        // Center and LFE go to both stereo channels; surrounds fold into their nearest side.
                        if (ch == 0 || ch == 4) frames[i * 2] = one[i]
                        if (ch == 1 || ch == 5) frames[i * 2 + 1] = one[i]
                        if (ch == 2 || ch == 3) { frames[i * 2] = one[i]; frames[i * 2 + 1] = one[i] }
                    }
                }
                t.write(frames, 0, frames.size)
                delay(250)   // a short gap so the next speaker is unmistakable
            }
            withContext(Dispatchers.Main) { onStep("Sweep finished") }
        }
    }

    fun stop() {
        running = false
        job?.cancel()
        job = null
        track?.let { runCatching { if (it.state == AudioTrack.STATE_INITIALIZED) it.stop() }; runCatching { it.release() } }
        track = null
    }

    /** Release the TTS engine too (called when the screen is disposed). */
    fun dispose() {
        stop()
        tts?.let { runCatching { it.shutdown() } }
        tts = null
        pendingLabel = null
    }
}
