package dev.homelab.phone

import android.content.Context
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalClipboardManager
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.launch
import org.json.JSONObject

/*
 * 2026-11-22 (owner): paste a Spotify playlist link; the server downloads the songs you don't have yet (with cover
 * art) and saves the playlist. Server side: spotify_import.py / routes_spotify.py.
 */
object SpotifyJobs {
    private const val KEY = "import-job"
    val running = MutableStateFlow<String?>(null)

    /** Keep the job id across an app restart: the progress card can find the import again. */
    private fun prefs() = runCatching { Repo.app.getSharedPreferences("spotify-import", Context.MODE_PRIVATE) }.getOrNull()
    fun restore() {
        if (running.value == null) running.value = prefs()?.getString(KEY, null)
    }
    fun set(id: String?) {
        running.value = id
        val e = prefs()?.edit() ?: return
        if (id.isNullOrBlank()) e.remove(KEY) else e.putString(KEY, id)
        e.apply()
    }
    /** Forget the saved id once a job is terminal, but keep the result card on screen until "Hide". */
    fun forget() { prefs()?.edit()?.remove(KEY)?.apply() }
}

@Composable
fun SpotifyImportDialog(id: String, onDone: () -> Unit) {
    val scope = rememberCoroutineScope()
    val clip = LocalClipboardManager.current
    var link by remember { mutableStateOf(clip.getText()?.text?.takeIf { "spotify" in it }.orEmpty()) }
    var err by remember { mutableStateOf<String?>(null) }
    var busy by remember { mutableStateOf(false) }
    AlertDialog(onDismissRequest = onDone, title = { Text("Import a Spotify playlist") }, text = {
        Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text("In Spotify: the playlist's ⋯ › Share › Copy link, then paste it here. Songs you already have are " +
                "skipped; the rest are downloaded with their covers, and the playlist appears under Music.", fontSize = 13.sp)
            OutlinedTextField(link, { link = it }, label = { Text("Playlist or album link") }, singleLine = true, modifier = Modifier.fillMaxWidth())
            err?.let { Text(it, color = Bad, fontSize = 12.sp) }
        }
    }, confirmButton = {
        TextButton(enabled = !busy && "spotify" in link, onClick = {
            busy = true
            scope.launch {
                runCatching { Repo.spotifyImport(id, link.trim()) }
                    .onSuccess { j ->
                        val jid = j?.optString("id").orEmpty()
                        if (jid.isBlank()) {
                            err = "The agent started the import but did not return a job id"
                            busy = false
                        } else {
                            SpotifyJobs.set(jid)
                            onDone()
                        }
                    }
                    .onFailure { err = friendlyError(it); busy = false }
            }
        }) { Text(if (busy) "Starting…" else "Import") }
    }, dismissButton = { TextButton(onClick = onDone) { Text("Cancel") } })
}

/** The progress card at the top of Music while an import runs (and its result once it ends). */
@Composable
fun SpotifyImportProgress(id: String, onFinished: () -> Unit) {
    LaunchedEffect(Unit) { SpotifyJobs.restore() }   // the phone may have restarted while the agent kept working
    val jid by SpotifyJobs.running.collectAsState()
    var job by remember(jid) { mutableStateOf<JSONObject?>(null) }
    LaunchedEffect(jid) {
        val j0 = jid ?: return@LaunchedEffect
        var failures = 0
        while (true) {
            val result = runCatching { Repo.spotifyJob(id, j0) }
            val row = result.getOrNull()
            if (row != null) {
                failures = 0
                job = row
                if (row.optString("state") != "running") {
                    SpotifyJobs.forget()
                    onFinished()
                    break
                }
            } else {
                val e = result.exceptionOrNull()
                if (e is Api.HttpError && e.code == 404) {
                    // The agent forgot the job (restart / reset). That is an answer, not something to poll forever.
                    job = JSONObject().put("name", "Spotify import").put("state", "interrupted")
                        .put("message", "The agent restarted while importing. Start the import again to finish the missing songs.")
                    failures = 0
                    SpotifyJobs.forget()
                    onFinished()
                    break
                }
                failures++
                delay(minOf(30_000L, 2_500L shl minOf(failures, 4)))   // simple backoff for a flaky connection
                continue
            }
            delay(2500)
        }
    }
    val j = job ?: return
    val state = j.optString("state")
    Panel {
        PanelHead("Spotify: " + j.optString("name"), when (state) {
            "running" -> "IMPORTING"
            "error" -> "ERROR"
            "interrupted" -> "INTERRUPTED"
            else -> "DONE"
        }, if (state == "running") Warn else if (state == "error" || state == "interrupted") Bad else Good, small = true)
        val total = j.optInt("total").coerceAtLeast(1)
        HlProgress(j.optInt("done") / total.toFloat())
        Lbl("${j.optInt("done")} of ${j.optInt("total")} · ${j.optInt("new")} new · ${j.optInt("had")} you had" +
            (j.optJSONArray("failed")?.length()?.takeIf { it > 0 }?.let { " · $it not found" } ?: ""))
        j.optString("current").takeIf { it.isNotBlank() }?.let { Lbl("Now: $it") }
        listOf("message", "msg", "error").map { j.optString(it) }.firstOrNull { it.isNotBlank() }
            ?.let { Text(it, color = Bad, fontSize = 12.sp) }
        if (state != "running") TextButton(onClick = { SpotifyJobs.set(null) }) { Text("Hide") }
    }
}

