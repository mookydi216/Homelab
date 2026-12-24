package dev.homelab.phone

import org.json.JSONObject
import java.io.File
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit

/** A private copy of row [k] put back in [j] (a list from [JsonStore.editRows]), or null when there is no such row. */
internal fun editRow(j: JSONObject, k: String): JSONObject? {
    val o = j.optJSONObject(k) ?: return null
    val c = JSONObject(); for (f in o.keys()) c.put(f, o.get(f))
    j.put(k, c)
    return c
}

/**
 * 2026-12-08 (owner: "make sure the offline download is fast and works well with multiple mangas"): the download lists
 * used to rewrite their whole JSON file on every state change (queued -> downloading -> progress -> done, per chapter),
 * so 2000 queued chapters meant thousands of full rewrites and re-reads. This keeps the list in memory as the one copy
 * that counts and writes it to disk at most every [delayMs] (and on [flush]); a crash loses at most that last second.
 */
internal class JsonStore(private val file: () -> File, private val delayMs: Long = 1_000L) {
    private val lock = Any()
    private val writing = Any()
    private var mem: JSONObject? = null
    private var dirty = false
    private var scheduled = false

    /** The current list for READING. Never changed in place (writers work on [edit] and hand it to [put]), so a screen
     *  can walk it while a download changes the list - 3.70 crashed with ConcurrentModificationException doing that. */
    fun get(): JSONObject = synchronized(lock) {
        mem ?: (runCatching { JSONObject(file().readText()) }.getOrDefault(JSONObject())).also { mem = it }
    }

    /** A private copy to change and then [put] back (call it inside the caller's own lock). */
    fun edit(): JSONObject = JSONObject(get().toString())

    /** 2026-12-19: like [edit] but only the outer list is copied, the rows are shared: thousands of times cheaper on a long
     *  list. Adding, replacing and removing rows is fine; to change a row use [editRow], never the shared row itself. */
    fun editRows(): JSONObject {
        val now = get(); val j = JSONObject()
        for (k in now.keys()) j.put(k, now.get(k))
        return j
    }

    fun put(j: JSONObject) {
        synchronized(lock) {
            mem = j; dirty = true
            if (scheduled) return
            scheduled = true
        }
        IO.schedule({ flush() }, delayMs, TimeUnit.MILLISECONDS)
    }

    fun flush() {
        synchronized(writing) {   // one writer at a time, so an older list never lands on top of a newer one
            val now = synchronized(lock) {
                scheduled = false
                if (!dirty) return
                dirty = false
                mem ?: return
            }
            // 2026-12-19: outside [lock] (a list is never changed in place): get() on the screen thread waited for this
            val text = now.toString()
            val written = runCatching {
                val f = file(); val tmp = File(f.path + ".tmp")
                tmp.writeText(text); tmp.renameTo(f)
            }.getOrDefault(false)
            if (!written) synchronized(lock) { dirty = true }   // phone full: the next change or flush tries again
        }
    }

    companion object { private val IO = Executors.newSingleThreadScheduledExecutor { r -> Thread(r, "json-store").apply { isDaemon = true } } }
}
