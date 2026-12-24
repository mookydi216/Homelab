package dev.homelab.phone

import android.content.Context
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import org.json.JSONObject
import java.util.concurrent.ConcurrentHashMap

/**
 * The common home for Local AI conversations. The full app and the Local AI mini app are separate Android
 * packages, so their SharedPreferences are private; the server keeps one copy per account (or for the owner),
 * and both apps merge it into their local copy on open and push every change back. Offline edits stay local
 * and are uploaded the next time [pull] runs.
 *
 * Pushes are debounced because a streaming answer rewrites the conversation many times a second; only the
 * latest snapshot is sent. A pull never pushes the change it just applied, so two apps don't ping-pong.
 */
object ChatSync {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val pending = ConcurrentHashMap<String, Job>()
    private val quietUntil = ConcurrentHashMap<String, Long>()

    /** Bring the server's conversations into this app (and send up anything it doesn't have yet). Throws when offline. */
    suspend fun pull(ctx: Context, server: String) {
        val remote = Repo.aichatList(server, full = true)
        val local = AiChats.all(ctx)
        val byId = local.associateBy { it.optString("id") }
        val remoteIds = remote.map { it.optString("id") }.toSet()
        for (r in remote) {
            val cid = r.optString("id")
            if (cid.isBlank()) continue
            val mine = byId[cid]
            if (mine == null || r.optLong("at") > mine.optLong("at")) {
                quietUntil[cid] = System.currentTimeMillis() + 4_000
                AiChats.save(ctx, r)
                AiChatWork.changes.tryEmit(cid)
            } else if (mine.optLong("at") > r.optLong("at") || mine.toString() != r.toString()) {
                push(ctx, server, mine)
            }
        }
        // Chats made while offline (or before this app was installed) belong on the server too.
        for (c in local) if (c.optString("id") !in remoteIds) push(ctx, server, c)
    }

    /** Queue a conversation for upload; callers keep their local copy unchanged. */
    fun push(ctx: Context, server: String, c: JSONObject) {
        val cid = c.optString("id").ifBlank { return }
        val now = System.currentTimeMillis()
        if ((quietUntil[cid] ?: 0) > now) {
            // A pull adopted a newer remote copy moments ago. Reschedule instead of dropping: a local
            // edit made inside the quiet window must still reach the server once it passes.
            pending[cid]?.cancel()
            pending[cid] = scope.launch { delay(((quietUntil[cid] ?: 0) - now) + 1_200L); push(ctx, server, c) }
            return
        }
        quietUntil.remove(cid)
        pending[cid]?.cancel()
        pending[cid] = scope.launch {
            delay(1_200)  // streaming writes are frequent: send only the settled version
            val fresh = AiChats.get(ctx, cid) ?: return@launch
            val copy = JSONObject(fresh.toString())
            // Streaming saves don't touch `at`; the server uses it to order writes from two apps.
            copy.put("at", maxOf(copy.optLong("at"), System.currentTimeMillis()))
            runCatching { Repo.aichatSave(server, copy) }.onSuccess {
                // Keep the time the server now has: with an older one here, the next pull would put this copy back
                // over anything written since (the end of an answer, a message typed offline).
                synchronized(AiChats.lock) {
                    AiChats.get(ctx, cid)?.takeIf { it.optLong("at") < copy.optLong("at") }
                        ?.let { AiChats.save(ctx, it.put("at", copy.optLong("at"))) }
                }
            }
            if (pending[cid] === coroutineContext[Job]) pending.remove(cid)
        }
    }

    /** A deleted chat must go away in the other app as well. */
    fun removed(ctx: Context, server: String, cid: String) {
        pending.remove(cid)?.cancel()
        scope.launch { runCatching { Repo.aichatDelete(server, cid) } }
    }
}
