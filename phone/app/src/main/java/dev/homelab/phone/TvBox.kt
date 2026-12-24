package dev.homelab.phone

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.OutlinedTextField
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.lifecycle.Lifecycle
import androidx.compose.ui.platform.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import org.json.JSONObject

private val P get() = ThemeState.palette

/** "12:40", "1:38:00". */
internal fun tvBoxClock(s: Double): String {
    val t = s.toLong().coerceAtLeast(0)
    return if (t >= 3600) "%d:%02d:%02d".format(t / 3600, t / 60 % 60, t % 60) else "%d:%02d".format(t / 60, t % 60)
}

/** The line under the card's title, from GET /v1/tv/stick. */
internal fun tvBoxLine(o: JSONObject): String {
    val name = o.optString("name").ifBlank { "TV box" }
    if (!o.optBoolean("online")) return "$name doesn't answer. Is it switched on and on the home Wi-Fi?"
    val title = if (o.isNull("title")) "" else o.optString("title")
    if (title.isBlank() && !o.optBoolean("playing")) return "$name · nothing playing"
    val at = o.optDouble("pos_s", -1.0); val of = o.optDouble("dur_s", -1.0)
    return "$name · ${if (o.optBoolean("paused")) "paused" else "playing"}" + (if (title.isBlank()) "" else " “$title”") +
        if (at >= 0 && of > 0) " · ${tvBoxClock(at)} of ${tvBoxClock(of)}" else ""
}

internal fun tvBoxCode(typed: String) = typed.filter { it in '0'..'9' }.take(6)

/**
 * 2026-12-19 (owner: "see it through the server on the phone app and connect to it with a simple password it shows on the web
 * page"): the Orange Pi TV box on the TV & console page. Find it on the home network, type its 6-digit code, then control it.
 */
@Composable
fun TvBoxCard(id: String, onChanged: () -> Unit) {
    val scope = rememberCoroutineScope()
    val life = LocalLifecycleOwner.current
    var box by remember(id) { mutableStateOf<JSONObject?>(null) }
    var found by remember(id) { mutableStateOf<List<JSONObject>?>(null) }
    var searching by remember(id) { mutableStateOf(false) }
    var pairing by remember(id) { mutableStateOf<JSONObject?>(null) }
    var code by remember(id) { mutableStateOf("") }
    var busy by remember(id) { mutableStateOf(false) }
    var err by remember(id) { mutableStateOf<String?>(null) }
    var tick by remember(id) { mutableStateOf(0) }

    fun say(e: Throwable) { err = friendlyError(e).replaceFirstChar { it.uppercase() } }
    fun search() {
        if (searching) return
        searching = true; err = null
        scope.launch {
            // a paired box that got another address from the router is found again by the same search
            if (box?.optBoolean("configured") == true && box?.optBoolean("online") == false)
                runCatching { Repo.tvStickFind(id) }.onSuccess { box = it; onChanged() }
            runCatching { Repo.tvBoxScan(id)?.optJSONArray("boxes").objects() }.onSuccess { found = it }.onFailure { say(it) }
            searching = false
        }
    }
    fun send(command: String) {
        if (busy) return
        busy = true; err = null
        scope.launch {
            runCatching { Repo.tvControl(id, JSONObject().put("command", command).put("device", "stick").put("source", "movie")) }.onFailure { say(it) }
            busy = false; tick++
        }
    }

    LaunchedEffect(id, life, tick) {
        life.lifecycle.repeatOnLifecycle(Lifecycle.State.RESUMED) {
            while (true) {
                runCatching { Repo.tvStick(id) }.onSuccess { box = it ?: box }
                if (box != null && box?.optBoolean("online") != true && found == null) search()
                delay(if (box?.optBoolean("playing") == true) 5_000 else 15_000)
            }
        }
    }

    val b = box
    val online = b?.optBoolean("online") == true
    val want = pairing
    Panel {
        if (want != null) {
            PanelHead("Pair ${want.optString("name")}")
            Text("Type the 6-digit code from the setup page. It is also on the TV.", fontSize = 13.sp, color = P.mute)
            Spacer(Modifier.height(8.dp))
            OutlinedTextField(code, { code = tvBoxCode(it); err = null }, singleLine = true, enabled = !busy, modifier = Modifier.fillMaxWidth(),
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                textStyle = TextStyle(fontSize = 28.sp, letterSpacing = 8.sp, textAlign = TextAlign.Center, fontFamily = FontFamily.Monospace,
                    fontWeight = FontWeight.Bold, color = P.text))
            err?.let { Text(it, fontSize = 13.sp, color = Bad) }
            Spacer(Modifier.height(8.dp))
            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                HlButton(if (busy) "Pairing…" else "Pair", fill = true, small = true, enabled = !busy && code.length == 6) {
                    busy = true; err = null
                    scope.launch {
                        runCatching { Repo.tvBoxPair(id, want.optString("url"), code) }
                            .onSuccess { box = it; pairing = null; code = ""; found = null; tick++; onChanged() }.onFailure { say(it) }
                        busy = false
                    }
                }
                HlButton("Cancel", small = true, enabled = !busy) { pairing = null; code = ""; err = null }
            }
            return@Panel
        }
        PanelHead("TV box", when { b == null -> "…"; online -> "Online"; b.optBoolean("configured") -> "Offline"; else -> "Not paired" }, if (online) P.acc else P.mute)
        if (b?.optBoolean("configured") == true) Text(tvBoxLine(b), fontSize = 13.sp, color = P.mute)
        if (online) {
            Spacer(Modifier.height(8.dp))
            Row(Modifier.fillMaxWidth().sideScroll(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                val paused = b?.optBoolean("paused") == true
                HlButton(if (paused) "Resume" else "Pause", small = true, enabled = !busy) { send(if (paused) "resume" else "Pause") }
                HlButton("Stop", small = true, enabled = !busy) { send("Stop") }
                HlButton("Vol −", small = true, enabled = !busy) { send("VolumeDown") }
                HlButton("Vol +", small = true, enabled = !busy) { send("VolumeUp") }
            }
        } else {
            Text(when {
                searching -> "Looking for boxes on your home network…"
                found.isNullOrEmpty() -> "No box found. Switch it on and finish its Wi-Fi setup page first."
                else -> "Boxes found on your home network"
            }, fontSize = 13.sp, color = P.mute)
            found.orEmpty().forEach { f ->
                Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                    Column(Modifier.weight(1f)) {
                        Text(f.optString("name"), fontSize = 15.sp, color = P.text)
                        Text(f.optString("url").substringAfter("://").substringBefore(":") + " · " + when {
                            f.optBoolean("pairing") -> "ready to pair"; f.optBoolean("mine") -> "paired"; else -> "paired with another server" }, fontSize = 12.sp, color = P.mute)
                    }
                    if (f.optBoolean("pairing")) HlButton("Pair", fill = true, small = true) { pairing = f; code = ""; err = null }
                }
            }
            Spacer(Modifier.height(6.dp))
            HlButton("Search again", small = true, enabled = !searching) { search() }
        }
        err?.let { Text(it, fontSize = 13.sp, color = Bad) }
    }
}
