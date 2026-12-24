package dev.homelab.phone

import androidx.compose.ui.focus.focusRequester

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.FilterChip
import androidx.compose.material3.OutlinedTextField
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.async
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeoutOrNull
import org.json.JSONObject

/**
 * Movies & series search, built like the Books and Manga pages (owner request 2026-11-22):
 * the local Jellyfin library answers first, then Prowlarr searches all indexers for films and shows.
 * The phone never sees download links - it keeps only the Prowlarr search token and asks the server
 * for "result N" when the owner taps Grab.
 */
@Composable
internal fun UnifiedMediaSearch(
    id: String,
    query: String,
    onQuery: (String) -> Unit,
    local: List<JSONObject>,
    onOpenLocal: (JSONObject) -> Unit,
    onGrabbed: () -> Unit,
    modifier: Modifier = Modifier,
    onOpenHit: (MediaHit) -> Unit = {},
    autoFocus: Boolean = false,
    // 2026-11-26: the Series page must not offer anime from Jellyfin, Sonarr or Prowlarr. Empty title sets
    // fail open, so an offline Sonarr never blanks the search results.
    seriesContext: Boolean = false,
    titles: MediaTitles = MediaTitles(),
) {
    val scope = rememberCoroutineScope()
    // 2026-11-22: typing the first letter swaps the feed for the results grid, which has its own copy of this box;
    // the new box takes the focus at once so the keyboard stays up and typing just goes on.
    val focus = remember { androidx.compose.ui.focus.FocusRequester() }
    androidx.compose.runtime.LaunchedEffect(autoFocus) { if (autoFocus) runCatching { focus.requestFocus() } }
    var filter by remember { mutableStateOf("all") }
    var movieHits by remember { mutableStateOf<List<MediaHit>>(emptyList()) }
    var showHits by remember { mutableStateOf<List<MediaHit>>(emptyList()) }
    var movieToken by remember { mutableStateOf("") }
    var showToken by remember { mutableStateOf("") }
    var fixedFrom by remember { mutableStateOf("") }
    // 2026-11-22 (owner): posters for what the search matches in the catalogues; tap one for its details page
    var matches by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    LaunchedEffect(id, query) {
        matches = emptyList()
        val term = query.trim()
        if (term.length < 2) return@LaunchedEffect
        kotlinx.coroutines.delay(450)
        matches = coroutineScope {
            listOf("radarr" to "movies", "sonarr" to "tv").map { (app, kind) ->
                async {
                    runCatching { Repo.arrLookupIn(id, app, term)?.optJSONArray("items").objects() }.getOrDefault(emptyList())
                        .take(8).map { JSONObject(it.toString()).put("_kind", kind).put("_app", app) }
                }
            }.flatMap { it.await() }
        }.let { if (seriesContext) MediaSplit.withinSeries(it, titles) else it }
            .filter { it.optString("title").isNotBlank() }
    }
    var done by remember { mutableStateOf<Set<String>>(emptySet()) }
    var busy by remember { mutableStateOf(false) }
    var status by remember { mutableStateOf<String?>(null) }
    val shownLocal = if (seriesContext) MediaSplit.withinSeries(local, titles) else local
    val localNow by rememberUpdatedState(shownLocal)   // the library's answer arrives after the online search has started

    LaunchedEffect(id, query, filter) {
        val term = query.trim()
        if (term.length < 2) {
            movieHits = emptyList(); showHits = emptyList()
            movieToken = ""; showToken = ""; status = null; busy = false
            return@LaunchedEffect
        }
        delay(450)
        val wantMovies = filter == "all" || filter == "movies"
        val wantShows = filter == "all" || filter == "shows"
        busy = true
        status = "Searching your library and Prowlarr…"
        // A slow indexer must never leave this text up forever. Each call is bounded (the server also has its own
        // deadline); a null answer means "no result from Prowlarr", which is reported instead of spinning.
        suspend fun search(kind: String) = withTimeoutOrNull(14_000L) {
            try {
                Repo.prowlarrSearch(id, term, kind)
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                null
            }
        }
        val f: JSONObject?
        val s: JSONObject?
        try {
            coroutineScope {
                val films = if (wantMovies) async { search("movies") } else null
                val series = if (wantShows) async { search("tv") } else null
                f = films?.await()
                s = series?.await()
            }
        } finally {
            busy = false  // also runs if the effect is cancelled by a new query or by leaving the screen
        }
        movieToken = f?.optString("token").orEmpty()
        showToken = s?.optString("token").orEmpty()
        movieHits = f?.optJSONArray("items").objects().mapIndexed { i, o ->
            MediaHit("m$i:" + o.optString("title"), o.optString("title"),
                listOfNotNull(o.optString("indexer").takeIf { it.isNotBlank() },
                    o.optString("size").takeIf { it != "0" && it.isNotBlank() },
                    o.optInt("seeders").takeIf { it > 0 }?.let { "▲ $it" }).joinToString(" · "),
                "movies", o.optInt("n", i))
        }.orEmpty().take(20)
        val showRows = s?.optJSONArray("items").objects().orEmpty()
            .let { if (seriesContext) MediaSplit.withinSeries(it, titles) else it }
        showHits = showRows.mapIndexed { i, o ->
            MediaHit("s$i:" + o.optString("title"), o.optString("title"),
                listOfNotNull(o.optString("indexer").takeIf { it.isNotBlank() },
                    o.optString("size").takeIf { it != "0" && it.isNotBlank() },
                    o.optInt("seeders").takeIf { it > 0 }?.let { "▲ $it" }).joinToString(" · "),
                "tv", o.optInt("n", i))
        }.take(20)
        val noAnswer = (wantMovies && f == null) || (wantShows && s == null)
        // 2026-11-22 (owner): a typo ("Rick and morti") finds nothing - ask the server for the closest real title
        // and search that instead, saying so.
        if (!noAnswer && movieHits.isEmpty() && showHits.isEmpty() && localNow.isEmpty()) {
            val fixes = coroutineScope {
                listOfNotNull(if (wantMovies) async { runCatching { Repo.searchFix(id, query, "movies") }.getOrNull() } else null,
                    if (wantShows) async { runCatching { Repo.searchFix(id, query, "tv") }.getOrNull() } else null).map { it.await() }
            }
            val best = fixes.filterNotNull().filter { it.optString("fix").isNotBlank() }.maxByOrNull { it.optDouble("score") }
            if (best != null) {
                fixedFrom = query
                onQuery(best.optString("fix"))
                return@LaunchedEffect
            }
        }
        status = when {
            noAnswer -> "Prowlarr didn't answer — showing your library only"
            movieHits.isEmpty() && showHits.isEmpty() && localNow.isEmpty() -> "Nothing on the server or online. Try the title with its year."
            else -> null
        }
    }

    fun grab(hit: MediaHit) {
        if (hit.key in done) return
        val token = if (hit.kind == "movies") movieToken else showToken
        if (token.isBlank()) { status = "Search again - those results expired."; return }
        status = "Adding “${hit.title}”…"
        scope.launch {
            val res = runCatching { Repo.prowlarrGrab(id, token, hit.index, hit.kind) }
            val ok = res.isSuccess
            if (ok) {
                done = done + hit.key
                status = "Sent to qBittorrent. It will appear in Downloads."
                onGrabbed()
            } else status = "Could not add that one: " + friendlyError(res.exceptionOrNull() ?: Exception("unknown error"))
        }
    }

    val showLocal = filter == "all" || filter == "local"
    val showMovies = filter == "all" || filter == "movies"
    val showShows = filter == "all" || filter == "shows"

    Column(modifier, verticalArrangement = Arrangement.spacedBy(6.dp)) {
        OutlinedTextField(query, { fixedFrom = ""; onQuery(it) }, singleLine = true,
            label = { Text("Search films and series") },
            placeholder = { Text("On your server first, then every Prowlarr indexer") },
            trailingIcon = { if (busy) Text("…", fontSize = 12.sp) else if (query.isNotEmpty()) ClearX { fixedFrom = ""; onQuery("") } },
            modifier = Modifier.fillMaxWidth().focusRequester(focus))
        // 2026-11-22: filters and results only while searching - with an empty box the local list just repeated
        // the poster grid underneath (owner: "duplicates and 3 rows").
        if (query.trim().length < 2) return@Column
        Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            listOfNotNull("all" to "All", ("local" to "On server").takeIf { shownLocal.isNotEmpty() }, "movies" to "Get films", "shows" to "Get shows").forEach { (k, label) ->
                FilterChip(filter == k, { filter = k }, label = { Text(label, maxLines = 1, overflow = TextOverflow.Ellipsis) })
            }
        }
        if (fixedFrom.isNotBlank() && query.isNotBlank()) Text("Showing results for “$query” (you typed “$fixedFrom”)",
            fontSize = 12.sp, color = ThemeState.palette.mute)
        status?.let { Text(it, fontSize = 12.sp, color = ThemeState.palette.acc) }
        val shownMatches = matches.filter { (showMovies && it.optString("_kind") == "movies") || (showShows && it.optString("_kind") == "tv") }
        if (shownMatches.isNotEmpty()) androidx.compose.foundation.lazy.LazyRow(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            itemsSafe(shownMatches, key = { it.optString("_app") + (it.optString("tmdbId").ifBlank { it.optString("tvdbId") }) + it.optString("title") }) { m ->
                val key = m.optString(if (m.optString("_app") == "radarr") "tmdbId" else "tvdbId").takeIf { it.isNotBlank() && it != "0" } ?: m.optString("title")
                Column(Modifier.width(100.dp).clickable { onOpenHit(MediaHit("cat", key, "", m.optString("_kind"), -1)) },
                    verticalArrangement = Arrangement.spacedBy(3.dp)) {
                    ArrWebPoster(m.optString("poster"), m.optString("title"), Modifier.fillMaxWidth().aspectRatio(2f / 3f))
                    Text(m.optString("title"), fontSize = 12.sp, maxLines = 2, overflow = androidx.compose.ui.text.style.TextOverflow.Ellipsis)
                    Text(listOf(m.optInt("year").takeIf { it > 0 }?.toString(), if (m.optString("_kind") == "tv") "Series" else "Film")
                        .filterNotNull().joinToString(" · ") + if (m.optBoolean("has_file") || m.has("id") && !m.isNull("id")) " · yours" else "",
                        fontSize = 11.sp, color = ThemeState.palette.mute)
                }
            }
        }
        Column(Modifier.fillMaxWidth().heightIn(max = 380.dp).verticalScroll(rememberScrollState()),
            verticalArrangement = Arrangement.spacedBy(4.dp)) {
            if (showLocal && shownLocal.isNotEmpty()) {
                GroupLbl("On your server · Jellyfin")
                shownLocal.take(8).forEach { item ->
                    Row(Modifier.fillMaxWidth().clickable { onOpenLocal(item) }.padding(vertical = 6.dp),
                        verticalAlignment = Alignment.CenterVertically) {
                        Poster(id, item, Modifier.width(38.dp).aspectRatio(2f / 3f), 120)
                        Spacer(Modifier.width(8.dp))
                        Column(Modifier.weight(1f)) {
                            Text(item.optString("name"), fontSize = 13.sp, maxLines = 2, overflow = TextOverflow.Ellipsis,
                                color = ThemeState.palette.text)
                            Lbl(listOfNotNull(item.optInt("year").takeIf { it > 0 }?.toString(),
                                item.optString("type").takeIf { it.isNotBlank() }).joinToString(" · "), mono = true)
                        }
                    }
                }
            }
            if (showMovies && movieHits.isNotEmpty()) {
                GroupLbl("Online films · Prowlarr")
                movieHits.take(if (filter == "movies") 20 else 6).forEach { hit ->
                    MediaHitRow(id, hit, hit.key in done, { grab(hit) }, onOpenHit)
                }
            }
            if (showShows && showHits.isNotEmpty()) {
                GroupLbl("Online series · Prowlarr")
                showHits.take(if (filter == "shows") 20 else 6).forEach { hit ->
                    MediaHitRow(id, hit, hit.key in done, { grab(hit) }, onOpenHit)
                }
            }
            if (!busy && shownLocal.isEmpty() && movieHits.isEmpty() && showHits.isEmpty() && query.trim().length >= 2) {
                EmptyArt(EmptyKind.SEARCH, "Nothing found", "Try another title or add the year.")
            }
        }
    }
}

/** [key] holds the title, not only the place in the list: "Added" must not stick to row 3 of the next search. */
internal data class MediaHit(val key: String, val title: String, val sub: String, val kind: String, val index: Int) {
    val app: String get() = if (kind == "tv") "sonarr" else "radarr"
}

@Composable
private fun MediaHitRow(id: String, hit: MediaHit, added: Boolean, onGrab: () -> Unit, onOpen: (MediaHit) -> Unit) {
    Row(Modifier.fillMaxWidth().padding(vertical = 6.dp), verticalAlignment = Alignment.CenterVertically) {
        SearchPoster(id, hit.app, hit.title, "", Modifier.width(40.dp).aspectRatio(2f / 3f))
        Spacer(Modifier.width(8.dp))
        Column(Modifier.weight(1f)) {
            Text(hit.title, fontSize = 13.sp, maxLines = 2, overflow = TextOverflow.Ellipsis, color = ThemeState.palette.text,
                modifier = Modifier.clickable { onOpen(hit) })
            Lbl(hit.sub, mono = true)
        }
        Spacer(Modifier.width(8.dp))
        HlButton(if (added) "Added" else "Grab", small = true, enabled = !added, onClick = onGrab)
    }
}
