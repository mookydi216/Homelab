package dev.homelab.phone

import androidx.compose.ui.layout.onSizeChanged
import kotlinx.coroutines.delay
import android.graphics.Bitmap
import android.net.Uri
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.foundation.gestures.calculateCentroid
import androidx.compose.foundation.gestures.calculatePan
import androidx.compose.foundation.gestures.calculateZoom
import androidx.compose.foundation.gestures.detectTapGestures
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
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.activity.compose.BackHandler
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONObject

/** Saved-on-phone chapters as picker rows. Kept pure so the offline path is testable without Android. */
private val CHAPTER_NUM = Regex("ch(?:apter)?\\.?\\s*(\\d{1,4}(?:\\.\\d{1,2})?)", RegexOption.IGNORE_CASE)

internal fun offlineChapterRows(saved: List<LibItem>): List<JSONObject> = saved.map { b ->
    val n = CHAPTER_NUM.find(b.title)?.groupValues?.get(1)?.toFloatOrNull() ?: BookSeries.number(b.title)
    JSONObject().put("iid", b.id).put("chapter", n?.let { BookSeries.label(it) }.orEmpty()).put("title", b.title)
        // 2026-11-29 (owner: Next jumped to another manga). Offline copies carry their series folder; the reader
        // must keep it or a global offline list lets Ch 2 of one series follow Ch 2 of another.
        .put("series", b.folder)
}

/** Keep only chapters belonging to this series. A blank series tag is an old remote row from a scoped feed. */
internal fun mangaChapterRowsForSeries(rows: List<JSONObject>, keys: Set<String>): List<JSONObject> {
    val known = keys.filter { it.isNotBlank() }.toSet()
    return rows.filter { row -> row.optString("series").isBlank() || (known.isNotEmpty() && row.optString("series") in known) }
}

/** 2026-12-02 (owner: "at the end of a chapter, pressing again goes to the chapters page instead of the next chapter"):
 *  when this reader's own chapter list is empty (the server was slow to answer) the neighbour is taken from the Manga page's
 *  cached shelf, or from a fresh `mangaLibrary(iid)` answer. [shelf] = `{series: [{items: [...]}]}`. */
internal fun adjacentFromShelf(shelf: JSONObject?, iid: String, forward: Boolean): JSONObject? {
    val series = shelf?.optJSONArray("series").objects().firstOrNull { s -> s.optJSONArray("items").objects().any { it.optString("iid") == iid } }
        ?: return null
    return mangaAdjacentChapter(series.optJSONArray("items").objects(), iid, forward)
}

/** The next/previous chapter in this series only. Rows with no numeric chapter never become a destination. */
internal fun mangaAdjacentChapter(chapters: List<JSONObject>, currentIid: String, forward: Boolean): JSONObject? {
    fun num(row: JSONObject): Float {
        val v = row.optString("chapter").toFloatOrNull()
        return v ?: Float.MAX_VALUE
    }
    val ordered = chapters.filter { it.optString("iid").isNotBlank() && it.optString("chapter").toFloatOrNull() != null }
        .sortedWith(compareBy(::num).thenBy { it.optString("iid") })
    val at = ordered.indexOfFirst { it.optString("iid") == currentIid }
    if (at < 0) return null
    val target = if (forward) at + 1 else at - 1
    return ordered.getOrNull(target)?.takeIf { it.optString("chapter").toFloatOrNull() != null }
}

/**
 * Manga has its own reader (owner request 2026-11-21): one page at a time, tap right for the next page and
 * left for the previous one, a Chapter picker at the top and a page counter/progress bar at the bottom.
 * Pages always keep their real colours; the bars around them stay black with light text (owner 2026-11-29).
 * The chapter's page position is saved in the same `pos` record, so Manga › Continue still picks up here.
 */
@Composable
fun MangaReaderScreen(id: String, iid: String, nav: NavHostController, seriesKey: String = "") {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    val state = remember(id) { BookState(id) }
    var item by remember { mutableStateOf<LibItem?>(null) }
    var doc by remember { mutableStateOf<PageDoc?>(null) }
    var error by remember { mutableStateOf<String?>(null) }
    var page by remember { mutableIntStateOf(0) }
    // idea 4 (2026-12-07): page turn - the new page swings in from the edge you turned from (Settings › Look; off by default)
    val turn = remember { androidx.compose.animation.core.Animatable(0f) }
    var turnDir by remember { mutableIntStateOf(1) }
    var lastPage by remember { mutableIntStateOf(-1) }
    LaunchedEffect(page) {
        if (PageTurn.on && lastPage >= 0 && page != lastPage) {
            turnDir = if (page > lastPage) 1 else -1
            turn.snapTo(1f); turn.animateTo(0f, androidx.compose.animation.core.tween(340))
        }
        lastPage = page
    }
    var reloadKey by remember { mutableIntStateOf(0) }
    var downloadProgress by remember { mutableFloatStateOf(0f) }
    var ui by remember { mutableStateOf(true) }
    var chapters by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var seriesTitle by remember { mutableStateOf("") }
    var seriesMid by remember { mutableStateOf("") }
    var showChapters by remember { mutableStateOf(false) }
    var liked by remember { mutableStateOf(false) }
    var renderKey by remember { mutableIntStateOf(0) }        // bumped by Try again when a page fails to decode
    var renderFailed by remember { mutableStateOf(false) }
    // One automatic retry at a chapter boundary: a page fetch can lose the race with the old chapter closing.
    var autoRetried by remember { mutableStateOf("") }
    var dirTick by remember { mutableIntStateOf(0) }          // recomposes after the direction setting changes
    // 2026-12-02 (owner): reading direction can be switched inside the reader; one state, saved in the same pref as Settings ("mdir")
    // 2026-12-06 (owner: "when I go to the next chapter the read direction resets"): the reader starts before the phone's
    // reading state is loaded, so the saved "mdir" was not known yet. The direction is also kept on the phone itself
    // (MangaNav.rtl, prefs) and re-read once the state has loaded.
    // 2026-12-08 (improvement 8 "the reader remembers each series"): this series' own direction first, then the phone's
    var rtlState by remember { mutableStateOf(MangaNav.seriesRtl(ctx, seriesKey) ?: MangaNav.rtl(ctx) ?: (state.prefs.optString("mdir", "ltr") == "rtl")) }
    var dirMsg by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(dirMsg) { if (dirMsg != null) { kotlinx.coroutines.delay(2500); dirMsg = null } }

    // Owner request 2026-11-22: the phone back button should close the chapter picker, not leave the reader,
    // and moving to the next chapter should replace this reader entry so back returns to the Manga page.
    BackHandler(enabled = showChapters) { showChapters = false }
    fun openChapter(target: String) {
        if (target.isBlank()) return
        // 2026-12-01 (owner: next/previous chapter said "no longer in the library"): the route's first optional
        // argument needs "?" - with "&" the series key was glued onto the chapter id, so no chapter matched.
        val key = if (seriesKey.isBlank()) "" else "?series=${Uri.encode(seriesKey)}"
        val route = "read/${Uri.encode(id)}/manga/${Uri.encode(target)}$key"
        val current = nav.currentBackStackEntry?.destination?.route
        nav.navigate(route) {
            if (current != null) popUpTo(current) { inclusive = true }
            launchSingleTop = true
        }
    }

    // owner 2026-11-29: no dark mode for manga. Pages keep their real colours (no inverting); everything around the
    // page is black, with light text on the bars.
    val bg = Color.Black
    val fg = Color(0xFFE8E5DE)
    val acc = ThemeState.palette.acc

    LaunchedEffect(id, iid, reloadKey) {
        runCatching {
            error = null
            doc = null
            // 3.23 (owner: "MangaDex and WeebCentral load chapters almost instantly"): open from the phone's copy of the
            // reading state and fetch only the pages being read, instead of waiting for the state, the whole library
            // list and the whole chapter file (~25 MB) before showing page 1.
            state.loadLocal()
            val offline = OfflineBooks.find(ctx, id, iid)
            if (offline == null) {
                val remote = remoteChapter(id, iid)
                if (remote != null) {
                    doc = remote
                    val saved = state.pos(iid)?.optInt("i", -1) ?: -1
                    val jump = MangaNav.openAt?.first == iid
                    page = MangaNav.start(iid, remote.count, saved)
                    MangaNav.openAtEnd = ""
                    launch {                 // the title and the synced place, without holding up the first page
                        val before = state.pos(iid)?.optInt("i", -1) ?: -1
                        state.load()
                        val synced = state.pos(iid)?.optInt("i", -1) ?: -1
                        if (!jump && synced > before && page == before.coerceAtLeast(0)) page = synced.coerceIn(0, remote.count - 1)
                        item = runCatching { Repo.libraryList(id, "manga")?.map(LibItem::of)?.firstOrNull { b -> b.id == iid } }.getOrNull()
                    }
                    return@runCatching
                }
            }
            state.load()
            // Review MEDIA-12: "no answer" (null) and "answered, not there" are different messages.
            val list = if (offline == null) runCatching { Repo.libraryListOrNull(id, "manga") }.getOrNull() else null
            val fresh = list?.map(LibItem::of)?.firstOrNull { b -> b.id == iid }
            val chapter = offline ?: fresh ?: error(if (list == null) "The server did not answer — check the connection and tap Try again."
                else "This chapter is no longer in the library")
            item = chapter
            val file = BookCache.fetch(ctx, id, chapter, "manga") { p -> downloadProgress = p }
            if (file.length() == 0L) throw java.io.IOException("The chapter file was empty — tap Try again.")
            val opened = withContext(Dispatchers.IO) { BookParsers.open(file, chapter.ext, chapter.title) }
            if (opened !is PageDoc || opened.count <= 0) throw java.io.IOException("This chapter has no pages to show.")
            doc = opened
            val saved = state.pos(iid)?.optInt("i", -1) ?: -1
            page = MangaNav.start(iid, opened.count, saved)
            MangaNav.openAtEnd = ""
        }.onFailure { error = it.message ?: "Could not open this chapter" }
    }

    // Close exactly the chapter this effect was started for. Reading `doc` inside onDispose (as before 3.12) gave the
    // NEW chapter: the moment a chapter finished loading, the "nothing loaded yet" effect closed it, and every page
    // then failed with "Page N could not be decoded" (owner report 2026-11-22).
    DisposableEffect(doc) { val mine = doc; onDispose { mine?.close?.invoke() } }

    // Saving on every page turn keeps Manga › Continue and "read up to here" accurate, even offline.
    // Review MEDIA-03: the phone copy is written at once; the server gets one PUT after the page settles
    // (a new turn cancels the wait) and a final one when the reader closes - not one full PUT per page.
    LaunchedEffect(page, doc) {
        val d = doc ?: return@LaunchedEffect
        if (d.count <= 0) return@LaunchedEffect
        val frac = if (d.count > 1) page / (d.count - 1f) else 0f
        state.setPos(iid, page, frac)
        state.setLast(iid, page, frac)
        state.saveLocal()
        delay(900)
        state.save()
    }
    DisposableEffect(state) { onDispose { state.flushInBackground() } }

    LaunchedEffect(id, iid, seriesKey) {
        // 2026-12-06 (owner: manga without the server): a chapter read straight from MangaDex. Its neighbours come from
        // MangaDex's own list for the series (kept from the details page, or fetched now).
        if (iid.startsWith(PhoneOnly.MDX)) {
            val mid = seriesKey.ifBlank { PhoneManga.seriesOf(iid).orEmpty() }
            val rows = PhoneManga.chapters[mid] ?: if (mid.isNotBlank()) runCatching { PhoneManga.chapterRows(mid) }.getOrNull().orEmpty() else emptyList()
            chapters = rows.map { JSONObject(it.toString()).put("series", mid) }
            seriesMid = mid
            seriesTitle = runCatching { PhoneManga.details(mid).optString("title") }.getOrNull().orEmpty()
            return@LaunchedEffect
        }
        // Review MEDIA-01: ask only for the series that holds this chapter (older agents ignore `iid` and send all).
        val library = runCatching { Repo.mangaLibrary(id, iid) }.getOrNull()
        val series = library?.optJSONArray("series").objects().firstOrNull { s ->
            s.optJSONArray("items").objects().any { c -> c.optString("iid") == iid }
        }
        val offlineChapter = OfflineBooks.find(ctx, id, iid)
        val seriesTitleHere = series?.optString("title").orEmpty()
        val seriesMidHere = series?.optString("mid").orEmpty()
        // Every identity we know for THIS series: an explicit route key, the server's mid/title, or the folder of
        // an offline copy. Matching any of them keeps an offline-only chapter in its own series.
        val keys = listOf(seriesKey, seriesMidHere, seriesTitleHere, offlineChapter?.folder.orEmpty())
            .filter { it.isNotBlank() }.toSet()
        val identity = seriesMidHere.ifBlank { seriesTitleHere }.ifBlank { offlineChapter?.folder.orEmpty() }
            .ifBlank { seriesKey }
        val remoteChapters = series?.optJSONArray("items").objects().orEmpty()
            .map { JSONObject(it.toString()).put("series", identity) }
        // Owner: saved manga chapters must be readable from this reader like saved books. The agent's library
        // call can fail while the phone still has the chapter file, so fill/merge the picker from local copies.
        val savedRows = offlineChapterRows(OfflineBooks.list(ctx, id).filter { b ->
            b.ext.equals("cbz", true) || b.ext.equals("cbr", true) || b.ext.equals("pdf", true)
        })
        val remoteIds = remoteChapters.map { it.optString("iid") }.toSet()
        chapters = mangaChapterRowsForSeries(remoteChapters + savedRows.filter { it.optString("iid") !in remoteIds }, keys)
        seriesTitle = seriesTitleHere
        seriesMid = seriesMidHere
        // 2026-12-02 (J9): the accent follows the cover of the manga being read (no-op unless the setting is on)
        CoverAccent.apply(ImageCache.peek("manga-${id.take(8)}-${seriesMidHere.ifBlank { seriesTitleHere }}"))
        val key = seriesMid.ifBlank { seriesTitle }.ifBlank { id }
        liked = state.prefs.optJSONObject("liked")?.optBoolean(key) == true
    }

    /** Same Like as the details page, so the chapter menu can feed recommendations without leaving the reader. */
    fun toggleLike() {
        val key = seriesMid.ifBlank { seriesTitle }.ifBlank { id }   // the same key the heart is read with above
        if (key.isBlank()) return
        val box = state.prefs.optJSONObject("liked") ?: JSONObject().also { state.prefs.put("liked", it) }
        val now = !liked
        box.put(key, now)
        liked = now
        scope.launch { state.save() }
    }

    val count = doc?.count ?: 0
    // decode up to 2x screen width (2026-11-23): pinch zoom shows the page's real detail instead of stretched pixels
    val width = (LocalConfiguration.current.screenWidthDp * LocalContext.current.resources.displayMetrics.density * 2)
        .toInt().coerceIn(1200, 3200)
    // Zoom (owner 2026-11-23): pinch, or double-tap to 2.5x where you tapped; one finger pans while zoomed.
    // Back to 1x on every page turn, so swipes and side taps turn pages exactly as before when not zoomed.
    var zoom by remember { mutableFloatStateOf(1f) }
    var pan by remember { mutableStateOf(Offset.Zero) }
    LaunchedEffect(page, iid) { zoom = 1f; pan = Offset.Zero }
    // 2026-12-07 (pick 27): panel by panel - the reader zooms from panel to panel; double tap shows the whole page
    var panelMode by remember { mutableStateOf(MangaNav.seriesPanels(ctx, seriesKey) ?: ctx.getSharedPreferences("reader", android.content.Context.MODE_PRIVATE).getBoolean("panels", false)) }
    // 2026-12-20 (owner): long strips (webtoons) as one continuous scroll. Remembered per series; else the first pages decide.
    var strip by remember { mutableStateOf(MangaNav.seriesStrip(ctx, seriesKey)) }
    LaunchedEffect(doc) {
        val d = doc ?: return@LaunchedEffect
        if (strip != null) return@LaunchedEffect
        val raw = d.raw ?: run { strip = false; return@LaunchedEffect }
        strip = withContext(Dispatchers.IO) { looksLikeStrip((if (d.count > 3) 1..3 else 0 until d.count).mapNotNull { i -> runCatching { raw(i) }.getOrNull()?.let { b ->
            android.graphics.BitmapFactory.Options().apply { inJustDecodeBounds = true }.also { o -> android.graphics.BitmapFactory.decodeByteArray(b, 0, b.size, o) }.let { it.outWidth to it.outHeight } } }) }
    }
    var panels by remember { mutableStateOf<List<android.graphics.RectF>>(emptyList()) }
    var panelIdx by remember { mutableIntStateOf(0) }
    var fullPage by remember { mutableStateOf(false) }
    var boxSize by remember { mutableStateOf(androidx.compose.ui.unit.IntSize.Zero) }
    // 2026-12-19 (owner: "the same page is on different pages ... if not loaded it should just show nothing"): a picture
    // belongs to one page of one chapter and is never drawn for another; until the right one is there the page is empty.
    // The neighbours are decoded ahead, with a memory limit (an unlimited 5-page cache once exhausted the heap).
    val ready = remember(doc) { PageShelf<Bitmap>(MANGA_AHEAD_BYTES) { it.byteCount.toLong() } }
    var shelfTick by remember { mutableIntStateOf(0) }
    val shownPage = mangaRenderPage(page, count)
    val bitmap = remember(ready, shownPage, shelfTick) { ready[shownPage] }
    LaunchedEffect(doc, page, width, renderKey, strip) {
        if (strip != false) return@LaunchedEffect     // the strip loads its own slices
        // Clear the old flag before each attempt so turning a page never shows a stale "could not decode".
        renderFailed = false
        val d = doc ?: return@LaunchedEffect
        val target = mangaRenderPage(page, d.count)
        val decoded = ready[target] ?: withContext(Dispatchers.IO) { d.render(target, width) }
        if (decoded == null) {
            val key = "$iid|$target"
            if (autoRetried != key) { autoRetried = key; renderKey++ }   // one free retry, never a loop
        }
        renderFailed = decoded == null
        if (decoded == null) return@LaunchedEffect
        ready.put(target, decoded, target); shelfTick++
        for (n in listOf(target + 1, target - 1)) {       // the page turn itself is then instant
            if (n !in 0 until d.count || ready[n] != null) continue
            val b = withContext(Dispatchers.IO) { d.render(n, width) } ?: continue
            ready.put(n, b, target)
        }
    }
    LaunchedEffect(bitmap, panelMode, rtlState) {
        val b = bitmap
        if (b == null) { panels = emptyList(); panelIdx = 0; fullPage = false; return@LaunchedEffect }   // keep panelEnd for the page to come
        panels = if (panelMode) withContext(Dispatchers.Default) { runCatching { MangaPanels.detect(b, rtlState) }.getOrDefault(emptyList()) } else emptyList()
        panelIdx = if (MangaNav.panelEnd) (panels.size - 1).coerceAtLeast(0) else 0
        MangaNav.panelEnd = false
        fullPage = false
    }
    fun panelView() = panelMode && !fullPage && panels.isNotEmpty() && boxSize.width > 0
    // 2026-12-08 (owner: "give more zoom or fix this", a long-strip page shown as a thin column): a page much taller
    // than the screen opens fitted to the screen's width, at its top; side taps scroll it a screen at a time and only
    // turn the page at its end. Pinch can go to 3x beyond that.
    var tallZ by remember { mutableFloatStateOf(0f) }
    LaunchedEffect(bitmap, boxSize, panelMode) {
        val b = bitmap
        val w = boxSize.width.toFloat(); val h = boxSize.height.toFloat()
        tallZ = 0f
        if (b == null || w <= 0f || h <= 0f || panelView()) return@LaunchedEffect
        val shownW = minOf(w, h * b.width / b.height)            // ContentScale.Fit
        val z = w / shownW
        if (z > 1.6f) {
            tallZ = z; zoom = z
            pan = Offset(0f, (z - 1f) * h / 2f * if (MangaNav.panelEnd) -1f else 1f)   // top (or bottom when going back)
        }
    }
    fun maxZoom() = maxOf(5f, tallZ * 3f)
    LaunchedEffect(panelMode, fullPage, panels, panelIdx, boxSize) {
        val b = bitmap
        if (!panelView() || b == null) { if (panelMode && fullPage) { zoom = 1f; pan = Offset.Zero }; return@LaunchedEffect }
        val r = panels.getOrNull(panelIdx) ?: return@LaunchedEffect
        val w = boxSize.width.toFloat(); val h = boxSize.height.toFloat()
        val s = minOf(w / b.width, h / b.height)
        val ox = (w - b.width * s) / 2f; val oy = (h - b.height * s) / 2f
        val pw = r.width() * b.width * s; val ph = r.height() * b.height * s
        val pcx = ox + r.centerX() * b.width * s; val pcy = oy + r.centerY() * b.height * s
        val z = (minOf(w / pw, h / ph) * .94f).coerceIn(1f, 5f)
        val target = Offset(-(pcx - w / 2f) * z, -(pcy - h / 2f) * z)
        val z0 = zoom; val p0 = pan
        androidx.compose.animation.core.animate(0f, 1f, animationSpec = androidx.compose.animation.core.tween(320)) { t, _ ->
            zoom = z0 + (z - z0) * t
            pan = Offset(p0.x + (target.x - p0.x) * t, p0.y + (target.y - p0.y) * t)
        }
    }
    val progress = if (count > 0) (page + 1) / count.toFloat() else 0f
    val left = (count - page - 1).coerceAtLeast(0)

    // Faster chapters (owner 2026-11-22): once this chapter is open, fetch the next one (and the previous one) in the
    // background, so turning past the last page opens it straight from the phone instead of downloading first.
    LaunchedEffect(doc, chapters) {
        if (doc == null || chapters.isEmpty()) return@LaunchedEffect
        kotlinx.coroutines.delay(5_000)   // 3.23: let this chapter's first pages have the connection first
        val wanted = listOfNotNull(mangaAdjacentChapter(chapters, iid, forward = true),
            mangaAdjacentChapter(chapters, iid, forward = false)).map { it.optString("iid") }
        val all = runCatching { Repo.libraryList(id, "manga")?.map(LibItem::of) }.getOrNull().orEmpty()
        for (w in wanted) {
            val it2 = all.firstOrNull { it.id == w } ?: continue
            if (OfflineBooks.find(ctx, id, w) != null) continue
            runCatching { BookCache.fetch(ctx, id, it2, "manga") { } }
        }
    }

    /** Back from the first page: the previous chapter, opened on its last page. */
    fun previousChapter() {
        val prev = mangaAdjacentChapter(chapters, iid, forward = false)?.optString("iid").orEmpty()
        if (prev.isBlank()) return
        MangaNav.openAtEnd = prev
        openChapter(prev)
    }

    // 2026-12-03 (owner: "make the next chapter happen automatically - no need to ask, no button"): turning forward on the LAST page
    // marks the chapter read and opens the next one at once. The next chapter is looked up three ways (this reader's list, the Manga
    // page's cached shelf, a fresh library answer) so a slow server cannot send the owner back to the list by mistake. With no
    // next chapter the reader goes back to the chapter list.
    var advancing by remember(iid) { mutableStateOf(false) }

    suspend fun resolveNext(): JSONObject? {
        mangaAdjacentChapter(chapters, iid, forward = true)?.let { return it }
        adjacentFromShelf(MangaShelfCache.get(id), iid, forward = true)?.let { return it }
        val lib = runCatching { kotlinx.coroutines.withTimeout(12_000) { Repo.mangaLibrary(id, iid) } }.getOrNull()
        return adjacentFromShelf(lib, iid, forward = true)
    }

    /** Opens the next chapter (marking this one read); with none left, back to the series / Manga hub. */
    fun finishChapter() {
        if (advancing) return
        advancing = true
        state.setRead(iid)
        state.saveLocal(); state.flushInBackground()   // a slow server must not hold the next chapter back
        scope.launch {
            val target = resolveNext()?.optString("iid").orEmpty()
            if (target.isNotBlank()) openChapter(target)
            else {
                android.widget.Toast.makeText(ctx, "That was the last chapter", android.widget.Toast.LENGTH_SHORT).show()
                nav.popBackStack()
            }
        }
    }

    @Composable
    fun RoundBtn(label: String, desc: String, onClick: () -> Unit) {
        Box(Modifier.size(40.dp).clip(RoundedCornerShape(20.dp)).background(fg.copy(alpha = .08f))
            .clickable(onClick = onClick).semantics { contentDescription = desc }, contentAlignment = Alignment.Center) {
            Text(label, color = fg, fontSize = 17.sp, fontWeight = FontWeight.SemiBold)
        }
    }

    Box(Modifier.fillMaxSize().background(bg)) {
        when {
            error != null -> Column(Modifier.align(Alignment.Center).padding(24.dp),
                verticalArrangement = Arrangement.spacedBy(12.dp), horizontalAlignment = Alignment.CenterHorizontally) {
                Text(error!!, color = fg, textAlign = androidx.compose.ui.text.style.TextAlign.Center)
                OutlinedButton(onClick = { reloadKey++ }) { Text("Try again") }
            }
            doc == null -> Column(Modifier.align(Alignment.Center).padding(24.dp)) {
                Text(item?.title ?: "Opening chapter…", color = fg)
                LinearProgressIndicator(progress = { downloadProgress }, modifier = Modifier.fillMaxWidth().padding(top = 12.dp))
            }
            count == 0 -> Text("This chapter has no pages.", color = fg, modifier = Modifier.align(Alignment.Center))
            else -> {
                fun next() { if (page < count - 1) page++ else finishChapter() }
                fun back() { if (page > 0) page-- else previousChapter() }
                fun panelNext() { if (panelIdx < panels.size - 1) panelIdx++ else next() }
                fun panelBack() { if (panelIdx > 0) panelIdx-- else { MangaNav.panelEnd = true; back() } }
                // rtl = Japanese order: the LEFT side / a swipe to the right goes forward (setting, owner 2026-11-22)
                val rtl = rtlState
                fun clampPan(p: Offset, z: Float, w: Float, h: Float) =
                    Offset(p.x.coerceIn(-(z - 1f) * w / 2f, (z - 1f) * w / 2f), p.y.coerceIn(-(z - 1f) * h / 2f, (z - 1f) * h / 2f))
                if (strip == true) doc?.let { d -> StripView(d, iid, page, { page = it }, { ui = !ui }, { finishChapter() }, { previousChapter() }) }
                else if (strip == false) Box(Modifier.fillMaxSize().onSizeChanged { boxSize = it }.pointerInput(page, count, rtl) {
                    detectTapGestures(onDoubleTap = { o ->
                        if (panelMode && panels.isNotEmpty()) fullPage = !fullPage
                        else if (zoom > 1.05f) { zoom = 1f; pan = Offset.Zero }
                        else {
                            val c = o - Offset(size.width / 2f, size.height / 2f)   // keep the tapped spot under the finger
                            zoom = 2.5f
                            pan = clampPan(c - c * 2.5f, 2.5f, size.width.toFloat(), size.height.toFloat())
                        }
                    }) { o ->
                        when {
                            panelView() && o.x > size.width * 0.67f -> if (rtl) panelBack() else panelNext()
                            panelView() && o.x < size.width * 0.33f -> if (rtl) panelNext() else panelBack()
                            panelView() -> ui = !ui
                            tallZ > 0f && kotlin.math.abs(zoom - tallZ) < .05f && (o.x > size.width * 0.67f || o.x < size.width * 0.33f) -> {
                                val fwd = (o.x > size.width * 0.67f) != rtl
                                val lim = (zoom - 1f) * size.height / 2f
                                val step = size.height * .8f
                                if (fwd) { if (pan.y > -lim + 1f) pan = Offset(pan.x, (pan.y - step).coerceAtLeast(-lim)) else next() }
                                else { if (pan.y < lim - 1f) pan = Offset(pan.x, (pan.y + step).coerceAtMost(lim)) else back() }
                            }
                            zoom > 1.05f -> ui = !ui                       // zoomed: a tap never turns the page away
                            o.x > size.width * 0.67f -> if (rtl) back() else next()
                            o.x < size.width * 0.33f -> if (rtl) next() else back()
                            else -> ui = !ui
                        }
                    }
                }.pointerInput(page, count, rtl) {
                    awaitEachGesture {
                        awaitFirstDown(requireUnconsumed = false)
                        var dx = 0f
                        var pinched = false
                        val w = size.width.toFloat(); val h = size.height.toFloat()
                        do {
                            val ev = awaitPointerEvent()
                            if (ev.changes.count { it.pressed } >= 2) {
                                pinched = true
                                val nz = (zoom * ev.calculateZoom()).coerceIn(1f, maxZoom())
                                val c = ev.calculateCentroid(useCurrent = true) - Offset(w / 2f, h / 2f)
                                pan = clampPan(c - (c - pan) * (nz / zoom) + ev.calculatePan(), nz, w, h)
                                zoom = nz
                                ev.changes.forEach { it.consume() }
                            } else if (zoom > 1.05f && !panelView()) {
                                val d = ev.calculatePan()
                                if (d != Offset.Zero) { pan = clampPan(pan + d, zoom, w, h); ev.changes.forEach { it.consume() } }
                            } else {
                                dx += ev.calculatePan().x
                            }
                        } while (ev.changes.any { it.pressed })
                        if (panelView()) {
                            val limit = w * 0.12f
                            if (!pinched) {
                                if (dx < -limit) { if (rtl) panelBack() else panelNext() }
                                else if (dx > limit) { if (rtl) panelNext() else panelBack() }
                            }
                        } else if (zoom <= 1.05f) {
                            zoom = 1f; pan = Offset.Zero
                            val limit = w * 0.12f
                            if (!pinched) {
                                if (dx < -limit) { if (rtl) back() else next() }        // finger moved left
                                else if (dx > limit) { if (rtl) next() else back() }    // finger moved right
                            }
                        }
                    }
                }, contentAlignment = Alignment.Center) {
                    val b = bitmap
                    if (b != null) Image(b.asImageBitmap(), null, Modifier.fillMaxSize()
                        .graphicsLayer {
                            scaleX = zoom; scaleY = zoom; translationX = pan.x; translationY = pan.y
                            val d = turnDir * (if (rtl) -1 else 1)
                            if (turn.value > 0f) {
                                cameraDistance = 14f * density
                                transformOrigin = androidx.compose.ui.graphics.TransformOrigin(if (d > 0) 1f else 0f, .5f)
                                rotationY = turn.value * 80f * d
                                alpha = 1f - turn.value * .35f
                            }
                        },
                        contentScale = ContentScale.Fit)
                    else Column(horizontalAlignment = Alignment.CenterHorizontally,
                        verticalArrangement = Arrangement.spacedBy(10.dp)) {
                        if (renderFailed) {
                            Text("Page ${page + 1} could not be decoded", color = fg, fontSize = 13.sp)
                            OutlinedButton(onClick = { renderKey++ }) { Text("Try again") }
                        }
                    }
                }
                // 2026-12-02 (J8): a thin chapter-progress line that stays when the bars are hidden
                if (!ui) LinearProgressIndicator(progress = { progress },
                    modifier = Modifier.align(Alignment.TopCenter).fillMaxWidth().height(2.dp), color = acc, trackColor = Color.Transparent)
                // 2026-12-02 (J8): the first time a manga is opened, show where to tap (3.5 s, touches pass through)
                var guide by remember { mutableStateOf(false) }
                LaunchedEffect(doc, strip) {
                    if (doc != null && strip == false && !state.prefs.optBoolean("tap_guide_seen", false)) {
                        guide = true; kotlinx.coroutines.delay(3_500); guide = false
                        state.prefs.put("tap_guide_seen", true); state.saveLocal()
                    }
                }
                if (guide) Row(Modifier.fillMaxSize()) {
                    val rtlNow = rtlState
                    listOf(if (rtlNow) "Next page" else "Previous page", "Show / hide bars", if (rtlNow) "Previous page" else "Next page").forEachIndexed { i, label ->
                        Box(Modifier.weight(if (i == 1) 0.34f else 0.33f).fillMaxSize().background(Color.White.copy(alpha = if (i == 1) .04f else .10f)),
                            contentAlignment = Alignment.Center) { Text(label, color = Color.White, fontSize = 13.sp, fontWeight = FontWeight.SemiBold) }
                    }
                }
                if (advancing) Text("Opening the next chapter…", color = fg, fontSize = 13.sp,
                    modifier = Modifier.align(Alignment.BottomCenter).navigationBarsPadding().padding(bottom = 72.dp)
                        .clip(RoundedCornerShape(18.dp)).background(Color(0xE61C1C22)).padding(horizontal = 16.dp, vertical = 10.dp))
                if (ui) {
                    Column(Modifier.align(Alignment.TopCenter).fillMaxWidth().background(bg.copy(alpha = .96f)).statusBarsPadding()) {
                    Row(Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 8.dp),
                        verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        RoundBtn("‹", "Back") { nav.popBackStack() }   // back to this series' chapter list
                        // 2026-11-23 (owner): save this page - listed under Manga > Saved pages
                        RoundBtn(if (state.marks(iid).let { m -> (0 until m.length()).any { m.optJSONObject(it)?.optInt("i", -1) == page } }) "★" else "☆", "Save this page") {
                            val m = state.marks(iid)
                            val at = (0 until m.length()).firstOrNull { m.optJSONObject(it)?.optInt("i", -1) == page }
                            if (at != null) m.remove(at)
                            else m.put(JSONObject().put("i", page).put("at", System.currentTimeMillis())
                                .put("title", item?.title ?: "").put("series", seriesTitle).put("manga", true))
                            dirTick++
                            scope.launch { state.save() }
                        }
                        Text(item?.title ?: seriesTitle, color = fg, maxLines = 1,
                            overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f),
                            fontWeight = FontWeight.SemiBold, fontSize = 15.sp)
                    }
                    // 2026-12-20: the choices have a row of their own; three buttons beside the title left no room for it
                    Row(Modifier.fillMaxWidth().sideScroll().padding(horizontal = 12.dp).padding(bottom = 8.dp),
                        horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        Box(Modifier.clip(RoundedCornerShape(18.dp)).background(fg.copy(alpha = .08f))
                            .clickable { showChapters = true }.padding(horizontal = 12.dp, vertical = 8.dp)) {
                            Text("Chapter", color = fg, fontSize = 13.sp, fontWeight = FontWeight.SemiBold)
                        }
                        Box(Modifier.clip(RoundedCornerShape(18.dp)).background(fg.copy(alpha = if (strip == true) .2f else .08f))
                            .clickable {
                                val on = strip != true; strip = on
                                MangaNav.rememberSeries(ctx, seriesKey, strip = on)
                                dirMsg = if (on) "Long strip: scroll down; pinch to zoom" else "One page at a time"
                            }.padding(horizontal = 12.dp, vertical = 8.dp)) {
                            Text(if (strip == true) "Long strip" else "Single pages", color = fg, fontSize = 13.sp, fontWeight = FontWeight.SemiBold)
                        }
                        if (strip != true) {
                        // 2026-12-07 (pick 27): panel by panel on / off
                        Box(Modifier.clip(RoundedCornerShape(18.dp)).background(if (panelMode) fg.copy(alpha = .2f) else fg.copy(alpha = .08f))
                            .clickable {
                                panelMode = !panelMode
                                ctx.getSharedPreferences("reader", android.content.Context.MODE_PRIVATE).edit().putBoolean("panels", panelMode).apply()
                                MangaNav.rememberSeries(ctx, seriesKey, panels = panelMode)
                                dirMsg = if (panelMode) "Panel by panel: tap the side to move; double tap for the whole page" else "Whole pages"
                            }.padding(horizontal = 12.dp, vertical = 8.dp)) {
                            Text(if (panelMode) "▣ Panels" else "▢ Panels", color = fg, fontSize = 13.sp, fontWeight = FontWeight.SemiBold)
                        }
                        // 2026-12-02 (owner): labelled switch - "Next page: left side" (right-to-left manga) or "right side" (left-to-right)
                        Box(Modifier.clip(RoundedCornerShape(18.dp)).background(fg.copy(alpha = .08f))
                            .clickable {
                                rtlState = !rtlState
                                state.prefs.put("mdir", if (rtlState) "rtl" else "ltr")
                                MangaNav.setRtl(ctx, rtlState)
                                MangaNav.rememberSeries(ctx, seriesKey, rtl = rtlState)
                                dirMsg = if (rtlState) "Right to left: tap the LEFT side (or swipe right) for the next page"
                                    else "Left to right: tap the RIGHT side (or swipe left) for the next page"
                                scope.launch { state.save() }
                            }.padding(horizontal = 12.dp, vertical = 8.dp)) {
                            Text(if (rtlState) "⇠ Next: left" else "Next: right ⇢", color = fg, fontSize = 13.sp, fontWeight = FontWeight.SemiBold)
                        }
                        }
                    }
                    }
                    Column(Modifier.align(Alignment.BottomCenter).navigationBarsPadding().fillMaxWidth()
                        .background(bg.copy(alpha = .96f)).padding(horizontal = 16.dp, vertical = 10.dp)) {
                        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                            Text("‹ Prev", color = fg.copy(alpha = .7f), fontSize = 12.sp)
                            Text(dirMsg ?: "${page + 1} / $count · $left left", color = fg, fontSize = 12.sp, fontWeight = FontWeight.SemiBold,
                                maxLines = 2, textAlign = androidx.compose.ui.text.style.TextAlign.Center, modifier = Modifier.weight(1f))
                            Text("Next ›", color = fg.copy(alpha = .7f), fontSize = 12.sp)
                        }
                        Spacer(Modifier.height(5.dp))
                        // 2026-12-06 (idea 5, owner pick): drag to any page; small page marks around the one you are on
                        if (count > 1) {
                            val dragPos = remember(iid) { androidx.compose.runtime.mutableFloatStateOf(-1f) }
                            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(3.dp)) {
                                val from = (page - 3).coerceAtLeast(0); val to = (from + 7).coerceAtMost(count)
                                for (i in from until to) Box(Modifier.weight(1f).height(26.dp).clip(RoundedCornerShape(5.dp))
                                    .background(if (i == page) acc else fg.copy(alpha = .14f)).clickable { page = i },
                                    contentAlignment = Alignment.Center) { Text("${i + 1}", color = if (i == page) bg else fg.copy(alpha = .7f), fontSize = 10.sp) }
                            }
                            androidx.compose.material3.Slider(value = if (dragPos.floatValue >= 0f) dragPos.floatValue else page.toFloat(),
                                onValueChange = { dragPos.floatValue = it }, valueRange = 0f..(count - 1).toFloat(),
                                onValueChangeFinished = { page = dragPos.floatValue.toInt().coerceIn(0, count - 1); dragPos.floatValue = -1f },
                                colors = androidx.compose.material3.SliderDefaults.colors(thumbColor = acc, activeTrackColor = acc, inactiveTrackColor = fg.copy(alpha = .2f)),
                                modifier = Modifier.fillMaxWidth().height(28.dp))
                        } else LinearProgressIndicator(progress = { progress },
                            modifier = Modifier.fillMaxWidth().height(6.dp).clip(RoundedCornerShape(3.dp)))
                    }
                }
            }
        }
    }

    // 2026-11-23 fix (owner: unreadable in light mode): the dialog takes the reader's own colours, not the app's
    if (showChapters) AlertDialog(onDismissRequest = { showChapters = false },
        containerColor = bg, titleContentColor = fg, textContentColor = fg,
        title = {
            Column(verticalArrangement = Arrangement.spacedBy(2.dp)) {
                Text("Chapters", fontWeight = FontWeight.Bold)
                if (seriesTitle.isNotBlank()) Text(seriesTitle, fontSize = 12.sp,
                    color = fg.copy(alpha = .7f), maxLines = 1, overflow = TextOverflow.Ellipsis)
            }
        },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Row(verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    OutlinedButton(onClick = { toggleLike() }) {
                        IconText(if (liked) "♥ Liked" else "♡ Like this series")
                    }
                    Text("${chapters.size} saved", fontSize = 11.sp, color = fg.copy(alpha = .7f))
                }
                if (chapters.isEmpty()) Text("Loading chapters…", color = fg)
                else {
                // 2026-12-22 (owner): open the Chapters list at the chapter you are reading, so you scroll
                // up for earlier and down for later instead of always starting at chapter 1.
                val chapterList = rememberLazyListState()
                val activeIndex = chapters.indexOfFirst { it.optString("iid") == iid }
                LaunchedEffect(chapters.size, iid) {
                    if (activeIndex >= 0) chapterList.scrollToItem((activeIndex - 1).coerceAtLeast(0))
                }
                LazyColumn(Modifier.height(320.dp), state = chapterList, verticalArrangement = Arrangement.spacedBy(2.dp)) {
                    itemsIndexed(chapters) { n, c ->
                        val target = c.optString("iid")
                        val active = target == iid
                        Row(Modifier.fillMaxWidth().clip(RoundedCornerShape(10.dp))
                            .background(if (active) acc.copy(alpha = .14f) else Color.Transparent)
                            .clickable(enabled = target.isNotBlank() && !active) {
                                showChapters = false
                                if (target.isNotBlank()) openChapter(target)
                            }.padding(horizontal = 10.dp, vertical = 9.dp),
                            verticalAlignment = Alignment.CenterVertically) {
                            Box(Modifier.size(26.dp).clip(RoundedCornerShape(8.dp))
                                .background(acc.copy(alpha = if (active) .3f else .12f)),
                                contentAlignment = Alignment.Center) {
                                Text("${n + 1}", color = if (active) acc else fg,
                                    fontSize = 11.sp, fontWeight = FontWeight.SemiBold)
                            }
                            Spacer(Modifier.width(8.dp))
                            Column(Modifier.weight(1f)) {
                                Text("Ch ${c.optString("chapter")} ${c.optString("title")}".trim(),
                                    color = if (active) acc else fg, maxLines = 2, fontSize = 13.sp)
                                if (OfflineBooks.has(ctx, id, target))
                                    Text("on phone", color = fg.copy(alpha = .6f), fontSize = 10.sp)
                                if (active) Text("Reading now", color = acc, fontSize = 10.sp)
                            }
                        }
                    }
                }
                }
            }
        },
        confirmButton = { TextButton(onClick = { showChapters = false }) { Text("Close") } })
}


/** Set when going back from a chapter's first page, so the previous chapter opens on its LAST page. */
object MangaNav {
    @Volatile var openAtEnd: String = ""
    /** 3.91: open this chapter at this page (a hit of "Search inside manga"), once. */
    @Volatile var openAt: Pair<String, Int>? = null
    fun start(iid: String, count: Int, saved: Int): Int {
        val at = openAt?.takeIf { it.first == iid }?.second
        if (at != null) openAt = null
        return when { at != null -> at; openAtEnd == iid -> count - 1; else -> saved }.coerceIn(0, (count - 1).coerceAtLeast(0))
    }
    /** Panel mode: going back from a page's first panel opens the previous page at its last panel. */
    @Volatile var panelEnd: Boolean = false
    /** The reading direction last chosen on this phone (null = never chosen here; then the synced "mdir" counts). */
    fun rtl(ctx: android.content.Context): Boolean? = ctx.getSharedPreferences("reader", android.content.Context.MODE_PRIVATE)
        .let { if (it.contains("rtl")) it.getBoolean("rtl", false) else null }
    // 2026-12-08 (improvement 8): direction and panel mode per series, so a webtoon and a manga each open their own way
    private fun sp(ctx: android.content.Context) = ctx.getSharedPreferences("reader_series", android.content.Context.MODE_PRIVATE)
    private fun one(ctx: android.content.Context, series: String) = if (series.isBlank()) null else runCatching { org.json.JSONObject(sp(ctx).getString(series, null) ?: return null) }.getOrNull()
    fun seriesRtl(ctx: android.content.Context, series: String): Boolean? = one(ctx, series)?.takeIf { it.has("rtl") }?.optBoolean("rtl")
    fun seriesPanels(ctx: android.content.Context, series: String): Boolean? = one(ctx, series)?.takeIf { it.has("panels") }?.optBoolean("panels")
    fun seriesStrip(ctx: android.content.Context, series: String): Boolean? = one(ctx, series)?.takeIf { it.has("strip") }?.optBoolean("strip")
    fun rememberSeries(ctx: android.content.Context, series: String, rtl: Boolean? = null, panels: Boolean? = null, strip: Boolean? = null) {
        if (series.isBlank()) return
        val j = one(ctx, series) ?: org.json.JSONObject()
        rtl?.let { j.put("rtl", it) }; panels?.let { j.put("panels", it) }; strip?.let { j.put("strip", it) }
        sp(ctx).edit().putString(series, j.toString()).apply()
    }
    fun setRtl(ctx: android.content.Context, on: Boolean) =
        ctx.getSharedPreferences("reader", android.content.Context.MODE_PRIVATE).edit().putBoolean("rtl", on).apply()
}

/** A chapter change can leave the old chapter's page index in state for one frame (owner report 2026-11-28:
 *  next/previous chapter showed "Page 1 could not be decoded"). Never render outside the new chapter's pages. */
internal fun mangaRenderPage(page: Int, count: Int): Int =
    if (count <= 0) 0 else page.coerceIn(0, count - 1)


internal const val MANGA_AHEAD_BYTES = 64L * 1024 * 1024

/** Pictures of one chapter by page number. Keeps the page being read and its neighbours; whatever is furthest from the
 *  page being read goes first when they take more than [maxBytes]. The page being read always stays. */
internal class PageShelf<T : Any>(private val maxBytes: Long, private val sizeOf: (T) -> Long) {
    private val held = HashMap<Int, T>()
    @Synchronized operator fun get(page: Int): T? = held[page]
    @Synchronized fun put(page: Int, picture: T, reading: Int) {
        held[page] = picture
        held.keys.filter { kotlin.math.abs(it - reading) > 1 }.forEach { held.remove(it) }
        while (held.size > 1 && held.values.sumOf(sizeOf) > maxBytes)
            held.remove(held.keys.filter { it != reading }.maxWith(compareBy({ kotlin.math.abs(it - reading) }, { -it })))
    }
    @Synchronized fun pages(): Set<Int> = held.keys.toSet()
}

/** Page downloads to let go of when [reading] is opened: too far behind or ahead to be worth keeping. */
internal fun mangaStalePages(asked: Set<Int>, reading: Int): Set<Int> = asked.filter { it < reading - 2 || it > reading + 6 }.toSet()

/** A .cbz chapter read page by page from the server (3.23): page 1 shows as soon as that one image arrives and the
 *  next pages load ahead while you read, like MangaDex / WeebCentral. Null when the server can't (an older server,
 *  .cbr / .pdf chapters) - the reader then downloads the whole file as before. Pages are full quality, as stored. */
private suspend fun remoteChapter(id: String, iid: String): PageDoc? {
    val info = runCatching { Repo.libraryPages(id, "manga", iid) }.getOrNull() ?: return null
    val count = info.optInt("count")
    if (count <= 0) return null
    val scope = kotlinx.coroutines.CoroutineScope(kotlinx.coroutines.SupervisorJob() + Dispatchers.IO)
    val jobs = java.util.concurrent.ConcurrentHashMap<Int, kotlinx.coroutines.Deferred<ByteArray?>>()
    fun get(i: Int): kotlinx.coroutines.Deferred<ByteArray?> =
        jobs.computeIfAbsent(i) { scope.async { runCatching { Repo.libraryPage(id, "manga", iid, i) }.getOrNull() } }
    for (i in 0 until minOf(3, count)) get(i)
    suspend fun bytesOf(i: Int): ByteArray? {
        // A chapter change closes the previous page-doc while its last fetch may still be in flight. Retry a
        // failed page once with a fresh request before declaring it undecodable (owner report 2026-11-28).
        mangaStalePages(jobs.keys.toSet(), i).forEach { jobs.remove(it)?.cancel() }   // keep memory small
        var bytes = get(i).await()
        if (bytes == null) { jobs.remove(i); bytes = get(i).await() }
        for (k in 1..3) if (i + k < count) get(i + k)                                   // read ahead
        return bytes
    }
    return PageDoc("", count, { i, _ ->
        val bytes = bytesOf(i)
        if (bytes == null) null else BookParsers.decodePage(bytes, "page ${i + 1}") ?: run { jobs.remove(i); null }   // Try again fetches it anew
    }, { scope.coroutineContext[kotlinx.coroutines.Job]?.cancel() }).apply { raw = { i -> bytesOf(i) } }
}
