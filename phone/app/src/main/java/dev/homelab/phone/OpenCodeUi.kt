package dev.homelab.phone

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import org.json.JSONObject

private val OP get() = ThemeState.palette

private fun fileSize(bytes: Long): String = when {
    bytes >= 1_000_000L -> "%.1f MB".format(bytes / 1_000_000.0)
    bytes >= 1_000L -> "%.1f KB".format(bytes / 1_000.0)
    bytes > 0 -> "$bytes B"
    else -> "empty"
}

/** Bridge to an OpenCode server; Connect can start/enable the server-side bridge so it survives the app closing. */
@Composable
fun OpenCodeScreen(id: String, nav: NavHostController) {
    var tab by remember { mutableStateOf("connect") }
    var status by remember(id) { mutableStateOf<JSONObject?>(null) }
    var models by remember(id) { mutableStateOf<JSONObject?>(null) }
    var connectError by remember(id) { mutableStateOf<String?>(null) }
    var keepAliveNote by remember(id) { mutableStateOf<String?>(null) }
    var keepAliveOk by remember(id) { mutableStateOf<Boolean?>(null) }
    var keepAliveBusy by remember(id) { mutableStateOf(false) }
    var startNote by remember(id) { mutableStateOf<String?>(null) }   // persistent server + session button
    var startOk by remember(id) { mutableStateOf<Boolean?>(null) }
    var startBusy by remember(id) { mutableStateOf(false) }
    var tick by remember(id) { mutableIntStateOf(0) }
    var selectedModel by remember(id) { mutableStateOf("") }

    var currentPath by remember(id) { mutableStateOf("") }
    var files by keptState<JSONObject?>("OpenCodeUi.OpenCodeScreen.files:$id", null)
    var filesTick by remember { mutableIntStateOf(0) }
    var editorPath by remember { mutableStateOf("") }
    var editorText by remember { mutableStateOf("") }
    var editorNote by remember { mutableStateOf<String?>(null) }
    /** Why the open file is not complete here (too big, unreadable): saving it would cut the real one. */
    var editorCut by remember { mutableStateOf<String?>(null) }
    var newName by remember { mutableStateOf("") }

    var prompt by remember { mutableStateOf("") }
    var started by remember { mutableStateOf<JSONObject?>(null) }
    var jobId by remember { mutableStateOf<String?>(null) }
    var jobView by remember { mutableStateOf<JSONObject?>(null) }
    var jobError by remember { mutableStateOf<String?>(null) }
    val scope = rememberCoroutineScope()

    LaunchedEffect(id, tick) {
        runCatching { status = Repo.ocStatus(id) }
            .onFailure { connectError = it.message ?: "Could not read OpenCode status" }
        runCatching { models = Repo.ocModels(id) }
            .onFailure { connectError = it.message ?: "Could not load OpenCode models" }
    }
    LaunchedEffect(models) {
        val items = models?.optJSONArray("items").objects()
        if (selectedModel.isBlank() || items.none { it.optString("id") == selectedModel }) {
            selectedModel = items.firstOrNull { it.optBoolean("free") }?.optString("id")
                ?: items.firstOrNull()?.optString("id").orEmpty()
        }
    }
    LaunchedEffect(id, currentPath, filesTick) {
        attempt { files = Repo.ocFiles(id, currentPath) }
            .onFailure { editorNote = it.message ?: "Could not list the workspace" }
    }
    LaunchedEffect(id, jobId) {
        val job = jobId ?: return@LaunchedEffect
        val deadline = System.currentTimeMillis() + 600_000L
        while (System.currentTimeMillis() < deadline) {
            val view = runCatching { Repo.ocJobPoll(id, job) }.getOrNull()
            if (view != null) {
                jobView = view
                if (view.optBoolean("done")) break
            }
            delay(2_000)
        }
        if (jobView?.optBoolean("done") != true) {
            jobError = "Polling stopped after 10 minutes; the OpenCode session may still be running."
        }
    }

    Scaffold(topBar = { HlBackHeader("OpenCode", { nav.popBackStack() }, kicker = "Server // AI") }) { pad ->
        Column(Modifier.padding(pad).fillMaxSize()) {
            ChipRow {
                HlChip("Connect", tab == "connect") { tab = "connect" }
                HlChip("Files", tab == "files") { tab = "files" }
                HlChip("Ask", tab == "ask") { tab = "ask" }
            }
            Column(Modifier.weight(1f).verticalScroll(rememberScrollState()).padding(horizontal = 16.dp).padding(bottom = 16.dp),
                verticalArrangement = Arrangement.spacedBy(8.dp)) {
                when (tab) {
                    "connect" -> ConnectTab(status, models, connectError, keepAliveNote, keepAliveOk, keepAliveBusy,
                        startNote, startOk, startBusy, selectedModel, { selectedModel = it }, { tick++ },
                        { keepAlive ->
                            if (keepAlive) scope.launch {
                                keepAliveBusy = true
                                runCatching { Repo.ocKeepAlive(id) }
                                    .onSuccess { r ->
                                        keepAliveOk = r?.optBoolean("ok") == true
                                        keepAliveNote = r?.optString("message").orEmpty().ifBlank {
                                            "OpenCode keep-alive request finished."
                                        }
                                        tick++
                                    }
                                    .onFailure {
                                        keepAliveOk = false
                                        keepAliveNote = it.message ?: "Could not reach the keep-alive endpoint"
                                    }
                                keepAliveBusy = false
                            }
                            else scope.launch {
                                startBusy = true
                                runCatching { Repo.ocStart(id) }
                                    .onSuccess { r ->
                                        startOk = r?.optBoolean("ok") == true
                                        startNote = r?.optString("message").orEmpty().ifBlank {
                                            "OpenCode is running in the background."
                                        }
                                        tick++
                                    }
                                    .onFailure {
                                        startOk = false
                                        startNote = it.message ?: "Could not start OpenCode"
                                    }
                                startBusy = false
                            }
                        })
                    "files" -> FilesTab(status, currentPath, files, editorPath, editorText, editorNote, newName,
                        { currentPath = it }, { path ->
                            scope.launch {
                                runCatching { Repo.ocFileRead(id, path) }
                                    .onSuccess { r ->
                                        editorPath = r?.optString("path").orEmpty().ifBlank { path }
                                        editorText = r?.optString("content").orEmpty()
                                        editorCut = r?.optString("error")?.takeIf { it.isNotBlank() }
                                        editorNote = editorCut
                                    }
                                    .onFailure { editorNote = it.message ?: "Could not read the file" }
                            }
                        }, { editorText = it }, {
                            if (editorCut != null) editorNote = "Not saved: $editorCut"
                            else scope.launch {
                                runCatching { Repo.ocFileWrite(id, editorPath, editorText) }
                                    .onSuccess { r ->
                                        editorNote = if (r == null) "The server returned no response"
                                        else "Saved ${r.optInt("bytes")} bytes to ${r.optString("path")}"
                                        filesTick++
                                    }
                                    .onFailure { editorNote = it.message ?: "Could not save the file" }
                            }
                        }, {
                            val name = newName.trim()
                            val taken = files?.optJSONArray("entries").objects().any { it.optString("name") == name }
                            if (taken) editorNote = "$name is already here"   // "new" writes an empty file over it
                            else if (name.isNotBlank()) {
                                val path = if (currentPath.isBlank()) name else "$currentPath/$name"
                                scope.launch {
                                    runCatching { Repo.ocFileWrite(id, path, "") }
                                        .onSuccess { r ->
                                            editorPath = path
                                            editorText = ""
                                            editorCut = null
                                            editorNote = if (r == null) "The server returned no response"
                                            else "Created $path (${r.optInt("bytes")} bytes)"
                                            newName = ""
                                            filesTick++
                                        }
                                        .onFailure { editorNote = it.message ?: "Could not create the file" }
                                }
                            }
                        }, { newName = it }) { filesTick++ }
                    else -> AskTab(selectedModel, editorPath, prompt, { prompt = it }, { editorPath = "" }, {
                        val text = prompt.trim()
                        if (text.isNotBlank() && selectedModel.isNotBlank()) scope.launch {
                            runCatching { Repo.ocJobStart(id, text, selectedModel, editorPath) }
                                .onSuccess { s ->
                                    started = s
                                    jobId = s?.optString("job").orEmpty().takeIf { it.isNotBlank() }
                                    jobView = null
                                    jobError = if (jobId == null) "The server returned no job id." else null
                                }
                                .onFailure { jobError = it.message ?: "Could not start the OpenCode job" }
                        }
                    }, started, jobView, jobError) {
                        jobId?.let { job -> scope.launch { runCatching { Repo.ocJobInterrupt(id, job) } } }
                        jobId = null
                    }
                }
            }
        }
    }
}

@Composable
private fun ConnectTab(status: JSONObject?, models: JSONObject?, error: String?, keepAliveNote: String?,
                       keepAliveOk: Boolean?, keepAliveBusy: Boolean, startNote: String?,
                       startOk: Boolean?, startBusy: Boolean, selectedModel: String,
                       onSelect: (String) -> Unit, onRefresh: () -> Unit, onAction: (Boolean) -> Unit) {
    val reachable = status?.optBoolean("reachable") == true
    Panel {
        PanelHead("Connection", if (status == null) "…" else if (reachable) "Reachable" else "Not reachable",
            if (reachable) Good else Bad, small = true)
        val s = status
        if (s == null) {
            Lbl("Checking OpenCode…", mono = true)
        } else {
            Mono("URL ${s.optString("configured_url").ifBlank { "not set" }}")
            Mono("Workspace ${s.optString("workspace").ifBlank { "unknown" }}")
            Mono("Reachable ${if (reachable) "yes" else "no"}")
            val info = s.optJSONObject("info")
            if (info != null && info.length() > 0) Mono("Info ${info.toString().take(180)}", color = OP.mute)
            val err = s.optString("error")
            if (err.isNotBlank()) Text(err, color = Bad, fontFamily = FontFamily.Monospace, fontSize = 12.sp)
        }
        error?.let { Text(it, color = Bad, fontSize = 12.sp) }
        Spacer(Modifier.height(6.dp))
        HlButton(if (startBusy) "Starting OpenCode…" else "Start OpenCode session",
            small = true, enabled = !startBusy) { onAction(false) }
        startNote?.let {
            Text(it, color = when (startOk) {
                true -> Good
                false -> Bad
                else -> OP.mute
            }, fontSize = 12.sp)
        }
        Text("Starts `opencode serve --hostname 0.0.0.0` as a permanent background service and opens a session. " +
            "It keeps running after this app, the window or the shell is closed.", color = OP.mute, fontSize = 12.sp)
        Spacer(Modifier.height(6.dp))
        HlButton(if (keepAliveBusy) "Checking OpenCode…" else "Keep OpenCode alive",
            small = true, enabled = !keepAliveBusy) { onAction(true) }
        keepAliveNote?.let {
            Text(it, color = when (keepAliveOk) {
                true -> Good
                false -> Bad
                else -> OP.mute
            }, fontSize = 12.sp)
        }
        if (!reachable) {
            Text("Checks that the server-side OpenCode is still running; it stays up after the app closes.",
                color = Warn, fontSize = 12.sp)
        }
        Spacer(Modifier.height(6.dp))
        HlButton("Refresh", small = true) { onRefresh() }
    }
    Panel {
        PanelHead("Models", models?.optInt("count")?.let { "$it found" } ?: "…", small = true)
        val m = models
        if (m == null) {
            Lbl("Loading models…", mono = true)
        } else {
            val err = m.optString("error")
            if (err.isNotBlank()) Text(err, color = Bad, fontFamily = FontFamily.Monospace, fontSize = 12.sp)
            val items = m.optJSONArray("items").objects()
            if (items.isEmpty()) Lbl("No models reported by OpenCode.", mono = true)
            items.forEach { item ->
                val id = item.optString("id")
                Panel(onClick = { onSelect(id) }) {
                    Row(Modifier.fillMaxWidth(), verticalAlignment = androidx.compose.ui.Alignment.CenterVertically) {
                        Column(Modifier.weight(1f)) {
                            Mono("${item.optString("provider")}/${id}", color = if (selectedModel == id) Good else OP.text)
                            Text(item.optString("name").ifBlank { id }, fontSize = 12.sp, color = OP.mute)
                        }
                        if (item.optBoolean("free")) Tag("FREE", Good)
                    }
                    if (item.has("input") || item.has("output") || item.has("context")) {
                        Mono("in ${item.optDouble("input")} · out ${item.optDouble("output")}" +
                            if (item.has("context")) " · context ${item.optDouble("context")}" else "", color = OP.mute)
                    }
                }
            }
            val rule = m.optString("free_rule")
            if (rule.isNotBlank()) {
                Spacer(Modifier.height(4.dp))
                Text(rule, fontSize = 11.sp, color = OP.mute)
            }
        }
    }
}

@Composable
private fun FilesTab(status: JSONObject?, currentPath: String, files: JSONObject?, editorPath: String,
                     editorText: String, note: String?, newName: String, onPath: (String) -> Unit,
                     onOpen: (String) -> Unit, onText: (String) -> Unit, onSave: () -> Unit,
                     onCreate: () -> Unit, onNewName: (String) -> Unit, onRefresh: () -> Unit) {
    Panel {
        PanelHead("Workspace", "OpenCode", small = true)
        Mono("Root ${status?.optString("workspace").orEmpty().ifBlank { "unknown" }}")
        Text("Only files inside this workspace can be opened or saved.", fontSize = 12.sp, color = Warn)
        Lbl("Path")
        ChipRow {
            HlChip("root", currentPath.isBlank()) { onPath("") }
            var acc = ""
            currentPath.split('/').filter { it.isNotBlank() }.forEach { segment ->
                acc = if (acc.isBlank()) segment else "$acc/$segment"
                val dest = acc
                HlChip(segment, currentPath == dest) { onPath(dest) }
            }
            if (currentPath.isNotBlank()) HlChip("..", false) { onPath(currentPath.substringBeforeLast('/', "")) }
        }
    }
    Panel {
        PanelHead("Files", files?.optString("path")?.ifBlank { currentPath } ?: currentPath, small = true)
        val f = files
        if (f == null) {
            Lbl("Loading the workspace…", mono = true)
        } else {
            val err = f.optString("error")
            if (err.isNotBlank()) Text(err, color = Warn, fontFamily = FontFamily.Monospace, fontSize = 12.sp)
            Mono("source ${f.optString("source")} · path ${f.optString("path")}", color = OP.mute)
            val entries = f.optJSONArray("entries").objects()
            if (entries.isEmpty()) Lbl("No entries in this folder.", mono = true)
            entries.forEach { e ->
                val path = e.optString("path")
                val dir = e.optBoolean("dir")
                ListRow(if (dir) "📁 ${e.optString("name")}" else e.optString("name"),
                    if (dir) "directory" else fileSize(e.optLong("size")),
                    onClick = { if (dir) onPath(path) else onOpen(path) })
            }
            HlButton("Refresh files", small = true) { onRefresh() }
        }
    }
    Panel {
        PanelHead("Editor", editorPath.ifBlank { "nothing open" }, small = true)
        OutlinedTextField(newName, onNewName, label = { Text("New file name") }, singleLine = true,
            modifier = Modifier.fillMaxWidth())
        HlButton("Save new file", small = true, enabled = newName.isNotBlank()) { onCreate() }
        if (editorPath.isBlank()) {
            Spacer(Modifier.height(6.dp))
            Lbl("Tap a file above to edit it here.", mono = true)
        } else {
            Spacer(Modifier.height(6.dp))
            BasicTextField(value = editorText, onValueChange = onText,
                modifier = Modifier.fillMaxWidth().heightIn(min = 140.dp)
                    .clip(RoundedCornerShape(8.dp)).background(OP.fill).padding(10.dp),
                textStyle = TextStyle(fontFamily = FontFamily.Monospace, fontSize = 12.sp, color = OP.text))
            Spacer(Modifier.height(6.dp))
            HlButton("Save to $editorPath", small = true, fill = true) { onSave() }
        }
        note?.let { Text(it, color = OP.mute, fontSize = 12.sp) }
    }
}

@Composable
private fun AskTab(selectedModel: String, filePath: String, prompt: String, onPrompt: (String) -> Unit,
                   onClearFile: () -> Unit, onSend: () -> Unit, started: JSONObject?,
                   view: JSONObject?, error: String?, onInterrupt: () -> Unit) {
    Panel {
        PanelHead("Ask OpenCode", if (started == null) "Ready" else if (view?.optBoolean("done") == true) "Done" else "Working",
            if (view?.optBoolean("done") == true) Good else Warn, small = true)
        Lbl("Model ${selectedModel.ifBlank { "none — refresh models first" }}", mono = true)
        if (filePath.isNotBlank()) ChipRow { HlChip("📎 $filePath", true) { onClearFile() } }
        OutlinedTextField(prompt, onPrompt, label = { Text("Prompt") }, maxLines = 8,
            modifier = Modifier.fillMaxWidth().heightIn(min = 100.dp))
        Spacer(Modifier.height(6.dp))
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            HlButton("Send", small = true, fill = true, enabled = prompt.isNotBlank() && selectedModel.isNotBlank()) { onSend() }
            if (started != null) HlButton("Interrupt", small = true, color = Bad) { onInterrupt() }
        }
        started?.let { s ->
            val permissions = s.optString("permissions")
            if (permissions.isNotBlank()) Text(permissions, color = Good, fontSize = 12.sp)
            Lbl("Job ${s.optString("job")} · session ${s.optString("session")}", mono = true)
        }
        error?.let { Text(it, color = Bad, fontFamily = FontFamily.Monospace, fontSize = 12.sp) }
    }
    view?.let { v ->
        Panel {
            PanelHead("Answer", if (v.optBoolean("done")) "done" else "working…",
                if (v.optBoolean("done")) Good else Warn, small = true)
            val answer = v.optString("text")
            Text(if (answer.isBlank()) "No answer yet." else answer, fontFamily = FontFamily.Monospace, fontSize = 12.sp)
            val changed = v.optJSONArray("files_changed").strings()
            if (changed.isNotEmpty()) {
                GroupLbl("Files changed")
                ChipRow { changed.forEach { Tag(it, OP.acc2) } }
            }
            val err = v.optString("error")
            if (err.isNotBlank()) Text(err, color = Bad, fontFamily = FontFamily.Monospace, fontSize = 12.sp)
            Lbl("${v.optInt("ms")} ms · model ${v.optString("model")}", mono = true)
        }
    }
    Text("Experimental OpenCode endpoints may change.", fontSize = 11.sp, color = OP.mute)
}
