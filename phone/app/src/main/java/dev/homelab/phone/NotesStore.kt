package dev.homelab.phone

import android.content.Context
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import org.json.JSONObject
import java.io.File

/** One note as the phone keeps it: the text, its look, and whether the server has the latest copy. */
data class NoteRec(
    val id: String, val body: String, val pin: Boolean = false, val color: Int = 0,
    val edited: Long = 0,        // local time of the last change (ms)
    val base: Long = 0,          // the server's modified time (seconds) when we last synced it
    val dirty: Boolean = false,  // changed here, not yet on the server
    val deleted: Boolean = false,
) {
    val title: String get() = body.lineSequence().firstOrNull { it.isNotBlank() }?.trimStart('#', ' ')?.trim().orEmpty().ifBlank { "Untitled" }.take(80)
    val preview: String get() = body.lineSequence().filter { it.isNotBlank() }.drop(1).joinToString(" ") { it.trim() }.take(160)
    val image: String? get() = IMG.find(body)?.groupValues?.get(1)
    val checks: Pair<Int, Int> get() = CHECK.findAll(body).let { m -> m.count { it.groupValues[1] != " " } to m.count() }

    fun toJson(): JSONObject = JSONObject().put("id", id).put("body", body).put("pin", pin).put("color", color)
        .put("edited", edited).put("base", base).put("dirty", dirty).put("deleted", deleted)

    companion object {
        val IMG = Regex("!\\[[^\\]]*\\]\\(nimg:([0-9a-f]{16}\\.(?:png|jpg|gif|webp))\\)")
        val CHECK = Regex("(?m)^\\s*- \\[([ xX])\\] ")
        fun of(o: JSONObject) = NoteRec(o.getString("id"), o.optString("body"), o.optBoolean("pin"), o.optInt("color"),
            o.optLong("edited"), o.optLong("base"), o.optBoolean("dirty"), o.optBoolean("deleted"))
    }
}

/**
 * The notes kept on this phone, so they open and edit with no connection. [sync] makes the server and the phone
 * agree: changes made here go up, newer notes from the server (or another device) come down. If a note changed in
 * both places the server's version is kept as a second note ("(other copy)") so nothing is lost.
 */
class NotesStore(ctx: Context, private val server: String) {
    // Notes are account-scoped on the server; keep a separate cache for each account on the same server.
    private val scope = Repo.noteScope(server).filter { it.isLetterOrDigit() || it in "-_." }.take(40)
    private val dir = File(ctx.filesDir, "notes/${server.take(12)}_$scope").apply { mkdirs() }
    // One per account, not per NotesStore: the list, the editor and the background sync each make their own.
    private val locks = LOCKS.getOrPut(dir.path) { Locks() }
    private fun file(id: String) = File(dir, id.filter { it.isLetterOrDigit() || it in "-_." } + ".json")

    fun all(): List<NoteRec> = (dir.listFiles() ?: emptyArray()).mapNotNull { runCatching { NoteRec.of(JSONObject(it.readText())) }.getOrNull() }
        .filter { !it.deleted }.sortedWith(compareByDescending<NoteRec> { it.pin }.thenByDescending { it.edited })

    fun get(id: String): NoteRec? = file(id).takeIf { it.exists() }?.let { runCatching { NoteRec.of(JSONObject(it.readText())) }.getOrNull() }

    /** Written beside the folder and moved in, so a killed app never leaves half a note. */
    private fun put(n: NoteRec) = synchronized(locks.files) {
        val tmp = File(dir.parentFile, "${dir.name}-${file(n.id).name}.tmp")
        tmp.writeText(n.toJson().toString())
        if (!tmp.renameTo(file(n.id))) { file(n.id).writeText(n.toJson().toString()); tmp.delete() }
    }

    /** Store [n] unless the note was edited since [seen] was read (a sync waits for the server in between). */
    private fun putIfSame(seen: NoteRec?, n: NoteRec): Boolean = synchronized(locks.files) {
        (get(n.id) == seen).also { if (it) put(n) }
    }

    /** The server's time for a note, whatever was typed meanwhile. */
    private fun setBase(id: String, mtime: Long) = synchronized(locks.files) {
        get(id)?.let { if (it.base != mtime) put(it.copy(base = mtime)) }
    }

    fun newId() = "note-${System.currentTimeMillis()}"

    /** Save a change made on this phone. */
    fun save(n: NoteRec) = put(n.copy(edited = System.currentTimeMillis(), dirty = true))

    fun delete(id: String) {
        val n = get(id) ?: return
        if (n.base == 0L && n.dirty) file(id).delete() else put(n.copy(deleted = true, dirty = true, edited = System.currentTimeMillis()))
    }

    /** Only one sync per account at a time: two buttons and the background sync used to race each other. */
    suspend fun sync(): String = locks.sync.withLock { syncNow() }

    /** Returns a short message about what happened ("" = nothing to say). */
    private suspend fun syncNow(): String {
        var up = 0; var down = 0; var conflicts = 0
        val remote = Repo.notesList(server).associateBy { it.getString("id") }
        // 1. changes made here
        for (f in dir.listFiles() ?: emptyArray()) {
            val n = runCatching { NoteRec.of(JSONObject(f.readText())) }.getOrNull() ?: continue
            if (!n.dirty) continue
            val r = remote[n.id]
            if (n.deleted) { if (r != null) Repo.noteDelete(server, n.id); f.delete(); up++; continue }
            if (r != null && r.optLong("mtime") > n.base && n.base != 0L) {
                // changed in both places: keep the server's text as its own note, then push ours
                val theirs = Repo.noteGet(server, n.id)
                if (theirs != null) {
                    val cid = newId() + "c"
                    put(NoteRec(cid, theirs.optString("body") + "\n\n(other copy)", theirs.optBoolean("pin"), theirs.optInt("color"), System.currentTimeMillis(), 0, dirty = true))
                    conflicts++
                }
            }
            Repo.noteSave(server, n.id, n.body, n.pin, n.color); putIfSame(n, n.copy(dirty = false)); up++
        }
        // 2. what the server has now
        val now = Repo.notesList(server).associateBy { it.getString("id") }
        for ((id, r) in now) {
            val local = get(id)
            val mt = r.optLong("mtime")
            if (local == null || (!local.dirty && mt > local.base)) {
                val full = Repo.noteGet(server, id) ?: continue
                if (putIfSame(local, NoteRec(id, full.optString("body"), full.optBoolean("pin"), full.optInt("color"), mt * 1000, mt))) down++
            } else if (local.dirty && local.base < mt) setBase(id, mt)
        }
        // notes removed elsewhere
        for (n in all()) if (!n.dirty && n.id !in now) synchronized(locks.files) { if (get(n.id) == n) { file(n.id).delete(); down++ } }
        // new notes made in a conflict are dirty: push them in the same go
        for (f in dir.listFiles() ?: emptyArray()) {
            val n = runCatching { NoteRec.of(JSONObject(f.readText())) }.getOrNull() ?: continue
            if (n.dirty && !n.deleted) { Repo.noteSave(server, n.id, n.body, n.pin, n.color); putIfSame(n, n.copy(dirty = false)); up++ }
        }
        // remember the server's times for what we pushed
        val after = Repo.notesList(server).associateBy { it.getString("id") }
        for ((id, r) in after) setBase(id, r.optLong("mtime"))
        return when {
            conflicts > 0 -> "$conflicts note(s) changed in two places - the other copy was kept."
            up + down == 0 -> ""
            else -> "Synced: $up sent, $down received."
        }
    }

    private class Locks { val sync = Mutex(); val files = Any() }
    private companion object { val LOCKS = java.util.concurrent.ConcurrentHashMap<String, Locks>() }
}
