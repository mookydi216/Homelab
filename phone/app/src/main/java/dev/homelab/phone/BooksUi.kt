package dev.homelab.phone

import androidx.compose.ui.layout.onGloballyPositioned

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.net.Uri
import android.provider.OpenableColumns
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.combinedClickable
import kotlinx.coroutines.launch
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.items
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.MoreVert
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.compose.ui.platform.LocalLifecycleOwner
import androidx.navigation.NavHostController
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.io.File
import org.json.JSONObject

/** Covers are fetched once and kept on the phone. A failed or missing cover is only remembered until the app closes, so it is tried again next time. */
object CoverCache {
    // 2026-12-07 (owner: "after a while the app gets slow and sluggish, only a restart helps"): this was a plain HashMap of
    // full-size covers that never let go - hundreds of MB after scrolling the shelves, so the phone spent its time in
    // garbage collection. Now: covers decoded at shelf size, at most ~32 MB kept, oldest dropped first.
    private val mem = object : android.util.LruCache<String, Bitmap>(32 * 1024 * 1024) {
        override fun sizeOf(key: String, value: Bitmap) = value.byteCount
    }
    private val missing = java.util.Collections.newSetFromMap(java.util.concurrent.ConcurrentHashMap<String, Boolean>())
    private fun decodeSmall(bytes: ByteArray, maxW: Int = 480): Bitmap? {
        val o = BitmapFactory.Options().apply { inJustDecodeBounds = true }
        BitmapFactory.decodeByteArray(bytes, 0, bytes.size, o)
        var sample = 1
        while (o.outWidth / (sample * 2) >= maxW) sample *= 2
        return BitmapFactory.decodeByteArray(bytes, 0, bytes.size, BitmapFactory.Options().apply { inSampleSize = sample })
    }

    /** Drop the cached copy after a forced server-side fetch, so the next draw really asks the server again. */
    fun invalidate(ctx: android.content.Context, server: String, iid: String, kind: String = "books") {
        val key = "${server.take(8)}-$kind-$iid"
        mem.remove(key); missing.remove(key)
        runCatching { File(ctx.cacheDir, "covers2").resolve("$key.jpg").delete() }
    }

    suspend fun get(ctx: android.content.Context, server: String, iid: String, kind: String = "books"): Bitmap? = withContext(Dispatchers.IO) {
        val key = "${server.take(8)}-$kind-$iid"
        mem.get(key)?.let { return@withContext it }
        if (key in missing) return@withContext null
        if (OfflineBooks.isLocal(iid)) return@withContext null
        val f = File(ctx.cacheDir, "covers2").apply { mkdirs() }.resolve("$key.jpg")
        val bytes = (if (f.exists()) f.readBytes().takeIf { it.isNotEmpty() } else Repo.libraryCover(server, iid, kind)?.also { f.writeBytes(it) })
            // 2026-12-17 (pick 5): offline, the cover saved with a chapter/book kept on the phone (PhoneSpace)
            ?: PhoneSpace.coverFile(ctx, server, kind, iid).takeIf { it.isFile }?.readBytes()
        val bmp = bytes?.let { decodeSmall(it) }
        if (bmp != null) mem.put(key, bmp) else missing.add(key)
        bmp
    }
}

private val HUES = floatArrayOf(12f, 28f, 200f, 160f, 260f, 330f, 45f, 100f)

/** Read the sidecar the server returns as {"items": {bookId: {title, author, series, number}}}.
 *  A failed or empty lookup simply yields an empty map, so shelf features fall back to titles/folders. */
internal fun parseBookMeta(root: JSONObject?): Map<String, BookMetaView> {
    val out = HashMap<String, BookMetaView>()
    val all = root?.optJSONObject("items") ?: root?.takeIf { r -> r.keys().asSequence().all { r.opt(it) is JSONObject } } ?: return out
    for (iid in all.keys()) {
        val o = all.optJSONObject(iid) ?: continue
        // 2026-11-24: decimals are real entries (3.5, 7.6, 10.5), not typos to truncate.
        val n = when (val v = o.opt("number")) {
            is Number -> v.toFloat()
            is String -> v.toFloatOrNull() ?: 0f
            else -> 0f
        }
        out[iid] = BookMetaView(o.optString("title"), o.optString("author"), o.optString("series"), n)
    }
    return out
}

/** One series rolled up into a single shelf tile (owner 2026-11-26: like a TV/anime season tile). */
internal data class BookBundle(val name: String, val books: List<LibItem>, val key: String = BookBundles.normalize(name)) {
    val count get() = books.size
}

/** One inline shelf tile: an ordinary book, or one series tile standing in for all of its volumes. */
internal sealed interface ShelfEntry {
    data class Book(val item: LibItem) : ShelfEntry
    data class Series(val bundle: BookBundle) : ShelfEntry
}

/** Pure grouping/ordering for series bundle tiles. Server-decorated rows win; the sidecar and title guess are
 *  fallbacks, so a slow/offline metadata call never hides the bundles. */
internal object BookBundles {
    internal fun series(b: LibItem, meta: Map<String, BookMetaView>): String? =
        b.series.takeIf { it.isNotBlank() } ?: BookSeries.seriesOf(b.title, meta[b.id])

    private fun number(b: LibItem, meta: Map<String, BookMetaView>): Float? =
        b.number.takeIf { it > 0f } ?: BookSeries.numberOf(b.title, meta[b.id])

    /** Lower-case, one space, a whole repeated word sequence folded once, and "the" dropped. Only an exact
     *  repetition of the entire name is folded, so "The Culture The Culture" and "Culture Culture" become one
     *  key without folding arbitrary words inside a title. Dropping "the" also matches "Books of the Raksura"
     *  with "Books of Raksura". */
    internal fun normalize(raw: String): String {
        val words = raw.lowercase().replace(Regex("[^a-z0-9]+"), " ").trim().split(' ').filter { it.isNotBlank() }
        if (words.isEmpty()) return ""
        val folded = (1..words.size / 2).firstOrNull { k ->
            words.size % k == 0 && (k until words.size).all { words[it] == words[it % k] }
        }?.let(words::take) ?: words
        val meaningful = folded.filter { it != "the" }
        return (meaningful.ifEmpty { folded }).joinToString(" ")
    }

    /** Words that describe a group but not its identity: “The Expanse Series” must match “Expanse”. */
    private val GENERIC = setOf("series", "books", "book", "novels", "novel", "saga", "collection", "trilogy", "quadrilogy", "cycle", "omnibus")

    internal fun comparable(raw: String?): String {
        val k = normalize(raw.orEmpty())
        return k.split(' ').filter { it.isNotBlank() && it !in GENERIC }.joinToString(" ").ifBlank { k }
    }

    /** One insertion, deletion or substitution inside a word of at least four letters. */
    private fun oneEdit(a: String, b: String): Boolean {
        if (a.length == b.length) {
            var diff = 0
            for (i in a.indices) if (a[i] != b[i] && ++diff > 1) return false
            return true
        }
        if (kotlin.math.abs(a.length - b.length) != 1) return false
        val (short, long) = if (a.length < b.length) a to b else b to a
        var i = 0; var j = 0; var skipped = false
        while (i < short.length && j < long.length) {
            if (short[i] == long[j]) { i++; j++ }
            else if (skipped) return false
            else { skipped = true; j++ }
        }
        return true
    }

    /** 2026-11-29 owner: series should join up automatically even when names differ slightly (“Vorkosigan” /
     *  “Miles Vorkosigan”, “Murderbot” / “Murderbot Diaries”, one typo, “books”/“series” suffixes). Deliberately
     *  conservative: only a short qualifier, a changed word order, or a single small typo is allowed. */
    internal fun similar(a: String?, b: String?): Boolean {
        val x = comparable(a); val y = comparable(b)
        if (x.isBlank() || y.isBlank()) return false
        if (x == y) return true
        val xs = x.split(' '); val ys = y.split(' ')
        if (xs.size != ys.size) {
            val (short, long) = if (xs.size < ys.size) xs to ys else ys to xs
            if (long.take(short.size) == short && long.drop(short.size).all { it.length <= 8 }) return true
            return short.size == 1 && short[0].length >= 4 && short[0] in long
        }
        var diffs = 0
        for (i in xs.indices) {
            if (xs[i] == ys[i]) continue
            if (xs[i].length >= 4 && ys[i].length >= 4 && oneEdit(xs[i], ys[i])) diffs++
            else if (xs[i].length >= 4 && ys[i].length >= 4 && (xs[i] + "s" == ys[i] || ys[i] + "s" == xs[i])) diffs++
            else return false
        }
        return diffs == 1
    }

    /** Books outside a bundle that look like they belong to it: similar name, the same folder, a sub-folder or a
     *  sub-series group. The string is the reason shown in the “Books that belong to a series” dialog. */
    internal fun strays(items: List<LibItem>, meta: Map<String, BookMetaView>, bundle: BookBundle): List<Pair<LibItem, String>> {
        val ids = bundle.books.map { it.id }.toSet()
        val names = bundle.books.mapNotNull { series(it, meta) } + bundle.name
        val folders = bundle.books.map { it.folder }.filter { it.isNotBlank() }.distinct()
        return items.filter { it.id !in ids }.mapNotNull { b ->
            val s = series(b, meta)
            val why = when {
                names.any { similar(s, it) } -> "name “${s ?: b.title}” is close to “${bundle.name}”"
                folders.any { f -> b.folder == f || b.folder.startsWith("$f/") } -> "in a sub-folder of this series"
                folders.any { f -> f.isNotBlank() && f.startsWith("${b.folder}/") } -> "in the parent folder of this series"
                else -> null
            }
            why?.let { b to it }
        }
    }

    /** Only real series (2+ books with at least one numbered volume) become tiles. Catch-all folders such as
     *  "Standalone Books" or "Penguin" have no numbers and stay ordinary books. Unnumbered books of a real series
     *  are kept - that is what used to lose volumes (Murderbot, Vorkosigan). */
    fun group(items: List<LibItem>, meta: Map<String, BookMetaView>): List<BookBundle> {
        val by = LinkedHashMap<String, MutableList<LibItem>>()
        for (b in items) {
            val s = series(b, meta)?.trim()?.takeIf { it.isNotBlank() } ?: continue
            by.getOrPut(normalize(s).ifBlank { s.lowercase() }) { mutableListOf() }.add(b)
        }
        // Slightly different names (including short qualifiers and sub-series labels) are one series. Union keys
        // first, then apply the real-series test to the joined group so two loose files never make a fake tile.
        val keys = by.keys.toList()
        val parent = keys.associateWith { it }.toMutableMap()
        fun root(k: String): String {
            var r = k
            while (parent[r] != r) r = parent.getValue(r)
            return r
        }
        for (i in keys.indices) for (j in i + 1 until keys.size) {
            if (similar(keys[i], keys[j])) {
                val a = root(keys[i]); val b = root(keys[j])
                if (a != b) parent[b] = a
            }
        }
        val joined = LinkedHashMap<String, MutableList<LibItem>>()
        by.forEach { (k, list) -> joined.getOrPut(root(k)) { mutableListOf() }.addAll(list) }
        return joined.filterValues { list -> list.size >= 2 && list.any { number(it, meta) != null } }.map { (k, list) ->
            val sorted = list.sortedWith(compareBy<LibItem> { number(it, meta) ?: Float.MAX_VALUE }.thenBy { it.title.lowercase() })
            BookBundle(series(sorted.first(), meta)!!, sorted, k)
        }.sortedBy { it.name.lowercase() }
    }

    /** Stable lazy-list key: a series tile is keyed by its normalized name, a book tile by its server id. */
    internal fun tileKey(entry: ShelfEntry): Any = when (entry) {
        is ShelfEntry.Book -> entry.item.id
        is ShelfEntry.Series -> "series:${entry.bundle.key}"
    }

    /** Map an already sorted/filtered shelf to inline tiles: the first visible volume of each bundle is replaced
     *  by one series tile at that volume's position, and the other volumes are dropped. */
    internal fun shelfEntries(
        visible: List<LibItem>,
        meta: Map<String, BookMetaView>,
        bundles: List<BookBundle> = group(visible, meta),
    ): List<ShelfEntry> {
        if (bundles.isEmpty()) return visible.map(ShelfEntry::Book)
        val alias = HashMap<String, BookBundle>()
        val members = HashMap<String, BookBundle>()
        for (bundle in bundles) {
            alias[bundle.key] = bundle
            for (m in bundle.books) {
                members[m.id] = bundle
                series(m, meta)?.let { alias[normalize(it)] = bundle }
            }
        }
        val placed = HashSet<String>()
        val out = ArrayList<ShelfEntry>(visible.size)
        for (b in visible) {
            val bundle = members[b.id] ?: series(b, meta)?.let { alias[normalize(it)] }
            if (bundle == null) out += ShelfEntry.Book(b)
            else if (placed.add(bundle.key)) out += ShelfEntry.Series(bundle)
        }
        return out
    }

    /** The reading-order label of one volume ("3", "3.5"), blank when the book has no number. */
    fun label(b: LibItem, meta: Map<String, BookMetaView>): String = BookSeries.label(number(b, meta))

    /** "#1, #2, #3.5" for the tile subtitle; untitled volumes fall back to a short title. */
    fun volumes(bundle: BookBundle, meta: Map<String, BookMetaView>): String = bundle.books.joinToString(", ") { b ->
        val n = BookSeries.label(number(b, meta))
        if (n.isBlank()) b.title.take(18) else "#$n"
    }

    /** Continue with the volume in progress, else the first one. */
    fun next(bundle: BookBundle, progress: Map<String, Float>): LibItem =
        bundle.books.firstOrNull { (progress[it.id] ?: 0f) in 0.01f..0.98f } ?: bundle.books.first()

    /** Find one bundle for the series page. The route carries a series name, and variant names must resolve to
     *  the same merged bundle (including the "Miles Vorkosigan" / "Vorkosigan" case). */
    fun find(items: List<LibItem>, meta: Map<String, BookMetaView>, name: String): BookBundle? {
        val k = normalize(name)
        return group(items, meta).firstOrNull { b ->
            b.key == k || similar(b.name, name) || b.books.any { s -> series(s, meta)?.let { similar(it, name) || normalize(it) == k } == true }
        }
    }
}

/** One short status line under the Books header. Pure so the wording can be unit tested. */
internal data class BookAutoLine(val text: String, val good: Boolean = false)

/** Map the server's {state,done,total,items} to plain English; no links, ids or token details. */
internal fun bookAutoLine(root: JSONObject?, singular: String = "audiobook"): BookAutoLine {
    if (root == null) return BookAutoLine("Starting…")
    val plural = singular + "s"
    val state = root.optString("state")
    val done = root.optInt("done")
    val total = root.optInt("total")
    val items = root.optJSONArray("items")
    val none = ArrayList<String>()
    val failed = ArrayList<String>()
    if (items != null) for (i in 0 until items.length()) {
        val row = items.optJSONObject(i) ?: continue
        when (row.optString("state")) {
            "none" -> none += row.optString("title")
            "failed" -> failed += row.optString("title")
        }
    }
    if (total <= 0 && state != "done") return BookAutoLine("Getting $plural…")
    if (state != "done" && done < total) return BookAutoLine("Getting $plural… $done of $total")
    if (none.isNotEmpty()) return BookAutoLine("No $singular found for ${none.first()}")
    if (failed.isNotEmpty()) return BookAutoLine("Could not get $singular for ${failed.first()}")
    return BookAutoLine("Done: $done $plural on the way", good = true)
}

/** Poll one one-tap job until the server says it is done (or for at most six minutes). */
internal suspend fun runBookAutoJob(
    start: suspend () -> JSONObject?,
    status: suspend (String) -> JSONObject?,
    onLine: (BookAutoLine) -> Unit,
    singular: String = "audiobook",
) {
    val job = runCatching { start()?.optString("job").orEmpty() }.getOrNull().orEmpty()
    if (job.isBlank()) {
        onLine(BookAutoLine("Could not start the job - try again"))
        return
    }
    onLine(BookAutoLine("Starting…"))
    repeat(240) {
        val root = runCatching { status(job) }.getOrNull()
        onLine(bookAutoLine(root, singular))
        if (root?.optString("state") == "done") return
        kotlinx.coroutines.delay(1500)
    }
}

/** Author for the "Get the full series" call: saved metadata, then a filename author fragment, then the folder. */
internal fun bookSeriesAuthor(items: List<LibItem>, meta: Map<String, BookMetaView>, series: String): String {
    for (b in items) {
        val saved = meta[b.id]?.author?.takeIf { it.isNotBlank() }
        if (!saved.isNullOrBlank()) return saved
        val parts = b.title.split(Regex("\\s+--+\\s+"))
        if (parts.size > 1) {
            val fromName = parts[1].trim()
            if (fromName.isNotBlank() &&
                BookBundles.comparable(fromName) != BookBundles.comparable(series)) return fromName
        }
    }
    return items.firstOrNull()?.folder?.split('/')?.map { it.trim() }?.firstOrNull {
        it.isNotBlank() && BookBundles.comparable(it) != BookBundles.comparable(series)
    }.orEmpty()
}

/** Every book with a reading place, keyed by book id -> last-opened time / read fraction. */
private fun readingPlaces(state: BookState): Pair<Map<String, Long>, Map<String, Float>> {
    val pos = state.root.optJSONObject("pos") ?: return emptyMap<String, Long>() to emptyMap<String, Float>()
    val at = HashMap<String, Long>(); val f = HashMap<String, Float>()
    for (iid in pos.keys()) {
        val o = pos.optJSONObject(iid) ?: continue
        val a = o.optLong("at"); if (a > 0L) at[iid] = a
        f[iid] = o.optDouble("f", 0.0).toFloat()
    }
    return at to f
}

/** Which copies to delete, and which of those should first lend their saved progress to the kept copy.
 *  The kept book is never in either list, so the last copy of a group always survives. */
private fun dupPlan(
    groups: List<BookDuplicates.Group>,
    keeps: Map<String, String>,
    mergeIds: List<String>,
    deleteIds: List<String>,
): Pair<List<Pair<LibItem, LibItem>>, List<LibItem>> {
    val merge = mutableListOf<Pair<LibItem, LibItem>>()
    val plain = mutableListOf<LibItem>()
    groups.forEach { g ->
        val keep = g.items.firstOrNull { it.id == keeps[g.key] } ?: g.items.firstOrNull() ?: return@forEach
        val doomed = g.items.filter { it.id != keep.id && (it.id in mergeIds || it.id in deleteIds) }.toMutableList()
        if (doomed.size >= g.items.size) doomed.clear()   // never delete the last copy of a group
        doomed.forEach { v -> if (v.id in mergeIds) merge += v to keep else plain += v }
    }
    return merge to plain
}

/** The cover picture, or a coloured title card (colour from the title) while it loads or when the book has none. */
@Composable
fun BookCover(server: String, it: LibItem, modifier: Modifier = Modifier, version: Int = 0) {
    val ctx = LocalContext.current
    val bmp by produceState<Bitmap?>(null, server, it.id, version) { value = CoverCache.get(ctx, server, it.id) }
    val hue = HUES[(it.title.hashCode().toLong() and 0x7fffffff).toInt() % HUES.size]
    val shape = RoundedCornerShape(10.dp)
    Box(Modifier.coverGlow(bmp).then(modifier).aspectRatio(2f / 3f).clip(shape).background(Brush.linearGradient(listOf(Color.hsv(hue, .45f, .42f), Color.hsv(hue, .5f, .24f))))
        .holo(),
        contentAlignment = Alignment.Center) {
        val b = bmp
        if (b != null) Image(b.asImageBitmap(), null, Modifier.fillMaxSize(), contentScale = ContentScale.Crop)
        else Column(Modifier.padding(8.dp), horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.spacedBy(4.dp)) {
            Text(it.title, color = Color.White, fontSize = 13.sp, fontWeight = FontWeight.Bold, textAlign = TextAlign.Center, maxLines = 5, overflow = TextOverflow.Ellipsis)
            Text(it.ext.uppercase(), color = Color.White.copy(alpha = .65f), fontSize = 10.sp)
        }
    }
}

@Composable
private fun Progress(f: Float, modifier: Modifier = Modifier) {
    Box(modifier.height(4.dp).clip(RoundedCornerShape(2.dp)).background(ThemeState.palette.line)) {
        Box(Modifier.fillMaxHeight().fillMaxWidth(f.coerceIn(0f, 1f)).background(ThemeState.palette.acc))
    }
}

/**
 * One series as its own page (owner 2026-11-26: the pack should look like a normal book tile, and opening it should
 * show every volume in reading order with its cover and number). The route carries only the series name; the books
 * and their saved metadata are loaded here, with the phone's offline shelf as the fallback.
 */
@Composable
@OptIn(androidx.compose.foundation.ExperimentalFoundationApi::class)
fun BookSeriesScreen(id: String, name: String, nav: NavHostController) {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    // 2026-11-29 owner: long-press on a volume now opens the same family of actions as the main shelf.
    var menuFor by remember { mutableStateOf<LibItem?>(null) }
    var assignTargets by remember { mutableStateOf<List<LibItem>>(emptyList()) }
    var assignCreate by remember { mutableStateOf(false) }
    var assignInitial by remember { mutableStateOf("") }
    var checkFocus by remember { mutableStateOf<String?>(null) }
    var problem by remember { mutableStateOf<String?>(null) }
    // 2026-11-29: coming back from a book in this series restores the same list instead of refetching it.
    val cacheKey = "series:$id:${name.take(120)}"
    var items by rememberNavCached<List<LibItem>>("items:$cacheKey", emptyList())
    var metaMap by rememberNavCached<Map<String, BookMetaView>>("meta:$cacheKey", emptyMap())
    var loaded by rememberNavCached("loaded:$cacheKey", false)
    val state = remember(id) { BookState(id) }
    var stamp by remember { mutableIntStateOf(0) }
    val owner = LocalLifecycleOwner.current
    DisposableEffect(owner) {
        val ob = LifecycleEventObserver { _, e -> if (e == Lifecycle.Event.ON_RESUME) stamp++ }
        owner.lifecycle.addObserver(ob)
        onDispose { owner.lifecycle.removeObserver(ob) }
    }
    LaunchedEffect(id, stamp) { runCatching { state.load() } }
    // `loaded` is a key so an explicit move/delete refresh can refetch, but Back from a reader keeps the cache.
    LaunchedEffect(id, loaded) {
        if (loaded) return@LaunchedEffect
        val online = runCatching { Repo.libraryList(id, "books").map(LibItem::of) }.getOrNull()
        val offline = OfflineBooks.listBooks(ctx, id, localToo = true) + OfflineShare.bookItems(ctx, id)
        items = (online?.takeIf { it.isNotEmpty() } ?: offline).distinctBy { it.id }
        metaMap = runCatching { Repo.booksMetaAll(id) }.getOrNull()?.let(::parseBookMeta) ?: emptyMap()
        // 2026-12-07: only keep the result for Back navigation when the server answered; a failed load retries next visit
        loaded = online != null
    }
    fun refresh() { loaded = false }
    val places = remember(stamp, state) { readingPlaces(state) }
    val bundle = remember(items, metaMap, name) { BookBundles.find(items, metaMap, name) }
    val offlineIds = remember(ctx, id, items) { (OfflineBooks.downloaded(ctx, id) + OfflineShare.bookItems(ctx, id).map { it.id }).toSet() }
    val next = bundle?.let { BookBundles.next(it, places.second) }
    val open = { b: LibItem -> nav.navigate("read/${Uri.encode(id)}/books/${Uri.encode(b.id)}") }
    // 2026-11-30: one progress line under the header, shared by every automatic action on this page.
    var autoLine by remember { mutableStateOf<BookAutoLine?>(null) }
    var autoBusy by remember { mutableStateOf(false) }
    var seriesMenu by remember { mutableStateOf(false) }
    var renameSeries by remember { mutableStateOf(false) }
    var renameName by remember { mutableStateOf("") }
    val missingOffline = remember(items, offlineIds, bundle) {
        bundle?.books?.filter { !OfflineBooks.isLocal(it.id) && it.id !in offlineIds && !it.ext.equals("m4b", true) }
            ?: emptyList()
    }
    /** 2026-12-07 (owner: "a button to download a whole book series to the phone for offline reading and audiobooks"):
     *  the phone's background download queue (it carries on after leaving the page or closing the app). */
    fun downloadAll(withAudio: Boolean = false) {
        if (autoBusy) return
        val want = missingOffline.map { Triple("books", it, it.size) } +
            (if (withAudio) bundle?.books.orEmpty().filter { it.hasAudio }.map { Triple("audiobook", it, it.audioSize) } else emptyList())
        OfflineBulk.run(ctx, "Adding ${want.size} download(s)") {
            val (n, err) = OfflineMedia.keepMany(ctx, id, want)
            kotlinx.coroutines.withContext(kotlinx.coroutines.Dispatchers.Main) {
                autoLine = BookAutoLine(err?.let { "$n queued; then: $it" } ?: if (n == 0) "Everything in this series is already on this phone"
                    else "$n download(s) to this phone started in the background (Read › More › Kept on this phone)", err == null)
                stamp++
            }
            ""
        }
    }
    fun getAudio(ids: List<String>) {
        if (autoBusy || ids.isEmpty()) return
        autoBusy = true
        scope.launch {
            runBookAutoJob(
                start = { Repo.booksAudioAuto(id, ids) },
                status = { j -> Repo.booksAudioAutoStatus(id, j) },
                onLine = { autoLine = it },
            )
            autoBusy = false
            refresh(); stamp++
        }
    }
    fun getWholeSeries() {
        val target = bundle ?: return
        if (autoBusy) return
        val author = bookSeriesAuthor(target.books, metaMap, target.name)
        if (author.isBlank()) {
            autoLine = BookAutoLine("Add the author's name to a book first")
            return
        }
        autoBusy = true
        scope.launch {
            runBookAutoJob(
                start = { Repo.booksSeriesAuto(id, target.name, author) },
                status = { j -> Repo.booksSeriesAutoStatus(id, j) },
                onLine = { autoLine = it },
                singular = "book",
            )
            autoBusy = false
            refresh(); stamp++
        }
    }
    fun sendToLongStorage() {
        val targets = bundle?.books ?: return
        if (autoBusy) return
        autoBusy = true
        scope.launch {
            var ok = 0
            for (b in targets) {
                if (runCatching { Repo.longstoreHide(id, "books", b.id, b.title, true) }.isSuccess) ok++
            }
            LongStore.refresh(id); refresh(); stamp++
            autoLine = BookAutoLine("Sent $ok of ${targets.size} books to long storage")
            autoBusy = false
        }
    }
    Scaffold(topBar = {
        HlBackHeader(name, { nav.popBackStack() }, "BOOKS // SERIES") {
            Box {
                IconBox(Icons.Default.MoreVert, "More") { seriesMenu = true }
                DropdownMenu(seriesMenu, { seriesMenu = false }) {
                    DropdownMenuItem(text = {
                        Text(if (missingOffline.isEmpty()) "All on this phone" else "Download all e-books")
                    }, enabled = missingOffline.isNotEmpty() && !autoBusy, onClick = { seriesMenu = false; downloadAll() })
                    DropdownMenuItem(text = { Text("Save series on phone (books + audiobooks)") }, enabled = !autoBusy,
                        onClick = { seriesMenu = false; downloadAll(withAudio = true) })
                    DropdownMenuItem(text = { Text("Get all audiobooks") },
                        enabled = !autoBusy && bundle != null,
                        onClick = { seriesMenu = false; getAudio(bundle?.books?.map { it.id }.orEmpty()) })
                    DropdownMenuItem(text = { Text("Get the full series") },
                        enabled = !autoBusy && bundle != null,
                        onClick = { seriesMenu = false; getWholeSeries() })
                    DropdownMenuItem(text = { Text("Gather loose books") },
                        onClick = { seriesMenu = false; checkFocus = bundle?.name ?: name })
                    DropdownMenuItem(text = { Text("Rename series…") },
                        onClick = { seriesMenu = false; renameName = bundle?.name ?: name; renameSeries = true })
                    DropdownMenuItem(text = { Text("Send series to long storage") },
                        enabled = !autoBusy, onClick = { seriesMenu = false; sendToLongStorage() })
                }
            }
        }
    }) { pad ->
        Column(Modifier.padding(pad).fillMaxSize().padding(horizontal = 12.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            autoLine?.let { line ->
                Text(line.text, color = if (line.good) ThemeState.palette.good else ThemeState.palette.mute,
                    fontSize = 12.sp, modifier = Modifier.padding(horizontal = 4.dp))
            }
            if (!loaded) Text("Loading series…", color = ThemeState.palette.mute, fontSize = 13.sp)
            else if (bundle == null) EmptyState("Series not found", "The books of “$name” are not in this library any more.")
            else {
                val p = ThemeState.palette
                // 2026-11-30: the old "Gather loose books" and "Download all e-books" rows now live only in the ⋮ menu.
                Text("${bundle.count} books · in reading order", color = p.mute, fontSize = 12.sp, letterSpacing = 1.sp)
                RateButtons(id, "book_series", bundle.name, bundle.name)   // 2026-11-30: like / dislike the series
                next?.let { b ->
                    val n = BookBundles.label(b, metaMap).let { if (it.isBlank()) "" else " #$it" }
                    Button(onClick = { open(b) }, modifier = Modifier.fillMaxWidth()) { Text("Continue$n", maxLines = 1, overflow = TextOverflow.Ellipsis) }
                }
                // 2026-12-07 (pick 60): the volumes are joined in reading order by faint star lines
                val cons = remember(bundle.name) { ConstellationState() }
                var gridAt by remember { mutableStateOf<androidx.compose.ui.layout.LayoutCoordinates?>(null) }
                LazyVerticalGrid(GridCells.Adaptive(104.dp), Modifier.weight(1f).onGloballyPositioned { gridAt = it }.constellationLines(cons),
                    state = rememberNavGridState("books:series:$id:$name"), horizontalArrangement = Arrangement.spacedBy(10.dp),
                    verticalArrangement = Arrangement.spacedBy(12.dp), contentPadding = PaddingValues(bottom = 16.dp)) {
                    items(bundle.books, key = { it.id }) { b ->
                        val n = BookBundles.label(b, metaMap)
                        val at = places.second[b.id] ?: 0f
                        val idx = bundle.books.indexOf(b)
                        androidx.compose.runtime.DisposableEffect(idx) { onDispose { cons.points.remove(idx) } }
                        Column(Modifier.combinedClickable(onClick = { open(b) }, onLongClick = { menuFor = b }).padding(2.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                            Box {
                                BookCover(id, b, Modifier.fillMaxWidth().constellationPoint(cons, idx) { gridAt }, stamp)
                                if (n.isNotBlank()) Text("#$n", color = Color.White, fontSize = 11.sp, fontWeight = FontWeight.SemiBold,
                                    modifier = Modifier.align(Alignment.TopStart).padding(4.dp).clip(RoundedCornerShape(6.dp))
                                        .background(p.acc).padding(horizontal = 5.dp, vertical = 2.dp))
                                if (OfflineBooks.isLocal(b.id) || b.id in offlineIds) OfflineBadge(Modifier.align(Alignment.TopEnd))
                            }
                            Text(if (n.isBlank()) b.title else "#$n ${b.title}", maxLines = 2, overflow = TextOverflow.Ellipsis, fontSize = 12.sp)
                            Text(listOf(b.ext.uppercase(), size(b.size), if (b.hasAudio) "🎧" else null).filterNotNull().joinToString(" · "),
                                color = p.mute, fontSize = 10.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
                            if (at > 0f) Progress(at)
                        }
                    }
                }
            }
            menuFor?.let { b ->
                AlertDialog(onDismissRequest = { menuFor = null }, title = { Text(b.title, maxLines = 2) },
                    text = {
                        Column(Modifier.fillMaxWidth().heightIn(max = 420.dp).verticalScroll(rememberScrollState())) {
                            TextButton(onClick = { menuFor = null; open(b) }) { Text("Open") }
                            // owner 2026-11-29: the same actions as on the main shelf, not a shorter list
                            if (b.hasAudio && b.audioVariants.size > 1) b.audioVariants.forEach { (k, l, sz) ->
                                TextButton(onClick = { menuFor = null; ReadAloud.startAudio(ctx, id, b.id, b.title, sz, k) }) { IconText("🎧 Play $l") }
                            } else if (b.hasAudio) TextButton(onClick = { menuFor = null; ReadAloud.startAudio(ctx, id, b.id, b.title, b.audioSize) }) { IconText("🎧 Play audiobook") }
                            // 2026-11-30 owner: one tap does the search and grab on the server.
                            TextButton(enabled = !autoBusy && !OfflineBooks.isLocal(b.id), onClick = {
                                menuFor = null
                                getAudio(listOf(b.id))
                            }) { IconText("🎧 Get this audiobook") }
                            TextButton(onClick = {
                                menuFor = null
                                BookSearchAsk.start(BookSearchAsk.termFor(b.title), bookId = b.id, bookTitle = b.title)
                                nav.navigate("search/${Uri.encode(id)}/books")
                            }) { IconText("🔎 Choose the e-book / audiobook myself…") }
                            TextButton(onClick = {
                                menuFor = null
                                BookSearchAsk.start(BookSearchAsk.termFor(b.title), "audio", b.id, b.title)
                                nav.navigate("search/${Uri.encode(id)}/books")
                            }) { IconText("🎧 Choose an audiobook myself…") }
                            if (!OfflineBooks.isLocal(b.id) && Repo.profileSession[id] == null) TextButton(onClick = {
                                menuFor = null
                                nav.navigate("read/${Uri.encode(id)}/books/${Uri.encode(b.id)}?dialog=voices")
                            }) { IconText("🎙 Create offline AI-read audiobook…") }
                            TextButton(onClick = {
                                menuFor = null
                                scope.launch {
                                    problem = runCatching { Repo.longstoreHide(id, "books", b.id, b.title, true); "Sent to long storage (chip “Long storage” brings it back)" }
                                        .getOrElse { friendlyError(it) }
                                    LongStore.refresh(id); refresh(); stamp++
                                }
                            }) { IconText("📦 Send to long storage") }
                            if ((places.second[b.id] ?: 0f) > 0f) TextButton(onClick = {
                                menuFor = null
                                scope.launch { state.load(); state.root.getJSONObject("pos").remove(b.id); state.root.getJSONObject("marks").remove(b.id); state.save(); stamp++ }
                            }) { Text("Mark as unread") }
                            if (!OfflineBooks.isLocal(b.id)) {
                                TextButton(onClick = {
                                    assignTargets = listOf(b); assignCreate = false
                                    assignInitial = BookBundles.series(b, metaMap).orEmpty(); menuFor = null
                                }) { Text("Move to series…") }
                                TextButton(onClick = {
                                    assignTargets = listOf(b); assignCreate = true; assignInitial = ""; menuFor = null
                                }) { Text("Create new series…") }
                            }
                            TextButton(onClick = { checkFocus = bundle?.name ?: name; menuFor = null }) { Text("Gather loose books into this series…") }
                            if (!OfflineBooks.isLocal(b.id) && b.id !in offlineIds) TextButton(onClick = {
                                menuFor = null
                                scope.launch { runCatching { OfflineBooks.download(ctx, id, b) {} }; stamp++ }
                            }) { Text("Download for offline reading") }
                            if (OfflineBooks.isLocal(b.id) || b.id in offlineIds) TextButton(onClick = {
                                menuFor = null; OfflineBooks.remove(ctx, id, b.id); stamp++
                            }) { Text("Remove download from phone", color = Bad) }
                            if (!OfflineBooks.isLocal(b.id)) TextButton(onClick = {
                                menuFor = null
                                scope.launch {
                                    runCatching { Repo.libraryDelete(id, "books", b.id) }
                                        .onFailure { problem = it.message ?: "Could not delete this book" }
                                    refresh(); stamp++
                                }
                            }) { Text("Delete…", color = Bad) }
                        }
                    },
                    confirmButton = {}, dismissButton = { TextButton(onClick = { menuFor = null }) { Text("Close") } })
            }
            if (assignTargets.isNotEmpty()) SeriesAssignDialog(id, items, metaMap, assignTargets, assignInitial, assignCreate,
                onDone = { ok ->
                    val n = assignTargets.size
                    assignTargets = emptyList()
                    problem = "Saved the series for $ok of $n book${if (n == 1) "" else "s"}"
                    refresh(); stamp++
                }, onDismiss = { assignTargets = emptyList() })
            if (checkFocus != null) SeriesCheckDialog(id, items, metaMap, checkFocus,
                onDone = { ok ->
                    checkFocus = null
                    problem = if (ok == 0) "No books needed joining" else "Joined $ok book${if (ok == 1) "" else "s"} into their series"
                    refresh(); stamp++
                }, onDismiss = { checkFocus = null })
            if (renameSeries) AlertDialog(onDismissRequest = { renameSeries = false }, title = { Text("Rename series") },
                text = {
                    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        OutlinedTextField(renameName, { renameName = it }, singleLine = true, label = { Text("Series name") }, modifier = Modifier.fillMaxWidth())
                        Text("Changes the series name on every book. Files stay where they are; use “Gather loose books” if you also want them moved.",
                            fontSize = 11.sp, color = ThemeState.palette.mute)
                    }
                },
                confirmButton = { TextButton(enabled = renameName.isNotBlank(), onClick = {
                    val next = renameName.trim()
                    val targets = bundle?.books.orEmpty()
                    renameSeries = false
                    if (next.isBlank() || next == bundle?.name || targets.isEmpty()) return@TextButton
                    autoBusy = true
                    scope.launch {
                        var ok = 0
                        for (b in targets) {
                            val m = metaMap[b.id]
                            val body = JSONObject()
                                .put("title", m?.title?.takeIf { it.isNotBlank() } ?: b.title)
                                .put("author", m?.author.orEmpty())
                                .put("series", next)
                                .put("number", m?.number?.takeIf { it > 0f } ?: BookSeries.numberOf(b.title, m) ?: 0f)
                            if (runCatching { Repo.booksMetaSave(id, b.id, body) }.isSuccess) ok++
                        }
                        autoLine = BookAutoLine("Renamed $ok of ${targets.size} books", ok == targets.size)
                        autoBusy = false
                        refresh(); stamp++
                    }
                }) { Text("Rename") } },
                dismissButton = { TextButton(onClick = { renameSeries = false }) { Text("Cancel") } })
            problem?.let { AlertDialog(onDismissRequest = { problem = null }, confirmButton = { TextButton(onClick = { problem = null }) { Text("OK") } }, text = { Text(it) }) }
        }
    }
}

/**
 * 2026-11-29 owner: “move to a series button for when a book doesn't go in the right place” and “create new series
 * in the long press menu”. Shared by the shelf and the series page. Writes the sidecar series (so grouping sees it
 * immediately) and optionally moves the file into a folder of the same name. Phone-only copies are skipped.
 */
@Composable
private fun SeriesAssignDialog(
    server: String,
    items: List<LibItem>,
    meta: Map<String, BookMetaView>,
    targets: List<LibItem>,
    initial: String,
    create: Boolean,
    onDone: (Int) -> Unit,
    onDismiss: () -> Unit,
) {
    val scope = rememberCoroutineScope()
    var name by remember { mutableStateOf(initial) }
    var alsoMove by remember { mutableStateOf(true) }
    val suggestions = remember(items, meta) {
        (BookBundles.group(items, meta).map { it.name } + items.map { it.folder }.filter { it.isNotBlank() })
            .distinct().sorted().take(40)
    }
    AlertDialog(onDismissRequest = onDismiss,
        title = { Text(if (create) "Create a new series" else if (targets.size == 1) "Move to a series" else "Move ${targets.size} books to a series") },
        text = {
            Column(Modifier.fillMaxWidth().verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                OutlinedTextField(name, { name = it }, singleLine = true, label = { Text("Series name") }, modifier = Modifier.fillMaxWidth())
                @OptIn(androidx.compose.foundation.layout.ExperimentalLayoutApi::class)
                androidx.compose.foundation.layout.FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    suggestions.forEach { s -> FilterChip(BookBundles.comparable(name) == BookBundles.comparable(s), { name = s }, label = { Text(s, maxLines = 1, overflow = TextOverflow.Ellipsis) }) }
                }
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Checkbox(alsoMove, { alsoMove = it })
                    Text(if (create) "Also move the file into a folder named this series" else "Also move the file into that series folder", fontSize = 12.sp)
                }
                Text("The series is saved in the server's metadata sidecar, so the shelf groups it before the next rescan.",
                    fontSize = 11.sp, color = ThemeState.palette.mute)
            }
        },
        confirmButton = { TextButton(enabled = name.isNotBlank(), onClick = {
            val series = name.trim()
            onDismiss()
            scope.launch {
                var ok = 0
                for (b in targets) {
                    val m = meta[b.id]
                    val body = JSONObject()
                        .put("title", m?.title?.takeIf { it.isNotBlank() } ?: b.title)
                        .put("author", m?.author.orEmpty())
                        .put("series", series)
                        .put("number", m?.number?.takeIf { it > 0f } ?: BookSeries.numberOf(b.title, m) ?: 0f)
                    if (runCatching { Repo.booksMetaSave(server, b.id, body) }.isSuccess) ok++
                    if (alsoMove && !OfflineBooks.isLocal(b.id)) runCatching { Repo.libraryMove(server, "books", b.id, series) }
                }
                onDone(ok)
            }
        }) { Text(if (create) "Create" else "Move") } },
        dismissButton = { TextButton(onClick = onDismiss) { Text("Cancel") } })
}

/**
 * 2026-11-29 owner: “a complete check for books outside their own series group, or a series with a sub-series group
 * and join them”. Shows every book whose name is close to a series, or that sits in its folder/sub-folder, with a
 * checkbox, then joins the picked ones by writing the sidecar series and moving them into that series folder.
 */
@Composable
private fun SeriesCheckDialog(
    server: String,
    items: List<LibItem>,
    meta: Map<String, BookMetaView>,
    focus: String?,
    onDone: (Int) -> Unit,
    onDismiss: () -> Unit,
) {
    val scope = rememberCoroutineScope()
    val plans = remember(items, meta, focus) {
        val bundles = BookBundles.group(items, meta)
        val relevant = if (focus.isNullOrBlank()) bundles else bundles.filter {
            BookBundles.comparable(it.name) == BookBundles.comparable(focus) || BookBundles.similar(it.name, focus)
        }
        relevant.flatMap { bundle -> BookBundles.strays(items, meta, bundle).map { (b, why) -> Triple(b, bundle.name, why) } }
            .distinctBy { it.first.id }
    }
    val picked = remember { mutableStateListOf<String>() }
    LaunchedEffect(plans) { picked.clear(); picked.addAll(plans.map { it.first.id }) }
    AlertDialog(onDismissRequest = onDismiss,
        title = { Text("Books that belong to a series") },
        text = {
            Column(Modifier.fillMaxWidth().heightIn(max = 420.dp).verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                Text("These books are in your library but not grouped with the series they seem to belong to (similar name or folder). Tick the right ones and tap Join: they get that series name and number and move into its folder. Nothing is deleted.",
                    fontSize = 11.sp, color = ThemeState.palette.mute)
                if (plans.isEmpty()) Text("Every book already sits with its series.", fontSize = 13.sp, color = ThemeState.palette.mute)
                plans.forEach { (b, series, why) ->
                    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                        Checkbox(b.id in picked, { on -> if (on) picked.add(b.id) else picked.remove(b.id) })
                        Column(Modifier.weight(1f)) {
                            Text("${b.title} → $series", fontSize = 12.sp, maxLines = 2, overflow = TextOverflow.Ellipsis)
                            Text(why, fontSize = 10.sp, color = ThemeState.palette.mute, maxLines = 2)
                        }
                    }
                }
            }
        },
        confirmButton = { TextButton(enabled = picked.isNotEmpty(), onClick = {
            val chosen = plans.filter { it.first.id in picked }
            onDismiss()
            scope.launch {
                var ok = 0
                for ((b, series, _) in chosen) {
                    val m = meta[b.id]
                    val body = JSONObject()
                        .put("title", m?.title?.takeIf { it.isNotBlank() } ?: b.title)
                        .put("author", m?.author.orEmpty())
                        .put("series", series)
                        .put("number", m?.number?.takeIf { it > 0f } ?: BookSeries.numberOf(b.title, m) ?: 0f)
                    if (runCatching { Repo.booksMetaSave(server, b.id, body) }.isSuccess) ok++
                    if (!OfflineBooks.isLocal(b.id)) runCatching { Repo.libraryMove(server, "books", b.id, series) }
                }
                onDone(ok)
            }
        }) { Text("Join ${picked.size}") } },
        dismissButton = { TextButton(onClick = onDismiss) { Text("Cancel") } })
}

/**
 * The book shelf: the last two books you read on top ("Continue reading"), then every book as a cover grid or a list,
 * with sorting. Search lives in the one unified bar above this shelf (UnifiedBookSearch). Your place comes from the
 * server (the same data the web reader keeps).
 */
@Composable
@OptIn(androidx.compose.foundation.ExperimentalFoundationApi::class)
fun BooksBody(id: String, items: List<LibItem>, tick: Int, nav: NavHostController, modifier: Modifier = Modifier, onChanged: () -> Unit = {}) {
    val ctx = LocalContext.current
    val prefs = remember { ctx.getSharedPreferences("books_ui", android.content.Context.MODE_PRIVATE) }
    // 2026-11-29: view choices stay on the shelf behind the book reader; only the local reading places are
    // refreshed on return (below), so Back is instant and the list does not jump back to the top.
    val cacheKey = "body:$id"
    var grid by rememberNavCached("grid:$cacheKey", prefs.getBoolean("grid", true))
    var byFolder by rememberNavCached("byFolder:$cacheKey", prefs.getBoolean("byFolder", false))
    var bySeries by rememberNavCached("bySeries:$cacheKey", prefs.getBoolean("bySeries", false))
    var sort by rememberNavCached("sort:$cacheKey", prefs.getString("sort", "recent") ?: "recent")
    var coverVersion by remember { mutableIntStateOf(0) }   // bumped after a forced cover fetch
    var bundleFor by remember { mutableStateOf<LibItem?>(null) }
    var coverBusy by remember { mutableStateOf(false) }
    val selection = remember(id) { SelectionState<LibItem> { it.id } }
    var moveTargets by remember { mutableStateOf<List<String>>(emptyList()) }
    var moveFolder by remember { mutableStateOf("") }
    var audioFor by remember { mutableStateOf<LibItem?>(null) }
    val state = remember(id) { BookState(id) }
    var stamp by remember { mutableIntStateOf(0) }
    // reload the places when coming back from the reader (and after a rescan)
    val owner = LocalLifecycleOwner.current
    DisposableEffect(owner) {
        val ob = LifecycleEventObserver { _, e -> if (e == Lifecycle.Event.ON_RESUME) stamp++ }
        owner.lifecycle.addObserver(ob); onDispose { owner.lifecycle.removeObserver(ob) }
    }
    var loadedAt by remember { mutableIntStateOf(0) }
    // Side-car metadata (title/author/series/number) is optional: offline, these all fall back to titles/folders.
    var metaMap by rememberNavCached<Map<String, BookMetaView>>("meta:$cacheKey", emptyMap())
    var likedFor by remember { mutableStateOf<LibItem?>(null) }     // "If you liked this" seed
    var dupOpen by remember { mutableStateOf(false) }               // duplicate finder
    var editFor by remember { mutableStateOf<LibItem?>(null) }      // metadata editor
    var editTitle by remember { mutableStateOf("") }
    var editAuthor by remember { mutableStateOf("") }
    var editSeries by remember { mutableStateOf("") }
    var editNumber by remember { mutableStateOf("") }
    // 3.24 (review B3): worked out only while the duplicate finder is open, not on every shelf load
    val dupGroups = remember(items, metaMap, dupOpen) { if (dupOpen) BookDuplicates.find(items, metaMap) else emptyList() }
    var keepByGroup by remember { mutableStateOf<Map<String, String>>(emptyMap()) }
    val mergeSet = remember { mutableStateListOf<String>() }
    val deleteSet = remember { mutableStateListOf<String>() }
    var confirmDup by remember { mutableStateOf(false) }
    // Returning from the reader only reloads the phone's local places (fast); `stamp` is deliberately not a key
    // for the sidecar/network fetch, which used to make every Back hit the server again and reset the shelf.
    LaunchedEffect(id, tick, stamp) { state.load(); loadedAt++ }
    // Never fails the shelf: a missing sidecar (or no connection) just leaves the map empty.
    LaunchedEffect(id, tick) {
        metaMap = runCatching { Repo.booksMetaAll(id) }.getOrNull()?.let { parseBookMeta(it) } ?: emptyMap()
    }
    val bundleList = remember(items, metaMap) { BookBundles.group(items, metaMap) }
    fun at(i: LibItem) = state.pos(i.id)?.optLong("at") ?: 0L
    fun frac(i: LibItem) = state.pos(i.id)?.optDouble("f", 0.0)?.toFloat() ?: 0f
    val rev = loadedAt  // read here so the shelf redraws once the places arrive
    if (rev < 0) return
    val scope = rememberCoroutineScope()
    SelectionBackHandler(selection)
    var menuFor by remember { mutableStateOf<LibItem?>(null) }
    var action by remember { mutableStateOf("") }   // "" | "rename" | "delete"
    var newName by remember { mutableStateOf("") }
    var problem by remember { mutableStateOf<String?>(null) }
    var autoLine by remember { mutableStateOf<BookAutoLine?>(null) }
    var autoBusy by remember { mutableStateOf(false) }
    // 2026-11-29 owner: series tools from the long-press menu (and from a multi-selection).
    var assignTargets by remember { mutableStateOf<List<LibItem>>(emptyList()) }
    var assignCreate by remember { mutableStateOf(false) }
    var assignInitial by remember { mutableStateOf("") }
    var checkFocus by remember { mutableStateOf<String?>(null) }
    var dl by remember { mutableIntStateOf(0) }                       // bumped when the phone's copies change
    // own downloads + (2026-11-23) the books another Homelab app keeps - all of them open with no connection
    val have = remember(dl, items) { OfflineBooks.downloaded(ctx, id) + OfflineShare.bookItems(ctx, id).map { it.id } }
    // 2.66: copies the recently-opened cache keeps (may be removed again) vs. books kept offline by hand (pinned)
    val cached = remember(dl, items) { OfflineBooks.autoEntries(ctx).filter { it.first == id.take(8) }.map { it.second }.toSet() }
    val fetching = remember { mutableStateMapOf<String, Float>() }    // book id -> download progress
    var onlyOffline by remember { mutableStateOf(false) }
    var askAll by remember { mutableStateOf(false) }
    // owner request, 2026-11-10: "audio book can be added by putting a audio file inside the book
    // folder whit the same name" - this does that for them: whatever file is picked here is renamed
    // to the book's own title (same stem the server matches sibling audio by) and uploaded into the
    // book's own folder, instead of making the owner get the filename exactly right by hand.
    val pickAudio = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { uri ->
        val b = audioFor; audioFor = null
        if (uri == null || b == null) return@rememberLauncherForActivityResult
        var pickedName = "audio.mp3"; var size = 0L
        ctx.contentResolver.query(uri, null, null, null, null)?.use { c ->
            if (c.moveToFirst()) {
                c.getColumnIndex(OpenableColumns.DISPLAY_NAME).takeIf { it >= 0 }?.let { pickedName = c.getString(it) }
                c.getColumnIndex(OpenableColumns.SIZE).takeIf { it >= 0 }?.let { size = c.getLong(it) }
            }
        }
        val finalName = "${b.title}.${pickedName.substringAfterLast('.', "mp3")}"
        scope.launch {
            runCatching { Repo.libraryUpload(ctx, id, "books", uri, finalName, size, b.folder) {} }
                .onSuccess { onChanged() }
                .onFailure { problem = it.message ?: "Could not add that audio file" }
        }
    }
    fun offline(i: LibItem) = OfflineBooks.isLocal(i.id) || i.id in have
    // On-device reading signals, shared by "If you liked this" and the duplicate keep suggestion.
    val places = remember(rev, stamp) { readingPlaces(state) }
    val history = places.first
    val progress = places.second
    val offlineSet = remember(dl, items) { items.filter { offline(it) }.map { it.id }.toSet() }
    // Sensible defaults each time the dialog opens: keep the most useful copy, merge the others.
    LaunchedEffect(dupOpen, dupGroups, history, offlineSet) {
        if (!dupOpen) return@LaunchedEffect
        val keeps = HashMap<String, String>()
        mergeSet.clear()
        deleteSet.clear()
        dupGroups.forEach { g ->
            val keep = BookDuplicates.suggestKeep(g, history, offlineSet)
            keeps[g.key] = keep.id
            g.items.filter { it.id != keep.id }.forEach { mergeSet += it.id }
        }
        keepByGroup = keeps
        confirmDup = false
    }
    fun download(b: LibItem) {
        if (b.id in fetching) return
        fetching[b.id] = 0f
        scope.launch {
            runCatching { OfflineBooks.download(ctx, id, b) { p -> fetching[b.id] = p } }
                .onFailure { problem = "${b.title}: ${it.message ?: "download failed"}" }
            fetching.remove(b.id); dl++
        }
    }
    // 2026-11-30 owner: "Get audiobook" now searches and grabs on the server; the phone just follows the job.
    fun getAudio(b: LibItem) {
        if (autoBusy) return
        if (OfflineBooks.isLocal(b.id)) {
            autoLine = BookAutoLine("This book is only on the phone")
            return
        }
        autoBusy = true
        scope.launch {
            runBookAutoJob(
                start = { Repo.booksAudioAuto(id, listOf(b.id)) },
                status = { j -> Repo.booksAudioAutoStatus(id, j) },
                onLine = { autoLine = it },
            )
            autoBusy = false
            onChanged()
        }
    }
    val open = { i: LibItem -> nav.navigate("read/${Uri.encode(id)}/books/${Uri.encode(i.id)}") }
    var onlyAudio by remember { mutableStateOf(false) }
    val hiddenLong = rememberHidden(id, "books")
    var showLong by remember { mutableStateOf(false) }
    if (showLong) LongStoreDialog(id, "books", { showLong = false }) { onChanged() }
    val visible = items.filter { (!onlyOffline || offline(it)) && (!onlyAudio || it.hasAudio) && it.id !in hiddenLong }.let { l ->
        when {
            bySeries -> l.sortedWith(compareBy<LibItem> { BookSeries.seriesOf(it.title, metaMap[it.id])?.lowercase() ?: "\uffff" }
                .thenBy { BookSeries.numberOf(it.title, metaMap[it.id]) ?: Float.MAX_VALUE }.thenBy { it.title.lowercase() })
            sort == "az" -> l.sortedBy { it.title.lowercase() }
            sort == "new" -> l.sortedByDescending { it.mtime }
            else -> l.sortedWith(compareByDescending<LibItem> { at(it) }.thenBy { it.title.lowercase() })
        }
    }
    // Owner: series tiles are inline in the same shelf, at the sort position of their first visible volume.
    // `shown` stays a plain LibItem list of the books outside bundles, for selection and bulk actions;
    // "Continue reading" uses it too, so bundled volumes never appear a second time on the shelf.
    val entries = remember(visible, metaMap, bundleList) { BookBundles.shelfEntries(visible, metaMap, bundleList) }
    val shown = remember(entries) { entries.mapNotNull { (it as? ShelfEntry.Book)?.item } }
    val recent = shown.filter { at(it) > 0 }.sortedByDescending { at(it) }.take(2)
    val P = ThemeState.palette
    Column(modifier, verticalArrangement = Arrangement.spacedBy(8.dp)) {
        // 2026-11-23 long storage: a book read to the end (98 %) asks once - long storage, delete, always, not now
        FinishedPrompt(id, "books", items.filter { (progress[it.id] ?: 0f) >= 0.98f }.map { it.id to it.title }) { onChanged() }
        autoLine?.let { line ->
            Text(line.text, color = if (line.good) P.good else P.mute, fontSize = 12.sp, modifier = Modifier.padding(horizontal = 4.dp))
        }
        // Owner: the List/Grid switch used to sit on its own row between the search chips and the books, pushing
        // the shelf down. It now lives inside the same sideways-scrolling chip row - no extra row, no wasted height.
        Row(Modifier.fillMaxWidth().sideScroll(), horizontalArrangement = Arrangement.spacedBy(6.dp),
            verticalAlignment = Alignment.CenterVertically) {
            TextButton(onClick = { grid = !grid; prefs.edit().putBoolean("grid", grid).apply() }) {
                Text(if (grid) "List" else "Grid", maxLines = 1, softWrap = false)
            }
            listOf("recent" to "Recent", "az" to "A–Z", "new" to "Newest").forEach { (k, label) ->
                FilterChip(sort == k, { sort = k; prefs.edit().putString("sort", k).apply() }, label = { Text(label) })
            }
            FilterChip(onlyOffline, { onlyOffline = !onlyOffline }, label = { Text("On phone") })
            FilterChip(false, { showLong = true }, label = { Text("Long storage (${hiddenLong.size})") })
            // 2026-11-23 (owner: "the audiobooks are not appearing"): every book that has an audiobook, in one tap
            FilterChip(onlyAudio, { onlyAudio = !onlyAudio }, label = { Text("Audiobooks (${items.count { it.hasAudio }})") })
            FilterChip(byFolder, {
                byFolder = !byFolder; if (byFolder) bySeries = false
                prefs.edit().putBoolean("byFolder", byFolder).putBoolean("bySeries", bySeries).apply()
            }, label = { Text("Collections") })
            FilterChip(bySeries, {
                bySeries = !bySeries; if (bySeries) byFolder = false
                prefs.edit().putBoolean("bySeries", bySeries).putBoolean("byFolder", byFolder).apply()
            }, label = { Text("Series") })
            TextButton(onClick = { askAll = true }, enabled = fetching.isEmpty()) { Text("Download all", maxLines = 1, softWrap = false) }
            // 2026-11-30 (owner): a random book series with a book not finished yet (finished = read to 98 %+)
            TextButton(onClick = {
                val hit = RandomPick.pick(bundleList) { bu -> RandomPick.seriesHasUnread(bu.books) { (progress[it.id] ?: 0f) >= 0.98f } }
                if (hit == null) android.widget.Toast.makeText(ctx, RandomPick.NOTHING, android.widget.Toast.LENGTH_LONG).show()
                else nav.navigate("bookseries/${Uri.encode(id)}/${Uri.encode(hit.name)}")
            }) { IconText("🎲 Random") }
            TextButton(onClick = { nav.navigate("recommend/${Uri.encode(id)}/books") }) { Text("For you", maxLines = 1, softWrap = false) }
            TextButton(onClick = { dupOpen = true }) { Text("Duplicates", maxLines = 1, softWrap = false) }
            TextButton(onClick = { nav.navigate("mediaimport/${Uri.encode(id)}") }) { Text("Import list", maxLines = 1, softWrap = false) }
            TextButton(onClick = { if (selection.active) selection.clear() else selection.start() }) {
                Text(if (selection.active) "Cancel" else "Select", maxLines = 1, softWrap = false)
            }
        }
        if (selection.active) SelectionBar(selection, shown) {
            TextButton(onClick = {
                val selected = items.filter { selection.isSelected(it) }
                // Phone-only books have no server file to move; skip them just like the long-storage action does.
                moveTargets = selected.filter { !OfflineBooks.isLocal(it.id) }.map { it.id }
                moveFolder = ""
            }, enabled = selection.selected.isNotEmpty()) {
                Text("Move to collection…", maxLines = 1, softWrap = false)
            }
            TextButton(onClick = {
                // Local-only books have no server file to send away.
                val targets = items.filter { !OfflineBooks.isLocal(it.id) && selection.isSelected(it) }
                scope.launch {
                    var ok = 0
                    for (b in targets) runCatching { Repo.longstoreHide(id, "books", b.id, b.title, true) }.onSuccess { ok++ }
                    LongStore.refresh(id)
                    selection.clear()
                    onChanged()
                    problem = if (ok == targets.size) "Sent $ok book${if (ok == 1) "" else "s"} to long storage"
                              else "Sent $ok of ${targets.size} books to long storage"
                }
            }, enabled = selection.selected.isNotEmpty()) { IconText("📦 Send to long storage", maxLines = 1, softWrap = false) }
            TextButton(onClick = {
                assignTargets = items.filter { !OfflineBooks.isLocal(it.id) && selection.isSelected(it) }
                assignCreate = false
                assignInitial = assignTargets.firstOrNull()?.let { BookBundles.series(it, metaMap).orEmpty() }.orEmpty()
            }, enabled = selection.selected.isNotEmpty()) { Text("Move to series…", maxLines = 1, softWrap = false) }
            TextButton(onClick = {
                assignTargets = items.filter { !OfflineBooks.isLocal(it.id) && selection.isSelected(it) }
                assignCreate = true; assignInitial = ""
            }, enabled = selection.selected.isNotEmpty()) { Text("Create new series…", maxLines = 1, softWrap = false) }
            TextButton(onClick = {
                checkFocus = items.firstOrNull { selection.isSelected(it) }?.let { BookBundles.series(it, metaMap) }
            }, enabled = selection.selected.isNotEmpty()) { Text("Gather loose books into series…", maxLines = 1, softWrap = false) }
        }
        fun tap(b: LibItem) { if (selection.active) selection.toggle(b) else open(b) }
        fun press(b: LibItem) { if (!selection.active) menuFor = b }
        val header: @Composable () -> Unit = {
            if (recent.isNotEmpty()) {
                Text("CONTINUE READING", color = P.mute, fontSize = 12.sp, letterSpacing = 1.sp, modifier = Modifier.padding(bottom = 6.dp))
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                    recent.forEach { b ->
                        Row(Modifier.weight(1f).clip(RoundedCornerShape(14.dp)).background(P.surf.copy(alpha = .62f)).combinedClickable(
                            onClick = { tap(b) },
                            onLongClick = if (selection.active) null else { { press(b) } }).padding(8.dp),
                            horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            // "All" selects these too, so they need the same visible tick as the shelf tiles.
                            Box { BookCover(id, b, Modifier.width(72.dp), coverVersion)
                                if (selection.active) SelectionBadge(selection.isSelected(b), Modifier.align(Alignment.TopEnd)) }
                            Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(4.dp, Alignment.CenterVertically)) {
                                Text(b.title, maxLines = 3, overflow = TextOverflow.Ellipsis, fontSize = 13.sp, fontWeight = FontWeight.SemiBold)
                                Text("${(frac(b) * 100).toInt()}%", color = P.mute, fontSize = 11.sp)
                                Progress(frac(b))
                                // 2026-12-07 (picks 21, 32): how long is left at your pace, and when you will finish
                                ReadingPace.label("$id|${b.id}", frac(b))?.let { Text(it, color = P.acc, fontSize = 11.sp) }
                            }
                        }
                    }
                    if (recent.size == 1) Spacer(Modifier.weight(1f))
                }
                Spacer(Modifier.height(12.dp))
                Text("LIBRARY", color = P.mute, fontSize = 12.sp, letterSpacing = 1.sp, modifier = Modifier.padding(bottom = 6.dp))
            }
        }
        // "Collections" (owner request: group books of the same series in a folder) is free once
        // sorted this way - `LibItem.folder` already comes straight from the server's path-based scan.
        // Series tiles flow through the same groups as ordinary books, so the inline order is unchanged.
        fun groupOf(e: ShelfEntry): String = when (e) {
            is ShelfEntry.Book -> if (bySeries) BookSeries.seriesOf(e.item.title, metaMap[e.item.id]) ?: "" else e.item.folder
            is ShelfEntry.Series -> if (bySeries) e.bundle.name else e.bundle.books.first().folder
        }
        // 2026-12-01 (owner screenshot: "don't put one book series per line"): a series is already ONE tile
        // ("4 books"), so a group that holds just that tile gets no header of its own - all of them flow together in
        // one grid, in the chosen sort order (Newest stays newest first). Headers remain for real groups.
        val groups: List<Triple<String, List<ShelfEntry>, Boolean>> = if (byFolder || bySeries) {
            val byGroup = entries.groupBy { groupOf(it) }
            val lone = byGroup.filter { (_, l) -> l.size == 1 && l[0] is ShelfEntry.Series }.keys
            val tiles = entries.filter { it is ShelfEntry.Series && groupOf(it) in lone }
            val rest = byGroup.filterKeys { it !in lone }.toList()
                .sortedWith(compareBy({ it.first.isBlank() }, { it.first.lowercase() }))
                .filter { it.second.isNotEmpty() }
                .map { (k, l) -> Triple(k, l, true) }
            (if (tiles.isEmpty()) emptyList() else listOf(Triple("", tiles, false))) + rest
        } else listOf(Triple("", entries, false))
        val showGroupHeaders = byFolder || bySeries
        // Reading order on every tile: "#3", "#3.5", ... (saved sidecar first, filename fallback).
        fun label(b: LibItem): String {
            if (!bySeries) return b.title
            val n = BookSeries.label(BookSeries.numberOf(b.title, metaMap[b.id]))
            return if (n.isBlank()) b.title else "#$n ${b.title}"
        }
        val check: @Composable BoxScope.(LibItem) -> Unit = { b ->
            if (selection.active) SelectionBadge(selection.isSelected(b), Modifier.align(Alignment.TopEnd).padding(4.dp))
        }
        // A bundle tile is a plain clickable tile: no selection tick and no book long-press menu.
        val openSeries = { bundle: BookBundle -> nav.navigate("bookseries/${Uri.encode(id)}/${Uri.encode(bundle.name)}") }
        val gridSeries: @Composable (BookBundle) -> Unit = { bundle ->
            val nextBook = BookBundles.next(bundle, progress)
            Column(Modifier.clickable { openSeries(bundle) }.padding(2.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                Box {
                    BookCover(id, nextBook, Modifier.fillMaxWidth(), coverVersion)
                    Text("${bundle.count} books", color = Color.White, fontSize = 10.sp, fontWeight = FontWeight.SemiBold,
                        modifier = Modifier.align(Alignment.TopEnd).padding(4.dp).clip(RoundedCornerShape(6.dp))
                            .background(P.acc).padding(horizontal = 5.dp, vertical = 2.dp))
                    if (offline(nextBook)) OfflineBadge(Modifier.align(Alignment.TopStart))
                }
                Text(bundle.name, maxLines = 2, overflow = TextOverflow.Ellipsis, fontSize = 12.sp, fontWeight = FontWeight.Medium)
                Text(BookBundles.volumes(bundle, metaMap), color = P.mute, fontSize = 10.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
                val f = progress[nextBook.id] ?: 0f
                if (f > 0f) Progress(f)
            }
        }
        val listSeries: @Composable (BookBundle) -> Unit = { bundle ->
            val nextBook = BookBundles.next(bundle, progress)
            Row(Modifier.fillMaxWidth().clip(RoundedCornerShape(12.dp)).background(P.surf.copy(alpha = .62f))
                .clickable { openSeries(bundle) }.padding(8.dp),
                horizontalArrangement = Arrangement.spacedBy(12.dp), verticalAlignment = Alignment.CenterVertically) {
                Box {
                    BookCover(id, nextBook, Modifier.width(64.dp), coverVersion)
                    Text("${bundle.count} books", color = Color.White, fontSize = 9.sp, fontWeight = FontWeight.SemiBold,
                        modifier = Modifier.align(Alignment.TopEnd).padding(3.dp).clip(RoundedCornerShape(6.dp))
                            .background(P.acc).padding(horizontal = 4.dp, vertical = 2.dp))
                    if (offline(nextBook)) OfflineBadge(Modifier.align(Alignment.TopStart))
                }
                Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(3.dp)) {
                    Text(bundle.name, maxLines = 2, overflow = TextOverflow.Ellipsis, fontWeight = FontWeight.SemiBold)
                    Text("${bundle.count} books · ${BookBundles.volumes(bundle, metaMap)}", color = P.mute, fontSize = 12.sp,
                        maxLines = 1, overflow = TextOverflow.Ellipsis)
                    val f = progress[nextBook.id] ?: 0f
                    if (f > 0f) Progress(f)
                }
            }
        }
        if (entries.isEmpty()) Text("No match.", color = P.mute)
        else if (grid) LazyVerticalGrid(GridCells.Adaptive(104.dp), Modifier.weight(1f, fill = true), state = rememberNavGridState("books:grid:$id"), horizontalArrangement = Arrangement.spacedBy(10.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp), contentPadding = PaddingValues(bottom = 16.dp)) {
            if (recent.isNotEmpty()) item(span = { androidx.compose.foundation.lazy.grid.GridItemSpan(maxLineSpan) }) { Column { header() } }
            groups.forEach { (folder, list, head) ->
                if (showGroupHeaders && head) item(span = { androidx.compose.foundation.lazy.grid.GridItemSpan(maxLineSpan) }) {
                    Text((if (bySeries) folder.ifBlank { "NO SERIES" } else folder.ifBlank { "UNCATEGORIZED" }).uppercase(),
                        color = P.mute, fontSize = 12.sp, letterSpacing = 1.sp,
                        modifier = Modifier.padding(top = 8.dp, bottom = 4.dp))
                }
                itemsSafe(list, key = { BookBundles.tileKey(it) }) { entry ->
                    when (entry) {
                        is ShelfEntry.Book -> {
                            val b = entry.item
                            Column(Modifier.combinedClickable(onClick = { tap(b) }, onLongClick = { press(b) }), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                                Box { BookCover(id, b, Modifier.fillMaxWidth(), coverVersion); check(b); if (offline(b)) OfflineBadge(Modifier.align(Alignment.TopEnd)) }
                                Text(label(b), maxLines = 2, overflow = TextOverflow.Ellipsis, fontSize = 12.sp, fontWeight = FontWeight.Medium)
                                // the format / 🎧 / on-phone line always shows (2.86: a started book hid its 🎧 behind the progress bar)
                                Text(b.ext.uppercase() + (if (b.hasAudio) " · 🎧" else "") + if (offline(b)) (if (b.id in cached) " · ON PHONE" else " · KEPT") else "", color = P.mute, fontSize = 10.sp)
                                if (b.id in fetching) Progress(fetching[b.id] ?: 0f)
                                else if (frac(b) > 0f) {
                                    Progress(frac(b))
                                    ReadingPace.minutesLeft("$id|${b.id}", frac(b))?.let { Text(ReadingPace.duration(it) + " left", color = P.acc, fontSize = 10.sp) }   // pick 21
                                }
                            }
                        }
                        is ShelfEntry.Series -> gridSeries(entry.bundle)
                    }
                }
            }
        } else LazyColumn(Modifier.weight(1f, fill = true), state = rememberNavListState("books:list:$id"), verticalArrangement = Arrangement.spacedBy(8.dp), contentPadding = PaddingValues(bottom = 16.dp)) {
            if (recent.isNotEmpty()) item { Column { header() } }
            groups.forEach { (folder, list, head) ->
                if (showGroupHeaders && head) item {
                    Text((if (bySeries) folder.ifBlank { "NO SERIES" } else folder.ifBlank { "UNCATEGORIZED" }).uppercase(),
                        color = P.mute, fontSize = 12.sp, letterSpacing = 1.sp,
                        modifier = Modifier.padding(top = 8.dp, bottom = 4.dp))
                }
                itemsSafe(list, key = { BookBundles.tileKey(it) }) { entry ->
                    when (entry) {
                        is ShelfEntry.Book -> {
                            val b = entry.item
                            Row(Modifier.fillMaxWidth().clip(RoundedCornerShape(12.dp)).background(P.surf.copy(alpha = .62f)).combinedClickable(onClick = { tap(b) }, onLongClick = { press(b) }).padding(8.dp),
                                horizontalArrangement = Arrangement.spacedBy(12.dp), verticalAlignment = Alignment.CenterVertically) {
                                Box { BookCover(id, b, Modifier.width(64.dp), coverVersion); check(b); if (offline(b)) OfflineBadge(Modifier.align(Alignment.TopEnd)) }
                                Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(3.dp)) {
                                    Text(label(b), maxLines = 2, overflow = TextOverflow.Ellipsis, fontWeight = FontWeight.SemiBold)
                                    Text(listOf(b.folder.takeIf { it.isNotBlank() }, b.ext.uppercase(), size(b.size), if (b.hasAudio) "🎧 audio" else null, if (offline(b)) (if (b.id in cached) "on phone" else "kept on phone") else null).filterNotNull().joinToString(" · "), color = P.mute, fontSize = 12.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
                                    if (b.id in fetching) Progress(fetching[b.id] ?: 0f)
                                    else if (frac(b) > 0f) Progress(frac(b))
                                }
                            }
                        }
                        is ShelfEntry.Series -> listSeries(entry.bundle)
                    }
                }
            }
        }
    }
    menuFor?.let { b ->
        when (action) {
            "rename" -> AlertDialog(onDismissRequest = { action = ""; menuFor = null }, title = { Text("Rename") },
                text = { OutlinedTextField(newName, { newName = it }, singleLine = true, modifier = Modifier.fillMaxWidth()) },
                confirmButton = { TextButton(onClick = {
                    val name = newName.trim()
                    action = ""; menuFor = null
                    if (name.isNotEmpty() && name != b.title) scope.launch {
                        runCatching {
                            val r = Repo.libraryRename(id, "books", b.id, name)
                            val nid = r?.optString("id").orEmpty()
                            if (nid.isNotEmpty()) {  // the place and bookmarks follow the new name
                                state.load()
                                for (k in listOf("pos", "marks")) state.root.getJSONObject(k).let { o -> o.opt(b.id)?.let { v -> o.put(nid, v); o.remove(b.id) } }
                                state.save()
                            }
                            onChanged()
                        }.onFailure { problem = it.message ?: "Could not rename" }
                    }
                }) { Text("Rename") } },
                dismissButton = { TextButton(onClick = { action = ""; menuFor = null }) { Text("Cancel") } })
            "delete" -> AlertDialog(onDismissRequest = { action = ""; menuFor = null }, title = { Text("Delete this book?") },
                text = { Text("\"${b.title}\" is moved to the .trash folder on the PC, not erased.") },
                confirmButton = { TextButton(onClick = {
                    action = ""; menuFor = null
                    scope.launch {
                        runCatching {
                            Repo.libraryDelete(id, "books", b.id)
                            state.load(); state.root.getJSONObject("pos").remove(b.id); state.root.getJSONObject("marks").remove(b.id); state.save()
                            onChanged()
                        }.onFailure { problem = it.message ?: "Could not delete" }
                    }
                }) { Text("Delete", color = Bad) } },
                dismissButton = { TextButton(onClick = { action = ""; menuFor = null }) { Text("Cancel") } })
            else -> AlertDialog(onDismissRequest = { menuFor = null }, title = { Text(b.title, maxLines = 2) },
                text = {
                    // Owner 2026-11-26: the menu grew past the screen (audio, offline, metadata, bundle, delete…).
                    // Cap the list and make it scrollable so the last action, Delete, is always reachable.
                    Column(Modifier.fillMaxWidth().heightIn(max = 420.dp).verticalScroll(rememberScrollState())) {
                        TextButton(onClick = { menuFor = null; open(b) }) { Text("Open") }
                        RateButtons(id, "book", b.id, b.title)   // 2026-11-30: like / dislike this book
                        TextButton(onClick = {
                            menuFor = null
                            scope.launch {
                                problem = runCatching { Repo.longstoreHide(id, "books", b.id, b.title, true); "Sent to long storage (chip “Long storage” brings it back)" }
                                    .getOrElse { friendlyError(it) }
                                LongStore.refresh(id); onChanged()
                            }
                        }) { IconText("📦 Send to long storage") }
                        // 2026-11-30 owner: one tap gets the audiobook; the server chooses the release.
                        TextButton(enabled = !autoBusy && !OfflineBooks.isLocal(b.id), onClick = {
                            menuFor = null
                            getAudio(b)
                        }) { IconText("🎧 Get the audiobook") }
                        // The old search is kept only as a fallback when the automatic pick is wrong.
                        TextButton(onClick = {
                            menuFor = null
                            BookSearchAsk.start(BookSearchAsk.termFor(b.title), bookId = b.id, bookTitle = b.title)
                            nav.navigate("search/${Uri.encode(id)}/books")
                        }) { IconText("🔎 Choose the e-book / audiobook myself…") }
                        TextButton(onClick = {
                            menuFor = null
                            BookSearchAsk.start(BookSearchAsk.termFor(b.title), "audio", b.id, b.title)
                            nav.navigate("search/${Uri.encode(id)}/books")
                        }) { IconText("🎧 Choose an audiobook myself…") }
                        // 2026-11-26 (owner): this was only reachable deep inside the reader's Look/Aa dialog.
                        // Open that same dialog from the long-press menu; generation and the optional AI
                        // reading plan stay in one place instead of being duplicated here.
                        if (!OfflineBooks.isLocal(b.id) && Repo.profileSession[id] == null) TextButton(onClick = {
                            menuFor = null
                            nav.navigate("read/${Uri.encode(id)}/books/${Uri.encode(b.id)}?dialog=voices")
                        }) { IconText("🎙 Create offline AI-read audiobook…") }
                        if (b.hasAudio && b.audioVariants.size > 1) b.audioVariants.forEach { (k, l, sz) ->
                            TextButton(onClick = { menuFor = null; ReadAloud.startAudio(ctx, id, b.id, b.title, sz, k) }) { IconText("🎧 Play $l") }
                        } else if (b.hasAudio) TextButton(onClick = { menuFor = null; ReadAloud.startAudio(ctx, id, b.id, b.title, b.audioSize) }) { IconText("🎧 Play audiobook") }
                        if (b.hasAudio && !OfflineBooks.isLocal(b.id) && Features.has(id, "align")) TextButton(onClick = {
                            menuFor = null
                            scope.launch {
                                problem = runCatching {
                                    val st = Features.probe(id, "align") { Repo.alignmentStatus(id, b.id) } ?: return@runCatching "This server can't match audiobooks to the text yet"
                                    when {
                                        st.optBoolean("has_alignment") && st.optString("state") == "done" -> "Follow along is ready: play the audiobook and the page follows (⟲ in the reader plays from the page on screen)"
                                        st.optString("state") in setOf("queued", "running") -> "Matching the audiobook to the text: ${(st.optDouble("progress", 0.0) * 100).toInt()}% (runs on the server)"
                                        else -> { Repo.alignmentStart(id, b.id, true); "Started matching the audiobook to the text on the server; it can take a while. The page follows once it's done." }
                                    }
                                }.getOrElse { friendlyError(it) }
                            }
                        }) { Text("Follow along (match audio to text)") }
                        if (b.hasAudio && !OfflineBooks.isLocal(b.id)) {
                            val kept = OfflineMedia.entry(ctx, id, "audiobook", b.id)
                            if (kept == null) TextButton(onClick = {
                                menuFor = null
                                problem = OfflineMedia.keep(ctx, id, "audiobook", b, b.audioSize) ?: "The audiobook downloads on Wi-Fi (Read › More › Kept on this phone)"
                            }) { Text("Keep audiobook on phone") }
                            else TextButton(onClick = { menuFor = null; OfflineMedia.remove(ctx, kept.key) }) { Text("Remove audiobook from phone") }
                        }
                        if (!OfflineBooks.isLocal(b.id)) TextButton(onClick = { menuFor = null; audioFor = b; pickAudio.launch(arrayOf("audio/*")) }) {
                            Text(if (b.hasAudio) "Replace audio file…" else "Add audio file…")
                        }
                        if (OfflineBooks.isLocal(b.id)) TextButton(onClick = { menuFor = null; OfflineBooks.remove(ctx, id, b.id); dl++; onChanged() }) { Text("Remove from phone", color = Bad) }
                        else if (b.id in have) {
                            if (b.id in cached) TextButton(onClick = { menuFor = null; OfflineBooks.pin(ctx, id, b.id, true); dl++ }) { Text("Keep offline (never remove automatically)") }
                            else if (BookAutoCache.limit(ctx) > 0) TextButton(onClick = { menuFor = null; OfflineBooks.pin(ctx, id, b.id, false); BookAutoCache.trim(ctx); dl++ }) { Text("Stop keeping offline (recent books only)") }
                            TextButton(onClick = { menuFor = null; OfflineBooks.remove(ctx, id, b.id); BookAutoCache.forget(ctx, id, b.id); dl++ }) { Text("Remove download") }
                        }
                        else TextButton(onClick = { menuFor = null; download(b) }) { Text("Download for offline reading") }
                        if (!OfflineBooks.isLocal(b.id)) TextButton(onClick = { newName = b.title; action = "rename" }) { Text("Rename") }
                        if (!OfflineBooks.isLocal(b.id)) TextButton(onClick = { menuFor = null; moveTargets = listOf(b.id); moveFolder = b.folder }) { Text("Move to collection…") }
                        if (!OfflineBooks.isLocal(b.id)) TextButton(onClick = {
                            assignTargets = listOf(b); assignCreate = false
                            assignInitial = BookBundles.series(b, metaMap).orEmpty(); menuFor = null
                        }) { Text("Move to series…") }
                        if (!OfflineBooks.isLocal(b.id)) TextButton(onClick = {
                            assignTargets = listOf(b); assignCreate = true; assignInitial = ""; menuFor = null
                        }) { Text("Create new series…") }
                        TextButton(onClick = {
                            checkFocus = BookBundles.series(b, metaMap); menuFor = null
                        }) { Text("Gather loose books into this series…") }
                        if (!OfflineBooks.isLocal(b.id) && !coverBusy) TextButton(onClick = {
                            menuFor = null
                            scope.launch {
                                coverBusy = true
                                val reply = runCatching {
                                    Repo.callAny(id, "POST", "/v1/library/books/${Uri.encode(b.id)}/cover-fetch", JSONObject())
                                }.getOrNull() as? JSONObject
                                CoverCache.invalidate(ctx, id, b.id)
                                coverVersion++
                                problem = when {
                                    reply == null -> "Could not reach the server for a cover"
                                    reply.optBoolean("ok") -> "Cover fetched (${reply.optInt("bytes")} bytes)"
                                    else -> "No cover found online for this book"
                                }
                                coverBusy = false
                            }
                        }) { Text("Fetch cover") }
                        TextButton(onClick = { likedFor = b; menuFor = null }) { Text("If you liked this…") }
                        if (!OfflineBooks.isLocal(b.id)) TextButton(onClick = {
                            val md = metaMap[b.id]
                            editTitle = md?.title?.takeIf { it.isNotBlank() } ?: b.title
                            editAuthor = md?.author?.takeIf { it.isNotBlank() }
                                ?: b.folder.split('/').map { it.trim() }.firstOrNull { it.isNotBlank() }.orEmpty()
                            editSeries = BookSeries.seriesOf(b.title, md).orEmpty()
                            editNumber = BookSeries.label(BookSeries.numberOf(b.title, md))
                            editFor = b; menuFor = null
                        }) { Text("Edit metadata…") }
                        val series = BookSeries.seriesOf(b.title, metaMap[b.id])
                        if (series != null && !OfflineBooks.isLocal(b.id)) TextButton(onClick = { menuFor = null; bundleFor = b }) { Text("Bundle series…") }
                        if (at(b) > 0) TextButton(onClick = {
                            val x = b; menuFor = null
                            scope.launch { state.load(); state.root.getJSONObject("pos").remove(x.id); state.root.getJSONObject("marks").remove(x.id); state.save(); stamp++ }
                        }) { Text("Mark as unread") }
                        if (!OfflineBooks.isLocal(b.id)) TextButton(onClick = { action = "delete" }) { Text("Delete…", color = Bad) }
                    }
                }, confirmButton = {}, dismissButton = { TextButton(onClick = { menuFor = null }) { Text("Close") } })
        }
    }
    if (moveTargets.isNotEmpty()) {
        val existing = remember(items) { items.map { it.folder }.filter { it.isNotBlank() }.distinct().sorted() }
        AlertDialog(
            onDismissRequest = { moveTargets = emptyList() },
            title = { Text(if (moveTargets.size == 1) "Move to a collection" else "Move ${moveTargets.size} books to a collection") },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    OutlinedTextField(moveFolder, { moveFolder = it }, singleLine = true,
                        label = { Text("Collection name (empty = no collection)") }, modifier = Modifier.fillMaxWidth())
                    if (existing.isNotEmpty()) {
                        @OptIn(androidx.compose.foundation.layout.ExperimentalLayoutApi::class)
                        androidx.compose.foundation.layout.FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                            existing.forEach { f -> FilterChip(moveFolder == f, { moveFolder = f }, label = { Text(f) }) }
                        }
                    }
                }
            },
            confirmButton = { TextButton(onClick = {
                val ids = moveTargets; val folder = moveFolder.trim()
                moveTargets = emptyList()
                scope.launch {
                    var ok = 0
                    for (iid in ids) runCatching { Repo.libraryMove(id, "books", iid, folder) }.onSuccess { ok++ }
                    selection.clear()
                    onChanged()
                    if (ok < ids.size) problem = "Moved $ok of ${ids.size} books"
                }
            }) { Text("Move") } },
            dismissButton = { TextButton(onClick = { moveTargets = emptyList() }) { Text("Cancel") } },
        )
    }
    bundleFor?.let { b ->
        val series = BookSeries.seriesOf(b.title, metaMap[b.id]).orEmpty()
        val members = items.filter { BookSeries.seriesOf(it.title, metaMap[it.id]) == series && !OfflineBooks.isLocal(it.id) }
        AlertDialog(onDismissRequest = { bundleFor = null }, title = { Text("Bundle “$series”?") },
            text = { Text("Move ${members.size} books of this series into one folder named “$series”. Books kept only on this phone are left alone.") },
            confirmButton = { TextButton(onClick = {
                val targets = members
                bundleFor = null
                scope.launch {
                    var ok = 0
                    for (m in targets) runCatching { Repo.libraryMove(id, "books", m.id, series) }.onSuccess { ok++ }
                    onChanged()
                    problem = if (ok == targets.size) "Bundled $ok books" else "Bundled $ok of ${targets.size} books"
                }
            }) { Text("Bundle") } },
            dismissButton = { TextButton(onClick = { bundleFor = null }) { Text("Cancel") } })
    }
    if (askAll) {
        val todo = items.filter { !offline(it) }
        AlertDialog(onDismissRequest = { askAll = false }, title = { Text("Download all books?") },
            text = { Text(if (todo.isEmpty()) "Every book is already on this phone." else "${todo.size} books, ${size(todo.sumOf { it.size })}, will be saved on this phone for reading with no connection (one after another).") },
            confirmButton = { TextButton(enabled = todo.isNotEmpty(), onClick = {
                askAll = false
                scope.launch {
                    for (b in todo) {
                        fetching[b.id] = 0f
                        val ok = runCatching { OfflineBooks.download(ctx, id, b) { p -> fetching[b.id] = p } }.onFailure { problem = "${b.title}: ${it.message ?: "download failed"}" }.isSuccess
                        fetching.remove(b.id); dl++
                        if (!ok) break
                    }
                }
            }) { Text("Download") } },
            dismissButton = { TextButton(onClick = { askAll = false }) { Text("Cancel") } })
    }
    likedFor?.let { seed ->
        val recs = BookRecommend.suggest(seed, shown, metaMap, history, progress)
        AlertDialog(onDismissRequest = { likedFor = null }, title = { Text("If you liked “${seed.title}”", maxLines = 2) },
            text = {
                Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text("Based on this device's shelf and reading history · no internet lookup", fontSize = 11.sp, color = P.mute)
                    if (recs.isEmpty()) Text("Nothing similar on this shelf yet.", fontSize = 13.sp, color = P.mute)
                    recs.forEach { (b, why) ->
                        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
                            BookCover(id, b, Modifier.width(34.dp), coverVersion)
                            Column(Modifier.weight(1f)) {
                                Text(b.title, fontSize = 13.sp, maxLines = 2, overflow = TextOverflow.Ellipsis)
                                Text(why, fontSize = 11.sp, color = P.mute)
                            }
                            TextButton(onClick = { likedFor = null; open(b) }) { Text("Open", maxLines = 1) }
                            TextButton(onClick = { likedFor = b }) { Text("Like too", maxLines = 1) }
                        }
                    }
                }
            },
            confirmButton = {}, dismissButton = { TextButton(onClick = { likedFor = null }) { Text("Close") } })
    }
    editFor?.let { b ->
        AlertDialog(onDismissRequest = { editFor = null }, title = { Text("Edit metadata") },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text("${b.title} · ${b.folder}", fontSize = 11.sp, color = P.mute, maxLines = 2, overflow = TextOverflow.Ellipsis)
                    OutlinedTextField(editTitle, { editTitle = it }, singleLine = true, label = { Text("Title") }, modifier = Modifier.fillMaxWidth())
                    OutlinedTextField(editAuthor, { editAuthor = it }, singleLine = true, label = { Text("Author") }, modifier = Modifier.fillMaxWidth())
                    OutlinedTextField(editSeries, { editSeries = it }, singleLine = true, label = { Text("Series") }, modifier = Modifier.fillMaxWidth())
                    OutlinedTextField(editNumber, { v -> editNumber = v.filter { it.isDigit() || it == '.' } }, singleLine = true,
                        label = { Text("Number (3, 3.5)") }, modifier = Modifier.fillMaxWidth())
                    Text("Saved in the server's metadata sidecar; the filename is unchanged.", fontSize = 11.sp, color = P.mute)
                }
            },
            confirmButton = { TextButton(onClick = {
                val t = editTitle.trim(); val a = editAuthor.trim(); val s = editSeries.trim()
                val n = editNumber.toFloatOrNull() ?: 0f
                editFor = null
                scope.launch {
                    val body = JSONObject().put("title", t).put("author", a).put("series", s).put("number", n)
                    runCatching { Repo.booksMetaSave(id, b.id, body) }
                        .onSuccess {
                            metaMap = metaMap + (b.id to BookMetaView(t, a, s, n))
                            problem = "Metadata saved"
                            // Pick up edits made from another device too; keep the local value if this fails.
                            metaMap = runCatching { Repo.booksMetaAll(id) }.getOrNull()?.let { parseBookMeta(it) } ?: metaMap
                        }
                        .onFailure { problem = it.message ?: "Could not save metadata" }
                }
            }) { Text("Save") } },
            dismissButton = { TextButton(onClick = { editFor = null }) { Text("Cancel") } })
    }
    if (dupOpen) {
        // merge = (victim, kept): progress is copied before the victim is deleted. plain = delete only.
        val plan = dupPlan(dupGroups, keepByGroup, mergeSet, deleteSet)
        val count = plan.first.size + plan.second.size
        AlertDialog(onDismissRequest = { dupOpen = false; confirmDup = false }, title = { Text("Find duplicates") },
            text = {
                Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text("Grouped by title/author only — not a content hash; check before deleting.", fontSize = 11.sp, color = P.mute)
                    if (dupGroups.isEmpty()) Text("No likely duplicates on this shelf.", fontSize = 13.sp, color = P.mute)
                    dupGroups.forEach { g ->
                        val keepId = keepByGroup[g.key] ?: g.items.first().id
                        Text("${g.items.size} copies · ${g.key.substringBefore('|')}", fontSize = 12.sp, fontWeight = FontWeight.SemiBold)
                        g.items.forEach { v ->
                            val keep = v.id == keepId
                            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                                RadioButton(keep, { if (!keep) keepByGroup = keepByGroup + (g.key to v.id) })
                                Column(Modifier.weight(1f)) {
                                    Text("${v.title} · ${v.ext.uppercase()}", fontSize = 12.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
                                    Text("${v.folder.ifBlank { "Root" }} · ${size(v.size)}", fontSize = 10.sp, color = P.mute, maxLines = 1, overflow = TextOverflow.Ellipsis)
                                }
                                if (!keep) {
                                    Column(horizontalAlignment = Alignment.CenterHorizontally) {
                                        Checkbox(v.id in mergeSet, { on -> if (on) { if (v.id !in mergeSet) mergeSet += v.id } else mergeSet.remove(v.id) })
                                        Text("Merge progress here", fontSize = 9.sp, color = P.mute)
                                    }
                                    Column(horizontalAlignment = Alignment.CenterHorizontally) {
                                        Checkbox(v.id in deleteSet, { on -> if (on) { if (v.id !in deleteSet) deleteSet += v.id } else deleteSet.remove(v.id) })
                                        Text("Delete", fontSize = 9.sp, color = P.mute)
                                    }
                                }
                            }
                        }
                    }
                    if (count > 0) Text("$count cop${if (count == 1) "y" else "ies"} will be moved to trash.", fontSize = 12.sp, color = Bad)
                }
            },
            confirmButton = { TextButton(enabled = count > 0, onClick = { confirmDup = true }) { Text("Merge & clean") } },
            dismissButton = { TextButton(onClick = { dupOpen = false; confirmDup = false }) { Text("Cancel") } })
        if (confirmDup) AlertDialog(onDismissRequest = { confirmDup = false },
            title = { Text("Move $count copies to trash?") },
            text = { Text("The kept copies stay where they are; saved progress is copied over only when it is newer. Files go to the .trash folder on the PC, not erased.") },
            confirmButton = { TextButton(onClick = {
                confirmDup = false; dupOpen = false
                val (merge, plain) = plan
                scope.launch {
                    var ok = 0; var err: String? = null
                    runCatching {
                        state.load()   // fresh, so a place saved in the reader is not overwritten
                        val pos = state.root.getJSONObject("pos")
                        val marks = state.root.getJSONObject("marks")
                        merge.forEach { (victim, kept) ->
                            pos.optJSONObject(victim.id)?.let { vp ->
                                val old = pos.optJSONObject(kept.id)
                                if (old == null || vp.optLong("at") > old.optLong("at")) pos.put(kept.id, vp)
                            }
                            val vm = marks.optJSONArray(victim.id)
                            if (vm != null) {
                                val newest = (0 until vm.length()).map { vm.optJSONObject(it)?.optLong("at") ?: 0L }.maxOrNull() ?: 0L
                                val km = marks.optJSONArray(kept.id)
                                val keptAt = if (km == null) -1L else (0 until km.length()).map { km.optJSONObject(it)?.optLong("at") ?: 0L }.maxOrNull() ?: 0L
                                if (newest > keptAt) marks.put(kept.id, vm)
                            }
                        }
                        (merge.map { it.first } + plain).forEach { v ->
                            Repo.libraryDelete(id, "books", v.id)
                            pos.remove(v.id); marks.remove(v.id); ok++
                        }
                    }.onFailure { err = it.message ?: "Could not merge and clean the duplicates" }
                    runCatching { state.save() }.onFailure { err = err ?: (it.message ?: "Could not save reading progress") }
                    onChanged(); stamp++
                    problem = err ?: "Merged and moved $ok cop${if (ok == 1) "y" else "ies"} to trash"
                }
            }) { Text("Confirm", color = Bad) } },
            dismissButton = { TextButton(onClick = { confirmDup = false }) { Text("Back") } })
    }
    if (assignTargets.isNotEmpty()) SeriesAssignDialog(id, items, metaMap, assignTargets, assignInitial, assignCreate,
        onDone = { ok ->
            val n = assignTargets.size
            assignTargets = emptyList()
            onChanged(); stamp++
            problem = "Saved the series for $ok of $n book${if (n == 1) "" else "s"}"
        }, onDismiss = { assignTargets = emptyList() })
    if (checkFocus != null) SeriesCheckDialog(id, items, metaMap, checkFocus,
        onDone = { ok ->
            checkFocus = null
            onChanged(); stamp++
            problem = if (ok == 0) "No books needed joining" else "Joined $ok book${if (ok == 1) "" else "s"} into their series"
        }, onDismiss = { checkFocus = null })
    problem?.let { AlertDialog(onDismissRequest = { problem = null }, confirmButton = { TextButton(onClick = { problem = null }) { Text("OK") } }, text = { Text(it) }) }
}


/** Find books from the free public-domain sites (Gutenberg, Standard Ebooks, Internet Archive) or the owner's own mirror,
 *  and add one with one tap. Both live on the Library > Books page beside the Easy Librarian downloader. */
@Composable
fun FindBooksDialog(id: String, onAdded: () -> Unit, dismiss: () -> Unit) {
    val scope = rememberCoroutineScope()
    var q by remember { mutableStateOf("") }
    var searched by remember { mutableStateOf("") }
    // 2026-12-17: Anna's Archive went offline - free / public-domain sources are the default now
    var source by remember { mutableStateOf("free") }
    var rows by remember { mutableStateOf<List<org.json.JSONObject>>(emptyList()) }
    var annas by remember { mutableStateOf<List<org.json.JSONObject>>(emptyList()) }
    var status by remember { mutableStateOf<String?>(null) }
    val added = remember { mutableStateListOf<String>() }
    val grabbed = remember { mutableStateListOf<String>() }
    var showSites by remember { mutableStateOf(false) }
    fun cardsOf(o: org.json.JSONObject?): List<org.json.JSONObject> {
        val a = o?.optJSONArray("cards") ?: return emptyList()
        return (0 until a.length()).mapNotNull { a.optJSONObject(it) }
    }
    fun search() {
        val term = q.trim()
        if (term.length < 2) return
        searched = term
        status = "Searching…"
        scope.launch {
            if (source == "annas") {
                runCatching { Repo.booksFind(id, term) }
                    .onSuccess { rows2 -> annas = cardsOf(rows2); status = if (annas.isEmpty()) "Nothing found on the mirror." else null }
                    .onFailure { status = it.message ?: "Could not search the mirror" }
            } else {
                runCatching { Repo.booksOpenSearch(id, term) }
                    .onSuccess { rows2 -> rows = rows2; status = if (rows2.isEmpty()) "Nothing found." else null }
                    .onFailure { status = it.message ?: "Could not search" }
            }
        }
    }
    AlertDialog(onDismissRequest = dismiss, title = { Text("Find books") }, text = {
        Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                FilterChip(source == "free", { source = "free" }, label = { Text("Free books") })
                FilterChip(source == "annas", { source = "annas" }, label = { Text("My mirror") })
            }
            OutlinedTextField(q, { q = it }, singleLine = true, placeholder = { Text("Title or author") }, modifier = Modifier.fillMaxWidth(),
                keyboardOptions = androidx.compose.foundation.text.KeyboardOptions(imeAction = androidx.compose.ui.text.input.ImeAction.Search),
                keyboardActions = androidx.compose.foundation.text.KeyboardActions(onSearch = { search() }))
            Text(if (source == "annas")
                "Search the mirror the owner set up. Grab downloads the book on the server, checks it for viruses and files it in your library."
            else "Free books from Project Gutenberg, Standard Ebooks and the Internet Archive (public domain; lending-only books are left out). Each one is virus-checked and added to your books.",
                fontSize = 11.sp, color = ThemeState.palette.mute)
            status?.let { Text(it, fontSize = 13.sp) }
            Column(Modifier.heightIn(max = 340.dp).verticalScroll(rememberScrollState())) {
                if (source == "annas") annas.forEachIndexed { i, c ->
                    val md5 = c.optString("md5")
                    val done = md5.isNotBlank() && md5 in grabbed
                    Row(Modifier.fillMaxWidth().padding(vertical = 4.dp), verticalAlignment = Alignment.CenterVertically) {
                        Column(Modifier.weight(1f)) {
                            Text(c.optString("title"), fontSize = 14.sp, maxLines = 2, overflow = TextOverflow.Ellipsis)
                            Text(listOf(c.optString("sub"), c.optString("detail")).filter { it.isNotBlank() }.joinToString(" · "),
                                fontSize = 11.sp, color = ThemeState.palette.mute, maxLines = 2, overflow = TextOverflow.Ellipsis)
                        }
                        TextButton(enabled = !done, onClick = {
                            status = "Grabbing “${c.optString("title")}”…"
                            scope.launch {
                                runCatching { Repo.booksFindGrab(id, searched, i) }
                                    .onSuccess { if (md5.isNotBlank()) grabbed += md5; status = "Added to your books."; onAdded() }
                                    .onFailure { status = it.message ?: "Could not grab it" }
                            }
                        }) { Text(if (done) "Added" else "Grab") }
                    }
                } else rows.forEach { b ->
                    val key = b.optString("source") + b.optString("id")
                    val done = key in added
                    Row(Modifier.fillMaxWidth().padding(vertical = 4.dp), verticalAlignment = Alignment.CenterVertically) {
                        Column(Modifier.weight(1f)) {
                            Text(b.optString("title"), fontSize = 14.sp, maxLines = 2, overflow = TextOverflow.Ellipsis)
                            Text(b.optString("author") + " · " + b.optString("site").ifEmpty { if (b.optString("source") == "gutenberg") "Gutenberg" else "Standard Ebooks" }, fontSize = 11.sp, color = ThemeState.palette.mute)
                        }
                        TextButton(enabled = !done, onClick = {
                            status = "Adding “${b.optString("title")}”…"
                            scope.launch {
                                runCatching { Repo.booksOpenGet(id, b) }
                                    .onSuccess { added += key; status = "Added."; onAdded() }
                                    .onFailure { status = it.message ?: "Could not add it" }
                            }
                        }) { Text(if (done) "Added" else "Add") }
                    }
                }
            }
        }
    }, confirmButton = { TextButton(onClick = { search() }) { Text("Search") } },
        dismissButton = { Row {
            TextButton(onClick = { showSites = true }) { Text("My sites") }
            TextButton(onClick = dismiss) { Text("Close") }
        } })
    if (showSites) BookSitesDialog(id) { showSites = false }
}

/** The owner's own book sites: a search address with {q}, plus optional patterns (see the web "My sites"). */
@Composable
fun BookSitesDialog(id: String, dismiss: () -> Unit) {
    val confirm = rememberConfirm()   // 2026-12-22 (QoL 9)
    val scope = rememberCoroutineScope()
    var sites by remember { mutableStateOf<List<org.json.JSONObject>>(emptyList()) }
    var name by remember { mutableStateOf("") }
    var url by remember { mutableStateOf("") }
    var result by remember { mutableStateOf("") }
    var download by remember { mutableStateOf("") }
    var hosts by remember { mutableStateOf("") }
    var msg by remember { mutableStateOf<String?>(null) }
    fun reload() { scope.launch { runCatching { Repo.bookSites(id) }.onSuccess { sites = it }.onFailure { msg = it.message } } }
    LaunchedEffect(Unit) { reload() }
    AlertDialog(onDismissRequest = dismiss, title = { Text("My book sites") }, text = {
        Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(4.dp)) {
            if (sites.isEmpty()) Text("No sites yet.", fontSize = 13.sp)
            sites.forEach { s ->
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text(s.optString("name"), Modifier.weight(1f), fontSize = 14.sp)
                    TextButton(onClick = {
                        name = s.optString("name"); url = s.optString("search_url"); result = s.optString("result_regex")
                        download = s.optString("download_regex"); hosts = s.optJSONArray("hosts")?.let { a -> (0 until a.length()).joinToString(", ") { a.getString(it) } } ?: ""
                    }) { Text("Edit") }
                    TextButton(onClick = { confirm.ask("Remove the site “${s.optString("name")}”?") { scope.launch { runCatching { Repo.bookSiteDelete(id, s.optString("id")) }; reload() } } }) { Text("Remove", color = Bad) }
                }
            }
            Text("Search address: the site's search page with {q} where the words go. Patterns are optional: without them every link to a book file on the results page is listed.",
                fontSize = 11.sp, color = ThemeState.palette.mute)
            OutlinedTextField(name, { name = it }, singleLine = true, placeholder = { Text("Name") }, modifier = Modifier.fillMaxWidth())
            SearchField(url, { url = it }, singleLine = true, placeholder = { Text("https://example.org/search?q={q}") }, modifier = Modifier.fillMaxWidth())
            OutlinedTextField(result, { result = it }, singleLine = true, placeholder = { Text("Result pattern: (link) … (title)") }, modifier = Modifier.fillMaxWidth())
            OutlinedTextField(download, { download = it }, singleLine = true, placeholder = { Text("Download pattern: (file link)") }, modifier = Modifier.fillMaxWidth())
            OutlinedTextField(hosts, { hosts = it }, singleLine = true, placeholder = { Text("Extra file hosts, comma separated") }, modifier = Modifier.fillMaxWidth())
            msg?.let { Text(it, fontSize = 12.sp) }
        }
    }, confirmButton = {
        TextButton(onClick = {
            val body = org.json.JSONObject().put("name", name).put("search_url", url).put("result_regex", result).put("download_regex", download)
                .put("hosts", org.json.JSONArray(hosts.split(",").map { it.trim() }.filter { it.isNotEmpty() }))
            scope.launch {
                runCatching { Repo.bookSiteSave(id, body) }.onSuccess { msg = "Saved."; reload() }.onFailure { msg = it.message ?: "Could not save" }
            }
        }) { Text("Add / replace") }
    }, dismissButton = { TextButton(onClick = dismiss) { Text("Close") } })
}

/** Owner-only Annas Archive mirror setup, from Books settings. The server keeps the addresses;
 *  the phone only sends https:// URLs and never sees the mirror's file links. FlareSolverr (already running
 *  on the computer) solves the mirror's browser check, so searches don't fail with 403. */
@Composable
fun AnnasMirrorDialog(id: String, dismiss: () -> Unit) {
    val scope = rememberCoroutineScope()
    var mirror by remember { mutableStateOf("") }
    var fs by remember { mutableStateOf("") }
    var enabled by remember { mutableStateOf(true) }
    var msg by remember { mutableStateOf<String?>(null) }
    var busy by remember { mutableStateOf(false) }
    var cards by remember { mutableStateOf<List<org.json.JSONObject>>(emptyList()) }

    fun cardsOf(o: org.json.JSONObject?): List<org.json.JSONObject> {
        val a = o?.optJSONArray("cards") ?: return emptyList()
        return (0 until a.length()).mapNotNull { a.optJSONObject(it) }
    }
    fun clean(): String = mirror.trim().trimEnd('/')
    fun cleanFs(): String = fs.trim().trimEnd('/')
    fun validate(): String? = when {
        clean().isBlank() -> "Enter the mirror address first."
        !clean().startsWith("https://") -> "The mirror must start with https://"
        clean().length > 500 || clean().any { it in " \t\r\n\"<>" } -> "No spaces, quotes or very long addresses."
        cleanFs().isNotBlank() && !(cleanFs().startsWith("http://") || cleanFs().startsWith("https://")) ->
            "FlareSolverr must start with http:// or https://"
        cleanFs().length > 500 || cleanFs().any { it in " \t\r\n\"<>" } -> "That FlareSolverr address isn't valid."
        else -> null
    }
    fun save() {
        validate()?.let { msg = it; return }
        busy = true
        msg = "Saving…"
        scope.launch {
            runCatching { Repo.annasSettingsSave(id, enabled, clean(), cleanFs()) }
                .onSuccess { st ->
                    mirror = st?.optString("mirror").orEmpty()
                    fs = st?.optString("flaresolverr").orEmpty()
                    enabled = st?.optBoolean("enabled") ?: enabled
                    msg = "Saved · Find books can use this mirror now."
                }
                .onFailure { msg = it.message ?: "Could not save the mirror" }
            busy = false
        }
    }
    fun test() {
        validate()?.let { msg = it; return }
        busy = true
        msg = "Testing the mirror through FlareSolverr…"
        cards = emptyList()
        scope.launch {
            runCatching { Repo.annasCheck(id, clean(), cleanFs(), "test") }
                .onSuccess { r ->
                    val n = r?.optInt("count") ?: 0
                    cards = cardsOf(r)
                    msg = if (n == 0) "The mirror answered, but found no test results." else "Test found $n result(s). Save it to use it."
                }
                .onFailure { msg = it.message ?: "The mirror didn't answer" }
            busy = false
        }
    }

    LaunchedEffect(id) {
        runCatching { Repo.annasSettings(id) }
            .onSuccess { st ->
                mirror = st?.optString("mirror").orEmpty()
                fs = st?.optString("flaresolverr").orEmpty()
                enabled = st?.optBoolean("enabled") ?: mirror.isNotBlank()
            }
            .onFailure { msg = it.message ?: "Could not read the mirror setting" }
    }
    AlertDialog(onDismissRequest = dismiss, title = { Text("Annas Archive mirror") }, text = {
        Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            Text("Only the owner can set this. The mirror must be HTTPS. Find books searches through your server; " +
                "the phone never sees the mirror's file links. FlareSolverr solves the mirror's browser check.",
                fontSize = 11.sp, color = ThemeState.palette.mute)
            Row(Modifier.fillMaxWidth().clickable { enabled = !enabled }, verticalAlignment = Alignment.CenterVertically) {
                Switch(checked = enabled, onCheckedChange = { enabled = it })
                Text("  Use this mirror in Find books", fontSize = 13.sp)
            }
            OutlinedTextField(mirror, { mirror = it }, singleLine = true,
                placeholder = { Text("https://mirror.example") }, label = { Text("Mirror address") },
                modifier = Modifier.fillMaxWidth())
            OutlinedTextField(fs, { fs = it }, singleLine = true,
                placeholder = { Text("http://127.0.0.1:8191") }, label = { Text("FlareSolverr address") },
                modifier = Modifier.fillMaxWidth())
            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                TextButton(enabled = !busy && mirror.isNotBlank(), onClick = { test() }) { Text(if (busy) "Working…" else "Test mirror") }
            }
            msg?.let { Text(it, fontSize = 12.sp, color = if (it.startsWith("Saved") || it.startsWith("Test found")) Good else ThemeState.palette.text) }
            cards.take(3).forEach { c ->
                Text("• " + c.optString("title"), fontSize = 11.sp, color = ThemeState.palette.mute, maxLines = 1, overflow = TextOverflow.Ellipsis)
            }
        }
    }, confirmButton = { TextButton(enabled = !busy, onClick = { save() }) { Text("Save") } },
        dismissButton = { TextButton(onClick = dismiss) { Text("Close") } })
}
