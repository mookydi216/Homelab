@file:OptIn(ExperimentalMaterial3Api::class)

package dev.homelab.phone

import android.app.Activity
import android.content.Intent
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.net.Uri
import android.speech.RecognizerIntent
import android.util.Base64
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilterChip
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Switch
import androidx.compose.material3.TextButton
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
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalClipboardManager
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.input.key.Key
import androidx.compose.ui.input.key.KeyEventType
import androidx.compose.ui.input.key.key
import androidx.compose.ui.input.key.type
import androidx.compose.ui.input.key.onKeyEvent
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.text.withStyle
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.conflate
import kotlinx.coroutines.flow.filter
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import org.json.JSONArray
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.security.MessageDigest

/**
 * Local AI chat — richer "Claude-app style" conversation (owner, 2026-11-21: "integrate the ability to use this
 * chat type through the app in the local AI chat page"). Two modes share one conversation:
 *
 *  - Local model: private answers from the gaming PC / server Ollama, with multi-turn context, a system prompt,
 *    Markdown + fenced code blocks, copy / regenerate, and the model picker.
 *  - Agent (tools): the same page drives the server's own Claude session - it can use tools on your homelab, asks
 *    for permission before acting, and streams its tool steps into the conversation. This used to be a separate
 *    page; it is now usable straight from the local AI chat.
 *
 * Everything still goes through the server's encrypted channel and stays on your own machines.
 */
@Composable
fun AiChatScreen(id: String, cid: String, nav: NavHostController) {
    val ctx = androidx.compose.ui.platform.LocalContext.current
    val p = ThemeState.palette
    val scope = rememberCoroutineScope()
    val clipboard = LocalClipboardManager.current
    var chat by remember { mutableStateOf(AiChats.get(ctx, cid) ?: AiChats.new(AiChats.lastModel)) }
    var msgs by remember { mutableStateOf(chat.optJSONArray("messages").objects()) }
    // 2026-11-24: an answer can still be running when this page opens (or the app was killed and reopened).
    // AiChatWork owns the pollers; these flags only mirror what is saved in the conversation.
    val savedJob = chat.optString("stream").ifBlank {
        msgs.firstOrNull { it.optString("stream").isNotBlank() }?.optString("stream").orEmpty()
    }
    var input by remember { mutableStateOf("") }
    var busy by remember { mutableStateOf(chat.optBoolean("working")) }
    var err by remember { mutableStateOf<String?>(chat.optString("error").ifBlank { null }) }
    var models by remember { mutableStateOf<JSONObject?>(null) }
    var pick by remember { mutableStateOf(false) }
    var menu by remember { mutableStateOf(false) }
    val confirm = rememberConfirm()   // 2026-12-22 (QoL 9)
    // Owner 2026-11-29: same permanent OpenCode button as the chat list / AI page, inside every conversation.
    var ocBusy by remember(id, cid) { mutableStateOf(false) }
    var ocOk by remember(id, cid) { mutableStateOf<Boolean?>(null) }
    var ocNote by remember(id, cid) { mutableStateOf<String?>(null) }
    // Modes: "oc" = Agent · tools (OpenCode: shell, files, web search, subagents; the default since 2026-11-22),
    // "local" = plain chat with a model, "agent" = the server's Claude session (older chats keep their mode).
    var mode by remember { mutableStateOf(chat.optString("mode").ifBlank { "oc" }) }
    var stepDetail by remember { mutableStateOf<Set<String>>(emptySet()) }
    var system by remember { mutableStateOf(chat.optString("system")) }
    var agentRunning by remember { mutableStateOf(chat.optBoolean("agent_running")) }
    var perm by remember { mutableStateOf<JSONObject?>(chat.optJSONObject("perm")?.takeIf { it.length() > 0 }) }
    // 2.97 additions: streamed local replies, attachments, docs-search mode, dictation and local read-aloud.
    var search by remember { mutableStateOf(chat.optBoolean("search")) }
    var streamJob by remember { mutableStateOf<String?>(savedJob.ifBlank { null }) }
    var streamSeen by remember { mutableStateOf(chat.optInt("seen", 0)) }
    // Failed polls are usually a route switch or a brief agent stall, not a dead answer. Show that we are
    // reconnecting instead of declaring the answer lost on the first hiccup (owner report 2026-11-23).
    var streamHiccup by remember { mutableStateOf(chat.optInt("hiccup", 0)) }
    // Owner request 2026-11-22: let the owner ask the model to expose its reasoning and read it in the answer.
    var showThinking by remember { mutableStateOf(chat.optBoolean("show_thinking")) }
    var thinkingOpen by remember { mutableStateOf(true) }
    // Owner request 2026-11-22: edit a message you already sent. Holds the index of the user message being edited;
    // sending replaces it and drops everything after it, then asks again (like ChatGPT/Claude's "edit").
    var editing by remember { mutableStateOf<Int?>(null) }
    var stepsOpen by remember { mutableStateOf<Set<Int>>(emptySet()) }
    // Each thought/tool card is its own message now; this only controls its expanded detail.
    var activityOpen by remember { mutableStateOf<Set<Int>>(emptySet()) }
    var pendingImages by remember { mutableStateOf<List<String>>(emptyList()) }
    var pendingFiles by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var uploading by remember { mutableStateOf<String?>(null) }
    var attachMenu by remember { mutableStateOf(false) }
    var listening by remember { mutableStateOf(false) }
    var speaking by remember { mutableStateOf<Int?>(null) }
    // Owner item #8: a Claude-Code style "/" menu plus registry searches started from this conversation.
    var slashNote by remember { mutableStateOf<String?>(null) }
    var registryOpen by remember { mutableStateOf(false) }
    var registryKind by remember { mutableStateOf("model") }
    var registryQuery by remember { mutableStateOf("") }
    var registryResults by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var registryBusy by remember { mutableStateOf(false) }
    var registryNote by remember { mutableStateOf<String?>(null) }
    var registryWhere by remember { mutableStateOf("server") }
    // 2.97 additions: a two-model duel and per-answer inspection metadata. Both jobs live as a Pair of jids;
    // duelRunning is deliberately separate from streamJob so the single-stream guard cannot block a duel.
    var duel by remember { mutableStateOf(chat.optBoolean("duel")) }
    var duelModels by remember { mutableStateOf(listOf(chat.optString("duelA"), chat.optString("duelB"))) }
    var duelRunning by remember { mutableStateOf(chat.optBoolean("duel_running")) }
    var duelPick by remember { mutableStateOf<Int?>(null) }
    var duelSeen by remember { mutableStateOf(0) }
    val tts = remember { BookTts(ctx.applicationContext) }
    val list = rememberLazyListState()
    // Derived from the input, so the popup filters on every keystroke without a second state to keep in sync.
    val slashMatches = remember(input) { chatSlashSuggestions(input) }
    val slashOpen = input.startsWith("/") && slashMatches.isNotEmpty()

    val imageLauncher = rememberLauncherForActivityResult(ActivityResultContracts.GetContent()) { uri: Uri? ->
        if (uri == null) return@rememberLauncherForActivityResult
        if (pendingImages.size >= 3) { err = "Up to 3 photos per message."; return@rememberLauncherForActivityResult }
        scope.launch {
            runCatching { compressChatImage(ctx, uri) }
                .onSuccess { pendingImages = pendingImages + it }
                .onFailure { err = friendlyError(it) }
        }
    }
    val fileLauncher = rememberLauncherForActivityResult(ActivityResultContracts.GetContent()) { uri: Uri? ->
        if (uri == null) return@rememberLauncherForActivityResult
        scope.launch {
            runCatching {
                if (ctx.contentResolver.getType(uri).orEmpty().startsWith("image/")) {
                    if (pendingImages.size >= 3) error("Up to 3 photos per message.")
                    pendingImages = pendingImages + compressChatImage(ctx, uri)
                } else {
                    if (pendingFiles.size >= 5) error("Up to 5 files per message.")
                    uploading = "Uploading file…"
                    val rec = uploadChatFile(ctx, id, uri) { sent, total ->
                        withContext(Dispatchers.Main) {
                            uploading = "Uploading ${chatFileSizeLabel(sent)} of ${chatFileSizeLabel(total)}…"
                        }
                    }
                    pendingFiles = pendingFiles + rec
                }
            }.onFailure { err = friendlyError(it) }.also { uploading = null }
        }
    }
    val voiceLauncher = rememberLauncherForActivityResult(ActivityResultContracts.StartActivityForResult()) { res ->
        listening = false
        if (res.resultCode != Activity.RESULT_OK) return@rememberLauncherForActivityResult
        val heard = res.data?.getStringArrayListExtra(RecognizerIntent.EXTRA_RESULTS)?.firstOrNull().orEmpty()
        if (heard.isNotBlank()) input = if (input.isBlank()) heard else "$input $heard"
    }

    LaunchedEffect(Unit) { tts.init() }
    DisposableEffect(Unit) { onDispose { tts.shutdown() } }
    LaunchedEffect(id) { models = runCatching { Repo.aiModels(id) }.getOrNull() }
    LaunchedEffect(pick) {   // opening the options again re-asks when the first answer had no cloud models
        if (pick && (models?.optJSONArray("cloud")?.length() ?: 0) == 0) runCatching { Repo.aiModels(id) }.getOrNull()?.let { models = it }
    }
    LaunchedEffect(msgs.size, busy, agentRunning, streamSeen, duelSeen) {
        if (msgs.isNotEmpty()) list.animateScrollToItem(msgs.size - 1 + if (busy || agentRunning || duelRunning) 1 else 0)
    }

    /** Saves this screen's settings (and what [change] does) onto the chat as saved now: writing this screen's own copy
     *  back would undo text that arrived since it was last drawn. */
    fun store(change: (JSONObject) -> Unit = {}) {
        val settings = { c: JSONObject ->
            c.put("at", System.currentTimeMillis()).put("model", chat.optString("model"))
                .put("mode", mode).put("system", system).put("search", search).put("show_thinking", showThinking)
                .put("duel", duel).put("duelA", duelModels.getOrNull(0).orEmpty()).put("duelB", duelModels.getOrNull(1).orEmpty())
            change(c)
        }
        settings(chat)
        if (!AiChatWork.update(ctx, cid, settings)) AiChatWork.save(ctx, chat)
    }

    /** Changes the last duel in the saved chat and on this screen. */
    fun changeDuel(change: (JSONObject) -> JSONObject) {
        store { c ->
            val list = c.optJSONArray("messages").objects().toMutableList()
            val at = list.indexOfLast { it.optBoolean("duel") }
            if (at >= 0) { list[at] = change(list[at]); c.put("messages", JSONArray(list)) }
        }
        msgs = chat.optJSONArray("messages").objects()
    }

    /** Picked from the "/" popup: either run a local action or insert the command with room for its arguments. */
    fun applySlash(c: ChatSlashCommand) {
        slashNote = null
        input = ""
        when (c.name) {
            "help" -> slashNote = CHAT_SLASH_COMMANDS.joinToString("   ") { "/" + it.name }
            "clear" -> {
                AiChatWork.truncate(ctx, cid, 0)
                msgs = emptyList()
                pendingImages = emptyList(); pendingFiles = emptyList()
                editing = null; slashNote = "Conversation cleared."
            }
            "model" -> pick = true
            "files" -> attachMenu = true
            "image" -> imageLauncher.launch("image/*")
            else -> input = chatSlashText(c)
        }
    }

    /** Type-to-search for `ollama pull` / Docker images. Both routes are server-owned; failures stay generic. */
    fun searchRegistry() {
        val q = registryQuery.trim()
        if (q.isBlank()) { registryNote = "Type a name to search."; return }
        registryBusy = true; registryNote = null; registryResults = emptyList()
        scope.launch {
            runCatching { Repo.callAny(id, "GET", registrySearchPath(registryKind, q), timeout = 30_000) }
                .onSuccess { reply ->
                    registryResults = registryRows(reply)
                    registryNote = if (registryResults.isEmpty()) "Nothing found. Try another name." else null
                }
                .onFailure {
                    registryNote = if (it is Api.HttpError && it.code == 404) "Search is not wired on this server yet."
                                   else "Could not reach the search service."
                }
            registryBusy = false
        }
    }

    fun pullRegistry(row: JSONObject) {
        val name = registryRowName(row)
        if (name.isBlank() || registryBusy) return
        registryBusy = true; registryNote = null
        scope.launch {
            val pull = runCatching {
                if (registryKind == "docker") Repo.callAny(id, "POST", DOCKER_IMAGE_PULL_PATH,
                    JSONObject().put("image", name))
                else Repo.aiModelPull(id, name, registryWhere)
            }
            pull.onSuccess {
                registryNote = if (registryKind == "docker") "Docker pull started on the server."
                    else "Pulling $name on ${if (registryWhere == "pc") "the gaming PC" else "this server"}. Open Model manager for progress."
                registryOpen = false
            }.onFailure {
                registryNote = if (it is Api.HttpError && it.code == 404) "That pull route is not wired on this server yet."
                               else "Could not start that pull."
            }
            registryBusy = false
        }
    }

    /** Starts/enables `opencode serve --hostname 0.0.0.0` as a permanent server-side unit and opens a session in it. */
    fun startOpenCode() {
        if (ocBusy) return
        ocBusy = true
        ocNote = null
        scope.launch {
            runCatching { Repo.ocStart(id) }
                .onSuccess { r ->
                    ocOk = r?.optBoolean("ok") == true
                    ocNote = r?.optString("message").orEmpty().ifBlank {
                        if (ocOk == true) "OpenCode is running in the background." else "Could not start OpenCode."
                    }
                }
                .onFailure { ocOk = false; ocNote = it.message ?: "Could not start OpenCode" }
            ocBusy = false
        }
    }

    fun voteDuel(key: String) = changeDuel { it.put("vote", if (key == "b") "b" else "a") }

    /** Replace the comparison with the chosen answer so Copy / Speak / Regenerate work on it as normal. */
    fun saveDuelWinner(key: String) {
        val m = msgs.lastOrNull { it.optBoolean("duel") } ?: return
        val k = if (key == "b") "b" else "a"
        if (m.optJSONObject(k) == null) return
        val jobs = listOf("a", "b").map { m.optJSONObject(it)?.optString("jid").orEmpty() }.filter { it.isNotBlank() }
        duelRunning = false
        changeDuel { d ->
            val winner = d.optJSONObject(k) ?: JSONObject()
            val text = winner.optString("text").ifBlank { "No answer from side ${k.uppercase()}." }
            JSONObject().put("role", "assistant").put("content", text).put("text", text)
                .put("model", winner.optString("model")).put("where", winner.optString("where"))
                .put("ms", winner.optLong("ms")).put("tokens", winner.optInt("tokens"))
                .put("vote", k).put("from_duel", true)
        }
        AiChatWork.update(ctx, cid) { it.put("duel_running", false) }
        scope.launch { jobs.forEach { jid -> runCatching { Repo.aiChatStreamStop(id, jid) } } }
    }

    fun send(preset: String = "") {
        val typed = input.trim()
        val composed = when {
            preset.isBlank() -> typed
            typed.isBlank() -> preset
            else -> "$preset\n\n$typed"
        }
        val hasAttachments = pendingImages.isNotEmpty() || pendingFiles.isNotEmpty()
        if (composed.isEmpty() && !hasAttachments) return
        if (duel && mode != "local") { err = "Duel works with local models"; return }
        editing?.let { at -> if (at in msgs.indices) { msgs = msgs.take(at); AiChatWork.truncate(ctx, cid, at) } }
        editing = null
        input = ""; err = null
        val files = pendingFiles.toList()
        val images = pendingImages.toList()
        val text = composed.ifBlank { "Please look at the attachment." }
        val body = buildString {
            append(text)
            if (files.isNotEmpty()) {
                append("\n\n[Attached files]")
                files.forEach { f ->
                    val size = f.optLong("size", 0L)
                    val suffix = if (size > 0L) " (${chatFileSizeLabel(size)}" +
                        (f.optString("mime").takeIf { it.isNotBlank() }?.let { ", $it" } ?: "") + ")" else ""
                    append("\n--- ").append(f.optString("name")).append(suffix).append(" ---\n").append(f.optString("text"))
                }
            }
        }
        val user = JSONObject().put("role", "user").put("content", body).put("text", text)
        if (images.isNotEmpty()) {
            val parts = JSONArray().put(JSONObject().put("type", "text").put("text", body))
            images.forEach { data -> parts.put(JSONObject().put("type", "image_url")
                .put("image_url", JSONObject().put("url", "data:image/jpeg;base64,$data"))) }
            user.put("content", parts)
            user.put("images", JSONArray(images))
        }
        if (files.isNotEmpty()) user.put("files", JSONArray(files))
        pendingImages = emptyList(); pendingFiles = emptyList()
        // AiChatWork answers now when idle, or keeps this as a queued turn and sends it as soon as the current answer
        // finishes - even if this page is left or the app is closed in the meantime. It saves and broadcasts the
        // updated conversation, which this screen mirrors back below.
        AiChatWork.enqueue(ctx, id, cid, user)
    }

    fun regenerate() {
        if (AiChatWork.isBusy(chat)) return
        AiChatWork.regenerate(ctx, id, cid)
    }

    // The answer itself is owned by AiChatWork (application-scoped), so it keeps polling after this page closes and
    // resumes from the saved conversation when the app comes back. Mirror its state into the screen here.
    // 2026-12-07 (owner, Health > "Fix it for me": "automatically run the question"). startAgentChat stores the question
    // as "pending"; nothing read it, so the chat opened empty. Send it once, as if typed.
    LaunchedEffect("pending:$cid") {
        val pending = chat.optString("pending")
        if (pending.isNotBlank() && msgs.isEmpty()) {
            chat.remove("pending")
            AiChatWork.save(ctx, chat)
            delay(300)
            send(pending)
        }
    }
    LaunchedEffect(cid) {
        if (AiChats.get(ctx, cid) == null) AiChatWork.save(ctx, chat)
        AiChatWork.attach(ctx, id, cid)
        // conflate: only the newest state matters, and a long chat takes longer to read than the answer's next words.
        AiChatWork.changes.filter { it == cid }.conflate().collect {
            val fresh = withContext(Dispatchers.Default) { AiChats.get(ctx, cid) } ?: return@collect
            chat = fresh
            msgs = fresh.optJSONArray("messages").objects()
            streamJob = AiChatWork.streamOf(fresh).ifBlank { null }
            streamSeen = fresh.optInt("seen", 0)
            streamHiccup = fresh.optInt("hiccup", 0)
            busy = fresh.optBoolean("working")
            agentRunning = fresh.optBoolean("agent_running")
            perm = fresh.optJSONObject("perm")?.takeIf { it.length() > 0 }
            duelRunning = fresh.optBoolean("duel_running")
            err = fresh.optString("error").ifBlank { null }
        }
    }

    Column(Modifier.fillMaxSize().imePadding()) {
        HlBackHeader(chat.optString("title"), { nav.popBackStack() }, kicker = "Local AI") {
            Column(horizontalAlignment = Alignment.End) {
                TextButton(onClick = { startOpenCode() }, enabled = !ocBusy) {
                    Text(if (ocBusy) "Starting…" else "OpenCode", color = p.text, fontSize = 12.sp)
                }
                ocNote?.let {
                    Text(it.take(110), color = if (ocOk == true) Good else Bad, fontSize = 9.sp, maxLines = 2)
                }
            }
            TextButton(onClick = { menu = true }) { Text("⋮", color = p.text, fontSize = 20.sp) }
        }
        // mode switch: the agentic "this chat type" is now part of the local AI page
        Row(Modifier.fillMaxWidth().padding(horizontal = 12.dp), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            FilterChip(mode == "oc", {
                if (agentRunning || streamJob != null || duelRunning) return@FilterChip
                mode = "oc"; duel = false; store()
            }, label = { Text("Agent · tools") })
            FilterChip(mode == "local", {
                if (agentRunning || streamJob != null || duelRunning) return@FilterChip
                mode = "local"; store()
            }, label = { Text("Chat") })
            FilterChip(mode == "agent", {
                if (streamJob != null || duelRunning) return@FilterChip
                mode = "agent"; store()
            }, label = { Text("Claude") })
            if (mode == "agent") FilterChip(search, {
                if (agentRunning || streamJob != null || duelRunning) return@FilterChip
                search = !search; store()
            }, label = { Text("Search · docs") })
            if (mode == "local") FilterChip(duel, {
                if (agentRunning || streamJob != null || duelRunning) return@FilterChip
                duel = !duel; store()
            }, label = { Text("Duel") })
            Spacer(Modifier.weight(1f))
            TextButton(onClick = { pick = true }) { Text("Options", maxLines = 1) }
        }
        if (mode == "oc") Text(if (streamJob != null) "Working on it — tap a step to see exactly what it ran and got back."
            else "Agent: full tools on your server — shell, files, web search, subagents. " +
                (chat.optString("model").ifBlank { "Automatic = free cloud model" }) + ".",
            fontSize = 11.sp, color = if (streamJob != null) p.acc else p.mute, modifier = Modifier.padding(horizontal = 16.dp))
        if (mode == "agent") {
            val st = if (search) "Search mode: answers come from your indexed documents, with sources."
            else if (agentRunning) "Working on your homelab…" else "Agent can use tools on this server. It asks before acting."
            Text(st, fontSize = 11.sp, color = if (agentRunning) p.acc else p.mute, modifier = Modifier.padding(horizontal = 16.dp))
        }
        perm?.let { pm ->
            Column(Modifier.fillMaxWidth().padding(horizontal = 12.dp).clip(RoundedCornerShape(14.dp))
                .background(p.fill).padding(12.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                Text("The agent wants to use", fontSize = 11.sp, color = p.warn)
                Text(pm.optString("x"), fontSize = 14.sp, fontWeight = FontWeight.SemiBold, color = p.text)
                Text(pm.optString("d"), fontSize = 10.sp, fontFamily = FontFamily.Monospace, color = p.mute, maxLines = 3, overflow = TextOverflow.Ellipsis)
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    HlButton("Allow", Modifier.weight(1f), fill = true) {
                        scope.launch { runCatching { Repo.claudeAnswer(id, JSONObject().put("a", "allow")) }; perm = null }
                    }
                    HlButton("Deny", Modifier.weight(1f), fill = true, color = Bad) {
                        scope.launch { runCatching { Repo.claudeAnswer(id, JSONObject().put("a", "deny")) }; perm = null }
                    }
                }
            }
        }
        err?.let { Text(it, fontSize = 13.sp, color = Bad, modifier = Modifier.padding(horizontal = 16.dp)) }
        LazyColumn(Modifier.weight(1f), state = list,
            contentPadding = androidx.compose.foundation.layout.PaddingValues(16.dp, 6.dp, 16.dp, 12.dp),
            verticalArrangement = Arrangement.spacedBy(14.dp)) {
            if (msgs.isEmpty()) item {
                Column(Modifier.fillMaxWidth().padding(top = 44.dp), horizontalAlignment = Alignment.CenterHorizontally,
                    verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    Box(Modifier.size(54.dp).clip(RoundedCornerShape(18.dp)).background(p.acc.copy(alpha = 0.18f)),
                        contentAlignment = Alignment.Center) { IconText("✦", fontSize = 26.sp, lineHeight = 32.sp, color = p.acc) }
                    Text("Ask anything", fontSize = 24.sp, lineHeight = 29.sp, fontWeight = FontWeight.SemiBold, color = p.text)
                    Text(if (mode == "oc") "Ask it to do things: check the server, search the web, read or change files. " +
                        "It shows every step it takes."
                    else if (mode == "local")
                        "Runs on your own machines: " + (if (models?.optBoolean("pc_on") == true) "the gaming PC is on (fast)." else "the gaming PC is off, so the server answers (slower).")
                    else "Agent mode: the assistant can run tools on your homelab and asks permission first.",
                        fontSize = 13.sp, color = p.mute)
                }
            }
            itemsIndexed(msgs) { i, m ->
                val shown = msgText(m)
                when (m.optString("role")) {
                    "user" -> Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.End) {
                        Column(horizontalAlignment = Alignment.End) {
                            Column(Modifier.widthIn(max = 300.dp).clip(RoundedCornerShape(20.dp))
                                .background(p.acc.copy(alpha = 0.26f)).padding(horizontal = 12.dp, vertical = 10.dp),
                                horizontalAlignment = Alignment.End, verticalArrangement = Arrangement.spacedBy(6.dp)) {
                                if (shown.isNotBlank()) Text(shown, fontSize = 16.sp, color = p.text)
                                m.optJSONArray("images").strings().forEach { data ->
                                    B64Thumb(data, Modifier.size(140.dp).clip(RoundedCornerShape(10.dp)))
                                }
                                m.optJSONArray("files").objects().forEach { f ->
                                    IconText("📎 " + f.optString("name"), fontSize = 11.sp, color = p.acc,
                                        modifier = Modifier.clip(RoundedCornerShape(8.dp)).background(p.fill).padding(6.dp))
                                }
                            }
                            if (m.optBoolean("queued")) Text("Queued — sends when this answer finishes",
                                fontSize = 10.sp, color = p.acc)
                            Row {
                                val idle = !busy && !agentRunning && streamJob == null && !duelRunning
                                if (idle) TextButton(onClick = {
                                    editing = i
                                    input = shown
                                    pendingImages = m.optJSONArray("images").strings()
                                    pendingFiles = m.optJSONArray("files").objects()
                                }) { Text(if (editing == i) "Editing…" else "Edit", fontSize = 10.sp) }
                                TextButton(onClick = { clipboard.setText(AnnotatedString(shown)) }) { Text("Copy", fontSize = 10.sp) }
                            }
                        }
                    }
                    // 2026-11-24: the agent's work is a conversation, not a hidden accordion. One message per
                    // thought or tool, in the order it happened, each updating live while the answer is running.
                    "activity" -> {
                        val kind = m.optString("kind")
                        val live = m.optBoolean("live")
                        val running = m.optString("status") in listOf("pending", "running")
                        val name = m.optString("name")
                        val label = when (kind) {
                            "thought" -> "Thinking"
                            "subagent" -> "Subagent" + (if (name.isBlank()) "" else " · $name")
                            "status" -> name.ifBlank { "Working" }
                            else -> name.ifBlank { "Tool" }
                        }
                        val open = i in activityOpen
                        val detail = listOf(m.optString("input"), m.optString("out")).filter { it.isNotBlank() }
                        Surface(color = p.fill, shape = RoundedCornerShape(12.dp),
                            modifier = Modifier.fillMaxWidth()) {
                            Column(Modifier.padding(10.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                                Row(verticalAlignment = Alignment.CenterVertically) {
                                    Text(if (kind == "thought") "◇" else if (kind == "subagent") "✦" else "›",
                                        fontSize = 13.sp, color = if (live || running) p.acc else p.mute)
                                    Spacer(Modifier.size(6.dp))
                                    Text(label, fontSize = 12.sp, fontWeight = FontWeight.SemiBold,
                                        color = if (live || running) p.acc else p.text,
                                        maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f))
                                    when {
                                        live || running -> Text("running", fontSize = 10.sp, color = p.acc)
                                        m.optString("status") == "error" -> Text("error", fontSize = 10.sp, color = Bad)
                                        m.optString("status") == "completed" -> Text("done", fontSize = 10.sp, color = p.mute)
                                    }
                                }
                                if (kind != "thought") {
                                    m.optString("title").takeIf { it.isNotBlank() }?.let {
                                        Text(it, fontSize = 11.sp, color = p.mute, maxLines = 2, overflow = TextOverflow.Ellipsis)
                                    }
                                    m.optString("now").takeIf { it.isNotBlank() && running }?.let {
                                        Text("now: $it", fontSize = 10.sp, color = p.acc, maxLines = 1, overflow = TextOverflow.Ellipsis)
                                    }
                                    m.optInt("tools").takeIf { it > 0 }?.let { Text("$it tool calls", fontSize = 10.sp, color = p.mute) }
                                }
                                if (kind == "thought") {
                                    val t = m.optString("text").ifBlank { if (live) "Thinking…" else "" }
                                    if (t.isNotBlank()) Text(t, fontSize = 12.sp, color = p.mute,
                                        maxLines = if (open) 40 else 5, overflow = TextOverflow.Ellipsis,
                                        modifier = Modifier.fillMaxWidth().clickable {
                                            activityOpen = if (open) activityOpen - i else activityOpen + i
                                        })
                                }
                                if (detail.isNotEmpty()) {
                                    Text(if (open) "hide details ▴" else "show details ▾", fontSize = 10.sp, color = p.acc,
                                        modifier = Modifier.clickable {
                                            activityOpen = if (open) activityOpen - i else activityOpen + i
                                        })
                                    if (open) detail.forEach { d ->
                                        Text(d, fontSize = 10.sp, color = p.mute, fontFamily = FontFamily.Monospace,
                                            maxLines = 12, overflow = TextOverflow.Ellipsis)
                                    }
                                }
                                val meta = metaBadge(m.optString("model"), "", 0L, m.optInt("tokens"))
                                if (meta.isNotBlank()) Text(meta, fontSize = 10.sp, color = p.mute)
                            }
                        }
                    }
                    "tool" -> Row(verticalAlignment = Alignment.CenterVertically) {
                        Text("› ", fontSize = 13.sp, color = p.warn)
                        Text(m.optString("content"), fontSize = 12.sp, color = p.mute,
                            modifier = Modifier.clip(RoundedCornerShape(8.dp)).background(p.fill).padding(8.dp))
                    }
                    "error" -> Text("! " + m.optString("content"), fontSize = 12.sp, color = Bad)
                    else -> Column {
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            IconText("✦", fontSize = 15.sp, color = p.acc)
                            Spacer(Modifier.size(6.dp))
                            Text(if (m.optBoolean("duel")) "Duel" else if (mode == "agent") "Claude" else if (mode == "oc") "Agent" else "Assistant",
                                fontSize = 11.sp, color = p.mute)
                            if (m.optString("stream") == streamJob) {
                                Spacer(Modifier.size(6.dp))
                                Text("writing…", fontSize = 10.sp, color = p.acc)
                            }
                            if (duelRunning && m.optBoolean("duel")) {
                                Spacer(Modifier.size(6.dp))
                                Text("answering…", fontSize = 10.sp, color = p.acc)
                            }
                        }
                        Spacer(Modifier.height(4.dp))
                        if (m.optBoolean("duel")) {
                            DuelAnswer(m, p.acc, p.text, p.mute, p.surf2,
                                onVote = { k -> voteDuel(k) }, onSave = { k -> saveDuelWinner(k) })
                        } else {
                            // Older answers kept steps/thinking inside the bubble. New ones have their own cards,
                            // so don't render the same work twice.
                            val jid = m.optString("activity_of")
                            val hasCards = jid.isNotBlank() && msgs.any {
                                it.optString("role") == "activity" && it.optString("activity_of") == jid }
                            val steps = m.optJSONArray("steps").objects()
                            if (steps.isNotEmpty() && !hasCards) {
                                val live = m.optString("stream") == streamJob && streamJob != null
                                val open = live || i in stepsOpen
                                val subs = steps.count { it.optString("kind") == "subagent" }
                                val running = steps.count { it.optString("status") in listOf("pending", "running") }
                                Surface(color = p.fill, shape = RoundedCornerShape(10.dp),
                                    modifier = Modifier.fillMaxWidth().padding(bottom = 6.dp)) {
                                    Column(Modifier.padding(8.dp), verticalArrangement = Arrangement.spacedBy(3.dp)) {
                                        Text(buildString {
                                            append(if (running > 0) "Working · " else "Steps · ")
                                            append("${steps.size - subs} tool call" + (if (steps.size - subs == 1) "" else "s"))
                                            if (subs > 0) append(" · $subs subagent" + (if (subs == 1) "" else "s"))
                                            if (running > 0) append(" · $running running")
                                            if (!live) append(if (open) "  ▴" else "  ▾")
                                        }, fontSize = 11.sp, color = if (running > 0) p.acc else p.mute,
                                            modifier = Modifier.fillMaxWidth().clickable(enabled = !live) {
                                                stepsOpen = if (i in stepsOpen) stepsOpen - i else stepsOpen + i
                                            })
                                        if (open) (if (live) steps.takeLast(12) else steps.takeLast(60)).forEach { s ->
                                            val st = s.optString("status")
                                            val dot = when (st) { "completed" -> "✓"; "error" -> "✕"; "pending", "running" -> "●"; else -> "·" }
                                            val sub = s.optString("kind") == "subagent"
                                            val key = "$i:" + steps.indexOf(s)
                                            val hasDetail = s.optString("input").isNotBlank() || s.optString("out").isNotBlank()
                                            Row(verticalAlignment = Alignment.Top, modifier = Modifier.fillMaxWidth()
                                                .clickable(enabled = hasDetail) { stepDetail = if (key in stepDetail) stepDetail - key else stepDetail + key }) {
                                                Text(dot, fontSize = 11.sp, color = when (st) {
                                                    "error" -> Bad; "completed" -> p.mute; else -> p.acc }, modifier = Modifier.width(16.dp))
                                                Text((if (sub) "Subagent ${s.optString("name")}" else s.optString("name")) +
                                                    s.optString("title").takeIf { it.isNotBlank() }?.let { " — $it" }.orEmpty() +
                                                    (if (sub && st in listOf("pending", "running")) s.optString("now").takeIf { it.isNotBlank() }?.let { "\n   now: $it" }.orEmpty() else "") +
                                                    (if (sub && s.optInt("tools") > 0) "  (${s.optInt("tools")} tool calls)" else ""),
                                                    fontSize = 11.sp, color = if (sub) p.text else p.mute, maxLines = 3,
                                                    overflow = TextOverflow.Ellipsis,
                                                    fontWeight = if (sub) FontWeight.SemiBold else FontWeight.Normal)
                                                if (hasDetail) Text(if (key in stepDetail) " ▴" else " ▾", fontSize = 11.sp, color = p.mute)
                                            }
                                            if (key in stepDetail) Column(Modifier.fillMaxWidth().padding(start = 16.dp, bottom = 4.dp)
                                                .clip(RoundedCornerShape(8.dp)).background(p.bg).padding(8.dp),
                                                verticalArrangement = Arrangement.spacedBy(4.dp)) {
                                                s.optString("input").takeIf { it.isNotBlank() }?.let {
                                                    Text("in", fontSize = 9.sp, color = p.acc)
                                                    Text(it, fontSize = 10.sp, color = p.text, fontFamily = FontFamily.Monospace, maxLines = 8,
                                                        overflow = TextOverflow.Ellipsis)
                                                }
                                                s.optString("out").takeIf { it.isNotBlank() }?.let {
                                                    Text(if (st == "error") "error" else "out", fontSize = 9.sp, color = if (st == "error") Bad else p.acc)
                                                    Text(it, fontSize = 10.sp, color = p.mute, fontFamily = FontFamily.Monospace, maxLines = 14,
                                                        overflow = TextOverflow.Ellipsis)
                                                }
                                            }
                                        }
                                    }
                                }
                            }
                            val thinking = m.optString("reasoning")
                            if (showThinking && thinking.isNotBlank() && !hasCards) {
                                Surface(color = p.fill, shape = RoundedCornerShape(10.dp),
                                    modifier = Modifier.fillMaxWidth().padding(bottom = 6.dp)) {
                                    Column(Modifier.padding(8.dp)) {
                                        Text(if (thinkingOpen) "AI thinking ▴" else "AI thinking ▾", fontSize = 11.sp,
                                            color = p.mute, modifier = Modifier.clickable { thinkingOpen = !thinkingOpen })
                                        if (thinkingOpen) {
                                            Spacer(Modifier.height(4.dp))
                                            Text(thinking, fontSize = 12.sp, color = p.mute, maxLines = 12,
                                                overflow = TextOverflow.Ellipsis)
                                        }
                                    }
                                }
                            }
                            RichAnswer(shown, p.text, p.surf2, p.acc)
                            // Item #8: pictures and files the agent put into the answer, with a save-to-phone button.
                            ChatAttachments(chatAttachmentViews(m), id, p.surf2, p.acc, p.text, p.mute) { err = it }
                            ChatSources(m.optJSONArray("sources").objects(), id, p.acc, p.mute)
                            val meta = metaBadge(m.optString("model"), m.optString("where"),
                                m.optLong("ms"), m.optInt("tokens"))
                            if (meta.isNotBlank()) Text(meta, fontSize = 11.sp, color = p.mute, modifier = Modifier.padding(top = 4.dp))
                            Row(horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                                TextButton(onClick = { clipboard.setText(AnnotatedString(shown)) }) { Text("Copy", fontSize = 10.sp) }
                                TextButton(onClick = {
                                    if (speaking == i) {
                                        tts.stop(); speaking = null
                                    } else {
                                        val clean = stripMd(shown)
                                        if (clean.isNotBlank()) {
                                            speaking = i
                                            scope.launch {
                                                // Android's TTS callback can simply never fire - never wait forever on it.
                                                val limit = (4_000 + clean.length * 90L).coerceAtLeast(6_000)
                                                val ok = withTimeoutOrNull(limit) { tts.speakAndWait(clean, null, 1f) }
                                                if (speaking == i) speaking = null
                                                if (ok == false) err = "This phone couldn't read that reply aloud."
                                            }
                                        }
                                    }
                                }) { Text(if (speaking == i) "Stop speaking" else "Speak", fontSize = 10.sp) }
                                if (i == msgs.lastIndex && streamJob == null && !duelRunning) TextButton(onClick = { regenerate() }) { Text("Regenerate", fontSize = 10.sp) }
                            }
                        }
                    }
                }
            }
            if (busy || agentRunning || streamJob != null || duelRunning) item {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text(if (duelRunning) "Duel running…" else if (streamHiccup > 0) "Reconnecting to the AI… ($streamHiccup)"
                         else if (streamJob != null) "Writing…" else if (mode == "local") "Thinking…" else "Working…",
                        fontSize = 14.sp, color = p.acc)
                    TextButton(onClick = { AiChatWork.stop(ctx, id, cid) }) { Text(if (duelRunning) "Stop duel" else "Stop", color = Bad, fontSize = 12.sp) }
                }
            }
        }
        // One-tap starting points; a chip's instruction is prepended to whatever you have already typed.
        ChipRow {
            listOf("Summarize" to "Summarize this clearly and briefly:",
                "Explain simply" to "Explain this in simple terms:",
                "Translate to English" to "Translate the following to English:",
                "Review code" to "Review this code for bugs and improvements:").forEach { (label, preset) ->
                HlChip(label, false) { send(preset) }
            }
        }
        Column(Modifier.fillMaxWidth().navigationBarsPadding().padding(12.dp).clip(RoundedCornerShape(26.dp))
            .background(p.surf.copy(alpha = .62f)).padding(horizontal = 16.dp, vertical = 10.dp)) {
            editing?.let {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text("Editing a sent message — sending replaces it and everything after it", fontSize = 11.sp,
                        color = p.acc, modifier = Modifier.weight(1f))
                    TextButton(onClick = { editing = null; input = ""; pendingImages = emptyList(); pendingFiles = emptyList() }) {
                        Text("Cancel", fontSize = 11.sp)
                    }
                }
            }
            if (uploading != null) {
                Text(uploading!!, fontSize = 11.sp, color = p.acc)
                Spacer(Modifier.height(4.dp))
            }
            if (pendingImages.isNotEmpty() || pendingFiles.isNotEmpty()) {
                Row(Modifier.fillMaxWidth().sideScroll(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    pendingImages.forEachIndexed { idx, data ->
                        Box(Modifier.size(48.dp).clip(RoundedCornerShape(8.dp))
                            .clickable { pendingImages = pendingImages.filterIndexed { n, _ -> n != idx } }) {
                            B64Thumb(data, Modifier.fillMaxSize())
                        }
                    }
                    pendingFiles.forEachIndexed { idx, f ->
                        val size = f.optLong("size", 0L)
                        Text("✕ " + f.optString("name").take(24) + if (size > 0L) " ${chatFileSizeLabel(size)}" else "",
                            fontSize = 10.sp, color = p.mute,
                            modifier = Modifier.clip(RoundedCornerShape(8.dp)).background(p.fill)
                                .clickable { pendingFiles = pendingFiles.filterIndexed { n, _ -> n != idx } }.padding(8.dp))
                    }
                }
                Spacer(Modifier.height(6.dp))
            }
            if (duel) {
                Row(Modifier.fillMaxWidth().sideScroll(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    Text("A: " + modelLabel(duelModels.getOrNull(0).orEmpty()).ifBlank { "Automatic" } + "  ▾",
                        fontSize = 11.sp, color = p.acc, modifier = Modifier.clip(RoundedCornerShape(16.dp))
                            .background(p.fill).clickable { duelPick = 0 }.padding(horizontal = 10.dp, vertical = 7.dp))
                    Text("B: " + modelLabel(duelModels.getOrNull(1).orEmpty()).ifBlank { "Automatic" } + "  ▾",
                        fontSize = 11.sp, color = p.acc, modifier = Modifier.clip(RoundedCornerShape(16.dp))
                            .background(p.fill).clickable { duelPick = 1 }.padding(horizontal = 10.dp, vertical = 7.dp))
                }
                Spacer(Modifier.height(6.dp))
            }
            slashNote?.let { Text(it, fontSize = 11.sp, color = p.acc, modifier = Modifier.padding(bottom = 4.dp)) }
            if (slashOpen) {
                // A compact popup directly above the input; tap or press Enter to run the highlighted command.
                Column(Modifier.fillMaxWidth().heightIn(max = 220.dp).clip(RoundedCornerShape(14.dp))
                    .background(p.fill).verticalScroll(rememberScrollState()).padding(6.dp),
                    verticalArrangement = Arrangement.spacedBy(2.dp)) {
                    slashMatches.forEach { c ->
                        Row(Modifier.fillMaxWidth().clip(RoundedCornerShape(10.dp))
                            .clickable { applySlash(c) }.padding(horizontal = 10.dp, vertical = 8.dp),
                            verticalAlignment = Alignment.CenterVertically) {
                            Text("/" + c.name, fontSize = 14.sp, color = p.acc,
                                fontFamily = FontFamily.Monospace, modifier = Modifier.width(64.dp))
                            Text(c.description, fontSize = 12.sp, color = p.mute,
                                maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f))
                        }
                    }
                }
                Spacer(Modifier.height(6.dp))
            }
            Box(Modifier.fillMaxWidth().padding(vertical = 6.dp)) {
                if (input.isEmpty()) Text(if (mode == "local") "Message the local AI…" else if (mode == "oc") "Ask or tell the agent…" else "Tell Claude what to do…", color = p.mute, fontSize = 16.sp)
                BasicTextField(input, { input = it }, Modifier.fillMaxWidth().onKeyEvent { e ->
                    if (e.type != KeyEventType.KeyDown || (e.key != Key.Enter && e.key != Key.NumPadEnter)) return@onKeyEvent false
                    when {
                        slashOpen -> { applySlash(slashMatches.first()); true }
                        input.isNotBlank() || pendingImages.isNotEmpty() || pendingFiles.isNotEmpty() -> { send(); true }
                        else -> false
                    }
                }, textStyle = TextStyle(color = p.text, fontSize = 16.sp), cursorBrush = SolidColor(p.acc), maxLines = 6)
            }
            Spacer(Modifier.height(6.dp))
            Row(verticalAlignment = Alignment.CenterVertically) {
                Box(Modifier.size(36.dp).clip(RoundedCornerShape(18.dp)).background(p.fill)
                    .clickable { attachMenu = true }, contentAlignment = Alignment.Center) { IconText("📎", fontSize = 16.sp) }
                Spacer(Modifier.size(6.dp))
                Box(Modifier.size(36.dp).clip(RoundedCornerShape(18.dp)).background(if (listening) p.acc else p.fill)
                    .clickable {
                        val intent = Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH)
                            .putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
                            .putExtra(RecognizerIntent.EXTRA_PROMPT, "Say your message")
                        runCatching { voiceLauncher.launch(intent); listening = true }
                            .onFailure { err = "Speech input isn't available on this phone." }
                    }, contentAlignment = Alignment.Center) { IconText("🎤", fontSize = 16.sp) }
                if (listening) Text("listening…", fontSize = 10.sp, color = p.acc)
                Spacer(Modifier.size(6.dp))
                Text(chat.optString("model").ifBlank { "Automatic" } + "  ▾", fontSize = 12.sp, color = p.text,
                    modifier = Modifier.clip(RoundedCornerShape(18.dp)).background(p.fill).clickable { pick = true }.padding(horizontal = 10.dp, vertical = 8.dp))
                Spacer(Modifier.weight(1f))
                if (streamJob != null || duelRunning || agentRunning) TextButton(onClick = { AiChatWork.stop(ctx, id, cid) }) {
                    Text(if (duelRunning) "Stop duel" else "Stop", color = Bad, fontSize = 12.sp)
                }
                // 2026-11-24: a new message can always be sent - while an answer is running it is queued and sent
                // automatically as soon as that answer finishes.
                val canSend = input.isNotBlank() || pendingImages.isNotEmpty() || pendingFiles.isNotEmpty()
                val ready = canSend || slashOpen
                val queuing = busy || agentRunning || streamJob != null || duelRunning
                Box(Modifier.size(44.dp).clip(RoundedCornerShape(22.dp)).background(if (ready) p.acc else p.fill)
                    .clickable(enabled = ready) { if (slashOpen) applySlash(slashMatches.first()) else send() },
                    contentAlignment = Alignment.Center) {
                    Text(if (queuing && canSend) "＋" else "↑", color = if (ready) p.bg else p.mute, fontSize = 20.sp, fontWeight = FontWeight.Bold)
                }
            }
        }
    }

    if (pick) AlertDialog(onDismissRequest = { pick = false }, title = { Text("Chat options") }, text = {
        // 2026-11-22: scrollable - the model list is long, and the cloud group used to sit below the cut-off
        Column(Modifier.heightIn(max = 420.dp).verticalScroll(rememberScrollState()),
            verticalArrangement = Arrangement.spacedBy(6.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically,
                modifier = Modifier.clickable { showThinking = !showThinking; store() }) {
                Text("Show AI thinking (when the model supports it)", fontSize = 13.sp, modifier = Modifier.weight(1f))
                Switch(checked = showThinking, onCheckedChange = { showThinking = it; store() })
            }
            GroupLbl("System prompt")
            OutlinedTextField(system, { system = it; store() }, label = { Text("Instructions for the AI") },
                minLines = 2, maxLines = 5, modifier = Modifier.fillMaxWidth())
            GroupLbl("Model")
            TextButton(onClick = {
                pick = false; registryKind = "model"; registryQuery = ""; registryResults = emptyList()
                registryNote = null; registryOpen = true
            }) { Text("Find a model to pull (type to search)…") }
            fun choose(m: String) { chat.put("model", m); AiChats.lastModel = m; store(); pick = false }
            TextButton(onClick = { choose("") }) { Text(if (mode == "oc") "Automatic (best free cloud model — fastest with tools)"
                else "Automatic (local: gaming PC first, then the server)") }
            if (mode == "oc") Text("Agent mode works with every model below; the gaming PC's models are slower with tools.",
                fontSize = 11.sp, color = p.mute)
            val cloud = models?.optJSONArray("cloud")?.let { a -> (0 until a.length()).map { a.optJSONObject(it) } }.orEmpty()
            if (cloud.isEmpty()) Lbl("Free cloud models are not answering right now - reopen this in a moment.")
            if (cloud.isNotEmpty()) {
                GroupLbl("Free cloud models (OpenCode)")
                cloud.forEach { c ->
                    val mid = c?.optString("id").orEmpty()
                    if (mid.isNotBlank()) TextButton(onClick = { choose("opencode/$mid") }) {
                        Text(c?.optString("name").orEmpty().ifBlank { mid })
                    }
                }
            }
            val pc = models?.optJSONArray("pc")?.let { a -> (0 until a.length()).map { a.optString(it) } }.orEmpty()
            val srv = models?.optJSONArray("server")?.let { a -> (0 until a.length()).map { a.optString(it) } }.orEmpty()
            if (pc.isNotEmpty()) { GroupLbl("Gaming PC"); pc.forEach { m -> TextButton(onClick = { choose(m) }) { Text(m) } } }
            else Lbl("Gaming PC is off or asleep.")
            if (srv.isNotEmpty()) { GroupLbl("Server (small models)"); srv.forEach { m -> TextButton(onClick = { choose(m) }) { Text(m) } } }
        }
    }, confirmButton = { TextButton(onClick = { pick = false }) { Text("Close") } })
    duelPick?.let { side ->
        AlertDialog(onDismissRequest = { duelPick = null }, title = { Text("Duel · side ${if (side == 0) "A" else "B"}") }, text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                fun choose(m: String) {
                    val next = duelModels.toMutableList()
                    while (next.size <= side) next += ""
                    next[side] = m
                    duelModels = next
                    duelPick = null
                    store()
                }
                TextButton(onClick = { choose("") }) { Text("Automatic (let the server choose)") }
                val pc = models?.optJSONArray("pc")?.let { a -> (0 until a.length()).map { a.optString(it) } }.orEmpty()
                val srv = models?.optJSONArray("server")?.let { a -> (0 until a.length()).map { a.optString(it) } }.orEmpty()
                if (pc.isNotEmpty()) { GroupLbl("Gaming PC (fast)"); pc.forEach { m -> TextButton(onClick = { choose(m) }) { Text(m) } } }
                if (srv.isNotEmpty()) { GroupLbl("Server (slower)"); srv.forEach { m -> TextButton(onClick = { choose(m) }) { Text(m) } } }
                val cloud = models?.optJSONArray("cloud")?.let { a -> (0 until a.length()).map { a.optJSONObject(it) } }.orEmpty()
                if (cloud.isNotEmpty()) {
                    GroupLbl("Free cloud models (OpenCode)")
                    cloud.forEach { c ->
                        val mid = c?.optString("id").orEmpty()
                        if (mid.isNotBlank()) TextButton(onClick = { choose("opencode/$mid") }) {
                            Text(c?.optString("name").orEmpty().ifBlank { mid })
                        }
                    }
                }
            }
        }, confirmButton = { TextButton(onClick = { duelPick = null }) { Text("Close") } })
    }
    fun exportMessages(): List<JSONObject> = msgs.filter { m ->
        m.optString("role") != "activity" && m.optString("stream").isBlank() && (m.optBoolean("duel") ||
            m.optString("text").isNotBlank() || m.optString("content").isNotBlank())
    }
    fun exportBase(): String = chat.optString("title").ifBlank { "chat" }
        .replace(Regex("[^A-Za-z0-9 ._-]"), "_").take(60).trim().ifBlank { "chat" }
    fun exportMarkdown() {
        menu = false
        scope.launch {
            runCatching {
                val md = ChatExport.markdown(chat, exportMessages())
                val f = withContext(Dispatchers.IO) { ChatExport.saveText(ctx, exportBase() + ".md", md) }
                ChatExport.share(ctx, f, "text/markdown")
            }.onFailure { err = "Couldn't export Markdown: " + friendlyError(it) }
        }
    }
    fun exportPdf() {
        menu = false
        scope.launch {
            runCatching {
                val f = withContext(Dispatchers.IO) { ChatExport.pdf(ctx, chat, exportMessages()) }
                ChatExport.share(ctx, f, "application/pdf")
            }.onFailure { err = "Couldn't export PDF: " + friendlyError(it) }
        }
    }
    if (menu) AlertDialog(onDismissRequest = { menu = false }, title = { Text(chat.optString("title")) }, text = {
        Column(Modifier.heightIn(max = 420.dp).verticalScroll(rememberScrollState())) {
            TextButton(onClick = {
                menu = false
                val c = AiChats.new(chat.optString("model")).put("mode", mode).put("system", system)
                AiChats.save(ctx, c)
                nav.navigate("aichat/${Uri.encode(id)}/${c.optString("id")}")
            }) { Text("New chat") }
            Row(horizontalArrangement = Arrangement.spacedBy(2.dp)) {
                TextButton(onClick = {
                    menu = false
                    clipboard.setText(AnnotatedString(exportMessages().joinToString("\n\n") { "${it.optString("role")}: ${msgText(it)}" }))
                }) { Text("Copy whole conversation", fontSize = 12.sp) }
                TextButton(onClick = { exportMarkdown() }) { Text("Export", fontSize = 12.sp) }
            }
            TextButton(onClick = { exportMarkdown() }) { Text("Export Markdown") }
            TextButton(onClick = { exportPdf() }) { Text("Export PDF") }
            TextButton(onClick = { menu = false; nav.navigate("aimodels/${Uri.encode(id)}") }) { Text("Model manager") }
            TextButton(onClick = {
                menu = false; registryKind = "docker"; registryQuery = ""; registryResults = emptyList()
                registryNote = null; registryOpen = true
            }) { Text("Find a Docker image to pull…") }
            // Item #8: the full agent chat is already in the web UI; this phone button opens it signed in.
            TextButton(onClick = { menu = false; nav.navigate("web/${Uri.encode(id)}/code?mgr=1") }) { Text("OpenCode chat in web UI") }
            TextButton(onClick = { menu = false; nav.navigate("web/${Uri.encode(id)}/chat?mgr=1") }) { Text("Claude chat in web UI") }
            TextButton(onClick = {
                menu = false
                AiChats.togglePin(ctx, cid)
                chat = AiChats.get(ctx, cid) ?: chat
            }) { Text(if (chat.optBoolean("pin")) "Unpin this chat" else "Pin this chat") }
            TextButton(onClick = { menu = false; confirm.ask("Delete this chat?") { AiChats.delete(ctx, cid); ChatSync.removed(ctx, id, cid); nav.popBackStack() } }) { Text("Delete this chat", color = Bad) }
        }
    }, confirmButton = { TextButton(onClick = { menu = false }) { Text("Close") } })
    if (attachMenu) AlertDialog(onDismissRequest = { attachMenu = false }, title = { Text("Attach to message") }, text = {
        Column {
            TextButton(onClick = { attachMenu = false; imageLauncher.launch("image/*") }) { Text("Photo (compressed to JPEG)") }
            TextButton(onClick = { attachMenu = false; fileLauncher.launch("*/*") }) { Text("Any file (up to 1 GB)") }
        }
    }, confirmButton = { TextButton(onClick = { attachMenu = false }) { Text("Close") } })
    if (registryOpen) AlertDialog(onDismissRequest = { registryOpen = false },
        title = { Text(if (registryKind == "docker") "Find a Docker image" else "Find a model to pull") }, text = {
        Column(Modifier.heightIn(max = 460.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            OutlinedTextField(registryQuery, { registryQuery = it }, label = {
                Text(if (registryKind == "docker") "Image name (for example nginx)" else "Ollama model name")
            }, singleLine = true, modifier = Modifier.fillMaxWidth())
            Row(verticalAlignment = Alignment.CenterVertically) {
                HlButton(if (registryBusy) "Searching…" else "Search", small = true, enabled = !registryBusy) { searchRegistry() }
                Spacer(Modifier.width(8.dp))
                if (registryKind == "model") ChipRow {
                    HlChip("Gaming PC", registryWhere == "pc") { registryWhere = "pc" }
                    HlChip("This server", registryWhere == "server") { registryWhere = "server" }
                }
            }
            registryNote?.let { Text(it, fontSize = 12.sp, color = p.mute) }
            Column(Modifier.fillMaxWidth().verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                registryResults.forEach { row ->
                    val name = registryRowName(row)
                    if (name.isNotBlank()) Column(Modifier.fillMaxWidth().clip(RoundedCornerShape(10.dp))
                        .background(p.fill).padding(horizontal = 10.dp, vertical = 8.dp)) {
                        Text(name, fontSize = 13.sp, color = p.text, maxLines = 1, overflow = TextOverflow.Ellipsis)
                        val detail = registryRowDetail(row)
                        if (detail.isNotBlank()) Text(detail, fontSize = 11.sp, color = p.mute, maxLines = 2,
                            overflow = TextOverflow.Ellipsis)
                        TextButton(enabled = !registryBusy, onClick = { pullRegistry(row) }) {
                            Text(if (registryKind == "docker") "Pull and install" else "Pull model", fontSize = 11.sp)
                        }
                    }
                }
            }
        }
    }, confirmButton = { TextButton(onClick = { registryOpen = false }) { Text("Close") } })
}

// --------------------------------------------------------------------------- attachments, sources, read-aloud helpers

/** Display text for a message: newer turns keep a plain `text` copy because image turns store a content array. */
private fun msgText(m: JSONObject): String {
    val stored = m.optString("text")
    if (stored.isNotBlank()) return stored
    return when (val c = m.opt("content")) {
        is String -> c
        is JSONArray -> (0 until c.length()).mapNotNull { i ->
            runCatching { (c.opt(i) as? JSONObject)?.takeIf { it.optString("type") == "text" }?.optString("text") }.getOrNull()
        }.filter { it.isNotBlank() }.joinToString("\n")
        else -> ""
    }
}

/** Client-side equivalent of the server's model label: a bare `name:latest` reads better as `name`. */
private fun modelLabel(model: String): String = model.trim().removeSuffix(":latest")

/** Small inspection badge shared by normal answers and each duel column. Blank fields are never invented. */
private fun metaBadge(model: String, where: String, ms: Long, tokens: Int): String = listOf(
    modelLabel(model).takeIf { it.isNotBlank() },
    where.takeIf { it.isNotBlank() },
    ms.takeIf { it > 0 }?.let { "%.1f s".format(it / 1000.0) },
    tokens.takeIf { it > 0 }?.let { "$it tok" }
).filterNotNull().joinToString(" · ")

@Composable
private fun DuelSide(key: String, label: String, side: JSONObject, vote: String, mod: Modifier,
                     accent: androidx.compose.ui.graphics.Color, text: androidx.compose.ui.graphics.Color,
                     mute: androidx.compose.ui.graphics.Color, surface: androidx.compose.ui.graphics.Color,
                     onVote: (String) -> Unit) {
    val winner = vote == key
    Surface(mod, shape = RoundedCornerShape(14.dp), color = surface,
        border = if (winner) BorderStroke(2.dp, accent) else null) {
        Column(Modifier.padding(10.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(label, fontSize = 12.sp, fontWeight = FontWeight.SemiBold, color = accent, modifier = Modifier.weight(1f))
                if (winner) IconText("★", fontSize = 12.sp, color = accent)
            }
            val meta = metaBadge(side.optString("model"), side.optString("where"),
                side.optLong("ms"), side.optInt("tokens"))
            if (meta.isNotBlank()) Text(meta, fontSize = 11.sp, color = mute)
            val answer = side.optString("text")
            if (answer.isNotBlank()) RichAnswer(answer, text, surface, accent)
            else Text("Waiting…", fontSize = 12.sp, color = mute)
            side.optString("error").takeIf { it.isNotBlank() }?.let {
                Text(it, fontSize = 11.sp, color = Bad)
            }
            TextButton(onClick = { onVote(key) }) {
                Text(if (winner) "Voted ${key.uppercase()}" else "Vote ${key.uppercase()}", fontSize = 10.sp)
            }
        }
    }
}

@Composable
private fun DuelAnswer(m: JSONObject, accent: androidx.compose.ui.graphics.Color, text: androidx.compose.ui.graphics.Color,
                       mute: androidx.compose.ui.graphics.Color, surface: androidx.compose.ui.graphics.Color,
                       onVote: (String) -> Unit, onSave: (String) -> Unit) {
    val a = m.optJSONObject("a") ?: JSONObject()
    val b = m.optJSONObject("b") ?: JSONObject()
    val vote = m.optString("vote")
    val labelA = "A · " + modelLabel(a.optString("model")).ifBlank { "Automatic" }
    val labelB = "B · " + modelLabel(b.optString("model")).ifBlank { "Automatic" }
    Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        if (LocalConfiguration.current.screenWidthDp < 600) {
            DuelSide("a", labelA, a, vote, Modifier.fillMaxWidth(), accent, text, mute, surface, onVote)
            DuelSide("b", labelB, b, vote, Modifier.fillMaxWidth(), accent, text, mute, surface, onVote)
        } else {
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                DuelSide("a", labelA, a, vote, Modifier.weight(1f), accent, text, mute, surface, onVote)
                DuelSide("b", labelB, b, vote, Modifier.weight(1f), accent, text, mute, surface, onVote)
            }
        }
        TextButton(onClick = { if (vote.isNotBlank()) onSave(vote) }, enabled = vote.isNotBlank()) {
            Text("Save winner", fontSize = 10.sp)
        }
    }
}

/** Plain words for the on-device TTS engine - no markdown punctuation or code fences read out loud. */
private fun stripMd(text: String): String = text
    .replace(Regex("```[a-zA-Z0-9]*"), "")
    .replace(Regex("(?m)^\\s{0,3}#{1,6}\\s+"), "")
    .replace(Regex("(?m)^\\s*[-*]\\s+"), "")
    .replace(Regex("\\[([^]]+)]\\([^)]*\\)"), "${'$'}1")
    .replace(Regex("[*_`>]"), "")
    .replace(Regex("\\s+"), " ")
    .trim()

/** A photo decoded at [longest] px or a bit more: a 50-200 megapixel picture decoded whole runs the app out of memory. */
internal fun decodePhoto(ctx: android.content.Context, uri: Uri, longest: Int): Bitmap? {
    fun decode(o: BitmapFactory.Options) = ctx.contentResolver.openInputStream(uri)?.use { BitmapFactory.decodeStream(it, null, o) }
    val size = BitmapFactory.Options().apply { inJustDecodeBounds = true }.also { decode(it) }
    var sample = 1
    while (maxOf(size.outWidth, size.outHeight) / (sample * 2) >= longest) sample *= 2
    val photo = decode(BitmapFactory.Options().apply { inSampleSize = sample }) ?: return null
    val turned = runCatching {   // a phone held upright saves the picture lying down, with a note on how to turn it
        ctx.contentResolver.openInputStream(uri)?.use { android.media.ExifInterface(it) }
            ?.getAttributeInt(android.media.ExifInterface.TAG_ORIENTATION, 0)
    }.getOrNull() ?: 0
    val degrees = degreesToTurn(turned)
    if (degrees == 0) return photo
    return Bitmap.createBitmap(photo, 0, 0, photo.width, photo.height, android.graphics.Matrix().apply { postRotate(degrees.toFloat()) }, true)
        .also { if (it !== photo) photo.recycle() }
}

/** The camera's orientation mark (Exif) -> degrees clockwise. */
internal fun degreesToTurn(mark: Int): Int = when (mark) { 3, 4 -> 180; 5, 6 -> 90; 7, 8 -> 270; else -> 0 }

/** A gallery image -> a JPEG data URL body (max 1280px, ~900 KB) small enough to send in one encrypted request. */
private suspend fun compressChatImage(ctx: android.content.Context, uri: Uri): String = withContext(Dispatchers.IO) {
    val src = decodePhoto(ctx, uri, 1280) ?: error("Could not read that image")
    val scale = minOf(1f, 1280f / maxOf(src.width, src.height).toFloat())
    val scaled = if (scale < 1f) Bitmap.createScaledBitmap(src,
        (src.width * scale).toInt().coerceAtLeast(1), (src.height * scale).toInt().coerceAtLeast(1), true) else src
    var quality = 85
    var bytes = ByteArray(0)
    while (quality >= 40) {
        val out = ByteArrayOutputStream()
        scaled.compress(Bitmap.CompressFormat.JPEG, quality, out)
        bytes = out.toByteArray()
        if (bytes.size <= 900_000) break
        quality -= 10
    }
    if (scaled !== src) scaled.recycle()
    src.recycle()
    if (bytes.isEmpty()) error("Could not compress that image")
    Base64.encodeToString(bytes, Base64.NO_WRAP)
}

internal const val CHAT_FILE_MAX_BYTES = 1024L * 1024L * 1024L
private const val CHAT_PREVIEW_BYTES = 12 * 1024
private const val CHAT_UPLOAD_CHUNK = 900 * 1024   // server default; under tunnel_guard's 1 MB outer body cap

internal fun chatFileSizeLabel(size: Long): String = when {
    size < 1024L -> "$size B"
    size < 1024L * 1024L -> "%.0f KB".format(size / 1024.0)
    size < CHAT_FILE_MAX_BYTES -> "%.1f MB".format(size / (1024.0 * 1024.0))
    else -> "%.2f GB".format(size / (1024.0 * 1024.0 * 1024.0))
}

/** A conservative text preview: only known text-like types are decoded into the prompt. */
internal fun isChatTextFile(name: String, mime: String): Boolean {
    val lower = name.lowercase()
    val textExts = listOf(".txt", ".md", ".csv", ".json", ".xml", ".log", ".yaml", ".yml", ".toml", ".ini", ".sql",
        ".py", ".kt", ".kts", ".java", ".js", ".ts", ".html", ".css", ".c", ".cpp", ".h", ".sh", ".rtf")
    return mime.startsWith("text/") || mime == "application/json" || textExts.any { lower.endsWith(it) }
}

internal fun chatFileRecord(name: String, size: Long, mime: String, aid: String, preview: String): JSONObject =
    JSONObject().put("name", name.take(180)).put("size", size).put("mime", mime.take(100))
        .put("aid", aid).put("text", preview.take(CHAT_PREVIEW_BYTES + 80))

private fun ByteArray.hex(): String = joinToString("") { "%02x".format(it) }

/** Upload any file type up to 1 GB as bounded pieces; only a small text preview enters the prompt. */
private suspend fun uploadChatFile(ctx: android.content.Context, id: String, uri: Uri,
                                   progress: suspend (Long, Long) -> Unit): JSONObject = withContext(Dispatchers.IO) {
    val name = runCatching {
        ctx.contentResolver.query(uri, null, null, null, null)?.use { c ->
            val i = c.getColumnIndex(android.provider.OpenableColumns.DISPLAY_NAME)
            if (i >= 0 && c.moveToFirst()) c.getString(i) else null
        }
    }.getOrNull()?.takeIf { it.isNotBlank() } ?: uri.lastPathSegment?.substringAfterLast('/') ?: "file"
    val mime = ctx.contentResolver.getType(uri)?.takeIf { it.isNotBlank() } ?: "application/octet-stream"
    val declared = runCatching {
        ctx.contentResolver.query(uri, null, null, null, null)?.use { c ->
            val i = c.getColumnIndex(android.provider.OpenableColumns.SIZE)
            if (i >= 0 && c.moveToFirst()) c.getLong(i) else -1L
        }
    }.getOrNull() ?: -1L
    val size = if (declared > 0L) declared else runCatching {
        ctx.contentResolver.openAssetFileDescriptor(uri, "r")?.use { it.length } ?: -1L
    }.getOrNull() ?: -1L
    if (size < 0L) error("Could not determine that file's size")
    if (size > CHAT_FILE_MAX_BYTES) error("Files must be 1 GB or smaller")

    val started = Repo.chatAttachmentStart(id, name, size, mime)
        ?: error("The server did not start that upload")
    val aid = started.optString("aid").ifBlank { error("The server did not return an attachment id") }
    val chunk = started.optInt("chunk", CHAT_UPLOAD_CHUNK).coerceIn(64 * 1024, CHAT_UPLOAD_CHUNK)
    val textish = isChatTextFile(name, mime)
    val digest = MessageDigest.getInstance("SHA-256")
    val preview = StringBuilder()
    var offset = 0L

    val input = ctx.contentResolver.openInputStream(uri) ?: error("Could not open that file")
    input.use { stream ->
        val buf = ByteArray(chunk)
        while (true) {
            // Cloud and pipe providers hand out a few KB per read; every piece is one encrypted request, so fill it first.
            var n = 0
            while (n < buf.size) {
                val r = stream.read(buf, n, buf.size - n)
                if (r < 0) break
                n += r
            }
            if (n == 0) break
            val piece = if (n == buf.size) buf else buf.copyOf(n)
            digest.update(piece)
            if (textish && preview.length < CHAT_PREVIEW_BYTES) {
                val room = CHAT_PREVIEW_BYTES - preview.length
                preview.append(String(piece, 0, minOf(n, room), Charsets.UTF_8))
            }
            val final = offset + n >= size
            progress(offset + n, size)
            val answer = Repo.chatAttachmentChunk(id, aid, offset, piece, size, final,
                if (final) digest.digest().hex() else "")
            if (answer?.optBoolean("done") == true && !final) error("The server finished this upload early")
            offset += n
        }
    }
    if (offset != size) {
        if (offset == 0L && size == 0L) {
            val empty = ByteArray(0)
            progress(0L, 0L)
            Repo.chatAttachmentChunk(id, aid, 0L, empty, 0L, true,
                digest.digest().hex())
        } else error("That file changed while it was uploading; try again")
    }
    val text = if (textish) {
        val s = preview.toString()
        if (size > CHAT_PREVIEW_BYTES.toLong()) "$s\n…[preview truncated at 12 KB; full file uploaded]" else s
    } else "Uploaded ${chatFileSizeLabel(size)} to this server; text was not extracted from this file type."
    chatFileRecord(name, size, mime, aid, text)
}

/** Inline pictures/files the agent added to its answer. Download always lands in Downloads/Homelab. */
@Composable
internal fun ChatAttachments(views: List<ChatAttachmentView>, id: String, surface: androidx.compose.ui.graphics.Color,
                            accent: androidx.compose.ui.graphics.Color, text: androidx.compose.ui.graphics.Color,
                            mute: androidx.compose.ui.graphics.Color, onNote: (String) -> Unit) {
    if (views.isEmpty()) return
    val ctx = androidx.compose.ui.platform.LocalContext.current
    val scope = rememberCoroutineScope()
    Column(Modifier.fillMaxWidth().padding(top = 6.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
        views.forEach { v ->
            Surface(color = surface, shape = RoundedCornerShape(12.dp), modifier = Modifier.fillMaxWidth()) {
                Row(Modifier.padding(8.dp), verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    if (v.imageData.isNotBlank()) {
                        B64Thumb(v.imageData, Modifier.size(72.dp).clip(RoundedCornerShape(8.dp)))
                    } else {
                        IconText("📎", fontSize = 18.sp, color = accent)
                    }
                    Column(Modifier.weight(1f)) {
                        Text(chatAttachmentLabel(v), fontSize = 12.sp, color = text, maxLines = 1,
                            overflow = TextOverflow.Ellipsis)
                        Text("From the agent", fontSize = 10.sp, color = mute)
                    }
                    TextButton(enabled = v.imageData.isNotBlank() || v.downloadPath.isNotBlank(), onClick = {
                        scope.launch {
                            runCatching { saveChatAttachment(ctx, id, v) }
                                .onSuccess { onNote("Saved to $it") }
                                .onFailure { onNote("Could not save that attachment to this phone.") }
                        }
                    }) { Text("Download", fontSize = 11.sp) }
                }
            }
        }
    }
}

/** Uses the server's chunked file helper for server-held bytes; inline base64 never needs a network call. */
private suspend fun saveChatAttachment(ctx: android.content.Context, id: String, v: ChatAttachmentView): String =
    withContext(Dispatchers.IO) {
        val name = chatAttachmentFileName(v)
        when {
            v.downloadPath.isNotBlank() -> {
                val path = v.downloadPath
                val cached = fetchToCache(ctx, path, name) { off, piece ->
                    Repo.bytesAt(id, path + (if ('?' in path) "&" else "?") + "offset=$off&length=$piece")
                }
                saveToDownloads(ctx, name) { out -> cached.inputStream().use { it.copyTo(out) } }
            }
            v.imageData.isNotBlank() -> {
                val bytes = Base64.decode(v.imageData, Base64.DEFAULT)
                saveToDownloads(ctx, name) { it.write(bytes) }
            }
            else -> error("This attachment has no download link on the server")
        }
    }

@Composable
private fun B64Thumb(data: String, modifier: Modifier = Modifier) {
    val bmp = remember(data) {
        runCatching {
            val bytes = Base64.decode(data, Base64.DEFAULT)
            BitmapFactory.decodeByteArray(bytes, 0, bytes.size)
        }.getOrNull()
    }
    if (bmp != null) Image(bmp.asImageBitmap(), "Attached image", modifier, contentScale = ContentScale.Crop)
}

/** RAG sources, styled like the Ask-your-documents screen; tapping opens a note or a Paperless download. */
@Composable
private fun ChatSources(sources: List<JSONObject>, id: String, accent: androidx.compose.ui.graphics.Color,
                        mute: androidx.compose.ui.graphics.Color) {
    if (sources.isEmpty()) return
    val ctx = androidx.compose.ui.platform.LocalContext.current
    Column(Modifier.fillMaxWidth().padding(top = 4.dp), verticalArrangement = Arrangement.spacedBy(2.dp)) {
        sources.forEach { s ->
            Column(Modifier.fillMaxWidth().clip(RoundedCornerShape(8.dp))
                .clickable { openChatSource(ctx, id, s) }.padding(vertical = 5.dp)) {
                Text("[${s.optInt("n")}] " + s.optString("title"), fontSize = 12.sp, color = accent,
                    maxLines = 1, overflow = TextOverflow.Ellipsis)
                Text(s.optString("snippet"), fontSize = 11.sp, color = mute, maxLines = 2, overflow = TextOverflow.Ellipsis)
            }
        }
    }
}

private fun openChatSource(ctx: android.content.Context, id: String, s: JSONObject) {
    when {
        s.optString("kind") == "note" && s.optString("path").isNotBlank() -> FileTasks.run("Opening ${s.optString("title")}…") {
            val e = FEntry(s.optString("root", "notes"), s.optString("path"), s.optString("path").substringAfterLast('/'), false, 0, 0, "document")
            val f = fetchToCache(ctx, e.path, e.name) { off, piece -> Repo.filesRead(id, e.root, e.path, off, piece) }
            withContext(Dispatchers.Main) { openLocal(ctx, f, mimeOf(f.name)) } ?: "Opened"
        }
        s.optString("download").isNotBlank() -> FileTasks.run("Opening ${s.optString("title")}…") {
            val path = s.optString("download")
            val name = s.optString("title").ifBlank { "document" }.replace(Regex("[^A-Za-z0-9 ._-]"), "_") + ".pdf"
            val f = fetchToCache(ctx, path, name) { off, piece -> Repo.bytesAt(id, path + (if ('?' in path) "&" else "?") + "offset=$off&length=$piece") }
            withContext(Dispatchers.Main) { openLocal(ctx, f, "application/pdf") } ?: "Opened"
        }
    }
}

// --------------------------------------------------------------------------- rich answer rendering

private sealed interface MdBlock {
    data class Para(val text: String) : MdBlock
    data class Head(val text: String, val level: Int) : MdBlock
    data class Bullet(val text: String) : MdBlock
    data class Code(val text: String, val lang: String) : MdBlock
}

private val HEADING = Regex("^\\s{0,3}#{1,6}\\s+.*")
private val BULLET = Regex("^\\s*[-*]\\s+.*")

private fun parseAnswer(text: String): List<MdBlock> {
    val out = mutableListOf<MdBlock>()
    val lines = text.replace("\r\n", "\n").split("\n")
    val para = StringBuilder()
    fun flush() {
        if (para.isNotBlank()) { out += MdBlock.Para(para.toString().trim()); para.clear() }
    }
    var i = 0
    while (i < lines.size) {
        val line = lines[i]
        when {
            line.trim().startsWith("```") -> {
                flush()
                val lang = line.trim().removePrefix("```")
                val buf = StringBuilder(); i++
                while (i < lines.size && !lines[i].trim().startsWith("```")) { buf.append(lines[i]).append('\n'); i++ }
                out += MdBlock.Code(buf.toString().trimEnd(), lang)
            }
            HEADING.matches(line) -> {
                flush()
                val n = line.trimStart().takeWhile { it == '#' }.length
                out += MdBlock.Head(line.trimStart().removePrefix("#".repeat(n)).trim(), n)
            }
            BULLET.matches(line) -> { flush(); out += MdBlock.Bullet(line.trimStart().substring(1).trim()) }
            line.isBlank() -> flush()
            else -> { if (para.isNotEmpty()) para.append(' '); para.append(line.trim()) }
        }
        i++
    }
    flush()
    return out
}

@Composable
private fun RichAnswer(text: String, color: androidx.compose.ui.graphics.Color, surface: androidx.compose.ui.graphics.Color, accent: androidx.compose.ui.graphics.Color) {
    val clipboard = LocalClipboardManager.current
    val base = TextStyle(color = color, fontSize = 15.sp, lineHeight = 22.sp)
    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        remember(text) { parseAnswer(text) }.forEach { block ->
            when (block) {
                is MdBlock.Para -> Text(remember(block.text, base, surface) { inlineMd(block.text, base, surface) }, style = base)
                is MdBlock.Head -> Text(inlineMd(block.text, base.copy(fontWeight = FontWeight.Bold, fontSize = if (block.level <= 2) 18.sp else 16.sp), surface),
                    style = base.copy(fontWeight = FontWeight.Bold, fontSize = if (block.level <= 2) 18.sp else 16.sp))
                is MdBlock.Bullet -> Row {
                    Text("•  ", style = base, color = accent)
                    Text(remember(block.text, base, surface) { inlineMd(block.text, base, surface) }, style = base, modifier = Modifier.weight(1f))
                }
                is MdBlock.Code -> Column(Modifier.fillMaxWidth().clip(RoundedCornerShape(12.dp)).background(surface).padding(12.dp)) {
                    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                        Text(block.lang.ifBlank { "code" }, fontSize = 10.sp, color = accent, modifier = Modifier.weight(1f))
                        TextButton(onClick = { clipboard.setText(AnnotatedString(block.text)) }) { Text("Copy", fontSize = 10.sp) }
                    }
                    Text(block.text, fontFamily = FontFamily.Monospace, fontSize = 12.sp, color = color)
                }
            }
        }
    }
}

private fun inlineMd(text: String, base: TextStyle, surface: androidx.compose.ui.graphics.Color): AnnotatedString = buildAnnotatedString {
    pushStyle(SpanStyle(color = base.color, fontSize = base.fontSize, fontWeight = base.fontWeight, fontStyle = base.fontStyle))
    var i = 0
    while (i < text.length) {
        when {
            text.startsWith("**", i) -> {
                val end = text.indexOf("**", i + 2)
                if (end > 0) { withStyle(SpanStyle(fontWeight = FontWeight.Bold)) { append(text.substring(i + 2, end)) }; i = end + 2; continue }
            }
            text.startsWith("`", i) -> {
                val end = text.indexOf("`", i + 1)
                if (end > 0) {
                    withStyle(SpanStyle(fontFamily = FontFamily.Monospace, background = surface.copy(alpha = 0.85f), color = base.color)) { append(text.substring(i + 1, end)) }
                    i = end + 1; continue
                }
            }
            text.startsWith("*", i) -> {
                val end = text.indexOf("*", i + 1)
                if (end > 0) { withStyle(SpanStyle(fontStyle = androidx.compose.ui.text.font.FontStyle.Italic)) { append(text.substring(i + 1, end)) }; i = end + 1; continue }
            }
        }
        append(text[i]); i++
    }
    pop()
}
