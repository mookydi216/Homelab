package dev.homelab

import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import androidx.wear.compose.material.Chip
import androidx.wear.compose.material.ChipDefaults
import androidx.wear.compose.material.CompactChip
import androidx.wear.compose.material.ListHeader
import androidx.wear.compose.material.Text
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

/**
 * Remote control for the phone's listen-to-book playback (owner request, 2026-11-10: "control
 * trough the watch app of the audiobook running on the phone"). The watch and phone never talk to
 * each other directly - both just talk to this server, which relays status and commands between
 * them (see agent/listen_control.py, phone's ReadAloudService) - the same pattern this app already
 * uses everywhere else, nothing Bluetooth-specific needed.
 */
@Composable
fun ListenScreen(id: String, nav: NavHostController) {
    val scope = rememberCoroutineScope()
    var playing by remember { mutableStateOf(false) }
    var paused by remember { mutableStateOf(false) }
    var title by remember { mutableStateOf("") }
    var sending by remember { mutableStateOf(false) }
    var refresh by remember { mutableIntStateOf(0) }

    LaunchedEffect(id, refresh) {
        var failures = 0
        while (true) {
            val s = runCatching { Repo.listenStatus(id) }.getOrNull()
            if (s != null) {
                failures = 0
                playing = s.optBoolean("playing", false)
                paused = s.optBoolean("paused", false)
                title = s.optString("title", "")
            } else failures++
            // 3 s while a book is playing; 12 s when idle, with exponential backoff on errors.
            Repo.pause(Poll.interval(playing, failures, 3_000L, 12_000L, 60_000L))
        }
    }

    fun send(action: String) {
        if (sending) return
        sending = true
        scope.launch { runCatching { Repo.listenControl(id, action) }; delay(400); sending = false; refresh++ }
    }

    Screen {
        item { ListHeader { Text("Listen to book") } }
        if (!playing) {
            item { Text("Nothing playing right now", fontSize = 13.sp, color = Dim, textAlign = TextAlign.Center) }
            item { Text("Start a book on the phone first", fontSize = 11.sp, color = Dim, textAlign = TextAlign.Center) }
        } else {
            item { Text(title.ifBlank { "Reading…" }, fontSize = 13.sp, textAlign = TextAlign.Center, maxLines = 2) }
            item {
                Chip(
                    onClick = { send(if (paused) "resume" else "pause") },
                    label = { Text(if (paused) "▶ Resume" else "⏸ Pause") },
                    colors = ChipDefaults.primaryChipColors(backgroundColor = Teal, contentColor = OnTeal),
                    modifier = Modifier.fillMaxWidth(),
                )
            }
            item {
                Chip(
                    onClick = { send("stop") },
                    label = { Text("⏹ Stop") },
                    colors = ChipDefaults.secondaryChipColors(),
                    modifier = Modifier.fillMaxWidth(),
                )
            }
        }
        item { CompactChip(onClick = { refresh++ }, label = { Text("↻ Refresh") }, colors = ChipDefaults.secondaryChipColors()) }
    }
}
