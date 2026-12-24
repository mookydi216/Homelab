package dev.homelab.phone

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.net.Uri
import android.util.LruCache
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Checkbox
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.withContext
import okhttp3.Request

/*
 * "Get this movie" (2.69): a film someone shared (an IMDb / TMDB / Letterboxd / Jellyfin link, or just a title) goes to
 * Radarr. The share menu's "Send to Homelab" offers it for links and text (preselected for movie sites); a long press on a
 * film in Movies (Jellyfin) and "Not here? Get it" under the Movies search open the same thing as a dialog.
 * MovieShare turns the shared text into a Radarr lookup term: IMDb -> "imdb:tt…", TMDB -> "tmdb:N" (Radarr's lookup
 * takes both), Letterboxd -> the title from the link, Jellyfin -> the item's name and year (asked from the server),
 * otherwise the text without links and site names. Then GET /v1/arr/radarr/lookup and POST /v1/arr/radarr/add.
 */

private val P get() = ThemeState.palette

/** What to ask Radarr for. [jellyfinId] = a Jellyfin item to read the title from first (the term is a fallback). */
data class MovieQuery(val term: String, val jellyfinId: String? = null, val exact: Boolean = false)

object MovieShare {
    private val IMDB = Regex("(?:imdb\\.com/(?:[a-z]{2}(?:-[a-z]{2})?/)?title/)?\\b(tt\\d{6,10})\\b", RegexOption.IGNORE_CASE)
    private val TMDB = Regex("themoviedb\\.org/movie/(\\d+)", RegexOption.IGNORE_CASE)
    private val LETTERBOXD = Regex("letterboxd\\.com/(?:[^/\\s]+/)?film/([a-z0-9-]+)", RegexOption.IGNORE_CASE)
    private val JELLYFIN = Regex("(?:/web/|details)[^\\s]*?[?&#]id=([0-9a-f]{32})", RegexOption.IGNORE_CASE)
    private val URL = Regex("https?://\\S+")
    private val SITE = Regex("\\s*([|·–—-]|\\bon\\b|\\bat\\b)\\s*(IMDb|Letterboxd|TMDB|The Movie Database.*|Jellyfin|Netflix|Prime Video)\\s*$", RegexOption.IGNORE_CASE)

    /** True when the shared text is clearly about a film (a movie site's link): the share screen preselects "Get this movie". */
    fun looksLikeMovie(text: String?): Boolean = text != null &&
        (IMDB.containsMatchIn(text) || TMDB.containsMatchIn(text) || LETTERBOXD.containsMatchIn(text) || "boxd.it/" in text || JELLYFIN.containsMatchIn(text))

    fun query(text: String): MovieQuery {
        val t = text.trim()
        IMDB.find(t)?.let { m -> if (m.groupValues[1].isNotEmpty()) return MovieQuery("imdb:" + m.groupValues[1].lowercase(), exact = true) }
        TMDB.find(t)?.let { return MovieQuery("tmdb:" + it.groupValues[1], exact = true) }
        val plain = title(t)
        // a slug like "dune-2021" keeps its year: Radarr's lookup understands "dune 2021"
        LETTERBOXD.find(t)?.let { m -> return MovieQuery(plain.ifBlank { m.groupValues[1].replace('-', ' ') }) }
        JELLYFIN.find(t)?.let { return MovieQuery(plain, jellyfinId = it.groupValues[1]) }
        return MovieQuery(plain)
    }

    /** The text without links, quotes and a trailing site name: "Blade Runner (1982) - IMDb https://…" -> "Blade Runner (1982)". */
    fun title(text: String): String {
        var s = URL.replace(text, " ").lines().map { it.trim() }.firstOrNull { it.isNotBlank() }.orEmpty()
        s = s.trim().trim('"', '“', '”', '\'', '«', '»').trim()
        repeat(2) { s = SITE.replace(s, "").trim() }
        s = s.removePrefix("Watch ").removePrefix("watch ").trim()
        return s.take(120).trim().trimEnd(':', '-', '|', '·').trim()
    }
}

private object PosterCache {
    val cache = object : LruCache<String, Bitmap>(8 * 1024 * 1024) { override fun sizeOf(key: String, value: Bitmap) = value.byteCount }
    suspend fun get(url: String): Bitmap? {
        cache.get(url)?.let { return it }
        return runCatching {
            val bytes = withContext(Dispatchers.IO) {
                FallbackDns.client.newCall(Request.Builder().url(url).build()).execute().use { r -> if (r.isSuccessful) r.body?.bytes() else null }
            } ?: return null
            withContext(Dispatchers.Default) { BitmapFactory.decodeByteArray(bytes, 0, bytes.size) }
        }.getOrNull()?.also { cache.put(url, it) }
    }
}

@Composable
private fun SmallPoster(m: ArrMovie, modifier: Modifier) {
    val url = remember(m.poster) { ArrParse.posterUrl(m.poster, 185) }
    var bmp by remember(url) { mutableStateOf(url?.let { PosterCache.cache.get(it) }) }
    if (url != null && bmp == null) LaunchedEffect(url) { bmp = PosterCache.get(url) }
    Box(modifier.clip(panelShape()).background(P.fill), contentAlignment = Alignment.Center) {
        bmp?.let { Image(it.asImageBitmap(), m.title, Modifier.fillMaxSize(), contentScale = ContentScale.Crop) }
            ?: Text(m.title, fontSize = 10.sp, color = P.mute, maxLines = 3, modifier = Modifier.padding(4.dp))
    }
}

/** The search + hits + "Get it" part, shared by the share screen and the dialog. */
@Composable
fun GetMovieBody(id: String, shared: String, modifier: Modifier = Modifier) {
    ArrApp.app = "radarr"   // "Get this movie" is always a film
    val r = rememberRunner()
    val start = remember(shared) { MovieShare.query(shared) }
    var term by remember(shared) { mutableStateOf(start.term) }
    var ready by remember(shared) { mutableStateOf(start.jellyfinId == null) }
    var hits by remember { mutableStateOf<List<ArrMovie>?>(null) }
    var searching by remember { mutableStateOf(false) }
    var adding by remember { mutableStateOf<Int?>(null) }
    var quality by remember { mutableStateOf(DownloadQuality.default(film = true)) }
    var note by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(id, shared) {   // a Jellyfin link: its title and year from the server
        val jf = start.jellyfinId ?: return@LaunchedEffect
        runCatching { Repo.jfItem(id, jf) }.getOrNull()?.let { o ->
            val y = o.optInt("year").takeIf { it > 0 }
            term = o.optString("name").ifBlank { term } + (y?.let { " $it" } ?: "")
        }
        ready = true
    }
    LaunchedEffect(id, term, ready) {
        val t = term.trim()
        if (!ready || t.length < 2) { hits = null; return@LaunchedEffect }
        delay(500)
        searching = true
        try {
            attempt { hits = ArrParse.movies(Repo.arrLookup(id, t)); r.error = null }.onFailure { r.error = friendlyError(it) }
        } finally { searching = false }
    }
    Column(modifier, verticalArrangement = Arrangement.spacedBy(8.dp)) {
        OutlinedTextField(term, { term = it }, singleLine = true, label = { Text("Film") }, modifier = Modifier.fillMaxWidth())
        if (searching) Lbl("Looking it up…")
        r.error?.let { ErrorFix(it) }
        note?.let { Text(it, color = Good, fontSize = 12.sp) }
        QualityPicker(quality, { quality = it })
        val list = hits
        if (list != null && list.isEmpty() && !searching) EmptyArt(EmptyKind.SEARCH, "Nothing found", "Try the title with the year, e.g. \"Blade Runner 1982\".")
        list.orEmpty().take(if (start.exact) 3 else 8).forEach { m ->
            Panel {
                Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                    SmallPoster(m, Modifier.width(62.dp).aspectRatio(2f / 3f))
                    Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(3.dp)) {
                        Text(m.title + (m.year?.let { " ($it)" } ?: ""), fontSize = 14.sp, maxLines = 2, overflow = TextOverflow.Ellipsis)
                        if (m.overview.isNotBlank()) Text(m.overview, fontSize = 12.sp, color = P.mute, maxLines = 3, overflow = TextOverflow.Ellipsis)
                        when {
                            m.hasFile -> Tag("Downloaded", Good)
                            m.inLibrary -> Tag("In Radarr: downloading or wanted", P.acc)
                            else -> HlButton(if (adding == m.tmdbId) "Adding…" else "Get this movie", small = true, fill = true,
                                enabled = adding == null && m.tmdbId != null) {
                                val tmdb = m.tmdbId ?: return@HlButton
                                adding = tmdb; note = null
                                r.run {
                                    try {
                                        val reply = Repo.arrAdd(id, tmdb, quality = quality)
                                        hits = hits?.map { h -> if (h.tmdbId == tmdb) h.copy(inLibrary = true) else h }
                                        note = if (reply?.optBoolean("already") == true) "${m.title} was already in Radarr"
                                            else "Added ${m.title}${DownloadQuality.suffix(quality)}: Radarr is looking for a download (Server › Downloads)"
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

/** Share target: Send to Homelab > "Get this movie". */
@Composable
fun GetMovieScreen(shared: String, nav: NavHostController) {
    val servers by Repo.servers.collectAsState()
    val links by Repo.links.collectAsState()
    var s by remember { mutableStateOf(Focus.resolve(servers, links)) }
    Column(Modifier.fillMaxSize()) {
        HlBackHeader("Get this movie", { nav.popBackStack() }, kicker = "Share // Radarr") {
            TextButton(onClick = { s?.let { nav.navigate("radarr/" + Uri.encode(it.id)) } }) { Text("Downloads") }
        }
        if (servers.size > 1) Row(Modifier.padding(horizontal = 16.dp)) { ChipRow { servers.forEach { x -> HlChip(x.name, x.id == s?.id) { s = x } } } }
        val sid = s?.id
        if (sid == null) { NoServerYet { nav.navigate("add") }; return@Column }
        androidx.compose.runtime.key(sid) {
            GetMovieBody(sid, shared, Modifier.weight(1f).verticalScroll(rememberScrollState()).padding(16.dp))
        }
    }
}

/** The same as a dialog (long press on a film, "Not here? Get it" in Movies). */
@Composable
fun GetMovieDialog(id: String, title: String, onClose: () -> Unit) {
    AlertDialog(onDismissRequest = onClose, title = { Text("Get this movie") },
        text = { GetMovieBody(id, title, Modifier.heightIn(max = 520.dp).verticalScroll(rememberScrollState())) },
        confirmButton = { TextButton(onClick = onClose) { Text("Close") } })
}
