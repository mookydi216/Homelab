package dev.homelab.phone

import android.net.Uri
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.OutlinedTextField
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import org.json.JSONObject

/**
 * The search screen (owner request 2026-11-23, like a streaming app's): tapping a page's search bar opens this
 * screen. With nothing typed it shows "Recommended for you" (from what you have and like) and "Popular now"; typing
 * swaps them for the results. kind: movies | tv | anime | books | manga.
 */
@Composable
fun SearchScreen(id: String, kind: String, nav: NavHostController) {
    val P = ThemeState.palette
    var typing by rememberSaveable { mutableStateOf("") }
    var pick by remember { mutableStateOf<PopularItem?>(null) }
    pick?.let { p -> PopularDialog(id, p) { pick = null } }
    // 2026-11-26: the Series search must not leak anime from Jellyfin, Sonarr or Prowlarr. Anime search needs
    // the other half of the same list so ordinary series cannot be added from its catalogue results.
    var titles by remember(id, kind) { mutableStateOf(MediaTitles()) }
    LaunchedEffect(id, kind) {
        titles = if (kind == "tv" || kind == "anime")
            MediaSplit.parse(runCatching { Repo.mediaSplit(id) }.getOrNull()) else MediaTitles()
    }
    val enc = Uri.encode(id)
    Column(Modifier.fillMaxSize().statusBarsPadding()) {
        Row(Modifier.fillMaxWidth().padding(start = 8.dp, end = 16.dp, top = 8.dp, bottom = 4.dp), verticalAlignment = Alignment.CenterVertically) {
            Text("‹", fontSize = 30.sp, lineHeight = 37.sp, color = P.text, modifier = Modifier.clip(CircleShape).clickable { nav.popBackStack() }.padding(horizontal = 14.dp))
            Text("Search", fontSize = 26.sp, lineHeight = 32.sp, fontWeight = FontWeight.Bold, color = P.text)
            Spacer(Modifier.weight(1f))
            Lbl(when (kind) { "movies" -> "Films"; "tv" -> "Series"; "anime" -> "Anime"; "books" -> "Books"; else -> "Manga" })
        }
        Column(Modifier.weight(1f).verticalScroll(rememberScrollState()).padding(horizontal = 16.dp).padding(bottom = 24.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp)) {
            when (kind) {
                "movies", "tv" -> {
                    var q by remember { mutableStateOf("") }
                    var local by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
                    TakeRecentSearch { q = it }
                    LaunchedEffect(q) {
                        typing = q
                        if (q.trim().length < 2) { local = emptyList(); return@LaunchedEffect }
                        delay(250)
                        local = attempt { Repo.jfItems(id, "", q.trim(), if (kind == "tv") "Series" else "Movie", 0, "SortName")?.optJSONArray("items").objects() }
                            .getOrDefault(emptyList())
                    }
                    UnifiedMediaSearch(id, q, { q = it }, local, { nav.navigate("jfdetail/$enc/${Uri.encode(it.optString("id"))}") }, {},
                        onOpenHit = { h -> nav.navigate("mediadata/$enc/${h.app}/${Uri.encode(h.title)}") }, autoFocus = true,
                        seriesContext = kind == "tv", titles = titles)
                }
                "anime" -> {
                    var home by remember { mutableStateOf<JSONObject?>(null) }
                    LaunchedEffect(id) { home = runCatching { Repo.animeHome(id) }.getOrNull() }
                    UnifiedAnimeSearch(id, home?.optJSONArray("items").objects(), home?.optJSONArray("queue").objects(),
                        home?.optJSONArray("recent").objects(), downloadsOnly = false, titles = titles, onDone = {},
                        onOpen = { hit -> nav.navigate("mediadata/$enc/sonarr/${Uri.encode(hit.tvdb.takeIf { it > 0 }?.toString() ?: hit.title)}?anime=1") },
                        autoFocus = true, onTyping = { typing = it })
                }
                "books" -> {
                    var local by remember { mutableStateOf<List<LibItem>>(emptyList()) }
                    suspend fun refreshLocal() {
                        local = runCatching { Repo.libraryList(id, "books").map(LibItem::of) }.getOrDefault(emptyList())
                    }
                    LaunchedEffect(id) { refreshLocal() }
                    // 2026-11-26: a long-press action can rename/move/delete a book; reload the shelf after it.
                    UnifiedBookSearch(id, local, nav, ::refreshLocal, autoFocus = true, onTyping = { typing = it })
                }
                else -> MangaSearchPart(id, nav) { typing = it }
            }
            RememberSearch(kind, typing)
            if (typing.trim().length < 2) { RecentSearches(kind); Suggestions(id, kind, nav) { pick = it } }
            else OnPhoneResults(id, typing.trim(), nav)
        }
    }
}

/** 2026-12-17 (phone-only pick 9): what is kept on this phone, found with no server and no internet. */
@Composable
private fun OnPhoneResults(id: String, q: String, nav: NavHostController) {
    val ctx = androidx.compose.ui.platform.LocalContext.current
    val tick by OfflineMedia.changes.collectAsState()
    val hits = remember(q, tick) {
        val words = q.lowercase().split(' ').filter { it.isNotBlank() }
        fun match(t: String) = t.lowercase().let { l -> words.all { it in l } }
        val media = OfflineMedia.all(ctx).filter { it.state == "done" && match(it.title + " " + OfflineMedia.folderOf(ctx, it.key)) }
            .map { Triple(it.title, it.kind, it.size) }
        val books = OfflineBooks.list(ctx, id).filter { match(it.title + " " + it.folder) }
            .map { Triple(listOf(it.folder, it.title).filter(String::isNotBlank).joinToString(" · "), if (OfflineBooks.isManga(ctx, id, it)) "manga" else "books", it.size) }
        (media + books).distinctBy { it.first }.take(30)
    }
    if (hits.isEmpty()) return
    GroupLbl("On this phone · ${hits.size}")
    Panel {
        hits.forEach { (title, kind, size) ->
            Row(Modifier.fillMaxWidth().clickable {
                nav.navigate(if (kind == "jf" || kind == "movies") "offlinevideo/${Uri.encode(id)}" else "downloaded")
            }.padding(vertical = 6.dp), verticalAlignment = Alignment.CenterVertically) {
                Text(title, fontSize = 13.sp, maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f))
                Lbl(when (kind) { "jf" -> "video"; "manga" -> "manga"; "books" -> "book"; else -> kind } + " · " + bytesLabel(size))
            }
        }
    }
}

/** A page's search bar: looks like one, opens the search screen. */
@Composable
fun SearchLauncher(hint: String, onOpen: () -> Unit) {
    val P = ThemeState.palette
    Row(Modifier.fillMaxWidth().clip(RoundedCornerShape(26.dp)).background(P.surf.copy(alpha = .55f)).border(1.dp, P.mute.copy(alpha = 0.2f), RoundedCornerShape(26.dp))
        .clickable(onClick = onOpen).padding(horizontal = 14.dp, vertical = 14.dp), verticalAlignment = Alignment.CenterVertically) {
        LineIcon("M4 10a6 6 0 1 0 12 0a6 6 0 1 0 -12 0M15 15l5 5", ThemeState.palette.mute, 18.dp, 24f)   // 2026-12-08: no emoji
        Spacer(Modifier.width(10.dp))
        Text(hint, fontSize = 15.sp, color = P.mute, maxLines = 1, overflow = TextOverflow.Ellipsis)
    }
}

private val NOT_WORD = Regex("[^a-z0-9]+")
private fun plainTitle(t: String) = t.lowercase().replace(NOT_WORD, " ").trim()

/** One result per series (2026-12-17): a row joins a group when ANY of its names (title + MangaDex's other names)
 *  matches any name already in that group ("Kirara Hoshikita Wants to Shine!" = "Hoshikita Kirara wa Kiramekitai!").
 *  Exact titles first, then MangaDex's order, then the other sites. */
internal fun groupManga(q: String, online: List<JSONObject>, extras: List<JSONObject>): List<List<JSONObject>> {
    val wanted = plainTitle(q)
    val groups = LinkedHashMap<String, MutableList<JSONObject>>()
    val nameToGroup = HashMap<String, String>()
    (extras.filter { plainTitle(it.optString("title")) == wanted } + online + extras).forEach { r ->
        val title = plainTitle(r.optString("title"))
        val names = (listOf(title) + r.optJSONArray("names").strings().map(::plainTitle)).filter { it.length >= 3 }.toSet()
        val key = names.firstNotNullOfOrNull { nameToGroup[it] } ?: title.ifBlank { r.optString("id") }
        names.forEach { nameToGroup.putIfAbsent(it, key) }
        groups.getOrPut(key) { mutableListOf() }.let { g -> if (g.none { it.optString("id") == r.optString("id") }) g += r }
    }
    return groups.values.toList()
}

@Composable
private fun MangaSearchPart(id: String, nav: NavHostController, onTyping: (String) -> Unit) {
    val P = ThemeState.palette
    // 2026-12-04 (owner): opening a manga must not lose the search. The query survives opening details / "Follow &
    // download" and coming Back, so the same list (yours + MangaDex) returns with the same search text.
    var q by rememberSaveable { mutableStateOf("") }
    var mine by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var online by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var extras by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var busy by remember { mutableStateOf(false) }
    var failed by remember { mutableStateOf(false) }
    val focus = remember { FocusRequester() }
    LaunchedEffect(Unit) { runCatching { focus.requestFocus() } }
    LaunchedEffect(id) { mine = runCatching { Repo.mangaLibrary(id)?.optJSONArray("series").objects() }.getOrDefault(emptyList()) }
    TakeRecentSearch { q = it }
    LaunchedEffect(q) {
        onTyping(q)
        val term = q.trim()
        if (term.length < 2) { online = emptyList(); extras = emptyList(); busy = false; return@LaunchedEffect }
        delay(350); busy = true; failed = false
        // 2026-12-06 (owner: "very slow", "make the search go through the phone"): MangaDex is asked by the phone
        // itself and shows at once; the server's other catalogs (Weeb Central, MangaKatana, ...) join when they answer.
        kotlinx.coroutines.coroutineScope {
            val a = launch { online = attempt { PhoneManga.search(term) }.getOrNull() ?: emptyList<JSONObject>().also { failed = true } }
            val b = launch { extras = attempt { Repo.mangaSearchExtras(id, term) }.getOrDefault(emptyList()) }
            a.join(); b.join()
        }
        busy = false
    }
    OutlinedTextField(q, { q = it }, singleLine = true, label = { Text("Search manga — yours first, then online") },
        trailingIcon = { if (busy) Text("…") else if (q.isNotEmpty()) ClearX { q = "" } }, modifier = Modifier.fillMaxWidth().focusRequester(focus))
    if (q.trim().length >= 2) {
        val hits = remember(q, mine) { mine.filter { Fuzzy.matches(q, it.optString("title")) || Fuzzy.matches(q, it.optString("title_en")) } }
        if (hits.isNotEmpty()) GroupLbl("Yours")
        hits.take(10).forEach { s -> MangaRow(id, s.optString("id"), s.optString("title"), "${s.optInt("chapters")} chapters saved", nav,
            english = s.optString("title_en").takeIf { !it.equals(s.optString("title"), true) }.orEmpty()) }
        // 2026-12-06 (owner: "join MangaDex and all other sites into one"): one Online list, one row per series; the row
        // names every site that has it.
        val groups = remember(q, online, extras) { groupManga(q, online, extras) }
        if (groups.isNotEmpty()) GroupLbl("Online")
        groups.take(30).forEach { g ->
            val main = g.firstOrNull { it.optString("cover").isNotBlank() } ?: g.first()
            val sites = g.map { it.optString("source_name").ifBlank { "MangaDex" } }.distinct()
            val sub = (listOf(sites.take(2).joinToString(" · ") + if (sites.size > 2) " +${sites.size - 2}" else "") +
                listOf(main.optString("year"), main.optString("status"))).filter { it.isNotBlank() }.joinToString(" · ")
            val named = g.firstOrNull { it.optString("title_top").isNotBlank() }
            MangaRow(id, g.first().optString("id"), named?.optString("title_top") ?: main.optString("title"), sub, nav,
                coverUrl = main.optString("cover"), english = named?.optString("title_sub").orEmpty())
        }
        if (!busy && hits.isEmpty() && online.isEmpty() && extras.isEmpty())
            EmptyArt(if (failed) EmptyKind.CLOUD else EmptyKind.SEARCH, if (failed) "No answer" else "Nothing called “$q”",
                if (failed) "The manga sites and your server did not answer. Check the connection." else "Try the Japanese or English title.")
    }
}

@Composable
private fun MangaRow(id: String, mid: String, title: String, sub: String, nav: NavHostController, coverUrl: String = "", english: String = "") {
    Row(Modifier.fillMaxWidth().clickable { nav.navigate("mangadetail/${Uri.encode(id)}/${Uri.encode(mid)}") }.padding(vertical = 6.dp),
        verticalAlignment = Alignment.CenterVertically) {
        if (coverUrl.isNotBlank()) ArrWebPoster(coverUrl, title, Modifier.width(48.dp).aspectRatio(2f / 3f))
        else MangaCover(id, mid, title, Modifier.width(48.dp))
        Spacer(Modifier.width(10.dp))
        Column(Modifier.weight(1f)) {
            Text(title, fontSize = 14.sp, maxLines = 2, overflow = TextOverflow.Ellipsis)
            if (english.isNotBlank()) Text(english, fontSize = 12.sp, fontWeight = FontWeight.Light, color = ThemeState.palette.mute,
                maxLines = 2, overflow = TextOverflow.Ellipsis)
            if (sub.isNotBlank()) Lbl(sub)
        }
    }
}

/** One suggestion: what the rows and tiles show, and what a tap does. */
private data class Sugg(val title: String, val sub: String, val poster: String, val mangaId: String = "", val open: () -> Unit)

/** "Ep 5 · 2 days ago" for a newly airing anime, or its genres when AniList has no airing time. */
internal fun animeNewSub(o: JSONObject, nowMs: Long = System.currentTimeMillis()): String {
    val ep = o.optInt("episode")
    val aired = o.optLong("aired")
    val ago = if (aired > 0) {
        val d = (nowMs / 1000 - aired) / 86_400
        if (d <= 0) "today" else if (d == 1L) "yesterday" else "$d days ago"
    } else ""
    if (ep > 0 && ago.isNotBlank()) return "Ep $ep · $ago"
    return o.optJSONArray("genres").strings().filter { it.isNotBlank() }.take(2).joinToString(" · ")
}

@Composable
private fun Suggestions(id: String, kind: String, nav: NavHostController, onPick: (PopularItem) -> Unit) {
    val enc = Uri.encode(id)
    var forYou by remember(kind) { mutableStateOf<List<Sugg>?>(null) }
    var popular by remember(kind) { mutableStateOf<List<Sugg>>(emptyList()) }
    // 2026-11-29 (owner): a third section on anime searches only - newly airing anime this season.
    var newAnime by remember(kind) { mutableStateOf<List<Sugg>?>(null) }
    LaunchedEffect(id, kind) {
        when (kind) {
            "movies", "tv", "anime" -> {
                forYou = loadForYou(id, kind, nav, onPick, 12)
                popular = runCatching { Repo.arrPopular(id, kind)?.optJSONArray("items").objects() }.getOrDefault(emptyList()).map { o ->
                    val p = PopularItem.from(o, kind)
                    Sugg(p.title, if (p.year > 0) "${p.year}" else "", p.poster) { onPick(p) }
                }
                newAnime = if (kind == "anime") loadForYou(id, "anime_new", nav, onPick, 12) else null
            }
            "books" -> {
                newAnime = null
                forYou = loadForYou(id, kind, nav, onPick, 12)
                popular = runCatching { Repo.popularBooks(id)?.optJSONArray("items").objects() }.getOrDefault(emptyList()).map { o ->
                    val t = o.optString("title")
                    Sugg(t, o.optString("author"), o.optString("cover")) { nav.navigate("bookdetail/$enc/online/${Uri.encode(t)}") }
                }
            }
            else -> {
                newAnime = null
                forYou = loadForYou(id, kind, nav, onPick, 12)
                popular = runCatching { Repo.popularManga(id)?.optJSONArray("items").objects() }.getOrDefault(emptyList()).map { o ->
                    val mid = o.optString("id")
                    Sugg(o.optString("title"), o.optString("year"), o.optString("cover"), mid) { nav.navigate("mangadetail/$enc/${Uri.encode(mid)}") }
                }
            }
        }
    }
    @Composable
    fun Tile(s: Sugg, modifier: Modifier) {
        // Online manga suggestions often include a direct cover URL; use it first (faster, no extra server hop).
        if (s.mangaId.isNotBlank() && s.poster.isBlank()) MangaCover(id, s.mangaId, s.title, modifier)
        else if (s.mangaId.isNotBlank()) ArrWebPoster(s.poster, s.title, modifier.aspectRatio(2f / 3f))
        else if (kind == "books" && s.poster.isBlank()) WebBookCover(id, s.title, s.title, modifier)
        else ArrWebPoster(s.poster, s.title, modifier.aspectRatio(2f / 3f))
    }
    @Composable
    fun SectionTitle(title: String, moreKind: String) {
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            Text(title, fontSize = 18.sp, fontWeight = FontWeight.Bold, color = ThemeState.palette.text, modifier = Modifier.weight(1f))
            // 2026-11-23 (owner): a page with many more, three per row
            Text("More ›", fontSize = 15.sp, color = ThemeState.palette.acc,
                modifier = Modifier.clip(RoundedCornerShape(8.dp)).clickable { nav.navigate("foryou/$enc/$moreKind") }.padding(8.dp))
        }
    }
    @Composable
    fun SectionRows(rows: List<Sugg>) {
        rows.take(8).forEach { s ->
            Row(Modifier.fillMaxWidth().clip(RoundedCornerShape(10.dp)).clickable { s.open() }, verticalAlignment = Alignment.CenterVertically) {
                Tile(s, Modifier.width(92.dp).clip(RoundedCornerShape(8.dp)))
                Spacer(Modifier.width(12.dp))
                Column(Modifier.weight(1f)) {
                    Text(s.title, fontSize = 15.sp, fontWeight = FontWeight.SemiBold, color = ThemeState.palette.text, maxLines = 2, overflow = TextOverflow.Ellipsis)
                    if (s.sub.isNotBlank()) Text(s.sub, fontSize = 12.sp, color = ThemeState.palette.mute, maxLines = 2, overflow = TextOverflow.Ellipsis)
                }
                Text("＋", fontSize = 20.sp, color = ThemeState.palette.text, modifier = Modifier.size(40.dp).clip(CircleShape)
                    .border(1.5.dp, ThemeState.palette.text, CircleShape).padding(top = 4.dp), textAlign = androidx.compose.ui.text.style.TextAlign.Center)
            }
        }
    }
    if (popular.isNotEmpty()) {
        Text("Popular now", fontSize = 18.sp, fontWeight = FontWeight.Bold, color = ThemeState.palette.text)
        LazyRow(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            itemsSafe(popular, key = { "p:" + it.title }) { s ->
                Column(Modifier.width(112.dp).clickable { s.open() }) {
                    Tile(s, Modifier.fillMaxWidth().clip(RoundedCornerShape(8.dp)))
                    Text(s.title, fontSize = 11.5.sp, maxLines = 2, overflow = TextOverflow.Ellipsis)
                }
            }
        }
    }
    SectionTitle("Recommended for you", kind)
    when {
        forYou == null -> SkeletonRows(4)
        forYou!!.isEmpty() -> EmptyArt(EmptyKind.ORBIT, "Nothing to suggest yet", "Add, watch or read a few first.")
        else -> SectionRows(forYou!!)
    }
    // 2026-11-29 (owner): third section, anime searches only. Same rows / More › page as Recommended,
    // with kind = anime_new so /v1/foryou serves newly airing anime instead of recommendations.
    if (kind == "anime" && !newAnime.isNullOrEmpty()) {
        SectionTitle("New anime", "anime_new")
        SectionRows(newAnime!!)
    }
}

/** "More like this" (owner request 2026-11-23): similar films, series, anime, books or manga from the server. */
@Composable
fun SimilarRow(id: String, kind: String, title: String, nav: NavHostController) {
    if (title.isBlank()) return
    val enc = Uri.encode(id)
    var rows by remember(kind, title) { mutableStateOf<List<JSONObject>?>(null) }
    var pick by remember { mutableStateOf<PopularItem?>(null) }
    pick?.let { p -> PopularDialog(id, p) { pick = null } }
    LaunchedEffect(kind, title) { rows = runCatching { Repo.similar(id, kind, title)?.optJSONArray("items").objects() }.getOrDefault(emptyList()) }
    val list = rows ?: return
    if (list.isEmpty()) return
    Text("More like this", fontSize = 18.sp, fontWeight = FontWeight.Bold, color = ThemeState.palette.text)
    LazyRow(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
        itemsSafe(list, key = { "s:" + it.optString("title") + it.optString("id") }) { o ->
            val t = o.optString("title")
            Column(Modifier.width(104.dp).clickable {
                when (kind) {
                    "books" -> nav.navigate("bookdetail/$enc/online/${Uri.encode(t)}")
                    "manga" -> nav.navigate("mangadetail/$enc/${Uri.encode(o.optString("id"))}")
                    else -> pick = PopularItem.from(o, kind)
                }
            }) {
                when (kind) {
                    "manga" -> MangaCover(id, o.optString("id"), t, Modifier.fillMaxWidth().clip(RoundedCornerShape(8.dp)))
                    "books" -> if (o.optString("cover").isNotBlank()) ArrWebPoster(o.optString("cover"), t, Modifier.fillMaxWidth().aspectRatio(2f / 3f).clip(RoundedCornerShape(8.dp)))
                               else WebBookCover(id, t, t, Modifier.fillMaxWidth())
                    else -> ArrWebPoster(o.optString("poster"), t, Modifier.fillMaxWidth().aspectRatio(2f / 3f).clip(RoundedCornerShape(8.dp)))
                }
                Text(t, fontSize = 11.5.sp, maxLines = 2, overflow = TextOverflow.Ellipsis)
            }
        }
    }
}


/** How many rows the "More" page shows. anime_new is explicit so a future change cannot send it down the manga path. */
internal fun forYouLimit(kind: String): Int = when (kind) {
    "manga" -> 30
    "movies", "tv", "anime", "anime_new", "books" -> 60
    else -> 60
}

/** The "Recommended for you" list for [kind], as tiles that know what a tap does. */
private suspend fun loadForYou(id: String, kind: String, nav: NavHostController, onPick: (PopularItem) -> Unit, limit: Int): List<Sugg> {
    val enc = Uri.encode(id)
    return when (kind) {
        "movies", "tv", "anime" -> runCatching { Repo.forYou(id, kind)?.optJSONArray("items").objects() }.getOrDefault(emptyList()).take(limit).map { o ->
            val p = PopularItem.from(o, kind)
            Sugg(p.title, o.optString("why").ifBlank { p.genres.joinToString(" · ") }, p.poster) { onPick(p) }
        }
        // 2026-11-29 (owner): New anime comes from /v1/foryou?kind=anime_new but is added with kind=anime,
        // so the same PopularDialog / Get this show action works. Its subtitle is "Ep N · time ago" (or genres).
        "anime_new" -> runCatching { Repo.forYou(id, "anime_new")?.optJSONArray("items").objects() }.getOrDefault(emptyList()).take(limit).map { o ->
            val p = PopularItem.from(o, "anime")
            Sugg(p.title, animeNewSub(o).ifBlank { p.genres.joinToString(" · ") }, p.poster) { onPick(p) }
        }
        "books" -> runCatching { Repo.booksRecommend(id, limit)?.optJSONArray("items").objects() }.getOrDefault(emptyList()).map { o ->
            val t = o.optString("title")
            Sugg(t, o.optString("why").ifBlank { o.optString("author") }, o.optString("cover")) { nav.navigate("bookdetail/$enc/online/${Uri.encode(t)}") }
        }
        else -> runCatching { Repo.mangaRecommend(id, mangaSeedTitles(id), limit = limit)?.optJSONArray("items").objects() }.getOrDefault(emptyList()).map { o ->
            val mid = o.optString("id")
            Sugg(o.optString("title"), o.optString("why"), o.optString("cover"), mid) { nav.navigate("mangadetail/$enc/${Uri.encode(mid)}") }
        }
    }
}

/** "More" from Recommended for you (owner request 2026-11-23): many more suggestions, three per row. */
@Composable
fun ForYouScreen(id: String, kind: String, nav: NavHostController) {
    var rows by remember(kind) { mutableStateOf<List<Sugg>?>(null) }
    var pick by remember { mutableStateOf<PopularItem?>(null) }
    pick?.let { p -> PopularDialog(id, p) { pick = null } }
    LaunchedEffect(id, kind) { rows = loadForYou(id, kind, nav, { pick = it }, forYouLimit(kind)) }
    Column(Modifier.fillMaxSize()) {
        HlBackHeader("For you", { nav.popBackStack() },
            kicker = when (kind) {
                "movies" -> "Films // Recommended"
                "tv" -> "Series // Recommended"
                "anime" -> "Anime // Recommended"
                "anime_new" -> "Anime // New"
                "books" -> "Books // Recommended"
                else -> "Manga // Recommended"
            })
        val list = rows
        when {
            list == null -> SkeletonPosters(3, Modifier.padding(16.dp))
            list.isEmpty() -> Hint("Nothing to suggest yet - add or watch/read a few first.")
            else -> androidx.compose.foundation.lazy.grid.LazyVerticalGrid(androidx.compose.foundation.lazy.grid.GridCells.Fixed(3),
                Modifier.fillMaxSize(), contentPadding = androidx.compose.foundation.layout.PaddingValues(12.dp, 0.dp, 12.dp, 24.dp),
                horizontalArrangement = Arrangement.spacedBy(10.dp), verticalArrangement = Arrangement.spacedBy(14.dp)) {
                items(list.size, key = { i -> "f$i:" + list[i].title }) { i ->
                    val s = list[i]
                    Column(Modifier.clickable { s.open() }) {
                        SuggTile(id, kind, s, Modifier.fillMaxWidth().clip(RoundedCornerShape(8.dp)))
                        Text(s.title, fontSize = 12.sp, fontWeight = FontWeight.SemiBold, maxLines = 2, overflow = TextOverflow.Ellipsis)
                        if (s.sub.isNotBlank()) Text(s.sub, fontSize = 10.5.sp, color = ThemeState.palette.mute, maxLines = 2, overflow = TextOverflow.Ellipsis)
                    }
                }
            }
        }
    }
}

@Composable
private fun SuggTile(id: String, kind: String, s: Sugg, modifier: Modifier) {
    if (s.mangaId.isNotBlank()) MangaCover(id, s.mangaId, s.title, modifier)
    else if (kind == "books" && s.poster.isBlank()) WebBookCover(id, s.title, s.title, modifier)
    else ArrWebPoster(s.poster, s.title, modifier.aspectRatio(2f / 3f))
}
