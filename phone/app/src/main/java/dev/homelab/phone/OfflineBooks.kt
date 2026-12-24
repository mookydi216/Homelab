package dev.homelab.phone

import android.content.Context
import android.net.Uri
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.io.File

/**
 * Books kept on the phone: server books downloaded for offline reading, and books picked from the phone's own storage
 * ("local-…" ids, no server needed). Files live in the app's private folder (not the cache, which Android may empty);
 * `index.json` remembers title, format and size so the shelf can be shown with no connection.
 */
object OfflineBooks {
    const val LOCAL = "local"
    fun isLocal(iid: String) = iid.startsWith("local-")

    private fun dir(ctx: Context) = File(ctx.filesDir, "offline_books").apply { mkdirs() }
    private fun key(server: String, iid: String) = "${server.take(8)}|$iid"
    private fun fileOf(ctx: Context, server: String, iid: String) =
        File(dir(ctx), (key(server, iid)).hashCode().toUInt().toString(16) + "-" + iid.hashCode().toUInt().toString(16) + ".bin")

    private val lock = Any()
    // in memory and written at most once a second (JsonStore): has() is asked thousands of times per Manga screen
    @Volatile private var store: JsonStore? = null
    private fun st(ctx: Context) = store ?: synchronized(lock) { store ?: JsonStore({ File(dir(ctx.applicationContext), "index.json") }).also { store = it } }
    private fun index(ctx: Context): JSONObject = st(ctx).get()
    private fun indexEdit(ctx: Context): JSONObject = st(ctx).editRows()   // rows are shared: change them through editRow()
    fun flush(ctx: Context) = st(ctx).flush()
    private fun saveIndex(ctx: Context, j: JSONObject) = st(ctx).put(j)

    /**
     * 2026-12-09 (owner: "the stuff saved on the phone didn't work in phone-only mode and disappeared"): chapters are
     * saved under the server they came from, so "This phone" (PhoneOnly) found none. For the phone-only server, every
     * copy counts, whichever server it came from: this returns the owner to look it up under.
     */
    private fun owner(ctx: Context, server: String, iid: String): String {
        if (isLocal(iid)) return LOCAL
        if (!PhoneOnly.isPhone(server)) return server
        val idx = index(ctx)
        for (k in idx.keys()) {
            val o = idx.optJSONObject(k) ?: continue
            if (o.optString("id") == iid && o.optString("server") != LOCAL) return o.optString("server")
        }
        return server
    }

    private fun kept(f: File) = f.length() > 0   // 0 when it does not exist
    fun has(ctx: Context, server: String, iid: String): Boolean {
        val k = owner(ctx, server, iid)
        return index(ctx).has(key(k, iid)) && kept(fileOf(ctx, k, iid))
    }
    fun file(ctx: Context, server: String, iid: String): File = fileOf(ctx, owner(ctx, server, iid), iid)
    fun dirFree(ctx: Context): Long = dir(ctx).usableSpace

    /** The index rows behind [list], each with its file on the phone. */
    private fun rows(ctx: Context, server: String, localToo: Boolean): List<JSONObject> {
        val idx = index(ctx)
        val out = LinkedHashMap<String, JSONObject>()   // the same book from two servers counts once
        for (k in idx.keys()) {
            val o = idx.getJSONObject(k)
            val owner = o.optString("server")
            val mine = if (PhoneOnly.isPhone(server)) owner != LOCAL else owner == server.take(8)
            val iid = o.optString("id")
            if ((mine || (localToo && owner == LOCAL)) && iid !in out && kept(fileOf(ctx, owner, iid))) out[iid] = o
        }
        return out.values.toList()
    }
    /** The books kept on the phone for this server, plus the ones from the phone's own storage. */
    fun list(ctx: Context, server: String, localToo: Boolean = true): List<LibItem> = rows(ctx, server, localToo).map(LibItem::of)
    /** Every finished server book this app keeps, as the index rows (for OfflineShareProvider; not the phone's own files). */
    fun exportAll(ctx: Context): List<JSONObject> {
        val idx = index(ctx)
        return idx.keys().asSequence().map { idx.getJSONObject(it) }
            .filter { o -> o.optString("server") != LOCAL && kept(fileOf(ctx, o.optString("server"), o.optString("id"))) }
            .toList()
    }
    fun find(ctx: Context, server: String, iid: String): LibItem? {
        val k = owner(ctx, server, iid)
        return index(ctx).optJSONObject(key(k, iid))?.takeIf { kept(fileOf(ctx, k, iid)) }?.let(LibItem::of)
    }

    /** 2026-12-17 (owner: "the manga is appearing in Books - make sure it doesn't happen again"): manga chapters share
     *  this store with books. A copy is manga when it was downloaded as manga (the "kind" every copy now records), or -
     *  for copies made before that - when the manga shelf knows it, its series is a known manga series, or it is a
     *  comic archive named like a chapter. */
    internal val CHAPTER_NAME = Regex("""^(ch(apter)?\.?\s*\d|\d+(\.\d+)?$)""", RegexOption.IGNORE_CASE)
    fun isManga(ctx: Context, server: String, b: LibItem): Boolean =
        isManga(ctx, server, b, index(ctx).optJSONObject(key(owner(ctx, server, b.id), b.id)), lazy { seriesMids(ctx) })
    private fun isManga(ctx: Context, server: String, b: LibItem, row: JSONObject?, mids: Lazy<Map<String, String>>): Boolean {
        row?.optString("kind")?.takeIf { it.isNotBlank() }?.let { return it == "manga" }
        if (OfflineMedia.entry(ctx, server, "manga", b.id) != null) return true
        val comic = b.ext.equals("cbz", true) || b.ext.equals("cbr", true)
        return comic && (mids.value.containsKey(b.folder) || CHAPTER_NAME.containsMatchIn(b.title.trim()))
    }
    /** The kept books only - never manga chapters (the Books shelf and its offline view use this). */
    fun listBooks(ctx: Context, server: String, localToo: Boolean = true): List<LibItem> {
        val mids = lazy { seriesMids(ctx) }
        return rows(ctx, server, localToo).map { LibItem.of(it) to it }
            .filterNot { (b, row) -> !isLocal(b.id) && isManga(ctx, server, b, row, mids) }.map { it.first }
    }
    fun downloaded(ctx: Context, server: String): Set<String> = rows(ctx, server, localToo = false).map { it.optString("id") }.toSet()

    /** The server sent nothing for this item: asking again every 30 seconds will not change that. */
    class EmptyFile : java.io.IOException("the server sent an empty file")

    /** One lock per file being fetched: the cache, the download queue and a tap can want the same book at once, and two
     *  writers on one .part file make a broken book. */
    private val fetching = java.util.concurrent.ConcurrentHashMap<String, Mutex>()

    /**
     * Download a library book in pieces so it can be read with no connection. Keeps what it has if interrupted (a retry
     * restarts that book). [auto] = the recently-opened cache (BookAutoCache) fetched it, so it may be removed again to
     * make room; a download asked for by hand is "kept offline" (pinned) and never removed by the cache. [from] = a
     * finished copy already on the phone (the old reader cache) to take instead of downloading it again.
     */
    suspend fun download(ctx: Context, server: String, b: LibItem, auto: Boolean = false, opened: Long = 0L, from: File? = null,
                         kind: String = "books", trip: Boolean = false, progress: (Float) -> Unit = {}) = withContext(Dispatchers.IO) {
        val f = fileOf(ctx, server, b.id)
        fetching.getOrPut(f.name) { Mutex() }.withLock {
            if (!index(ctx).has(key(server, b.id)) || !kept(f)) fetchTo(f, server, b, kind, from, progress)
        }
        synchronized(lock) {
            val j = indexEdit(ctx)
            val prev = j.optJSONObject(key(server, b.id))
            // pinned stays pinned; an automatic copy becomes pinned when downloaded by hand
            val isAuto = auto && (prev == null || prev.optBoolean("auto", false))
            j.put(key(server, b.id), JSONObject().put("id", b.id).put("title", b.title).put("folder", b.folder).put("ext", b.ext)
                .put("size", if (b.size > 0) b.size else f.length()).put("mtime", b.mtime).put("server", server.take(8)).put("kind", kind)
                .put("auto", isAuto).put("trip", trip || (auto && prev?.optBoolean("trip", false) == true)).put("opened", maxOf(opened, prev?.optLong("opened") ?: 0L)))
            saveIndex(ctx, j)
        }
    }

    private suspend fun fetchTo(f: File, server: String, b: LibItem, kind: String, from: File?, progress: (Float) -> Unit) {
        val part = File(f.path + ".part")
        if (from != null && from.length() > 0 && from.renameTo(part)) progress(1f)
        // 2026-12-07: carry on from what is already on the phone (the app closed or the connection dropped mid-book)
        else java.io.FileOutputStream(part, true).use { out ->
            var off = part.length()
            while (true) {
                val chunk = Repo.libraryRead(server, kind, b.id, off, LibrarySource.PIECE, false)
                out.write(chunk); off += chunk.size
                if (b.size > 0) progress((off.toFloat() / b.size).coerceAtMost(1f))
                if (chunk.size < LibrarySource.PIECE) break
            }
        }
        if (part.length() == 0L) { part.delete(); throw EmptyFile() }
        if (!part.renameTo(f)) throw java.io.IOException("could not save ${b.title} on the phone")
    }

    fun seriesMids(ctx: Context): Map<String, String> =
        ctx.getSharedPreferences("manga_series_mid", Context.MODE_PRIVATE).all.mapNotNull { (k, v) -> (v as? String)?.let { k to it } }.toMap()

    /** Series names a site's warning or menu page produced before the server learned to skip them (2026-12-07). */
    internal val JUNK_SERIES = setOf("mature content warning", "warning", "content warning", "manga list", "home", "read now")

    /**
     * 2026-12-09 (owner screenshot: a series on the phone called "Mature content warning", "Continue · Ch 0"): chapters
     * saved before the server fixed the name keep the old one. With the server's library at hand, every chapter kept on
     * the phone takes the name of the library series that holds it. Returns how many were renamed.
     */
    fun fixSeriesNames(ctx: Context, server: String, library: JSONObject?): Int {
        val byIid = HashMap<String, String>()
        val byOldName = HashMap<String, String>()   // 2026-12-18: duplicates merged on the server, by their old names
        library?.optJSONArray("series").objects().forEach { s ->
            val name = s.optString("title_en").ifBlank { s.optString("title") }
            if (name.isNotBlank()) s.optJSONArray("aka").strings().forEach { byOldName[it] = name }
            if (name.isNotBlank() && name.lowercase() !in JUNK_SERIES)
                s.optJSONArray("items").objects().forEach { c -> c.optString("iid").takeIf { it.isNotBlank() }?.let { byIid[it] = name } }
        }
        if (byIid.isEmpty()) return 0
        // remember each series' id under its name: the offline shelf uses it to find the cover
        runCatching {
            val ed = ctx.getSharedPreferences("manga_series_mid", Context.MODE_PRIVATE).edit()
            library?.optJSONArray("series").objects().forEach { s ->
                val name = s.optString("title_en").ifBlank { s.optString("title") }
                val mid = s.optString("mid").ifBlank { s.optString("id") }
                if (name.isNotBlank() && mid.isNotBlank()) ed.putString(name, mid)
            }
            ed.apply()
        }
        var n = 0
        synchronized(lock) {
            val j = indexEdit(ctx)
            for (k in j.keys().asSequence().toList()) {
                val o = j.optJSONObject(k) ?: continue
                if (!PhoneOnly.isPhone(server) && o.optString("server") != server.take(8)) continue
                val real = byIid[o.optString("id")] ?: byOldName[o.optString("folder")] ?: continue
                if (o.optString("folder") != real) { editRow(j, k)?.put("folder", real); n++ }
            }
            if (n > 0) saveIndex(ctx, j)
        }
        return n
    }

    fun remove(ctx: Context, server: String, iid: String) {
        val k = owner(ctx, server, iid)
        fileOf(ctx, k, iid).delete()
        synchronized(lock) { val j = indexEdit(ctx); j.remove(key(k, iid)); saveIndex(ctx, j) }
    }

    /** Many (server to id) at once, one list change per 100 (2026-12-19); call it off the screen thread. */
    fun removeMany(ctx: Context, items: List<Pair<String, String>>, progress: (Int, Int) -> Unit = { _, _ -> }): Int {
        var n = 0
        items.chunked(100).forEach { part ->
            val keys = part.map { (server, iid) -> val k = owner(ctx, server, iid); fileOf(ctx, k, iid).delete(); key(k, iid) }
            synchronized(lock) { val j = indexEdit(ctx); keys.forEach { if (j.remove(it) != null) n++ }; saveIndex(ctx, j) }
            progress(minOf(items.size, n), items.size)
        }
        return n
    }

    /** Pin ("keep offline": the cache never removes it) or hand it back to the cache. */
    fun pin(ctx: Context, server: String, iid: String, pinned: Boolean) = synchronized(lock) {
        val j = indexEdit(ctx)
        editRow(j, key(server, iid))?.let { it.put("auto", !pinned); saveIndex(ctx, j) }
    }

    /** Note that a book on the phone was just opened (for the cache's least-recently-opened order). */
    fun touch(ctx: Context, server: String, iid: String, at: Long) = synchronized(lock) {
        val j = indexEdit(ctx)
        editRow(j, key(server, iid))?.let { it.put("opened", at); saveIndex(ctx, j) }
    }

    /** The cache's own copies (all servers): (server prefix, id, last opened). */
    fun autoEntries(ctx: Context): List<Triple<String, String, Long>> {
        val idx = index(ctx)
        return idx.keys().asSequence().mapNotNull { k -> idx.optJSONObject(k)?.takeIf { it.optBoolean("auto", false) } }
            .map { Triple(it.optString("server"), it.optString("id"), it.optLong("opened")) }.toList()
    }

    /** 2026-12-02: chapters the assistant put on this phone for the trip (deleted again once read), by chapter id. */
    fun tripEntries(ctx: Context, serverPrefix: String): List<String> {
        val idx = index(ctx)
        return idx.keys().asSequence().mapNotNull { k -> idx.optJSONObject(k) }
            .filter { it.optBoolean("trip", false) && it.optString("server") == serverPrefix }.map { it.optString("id") }.toList()
    }

    /** Remove one of the cache's copies by server prefix (only an automatic one). */
    fun removeAuto(ctx: Context, serverPrefix: String, iid: String) {
        val k = "$serverPrefix|$iid"
        val o = index(ctx).optJSONObject(k) ?: return
        if (!o.optBoolean("auto", false)) return
        fileOf(ctx, serverPrefix, iid).delete()
        synchronized(lock) { val j = indexEdit(ctx); j.remove(k); saveIndex(ctx, j) }
    }

    /** Copy a book picked from the phone's storage into the app; it never touches the server. */
    suspend fun addLocal(ctx: Context, uri: Uri): LibItem = withContext(Dispatchers.IO) {
        var name = "book"; var size = 0L
        ctx.contentResolver.query(uri, null, null, null, null)?.use { c ->
            if (c.moveToFirst()) {
                c.getColumnIndex(android.provider.OpenableColumns.DISPLAY_NAME).takeIf { it >= 0 }?.let { name = c.getString(it) ?: name }
                c.getColumnIndex(android.provider.OpenableColumns.SIZE).takeIf { it >= 0 }?.let { size = c.getLong(it) }
            }
        }
        val ext = name.substringAfterLast('.', "").lowercase()
        val title = name.substringBeforeLast('.').replace('_', ' ').trim().ifEmpty { name }
        val iid = "local-" + java.util.UUID.randomUUID().toString().take(12)
        val f = fileOf(ctx, LOCAL, iid)
        try {
            (ctx.contentResolver.openInputStream(uri) ?: throw java.io.IOException("can't read $name")).use { i -> f.outputStream().use { o -> i.copyTo(o) } }
        } catch (e: Exception) { f.delete(); throw e }   // a half copied book is in no list, so nothing would ever remove it
        if (f.length() == 0L) { f.delete(); throw java.io.IOException("$name is empty") }
        synchronized(lock) {
            val j = indexEdit(ctx)
            j.put(key(LOCAL, iid), JSONObject().put("id", iid).put("title", title).put("folder", "On this phone").put("ext", ext)
                .put("size", f.length()).put("mtime", System.currentTimeMillis() / 1000).put("server", LOCAL))
            saveIndex(ctx, j)
        }
        LibItem(iid, title, "On this phone", ext, f.length(), System.currentTimeMillis() / 1000)
    }
}
