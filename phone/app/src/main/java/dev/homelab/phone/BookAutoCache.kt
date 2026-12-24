package dev.homelab.phone

import android.content.Context
import androidx.compose.foundation.layout.Column
import androidx.compose.material3.MaterialTheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.platform.LocalContext
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.ExistingWorkPolicy
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import androidx.work.workDataOf
import org.json.JSONObject

/*
 * Books offline cache (2.66 / Books 1.39, owner: "the device keeps a cache of the last 10 books offline on device, and then
 * deletes and installs more as needed and as new books are opened, to save data").
 *
 *  - Opening a book keeps it on the phone (OfflineBooks, marked `auto`); the N most recently opened stay (Settings, default
 *    10, 0 = off); opening one more removes the least recently opened. Books downloaded by hand ("Download for offline
 *    reading", "Download all", "Keep offline") are pinned and never removed by the cache, and don't count towards N.
 *  - Opening downloads at once on any network (you asked for it). Everything else - the next book of a series, and
 *    bringing back recently read books (also ones read on another device: the server's reading places) - waits for
 *    Wi-Fi without a data limit (WorkManager, UNMETERED).
 *  - A cached book removed by hand is not brought back until it is opened again.
 */
object BookAutoCache {
    const val DEFAULT = 10
    val CHOICES = listOf(5, 10, 20, 30, 0)
    private const val MIN_FREE = 500_000_000L

    private fun sp(ctx: Context) = ctx.getSharedPreferences("book_cache", Context.MODE_PRIVATE)
    fun limit(ctx: Context): Int = sp(ctx).getInt("limit", DEFAULT)
    fun setLimit(ctx: Context, n: Int) {
        sp(ctx).edit().putInt("limit", n.coerceAtLeast(0)).apply()
        trim(ctx)
        if (n > 0) schedule(ctx, "", "")
    }

    private fun k(server: String, iid: String) = "${server.take(8)}|$iid"
    private fun log(ctx: Context): JSONObject = runCatching { JSONObject(sp(ctx).getString("opened", "{}")!!) }.getOrDefault(JSONObject())
    private fun skips(ctx: Context): MutableSet<String> = sp(ctx).getStringSet("skip", emptySet())!!.toMutableSet()

    /** A book was opened in the reader (any book, kept or not). */
    fun opened(ctx: Context, server: String, iid: String, at: Long) {
        if (OfflineBooks.isLocal(iid)) return
        val j = log(ctx).put(k(server, iid), at)
        // keep the newest 200
        if (j.length() > 200) j.keys().asSequence().toList().sortedBy { j.optLong(it) }.take(j.length() - 200).forEach { j.remove(it) }
        sp(ctx).edit().putString("opened", j.toString()).putStringSet("skip", skips(ctx) - k(server, iid)).apply()
        OfflineBooks.touch(ctx, server, iid, at)
    }

    /** Removed by hand: don't bring it back by itself (opening it again does). */
    fun forget(ctx: Context, server: String, iid: String) {
        sp(ctx).edit().putStringSet("skip", skips(ctx) + k(server, iid)).apply()
    }

    /** Which cached copies to remove: keep [protect], then the most recently opened up to [limit] (pure, for tests). */
    fun evictions(entries: List<Pair<String, Long>>, limit: Int, protect: Set<String> = emptySet()): List<String> {
        val keep = LinkedHashSet<String>()
        entries.filter { it.first in protect }.forEach { keep += it.first }
        entries.filter { it.first !in protect }.sortedByDescending { it.second }.forEach { if (keep.size < limit) keep += it.first }
        return entries.map { it.first }.filter { it !in keep }
    }

    /** Remove the least recently opened cached books beyond the limit. */
    fun trim(ctx: Context, protect: Set<String> = emptySet()) {
        val auto = OfflineBooks.autoEntries(ctx)
        val drop = evictions(auto.map { "${it.first}|${it.second}" to it.third }, limit(ctx), protect)
        for (key in drop) OfflineBooks.removeAuto(ctx, key.substringBefore('|'), key.substringAfter('|'))
    }

    /** The books worth keeping for one server, newest first: [next] (the series' next book) right after the one just
     *  opened, then the most recently opened (this phone, and places saved by other devices), at most [limit] (pure). */
    fun wanted(opened: Map<String, Long>, limit: Int, exists: Set<String>, skip: Set<String>, justOpened: String = "", next: String? = null): List<String> {
        val order = opened.filterKeys { it in exists && it !in skip }.entries.sortedByDescending { it.value }.map { it.key }.toMutableList()
        if (next != null && next in exists && next !in skip) {
            order.remove(next)
            val at = order.indexOf(justOpened)
            order.add(if (at >= 0) at + 1 else 0, next)
        }
        return order.take(limit)
    }

    /** Fetch / refill in the background, on unmetered Wi-Fi only. */
    fun schedule(ctx: Context, server: String, openedIid: String) {
        if (limit(ctx) <= 0) return
        val req = OneTimeWorkRequestBuilder<BookCacheWorker>()
            .setInputData(workDataOf("server" to server, "open" to openedIid))
            .setConstraints(Constraints.Builder().setRequiredNetworkType(Net.localWork(ctx)).setRequiresStorageNotLow(true).build())
            .build()
        WorkManager.getInstance(ctx).enqueueUniqueWork("bookcache", ExistingWorkPolicy.REPLACE, req)
    }

    /** One server: bring the wanted books onto the phone, then trim. Stops at the first failure (WorkManager retries). */
    suspend fun refill(ctx: Context, server: String, openedIid: String) {
        val limit = limit(ctx)
        if (limit <= 0) return
        val books = (Repo.libraryList(server, "books") ?: emptyList()).map(LibItem::of)
        val byId = books.associateBy { it.id }
        val pre = server.take(8) + "|"
        val opened = HashMap<String, Long>()
        log(ctx).let { j -> j.keys().forEach { key -> if (key.startsWith(pre)) opened[key.removePrefix(pre)] = j.optLong(key) } }
        // places saved by the web reader or another phone count as "opened" too
        runCatching { Repo.booksState(server)?.optJSONObject("pos") }.getOrNull()?.let { pos ->
            pos.keys().forEach { iid -> val at = pos.optJSONObject(iid)?.optLong("at") ?: 0L; if (at > 0 && at > (opened[iid] ?: 0L)) opened[iid] = at }
        }
        val skip = skips(ctx).filter { it.startsWith(pre) }.map { it.removePrefix(pre) }.toSet()
        val next = byId[openedIid]?.let { BookSeries.next(it, books) }?.id
        val want = wanted(opened, limit, byId.keys, skip, openedIid, next)
        val stamp = (opened[openedIid] ?: System.currentTimeMillis())
        for (iid in want) {
            val b = byId[iid] ?: continue
            if (OfflineBooks.has(ctx, server, iid)) continue
            if (OfflineBooks.dirFree(ctx) - b.size < MIN_FREE) break
            OfflineBooks.download(ctx, server, b, auto = true, opened = if (iid == next) stamp - 1 else (opened[iid] ?: 0L))
        }
        trim(ctx, want.map { pre + it }.toSet())
    }
}

class BookCacheWorker(ctx: Context, params: WorkerParameters) : CoroutineWorker(ctx, params) {
    override suspend fun doWork(): Result {
        val ctx = applicationContext
        val only = inputData.getString("server").orEmpty()
        val open = inputData.getString("open").orEmpty()
        var failed = false
        for (s in Repo.servers.value) {
            if (only.isNotBlank() && s.id != only) continue
            runCatching { BookAutoCache.refill(ctx, s.id, if (s.id == only) open else "") }.onFailure { failed = true }
        }
        return if (failed && runAttemptCount < 3) Result.retry() else Result.success()
    }
}

/**
 * Series detection from book titles (public: also used by the book shelf's Series grouping and "Bundle series").
 * The next book of a series, when it is obvious (pure, tested): same collection folder, or - for books loose in the
 * library - the same series name in brackets ("(The Murderbot Diaries, 5)"), with the number one higher.
 */
object BookSeries {
    private val NUM = listOf(
        Regex("#\\s*(\\d{1,3}(?:\\.\\d{1,2})?)(?!\\d)"),
        Regex("\\b(?:book|bk|vol|volume|part|livro|tomo)[\\s_.]*(\\d{1,3}(?:\\.\\d{1,2})?)(?!\\d)", RegexOption.IGNORE_CASE),
        Regex("(\\d{1,3})\\s+of\\s+\\d{1,3}", RegexOption.IGNORE_CASE),
        Regex("\\(\\s*(\\d{1,3}(?:\\.\\d{1,2})?)\\s*\\)"),
        Regex("\\[[^\\]]*?(?<!\\d)0*(\\d{1,3}(?:\\.\\d{1,2})?)\\s*\\]"),
        Regex(",\\s*(\\d{1,3}(?:\\.\\d{1,2})?)\\s*\\)"),
    )

    fun number(title: String): Float? = NUM.firstNotNullOfOrNull { r -> r.find(title)?.groupValues?.get(1)?.toFloatOrNull() }

    /** The series name from the first bracket that has words in it, lower-case, without numbers and "book"/"#". */
    fun name(title: String): String? = Regex("[(\\[]([^)\\]]*[A-Za-z][^)\\]]*)[)\\]]").findAll(title).map { it.groupValues[1] }
        .map { it.lowercase().replace(Regex("\\b(book|bk|vol|volume|part|series|novel)\\b|#|\\d+|[_.,;:•-]"), " ").replace(Regex("\\s+"), " ").trim() }
        .firstOrNull { it.length >= 4 && !it.startsWith("ebook") }

    /** Saved metadata wins; the title-in-brackets guess is only a fallback (2026-11-24). */
    fun seriesOf(title: String, meta: BookMetaView?): String? =
        meta?.series?.takeIf { it.isNotBlank() } ?: name(title)

    fun numberOf(title: String, meta: BookMetaView?): Float? =
        meta?.number?.takeIf { it > 0f } ?: number(title)

    /** Print 3 as "3" and 3.5 as "3.5" - used on shelf tiles and audiobook rows. */
    fun label(n: Float?): String = when {
        n == null -> ""
        n % 1f == 0f -> n.toInt().toString()
        else -> "%.2f".format(n).trimEnd('0').trimEnd('.')
    }

    fun next(cur: LibItem, all: List<LibItem>): LibItem? {
        val n = number(cur.title) ?: return null
        val pool = if (cur.folder.isNotBlank()) all.filter { it.folder == cur.folder }
            else name(cur.title)?.let { s -> all.filter { it.folder.isBlank() && name(it.title) == s } } ?: return null
        val hits = pool.filter { it.id != cur.id && number(it.title) == n + 1f }
        return hits.firstOrNull { it.ext == cur.ext } ?: hits.firstOrNull()
    }
}

/** Settings > "Books kept on this phone": how many recently opened books stay downloaded. */
@Composable
fun BookCacheSetting() {
    val ctx = LocalContext.current
    var n by remember { mutableIntStateOf(BookAutoCache.limit(ctx)) }
    Column {
        Lbl("Recently opened books kept on this phone")
        ChipRow { BookAutoCache.CHOICES.forEach { c -> HlChip(if (c == 0) "Off" else "$c", n == c) { n = c; BookAutoCache.setLimit(ctx, c) } } }
        Text(if (n == 0) "Off: books are read from the server each time (except ones you download)."
            else "The last $n books you opened stay downloaded; opening another removes the oldest. Books you keep offline by hand are never removed. " +
                "The next book of a series is fetched too, on Wi-Fi without a data limit only.",
            style = MaterialTheme.typography.bodySmall, color = ThemeState.palette.mute)
    }
}
