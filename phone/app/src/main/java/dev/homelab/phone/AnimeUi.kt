package dev.homelab.phone

import androidx.compose.runtime.collectAsState
import androidx.compose.material3.TextButton

import androidx.compose.ui.draw.clip

import androidx.compose.foundation.shape.RoundedCornerShape

import androidx.compose.foundation.layout.size

import androidx.compose.foundation.layout.Box

import androidx.compose.foundation.background

import android.net.Uri
import androidx.compose.foundation.clickable
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Checkbox
import androidx.compose.material3.FilterChip
import androidx.compose.material3.OutlinedTextField
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import org.json.JSONObject

private val P get() = ThemeState.palette

/** Anime pages, styled like the movie downloader. Same Radarr-family UI, anime-only sources.
 *  Owner request 2026-11-22: two separate pages — the watch list and the downloads queue — beside
 *  Movies / Series. `downloadsOnly` is the second route and starts in Prowlarr/qBittorrent mode.
 */
@Composable
fun AnimeScreen(id: String, nav: NavHostController, downloadsOnly: Boolean = false) {
    val scope = rememberCoroutineScope()
    val cacheKey = "$id:$downloadsOnly"
    // 2026-11-29: restored from the episode player's NavBackStackEntry, so Back does not refetch/reset the page.
    var home by rememberNavCached<JSONObject?>("home:$cacheKey", null)
    var msg by remember { mutableStateOf<String?>(null) }
    var loaded by rememberNavCached("loaded:$cacheKey", false)   // first request finished: only then may we call it offline
    // 2026-11-26: Sonarr's `anime` tag splits the pages. The server already filters the watch list; this second
    // check keeps ordinary series out of Sonarr/Prowlarr search results too, and fails open if Sonarr is offline.
    var titles by remember(id) { mutableStateOf(MediaTitles()) }
    LaunchedEffect(id) { titles = MediaSplit.parse(runCatching { Repo.mediaSplit(id) }.getOrNull()) }

    fun reload() {
        scope.launch {
            runCatching { Repo.animeHome(id) }
                .onSuccess { home = it; if (it != null) msg = it.optString("note").takeIf { n -> n.isNotBlank() } }   // 2026-12-08: "downloads are paused"
                .onFailure { msg = it.message ?: "Could not reach the anime service" }
            loaded = true
        }
    }
    // 2026-12-07 (owner: "still not working"): a failed load used to be kept for the whole app session (nav cache), so
    // the tab never asked again after Sonarr came back. Always retry when there is no answer, then every 20 s.
    LaunchedEffect(id) { if (!loaded || home == null) reload() }
    LaunchedEffect(id, loaded, home == null) {
        while (loaded && home == null) { delay(20_000); reload() }
    }
    // Owner 2026-11-28: with no connection, the anime page shows finished episodes kept on this phone.
    // 2026-12-07 (owner: "it is connected but shows nothing"): the server answered but Sonarr didn't (paused while the
    // server is on 4G). Say that, instead of "no connection", and offer a retry.
    // 2026-12-08 (owner: "show only the offline stuff when it goes offline, by itself"): the moment the server is known
    // away (or only the phone's copy answered), show the anime kept on this phone; reload when the server is back
    val linksA by Repo.links.collectAsState()
    val awayA = Away.knownDown(id) || home?.optBoolean("_away") == true
    LaunchedEffect(linksA.isOnline(id)) { if (linksA.isOnline(id) && home?.optBoolean("_away") == true) reload() }
    if (loaded && (home == null || awayA)) {
        val online = Repo.links.collectAsState().value[id]?.online == true
        Column(Modifier.fillMaxSize()) {
            if (online) Row(Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 6.dp), horizontalArrangement = Arrangement.End) {
                HlButton("Try again now", fill = true) { reload() }
            }
            Box(Modifier.weight(1f)) {
                OfflineVideoShelf(id, nav, "Anime on this phone",
                    reason = if (online) "The server is connected, but its anime service (Sonarr) isn't answering" +
                        (msg?.let { " ($it)" } ?: "") + ". Showing anime kept on this phone; trying again every 20 seconds." else null)
            }
        }
        return
    }
    // 2026-11-23 (owner: "make the anime screen look just like the series and films screen"): same feed layout -
    // Popular now, one search bar, a big hero card, poster rows. The downloads page keeps the list below.
    if (!downloadsOnly) { AnimeFeed(id, nav, home, msg, titles, { msg = it; reload() }); return }

    Column(Modifier.fillMaxSize().padding(horizontal = 16.dp)) {
        // 2026-11-22 (owner: "weird free spaces"): inside Watch the tab already says Anime - no second big title;
        // the Sonarr status and the downloads button share one short line.
        if (!LocalInHub.current) HlHeader(if (downloadsOnly) "Media // Downloads // Anime" else "Homelab // Anime",
            if (downloadsOnly) "Anime downloads" else "Anime")
        msg?.let { Text(it, fontSize = 12.sp, color = P.acc, modifier = Modifier.padding(bottom = 4.dp)) }
        val connected = home?.optBoolean("connected") == true
        Row(Modifier.fillMaxWidth().padding(bottom = 6.dp), verticalAlignment = Alignment.CenterVertically) {
            Box(Modifier.size(8.dp).clip(RoundedCornerShape(4.dp)).background(if (connected) P.good else P.warn))
            Spacer(Modifier.width(8.dp))
            Text(if (connected) "Sonarr connected" else home?.optString("error").orEmpty().ifBlank { "Checking Sonarr…" },
                fontSize = 13.sp, color = P.mute, modifier = Modifier.weight(1f), maxLines = 1,
                overflow = androidx.compose.ui.text.style.TextOverflow.Ellipsis)
            TextButton(onClick = { nav.navigate((if (downloadsOnly) "anime/" else "animedownloads/") + Uri.encode(id)) }) {
                Text(if (downloadsOnly) "Watch list ›" else "Downloads ›")
            }
        }

        // Owner request 2026-11-22: one bar, local first then online, exactly like Books/Manga.
        UnifiedAnimeSearch(
            id = id,
            watch = home?.optJSONArray("items").objects(),
            queue = home?.optJSONArray("queue").objects(),
            recent = home?.optJSONArray("recent").objects(),
            downloadsOnly = downloadsOnly,
            titles = titles,
            onDone = { message -> msg = message; reload() },
            onOpen = { hit ->
                val key = hit.tvdb.takeIf { it > 0 }?.toString() ?: hit.title
                nav.navigate("mediadata/${Uri.encode(id)}/sonarr/${Uri.encode(key)}?anime=1")
            },
        )

        Column(Modifier.weight(1f).verticalScroll(rememberScrollState()),
            verticalArrangement = Arrangement.spacedBy(8.dp)) {
            if (downloadsOnly) {
                GroupLbl("Downloading")
                val queue = MediaSplit.withinAnime(home?.optJSONArray("queue").objects(), titles)
                if (queue.isEmpty()) EmptyArt(EmptyKind.NAP, "No downloads", "The server is napping. Search above and tap Download.")
                queue.forEach { t ->
                    Panel {
                        PanelHead(t.optString("title"), t.optString("release"), P.acc, small = true)
                        Lbl("${t.optInt("progress")}% · ${t.optString("state")}", mono = true)
                    }
                }
                GroupLbl("Recently added")
                MediaSplit.withinAnime(home?.optJSONArray("recent").objects(), titles).take(10).forEach { r ->
                    Lbl("• ${r.optString("title")}", color = P.text)
                }
            } else {
                GroupLbl("Watching now")
                val items = MediaSplit.withinAnime(home?.optJSONArray("items").objects(), titles)
                if (items.isEmpty()) EmptyArt(EmptyKind.BOX, "Nothing here yet", "Search above and tap Watch.")
                items.forEach { a ->
                    Panel {
                        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                            Column(Modifier.weight(1f)) {
                                PanelHead(a.optString("title"),
                                    if (a.optBoolean("has_file")) "Episodes on disk" else "Looking for episodes", P.acc, small = true)
                                Lbl("${a.optInt("year")} · monitored=${a.optBoolean("monitored")}", mono = true)
                            }
                        }
                    }
                }
                GroupLbl("Downloading")
                val queue = MediaSplit.withinAnime(home?.optJSONArray("queue").objects(), titles)
                if (queue.isEmpty()) EmptyArt(EmptyKind.NAP, "No downloads", "The server is napping.")
                queue.forEach { t ->
                    Panel {
                        PanelHead(t.optString("title"), t.optString("release"), P.acc, small = true)
                        Lbl("${t.optInt("progress")}% · ${t.optString("state")}", mono = true)
                    }
                }
            }
        }
    }
}

internal data class AnimeHit(
    val key: String, val title: String, val sub: String, val badge: String,
    val kind: String, val tvdb: Int = 0, val n: Int = -1, val poster: String = "",
)

/**
 * The one anime search bar (owner, 2026-11-22): "local then online for new series, all in one".
 * Order matches Books/Manga: (1) titles already watched/downloaded on this server, (2) new series
 * from Sonarr's online catalogue, (3) anime torrents from Prowlarr. The phone only keeps the
 * Prowlarr token and asks the server for "result N" when the owner taps Download.
 */
@Composable
internal fun UnifiedAnimeSearch(
    id: String,
    watch: List<JSONObject>,
    queue: List<JSONObject>,
    recent: List<JSONObject>,
    downloadsOnly: Boolean,
    onDone: (String) -> Unit,
    modifier: Modifier = Modifier,
    onOpen: (AnimeHit) -> Unit = {},
    autoFocus: Boolean = false,
    onTyping: (String) -> Unit = {},
    titles: MediaTitles = MediaTitles(),
) {
    val scope = rememberCoroutineScope()
    // 2026-12-17: a season pick's "Find a torrent" opens Search with its title already typed (and English dub on)
    var q by remember { mutableStateOf(SearchPrefill.take()) }
    val focus = remember { androidx.compose.ui.focus.FocusRequester() }
    LaunchedEffect(autoFocus) { if (autoFocus) runCatching { focus.requestFocus() } }
    if (autoFocus) TakeRecentSearch { q = it }
    LaunchedEffect(q) { onTyping(q) }
    var filter by remember { mutableStateOf("all") }
    var quality by remember { mutableStateOf(DownloadQuality.default(film = false)) }
    // 2026-11-30 (owner): "Find/download dubs" — filter Prowlarr to English dub releases and follow with dub preferred.
    var dub by remember { mutableStateOf(true) }   // 2026-11-30 owner: English dub is the default
    var localHits by remember { mutableStateOf<List<AnimeHit>>(emptyList()) }
    var seriesHits by remember { mutableStateOf<List<AnimeHit>>(emptyList()) }
    var downloadHits by remember { mutableStateOf<List<AnimeHit>>(emptyList()) }
    var downloadToken by remember { mutableStateOf("") }
    var busy by remember { mutableStateOf(false) }
    var acting by remember { mutableStateOf(false) }
    var status by remember { mutableStateOf<String?>(null) }
    val done = remember { mutableSetOf<String>() }

    // the lists can still be on their way when a search opens with its title already typed
    val watchNow by rememberUpdatedState(watch)
    val queueNow by rememberUpdatedState(queue)
    val recentNow by rememberUpdatedState(recent)
    val titlesNow by rememberUpdatedState(titles)
    LaunchedEffect(id, q, downloadsOnly, dub) {
        val term = q.trim()
        if (term.length < 2) {
            localHits = emptyList(); seriesHits = emptyList(); downloadHits = emptyList()
            downloadToken = ""; status = null; busy = false
            return@LaunchedEffect
        }
        delay(400)
        busy = true
        status = if (dub) "Searching your anime, then English dub releases…"
                 else "Searching your anime, then the online catalogues…"
        // 1. local first — the Sonarr watch list (and the queue/recent list on the downloads page)
        val watchRows = MediaSplit.withinAnime(watchNow, titlesNow)
        val queueRows = MediaSplit.withinAnime(queueNow, titlesNow)
        val recentRows = MediaSplit.withinAnime(recentNow, titlesNow)
        val mine = mutableListOf<AnimeHit>()
        watchRows.filter { Fuzzy.matches(term, it.optString("title")) }.take(20).forEach { a ->
            mine += AnimeHit(
                "watch:" + a.optInt("id", a.optInt("tvdbId", 0)), a.optString("title"),
                listOfNotNull(a.optInt("year").takeIf { it > 0 }?.toString(),
                    if (a.optBoolean("has_file")) "Episodes on disk" else "Looking for episodes").joinToString(" · "),
                "In your watch list", "watch", poster = a.optString("poster"))
        }
        if (downloadsOnly) {
            queueRows.filter { Fuzzy.matches(term, it.optString("title")) }.take(10).forEach { t ->
                mine += AnimeHit("queue:" + t.optString("title"), t.optString("title"),
                    "${t.optInt("progress")}% · ${t.optString("state")}", "Downloading", "watch")
            }
            recentRows.filter { Fuzzy.matches(term, it.optString("title")) }.take(10).forEach { r ->
                mine += AnimeHit("recent:" + r.optString("title"), r.optString("title"),
                    "Recently added", "Recently added", "watch")
            }
        }
        localHits = mine.take(20)
        // 2. new series online — Sonarr's catalogue (local server call, no links exposed to the phone)
        seriesHits = attempt { Repo.animeLookup(id, term) }.getOrNull()
            ?.optJSONArray("items").objects().orEmpty()
            .let { MediaSplit.withinAnime(it, titlesNow) }.take(20).map { a ->
                AnimeHit("series:" + a.optInt("tvdbId"), a.optString("title"),
                    a.optInt("year").takeIf { it > 0 }?.toString().orEmpty(),
                    "New series · Sonarr", "series", tvdb = a.optInt("tvdbId"), poster = a.optString("poster"))
            }
        // 3. online download results — Prowlarr's anime category, all indexers at once
        val pr = attempt { Repo.animeSearch(id, term, dub = dub) }.getOrNull()
        downloadToken = pr?.optString("token").orEmpty()
        downloadHits = pr?.optJSONArray("items").objects().orEmpty()
            .let { MediaSplit.withinAnime(it, titlesNow) }.take(20).mapIndexed { i, a ->
                AnimeHit("dl:$i:" + a.optString("title"), a.optString("title"),
                    listOfNotNull(a.optString("indexer").takeIf { it.isNotBlank() },
                        a.optString("size").takeIf { it != "0" && it.isNotBlank() },
                        a.optInt("seeders").takeIf { it > 0 }?.let { "▲ $it" }).joinToString(" · "),
                    "Torrent · Prowlarr anime", "download", n = a.optInt("n", i))
            }
        status = when {
            localHits.isEmpty() && seriesHits.isEmpty() && downloadHits.isEmpty() ->
                "Nothing on the server or online. Try the title with its year."
            else -> null
        }
        busy = false
    }

    fun act(hit: AnimeHit) {
        if (hit.key in done || acting) return
        if (hit.kind == "watch") { status = "Already in your watch list."; return }
        acting = true
        status = "Adding “${hit.title}”…"
        scope.launch {
            val ok = when (hit.kind) {
                "series" -> runCatching { Repo.animeAdd(id, hit.tvdb, quality = quality, dub = dub) }.isSuccess
                "download" -> downloadToken.isNotBlank() &&
                    runCatching { Repo.animeGrab(id, downloadToken, hit.n) }.isSuccess
                else -> false
            }
            acting = false
            if (ok) {
                done.add(hit.key)
                val message = if (hit.kind == "series") "Watching now — new episodes will download${DownloadQuality.suffix(quality)}" +
                        (if (dub) " in English dub." else ".")
                    else if (dub) "English dub sent to qBittorrent (anime)."
                    else "Sent to qBittorrent (anime)."
                status = message
                onDone(message)
            } else status = "Could not add that one. Search again — results expire."
        }
    }

    val showLocal = filter == "all" || filter == "local"
    val showSeries = filter == "all" || filter == "series"
    val showDownloads = filter == "all" || filter == "downloads"

    Column(modifier, verticalArrangement = Arrangement.spacedBy(6.dp)) {
        OutlinedTextField(q, { q = it }, singleLine = true,
            label = { Text(if (downloadsOnly) "Search anime downloads & series" else "Search anime series & downloads") },
            placeholder = { Text("On the server first, then new series and torrents online") },
            trailingIcon = { if (busy) Text("…", fontSize = 12.sp) else if (q.isNotEmpty()) ClearX { q = "" } },
            modifier = Modifier.fillMaxWidth().focusRequester(focus))
        Row(Modifier.sideScroll(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            listOf("all" to "All", "local" to "On server", "series" to "New series", "downloads" to "Torrents").forEach { (k, label) ->
                FilterChip(filter == k, { filter = k }, label = { Text(label, maxLines = 1, overflow = TextOverflow.Ellipsis) })   // cut: four short words
            }
            FilterChip(dub, { dub = !dub }, label = { Text("English dub", maxLines = 1) })
        }
        QualityPicker(quality, { quality = it })
        status?.let { Text(it, fontSize = 12.sp, color = P.acc) }
        Column(Modifier.fillMaxWidth().heightIn(max = 340.dp).verticalScroll(rememberScrollState()),
            verticalArrangement = Arrangement.spacedBy(4.dp)) {
            if (showLocal && localHits.isNotEmpty()) {
                GroupLbl("On your server")
                localHits.take(if (filter == "local") 20 else 6).forEach { hit -> AnimeHitRow(id, hit, false, !acting, {}, onOpen) }
            }
            if (showSeries && seriesHits.isNotEmpty()) {
                GroupLbl("New series online · Sonarr")
                seriesHits.take(if (filter == "series") 20 else 6).forEach { hit ->
                    AnimeHitRow(id, hit, hit.key in done, !acting, { act(hit) }, onOpen)
                }
            }
            if (showDownloads && downloadHits.isNotEmpty()) {
                GroupLbl("Anime torrents · Prowlarr")
                downloadHits.take(if (filter == "downloads") 20 else 6).forEach { hit ->
                    AnimeHitRow(id, hit, hit.key in done, !acting, { act(hit) }, onOpen)
                }
            }
        }
    }
}

@Composable
private fun AnimeHitRow(id: String, hit: AnimeHit, added: Boolean, enabled: Boolean = true,
                        onAction: () -> Unit, onOpen: (AnimeHit) -> Unit) {
    Row(Modifier.fillMaxWidth().padding(vertical = 6.dp), verticalAlignment = Alignment.CenterVertically) {
        SearchPoster(id, "sonarr", hit.title, hit.poster, Modifier.width(40.dp).aspectRatio(2f / 3f))
        Spacer(Modifier.width(8.dp))
        Column(Modifier.weight(1f)) {
            Text(hit.title, fontSize = 13.sp, maxLines = 2, overflow = TextOverflow.Ellipsis, color = P.text,
                modifier = Modifier.clickable { onOpen(hit) })
            Lbl(listOfNotNull(hit.badge.takeIf { it.isNotBlank() }, hit.sub.takeIf { it.isNotBlank() }).joinToString(" · "), mono = true)
        }
        Spacer(Modifier.width(8.dp))
        HlButton(if (added) "Added" else if (hit.kind == "watch") "Have it" else if (hit.kind == "series") "Watch" else "Download",
            small = true, enabled = !added && enabled, onClick = onAction)
    }
}


@Composable
private fun AnimeFeed(id: String, nav: NavHostController, home: JSONObject?, msg: String?,
                      titles: MediaTitles, onDone: (String) -> Unit) {
    val selection = remember(id) { SelectionState<JSONObject> { it.optString("id").ifBlank { it.optString("title") } } }
    var bulkConfirm by remember { mutableStateOf(false) }
    SelectionBackHandler(selection)
    // 2026-11-28 (owner): finished anime only on the main page. Anything still downloading is one small
    // button away (the Anime downloads page), not a half-finished tile here.
    var partial by remember { mutableStateOf<List<String>>(emptyList()) }
    LaunchedEffect(id) {
        partial = runCatching { (Repo.torrents(id) as? org.json.JSONObject)?.optJSONArray("torrents").objects() }
            .getOrDefault(emptyList()).let { PartialDownloads.active(it) }
    }
    val items = remember(home, titles, partial) {
        PartialDownloads.completeOnly(MediaSplit.withinAnime(home?.optJSONArray("items").objects(), titles), partial)
    }
    val byGenre = remember(items) {
        items.flatMap { it.optJSONArray("genres").strings() }.filter { it != "Anime" && it != "Animation" }
            .groupingBy { it }.eachCount().filter { it.value >= 2 }.entries.sortedByDescending { it.value }.take(4)
            .map { (g, _) -> g to items.filter { g in it.optJSONArray("genres").strings() } }
    }
    val open: (JSONObject) -> Unit = { a ->
        val key = a.optInt("tvdbId").takeIf { it > 0 }?.toString() ?: a.optString("title")
        nav.navigate("mediadata/${Uri.encode(id)}/sonarr/${Uri.encode(key)}?anime=1")
    }
    val hero = items.firstOrNull { it.optString("fanart").startsWith("http") } ?: items.firstOrNull()
    // 2026-11-30 (owner): a random anime not watched yet. Sonarr has no "watched", so Jellyfin's played flag decides;
    // the pick opens its Jellyfin page (Play / episodes). Without Jellyfin, any of your anime.
    var randomMsg by remember { mutableStateOf<String?>(null) }
    var randomBusy by remember { mutableStateOf(false) }
    val randomScope = rememberCoroutineScope()
    fun randomAnime() {
        if (randomBusy) return
        randomBusy = true; randomMsg = "Picking an anime…"
        randomScope.launch {
            val jf = runCatching { Repo.jfItems(id, "", "", "Series", 0, "SortName", limit = 1000)?.optJSONArray("items").objects() }
                .getOrNull()
            if (jf != null && titles.anime.isNotEmpty()) {
                val hit = RandomPick.pick(jf.filter { MediaSplit.isAnime(MediaSplit.rowTitle(it), titles) }, ok = RandomPick::unwatched)
                randomMsg = if (hit == null) RandomPick.NOTHING else "🎲 ${hit.optString("name")}"
                hit?.let { nav.navigate("jfdetail/${Uri.encode(id)}/${Uri.encode(it.optString("id"))}") }
            } else {
                val hit = items.randomOrNull()
                randomMsg = hit?.let { "🎲 ${it.optString("title")}" } ?: "No anime yet."
                hit?.let { open(it) }
            }
            randomBusy = false
        }
    }
    // 2026-11-23 (owner: "where is the delete button on the anime page"): hold a poster for Open / Delete
    var menu by remember { mutableStateOf<JSONObject?>(null) }
    var showStore by remember { mutableStateOf(false) }
    var confirm by remember { mutableStateOf<JSONObject?>(null) }
    val scope = rememberCoroutineScope()
    // 2026-12-13 relay (owner: "the server downloads them, sends them to phone then deletes them from itself"): per series.
    var relay by remember(id) { mutableStateOf<Set<Int>>(emptySet()) }
    LaunchedEffect(id) {
        relay = runCatching { Repo.animeRelay(id)?.optJSONArray("series").objects().filter { it.optBoolean("on") }.map { it.optInt("id") }.toSet() }
            .getOrNull() ?: emptySet()
    }
    if (!selection.active) menu?.let { a ->
        androidx.compose.material3.AlertDialog(onDismissRequest = { menu = null }, title = { androidx.compose.material3.Text(a.optString("title"), maxLines = 2) },
            text = { Column {
                androidx.compose.material3.TextButton(onClick = { menu = null; open(a) }) { androidx.compose.material3.Text("Open") }
                val sid = a.optInt("id")
                if (sid > 0) {
                    val on = sid in relay
                    androidx.compose.material3.TextButton(onClick = {
                        menu = null
                        scope.launch {
                            onDone(runCatching {
                                Repo.animeRelaySet(id, sid, a.optString("title"), !on)
                                relay = if (on) relay - sid else relay + sid
                                if (on) "Relay off: ${a.optString("title")} stays on the server as usual."
                                else "Relay on: new episodes of ${a.optString("title")} come to this phone, then the server deletes its copy."
                            }.getOrElse { friendlyError(it) })
                        }
                    }) { androidx.compose.material3.Text(if (on) "📲 Relay to phone: ON (tap to stop)" else "📲 Relay to phone (server deletes its copy once the phone has it)") }
                }
                androidx.compose.material3.TextButton(onClick = { menu = null; confirm = a }) { androidx.compose.material3.Text("Delete…", color = Bad) }
            } }, confirmButton = {}, dismissButton = { androidx.compose.material3.TextButton(onClick = { menu = null }) { androidx.compose.material3.Text("Close") } })
    }
    confirm?.let { a ->
        androidx.compose.material3.AlertDialog(onDismissRequest = { confirm = null }, title = { androidx.compose.material3.Text("Delete “${a.optString("title").take(60)}”?") },
            text = { androidx.compose.material3.Text("Its episodes go to the TV folder's trash on the server (they can be put back from the PC), " +
                "downloads still running for it are cancelled, and Sonarr stops getting it.") },
            confirmButton = { androidx.compose.material3.TextButton(onClick = {
                confirm = null
                scope.launch {
                    onDone(runCatching { Repo.animeRemove(id, a.optInt("id")); "Deleted ${a.optString("title")}" }.getOrElse { friendlyError(it) })
                }
            }) { androidx.compose.material3.Text("Delete", color = Bad) } },
            dismissButton = { androidx.compose.material3.TextButton(onClick = { confirm = null }) { androidx.compose.material3.Text("Cancel") } })
    }
    if (bulkConfirm) androidx.compose.material3.AlertDialog(onDismissRequest = { bulkConfirm = false },
        title = { androidx.compose.material3.Text("Remove ${selection.selected.size} anime?") },
        text = { androidx.compose.material3.Text("Their episodes go to the TV folder's trash on the server (they can be put back from the PC), running downloads are cancelled, and Sonarr stops getting them.") },
        confirmButton = {
            androidx.compose.material3.TextButton(onClick = {
                // Only rows with a real Sonarr id can be removed; title-keyed fallbacks would send id 0.
                val targets = items.filter { selection.isSelected(it) && it.optInt("id") > 0 }
                bulkConfirm = false
                scope.launch {
                    var ok = 0
                    for (a in targets) runCatching { Repo.animeRemove(id, a.optInt("id")) }.onSuccess { ok++ }
                    selection.clear()
                    onDone(if (ok == targets.size) "Removed $ok anime" else "Removed $ok of ${targets.size} anime")
                }
            }) { androidx.compose.material3.Text("Remove", color = Bad) }
        },
        dismissButton = { androidx.compose.material3.TextButton(onClick = { bulkConfirm = false }) { androidx.compose.material3.Text("Cancel") } })
    val hold: (JSONObject) -> Unit = { if (!selection.active) menu = it }
    // 2026-12-09 (owner: "a filter to only see the ones downloaded to the phone"): Anime › On phone
    val phoneN = phoneCopyCount(id, "Anime")
    var onPhone by androidx.compose.runtime.saveable.rememberSaveable { mutableStateOf(false) }
    var phoneStart by androidx.compose.runtime.saveable.rememberSaveable { mutableStateOf<String?>(null) }
    if (onPhone) {
        Column(Modifier.fillMaxSize()) {
            if (!LocalInHub.current) HlHeader("Homelab // Anime", "Anime")
            Row(Modifier.fillMaxWidth().padding(horizontal = 16.dp), horizontalArrangement = Arrangement.End) {
                HlChip("On phone ($phoneN)", true) { onPhone = false; phoneStart = null }
            }
            PhoneCopiesShelf(id, nav, "Anime", Modifier.weight(1f), startShow = phoneStart)
        }
        return
    }
    androidx.compose.foundation.lazy.LazyColumn(Modifier.fillMaxSize(), state = rememberNavListState("anime:feed:$id"),
        contentPadding = androidx.compose.foundation.layout.PaddingValues(bottom = 24.dp),
        verticalArrangement = Arrangement.spacedBy(18.dp)) {
        item(key = "head") {
            Column(Modifier.padding(horizontal = 16.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                if (!LocalInHub.current) HlHeader("Homelab // Anime", "Anime")
                Row(Modifier.fillMaxWidth().sideScroll(),
                    horizontalArrangement = Arrangement.spacedBy(0.dp, Alignment.End), verticalAlignment = Alignment.CenterVertically) {
                    HlChip("On phone ($phoneN)", false) { onPhone = true }
                    Spacer(Modifier.width(6.dp))
                    HlButton("🎲 Random", small = true, enabled = !randomBusy) { randomAnime() }
                    Spacer(Modifier.width(6.dp))
                    HlChip("Select", selection.active) { menu = null; if (selection.active) selection.clear() else selection.start() }
                    HlButton("Downloads", small = true) { nav.navigate("animedownloads/" + Uri.encode(id)) }
                    HlButton("Import list", small = true) { nav.navigate("mediaimport/" + Uri.encode(id)) }
                    if (!PhoneOnly.isPhone(id)) HlButton(if (showStore) "📲 Phone storage ▴" else "📲 Phone storage", small = true) { showStore = !showStore }
                }
                // 2026-12-13 (owner: "use phone as storage as a setting in manga, anime and server")
                if (showStore) PhoneStorageSwitches(id, listOf("anime"))
                randomMsg?.let { Text(it, fontSize = 12.sp, color = P.acc) }
                if (selection.active) SelectionBar(selection, items) {
                    HlButton("Remove", small = true, color = Bad) { bulkConfirm = true }
                }
                msg?.takeIf { it.isNotBlank() }?.let { Text(it, fontSize = 12.sp, color = P.acc) }
                SearchLauncher("Search anime") { nav.navigate("search/${Uri.encode(id)}/anime") }
            }
        }
        // 2026-12-14 (owner: "make the anime on phone appear like normal"): what this phone holds, as posters, at the top -
        // also while Sonarr isn't answering (downloads held), so the page is never just empty placeholders
        item(key = "onphone") { PhoneShowsRow(id, "Anime") { phoneStart = it; onPhone = true } }
        if (home == null) item(key = "loading") {   // 2026-11-23: the page's shape while Sonarr answers
            Column(Modifier.padding(horizontal = 16.dp), verticalArrangement = Arrangement.spacedBy(16.dp)) {
                Skeleton(Modifier.fillMaxWidth().aspectRatio(4f / 3.4f), 22.dp)
                SkeletonPosters(1)
            }
        }
        hero?.let { h -> item(key = "hero") { AnimeHero(h, open, hold) } }
        // 2026-11-23 (owner): newest episodes first - yours, then other anime that aired this week
        item(key = "new") { NewEpisodesRow(id, nav, titles) }
        item(key = "dubwait") { DubWaitingRow(id) }
        item(key = "season") { SeasonPlannerRow(id, nav) }   // 2026-12-02 (B5): this season, ranked for you   // 2026-12-02 (B3): episodes still waiting for an English dub
        if (items.isNotEmpty()) item(key = "mine") { AnimePosterRow("Your anime", items, open, hold, selection) }
        // 2026-12-17 (pick 15): your anime by the next episode to air (Sonarr's nextAiring), soonest first
        val nowIso = java.time.Instant.now().toString()
        val nextUp = items.filter { it.optString("next_airing").let { a -> a.isNotBlank() && a > nowIso } }.sortedBy { it.optString("next_airing") }
        if (nextUp.isNotEmpty()) item(key = "nextair") { AnimePosterRow("Next to air", nextUp, open, hold, selection) }
        byGenre.forEach { (g, list) -> item(key = "g:$g") { AnimePosterRow(g, list, open, hold, selection) } }
        if (home != null && items.isEmpty()) item(key = "empty") {
            EmptyArt(EmptyKind.ANIME, "No anime on your list yet", "Tap one in Popular now or search above.")
        }
    }
}

@Composable
@OptIn(androidx.compose.foundation.ExperimentalFoundationApi::class)
private fun AnimeHero(h: JSONObject, open: (JSONObject) -> Unit, hold: (JSONObject) -> Unit = {}) {
    val wide = h.optString("fanart").takeIf { it.startsWith("http") }
    // The hero is a wide card: it opens the detail page even during a selection, like Jellyfin's hero/wide cards.
    Box(Modifier.fillMaxWidth().padding(horizontal = 16.dp).clip(RoundedCornerShape(22.dp))
        .combinedClickable(onClick = { open(h) }, onLongClick = { hold(h) })) {
        ArrWebPoster(wide ?: h.optString("poster"), h.optString("title"), Modifier.fillMaxWidth().aspectRatio(4f / 3.4f), 780)
        Box(Modifier.matchParentSize().background(androidx.compose.ui.graphics.Brush.verticalGradient(
            0.35f to androidx.compose.ui.graphics.Color.Transparent, 1f to P.bg.copy(alpha = 0.96f))))
        Column(Modifier.align(Alignment.BottomStart).padding(16.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            Text(h.optString("title"), fontSize = 26.sp, lineHeight = 32.sp, fontWeight = androidx.compose.ui.text.font.FontWeight.Bold, color = P.text,
                maxLines = 2, overflow = TextOverflow.Ellipsis)
            val meta = listOfNotNull(h.optInt("year").takeIf { it > 0 }?.toString(),
                h.optJSONArray("genres").strings().filter { it != "Anime" && it != "Animation" }.take(3).joinToString(" • ").takeIf { it.isNotBlank() },
                h.optDouble("rating", 0.0).takeIf { it > 0 }?.let { "★ %.1f".format(it) }).joinToString("   ")
            if (meta.isNotBlank()) Text(meta, fontSize = 12.sp, color = P.mute)
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                HlButton(if (h.optBoolean("has_file")) "▶  Episodes" else "Looking for episodes", fill = true) { open(h) }
                HlButton("ⓘ  Info") { open(h) }
            }
        }
    }
}

@Composable
@OptIn(androidx.compose.foundation.ExperimentalFoundationApi::class)
private fun AnimePosterRow(title: String, list: List<JSONObject>, open: (JSONObject) -> Unit,
                           hold: (JSONObject) -> Unit = {}, selection: SelectionState<JSONObject>) {
    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Text(title, fontSize = 17.sp, fontWeight = androidx.compose.ui.text.font.FontWeight.SemiBold, color = P.text,
            modifier = Modifier.padding(horizontal = 16.dp))
        androidx.compose.foundation.lazy.LazyRow(contentPadding = androidx.compose.foundation.layout.PaddingValues(horizontal = 14.dp),
            horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            itemsSafe(list, key = { title + it.optString("id") }) { a ->
                Box {
                    ArrWebPoster(a.optString("poster"), a.optString("title"),
                        Modifier.width(112.dp).aspectRatio(2f / 3f).clip(RoundedCornerShape(10.dp))
                            .selectionClickable(selection, a, onClick = { open(a) }, onLongClick = { hold(a) }))
                    if (selection.active) SelectionBadge(selection.isSelected(a),
                        Modifier.align(Alignment.TopStart).padding(4.dp))
                }
            }
        }
    }
}


/** Only episodes already on the server belong in "New episodes" (owner 2026-11-29); the rest stay under
 *  Downloads / Partials. The not-followed "airing" rows moved to Search > New anime, so they are ignored here. */
internal fun downloadedNewEpisodes(data: JSONObject?, titles: MediaTitles): List<JSONObject> =
    MediaSplit.withinAnime(data?.optJSONArray("mine").objects(), titles).filter { it.optBoolean("has_file") }

@Composable
private fun NewEpisodesRow(id: String, nav: NavHostController, titles: MediaTitles) {
    var data by remember { mutableStateOf<JSONObject?>(null) }
    LaunchedEffect(id) { data = runCatching { Repo.animeNew(id) }.getOrNull() }
    val mine = downloadedNewEpisodes(data, titles)
    if (mine.isEmpty()) return   // hide the whole section rather than showing an empty poster row
    fun ago(iso: String): String = runCatching {
        val t = java.time.Instant.parse(iso).toEpochMilli(); val d = (System.currentTimeMillis() - t) / 86_400_000
        if (d <= 0) "today" else if (d == 1L) "yesterday" else "$d days ago"
    }.getOrDefault("")
    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Text("New episodes", fontSize = 17.sp, fontWeight = androidx.compose.ui.text.font.FontWeight.SemiBold, color = P.text,
            modifier = Modifier.padding(horizontal = 16.dp))
        androidx.compose.foundation.lazy.LazyRow(contentPadding = androidx.compose.foundation.layout.PaddingValues(horizontal = 14.dp),
            horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            itemsSafe(mine, key = { "m:" + it.optString("title") }) { e ->
                Column(Modifier.width(112.dp).clickable {
                    val key = e.optInt("tvdb").takeIf { it > 0 }?.toString() ?: e.optString("title")
                    nav.navigate("mediadata/${Uri.encode(id)}/sonarr/${Uri.encode(key)}?anime=1")
                }) {
                    Box {
                        ArrWebPoster(e.optString("poster"), e.optString("title"), Modifier.fillMaxWidth().aspectRatio(2f / 3f).clip(RoundedCornerShape(10.dp)))
                        Text(if (e.optBoolean("aired_only")) "new" else "✓ ready", fontSize = 10.sp, color = androidx.compose.ui.graphics.Color.White,
                            modifier = Modifier.align(Alignment.BottomStart).padding(5.dp).clip(RoundedCornerShape(6.dp))
                                .background(P.good).padding(horizontal = 5.dp, vertical = 1.dp))
                    }
                    Text(e.optString("title"), fontSize = 11.5.sp, maxLines = 1, overflow = TextOverflow.Ellipsis, color = P.text)
                    Lbl((if (e.optBoolean("aired_only")) "Ep ${e.optInt("episode")}" else "S${e.optInt("season")}E${e.optInt("episode")}") + " · ${ago(e.optString("aired"))}")
                }
            }
        }
    }
}
