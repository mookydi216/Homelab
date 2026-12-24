package dev.homelab.phone

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.content.Context
import android.content.pm.ServiceInfo
import android.os.Build
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.ExistingWorkPolicy
import androidx.work.ForegroundInfo
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import kotlinx.coroutines.launch
import kotlinx.coroutines.flow.MutableStateFlow
import org.json.JSONObject
import java.io.File
import java.io.RandomAccessFile

/*
 * Offline library (2.63, owner pick "keep on phone"): movies, music, audiobooks (and books, through OfflineBooks) are
 * downloaded in the background on unmetered Wi-Fi only, into the app's own storage, up to a size limit. The players read
 * the local copy when there is one (LibrarySource), so they work with no connection; reading/listening positions are
 * saved as before and reach the server when it is reachable again.
 */

data class OfflineEntry(val key: String, val server: String, val kind: String, val id: String, val title: String, val ext: String,
                        val size: Long, val state: String, val done: Long, val error: String) {
    fun json(): JSONObject = JSONObject().put("server", server).put("kind", kind).put("id", id).put("title", title).put("ext", ext)
        .put("size", size).put("state", state).put("done", done).put("error", error)

    companion object {
        fun of(key: String, o: JSONObject) = OfflineEntry(key, o.optString("server"), o.optString("kind"), o.optString("id"), o.optString("title"),
            o.optString("ext"), o.optLong("size"), o.optString("state", "queued"), o.optLong("done"), o.optString("error"))
    }
}

/** Every storage kind that can hold the same downloaded thing. A film is kept under "jf" by the Jellyfin page but
 *  may be asked for as "movies"/"series"/"anime"; an audiobook may live in "audiobook" or in another app's "music"
 *  or "books" store. Pure, so local-first choice is testable without Android. */
internal fun offlineKindCandidates(kind: String): List<String> {
    val video = listOf("jf", "movies", "series", "anime", "tv", "youtube")
    return when (kind) {
        "books" -> listOf("books")
        "manga" -> listOf("manga", "books")   // chapters are kept in the book store, but another app may use "manga"
        "audiobook", "audio" -> listOf("audiobook", "audio", "music")   // never "books": that store holds the e-book
        in video -> listOf(kind) + video.filter { it != kind }
        else -> listOf(kind)
    }
}

object OfflineMedia {
    /** Bumps on every change, so screens recompose. */
    val changes = MutableStateFlow(0)
    private val lock = Any()

    fun dir(ctx: Context): File = (ctx.getExternalFilesDir("offline") ?: File(ctx.filesDir, "offline")).apply { mkdirs() }
    private fun indexFile(ctx: Context) = File(dir(ctx), "index.json")
    fun keyOf(server: String, kind: String, id: String) = "$server|$kind|$id"
    /** 2026-12-17 (phone-only pick 7): a file already on the phone is found where it is (phone or SD card); a new one
     *  goes to the SD card when Storage › "Save new downloads to the SD card" is on and a card is in. */
    private fun fileOf(ctx: Context, server: String, kind: String, id: String, ext: String): File {
        val name = keyOf(server, kind, id).hashCode().toUInt().toString(16) + "-" + id.hashCode().toUInt().toString(16) + "." + ext.ifBlank { "bin" }
        val main = File(dir(ctx), name)
        val sd = PhoneSpace.sdDir(ctx)?.let { File(it, name) }
        return when {
            main.exists() || File(main.path + ".part").exists() -> main
            sd != null && (sd.exists() || File(sd.path + ".part").exists()) -> sd
            sd != null && PhoneSpace.useSd(ctx) -> sd
            else -> main
        }
    }

    // 2026-12-08: one in-memory list, written to disk at most once a second (JsonStore) - it was rewritten on every
    // progress step of every item. `changes` is bumped at most 4 times a second so lists don't redraw per chapter.
    @Volatile private var store: JsonStore? = null
    private fun st(ctx: Context) = store ?: synchronized(lock) { store ?: JsonStore({ indexFile(ctx.applicationContext) }).also { store = it } }
    private fun index(ctx: Context): JSONObject = st(ctx).get()
    private fun indexEdit(ctx: Context): JSONObject = st(ctx).editRows()   // rows are shared: change them through editRow()
    @Volatile private var lastBump = 0L
    // 2026-12-19 (owner: "I pressed the remove all button for manga and it lags like crazy"): every step of a long job made
    // each open page build its whole list again on the screen thread. Pages are now told once, when the job is done.
    private val quiet = java.util.concurrent.atomic.AtomicInteger()
    private val missed = java.util.concurrent.atomic.AtomicBoolean()
    private fun bump() { if (quiet.get() > 0) missed.set(true) else changes.value++ }
    internal fun hush() { quiet.incrementAndGet() }
    internal fun unhush() { if (quiet.decrementAndGet() == 0 && missed.getAndSet(false)) changes.value++ }
    private fun save(ctx: Context, j: JSONObject) {
        st(ctx).put(j)
        val now = System.currentTimeMillis()
        if (now - lastBump > 250) { lastBump = now; bump() }
    }
    /** Write the list now (end of a run, app going to the background). */
    fun flush(ctx: Context) { st(ctx).flush(); bump() }
    private fun change(ctx: Context, key: String, f: (JSONObject) -> Unit) = synchronized(lock) {
        val j = indexEdit(ctx); editRow(j, key)?.let { f(it); save(ctx, j) }
    }
    /** 2026-12-19 (owner: "when I press yes it just freezes"): many rows in ONE list change. One change per row copied the
     *  whole list every time - 3,787 removals on an ~8,000-row list kept the screen thread busy until Android gave up. */
    private fun changeMany(ctx: Context, keys: Collection<String>, f: (JSONObject) -> Unit): Int = synchronized(lock) {
        val j = indexEdit(ctx); var n = 0
        for (k in keys) editRow(j, k)?.let { f(it); n++ }
        if (n > 0) { save(ctx, j); bump() }
        n
    }
    fun pauseMany(ctx: Context, keys: Collection<String>) = changeMany(ctx, keys) { if (it.optString("state") in WAITING + "downloading") it.put("state", "paused") }
    fun resumeMany(ctx: Context, keys: Collection<String>) {
        if (changeMany(ctx, keys) { if (it.optString("state") in WAITING) it.put("state", "queued").put("error", "") } > 0) OfflineWorker.start(ctx)
    }
    /** Put [keys] at the front of the queue, in the order given, and start them. */
    fun topMany(ctx: Context, keys: List<String>) {
        var at = (all(ctx).minOfOrNull { order(ctx, it.key) } ?: 0L) - keys.size
        if (changeMany(ctx, keys) { it.put("order", at++); if (it.optString("state") in WAITING) it.put("state", "queued").put("error", "") } > 0) OfflineWorker.start(ctx)
    }
    private val WAITING = setOf("queued", "paused", "error")

    /**
     * Remove many at once; call it off the screen thread (OfflineBulk.run). Rows that are still waiting leave the list first,
     * in one write, so nothing more of them starts; finished copies are deleted file by file and leave the list every 100, so
     * closing the app halfway loses track of nothing. [waitingOnly] skips whatever started or finished in the meantime.
     */
    fun removeMany(ctx: Context, keys: Collection<String>, waitingOnly: Boolean = false, progress: (Int, Int) -> Unit = { _, _ -> }): Int {
        val (torrents, rest) = keys.partition { it.contains("|pt|pt:") }
        if (!waitingOnly) torrents.forEach { PhoneTorrents.removeVideo(ctx, it.substringAfter("|pt|")) }
        val open = ArrayList<OfflineEntry>(); val kept = ArrayList<OfflineEntry>()
        synchronized(lock) {
            val j = indexEdit(ctx)
            for (k in rest) {
                val e = OfflineEntry.of(k, j.optJSONObject(k) ?: continue)
                if (waitingOnly && e.state !in WAITING) continue
                if (e.state == "done") kept += e else { j.remove(k); open += e }
            }
            if (open.isNotEmpty()) save(ctx, j)
        }
        bump()
        val total = open.size + kept.size
        var n = 0
        fun drop(e: OfflineEntry) { val f = fileOf(ctx, e.server, e.kind, e.id, e.ext); f.delete(); File(f.path + ".part").delete(); if (++n % 100 == 0) progress(n, total) }
        // queued again while we were busy? then its part file is in use
        open.forEach { e -> if (!index(ctx).has(e.key)) drop(e) else n++ }
        kept.chunked(100).forEach { part ->
            OfflineBooks.removeMany(ctx, part.filter { it.kind == "books" }.map { it.server to it.id })
            part.forEach { drop(it) }
            synchronized(lock) { val j = indexEdit(ctx); part.forEach { j.remove(it.key) }; save(ctx, j) }
        }
        flush(ctx)
        return total + (if (waitingOnly) 0 else torrents.size)
    }

    fun all(ctx: Context): List<OfflineEntry> = index(ctx).let { j -> j.keys().asSequence().map { OfflineEntry.of(it, j.getJSONObject(it)) }.toList() }
    fun entry(ctx: Context, server: String, kind: String, id: String): OfflineEntry? {
        val idx = index(ctx)
        idx.optJSONObject(keyOf(server, kind, id))?.let { return OfflineEntry.of(keyOf(server, kind, id), it) }
        // 2026-12-09: "This phone" (phone-only mode) sees the copies kept from every server
        if (PhoneOnly.isPhone(server)) {
            val tail = "|$kind|$id"
            for (k in idx.keys()) if (k.endsWith(tail)) idx.optJSONObject(k)?.let { return OfflineEntry.of(k, it) }
        }
        return null
    }

    /**
     * 2026-12-09 (owner pick 10, "phone storage check-up", and "why is this stuck and not downloading"): Android stopped
     * the download job overnight and the items stayed "downloading" with nothing running them. Run on app open, when a
     * network comes back, and every minute while Transfers is open:
     *  - an item marked "downloading" while no download job runs goes back to "queued" (and the job is started);
     *  - a finished film/episode whose file is gone is queued again;
     *  - a half-downloaded ".part" file no item points to is deleted.
     * Returns a short line for the screen ("" when nothing needed fixing).
     */
    fun checkUp(ctx: Context): String {
        var restarted = 0; var requeued = 0; var cleaned = 0
        synchronized(lock) {
            val j = indexEdit(ctx)
            val wanted = HashSet<String>()
            for (k in j.keys().asSequence().toList()) {
                val o = j.optJSONObject(k) ?: continue
                val e = OfflineEntry.of(k, o)
                if (e.state == "downloading" && !OfflineWorker.running) { editRow(j, k)?.put("state", "queued"); restarted++ }
                if (e.kind == "books" || e.kind == "manga") continue   // their files belong to OfflineBooks
                val f = fileOf(ctx, e.server, e.kind, e.id, e.ext)
                wanted += f.name; wanted += f.name + ".part"
                when {
                    e.state == "done" && !f.isFile && OfflineShare.mediaFile(ctx, e.server, e.kind, e.id) == null -> {
                        editRow(j, k)?.put("state", "queued")?.put("done", 0)?.put("error", ""); requeued++
                    }
                }
            }
            if (restarted + requeued > 0) save(ctx, j)
            dir(ctx).listFiles()?.forEach { f ->
                if (f.isFile && f.name.endsWith(".part") && f.name !in wanted && System.currentTimeMillis() - f.lastModified() > 3_600_000L) {
                    if (f.delete()) cleaned++
                }
            }
        }
        if (restarted + requeued > 0) OfflineWorker.start(ctx)
        return listOfNotNull(
            restarted.takeIf { it > 0 }?.let { "$it stuck download(s) restarted" },
            requeued.takeIf { it > 0 }?.let { "$it missing file(s) queued again" },
            cleaned.takeIf { it > 0 }?.let { "$it leftover part file(s) removed" }).joinToString(" · ")
    }

    /** The finished local copy, or null - this app's own, or (2026-11-23) one another Homelab app keeps, read in place
     *  (OfflineShare). Books live in OfflineBooks. Every kind alias is checked (2026-12-03, owner: "downloaded
     *  mangas/books/animes always prefer the offline version"): a film kept as "jf" is still found when a player asks
     *  for "movies", and a book kept as "books" is still found when an audiobook player asks for "audiobook". */
    fun localFile(ctx: Context, server: String, kind: String, id: String): File? {
        if (id.startsWith("pt:")) return PhoneTorrents.videoFile(ctx, id)   // 2026-12-13: a finished phone torrent
        for (k in offlineKindCandidates(kind)) {
            if (k == "books") {
                if (OfflineBooks.has(ctx, server, id)) return OfflineBooks.file(ctx, server, id)
                OfflineShare.bookFile(ctx, server, id)?.let { return it }
                continue
            }
            ownFile(ctx, server, k, id)?.let { return it }
            OfflineShare.mediaFile(ctx, server, k, id)?.let { return it }
        }
        return null
    }

    /** The finished local entry (with its title), searched across the same aliases as [localFile]. */
    fun localEntry(ctx: Context, server: String, kind: String, id: String): OfflineEntry? {
        for (k in offlineKindCandidates(kind)) {
            entry(ctx, server, k, id)?.takeIf { ownFile(ctx, server, k, id) != null }?.let { return it }
        }
        return null
    }

    /** Only this app's own finished copy (what OfflineShareProvider offers to the other apps). */
    fun ownFile(ctx: Context, server: String, kind: String, id: String): File? {
        val e = entry(ctx, server, kind, id) ?: return null
        if (e.state != "done") return null
        return fileOf(ctx, e.server.ifBlank { server }, kind, id, e.ext).takeIf { it.exists() && it.length() > 0 }
    }

    // ---- limit (GB; 0 = no limit)
    private fun prefs(ctx: Context) = ctx.getSharedPreferences("offline", Context.MODE_PRIVATE)
    fun limitGb(ctx: Context) = prefs(ctx).getInt("limit_gb", 10)
    fun setLimitGb(ctx: Context, gb: Int) { prefs(ctx).edit().putInt("limit_gb", gb).apply(); changes.value++ }
    fun plannedBytes(ctx: Context): Long = all(ctx).sumOf { it.size }

    /** Mark an item "keep on phone". Returns an error to show, or null when it is queued. */
    fun keep(ctx: Context, server: String, kind: String, item: LibItem, size: Long = item.size): String? {
        if (kind == "manga" && OfflineBooks.has(ctx, server, item.id)) return null   // already on the phone
        val key = keyOf(server, kind, item.id)
        val limit = limitGb(ctx) * 1_000_000_000L
        if (limit > 0 && plannedBytes(ctx) + size > limit)
            return "Not enough room in the offline limit (${bytesLabel(limit)}): remove something or raise the limit in Read › More › Kept on this phone."
        val free = PhoneSpace.free(ctx)
        if (size > 0 && free - size < 500_000_000L) return "The phone is too full for ${item.title} (${bytesLabel(size)})."
        synchronized(lock) {
            val j = indexEdit(ctx)
            if (!j.has(key)) j.put(key, OfflineEntry(key, server, kind, item.id, item.title, if (kind == "audiobook") "audio" else item.ext,
                size, "queued", 0, "").json().put("folder", item.folder).put("order", System.currentTimeMillis()))
            save(ctx, j)
        }
        OfflineWorker.start(ctx)
        return null
    }

    /**
     * 2026-12-08 (owner: "a button to download easily all mangas to the phone"): queue many at once - one size check and
     * one list write for the whole batch instead of one per chapter. Returns (queued, error or null).
     */
    fun keepMany(ctx: Context, server: String, items: List<Triple<String, LibItem, Long>>): Pair<Int, String?> {
        val limit = limitGb(ctx) * 1_000_000_000L
        val before = all(ctx)
        var planned = before.sumOf { it.size }
        // what is already on the phone is not counted against the free space a second time (2026-12-19)
        var coming = before.filter { it.state != "done" }.sumOf { (it.size - it.done).coerceAtLeast(0L) }
        val free = PhoneSpace.free(ctx)
        var n = 0; var err: String? = null
        synchronized(lock) {
            val j = indexEdit(ctx)
            val base = System.currentTimeMillis()
            for ((kind, item, size) in items) {
                if (kind == "manga" && OfflineBooks.has(ctx, server, item.id)) continue
                val key = keyOf(server, kind, item.id)
                if (j.has(key)) continue
                if (limit > 0 && planned + size > limit) { err = "Stopped at the offline limit (${bytesLabel(limit)}): raise it in Read › More › Kept on this phone."; break }
                if (size > 0 && free - coming - size < 500_000_000L) { err = "The phone is nearly full."; break }
                j.put(key, OfflineEntry(key, server, kind, item.id, item.title, if (kind == "audiobook") "audio" else item.ext, size, "queued", 0, "").json()
                    .put("folder", item.folder).put("order", base + n))
                planned += size; coming += size; n++
            }
            save(ctx, j)
        }
        if (n > 0) OfflineWorker.start(ctx)
        return n to err
    }

    /** 2026-12-08: the group a download was queued under ("anime" / "series" for episodes; blank when unknown). */
    fun folderOf(ctx: Context, key: String): String = index(ctx).optJSONObject(key)?.optString("folder").orEmpty()
    /** When it was queued (ms), 0 when unknown. */
    fun orderOf(ctx: Context, key: String): Long = index(ctx).optJSONObject(key)?.optLong("order") ?: 0L

    fun remove(ctx: Context, key: String) {
        if (key.contains("|pt|pt:")) { PhoneTorrents.removeVideo(ctx, key.substringAfter("|pt|")); return }
        val e = index(ctx).optJSONObject(key)?.let { OfflineEntry.of(key, it) } ?: return
        if (e.kind == "books") OfflineBooks.remove(ctx, e.server, e.id)
        val f = fileOf(ctx, e.server, e.kind, e.id, e.ext)
        f.delete(); File(f.path + ".part").delete()
        synchronized(lock) { val j = indexEdit(ctx); j.remove(key); save(ctx, j) }
    }

    fun retry(ctx: Context, key: String) { change(ctx, key) { it.put("state", "queued").put("error", "") }; OfflineWorker.start(ctx) }

    // ---- 2026-12-07 (owner: "make the downloads to phone continue after going offline or closing and reopening the
    // app, and make sure a bunch of downloads can run at once or be stored to run one at a time in a queue")
    /** How many downloads run at the same time (1 = a plain queue, one after another). */
    // 2026-12-08: up to 6 at once (manga chapters are small; the time goes in round trips, not bandwidth)
    fun parallel(ctx: Context) = prefs(ctx).getInt("parallel", 4).coerceIn(1, 6)
    fun setParallel(ctx: Context, n: Int) { prefs(ctx).edit().putInt("parallel", n.coerceIn(1, 6)).apply(); changes.value++ }

    /** What still has to come down, in queue order (moved-to-top first, then oldest first). Paused and failed are left out. */
    fun queue(ctx: Context): List<OfflineEntry> {
        val j = index(ctx)
        return j.keys().asSequence().map { k -> k to j.getJSONObject(k) }
            .filter { (_, o) -> o.optString("state", "queued").let { it == "queued" || it == "downloading" } }
            .map { (k, o) -> OfflineEntry.of(k, o) to o.optLong("order", Long.MAX_VALUE / 2) }
            .sortedWith(compareBy({ it.second }, { it.first.title.lowercase() })).map { it.first }.toList()
    }
    fun order(ctx: Context, key: String) = index(ctx).optJSONObject(key)?.optLong("order", Long.MAX_VALUE / 2) ?: Long.MAX_VALUE / 2

    /** Stop one download where it is; the part already on the phone is kept, so Resume carries on from there. */
    fun pause(ctx: Context, key: String) = change(ctx, key) { it.put("state", "paused") }
    fun resume(ctx: Context, key: String) { change(ctx, key) { it.put("state", "queued").put("error", "") }; OfflineWorker.start(ctx) }
    /** Also true once it was removed. */
    fun isPaused(ctx: Context, key: String) = index(ctx).optJSONObject(key).let { it == null || it.optString("state") == "paused" }
    fun moveToTop(ctx: Context, key: String) {
        val min = all(ctx).minOfOrNull { order(ctx, it.key) } ?: 0L
        change(ctx, key) { it.put("order", min - 1) }
        OfflineWorker.start(ctx)
    }
    fun pauseAll(ctx: Context) = pauseMany(ctx, all(ctx).filter { it.state == "queued" || it.state == "downloading" }.map { it.key })
    fun resumeAll(ctx: Context) = resumeMany(ctx, all(ctx).filter { it.state == "paused" }.map { it.key })
    fun pending(ctx: Context) = all(ctx).any { it.state == "queued" || it.state == "downloading" }

    /** Thrown from inside a running download when it was paused or removed: the worker stops that one only. */
    class Stopped : Exception("paused")

    /** One download, resuming from the .part file. */
    suspend fun fetch(ctx: Context, e: OfflineEntry, progress: (Long) -> Unit) {
        if (e.kind == "books" || e.kind == "manga") {
            // 2026-12-07 (owner: "save many mangas to the phone at once, and keep going when I leave the page or minimise
            // the app"): manga chapters are queued here too, so this worker (a foreground job) carries them on.
            val folder = index(ctx).optJSONObject(e.key)?.optString("folder").orEmpty()
            OfflineBooks.download(ctx, e.server, LibItem(e.id, e.title, folder, e.ext.ifBlank { "cbz" }, e.size), kind = e.kind) { p ->
                if (isPaused(ctx, e.key)) throw Stopped()
                progress((p * e.size).toLong())
            }
            return
        }
        val f = fileOf(ctx, e.server, e.kind, e.id, e.ext)
        val part = File(f.path + ".part")
        var off = part.length()
        // 2026-12-09: episodes queued without a size showed an empty bar the whole time - ask the server once
        var size = e.size
        if (size <= 0 && e.kind == "jf") {
            size = runCatching { Repo.jfItem(e.server, e.id)?.optLong("size") ?: 0L }.getOrDefault(0L)
            if (size > 0) change(ctx, e.key) { it.put("size", size) }
        }
        java.io.FileOutputStream(part, true).use { out ->
            // 2026-12-08: films and episodes in 8 MB pieces (the server's cap) - a quarter of the round trips
            val want = if (e.kind == "jf") 8 * 1024 * 1024 else LibrarySource.PIECE
            while (true) {
                val piece = when {
                    e.kind == "jf" -> Repo.jellyfinRead(e.server, e.id, off, want)
                    e.kind == "audiobook" -> Repo.libraryAudioRead(e.server, e.id, off, LibrarySource.PIECE)
                    else -> Repo.libraryRead(e.server, e.kind, e.id, off, LibrarySource.PIECE)
                }
                if (piece.isEmpty()) break
                if (isPaused(ctx, e.key)) throw Stopped()
                out.write(piece); off += piece.size
                progress(off)
                if (piece.size < want || (size > 0 && off >= size)) break
            }
        }
        if (part.length() == 0L) { part.delete(); throw OfflineBooks.EmptyFile() }
        if (!part.renameTo(f)) throw java.io.IOException("could not save ${e.title} on the phone")
    }

    fun mark(ctx: Context, key: String, state: String, done: Long = -1, error: String = "") =
        change(ctx, key) { o -> o.put("state", state).put("error", error); if (done >= 0) o.put("done", done); if (state == "done") o.put("size", maxOf(o.optLong("size"), done)) }
}

/** Downloads every queued item, on unmetered Wi-Fi only (WorkManager waits for it). Since 2026-12-07 it runs up to
 *  [OfflineMedia.parallel] at once, picks up items queued while it runs, skips paused ones, and - because WorkManager
 *  keeps the job across app closes and phone restarts - carries on by itself; a dropped connection retries every ~30 s. */
class OfflineWorker(ctx: Context, params: WorkerParameters) : CoroutineWorker(ctx, params) {
    override suspend fun doWork(): Result = kotlinx.coroutines.coroutineScope {
        val ctx = applicationContext
        running = true
        var failed = false
        val active = java.util.Collections.synchronizedSet(mutableSetOf<String>())
        val localSeen = HashMap<String, Long>()
        runCatching { setForeground(info("Downloading for offline", 0)) }
        try {
            while (true) {
                if (failed && active.isEmpty()) break
                if (failed || active.size >= OfflineMedia.parallel(ctx)) { kotlinx.coroutines.delay(500); continue }
                val waiting = OfflineMedia.queue(ctx).filter { it.key !in active }
                if (waiting.isEmpty()) { if (active.isEmpty()) break; kotlinx.coroutines.delay(500); continue }
                val e = waiting.first()
                // 2026-12-17 (pick 19): small chapters of the same server go together in one transfer
                val pack = if ((e.kind == "manga" || e.kind == "books") && e.server !in noBundles && e.size in 1..4_000_000L && e.done == 0L) {
                    var sum = 0L
                    waiting.filter { it.server == e.server && it.kind == e.kind && it.size in 1..4_000_000L && it.done == 0L }
                        .takeWhile { sum += it.size; sum <= 8_000_000L }.take(20)
                } else emptyList()
                if (pack.size >= 2) {
                    val okAt2 = localSeen[e.server] ?: 0L
                    if (System.currentTimeMillis() - okAt2 > 30_000L) {
                        if (!Net.localOk(ctx, e.server)) { failed = true; continue }
                        localSeen[e.server] = System.currentTimeMillis()
                    }
                    active += pack.map { it.key }
                    launch {
                        try { if (!runPack(ctx, pack)) failed = true } finally { active -= pack.map { it.key }.toSet() }
                    }
                    continue
                }
                // 2026-12-08: the local-network check (a probe on the hotspot) once per server every 30 s, not per item
                val okAt = localSeen[e.server] ?: 0L
                if (System.currentTimeMillis() - okAt > 30_000L) {
                    if (!Net.localOk(ctx, e.server)) { failed = true; continue }   // wait for the local network (retried later)
                    localSeen[e.server] = System.currentTimeMillis()
                }
                active += e.key
                launch {
                    try { if (!runOne(ctx, e)) failed = true } finally { active -= e.key }
                }
            }
        } finally {
            running = false
            OfflineMedia.flush(ctx); OfflineBooks.flush(ctx)
        }
        // something was queued in the moment this run decided to stop: start again
        if (!failed && OfflineMedia.pending(ctx)) start(ctx)
        if (failed) Result.retry() else Result.success()
    }

    /** Servers that refused a bundle in this run (asking them again would go round in circles). */
    private val noBundles = java.util.concurrent.ConcurrentHashMap.newKeySet<String>()

    /** Several small chapters in one call; the ones the server left out stay queued for their own call. */
    private suspend fun runPack(ctx: Context, pack: List<OfflineEntry>): Boolean {
        pack.forEach { OfflineMedia.mark(ctx, it.key, "downloading") }
        val r = runCatching { Repo.libraryBundle(pack.first().server, pack.first().kind, pack.map { it.id }) }
        val body = r.getOrNull()
        val nl = body?.indexOf('\n'.code.toByte()) ?: -1
        if (body == null || nl <= 0) {
            pack.filter { !OfflineMedia.isPaused(ctx, it.key) }.forEach { OfflineMedia.mark(ctx, it.key, "queued") }
            val ex = r.exceptionOrNull()
            if (ex is kotlinx.coroutines.CancellationException) throw ex
            // an older server without bundles: the next round takes them one by one
            if (ex is Api.HttpError) noBundles += pack.first().server
            return ex == null || ex is Api.HttpError
        }
        val head = org.json.JSONArray(String(body, 0, nl, Charsets.UTF_8))
        var off = nl + 1
        val got = HashSet<String>()
        for (i in 0 until head.length()) {
            val o = head.getJSONObject(i)
            val e = pack.firstOrNull { it.id == o.optString("id") } ?: break
            val n = o.optInt("size")
            if (n <= 0 || off + n > body.size) break
            val tmp = File(ctx.cacheDir, "bundle-${System.nanoTime()}.part")
            tmp.writeBytes(body.copyOfRange(off, off + n)); off += n
            if (OfflineMedia.isPaused(ctx, e.key)) { tmp.delete(); continue }   // paused or removed while it was on its way
            val folder = OfflineMedia.folderOf(ctx, e.key)
            val ok = runCatching {
                OfflineBooks.download(ctx, e.server, LibItem(e.id, e.title, folder, e.ext.ifBlank { "cbz" }, n.toLong()), kind = e.kind, from = tmp)
            }.isSuccess
            tmp.delete()
            if (ok) { OfflineMedia.mark(ctx, e.key, "done", n.toLong()); got += e.key; runCatching { PhoneSpace.afterDone(ctx, e) } }
        }
        // paused and removed ones stay that way (they were put back in the queue here: "Pause all" didn't stick)
        val left = pack.filter { it.key !in got && !OfflineMedia.isPaused(ctx, it.key) }
        left.forEach { OfflineMedia.mark(ctx, it.key, "queued") }
        if (got.isEmpty() && left.isNotEmpty()) {   // nothing came back in the bundle: take the first one alone so the queue moves on
            return runOne(ctx, left.first())
        }
        return true
    }

    /** One item; false = the connection dropped (kept queued, the whole run retries later). */
    private suspend fun runOne(ctx: Context, e: OfflineEntry): Boolean {
        OfflineMedia.mark(ctx, e.key, "downloading")
        var last = 0L
        val r = runCatching {
            OfflineMedia.fetch(ctx, e) { got ->
                if (got - last > 4_000_000) {
                    last = got
                    OfflineMedia.mark(ctx, e.key, "downloading", got)
                    val pct = if (e.size > 0) (got * 100 / e.size).toInt() else 0
                    runCatching { ctx.getSystemService(NotificationManager::class.java).notify(NOTE, note(ctx, e.title, pct)) }
                }
            }
        }
        if (r.isSuccess) { OfflineMedia.mark(ctx, e.key, "done", if (e.kind == "books" || e.kind == "manga") e.size else OfflineMedia.localFile(ctx, e.server, e.kind, e.id)?.length() ?: e.size)
            runCatching { PhoneSpace.afterDone(ctx, e) }   // 2026-12-17: cover kept offline + "series is on your phone"
            return true }
        val ex = r.exceptionOrNull()!!
        if (ex is OfflineMedia.Stopped) return true                    // paused or removed by hand: nothing to retry
        if (ex is kotlinx.coroutines.CancellationException) throw ex
        val msg = friendlyError(ex)
        // a dropped connection: keep it queued, WorkManager tries again later. An empty file is the server's answer, not a
        // dropped connection: as "queued" it stayed first in line and stopped everything behind it, every 30 seconds.
        return if (ex is Api.HttpError || ex is OfflineBooks.EmptyFile) { OfflineMedia.mark(ctx, e.key, "error", error = msg); true } else { OfflineMedia.mark(ctx, e.key, "queued", error = msg); false }
    }

    override suspend fun getForegroundInfo(): ForegroundInfo = info("Downloading for offline", 0)

    private fun info(title: String, pct: Int): ForegroundInfo {
        val n = note(applicationContext, title, pct)
        return if (Build.VERSION.SDK_INT >= 29) ForegroundInfo(NOTE, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC) else ForegroundInfo(NOTE, n)
    }

    companion object {
        private const val NOTE = 4711
        fun note(ctx: Context, title: String, pct: Int): Notification {
            val nm = ctx.getSystemService(NotificationManager::class.java)
            nm.createNotificationChannel(NotificationChannel("offline", "Offline downloads", NotificationManager.IMPORTANCE_LOW))
            // 2026-12-08 (improvement 4): "3 of 30" and Pause all / Resume all right in the notification
            val all = runCatching { OfflineMedia.all(ctx) }.getOrDefault(emptyList())
            val total = all.count { it.state != "error" }
            val done = all.count { it.state == "done" }
            fun act(a: String, label: String, code: Int) = Notification.Action.Builder(null, label,
                android.app.PendingIntent.getBroadcast(ctx, code, android.content.Intent(ctx, OfflineActionReceiver::class.java).setAction(a),
                    android.app.PendingIntent.FLAG_IMMUTABLE or android.app.PendingIntent.FLAG_UPDATE_CURRENT)).build()
            return Notification.Builder(ctx, "offline").setSmallIcon(android.R.drawable.stat_sys_download)
                .setContentTitle("Keeping on phone: $title").setSubText(if (total > 1) "${done + 1} of $total" else null)
                .setProgress(100, pct, pct == 0).setOngoing(true)
                .addAction(act(OfflineActionReceiver.PAUSE, "Pause all", 4801))
                .addAction(act(OfflineActionReceiver.RESUME, "Resume all", 4802)).build()
        }

        /** True while a run is going: new items are picked up by it, so [start] leaves it alone. */
        @Volatile var running = false

        fun start(ctx: Context) {
            if (running) { OfflineMedia.changes.value++; return }
            val req = OneTimeWorkRequestBuilder<OfflineWorker>()
                .setBackoffCriteria(androidx.work.BackoffPolicy.LINEAR, 30, java.util.concurrent.TimeUnit.SECONDS)
                // 2026-12-08 (owner: "the downloads aren't working, an hour and still nothing"): no network rule here. A Wi-Fi
                // without internet (the server's own) leaves mobile data as Android's default, so "unmetered" never came.
                // The worker itself checks the server answers on the local network (Net.localOk) and retries in 30 s.
                .setConstraints(Constraints.Builder().setRequiredNetworkType(androidx.work.NetworkType.NOT_REQUIRED).setRequiresStorageNotLow(true).build())
                .setExpedited(androidx.work.OutOfQuotaPolicy.RUN_AS_NON_EXPEDITED_WORK_REQUEST)
                .build()
            // 2026-12-07 (owner: "fix the manga offline download"): APPEND put new work behind an older run that was still
            // waiting for unmetered Wi-Fi - which never comes while this phone is the hotspot - so nothing downloaded.
            // One worker drains the whole queue anyway: the newest request replaces any waiting one.
            WorkManager.getInstance(ctx).enqueueUniqueWork("offline", ExistingWorkPolicy.REPLACE, req)
        }
    }
}

/**
 * 2026-12-19 (owner: "make it so I can do other stuff while it happens"): removing, pausing or adding a lot of downloads
 * runs here, one job after another, off the screen thread and not tied to a page. [status] is shown on Transfers and
 * Downloaded while it runs; a short message says when it is finished, wherever you are in the app.
 */
object OfflineBulk {
    val status = MutableStateFlow("")
    private val one = kotlinx.coroutines.sync.Mutex()
    /** [work] returns the closing message ("" = none); [then] runs on the screen thread with it. */
    fun run(ctx: Context, what: String, then: (String) -> Unit = {}, work: suspend ((String) -> Unit) -> String) {
        val app = ctx.applicationContext
        Away.bg.launch {
            one.lock()
            OfflineMedia.hush()
            val end = try {
                status.value = "$what…"
                runCatching { work { status.value = it } }.getOrElse { friendlyError(it) }
            } finally { status.value = ""; OfflineMedia.unhush(); one.unlock() }
            kotlinx.coroutines.withContext(kotlinx.coroutines.Dispatchers.Main) {
                runCatching { then(end) }
                if (end.isNotBlank()) runCatching { android.widget.Toast.makeText(app, end, android.widget.Toast.LENGTH_SHORT).show() }
            }
        }
    }
    fun remove(ctx: Context, keys: Collection<String>, waitingOnly: Boolean = false, then: (String) -> Unit = {}) =
        run(ctx, "Removing ${keys.size}", then) { say ->
            val n = OfflineMedia.removeMany(ctx.applicationContext, keys, waitingOnly) { i, t -> say("Removing… $i of $t") }
            "Removed $n."
        }
}

@Composable
fun OfflineBulkNote() {
    val s by OfflineBulk.status.collectAsState()
    if (s.isNotBlank()) Text("$s You can leave this page.", fontSize = 12.sp, color = ThemeState.palette.acc)
}

/** A local file read like the server one (same offsets), for LibrarySource. */
class LocalRead(f: File) {
    private val raf = RandomAccessFile(f, "r")
    val length = raf.length()
    fun read(pos: Long, want: Int): ByteArray = synchronized(raf) {
        if (pos >= length) return ByteArray(0)
        val n = minOf(want.toLong(), length - pos).toInt()
        val b = ByteArray(n); raf.seek(pos); raf.readFully(b); b
    }
}

/** Library > Downloaded: what is kept on this phone, its size, the limit, remove / retry. */
@Composable
fun DownloadedScreen(nav: NavHostController) {
    val ctx = LocalContext.current
    val tick by OfflineMedia.changes.collectAsState()
    var dl by remember { mutableIntStateOf(0) }
    val servers by Repo.servers.collectAsState()
    val entries = remember(tick, dl) { OfflineMedia.all(ctx).sortedWith(compareBy({ it.kind }, { it.title.lowercase() })) }
    val books = remember(tick, dl) { servers.flatMap { s -> OfflineBooks.list(ctx, s.id, localToo = false).map { s to it } } }
    val autoBooks = remember(tick, dl) { OfflineBooks.autoEntries(ctx).map { it.second }.toSet() }
    // finished chapters and books are in both lists: count them once, from `books`
    val used = entries.sumOf { if (it.state != "done") it.done else if (it.kind == "manga" || it.kind == "books") 0L else it.size } + books.sumOf { it.second.size }
    val confirm = rememberConfirm()
    Column(Modifier.fillMaxSize()) {
        HlBackHeader("Downloaded", { nav.popBackStack() }, kicker = "Library // On this phone")
        Column(Modifier.padding(horizontal = 16.dp)) {
            Panel {
                PanelHead("On this phone", bytesLabel(used), ThemeState.palette.acc)
                val limit = OfflineMedia.limitGb(ctx)
                if (limit > 0) HlProgress(used.toFloat() / (limit * 1_000_000_000f))
                Spacer(Modifier.height(4.dp))
                Lbl("Limit: " + (if (limit == 0) "none" else "$limit GB") + " · ${bytesLabel(OfflineMedia.dir(ctx).usableSpace)} free on the phone", mono = true)
                ChipRow { listOf(2, 5, 10, 20, 50, 0).forEach { g -> HlChip(if (g == 0) "No limit" else "$g GB", limit == g) { OfflineMedia.setLimitGb(ctx, g); dl++ } } }
                Lbl("Downloads run in the background on Wi-Fi, or over your hotspot when the server is on it - never on mobile data.")
                val waiting = entries.count { it.state == "queued" }
                val running = entries.count { it.state == "downloading" }
                val failed = entries.filter { it.state == "error" }
                if (waiting + running + failed.size > 0) {
                    Lbl("$running downloading · $waiting waiting" + if (failed.isNotEmpty()) " · ${failed.size} failed" else "", mono = true)
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        HlButton("Start now", small = true) { OfflineWorker.start(ctx); dl++ }
                        servers.firstOrNull()?.let { s0 -> HlButton("Transfers ›", small = true) { nav.navigate("inbox/" + android.net.Uri.encode(s0.id)) } }
                        if (failed.isNotEmpty()) HlButton("Retry failed", small = true) { OfflineBulk.run(ctx, "Retrying ${failed.size}") { OfflineMedia.resumeMany(ctx, failed.map { it.key }); "" } }
                    }
                    failed.firstOrNull()?.let { Lbl("Last error: ${it.title} - ${it.error}") }
                }
                OfflineBulkNote()
                // 2026-12-08 (owner: "a button to delete the offline copy"): clear out what is waiting, or what is kept, per kind
                val confirmX = rememberConfirm()
                val asking = rememberCoroutineScope()
                val kinds = listOf("manga" to "manga chapters", "jf" to "episodes and films", "books" to "books")
                Row(Modifier.sideScroll(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    if (waiting > 0) HlButton("Cancel everything waiting ($waiting)", small = true, color = Warn) {
                        confirmX.ask("Cancel the $waiting downloads that haven't started? Nothing already on the phone is touched.") {
                            OfflineBulk.remove(ctx, entries.filter { it.state == "queued" || it.state == "paused" }.map { it.key }, waitingOnly = true) { dl++ } }
                    }
                    kinds.forEach { (k, label) ->
                        val done = entries.filter { it.kind == k && it.state == "done" }
                        val chapters = if (k == "manga") books.filter { (_, b) -> b.ext.equals("cbz", true) }.map { it.second.id } else emptyList()
                        val n = (done.map { it.id } + chapters).distinct().size
                        if (n > 0) HlButton("Remove all $label ($n)", small = true, color = Bad) { asking.launch {
                            val question = if (k == "manga") mangaRemoveQuestion("Remove all manga chapters from this phone?", servers.map { mangaOnlyHere(ctx, it.id) })
                                else "Remove all $n $label from this phone? The server may not have all of them any more."
                            confirmX.ask(question) {
                                val cbz = if (k == "manga") books.filter { (_, b) -> b.ext.equals("cbz", true) }.map { (sv, b) -> sv.id to b.id } else emptyList()
                                OfflineBulk.run(ctx, "Removing $n $label", { dl++ }) { say ->
                                    OfflineMedia.removeMany(ctx, done.map { it.key }) { i, t -> say("Removing… $i of $t") }
                                    OfflineBooks.removeMany(ctx, cbz) { i, t -> say("Removing… $i of $t") }
                                    "Removed $n $label from this phone."
                                }
                            }
                        } }
                    }
                }
                Spacer(Modifier.height(8.dp))
                BookCacheSetting()
            }
            Focus.resolve(servers, Repo.links.value)?.let { srv -> Spacer(Modifier.height(8.dp)); OfflinePackPanel(srv.id) }
            SectionTitle("Offline trip packs")
            // Downloaded has no route argument; trip packs use the first configured server so they can still
            // build a pick list from that server's library.
            TripPackSection(servers.firstOrNull()?.id ?: "", nav)
        }
        LazyColumn(Modifier.weight(1f), contentPadding = PaddingValues(14.dp, 8.dp, 14.dp, 16.dp), verticalArrangement = Arrangement.spacedBy(2.dp)) {
            if (entries.isEmpty() && books.isEmpty()) item { EmptyArt(EmptyKind.BOX, "Nothing kept on this phone yet", "In Books, Movies, Series, Anime or Music, tap ⤓ to keep it here.") }
            items(entries.filter { it.kind != "books" }, key = { it.key }) { e ->
                val label = mapOf("movies" to "Movie", "series" to "Series", "anime" to "Anime", "youtube" to "YouTube",
                    "jf" to "Jellyfin", "music" to "Music", "audiobook" to "Audiobook")[e.kind] ?: e.kind
                ListRow(e.title, listOf(label, when (e.state) {
                    "done" -> bytesLabel(e.size)
                    "downloading" -> "downloading " + (if (e.size > 0) "${e.done * 100 / e.size}%" else bytesLabel(e.done))
                    "error" -> "failed: " + e.error
                    else -> "waiting for Wi-Fi" + (if (e.error.isNotBlank()) " (${e.error})" else "")
                }).joinToString(" · ")) {
                    Row(horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                        if (e.state == "error") HlButton("Retry", small = true) { OfflineMedia.retry(ctx, e.key) }
                        HlButton("Remove", small = true, color = Bad) { confirm.ask("Remove ${e.title} from this phone?") {
                            if (e.kind == "manga") OfflineBooks.remove(ctx, e.server, e.id)   // the chapter's file is in the book store
                            OfflineMedia.remove(ctx, e.key); dl++
                        } }
                    }
                }
            }
            itemsSafe(books, key = { "b" + it.first.id + it.second.id }) { (s, b) ->
                val auto = b.id in autoBooks
                ListRow(b.title, "Book · ${bytesLabel(b.size)} · " + if (auto) "recently opened" else "kept offline") {
                    Row(horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                        if (auto) HlButton("Keep", small = true) { OfflineBooks.pin(ctx, s.id, b.id, true); dl++ }
                        HlButton("Remove", small = true, color = Bad) { confirm.ask("Remove ${b.title} from this phone?") { OfflineBooks.remove(ctx, s.id, b.id); BookAutoCache.forget(ctx, s.id, b.id); dl++ } }
                    }
                }
            }
        }
    }
}


/** The download notification's Pause all / Resume all buttons (improvement 4, 2026-12-08). */
class OfflineActionReceiver : android.content.BroadcastReceiver() {
    companion object { const val PAUSE = "dev.homelab.phone.OFFLINE_PAUSE"; const val RESUME = "dev.homelab.phone.OFFLINE_RESUME" }
    override fun onReceive(ctx: Context, i: android.content.Intent) {
        if (!Repo.ready()) Repo.init(ctx.applicationContext)
        when (i.action) {
            PAUSE -> { OfflineMedia.pauseAll(ctx); android.widget.Toast.makeText(ctx, "Downloads to the phone paused", android.widget.Toast.LENGTH_SHORT).show() }
            RESUME -> OfflineMedia.resumeAll(ctx)
        }
    }
}
