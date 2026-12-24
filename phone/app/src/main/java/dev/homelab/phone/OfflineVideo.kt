package dev.homelab.phone

import android.net.Uri
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.setValue
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController

/** Film/series/anime copies that play without the server. Jellyfin keeps them under `jf`; the file library
 *  uses `movies`. Only finished copies are shown - a half-downloaded file would fail at frame one. */
internal val OFFLINE_VIDEO_KINDS = setOf("jf", "movies", "pt")   // pt = a finished phone torrent (2026-12-13)

internal fun offlineVideos(entries: List<OfflineEntry>, server: String): List<OfflineEntry> =
    (entries + runCatching { PhoneTorrents.videoEntries(Repo.app) }.getOrDefault(emptyList())).filter { e -> (e.server == server || PhoneOnly.isPhone(server)) && e.state == "done" && e.kind in OFFLINE_VIDEO_KINDS }
        .distinctBy { it.id }

/**
 * The server can't be reached (or "This phone" mode): the copies kept on this phone. 2026-12-13 (owner: "when offline I
 * could see my downloaded animes but couldn't delete; make them show up as normal, like the mangas"): this is now the same
 * grouped "On phone" view the Films / Series / Anime pages use (PhoneCopiesShelf: one panel per show, Play, remove one
 * episode or the whole show), with a chip per kind - the old flat list had Play only.
 */
@Composable
fun OfflineVideoShelf(id: String, nav: NavHostController, title: String = "On this phone", reason: String? = null) {
    var want by androidx.compose.runtime.saveable.rememberSaveable(id) {
        androidx.compose.runtime.mutableStateOf(when { title.contains("Anime") -> "Anime"; title.contains("Series") -> "Series"; else -> "Film" })
    }
    Column(Modifier.fillMaxSize()) {
        HlBackHeader(title, { nav.popBackStack() }, kicker = "LIBRARY // OFFLINE")
        Column(Modifier.padding(horizontal = 16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text(reason ?: "No connection to the server - showing videos kept on this phone.", fontSize = 13.sp, color = ThemeState.palette.acc)
            ChipRow { listOf("Anime", "Series", "Film").forEach { k -> HlChip(if (k == "Film") "Films" else k, want == k) { want = k } } }
        }
        PhoneCopiesShelf(id, nav, want)
    }
}

/** What a phone download is, for Transfers and the "On phone" filters: Manga, Anime, Series, Film, Book, Audiobook…
 *  Episodes are told apart by how they were queued (folder "anime" / "series") and otherwise by the server's anime/series
 *  title split; a Jellyfin item without " · " in its title is a film. */
internal fun phoneKind(ctx: android.content.Context, e: OfflineEntry, titles: MediaTitles): String = when (e.kind) {
    "manga" -> "Manga"
    "jf" -> {
        val f = OfflineMedia.folderOf(ctx, e.key)
        val show = e.title.substringBefore(" · ")
        when {
            f == "film" -> "Film"
            f == "anime" || MediaSplit.isAnime(show, titles) -> "Anime"
            f == "series" || MediaSplit.isSeries(show, titles) -> "Series"
            " · " !in e.title -> "Film"
            else -> "Episode"
        }
    }
    "movies" -> "Film"
    "pt" -> PhoneTorrents.videoLabel(ctx, e.id)
    "books" -> "Book"
    "audiobook", "audio" -> "Audiobook"
    else -> e.kind.replaceFirstChar { it.uppercase() }
}

/** The server's anime/series title split for these servers (the Away mirror answers it with no connection). */
@Composable
internal fun rememberMediaTitles(servers: List<String>): MediaTitles {
    var titles by remember { androidx.compose.runtime.mutableStateOf(MediaTitles()) }
    androidx.compose.runtime.LaunchedEffect(servers) {
        servers.distinct().forEach { s ->
            runCatching { Repo.mediaSplit(s) }.getOrNull()?.let { r -> val t = MediaSplit.parse(r); titles = MediaTitles(titles.anime + t.anime, titles.series + t.series) }
        }
    }
    return titles
}

/** How many [want] ("Film" / "Series" / "Anime") copies this phone holds for server [id] - for the "On phone (N)" chip. */
@Composable
internal fun phoneCopyCount(id: String, want: String): Int {
    val ctx = LocalContext.current
    val tick by OfflineMedia.changes.collectAsState()
    val titles = rememberMediaTitles(listOf(id))
    return remember(tick, titles, id, want) { offlineVideos(OfflineMedia.all(ctx), id).count { phoneKind(ctx, it, titles) == want } }
}

/** 2026-12-14 (owner: "make the anime on phone appear like normal, not just a list"): cover art for a show kept on the
 *  phone. Anime covers come from AniList by title (remembered on the phone, so they show offline after the first look);
 *  films and series use the Jellyfin image of the copy itself. A blank answer is remembered too, so a show with no match
 *  isn't searched again on every visit. */
internal object ShowArt {
    private val prefs by lazy { Repo.app.getSharedPreferences("showart", android.content.Context.MODE_PRIVATE) }
    private val mem = java.util.concurrent.ConcurrentHashMap<String, String>()
    private fun key(show: String) = MangaOpen.norm(show)
    fun peek(show: String): String? = mem[key(show)] ?: prefs.getString(key(show), null)?.also { mem[key(show)] = it }
    suspend fun anime(show: String): String? {
        peek(show)?.let { return it.ifBlank { null } }
        val hits = runCatching { PhoneAnime.search(show.replace(Regex("\\s*\\(\\d{4}\\)$"), "")) }.getOrNull() ?: return null   // offline: ask again later
        val want = key(show)
        val best = hits.firstOrNull { key(it.optString("title")) == want } ?: hits.firstOrNull()
        val url = best?.optString("poster").orEmpty()
        mem[key(show)] = url
        prefs.edit().putString(key(show), url).apply()
        return url.ifBlank { null }
    }
}

/** A show's cover kept on the phone: AniList art for anime, the Jellyfin image otherwise, the episode count on top. */
@Composable
internal fun ShowCover(id: String, show: String, eps: List<OfflineEntry>, want: String, modifier: Modifier) {
    val p = ThemeState.palette
    var art by androidx.compose.runtime.remember(show) { androidx.compose.runtime.mutableStateOf(if (want == "Anime") ShowArt.peek(show)?.ifBlank { null } else null) }
    if (want == "Anime" && art == null) androidx.compose.runtime.LaunchedEffect(show) { art = ShowArt.anime(show) }
    val jfCopy = eps.firstOrNull { it.kind == "jf" }
    androidx.compose.foundation.layout.Box(modifier) {
        val shape = Modifier.fillMaxWidth().aspectRatio(2f / 3f)
        when {
            art != null -> ArrWebPoster(art!!, show, shape)
            jfCopy != null && !PhoneOnly.isPhone(id) -> Poster(id, org.json.JSONObject().put("name", show).put("image", "/v1/jellyfin/image/${jfCopy.id}"), shape)
            else -> ArrWebPoster("", show, shape)
        }
        if (want != "Film") Text("${eps.size}", fontSize = 11.sp, color = p.bg, fontWeight = androidx.compose.ui.text.font.FontWeight.Bold,
            modifier = Modifier.align(androidx.compose.ui.Alignment.TopEnd).padding(5.dp)
                .background(p.acc, androidx.compose.foundation.shape.RoundedCornerShape(8.dp)).padding(horizontal = 6.dp, vertical = 1.dp))
    }
}

/** One show kept on the phone as a library tile: cover and title. */
@Composable
internal fun PhoneShowTile(id: String, show: String, eps: List<OfflineEntry>, want: String, modifier: Modifier, onClick: () -> Unit) {
    Column(modifier.clickable(onClick = onClick), verticalArrangement = Arrangement.spacedBy(4.dp)) {
        ShowCover(id, show, eps, want, Modifier.fillMaxWidth())
        Text(show, fontSize = 12.sp, color = ThemeState.palette.text, maxLines = 2, overflow = androidx.compose.ui.text.style.TextOverflow.Ellipsis,
            fontWeight = androidx.compose.ui.text.font.FontWeight.SemiBold)
    }
}

/** The phone's copies of [want] grouped by show, sorted by name (films: one per title). */
internal fun phoneShows(ctx: android.content.Context, id: String, want: String, titles: MediaTitles): List<Pair<String, List<OfflineEntry>>> =
    offlineVideos(OfflineMedia.all(ctx), id).filter { phoneKind(ctx, it, titles) == want }
        .groupBy { if (want == "Film") it.title else it.title.substringBefore(" · ") }.toList().sortedBy { it.first.lowercase() }

/** "On this phone" poster row for the Anime / Series main pages - shows even when Sonarr or the server isn't answering. */
@Composable
internal fun PhoneShowsRow(id: String, want: String, onOpen: (String) -> Unit) {
    val ctx = LocalContext.current
    val tick by OfflineMedia.changes.collectAsState()
    val titles = rememberMediaTitles(listOf(id))
    val shows = remember(tick, titles, id, want) { phoneShows(ctx, id, want, titles) }
    if (shows.isEmpty()) return
    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Text("On this phone · ${shows.size}", fontSize = 17.sp, fontWeight = androidx.compose.ui.text.font.FontWeight.SemiBold,
            color = ThemeState.palette.text, modifier = Modifier.padding(horizontal = 16.dp))
        androidx.compose.foundation.lazy.LazyRow(contentPadding = androidx.compose.foundation.layout.PaddingValues(horizontal = 14.dp),
            horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            items(shows, key = { "ps" + it.first }) { (show, eps) ->
                PhoneShowTile(id, show, eps, want, Modifier.width(112.dp)) { onOpen(show) }
            }
        }
    }
}

/**
 * 2026-12-09 (owner: "add a filter to series, anime and movies to only see the ones downloaded to the phone"): the
 * Films / Series / Anime pages' "On phone" view. 2026-12-14 (owner: "make the anime on phone appear like normal and not
 * just a list"): a poster grid like the rest of the library; tapping a show opens its page - cover, Play next, Remove
 * all, a chip per season and its episodes with Play / remove (the server keeps its files).
 */
@Composable
internal fun PhoneCopiesShelf(id: String, nav: NavHostController, want: String, modifier: Modifier = Modifier, startShow: String? = null) {
    val ctx = LocalContext.current
    val tick by OfflineMedia.changes.collectAsState()
    val titles = rememberMediaTitles(listOf(id))
    val confirm = rememberConfirm()
    val groups = remember(tick, titles, id, want) { phoneShows(ctx, id, want, titles) }
    val rows = groups.flatMap { it.second }
    var openShow by androidx.compose.runtime.saveable.rememberSaveable(id, want) { androidx.compose.runtime.mutableStateOf(startShow) }
    val p = ThemeState.palette
    fun play(e: OfflineEntry) = nav.navigate("jfplay/${Uri.encode(id)}/${Uri.encode(e.id)}?start=0")
    val open = groups.firstOrNull { it.first == openShow }
    if (open != null && want != "Film") {
        androidx.activity.compose.BackHandler { openShow = null }
        val (show, eps) = open
        fun season(e: OfflineEntry) = Regex("S(\\d+)E\\d+").find(e.title)?.groupValues?.get(1)?.toIntOrNull() ?: 0
        val seasons = eps.map(::season).distinct().sorted()
        var pick by androidx.compose.runtime.saveable.rememberSaveable(show) { androidx.compose.runtime.mutableStateOf(seasons.lastOrNull() ?: 0) }
        val shown = eps.filter { seasons.size < 2 || season(it) == pick }
            .sortedWith(compareBy({ season(it) }, { OfflineMedia.order(ctx, it.key) }, { it.title }))
        LazyColumn(modifier.fillMaxSize(), contentPadding = androidx.compose.foundation.layout.PaddingValues(16.dp, 4.dp, 16.dp, 24.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp)) {
            item(key = "head") {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    HlButton("‹ All ${want.lowercase()} on this phone", small = true) { openShow = null }
                    Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                        ShowCover(id, show, eps, want, Modifier.width(120.dp))
                        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                            Text(show, color = p.text, fontSize = 20.sp, fontWeight = androidx.compose.ui.text.font.FontWeight.Bold, maxLines = 3)
                            Lbl("${eps.size} episode(s) · ${bytesLabel(eps.sumOf { it.size })} on this phone", mono = true)
                            HlButton("▶ Play", small = true) { (shown.firstOrNull() ?: eps.first()).let(::play) }
                            // 2026-12-17 (phone-only pick 6): with no server there is nothing to stream from, so the phone's
                            // own screen goes to the TV (Android's Cast / Smart View), then ▶ Play
                            HlButton("Cast to TV", small = true) { castScreen(ctx) }
                            // 2026-12-14: every episode of the show - what's on the phone, what's missing (⬇ Get), what airs next
                            if (!PhoneOnly.isPhone(id)) HlButton("All episodes ›", small = true) {
                                nav.navigate("mediadata/${Uri.encode(id)}/sonarr/${Uri.encode(show)}?anime=${if (want == "Anime") 1 else 0}")
                            }
                            HlButton("Remove all", small = true, color = Bad) {
                                confirm.ask("Remove all ${eps.size} episode(s) of $show from this phone? The server keeps its files.") {
                                    OfflineBulk.remove(ctx, eps.map { it.key }); openShow = null
                                }
                            }
                        }
                    }
                    if (seasons.size > 1) ChipRow { seasons.forEach { s -> HlChip(if (s == 0) "Other" else "Season $s", pick == s) { pick = s } } }
                }
            }
            items(shown, key = { "e" + it.key }) { e ->
                Panel(onClick = { play(e) }) {
                    Row(Modifier.fillMaxWidth(), verticalAlignment = androidx.compose.ui.Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        Column(Modifier.weight(1f)) {
                            Text(e.title.substringAfter(" · "), color = p.text, fontSize = 14.sp, maxLines = 2)
                            Lbl(bytesLabel(e.size), mono = true)
                        }
                        HlButton("▶", small = true) { play(e) }
                        HlButton("✕", small = true, color = Bad) { OfflineMedia.remove(ctx, e.key) }
                    }
                }
            }
        }
        return
    }
    androidx.compose.foundation.lazy.grid.LazyVerticalGrid(androidx.compose.foundation.lazy.grid.GridCells.Adaptive(108.dp),
        modifier.fillMaxSize(), contentPadding = androidx.compose.foundation.layout.PaddingValues(16.dp, 4.dp, 16.dp, 24.dp),
        horizontalArrangement = Arrangement.spacedBy(10.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
        item(key = "sum", span = { androidx.compose.foundation.lazy.grid.GridItemSpan(maxLineSpan) }) {
            if (rows.isEmpty()) EmptyArt(when (want) { "Anime" -> EmptyKind.ANIME; "Series" -> EmptyKind.SERIES; else -> EmptyKind.FILM },
                "No ${want.lowercase()} on this phone yet", if (want == "Film") "Open a film and tap “Keep on phone”." else "Open a show and tap ⤓ on a season or episode.")
            else Lbl("${groups.size} ${if (want == "Film") "films" else "shows"} · ${rows.size} file(s) · ${bytesLabel(rows.sumOf { it.size })} on this phone", mono = true)
        }
        items(groups.size, key = { "g" + groups[it].first }) { i ->
            val (show, eps) = groups[i]
            androidx.compose.foundation.layout.Box {
                PhoneShowTile(id, show, eps, want, Modifier.fillMaxWidth()) {
                    if (want == "Film") play(eps.first()) else openShow = show
                }
                if (want == "Film") HlButton("✕", small = true, color = Bad, modifier = Modifier.align(androidx.compose.ui.Alignment.TopStart)) {
                    confirm.ask("Remove $show from this phone? The server keeps the file.") { OfflineBulk.remove(ctx, eps.map { it.key }) }
                }
            }
        }
    }
}

/** 2026-12-09 (owner pick 24, "next episode pops up like Netflix"): with no server the player had no next episode, so
 *  the card never showed for phone copies. The next one is the same show's next finished copy on this phone, in the
 *  order they were queued (the season / series buttons queue them in episode order); titles break ties. */
internal fun nextPhoneCopy(ctx: android.content.Context, server: String, iid: String): OfflineEntry? {
    val all = offlineVideos(OfflineMedia.all(ctx), server)
    val cur = all.firstOrNull { it.id == iid } ?: return null
    if (" · " !in cur.title) return null
    val show = cur.title.substringBefore(" · ")
    val same = all.filter { it.title.substringBefore(" · ") == show }
        .sortedWith(compareBy({ OfflineMedia.order(ctx, it.key) }, { it.title }))
    val i = same.indexOfFirst { it.id == iid }
    return same.getOrNull(i + 1)
}


/** Opens Android's screen casting (Cast / Smart View / Wireless display) - works with any TV the phone can mirror to. */
internal fun castScreen(ctx: android.content.Context) {
    val tries = listOf(android.provider.Settings.ACTION_CAST_SETTINGS, "android.settings.WIFI_DISPLAY_SETTINGS",
        "com.samsung.android.smartmirroring.SMART_VIEW")
    for (a in tries) {
        if (runCatching { ctx.startActivity(android.content.Intent(a).addFlags(android.content.Intent.FLAG_ACTIVITY_NEW_TASK)) }.isSuccess) {
            android.widget.Toast.makeText(ctx, "Pick your TV, then come back and press Play", android.widget.Toast.LENGTH_LONG).show()
            return
        }
    }
    android.widget.Toast.makeText(ctx, "This phone has no screen casting - use the quick settings tile", android.widget.Toast.LENGTH_LONG).show()
}
