package dev.homelab.phone

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import org.json.JSONObject
import java.util.Locale

private val MP get() = ThemeState.palette

private fun modelSize(bytes: Long): String = when {
    bytes >= 1_000_000_000L -> String.format(Locale.getDefault(), "%.1f GB", bytes / 1_000_000_000.0)
    bytes >= 1_000_000L -> String.format(Locale.getDefault(), "%.1f MB", bytes / 1_000_000.0)
    bytes >= 1_000L -> String.format(Locale.getDefault(), "%.1f KB", bytes / 1_000.0)
    bytes > 0 -> "$bytes B"
    else -> "size unknown"
}

private fun modelDate(raw: String): String = raw.take(10).ifBlank { "date unknown" }

/** Ollama model manager for the paired gaming PC and this server. Pull/delete are owner-only on the agent. */
@Composable
fun ModelManagerScreen(id: String, nav: NavHostController) {
    var data by remember(id) { mutableStateOf<JSONObject?>(null) }
    var loadError by remember(id) { mutableStateOf<String?>(null) }
    var tick by remember(id) { mutableIntStateOf(0) }
    val scope = rememberCoroutineScope()
    val confirm = rememberConfirm()

    var showPull by remember { mutableStateOf(false) }
    var pullName by remember { mutableStateOf("") }
    var pullPlace by remember { mutableStateOf("pc") }
    var pullJob by remember { mutableStateOf<String?>(null) }
    var pullView by remember { mutableStateOf<JSONObject?>(null) }
    var pullNote by remember { mutableStateOf<String?>(null) }
    var actionNote by remember { mutableStateOf<String?>(null) }

    LaunchedEffect(id, tick) {
        runCatching { data = Repo.aiModelsFull(id) }
            .onFailure { loadError = it.message ?: "Could not load the model inventory" }
            .onSuccess { loadError = null }
    }
    LaunchedEffect(id, pullJob) {
        val job = pullJob ?: return@LaunchedEffect
        val deadline = System.currentTimeMillis() + 600_000L
        while (System.currentTimeMillis() < deadline) {
            val view = runCatching { Repo.aiModelPullPoll(id, job) }.getOrNull()
            if (view != null) {
                pullView = view
                if (view.optBoolean("done")) {
                    val err = view.optString("error")
                    pullNote = if (err.isNotBlank()) "Pull finished with an error: $err" else null
                    pullJob = null
                    pullView = null
                    tick++
                    break
                }
            }
            delay(1_000)
        }
        if (pullJob != null) {
            pullNote = "Polling stopped after 10 min; the pull may still be running on the machine."
            pullJob = null
        }
    }

    if (showPull) {
        val pcNames = data?.optJSONArray("pc").objects()
        val serverNames = data?.optJSONArray("server").objects()
        val names = if (pullPlace == "pc") pcNames else serverNames
        val alreadyHere = names.any { it.optString("name").equals(pullName.trim(), ignoreCase = true) }
        AlertDialog(
            onDismissRequest = { showPull = false },
            title = { Text("Pull a model") },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    OutlinedTextField(pullName, { pullName = it }, label = { Text("Ollama tag") },
                        singleLine = true, modifier = Modifier.fillMaxWidth())
                    // 2026-12-07 (owner): search as you type, with typo correction (OllamaCatalog, works offline)
                    val fix = OllamaCatalog.correction(pullName)
                    if (fix != null && pullName.contains(':')) Text("Did you mean $fix?", color = Warn, fontSize = 12.sp,
                        modifier = Modifier.clickable { pullName = fix })
                    Lbl(if (pullName.isBlank()) "Popular" else "Matches")
                    ChipRow {
                        OllamaCatalog.search(pullName).forEach { tag ->
                            HlChip(tag, pullName == tag) { pullName = tag }
                        }
                    }
                    Lbl("Pull on")
                    ChipRow {
                        HlChip("Gaming PC", pullPlace == "pc") { pullPlace = "pc" }
                        HlChip("This server", pullPlace == "server") { pullPlace = "server" }
                    }
                    if (alreadyHere) Text("Already installed here — nothing to pull.", color = Warn, fontSize = 12.sp)
                    Text("Downloads run on your PC/server through Ollama; cancelling is best-effort.",
                        fontSize = 12.sp, color = MP.mute)
                }
            },
            confirmButton = {
                TextButton(enabled = pullName.isNotBlank() && !alreadyHere, onClick = {
                    val name = pullName.trim()
                    val where = pullPlace
                    scope.launch {
                        runCatching { Repo.aiModelPull(id, name, where) }
                            .onSuccess { started ->
                                val job = started?.optString("job").orEmpty()
                                if (job.isBlank()) pullNote = "Pull started, but no job id was returned."
                                else { pullJob = job; pullView = null; pullNote = null }
                                showPull = false
                            }
                            .onFailure { pullNote = it.message ?: "Could not start the pull" }
                    }
                }) { Text("Pull") }
            },
            dismissButton = { TextButton(onClick = { showPull = false }) { Text("Cancel") } },
        )
    }

    Scaffold(topBar = { HlBackHeader("Model manager", { nav.popBackStack() }, kicker = "Server // AI") }) { pad ->
        Column(Modifier.padding(pad).fillMaxSize().verticalScroll(rememberScrollState()).padding(16.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Panel {
                PanelHead("Ollama inventory", if (data == null) "…" else "Loaded", small = true)
                Lbl("pc_on=${data?.optBoolean("pc_on") == true}: the PC reported models through Ollama /api/tags; " +
                    "false is not a ping or proof the PC is off.", mono = true)
                val placeError = data?.optString("error").orEmpty()
                if (placeError.isNotBlank()) Text(placeError, color = Bad, fontFamily = FontFamily.Monospace, fontSize = 12.sp)
                loadError?.let { Text(it, color = Bad, fontSize = 12.sp) }
                actionNote?.let { Text(it, color = Warn, fontSize = 12.sp) }
                Spacer(Modifier.height(4.dp))
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    HlButton("Refresh", small = true) { tick++ }
                    HlButton("Pull model", small = true, fill = true) { showPull = true }
                }
            }
            if (pullJob != null || pullView != null || pullNote != null) {
                Panel {
                    PanelHead("Pull", if (pullJob != null) "Running" else "Finished",
                        if (pullJob != null) Warn else Good, small = true)
                    pullJob?.let { Lbl("Job $it", mono = true) }
                    val view = pullView
                    if (view != null) {
                        val fraction = (view.optDouble("progress", 0.0) / 100.0).coerceIn(0.0, 1.0).toFloat()
                        LinearProgressIndicator(progress = { fraction }, modifier = Modifier.fillMaxWidth())
                        Mono("${view.optString("status").ifBlank { "working" }} · ${(fraction * 100).toInt()}% · " +
                            "${view.optLong("completed")}/${view.optLong("total")}", color = MP.text)
                        val err = view.optString("error")
                        if (err.isNotBlank()) Text(err, color = Bad, fontFamily = FontFamily.Monospace, fontSize = 12.sp)
                    }
                    pullNote?.let { Text(it, color = Warn, fontSize = 12.sp) }
                    if (pullJob != null) HlButton("Stop (best effort)", small = true, color = Bad) {
                        pullJob?.let { job -> scope.launch { runCatching { Repo.aiModelPullStop(id, job) } } }
                        pullJob = null
                    }
                }
            }
            val pc = data?.optJSONArray("pc").objects()
            val server = data?.optJSONArray("server").objects()
            ModelPlaceSection(id, "pc", pc, "Gaming PC (mooTest)", nav, confirm, scope) { actionNote = it; tick++ }
            ModelPlaceSection(id, "server", server, "This server", nav, confirm, scope) { actionNote = it; tick++ }
            if (data != null && pc.isEmpty() && server.isEmpty()) {
                Text("No models were reported by either Ollama endpoint.", fontSize = 12.sp, color = MP.mute)
            }
            Text("Pull and delete act on the chosen machine through Ollama. Models shown here are the ones already installed; " +
                "cancelling a download is best-effort.", fontSize = 12.sp, color = MP.mute)
        }
    }
}

@Composable
private fun ModelPlaceSection(id: String, place: String, models: List<JSONObject>, fallbackTitle: String,
                              nav: NavHostController, confirm: Confirm, scope: CoroutineScope, onNote: (String) -> Unit) {
    val first = models.firstOrNull()
    val title = first?.optString("where").takeIf { !it.isNullOrBlank() } ?: fallbackTitle
    val key = first?.optString("place").takeIf { !it.isNullOrBlank() } ?: place
    GroupLbl("$title (${models.size})")
    if (models.isEmpty()) {
        Lbl("No models reported here.", mono = true)
    } else {
        models.forEach { m ->
            val name = m.optString("name")
            val detail = buildList {
                m.optString("params").takeIf { it.isNotBlank() }?.let { add(it) }
                m.optString("quant").takeIf { it.isNotBlank() }?.let { add(it) }
                m.optString("family").takeIf { it.isNotBlank() }?.let { add(it) }
            }
            Panel {
                PanelHead(name, modelSize(m.optLong("size")), Good, small = true)
                Mono("Modified ${modelDate(m.optString("modified"))}" +
                    if (detail.isEmpty()) "" else " · ${detail.joinToString(" · ")}", color = MP.mute)
                val where = m.optString("where").ifBlank { title }
                val modelPlace = m.optString("place").ifBlank { key }
                Mono(listOfNotNull(
                    "Where $where",
                    "place $modelPlace",
                    m.optString("digest").takeIf { it.isNotBlank() }?.let { "digest ${it.take(12)}" },
                ).joinToString(" · "), color = MP.mute)
                if (m.optString("error").isNotBlank()) Text(m.optString("error"), color = Bad, fontSize = 12.sp)
                Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    HlButton("Delete", small = true, color = Bad) {
                        confirm.ask("Delete $name from $where?") {
                            scope.launch {
                                runCatching { Repo.aiModelDelete(id, name, modelPlace) }
                                    .onFailure { onNote(it.message ?: "Could not delete $name") }
                                    .onSuccess { onNote("Deleted $name from $where.") }
                            }
                        }
                    }
                    HlButton("Use in chat", small = true, fill = true) {
                        AiChats.lastModel = name
                        nav.popBackStack()
                    }
                }
            }
        }
    }
}
