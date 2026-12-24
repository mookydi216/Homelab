@file:OptIn(ExperimentalMaterial3Api::class)

package dev.homelab.phone

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.net.Uri
import android.util.LruCache
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Checkbox
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.TextButton
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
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
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.navigation.NavHostController
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.delay
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Semaphore
import kotlinx.coroutines.sync.withPermit
import kotlinx.coroutines.withContext
import okhttp3.Request
import org.json.JSONObject

/*
 * Movie downloads through Radarr (2.67, the server's /v1/arr/radarr routes, manager devices). Library > Movie downloads: what is downloading
 * now, what came in lately, what is still wanted; Search finds a film in the online catalogue (TMDb) and "Add & download"
 * hands it to Radarr, which looks for it through Prowlarr's search sources and imports it into ~/Movies -> Jellyfin.
 */

private val P get() = ThemeState.palette

// ---------------------------------------------------------------------------- parsing (unit-tested, no Android)

/** Which *arr app the download screens show (2.71): radarr = movies, sonarr = TV shows, lidarr = music. */
object ArrApp {
    @Volatile var app: String = "radarr"
    /** lidarr's ids are MusicBrainz UUIDs: the screens key items by a number, so the name is kept to add by name. */
    val names = java.util.concurrent.ConcurrentHashMap<Int, String>()
    val name get() = when (app) { "sonarr" -> "Sonarr"; "lidarr" -> "Lidarr"; "lazylibrarian" -> "LazyLibrarian"; else -> "Radarr" }
    val thing get() = when (app) { "sonarr" -> "TV show"; "lidarr" -> "Artist"; "lazylibrarian" -> "book"; else -> "film" }
    val title get() = when (app) { "sonarr" -> "TV downloads"; "lidarr" -> "Music downloads"; "lazylibrarian" -> "Book downloads"; else -> "Movie downloads" }
}

/** One film as the server's arr.py `slim()` sends it. [id] null = a catalogue hit not in the library yet. */
data class ArrMovie(
    val id: Int?, val tmdbId: Int?, val title: String, val year: Int?, val overview: String, val poster: String,
    val hasFile: Boolean, val inLibrary: Boolean, val monitored: Boolean, val status: String, val size: Long, val added: String,
)

/** One row of Radarr's download queue. [progress] 0..1. */
data class ArrQueueItem(
    val id: Int?, val title: String, val release: String, val status: String, val state: String, val progress: Float,
    val size: Long, val timeleft: String, val eta: String, val client: String, val messages: List<String>,
)

/** /v1/arr in the few facts the Radarr page shows. */
data class ArrStatus(
    val connected: Boolean, val ok: Boolean, val version: String, val error: String, val queue: Int, val issues: List<String>,
    val prowlarrConnected: Boolean, val prowlarrOk: Boolean, val indexersEnabled: Int?,
) {
    /** Prowlarr runs but has no working search source (or Radarr itself says it has no indexers). */
    val noIndexers: Boolean
        get() = (prowlarrConnected && prowlarrOk && indexersEnabled == 0) || issues.any { it.contains("indexer", true) }

    fun headline(): String = when {
        !connected -> "${ArrApp.name} is not connected yet (Server > Integrations)"
        !ok -> "${ArrApp.name} isn't answering" + (if (error.isNotBlank()) ": $error" else "")
        else -> "${ArrApp.name}${if (version.isNotBlank()) " $version" else ""} running" + (if (queue > 0) " · $queue in the queue" else "")
    }
}

object ArrParse {
    private fun str(o: JSONObject, k: String) = if (!o.has(k) || o.isNull(k)) "" else o.optString(k)
    private fun int(o: JSONObject, k: String): Int? = if (!o.has(k) || o.isNull(k)) null else o.optInt(k)

    fun movie(o: JSONObject) = ArrMovie(
        id = int(o, "id"), tmdbId = int(o, "tmdbId") ?: int(o, "tvdbId")
            ?: str(o, "foreignArtistId").takeIf { it.isNotBlank() }?.let { f -> (f.hashCode() and 0x7fffffff).also { ArrApp.names[it] = str(o, "title").ifBlank { str(o, "artistName") } } },
        title = str(o, "title").ifBlank { str(o, "artistName") }, year = int(o, "year")?.takeIf { it > 0 },
        overview = str(o, "overview"), poster = str(o, "poster"), hasFile = o.optBoolean("has_file"),
        inLibrary = if (o.has("in_library")) o.optBoolean("in_library") else int(o, "id") != null,
        monitored = o.optBoolean("monitored"), status = str(o, "status"), size = o.optLong("size"), added = str(o, "added"),
    )

    fun movies(o: JSONObject?): List<ArrMovie> = o?.optJSONArray("items").objects().map(::movie)

    fun queueItem(o: JSONObject) = ArrQueueItem(
        id = int(o, "id"), title = str(o, "title").ifBlank { str(o, "release") }, release = str(o, "release"),
        status = str(o, "status"), state = str(o, "state"),
        progress = (o.optDouble("progress", 0.0).takeIf { !it.isNaN() } ?: 0.0).toFloat().div(100f).coerceIn(0f, 1f),
        size = o.optLong("size"), timeleft = str(o, "timeleft"), eta = str(o, "eta"), client = str(o, "client"),
        messages = o.optJSONArray("messages").let { a -> if (a == null) emptyList() else (0 until a.length()).map { a.optString(it) }.filter { it.isNotBlank() } },
    )

    fun queue(o: JSONObject?): List<ArrQueueItem> = o?.optJSONArray("queue").objects().map(::queueItem)

    fun status(o: JSONObject?): ArrStatus {
        val apps = o?.optJSONObject("apps") ?: JSONObject()
        val r = apps.optJSONObject(ArrApp.app) ?: JSONObject()
        val p = apps.optJSONObject("prowlarr") ?: JSONObject()
        return ArrStatus(
            connected = r.optBoolean("connected"), ok = r.optBoolean("ok"), version = str(r, "version"), error = str(r, "error"),
            queue = r.optInt("queue"),
            issues = r.optJSONArray("issues").objects().map { str(it, "message") }.filter { it.isNotBlank() },
            prowlarrConnected = p.optBoolean("connected"), prowlarrOk = p.optBoolean("ok"), indexersEnabled = int(p, "indexers_enabled"),
        )
    }

    private val TIME_SPAN = Regex("^(?:(\\d+)\\.)?(\\d+):(\\d+):(\\d+)")

    /** Radarr's .NET TimeSpan ("00:12:34", "1.02:03:04") as "12m left". */
    fun timeLeft(t: String): String {
        val m = TIME_SPAN.find(t.trim()) ?: return ""
        val (d, h, mi, s) = m.destructured
        val days = d.toLongOrNull() ?: 0L
        val hours = h.toLong(); val mins = mi.toLong(); val secs = s.toLong()
        return when {
            days > 0 -> "${days}d ${hours}h left"
            hours > 0 -> "${hours}h ${mins}m left"
            mins > 0 -> "${mins}m left"
            secs > 0 -> "${secs}s left"
            else -> ""
        }
    }

    fun queueLabel(q: ArrQueueItem): String {
        val st = q.status.lowercase(); val tr = q.state.lowercase()
        return when {
            tr.contains("import") -> "Importing"
            st == "failed" || tr.startsWith("failed") -> "Failed"
            st == "warning" -> "Warning"
            st == "completed" -> "Done"
            st == "paused" -> "Paused"
            st == "queued" || st == "delay" || st == "downloadclientunavailable" -> "Waiting"
            else -> "Downloading"
        }
    }

    /** A loadable poster address at about [w] px wide (TMDb's "original" is several MB); null when it isn't a web address. */
    fun posterUrl(url: String, w: Int = 342): String? {
        if (!url.startsWith("http://") && !url.startsWith("https://")) return null
        return Regex("/t/p/(original|w\\d+)/").replace(url, "/t/p/w${if (w <= 185) 185 else if (w <= 342) 342 else 500}/")
    }

    /** Prowlarr's web page on the server: same host as the server's Wi-Fi address. */
    fun prowlarrUrl(lanUrl: String): String {
        val host = runCatching { java.net.URI(lanUrl).host }.getOrNull()?.takeIf { it.isNotBlank() } ?: "<server>"
        return "http://$host:9696"
    }
}

// ---------------------------------------------------------------------------- posters (TMDb, fetched straight from the web)

private object ArrPosters {
    // 2026-11-23 (owner: "make loading the preview images faster"): 8 at a time instead of 4, a copy kept on the
    // phone (instant on the next visit, even after the app restarts), small thumbnails where the site has them,
    // and bitmaps decoded at the size they are shown so far more fit in memory.
    val cache = object : LruCache<String, Bitmap>(32 * 1024 * 1024) { override fun sizeOf(key: String, value: Bitmap) = value.byteCount }
    val gate = Semaphore(8)
    private val dir by lazy { java.io.File(Repo.app.cacheDir, "posters").apply { mkdirs() } }
    private fun fileFor(url: String) = java.io.File(dir, Integer.toHexString(url.hashCode()) + "-" + url.length + ".img")

    /** The smaller copy a poster site offers (TVmaze, TVDB), or null. TMDB sizes are already picked in posterUrl. */
    private fun thumb(url: String): String? = when {
        "static.tvmaze.com" in url && "/original_untouched/" in url -> url.replace("/original_untouched/", "/medium_portrait/")
        "artworks.thetvdb.com" in url && !url.substringAfterLast('/').contains("_t.") ->
            url.substringBeforeLast('.') + "_t." + url.substringAfterLast('.')
        "covers.openlibrary.org" in url && url.endsWith("-L.jpg") -> url.replace("-L.jpg", "-M.jpg")
        else -> null
    }

    private fun fetch(url: String): ByteArray? =
        // MangaDex redirects browser-looking requests to a placeholder (anti-hotlinking): plain app name for it.
        FallbackDns.client.newCall(Request.Builder().url(url).header("User-Agent", if ("mangadex.org" in url) "HomelabPhone/1.0" else "Mozilla/5.0 (Linux; Android) HomelabPhone")
            .apply { mangaReferer(url)?.let { header("Referer", it) } }.build())
            .execute().use { r -> if (r.isSuccessful) r.body?.bytes() else null }

    /** 2026-12-06 (owner: manga search previews were blank): the manga sites' cover hosts refuse a picture without
     *  their own page as Referer (MangaHere/MangaTown 403, MangaPill's CDN too). */
    private fun mangaReferer(url: String): String? {
        val h = runCatching { java.net.URI(url).host.orEmpty().lowercase() }.getOrDefault("")
        return when {
            h.endsWith("mangahere.com") || h.endsWith("mangahere.org") || h.endsWith("mangahere.cc") -> "https://www.mangahere.cc/"
            h.endsWith("mangatown.com") -> "https://www.mangatown.com/"
            h.endsWith("readdetectiveconan.com") || h.endsWith("mangapill.com") -> "https://mangapill.com/"
            h.endsWith("mangakatana.com") -> "https://mangakatana.com/"
            h.endsWith("compsci88.com") || h.endsWith("lowee.us") || h.endsWith("weebcentral.com") -> "https://weebcentral.com/"
            h.endsWith("asurascans.com") || h.endsWith("asuracomic.net") -> "https://asurascans.com/"
            else -> null
        }
    }

    private fun decode(bytes: ByteArray, maxW: Int = 360): Bitmap? {
        val o = BitmapFactory.Options().apply { inJustDecodeBounds = true }
        BitmapFactory.decodeByteArray(bytes, 0, bytes.size, o)
        var sample = 1
        while (o.outWidth / (sample * 2) >= maxW) sample *= 2
        return BitmapFactory.decodeByteArray(bytes, 0, bytes.size, BitmapFactory.Options().apply { inSampleSize = sample })
    }

    private val ART_HOSTS = listOf("thetvdb.com", "image.tmdb.org", "static.tvmaze.com", "fanart.tv", "covers.openlibrary.org")
    @Volatile private var serverDownUntil = 0L

    private suspend fun fromServer(url: String): ByteArray? {
        val host = runCatching { java.net.URI(url).host.orEmpty().lowercase() }.getOrDefault("")
        if (ART_HOSTS.none { host == it || host.endsWith(".$it") } || System.currentTimeMillis() < serverDownUntil) return null
        val s = Repo.servers.value.firstOrNull { !PhoneOnly.isPhone(it.id) } ?: return null
        return try {
            Repo.artBytes(s.id, url)
        } catch (e: Api.HttpError) {
            null                                                        // the server has not got this one
        } catch (e: Exception) {
            currentCoroutineContext().ensureActive()                    // the poster scrolled away: that says nothing about the server
            serverDownUntil = System.currentTimeMillis() + 60_000; null // unreachable: straight to the web for a minute
        }
    }

    suspend fun get(url: String): Bitmap? {
        cache.get(url)?.let { return it }
        // from the phone's own copy first - no waiting for a free download slot
        withContext(Dispatchers.IO) { fileFor(url).takeIf { it.isFile && it.length() > 0 }?.readBytes() }?.let { b ->
            withContext(Dispatchers.Default) { decode(b) }?.let { cache.put(url, it); return it }
        }
        return gate.withPermit {
            cache.get(url) ?: runCatching {
                val bytes = withContext(Dispatchers.IO) {
                    // 2026-12-09 (idea 12): the server first - Sonarr/Radarr's saved artwork or its own cache, so the
                    // phone does not spend mobile data on posters; the web only when the server does not have it
                    val fromServer = fromServer(url)
                    val small = if (fromServer != null) null else thumb(url)?.let { t -> runCatching { fetch(t) }.getOrNull() }
                    (fromServer ?: small ?: fetch(url))?.also { b -> runCatching { fileFor(url).writeBytes(b) } }
                } ?: return@runCatching null
                withContext(Dispatchers.Default) { decode(bytes) }
            }.getOrNull()?.also { cache.put(url, it) }
        }
    }
}

/** A web poster on a card (also used by the Popular now row); the same cache and fallback as Radarr's posters. */
@Composable
internal fun ArrWebPoster(url: String, title: String, modifier: Modifier, w: Int = 342) {
    val small = remember(url, w) { ArrParse.posterUrl(url, w) }
    var bmp by remember(small) { mutableStateOf(small?.let { ArrPosters.cache.get(it) }) }
    if (small != null && bmp == null) LaunchedEffect(small) { bmp = ArrPosters.get(small) }
    Box(modifier.clip(panelShape()).background(P.fill), contentAlignment = Alignment.Center) {
        bmp?.let { Image(it.asImageBitmap(), title, Modifier.fillMaxSize(), contentScale = ContentScale.Crop) }
            ?: Text(title, fontSize = 11.sp, color = P.mute, maxLines = 3, modifier = Modifier.padding(6.dp))
    }
}

@Composable
private fun ArrPoster(m: ArrMovie, modifier: Modifier, w: Int = 342) = ArrWebPoster(m.poster, m.title, modifier, w)

private fun yearOf(m: ArrMovie) = m.year?.toString().orEmpty()

@Composable
private fun MovieBadge(m: ArrMovie) {
    when {
        m.hasFile -> Tag("Downloaded", Good)
        m.inLibrary -> Tag("In library", P.acc)
    }
}

// ---------------------------------------------------------------------------- Radarr home

/** Library > Movie downloads: status, the download queue, recently added and still-wanted films. */
@Composable
fun RadarrScreen(id: String, nav: NavHostController, app: String = "radarr") {
    ArrApp.app = app
    val r = rememberRunner()
    val scope = rememberCoroutineScope()
    var status by remember(id) { mutableStateOf<ArrStatus?>(null) }
    var queue by remember(id) { mutableStateOf<List<ArrQueueItem>?>(null) }
    var movies by remember(id) { mutableStateOf<List<ArrMovie>?>(null) }
    var missing by remember(id) { mutableStateOf(false) }
    var refreshing by remember { mutableStateOf(false) }
    var tick by remember { mutableIntStateOf(0) }
    var open by remember { mutableStateOf<ArrMovie?>(null) }
    var queueError by remember { mutableStateOf<String?>(null) }
    val lan = remember(id) { Repo.server(id)?.lanUrl.orEmpty() }

    suspend fun loadAll() {
        val got = attempt { Features.probe(id, "arr") { Repo.arr(id) } }
        got.onFailure { r.error = friendlyError(it) }
        val ov = got.getOrNull()
        if (got.isSuccess && ov == null) { missing = true; return }
        val st = ArrParse.status(ov)
        status = st
        if (!st.connected || !st.ok) { queue = emptyList(); movies = emptyList(); return }
        attempt { queue = ArrParse.queue(Repo.arrQueue(id)); queueError = null }.onFailure { queueError = friendlyError(it) }
        attempt { movies = ArrParse.movies(Repo.arrRecent(id, 100)); r.error = null }.onFailure { r.error = friendlyError(it) }
    }

    LaunchedEffect(id, tick) { loadAll() }
    // the queue every 10 s while this page is on screen (paused when the app goes to the background)
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    val life by lifecycle.currentStateFlow.collectAsState()
    val resumed = life.isAtLeast(Lifecycle.State.RESUMED)
    LaunchedEffect(id, resumed, status?.ok) {
        if (!resumed || status?.ok != true) return@LaunchedEffect
        while (true) {
            delay(10_000)
            val before = queue?.size ?: 0
            attempt { queue = ArrParse.queue(Repo.arrQueue(id)); queueError = null }.onFailure { queueError = friendlyError(it) }
            if ((queue?.size ?: 0) < before) attempt { movies = ArrParse.movies(Repo.arrRecent(id, 100)) }   // one finished: it's in now
        }
    }

    open?.let { m -> ArrDetail(id, m, nav, onClose = { open = null }, onChanged = { open = null; tick++ }) }

    Column(Modifier.fillMaxSize()) {
        HlBackHeader(ArrApp.title, { nav.popBackStack() }, kicker = "Library // ${ArrApp.name}") {
            TextButton(onClick = { nav.navigate("arrsearch/" + Uri.encode(id) + "/" + ArrApp.app) }) { Text("Search") }
        }
        if (missing) {
            Column(Modifier.padding(16.dp)) {
                Panel { PanelHead("Needs a server update", null); Text("This server doesn't have ${ArrApp.name} downloads yet (${ArrApp.name} behind the Homelab server).", fontSize = 13.sp) }
            }
            return@Column
        }
        val ptr = androidx.compose.material3.pulltorefresh.rememberPullToRefreshState()   // 2026-12-08: the moon
        PullToRefreshBox(refreshing, state = ptr, indicator = { OrbitPullIndicator(ptr, refreshing) }, onRefresh = {
            refreshing = true
            scope.launch { runCatching { loadAll() }; refreshing = false }
        }) {
            LazyColumn(Modifier.fillMaxSize(), contentPadding = PaddingValues(14.dp, 4.dp, 14.dp, 16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                item {
                    val st = status
                    Panel {
                        PanelHead(ArrApp.name, when { st == null -> "…"; !st.connected -> "Not set up"; !st.ok -> "Down"; else -> "Running" },
                            when { st == null -> P.mute; st.ok -> Good; else -> Bad })
                        Lbl(st?.headline() ?: "Loading…", mono = true)
                        Spacer(Modifier.height(8.dp))
                        HlButton("Find a ${ArrApp.thing.lowercase()} to download", Modifier.fillMaxWidth(), fill = true, enabled = st?.ok == true) {
                            nav.navigate("arrsearch/" + Uri.encode(id) + "/" + ArrApp.app)
                        }
                    }
                }
                status?.takeIf { it.ok && it.noIndexers }?.let {
                    item {
                        AlertStrip("◆ No search sources yet", "${ArrApp.name} can't find downloads until Prowlarr has one. " +
                            "Add a search source in Prowlarr (${ArrParse.prowlarrUrl(lan)} → Indexers); it reaches ${ArrApp.name} by itself.", Warn)
                    }
                }
                status?.issues?.filterNot { it.contains("indexer", true) }?.take(3)?.forEach { msg -> item { AlertStrip("⚠ Radarr", msg, Warn) } }
                r.error?.let { e -> item { Text(e, color = Bad, fontSize = 12.sp) } }

                if (status?.ok == true) {
                    item { GroupLbl("Downloading now") }
                    queueError?.let { e -> item { Text(e, color = Bad, fontSize = 12.sp) } }
                    val q = queue
                    when {
                        q == null -> item { Skeleton() }
                        q.isEmpty() -> item { EmptyArt(EmptyKind.FILM, "Nothing downloading", "Search for a ${ArrApp.thing} and it shows up here.") }
                        else -> itemsSafe(q, key = { "q" + (it.id ?: it.release.hashCode()) }) { d ->
                            val label = ArrParse.queueLabel(d)
                            Panel {
                                PanelHead(d.title, label, when (label) { "Failed" -> Bad; "Warning" -> Warn; "Paused", "Waiting" -> P.mute; "Done", "Importing" -> Good; else -> P.acc }, small = true)
                                HlProgress(d.progress)
                                Spacer(Modifier.height(4.dp))
                                Lbl(listOf("${(d.progress * 100).toInt()}%", if (d.size > 0) bytesLabel(d.size) else "", ArrParse.timeLeft(d.timeleft), d.client)
                                    .filter { it.isNotBlank() }.joinToString(" · "), mono = true)
                                d.messages.forEach { Text(it, color = Warn, fontSize = 11.5.sp, maxLines = 2, overflow = TextOverflow.Ellipsis) }
                            }
                        }
                    }
                    val all = movies.orEmpty()
                    val got = all.filter { it.hasFile }.take(20)
                    val wanted = all.filter { it.inLibrary && !it.hasFile }
                    item { GroupLbl("Recently added") }
                    item {
                        if (movies == null) Skeleton()
                        else if (got.isEmpty()) EmptyArt(EmptyKind.FILM, "Nothing downloaded yet")
                        else LazyRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            itemsSafe(got, key = { "r" + (it.id ?: it.tmdbId) }) { m ->
                                Column(Modifier.width(108.dp).clickable { open = m }) {
                                    ArrPoster(m, Modifier.fillMaxWidth().aspectRatio(2f / 3f))
                                    Text(m.title, fontSize = 12.sp, maxLines = 2, overflow = TextOverflow.Ellipsis)
                                    Lbl(yearOf(m))
                                }
                            }
                        }
                    }
                    if (wanted.isNotEmpty()) {
                        item { GroupLbl("Wanted / missing (${wanted.size})") }
                        itemsSafe(wanted, key = { "w" + (it.id ?: it.tmdbId) }) { m ->
                            Panel(onClick = { open = m }) {
                                Row(horizontalArrangement = Arrangement.spacedBy(10.dp), verticalAlignment = Alignment.CenterVertically) {
                                    ArrPoster(m, Modifier.width(44.dp).aspectRatio(2f / 3f), 185)
                                    Column(Modifier.weight(1f)) {
                                        Text(m.title, fontSize = 13.sp, maxLines = 2, overflow = TextOverflow.Ellipsis)
                                        Lbl(listOf(yearOf(m), if (m.monitored) "waiting for a download" else "not monitored").filter { it.isNotBlank() }.joinToString(" · "))
                                    }
                                    HlButton("Search again", small = true, enabled = !r.busy && m.id != null) {
                                        r.run { Repo.arrItemSearch(id, m.id!!); r.error = null }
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

/** A film's small sheet: poster, year, status, overview; Search again, Remove, Play (when Jellyfin has it). */
@Composable
private fun ArrDetail(id: String, m: ArrMovie, nav: NavHostController, onClose: () -> Unit, onChanged: () -> Unit) {
    val r = rememberRunner()
    var removing by remember { mutableStateOf(false) }
    var searched by remember { mutableStateOf(false) }
    var jfId by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(m.id, m.hasFile) {
        if (!m.hasFile || !Features.has(id, "jellyfin")) return@LaunchedEffect
        jfId = runCatching {
            Repo.jfItems(id, "", m.title, "Movie", 0, "SortName")?.optJSONArray("items").objects().firstOrNull {
                it.optString("name").equals(m.title, true) && (m.year == null || it.optInt("year") == 0 || kotlin.math.abs(it.optInt("year") - m.year) <= 1)
            }?.optString("id")?.takeIf { it.isNotBlank() }
        }.getOrNull()
    }
    if (removing) {
        var files by remember { mutableStateOf(false) }
        AlertDialog(onDismissRequest = { removing = false }, title = { Text("Remove ${m.title}?") },
            text = {
                Column {
                    Text("${ArrApp.name} stops looking for it.", fontSize = 13.sp)
                    Row(verticalAlignment = Alignment.CenterVertically) { Checkbox(files, { files = it }); Text("Also delete the movie file") }
                }
            },
            confirmButton = {
                TextButton(onClick = { removing = false; r.run { Repo.arrItemRemove(id, m.id!!, files); onChanged() } }) { Text("Remove", color = Bad) }
            },
            dismissButton = { TextButton(onClick = { removing = false }) { Text("Cancel") } })
    }
    AlertDialog(onDismissRequest = onClose, title = { Text(m.title, maxLines = 2) },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                    ArrPoster(m, Modifier.width(96.dp).aspectRatio(2f / 3f))
                    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                        Lbl(listOf(yearOf(m), m.status.takeIf { it.isNotBlank() && it != "released" }.orEmpty(), if (m.size > 0) bytesLabel(m.size) else "")
                            .filter { it.isNotBlank() }.joinToString(" · "), mono = true)
                        MovieBadge(m)
                        Text(when { m.hasFile -> "Downloaded, in the Movies library"; m.inLibrary -> "Waiting for a download"; else -> "Not in the library" }, fontSize = 12.sp, color = P.mute)
                    }
                }
                if (m.overview.isNotBlank()) Text(m.overview, fontSize = 13.sp)
                r.error?.let { Text(friendlyError(Exception(it)), color = Bad, fontSize = 12.sp) }
                if (searched) Text("Looking for a download…", color = Good, fontSize = 12.sp)
                Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    jfId?.let { j -> HlButton("Play", fill = true, small = true) { onClose(); nav.navigate("jfplay/${Uri.encode(id)}/${Uri.encode(j)}?start=0") } }
                    if (m.id != null) {
                        HlButton("Search again", small = true, enabled = !r.busy) { r.run { Repo.arrItemSearch(id, m.id); searched = true } }
                        HlButton("Remove", small = true, color = Bad) { removing = true }
                    }
                }
            }
        },
        confirmButton = { TextButton(onClick = onClose) { Text("Close") } })
}

// ---------------------------------------------------------------------------- search

/** Search the online catalogue and add a film: Radarr starts looking for a download at once. */
@Composable
fun RadarrSearchScreen(id: String, nav: NavHostController, app: String = "radarr") {
    ArrApp.app = app
    val r = rememberRunner()
    var q by remember { mutableStateOf("") }
    var hits by remember { mutableStateOf<List<ArrMovie>?>(null) }
    var searching by remember { mutableStateOf(false) }
    var adding by remember { mutableStateOf<Int?>(null) }
    var quality by remember { mutableStateOf(DownloadQuality.default(film = ArrApp.app == "radarr")) }
    var note by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(q) {
        val term = q.trim()
        if (term.length < 2) { hits = null; return@LaunchedEffect }
        delay(600)   // wait for typing to stop
        searching = true
        try {
            attempt { hits = ArrParse.movies(Repo.arrLookup(id, term)); r.error = null }.onFailure { r.error = friendlyError(it) }
        } finally { searching = false }
    }
    Column(Modifier.fillMaxSize()) {
        HlBackHeader("Find a ${ArrApp.thing}", { nav.popBackStack() }, kicker = "Library // ${ArrApp.name}")
        Column(Modifier.padding(horizontal = 16.dp)) {
            OutlinedTextField(q, { q = it }, singleLine = true, placeholder = { Text(when (ArrApp.app) { "sonarr" -> "Show, e.g. The Expanse"; "lidarr" -> "Artist, e.g. Daft Punk"; "lazylibrarian" -> "Book title, e.g. The Three-Body Problem"; else -> "Film title, e.g. Blade Runner" }) }, modifier = Modifier.fillMaxWidth())
            if (searching) Lbl("Searching…", modifier = Modifier.padding(top = 4.dp))
            r.error?.let { Text(friendlyError(Exception(it)), color = Bad, fontSize = 12.sp, modifier = Modifier.padding(top = 4.dp)) }
            note?.let { Text(it, color = Good, fontSize = 12.sp, modifier = Modifier.padding(top = 4.dp)) }
            if (ArrApp.app == "radarr" || ArrApp.app == "sonarr") QualityPicker(quality, { quality = it })
        }
        LazyColumn(Modifier.weight(1f), contentPadding = PaddingValues(14.dp, 8.dp, 14.dp, 16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            val list = hits
            if (list == null) item { Hint("Type a film's name. Results come from TMDb; \"Add & download\" puts it in Radarr, which finds and downloads it into Movies.") }
            else if (list.isEmpty() && !searching) item { EmptyArt(EmptyKind.SEARCH, "Nothing found", "Try the title with the year.") }
            itemsSafe(list.orEmpty(), key = { "s" + (it.tmdbId ?: it.title.hashCode()) }) { m ->
                Panel {
                    Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                        ArrPoster(m, Modifier.width(78.dp).aspectRatio(2f / 3f), 185)
                        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(3.dp)) {
                            Text(m.title, fontSize = 14.sp, maxLines = 2, overflow = TextOverflow.Ellipsis,
                                modifier = Modifier.clickable {
                                    val k = m.tmdbId?.toString() ?: m.title
                                    nav.navigate("mediadata/${Uri.encode(id)}/${Uri.encode(app)}/${Uri.encode(k)}")
                                })
                            Row(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalAlignment = Alignment.CenterVertically) {
                                Lbl(yearOf(m), mono = true); MovieBadge(m)
                            }
                            if (m.overview.isNotBlank()) Text(m.overview, fontSize = 12.sp, color = P.mute, maxLines = 3, overflow = TextOverflow.Ellipsis)
                            if (!m.inLibrary) HlButton(if (adding == m.tmdbId) "Adding…" else "Add & download", small = true, fill = true,
                                enabled = adding == null && m.tmdbId != null) {
                                val tmdb = m.tmdbId ?: return@HlButton
                                adding = tmdb; note = null
                                r.run {
                                    try {
                                        val reply = Repo.arrAdd(id, tmdb, quality = quality.takeIf { ArrApp.app == "radarr" || ArrApp.app == "sonarr" })
                                        val got = reply?.optJSONObject("item")?.let(ArrParse::movie)
                                        hits = hits?.map { h -> if (h.tmdbId == tmdb) (got?.copy(poster = got.poster.ifBlank { h.poster }) ?: h.copy(inLibrary = true)) else h }
                                        note = if (reply?.optBoolean("already") == true) "${m.title} was already in the library" else "Added ${m.title}${DownloadQuality.suffix(quality)}: ${ArrApp.name} is looking for a download"
                                    } finally { adding = null }
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}
