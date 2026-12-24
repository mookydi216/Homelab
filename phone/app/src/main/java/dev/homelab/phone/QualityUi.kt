package dev.homelab.phone

import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.width
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.delay
import org.json.JSONObject

private val QP get() = ThemeState.palette

/** A counter is printed only when it is a real number; 0 from the agent means "not reported". */
private fun qCounter(value: Int, suffix: String = ""): String = if (value > 0) "$value$suffix" else "not reported"

/**
 * Sunshine stream quality, polled every 3 s while this composable is on screen.
 * The agent only reports counters it can actually read from the Sunshine log; when it cannot,
 * we show host/state/game stats and the agent's own hint instead of inventing zeroes.
 */
@Composable
fun StreamQualityPanel(id: String, compact: Boolean = false) {
    var quality by remember(id) { mutableStateOf<JSONObject?>(null) }
    var loadError by remember(id) { mutableStateOf<String?>(null) }
    LaunchedEffect(id) {
        while (true) {
            runCatching { Repo.gamingQuality(id) }
                .onSuccess { quality = it; loadError = null }
                .onFailure { loadError = it.message ?: "Stream quality is unavailable" }
            delay(3_000)
        }
    }
    val q = quality
    val state = q?.optString("state").orEmpty()
    val available = q?.optBoolean("available") == true
    val streaming = state.equals("streaming", true) || state.equals("busy", true)
    val dot = if (streaming && available) Good else if (streaming) Warn else Color.Gray
    val host = q?.optString("host").orEmpty()
    val kbps = q?.optInt("bitrate_kbps") ?: 0
    val latency = q?.optInt("latency_ms") ?: 0
    val dropped = q?.optInt("dropped_frames") ?: 0
    val fps = q?.optInt("fps") ?: 0
    val session = q?.optString("session").orEmpty()

    if (compact) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Dot(dot, 8)
            Spacer(Modifier.width(6.dp))
            val line = when {
                q == null -> "Stream quality: ${loadError ?: "checking…"}"
                !streaming -> "Stream ${state.ifBlank { "idle" }}" + if (available) "" else " · no counters"
                available -> "Streaming · ${qCounter(kbps, " kbps")} · ${qCounter(latency, " ms")} · drop $dropped · ${qCounter(fps, " fps")}"
                else -> "Streaming · host stats only — this Sunshine build does not report stream counters."
            }
            Text(line, fontFamily = FontFamily.Monospace, fontSize = 10.sp, color = QP.mute,
                maxLines = 1, overflow = TextOverflow.Ellipsis)
        }
    } else {
        Panel {
            PanelHead("Stream quality", when {
                q == null -> "…"
                streaming && available -> "Live"
                streaming -> "No counters"
                else -> state.ifBlank { "Idle" }
            }, dot, small = true)
            if (q == null) {
                Lbl(loadError ?: "Checking Sunshine stream counters…", mono = true)
            } else if (available) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Dot(dot, 8)
                    Spacer(Modifier.width(6.dp))
                    Mono("State ${state.ifBlank { "unknown" }}", color = dot)
                }
                Mono("Bitrate ${qCounter(kbps, " kbps")} · Latency ${qCounter(latency, " ms")}", color = QP.text)
                Mono("Dropped $dropped · FPS ${qCounter(fps, " fps")}" +
                    if (session.isBlank()) "" else " · Session $session", color = QP.text)
                val source = q.optString("source")
                Mono(listOfNotNull(
                    host.takeIf { it.isNotBlank() }?.let { "Host $it" },
                    source.takeIf { it.isNotBlank() }?.let { "Source $it" },
                ).joinToString(" · "), color = QP.mute)
            } else {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Dot(dot, 8)
                    Spacer(Modifier.width(6.dp))
                    Text("Host stats only — this Sunshine build does not report stream counters.",
                        fontFamily = FontFamily.Monospace, fontSize = 11.sp, color = Warn, maxLines = 2)
                }
                Mono("State ${state.ifBlank { "unknown" }} · Game ${q.optString("game").ifBlank { "none" }}", color = QP.text)
                val gpu = q.optJSONObject("pc")?.optJSONObject("gpu")
                if (gpu != null) {
                    val bits = buildList {
                        gpu.optString("name").takeIf { it.isNotBlank() }?.let { add(it) }
                        val util = gpu.optInt("util", -1)
                        if (util >= 0) add("$util%")
                        val used = gpu.optInt("mem_used", -1)
                        val total = gpu.optInt("mem_total", -1)
                        if (used >= 0 && total >= 0) add("VRAM $used/$total MB") else if (used >= 0) add("VRAM $used MB")
                        val watts = gpu.optInt("power_w", -1)
                        if (watts >= 0) add("$watts W")
                    }
                    if (bits.isNotEmpty()) Mono("PC GPU: ${bits.joinToString(" · ")}", color = QP.text)
                }
                val hint = q.optString("hint")
                if (hint.isNotBlank()) Text(hint, fontFamily = FontFamily.Monospace, fontSize = 11.sp, color = QP.mute)
            }
        }
    }
}
