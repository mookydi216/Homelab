@file:OptIn(ExperimentalMaterial3Api::class)

package dev.homelab.phone

import androidx.lifecycle.repeatOnLifecycle
import android.content.Context
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.net.Uri
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.items as gridItems
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Checkbox
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.withStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import java.io.File
import java.util.concurrent.ConcurrentHashMap
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.conflate
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeout
import org.json.JSONArray
import org.json.JSONObject

private val P get() = ThemeState.palette

private val MANGA_HUES = floatArrayOf(12f, 28f, 200f, 160f, 260f, 330f, 45f, 100f)

/** Last good downloaded shelf, so opening Manga again shows tiles at once while the computer rescans its disk.
 *  It is in memory only: nothing is copied or moved, and a fresh app start still refreshes from the server. */
internal object MangaShelfCache {
    private val byServer = ConcurrentHashMap<String, JSONObject>()
    fun get(id: String): JSONObject? = byServer[id]
    fun put(id: String, shelf: JSONObject) { if ((shelf.optJSONArray("series")?.length() ?: 0) > 0) byServer[id] = shelf }
}

/** A real cover from the computer's Books/Manga folder, with a titled colour card as the fallback.
 *  The phone only asks the server for the bytes; MangaDex is never contacted from the phone. */
@Composable
fun MangaCover(server: String, mid: String, title: String, modifier: Modifier = Modifier) {
    val ctx = LocalContext.current
    val key = "manga2-${server.take(8)}-$mid"
    var bmp by remember(key) { mutableStateOf(ImageCache.peek(key)) }
    LaunchedEffect(server, mid) {
        if (bmp != null) return@LaunchedEffect
        bmp = ImageCache.load(key) {
            withContext(Dispatchers.IO) {
                // 2026-12-09 (owner: "when offline it shows no preview"): covers are kept in the app's own storage
                // (the cache folder can be emptied by Android) under the series id alone, so the offline shelf and
                // phone-only mode find the same picture; the old cache copy is still used when it is there.
                val keep = mangaCoverFile(ctx, mid)
                // 2026-12-18 (owner: "wrong images for the front"): pictures kept before this version may be a scan
                // group's credits page, so each is fetched once more; the old one only shows while the server is away.
                val old = mangaCoverFile(ctx, mid, "manga_covers")
                when {
                    keep.isFile && keep.length() > 0 -> keep.readBytes()
                    else -> runCatching { Repo.mangaCover(server, mid) }.getOrNull()
                        ?.also { runCatching { keep.writeBytes(it); old.delete() } }
                        ?: old.takeIf { it.isFile && it.length() > 0 }?.readBytes()
                }
            }
        }
    }
    val hue = MANGA_HUES[(title.hashCode().toLong() and 0x7fffffff).toInt() % MANGA_HUES.size]
    val shape = RoundedCornerShape(8.dp)
    Box(Modifier.coverGlow(bmp).then(modifier).aspectRatio(2f / 3f).clip(shape)
        .background(Brush.linearGradient(listOf(Color.hsv(hue, .45f, .42f), Color.hsv(hue, .5f, .24f)))).holo(),
        contentAlignment = Alignment.Center) {
        val b = bmp
        if (b != null) Image(b.asImageBitmap(), null, Modifier.fillMaxSize(), contentScale = ContentScale.Crop)
        else Text(title, color = Color.White, fontSize = 11.sp, fontWeight = FontWeight.Bold,
            textAlign = TextAlign.Center, maxLines = 4, overflow = TextOverflow.Ellipsis, modifier = Modifier.padding(5.dp))
    }
}

internal fun mangaCoverFile(ctx: Context, mid: String, dir: String = "manga_covers2"): File =
    File(ctx.filesDir, dir).apply { mkdirs() }.resolve(mid.replace(Regex("[^A-Za-z0-9_.-]"), "_").take(120) + ".jpg")

/** A chapter row from /v1/manga/library (read straight from disk) in the shape the chapter list expects.
 *  The library row is already saved, so it is always "have" and already has a reader id. */
private fun savedChapter(o: JSONObject): JSONObject = if (o.has("have")) o else {
    val name = o.optString("name")
    JSONObject().put("id", o.optString("iid"))
        .put("chapter", o.optString("chapter"))
        .put("title", name.substringAfter(" - ").ifBlank { name })
        .put("lang", "").put("date", "").put("pages", 0)
        .put("have", true).put("file", name).put("iid", o.optString("iid"))
        .put("size", o.optLong("size")).put("mtime", o.optLong("mtime"))
}

/** Rebuild a shelf from chapters pinned on this phone when the server cannot be reached (owner 2026-11-28).
 *  The chapter ids are the real library ids, so the existing reader opens the local .cbz straight away. */
internal fun offlineMangaLibrary(ctx: Context, server: String): JSONObject = offlineMangaShelf(
    OfflineBooks.list(ctx, server, localToo = false).filter { b ->
        b.ext.equals("cbz", true) || b.ext.equals("cbr", true) || b.ext.equals("pdf", true)
    }).also { lib ->
        // 2026-12-09: the server's series id for each name (remembered by fixSeriesNames), so covers are found offline
        val mids = OfflineBooks.seriesMids(ctx)
        lib.optJSONArray("series").objects().forEach { s -> mids[s.optString("title")]?.let { m -> s.put("mid", m) } }
    }

/** The server's downloaded series plus the phone's (2026-12-14, phone as external storage). A phone series matching a
 *  server one (series id or title) adds the chapters the server no longer has; the rest join as their own series. */
internal fun mergePhoneShelf(server: List<JSONObject>, phone: List<JSONObject>): List<JSONObject> {
    if (phone.isEmpty()) return server
    fun keys(s: JSONObject) = listOf(s.optString("mid"), s.optString("id")).filter { it.isNotBlank() }.toSet() +
        (listOf(s.optString("title"), s.optString("title_en")) + s.optJSONArray("aka").strings()).map(MangaOpen::norm).filter { it.isNotBlank() }.map { "t:$it" }
    val out = server.toMutableList()
    for (ps in phone) {
        val pk = keys(ps)
        val at = out.indexOfFirst { s -> keys(s).any { it in pk } }
        if (at < 0) { out += ps; continue }
        val s = JSONObject(out[at].toString())
        val items = s.optJSONArray("items") ?: JSONArray().also { s.put("items", it) }
        val have = items.objects().flatMap { listOf(it.optString("iid"), "c:" + it.optString("chapter")) }.toMutableSet()
        var added = 0
        ps.optJSONArray("items").objects().forEach { c ->
            if (c.optString("iid") !in have && "c:" + c.optString("chapter") !in have) {
                items.put(c); added++
                have += c.optString("iid"); have += "c:" + c.optString("chapter")   // two merged copies: each chapter once
            }
        }
        if (added > 0) s.put("chapters", maxOf(s.optInt("chapters"), items.length()))
        s.put("on_phone", ps.optInt("on_phone"))
        out[at] = s
    }
    return out
}

/** 2026-12-19: how many chapters of [phone] the server does not have (by id, or by number in the same series). The app said
 *  "the server keeps them" while files lost in the move existed only on the phone, and removing them lost them. */
internal fun onlyOnPhone(phone: List<JSONObject>, server: List<JSONObject>): Int {
    fun names(s: JSONObject) = (listOf(s.optString("title"), s.optString("title_en")) + s.optJSONArray("aka").strings())
        .map(MangaOpen::norm).filter { it.isNotBlank() }
    val ids = HashSet<String>(); val nums = HashMap<String, HashSet<String>>()
    server.forEach { s -> val n = names(s); s.optJSONArray("items").objects().forEach { c ->
        ids += c.optString("iid"); n.forEach { nums.getOrPut(it) { HashSet() } += c.optString("chapter") } } }
    return phone.sumOf { s -> val n = names(s); s.optJSONArray("items").objects().count { c ->
        c.optString("iid") !in ids && n.none { nums[it]?.contains(c.optString("chapter")) == true } } }
}

/** Asks the server what it holds now; null = it can't be reached, so nobody knows. */
internal suspend fun mangaOnlyHere(ctx: Context, server: String, phone: List<JSONObject>? = null): Int? = withContext(Dispatchers.IO) {
    val mine = phone ?: offlineMangaLibrary(ctx, server).optJSONArray("series").objects()
    if (mine.isEmpty()) return@withContext 0
    if (PhoneOnly.isPhone(server)) return@withContext null
    val lib = kotlinx.coroutines.withTimeoutOrNull(20_000) { runCatching { Repo.mangaLibrary(server) }.getOrNull() }
    if (lib == null || lib.optBoolean("_away") || !lib.has("series")) null else onlyOnPhone(mine, lib.optJSONArray("series").objects())
}

internal fun mangaRemoveQuestion(what: String, onlyHere: List<Int?>): String {
    val n = onlyHere.sumOf { it ?: 0 }
    return what + when {
        n > 0 -> " $n of them exist ONLY on this phone and will be lost."
        onlyHere.any { it == null } -> " The server can't be asked right now, so some may exist only on this phone and would be lost."
        else -> " The server has all of them."
    }
}

/** 2026-12-18: a series only the phone holds has no status of its own; take the id and status of the followed series it
 *  belongs to (by id, name or old name), so Reading / Read tags work for it too. */
internal fun withFollowStatus(rows: List<JSONObject>, following: List<JSONObject>): List<JSONObject> {
    if (following.isEmpty() || rows.none { it.optString("status").isBlank() }) return rows
    val by = HashMap<String, JSONObject>()
    following.forEach { f ->
        by["id:" + f.optString("id")] = f
        (listOf(f.optString("title"), f.optString("title_en")) + f.optJSONArray("aka").strings())
            .map(MangaOpen::norm).filter { it.isNotBlank() }.forEach { by.putIfAbsent("t:$it", f) }
    }
    return rows.map { s ->
        if (s.optString("status").isNotBlank()) return@map s
        val f = by["id:" + s.optString("mid")] ?: by["t:" + MangaOpen.norm(s.optString("title"))] ?: return@map s
        JSONObject(s.toString()).put("status", f.optString("status")).put("mid", f.optString("id"))
    }
}

/** Pure shelf build, so the offline mapping is testable without an Android context. */
internal fun offlineMangaShelf(chapters: List<LibItem>): JSONObject {
    val series = chapters.filter { it.folder.isNotBlank() }
        .groupBy { if (it.folder.lowercase() in OfflineBooks.JUNK_SERIES) "Series name unknown (open it online once)" else it.folder }.map { (name, rows) ->
        JSONObject().put("id", name).put("mid", name).put("title", name).put("chapters", rows.size).put("on_phone", rows.size).put("items", JSONArray(rows.map { b ->
            val number = b.title.substringAfter("Ch ", "").substringBefore(" ·").trim()
            JSONObject().put("iid", b.id).put("chapter", number.ifBlank { "0" })
                .put("name", b.title).put("size", b.size).put("mtime", b.mtime)
        }))
    }
    return JSONObject().put("series", JSONArray(series))
}

/** The three chapters read last and not finished: series, chapter, when. 2026-12-23: its own function on purpose. Inside
 *  MangaScreen the release build's code shrinker (R8) mixed up two values here, Android refused the class, and 3.97 closed at once. */
internal fun continueRows(series: List<JSONObject>, places: BookState): List<Triple<JSONObject, JSONObject, Long>> {
    val out = ArrayList<Triple<JSONObject, JSONObject, Long>>()
    for (s in series) for (c in s.optJSONArray("items").objects()) {
        val iid = c.optString("iid")
        if (iid.isBlank()) continue
        val p = places.pos(iid) ?: continue
        if (p.optDouble("f", 0.0) < 0.98) out.add(Triple(s, c, p.optLong("at")))
    }
    return out.sortedByDescending { it.third }.take(3)
}

/**
 * Manga, with its own tab (owner request 2026-11-21).
 * - Find manga: one search bar - already downloaded series first, MangaDex second - plus a grid/list of every
 *   downloaded series, one tile per book. Tapping a tile opens its chapters; "Continue" opens the next unread one.
 * - Following / New / Settings: the auto-downloader. New chapters appear under New; the app never raises a
 *   phone warning for them (owner request), whether the series is tagged Reading or To read.
 * Chapters open in the reader through their own `manga` library kind, so a new download is readable immediately
 * and never shows up as a separate chapter tile in the Books tab.
 */
@Composable
fun MangaScreen(id: String, nav: NavHostController, embedded: Boolean = false,
                only: JSONObject? = null, note: String? = null, onClose: (() -> Unit)? = null) {
    // 2026-12-23 (owner: one manga page): `only` = show just this series, on the page that Search opens too (DetailsUi.kt)
    val nk = if (only == null) id else "$id:only:" + only.optString("mid").ifBlank { only.optString("id") }
    val scope = rememberCoroutineScope()
    // 2026-12-13 (owner: "use the phone like an external storage unit"): series on relay - the server keeps following
    // and downloading them, the phone keeps the chapters, the server deletes its copies.
    var relayMids by remember(id) { mutableStateOf<Set<String>>(emptySet()) }
    LaunchedEffect(id) {
        if (!PhoneOnly.isPhone(id)) relayMids = runCatching { Repo.mangaRelay(id)?.optJSONArray("series").objects().map { it.optString("mid") }.toSet() }
            .getOrNull() ?: emptySet()
    }
    val selection = remember(id) { SelectionState<JSONObject> { s -> s.optString("mid").ifBlank { s.optString("id") } } }
    // 2026-11-23 (owner): tab, open series and scroll position survive opening the reader and coming back
    var tab by androidx.compose.runtime.saveable.rememberSaveable { mutableStateOf("find") }   // find | following | new | liked | saved | read | settings
    var openedKey by androidx.compose.runtime.saveable.rememberSaveable(nk) { mutableStateOf(only?.optString("id").orEmpty()) }
    val shelfGrid = rememberNavGridState("manga:shelf:grid:$id")   // 2026-12-01: same spot after Back, even after a reload
    val shelfList = rememberNavListState("manga:shelf:list:$id")
    var q by remember { mutableStateOf("") }
    var searched by remember { mutableStateOf("") }
    var searching by remember { mutableStateOf(false) }
    var grid by remember { mutableStateOf(true) }
    var msg by remember { mutableStateOf(note) }
    // 2026-11-29: these live in the NavBackStackEntry's ViewModel while the reader is open, so Back restores the
    // shelf/series instantly instead of refetching everything and looking like the app restarted.
    var state by rememberNavCached<JSONObject?>("state:$id", null)
    var library by rememberNavCached<JSONObject?>("library:$id", null)
    var offlineShelf by rememberNavCached("offline:$id", false)   // server unreachable: show the phone's chapters
    var onlineHits by rememberNavCached<List<JSONObject>>("hits:$id", emptyList())
    // Owner 2026-11-29: a saved "Liked / Want to read" shelf. These are server rows; saving one never follows,
    // downloads or touches Books/Manga on the computer.
    var likes by rememberNavCached<List<JSONObject>>("likes:$id", emptyList())
    var opened by rememberNavCached<JSONObject?>("opened:$nk", only)
    val confirm = rememberConfirm()   // 2026-12-08: "Remove all from phone"   // a series: show its chapters
    // idea 18 (2026-12-07): an open series takes its cover's colour; the shelf has the look's own
    val tintMid = opened?.let { it.optString("mid").ifBlank { it.optString("id") } }
    if (only == null) LaunchedEffect(tintMid) {
        if (tintMid.isNullOrBlank()) DetailTint.clear()
        else DetailTint.fromBytes(runCatching { Repo.mangaCover(id, tintMid) }.getOrNull())
    }
    if (only == null) androidx.compose.runtime.DisposableEffect(Unit) { onDispose { DetailTint.clear() } }
    var chapters by rememberNavCached<List<JSONObject>>("chapters:$nk", emptyList())
    var chapterNote by rememberNavCached<String?>("note:$nk", null)   // why English had no downloadable chapters
    // Owner 2026-11-29: "More like this" opens over the chapter page, so this series stays mounted underneath.
    var similarMid by rememberNavCached<String?>("similar:$nk:$openedKey", null)
    var loaded by rememberNavCached("loaded:$id", false)
    var busy by remember { mutableStateOf(false) }
    var chapterFilter by androidx.compose.runtime.saveable.rememberSaveable { mutableStateOf("unread") }   // unread (default) | saved | all
    var chapterQ by remember { mutableStateOf("") }
    var importOpen by remember { mutableStateOf(false) }
    var importText by remember { mutableStateOf("") }
    var importMsg by remember { mutableStateOf<String?>(null) }
    var removing by remember { mutableStateOf<JSONObject?>(null) }   // series pending a remove confirmation
    var bulkRemoving by remember { mutableStateOf(false) }           // multi-select remove confirmation
    var bulkDeleteFiles by remember { mutableStateOf(true) }
    val places = remember(id) { BookState(id) }   // the reader's saved chapter/page, shared with Books
    val ctx = LocalContext.current
    val mangaUiPrefs = remember { ctx.getSharedPreferences("manga_ui", android.content.Context.MODE_PRIVATE) }
    val statusMigratedKey = "status_migrated_${id.take(8)}"
    var sort by remember { mutableStateOf(mangaUiPrefs.getString("sort", "recent") ?: "recent") }
    var newestFirst by remember { mutableStateOf(mangaUiPrefs.getBoolean("newest_first", true)) }   // chapter order
    var dl by remember { mutableIntStateOf(0) }                       // bumped when the phone's copies change
    val fetching = remember { mutableStateMapOf<String, Float>() }    // chapter iid -> offline-copy progress
    val settingStatus = remember { mutableSetOf<String>() }           // series whose status we already wrote this visit

    /** Last time any chapter of a series was opened, from the shared Books state (no agent change needed). */
    fun lastReadAt(s: JSONObject): Long {
        var at = 0L
        s.optJSONArray("items").objects().forEach { c ->
            val iid = c.optString("iid")
            if (iid.isNotBlank()) {
                at = maxOf(at, places.pos(iid)?.optLong("at") ?: 0L,
                    places.prefs.optJSONObject("last")?.optJSONObject(iid)?.optLong("at") ?: 0L)
            }
        }
        return at
    }

    /** Newest chapter download / series addition, normalized to milliseconds like lastReadAt. */
    /** 2026-12-17 (pick 15): when the next chapter is likely - the last chapter's time plus the usual gap between the
     *  last few (median). Long.MAX_VALUE when it can't be guessed (fewer than 3 chapters, finished series). */
    fun nextExpectedAt(s: JSONObject): Long {
        val t = s.optJSONArray("items").objects().map { it.optLong("mtime") }.filter { it > 0 }
            .map { if (it < 99_999_999_999L) it * 1000 else it }.sorted().distinct()
        if (t.size < 3) return Long.MAX_VALUE
        val gaps = t.zipWithNext { a, b -> b - a }.takeLast(5).filter { it > 3_600_000L }.sorted()
        if (gaps.isEmpty()) return Long.MAX_VALUE
        return t.last() + gaps[gaps.size / 2]
    }

    fun newestAt(s: JSONObject): Long {
        var at = s.optLong("added")
        s.optJSONArray("items").objects().forEach { at = maxOf(at, it.optLong("mtime")) }
        return if (at in 1..99_999_999_999L) at * 1000 else at
    }

    /** System back: close dialogs, then the chapter list, then a tab goes back to Find manga - and only then
     *  (2026-11-23, owner) does Read go back to Books, and Books to Home. */
    fun back(): Boolean {
        when {
            similarMid != null -> similarMid = null
            removing != null -> removing = null
            bulkRemoving -> bulkRemoving = false
            importOpen -> importOpen = false
            only != null -> onClose?.invoke() ?: nav.popBackStack()
            opened != null -> { opened = null; openedKey = "" }
            tab != "find" -> tab = "find"
            else -> return false
        }
        return true
    }
    BackHandler(enabled = !selection.active && (similarMid != null || removing != null || bulkRemoving || importOpen || opened != null || tab != "find")) { back() }
    SelectionBackHandler(selection)

    /** The English name when MangaDex has one (owner: tiles showed the romaji names). */
    fun nameOf(s: JSONObject): String = s.optString("title_en").ifBlank { s.optString("title") }

    /** One series must use one cover key; otherwise the same image is requested twice and the shelf paints slowly. */
    fun coverKey(s: JSONObject): String = s.optString("mid").ifBlank { s.optString("id") }

    fun reload() {
        scope.launch {
            // Owner report: the Manga page took too long to appear. These two calls are independent, so ask
            // for them together instead of waiting for one round trip before starting the other.
            val stateCall = async { runCatching { Repo.mangaState(id) } }
            val libraryCall = async { runCatching { Repo.mangaLibrary(id) } }
            val likesCall = async { runCatching { Repo.mangaLikes(id)?.optJSONArray("items").objects() } }
            stateCall.await().onSuccess { state = it }
                .onFailure { msg = it.message ?: "Could not reach the server" }
            libraryCall.await().onSuccess { library = it; runCatching { OfflineBooks.fixSeriesNames(ctx, id, it) } }
                .onFailure { msg = it.message ?: "Could not load your downloaded manga" }
            likesCall.await().onSuccess { likes = it }   // an older agent simply has no liked shelf yet
        }
    }

    fun runImport() {
        val text = importText.trim()
        if (text.isBlank()) { importMsg = "Paste at least one title, MangaDex link or UUID."; return }
        busy = true
        importMsg = "Importing your list — each series is followed and every chapter downloads in the background…"
        scope.launch {
            try {
                val r = Repo.mangaImport(id, text)
                val job = r?.optString("job").orEmpty()
                if (job.isBlank()) {
                    importMsg = "The computer did not return an import job. Please try again."
                    return@launch
                }
                var out: JSONObject? = null
                repeat(120) {
                    delay(1500)
                    val v = Repo.mangaImportStatus(id, job) ?: return@repeat
                    if (v.optBoolean("done")) { out = v; return@repeat }
                }
                val done = out
                importMsg = if (done == null) "The import is still running on the computer; it will finish in the background."
                else "Imported ${done.optInt("total")} series. ${done.optJSONArray("failed").objects().size} could not be found."
                reload()
            } catch (e: Exception) {
                importMsg = e.message ?: "Could not import that list"
            } finally {
                busy = false
            }
        }
    }

    /** Tag a followed series Reading or To read; both download quietly and list arrivals under New. */
    fun setStatus(mid: String, status: String) {
        if (mid.isBlank()) return
        scope.launch {
            runCatching { Repo.mangaStatus(id, mid, status) }
                .onSuccess { msg = when (status) {
                    "reading" -> "Reading — this phone will be told about new chapters."
                    "read" -> "Moved to long storage. It stays downloaded but leaves the main shelf."
                    else -> "To read — new chapters still download, but no notification."
                } }
                .onFailure { msg = it.message ?: "Could not change that status" }
            reload()
        }
    }

    /** Key used by the server's no-download liked shelf. Extra catalogs already carry `source:sid` ids. */
    fun likeKey(s: JSONObject): String {
        val mid = s.optString("id")
        if (mid.contains(":")) return mid
        return "${s.optString("source").ifBlank { "mangadex" }}:$mid"
    }

    /** Save a series you like or want to read. Nothing is followed, downloaded or written to Books/Manga. */
    fun saveLike(s: JSONObject, status: String = "liked") {
        val mid = s.optString("id")
        if (mid.isBlank()) { msg = "Pick a series first."; return }
        scope.launch {
            runCatching { Repo.mangaLikeAdd(id, mid, s.optString("title").ifBlank { nameOf(s) },
                s.optString("cover"), s.optString("url"), status) }
                .onSuccess { r ->
                    val key = r?.optString("key").orEmpty().ifBlank { likeKey(s) }
                    likes = likes.filterNot { it.optString("key") == key } +
                        JSONObject().put("key", key).put("id", mid).put("source", s.optString("source"))
                            .put("title", s.optString("title").ifBlank { nameOf(s) })
                            .put("cover", s.optString("cover")).put("status", status)
                    msg = if (status == "want") "Saved to Want to read — nothing was downloaded."
                          else "Saved to Liked — nothing was downloaded."
                }
                .onFailure { msg = it.message ?: "Could not save that series" }
        }
    }

    fun changeLike(row: JSONObject, status: String) {
        val key = row.optString("key")
        scope.launch {
            runCatching { Repo.mangaLikeStatus(id, key, status) }
                .onSuccess { likes = likes.map { if (it.optString("key") == key) row.put("status", status) else it }
                    msg = if (status == "want") "Moved to Want to read." else "Moved to Liked." }
                .onFailure { msg = it.message ?: "Could not change that saved series" }
        }
    }

    fun removeLike(row: JSONObject) {
        val key = row.optString("key")
        scope.launch {
            runCatching { Repo.mangaLikeRemove(id, key) }
                .onSuccess { likes = likes.filterNot { it.optString("key") == key }; msg = "Removed from your saved list." }
                .onFailure { msg = it.message ?: "Could not remove that saved series" }
        }
    }

    /** Open a chapter in the reader. Reading a chapter also tags its series Reading (owner's smart default). */
    fun read(c: JSONObject, mid: String = "") {
        val iid = c.optString("iid")
        if (iid.isBlank()) { msg = "That chapter isn't in the library index yet — tap Check now in Settings."; return }
        val current = state?.optJSONArray("following").objects().firstOrNull { it.optString("id") == mid }?.optString("status")
            ?: library?.optJSONArray("series").objects().firstOrNull { it.optString("mid") == mid }?.optString("status")
        if (mid.isNotBlank() && current != "read" && mid !in settingStatus) setStatus(mid, "reading")
        // 2026-11-29: carry the series key so Next stays inside this manga instead of an adjacent series' chapter.
        val seriesKey = mid.ifBlank { opened?.optString("id").orEmpty() }.ifBlank { opened?.optString("title").orEmpty() }
        val q = if (seriesKey.isBlank()) "" else "?series=${Uri.encode(seriesKey)}"
        nav.navigate("read/${Uri.encode(id)}/manga/${Uri.encode(iid)}$q")
    }

    /** Where Continue goes (2026-11-23, owner: it jumped to the end): the chapter opened last if it isn't finished,
     *  otherwise the one after it by chapter number, otherwise the first chapter not opened yet. */
    fun nextUnread(items: List<JSONObject>): JSONObject? {
        fun num(c: JSONObject) = c.optString("chapter").toDoubleOrNull() ?: Double.MAX_VALUE
        val byNum = items.filter { it.optString("iid").isNotBlank() }.sortedBy(::num)
        val last = byNum.maxByOrNull { places.pos(it.optString("iid"))?.optLong("at") ?: 0L }
            ?.takeIf { (places.pos(it.optString("iid"))?.optLong("at") ?: 0L) > 0 }
        if (last != null) {
            val f = places.pos(last.optString("iid"))?.optDouble("f", 0.0) ?: 0.0
            if (f < 0.98) return last
            byNum.firstOrNull { num(it) > num(last) }?.let { return it }
        }
        return byNum.firstOrNull { !places.isRead(it.optString("iid")) } ?: byNum.lastOrNull()
    }

    fun openSeries(series: JSONObject) {
        if (only == null) {   // the shelf stays as it is underneath; the page is the same one Search opens
            val key = series.optString("mid").ifBlank { series.optString("id") }
            MangaOpen.series = key to series
            nav.navigate("mangadetail/${Uri.encode(id)}/${Uri.encode(key)}")
            return
        }
        opened = series
        openedKey = series.optString("id")
        chapters = emptyList()
        chapterNote = null
        val saved = series.optJSONArray("items").objects().map(::savedChapter)
        val mid = series.optString("mid").ifBlank { series.optString("id") }
        if (saved.isNotEmpty()) {
            chapters = saved   // from /v1/manga/library: every chapter on disk, even ones no longer in state
            // 2026-11-23 (owner): each chapter's release date - from the online list, matched by chapter number
            if (mid.length == 36) scope.launch {
                val reply = runCatching { Repo.mangaChapters(id, mid) }.getOrNull()
                val dates = reply?.optJSONArray("chapters").objects()
                    .associate { it.optString("chapter") to it.optString("date") }.orEmpty()
                val note = reply?.optString("note").orEmpty().ifBlank { null }
                if (openedKey == series.optString("id")) {
                    chapterNote = note
                    if (dates.isNotEmpty())
                        chapters = chapters.map { c -> dates[c.optString("chapter")]?.takeIf { it.isNotBlank() }?.let { JSONObject(c.toString()).put("date", it) } ?: c }
                }
            }
            return
        }
        scope.launch {
            runCatching {
                val reply = Repo.mangaChapters(id, mid)
                val rows = reply?.optJSONArray("chapters").objects()
                val note = reply?.optString("note").orEmpty().ifBlank { null }
                if (openedKey == series.optString("id")) { chapters = rows; chapterNote = note }
            }.onFailure { msg = it.message ?: "Could not load chapters" }
        }
    }

    /** Keep (or drop) a saved chapter on this phone so it opens with no connection. Manga chapters use
     *  the same offline store as books, but their library kind is `manga` so the right server path is read. */
    fun offlineChapter(series: JSONObject, c: JSONObject) {
        val iid = c.optString("iid")
        if (iid.isBlank()) { msg = "That chapter isn't in the library index yet."; return }
        if (OfflineBooks.has(ctx, id, iid)) {
            OfflineBooks.remove(ctx, id, iid)
            dl++
            msg = "Removed the phone copy of chapter ${c.optString("chapter")}."
            return
        }
        if (iid in fetching) return
        fetching[iid] = 0f
        val item = LibItem(iid, "Ch ${c.optString("chapter")} · ${c.optString("title")}".trim().removeSuffix(" ·"),
            series.optString("title"), "cbz", c.optLong("size"), c.optLong("mtime"))
        scope.launch {
            runCatching { OfflineBooks.download(ctx, id, item, kind = "manga") { p -> fetching[iid] = p } }
                .onSuccess { msg = "Chapter ${c.optString("chapter")} is on this phone — read it offline." }
                .onFailure { msg = it.message ?: "Could not save that chapter on the phone" }
            fetching.remove(iid)
            dl++
        }
    }

    /** Pin every saved chapter of a series for offline reading, one tap. [unreadOnly] (owner 2026-12-07: "a button that
     *  only pulls the not yet read chapters to the phone") skips chapters already read. */
    /** 2026-12-07 (owner: "save many mangas at once, and keep going if I leave the page or minimise the app"): chapters go
     *  into the phone's offline queue (OfflineWorker, a background job with a progress notification), not this page. */
    fun queueOffline(work: List<Pair<JSONObject, List<JSONObject>>>): String {
        val want = work.flatMap { (series, rows) -> rows.map { c ->
            Triple("manga", LibItem(c.optString("iid"), "Ch ${c.optString("chapter")}", series.optString("title"),
                "cbz", c.optLong("size"), c.optLong("mtime")), c.optLong("size")) } }
        OfflineBulk.run(ctx, "Adding ${want.size} chapter(s)", { msg = it; dl++ }) {
            val (n, err) = OfflineMedia.keepMany(ctx, id, want)
            err?.let { "$n queued; then: $it" } ?: if (n == 0) "Those chapters are already on this phone or on their way."
                else "$n chapter(s) from ${work.size} series are being saved on this phone - you can leave this page or close the app (progress in the notification and Read › More › Kept on this phone)."
        }
        return "Adding ${want.size} chapter(s)…"
    }

    fun offlineAll(series: JSONObject, unreadOnly: Boolean = false) {
        val rows = series.optJSONArray("items").objects().map(::savedChapter)
            .filter { it.optString("iid").isNotBlank() && !OfflineBooks.has(ctx, id, it.optString("iid")) }
            .filter { !unreadOnly || !places.isRead(it.optString("iid")) }
        if (rows.isEmpty()) { msg = if (unreadOnly) "Every unread chapter of this series is already on the phone." else "Every saved chapter of this series is already on the phone."; return }
        msg = queueOffline(listOf(series to rows))
    }

    /** Owner 2026-12-07 ("add a save offline all reading chapters"; the server goes offline for weeks): every
     *  series tagged Reading gets its unread saved chapters copied to the phone, in one tap. Phone <-> server
     *  traffic stays on the local network (home Wi-Fi or the phone's own hotspot), so it costs no mobile data. */
    fun offlineReading() {
        val reading = state?.optJSONArray("following").objects()
            .filter { it.optString("status") == "reading" }.map { it.optString("id") }.toSet()
        val series = library?.optJSONArray("series").objects().filter { s ->
            s.optString("status") == "reading" || s.optString("mid").ifBlank { s.optString("id") } in reading
        }
        val rows = series.flatMap { s ->
            s.optJSONArray("items").objects().map(::savedChapter)
                .filter { c -> c.optString("iid").let { it.isNotBlank() && !places.isRead(it) && !OfflineBooks.has(ctx, id, it) } }
                .map { s to it }
        }
        if (series.isEmpty()) { msg = "No series is tagged Reading yet."; return }
        if (rows.isEmpty()) { msg = "Every unread chapter of your ${series.size} Reading series is already on the phone."; return }
        msg = queueOffline(rows.groupBy({ it.first }, { it.second }).toList())
    }

    /** Owner request: at the last downloaded chapter, one tap marks it and every earlier chapter read. */
    fun markReadTo(c: JSONObject) {
        val saved = chapters.filter { it.optBoolean("have") && it.optString("iid").isNotBlank() }
        val num = c.optString("chapter").toDoubleOrNull()
        val at = saved.indexOfFirst { it.optString("id") == c.optString("id") }.let { if (it < 0) saved.lastIndex else it }
        val targets = if (num != null) saved.filter { (it.optString("chapter").toDoubleOrNull() ?: -1.0) <= num }
                      else saved.take(at + 1)
        targets.forEach { places.setRead(it.optString("iid")) }
        scope.launch { places.save() }
        dl++
        msg = "Marked ${targets.size} chapter(s) read up to Ch ${c.optString("chapter")}."
    }

    // 2026-12-02: chapters the assistant packed for the trip are deleted once read (local only, no network)
    LaunchedEffect(dl, loaded) {
        val n = kotlinx.coroutines.withContext(kotlinx.coroutines.Dispatchers.IO) { runCatching { TripReading.sweep(ctx, id, places) }.getOrDefault(0) }
        if (n > 0) dl++
    }
    // 2026-12-08 (owner: "make the app automatically show only the offline stuff when it goes offline so I don't have to
    // manually refresh and wait"): follow the connection. Server lost -> the phone's chapters at once; back -> reload.
    val linksNow by Repo.links.collectAsState()
    val reachable = linksNow.isOnline(id)
    val down = Away.knownDown(id)
    LaunchedEffect(down) {
        if (down && !offlineShelf) { offlineShelf = true; library = offlineMangaLibrary(ctx, id) }
    }
    LaunchedEffect(reachable) {
        if (reachable && offlineShelf && loaded) { offlineShelf = false; reload() }
    }
    LaunchedEffect(id) {
        // restored from the reader: do not refetch or reset the shelf - unless that shelf was the offline one
        // (2026-12-07: a failed load used to stick for the whole session)
        if (loaded && !offlineShelf) return@LaunchedEffect
        // 2026-11-30 (owner): show something at once. The phone's own reading state and the last shelf are local;
        // the computer's full disk walk runs alongside them instead of blocking the whole page.
        places.loadLocal()
        val cached = MangaShelfCache.get(id)
        if (library == null && cached != null) library = cached
        val stateJob = async { runCatching { Repo.mangaState(id) }.getOrNull() }
        val libJob = async { runCatching { Repo.mangaLibrary(id) }.getOrNull() }
        // 2026-12-06 (owner: "Liked isn't showing anything"): the faster first load (11-30) forgot the saved shelf;
        // only a later full reload asked for it, so Liked stayed at 0.
        val likesJob = async { runCatching { Repo.mangaLikes(id)?.optJSONArray("items").objects() }.getOrNull() }
        val fresh = stateJob.await()
        state = fresh ?: JSONObject()
        loaded = true   // New/Following/Liked and the tab counts can paint before the shelf arrives
        likesJob.await()?.let { likes = it }
        val lib = libJob.await()
        // 2026-12-08: the follow list may come from the phone's copy (Away.kt, `_away`) - the shelf is still the phone's
        offlineShelf = (fresh == null || fresh.optBoolean("_away")) && lib == null
        if (lib != null) {
            MangaShelfCache.put(id, lib)
            library = lib
            scope.launch(kotlinx.coroutines.Dispatchers.IO) { runCatching { OfflineBooks.fixSeriesNames(ctx, id, lib) } }
        } else if (offlineShelf) {
            // 2026-12-07 (owner: "when I am offline the manga page still shows the mangas on the server"): the cached
            // server shelf painted first and was kept. Offline, only what is really on this phone is shown.
            library = offlineMangaLibrary(ctx, id)
        }

        // Owner's "smart default": old follows with no status become Reading if this phone has read any of
        // their chapters, otherwise To read. New follows already arrive tagged To read, so they are left alone.
        // One POST, then update the state in memory: a second full reload made the first paint twice as slow.
        if (!mangaUiPrefs.getBoolean(statusMigratedKey, false) && fresh != null) {
            val itemsByMid = lib?.optJSONArray("series").objects().associateBy { it.optString("mid") }.orEmpty()
            val updates = JSONObject()
            fresh.optJSONArray("following").objects().forEach { m ->
                val mid = m.optString("id")
                if (mid.isBlank() || m.optString("status").isNotBlank()) return@forEach
                val iids = (itemsByMid[mid]?.optJSONArray("items").objects().orEmpty()
                    + fresh.optJSONArray("recent").objects().filter { it.optString("mid") == mid })
                    .map { it.optString("iid") }
                updates.put(mid, if (iids.any { it.isNotBlank() && places.isStarted(it) }) "reading" else "to_read")
            }
            val done = updates.length() == 0 || runCatching { Repo.mangaStatusMigrate(id, updates) }.isSuccess
            if (done) mangaUiPrefs.edit().putBoolean(statusMigratedKey, true).apply()
            if (done && updates.length() > 0) {
                val tagged = fresh.optJSONArray("following").objects().map { m ->
                    val mid = m.optString("id")
                    if (updates.has(mid)) JSONObject(m.toString()).put("status", updates.optString(mid)) else m
                }
                state = JSONObject(fresh.toString()).put("following", JSONArray(tagged))
            }
        }
    }
    // The first import now runs on the computer in the background; keep its progress (and New) fresh without
    // hammering a full state read every 5 seconds while the computer is busy.
    // Review MEDIA-09: only while the app is in front, and slower while nothing changes (15 s → 60 s).
    val pollLife = androidx.compose.ui.platform.LocalLifecycleOwner.current
    LaunchedEffect(id, pollLife) {
        pollLife.repeatOnLifecycle(androidx.lifecycle.Lifecycle.State.RESUMED) {
            var wait = 15_000L
            var last = state?.toString()?.hashCode()
            while (true) {
                delay(wait)
                val fresh = runCatching { Repo.mangaState(id) }.getOrNull() ?: continue
                val sig = fresh.toString().hashCode()
                if (sig != last) { state = fresh; last = sig; wait = 15_000L } else wait = (wait + 15_000L).coerceAtMost(60_000L)
            }
        }
    }
    // 2026-11-30 (owner: "the chapter page sometimes doesn't show the read chapters"): the reading state was loaded
    // from this phone's copy only, once, and never again after coming back from the reader. Each time the page is
    // in front: the local copy at once (what the reader just wrote), then the server's (other devices, the watch),
    // and `dl` is bumped so the chapter rows and the Unread filter are drawn again.
    LaunchedEffect(id, pollLife) {
        pollLife.repeatOnLifecycle(androidx.lifecycle.Lifecycle.State.RESUMED) {
            places.loadLocal(); dl++
            runCatching { places.load() }; dl++
        }
    }
    // coming back from the reader (or a rotation): reopen the series that was open
    // 2026-12-07 (owner: "Continue reading just does this. Make it take me to the chapters page"): a series asked
    // for by title (Assistant suggestions) opens straight on its chapter list
    LaunchedEffect(library) {
        val want = MangaOpen.pendingTitle?.let(MangaOpen::norm) ?: return@LaunchedEffect
        val hit = library?.optJSONArray("series").objects().firstOrNull { s ->
            listOf(s.optString("title"), s.optString("title_en")).any { MangaOpen.norm(it) == want } } ?: library?.optJSONArray("series").objects()
            .firstOrNull { s -> listOf(s.optString("title"), s.optString("title_en")).any { t -> MangaOpen.norm(t).let { it.isNotBlank() && (it.contains(want) || want.contains(it)) } } }
        if (hit != null) { MangaOpen.pendingTitle = null; openSeries(hit) }
    }
    LaunchedEffect(nk) { if (only != null && chapters.isEmpty()) openSeries(only) }
    LaunchedEffect(library, openedKey) {
        if (only != null && opened == null && openedKey.isNotBlank())
            library?.optJSONArray("series").objects().firstOrNull { it.optString("id") == openedKey }?.let { openSeries(it) }
    }
    LaunchedEffect(id, q) {
        val term = q.trim()
        searched = term
        if (term.length < 2) { onlineHits = emptyList(); searching = false; return@LaunchedEffect }
        delay(450)
        searching = true
        runCatching { onlineHits = Repo.mangaSearch(id, term)?.optJSONArray("results").objects() }
            .onFailure { msg = it.message ?: "The manga search failed" }
        searching = false
    }

    val phoneTick by OfflineMedia.changes.collectAsState()
    // 2026-12-19: rebuilt off the screen thread and only shown when something changed. It looks at every kept file, and
    // that ran on the screen thread up to four times a second while chapters came in or were removed.
    var phoneShelf by remember(id) { mutableStateOf(offlineMangaLibrary(ctx, id).optJSONArray("series").objects()) }
    val shelfAsk = androidx.compose.runtime.rememberUpdatedState(phoneTick to dl)
    LaunchedEffect(id) {
        var shown = withContext(Dispatchers.Default) { phoneShelf.joinToString().hashCode() }
        androidx.compose.runtime.snapshotFlow { shelfAsk.value }.conflate().collect {
            val (rows, sig) = withContext(Dispatchers.IO) { offlineMangaLibrary(ctx, id).optJSONArray("series").objects().let { it to it.joinToString().hashCode() } }
            if (sig != shown) { shown = sig; phoneShelf = rows }
            delay(1_000)
        }
    }
    // 2026-12-14 (owner: "make the mangas on the phone appear here, using the phone like an external storage"): the shelf
    // is the server's series plus the chapters this phone holds - a series the server relayed (deleted its copies) or
    // that only exists on the phone shows like any other, and its phone chapters join the server's list.
    val allSeries = remember(library, phoneShelf, state) {
        withFollowStatus(mergePhoneShelf(library?.optJSONArray("series").objects(), phoneShelf), state?.optJSONArray("following").objects())
    }
    // Manual "Read" tag = long storage: finished series leave the main shelf and live in their own tab.
    val readSeries = allSeries.filter { it.optString("status") == "read" }
    val series = allSeries.filter { it.optString("status") != "read" }
    // Owner request 2026-11-22: order the shelf by last read, newest chapter, or name.
    val orderedSeries = when (sort) {
        "new" -> series.sortedByDescending(::newestAt)
        "next" -> series.sortedBy(::nextExpectedAt)
        "az" -> series.sortedBy { it.optString("title").lowercase() }
        "za" -> series.sortedByDescending { it.optString("title").lowercase() }
        else -> series.sortedWith(compareByDescending<JSONObject> { lastReadAt(it) }.thenByDescending { newestAt(it) })
    }
    val continueReading = continueRows(orderedSeries, places)
    // 2026-12-01 (owner): archived (long storage) manga leave the Following tab and the 🎲 Random pick.
    val archived = remember(library, state) {
        (readSeries.flatMap { listOf(it.optString("mid"), it.optString("id"), it.optString("title")) } +
            state?.optJSONArray("following").objects().filter { it.optString("status") == "read" }
                .flatMap { listOf(it.optString("id"), it.optString("title")) }).filter { it.isNotBlank() }.toSet()
    }
    val following = state?.optJSONArray("following").objects().filterNot { RandomPick.mangaArchived(it, archived) }
    val recent = state?.optJSONArray("recent").objects()
    val settings = state?.optJSONObject("settings")
    val term = searched.trim()
    val localHits = if (term.length < 2) orderedSeries else orderedSeries.filter { Fuzzy.matches(term, it.optString("title")) }
    val weekAgo = System.currentTimeMillis() - 7L * 24 * 60 * 60 * 1000
    // 2026-12-02 (owner): New = released this week (release date, not download date) AND only from manga I am reading.
    val weekChapters = recent.filter { r ->
        val at = r.optLong("at")
        val atMs = if (at in 1..99_999_999_999L) at * 1000 else at
        RandomPick.mangaIsNew(r.optString("published"), atMs)
    }
    val unreadWeek = weekChapters.filter { r ->
        val iid = r.optString("iid")
        val mid = r.optString("mid")
        val sr = allSeries.firstOrNull { it.optString("mid") == mid || it.optString("id") == mid }
        val status = sr?.optString("status").orEmpty().ifBlank {
            state?.optJSONArray("following").objects().firstOrNull { it.optString("id") == mid }?.optString("status").orEmpty()
        }
        (iid.isBlank() || !places.isRead(iid)) &&
            RandomPick.mangaBeingRead(status, sr?.optJSONArray("items").objects().map { it.optString("iid") }, places::isStarted)
    }
    // 2026-11-23 (owner): series that still have saved chapters you haven't read, most unread first
    // 2026-12-18 (owner): plus every series tagged Reading, also when nothing of it is read (or saved) yet
    val unreadSeries = remember(allSeries, dl) {
        val shown = series.flatMap { listOf(it.optString("mid"), it.optString("id")) }.toSet()
        val notSaved = following.filter { it.optString("status") == "reading" && it.optString("id") !in shown }
            .map { JSONObject(it.toString()).put("mid", it.optString("id")) to 0 }
        series.mapNotNull { sr ->
            // 2026-12-02 (owner): only series I have started (>= 1 read chapter) that still have chapters to read;
            // series where nothing is read yet are not "unread" here (they are in New / the shelf).
            val n = RandomPick.mangaUnreadCount(sr, sr.optString("status"), places::isStarted, places::isRead)
            if (n > 0) sr to n else null
        }.plus(notSaved).sortedWith(compareByDescending<Pair<JSONObject, Int>> { lastReadAt(it.first) }.thenByDescending { it.second })
    }
    // New releases are grouped by mid; keep that grouping available to both the tab and the selection bar.
    val newSeriesRows = unreadWeek.groupBy { it.optString("mid") }.entries
        .sortedByDescending { e -> e.value.maxOf { it.optLong("at") } }.toList()
    fun newSeriesCard(mid: String, rows: List<JSONObject>): JSONObject =
        allSeries.firstOrNull { it.optString("mid") == mid }
            ?: JSONObject().put("id", mid).put("mid", mid).put("title", rows.firstOrNull()?.optString("title").orEmpty())
    // One row per series across all selectable tabs, so a selection made on one tab can still be acted on later.
    val allSelectableSeries = remember(library, state) {
        LinkedHashMap<String, JSONObject>().apply {
            (series + readSeries + following + unreadSeries.map { it.first } +
                newSeriesRows.map { newSeriesCard(it.key, it.value) }).forEach { s ->
                putIfAbsent(selection.key(s), s)
            }
        }.filterKeys { it.isNotBlank() }.values.toList()
    }
    val selectableRows = when (tab) {
        "find" -> if (term.length >= 2) emptyList() else orderedSeries
        "following" -> following
        "new" -> newSeriesRows.map { newSeriesCard(it.key, it.value) }
        "unread" -> unreadSeries.map { it.first }
        "read" -> readSeries
        else -> emptyList()
    }
    fun selectionTargets(): List<JSONObject> = allSelectableSeries.filter { selection.isSelected(it) }
    fun bulkStatus(status: String) {
        val mids = selectionTargets().mapNotNull { selection.key(it).takeIf { k -> k.isNotBlank() } }.distinct()
        if (mids.isEmpty()) return
        scope.launch {
            var ok = 0
            for (mid in mids) runCatching { Repo.mangaStatus(id, mid, status) }.onSuccess { ok++ }
            selection.clear()
            reload()
            msg = if (ok == mids.size) "Updated $ok series" else "Updated $ok of ${mids.size} series"
        }
    }
    fun bulkRemove(deleteFiles: Boolean) {
        val targets = selectionTargets()
        if (targets.isEmpty()) return
        busy = true
        msg = "Removing ${targets.size} series…"
        scope.launch {
            var ok = 0
            for (s in targets) {
                val mid = selection.key(s)
                if (mid.isBlank()) continue
                runCatching { withTimeout(180_000) { Repo.mangaRemove(id, mid, deleteFiles) } }.onSuccess { ok++ }
            }
            selection.clear()
            reload()
            msg = if (ok == targets.size) "Removed $ok series" else "Removed $ok of ${targets.size} series"
            busy = false
        }
    }
    val onPhone = remember(dl, chapters, series, recent) {
        (chapters.asSequence() + recent.asSequence() +
            series.asSequence().flatMap { it.optJSONArray("items").objects().asSequence() })
            .map { it.optString("iid") }
            .filter { it.isNotBlank() && OfflineBooks.has(ctx, id, it) }.toSet()
    }

    /** One downloaded series as a cover card. Used in the grid and, stretched, in the list. */
    @Composable
    fun SeriesCard(s: JSONObject, selectable: Boolean = true) {
        val items = s.optJSONArray("items").objects()
        val next = nextUnread(items)
        Panel {
            Column(if (selectable) Modifier.fillMaxWidth().selectionClickable(selection, s, onClick = { openSeries(s) })
                   else Modifier.fillMaxWidth().clickable { openSeries(s) }) {
                Box {
                    MangaCover(id, coverKey(s), nameOf(s), Modifier.fillMaxWidth())
                    if (selectable && selection.active) SelectionBadge(selection.isSelected(s), Modifier.align(Alignment.TopEnd).padding(4.dp))
                    else {
                        // 2026-12-06 (idea 4): unread chapters and how far you are, on the cover
                        val readN = items.count { places.isRead(it.optString("iid")) }
                        UnreadBadge(if (items.any { places.isStarted(it.optString("iid")) }) items.size - readN else 0, Modifier.align(Alignment.TopEnd).padding(5.dp))   // only for started series
                        ProgressRing(if (items.isEmpty()) 0f else readN / items.size.toFloat(), Modifier.align(Alignment.BottomStart).padding(5.dp))
                    }
                }
                Spacer(Modifier.height(6.dp))
                Text(nameOf(s), fontSize = 12.sp, color = P.text, maxLines = 2,
                    overflow = TextOverflow.Ellipsis, fontWeight = FontWeight.SemiBold)
                Lbl("${s.optInt("chapters").takeIf { it > 0 } ?: (s.optJSONArray("items")?.length() ?: 0)} chapter(s) saved" +
                    if (s.optString("status") == "reading") " · Reading" else "", mono = true)
            }
            if (next != null) {
                Spacer(Modifier.height(4.dp))
                HlButton("Continue · Ch ${next.optString("chapter")}", small = true, fill = true) {
                    if (selectable && selection.active) selection.toggle(s)
                    else read(savedChapter(next), s.optString("mid").ifBlank { s.optString("id") })
                }
            }
        }
    }

    /** The same series in a single row: a small cover, title, chapter count and a Continue button. */
    @Composable
    fun SeriesRow(s: JSONObject, selectable: Boolean = true) {
        val items = s.optJSONArray("items").objects()
        val next = nextUnread(items)
        val smid = s.optString("mid").ifBlank { s.optString("id") }
        // 2026-12-06 (owner pick): swipe right = Reading, left = Archive (long storage)
        SwipeRow(right = if (selectable && !selection.active) "Reading" to { setStatus(smid, "reading") } else null,
            left = if (selectable && !selection.active) "Archive" to { setStatus(smid, "read") } else null) {
        Panel {
            Row(if (selectable) Modifier.fillMaxWidth().selectionClickable(selection, s, onClick = { openSeries(s) })
                else Modifier.fillMaxWidth().clickable { openSeries(s) },
                verticalAlignment = Alignment.CenterVertically) {
                Box {
                    MangaCover(id, coverKey(s), nameOf(s), Modifier.width(52.dp))
                    if (selectable && selection.active) SelectionBadge(selection.isSelected(s), Modifier.align(Alignment.TopEnd).padding(2.dp))
                }
                Spacer(Modifier.width(10.dp))
                Column(Modifier.weight(1f)) {
                    PanelHead(nameOf(s), "${s.optInt("chapters").takeIf { it > 0 } ?: (s.optJSONArray("items")?.length() ?: 0)} chapter(s) saved", P.acc, small = true)
                    Lbl(if (selectable && selection.active) "Tap to select" else "Tap to see chapters", mono = true)
                }
                if (next != null) HlButton("Continue", small = true) {
                    if (selectable && selection.active) selection.toggle(s)
                    else read(savedChapter(next), s.optString("mid").ifBlank { s.optString("id") })
                }
            }
        }
        }
    }

    // 2026-12-08 (owner: "a page to see only the downloaded mangas, and a button to delete from the phone"): every series
    // with chapters kept on this phone, built from the phone's own copies (the same shelf the offline mode shows)
    // 2026-12-09 (owner: "there are downloads but it shows 0 chapters saved"): a follow's count falls back to the
    // library's chapters, then to the chapters on this phone (the follow list's own count is missing offline)
    val savedCounts = remember(library, phoneShelf) {
        val m = HashMap<String, Int>()
        (library?.optJSONArray("series").objects() + phoneShelf).forEach { s ->
            val n = s.optJSONArray("items")?.length() ?: s.optInt("chapters")
            for (k in listOf(s.optString("mid"), s.optString("id"), s.optString("title").lowercase())) if (k.isNotBlank()) m[k] = maxOf(m[k] ?: 0, n)
        }
        m
    }
    fun savedOf(m: JSONObject): Int = m.optInt("chapters").takeIf { it > 0 }
        ?: listOf(m.optString("id"), m.optString("mid"), m.optString("title").lowercase()).firstNotNullOfOrNull { savedCounts[it] } ?: 0
    // 2026-12-17 (owner: "when I remove one manga the app freezes until the chapters are all deleted"; "Remove all"
    // crashed): the files were deleted on the main thread (3747 chapters for Remove all), long enough for Android to
    // close the app. The deleting now runs in the background in an app-wide scope (leaving the page doesn't stop it),
    // with a running count; the shelf refreshes once at the end.
    var phoneRemoving by remember { mutableStateOf(false) }
    fun removeFromPhone(list: List<JSONObject>) {
        if (phoneRemoving || list.isEmpty()) return
        phoneRemoving = true
        val names = list.map { nameOf(it) }
        // 2026-12-19: one job for all of it. Its progress line is its own small text: writing it into `msg` drew the page again
        // (and sorted every series again) for each batch.
        OfflineBulk.run(ctx, "Removing from this phone", { msg = it; phoneRemoving = false; dl++ }) { say ->
            val iids = list.flatMap { series -> series.optJSONArray("items").objects().map { it.optString("iid") } }.filter { it.isNotBlank() }.distinct()
            OfflineMedia.removeMany(ctx, iids.mapNotNull { OfflineMedia.entry(ctx, id, "manga", it)?.key })
            val n = OfflineBooks.removeMany(ctx, iids.filter { OfflineBooks.has(ctx, id, it) }.map { id to it }) { i, t -> say("Removing from this phone… $i of $t.") }
            when {
                n == 0 && names.size == 1 -> "Nothing of ${names[0]} was on this phone."
                names.size == 1 -> "Removed $n chapter(s) of ${names[0]} from this phone."
                else -> "Removed $n chapter(s) of ${names.size} series from this phone."
            }
        }
    }
    /** Removing asks first, and says how many chapters exist nowhere else. */
    fun askRemoveFromPhone(what: String, list: List<JSONObject>) {
        if (phoneRemoving) return
        scope.launch {
            msg = "Checking what the server has…"
            val only = mangaOnlyHere(ctx, id, list)
            msg = null
            confirm.ask(mangaRemoveQuestion(what, listOf(only))) { removeFromPhone(list) }
        }
    }
    /** The downloaded shelf: a grid of series tiles, or a compact list. */
    @Composable
    fun ColumnScope.SeriesShelf(rows: List<JSONObject>, header: @Composable () -> Unit = {}) {
        // 2026-11-22: the header (Continue reading + the shelf title) scrolls WITH the tiles; pinned above them it
        // left the grid a small window where tiles looked cut off and overlapping.
        if (grid) {
            LazyVerticalGrid(GridCells.Adaptive(minSize = 140.dp), Modifier.weight(1f), state = shelfGrid,
                verticalArrangement = Arrangement.spacedBy(10.dp), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                item(span = { androidx.compose.foundation.lazy.grid.GridItemSpan(maxLineSpan) }, key = "hdr") { Column { header() } }
                gridItems(rows, key = { it.optString("id") }) { s -> SeriesCard(s) }
            }
        } else {
            LazyColumn(Modifier.weight(1f), state = shelfList, verticalArrangement = Arrangement.spacedBy(8.dp)) {
                item(key = "hdr") { Column { header() } }
                itemsSafe(rows, key = { it.optString("id") }) { s -> SeriesRow(s) }
            }
        }
    }

    // 2026-11-23 (owner): opening a series or switching tabs fades in instead of jumping
    // 2026-12-23: three parts in functions of their own, and proguard-rules.pro keeps them apart. As one function the release
    // build needed more than 256 registers; the code shrinker (R8) then writes code Android refuses, and the app closes at once.
    @Composable fun androidx.compose.foundation.layout.ColumnScope.SeriesPart() {
            // ---- chapters of one series (downloaded from disk, or the online feed when following)
            val s = opened ?: return
            val sMid = s.optString("mid").ifBlank { s.optString("id") }
            val sStatus = s.optString("status").ifBlank {
                following.firstOrNull { it.optString("id") == sMid }?.optString("status").orEmpty()
            }
            val sReading = sStatus == "reading"
            // owner 2026-11-29: the title and five buttons shared one row and overflowed. Title alone, then one
            // sideways-scrolling row of actions, plus "More like this".
            // 2026-12-01 (owner: "add book status to chapter view, kinda like MangaDex"): cover, author, rating,
            // follows, publication status + year, tags and the description, from /v1/manga/{mid}/details.
            var info by remember(sMid) { mutableStateOf<JSONObject?>(null) }
            LaunchedEffect(sMid) { if (sMid.isNotBlank()) info = runCatching { Repo.mangaDetails(id, sMid) as? JSONObject }.getOrNull() }
            // owner 2026-11-29 (English only): other-language rows that are not saved here are not offered
            val readTick = dl   // redraw the Unread filter when the reading state reloads (2026-11-30)
            val shownChapters = chapters.filter { c -> readTick >= 0 && c.optBoolean("have") || c.optString("lang").let { it.isBlank() || it.startsWith("en") } }.filter { c ->
                val iid = c.optString("iid")
                when (chapterFilter) {
                    "saved" -> c.optBoolean("have")
                    "phone" -> c.optString("iid") in onPhone   // 2026-12-08 (M1: "On phone" filter)
                    "unread" -> c.optBoolean("have") && (iid.isBlank() || !places.isRead(iid))
                    else -> true
                }
            }.filter { c ->
                val t = chapterQ.trim()
                t.isBlank() || c.optString("chapter").contains(t, true) || c.optString("title").contains(t, true)
            }.sortedBy { it.optString("chapter").toDoubleOrNull() ?: Double.MAX_VALUE }.let { if (newestFirst) it.reversed() else it }
            var menuFor by remember { mutableStateOf<JSONObject?>(null) }
            menuFor?.let { c ->
                val iid = c.optString("iid")
                androidx.compose.material3.AlertDialog(onDismissRequest = { menuFor = null },
                    title = { Text("Ch ${c.optString("chapter")}") }, text = {
                        Column {
                            TextButton(onClick = { menuFor = null; markReadTo(c) }) { IconText("✓ Mark read up to here") }
                            TextButton(onClick = { menuFor = null; offlineChapter(s, c) }) {
                                Text(if (iid in onPhone) "Remove the phone copy" else "↓ Keep on this phone")
                            }
                            if (places.isStarted(iid)) TextButton(onClick = {
                                menuFor = null; places.setUnread(iid); scope.launch { places.save() }; dl++
                            }) { Text("Mark unread") }
                        }
                    }, confirmButton = {}, dismissButton = { TextButton(onClick = { menuFor = null }) { Text("Close") } })
            }
            val chapterState = rememberNavListState("manga:chapters:$id:$sMid")
            // idea 13 (2026-12-07): a light tick in the hand each time a chapter passes while scrolling
            LaunchedEffect(chapterState) {
                androidx.compose.runtime.snapshotFlow { chapterState.firstVisibleItemIndex }.collect { if (chapterState.isScrollInProgress) Haptics.tick() }
            }
            // 2026-12-08 (owner pick M1 "Continue first", Orbit Previews V): cover + title + facts + status chips, one big
            // Continue card (time left, progress, Read + More), filter chips, then compact rows grouped by volume (or by tens
            // when the site gives no volumes). Description and tags open from the title; everything else is under "More".
            val sk = s.optString("mid").ifBlank { s.optString("id") }
            val asc = chapters.filter { it.optBoolean("have") && it.optString("iid").isNotBlank() }
                .sortedBy { it.optString("chapter").toDoubleOrNull() ?: Double.MAX_VALUE }
            fun isRead(c: JSONObject): Boolean = c.optString("iid").let { it.isNotBlank() && places.isRead(it) }
            val readTick2 = dl
            val nextUp = remember(asc, readTick2) { asc.firstOrNull { c -> runCatching { places.pos(c.optString("iid")) }.getOrNull() != null && !isRead(c) } ?: asc.firstOrNull { !isRead(it) } }
            val unreadN = asc.count { !isRead(it) }
            val phoneN = asc.count { it.optString("iid") in onPhone }
            var showFind by remember(sMid) { mutableStateOf(chapterQ.isNotBlank()) }
            val saved = likes.firstOrNull { it.optString("id") == sMid || it.optString("key") == sMid }
            fun toList(chapterRow: Int = 1) { scope.launch { chapterState.animateScrollToItem(chapterRow) } }
            val scrolled by remember { androidx.compose.runtime.derivedStateOf { chapterState.firstVisibleItemIndex > 0 } }
            // 2026-12-23 (owner, preview approved): laid out like Atsu - see MangaPage.kt
            MangaTop(if (scrolled) MangaFacts.titles(info, s.optString("title"), s.optString("title_en")).first else "", { if (!back()) nav.popBackStack() },
                onFind = { showFind = !showFind; if (!showFind) chapterQ = "" else toList() }) { close ->
                @Composable fun item(t: String, go: () -> Unit) = MangaMenuItem(t) { close(); go() }
                fun like(status: String) { val m = JSONObject(s.toString()).put("id", sMid); info?.let { d -> listOf("cover", "url", "source").forEach { k -> if (m.optString(k).isBlank()) m.put(k, d.optString(k)) } }
                    if (saved == null) saveLike(m, status) else if (saved.optString("status") == status) removeLike(saved) else changeLike(saved, status) }
                if (sMid.isNotBlank()) {
                    item(if (saved?.optString("status") == "liked") "Remove from Liked" else "Like") { like("liked") }
                    item(if (saved?.optString("status") == "want") "Remove from Want to read" else "Want to read") { like("want") }
                }
                if (sMid.isNotBlank()) item("Get all chapters") {
                    busy = true; msg = "Fetching every chapter of ${s.optString("title")} in the background…"
                    scope.launch { runCatching { Repo.mangaDownloadAll(id, sMid) }.onSuccess { msg = "Backfill started — check progress on the Manga page." }
                        .onFailure { msg = it.message ?: "Could not start the backfill" }; busy = false }
                }
                item("Save unread on this phone") { offlineAll(s, unreadOnly = true) }
                item("Save all on this phone") { offlineAll(s) }
                if (sMid.isNotBlank() && !PhoneOnly.isPhone(id)) {
                    val on = sMid in relayMids
                    item(if (on) "📲 Relay to phone: ON (tap to stop)" else "📲 Relay to phone (server deletes its copy once the phone has it)") {
                        scope.launch {
                            runCatching { Repo.mangaRelaySet(id, sMid, !on) }.onSuccess {
                                relayMids = if (on) relayMids - sMid else relayMids + sMid
                                msg = if (on) "Relay off: chapters of ${s.optString("title")} stay on the server."
                                else "Relay on: new chapters of ${s.optString("title")} come to this phone, then the server deletes its copy."
                                if (!on) offlineAll(s)
                            }.onFailure { msg = friendlyError(it) }
                        }
                    }
                }
                if (phoneN > 0) item("Remove from this phone ($phoneN)") {
                    val mine = phoneShelf.filter { p -> p.optString("mid") == sMid || MangaOpen.norm(p.optString("title")) in listOf(s.optString("title"), nameOf(s)).map(MangaOpen::norm) }
                    val kept = JSONObject(s.toString()).put("items", JSONArray(asc.filter { it.optString("iid") in onPhone }))
                    askRemoveFromPhone("Remove ${nameOf(s)} from this phone?", if (asc.any { it.optString("iid") in onPhone }) listOf(kept) else mine)
                }
                if (sMid.isNotBlank()) item(if (sStatus == "read") "Restore from long storage" else "Archive (read)") { setStatus(sMid, if (sStatus == "read") "to_read" else "read") }
                item("Remove") { removing = s }
            }
            if (offlineShelf) Text("No connection to the server - showing manga kept on this phone.", fontSize = 12.sp, color = P.acc)
            LazyColumn(Modifier.weight(1f), state = chapterState, verticalArrangement = Arrangement.spacedBy(2.dp)) {
                item(key = "series-hdr") { Column(verticalArrangement = Arrangement.spacedBy(14.dp)) {
                    MangaHead(id, sMid, s.optString("title"), s.optString("title_en"), info, chapters.size) {
                        RateButtons(id, "manga", sMid.ifBlank { nameOf(s) }, nameOf(s))
                    }
                    // where you are in it
                    val np = nextUp?.let { runCatching { places.pos(it.optString("iid")) }.getOrNull() }
                    if (asc.isNotEmpty()) Column(verticalArrangement = Arrangement.spacedBy(7.dp)) {
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            Text(if (nextUp == null) "All read" else "Ch ${nextUp.optString("chapter").ifBlank { "?" }}" + (if (np != null) " · page ${np.optInt("i", 0) + 1}" else " · not started"),
                                fontSize = 13.5.sp, fontWeight = FontWeight.SemiBold, color = P.text, modifier = Modifier.weight(1f), maxLines = 1, overflow = TextOverflow.Ellipsis)
                            (ReadingPace.seriesLabel(unreadN) ?: if (unreadN > 0) "$unreadN chapter${if (unreadN == 1) "" else "s"} left" else null)?.let { Text(it, fontSize = 13.sp, color = P.acc, maxLines = 1, overflow = TextOverflow.Ellipsis) }
                        }
                        if (nextUp != null) Box(Modifier.fillMaxWidth().height(4.dp).clip(RoundedCornerShape(3.dp)).background(P.mute.copy(alpha = .25f))) {
                            Box(Modifier.fillMaxWidth((np?.optDouble("f", 0.0)?.toFloat() ?: 0f).coerceIn(0f, 1f)).height(4.dp).background(P.acc)) }
                    }
                    chapterNote?.let { Text(it, fontSize = 12.sp, color = P.acc) }
                    if (busy) Lbl("Working…", color = P.acc)
                    OfflineBulkNote()
                    msg?.let { Text(it, fontSize = 12.sp, color = P.text) }
                } }
                item(key = "chapters-hdr") { Column(Modifier.padding(top = 12.dp), verticalArrangement = Arrangement.spacedBy(9.dp)) {
                    Text("Chapters", fontSize = 16.sp, fontWeight = FontWeight.SemiBold, color = P.text)
                    Row(Modifier.fillMaxWidth().sideScroll(), horizontalArrangement = Arrangement.spacedBy(6.dp), verticalAlignment = Alignment.CenterVertically) {
                        HlChip("Unread $unreadN", chapterFilter == "unread") { chapterFilter = "unread" }
                        HlChip(if (phoneN > 0) "On phone $phoneN" else "On phone", chapterFilter == "phone") { chapterFilter = "phone" }
                        HlChip("All", chapterFilter == "all") { chapterFilter = "all" }
                        HlChip(if (newestFirst) "↓ Newest" else "↑ Oldest", false) { newestFirst = !newestFirst; mangaUiPrefs.edit().putBoolean("newest_first", newestFirst).apply() }
                    }
                    if (showFind) OutlinedTextField(chapterQ, { chapterQ = it }, singleLine = true, label = { Text("Chapter number or title") }, modifier = Modifier.fillMaxWidth())
                    if (shownChapters.isEmpty() && !busy) Hint(if (chapters.isEmpty()) "No chapter of this series is saved on the server or this phone. ⋮ › Get all chapters looks for them on every manga site." else "No chapters match this filter.")
                } }
                // compact rows, grouped
                var lastGroup = ""
                var groupN = 0
                shownChapters.forEach { c ->
                    val num = c.optString("chapter").toDoubleOrNull()
                    val group = c.optString("volume").takeIf { it.isNotBlank() && it != "null" }?.let { "Volume $it" }
                        ?: num?.let { val lo = ((num.toInt() - 1).coerceAtLeast(0) / 10) * 10 + 1; "Ch $lo–${lo + 9}" } ?: "Extras"
                    if (group != lastGroup) { lastGroup = group; groupN++; item(key = "g:$groupN:$group") {
                        Text(group.uppercase(), fontSize = 11.sp, letterSpacing = 1.2.sp, fontWeight = FontWeight.SemiBold, color = P.acc2, modifier = Modifier.padding(start = 4.dp, top = 12.dp, bottom = 2.dp)) } }
                    item(key = c.optString("id") + c.optString("iid")) {
                        val have = c.optBoolean("have")
                        val iid = c.optString("iid")
                        val pos = if (iid.isBlank()) null else runCatching { places.pos(iid) }.getOrNull()
                        val read = have && isRead(c)
                        val started = !read && (pos?.optDouble("f", 0.0) ?: 0.0) >= 0.01   // only opened: looks unread, no "0%"
                        val pct = fetching[iid]
                        val now = nextUp?.optString("iid") == iid && iid.isNotBlank()
                        val fresh = MangaInfo.dateLabel(c)?.let { it == "today" || it == "yesterday" } == true
                        Row(Modifier.fillMaxWidth().clip(RoundedCornerShape(12.dp)).background(if (now) P.acc.copy(alpha = .16f) else Color.Transparent)
                            .combinedClickableCompat(onClick = { if (have && iid.isNotBlank()) read(c, sk) }, onLongClick = { if (have) menuFor = c })
                            .padding(horizontal = 12.dp, vertical = 10.dp), verticalAlignment = Alignment.CenterVertically) {
                            Text(c.optString("chapter").ifBlank { "Ex" }, fontSize = 15.sp, fontWeight = FontWeight.Bold, maxLines = 1, overflow = TextOverflow.Ellipsis,
                                color = when { read -> P.mute; now || fresh -> P.acc; else -> P.text }, modifier = Modifier.width(52.dp))
                            Text(buildAnnotatedString {
                                append(c.optString("title").removeSuffix(".cbz").replace(Regex("^Ch\\s*[0-9.]+\\s*[-–]?\\s*"), "").ifBlank { "Chapter ${c.optString("chapter")}" })
                                if (fresh && !read) withStyle(SpanStyle(color = P.acc, fontSize = 12.sp)) { append(" · new") }
                                if (MangaInfo.isFinal(c, info, chapters)) withStyle(SpanStyle(color = P.acc, fontSize = 11.sp, fontWeight = FontWeight.Bold)) { append("  END") }
                            }, fontSize = 14.sp, color = if (read) P.mute else P.text, maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f))
                            Spacer(Modifier.width(8.dp))
                            when {
                                pct != null -> Text("${(pct * 100).toInt()}%", fontSize = 12.sp, color = P.acc)
                                !have -> Text("Get", fontSize = 12.sp, color = P.acc, fontWeight = FontWeight.SemiBold, modifier = Modifier.clip(RoundedCornerShape(8.dp)).clickable(enabled = !busy) {
                                    busy = true; msg = "Downloading chapter ${c.optString("chapter")}…"
                                    scope.launch { try {
                                        val body = JSONObject().put("id", c.optString("id")).put("chapter", c.optString("chapter")).put("title", c.optString("title"))
                                        runCatching { withTimeout(120_000) { Repo.mangaDownload(id, s.optString("id"), body) } }
                                            .onSuccess { msg = "Saved. Tap it to read."; openSeries(s); reload() }.onFailure { msg = it.message ?: "Could not download that chapter" }
                                    } finally { busy = false } } }.padding(horizontal = 8.dp, vertical = 4.dp))
                                started -> Text("${((pos!!.optDouble("f", 0.0)) * 100).toInt()}%", fontSize = 12.sp, color = P.acc)
                                read -> IconText("✓", color = P.mute, iconSize = 15.dp)
                                iid in onPhone -> IconText("📱", color = P.mute, iconSize = 15.dp)
                                else -> MangaInfo.dateLabel(c)?.let { Text(it, fontSize = 12.sp, color = P.mute) }
                            }
                        }
                    }
                }
                item(key = "series-end") { Column(Modifier.padding(top = 18.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                    if (sMid.isNotBlank() && !PhoneOnly.isPhone(id)) MissingWhy(id, sMid)
                    SimilarRow(id, "manga", s.optString("title").ifBlank { nameOf(s) }, nav, onOpenManga = { nextMid, _ -> similarMid = nextMid })
                    info?.optString("source_name")?.takeIf { it.isNotBlank() }?.let { Hint("Details come from $it.") }
                } }
            }
            MangaBar(if (sMid.isBlank()) "" else if (sStatus == "read") "Archived" else if (sReading) "Reading" else "To read",
                { if (sStatus == "read") msg = "Archived. ⋮ › Restore brings it back to the shelf." else setStatus(sMid, if (sReading) "to_read" else "reading") },
                { toList() },
                if (asc.isEmpty()) "Nothing to read yet" else if (nextUp == null) "Read again"
                    else (if (runCatching { places.pos(nextUp.optString("iid")) }.getOrNull() != null) "Continue " else "Read Ch ") + nextUp.optString("chapter"),
                asc.isNotEmpty()) { (nextUp ?: asc.firstOrNull())?.let { read(it, sk) } }
    }
    @Composable fun androidx.compose.foundation.layout.ColumnScope.TabPart() {
        when (tab) {
            "find" -> {
                // One search bar: local series first, MangaDex second (owner request - like the book search).
                // 2026-11-23 (owner): the bar opens the search screen (For you, Popular, yours + MangaDex)
                SearchLauncher("Search manga — yours first, then every site") { nav.navigate("search/${Uri.encode(id)}/manga") }
                if (searching) Lbl("Searching…", color = P.acc)
                Spacer(Modifier.height(4.dp))
                Row(Modifier.fillMaxWidth().sideScroll(),
                    horizontalArrangement = Arrangement.spacedBy(6.dp), verticalAlignment = Alignment.CenterVertically) {
                    HlChip("Grid", grid) { grid = true }
                    HlChip("List", !grid) { grid = false }
                    listOf("recent" to "Last read", "new" to "Newest", "next" to "Next chapter", "az" to "A–Z", "za" to "Z–A").forEach { (k, label) ->
                        HlChip(label, sort == k) { sort = k; mangaUiPrefs.edit().putString("sort", k).apply() }
                    }
                    HlButton("Import a list…", small = true) { importOpen = true; importMsg = null }
                }
                Spacer(Modifier.height(6.dp))
                if (library == null) {   // first load: say what is loading, then show tiles when the shelf arrives
                    Lbl("Loading your downloaded manga…", color = P.mute)
                    SkeletonPosters(3)
                }
                else if (term.length < 2) SeriesShelf(orderedSeries) {
                    if (continueReading.isNotEmpty()) {
                        Lbl("Continue reading", mono = true)
                        Row(Modifier.fillMaxWidth().sideScroll(),
                            horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            continueReading.forEach { (s, c, _) ->
                                val iid = c.optString("iid")
                                val p = places.pos(iid)
                                Box(Modifier.width(180.dp)) {
                                    Panel(onClick = { read(c, s.optString("mid").ifBlank { s.optString("id") }) }) {
                                        PanelHead(s.optString("title"), "CONTINUE", small = true)
                                        Text("Ch ${c.optString("chapter")} ${c.optString("title")}".trim(), fontSize = 12.sp,
                                            color = P.text, maxLines = 1, overflow = TextOverflow.Ellipsis)
                                        Lbl("${((p?.optDouble("f", 0.0) ?: 0.0) * 100).toInt()}% · page ${(p?.optInt("i", 0) ?: 0) + 1}", mono = true)
                                    }
                                }
                            }
                        }
                        Spacer(Modifier.height(8.dp))
                    }
                    Lbl("All downloaded manga (${series.size})", mono = true)
                    if (series.isEmpty()) EmptyArt(EmptyKind.BOX, "No manga yet", "Search above and follow a series, or import a MangaDex list.")
                } else {
                    // Owner request 2026-11-21: one scroll — anything already downloaded shows at the top,
                    // then you keep scrolling to find the same title (or new ones) on MangaDex.
                    LazyColumn(Modifier.weight(1f), state = rememberNavListState("manga:list2:$id:$tab"), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        item {
                            Lbl("On your computer · ${localHits.size} — shown first", mono = true)
                            if (localHits.isEmpty()) Hint("No local match yet — keep scrolling for online results.")
                        }
                        if (grid) {
                            itemsSafe(localHits.chunked(2), key = { c -> c.firstOrNull()?.optString("id").orEmpty() }) { c ->
                                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                    c.forEach { s -> Box(Modifier.weight(1f)) { SeriesCard(s, selectable = false) } }
                                }
                            }
                        } else {
                            itemsSafe(localHits, key = { it.optString("id") }) { s -> SeriesRow(s, selectable = false) }
                        }
                        item {
                            Lbl("More online (MangaDex) · ${onlineHits.size}" +
                                if (searching) " · searching…" else " — keep scrolling", mono = true)
                            if (onlineHits.isEmpty() && !searching) EmptyArt(EmptyKind.SEARCH, "Nothing found online", "Try the Japanese or English title.")
                        }
                        itemsSafe(onlineHits, key = { it.optString("id") }) { m ->
                            val mid = m.optString("id")
                            val already = following.any { it.optString("id") == mid }
                            Panel(onClick = { nav.navigate("mangadetail/${Uri.encode(id)}/${Uri.encode(mid)}") }) {
                                Row(Modifier.fillMaxWidth()) {
                                    val cover = m.optString("cover")
                                    if (cover.isNotBlank()) ArrWebPoster(cover, m.optString("title"), Modifier.width(72.dp).aspectRatio(2f / 3f))
                                    else MangaCover(id, mid, m.optString("title"), Modifier.width(72.dp))
                                    Spacer(Modifier.width(8.dp))
                                    Column(Modifier.weight(1f)) {
                                        val english = m.optString("title_sub")
                                        PanelHead(m.optString("title_top").ifBlank { m.optString("title") }, listOfNotNull(
                                            english.ifBlank { null }, m.optString("year").ifBlank { null }, m.optString("status").ifBlank { null },
                                            m.optString("chapters").ifBlank { null }?.let { "$it chapters" }).joinToString(" · "), P.acc)
                                        val syn = m.optString("synopsis")
                                        if (syn.isNotBlank()) Text(syn, fontSize = 11.sp, color = P.mute, maxLines = 2, overflow = TextOverflow.Ellipsis)
                                        Spacer(Modifier.height(4.dp))
                                        Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                                            HlButton("Details", small = true) {
                                                nav.navigate("mangadetail/${Uri.encode(id)}/${Uri.encode(mid)}")
                                            }
                                            val savedLike = likes.firstOrNull { it.optString("key") == likeKey(m) }
                                            HlButton(if (savedLike != null) "♥ Saved" else "♡ Save", small = true) {
                                                saveLike(m, if (savedLike?.optString("status") == "want") "want" else "liked")
                                            }
                                            if (already) {
                                                HlButton("Chapters", small = true) {
                                                    openSeries(following.first { it.optString("id") == mid })
                                                }
                                            } else {
                                                HlButton("Follow & download", small = true, enabled = !busy) {
                                                    busy = true
                                                    msg = "Following ${m.optString("title")} — downloading every chapter on the computer…"
                                                    scope.launch {
                                                        try {
                                                            runCatching { withTimeout(120_000) {
                                                                // 2026-12-18 (I9): just pressing the button uses the source with the best
                                                                // translation (the same pick as the details page); the tapped one if none answer
                                                                val best = runCatching { withTimeout(30_000) { Repo.mangaSources(id, m.optString("title")) } }
                                                                    .getOrNull()?.optString("best").orEmpty()
                                                                Repo.mangaFollow(id, best.ifBlank { mid }, m.optString("title"), m.optString("cover"))
                                                            } }.onSuccess {
                                                                msg = "Following now. Every chapter is downloading. Tag it Reading in Following to get new-chapter notices."
                                                                reload()
                                                            }.onFailure { msg = it.message ?: "Could not follow that series" }
                                                        } finally {
                                                            busy = false
                                                        }
                                                    }
                                                }
                                            }
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            }
            "following" -> {
                // 2026-11-22 (owner: "most mangas still have only the last 20 chapters"): backfill every series
                var backfill by remember { mutableStateOf<JSONObject?>(null) }
                LaunchedEffect(id) {
                    while (true) {
                        backfill = runCatching { Repo.mangaBackfillStatus(id) }.getOrNull()
                        delay(if (backfill?.optBoolean("running") == true) 4000 else 30000)
                    }
                }
                Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                HlButton("Get every missing chapter", small = true, fill = true, enabled = backfill?.optBoolean("running") != true) {
                    scope.launch {
                        runCatching { Repo.mangaBackfill(id) }
                            .onSuccess { backfill = it; msg = "Getting every missing chapter, a couple of series at a time." }
                            .onFailure { msg = friendlyError(it) }
                    }
                }
                HlButton("Check now", small = true, enabled = !busy) {
                    busy = true
                    scope.launch {
                        try {
                            runCatching { Repo.mangaCheck(id) }
                                .onSuccess { r -> msg = if (r?.optInt("new", 0) ?: 0 > 0)
                                    "New chapters downloaded — find them under New." else "No new chapters." }
                                .onFailure { msg = it.message ?: "Could not check for chapters" }
                            reload()
                        } finally {
                            busy = false
                        }
                    }
                }
                }
                backfill?.let { f ->
                    if (f.optBoolean("running")) Lbl("Getting missing chapters: series ${f.optInt("done") + 1} of ${f.optInt("series")}" +
                        f.optString("current").takeIf { it.isNotBlank() }?.let { " · $it" }.orEmpty())
                    f.optString("stopped").takeIf { it.isNotBlank() }?.let { Text("Stopped: $it", fontSize = 12.sp, color = Bad) }
                }
                Spacer(Modifier.height(6.dp))
                if (following.isEmpty()) Hint("You aren't following anything yet. Search for a manga above and tap Follow & download.")
                LazyColumn(Modifier.weight(1f), state = rememberNavListState("manga:list3:$id:$tab"), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    itemsSafe(following, key = { it.optString("id") }) { m ->
                        Panel {
                            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                                Row(Modifier.weight(1f).selectionClickable(selection, m, onClick = { openSeries(m) })) {
                                    Box {
                                        MangaCover(id, m.optString("id"), m.optString("title"), Modifier.width(72.dp))
                                        if (selection.active) SelectionBadge(selection.isSelected(m), Modifier.align(Alignment.TopEnd).padding(3.dp))
                                    }
                                    Spacer(Modifier.width(8.dp))
                                    Column {
                                        PanelHead(m.optString("title"), savedOf(m).let { if (it > 0) "$it chapters saved" else "Not saved yet" }, P.acc)
                                        Lbl(if (selection.active) "Tap to select" else "Tap to see chapters, read, or download an older one", mono = true)
                                    }
                                }
                                val reading = m.optString("status") == "reading"
                                Column(verticalArrangement = Arrangement.spacedBy(3.dp),
                                    horizontalAlignment = Alignment.End) {
                                    HlButton(if (reading) "Reading" else "To read", small = true,
                                        enabled = !selection.active, color = if (reading) Good else null) {
                                        setStatus(m.optString("id"), if (reading) "to_read" else "reading")
                                    }
                                    HlButton("Remove", small = true, color = Bad, enabled = !selection.active) { removing = m }
                                }
                            }
                        }
                    }
                }
            }
            "new" -> {
                // 2026-11-23 (owner): new RELEASES of series you already have, one tile per series with how many
                // chapters are new and a Continue button - not a list of every chapter, not first downloads
                Lbl("New chapters of your manga from the past week that you haven't read yet.")
                val bySeries = newSeriesRows
                if (bySeries.isEmpty()) EmptyArt(EmptyKind.ORBIT, "You're up to date", "No new chapters from what you read this week.")
                LazyVerticalGrid(GridCells.Adaptive(minSize = 140.dp), Modifier.weight(1f), state = rememberNavGridState("manga:grid1:$id:$tab"),
                    verticalArrangement = Arrangement.spacedBy(10.dp), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                    gridItems(bySeries.toList(), key = { it.key }) { (mid, rows) ->
                        val sr = allSeries.firstOrNull { it.optString("mid") == mid }
                        val card = sr ?: newSeriesCard(mid, rows)
                        val first = rows.minByOrNull { it.optString("chapter").toDoubleOrNull() ?: Double.MAX_VALUE } ?: rows.first()
                        Panel {
                            Column(Modifier.fillMaxWidth().selectionClickable(selection, card, onClick = { sr?.let { openSeries(it) } })) {
                                Box {
                                    MangaCover(id, mid, rows.first().optString("title"), Modifier.fillMaxWidth())
                                    Text("${rows.size} new", fontSize = 11.sp, color = P.bg, fontWeight = FontWeight.Bold,
                                        modifier = Modifier.align(Alignment.TopEnd).padding(6.dp).clip(RoundedCornerShape(8.dp))
                                            .background(Good).padding(horizontal = 7.dp, vertical = 2.dp))
                                    if (selection.active) SelectionBadge(selection.isSelected(card),
                                        Modifier.align(Alignment.TopStart).padding(6.dp))
                                }
                                Spacer(Modifier.height(6.dp))
                                Text(sr?.let { nameOf(it) } ?: rows.first().optString("title"), fontSize = 12.sp, color = P.text,
                                    maxLines = 2, overflow = TextOverflow.Ellipsis, fontWeight = FontWeight.SemiBold)
                                Lbl("Ch " + rows.map { it.optString("chapter") }.sortedBy { it.toDoubleOrNull() ?: 0.0 }.joinToString(", ").take(40), mono = true)
                            }
                            Spacer(Modifier.height(4.dp))
                            HlButton("Continue · Ch ${first.optString("chapter")}", small = true, fill = true,
                                enabled = first.optString("iid").isNotBlank()) {
                                if (selection.active) selection.toggle(card) else read(first, mid)
                            }
                        }
                    }
                }
            }
            "unread" -> {
                Lbl("Manga tagged Reading or already started, with chapters left to read.")
                if (unreadSeries.isEmpty()) EmptyArt(EmptyKind.MANGA, "Nothing to read", "Series you tag Reading or have started show up here while they have unread chapters.")
                LazyVerticalGrid(GridCells.Adaptive(minSize = 140.dp), Modifier.weight(1f), state = rememberNavGridState("manga:grid2:$id:$tab"),
                    verticalArrangement = Arrangement.spacedBy(10.dp), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                    gridItems(unreadSeries, key = { it.first.optString("id") }) { (sr, n) ->
                        val next = nextUnread(sr.optJSONArray("items").objects())
                        Panel {
                            Column(Modifier.fillMaxWidth().selectionClickable(selection, sr, onClick = { openSeries(sr) })) {
                                Box {
                                    MangaCover(id, coverKey(sr), nameOf(sr), Modifier.fillMaxWidth())
                                    Text(if (n > 0) "$n unread" else "Not saved yet", fontSize = 11.sp, color = P.bg, fontWeight = FontWeight.Bold,
                                        modifier = Modifier.align(Alignment.TopEnd).padding(6.dp).clip(RoundedCornerShape(8.dp))
                                            .background(P.acc).padding(horizontal = 7.dp, vertical = 2.dp))
                                    if (selection.active) SelectionBadge(selection.isSelected(sr),
                                        Modifier.align(Alignment.TopStart).padding(6.dp))
                                }
                                Spacer(Modifier.height(6.dp))
                                Text(nameOf(sr), fontSize = 12.sp, color = P.text, maxLines = 2, overflow = TextOverflow.Ellipsis,
                                    fontWeight = FontWeight.SemiBold)
                            }
                            if (next != null) {
                                Spacer(Modifier.height(4.dp))
                                HlButton("Continue · Ch ${next.optString("chapter")}", small = true, fill = true) {
                                    if (selection.active) selection.toggle(sr)
                                    else read(savedChapter(next), sr.optString("mid").ifBlank { sr.optString("id") })
                                }
                            }
                        }
                    }
                }
            }
            "liked" -> {
                // Owner 2026-11-29: a place for series they like or want to read, with NO automatic download.
                Lbl("Saved on the computer · nothing here is downloaded or followed.", mono = true)
                if (likes.isEmpty()) EmptyArt(EmptyKind.HEART, "Nothing liked yet", "Tap ♡ Like or Want to read on a series page. Nothing is downloaded.")
                LazyColumn(Modifier.weight(1f), state = rememberNavListState("manga:list4:$id:$tab"), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    itemsSafe(likes, key = { it.optString("key") }) { s ->
                        val mid = s.optString("id")
                        val status = s.optString("status").ifBlank { "liked" }
                        Panel(onClick = { if (mid.isNotBlank()) nav.navigate("mangadetail/${Uri.encode(id)}/${Uri.encode(mid)}") }) {
                            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                                MangaCover(id, mid, s.optString("title"), Modifier.width(64.dp))
                                Spacer(Modifier.width(10.dp))
                                Column(Modifier.weight(1f)) {
                                    PanelHead(s.optString("title"), if (status == "want") "WANT TO READ" else "LIKED", P.acc)
                                    Text("No chapters downloaded — tap Details to follow if you want them.", fontSize = 11.sp,
                                        color = P.mute, maxLines = 2, overflow = TextOverflow.Ellipsis)
                                }
                            }
                            Spacer(Modifier.height(6.dp))
                            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                                HlButton(if (status == "liked") "♥ Liked" else "♡ Like", small = true,
                                    color = if (status == "liked") Bad else null) {
                                    if (status == "liked") removeLike(s) else changeLike(s, "liked")
                                }
                                HlButton(if (status == "want") "✓ Want to read" else "Want to read", small = true,
                                    color = if (status == "want") Good else null) {
                                    if (status == "want") removeLike(s) else changeLike(s, "want")
                                }
                            }
                        }
                    }
                }
            }
            "saved" -> {
                // 2026-11-23 (owner): pages saved with ☆ in the manga reader
                val chapterIndex = allSeries.flatMap { sr -> sr.optJSONArray("items").objects().map { it.optString("iid") to sr } }.toMap()
                val marks = places.root.getJSONObject("marks")
                val saved = marks.keys().asSequence().flatMap { iid ->
                    val arr = marks.optJSONArray(iid) ?: JSONArray()
                    (0 until arr.length()).mapNotNull { arr.optJSONObject(it) }.filter { it.optBoolean("manga") }
                        .map { Triple(iid, it, chapterIndex[iid]) }.asSequence()
                }.sortedByDescending { it.second.optLong("at") }.toList()
                if (saved.isEmpty()) EmptyArt(EmptyKind.MANGA, "No saved pages yet", "In the reader, tap ☆ at the top to save the page you're on.")
                LazyColumn(Modifier.weight(1f), state = rememberNavListState("manga:list5:$id:$tab"), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    itemsSafe(saved, key = { it.first + ":" + it.second.optInt("i") + ":" + it.second.optLong("at") }) { (iid, m, sr) ->
                        Row(Modifier.fillMaxWidth().clip(RoundedCornerShape(14.dp)).background(P.surf.copy(alpha = .62f)).clickable {
                            places.setPos(iid, m.optInt("i"), 0.01f)
                            scope.launch { places.save() }
                            val key = sr?.optString("mid").orEmpty().ifBlank { sr?.optString("id").orEmpty() }
                            val q = if (key.isBlank()) "" else "?series=${Uri.encode(key)}"
                            nav.navigate("read/${Uri.encode(id)}/manga/${Uri.encode(iid)}$q")
                        }.padding(12.dp), verticalAlignment = Alignment.CenterVertically) {
                            MangaCover(id, sr?.optString("id").orEmpty(), sr?.let { nameOf(it) } ?: m.optString("series"), Modifier.width(44.dp))
                            Spacer(Modifier.width(10.dp))
                            Column(Modifier.weight(1f)) {
                                Text(sr?.let { nameOf(it) } ?: m.optString("series"), fontSize = 14.sp, fontWeight = FontWeight.SemiBold,
                                    color = P.text, maxLines = 1, overflow = TextOverflow.Ellipsis)
                                Lbl("${m.optString("title")} · page ${m.optInt("i") + 1}")
                            }
                            Text("✕", color = P.mute, modifier = Modifier.clickable {
                                val arr = marks.optJSONArray(iid) ?: return@clickable
                                (0 until arr.length()).firstOrNull { arr.optJSONObject(it)?.optLong("at") == m.optLong("at") }?.let { arr.remove(it) }
                                scope.launch { places.save() }; dl++
                            }.padding(8.dp))
                        }
                    }
                }
            }
            "phone" -> {
                if (phoneShelf.isEmpty()) EmptyArt(EmptyKind.MANGA, "No manga on this phone", "Open a series › More › Save unread on this phone, or Settings › Take it with you › Download all manga.")
                else SeriesShelf(phoneShelf) {
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
                        Lbl("${phoneShelf.size} series · ${phoneShelf.sumOf { it.optJSONArray("items")?.length() ?: 0 }} chapters kept here", modifier = Modifier.weight(1f))
                        HlButton("Remove all", small = true, color = Bad) {
                            askRemoveFromPhone("Remove every manga chapter from this phone?", phoneShelf.toList())
                        }
                    }
                }
            }
            "read" -> {
                // Manual "long storage": finished series you tagged Read are kept here instead of cluttering Find.
                Lbl("Long storage · series you tagged Read. Nothing here is deleted; nothing here notifies you.", mono = true)
                if (readSeries.isEmpty()) EmptyArt(EmptyKind.BOX, "Nothing in long storage", "Open a series and tap Archive to move it here.")
                LazyColumn(Modifier.weight(1f), state = rememberNavListState("manga:list6:$id:$tab"), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    itemsSafe(readSeries, key = { it.optString("id") }) { s ->
                        Panel {
                            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                                Row(Modifier.weight(1f).selectionClickable(selection, s, onClick = { openSeries(s) })) {
                                    Box {
                                        MangaCover(id, s.optString("id"), s.optString("title"), Modifier.width(72.dp))
                                        if (selection.active) SelectionBadge(selection.isSelected(s), Modifier.align(Alignment.TopEnd).padding(3.dp))
                                    }
                                    Spacer(Modifier.width(8.dp))
                                    Column {
                                        PanelHead(s.optString("title"), "${s.optInt("chapters")} chapter(s) saved", P.acc)
                                        Lbl("Finished · in long storage", mono = true)
                                    }
                                }
                                HlButton("Restore", small = true, enabled = !selection.active) {
                                    setStatus(s.optString("mid").ifBlank { s.optString("id") }, "to_read")
                                }
                            }
                        }
                    }
                }
            }
            "settings" -> {
                Column(Modifier.weight(1f).verticalScroll(rememberScrollState()),
                    verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    // 2026-12-13 (owner: "use phone as storage as a setting, not just per manga")
                    if (!PhoneOnly.isPhone(id)) { GroupLbl("Phone as storage"); PhoneStorageSwitches(id, listOf("manga")) }
                    GroupLbl("Auto follower")
                    var rtlRead by remember { mutableStateOf(MangaNav.rtl(ctx) ?: (places.prefs.optString("mdir", "ltr") == "rtl")) }
                    SwitchRow("Right-to-left reading", if (rtlRead) "Tap the LEFT side or swipe right for the next page (Japanese order)"
                        else "Tap the RIGHT side or swipe left for the next page", rtlRead) { on ->
                        rtlRead = on
                        places.prefs.put("mdir", if (on) "rtl" else "ltr")
                        MangaNav.setRtl(ctx, on)
                        scope.launch { runCatching { places.save() } }
                    }
                    // Owner request 2026-11-22: some people don't want manga on Home's Continue row.
                    var showContinue by remember { mutableStateOf(ContinuePrefs.stored(id)) }
                    SwitchRow("Show manga in Home's Continue row", "Recent chapters appear alongside your books and films", showContinue) { on ->
                        showContinue = on
                        places.prefs.put("continue_manga", on)
                        scope.launch { runCatching { places.save() } }
                    }
                    SwitchRow("Auto-download new chapters", "The computer checks on its own and saves new ones",
                        settings?.optBoolean("enabled") != false) { on ->
                        scope.launch { runCatching { Repo.mangaSettingsSave(id, JSONObject().put("enabled", on)) }; reload() }
                    }
                    // 2026-12-06 (owner): no "Mature content warning" pages; 18+ series show in search. Off = hidden.
                    SwitchRow("Show mature (18+) series", "Skips the sites' warning pages. Turn off to hide adult series from search",
                        settings?.optBoolean("mature", true) != false) { on ->
                        PhoneManga.mature = on
                        scope.launch { runCatching { Repo.mangaSettingsSave(id, JSONObject().put("mature", on)) }; reload() }
                    }
                    SwitchRow("Smaller pages", "Use MangaDex's data-saver pages so chapters download faster",
                        settings?.optBoolean("data_saver") == true) { on ->
                        scope.launch { runCatching { Repo.mangaSettingsSave(id, JSONObject().put("data_saver", on)) }; reload() }
                    }
                    Lbl("Check every ${settings?.optInt("check_minutes") ?: 180} minutes · " +
                        "Language English only · " +
                        if ((settings?.optInt("initial_chapters") ?: 0) == 0) "Every chapter on follow"
                        else "First ${settings?.optInt("initial_chapters")} chapters on follow", mono = true)
                    Lbl("Saved in: ${state?.optString("directory").orEmpty()}", mono = true)
                    settings?.optString("last_error").orEmpty().ifBlank { null }?.let {
                        Text("Last problem: $it", fontSize = 11.sp, color = Bad)
                    }
                    HlButton("Check for new chapters now", fill = true, enabled = !busy) {
                        busy = true
                        scope.launch {
                            try {
                                runCatching { Repo.mangaCheck(id) }
                                    .onSuccess { r -> msg = if (r?.optInt("new", 0) ?: 0 > 0) "New chapter(s) downloaded." else "You're up to date." }
                                    .onFailure { msg = it.message ?: "Could not check" }
                                reload()
                            } finally {
                                busy = false
                            }
                        }
                    }
                    GroupLbl("How it works")
                    Text("Pick a series from Find manga and the computer downloads EVERY chapter into the Manga " +
                        "library as CBZ files, one tile per series here. Every few hours it looks for new ones; when one " +
                        "appears it downloads it and shows it under New — no phone warning is raised. Reading or " +
                        "To read are just shelf labels. Reading a chapter tags it Reading automatically. " +
                        "Use Save all offline (or a chapter's ↓ Phone button) to keep copies " +
                        "on this phone for reading with no connection, and your place is shared.",
                        fontSize = 12.sp, color = P.mute)
                }
            }
        }
    }
    @Composable fun DialogPart() {
        if (importOpen) AlertDialog(onDismissRequest = { importOpen = false },
            title = { Text("Import a MangaDex list") },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    Text("One title, MangaDex link or UUID per line. Each one is followed and every chapter is saved into the Manga library in the background.",
                        fontSize = 12.sp, color = P.mute)
                    OutlinedTextField(importText, { importText = it },
                        label = { Text("Manga list") }, minLines = 4, maxLines = 8,
                        modifier = Modifier.fillMaxWidth())
                    importMsg?.let { Text(it, fontSize = 12.sp, color = P.acc) }
                }
            },
            confirmButton = { TextButton(onClick = { runImport() }, enabled = !busy) { Text("Import") } },
            dismissButton = { TextButton(onClick = { importOpen = false }) { Text("Close") } })
        removing?.let { s ->
            var alsoFiles by remember { mutableStateOf(true) }
            AlertDialog(onDismissRequest = { removing = null }, title = { Text("Remove ${s.optString("title")}?") },
                text = {
                    Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                        Text("Stops following the series and takes it off this list.", fontSize = 13.sp)
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            Checkbox(alsoFiles, { alsoFiles = it })
                            Text("Also delete its saved chapters and cover from the computer", fontSize = 13.sp)
                        }
                    }
                },
                confirmButton = {
                    TextButton(onClick = {
                        val target = s
                        val files = alsoFiles
                        removing = null
                        busy = true
                        msg = "Removing ${target.optString("title")}…"
                        scope.launch {
                            try {
                                runCatching { withTimeout(180_000) { Repo.mangaRemove(id, target.optString("id"), files) } }
                                    .onSuccess { r ->
                                        msg = "Removed ${target.optString("title")} · ${r?.optInt("deleted") ?: 0} chapter file(s) deleted."
                                        if (only != null) { onClose?.invoke() ?: nav.popBackStack(); return@onSuccess }
                                        reload()
                                    }
                                    .onFailure { msg = it.message ?: "Could not remove that series" }
                            } finally {
                                busy = false
                            }
                        }
                    }) { Text("Remove", color = Bad) }
                },
                dismissButton = { TextButton(onClick = { removing = null }) { Text("Cancel") } })
        }
        if (bulkRemoving) AlertDialog(onDismissRequest = { bulkRemoving = false },
            title = { Text("Remove ${selection.selected.size} series?") },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    Text("Stops following the selected series and takes them off these lists.")
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Checkbox(bulkDeleteFiles, { bulkDeleteFiles = it })
                        Text("Also delete their saved chapters and covers from the computer", fontSize = 13.sp)
                    }
                }
            },
            confirmButton = {
                TextButton(onClick = {
                    val files = bulkDeleteFiles
                    bulkRemoving = false
                    bulkRemove(files)
                }) { Text("Remove", color = Bad) }
            },
            dismissButton = { TextButton(onClick = { bulkRemoving = false }) { Text("Cancel") } })
    }

    Box(Modifier.fillMaxSize()) {
    Column(Modifier.fillMaxSize().padding(horizontal = 16.dp).appear(openedKey + "|" + tab)) {
        if (only != null) Unit   // the series page has its own top row
        else if (embedded) HlHeader("Homelab // Manga", "Manga")
        else if (!LocalInHub.current) HlBackHeader("Manga", { if (!back()) nav.popBackStack() },
            kicker = if (opened != null) "CHAPTERS" else "MY MANGA")
        // Inside Read there was only an empty header row above the tabs; the hub already has its own header.
        if (only == null) Spacer(Modifier.height(4.dp))
        if (offlineShelf && only == null) Text("No connection to the server - showing manga kept on this phone.",
            fontSize = 12.sp, color = P.acc)

        if (opened != null) {
            SeriesPart()
            return@Column
        }

        // 2026-12-02 (C1): "~40 chapters this week · 3 new in Slime" from the server's `pace` (checked every 30 min)
        state?.optJSONObject("pace")?.optString("text")?.takeIf { it.isNotBlank() && opened == null }?.let {
            Text(it, fontSize = 12.sp, color = P.mute, modifier = Modifier.padding(bottom = 4.dp))
        }
        // 2026-12-18 (owner): a site that is down is replaced by the next best one until it is back
        state?.optJSONArray("sources_down").objects().takeIf { it.isNotEmpty() && opened == null }?.let { down ->
            Text("${down.joinToString(" and ") { it.optString("name") }} ${if (down.size == 1) "is" else "are"} down - using the next best site until it is back",
                fontSize = 12.sp, color = Warn, modifier = Modifier.padding(bottom = 4.dp))
        }
        if (opened == null) OfflineBulkNote()
        // ---- tabs: one sideways-scrolling strip. Owner report 2026-11-21: the old plain Row squeezed
        // "For you"/"Settings" until they wrapped and made the bar tall, pushing the shelf down.
        Row(Modifier.fillMaxWidth().sideScroll(),
            horizontalArrangement = Arrangement.spacedBy(6.dp), verticalAlignment = Alignment.CenterVertically) {
            HlChip("Find manga", tab == "find") { tab = "find" }
            HlChip("Following (${following.size})", tab == "following") { tab = "following" }
            HlChip("New (${unreadWeek.size})", tab == "new") { tab = "new" }
            HlChip("Unread (${unreadSeries.size})", tab == "unread") { tab = "unread" }
            HlChip("On phone (${phoneShelf.size})", tab == "phone") { tab = "phone" }   // 2026-12-08 (owner: "only downloaded mangas")
            HlChip("Liked (${likes.size})", tab == "liked") { tab = "liked" }
            HlChip("Saved pages", tab == "saved") { tab = "saved" }
            HlChip("Read (${readSeries.size})", tab == "read") { tab = "read" }
            // 2026-11-30 (owner): a random series that still has an unread (or new) chapter; finished ones are skipped
            HlButton("🎲 Random", small = true) {
                // 2026-12-07 (owner: "says no random pick when a bunch of mangas aren't read; don't choose read mangas or
                // reading mangas with no unread pages"): every downloaded series with an unread chapter can come up,
                // started or not, Reading-tagged or not; read/archived ones and fully read ones never do.
                val hit = RandomPick.pick(series) { s ->
                    val status = s.optString("status").ifBlank {
                        state?.optJSONArray("following").objects().firstOrNull { it.optString("id") == s.optString("mid").ifBlank { s.optString("id") } }?.optString("status").orEmpty()
                    }
                    status != "read" && !RandomPick.mangaArchived(s, archived) && RandomPick.mangaHasUnread(s, places::isRead)
                }
                if (hit == null) msg = "Every downloaded manga is read - nothing left to pick." else { msg = "🎲 ${nameOf(hit)}"; openSeries(hit) }
            }
            if (!offlineShelf) HlButton("⬇ Save Reading offline", small = true) { offlineReading() }
            HlButton("For you", small = true) { nav.navigate("recommend/${Uri.encode(id)}/manga") }
            HlButton("Import list", small = true) { nav.navigate("mediaimport/${Uri.encode(id)}") }
            HlChip("Select", selection.active) { if (selection.active) selection.clear() else selection.start() }
            HlChip("Settings", tab == "settings") { tab = "settings" }
        }
        if (selection.active) SelectionBar(selection, selectableRows) {
            HlButton("Archive", small = true, enabled = selection.selected.isNotEmpty()) { bulkStatus("read") }
            HlButton("To read", small = true, enabled = selection.selected.isNotEmpty()) { bulkStatus("to_read") }
            HlButton("Reading", small = true, enabled = selection.selected.isNotEmpty()) { bulkStatus("reading") }
            HlButton("Save offline", small = true, enabled = selection.selected.isNotEmpty()) {
                val picked = series.filter { s -> s.optString("mid").ifBlank { s.optString("id") } in selection.selected }
                val work = picked.map { s -> s to s.optJSONArray("items").objects().map(::savedChapter)
                    .filter { c -> c.optString("iid").let { it.isNotBlank() && !places.isRead(it) && !OfflineBooks.has(ctx, id, it) } } }
                    .filter { it.second.isNotEmpty() }
                msg = if (work.isEmpty()) "The picked series have no unread chapters left to save." else queueOffline(work)
                selection.clear()
            }
            HlButton("Remove", small = true, color = Bad, enabled = selection.selected.isNotEmpty()) {
                bulkDeleteFiles = true; bulkRemoving = true
            }
        }
        Spacer(Modifier.height(6.dp))
        msg?.let { Text(it, fontSize = 12.sp, color = P.text) }
        val running = state?.optJSONObject("downloads")?.let { jobs ->
            jobs.keys().asSequence().mapNotNull { k -> runCatching { k to jobs.getJSONObject(k) }.getOrNull() }
                .firstOrNull { (_, p) -> !p.optBoolean("finished") && p.optInt("total", 0) > 0 && p.optInt("done", 0) < p.optInt("total", 0) }
        }
        if (running != null) Lbl("Computer is downloading chapters: ${running.second.optInt("done")}/${running.second.optInt("total")}", color = P.acc)

        TabPart()
    // Owner 2026-11-29: overlay the similar series over this page. The chapter list stays mounted, so Back
    // returns to the same chapter and no load or scroll reset happens.
    similarMid?.let { nextMid ->
        androidx.compose.ui.window.Dialog(onDismissRequest = { similarMid = null },
            properties = androidx.compose.ui.window.DialogProperties(usePlatformDefaultWidth = false)) {
            Box(Modifier.fillMaxSize().background(P.bg)) {
                MangaDetailsScreen(id, nextMid, nav, onClose = { similarMid = null },
                    onOpenSimilar = { m2, _ -> similarMid = m2 })
            }
        }
    }
    }
        DialogPart()
    }
}


/** A short, readable language badge for a fallback chapter (never a raw API code in the UI). */
internal fun mangaLangLabel(code: String): String = when (code.lowercase()) {
    "en" -> "English"; "ja" -> "Japanese"; "es-la" -> "Spanish"; "pt-br" -> "Portuguese"
    "fr" -> "French"; "ru" -> "Russian"; "id" -> "Indonesian"; "vi" -> "Vietnamese"
    "de" -> "German"; "it" -> "Italian"; "ko" -> "Korean"; "zh" -> "Chinese"
    "cs" -> "Czech"; "hu" -> "Hungarian"; "he" -> "Hebrew"; "ar" -> "Arabic"
    else -> code.uppercase()
}

/** "3 days ago" from a chapter's release date (yyyy-mm-dd), or null. */
/** 2026-12-01: the MangaDex-like series header and chapter extras (pure, tested in MangaInfoTest). */
internal object MangaInfo {
    fun compact(n: Int): String = when { n >= 1_000_000 -> "%.1fM".format(n / 1e6); n >= 1000 -> "${n / 1000}k"; else -> "$n" }

    fun statsLine(d: JSONObject): String = listOfNotNull(
        d.optDouble("rating", 0.0).takeIf { it > 0 }?.let { "★ %.2f".format(it) },
        d.optInt("follows", 0).takeIf { it > 0 }?.let { "${compact(it)} follows" },
        d.optString("chapters").takeIf { it.isNotBlank() && it != "null" }?.let { "last ch. $it" },
    ).joinToString(" · ")

    /** ("PUBLICATION: 2019, COMPLETED", finished) */
    fun publication(d: JSONObject): Pair<String, Boolean> {
        val status = d.optString("status").lowercase()
        val year = d.optString("year").takeIf { it.isNotBlank() && it != "null" && it != "0" }
        if (status.isBlank() && year == null) return "" to false
        return ("PUBLICATION: " + listOfNotNull(year, status.uppercase().ifBlank { null }).joinToString(", ")) to (status == "completed")
    }

    /** The last chapter of a completed series: its number is the series' last chapter (or the highest one here). */
    fun isFinal(c: JSONObject, d: JSONObject?, all: List<JSONObject>): Boolean {
        if (d == null || d.optString("status").lowercase() != "completed") return false
        val n = c.optString("chapter").toDoubleOrNull() ?: return false
        val last = d.optString("chapters").toDoubleOrNull()
            ?: all.mapNotNull { it.optString("chapter").toDoubleOrNull() }.maxOrNull() ?: return false
        return n == last
    }

    /** 2026-12-02 (owner: "make the date be the release date, not the download date"): the release date only.
     *  A chapter whose release date is unknown shows no date rather than the day it was saved. */
    fun dateLabel(c: JSONObject, nowMs: Long = System.currentTimeMillis()): String? =
        mangaAgo(c.optString("date"))
}

internal fun mangaAgo(date: String): String? = runCatching {
    val d = java.time.LocalDate.parse(date.take(10))
    val days = java.time.temporal.ChronoUnit.DAYS.between(d, java.time.LocalDate.now())
    when {
        days < 0 -> "out ${d}"
        days == 0L -> "released today"
        days == 1L -> "yesterday"
        days < 30 -> "$days days ago"
        days < 365 -> "${days / 30} month${if (days / 30 > 1) "s" else ""} ago"
        else -> "${days / 365} year${if (days / 365 > 1) "s" else ""} ago"
    }
}.getOrNull()

@OptIn(androidx.compose.foundation.ExperimentalFoundationApi::class)
private fun Modifier.combinedClickableCompat(onClick: () -> Unit, onLongClick: () -> Unit) =
    this.combinedClickable(onClick = onClick, onLongClick = onLongClick)


/** A manga series to open by title next time the Manga page loads (set by the Assistant's "Continue reading"). */
internal object MangaOpen {
    @Volatile var series: Pair<String, JSONObject>? = null   // a series tapped on the shelf, for the page that opens
    @Volatile var pendingTitle: String? = null
    fun norm(t: String) = t.lowercase().replace(Regex("[^a-z0-9]+"), " ").trim()
}
