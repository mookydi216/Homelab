package dev.homelab.phone

import android.content.Context
import android.net.Uri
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
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import kotlinx.coroutines.launch
import org.json.JSONArray
import org.json.JSONObject

/**
 * Local AI chat (2.92, owner: "a local AI page for talking with the AI the same way as the Claude app, in the app's
 * theme"). A list of conversations, then a chat with the model of your choice - the gaming PC's (GPU) or this
 * server's. Everything stays on your own machines; the conversations are kept on this phone.
 * Server: POST /v1/ai/chat {messages, model}, GET /v1/ai/models.
 */
object AiChats {
    /** One saved conversation as JSON text, with the two fields the list is ordered by. */
    private class Kept(val text: String, val pin: Boolean, val at: Long)

    /** Held for every read-change-write: the answer poller and the open screen write the same conversation. */
    internal val lock = Any()
    private var seen: String? = null                       // the stored text [kept] was read from
    private var kept = LinkedHashMap<String, Kept>()

    private fun sp(ctx: Context) = ctx.getSharedPreferences("aichat", Context.MODE_PRIVATE)
    private fun keep(c: JSONObject) = Kept(c.toString(), c.optBoolean("pin"), c.optLong("at"))

    /** A streaming answer reads and saves its chat several times a second, so only that chat is parsed, not all 200. */
    private fun chats(ctx: Context): LinkedHashMap<String, Kept> {
        val stored = sp(ctx).getString("list", "[]")
        if (stored !== seen) {
            val read = LinkedHashMap<String, Kept>()
            runCatching { JSONArray(stored).objects() }.getOrDefault(emptyList()).forEach { c -> read.putIfAbsent(c.optString("id"), keep(c)) }
            kept = read
            seen = stored
        }
        return kept
    }

    private fun store(ctx: Context, all: LinkedHashMap<String, Kept>) {
        val text = all.values.joinToString(",", "[", "]") { it.text }
        sp(ctx).edit().putString("list", text).apply()
        kept = all
        seen = text
    }

    fun all(ctx: Context): List<JSONObject> = synchronized(lock) { chats(ctx).values.toList() }.map { JSONObject(it.text) }
        .sortedWith(compareByDescending<JSONObject> { it.optBoolean("pin") }.thenByDescending { it.optLong("at") })
    fun get(ctx: Context, cid: String): JSONObject? = synchronized(lock) { chats(ctx)[cid] }?.let { JSONObject(it.text) }
    /** Pin a conversation to the top of the list (a plain boolean, so old chats need no migration). */
    fun togglePin(ctx: Context, cid: String) {
        synchronized(lock) { get(ctx, cid)?.let { save(ctx, it.put("pin", !it.optBoolean("pin"))) } }
    }
    fun save(ctx: Context, c: JSONObject) = synchronized(lock) {
        val cid = c.optString("id")
        val rest = chats(ctx).entries.filter { it.key != cid }
            .sortedWith(compareByDescending<Map.Entry<String, Kept>> { it.value.pin }.thenByDescending { it.value.at }).take(199)
        val all = linkedMapOf(cid to keep(c))
        rest.forEach { all[it.key] = it.value }
        store(ctx, all)
    }
    fun delete(ctx: Context, cid: String) = synchronized(lock) {
        store(ctx, LinkedHashMap(chats(ctx)).apply { remove(cid) })
    }
    fun new(model: String): JSONObject = JSONObject().put("id", java.util.UUID.randomUUID().toString().take(12)).put("title", "New chat")
        .put("model", model).put("at", System.currentTimeMillis()).put("messages", JSONArray())

    /** What the local model receives: the system prompt plus the last turns of the saved conversation. Messages
     *  the owner typed while an answer was running are excluded until that answer is sent. Used by AiChatWork so a
     *  queued question is asked from the same context no matter which screen (or app process) sends it. */
    fun payload(c: JSONObject): List<JSONObject> {
        val out = mutableListOf<JSONObject>()
        val system = c.optString("system")
        if (system.isNotBlank()) out += JSONObject().put("role", "system").put("content", system)
        val turns = c.optJSONArray("messages").objects().filter {
            it.optString("role") in listOf("user", "assistant") && !it.optBoolean("queued") && !it.optBoolean("duel")
        }.takeLast(20)
        turns.forEachIndexed { i, m ->
            if (i != turns.lastIndex && m.opt("content") is JSONArray) {
                val oldImages = m.optJSONArray("images")?.length() ?: 0
                val note = listOfNotNull(m.optString("text").takeIf { it.isNotBlank() },
                    if (oldImages > 0) "[$oldImages image(s) attached earlier]" else null).joinToString("\n")
                out += JSONObject().put("role", m.optString("role")).put("content", note)
            } else out += m
        }
        return out
    }

    var lastModel: String
        get() = Repo.app.getSharedPreferences("aichat", Context.MODE_PRIVATE).getString("model", "") ?: ""
        set(v) { Repo.app.getSharedPreferences("aichat", Context.MODE_PRIVATE).edit().putString("model", v).apply() }
}

/** The conversation list: newest first, a search box and a "New chat" button. */
@Composable
fun AiChatListScreen(id: String, nav: NavHostController) {
    val ctx = androidx.compose.ui.platform.LocalContext.current
    val p = ThemeState.palette
    val scope = rememberCoroutineScope()
    var q by remember { mutableStateOf("") }
    var tick by remember { mutableStateOf(0) }
    val chats = remember(tick) { AiChats.all(ctx) }
    var importOpen by remember { mutableStateOf(false) }
    var ocItems by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var importMsg by remember { mutableStateOf<String?>(null) }
    var importing by remember { mutableStateOf(false) }
    var syncing by remember { mutableStateOf(false) }
    var syncMsg by remember { mutableStateOf<String?>(null) }
    // 2026-11-29 (owner): start the permanent OpenCode server + a session from the AI chat list too. The service
    // is a systemd user unit on the server, so closing this app/window does not stop it.
    var ocBusy by remember(id) { mutableStateOf(false) }
    var ocOk by remember(id) { mutableStateOf<Boolean?>(null) }
    var ocNote by remember(id) { mutableStateOf<String?>(null) }
    val enc = Uri.encode(id)

    // The Local AI mini app and this app share their conversations through the server, not this phone's private storage.
    fun syncChats() {
        if (syncing) return
        syncing = true; syncMsg = null
        scope.launch {
            runCatching { ChatSync.pull(ctx, id) }
                .onFailure { syncMsg = "Offline — chats stay on this phone until the server is back." }
            tick++; syncing = false
        }
    }
    LaunchedEffect(id) { syncChats() }
    // 2026-11-30 (owner): files the AI sent with send-to-phone ([[send:]]), newest first, ready to download - also
    // the ones sent from an OpenCode session outside these chats.
    var aiFiles by remember(id) { mutableStateOf<List<ChatAttachmentView>>(emptyList()) }
    var aiFilesNote by remember(id) { mutableStateOf<String?>(null) }
    LaunchedEffect(id, tick) {
        aiFiles = runCatching { Repo.callAny(id, "GET", "/v1/ai/outbox?limit=5") as? JSONObject }.getOrNull()
            ?.optJSONArray("items").objects().map { r -> aiOutboxView(r) }.orEmpty()
    }

    /** One fixed server route: enables + starts the 0.0.0.0 OpenCode unit and opens a session inside it. */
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

    fun loadConversations() {
        importing = true
        scope.launch {
            runCatching { ocItems = Repo.ocConversations(id)?.optJSONArray("items").objects() }
                .onFailure { importMsg = it.message ?: "Could not reach OpenCode conversations" }
            importing = false
        }
    }

    fun importConversation(sid: String, all: Boolean = false) {
        importing = true
        importMsg = "Importing…"
        scope.launch {
            runCatching {
                val body = if (all) JSONObject().put("all", true)
                           else JSONObject().put("ids", JSONArray().put(sid))
                val r = Repo.ocConversationImport(id, body)
                val got = r?.optJSONArray("imported").objects()
                got.forEach { AiChats.save(ctx, it) }
                if (got.isEmpty()) "Already imported — nothing new." else "Imported ${got.size} conversation(s)."
            }.onSuccess { importMsg = it }
                .onFailure { importMsg = it.message ?: "Could not import that conversation" }
            importing = false
            tick++
            loadConversations()
        }
    }
    Box(Modifier.fillMaxSize()) {
        Column(Modifier.fillMaxSize()) {
            HlBackHeader("Local AI", { nav.popBackStack() }, kicker = "Server // AI") {
                TextButton(onClick = { startOpenCode() }, enabled = !ocBusy) {
                    Text(if (ocBusy) "Starting…" else "OpenCode", color = p.text, fontSize = 12.sp)
                }
            }
            Column(Modifier.padding(horizontal = 16.dp)) {
                HlSearchBar(q, { q = it }, "Search your chats")
                Spacer(Modifier.height(6.dp))
                Row(verticalAlignment = Alignment.CenterVertically) {
                    HlButton(if (syncing) "Syncing…" else "Sync chats", small = true) { syncChats() }
                    Spacer(Modifier.width(8.dp))
                    HlButton("Import conversations from OpenCode", small = true) {
                        importOpen = true
                        loadConversations()
                    }
                    Spacer(Modifier.width(8.dp))
                    HlButton(if (ocBusy) "Starting OpenCode…" else "Start OpenCode", small = true, enabled = !ocBusy) { startOpenCode() }
                }
                syncMsg?.let { Lbl(it) }
                ocNote?.let { Text(it, color = if (ocOk == true) Good else Bad, fontSize = 11.sp, maxLines = 2) }
            }
            LazyColumn(Modifier.weight(1f), contentPadding = androidx.compose.foundation.layout.PaddingValues(16.dp, 12.dp, 16.dp, 96.dp)) {
                val shown = chats.filter { c -> q.isBlank() || Fuzzy.matches(q, c.optString("title")) ||
                    c.optString("system").contains(q, true) ||
                    c.optJSONArray("messages").objects().any { m ->
                        m.optString("text").contains(q, true) || m.optString("content").contains(q, true) ||
                            m.optJSONArray("files").objects().any { f -> f.optString("text").contains(q, true) }
                    } }
                if (aiFiles.isNotEmpty() && q.isBlank()) item(key = "ai-files") {
                    Column(Modifier.fillMaxWidth().padding(bottom = 12.dp)) {
                        Text("Files from the AI", fontSize = 15.sp, color = p.text, fontWeight = androidx.compose.ui.text.font.FontWeight.SemiBold)
                        ChatAttachments(aiFiles, id, p.surf2, p.acc, p.text, p.mute) { aiFilesNote = it }
                        aiFilesNote?.let { Text(it, fontSize = 12.sp, color = p.acc) }
                    }
                }
                if (shown.isEmpty()) item {
                    if (chats.isEmpty()) EmptyState("No chats yet", "Ask anything, or let the agent check the server, search the web or change files.",
                        "Start a chat") { val c = AiChats.new(AiChats.lastModel); AiChats.save(ctx, c); tick++; nav.navigate("aichat/$enc/${c.optString("id")}") }
                    else Lbl("Nothing matches.")
                }
                itemsSafe(shown, key = { it.optString("id") }) { c ->
                    Row(Modifier.fillMaxWidth().clip(RoundedCornerShape(12.dp)).clickable { nav.navigate("aichat/$enc/${c.optString("id")}") }
                        .padding(vertical = 14.dp, horizontal = 4.dp), verticalAlignment = Alignment.CenterVertically) {
                        Column(Modifier.weight(1f)) {
                            Text((if (c.optBoolean("pin")) "📌 " else "") + c.optString("title"), fontSize = 17.sp, color = p.text, maxLines = 1, overflow = TextOverflow.Ellipsis)
                            Text(c.optString("model").ifBlank { "automatic model" }, fontSize = 13.sp, color = p.mute, maxLines = 1, overflow = TextOverflow.Ellipsis)
                        }
                        Text(agoShort(c.optLong("at")), fontSize = 13.sp, color = p.mute)
                    }
                }
            }
        }
        Row(Modifier.align(Alignment.BottomEnd).navigationBarsPadding().padding(20.dp).clip(RoundedCornerShape(28.dp)).background(p.acc)
            .clickable { val c = AiChats.new(AiChats.lastModel); AiChats.save(ctx, c); tick++; nav.navigate("aichat/$enc/${c.optString("id")}") }
            .padding(horizontal = 22.dp, vertical = 14.dp), verticalAlignment = Alignment.CenterVertically) {
            Text("+  New chat", color = p.bg, fontSize = 16.sp, fontWeight = FontWeight.SemiBold)
        }

        if (importOpen) AlertDialog(onDismissRequest = { importOpen = false },
            title = { Text("OpenCode conversations") }, text = {
                Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    Text("Bring the chats you had in OpenCode into this phone's local AI chat list.", fontSize = 12.sp, color = p.mute)
                    importMsg?.let { Text(it, fontSize = 12.sp, color = p.acc) }
                    HlButton("Import all (${ocItems.size})", small = true, enabled = !importing && ocItems.isNotEmpty()) {
                        importConversation("", all = true)
                    }
                    if (importing) Text("Working…", fontSize = 12.sp, color = p.mute)
                    if (ocItems.isEmpty() && !importing) Text("No OpenCode conversations found.", fontSize = 12.sp, color = p.mute)
                    ocItems.forEach { c ->
                        val sid = c.optString("id")
                        Column(Modifier.fillMaxWidth().padding(vertical = 4.dp)) {
                            Text(c.optString("title").ifBlank { "Untitled chat" }, fontSize = 13.sp)
                            Text("${c.optInt("count")} message(s)", fontSize = 11.sp, color = p.mute)
                            HlButton("Import", small = true, enabled = !importing) { importConversation(sid) }
                        }
                    }
                }
            }, confirmButton = { TextButton(onClick = { importOpen = false }) { Text("Close") } })
    }
}
