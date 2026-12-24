@file:kotlin.OptIn(ExperimentalMaterial3Api::class)

package dev.homelab.phone

import androidx.compose.runtime.produceState

import androidx.compose.ui.graphics.asImageBitmap

import android.Manifest
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.media.AudioManager
import android.media.MediaRecorder
import android.net.Uri
import android.os.Build
import android.provider.Settings
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.core.content.ContextCompat
import androidx.annotation.OptIn
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.detectDragGesturesAfterLongPress
import androidx.compose.foundation.gestures.detectVerticalDragGestures
import androidx.compose.ui.draw.clip
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilterChip
import androidx.compose.material3.ListItem
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Slider
import androidx.compose.material3.SliderDefaults
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.key
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.viewinterop.AndroidView
import android.media.MediaMetadata
import android.media.session.MediaSession
import android.media.session.PlaybackState
import androidx.media3.common.C
import androidx.media3.common.MediaItem
import androidx.media3.common.PlaybackException
import androidx.media3.common.Player
import androidx.media3.common.util.UnstableApi
import androidx.media3.datasource.BaseDataSource
import androidx.media3.datasource.DataSource
import androidx.media3.datasource.DataSpec
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.source.ProgressiveMediaSource
import androidx.media3.ui.PlayerView
import androidx.navigation.NavHostController
import androidx.compose.runtime.rememberCoroutineScope
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlin.random.Random
import org.json.JSONArray
import org.json.JSONObject

/** One item of the server's library, as the lists use it. */
data class LibItem(
    val id: String, val title: String, val folder: String, val ext: String, val size: Long, val mtime: Long = 0,
    /** A sibling audiobook file next to this book, same stem (owner request, 2026-11-10: "audio book
     * can be added by putting a audio file inside the book folder whit the same name"). 0 = none. */
    val audioSize: Long = 0,
    /** Every audiobook of this book (2.80): key "" = same name, "AI narration" = "<name> - AI narration.m4b";
     * Triple(key, label, size). Empty from older servers - then only [audioSize] counts. */
    val audioVariants: List<Triple<String, String, Long>> = emptyList(),
    /** `/v1/library/books` decorates book rows with the saved series/number. Keep them here so series bundle tiles
     *  still work when the separate metadata sidecar call is slow or offline (owner request 2026-11-26). */
    val series: String = "",
    val number: Float = 0f,
) {
    val hasAudio get() = audioSize > 0

    companion object {
        private fun num(v: Any?): Float = when (v) {
            is Number -> v.toFloat()
            is String -> v.toFloatOrNull() ?: 0f
            else -> 0f
        }

        fun of(o: JSONObject) = LibItem(o.optString("id"), o.optString("title"), o.optString("folder"), o.optString("ext"),
            o.optLong("size"), o.optLong("mtime"), o.optLong("audio_size"),
            o.optJSONArray("audio_variants")?.let { a -> (0 until a.length()).mapNotNull { a.optJSONObject(it) }
                .map { v -> Triple(v.optString("key"), v.optString("label").ifBlank { "Audiobook" }, v.optLong("size")) } } ?: emptyList(),
            o.optString("series"), num(o.opt("number")))
    }
}

/** One local ffmpeg estimate for a track. Tempo/mood/energy are estimates from the first 45 seconds, not a
 *  trained mood model and not a property of the file - see the label on the Smart shuffle button. */
data class Analysis(val bpm: Int, val mood: String, val energy: Double)

/** Parse one analysis entry defensively: a server error or a garbled number must never invent a tempo. */
private fun parseAnalysis(o: JSONObject?): Analysis? {
    if (o == null || o.optString("error").isNotBlank()) return null
    val bpm = runCatching { o.optInt("bpm", 0) }.getOrDefault(0).coerceAtLeast(0)
    val mood = runCatching { o.optString("mood") }.getOrDefault("")
    val energy = runCatching { o.optDouble("energy", 0.0) }.getOrDefault(0.0)
        .let { if (it.isFinite()) it.coerceIn(0.0, 1.0) else 0.0 }
    return Analysis(bpm, mood, energy)
}

/**
 * Deterministic local "smart shuffle": split the analysed tracks into three energy buckets, interleave them
 * energetic -> steady -> calm, sort each bucket by estimated bpm (unknown bpm last), then nudge back-to-back
 * tracks from the same folder apart. Tracks with no analysis keep their original order at the end.
 * No randomness here: the same inputs always give the same order.
 */
internal fun smartOrder(items: List<LibItem>, analysis: Map<String, Analysis>): List<LibItem> {
    data class Entry(val item: LibItem, val a: Analysis, val original: Int)
    val known = ArrayList<Entry>()
    val unknown = ArrayList<LibItem>()
    items.forEachIndexed { i, item ->
        val a = analysis[item.id]
        if (a == null) unknown.add(item) else known.add(Entry(item, a, i))
    }
    fun bucket(a: Analysis): Int = when {
        a.energy >= 0.66 -> 2
        a.energy >= 0.33 -> 1
        a.energy > 0.0 -> 0
        else -> when (a.mood.lowercase()) {   // no energy value: fall back to the mood label
            "energetic" -> 2
            "calm" -> 0
            else -> 1
        }
    }
    val lanes = (0..2).map { b ->
        known.filter { bucket(it.a) == b }
            .sortedWith(compareBy<Entry> { if (it.a.bpm > 0) it.a.bpm else Int.MAX_VALUE }.thenBy { it.original })
    }
    val ordered = ArrayList<LibItem>()
    val taken = IntArray(3)
    var lane = 2
    var left = known.size
    while (left > 0) {
        val list = lanes[lane]
        if (taken[lane] < list.size) { ordered.add(list[taken[lane]++].item); left-- }
        lane = (lane + 2) % 3                 // 2 energetic -> 1 steady -> 0 calm -> 2
    }
    // Break up repeats only among analysed tracks; the unanalysed tail stays in its original order.
    for (i in 1 until ordered.size) {
        if (ordered[i].folder.equals(ordered[i - 1].folder, ignoreCase = true)) {
            val nextFolder = ordered.getOrNull(i + 1)?.folder
            val swapWith = (i + 1 until ordered.size).firstOrNull { k ->
                !ordered[k].folder.equals(ordered[i - 1].folder, ignoreCase = true) &&
                    (nextFolder == null || !ordered[k].folder.equals(nextFolder, ignoreCase = true))
            }
            if (swapWith != null) {
                val tmp = ordered[i]; ordered[i] = ordered[swapWith]; ordered[swapWith] = tmp
            }
        }
    }
    return ordered + unknown
}

/**
 * Get (or ask the server for) the owner's local ffmpeg analysis and turn it into a playable order.
 * Returns null when analysis was unavailable: the caller then keeps the current list instead of inventing numbers.
 */
private suspend fun analyseOrder(id: String, shown: List<LibItem>, onStatus: (String) -> Unit): List<LibItem>? {
    val base = shown.take(300)
    if (base.isEmpty()) { onStatus("Nothing to order"); return null }
    onStatus("Reading local analysis…")
    val cached = runCatching { Repo.musicAnalysis(id) }.getOrNull()?.optJSONObject("items")
    val analysis = HashMap<String, Analysis>()
    val need = ArrayList<LibItem>()
    base.forEach { t ->
        val a = runCatching { cached?.optJSONObject("${t.id}|${t.mtime}") ?: cached?.optJSONObject(t.id) }.getOrNull()
        val parsed = a?.let(::parseAnalysis)
        if (parsed == null) need.add(t) else analysis[t.id] = parsed
    }
    var problem: String? = null
    if (need.isNotEmpty()) {
        onStatus("Analysing 0/${need.size}…")
        val ids = JSONArray().apply { need.forEach { put(it.id) } }
        val reply = runCatching { Repo.musicAnalyze(id, ids) }.getOrNull()
        val job = reply?.optString("job").orEmpty()
        if (job.isBlank()) {
            problem = reply?.optString("error")?.takeIf { it.isNotBlank() }
                ?: "the server could not start analysis"
        } else {
            val deadline = System.currentTimeMillis() + 180_000L
            var complete = false
            while (System.currentTimeMillis() < deadline) {
                delay(1_000)
                val poll = runCatching { Repo.musicAnalyzePoll(id, job) }.getOrNull() ?: break
                val err = poll.optString("error")
                if (err.isNotBlank()) { problem = err; break }
                val done = poll.optInt("done", 0)
                val total = poll.optInt("total", need.size)
                onStatus("Analysing $done/$total…")
                val results = runCatching { poll.optJSONObject("results") }.getOrNull()
                if (results != null) for (k in results.keys()) {
                    val a = runCatching { results.optJSONObject(k) }.getOrNull()?.let(::parseAnalysis)
                    val iid = k.substringBefore('|')
                    if (a != null && iid.isNotBlank()) analysis[iid] = a
                }
                if (poll.optBoolean("done", false)) { complete = true; break }
            }
            if (problem == null && !complete) problem = "analysis timed out"
        }
    }
    if (problem != null) {
        onStatus("Analysis unavailable: $problem — keeping the current order")
        return null
    }
    val ordered = smartOrder(base, analysis)
    onStatus("Ordered ${ordered.size} tracks by local tempo/energy estimates (${analysis.size} analysed)")
    return ordered
}


/**
 * Movies, music and books from the server's library folders, all native: lists here, the player (ExoPlayer) and the
 * reader in their own screens. Files come over the encrypted channel in pieces, so it works on home Wi-Fi and through
 * the tunnel alike.
 */
@Composable
fun LibraryScreen(id: String, firstKind: String, nav: NavHostController, embedded: Boolean = false) {
    val r = rememberRunner()
    // 2026-11-29: the shelf behind a reader must still be here when Back returns. Keep the loaded list in the
    // destination's NavBackStackEntry ViewModel; only an explicit Rescan/upstream change refetches it.
    val scopeKey = "$id:$firstKind"
    var kinds by rememberNavCached<List<String>>("lib-kinds:$scopeKey", emptyList())
    var kind by rememberNavCached("lib-kind:$scopeKey", firstKind)
    val listKey = "$scopeKey:$kind"
    var items by rememberNavCached<List<LibItem>>("lib-items:$listKey", emptyList())
    var q by remember { mutableStateOf("") }
    var tick by remember { mutableIntStateOf(0) }
    var loaded by rememberNavCached("lib-loaded:$listKey", false)
    var loadedTick by rememberNavCached("lib-tick:$listKey", -1)
    var offlineShelf by rememberNavCached("lib-offline:$listKey", false)
    val ctx0 = androidx.compose.ui.platform.LocalContext.current
    val offTick by OfflineMedia.changes.collectAsState()
    LaunchedEffect(id) {
        if (kinds.isEmpty()) r.run { kinds = listOf("movies", "music", "books").filter { Repo.libraryState(id)?.optBoolean(it) == true } }
    }
    // 2026-12-08 (owner: "show only the offline stuff when it goes offline, without refreshing"): follow the connection -
    // the server goes away -> reload (it answers "away" at once now, so the phone's copies show); it comes back -> reload
    val linksNow by Repo.links.collectAsState()
    val awayNow = Away.knownDown(id)
    val backNow = linksNow.isOnline(id)
    LaunchedEffect(awayNow, backNow) {
        if (loaded && ((awayNow && !offlineShelf) || (backNow && offlineShelf))) tick++
    }
    LaunchedEffect(id, kind, tick) {
        if (loaded && loadedTick == tick) return@LaunchedEffect   // Back from the reader: keep the shelf as it was
        loadedTick = tick
        if (tick > 0) loaded = false
        if (kind == "books") {
            // no connection: the shelf shows what is on the phone; the books picked from the phone's storage are always there
            // `null` means the server did not answer; an empty list means it answered with no books. Only the first
            // may show the offline shelf and the "No connection" line (owner 2026-11-26 false-warning fix).
            val online = runCatching { Repo.libraryListOrNull(id, kind, refresh = tick > 0)?.map(LibItem::of) }.getOrNull()
            offlineShelf = online == null
            val fromServer = online ?: (OfflineBooks.listBooks(ctx0, id, localToo = false) +
                OfflineShare.bookItems(ctx0, id)).distinctBy { it.id }   // + books the other Homelab apps keep
            // a book added "From phone" that is the same file as one on the server (same format and size, or its file
            // name holds the server's title) is shown once, as the server's book
            val locals = OfflineBooks.listBooks(ctx0, id, localToo = true).filter { OfflineBooks.isLocal(it.id) }.filter { l ->
                fromServer.none { s -> s.ext.equals(l.ext, true) && (s.size == l.size || (s.title.length >= 4 && l.title.contains(s.title, true))) }
            }
            items = locals + fromServer
        } else {
            // no connection: what is kept on this phone (Library > Downloaded)
            val online = runCatching { Repo.libraryListOrNull(id, kind, refresh = tick > 0)?.map(LibItem::of) }.getOrNull()
            offlineShelf = online == null
            items = online ?: offlineItems(ctx0, id, kind)
        }
        loaded = true
    }
    val ctx = androidx.compose.ui.platform.LocalContext.current
    val inHub = LocalInHub.current
    var upStatus by remember { mutableStateOf<String?>(null) }
    val pick = androidx.activity.compose.rememberLauncherForActivityResult(androidx.activity.result.contract.ActivityResultContracts.OpenMultipleDocuments()) { uris ->
        if (uris.isEmpty()) return@rememberLauncherForActivityResult
        r.run {
            var done = 0
            for (u in uris) {
                var name = "file"; var size = 0L
                ctx.contentResolver.query(u, null, null, null, null)?.use { c ->
                    if (c.moveToFirst()) {
                        c.getColumnIndex(android.provider.OpenableColumns.DISPLAY_NAME).takeIf { it >= 0 }?.let { name = c.getString(it) }
                        c.getColumnIndex(android.provider.OpenableColumns.SIZE).takeIf { it >= 0 }?.let { size = c.getLong(it) }
                    }
                }
                // 2026-12-07: through the upload queue, so it keeps going with the app closed (see Transfers)
                UploadQueue.add(ctx, id, kind, u, name, size)
                done++
            }
            upStatus = "$done queued - progress in Transfers"
            tick++
        }
    }
    val pickLocal = androidx.activity.compose.rememberLauncherForActivityResult(androidx.activity.result.contract.ActivityResultContracts.OpenMultipleDocuments()) { uris ->
        if (uris.isEmpty()) return@rememberLauncherForActivityResult
        r.run {
            var done = 0
            for (u in uris) { runCatching { OfflineBooks.addLocal(ctx, u) }.onSuccess { done++ }.onFailure { upStatus = it.message } }
            if (done > 0) upStatus = "$done added to this phone"
            tick++
        }
    }
    // Inside Read there is no header row, so the same menu is shown at the end of the search field instead.
    val more: @Composable () -> Unit = {
        LibraryMoreMenu(id, kind, nav, { tick++ }, { pick.launch(arrayOf("*/*")) }) {
            pickLocal.launch(arrayOf("application/epub+zip", "application/pdf", "text/plain", "application/x-mobipocket-ebook",
                "application/vnd.comicbook+zip", "application/zip", "application/octet-stream", "*/*"))
        }
    }
    val body: @Composable (androidx.compose.foundation.layout.PaddingValues) -> Unit = { pad ->
        Column(Modifier.padding(pad).fillMaxSize().padding(horizontal = 12.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            // 2026-11-22: Movies, Music, Books and Manga each have their own page; the switcher row only stays for a
            // library kind that has no page of its own (none today), so it is hidden.
            if (false) Row(Modifier.sideScroll(), horizontalArrangement = Arrangement.spacedBy(6.dp),
                verticalAlignment = Alignment.CenterVertically) {
                listOf("movies" to "Movies", "music" to "Music", "books" to "Books").filter { it.first in kinds || kinds.isEmpty() }.forEach { (k, label) ->
                    FilterChip(kind == k, { kind = k }, label = { Text(label) }, enabled = k in kinds || kinds.isEmpty())
                }
                // Manga is its own area (its chapters live in Books/Manga on the computer), not a book filter.
                FilterChip(false, { nav.navigate("manga/${Uri.encode(id)}") }, label = { Text("Manga") })
            }
            if (kind == "music") {
                MusicHome(id, items, loaded, offlineShelf, upStatus, r.error, nav, tick,
                    onRescan = { tick++ }, onUpload = { pick.launch(arrayOf("audio/*", "*/*")) }, onStatus = { upStatus = it },
                    modifier = Modifier.weight(1f), more = if (inHub) more else null)
                return@Column
            }
            // the actions live in the header's ⋮ menu (2026-11-22); this row stays only for embedded use
            if (embedded) Row(Modifier.fillMaxWidth().sideScroll(), horizontalArrangement = Arrangement.spacedBy(2.dp),
                verticalAlignment = Alignment.CenterVertically) {
                TextButton(onClick = { tick++ }) { Text("Rescan", maxLines = 1, softWrap = false) }
                TextButton(onClick = { pick.launch(arrayOf("*/*")) }, enabled = !r.busy) { Text("Upload", maxLines = 1, softWrap = false) }
                if (kind == "books") TextButton(onClick = { nav.navigate("arr/${Uri.encode(id)}/lazylibrarian") }) { Text("Book downloads", maxLines = 1, softWrap = false) }
                if (kind == "books") TextButton(onClick = { nav.navigate("manga/${Uri.encode(id)}") }) { Text("Manga", maxLines = 1, softWrap = false) }
                if (kind == "books") TextButton(onClick = { pickLocal.launch(arrayOf("application/epub+zip", "application/pdf", "text/plain", "application/x-mobipocket-ebook", "application/vnd.comicbook+zip", "application/zip", "application/octet-stream", "*/*")) }) { Text("From phone", maxLines = 1, softWrap = false) }
            }
            upStatus?.let { Text(it, style = MaterialTheme.typography.bodySmall) }
            if (offlineShelf) Text("No connection to the server - showing what is kept on this phone.", style = MaterialTheme.typography.bodySmall)
            if (kind != "books" && !offlineShelf && items.isNotEmpty()) {
                val shownNow = items.filter { q.isBlank() || Fuzzy.matches(q, it.title + " " + it.folder) }
                TextButton(onClick = {
                    upStatus = "Adding ${shownNow.size}…"
                    OfflineBulk.run(ctx0, "Adding ${shownNow.size} download(s)", { upStatus = it }) {
                        val (n, err) = OfflineMedia.keepMany(ctx0, id, shownNow.map { Triple(kind, it, it.size) })
                        err?.let { "$n queued; then: $it" } ?: "Keeping ${shownNow.size} on this phone: they download on Wi-Fi (Read › More › Kept on this phone)"
                    }
                }) { Text(if (q.isBlank()) "Keep all on phone" else "Keep these ${shownNow.size} on phone", maxLines = 1, overflow = TextOverflow.Ellipsis) }
            }
            if (kind != "books") OutlinedTextField(q, { q = it }, singleLine = true, label = { Text("Search") },
                trailingIcon = { Row(verticalAlignment = Alignment.CenterVertically) { if (q.isNotEmpty()) ClearX { q = "" }; if (inHub) more() } }, modifier = Modifier.fillMaxWidth())
            r.error?.let { ErrorFix(it) }
            val shown = items.filter { q.isBlank() || Fuzzy.matches(q, it.title + " " + it.folder) }
            if (!loaded && items.isEmpty() && r.error == null) {   // 2026-11-23: the shelf's shape while it loads
                if (kind == "music") SkeletonRows(8) else SkeletonPosters(3)
            }
            if (loaded && items.isEmpty() && r.error == null) {
                EmptyState("Nothing here yet", "Add a folder for ${kind} under [library] in the server's config.toml, or upload from this phone.",
                    "Upload") { pick.launch(arrayOf("*/*")) }
            }
            if (kind == "music") SpotifyImportProgress(id) { tick++ }
            if (kind == "music") MusicDownloads(id, nav, tick, Modifier.fillMaxWidth())
            if (kind == "books") {
                // One search bar at the top: on-device books first, then online eBooks + audiobooks.
                // The old giant Annas / Easy Librarian status block is gone; downloads are one tap above.
                // 2026-11-23 (owner: "more area for viewing"): the search slides away while you scroll the shelf
                // 2026-11-23 (owner): the bar opens the search screen (For you, Popular, results); the shelf stays below
                val bookBar: @Composable () -> Unit = {
                    Row(Modifier.fillMaxWidth().padding(bottom = 6.dp), verticalAlignment = Alignment.CenterVertically) {
                        Box(Modifier.weight(1f)) { SearchLauncher("Search books, eBooks & audiobooks") { nav.navigate("search/${Uri.encode(id)}/books") } }
                        if (inHub) more?.invoke()
                    }
                }
                if (items.isEmpty()) bookBar()
                else CollapsingTop(Modifier.weight(1f),
                    top = bookBar,
                    content = { BooksBody(id, items, tick, nav, Modifier.fillMaxSize()) { tick++ } })
            } else if (kind == "music") {
                LazyColumn(Modifier.weight(1f)) {
                    itemsSafe(shown, key = { it.id }) { it2 ->
                        MusicRow(it2, id, nav, ctx0, { msg -> upStatus = msg })
                    }
                }
            } else LazyColumn(Modifier.weight(1f)) {
                itemsSafe(shown, key = { it.id }) { it2 ->
                    GlassListItem(
                        headlineContent = { Text(it2.title, maxLines = 2) },
                        supportingContent = { Text(listOf(it2.folder.takeIf { f -> f.isNotBlank() }, it2.ext.uppercase(), size(it2.size)).filterNotNull().joinToString(" · "), maxLines = 1, overflow = TextOverflow.Ellipsis) },
                        trailingContent = {
                            offTick
                            val e = OfflineMedia.entry(ctx0, id, kind, it2.id)
                            TextButton(onClick = {
                                if (e != null) OfflineMedia.remove(ctx0, e.key)
                                else OfflineMedia.keep(ctx0, id, kind, it2)?.let { msg -> upStatus = msg }
                            }) { Text(when (e?.state) { null -> "⤓"; "done" -> "✓"; "error" -> "!"; else -> "…" }) }
                        },
                        modifier = Modifier.clickable {
                            val route = if (kind == "books") "read" else "play"
                            nav.navigate("$route/${Uri.encode(id)}/$kind/${Uri.encode(it2.id)}")
                        },
                    )
                }
            }
        }
    }
    if (embedded || inHub) body(androidx.compose.foundation.layout.PaddingValues(0.dp))
    else Scaffold(topBar = {
        HlBackHeader(when (kind) { "books" -> "Books"; "music" -> "Music"; else -> "Movies" },
            { nav.popBackStack() }, kicker = "Library") { more() }
    }) { pad -> body(pad) }
}

/** The library's ⋮ menu, shared by the standalone header and the search field inside Read. */
@Composable
private fun LibraryMoreMenu(id: String, kind: String, nav: NavHostController,
                            onRescan: () -> Unit, onUpload: () -> Unit, onFromPhone: () -> Unit) {
    var open by remember { mutableStateOf(false) }
    var spotify by remember { mutableStateOf(false) }
    if (spotify) SpotifyImportDialog(id) { spotify = false }
    Box {
        TextButton(onClick = { open = true }) { Text("⋮", fontSize = 20.sp) }
        androidx.compose.material3.DropdownMenu(open, { open = false }) {
            @Composable fun item(label: String, go: () -> Unit) =
                androidx.compose.material3.DropdownMenuItem(text = { Text(label) }, onClick = { open = false; go() })
            item("Rescan", onRescan)
            item("Upload to the server", onUpload)
            if (kind == "books") item("Add from this phone", onFromPhone)
            if (kind == "books") item("Book downloads") { nav.navigate("arr/${Uri.encode(id)}/lazylibrarian") }
            if (kind == "music") item("Import a Spotify playlist") { spotify = true }
            if (Repo.app.packageName == "dev.homelab.books") item("Settings") { nav.navigate("settings") }
        }
    }
}

/** Music-page colours. Owner 2026-11-22: "Spotify like but with the app's colours" - so these follow the theme
 *  the owner picked (accent, second accent, surfaces) instead of the fixed violet/plum of 3.0x. */
internal object MusicC {
    val a get() = ThemeState.palette.acc
    val b get() = ThemeState.palette.acc2
    val bg get() = ThemeState.palette.surf
    val on get() = ThemeState.palette.text
    val sub get() = ThemeState.palette.mute
}

/** The music shelf's hero, kept for the embedded library route. The now-playing strip it used to show is now
 *  the app-wide mini bar in [NowPlayingBar], so it no longer draws a second copy here. */
@Composable
private fun MusicHero(id: String, items: List<LibItem>, q: String, offlineShelf: Boolean, ctx: Context,
                      nav: NavHostController, modifier: Modifier = Modifier) {
    val shown = items.filter { q.isBlank() || Fuzzy.matches(q, it.title + " " + it.folder) }
    var shuffleOn by remember { mutableStateOf(Playback.shuffle) }
    var smartBusy by remember { mutableStateOf(false) }
    var smartStatus by remember { mutableStateOf<String?>(null) }
    val smartScope = rememberCoroutineScope()
    Column(modifier.fillMaxWidth().clip(RoundedCornerShape(22.dp)).background(
        Brush.linearGradient(listOf(MusicC.b, MusicC.a, MusicC.bg))).padding(18.dp),
        verticalArrangement = Arrangement.spacedBy(10.dp)) {
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            Text("MADE FOR YOU", fontSize = 11.sp, fontWeight = FontWeight.Bold, color = MusicC.sub)
            Spacer(Modifier.weight(1f))
            Text("${shown.size} tracks", fontSize = 11.sp, color = MusicC.sub)
        }
        Text("Music", fontSize = 40.sp, lineHeight = 49.sp, fontWeight = FontWeight.Bold, color = MusicC.on, maxLines = 1)
        Text(if (offlineShelf) "Nothing from the server right now - showing what is kept on this phone."
        else "Your own library, on your own server.", fontSize = 13.sp, color = MusicC.sub)
        Row(Modifier.fillMaxWidth().sideScroll(),
            verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            Box(Modifier.size(54.dp).clip(RoundedCornerShape(27.dp)).background(MusicC.on)
                .clickable(enabled = shown.isNotEmpty()) { Playback.start(ctx, id, "music", shown, 0) },
                contentAlignment = Alignment.Center) {
                Text("▶", fontSize = 22.sp, lineHeight = 27.sp, color = MusicC.bg)
            }
            HlButton(if (shuffleOn) "Shuffle on" else "Shuffle", color = MusicC.on) {
                shuffleOn = !shuffleOn; Playback.shuffle = shuffleOn
            }
            HlButton(if (smartBusy) "Analysing…" else "Smart shuffle", color = MusicC.on,
                enabled = shown.isNotEmpty() && !smartBusy) {
                smartBusy = true
                smartScope.launch {
                    val currentBase = shown.take(300)
                    val ordered = analyseOrder(id, currentBase) { smartStatus = it }
                    if (ordered == null) {
                        if (Playback.kind != "music" || Playback.current == null)
                            Playback.start(ctx, id, "music", currentBase, 0)
                    } else {
                        shuffleOn = false
                        Playback.shuffle = false
                        if (Playback.kind == "music" && Playback.current != null) Playback.setQueue(ctx, ordered)
                        else Playback.start(ctx, id, "music", ordered, 0)
                    }
                    smartBusy = false
                }
            }
            HlButton("Edit queue", color = MusicC.on) { nav.navigate("queue/${Uri.encode(id)}") }
            HlButton("Surround", color = MusicC.on) { nav.navigate("surround/${Uri.encode(id)}") }
        }
        Text("Smart shuffle orders by tempo/energy estimated from the first 45s with ffmpeg - not a trained mood model.",
            fontSize = 10.sp, color = MusicC.sub)
        smartStatus?.let { Text(it, fontSize = 11.sp, color = MusicC.on) }
        if (shown.isNotEmpty()) LazyRow(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            itemsSafe(shown.take(12), key = { it.id }) { song ->
                Column(Modifier.width(104.dp).clip(RoundedCornerShape(14.dp))
                    .background(MusicC.bg.copy(alpha = 0.38f)).clickable {
                        val at = shown.indexOf(song).coerceAtLeast(0)
                        Playback.start(ctx, id, "music", shown, at)
                    }.padding(10.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Box(Modifier.size(44.dp).clip(RoundedCornerShape(22.dp))
                        .background(Brush.linearGradient(listOf(MusicC.a, MusicC.b))), contentAlignment = Alignment.Center) {
                        LineIcon(Ico.MUSIC, MusicC.on, 20.dp)
                    }
                    Text(song.title, fontSize = 12.sp, fontWeight = FontWeight.SemiBold, color = MusicC.on, maxLines = 2, overflow = TextOverflow.Ellipsis)
                    Text(song.folder.ifBlank { song.ext.uppercase() }, fontSize = 10.sp, color = MusicC.sub, maxLines = 1, overflow = TextOverflow.Ellipsis)
                }
            }
        }
    }
}

/** The Music page's own music downloads: the server's Lidarr (owner request, 2026-11-20: "build the music
 *  download page and lidarr into the music page") - status, the queue, and the way into the full downloads page. */
@Composable
private fun MusicDownloads(id: String, nav: NavHostController, tick: Int, modifier: Modifier = Modifier) {
    val r = rememberRunner()
    var status by remember(id) { mutableStateOf<ArrStatus?>(null) }
    var queue by remember(id) { mutableStateOf<List<ArrQueueItem>?>(null) }
    var missing by remember(id) { mutableStateOf(false) }
    ArrApp.app = "lidarr"
    suspend fun loadAll() {
        val got = runCatching { Features.probe(id, "arr") { Repo.arr(id) } }
        got.onFailure { r.error = friendlyError(it) }
        val ov = got.getOrNull()
        if (got.isSuccess && ov == null) { missing = true; return }
        val st = ArrParse.status(ov)
        status = st
        if (!st.connected || !st.ok) { queue = emptyList(); return }
        runCatching { queue = ArrParse.queue(Repo.arrQueue(id)) }.onFailure { r.error = friendlyError(Exception(it)) }
    }
    LaunchedEffect(id, tick) { loadAll() }
    val st = status
    Column(modifier, verticalArrangement = Arrangement.spacedBy(6.dp)) {
        if (missing) {
            Panel { PanelHead("Music downloads", null); Hint("This server doesn't have music downloads yet (Lidarr behind the Homelab server).") }
        } else Panel {
            PanelHead("Music downloads", when { st == null -> "…"; !st.connected -> "Not set up"; !st.ok -> "Down"; else -> "Running" },
                when { st == null -> ThemeState.palette.mute; st.ok -> Good; else -> Bad })
            Lbl(st?.headline() ?: "Loading…", mono = true)
            Spacer(Modifier.height(8.dp))
            val q = queue
            if (q != null && q.isNotEmpty()) {
                PanelHead("Downloading now", null, small = true)
                HlProgress(q.first().progress)
                Spacer(Modifier.height(4.dp))
                Lbl(listOf("${(q.first().progress * 100).toInt()}%", if (q.first().size > 0) bytesLabel(q.first().size) else "", ArrParse.timeLeft(q.first().timeleft), q.first().client)
                    .filter { it.isNotBlank() }.joinToString(" · "), mono = true)
            } else if (st?.ok == true) EmptyArt(EmptyKind.NAP, "No downloads", "The server is napping. Search for an artist or album.")
            Spacer(Modifier.height(4.dp))
            HlButton("Open the Lidarr downloads page", Modifier.fillMaxWidth(), fill = true) { nav.navigate("arr/" + Uri.encode(id) + "/lidarr") }
        }
    }
}

/** Books page: Annas Archive finding and Easy Librarian downloading, side by side (owner request, 2026-11-20:
 *  "Put easylibrarian book downloader and new annas archive together and put inside the library page"). */
@Composable
private fun BooksDownloads(id: String, nav: NavHostController, tick: Int, onFind: () -> Unit, modifier: Modifier = Modifier) {
    val r = rememberRunner()
    var status by remember(id) { mutableStateOf<ArrStatus?>(null) }
    var queue by remember(id) { mutableStateOf<List<ArrQueueItem>?>(null) }
    var missing by remember(id) { mutableStateOf(false) }
    ArrApp.app = "lazylibrarian"
    suspend fun loadAll() {
        val got = runCatching { Features.probe(id, "arr") { Repo.arr(id) } }
        got.onFailure { r.error = friendlyError(it) }
        val ov = got.getOrNull()
        if (got.isSuccess && ov == null) { missing = true; return }
        val st = ArrParse.status(ov)
        status = st
        if (!st.connected || !st.ok) { queue = emptyList(); return }
        runCatching { queue = ArrParse.queue(Repo.arrQueue(id)) }.onFailure { r.error = friendlyError(Exception(it)) }
    }
    LaunchedEffect(id, tick) { loadAll() }
    val st = status
    Column(modifier, verticalArrangement = Arrangement.spacedBy(6.dp)) {
        if (missing) {
            Panel { PanelHead("Book downloads", null); Hint("This server doesn't have Easy Librarian yet (Lazylibrarian behind the Homelab server). Annas Archive search still works from Find books.") }
        } else Panel {
            PanelHead("Book downloads", when { st == null -> "…"; !st.connected -> "Not set up"; !st.ok -> "Down"; else -> "Running" },
                when { st == null -> ThemeState.palette.mute; st.ok -> Good; else -> Bad })
            Lbl(st?.headline() ?: "Loading…", mono = true)
            Spacer(Modifier.height(8.dp))
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                HlButton("Find books", Modifier.weight(1f), fill = true) { onFind() }
                HlButton("Easy Librarian", Modifier.weight(1f)) { nav.navigate("arr/" + Uri.encode(id) + "/lazylibrarian") }
            }
            Spacer(Modifier.height(4.dp))
            val q = queue
            if (q != null && q.isNotEmpty()) {
                PanelHead("Downloading now", null, small = true)
                HlProgress(q.first().progress)
                Spacer(Modifier.height(4.dp))
                Lbl(listOf("${(q.first().progress * 100).toInt()}%", if (q.first().size > 0) bytesLabel(q.first().size) else "", ArrParse.timeLeft(q.first().timeleft), q.first().client)
                    .filter { it.isNotBlank() }.joinToString(" · "), mono = true)
            } else if (st?.ok == true) EmptyArt(EmptyKind.NAP, "No downloads", "The server is napping. Find a book in Annas Archive.")
        }
    }
}

/** One row of the music list: a violet/magenta disc, the title, the album / folder + size, the keep-on-phone
 *  button; a tap plays it (the queue starts there and goes on down the list, with shuffle when the player has it). */
@Composable
private fun MusicRow(it2: LibItem, id: String, nav: NavHostController, ctx: Context, onKeep: (String) -> Unit, modifier: Modifier = Modifier,
                     onGoAlbum: ((String) -> Unit)? = null, onGoArtist: ((String) -> Unit)? = null) {
    val p = ThemeState.palette
    var menu by remember { mutableStateOf(false) }
    var playlists by remember { mutableStateOf<List<String>>(emptyList()) }
    var addDialog by remember { mutableStateOf(false) }
    var newName by remember { mutableStateOf("") }
    var busy by remember { mutableStateOf(false) }
    val scope = rememberCoroutineScope()
    Row(modifier.fillMaxWidth().clickable { nav.navigate("play/${Uri.encode(id)}/music/${Uri.encode(it2.id)}") }.padding(vertical = 8.dp),
        verticalAlignment = Alignment.CenterVertically) {
        AlbumArt(it2.folder.ifBlank { it2.title }, Modifier.size(60.dp), id, it2.id)
        Spacer(Modifier.width(12.dp))
        Column(Modifier.weight(1f)) {
            Text(it2.title, fontSize = 16.sp, fontWeight = FontWeight.SemiBold, color = p.text, maxLines = 2, overflow = TextOverflow.Ellipsis)
            Text(listOf(it2.folder.takeIf { f -> f.isNotBlank() }, it2.ext.uppercase(), size(it2.size)).filterNotNull().joinToString(" · "),
                fontSize = 12.sp, color = p.mute, maxLines = 1, overflow = TextOverflow.Ellipsis)
        }
        val e = OfflineMedia.entry(ctx, id, "music", it2.id)
        TextButton(onClick = { if (e != null) OfflineMedia.remove(ctx, e.key) else OfflineMedia.keep(ctx, id, "music", it2)?.let { onKeep(it) } }) {
            Text(when (e?.state) { null -> "⤓"; "done" -> "✓"; "error" -> "!"; else -> "…" })
        }
        Box {
            TextButton(onClick = {
                menu = true
                scope.launch { playlists = runCatching { MusicApi.playlists(id)?.optJSONArray("items").objects().map { o -> o.optString("name") }.filter { it.isNotBlank() } }.getOrDefault(emptyList()) }
            }) { Text("⋮") }
            DropdownMenu(expanded = menu, onDismissRequest = { menu = false }) {
                DropdownMenuItem(text = { Text("Add to playlist…") }, onClick = { menu = false; addDialog = true })
                if (it2.folder.isNotBlank()) DropdownMenuItem(text = { Text("Go to album") }, onClick = { menu = false; onGoAlbum?.invoke(it2.folder) ?: onKeep("album:${it2.folder}") })
                DropdownMenuItem(text = { Text("Go to artist") }, onClick = { menu = false; onGoArtist?.invoke(musicArtist(it2)) ?: onKeep("artist:${musicArtist(it2)}") })
            }
        }
    }
    if (addDialog) AlertDialog(onDismissRequest = { if (!busy) addDialog = false }, title = { Text("Add to playlist") }, text = {
        Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
            playlists.forEach { name ->
                TextButton(onClick = {
                    if (busy) return@TextButton
                    busy = true
                    scope.launch {
                        runCatching { MusicApi.addSong(id, name, it2.id) }
                            .onSuccess { onKeep("Added to $name"); addDialog = false }
                            .onFailure { onKeep(friendlyError(it)) }
                        busy = false
                    }
                }) { Text(name) }
            }
            OutlinedTextField(newName, { newName = it }, singleLine = true, label = { Text("New playlist") })
            TextButton(enabled = newName.isNotBlank() && !busy, onClick = {
                busy = true
                scope.launch {
                    val name = newName.trim()
                    runCatching {
                        MusicApi.create(id, name)
                        MusicApi.addSong(id, name, it2.id)
                    }.onSuccess { onKeep("Added to $name"); newName = ""; addDialog = false }
                        .onFailure { onKeep(friendlyError(it)) }
                    busy = false
                }
            }) { Text("Create and add") }
        }
    }, confirmButton = { TextButton(onClick = { if (!busy) addDialog = false }) { Text("Close") } })
}

/** Movies / music kept on this phone, as list items (used with no connection). */
fun offlineItems(ctx: Context, server: String, kind: String): List<LibItem> =
    (OfflineMedia.all(ctx).filter { it.server == server && it.kind == kind && it.state == "done" }
        .map { LibItem(it.id, it.title, "On this phone", it.ext, it.size) } +
     // 2026-11-23: what the other Homelab apps keep shows here too ("In Homelab Video"), read in place
     OfflineShare.mediaEntries(ctx).filter { (e, _) -> e.server == server && e.kind == kind }
        .map { (e, app) -> LibItem(e.id, e.title, "In $app", e.ext, e.size) }).distinctBy { it.id }

/** ExoPlayer data source that reads a library file from the server in pieces (so seeking works, with no tunnel needed).
 * [audio] reads a book's own sibling audiobook file instead of the book itself (owner request, 2026-11-10: "add the
 * offline book reading as audio file" / "audio book can be added by putting a audio file ... with the same name"). */
@OptIn(UnstableApi::class)
class LibrarySource(
    private val serverId: String, private val kind: String, private val iid: String, private val total: Long,
    private val audio: Boolean = false,
) : BaseDataSource(/* isNetwork = */ true) {
    private var pos = 0L
    private var end = 0L
    private var buf = ByteArray(0)
    private var bufStart = 0L
    private var uri: Uri? = null
    private var open = false
    /** The copy kept on this phone (Library > Downloaded), read instead of the server when there is one. */
    private val local: LocalRead? = runCatching {
        OfflineMedia.localFile(Repo.app, serverId, if (audio) "audiobook" else kind, iid)?.let(::LocalRead)
    }.getOrNull()

    override fun open(dataSpec: DataSpec): Long {
        uri = dataSpec.uri
        transferInitializing(dataSpec)
        pos = dataSpec.position
        // 2.92: size unknown (a book kept on the phone before its audiobook existed reports 0): read until the server
        // sends no more, instead of a 0-byte stream that "plays" nothing
        if (total <= 0) {
            end = if (dataSpec.length == C.LENGTH_UNSET.toLong()) Long.MAX_VALUE else pos + dataSpec.length
            open = true
            transferStarted(dataSpec)
            return if (dataSpec.length == C.LENGTH_UNSET.toLong()) C.LENGTH_UNSET.toLong() else dataSpec.length
        }
        end = if (dataSpec.length == C.LENGTH_UNSET.toLong()) total else minOf(total, pos + dataSpec.length)
        open = true
        transferStarted(dataSpec)
        return end - pos
    }

    /** One dropped 2 MB chunk used to end a song with no error and no auto-advance. Try it twice.
     *  2026-12-03 (owner: "downloaded things always prefer offline - I don't want to use data"): when a copy is on
     *  this phone, the server is NOT used as a silent fallback. A damaged local copy fails loudly instead of quietly
     *  streaming the same file over mobile data. */
    private fun fetchChunk(at: Long, want: Int): ByteArray {
        val kept = local
        if (kept != null) {
            var last: Exception? = null
            repeat(2) {
                try {
                    val bytes = kept.read(at, want)
                    if (bytes.isNotEmpty()) return bytes
                    last = null
                } catch (e: Exception) {
                    last = e
                }
            }
            if (last != null) throw java.io.IOException("the copy on this phone could not be read for $kind/$iid at $at", last)
            return ByteArray(0)
        }
        var last: Exception? = null
        repeat(2) {
            try {
                val bytes = runBlocking {
                    if (audio) Repo.libraryAudioRead(serverId, iid, at, want)
                    else Repo.libraryRead(serverId, kind, iid, at, want)
                }
                if (bytes.isNotEmpty()) return bytes
                last = null
            } catch (e: Exception) {
                last = e
            }
        }
        if (last != null) throw java.io.IOException("could not read $kind/$iid at $at", last)
        return ByteArray(0)
    }

    override fun read(target: ByteArray, offset: Int, length: Int): Int {
        if (length == 0) return 0
        if (pos >= end) return C.RESULT_END_OF_INPUT
        if (pos < bufStart || pos >= bufStart + buf.size) {
            val want = minOf(PIECE.toLong(), end - pos).toInt()
            buf = fetchChunk(pos, want)
            bufStart = pos
            if (buf.isEmpty()) return C.RESULT_END_OF_INPUT
        }
        val n = minOf(length, (bufStart + buf.size - pos).toInt())
        System.arraycopy(buf, (pos - bufStart).toInt(), target, offset, n)
        pos += n
        bytesTransferred(n)
        return n
    }

    override fun getUri(): Uri? = uri

    override fun close() {
        if (open) { open = false; transferEnded() }
        buf = ByteArray(0)
    }

    companion object { const val PIECE = 2 * 1024 * 1024 }
}

/** The music bar's whole view of the player. Pure data so the reducer can be tested on the JVM. */
data class PlayState(
    val current: LibItem? = null,
    val playing: Boolean = false,
    val positionMs: Long = 0L,
    val durationMs: Long = 0L,
    val kind: String = "",
)

/** The only ways the observable state changes: a new track, play/pause, progress, or stop. */
internal sealed class PlayEvent {
    data class Item(val item: LibItem?, val kind: String) : PlayEvent()
    data class Playing(val playing: Boolean) : PlayEvent()
    data class Progress(val positionMs: Long, val durationMs: Long) : PlayEvent()
    object Stop : PlayEvent()
}

/** One reducer for every listener callback and every button. Stop is the only path that empties the state. */
internal fun reducePlayState(state: PlayState, event: PlayEvent): PlayState = when (event) {
    is PlayEvent.Item -> state.copy(current = event.item, kind = event.kind, positionMs = 0L, durationMs = 0L)
    is PlayEvent.Playing -> state.copy(playing = event.playing)
    is PlayEvent.Progress -> state.copy(positionMs = event.positionMs.coerceAtLeast(0), durationMs = event.durationMs.coerceAtLeast(0))
    PlayEvent.Stop -> PlayState()
}

/** The first folder part is the artist, the rest is the album (the server stores a relative path). */
internal fun musicFolderParts(folder: String): Pair<String, String> {
    val parts = folder.trim('/').split('/').filter { it.isNotBlank() }
    return if (parts.size < 2) (parts.firstOrNull() ?: "") to "" else parts.first() to parts.drop(1).joinToString(" / ")
}

internal fun musicArtist(item: LibItem) = musicFolderParts(item.folder).first
internal fun musicAlbum(item: LibItem) = musicFolderParts(item.folder).second.ifBlank { "Singles" }

/** m:ss, or h:mm:ss for long tracks. Never shows a negative time. */
internal fun trackTime(ms: Long): String {
    val total = (ms.coerceAtLeast(0) / 1000L).toInt()
    val h = total / 3600
    val m = (total % 3600) / 60
    val s = total % 60
    return if (h > 0) "$h:${m.toString().padStart(2, '0')}:${s.toString().padStart(2, '0')}"
    else "$m:${s.toString().padStart(2, '0')}"
}

/** Playlist total time: "N min" or "H h M min", used under the playlist name. */
internal fun formatPlaylistDurationMs(ms: Long): String {
    val totalMin = (ms.coerceAtLeast(0L) / 60_000L).toInt()
    val h = totalMin / 60
    val m = totalMin % 60
    return if (h > 0) "$h h $m min" else "$totalMin min"
}

/** First four non-blank covers for the 2x2 playlist mosaic. */
internal fun playlistMosaicCovers(covers: List<String>, max: Int = 4): List<String> =
    covers.map { it.trim() }.filter { it.isNotBlank() }.take(max.coerceAtLeast(0))

/** Recommendation row: + downloads, adds to playlist, then disappears; failures stay visible. */
internal data class RecommendationRowState(
    val id: String,
    val title: String,
    val artist: String,
    val cover: String = "",
    val url: String = "",
    val album: String = "",
    val ms: Long = 180_000L,
    val busy: Boolean = false,
    val added: Boolean = false,
    val failed: Boolean = false,
    val message: String = "",
) {
    fun asBusy() = copy(busy = true, failed = false, message = "")
    fun asAdded() = copy(busy = false, added = true, failed = false, message = "")
    fun asFailed(msg: String) = copy(busy = false, failed = true, message = msg)
}

/** One-tap song save: recommendations and recognition use the same server downloader route. */
internal fun songDownloadBody(title: String, artist: String, album: String = "", cover: String = "", ms: Long = 180_000L): JSONObject =
    JSONObject().put("title", title.trim()).put("artist", artist.trim().ifBlank { "Unknown artist" })
        .put("album", album.trim().ifBlank { artist.trim() }).put("cover", cover.trim()).put("ms", ms.coerceIn(1_000L, 3_600_000L))

/** The route returns the new library id; an empty id means the file was not indexed. */
internal fun savedSongId(o: JSONObject?): String =
    o?.optString("id").orEmpty().ifBlank { o?.optJSONArray("new_ids")?.optString(0).orEmpty() }

/** Song recognition UI state: listening, found card, or friendly not-found/error. */
internal sealed class RecognizeUiState {
    object Idle : RecognizeUiState()
    object Listening : RecognizeUiState()
    data class Found(val title: String, val artist: String, val album: String, val cover: String, val url: String) : RecognizeUiState()
    data class NotFound(val message: String) : RecognizeUiState()
    data class Error(val message: String) : RecognizeUiState()
}

internal fun recognizeFriendlyMessage(o: JSONObject?, fallback: String? = null): String =
    o?.optString("message")?.takeIf { it.isNotBlank() }
        ?: o?.optString("detail")?.takeIf { it.isNotBlank() }
        ?: fallback?.takeIf { it.isNotBlank() }
        ?: "Couldn't find this song — try closer to the speaker"

internal fun recognizeUiStateFromJson(o: JSONObject?): RecognizeUiState {
    if (o == null) return RecognizeUiState.NotFound(recognizeFriendlyMessage(null))
    return if (o.optBoolean("found", false)) {
        RecognizeUiState.Found(
            title = o.optString("title").ifBlank { "Unknown song" },
            artist = o.optString("artist").ifBlank { "Unknown artist" },
            album = o.optString("album").ifBlank { "" },
            cover = o.optString("cover").ifBlank { "" },
            url = o.optString("url").ifBlank { "" },
        )
    } else {
        RecognizeUiState.NotFound(recognizeFriendlyMessage(o))
    }
}

/** Playlist detail / player song menus: "Add to playlist…" everywhere, remove only in playlist context. */
internal fun playlistSongMenuActions(inPlaylist: Boolean, hasAlbum: Boolean, hasArtist: Boolean): List<String> = buildList {
    add("Add to playlist…")
    if (inPlaylist) add("Remove from this playlist")
    if (hasAlbum) add("Go to album")
    if (hasArtist) add("Go to artist")
}

/** Task 7 music routes live on the server; Repo has no wrappers, so go through Api directly. */
internal object MusicApi {
    private fun s(id: String) = Repo.server(id) ?: throw IllegalStateException("Unknown server")
    private fun sess(id: String) = Repo.profileSession[id]
    suspend fun playlists(id: String): JSONObject? = Repo.api.call(s(id), "GET", "/v1/music/playlists", null, 30_000, sess(id))
    suspend fun playlist(id: String, name: String): JSONObject? = Repo.api.call(s(id), "GET", "/v1/music/playlists/${Uri.encode(name)}", null, 30_000, sess(id))
    suspend fun create(id: String, name: String, ids: JSONArray = JSONArray()): JSONObject? =
        Repo.api.call(s(id), "POST", "/v1/music/playlists", JSONObject().put("name", name).put("ids", ids), 30_000, sess(id))
    suspend fun rename(id: String, old: String, newName: String): JSONObject? =
        Repo.api.call(s(id), "POST", "/v1/music/playlists/${Uri.encode(old)}/rename", JSONObject().put("name", newName), 30_000, sess(id))
    suspend fun delete(id: String, name: String): JSONObject? =
        Repo.api.call(s(id), "DELETE", "/v1/music/playlists/${Uri.encode(name)}", null, 30_000, sess(id))
    suspend fun reorder(id: String, name: String, ids: List<String>): JSONObject? =
        Repo.api.call(s(id), "POST", "/v1/music/playlists/${Uri.encode(name)}/reorder",
            JSONObject().put("ids", JSONArray(ids)), 30_000, sess(id))
    suspend fun addSong(id: String, name: String, songId: String, position: Int? = null): JSONObject? =
        Repo.api.call(s(id), "POST", "/v1/music/playlists/${Uri.encode(name)}/songs",
            JSONObject().put("id", songId).also { if (position != null) it.put("position", position) }, 30_000, sess(id))
    suspend fun removeSong(id: String, name: String, songId: String): JSONObject? =
        Repo.api.call(s(id), "DELETE", "/v1/music/playlists/${Uri.encode(name)}/songs/${Uri.encode(songId)}", null, 30_000, sess(id))
    suspend fun recommend(id: String, name: String, offset: Int = 0, seed: String = ""): JSONObject? =
        Repo.api.call(s(id), "GET", "/v1/music/playlists/${Uri.encode(name)}/recommend?offset=$offset&seed=${Uri.encode(seed)}", null, 45_000, sess(id))
    suspend fun recognize(id: String, audio: ByteArray, contentType: String = "audio/mp4"): JSONObject? =
        Repo.api.callRaw(s(id), "POST", "/v1/music/recognize", audio, 120_000, sess(id))
    suspend fun downloadSong(id: String, body: JSONObject): JSONObject? =
        Repo.api.call(s(id), "POST", "/v1/music/song", body, 180_000, sess(id))
}

/** A cheap dominant-colour approximation from a few cover pixels: average, then darken for white text. */
internal fun coverTintArgb(samples: IntArray): Int? {
    var r = 0L; var g = 0L; var b = 0L; var n = 0
    for (c in samples) {
        if (((c ushr 24) and 0xFF) < 16) continue   // skip nearly transparent pixels
        r += (c shr 16) and 0xFF; g += (c shr 8) and 0xFF; b += c and 0xFF; n++
    }
    if (n == 0) return null
    fun dark(v: Long) = (v / n * 0.42).toInt().coerceIn(0, 255)
    return (0xFF shl 24) or (dark(r) shl 16) or (dark(g) shl 8) or dark(b)
}

/**
 * The player the app uses, so music keeps going when you leave the screen. Music has a second ExoPlayer: when the
 * current track is [crossfadeMs] from its end the next one is prepared in that spare player at volume 0, both volumes
 * are ramped linearly, and the two players are swapped. Films / files / audiobooks still use one player (no second
 * decoder for video, no subtitles to merge into the spare).
 */
object Playback {
    const val crossfadeMs = 1000
    private var player: ExoPlayer? = null
    private var spare: ExoPlayer? = null
    private var mediaSession: MediaSession? = null
    private var watchJob: Job? = null
    private var fadeJob: Job? = null
    private var generation = 0
    /** The one item already retried after a source error; cleared when a different song starts. */
    private var retryTag: String? = null
    private var lastMusicSessionAt = 0L
    /** PlayerViews follow the active player across a swap (weak: disposed screens are not kept alive). */
    private val views = java.util.Collections.newSetFromMap(java.util.WeakHashMap<PlayerView, Boolean>())

    var queue: List<LibItem> = emptyList()
    var index = -1
    var serverId = ""
    var kind = ""
    @Volatile var shuffle = false        // 2.97: shuffle the music queue ("shuffle and etc" of the music page)

    /** Observable player state: the mini bar and the full player read this, not the mutable player fields. */
    val state = MutableStateFlow(PlayState())
    /** Where the sound comes out: "This phone" or the name picked in Connect. */
    val outputDevice = MutableStateFlow("This phone")
    /** 0 = off, 1 = repeat all, 2 = repeat the current song. */
    val repeatMode = MutableStateFlow(0)
    val inPlaylist = MutableStateFlow(false)
    val sleepAt = MutableStateFlow(0L)
    val sleepEndOfSong = MutableStateFlow(false)
    /** The playlist the current song was last added to / removed from (empty when none). */
    var playlistName = ""
        private set
    private var sleepJob: Job? = null
    private val syncScope = CoroutineScope(SupervisorJob() + Dispatchers.IO)   // fades / progress never block the player

    /** One update path for buttons, listeners and the 500 ms ticker. */
    private fun update(event: PlayEvent) { state.value = reducePlayState(state.value, event) }

    /** What the music page's now-playing bar shows (never creates a player just to look). */
    val current: LibItem? get() = queue.getOrNull(index)
    fun isPlayingNow(): Boolean = player?.isPlaying == true

    /** Read on the main thread only (the ticker and the player listeners already are). */
    private fun sampleProgress(p: Player) {
        val pos = if (p.playbackState == Player.STATE_IDLE) 0L else p.currentPosition.coerceAtLeast(0)
        val dur = if (p.duration == C.TIME_UNSET) 0L else p.duration.coerceAtLeast(0)
        update(PlayEvent.Progress(pos, dur))
    }

    /** The mini bar ticks while playing; a paused bar costs no coroutine. */
    fun tickPosition() { player?.let(::sampleProgress) }

    fun seek(ms: Long) {
        val p = player ?: return
        p.seekTo(ms.coerceAtLeast(0))
        sampleProgress(p)
    }

    /** Pause the phone's player when the sound is moved to a TV / Bluetooth device. */
    fun pause() {
        player?.playWhenReady = false
        update(PlayEvent.Playing(false))
    }

    fun toggle(ctx: Context) {
        val p = player
        if (p == null) { if (current != null) start(ctx, serverId, kind, queue, index) }
        else { p.playWhenReady = !p.isPlaying; update(PlayEvent.Playing(p.playWhenReady)) }
    }

    fun cycleRepeat() { repeatMode.value = (repeatMode.value + 1) % 3 }

    /** Sleep timer: pause after N minutes, or stop at the end of the current song. */
    fun sleepMinutes(ctx: Context, minutes: Int) {
        sleepJob?.cancel()
        sleepEndOfSong.value = false
        if (minutes <= 0) { sleepAt.value = 0L; return }
        sleepAt.value = System.currentTimeMillis() + minutes * 60_000L
        sleepJob = syncScope.launch(Dispatchers.Main) {
            delay(minutes * 60_000L)
            val p = player ?: return@launch
            p.playWhenReady = false
            update(PlayEvent.Playing(false))
            sleepAt.value = 0L
        }
    }

    fun sleepAtSongEnd() { sleepJob?.cancel(); sleepAt.value = 0L; sleepEndOfSong.value = true }

    fun cancelSleep() { sleepJob?.cancel(); sleepAt.value = 0L; sleepEndOfSong.value = false }

    /** A screen showing the player registers its view here so an ExoPlayer swap is invisible to the user. */
    fun attach(view: PlayerView) = synchronized(views) { views.add(view) }

    /** 2026-12-13: the video whose dub/subtitle tracks were already picked (PlayLanguage.pickLocal), so a later manual
     *  track change in the same video is left alone. */
    private var langPickedFor: String? = null

    @OptIn(UnstableApi::class)
    private fun buildPlayer(ctx: Context): ExoPlayer = ExoPlayer.Builder(ctx.applicationContext).build().also { p ->
        p.addListener(object : Player.Listener {
            override fun onTracksChanged(tracks: androidx.media3.common.Tracks) {
                if (p !== player || kind == "music" || kind == "audiobook" || tracks.isEmpty) return
                val tag = current?.id ?: return
                if (langPickedFor != tag && PlayLanguage.pickLocal(p, PlayLanguage.load(ctx, PlayLanguage.showOf(current?.title)))) langPickedFor = tag
            }

            override fun onPlaybackStateChanged(state: Int) {
                if (p !== player) return   // the spare's state is not the session's state
                publish(ctx, state)
                if (state == Player.STATE_ENDED) retryTag = null   // a replay of this song gets a fresh retry
                if (state == Player.STATE_ENDED && kind == "music") {
                    when {
                        sleepEndOfSong.value -> { cancelSleep(); stop(ctx) }
                        repeatMode.value == 2 -> start(ctx, serverId, kind, queue, index)
                        // Fallback for a track that ends before its crossfade finished (buffering, a bad next file, ...).
                        fadeJob?.isActive != true -> pickNext(wrap = false)?.let { start(ctx, serverId, kind, queue, it) }
                    }
                }
            }

            override fun onIsPlayingChanged(isPlaying: Boolean) {
                if (p !== player) return
                update(PlayEvent.Playing(isPlaying))
                sampleProgress(p)
            }

            override fun onMediaItemTransition(mediaItem: MediaItem?, reason: Int) {
                if (p !== player) return
                update(PlayEvent.Item(current, kind))
                sampleProgress(p)
            }

            /** A bad chunk / source reports an error instead of ending: retry once where we were, then move on. */
            override fun onPlayerError(error: PlaybackException) {
                if (p !== player) {
                    // A spare that failed during a crossfade must not poison the next fade.
                    if (p === spare) {
                        fadeJob?.cancel(); fadeJob = null
                        runCatching { p.stop() }
                        p.volume = 1f
                        spare = null
                    }
                    return
                }
                val item = current ?: return
                val pos = p.currentPosition.takeIf { it > 0 && it != C.TIME_UNSET.toLong() } ?: 0
                val tag = "$serverId/${item.id}"
                savePosition(ctx, "error")
                if (retryTag != tag) {
                    retryTag = tag
                    start(ctx, serverId, kind, queue, index, resumeMs = pos)
                } else {
                    retryTag = null
                    pickNext(wrap = false)?.let { start(ctx, serverId, kind, queue, it) }
                }
            }
        })
    }

    /** The active player - preserved API, used by the player screens and the file player. */
    @OptIn(UnstableApi::class)
    fun get(ctx: Context): ExoPlayer = player ?: buildPlayer(ctx).also { player = it }

    /** Session state and title follow the *active* player, including right after a crossfade swap. */
    private fun publish(ctx: Context, state: Int) {
        val active = player ?: return
        val session = mediaSessionOf(ctx)
        session.setPlaybackState(PlaybackState.Builder()
            .setActions(PlaybackState.ACTION_PLAY or PlaybackState.ACTION_PAUSE or PlaybackState.ACTION_PLAY_PAUSE or
                PlaybackState.ACTION_STOP or PlaybackState.ACTION_SKIP_TO_NEXT or PlaybackState.ACTION_SKIP_TO_PREVIOUS)
            .setState(when {
                state == Player.STATE_ENDED -> PlaybackState.STATE_STOPPED
                active.isPlaying -> PlaybackState.STATE_PLAYING
                else -> PlaybackState.STATE_PAUSED
            }, PlaybackState.PLAYBACK_POSITION_UNKNOWN, 1f)
            .build())
        session.setMetadata(MediaMetadata.Builder().putString(MediaMetadata.METADATA_KEY_TITLE, current?.title).build())
        // The observable state follows the same active player as the media session.
        update(PlayEvent.Playing(active.isPlaying))
        sampleProgress(active)
    }

    /** 2.97: the playback session for music - the hardware buttons, the lock screen and Google Assistant (and
     *  Android Auto) speak to it instead of guessing: play / pause / stop / skip are answered here. Without it an
     *  Assistant "play X" on a phone only knows the audiobook session. */
    @OptIn(UnstableApi::class)
    private fun mediaSessionOf(ctx: Context): MediaSession = mediaSession ?: MediaSession(ctx.applicationContext, "HomelabMusic").apply {
        setCallback(object : MediaSession.Callback() {
            override fun onPlay() { if (kind == "music") start(ctx, serverId, kind, queue, if (index in queue.indices) index else 0) }
            override fun onPause() { player?.pause() }
            override fun onStop() { stop(ctx) }
            override fun onSkipToNext() { skip(ctx, forward = true) }
            override fun onSkipToPrevious() { skip(ctx, forward = false) }
        })
        isActive = true
        mediaSession = this
    }

    /** The ✓/＋ toggle: which saved playlist (if any) holds the current song. */
    fun refreshInPlaylist() {
        val id = current?.id ?: run { playlistName = ""; inPlaylist.value = false; return }
        if (serverId.isBlank()) return
        syncScope.launch {
            val names = runCatching { MusicApi.playlists(serverId)?.optJSONArray("items")?.objects()?.map { it.optString("name") } ?: emptyList() }
                .getOrDefault(emptyList()).filter { it.isNotBlank() }
            var found = ""
            for (name in names) {
                val ids = runCatching { MusicApi.playlist(serverId, name)?.optJSONArray("ids") }.getOrNull() ?: continue
                if ((0 until ids.length()).any { ids.optString(it) == id }) { found = name; break }
            }
            playlistName = found
            inPlaylist.value = found.isNotBlank()
        }
    }

    /** Add the current song to a playlist (creating it when there are none), or remove it from its playlist. */
    fun addToPlaylist(name: String) {
        val id = current?.id ?: return
        if (name.isBlank() || serverId.isBlank()) return
        syncScope.launch {
            runCatching { MusicApi.addSong(serverId, name, id) }
            playlistName = name
            inPlaylist.value = true
        }
    }

    fun removeFromPlaylist() {
        val id = current?.id ?: return
        val name = playlistName
        if (name.isBlank() || serverId.isBlank()) return
        syncScope.launch {
            runCatching { MusicApi.removeSong(serverId, name, id) }
            playlistName = ""
            inPlaylist.value = false
        }
    }

    fun toggleInPlaylist() {
        if (inPlaylist.value) { removeFromPlaylist(); return }
        val suggested = playlistName.takeIf { it.isNotBlank() }
        if (suggested != null) { addToPlaylist(suggested); return }
        // No known playlist yet: use the first one on the server, or start one called Favorites.
        syncScope.launch {
            val name = runCatching { MusicApi.playlists(serverId)?.optJSONArray("items")?.objects()?.firstOrNull()?.optString("name") }
                .getOrNull().takeIf { !it.isNullOrBlank() } ?: "Favorites"
            addToPlaylist(name)
        }
    }

    /** Next track: random with shuffle, otherwise one down the list; [wrap] is for a manual skip. */
    private fun pickNext(wrap: Boolean): Int? {
        if (queue.isEmpty()) return null
        if (shuffle && queue.size > 1) {
            val opts = (0 until queue.size).filter { it != index }
            return if (opts.isEmpty()) null else opts[Random.nextInt(opts.size)]
        }
        val n = index + 1
        if (n < queue.size) return n
        if (repeatMode.value == 1) return 0   // repeat all
        return if (wrap) 0 else null
    }

    /** Poll while music plays: start the crossfade one second before the current track ends. */
    private fun watchCrossfade(ctx: Context, gen: Int) {
        watchJob?.cancel()
        if (kind != "music") return
        // 2026-11-23 crash fix ("Player is accessed on the wrong thread" when playing music): the player may only be
        // read on the main thread - this loop only waits between checks, so it runs there.
        watchJob = syncScope.launch(Dispatchers.Main) {
            while (isActive && gen == generation && kind == "music") {
                // An end-of-song timer or repeat-one must not crossfade into the next track.
                if (sleepEndOfSong.value || repeatMode.value == 2) break
                delay(100)
                val p = player
                val duration = p?.duration ?: 0
                if (gen != generation || kind != "music") break
                if (p != null && p.isPlaying && duration > crossfadeMs && p.currentPosition >= duration - crossfadeMs &&
                    fadeJob?.isActive != true
                ) {
                    pickNext(wrap = false)?.let { beginCrossfade(ctx, it, gen) }
                    break
                }
            }
        }
    }

    @OptIn(UnstableApi::class)
    private fun musicSource(server: String, item: LibItem) = ProgressiveMediaSource.Factory(
        DataSource.Factory { LibrarySource(server, "music", item.id, item.size) }
    ).createMediaSource(MediaItem.fromUri("homelab://music/${item.id}"))

    /**
     * Overlapping crossfade. Prepares [next] in the spare player, waits for it to be ready, ramps both volumes over
     * [crossfadeMs], then swaps the players and updates index, views and MediaSession. Returns false when a fade
     * cannot start, so callers fall back to a plain [start].
     */
    @OptIn(UnstableApi::class)
    private fun beginCrossfade(ctx: Context, next: Int, gen: Int): Boolean {
        if (kind != "music" || next !in queue.indices || gen != generation) return false
        if (sleepEndOfSong.value || repeatMode.value == 2 || player?.isPlaying != true || fadeJob?.isActive == true) return false
        val incoming = spare ?: buildPlayer(ctx).also { spare = it }
        fadeJob?.cancel()
        fadeJob = syncScope.launch(Dispatchers.Main) {   // reads incoming.playbackState: main thread only (crash fix)
            val outgoing = player ?: return@launch
            val item = queue[next]
            withContextMain { incoming.volume = 0f; incoming.setMediaSource(musicSource(serverId, item)); incoming.prepare(); incoming.playWhenReady = true }
            val deadline = System.currentTimeMillis() + 8_000
            while (isActive && incoming.playbackState != Player.STATE_READY && System.currentTimeMillis() < deadline) delay(50)
            if (!isActive || gen != generation || kind != "music") {
                withContextMain { runCatching { incoming.stop() }; incoming.volume = 1f }
                return@launch
            }
            if (incoming.playbackState != Player.STATE_READY) {   // no endless silence on a slow / failed file
                withContextMain { start(ctx, serverId, kind, queue, next) }
                return@launch
            }
            val steps = 20
            for (i in 1..steps) {
                if (!isActive || gen != generation || kind != "music") break
                val f = i / steps.toFloat()
                withContextMain { outgoing.volume = 1f - f; incoming.volume = f }
                delay(crossfadeMs / steps.toLong())
            }
            withContextMain {
                if (gen != generation || kind != "music") return@withContextMain
                outgoing.volume = 1f
                incoming.volume = 1f
                outgoing.stop()
                spare = outgoing
                player = incoming
                index = next
                update(PlayEvent.Item(current, kind))
                synchronized(views) { views.forEach { v -> runCatching { v.player = incoming } } }
                publish(ctx, incoming.playbackState)
                fadeJob = null
                watchCrossfade(ctx, gen)
            }
        }
        return true
    }

    /** Player calls stay on the main thread, even though the fade timer runs on the IO scope. */
    private suspend fun withContextMain(block: () -> Unit) = kotlinx.coroutines.withContext(Dispatchers.Main) { block() }

    @OptIn(UnstableApi::class)
    fun start(ctx: Context, server: String, k: String, items: List<LibItem>, at: Int, subUrl: String? = null, resumeMs: Long? = null) {
        generation++
        watchJob?.cancel()
        fadeJob?.cancel()
        fadeJob = null
        val p = get(ctx)
        // A fade that was interrupted left both players at intermediate volumes; a plain start resets them.
        val other = if (p === spare) player else spare
        runCatching { other?.stop() }; other?.volume = 1f
        p.volume = 1f
        serverId = server; kind = k; queue = items; index = at
        val it = items[at]
        if (retryTag != "$server/${it.id}") retryTag = null   // a new song gets its own single retry
        val factory = DataSource.Factory { LibrarySource(server, k, it.id, it.size) }
        val film = ProgressiveMediaSource.Factory(factory).createMediaSource(MediaItem.fromUri("homelab://$k/${it.id}"))
        // 2.64: the film's subtitles (<name>.pt.srt / .pt-BR / .en, fetched by the server) as WebVTT from a media ticket
        p.setMediaSource(if (subUrl == null) film else androidx.media3.exoplayer.source.MergingMediaSource(film,
            androidx.media3.exoplayer.source.SingleSampleMediaSource.Factory(androidx.media3.datasource.DefaultHttpDataSource.Factory())
                .createMediaSource(MediaItem.SubtitleConfiguration.Builder(Uri.parse(subUrl)).setMimeType(androidx.media3.common.MimeTypes.TEXT_VTT)
                    .setSelectionFlags(C.SELECTION_FLAG_DEFAULT).build(), C.TIME_UNSET)))
        p.prepare()
        // The local place is the offline fallback; a newer place from the server (another device) wins when one is passed in.
        val local = ctx.getSharedPreferences("playpos", Context.MODE_PRIVATE).getLong("$server/${it.id}", 0)
        val remote = resumeMs ?: 0
        val chosen = if (remote > 0) remote else local
        if ((k == "movies" || k == "music") && chosen > 5_000) p.seekTo(chosen)
        p.playWhenReady = true
        update(PlayEvent.Item(it, k))   // the bar appears on the very first play, without a page change
        update(PlayEvent.Playing(true))
        publish(ctx, p.playbackState)
        watchCrossfade(ctx, generation)
    }

    /**
     * Swap in a new playing order (smart shuffle, the queue editor) without dropping the track that is on now:
     * the current id is found again in [newQueue] and its position is handed to [start]. A crossfade already in
     * flight belongs to the old order, so the generation is bumped before restarting. When nothing is playing
     * this only stores the order for the next play - no player is created just to apply a queue.
     */
    fun setQueue(ctx: Context, newQueue: List<LibItem>, keepIndex: Int = index) {
        if (newQueue.isEmpty()) {
            stop(ctx)
            queue = emptyList()
            index = -1
            return
        }
        val live = kind == "music" && player != null && index in queue.indices
        if (!live) {
            queue = newQueue
            index = keepIndex.coerceIn(newQueue.indices)
            update(PlayEvent.Item(current, kind))
            return
        }
        val currentId = current?.id
        val pos = player?.currentPosition?.takeIf { it > 0 && it != C.TIME_UNSET.toLong() }
        queue = newQueue
        index = (currentId?.let { id -> newQueue.indexOfFirst { it.id == id } }?.takeIf { it >= 0 }
            ?: keepIndex).coerceIn(newQueue.indices)
        generation++                       // invalidate any fade still running against the old queue
        start(ctx, serverId, kind, queue, index, resumeMs = pos)
    }

    /** Save where we stopped, locally for offline use and on the server so the watch / WebUI can pick it up. */
    fun savePosition(ctx: Context, event: String = "progress") {
        val p = player ?: return
        val it = queue.getOrNull(index) ?: return
        val ms = if (p.duration > 0 && p.currentPosition > p.duration - 10_000) 0 else p.currentPosition
        val at = System.currentTimeMillis()
        val prefs = ctx.getSharedPreferences("playpos", Context.MODE_PRIVATE)
        prefs.edit().putLong("$serverId/${it.id}", ms).putLong("$serverId/${it.id}:at", if (ms > 0) at else 0).apply()
        // Music queue + place on the server too (the local playpos stays the offline fallback). Throttled: the
        // player screen checks every 5 s, but a queue rarely changes that often. Stops / errors always save.
        if (kind == "music" && serverId.isNotBlank() && index in queue.indices && Features.has(serverId, "music-session") &&
            (event != "progress" || at - lastMusicSessionAt >= 10_000L)
        ) {
            lastMusicSessionAt = at
            val body = JSONObject().put("ids", JSONArray(queue.map { q -> q.id })).put("current_id", it.id)
                .put("pos_ms", ms).put("shuffle", shuffle).put("updated_at", at)
            syncScope.launch {
                runCatching { Repo.musicSessionSave(serverId, body) }.onFailure { e ->
                    if (e is Api.HttpError && e.code == 404) Features.gone(serverId, "music-session") // older agent
                }
            }
        }
        if (kind != "movies") return   // music keeps its local shuffle queue; book audio has its own reader state
        val body = JSONObject().put("key", "m:${it.id}").put("pos_s", ms / 1000.0)
            .put("dur_s", if (p.duration > 0) p.duration / 1000.0 else 0.0)
            .put("event", if (ms == 0L && event != "start") "finished" else event).put("at", at)
        syncScope.launch { runCatching { Repo.mediaProgressSave(serverId, body) } }
    }

    /** Next / previous in the queue - with shuffle (2.97) the next one is picked at random instead of going one
     *  down the list. A music skip that is playing crossfades; previous and all other kinds keep the plain path. */
    fun skip(ctx: Context, forward: Boolean) {
        if (queue.isEmpty()) return
        val at = if (shuffle && queue.size > 1) {
            val opts = (0 until queue.size).filter { it != index }
            if (opts.isEmpty()) index else opts[Random.nextInt(opts.size)]
        } else index
        val n = if (forward) (at + 1) % queue.size else (at - 1).let { if (it < 0) queue.size - 1 else it }
        if (forward && kind == "music" && beginCrossfade(ctx, n, generation)) return
        start(ctx, serverId, kind, queue, n)
    }

    fun stop(ctx: Context) {
        savePosition(ctx, "stop")
        generation++
        watchJob?.cancel(); fadeJob?.cancel(); fadeJob = null
        player?.let { it.volume = 1f; it.playWhenReady = false; it.stop() }
        spare?.let { it.volume = 1f; it.playWhenReady = false; it.stop() }
        cancelSleep()
        queue = emptyList(); index = -1; kind = ""
        inPlaylist.value = false; playlistName = ""
        outputDevice.value = "This phone"
        mediaSession?.setPlaybackState(PlaybackState.Builder().setState(PlaybackState.STATE_STOPPED, 0L, 0f).build())
        update(PlayEvent.Stop)   // publish the empty state so the bar disappears at once
    }
}

/** The video player. Music has its own screen (still the same ExoPlayer, but no black PlayerView). */
@OptIn(UnstableApi::class)
@Composable
fun PlayerScreen(id: String, kind: String, iid: String, nav: NavHostController) {
    if (kind == "music") { MusicPlayerScreen(id, iid, nav); return }
    val ctx = androidx.compose.ui.platform.LocalContext.current
    var title by remember { mutableStateOf("") }
    var nowIndex by remember { mutableIntStateOf(Playback.index) }
    var subUrl by remember { mutableStateOf<String?>(null) }  // kept so a Tailscale route retry can restart with subs
    val fullscreen = rememberFullscreen()   // same full screen control as the Jellyfin watcher
    LaunchedEffect(id, kind, iid) {
        // 2026-12-03 (owner): an item kept on this phone starts from the local copy, so no list, subtitle or
        // cross-device-position request is sent first. The saved local place is enough.
        val onPhone = OfflineMedia.localFile(ctx, id, kind, iid) != null
        val all = if (onPhone) {
            offlineItems(ctx, id, kind).ifEmpty {
                val title = OfflineMedia.localEntry(ctx, id, kind, iid)?.title.orEmpty().ifBlank { "On this phone" }
                listOf(LibItem(iid, title, "On this phone", "", 0))
            }
        } else runCatching { (Repo.libraryList(id, kind) ?: emptyList()).map(LibItem::of) }.getOrElse { offlineItems(ctx, id, kind) }
        val at = all.indexOfFirst { it.id == iid }
        val sub = if (!onPhone && at >= 0) runCatching {
            Repo.libraryPlay(id, kind, iid)?.optString("sub")?.takeIf { it.isNotBlank() }?.let { path ->
                (Repo.mediaBase(id) ?: Repo.server(id)?.url?.trimEnd('/'))?.let { it + path }
            }
        }.getOrNull() else null
        subUrl = sub
        // 2026-11-20: the newest of the phone's offline place and the server's cross-device place wins.
        var resume: Long? = null
        val prefs = ctx.getSharedPreferences("playpos", Context.MODE_PRIVATE)
        val localMs = prefs.getLong("$id/$iid", 0)
        val localAt = prefs.getLong("$id/$iid:at", 0)
        val entry = if (onPhone) null else runCatching { Repo.mediaProgress(id)?.optJSONObject("progress")?.optJSONObject("m:$iid") }.getOrNull()
        val serverMs = ((entry?.optDouble("pos_s") ?: 0.0) * 1000).toLong()
        val serverAt = entry?.optLong("at") ?: 0
        if (serverAt > localAt && serverMs > 0) {
            resume = serverMs
            prefs.edit().putLong("$id/$iid", serverMs).putLong("$id/$iid:at", serverAt).apply()
        } else if (localMs > 0) resume = localMs
        if (at >= 0) { Playback.start(ctx, id, kind, all, at, sub, resume); title = all[at].title; nowIndex = at }
        while (true) { delay(5_000); Playback.savePosition(ctx); nowIndex = Playback.index }
    }
    DisposableEffect(Unit) { onDispose { Playback.savePosition(ctx, "stop") } }
    Box(Modifier.fillMaxSize()) {
        Column(Modifier.fillMaxSize().then(if (!fullscreen.active) Modifier.statusBarsPadding() else Modifier)) {
            if (!fullscreen.active) {
                HlBackHeader(Playback.queue.getOrNull(nowIndex)?.title ?: title, { nav.popBackStack() }, kicker = "Media // Movie") {
                    TextButton(onClick = { fullscreen.enter(ctx) }) {
                        Text(fullscreenLabel(false), color = ThemeState.palette.text, fontSize = 12.sp)
                    }
                }
            }
            AndroidView(modifier = Modifier.weight(1f).fillMaxWidth(), factory = { c ->
                PlayerView(c).apply { player = Playback.get(c); Playback.attach(this); useController = true; setShowBuffering(PlayerView.SHOW_BUFFERING_WHEN_PLAYING) }
            })
            if (!fullscreen.active) {
                // 2.66: which way the file comes (home Wi-Fi / Tailscale / tunnel); a copy kept on the phone needs none
                if (OfflineMedia.localFile(ctx, id, kind, Playback.queue.getOrNull(nowIndex)?.id ?: iid) == null)
                    RouteBadge(id, Modifier.padding(horizontal = 12.dp, vertical = 4.dp), onRetry = {
                        // Restart at the saved second after Tailscale is turned on; otherwise the old failed stream stays.
                        Playback.savePosition(ctx, "stop")
                        val itemId = Playback.queue.getOrNull(Playback.index)?.id ?: iid
                        val ms = ctx.getSharedPreferences("playpos", Context.MODE_PRIVATE).getLong("$id/$itemId", 0L)
                        Playback.start(ctx, id, kind, Playback.queue, Playback.index, subUrl, ms)
                        nowIndex = Playback.index
                    })
            }
        }
        if (fullscreen.active) TextButton(onClick = { fullscreen.exit(ctx) },
            modifier = Modifier.align(Alignment.TopEnd).padding(10.dp)) {
            Text(fullscreenLabel(true), color = ThemeState.palette.text, fontSize = 12.sp)
        }
    }
}

/** A few cover pixels averaged and darkened: the tint behind the mini bar and the full player. */
internal fun tintFromBitmap(bmp: android.graphics.Bitmap): Int? = runCatching {
    val small = android.graphics.Bitmap.createScaledBitmap(bmp, 8, 8, false)
    val px = IntArray(64)
    small.getPixels(px, 0, 8, 0, 0, 8, 8)
    coverTintArgb(px)
}.getOrNull()

/** Shared cover art for the mini bar and the full player: real art when the server has it, ♪ when it does not. */
private val NO_TINT: (Int?) -> Unit = {}

@Composable
internal fun SongArt(server: String, iid: String?, name: String, modifier: Modifier,
                     corner: Dp = 6.dp, onTint: (Int?) -> Unit = NO_TINT) {
    val ctx = LocalContext.current
    val art by produceState<android.graphics.Bitmap?>(null, server, iid) {
        value = if (server.isNotBlank() && !iid.isNullOrBlank())
            runCatching { CoverCache.get(ctx, server, iid, "music") }.getOrNull() else null
    }
    LaunchedEffect(art) { onTint(art?.let(::tintFromBitmap)) }
    LaunchedEffect(art) { if (art != null && onTint !== NO_TINT) CoverAccent.apply(art) }   // 2026-12-02 (J9): only the playing bar asks for it
    val shape = RoundedCornerShape(corner)
    val bitmap = art
    if (bitmap != null) {
        androidx.compose.foundation.Image(bitmap.asImageBitmap(), name, modifier.clip(shape),
            contentScale = androidx.compose.ui.layout.ContentScale.Crop)
    } else {
        Box(modifier.clip(shape).background(Brush.linearGradient(listOf(MusicC.a, MusicC.b))),
            contentAlignment = Alignment.Center) {
            IconText("♪", color = ThemeState.palette.bg, fontSize = 26.sp, lineHeight = 32.sp)
        }
    }
}

/** Spotify-like full player for music: cover colour into the page background, no video controls. */
@Composable
private fun MusicPlayerScreen(id: String, iid: String, nav: NavHostController) {
    val ctx = LocalContext.current
    val st by Playback.state.collectAsState()
    val output by Playback.outputDevice.collectAsState()
    val inList by Playback.inPlaylist.collectAsState()
    val sleep by Playback.sleepAt.collectAsState()
    var tint by remember { mutableStateOf<Int?>(null) }
    var menu by remember { mutableStateOf(false) }
    var sleepDialog by remember { mutableStateOf(false) }
    var playlistDialog by remember { mutableStateOf(false) }
    var infoDialog by remember { mutableStateOf(false) }
    var connect by remember { mutableStateOf(false) }
    var queueOpen by remember { mutableStateOf(false) }
    var browse by remember { mutableStateOf<Pair<String, List<LibItem>>?>(null) }
    var playlists by remember { mutableStateOf<List<String>>(emptyList()) }
    var newName by remember { mutableStateOf("") }
    var info by remember { mutableStateOf<org.json.JSONObject?>(null) }
    var notice by remember { mutableStateOf<String?>(null) }
    var lyrics by remember { mutableStateOf(false) }   // 3.91 (owner's pick 8): the words instead of the cover
    var scrub by remember { mutableFloatStateOf(-1f) }
    val r = rememberRunner()
    val scope = rememberCoroutineScope()
    val p = ThemeState.palette
    val song = st.current

    LaunchedEffect(id, iid) {
        var all = runCatching { Repo.libraryList(id, "music").map(LibItem::of) }.getOrElse { offlineItems(ctx, id, "music") }
        var at = all.indexOfFirst { it.id == iid }
        var resume: Long? = null
        // A saved server session (a Spotify playlist or another device) replays its own order and place.
        val sess = Features.probe(id, "music-session") { Repo.musicSession(id) }
        val age = System.currentTimeMillis() - (sess?.optLong("updated_at") ?: 0L)
        if (sess != null && age in 0..(30L * 24 * 3600 * 1000) && sess.optString("current_id") == iid) {
            val byId = all.associateBy { it.id }
            val arr = sess.optJSONArray("ids")
            val ordered = if (arr == null) emptyList() else (0 until arr.length()).mapNotNull { k -> byId[arr.optString(k)] }
            val found = ordered.indexOfFirst { it.id == iid }
            if (found >= 0) {
                all = ordered
                at = found
                resume = sess.optLong("pos_ms").coerceAtLeast(0)
                Playback.shuffle = sess.optBoolean("shuffle")
            }
        }
        if (at >= 0) Playback.start(ctx, id, "music", all, at, null, resume)
        while (true) { delay(5_000); Playback.savePosition(ctx) }
    }
    DisposableEffect(Unit) { onDispose { Playback.savePosition(ctx, "stop") } }
    LaunchedEffect(song?.id) { Playback.refreshInPlaylist() }
    if (st.playing) LaunchedEffect(Unit) {
        while (true) { delay(500L); Playback.tickPosition() }   // the seek bar follows the song while it plays
    }

    fun share() {
        val t = song?.title ?: "track"
        val send = Intent(Intent.ACTION_SEND).putExtra(Intent.EXTRA_TEXT, "$t - Homelab").setType("text/plain")
        ctx.startActivity(Intent.createChooser(send, "Share $t"))
    }

    val dur = st.durationMs.coerceAtLeast(1L).toFloat()
    val progress = if (scrub >= 0f) scrub else st.positionMs.toFloat().coerceIn(0f, dur)
    // 2026-12-07 (pick 31): turn the phone sideways while music plays - big cover, a soft visualizer, the sky slowed
    val landscape = androidx.compose.ui.platform.LocalConfiguration.current.orientation == android.content.res.Configuration.ORIENTATION_LANDSCAPE
    if (landscape && song != null) {
        androidx.compose.runtime.DisposableEffect(Unit) {
            val before = SkyPrefs.motion
            SkyPrefs.motion = if (before > 0f) .35f else 0f
            onDispose { SkyPrefs.motion = before }
        }
        Box(Modifier.fillMaxSize().background(Brush.horizontalGradient(listOf((tint?.let { Color(it) } ?: p.surf2).copy(alpha = .85f), Color.Black.copy(alpha = .55f))))) {
            AmbientNowPlaying(song.title, musicArtist(song), st.positionMs, st.durationMs, st.playing,
                art = { m -> SongArt(Playback.serverId, song.id, song.title, m, corner = 20.dp, onTint = { tint = it }) },
                onToggle = { Playback.toggle(ctx) })
        }
        return
    }
    Box(Modifier.fillMaxSize().background(Brush.verticalGradient(listOf(tint?.let { Color(it) } ?: p.surf2, p.bg)))) {
        Column(Modifier.fillMaxSize().statusBarsPadding().padding(horizontal = 16.dp)
            .verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(12.dp)) {
            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                Box(Modifier.size(44.dp).clip(RoundedCornerShape(22.dp)).clickable {
                    Playback.stop(ctx); nav.popBackStack()
                }.semantics { contentDescription = "Close and stop music" }, contentAlignment = Alignment.Center) {
                    Text("⌄", color = p.text, fontSize = 30.sp, lineHeight = 37.sp)
                }
                Column(Modifier.weight(1f), horizontalAlignment = Alignment.CenterHorizontally) {
                    Text("PLAYING FROM PLAYLIST", fontSize = 10.sp, color = Color.White.copy(alpha = .7f))
                    Text(if (inList && Playback.playlistName.isNotBlank()) Playback.playlistName else song?.let(::musicAlbum) ?: "",
                        fontSize = 14.sp, fontWeight = FontWeight.Bold, color = Color.White, maxLines = 1, overflow = TextOverflow.Ellipsis)
                }
                Box(Modifier.size(36.dp).clickable {
                    menu = true
                    r.run { playlists = MusicApi.playlists(id)?.optJSONArray("items")?.objects()?.map { it.optString("name") }?.filter { it.isNotBlank() }.orEmpty() }
                }, contentAlignment = Alignment.Center) { Text("⋮", color = p.text, fontSize = 24.sp, lineHeight = 29.sp) }
                Box(Modifier.size(36.dp).clickable { Playback.stop(ctx); nav.popBackStack() }
                    .semantics { contentDescription = "Stop music" }, contentAlignment = Alignment.Center) {
                    IconText("✕", color = p.text, fontSize = 18.sp)
                }
            }
            if (song == null) Text("Loading music…", color = Color.White)
            song?.let { s ->
                // Swipe the cover down (or tap ⌄ / ✕) to stop, like the usual full-screen music player.
                Box(Modifier.fillMaxWidth().aspectRatio(1f).pointerInput(s.id) {
                    var dy = 0f
                    detectVerticalDragGestures(onDragStart = { dy = 0f }, onDragEnd = {
                        if (dy > 100f) { Playback.stop(ctx); nav.popBackStack() }
                        dy = 0f
                    }, onDragCancel = { dy = 0f }) { _, drag -> dy += drag }
                }) {
                    if (lyrics) LyricsView(id, s.id, s.title, musicArtist(s), st.positionMs, st.durationMs, Modifier.fillMaxSize().clickable { lyrics = false })
                    else SongArt(Playback.serverId, s.id, s.title, Modifier.fillMaxSize(),
                        corner = 8.dp, onTint = { tint = it })
                }
                Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                    Column(Modifier.weight(1f)) {
                        Text(s.title, fontSize = 22.sp, lineHeight = 27.sp, fontWeight = FontWeight.Bold, color = Color.White, maxLines = 2,
                            overflow = TextOverflow.Ellipsis)
                        Text(musicArtist(s), fontSize = 16.sp, color = Color.White.copy(alpha = .72f), maxLines = 1,
                            overflow = TextOverflow.Ellipsis)
                    }
                    Box(Modifier.size(44.dp).clip(RoundedCornerShape(22.dp)).background(Color.White.copy(alpha = .16f))
                        .clickable { Playback.toggleInPlaylist() }
                        .semantics { contentDescription = if (inList) "Remove from playlist" else "Add to playlist" },
                        contentAlignment = Alignment.Center) {
                        IconText(if (inList) "✓" else "＋", color = Color.White, fontSize = 24.sp, lineHeight = 29.sp)
                    }
                }
                Slider(value = progress, onValueChange = { scrub = it }, onValueChangeFinished = {
                    Playback.seek(scrub.toLong()); scrub = -1f
                }, valueRange = 0f..dur,
                    colors = SliderDefaults.colors(thumbColor = Color.White, activeTrackColor = Color.White,
                        inactiveTrackColor = Color.White.copy(alpha = .3f)),
                    modifier = Modifier.fillMaxWidth().height(20.dp))
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                    Text(trackTime((if (scrub >= 0) scrub.toLong() else st.positionMs)), fontSize = 12.sp,
                        color = Color.White.copy(alpha = .72f))
                    Text(trackTime(st.durationMs), fontSize = 12.sp, color = Color.White.copy(alpha = .72f))
                }
                Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.SpaceEvenly) {
                    Box(Modifier.size(44.dp).clickable { Playback.shuffle = !Playback.shuffle },
                        contentAlignment = Alignment.Center) {
                        Text("⤨", color = if (Playback.shuffle) p.acc else Color.White.copy(alpha = .8f), fontSize = 24.sp, lineHeight = 29.sp)
                    }
                    Box(Modifier.size(48.dp).clickable { Playback.skip(ctx, forward = false) }
                        .semantics { contentDescription = "Previous" }, contentAlignment = Alignment.Center) {
                        IconText("⏮", color = Color.White, fontSize = 26.sp, lineHeight = 32.sp)
                    }
                    Box(Modifier.size(64.dp).clip(RoundedCornerShape(32.dp)).background(Color.White)
                        .clickable { Playback.toggle(ctx) }
                        .semantics { contentDescription = if (st.playing) "Pause" else "Play" },
                        contentAlignment = Alignment.Center) {
                        IconText(if (st.playing) "❚❚" else "▶", color = Color.Black, fontSize = 26.sp, lineHeight = 32.sp)
                    }
                    Box(Modifier.size(48.dp).clickable { Playback.skip(ctx, forward = true) }
                        .semantics { contentDescription = "Next" }, contentAlignment = Alignment.Center) {
                        IconText("⏭", color = Color.White, fontSize = 26.sp, lineHeight = 32.sp)
                    }
                    Box(Modifier.size(44.dp).clickable { Playback.cycleRepeat() }, contentAlignment = Alignment.Center) {
                        val mode = Playback.repeatMode.value
                        Text(if (mode == 0) "↻" else if (mode == 1) "↻ all" else "↻ 1",
                            color = if (mode == 0) Color.White.copy(alpha = .8f) else p.acc, fontSize = 13.sp)
                    }
                }
                Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                    Text(if (output == "This phone") "This phone" else "📺 $output",
                        color = Color.White, fontSize = 12.sp,
                        modifier = Modifier.weight(1f).clickable { connect = true })
                    Box(Modifier.size(44.dp).clickable { share() }, contentAlignment = Alignment.Center) {
                        Text("↗", color = Color.White, fontSize = 22.sp, lineHeight = 27.sp)
                    }
                    Box(Modifier.size(44.dp).clickable { queueOpen = true }
                        .semantics { contentDescription = "Queue" }, contentAlignment = Alignment.Center) {
                        Text("≡", color = Color.White, fontSize = 26.sp, lineHeight = 32.sp)
                    }
                }
            }
            if (sleep > 0L) Text("Music pauses in ${(sleep - System.currentTimeMillis()) / 60_000 + 1} min",
                fontSize = 11.sp, color = Color.White.copy(alpha = .8f))
            notice?.let { Text(it, fontSize = 11.sp, color = Color.White) }
            Spacer(Modifier.height(24.dp))
        }

        DropdownMenu(expanded = menu, onDismissRequest = { menu = false }) {
            DropdownMenuItem(text = { Text("Add to playlist…") }, onClick = { menu = false; playlistDialog = true })
            DropdownMenuItem(text = { Text("Go to album") }, onClick = {
                menu = false
                song?.let { s -> browse = "Album · ${musicAlbum(s)}" to Playback.queue.filter { musicAlbum(it) == musicAlbum(s) } }
            })
            DropdownMenuItem(text = { Text("Go to artist") }, onClick = {
                menu = false
                song?.let { s -> browse = "Artist · ${musicArtist(s)}" to Playback.queue.filter { musicArtist(it) == musicArtist(s) } }
            })
            DropdownMenuItem(text = { Text(if (lyrics) "Show the cover" else "Lyrics") }, onClick = { menu = false; lyrics = !lyrics })
            DropdownMenuItem(text = { Text("Sleep timer…") }, onClick = { menu = false; sleepDialog = true })
            DropdownMenuItem(text = { Text("Share") }, onClick = { menu = false; share() })
            DropdownMenuItem(text = { Text("Song info") }, onClick = {
                menu = false
                r.run { info = Repo.libraryPlay(id, "music", song?.id ?: "") }
                infoDialog = true
            })
            if (inList) DropdownMenuItem(text = { Text("Remove from this playlist") }, onClick = {
                menu = false; Playback.removeFromPlaylist()
            })
        }

        if (sleepDialog) AlertDialog(onDismissRequest = { sleepDialog = false }, title = { Text("Sleep timer") },
            text = {
                Column {
                    listOf(15, 30, 45, 60).forEach { m ->
                        TextButton(onClick = { Playback.sleepMinutes(ctx, m); sleepDialog = false; notice = "Music will pause in $m min" }) {
                            Text("$m min")
                        }
                    }
                    TextButton(onClick = { Playback.sleepAtSongEnd(); sleepDialog = false; notice = "Music stops at the end of this song" }) {
                        Text("End of this song")
                    }
                    TextButton(onClick = { Playback.cancelSleep(); sleepDialog = false; notice = "Sleep timer off" }) { Text("Off") }
                }
            }, confirmButton = { TextButton(onClick = { sleepDialog = false }) { Text("Done") } })

        if (playlistDialog) AlertDialog(onDismissRequest = { playlistDialog = false }, title = { Text("Add to playlist") },
            text = {
                Column {
                    playlists.forEach { name ->
                        TextButton(onClick = {
                            val s = song ?: return@TextButton
                            scope.launch {
                                runCatching { MusicApi.addSong(id, name, s.id) }
                                    .onSuccess { notice = "Added to $name"; Playback.refreshInPlaylist(); playlistDialog = false }
                                    .onFailure { notice = friendlyError(it) }
                            }
                        }) { Text(name) }
                    }
                    OutlinedTextField(newName, { newName = it }, singleLine = true, label = { Text("New playlist") })
                    TextButton(onClick = {
                        val s = song ?: return@TextButton
                        val nm = newName.trim()
                        scope.launch {
                            runCatching { MusicApi.create(id, nm); MusicApi.addSong(id, nm, s.id) }
                                .onSuccess { notice = "Added to $nm"; newName = ""; Playback.refreshInPlaylist(); playlistDialog = false }
                                .onFailure { notice = friendlyError(it) }
                        }
                    }, enabled = newName.isNotBlank()) { Text("Create and add") }
                }
            }, confirmButton = { TextButton(onClick = { playlistDialog = false }) { Text("Done") } })

        if (infoDialog) AlertDialog(onDismissRequest = { infoDialog = false }, title = { Text("Song info") },
            text = {
                val file = info?.optString("name").orEmpty()
                val ext = info?.optString("ext").orEmpty().uppercase()
                val bytes = info?.optLong("size") ?: song?.size ?: 0L
                val kbps = if (st.durationMs > 0) bytes * 8 / st.durationMs else 0L
                Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    Text("Title: ${song?.title.orEmpty()}")
                    Text("Artist: ${song?.let(::musicArtist).orEmpty()}")
                    Text("File: ${file.ifBlank { song?.id.orEmpty() }}")
                    Text("Folder: ${song?.folder.orEmpty()}")
                    Text("Format: ${ext.ifBlank { song?.ext.orEmpty().uppercase() }} · ${bytes / 1024 / 1024} MB · ~$kbps kbps")
                }
            }, confirmButton = { TextButton(onClick = { infoDialog = false }) { Text("Done") } })

        browse?.let { (label, songs) ->
            AlertDialog(onDismissRequest = { browse = null }, title = { Text(label) },
                text = {
                    Column(Modifier.verticalScroll(rememberScrollState())) {
                        songs.forEach { s ->
                            TextButton(onClick = {
                                val at = songs.indexOf(s).coerceAtLeast(0)
                                Playback.start(ctx, id, "music", songs, at); browse = null
                            }) { Text("${s.title} · ${musicArtist(s)}") }
                        }
                        if (songs.isEmpty()) Text("No other songs here yet.")
                    }
                }, confirmButton = { TextButton(onClick = { browse = null }) { Text("Done") } })
        }

        if (connect) MusicConnectSheet(id) { connect = false }
        if (queueOpen) MusicQueueOverlay(ctx) { queueOpen = false }
    }
}

/** "Connect" sheet: the same TV devices the TV page uses, plus the system Bluetooth picker. */
@kotlin.OptIn(ExperimentalMaterial3Api::class)
@Composable
internal fun MusicConnectSheet(server: String, onClose: () -> Unit) {
    val ctx = LocalContext.current
    val r = rememberRunner()
    var devices by remember { mutableStateOf<List<org.json.JSONObject>>(emptyList()) }
    val output by Playback.outputDevice.collectAsState()
    val am = ctx.getSystemService(Context.AUDIO_SERVICE) as? AudioManager
    val max = (am?.getStreamMaxVolume(AudioManager.STREAM_MUSIC)?.toFloat() ?: 1f).coerceAtLeast(1f)
    var vol by remember { mutableFloatStateOf(am?.getStreamVolume(AudioManager.STREAM_MUSIC)?.toFloat() ?: 0f) }
    LaunchedEffect(server) { r.run { devices = Repo.tvDevices(server)?.optJSONArray("devices").objects() } }
    ModalBottomSheet(onDismissRequest = onClose) {
        Column(Modifier.fillMaxWidth().padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text("Connect", fontSize = 22.sp, lineHeight = 27.sp, fontWeight = FontWeight.Bold, color = ThemeState.palette.text)
            Panel {
                PanelHead("Output", if (output.isBlank()) "This phone" else output)
                Text("Volume", fontSize = 12.sp, color = ThemeState.palette.mute)
                Slider(value = vol.coerceAtMost(max), onValueChange = { vol = it },
                    onValueChangeFinished = {
                        am?.setStreamVolume(AudioManager.STREAM_MUSIC, vol.toInt().coerceIn(0, max.toInt()), 0)
                    }, valueRange = 0f..max)
            }
            Text("This phone", fontSize = 15.sp, color = ThemeState.palette.text,
                modifier = Modifier.fillMaxWidth().clickable {
                    Playback.outputDevice.value = "This phone"
                    if (Playback.state.value.current != null && !Playback.state.value.playing) Playback.toggle(ctx)
                    onClose()
                }.padding(12.dp))
            devices.forEach { d ->
                val name = d.optString("name").ifBlank { d.optString("id") }
                Text(name, fontSize = 15.sp, color = ThemeState.palette.text,
                    modifier = Modifier.fillMaxWidth().clickable {
                        r.run {
                            Repo.tvShow(server, org.json.JSONObject().put("source", "music")
                                .put("item", Playback.current?.id.orEmpty()).put("title", Playback.current?.title.orEmpty()))
                            Playback.outputDevice.value = name
                            Playback.pause()   // the phone must go quiet when the TV starts playing
                        }
                        onClose()
                    }.padding(12.dp))
            }
            Text("Bluetooth", fontSize = 15.sp, color = ThemeState.palette.text,
                modifier = Modifier.fillMaxWidth().clickable {
                    runCatching { ctx.startActivity(Intent(Settings.ACTION_BLUETOOTH_SETTINGS).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) }
                    onClose()
                }.padding(12.dp))
            r.error?.let { Text(it, fontSize = 11.sp, color = Bad) }
        }
    }
}

/** The full player's queue: now playing, then a next-up list you can drag to reorder or swipe away. */
@Composable
private fun MusicQueueOverlay(ctx: Context, onClose: () -> Unit) {
    val st by Playback.state.collectAsState()
    val current = st.current
    val next = remember { mutableStateListOf<LibItem>().also { it.addAll(Playback.queue.filter { q -> q.id != current?.id }) } }
    val rowPx = with(LocalDensity.current) { 64.dp.toPx() }
    fun apply() { if (current != null) Playback.setQueue(ctx, listOf(current) + next.toList(), keepIndex = 0) }
    Column(Modifier.fillMaxSize().background(ThemeState.palette.bg).statusBarsPadding().padding(12.dp)) {
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            Text("Queue", fontSize = 22.sp, lineHeight = 27.sp, fontWeight = FontWeight.Bold, color = ThemeState.palette.text,
                modifier = Modifier.weight(1f))
            Box(Modifier.size(40.dp).clickable { onClose() }, contentAlignment = Alignment.Center) {
                IconText("✕", color = ThemeState.palette.text, fontSize = 18.sp)
            }
        }
        Text("Now playing", fontSize = 13.sp, fontWeight = FontWeight.SemiBold, color = ThemeState.palette.mute)
        current?.let { s ->
            Text("${s.title} · ${musicArtist(s)}", fontSize = 15.sp, color = ThemeState.palette.text,
                maxLines = 1, overflow = TextOverflow.Ellipsis)
        }
        Text("Next up (${next.size})", fontSize = 13.sp, fontWeight = FontWeight.SemiBold,
            color = ThemeState.palette.mute, modifier = Modifier.padding(top = 8.dp))
        Column(Modifier.weight(1f).verticalScroll(rememberScrollState())) {
            next.forEachIndexed { i, item ->
                key(item.id) {
                    val row = remember { object { var index: Int = 0 } }
                    row.index = i
                    Row(Modifier.fillMaxWidth()
                        .pointerInput(item.id) {
                            var total = 0f
                            detectDragGesturesAfterLongPress(
                                onDragStart = { total = 0f },
                                onDrag = { change, drag ->
                                    change.consume()
                                    total += drag.y
                                    val steps = (total / rowPx).toInt()
                                    if (steps != 0) {
                                        val to = (row.index + steps).coerceIn(0, next.lastIndex)
                                        if (to != row.index) { val moved = next.removeAt(row.index); next.add(to, moved); total = 0f; apply() }
                                        else if (kotlin.math.abs(total) > rowPx * 2) total = 0f
                                    }
                                },
                                onDragEnd = { }, onDragCancel = { },
                            )
                        }
                        .padding(8.dp), verticalAlignment = Alignment.CenterVertically) {
                        Text("≡", color = ThemeState.palette.mute, fontSize = 16.sp)
                        Spacer(Modifier.width(8.dp))
                        Column(Modifier.weight(1f)) {
                            Text(item.title, fontSize = 14.sp, color = ThemeState.palette.text,
                                maxLines = 1, overflow = TextOverflow.Ellipsis)
                            Text(musicArtist(item), fontSize = 11.sp, color = ThemeState.palette.mute, maxLines = 1, overflow = TextOverflow.Ellipsis)
                        }
                        Box(Modifier.size(36.dp).clickable {
                            next.remove(item); apply()
                        }, contentAlignment = Alignment.Center) { IconText("✕", color = ThemeState.palette.mute, fontSize = 14.sp) }
                    }
                }
            }
            if (next.isEmpty()) Text("Nothing else in the queue.", fontSize = 12.sp, color = ThemeState.palette.mute)
        }
        Text("Long press a row to move it. ✕ removes it. Changes are saved to the playing queue.",
            fontSize = 11.sp, color = ThemeState.palette.mute)
    }
}

/** "Download from YouTube" (owner request, 2026-11-09): paste a link, the server downloads it in the
 *  background (needs ffmpeg installed there) and it lands in the Movies library when done. */

/*
 * 2026-11-22 - the Music page as a music app (owner: "make the music app more Spotify like but with the app's colours").
 * One scrolling page instead of a tall hero squeezing a short list: filter chips, a search pill, a 2-column grid of
 * albums (tap = play the album), big shuffle/play, "Recently added" and "Albums" shelves, then every song. Music
 * downloads (Lidarr) collapse to one row at the bottom; the now-playing strip stays pinned under the list.
 */
@Composable
private fun MusicHome(
    id: String, items: List<LibItem>, loaded: Boolean, offlineShelf: Boolean, status: String?, error: String?,
    nav: NavHostController, tick: Int, onRescan: () -> Unit, onUpload: () -> Unit, onStatus: (String) -> Unit,
    modifier: Modifier = Modifier, more: (@Composable () -> Unit)? = null,
) {
    val ctx = androidx.compose.ui.platform.LocalContext.current
    val p = ThemeState.palette
    var q by remember { mutableStateOf("") }
    var filter by remember { mutableStateOf("all") }     // all | albums | phone
    var shuffleOn by remember { mutableStateOf(Playback.shuffle) }
    var smartBusy by remember { mutableStateOf(false) }
    var showDownloads by remember { mutableStateOf(false) }
    var playlists by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var playlistsErr by remember { mutableStateOf<String?>(null) }
    var openPlaylist by remember { mutableStateOf<String?>(null) }
    var recognizeOpen by remember { mutableStateOf(false) }
    val scope = rememberCoroutineScope()
    val offTick by OfflineMedia.changes.collectAsState()
    val songs = remember(items, q, filter, offTick) {
        items.filter { q.isBlank() || Fuzzy.matches(q, it.title + " " + it.folder) }
            .filter { filter != "phone" || OfflineMedia.entry(ctx, id, "music", it.id)?.state == "done" }
    }
    LaunchedEffect(id, filter, tick) {
        if (filter == "playlists" || openPlaylist != null) {
            runCatching { MusicApi.playlists(id)?.optJSONArray("items").objects() ?: emptyList() }
                .onSuccess { playlists = it; playlistsErr = null }
                .onFailure { playlistsErr = friendlyError(it) }
        }
    }
    val albums = remember(songs) {
        songs.groupBy { it.folder.ifBlank { "Singles" } }.entries.sortedByDescending { e -> e.value.maxOf { it.mtime } }
    }
    fun playList(list: List<LibItem>, at: Int = 0) { if (list.isNotEmpty()) Playback.start(ctx, id, "music", list, at) }
    Column(modifier.fillMaxWidth()) {
        Refreshable(onRescan, Modifier.weight(1f)) {
        LazyColumn(Modifier.fillMaxSize(), contentPadding = PaddingValues(bottom = 16.dp), verticalArrangement = Arrangement.spacedBy(14.dp)) {
            item(key = "chips") {
                Row(Modifier.fillMaxWidth().sideScroll(),
                    horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
                    listOf("all" to "All", "albums" to "Albums", "playlists" to "Playlists", "phone" to "On this phone").forEach { (k, label) ->
                        Text(label, fontSize = 14.sp, color = if (filter == k) p.bg else p.text,
                            modifier = Modifier.clip(RoundedCornerShape(50)).background(if (filter == k) p.acc else p.fill)
                                .clickable { filter = k }.padding(horizontal = 16.dp, vertical = 8.dp))
                    }
                    Text("Queue", fontSize = 14.sp, color = p.text, modifier = Modifier.clip(RoundedCornerShape(50)).background(p.fill)
                        .clickable { nav.navigate("queue/${Uri.encode(id)}") }.padding(horizontal = 16.dp, vertical = 8.dp))
                }
            }
            item(key = "search") {
                Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    Row(Modifier.weight(1f).clip(RoundedCornerShape(12.dp)).background(p.fill).padding(horizontal = 14.dp, vertical = 4.dp),
                        verticalAlignment = Alignment.CenterVertically) {
                        Text("⌕", fontSize = 20.sp, color = p.mute)
                        Spacer(Modifier.width(10.dp))
                        Box(Modifier.weight(1f).padding(vertical = 10.dp)) {
                            if (q.isEmpty()) Text("What do you want to listen to?", fontSize = 15.sp, color = p.mute)
                            androidx.compose.foundation.text.BasicTextField(q, { q = it }, Modifier.fillMaxWidth(), singleLine = true,
                                textStyle = androidx.compose.ui.text.TextStyle(color = p.text, fontSize = 15.sp),
                                cursorBrush = androidx.compose.ui.graphics.SolidColor(p.acc))
                        }
                        if (q.isNotEmpty()) ClearX { q = "" }
                    }
                    Box(Modifier.size(44.dp).clip(RoundedCornerShape(22.dp)).background(p.fill).clickable { recognizeOpen = true }
                        .semantics { contentDescription = "Recognize a song" }, contentAlignment = Alignment.Center) {
                        IconText("🎵", fontSize = 20.sp)
                    }
                    more?.invoke()   // no empty header row inside Read; the ⋮ sits with the search box
                }
            }
            if (offlineShelf) item(key = "off") { Hint("No connection to the server - showing what is kept on this phone.") }
            status?.let { item(key = "status") { Lbl(it) } }
            error?.let { item(key = "err") { Text(it, color = Bad, fontSize = 12.sp) } }
            if (loaded && items.isEmpty() && error == null) item(key = "empty") {
                EmptyArt(EmptyKind.MUSIC, "No music yet", "Add a music folder on the server, or use Upload below.")
            }
            if (filter == "playlists") {
                item(key = "playlists-head") {
                    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                        Column(Modifier.weight(1f)) {
                            Text("Playlists", fontSize = 24.sp, lineHeight = 29.sp, fontWeight = FontWeight.Bold, color = p.text)
                            Text("${playlists.size} playlists", fontSize = 12.sp, color = p.mute)
                        }
                        HlButton("+ New", small = true) { openPlaylist = "__new__" }
                    }
                }
                playlistsErr?.let { msg -> item(key = "plerr") { Text(msg, color = Bad, fontSize = 12.sp) } }
                if (playlists.isEmpty() && playlistsErr == null) item(key = "pl-empty") {
                    EmptyArt(EmptyKind.MUSIC, "No playlists yet", "Create one, or import one from Spotify.")
                }
                item(key = "pl-grid") {
                    Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                        playlists.chunked(2).forEach { row ->
                            Row(horizontalArrangement = Arrangement.spacedBy(10.dp), modifier = Modifier.fillMaxWidth()) {
                                row.forEach { pl ->
                                    val name = pl.optString("name")
                                    val count = pl.optInt("count")
                                    val cover = pl.optString("cover")
                                    Column(Modifier.weight(1f).clip(RoundedCornerShape(12.dp)).background(p.fill).clickable { openPlaylist = name }
                                        .padding(10.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                                        PlaylistMosaic(id = id, cover = cover, items = items, playlistIds = emptyList(), modifier = Modifier.fillMaxWidth().aspectRatio(1f))
                                        Text(name, fontSize = 14.sp, fontWeight = FontWeight.SemiBold, color = p.text, maxLines = 1, overflow = TextOverflow.Ellipsis)
                                        Text("$count songs", fontSize = 12.sp, color = p.mute)
                                    }
                                }
                                if (row.size == 1) Spacer(Modifier.weight(1f))
                            }
                        }
                    }
                }
            }
            // play / shuffle like a playlist header
            if (filter != "playlists" && songs.isNotEmpty()) item(key = "play") {
                Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                    Column(Modifier.weight(1f)) {
                        Text(if (filter == "phone") "On this phone" else if (q.isBlank()) "Your music" else "Results",
                            fontSize = 24.sp, lineHeight = 29.sp, fontWeight = FontWeight.Bold, color = p.text)
                        Text("${songs.size} songs · ${albums.size} albums", fontSize = 12.sp, color = p.mute)
                    }
                    Text("⇄", fontSize = 22.sp, lineHeight = 27.sp, color = if (shuffleOn) p.acc else p.mute, modifier = Modifier.clip(RoundedCornerShape(50))
                        .clickable { shuffleOn = !shuffleOn; Playback.shuffle = shuffleOn }.padding(8.dp))
                    Text(if (smartBusy) "…" else "✦", fontSize = 20.sp, color = p.acc2, modifier = Modifier.clip(RoundedCornerShape(50))
                        .clickable(enabled = !smartBusy) {
                            smartBusy = true
                            scope.launch {
                                val base = songs.take(300)
                                val ordered = analyseOrder(id, base) { onStatus(it) }
                                Playback.shuffle = false; shuffleOn = false
                                playList(ordered ?: base)
                                smartBusy = false
                            }
                        }.padding(8.dp))
                    Box(Modifier.size(56.dp).clip(RoundedCornerShape(28.dp)).background(p.acc).clickable { playList(songs) },
                        contentAlignment = Alignment.Center) { Text("▶", fontSize = 24.sp, lineHeight = 29.sp, color = p.bg) }
                }
            }
            // Spotify's 2-column quick grid: the newest albums
            if (filter != "phone" && albums.size >= 2 && q.isBlank()) item(key = "grid") {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    albums.take(6).chunked(2).forEach { pair ->
                        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            pair.forEach { (name, list) ->
                                Row(Modifier.weight(1f).height(56.dp).clip(RoundedCornerShape(8.dp)).background(p.fill)
                                    .clickable { playList(list) }, verticalAlignment = Alignment.CenterVertically) {
                                    AlbumArt(name, Modifier.size(56.dp), id, list.firstOrNull()?.id.orEmpty())
                                    Spacer(Modifier.width(10.dp))
                                    Text(name.substringAfterLast('/'), fontSize = 13.sp, fontWeight = FontWeight.SemiBold, color = p.text,
                                        maxLines = 2, overflow = TextOverflow.Ellipsis, modifier = Modifier.padding(end = 8.dp))
                                }
                            }
                            if (pair.size == 1) Spacer(Modifier.weight(1f))
                        }
                    }
                }
            }
            if (filter != "phone" && q.isBlank() && songs.size > 3) item(key = "recent") {
                MusicShelf("Recently added") {
                    items(songs.sortedByDescending { it.mtime }.take(15), key = { "r" + it.id }) { s ->
                        Column(Modifier.width(132.dp).clickable { playList(songs, songs.indexOf(s).coerceAtLeast(0)) },
                            verticalArrangement = Arrangement.spacedBy(6.dp)) {
                            AlbumArt(s.folder.ifBlank { s.title }, Modifier.size(132.dp), id, s.id)
                            Text(s.title, fontSize = 13.sp, color = p.text, maxLines = 1, overflow = TextOverflow.Ellipsis)
                            Text(s.folder.substringAfterLast('/').ifBlank { s.ext.uppercase() }, fontSize = 11.sp, color = p.mute,
                                maxLines = 1, overflow = TextOverflow.Ellipsis)
                        }
                    }
                }
            }
            if (albums.size >= 2 && q.isBlank()) item(key = "albums") {
                MusicShelf("Albums") {
                    itemsSafe(albums, key = { "a" + it.key }) { (name, list) ->
                        Column(Modifier.width(150.dp).clickable { playList(list) }, verticalArrangement = Arrangement.spacedBy(6.dp)) {
                            AlbumArt(name, Modifier.size(150.dp), id, list.firstOrNull()?.id.orEmpty())
                            Text(name.substringAfterLast('/'), fontSize = 13.sp, fontWeight = FontWeight.SemiBold, color = p.text,
                                maxLines = 1, overflow = TextOverflow.Ellipsis)
                            Text("${list.size} songs", fontSize = 11.sp, color = p.mute)
                        }
                    }
                }
            }
            if (songs.isNotEmpty()) item(key = "songs") { Text("Songs", fontSize = 18.sp, fontWeight = FontWeight.Bold, color = p.text) }
            itemsSafe(songs, key = { it.id }) { it2 ->
                MusicRow(it2, id, nav, ctx, { msg ->
                    when {
                        msg.startsWith("album:") -> { q = ""; onStatus(""); /* handled below */ }
                        msg.startsWith("artist:") -> { q = ""; onStatus("") }
                        else -> onStatus(msg)
                    }
                    if (msg.startsWith("album:")) openPlaylist = "__album__:" + msg.removePrefix("album:")
                    if (msg.startsWith("artist:")) openPlaylist = "__artist__:" + msg.removePrefix("artist:")
                }, onGoAlbum = { openPlaylist = "__album__:$it" }, onGoArtist = { openPlaylist = "__artist__:$it" })
            }
            item(key = "tools") {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Row(Modifier.fillMaxWidth().sideScroll(),
                        horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        HlButton("Music downloads", small = true) { showDownloads = !showDownloads }
                        HlButton("Upload", small = true, onClick = onUpload)
                        HlButton("Rescan", small = true, onClick = onRescan)
                        HlButton("Surround", small = true) { nav.navigate("surround/${Uri.encode(id)}") }
                        if (songs.isNotEmpty()) HlButton("Keep all on phone", small = true) {
                            OfflineBulk.run(ctx, "Adding ${songs.size} songs", { onStatus(it) }) {
                                val (n, err) = OfflineMedia.keepMany(ctx, id, songs.map { Triple("music", it, it.size) })
                                err?.let { "$n queued; then: $it" } ?: "Keeping ${songs.size} songs on this phone: they download on Wi-Fi"
                            }
                        }
                    }
                    if (showDownloads) MusicDownloads(id, nav, tick, Modifier.fillMaxWidth())
                }
            }
        }
        }
        // the app-wide now-playing bar shows the song now (review 2, #1)
    }
    val pl = openPlaylist
    if (pl != null) {
        if (pl == "__new__") {
            NewPlaylistDialog(id = id, onDismiss = { openPlaylist = null }, onCreated = { name ->
                openPlaylist = name
                scope.launch { playlists = runCatching { MusicApi.playlists(id)?.optJSONArray("items").objects() ?: emptyList() }.getOrDefault(playlists) }
            })
        } else {
            MusicPlaylistDetail(
                serverId = id, name = pl, items = items, nav = nav,
                onClose = { openPlaylist = null },
                onPlaylistsChanged = { scope.launch { playlists = runCatching { MusicApi.playlists(id)?.optJSONArray("items").objects() ?: emptyList() }.getOrDefault(playlists) } },
                onStatus = onStatus,
            )
        }
    }
    if (recognizeOpen) {
        MusicRecognizeSheet(id = id, nav = nav, onClose = { recognizeOpen = false }, onStatus = onStatus)
    }
}

@Composable
private fun PlaylistMosaic(id: String, cover: String, items: List<LibItem>, playlistIds: List<String>, modifier: Modifier) {
    val ctx = LocalContext.current
    val p = ThemeState.palette
    val byId = remember(items) { items.associateBy { it.id } }
    val covers = remember(cover, playlistIds, byId) {
        val fromCover = cover.trim().takeIf { it.isNotBlank() }?.let { listOf(it) } ?: emptyList()
        val fromSongs = playlistIds.mapNotNull { byId[it]?.id }
        playlistMosaicCovers(fromCover + fromSongs, 4)
    }
    val shape = RoundedCornerShape(8.dp)
    if (covers.isEmpty()) {
        Box(modifier.clip(shape).background(Brush.linearGradient(listOf(p.acc, p.acc2))), contentAlignment = Alignment.Center) {
            Text("♪", fontSize = 34.sp, lineHeight = 41.sp, color = p.bg.copy(alpha = 0.9f), fontWeight = FontWeight.Bold)
        }
        return
    }
    if (covers.size == 1) {
        SongArt(id, covers[0], "playlist", modifier, corner = 8.dp)
        return
    }
    Column(modifier.clip(shape)) {
        Row(Modifier.weight(1f)) {
            PlaylistMosaicCell(id, covers.getOrNull(0), Modifier.weight(1f).fillMaxSize())
            PlaylistMosaicCell(id, covers.getOrNull(1), Modifier.weight(1f).fillMaxSize())
        }
        Row(Modifier.weight(1f)) {
            PlaylistMosaicCell(id, covers.getOrNull(2), Modifier.weight(1f).fillMaxSize())
            PlaylistMosaicCell(id, covers.getOrNull(3) ?: covers.getOrNull(0), Modifier.weight(1f).fillMaxSize())
        }
    }
}

@Composable
private fun PlaylistMosaicCell(id: String, iid: String?, modifier: Modifier) {
    val p = ThemeState.palette
    if (iid.isNullOrBlank()) {
        Box(modifier.background(p.fill), contentAlignment = Alignment.Center) { IconText("♪", color = p.mute) }
    } else {
        SongArt(id, iid, "cover", modifier, corner = 0.dp)
    }
}

@Composable
private fun NewPlaylistDialog(id: String, onDismiss: () -> Unit, onCreated: (String) -> Unit) {
    var name by remember { mutableStateOf("") }
    var busy by remember { mutableStateOf(false) }
    var err by remember { mutableStateOf<String?>(null) }
    val scope = rememberCoroutineScope()
    AlertDialog(onDismissRequest = { if (!busy) onDismiss() }, title = { Text("New playlist") }, text = {
        Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
            OutlinedTextField(name, { name = it }, singleLine = true, label = { Text("Playlist name") })
            err?.let { Text(it, color = Bad, fontSize = 12.sp) }
        }
    }, confirmButton = {
        TextButton(enabled = name.isNotBlank() && !busy, onClick = {
            busy = true; err = null
            scope.launch {
                runCatching { MusicApi.create(id, name.trim()) }
                    .onSuccess { onCreated(name.trim()) }
                    .onFailure { err = friendlyError(it) }
                busy = false
            }
        }) { Text(if (busy) "Saving…" else "Create") }
    }, dismissButton = { TextButton(onClick = { if (!busy) onDismiss() }) { Text("Cancel") } })
}

@Composable
private fun MusicPlaylistDetail(serverId: String, name: String, items: List<LibItem>, nav: NavHostController,
                                onClose: () -> Unit, onPlaylistsChanged: () -> Unit, onStatus: (String) -> Unit) {
    val ctx = LocalContext.current
    val p = ThemeState.palette
    val scope = rememberCoroutineScope()
    var currentName by remember(name) { mutableStateOf(name) }
    var loading by remember { mutableStateOf(true) }
    var err by remember { mutableStateOf<String?>(null) }
    var songIds by remember { mutableStateOf<List<String>>(emptyList()) }
    var editMode by remember { mutableStateOf(false) }
    var addOpen by remember { mutableStateOf(false) }
    var renameOpen by remember { mutableStateOf(false) }
    var deleteOpen by remember { mutableStateOf(false) }
    var recOffset by remember { mutableStateOf(0) }
    var recSeed by remember { mutableStateOf("") }
    var recs by remember { mutableStateOf<List<RecommendationRowState>>(emptyList()) }
    var recLoading by remember { mutableStateOf(false) }
    var recErr by remember { mutableStateOf<String?>(null) }

    val byId = remember(items) { items.associateBy { it.id } }
    val songs = songIds.mapNotNull { byId[it] }

    fun loadPlaylist(target: String = currentName) {
        scope.launch {
            loading = true; err = null
            runCatching { MusicApi.playlist(serverId, target) }
                .onSuccess { o ->
                    val raw = o?.optJSONArray("ids") ?: o?.optJSONArray("items")
                    val ids = mutableListOf<String>()
                    if (raw != null) for (i in 0 until raw.length()) {
                        val v = raw.opt(i)
                        when (v) {
                            is String -> ids.add(v)
                            is JSONObject -> v.optString("id").takeIf { it.isNotBlank() }?.let(ids::add)
                        }
                    }
                    songIds = ids
                    err = null
                }
                .onFailure { err = friendlyError(it) }
            loading = false
        }
    }
    fun loadRecs(reset: Boolean = false) {
        if (recLoading) return
        scope.launch {
            recLoading = true; recErr = null
            val off = if (reset) 0 else recOffset
            runCatching { MusicApi.recommend(serverId, currentName, off, recSeed) }
                .onSuccess { o ->
                    val arr = o?.optJSONArray("items")
                    val list = mutableListOf<RecommendationRowState>()
                    if (arr != null) for (i in 0 until arr.length()) {
                        val r = arr.optJSONObject(i) ?: continue
                        list.add(RecommendationRowState(
                            id = r.optString("id").ifBlank { r.optString("url").ifBlank { r.optString("title") + i } },
                            title = r.optString("title").ifBlank { "Unknown song" },
                            artist = r.optString("artist").ifBlank { "Unknown artist" },
                            cover = r.optString("cover"), url = r.optString("url"),
                            album = r.optString("album"), ms = r.optLong("ms", 180_000L),
                        ))
                    }
                    recs = list
                    recOffset = o?.optInt("next_offset", off + 1) ?: (off + 1)
                    recSeed = o?.optString("seed").orEmpty()
                }
                .onFailure { recErr = friendlyError(it) }
            recLoading = false
        }
    }

    LaunchedEffect(currentName) {
        loadPlaylist(currentName)
        recOffset = 0; recSeed = ""; recs = emptyList(); loadRecs(reset = true)
    }

    val title = when {
        currentName.startsWith("__album__:") -> currentName.removePrefix("__album__:").substringAfterLast('/')
        currentName.startsWith("__artist__:") -> currentName.removePrefix("__artist__:")
        else -> currentName
    }
    val isRealPlaylist = !currentName.startsWith("__")
    val displaySongs = when {
        currentName.startsWith("__album__:") -> items.filter { it.folder == currentName.removePrefix("__album__:") }
        currentName.startsWith("__artist__:") -> items.filter { musicArtist(it) == currentName.removePrefix("__artist__:") }
        else -> songs
    }
    val totalMs = displaySongs.sumOf { (it as? LibItem)?.size ?: 0L } // no duration metadata; show count below

    Box(Modifier.fillMaxSize().background(p.bg)) {
        Column(Modifier.fillMaxSize().statusBarsPadding().padding(horizontal = 16.dp)) {
            Row(Modifier.fillMaxWidth().padding(vertical = 8.dp), verticalAlignment = Alignment.CenterVertically) {
                Text("←", fontSize = 24.sp, lineHeight = 29.sp, color = p.text, modifier = Modifier.clickable { onClose() }.padding(8.dp))
                Spacer(Modifier.width(8.dp))
                Column(Modifier.weight(1f)) {
                    Text(title, fontSize = 24.sp, lineHeight = 29.sp, fontWeight = FontWeight.Bold, color = p.text, maxLines = 1, overflow = TextOverflow.Ellipsis)
                    Text("${displaySongs.size} songs", fontSize = 12.sp, color = p.mute)
                }
                if (isRealPlaylist) {
                    Text(if (editMode) "Done" else "Edit", color = p.acc, modifier = Modifier.clickable { editMode = !editMode }.padding(8.dp))
                }
            }
            if (loading) { Text("Loading…", color = p.mute); return@Column }
            err?.let { Text(it, color = Bad, fontSize = 12.sp) }
            LazyColumn(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(4.dp), contentPadding = PaddingValues(bottom = 24.dp)) {
                item("header") {
                    Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
                        PlaylistMosaic(serverId, "", items, displaySongs.map { it.id }, Modifier.fillMaxWidth().height(180.dp).clip(RoundedCornerShape(12.dp)))
                        Row(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
                            if (isRealPlaylist) HlButton("+ Add", small = true) { addOpen = true }
                            HlButton("Shuffle", small = true) { if (displaySongs.isNotEmpty()) Playback.start(ctx, serverId, "music", displaySongs.shuffled(), 0) }
                            if (isRealPlaylist) HlButton("Edit", small = true) { editMode = !editMode }
                            Spacer(Modifier.weight(1f))
                            Box(Modifier.size(56.dp).clip(RoundedCornerShape(28.dp)).background(p.acc).clickable {
                                if (displaySongs.isNotEmpty()) Playback.start(ctx, serverId, "music", displaySongs, 0)
                            }, contentAlignment = Alignment.Center) { Text("▶", color = p.bg, fontSize = 24.sp, lineHeight = 29.sp) }
                        }
                        if (isRealPlaylist) {
                            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                HlButton("Rename", small = true) { renameOpen = true }
                                HlButton("Delete", small = true) { deleteOpen = true }
                            }
                        }
                    }
                }
                itemsSafe(displaySongs, key = { "pl-" + it.id }) { song ->
                    val idx = displaySongs.indexOf(song)
                    Row(Modifier.fillMaxWidth().padding(vertical = 4.dp), verticalAlignment = Alignment.CenterVertically) {
                        if (editMode && isRealPlaylist) {
                            Column {
                                Text("▲", color = p.mute, modifier = Modifier.clickable {
                                    if (idx > 0) {
                                        val m = songIds.toMutableList(); val a = m.removeAt(idx); m.add(idx - 1, a); songIds = m
                                        scope.launch { runCatching { MusicApi.reorder(serverId, currentName, songIds) }; onPlaylistsChanged() }
                                    }
                                }.padding(4.dp))
                                Text("▼", color = p.mute, modifier = Modifier.clickable {
                                    if (idx < songIds.lastIndex) {
                                        val m = songIds.toMutableList(); val a = m.removeAt(idx); m.add(idx + 1, a); songIds = m
                                        scope.launch { runCatching { MusicApi.reorder(serverId, currentName, songIds) }; onPlaylistsChanged() }
                                    }
                                }.padding(4.dp))
                            }
                        }
                        SongArt(serverId, song.id, song.title, Modifier.size(48.dp), corner = 6.dp)
                        Spacer(Modifier.width(10.dp))
                        Column(Modifier.weight(1f).clickable {
                            if (!editMode) Playback.start(ctx, serverId, "music", displaySongs, idx.coerceAtLeast(0))
                        }) {
                            Text(song.title, color = p.text, fontSize = 15.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
                            Text(musicArtist(song), color = p.mute, fontSize = 12.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
                        }
                        val off = OfflineMedia.entry(ctx, serverId, "music", song.id)
                        Text(if (off?.state == "done") "⬇" else "·", color = if (off?.state == "done") p.acc else p.mute, modifier = Modifier.padding(horizontal = 6.dp))
                        if (editMode && isRealPlaylist) {
                            Text("Remove", color = Bad, fontSize = 12.sp, modifier = Modifier.clickable {
                                scope.launch {
                                    runCatching { MusicApi.removeSong(serverId, currentName, song.id) }
                                        .onSuccess { songIds = songIds.filterNot { it == song.id }; onPlaylistsChanged(); loadRecs(true) }
                                        .onFailure { onStatus(friendlyError(it)) }
                                }
                            }.padding(8.dp))
                        }
                    }
                }
                if (isRealPlaylist) {
                    item("rec-head") {
                        Row(Modifier.fillMaxWidth().padding(top = 16.dp), verticalAlignment = Alignment.CenterVertically) {
                            Column(Modifier.weight(1f)) {
                                Text("Recommended songs", fontSize = 20.sp, fontWeight = FontWeight.Bold, color = p.text)
                                Text("Based on this playlist", fontSize = 12.sp, color = p.mute)
                            }
                            HlButton(if (recLoading) "…" else "Refresh", small = true, enabled = !recLoading) { recSeed = System.currentTimeMillis().toString(); loadRecs(false) }
                        }
                    }
                    if (recErr != null) item("rec-err") { Text(recErr ?: "", color = Bad, fontSize = 12.sp) }
                    itemsSafe(recs.filter { !it.added }, key = { "rec-" + it.id + it.url }) { rec ->
                        RecommendationRow(serverId, currentName, rec, onChange = { updated ->
                            recs = recs.map { if (it.id == rec.id && it.url == rec.url) updated else it }
                            if (updated.added) { loadPlaylist(currentName); onPlaylistsChanged() }
                        }, onStatus = onStatus)
                    }
                    if (!recLoading && recs.isEmpty() && recErr == null) item("rec-empty") {
                        Hint("No recommendations right now. Add more songs to this playlist, or try Refresh.")
                    }
                }
            }
        }

        if (addOpen) AddSongsToPlaylistDialog(serverId, currentName, items, songIds, onDismiss = { addOpen = false }, onAdded = {
            addOpen = false; loadPlaylist(currentName); onPlaylistsChanged(); loadRecs(true)
        }, onStatus = onStatus)
        if (renameOpen) RenamePlaylistDialog(serverId, currentName, onDismiss = { renameOpen = false }, onRenamed = { n ->
            renameOpen = false; currentName = n; onPlaylistsChanged(); loadPlaylist(n)
        })
        if (deleteOpen) AlertDialog(onDismissRequest = { deleteOpen = false }, title = { Text("Delete playlist?") },
            text = { Text("Delete \"$currentName\"? This does not delete your songs.") },
            confirmButton = { TextButton(onClick = {
                scope.launch {
                    runCatching { MusicApi.delete(serverId, currentName) }
                        .onSuccess { onPlaylistsChanged(); onClose() }
                        .onFailure { onStatus(friendlyError(it)) }
                }
            }) { Text("Delete", color = Bad) } },
            dismissButton = { TextButton(onClick = { deleteOpen = false }) { Text("Cancel") } })
    }
}

@Composable
private fun RecommendationRow(serverId: String, playlist: String, rec: RecommendationRowState,
                              onChange: (RecommendationRowState) -> Unit, onStatus: (String) -> Unit) {
    val p = ThemeState.palette
    val scope = rememberCoroutineScope()
    Row(Modifier.fillMaxWidth().padding(vertical = 6.dp), verticalAlignment = Alignment.CenterVertically) {
        if (rec.cover.isNotBlank()) RemoteCover(rec.cover, rec.title, Modifier.size(48.dp))
        else Box(Modifier.size(48.dp).clip(RoundedCornerShape(6.dp)).background(p.fill), contentAlignment = Alignment.Center) { IconText("♪", color = p.mute) }
        Spacer(Modifier.width(10.dp))
        Column(Modifier.weight(1f)) {
            Text(rec.title, color = p.text, fontSize = 14.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
            Text(rec.artist, color = p.mute, fontSize = 12.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
            if (rec.failed) Text(rec.message.ifBlank { "Could not add this song" }, color = Bad, fontSize = 11.sp)
        }
        TextButton(enabled = !rec.busy, onClick = {
            onChange(rec.asBusy())
            scope.launch {
                runCatching {
                    val saved = MusicApi.downloadSong(serverId,
                        songDownloadBody(rec.title, rec.artist, rec.album, rec.cover, rec.ms))
                    val songId = savedSongId(saved)
                    if (songId.isNotBlank()) {
                        MusicApi.addSong(serverId, playlist, songId)
                        onChange(rec.asAdded())
                        onStatus("Saved to your music")
                    } else {
                        onChange(rec.asFailed("Could not save this song"))
                    }
                }.onFailure { onChange(rec.asFailed(friendlyError(it))) }
            }
        }) { Text(if (rec.busy) "…" else "＋", color = p.acc, fontSize = 20.sp) }
    }
}

@Composable
private fun AddSongsToPlaylistDialog(serverId: String, playlist: String, items: List<LibItem>, existing: List<String>,
                                     onDismiss: () -> Unit, onAdded: () -> Unit, onStatus: (String) -> Unit) {
    var q by remember { mutableStateOf("") }
    val scope = rememberCoroutineScope()
    val choices = remember(q, items, existing) {
        items.filter { it.id !in existing && (q.isBlank() || Fuzzy.matches(q, it.title + " " + it.folder)) }.take(100)
    }
    AlertDialog(onDismissRequest = onDismiss, title = { Text("Add songs") }, text = {
        Column {
            SearchField(q, { q = it }, singleLine = true, label = { Text("Search songs") })
            Spacer(Modifier.height(8.dp))
            Column(Modifier.verticalScroll(rememberScrollState())) {
                choices.forEach { song ->
                    TextButton(onClick = {
                        scope.launch {
                            runCatching { MusicApi.addSong(serverId, playlist, song.id) }
                                .onSuccess { onAdded() }
                                .onFailure { onStatus(friendlyError(it)) }
                        }
                    }) { Text("${song.title} · ${musicArtist(song)}", maxLines = 1, overflow = TextOverflow.Ellipsis) }
                }
                if (choices.isEmpty()) Text("No songs to add.", color = ThemeState.palette.mute)
            }
        }
    }, confirmButton = { TextButton(onClick = onDismiss) { Text("Done") } })
}

@Composable
private fun RenamePlaylistDialog(serverId: String, old: String, onDismiss: () -> Unit, onRenamed: (String) -> Unit) {
    var name by remember(old) { mutableStateOf(old) }
    var busy by remember { mutableStateOf(false) }
    var err by remember { mutableStateOf<String?>(null) }
    val scope = rememberCoroutineScope()
    AlertDialog(onDismissRequest = { if (!busy) onDismiss() }, title = { Text("Rename playlist") }, text = {
        Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
            OutlinedTextField(name, { name = it }, singleLine = true, label = { Text("Name") })
            err?.let { Text(it, color = Bad, fontSize = 12.sp) }
        }
    }, confirmButton = {
        TextButton(enabled = name.isNotBlank() && !busy, onClick = {
            busy = true; err = null
            scope.launch {
                runCatching { MusicApi.rename(serverId, old, name.trim()) }
                    .onSuccess { onRenamed(name.trim()) }
                    .onFailure { err = friendlyError(it); busy = false }
            }
        }) { Text("Save") }
    }, dismissButton = { TextButton(onClick = { if (!busy) onDismiss() }) { Text("Cancel") } })
}

@Composable
private fun MusicRecognizeSheet(id: String, nav: NavHostController, onClose: () -> Unit, onStatus: (String) -> Unit) {
    val ctx = LocalContext.current
    val p = ThemeState.palette
    val scope = rememberCoroutineScope()
    var state by remember { mutableStateOf<RecognizeUiState>(RecognizeUiState.Idle) }
    var busy by remember { mutableStateOf(false) }
    var permErr by remember { mutableStateOf<String?>(null) }
    val recorder = remember { arrayOfNulls<MediaRecorder>(1) }
    val file = remember { arrayOfNulls<java.io.File>(1) }

    fun stopAndRecognize() {
        val rec = recorder[0] ?: return
        runCatching { rec.stop() }; runCatching { rec.release() }; recorder[0] = null
        val f = file[0] ?: return
        busy = true
        state = RecognizeUiState.Idle
        scope.launch {
            runCatching {
                val bytes = f.readBytes()
                val o = MusicApi.recognize(id, bytes, "audio/mp4")
                recognizeUiStateFromJson(o)
            }.onSuccess { state = it }
                .onFailure { state = RecognizeUiState.Error(friendlyError(it)) }
            busy = false
            runCatching { f.delete() }
        }
    }

    fun startRecording() {
        permErr = null
        val out = java.io.File(ctx.cacheDir, "recognize-${System.currentTimeMillis()}.m4a")
        file[0] = out
        runCatching {
            val rec = if (Build.VERSION.SDK_INT >= 31) MediaRecorder(ctx) else @Suppress("DEPRECATION") MediaRecorder()
            rec.setAudioSource(MediaRecorder.AudioSource.MIC)
            rec.setOutputFormat(MediaRecorder.OutputFormat.MPEG_4)
            rec.setAudioEncoder(MediaRecorder.AudioEncoder.AAC)
            rec.setAudioEncodingBitRate(128000)
            rec.setAudioSamplingRate(44100)
            rec.setOutputFile(out.absolutePath)
            rec.prepare()
            rec.start()
            recorder[0] = rec
            state = RecognizeUiState.Listening
        }.onFailure {
            state = RecognizeUiState.Error("Could not start the microphone. Check microphone permission.")
        }
    }

    val askPerm = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
        if (granted) startRecording() else permErr = "Microphone permission is needed to recognize songs."
    }

    LaunchedEffect(state) {
        if (state is RecognizeUiState.Listening) {
            kotlinx.coroutines.delay(10_000)
            if (recorder[0] != null) stopAndRecognize()
        }
    }
    DisposableEffect(Unit) { onDispose { runCatching { recorder[0]?.release() }; recorder[0] = null } }

    Box(Modifier.fillMaxSize().background(p.bg.copy(alpha = 0.98f)).statusBarsPadding().padding(20.dp)) {
        Column(Modifier.fillMaxSize(), verticalArrangement = Arrangement.spacedBy(16.dp)) {
            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                Text("Recognize a song", fontSize = 24.sp, lineHeight = 29.sp, fontWeight = FontWeight.Bold, color = p.text, modifier = Modifier.weight(1f))
                Text("Close", color = p.acc, modifier = Modifier.clickable {
                    runCatching { recorder[0]?.stop() }; runCatching { recorder[0]?.release() }; recorder[0] = null; onClose()
                }.padding(8.dp))
            }
            permErr?.let { Text(it, color = Bad) }
            when (val s = state) {
                RecognizeUiState.Idle -> {
                    Hint("Tap Listen and hold your phone near the music for about 10 seconds.")
                    HlButton(if (busy) "Finding…" else "Listen", enabled = !busy) {
                        val granted = ContextCompat.checkSelfPermission(ctx, Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED
                        if (granted) startRecording() else askPerm.launch(Manifest.permission.RECORD_AUDIO)
                    }
                }
                RecognizeUiState.Listening -> {
                    Text("Listening…", fontSize = 20.sp, color = p.text, fontWeight = FontWeight.SemiBold)
                    Text("Hold your phone near the music.", color = p.mute)
                    HlButton("Stop and find") { stopAndRecognize() }
                }
                is RecognizeUiState.Found -> {
                    Panel(Modifier.fillMaxWidth()) {
                        if (s.cover.isNotBlank()) RemoteCover(s.cover, s.title, Modifier.fillMaxWidth().height(180.dp))
                        else Box(Modifier.fillMaxWidth().height(180.dp).clip(RoundedCornerShape(12.dp)).background(p.fill), contentAlignment = Alignment.Center) { IconText("♪", color = p.mute, fontSize = 40.sp, lineHeight = 49.sp) }
                        Spacer(Modifier.height(12.dp))
                        Text(s.title, fontSize = 22.sp, lineHeight = 27.sp, fontWeight = FontWeight.Bold, color = p.text)
                        Text(s.artist, fontSize = 15.sp, color = p.mute)
                        if (s.album.isNotBlank()) Text(s.album, fontSize = 13.sp, color = p.mute)
                        Spacer(Modifier.height(12.dp))
                        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            HlButton(if (busy) "Saving…" else "Download", enabled = !busy) {
                                busy = true
                                scope.launch {
                                    runCatching {
                                        val saved = MusicApi.downloadSong(id,
                                            songDownloadBody(s.title, s.artist, s.album, s.cover))
                                        if (savedSongId(saved).isBlank()) throw IllegalStateException("Download failed")
                                        onStatus("Saved to your music")
                                        onClose()
                                    }.onFailure { state = RecognizeUiState.Error(friendlyError(it)) }
                                    busy = false
                                }
                            }
                            HlButton("Cancel", fill = false) { state = RecognizeUiState.Idle }
                        }
                    }
                }
                is RecognizeUiState.NotFound -> {
                    Text(s.message, color = p.text, fontSize = 16.sp)
                    HlButton("Try again") { state = RecognizeUiState.Idle }
                }
                is RecognizeUiState.Error -> {
                    Text(s.message, color = Bad, fontSize = 14.sp)
                    HlButton("Try again") { state = RecognizeUiState.Idle }
                }
            }
        }
    }
}

@Composable
private fun MusicShelf(title: String, content: androidx.compose.foundation.lazy.LazyListScope.() -> Unit) {
    Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
        Text(title, fontSize = 18.sp, fontWeight = FontWeight.Bold, color = ThemeState.palette.text)
        LazyRow(horizontalArrangement = Arrangement.spacedBy(12.dp), content = content)
    }
}

/** Tiny cache for remote Deezer/songrec cover art, so scrolling recommendations does not refetch. */
private val remoteCoverCache = object : android.util.LruCache<String, android.graphics.Bitmap>(48) {}

@Composable
private fun RemoteCover(url: String, name: String, modifier: Modifier) {
    val bitmap by produceState<android.graphics.Bitmap?>(null, url) {
        value = remoteCoverCache.get(url) ?: kotlinx.coroutines.withContext(Dispatchers.IO) {
            runCatching { java.net.URL(url).openStream().use { android.graphics.BitmapFactory.decodeStream(it) } }.getOrNull()
        }?.also { if (it.width > 0) remoteCoverCache.put(url, it) }
    }
    Box(modifier.clip(RoundedCornerShape(8.dp)).background(ThemeState.palette.fill), contentAlignment = Alignment.Center) {
        bitmap?.let { androidx.compose.foundation.Image(it.asImageBitmap(), name, Modifier.fillMaxSize(), contentScale = androidx.compose.ui.layout.ContentScale.Crop) }
            ?: IconText("♪", color = ThemeState.palette.mute)
    }
}

/** An album / song cover: the real art from the server (embedded in the file or the folder's cover.jpg) when there
 *  is one, else a theme-coloured gradient picked from the name, with its initials. */
@Composable
private fun AlbumArt(name: String, modifier: Modifier, server: String = "", iid: String = "") {
    val p = ThemeState.palette
    val ctx = LocalContext.current
    val art by produceState<android.graphics.Bitmap?>(null, server, iid) {
        value = if (server.isNotBlank() && iid.isNotBlank()) runCatching { CoverCache.get(ctx, server, iid, "music") }.getOrNull() else null
    }
    art?.let { b ->
        androidx.compose.foundation.Image(b.asImageBitmap(), name, modifier.clip(RoundedCornerShape(8.dp)),
            contentScale = androidx.compose.ui.layout.ContentScale.Crop)
        return
    }
    val h = name.hashCode()
    val pairs = listOf(p.acc to p.acc2, p.acc2 to p.acc, p.acc to p.surf2, p.acc2 to p.surf2)
    val (c1, c2) = pairs[Math.floorMod(h, pairs.size)]
    val initials = name.substringAfterLast('/').split(' ', '-', '_').filter { it.isNotBlank() }.take(2)
        .joinToString("") { it.take(1).uppercase() }.ifBlank { "♪" }
    Box(modifier.clip(RoundedCornerShape(8.dp)).background(Brush.linearGradient(listOf(c1, c2))), contentAlignment = Alignment.Center) {
        Text(initials, fontSize = 22.sp, lineHeight = 27.sp, fontWeight = FontWeight.Bold, color = p.bg.copy(alpha = 0.85f))
    }
}
