package dev.homelab.phone

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.net.Uri
import android.util.LruCache
import androidx.annotation.OptIn
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.size
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.GridItemSpan
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.items
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Slider
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.media3.common.C
import androidx.media3.common.MediaItem
import androidx.media3.common.MimeTypes
import androidx.media3.common.PlaybackException
import androidx.media3.common.Player
import androidx.media3.common.util.UnstableApi
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.trackselection.DefaultTrackSelector
import androidx.media3.ui.PlayerView
import androidx.navigation.NavHostController
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Semaphore
import kotlinx.coroutines.sync.withPermit
import kotlinx.coroutines.withContext
import org.json.JSONObject

/*
 * Movies through Jellyfin (2.64, owner: "upgrade the app's movie watcher and connect it to Jellyfin"). When the server
 * has Jellyfin connected, Library > Movies browses it - posters, Continue watching, overviews - and plays through the
 * server's media ticket (direct play, or a transcode that seeks by asking again with start_s), reporting progress, so
 * a film stopped on the phone resumes on the TV and the other way round. Without Jellyfin the old library list opens.
 * Videos stream over the home Wi-Fi or Tailscale only, never the free tunnel.
 */

private val P get() = ThemeState.palette

internal object Posters {
    // 2026-11-23 review (owner: "make loading faster"): 8 at a time, a copy on the phone so a poster seen once shows
    // at once next time (also after a restart, also offline), and a larger memory cache.
    val cache = object : LruCache<String, Bitmap>(40 * 1024 * 1024) { override fun sizeOf(key: String, value: Bitmap) = value.byteCount }
    val gate = Semaphore(8)
    private val dir by lazy { java.io.File(Repo.app.cacheDir, "jfposters").apply { mkdirs() } }
    private fun fileFor(key: String) = java.io.File(dir, Integer.toHexString(key.hashCode()) + "-" + key.length + ".img")
    suspend fun get(id: String, path: String, w: Int): Bitmap? {
        val key = "$id|$path|$w"
        cache.get(key)?.let { return it }
        withContext(Dispatchers.IO) { fileFor(key).takeIf { it.isFile && it.length() > 0 }?.readBytes() }?.let { b ->
            withContext(Dispatchers.Default) { BitmapFactory.decodeByteArray(b, 0, b.size) }?.let { cache.put(key, it); return it }
        }
        return gate.withPermit {
            cache.get(key) ?: runCatching {
                val b = Repo.jfImage(id, path, w)
                withContext(Dispatchers.IO) { runCatching { fileFor(key).writeBytes(b) } }
                withContext(Dispatchers.Default) { BitmapFactory.decodeByteArray(b, 0, b.size) }
            }.getOrNull()?.also { cache.put(key, it) }
                // 2026-12-17 (pick 5): no server - the cover saved with an episode kept on the phone (PhoneSpace)
                ?: withContext(Dispatchers.IO) { PhoneSpace.coverFile(Repo.app, id, "jf", path.substringAfterLast('/')).takeIf { it.isFile }
                    ?.let { BitmapFactory.decodeFile(it.path) } }
        }
    }
    fun peek(id: String, path: String, w: Int): Bitmap? = cache.get("$id|$path|$w")
}

@Composable
internal fun Poster(id: String, item: JSONObject, modifier: Modifier, w: Int = 300) {
    val path = item.optString("image").takeIf { it.isNotBlank() && it != "null" }
    var bmp by remember(path) { mutableStateOf(path?.let { Posters.peek(id, it, w) }) }   // no blank flash when cached
    if (path != null && bmp == null) LaunchedEffect(path) { bmp = Posters.get(id, path, w) }
    Box(Modifier.coverGlow(bmp).then(modifier).clip(panelShape()).background(P.fill).holo(), contentAlignment = Alignment.Center) {
        bmp?.let { Image(it.asImageBitmap(), item.optString("name"), Modifier.fillMaxSize(), contentScale = ContentScale.Crop) }
            ?: Text(item.optString("name"), fontSize = 11.sp, color = P.mute, maxLines = 3, modifier = Modifier.padding(6.dp))
        // improvement 3 (2026-12-08): one badge on every poster - on the phone / coming to it
        if (item.optString("type") in setOf("Movie", "Episode")) CoverBadge(id, "jf", item.optString("id"), Modifier.align(Alignment.TopEnd))
    }
}

/** The few facts [Poster] reads, with another picture: a copy of the whole row was made on every redraw. */
internal fun withImage(o: JSONObject, image: String): JSONObject =
    JSONObject().put("id", o.optString("id")).put("name", o.optString("name")).put("type", o.optString("type")).put("image", image)

internal fun timeLabel(s: Double): String {
    val t = s.toLong()
    return if (t >= 3600) "%d:%02d:%02d".format(t / 3600, t % 3600 / 60, t % 60) else "%d:%02d".format(t / 60, t % 60)
}

/**
 * Task 5 (2026-11-29): a library probe can fail once while the server is fine. Once a Jellyfin library has loaded,
 * keep it for the whole navigation entry, so pressing Back from jfdetail never swaps the feed for the empty fallback.
 * `found == null` is a failed probe, `emptyList()` is a real answer with no libraries of this type.
 */
internal data class JfLibraryCache(
    val libs: List<JSONObject>? = null,
    val loaded: Boolean = false,
    val useFiles: Boolean = false,
)

internal fun jfLibraryAfterProbe(state: JfLibraryCache, found: List<JSONObject>?, featureMissing: Boolean): JfLibraryCache =
    when {
        !found.isNullOrEmpty() -> JfLibraryCache(found, true, false)
        state.loaded -> state.copy(useFiles = false)   // a loaded feed wins over a later failure (also a 404)
        found != null || featureMissing -> JfLibraryCache(null, false, true)
        else -> state                                  // transient failure before the first load: keep waiting
    }

internal enum class JfLibraryView { Loading, Browse, Files, Offline, NoLibrary }

internal fun jfLibraryView(state: JfLibraryCache, jellyfinAvailable: Boolean, hasFileFallback: Boolean): JfLibraryView =
    when {
        state.libs != null && !state.useFiles -> JfLibraryView.Browse
        !state.useFiles -> JfLibraryView.Loading
        !jellyfinAvailable -> JfLibraryView.Offline
        hasFileFallback -> JfLibraryView.Files
        else -> JfLibraryView.NoLibrary
    }

/** A Jellyfin Series is a folder in the API but must open jfdetail; real folders (seasons) still use the grid. */
internal enum class JfTapTarget { Detail, Folder }

internal fun jfTapTarget(item: JSONObject, isSeriesPage: Boolean): JfTapTarget {
    val type = item.optString("type")
    val media = type.equals("Movie", true) || type.equals("Series", true) || type.equals("Episode", true)
    return when {
        isSeriesPage || media -> JfTapTarget.Detail
        item.optBoolean("is_folder") -> JfTapTarget.Folder
        else -> JfTapTarget.Detail
    }
}

/** Library > Movies: Jellyfin when the server has it, else the old file list. */
@Composable
fun MoviesScreen(id: String, nav: NavHostController) =
    JellyfinLibraryScreen(id, nav, "Movies", null, null, "movies")

/** Owner request 2026-11-22: Series is its own page, like Books and Manga — not mixed into Movies. */
@Composable
fun SeriesScreen(id: String, nav: NavHostController) =
    JellyfinLibraryScreen(id, nav, "Series", "tvshows", "Series", null)

@Composable
private fun JellyfinLibraryScreen(
    id: String, nav: NavHostController, title: String, onlyType: String?, itemType: String?, fallbackKind: String?,
) {
    // Kept in the NavBackStackEntry's ViewModel: navigating to jfdetail disposes this composition, but not the
    // entry. Separate keys for Films and Series, which share the Watch hub entry and its ViewModel store.
    val cacheKey = "jf:$id:${if (onlyType == "tvshows" || title == "Series") "series" else "movies"}"
    var library by rememberNavCached(cacheKey, JfLibraryCache())
    LaunchedEffect(id) {
        val got = runCatching { Features.probe(id, "jellyfin") { Repo.jfLibraries(id) } }.getOrNull()
        val wanted = if (onlyType == "tvshows") setOf("tvshows", "mixed", "")
            else setOf("movies", "homevideos", "mixed", "")
        val found = got?.optJSONArray("libraries").objects().filter { it.optString("type").lowercase() in wanted }
        library = jfLibraryAfterProbe(library, found, !Features.has(id, "jellyfin"))
    }
    // 404/405 means this server has no Jellyfin feature; any other failed probe is a connection problem, so show
    // the finished copies kept on the phone instead of an empty file list (owner 2026-11-28).
    when (jfLibraryView(library, Features.has(id, "jellyfin"), fallbackKind != null)) {
        JfLibraryView.Offline -> OfflineVideoShelf(id, nav,
            if (fallbackKind == null) "Series on this phone" else "Films on this phone")
        JfLibraryView.Files -> LibraryScreen(id, fallbackKind!!, nav)
        JfLibraryView.NoLibrary -> Column(Modifier.fillMaxSize()) {
            HlBackHeader("Series", { nav.popBackStack() }, kicker = "Library // Series")
            Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Hint("No TV shows library on Jellyfin. Series downloads live under Downloads › Series downloads (Sonarr).")
                HlButton("Open Sonarr", small = true) { nav.navigate("arr/${Uri.encode(id)}/sonarr") }
                HlButton("Videos on this phone", small = true) { nav.navigate("offlinevideo/${Uri.encode(id)}") }
            }
        }
        JfLibraryView.Loading -> Column(Modifier.fillMaxSize()) {
            HlBackHeader(title, { nav.popBackStack() }, kicker = "Library // $title")
            Column(Modifier.padding(16.dp)) { Skeleton(Modifier.fillMaxWidth().aspectRatio(4f / 3.4f), 22.dp); Spacer(Modifier.height(16.dp)); SkeletonPosters(1) }
        }
        JfLibraryView.Browse -> JellyfinBrowse(id, library.libs!!, nav, onlyType = onlyType, itemType = itemType,
            // an explicit Files choice drops the cached feed; the next probe can load it again
            screenTitle = title, files = { library = JfLibraryCache(useFiles = true) })
    }
}

@kotlin.OptIn(androidx.compose.foundation.ExperimentalFoundationApi::class)
@Composable
private fun JellyfinBrowse(
    id: String, libs: List<JSONObject>, nav: NavHostController,
    onlyType: String? = null, itemType: String? = null, screenTitle: String = "Movies", files: () -> Unit,
) {
    val r = rememberRunner()
    val isSeriesPage = itemType == "Series" || screenTitle == "Series"
    // Task 5: the feed, folder path and the opened item must survive navigation to jfdetail and Back. Watch hub
    // hosts Movies and Series in one destination, so their cache keys must differ.
    val browseKey = "jf:$id:${if (isSeriesPage) "series" else "movies"}"
    // 2026-11-26: Series and Anime are separate shelves. Sonarr's `anime` tag is the authority; the agent sends
    // both normalised title sets in one small call. Empty sets fail open if Sonarr or the route is unavailable.
    var titles by remember { mutableStateOf(MediaTitles()) }
    LaunchedEffect(id) { titles = MediaSplit.parse(runCatching { Repo.mediaSplit(id) }.getOrNull()) }
    // 2026-11-28 (owner): the main shelves hold finished files only. A torrent still downloading/hashing
    // is reachable through the small Partials button, not mixed into films and series.
    var partial by remember { mutableStateOf<List<String>>(emptyList()) }
    LaunchedEffect(id) {
        partial = runCatching { (Repo.torrents(id) as? org.json.JSONObject)?.optJSONArray("torrents").objects() }
            .getOrDefault(emptyList()).let { PartialDownloads.active(it) }
    }
    fun visible(rows: List<JSONObject>): List<JSONObject> = if (isSeriesPage) MediaSplit.withinSeries(rows, titles) else rows
    // 2026-11-29 (owner: VisionQuest shows, then disappears): a Jellyfin series row exists only because its library
    // files exist, so one episode still downloading must not hide the whole show once the torrent list arrives.
    // Films keep the finished-only rule.
    fun complete(rows: List<JSONObject>): List<JSONObject> =
        if (isSeriesPage) visible(rows) else PartialDownloads.completeOnly(visible(rows), partial)
    var lib by rememberNavCached("$browseKey:lib", libs.first().optString("id"))
    var path by rememberNavCached<List<JSONObject>>("$browseKey:path", emptyList())  // folders opened (a series, a season)
    var q by rememberNavCached("$browseKey:q", "")
    var sort by rememberNavCached("$browseKey:sort", "SortName")
    var items by rememberNavCached<List<JSONObject>>("$browseKey:items", emptyList())
    var resume by rememberNavCached<List<JSONObject>>("$browseKey:resume", emptyList())
    var open by rememberNavCached<JSONObject?>("$browseKey:open", null)
    var peek by remember { mutableStateOf<JSONObject?>(null) }
    peek?.let { pk ->
        val playable = pk.optString("type") in setOf("Movie", "Episode")
        PeekCard(pk.optString("name"), listOfNotNull(pk.opt("year")?.toString()?.takeIf { it != "null" && it.isNotBlank() },
                pk.optLong("runtime_s").takeIf { it > 0 }?.let { "${it / 60} min" }, pk.optJSONArray("genres")?.optString(0)).joinToString(" · "),
            pk.optString("overview"), cover = { m -> Poster(id, pk, m.aspectRatio(2f / 3f), 300) },
            primary = if (playable) (if (pk.optLong("resume_s") > 0) "Resume" else "Play") to {
                nav.navigate("jfplay/${Uri.encode(id)}/${Uri.encode(pk.optString("id"))}?start=${pk.optLong("resume_s")}") } else null,
            open = { open = pk }, onDismiss = { peek = null },
            rate = Triple(id, if (pk.optString("type") in setOf("Series", "Episode")) "series" else "movie", pk.optString("id")))
    }
    var getMovie by remember { mutableStateOf<String?>(null) }   // 2.69: "Get this movie" (GetMovie.kt)
    var tick by remember { mutableIntStateOf(0) }
    val scope = rememberCoroutineScope()
    val selection = remember(id) { SelectionState<JSONObject> { it.optString("id").ifBlank { it.optString("name") } } }
    var jfMsg by remember { mutableStateOf<String?>(null) }
    var confirmBulkDelete by remember { mutableStateOf(false) }
    // Netflix-style feed at the top level (2026-11-22); "Browse all" switches to the poster grid below.
    var browseAll by rememberNavCached("$browseKey:browseAll", false)
    var feed by rememberNavCached<List<JSONObject>?>("$browseKey:feed", null)
    // 2026-11-29: Back from jfdetail returns to the same spot in the feed, not the top.
    var feedScroll by rememberNavCached("$browseKey:feedScroll", 0)
    val feedListState = rememberLazyListState(initialFirstVisibleItemIndex = feedScroll)
    DisposableEffect(feedListState) { onDispose { feedScroll = feedListState.firstVisibleItemIndex } }
    var popularPick by remember { mutableStateOf<PopularItem?>(null) }
    val popularKind = if (itemType == "Series" || screenTitle == "Series") "tv" else "movies"
    // 2026-11-23 long storage: finished films/series can be hidden from these lists (LongStoreUi.kt)
    val hidden = rememberHidden(id, popularKind)
    // 2026-11-30 (owner): "pick a random series / film" - only ones not watched yet (Jellyfin's played flag), with
    // the anime split and long storage respected like the shelves themselves.
    var randomBusy by remember { mutableStateOf(false) }
    fun randomPick() {
        if (randomBusy) return
        randomBusy = true; jfMsg = "Picking something…"
        scope.launch {
            val all = runCatching {
                Repo.jfItems(id, lib, "", itemType ?: "Movie", 0, "SortName", limit = 1000)?.optJSONArray("items").objects()
            }.getOrDefault(emptyList())
            val hit = RandomPick.pick(visible(all).filter { it.optString("id") !in hidden }, ok = RandomPick::unwatched)
            jfMsg = if (hit == null) RandomPick.NOTHING else "🎲 ${hit.optString("name")}"
            if (hit != null) open = hit
            randomBusy = false
        }
    }
    var showLong by remember { mutableStateOf(false) }
    if (showLong) LongStoreDialog(id, popularKind, { showLong = false }) { tick++ }
    var menuItem by remember { mutableStateOf<JSONObject?>(null) }
    if (!selection.active) menuItem?.let { m ->
        val k = when (m.optString("type")) { "Series" -> "tv"; "Movie" -> "movies"; else -> popularKind }
        MediaItemMenu(id, m, k, onOpen = { if (jfTapTarget(m, isSeriesPage) == JfTapTarget.Folder) path = path + m else open = m },
            onClose = { menuItem = null }, onChanged = { tick++ },
            extra = if (onlyType == null && m.optString("type") == "Movie") { close -> TextButton(onClick = {
                close(); getMovie = m.optString("name") + (m.optInt("year").takeIf { y -> y > 0 }?.let { y -> " $y" } ?: "")
            }) { Text("Get another copy (Radarr)") } } else null)
    }
    val feedShown = complete(feed ?: emptyList())
    val resumeShown = complete(resume)
    // Series shows episodes here; Movies shows films. Both must honour the Sonarr anime split.
    val resumeFeed = if (itemType == null) resumeShown else resumeShown.filter { it.optString("type") == "Episode" }
    val finished = feedShown.filter { it.optBoolean("played") && it.optString("type") in setOf("Movie", "Series") }
        .map { it.optString("id") to it.optString("name") }
    LaunchedEffect(id, lib, tick) {
        feed = attempt { Repo.jfItems(id, lib, "", itemType ?: "", 0, "DateCreated")?.optJSONArray("items").objects() }
            .getOrDefault(emptyList()).filter { itemType == null || it.optString("type").equals(itemType, ignoreCase = true) }
    }
    LaunchedEffect(id, tick) { resume = attempt { Repo.jfResume(id)?.optJSONArray("items").objects() }.getOrDefault(emptyList()) }
    LaunchedEffect(id, lib, path.size, q, sort, tick) {
        delay(250)
        val parent = path.lastOrNull()?.optString("id") ?: lib
        val term = q; val order = sort
        r.run {
            val jfType = itemType ?: if (term.isBlank()) "" else "Movie,Series"
            val got = Repo.jfItems(id, if (term.isBlank()) parent else "", term, jfType, 0, order)?.optJSONArray("items").objects()
            // a slow answer for the folder left meanwhile must not fill the one that is open now
            if (parent == (path.lastOrNull()?.optString("id") ?: lib) && term == q && order == sort) items = got
        }
    }
    SelectionBackHandler(selection)
    androidx.activity.compose.BackHandler(enabled = !selection.active && path.isNotEmpty()) { path = path.dropLast(1) }
    androidx.activity.compose.BackHandler(enabled = !selection.active && path.isEmpty() && browseAll && q.isBlank()) { browseAll = false }
    // review 2 #10: a full detail page instead of the old dialog
    LaunchedEffect(open) { open?.let { target -> open = null; nav.navigate("jfdetail/${Uri.encode(id)}/${Uri.encode(target.optString("id"))}") } }
    getMovie?.let { t -> GetMovieDialog(id, t) { getMovie = null } }
    popularPick?.let { p -> PopularDialog(id, p) { popularPick = null } }
    val shown = complete(if (itemType == null) items else items.filter { it.optString("type").equals(itemType, ignoreCase = true) })
        .filter { it.optString("id") !in hidden }
    val wantFeed = path.isEmpty() && q.isBlank() && !browseAll && feed != null
    // Bulk actions (including Delete) must only touch rows the user can actually see and tick:
    // visible, not in long storage, and a real Movie/Series. Never pull from raw feed/items/resume —
    // those include folders, episodes, wide Continue cards and hidden rows that have no selection badge.
    val bulkSource: List<JSONObject> =
        (if (wantFeed) feedShown.filter { it.optString("id") !in hidden } else shown)
            .filter { it.optString("type") in setOf("Movie", "Series") }
    fun bulkTargets(): List<JSONObject> = bulkSource
        .associateBy { selection.key(it) }.values.filter { selection.isSelected(it) }
    fun kindOf(m: JSONObject): String = when (m.optString("type")) { "Series" -> "tv"; "Movie" -> "movies"; else -> popularKind }
    suspend fun doneBulk(ok: Int, total: Int, label: String) {
        LongStore.refresh(id)
        tick++
        selection.clear()
        jfMsg = if (ok == total) "$label $ok" else "$label $ok of $total"
    }
    fun bulkPlayed(played: Boolean) {
        val targets = bulkTargets()
        if (targets.isEmpty()) return
        scope.launch {
            var ok = 0
            for (m in targets) runCatching { Repo.jfPlayed(id, selection.key(m), played) }.onSuccess { ok++ }
            doneBulk(ok, targets.size, if (played) "Marked watched:" else "Marked unwatched:")
        }
    }
    fun bulkMoveWatched() {
        val targets = bulkTargets()
        if (targets.isEmpty()) return
        scope.launch {
            var ok = 0
            for (m in targets) runCatching {
                Repo.longstoreHide(id, kindOf(m), selection.key(m), m.optString("name"), true)
            }.onSuccess { ok++ }
            doneBulk(ok, targets.size, "Sent to Watched:")
        }
    }
    fun bulkDelete() {
        val targets = bulkTargets()
        if (targets.isEmpty()) return
        scope.launch {
            var ok = 0
            for (m in targets) runCatching { Repo.longstoreDelete(id, kindOf(m), selection.key(m)) }.onSuccess { ok++ }
            doneBulk(ok, targets.size, "Deleted")
        }
    }
    val selectionActions: @Composable androidx.compose.foundation.layout.RowScope.() -> Unit = {
        HlButton("Mark watched", small = true) { bulkPlayed(true) }
        HlButton("Mark unwatched", small = true) { bulkPlayed(false) }
        HlButton("Move to Watched", small = true) { bulkMoveWatched() }
        HlButton("Delete…", small = true, color = Bad) { confirmBulkDelete = true }
    }
    if (confirmBulkDelete) AlertDialog(onDismissRequest = { confirmBulkDelete = false },
        title = { Text("Delete ${selection.selected.size} titles?") },
        text = { Text("The files go to the library's trash folder on the server (they can be put back from the PC), and Radarr or Sonarr stops downloading them again.") },
        confirmButton = {
            TextButton(onClick = { confirmBulkDelete = false; bulkDelete() }) { Text("Delete", color = Bad) }
        },
        dismissButton = { TextButton(onClick = { confirmBulkDelete = false }) { Text("Cancel") } })
    // 2026-11-23: while the feed loads, show its shape (hero + a row) instead of flashing the empty grid
    if (path.isEmpty() && q.isBlank() && !browseAll && feed == null) {
        Column(Modifier.fillMaxSize().padding(horizontal = 16.dp), verticalArrangement = Arrangement.spacedBy(16.dp)) {
            Skeleton(Modifier.fillMaxWidth().height(52.dp))
            Skeleton(Modifier.fillMaxWidth().aspectRatio(4f / 3.4f), 22.dp)
            SkeletonPosters(1)
        }
        return
    }
    // 2026-12-09 (owner: "a filter to only see the ones downloaded to the phone"): Films / Series › On phone
    val phoneWant = if (isSeriesPage) "Series" else "Film"
    val phoneN = phoneCopyCount(id, phoneWant)
    var onPhone by androidx.compose.runtime.saveable.rememberSaveable(isSeriesPage) { mutableStateOf(false) }
    if (wantFeed) { Column(Modifier.fillMaxSize()) {
        // 2026-12-07 (owner screenshot): inside the Watch tab the header kept its full height for these buttons (big gaps,
        // "Select" cut off). There they are one compact, sideways-scrolling row of chips.
        if (LocalInHub.current) Row(Modifier.fillMaxWidth().sideScroll().padding(horizontal = 16.dp, vertical = 4.dp),
            horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            HlChip("On phone ($phoneN)", onPhone) { onPhone = !onPhone }
            HlChip("🎲 Random", false) { if (!randomBusy) randomPick() }
            HlChip("Watched", false) { showLong = true }
            HlChip("Partials", false) { nav.navigate("downloads/${Uri.encode(id)}") }
            HlChip("Files", false) { files() }
            HlChip("Import list", false) { nav.navigate("mediaimport/${Uri.encode(id)}") }
            HlChip("Select", selection.active) { menuItem = null; if (selection.active) selection.clear() else selection.start() }
        } else HlBackHeader(screenTitle, { if (selection.active) selection.clear() else nav.popBackStack() }, kicker = "Library // Jellyfin") {
            HlChip("On phone ($phoneN)", onPhone) { onPhone = !onPhone }
            TextButton(onClick = { randomPick() }, enabled = !randomBusy) { IconText("🎲 Random") }
            TextButton(onClick = { showLong = true }) { Text("Watched") }
            TextButton(onClick = { nav.navigate("downloads/${Uri.encode(id)}") }) { Text("Partials", fontSize = 11.sp) }
            TextButton(onClick = files) { Text("Files") }
            TextButton(onClick = { nav.navigate("mediaimport/${Uri.encode(id)}") }) { Text("Import list") }
            HlChip("Select", selection.active) { menuItem = null; if (selection.active) selection.clear() else selection.start() }
        }
        if (selection.active) SelectionBar(selection, bulkSource,
            modifier = Modifier.padding(horizontal = 16.dp), actions = selectionActions)
        jfMsg?.let { Text(it, fontSize = 12.sp, color = P.acc, modifier = Modifier.padding(horizontal = 16.dp)) }
        if (onPhone) PhoneCopiesShelf(id, nav, phoneWant, Modifier.weight(1f))
        else Refreshable({ tick++ }) { StreamFeed(id, feedShown.filter { it.optString("id") !in hidden }, resumeFeed,
            header = {
                Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    FinishedPrompt(id, popularKind, finished) { tick++ }
                    // 2026-11-23 (owner): the bar opens the search screen, where Popular and For you live
                    SearchLauncher(if (popularKind == "tv") "Search series and films" else "Search films and series") {
                        nav.navigate("search/${Uri.encode(id)}/$popularKind")
                    }
                    if (libs.size > 1) ChipRow { libs.forEach { l -> HlChip(l.optString("name"), lib == l.optString("id")) { lib = l.optString("id") } } }
                }
            },
            onOpen = { if (jfTapTarget(it, isSeriesPage) == JfTapTarget.Folder) path = path + it else open = it },
            onPlay = { nav.navigate("jfplay/${Uri.encode(id)}/${Uri.encode(it.optString("id"))}?start=${it.optDouble("resume_s", 0.0).toLong()}") },
            onBrowseAll = { browseAll = true }, onLong = { menuItem = it }, selection = selection,
            listState = feedListState) }
        }
        return
    }
    Column(Modifier.fillMaxSize()) {
        HlBackHeader(path.lastOrNull()?.optString("name") ?: screenTitle, {
            when {
                selection.active -> selection.clear()
                path.isNotEmpty() -> path = path.dropLast(1)
                else -> nav.popBackStack()
            }
        }, kicker = "Library // Jellyfin") {
            TextButton(onClick = { randomPick() }, enabled = !randomBusy) { IconText("🎲 Random") }
            TextButton(onClick = { showLong = true }) { Text("Watched") }
            TextButton(onClick = { nav.navigate("downloads/${Uri.encode(id)}") }) { Text("Partials", fontSize = 11.sp) }
            TextButton(onClick = files) { Text("Files") }
            TextButton(onClick = { nav.navigate("mediaimport/${Uri.encode(id)}") }) { Text("Import list") }
            HlChip("Select", selection.active) { menuItem = null; if (selection.active) selection.clear() else selection.start() }
        }
        if (selection.active) SelectionBar(selection, bulkSource,
            modifier = Modifier.padding(horizontal = 16.dp), actions = selectionActions)
        jfMsg?.let { Text(it, fontSize = 12.sp, color = P.acc, modifier = Modifier.padding(horizontal = 16.dp)) }
        LazyVerticalGrid(GridCells.Adaptive(108.dp), Modifier.weight(1f), contentPadding = PaddingValues(16.dp, 0.dp, 16.dp, 16.dp),
            horizontalArrangement = Arrangement.spacedBy(10.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
            item(span = { GridItemSpan(maxLineSpan) }) {
                Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    SearchLauncher(if (popularKind == "tv") "Search series and films" else "Search films and series") {
                        nav.navigate("search/${Uri.encode(id)}/$popularKind")
                    }
                    if (path.isEmpty() && q.isBlank()) ChipRow {
                        if (libs.size > 1) libs.forEach { l -> HlChip(l.optString("name"), lib == l.optString("id")) { lib = l.optString("id") } }
                        listOf("SortName" to "A–Z", "DateCreated" to "Added", "PremiereDate" to "Year").forEach { (k, label) -> HlChip(label, sort == k) { sort = k } }
                    }
                    r.error?.let { Text(friendlyError(Exception(it)), color = Bad, fontSize = 12.sp) }
                    if (onlyType == null && q.trim().length >= 2) TextButton(onClick = { getMovie = q.trim() }) { Text("Not here? Get \"${q.trim()}\" with Radarr", fontSize = 12.sp) }
                    if (resumeFeed.isNotEmpty() && path.isEmpty() && q.isBlank()) {
                        GroupLbl("Continue watching")
                        LazyRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            itemsSafe(resumeFeed, key = { "r" + it.optString("id") }) { it2 ->
                                Column(Modifier.width(150.dp).clickable { open = it2 }) {
                                    Poster(id, withImage(it2, it2.optString("backdrop").ifBlank { it2.optString("image") }), Modifier.fillMaxWidth().aspectRatio(16f / 9f), 400)
                                    HlProgress((it2.optDouble("played_pct", 0.0) / 100).toFloat())
                                    Text(listOfNotNull(it2.optString("series").takeIf { s -> s.isNotBlank() && s != "null" }, it2.optString("name")).joinToString(" · "),
                                        fontSize = 11.5.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
                                    // 2026-12-06 (idea 3, owner pick): "24 min left" instead of a bare bar
                                    timeLeft(it2)?.let { Text(it, fontSize = 10.5.sp, color = ThemeState.palette.mute, maxLines = 1, overflow = TextOverflow.Ellipsis) }
                                }
                            }
                        }
                        GroupLbl("All")
                    }
                }
            }
            itemsSafe(shown, key = { it.optString("id") }) { it2 ->
                val selectable = it2.optString("type") in setOf("Movie", "Series")
                // 2026-12-06 (owner: "hold a cover to peek - make it a single press"): a tap on a film or series shows the peek card
                val tap: () -> Unit = { if (jfTapTarget(it2, isSeriesPage) == JfTapTarget.Folder) { path = path + it2; q = "" }
                    else peek = it2 }   // 2026-12-07: every theme, not only the glass ones
                val tileModifier = if (selectable)
                    Modifier.selectionClickable(selection, it2, onClick = tap, onLongClick = { menuItem = it2 })
                else Modifier.combinedClickable(onClick = tap)
                Column(tileModifier) {
                    val episode = it2.optString("type") == "Episode" || it2.optInt("episode") > 0
                    Box {
                        Poster(id, withImage(it2,
                            if (episode) it2.optString("backdrop").ifBlank { it2.optString("image") } else it2.optString("image")),
                            Modifier.fillMaxWidth().aspectRatio(if (episode) 16f / 9f else 2f / 3f),
                            if (episode) 400 else 300)
                        if (selection.active && selectable) SelectionBadge(selection.isSelected(it2),
                            Modifier.align(Alignment.TopStart).padding(4.dp))
                        if (it2.optBoolean("played")) Text("✓", color = P.bg, fontSize = 11.sp,
                            modifier = Modifier.align(Alignment.TopEnd).padding(4.dp).clip(panelShape()).background(Good).padding(horizontal = 5.dp))
                    }
                    if (it2.optDouble("played_pct", 0.0) > 0 && !it2.optBoolean("played")) HlProgress((it2.optDouble("played_pct") / 100).toFloat())
                    Text(it2.optString("name"), fontSize = 12.sp, maxLines = 2, overflow = TextOverflow.Ellipsis)
                    if (episode) it2.optString("overview").takeIf { it.isNotBlank() && it != "null" }?.let { desc ->
                        Text(desc, fontSize = 11.sp, color = P.mute, maxLines = 2, overflow = TextOverflow.Ellipsis)
                    }
                    Lbl(listOfNotNull(it2.optInt("year").takeIf { y -> y > 0 }?.toString(),
                        it2.optInt("episode").takeIf { e -> e > 0 }?.let { e -> "E$e" },
                        it2.optInt("child_count").takeIf { c -> c > 0 && it2.optBoolean("is_folder") }?.let { c -> "$c items" }).joinToString(" · "))
                }
            }
        }
    }
}

/** The same key the server's media_progress.py makes, so a film or episode resumes across phone/watch/WebUI. */
private fun mediaProgressKey(meta: JSONObject?, fallbackId: String): String? {
    val m = meta ?: return null
    val type = m.optString("type")
    val season = m.optInt("season", 0)
    val episode = m.optInt("episode", 0)
    if (type.equals("Episode", ignoreCase = true) || (type.isBlank() && episode > 0)) {
        val series = m.optString("series").ifBlank { m.optString("name") }
        val slug = Regex("[^A-Za-z0-9._-]+").replace(series.lowercase(java.util.Locale.ROOT), "-").trim('-').take(120)
        return "e:$slug:s${season.coerceAtLeast(0)}e${episode.coerceAtLeast(0)}"
    }
    if (type.equals("Movie", ignoreCase = true) || type.isBlank() || type.equals("Episode", ignoreCase = true))
        return "m:" + m.optString("id").ifBlank { fallbackId }
    return null
}

/** Plays one Jellyfin item through the server's media ticket, reporting progress to Jellyfin. */
@OptIn(UnstableApi::class)
@Composable
fun JellyfinPlayerScreen(id: String, iid: String, startS: Long, nav: NavHostController,
                         next: String = "", nextStartS: Long = 0L) {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    var error by remember { mutableStateOf<String?>(null) }
    var title by remember { mutableStateOf("") }
    var meta by remember { mutableStateOf<JSONObject?>(null) }
    var info by remember { mutableStateOf<JSONObject?>(null) }
    var offset by remember { mutableStateOf(startS.toDouble()) }       // a transcode starts at start_s: its 0 is this
    var reloading by remember { mutableStateOf(false) }
    val trackSelector = remember { DefaultTrackSelector(ctx) }
    val player = remember { ExoPlayer.Builder(ctx).setTrackSelector(trackSelector).build() }
    var posLabel by remember { mutableStateOf("") }
    var forceTranscode by remember { mutableStateOf(false) }   // set once when this phone couldn't decode the direct stream
    var localPlayback by remember { mutableStateOf(false) }     // a copy kept on this phone plays with no connection
    var localTracksPicked by remember { mutableStateOf(false) } // 2026-12-13: language picked once per kept episode
    val fullscreen = rememberFullscreen()                       // owner: Full screen button in every watcher
    // 2026-11-29 (owner: anime on a transcode can't seek and shows no total time): ExoPlayer only sees the part of a
    // transcode from start_s on, with no known length, so transcodes get their own controls on the real timeline.
    var posS by remember { mutableStateOf(startS.toDouble()) }
    var durS by remember { mutableStateOf(0.0) }
    var dragS by remember { mutableStateOf<Float?>(null) }
    var showControls by remember { mutableStateOf(true) }
    var playing by remember { mutableStateOf(false) }
    // 2026-11-30 (owner): dub/sub and subtitle choice, kept across episodes and reads from this picker.
    var langChoice by remember { mutableStateOf(PlayLanguage.load(ctx)) }
    var showLanguage by remember { mutableStateOf(false) }
    // Next episode: from the caller when it knew it, else asked from the server (Netflix-style card near the end)
    var nextId by remember { mutableStateOf(next) }
    var nextStart by remember { mutableStateOf(nextStartS) }
    var nextName by remember { mutableStateOf("") }
    var nextDismissed by remember { mutableStateOf(false) }

    suspend fun load(start: Double) {
        error = null
        // 2026-11-28 (owner: show films/series/anime with no Wi-Fi): a finished copy kept on the phone wins.
        // No ticket, no transcode and no progress report until the server is reachable again.
        val local = OfflineMedia.localFile(ctx, id, "jf", iid) ?: OfflineMedia.localFile(ctx, id, "movies", iid)
        // 2026-12-13: the language choice is applied BEFORE the kept-copy shortcut (it used to be set only for streams,
        // so kept episodes played the file's default track: French audio, Japanese subtitles). Exact tracks are then
        // picked in onTracksChanged (PlayLanguage.pickLocal) once the file's tracks are known.
        localTracksPicked = false
        if (local != null) {
            trackSelector.setParameters(trackSelector.buildUponParameters()
                .setPreferredAudioLanguage(if (langChoice.audio == PlayLanguage.AUDIO_ENGLISH) "en" else null)
                .setPreferredTextLanguage(if (langChoice.subtitle == PlayLanguage.SUB_ENGLISH) "en" else null)
                .setRendererDisabled(C.TRACK_TYPE_TEXT, langChoice.subtitle == PlayLanguage.SUB_OFF))
            info = null
            localPlayback = true
            offset = 0.0   // the whole file is here: the player's own time is the film's time
            player.setMediaItem(MediaItem.fromUri(Uri.fromFile(local)))
            player.prepare()
            if (start > 0) player.seekTo((start * 1000).toLong())
            player.playWhenReady = true
            return
        }
        localPlayback = false
        // 2.66: ask first (that call also finds the route: home Wi-Fi, else Tailscale, else tunnel), then stream on that route.
        // The phone says what it can decode, so the server direct-plays whenever it can and transcodes only when it must.
        val caps = DeviceCodecs.caps(ctx, Repo.api.routes.value[id]).put("transcode", forceTranscode)
        // 2026-11-30: the phone's language choice is sent to Jellyfin (matters for a transcode) AND applied to
        // ExoPlayer's own tracks (matters for a direct MKV, where the server cannot remux the audio).
        val tracks = PlayLanguage.resolve(langChoice, meta)
        trackSelector.setParameters(trackSelector.buildUponParameters()
            .setPreferredAudioLanguage(if (langChoice.audio == PlayLanguage.AUDIO_ENGLISH) "en" else null)
            .setPreferredTextLanguage(if (langChoice.subtitle == PlayLanguage.SUB_ENGLISH) "en" else null)
            .setRendererDisabled(C.TRACK_TYPE_TEXT, langChoice.subtitle == PlayLanguage.SUB_OFF))
        val p = runCatching { Repo.jfPlay(id, iid, start, audio = tracks.audio, subtitle = tracks.subtitle, caps = caps) }
            .getOrElse { error = friendlyError(it); return } ?: return
        val base = Repo.mediaBase(id) ?: run {
            error = "Videos play on the home Wi-Fi or over Tailscale only (never the free tunnel)."; return
        }
        info = p
        val direct = p.optString("method") == "direct"
        val subs = p.optJSONArray("subtitles").objects().map { s ->
            MediaItem.SubtitleConfiguration.Builder(Uri.parse(base + s.optString("url"))).setMimeType(MimeTypes.TEXT_VTT)
                .setLanguage(s.optString("lang").ifBlank { null }).setLabel(s.optString("title").ifBlank { s.optString("lang") })
                .setSelectionFlags(if (langChoice.subtitle == PlayLanguage.SUB_ENGLISH &&
                        s.optString("lang").lowercase(java.util.Locale.ROOT).startsWith("en"))
                    C.SELECTION_FLAG_DEFAULT else 0).build()
        }
        val item = MediaItem.Builder().setUri(base + p.optString("url")).setSubtitleConfigurations(subs).build()
        offset = if (direct) 0.0 else p.optDouble("start_s", start)
        reloading = true
        player.setMediaItem(item)
        player.prepare()
        if (direct && start > 0) player.seekTo((start * 1000).toLong())
        player.playWhenReady = true
        reloading = false
    }
    fun absolute() = offset + player.currentPosition / 1000.0
    fun report(event: String) {
        // 2026-12-08 (owner: "use the app a week without the server, then move everything back"): a copy on the phone
        // reports its place too (only start/stop - Away keeps the newest one per episode until the server is back)
        if (localPlayback && event == "progress") return
        val p = info ?: if (localPlayback) JSONObject() else return
        val pos = absolute()
        val body = JSONObject().put("id", iid).put("event", event).put("position_s", pos).put("paused", !player.isPlaying)
            .put("media_source_id", p.optString("media_source_id")).put("play_session", p.optString("play_session"))
        // not this screen's own scope: "stop" is sent while the screen closes, and would be cancelled with it
        Away.bg.launch { runCatching { Repo.jfProgress(id, body) } }
        // Jellyfin keeps its own resume; this is the homelab-wide place for movies and episodes.
        val key = mediaProgressKey(meta, iid) ?: return
        val dur = meta?.optDouble("runtime_s", 0.0) ?: p.optDouble("duration_s", 0.0)
        val place = JSONObject().put("key", key).put("pos_s", pos).put("dur_s", dur).put("event", event).put("at", System.currentTimeMillis())
        Away.bg.launch { runCatching { Repo.mediaProgressSave(id, place) } }
    }

    fun goNext() {
        if (nextId.isBlank()) return
        report("stop")   // save this episode's place before opening the next one
        val route = "jfplay/${Uri.encode(id)}/${Uri.encode(nextId)}?start=$nextStart"
        nav.popBackStack()
        nav.navigate(route)
    }
    fun seekAbsolute(target: Double) {
        val t = target.coerceIn(0.0, if (durS > 0) durS - 1 else target)
        if (info?.optString("method") == "transcode" && !localPlayback) scope.launch { load(t) }
        else player.seekTo((t * 1000).toLong())
    }

    // 2026-11-22 feature 1, watch together: the TV plays the same film from the same second, and the phone's
    // pause / play / seek are mirrored to it, so the room watches together while the phone is the remote.
    var together by remember { mutableStateOf(false) }
    val startTogether = remember { JfTogether.pending == iid }
    var togetherMsg by remember { mutableStateOf<String?>(null) }
    fun tv(cmd: String, value: Long? = null) {
        if (!together) return
        scope.launch { runCatching { Repo.tvControl(id, JSONObject().put("command", cmd).put("source", "movie").apply { value?.let { put("value", it) } }) } }
    }
    DisposableEffect(iid) {
        val l = object : Player.Listener {
            override fun onIsPlayingChanged(isPlaying: Boolean) { playing = isPlaying; tv(if (isPlaying) "Unpause" else "Pause") }
            override fun onTracksChanged(tracks: androidx.media3.common.Tracks) {
                if (localPlayback && !localTracksPicked && !tracks.isEmpty) localTracksPicked = PlayLanguage.pickLocal(player, langChoice)
            }
            override fun onPlaybackStateChanged(state: Int) {
                if (state == Player.STATE_ENDED && nextId.isNotBlank() && !nextDismissed) goNext()
            }
            override fun onPlayerError(e: PlaybackException) {
                // direct play that this phone can't decode after all (a codec it reports but can't handle): once, ask for a transcode from here
                val decode = e.errorCode in 4000..4999 || e.errorCode == PlaybackException.ERROR_CODE_PARSING_CONTAINER_UNSUPPORTED
                if (decode && info?.optString("method") == "direct" && !forceTranscode) {
                    forceTranscode = true
                    val at = absolute()
                    scope.launch { load(at) }
                    return
                }
                error = "Can't play: " + (e.cause?.message ?: e.errorCodeName)
            }
            override fun onPositionDiscontinuity(old: Player.PositionInfo, new: Player.PositionInfo, reason: Int) {
                // a transcode can only start where it was asked to: a seek asks the server again from there
                if (reason == Player.DISCONTINUITY_REASON_SEEK) tv("Seek", (offset + new.positionMs / 1000.0).toLong())
                if (reason == Player.DISCONTINUITY_REASON_SEEK && info?.optString("method") == "transcode" && !reloading) {
                    val target = offset + new.positionMs / 1000.0
                    scope.launch { load(target) }
                }
            }
        }
        player.addListener(l)
        onDispose { report("stop"); player.removeListener(l); player.release() }
    }
    LaunchedEffect(iid) {
        // 2026-12-03 (owner): a downloaded film/episode plays from this phone and does not ask the server at all -
        // not even for its title or "next episode". No mobile data is spent when the file is already here.
        val kept = OfflineMedia.localEntry(ctx, id, "jf", iid) ?: OfflineMedia.localEntry(ctx, id, "movies", iid)
        val onPhone = kept != null || OfflineMedia.localFile(ctx, id, "jf", iid) != null
        if (onPhone) {
            title = kept?.title.orEmpty().ifBlank { "On this phone" }
            // 2026-12-17 (pick 14): the details saved with the copy (intro marks); fetched once if the server is close by
            meta = PhoneSpace.meta(ctx, id, iid) ?: if (!Away.knownDown(id))
                kotlinx.coroutines.withTimeoutOrNull(3_000) { PhoneSpace.keepMeta(ctx, id, iid) } else null
            if (nextId.isBlank()) nextPhoneCopy(ctx, id, iid)?.let { n ->
                nextId = n.id; nextStart = 0L; nextName = n.title.substringAfter(" · ")
            }
        } else {
            runCatching { Repo.jfItem(id, iid) }.getOrNull()?.let { item ->
                meta = item
                title = listOfNotNull(item.optString("series").takeIf { s -> s.isNotBlank() && s != "null" }, item.optString("name")).joinToString(" · ")
            }
            if (nextId.isBlank() && meta?.optString("type").equals("Episode", ignoreCase = true)) scope.launch {
                runCatching { Repo.jfNext(id, iid)?.optJSONObject("next") }.getOrNull()?.let { n ->
                    nextId = n.optString("id"); nextStart = n.optDouble("resume_s", 0.0).toLong()
                    nextName = listOfNotNull(n.optInt("episode").takeIf { it > 0 }?.let { "E$it" }, n.optString("name").takeIf { it.isNotBlank() })
                        .joinToString(" · ")
                }
                // the server had no next one (or did not answer): the next copy kept on this phone
                if (nextId.isBlank()) nextPhoneCopy(ctx, id, iid)?.let { n -> nextId = n.id; nextStart = 0L; nextName = n.title.substringAfter(" · ") }
            }
        }
        // 2026-12-17 (pick 13): the dub/sub choice remembered for this show
        langChoice = PlayLanguage.load(ctx, PlayLanguage.showOf(title))
        load(startS.toDouble())
        if (info != null) report("start")
        if (startTogether) {   // opened with "Watch together on TV" from the detail page
            JfTogether.pending = ""
            runCatching { Repo.tvShow(id, JSONObject().put("source", "movie").put("item", iid).put("title", title).put("start_s", startS)) }
                .onSuccess { reply -> if (reply?.optBoolean("ok") != false) { together = true; togetherMsg = "Together on ${reply?.optString("device_name").orEmpty().ifBlank { "the TV" }}" }
                    else togetherMsg = reply.optString("hint").ifBlank { "The TV did not answer" } }
                .onFailure { togetherMsg = it.message ?: "Could not reach the TV" }
        }
        var n = 0
        while (true) {
            delay(500)
            val dur = (info?.optDouble("duration_s", 0.0) ?: 0.0).takeIf { it > 0 }
                ?: meta?.optDouble("runtime_s", 0.0)?.takeIf { it > 0 }
                ?: (player.duration.takeIf { it > 0 }?.div(1000.0) ?: 0.0)
            durS = dur
            posS = absolute()
            posLabel = timeLabel(posS) + if (dur > 0) " / " + timeLabel(dur) else ""
            if (++n % 20 == 0 && info != null) report("progress")
        }
    }
    Box(Modifier.fillMaxSize()) {
        Column(Modifier.fillMaxSize()) {
            if (!fullscreen.active) {
                HlBackHeader(title.ifBlank { "Jellyfin" }, { nav.popBackStack() }, kicker = if (localPlayback) "On this phone"
                    else "Movies // " + (info?.optString("method")?.let { if (it == "direct") "Direct play" else "Transcode" } ?: "Jellyfin")) {
                    TextButton(onClick = { fullscreen.enter(ctx) }) {
                        Text(fullscreenLabel(false), color = ThemeState.palette.text, fontSize = 12.sp)
                    }
                }
                error?.let { Text(it, color = Bad, fontSize = 13.sp, modifier = Modifier.padding(16.dp)) }
            }
            val transcoded = info?.optString("method") == "transcode" && !localPlayback
            val sheet = rememberSeekSheet(id, iid, localPlayback)      // 2026-12-19: pictures while dragging
            var scrubS by remember { mutableStateOf<Double?>(null) }
            Box(Modifier.weight(1f).fillMaxWidth()) {
                AndroidView(modifier = Modifier.fillMaxSize(), factory = { c ->
                    PlayerView(c).apply { this.player = player; useController = true; setShowBuffering(PlayerView.SHOW_BUFFERING_WHEN_PLAYING); setShowSubtitleButton(true)
                        findViewById<androidx.media3.ui.DefaultTimeBar>(androidx.media3.ui.R.id.exo_progress)?.addListener(object : androidx.media3.ui.TimeBar.OnScrubListener {
                            override fun onScrubStart(bar: androidx.media3.ui.TimeBar, position: Long) { scrubS = position / 1000.0 }
                            override fun onScrubMove(bar: androidx.media3.ui.TimeBar, position: Long) { scrubS = position / 1000.0 }
                            override fun onScrubStop(bar: androidx.media3.ui.TimeBar, position: Long, canceled: Boolean) { scrubS = null }
                        }) }
                }, update = { v -> if (v.useController == transcoded) { v.useController = !transcoded; if (transcoded) v.hideController() } })
                if (transcoded) {
                    Box(Modifier.matchParentSize().clickable(
                        interactionSource = remember { androidx.compose.foundation.interaction.MutableInteractionSource() },
                        indication = null) { showControls = !showControls })
                    LaunchedEffect(showControls, playing, dragS) { if (showControls && playing && dragS == null) { delay(4_000); showControls = false } }
                    if (showControls) TranscodeControls(Modifier.align(Alignment.BottomCenter),
                        pos = dragS?.toDouble() ?: posS, dur = durS, playing = playing,
                        onPlayPause = { if (player.isPlaying) player.pause() else player.play() },
                        onJump = { seekAbsolute(posS + it) },
                        onDrag = { dragS = it },
                        onDragEnd = { dragS?.let { seekAbsolute(it.toDouble()) }; dragS = null })
                }
                (dragS?.toDouble() ?: scrubS)?.let { at -> if (sheet != null) SeekPicture(sheet, at, Modifier.align(Alignment.BottomCenter).padding(bottom = 110.dp)) }
                // 2026-11-30 (owner): Skip intro on anime and series episodes. Jellyfin's Intro chapter is used
                // when it has one, otherwise the first 1:25 of an episode (the usual anime opening).
                val introRange = PlayLanguage.intro(meta)
                // 2026-12-08 (improvement 9): found intros and recaps are skipped by themselves (Settings > Look > Playback)
                val ctxSkip = LocalContext.current
                val autoSkipOn = remember { PlayLanguage.autoSkip(ctxSkip) }
                var skipped by remember(meta?.optString("id")) { mutableStateOf(setOf<String>()) }
                LaunchedEffect(posS.toInt() / 2, meta?.optString("id")) {
                    if (!autoSkipOn) return@LaunchedEffect
                    listOf("intro" to PlayLanguage.realIntro(meta), "recap" to PlayLanguage.recap(meta)).forEach { (k, r) ->
                        if (r != null && k !in skipped && posS >= r.first && posS < r.second - 3.0) {
                            skipped = skipped + k; seekAbsolute(r.second)
                            android.widget.Toast.makeText(ctxSkip, if (k == "intro") "Skipped the intro" else "Skipped the recap", android.widget.Toast.LENGTH_SHORT).show()
                        }
                    }
                }
                if (introRange != null && PlayLanguage.showSkip(introRange, posS))
                    TextButton(onClick = { seekAbsolute(introRange.second) },
                        modifier = Modifier.align(Alignment.BottomStart).padding(12.dp)) {
                        Text("Skip intro ›", color = androidx.compose.ui.graphics.Color.White, fontSize = 13.sp)
                    }
                // 2026-12-02 (B2): "Skip recap ›" while the "previously on" part plays
                val recapRange = PlayLanguage.recap(meta)
                if (recapRange != null && PlayLanguage.showSkip(recapRange, posS))
                    TextButton(onClick = { seekAbsolute(recapRange.second) },
                        modifier = Modifier.align(Alignment.BottomStart).padding(12.dp, 12.dp, 12.dp, 52.dp)) {
                        Text("Skip recap ›", color = androidx.compose.ui.graphics.Color.White, fontSize = 13.sp)
                    }
                // Netflix-style: the last 45 s offer the next episode. 2026-12-02 (B1): when the server found the ending song,
                // the card appears there with a 10 s countdown and plays the next episode when it reaches zero.
                val left = durS - posS
                val cStart = PlayLanguage.credits(meta)
                val secs = if (cStart != null) cStart + 10.0 - posS else left
                val inWindow = if (cStart != null) posS >= cStart && secs > 0.0 else left in 0.0..45.0
                if (nextId.isNotBlank() && !nextDismissed && durS > 120 && inWindow)
                    NextEpisodeCard(Modifier.align(Alignment.BottomEnd).padding(12.dp, 12.dp, 12.dp, if (transcoded && showControls) 92.dp else 64.dp),
                        name = nextName, secondsLeft = secs.toInt(), total = if (cStart != null) 10 else 45, onPlay = { goNext() }, onDismiss = { nextDismissed = true })
                if (cStart != null && nextId.isNotBlank() && !nextDismissed && durS > 120 && posS >= cStart + 10.0 && posS < cStart + 13.0)
                    LaunchedEffect(cStart, nextId) { goNext() }
            }
            if (!fullscreen.active) {
                Row(Modifier.fillMaxWidth().padding(horizontal = 14.dp, vertical = 6.dp), verticalAlignment = Alignment.CenterVertically) {
                    Mono(posLabel, modifier = Modifier.weight(1f))
                    TextButton(onClick = { showLanguage = true }) {
                        Text(PlayLanguage.summary(langChoice), color = ThemeState.palette.text, fontSize = 11.sp)
                    }
                    if (nextId.isNotBlank()) TextButton(onClick = { goNext() }) {
                        Text("Next episode ›", color = ThemeState.palette.text, fontSize = 12.sp)
                    }
                    TextButton(onClick = {
                        if (together) { together = false; togetherMsg = "Watching on this phone only"; return@TextButton }
                        scope.launch {
                            val r = runCatching { Repo.tvShow(id, JSONObject().put("source", "movie").put("item", iid).put("title", title)
                                .put("start_s", absolute().toLong())) }
                            r.onSuccess { reply ->
                                if (reply?.optBoolean("ok") == false) togetherMsg = reply.optString("hint").ifBlank { "The TV did not answer" }
                                else { together = true; togetherMsg = "Together on ${reply?.optString("device_name").orEmpty().ifBlank { "the TV" }} - pause and seek here" }
                            }.onFailure { togetherMsg = it.message ?: "Could not reach the TV" }
                        }
                    }) { Text(if (together) "Together ✓" else "Watch together on TV") }
                }
                togetherMsg?.let { Lbl(it, color = ThemeState.palette.acc, modifier = Modifier.padding(horizontal = 16.dp)) }
                RouteBadge(id, Modifier.padding(horizontal = 16.dp)) { val at = if (info != null) absolute() else startS.toDouble(); scope.launch { load(at) } }
                Spacer(Modifier.height(4.dp))
            }
        }
        if (fullscreen.active) {
            TextButton(onClick = { showLanguage = true }, modifier = Modifier.align(Alignment.TopStart).padding(10.dp)) {
                Text("Languages", color = androidx.compose.ui.graphics.Color.White, fontSize = 12.sp)
            }
            TextButton(onClick = { fullscreen.exit(ctx) },
                modifier = Modifier.align(Alignment.TopEnd).padding(10.dp)) {
                Text(fullscreenLabel(true), color = androidx.compose.ui.graphics.Color.White, fontSize = 12.sp)
            }
        }
        if (showLanguage) PlayLanguageDialog(langChoice,
            onSave = { c ->
                langChoice = c
                PlayLanguage.save(ctx, c, PlayLanguage.showOf(title))
                showLanguage = false
                scope.launch { load(absolute()) }   // apply the choice to this episode without leaving the player
            },
            onClose = { showLanguage = false })
    }
}

/** Play/pause, 10 s jumps and a seek bar on the film's real timeline (a seek asks the server for a new transcode). */
@Composable
private fun TranscodeControls(modifier: Modifier, pos: Double, dur: Double, playing: Boolean, onPlayPause: () -> Unit,
                              onJump: (Double) -> Unit, onDrag: (Float) -> Unit, onDragEnd: () -> Unit) {
    Column(modifier.fillMaxWidth().background(androidx.compose.ui.graphics.Brush.verticalGradient(
        0f to androidx.compose.ui.graphics.Color.Transparent, 1f to androidx.compose.ui.graphics.Color.Black.copy(alpha = 0.75f)))
        .padding(horizontal = 12.dp, vertical = 6.dp)) {
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.Center, verticalAlignment = Alignment.CenterVertically) {
            TextButton(onClick = { onJump(-10.0) }) { Text("⟲ 10", color = androidx.compose.ui.graphics.Color.White, fontSize = 15.sp) }
            Spacer(Modifier.width(18.dp))
            TextButton(onClick = onPlayPause) { IconText(if (playing) "❚❚" else "▶", color = androidx.compose.ui.graphics.Color.White, fontSize = 26.sp, lineHeight = 32.sp) }
            Spacer(Modifier.width(18.dp))
            TextButton(onClick = { onJump(10.0) }) { Text("10 ⟳", color = androidx.compose.ui.graphics.Color.White, fontSize = 15.sp) }
        }
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            Text(timeLabel(pos), color = androidx.compose.ui.graphics.Color.White, fontSize = 12.sp)
            if (dur > 0) Slider(value = pos.toFloat().coerceIn(0f, dur.toFloat()), onValueChange = onDrag,
                onValueChangeFinished = onDragEnd, valueRange = 0f..dur.toFloat(),
                modifier = Modifier.weight(1f).padding(horizontal = 8.dp))
            else Spacer(Modifier.weight(1f))
            Text(if (dur > 0) timeLabel(dur) else "--:--", color = androidx.compose.ui.graphics.Color.White, fontSize = 12.sp)
        }
    }
}

/** The "Next episode" card shown over the end of an episode; the episode ending also opens the next one. */
@Composable
private fun NextEpisodeCard(modifier: Modifier, name: String, secondsLeft: Int, total: Int, onPlay: () -> Unit, onDismiss: () -> Unit) {
    Column(modifier.clip(androidx.compose.foundation.shape.RoundedCornerShape(14.dp))
        .background(androidx.compose.ui.graphics.Color.Black.copy(alpha = 0.78f)).padding(12.dp),
        verticalArrangement = Arrangement.spacedBy(6.dp)) {
        // 2026-12-07 (pick 26): a ring empties as the next episode comes closer
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            val frac = (secondsLeft.coerceAtLeast(0).toFloat() / total.coerceAtLeast(1)).coerceIn(0f, 1f)
            val ring = ThemeState.palette.acc
            Box(Modifier.size(38.dp), contentAlignment = Alignment.Center) {
                androidx.compose.foundation.Canvas(Modifier.fillMaxSize()) {
                    val sw = 3.dp.toPx()
                    drawCircle(androidx.compose.ui.graphics.Color.White.copy(alpha = .2f), size.minDimension / 2 - sw / 2, style = androidx.compose.ui.graphics.drawscope.Stroke(sw))
                    drawArc(ring, -90f, 360f * frac, false, topLeft = androidx.compose.ui.geometry.Offset(sw / 2, sw / 2),
                        size = androidx.compose.ui.geometry.Size(size.width - sw, size.height - sw),
                        style = androidx.compose.ui.graphics.drawscope.Stroke(sw, cap = androidx.compose.ui.graphics.StrokeCap.Round))
                }
                Text("${secondsLeft.coerceAtLeast(0)}", color = androidx.compose.ui.graphics.Color.White, fontSize = 13.sp, fontWeight = FontWeight.Bold)
            }
            Column {
                Text("Next episode", color = androidx.compose.ui.graphics.Color.White.copy(alpha = 0.75f), fontSize = 11.sp)
                if (name.isNotBlank()) Text(name, color = androidx.compose.ui.graphics.Color.White, fontSize = 14.sp, maxLines = 1,
                    overflow = TextOverflow.Ellipsis, modifier = Modifier.width(170.dp))
            }
        }
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            HlButton("▶  Play next", fill = true, small = true, onClick = onPlay)
            TextButton(onClick = onDismiss) { Text("Keep watching", color = androidx.compose.ui.graphics.Color.White, fontSize = 12.sp) }
        }
    }
}

/**
 * What this phone can decode, in Jellyfin's codec names, for the server's direct-play decision (2.66): the phone's own
 * hardware/software decoders (MediaCodecList, what ExoPlayer uses), so a film the phone can play is sent as it is and
 * only the rest is transcoded. Away from home on mobile data the bitrate is capped, so a huge file is transcoded down.
 */
object DeviceCodecs {
    private val VIDEO = mapOf("video/avc" to "h264", "video/hevc" to "hevc", "video/x-vnd.on2.vp9" to "vp9", "video/av01" to "av1",
        "video/x-vnd.on2.vp8" to "vp8", "video/mpeg2" to "mpeg2video", "video/mp4v-es" to "mpeg4")
    private val AUDIO = mapOf("audio/mp4a-latm" to "aac", "audio/mpeg" to "mp3", "audio/opus" to "opus", "audio/vorbis" to "vorbis",
        "audio/flac" to "flac", "audio/ac3" to "ac3", "audio/eac3" to "eac3", "audio/eac3-joc" to "eac3", "audio/true-hd" to "truehd",
        "audio/vnd.dts" to "dts", "audio/vnd.dts.hd" to "dts", "audio/raw" to "pcm_s16le")
    private var cached: Pair<List<String>, List<String>>? = null

    /** Decoder MIME types to Jellyfin names (pure, for tests). */
    fun names(mimes: Collection<String>, video: Boolean): List<String> =
        mimes.mapNotNull { (if (video) VIDEO else AUDIO)[it.lowercase()] }.distinct()

    private fun decoders(): Pair<List<String>, List<String>> = cached ?: runCatching {
        val all = android.media.MediaCodecList(android.media.MediaCodecList.REGULAR_CODECS).codecInfos
            .filter { !it.isEncoder }.flatMap { it.supportedTypes.toList() }
        names(all, true) to names(all, false)
    }.getOrDefault(emptyList<String>() to emptyList()).also { if (it.first.isNotEmpty()) cached = it }

    /** The `caps` part of a play request for this route. */
    fun caps(ctx: android.content.Context, route: String?): JSONObject {
        val (v, a) = decoders()
        val metered = runCatching { ctx.getSystemService(android.net.ConnectivityManager::class.java)?.isActiveNetworkMetered == true }.getOrDefault(false)
        return JSONObject().also { j ->
            if (v.isNotEmpty()) j.put("video_codecs", org.json.JSONArray(v))
            // aac / mp3 / flac / opus / vorbis decoders are part of every Android 8+ phone (minSdk 26)
            if (a.isNotEmpty()) j.put("audio_codecs", org.json.JSONArray((a + listOf("aac", "mp3", "flac", "opus", "vorbis")).distinct()))
            if (route != BigRoute.LAN && metered) j.put("max_bitrate", 8_000_000)
        }
    }
}


/** Set by the detail page's "Watch together" so the player starts the TV with it (review 2, #10). */
object JfTogether { @Volatile var pending: String = "" }

/** Films and episodes as a full page (review 2, #10): backdrop, facts, story, Play/Resume, Watch together on the TV,
 *  Share to TV, watched, subtitles, and "More like this" from the same library. */
@Composable
fun JfDetailScreen(id: String, iid: String, nav: NavHostController) {
    val r = rememberRunner()
    val ctx = LocalContext.current
    val scope = androidx.compose.runtime.rememberCoroutineScope()
    val offTick by OfflineMedia.changes.collectAsState()
    var it0 by remember { mutableStateOf<JSONObject?>(null) }
    RememberOpened(it0?.optString("name"), "jfdetail/${android.net.Uri.encode(id)}/${android.net.Uri.encode(iid)}")
    var more by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var msg by remember { mutableStateOf<String?>(null) }
    var detailMenu by remember { mutableStateOf(false) }
    var langChoice by remember { mutableStateOf(PlayLanguage.load(ctx)) }
    LaunchedEffect(it0?.optString("id")) { langChoice = PlayLanguage.load(ctx, detailShow(it0)) }
    var showLanguage by remember { mutableStateOf(false) }
    if (showLanguage) PlayLanguageDialog(langChoice,
        onSave = { c ->
            val show = detailShow(it0)
            langChoice = c; PlayLanguage.save(ctx, c, show); showLanguage = false
            msg = "Saved for ${show ?: "everything"}: " + PlayLanguage.summary(c) },
        onClose = { showLanguage = false })
    it0?.let { mm -> if (detailMenu) MediaItemMenu(id, mm, if (mm.optString("type") == "Series") "tv" else "movies",
        onOpen = {}, onClose = { detailMenu = false }, onChanged = { nav.popBackStack() }) }
    LaunchedEffect(iid) {
        r.run { it0 = Repo.jfItem(id, iid) }
        val genres = it0?.optJSONArray("genres")?.strings().orEmpty().toSet()
        val type = it0?.optString("type").takeIf { it == "Movie" || it == "Series" } ?: "Movie,Series"
        more = runCatching { Repo.jfItems(id, "", "", type, 0, "CommunityRating")?.optJSONArray("items").objects() }.getOrDefault(emptyList())
            .filter { it.optString("id") != iid && it.optJSONArray("genres").strings().any { g -> g in genres } }.take(15)
    }
    val m = it0
    // ideas 5 + 18: this page wears its poster's colour
    LaunchedEffect(m?.optString("image")) {
        val img = m?.optString("image").orEmpty()
        if (img.isNotBlank()) DetailTint.fromBytes(runCatching { Repo.jfImage(id, img, 200) }.getOrNull())
    }
    androidx.compose.runtime.DisposableEffect(iid) { onDispose { DetailTint.clear() } }
    val resumeS = m?.optDouble("resume_s", 0.0) ?: 0.0
    // 2026-11-24 (owner): movies / series / anime from Jellyfin can be kept on the phone too.
    val off = remember(offTick, iid) { OfflineMedia.entry(ctx, id, "jf", iid) }
    fun play(start: Double) = nav.navigate("jfplay/${Uri.encode(id)}/${Uri.encode(iid)}?start=${start.toLong()}")
    Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState())) {
        // 2026-12-08 (owner pick B1 "Horizon", Horizon.kt): the backdrop dissolves into the sky and the poster sits over its edge
        val horizon = P.glass
        val title = listOfNotNull(m?.optString("series")?.takeIf { it.isNotBlank() && it != "null" }, m?.optString("name")).joinToString(" · ")
        val facts = if (m == null) "" else listOfNotNull(m.optInt("year").takeIf { it > 0 }?.toString(), m.optDouble("runtime_s", 0.0).takeIf { it > 0 }?.let { timeLabel(it) },
            m.optString("rating").takeIf { it.isNotBlank() && it != "null" }, m.optDouble("community_rating", 0.0).takeIf { it > 0 }?.let { "★ %.1f".format(it) },
            m.optJSONArray("genres")?.strings()?.take(3)?.joinToString(", ")).joinToString("  ·  ")
        Box(Modifier.fillMaxWidth()) {
            if (m != null) Poster(id, withImage(m, m.optString("backdrop").ifBlank { m.optString("image") }),
                Modifier.fillMaxWidth().aspectRatio(16f / 11f).then(if (horizon) Modifier.horizonFade() else Modifier), 1000)
            if (!horizon) Box(Modifier.matchParentSize().background(androidx.compose.ui.graphics.Brush.verticalGradient(
                0.45f to androidx.compose.ui.graphics.Color.Transparent, 1f to P.bg)))
            TextButton(onClick = { nav.popBackStack() }, modifier = Modifier.align(Alignment.TopStart).padding(top = 28.dp, start = 8.dp)) { Text("‹ Back") }
        }
        if (horizon && m != null) HorizonTitle({ mod -> Poster(id, m, mod, 400) }, title, facts)
        Column(Modifier.padding(horizontal = 16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
            if (!horizon) {
                Text(title, fontSize = 26.sp, lineHeight = 32.sp, color = P.text, fontWeight = androidx.compose.ui.text.font.FontWeight.Bold)
                if (m != null) Lbl(facts)
            }
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                HlButton(if (resumeS > 30) "▶  Resume ${timeLabel(resumeS)}" else "▶  Play", Modifier.weight(1f), fill = true) { play(resumeS.takeIf { it > 30 } ?: 0.0) }
                if (resumeS > 30) HlButton("From start") { play(0.0) }
            }
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                if (!m?.optString("type").equals("Series", true)) HlButton(when (off?.state) {   // a series is kept per season below
                    null -> "⤓ Keep on phone"
                    "done" -> "✓ On phone — remove"
                    "error" -> "! Download failed — retry"
                    else -> "… Downloading — cancel"
                }, small = true) {
                    if (off != null) OfflineMedia.remove(ctx, off.key)
                    else {
                        val item = LibItem(iid, m?.optString("name").orEmpty().ifBlank { "Video" },
                            if (m?.optString("type") == "Movie") "film" else "", "mkv", m?.optLong("size") ?: 0L)
                        msg = OfflineMedia.keep(ctx, id, "jf", item) ?: "Keeping on phone — downloads on Wi-Fi (Read › More › Kept on this phone)."
                    }
                }
                // 2026-12-07 (owner: "a button to download anime, series or movies to the phone for offline viewing"):
                // a whole series at once - every episode not watched yet - in the background download queue.
                // 2026-12-08 (owner: "a button to delete manga or anime from the phone"): keeping is in the episode strip below
                // (season / unwatched / every season); this removes every episode of the series kept on the phone
                if (m?.optString("type").equals("Series", true)) {
                    val name = m?.optString("name").orEmpty()
                    val onPhone = remember(offTick, iid) { OfflineMedia.all(ctx).filter { it.kind == "jf" && it.title.startsWith("$name · ") } }
                    if (onPhone.isNotEmpty()) HlButton("Remove ${onPhone.size} episode(s) from phone", small = true, color = Bad) {
                        OfflineBulk.run(ctx, "Removing ${onPhone.size}") { OfflineMedia.removeMany(ctx, onPhone.map { it.key }); "" }
                        msg = "Removed ${onPhone.size} episode(s) of $name from this phone (the server keeps them)."
                    }
                }
            }
            Row(Modifier.sideScroll(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                HlButton("Dub / Subtitles", small = true) { showLanguage = true }
                HlButton("Watch together on TV", small = true) { JfTogether.pending = iid; play(resumeS.takeIf { it > 30 } ?: 0.0) }
                HlButton("Share to TV", small = true) {
                    r.run {
                        val reply = Repo.tvShow(id, JSONObject().put("source", "movie").put("item", iid).put("title", m?.optString("name")))
                        msg = if (reply?.optBoolean("ok") == false) reply.optString("hint").ifBlank { "Could not reach the TV" }
                        else "Sent to ${reply?.optString("device_name").orEmpty().ifBlank { "your TV" }}."
                    }
                }
                if (m != null) HlButton(if (m.optBoolean("played")) "Mark unwatched" else "Mark watched", small = true) {
                    r.run { Repo.jfPlayed(id, iid, !m.optBoolean("played")); it0 = JSONObject(m.toString()).put("played", !m.optBoolean("played")) }
                }
                // 2026-11-23 (owner): delete / move to Watched from the film or series page
                if (m != null && m.optString("type") in setOf("Movie", "Series")) HlButton("More…", small = true) { detailMenu = true }
            }
            msg?.let { Lbl(it, color = P.acc) }
            r.error?.let { ErrorFix(it) }
            m?.optString("overview")?.takeIf { it.isNotBlank() && it != "null" }?.let { Text(it, fontSize = 14.sp, color = P.text) }
            // B1: a series' episodes as a strip of stills (season moons, ✓ / % / ⤓ on each)
            if (m?.optString("type").equals("Series", true)) EpisodeStrip(id, iid, m?.optString("name").orEmpty(), nav) { msg = it }
            // 2026-11-30 (owner): like / dislike, so the assistant learns taste (anime = a series in the anime split)
            m?.let { mm ->
                val kind = when (mm.optString("type")) { "Movie" -> "movie"; "Series" -> "series"; else -> "" }
                if (kind.isNotBlank()) RateButtons(id, kind, iid, mm.optString("name"))
            }
            m?.let { mm -> SimilarRow(id, if (mm.optString("type") == "Series") "tv" else "movies", mm.optString("name"), nav) }
            m?.optJSONArray("subtitles").objects().takeIf { it.isNotEmpty() }?.let { subs ->
                Lbl("Subtitles: " + subs.joinToString(", ") { it.optString("lang").ifBlank { it.optString("title") } })
            }
            if (more.isNotEmpty()) {
                Text("More like this", fontSize = 17.sp, color = P.text, fontWeight = androidx.compose.ui.text.font.FontWeight.SemiBold)
                LazyRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    itemsSafe(more, key = { "m" + it.optString("id") }) { x ->
                        Box(Modifier.width(110.dp).clickable { nav.navigate("jfdetail/${Uri.encode(id)}/${Uri.encode(x.optString("id"))}") }) {
                            Poster(id, x, Modifier.fillMaxWidth().aspectRatio(2f / 3f))
                        }
                    }
                }
            }
            Spacer(Modifier.height(24.dp))
        }
    }
}


/** "24 min left" / "1 h 10 left" from Jellyfin's runtime and resume point; null when either is unknown. */
internal fun timeLeft(o: JSONObject): String? {
    val run = o.optLong("runtime_s", 0L); val at = o.optLong("resume_s", 0L)
    if (run <= 0 || at <= 0 || at >= run) return null
    val m = ((run - at) / 60).toInt().coerceAtLeast(1)
    val ep = if (o.optInt("episode") > 0) "S${o.optInt("season")}E${o.optInt("episode")} · " else ""
    return ep + if (m >= 60) "${m / 60} h ${m % 60} left" else "$m min left"
}


/** The show a detail page belongs to (an episode's series, or the series itself), for the per-show dub/sub choice. */
private fun detailShow(it0: JSONObject?): String? = it0?.optString("series")?.takeIf { it.isNotBlank() && it != "null" }
    ?: it0?.optString("name")?.takeIf { it0.optString("type").equals("Series", true) }
