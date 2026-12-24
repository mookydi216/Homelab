package dev.homelab.phone

import android.content.Context
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.delay
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlin.coroutines.coroutineContext
import org.json.JSONArray
import org.json.JSONObject
import java.util.concurrent.ConcurrentHashMap

/**
 * Local AI chat jobs live here, not in a screen (owner, 2026-11-24: "keep the chat running if I leave the page or
 * close the app", and "let me send more messages while it is thinking"). The server keeps the answer running; this
 * object keeps polling it from the application process, writes every new token into the saved conversation, and
 * drains messages the owner sent while a previous answer was still being made. Reopening the page (or the app)
 * attaches to the job again from the saved chat; nothing is lost.
 */
object AiChatWork {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val polls = ConcurrentHashMap<String, Job>()
    private val servers = ConcurrentHashMap<String, String>()  // chat id -> server, so background writes can sync too
    private val starts = ConcurrentHashMap<String, Job>()      // requests whose job id is not known yet
    /** Emits the chat id whenever a saved conversation changed, so any open copy of this chat can refresh. */
    val changes = MutableSharedFlow<String>(extraBufferCapacity = 256)

    private fun key(server: String, cid: String) = "$server|$cid"
    private fun messages(c: JSONObject): MutableList<JSONObject> = c.optJSONArray("messages").objects().toMutableList()

    /** Reads, changes and saves one chat without another writer in between; [change] says whether anything changed.
     *  False when the chat is gone. */
    private inline fun edit(ctx: Context, cid: String, change: (JSONObject) -> Boolean): Boolean {
        synchronized(AiChats.lock) {
            val c = AiChats.get(ctx, cid) ?: return false
            if (change(c)) save(ctx, c)
        }
        return true
    }

    /** A change from a screen, applied to the chat as saved now (an answer may have grown since the screen last looked). */
    fun update(ctx: Context, cid: String, change: (JSONObject) -> Unit): Boolean = edit(ctx, cid) { change(it); true }

    /** One poller per chat: a new one takes over from one that is still winding down. */
    private fun poll(server: String, cid: String, block: suspend () -> Unit) {
        polls.put(key(server, cid), scope.launch { block() })?.cancel()
    }

    /** An answer goes above the questions that still wait, so each question is followed by its own answer. */
    private fun addAnswer(list: MutableList<JSONObject>, m: JSONObject) {
        val at = list.indexOfFirst { it.optBoolean("queued") }
        list.add(if (at < 0) list.size else at, m)
    }

    private fun question(c: JSONObject) =
        messages(c).lastOrNull { it.optString("role") == "user" && !it.optBoolean("queued") }?.let(::textOf).orEmpty()
    private fun workDelay(failures: Int) = minOf(2_000L, 150L shl failures.coerceIn(0, 4))
    private fun textOf(m: JSONObject): String {
        val stored = m.optString("text")
        if (stored.isNotBlank()) return stored
        return when (val c = m.opt("content")) {
            is String -> c
            is JSONArray -> (0 until c.length()).mapNotNull {
                runCatching { (c.opt(it) as? JSONObject)?.takeIf { p -> p.optString("type") == "text" }?.optString("text") }.getOrNull()
            }.filter { it.isNotBlank() }.joinToString("\n")
            else -> ""
        }
    }

    /**
     * The server sends the agent's parts in order: thought, tool, thought, tool… Each becomes its own message,
     * placed just before the answer bubble, so the conversation reads like the agent is working in real time.
     * Identical cards are kept as-is from poll to poll so the list does not jump and no needless write is saved.
     */
    private fun mergeActivity(c: JSONObject, jid: String, raw: JSONArray?): Boolean {
        val fresh = mutableListOf<JSONObject>()
        if (raw != null) for (i in 0 until raw.length()) {
            val a = raw.optJSONObject(i) ?: continue
            val kind = a.optString("kind").ifBlank { "tool" }
            fresh += JSONObject()
                .put("role", "activity").put("kind", kind).put("activity_of", jid)
                .put("activity_id", a.optString("id"))
                .put("name", a.optString("name"))
                .put("title", a.optString("title"))
                .put("text", if (kind == "thought") a.optString("text") else "")
                .put("status", a.optString("status"))
                .put("input", a.optString("input"))
                .put("out", a.optString("out"))
                .put("now", a.optString("now"))
                .put("tools", a.optInt("tools"))
                .put("model", a.optString("model"))
                .put("tokens", a.optInt("tokens"))
                .put("live", a.optBoolean("live"))
        }
        val list = messages(c)
        val mine = { m: JSONObject -> m.optString("role") == "activity" && m.optString("activity_of") == jid }
        val old = list.filter(mine)
        if (old.size == fresh.size && old.zip(fresh).all { (o, n) -> o.toString() == n.toString() }) return false
        val kept = list.filterNot(mine).toMutableList()
        val at = kept.indexOfLast { it.optString("role") == "assistant" && it.optString("stream") == jid }
        kept.addAll(if (at < 0) kept.size else at, fresh)
        c.put("messages", JSONArray(kept))
        return true
    }

    /** When the turn ends, its cards stop animating but stay in the chat as the agent's step-by-step log. */
    private fun settleActivity(c: JSONObject, jid: String) {
        val list = messages(c)
        var changed = false
        list.forEach { m ->
            if (m.optString("role") == "activity" && m.optString("activity_of") == jid && m.optBoolean("live")) {
                m.put("live", false)
                changed = true
            }
        }
        if (changed) c.put("messages", JSONArray(list))
    }

    fun save(ctx: Context, c: JSONObject) {
        AiChats.save(ctx, c)
        c.optString("id").takeIf { it.isNotBlank() }?.let { cid ->
            servers[cid]?.let { ChatSync.push(ctx, it, c) }
            changes.tryEmit(cid)
        }
    }

    /** The stream this chat is waiting for, if any (older chats carry the job on the assistant message). */
    fun streamOf(c: JSONObject): String = c.optString("stream").ifBlank {
        messages(c).firstOrNull { it.optString("stream").isNotBlank() }?.optString("stream").orEmpty()
    }

    private fun isRunning(c: JSONObject) = streamOf(c).isNotBlank() || c.optBoolean("duel_running") ||
        c.optBoolean("agent_running") || c.optBoolean("working")

    fun isBusy(c: JSONObject) = isRunning(c) || messages(c).any { it.optBoolean("queued") }

    /** Reattach after opening the chat. Only one poller per server/chat exists in this process. */
    fun attach(ctx: Context, server: String, cid: String) {
        servers[cid] = server
        val k = key(server, cid)
        synchronized(AiChats.lock) {
            if (polls[k]?.isActive == true || starts[k]?.isActive == true) return
            val c = AiChats.get(ctx, cid) ?: return
            val jid = streamOf(c)
            when {
                jid.isNotBlank() -> poll(server, cid) { pollSingle(ctx, server, cid, jid) }
                c.optBoolean("duel_running") -> poll(server, cid) { pollDuel(ctx, server, cid) }
                c.optBoolean("agent_running") -> poll(server, cid) { pollClaude(ctx, server, cid) }
                else -> {
                    // "working" without a start in this process: the app was killed before the job id was saved.
                    // Ask that question again as a queued turn instead of silently losing it.
                    if (c.optBoolean("working")) {
                        val list = messages(c)
                        val at = list.indexOfLast { it.optString("role") == "user" && !it.optBoolean("queued") }
                        if (at >= 0 && list.subList(at + 1, list.size).none { it.optString("role") == "assistant" }) {
                            list[at].put("queued", true)
                            c.put("messages", JSONArray(list))
                        }
                        c.put("working", false)
                        save(ctx, c)
                    }
                    scope.launch { drain(ctx, server, cid) }
                }
            }
        }
    }

    /** "Edit" on an earlier message: drop that message's question and everything after it before asking again. */
    fun truncate(ctx: Context, cid: String, at: Int) {
        edit(ctx, cid) { c ->
            val list = messages(c)
            if (at in list.indices) c.put("messages", JSONArray(list.take(at)))
            at in list.indices
        }
    }

    /** Send now when idle; otherwise leave the message marked "queued" and send it when this answer finishes. */
    fun enqueue(ctx: Context, server: String, cid: String, message: JSONObject) {
        servers[cid] = server
        synchronized(AiChats.lock) {
            val c = AiChats.get(ctx, cid) ?: return
            val busy = isBusy(c)
            if (busy) message.put("queued", true)
            if (c.optString("title") == "New chat") c.put("title", textOf(message).take(60))
            c.put("messages", JSONArray(messages(c) + message)).put("error", "")
            if (!busy) {
                begin(ctx, server, c)
                return
            }
            save(ctx, c)
        }
        attach(ctx, server, cid)
    }

    /** Discard the answer after the last question and ask it again. */
    fun regenerate(ctx: Context, server: String, cid: String) {
        scope.launch {
            synchronized(AiChats.lock) {
                val c = AiChats.get(ctx, cid) ?: return@launch
                if (isBusy(c)) return@launch
                val list = messages(c)
                val at = list.indexOfLast { it.optString("role") == "user" }
                if (at < 0) return@launch
                c.put("messages", JSONArray(list.take(at + 1)))
                begin(ctx, server, c)
            }
        }
    }

    fun stop(ctx: Context, server: String, cid: String) {
        scope.launch {
            val c = AiChats.get(ctx, cid) ?: return@launch
            val jid = streamOf(c)
            if (jid.isNotBlank()) runCatching { Repo.aiChatStreamStop(server, jid) }
            if (c.optBoolean("duel_running")) messages(c).lastOrNull { it.optBoolean("duel") }?.let { m ->
                listOf("a", "b").forEach { side ->
                    m.optJSONObject(side)?.optString("jid").orEmpty().takeIf { it.isNotBlank() }?.let {
                        runCatching { Repo.aiChatStreamStop(server, it) }
                    }
                }
            }
            if (c.optBoolean("agent_running")) runCatching { Repo.claudeStop(server) }
            if (jid.isNotBlank()) finishSingle(ctx, server, cid, jid)
            finishDuel(ctx, server, cid)
            finishClaude(ctx, server, cid)
        }
    }

    /** Send the oldest message the owner typed while another answer was running. */
    private fun drain(ctx: Context, server: String, cid: String) {
        synchronized(AiChats.lock) {
            val c = AiChats.get(ctx, cid) ?: return
            if (isRunning(c)) return
            val list = messages(c)
            val next = list.firstOrNull { it.optString("role") == "user" && it.optBoolean("queued") } ?: return
            next.remove("queued")
            c.put("messages", JSONArray(list))
            begin(ctx, server, c)
        }
    }

    /** Asks the last question of [c] that is not waiting. The caller holds the lock, so a question starts only once. */
    private fun begin(ctx: Context, server: String, c: JSONObject) {
        c.put("working", true).put("error", "").put("hiccup", 0)
        save(ctx, c)
        val cid = c.optString("id")
        val k = key(server, cid)
        val job = scope.launch(start = CoroutineStart.LAZY) {
            try {
                ask(ctx, server, cid, c)
            } catch (e: Exception) {
                edit(ctx, cid) { it.put("working", false).put("error", friendlyError(e)); true }
                drain(ctx, server, cid)
            } finally {
                starts.remove(k, coroutineContext[Job])
            }
        }
        starts[k] = job
        job.start()
    }

    private suspend fun ask(ctx: Context, server: String, cid: String, c: JSONObject) {
        val mode = c.optString("mode").ifBlank { "oc" }
        val model = c.optString("model")
        val showThinking = c.optBoolean("show_thinking")
        when {
            mode == "local" && c.optBoolean("duel") -> {
                val payload = AiChats.payload(c)
                suspend fun side(m: String): JSONObject {
                    val r = runCatching { Repo.aiChatStreamStart(server, payload, m, showThinking) }
                    val jid = r.getOrNull()?.optString("job").orEmpty()
                    return JSONObject().put("model", m).put("jid", jid)
                        .put("text", "").put("seen", 0).put("where", "").put("ms", 0).put("tokens", 0)
                        .apply { if (jid.isBlank()) put("error", friendlyError(r.exceptionOrNull() ?: IllegalStateException("That model did not start"))) }
                }
                val a = side(c.optString("duelA"))
                val b = side(c.optString("duelB"))
                edit(ctx, cid) { fresh ->
                    val list = messages(fresh)
                    addAnswer(list, JSONObject().put("role", "assistant").put("duel", true).put("content", "").put("text", "").put("a", a).put("b", b))
                    fresh.put("messages", JSONArray(list)).put("duel_running", true).put("working", false)
                    true
                }
                if (a.optString("jid").isNotBlank() || b.optString("jid").isNotBlank()) poll(server, cid) { pollDuel(ctx, server, cid) }
                else finishDuel(ctx, server, cid)
            }
            mode == "agent" && c.optBoolean("search") -> {
                var j = Repo.ask(server, question(c))
                var n = 0
                while (j?.optString("state").orEmpty() in setOf("queued", "running") && n++ < 120) {
                    delay(1_000)
                    j = Repo.askJob(server, j?.optString("id").orEmpty())
                }
                val answer = j?.optString("answer").orEmpty()
                edit(ctx, cid) { fresh ->
                    val list = messages(fresh)
                    if (answer.isNotBlank()) addAnswer(list, JSONObject().put("role", "assistant").put("content", answer).put("text", answer)
                        .put("where", j?.optString("where").orEmpty()).put("sources", j?.optJSONArray("sources") ?: JSONArray()))
                    else fresh.put("error", j?.optString("error").orEmpty().ifBlank { "The document search didn't answer." })
                    fresh.put("messages", JSONArray(list)).put("working", false)
                    true
                }
                drain(ctx, server, cid)
            }
            mode == "agent" -> {
                val first = messages(c).count { it.optString("role") == "user" && !it.optBoolean("queued") } <= 1
                Repo.ask(server, question(c), first)
                edit(ctx, cid) { it.put("working", false).put("agent_running", true).put("last_seen", -1); true }
                poll(server, cid) { pollClaude(ctx, server, cid) }
            }
            else -> {
                val payload = AiChats.payload(c)
                val started = runCatching { Repo.aiChatStreamStart(server, payload, model, showThinking, agent = mode == "oc") }
                val jid = started.getOrNull()?.optString("job").orEmpty()
                val problem = started.exceptionOrNull()
                if (jid.isNotBlank()) {
                    edit(ctx, cid) { fresh ->
                        val list = messages(fresh)
                        addAnswer(list, JSONObject().put("role", "assistant").put("content", "").put("text", "").put("reasoning", "")
                            .put("where", "").put("model", model).put("ms", 0).put("tokens", 0).put("stream", jid).put("seen", 0))
                        fresh.put("messages", JSONArray(list)).put("stream", jid).put("working", false).put("seen", 0)
                        true
                    }
                    poll(server, cid) { pollSingle(ctx, server, cid, jid) }
                } else {
                    // Old server without streaming: the buffered route still answers, just without live tokens.
                    val old = (problem as? Api.HttpError)?.code == 404
                    val reply = if (old) runCatching { Repo.aiChat(server, payload, model) } else null
                    edit(ctx, cid) { fresh ->
                        val ans = reply?.getOrNull()
                        if (reply?.isSuccess == true) {
                            val list = messages(fresh)
                            addAnswer(list, JSONObject().put("role", "assistant").put("content", ans?.optString("text").orEmpty())
                                .put("text", ans?.optString("text").orEmpty()).put("where", ans?.optString("where").orEmpty())
                                .put("model", ans?.optString("model").orEmpty().ifBlank { model }))
                            fresh.put("messages", JSONArray(list))
                        } else fresh.put("error", friendlyError(reply?.exceptionOrNull() ?: problem ?: IllegalStateException("The AI did not start")))
                        fresh.put("working", false)
                        true
                    }
                    drain(ctx, server, cid)
                }
            }
        }
    }

    private fun finishSingle(ctx: Context, server: String, cid: String, jid: String,
                             finalText: String? = null, where: String = "", error: String = "") {
        edit(ctx, cid) { c ->
            if (streamOf(c) != jid) return          // Stop and the poller can both get here
            val list = messages(c)
            list.forEach { m ->
                if (m.optString("stream") == jid) {
                    finalText?.let { m.put("content", it).put("text", it) }
                    if (where.isNotBlank()) m.put("where", where)
                    // Keep the link for the thought/tool cards even after the live job id is cleared.
                    if (m.optString("role") == "assistant") m.put("activity_of", jid)
                    m.remove("stream")
                }
            }
            c.put("messages", JSONArray(list)).put("stream", "").put("working", false)
            settleActivity(c, jid)
            if (error.isNotBlank()) c.put("error", error)
            true
        }
        scope.launch { drain(ctx, server, cid) }
    }

    private suspend fun pollSingle(ctx: Context, server: String, cid: String, jid: String) {
        var failures = 0
        var seen = AiChats.get(ctx, cid)?.optInt("seen", 0) ?: 0
        var quiet = 0   // ticks with no new text yet: back off instead of re-reading the whole stream every 150 ms
        try {
            while (true) {
                delay(workDelay(if (failures > 0) failures else quiet))
                val attempt = runCatching { Repo.aiChatStreamPoll(server, jid) }
                currentCoroutineContext().ensureActive()
                val st = attempt.getOrNull()
                if (st == null) {
                    if ((attempt.exceptionOrNull() as? Api.HttpError)?.code == 404) {
                        finishSingle(ctx, server, cid, jid,
                            error = "The AI server restarted and lost this answer. Your text so far is kept — tap Regenerate.")
                        return
                    }
                    failures++
                    val there = edit(ctx, cid) { c ->
                        if (streamOf(c) != jid) return
                        c.put("hiccup", failures)
                        true
                    }
                    if (!there) return
                    if (failures > 20) {
                        finishSingle(ctx, server, cid, jid,
                            error = "Lost contact with the AI; your text so far is kept — tap Regenerate.")
                        return
                    }
                    continue
                }
                failures = 0
                val full = st.optString("text")
                val grew = full.length > seen
                if (grew) seen = full.length
                quiet = if (grew) 0 else quiet + 1
                val there = edit(ctx, cid) { c ->
                    if (streamOf(c) != jid) return      // stopped, or the chat was cleared
                    val list = messages(c)
                    var changed = false
                    list.forEach { m ->
                        if (m.optString("stream") == jid) {
                            if (grew) m.put("content", full).put("text", full).put("seen", seen)
                            st.optString("reasoning").takeIf { it.isNotBlank() }?.let { m.put("reasoning", it) }
                            // Item #8: keep pictures/files the agent produced so the chat can render and download them.
                            listOf("steps", "images", "files", "attachments").forEach { field ->
                                st.optJSONArray(field)?.takeIf { it.length() > 0 }?.let { m.put(field, it) }
                            }
                            st.optString("model").takeIf { it.isNotBlank() }?.let { m.put("model", it) }
                            m.put("ms", st.optLong("ms")).put("tokens", st.optInt("tokens"))
                            st.optString("where").takeIf { it.isNotBlank() }?.let { m.put("where", it) }
                            changed = true
                        }
                    }
                    c.put("messages", JSONArray(list)).put("seen", seen).put("hiccup", 0)
                    val activityChanged = st.optJSONArray("activity")?.let { mergeActivity(c, jid, it) } ?: false
                    changed || activityChanged
                }
                if (!there) return
                val problem = st.optString("error")
                when {
                    problem.isNotBlank() -> { finishSingle(ctx, server, cid, jid, error = problem); return }
                    st.optBoolean("done") -> { finishSingle(ctx, server, cid, jid, finalText = full, where = st.optString("where")); return }
                }
            }
        } finally {
            if (failures > 0) edit(ctx, cid) { it.put("hiccup", 0); true }
            polls.remove(key(server, cid), coroutineContext[Job])
        }
    }

    private fun finishDuel(ctx: Context, server: String, cid: String) {
        edit(ctx, cid) { c ->
            if (!c.optBoolean("duel_running")) return
            val list = messages(c)
            list.lastOrNull { it.optBoolean("duel") }?.let { m ->
                listOf("a", "b").forEach { m.optJSONObject(it)?.put("jid", "") }
                val summary = "A:\n${m.optJSONObject("a")?.optString("text").orEmpty()}\n\nB:\n${m.optJSONObject("b")?.optString("text").orEmpty()}".trim()
                m.put("content", summary).put("text", summary)
            }
            c.put("messages", JSONArray(list)).put("duel_running", false).put("working", false)
            true
        }
        scope.launch { drain(ctx, server, cid) }
    }

    private suspend fun pollDuel(ctx: Context, server: String, cid: String) {
        val done = mutableSetOf<String>()
        val fails = mutableMapOf<String, Int>()
        var quiet = 0
        try {
            while (done.size < 2) {
                delay(workDelay(maxOf(fails.values.maxOrNull() ?: 0, quiet)))
                val jobs = AiChats.get(ctx, cid)?.takeIf { it.optBoolean("duel_running") }?.let(::messages)
                    ?.lastOrNull { it.optBoolean("duel") } ?: return
                quiet++
                for (side in listOf("a", "b") - done) {
                    val jid = jobs.optJSONObject(side)?.optString("jid").orEmpty()
                    if (jid.isBlank()) { done += side; continue }
                    val poll = runCatching { Repo.aiChatStreamPoll(server, jid) }
                    currentCoroutineContext().ensureActive()
                    val st = poll.getOrNull()
                    var problem = st?.optString("error").orEmpty()
                    if (st == null) {
                        val gone = (poll.exceptionOrNull() as? Api.HttpError)?.code == 404
                        val n = (fails[side] ?: 0) + 1
                        fails[side] = n
                        if (n <= if (gone) 1 else 12) continue
                        problem = if (gone) "The AI server restarted; this side is lost."
                            else "Lost contact with that model; its text so far is kept."
                    }
                    fails.remove(side)
                    if (st == null || problem.isNotBlank() || st.optBoolean("done")) done += side
                    // The chat is read again here: a poll can take seconds, and a message may have been queued meanwhile.
                    edit(ctx, cid) { c ->
                        if (!c.optBoolean("duel_running")) return
                        val list = messages(c)
                        val s = list.lastOrNull { it.optBoolean("duel") }?.optJSONObject(side) ?: return
                        val full = st?.optString("text").orEmpty()
                        val grew = full.length > s.optInt("seen")
                        if (grew) { s.put("text", full).put("seen", full.length); quiet = 0 }
                        if (st != null) {
                            st.optString("model").takeIf { it.isNotBlank() }?.let { s.put("model", it) }
                            s.put("ms", st.optLong("ms")).put("tokens", st.optInt("tokens"))
                            st.optString("where").takeIf { it.isNotBlank() }?.let { s.put("where", it) }
                        }
                        if (problem.isNotBlank()) s.put("error", problem)
                        c.put("messages", JSONArray(list))
                        grew || side in done
                    }
                }
            }
        } finally {
            polls.remove(key(server, cid), coroutineContext[Job])
        }
        finishDuel(ctx, server, cid)
    }

    private fun finishClaude(ctx: Context, server: String, cid: String) {
        edit(ctx, cid) { c ->
            if (!c.optBoolean("agent_running")) return
            c.put("agent_running", false)
            true
        }
        drain(ctx, server, cid)
    }

    private suspend fun pollClaude(ctx: Context, server: String, cid: String) {
        var pollsRun = 0
        var failures = 0
        try {
            while (AiChats.get(ctx, cid)?.optBoolean("agent_running") == true) {
                delay(minOf(15_000L, 1_500L shl failures.coerceAtMost(4)))
                val st = runCatching { Repo.claude(server) }.getOrNull()
                currentCoroutineContext().ensureActive()
                if (st == null) { failures++; continue }
                failures = 0
                val entries = st.optJSONArray("m").objects()
                val status = st.optString("st")
                var first = false
                edit(ctx, cid) { c ->
                    // "i" numbers the session's entries; counting them stops working at the 200 the server sends.
                    val seen = c.optInt("last_seen", -1)
                    val newest = entries.lastOrNull()?.optInt("i") ?: -1
                    first = seen < 0 && entries.isNotEmpty()
                    val fresh = if (first) emptyList() else entries.filter { it.optInt("i") > seen }
                    if (first) {
                        // Start at the question just asked: a quick answer may be there already.
                        val asked = question(c).trim()
                        c.put("last_seen", entries.lastOrNull { it.optString("r") == "u" && it.optString("x").trim() == asked }?.optInt("i") ?: newest)
                    } else if (fresh.isNotEmpty()) {
                        val list = messages(c)
                        fresh.forEach { e ->
                            val role = when (e.optString("r")) { "a" -> "assistant"; "t" -> "tool"; "e" -> "error"; else -> return@forEach }
                            addAnswer(list, JSONObject().put("role", role).put("content", e.optString("x")))
                        }
                        c.put("last_seen", newest).put("messages", JSONArray(list))
                    }
                    val shown = c.optJSONObject("perm")?.toString() ?: "{}"
                    val asks = (if (status == "perm") st.optJSONObject("pm") else null) ?: JSONObject()
                    if (!first) c.put("perm", asks)
                    // A quiet "run" tick is not saved: it would rewrite and upload the whole conversation.
                    first || fresh.isNotEmpty() || status == "perm" || asks.toString() != shown
                }
                if (first) continue
                pollsRun++
                if (pollsRun >= 2 && status != "run" && status != "perm") {
                    finishClaude(ctx, server, cid)
                    return
                }
            }
        } finally {
            polls.remove(key(server, cid), coroutineContext[Job])
        }
    }
}

// --------------------------------------------------------------------------- chat commands (Claude-Code style "/")

/** A deliberately small local command set; no server round trip just to draw the menu. */
internal data class ChatSlashCommand(val name: String, val description: String)

internal val CHAT_SLASH_COMMANDS: List<ChatSlashCommand> = listOf(
    ChatSlashCommand("help", "Show these commands"),
    ChatSlashCommand("clear", "Clear this conversation"),
    ChatSlashCommand("model", "Choose a model"),
    ChatSlashCommand("files", "Attach a file"),
    ChatSlashCommand("image", "Attach a photo"),
)

/** The text after "/" while the owner is still choosing a command. A space means the command is chosen. */
internal fun chatSlashQuery(input: String): String? {
    if (!input.startsWith("/")) return null
    val rest = input.substring(1)
    return if (' ' in rest || '\n' in rest) null else rest
}

/** The popup list: prefix match, case-insensitive, in the order of the list. */
internal fun chatSlashSuggestions(input: String,
                                 commands: List<ChatSlashCommand> = CHAT_SLASH_COMMANDS): List<ChatSlashCommand> {
    val q = chatSlashQuery(input)?.trim() ?: return emptyList()
    return commands.filter { it.name.startsWith(q, ignoreCase = true) }
}

/** Exact command typed ("/clear", "/CLEAR "), or null while the owner is still filtering. */
internal fun chatSlashCommand(input: String,
                             commands: List<ChatSlashCommand> = CHAT_SLASH_COMMANDS): ChatSlashCommand? {
    val typed = input.trim().removePrefix("/").substringBefore(' ')
    return commands.firstOrNull { it.name.equals(typed, ignoreCase = true) }
}

/** Text put in the input when a command is picked; a trailing space opens its arguments (Claude Code style). */
internal fun chatSlashText(command: ChatSlashCommand): String = "/${command.name} "

// --------------------------------------------------------------------------- agent -> phone attachments

/** One thing the agent put in the chat. `imageData` is bare base64; `downloadPath` is an authenticated server route. */
internal data class ChatAttachmentView(
    val key: String,
    val name: String,
    val size: Long = 0L,
    val mime: String = "",
    val imageData: String = "",
    val downloadPath: String = "",
)

internal const val CHAT_ATTACHMENT_DOWNLOAD_PATH = "/v1/ai/chat/attachment/%s/download"

/** One row of GET /v1/ai/outbox (a file the AI sent) as the chat's download card. Pure (JVM-testable). */
internal fun aiOutboxView(r: JSONObject): ChatAttachmentView {
    val aid = r.optString("aid")
    return ChatAttachmentView("file:$aid", r.optString("name").ifBlank { "file" }, r.optLong("size"), r.optString("mime"),
        "", if (aid.isNotBlank()) CHAT_ATTACHMENT_DOWNLOAD_PATH.format(aid) else "")
}

private fun chatBase64(raw: String): String = raw.substringAfter("base64,", raw).trim()

/**
 * Messages written by the agent can carry `images` (base64 or data URLs) and `files` / `attachments` (a server
 * `aid`, a server `path`, or inline base64). Parse only what the UI can actually show or download; duplicate ids
 * are dropped so a retried answer does not paint the same picture twice.
 */
internal fun chatAttachmentViews(m: JSONObject): List<ChatAttachmentView> {
    val out = LinkedHashMap<String, ChatAttachmentView>()
    fun add(view: ChatAttachmentView) { out.putIfAbsent(view.key, view) }
    m.optJSONArray("images")?.let { arr ->
        for (i in 0 until arr.length()) when (val v = arr.opt(i)) {
            is String -> {
                val data = chatBase64(v)
                if (data.isNotBlank()) add(ChatAttachmentView("img:$data", "Photo ${i + 1}", mime = "image/jpeg", imageData = data))
            }
            is JSONObject -> {
                val data = chatBase64(v.optString("data").ifBlank { v.optString("base64") }
                    .ifBlank { v.optString("url") })
                val aid = v.optString("aid")
                val path = v.optString("path").ifBlank { v.optString("download") }
                val key = "img:" + aid.ifBlank { path.ifBlank { data } } + i
                add(ChatAttachmentView(key, v.optString("name").ifBlank { "Photo ${i + 1}" },
                    v.optLong("size"), v.optString("mime").ifBlank { "image/jpeg" }, data,
                    if (aid.isNotBlank()) CHAT_ATTACHMENT_DOWNLOAD_PATH.format(aid) else path))
            }
        }
    }
    listOf("files", "attachments").forEach { field ->
        m.optJSONArray(field)?.let { arr ->
            for (i in 0 until arr.length()) {
                val v = arr.optJSONObject(i) ?: continue
                val aid = v.optString("aid")
                val path = v.optString("path").ifBlank { v.optString("download") }
                val data = chatBase64(v.optString("data").ifBlank { v.optString("base64") })
                val name = v.optString("name").ifBlank { v.optString("title") }
                val mime = v.optString("mime")
                val key = "file:" + aid.ifBlank { path.ifBlank { data.ifBlank { "$name:$i" } } }
                add(ChatAttachmentView(key, name, v.optLong("size"), mime, data,
                    if (aid.isNotBlank()) CHAT_ATTACHMENT_DOWNLOAD_PATH.format(aid) else path))
            }
        }
    }
    return out.values.toList()
}

/** Short label for an attachment chip; no file name from a private account is ever written to a log. */
internal fun chatAttachmentLabel(v: ChatAttachmentView): String =
    chatAttachmentFileName(v) + if (v.size > 0L) " · ${chatFileSizeLabel(v.size)}" else ""

/** A safe name for Downloads, with an extension when the agent only gave us a MIME type. */
internal fun chatAttachmentFileName(v: ChatAttachmentView): String {
    val base = v.name.trim().replace(Regex("[^A-Za-z0-9 ._-]"), "_").take(100).trim()
        .ifBlank { if (v.mime.startsWith("image/") || v.imageData.isNotBlank()) "chat-photo" else "chat-file" }
    if (base.contains('.')) return base
    val ext = when {
        v.mime == "image/png" -> "png"
        v.mime == "image/gif" -> "gif"
        v.mime == "image/webp" -> "webp"
        v.mime.startsWith("image/") || v.imageData.isNotBlank() -> "jpg"
        v.mime == "application/pdf" -> "pdf"
        v.mime.contains("json") -> "json"
        v.mime.contains("text") -> "txt"
        else -> "bin"
    }
    return "$base.$ext"
}

// --------------------------------------------------------------------------- registry search route names

/** These two routes are not wired on the agent yet; the phone UI calls them by name and reports 404 honestly. */
internal const val MODEL_SEARCH_PATH = "/v1/ai/models/search"
internal const val DOCKER_IMAGE_SEARCH_PATH = "/v1/docker-images/search"
internal const val DOCKER_IMAGE_PULL_PATH = "/v1/docker-images/pull"

internal fun registrySearchPath(kind: String, query: String): String {
    val path = if (kind == "docker") DOCKER_IMAGE_SEARCH_PATH else MODEL_SEARCH_PATH
    return "$path?q=${java.net.URLEncoder.encode(query, "UTF-8")}"
}

/** Search replies may use `items`, `results`, `models` or a bare array; everything else is ignored. */
internal fun registryRows(reply: Any?): List<JSONObject> {
    val arr = when (reply) {
        is JSONArray -> reply
        is JSONObject -> listOf("items", "results", "models", "images").firstNotNullOfOrNull { reply.optJSONArray(it) }
        else -> null
    } ?: return emptyList()
    return (0 until arr.length()).mapNotNull { arr.optJSONObject(it) }
}

internal fun registryRowName(row: JSONObject): String = listOf("name", "id", "image", "tag")
    .firstNotNullOfOrNull { row.optString(it).takeIf { s -> s.isNotBlank() } }.orEmpty()

internal fun registryRowDetail(row: JSONObject): String = listOfNotNull(
    row.optString("description").takeIf { it.isNotBlank() },
    row.optString("pulls").takeIf { it.isNotBlank() }?.let { "$it pulls" },
    row.optString("stars").takeIf { it.isNotBlank() }?.let { "★ $it" },
    row.optString("updated").takeIf { it.isNotBlank() },
).joinToString(" · ")

