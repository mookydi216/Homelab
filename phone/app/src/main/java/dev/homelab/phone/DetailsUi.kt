@file:OptIn(ExperimentalMaterial3Api::class)

package dev.homelab.phone

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.net.Uri
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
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
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Scaffold
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.layout.onGloballyPositioned
import androidx.compose.ui.layout.positionInParent
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.io.File

private val P get() = ThemeState.palette
private val WEB_HUES = floatArrayOf(12f, 28f, 200f, 160f, 260f, 330f, 45f, 100f)

/**
 * 2026-11-29 owner: manga "More like this" must open over the current page so Back returns to the same place.
 * The normal SimilarRow navigates; this overload keeps the tap inside the current screen instead. Non-manga
 * kinds still use the normal row unchanged.
 */
@Composable
fun SimilarRow(id: String, kind: String, title: String, nav: NavHostController,
               onOpenManga: (String, String) -> Unit) {
    if (kind != "manga") { SimilarRow(id, kind, title, nav); return }
    if (title.isBlank()) return
    var rows by remember(kind, title) { mutableStateOf<List<JSONObject>?>(null) }
    LaunchedEffect(kind, title) {
        rows = runCatching { Repo.similar(id, kind, title)?.optJSONArray("items").objects() }.getOrDefault(emptyList())
    }
    val list = rows ?: return
    if (list.isEmpty()) return
    Text("More like this", fontSize = 18.sp, fontWeight = FontWeight.Bold, color = ThemeState.palette.text)
    LazyRow(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
        itemsSafe(list, key = { "s:" + it.optString("title") + it.optString("id") }) { o ->
            val t = o.optString("title")
            Column(Modifier.width(104.dp).clickable { onOpenManga(o.optString("id"), t) }) {
                MangaCover(id, o.optString("id"), t, Modifier.fillMaxWidth().clip(RoundedCornerShape(8.dp)))
                Text(t, fontSize = 11.5.sp, maxLines = 2, overflow = TextOverflow.Ellipsis)
            }
        }
    }
}

/** Cover for a book found online. The phone only asks the agent for the bytes, never an outside site. */
@Composable
fun WebBookCover(server: String, title: String, key: String, modifier: Modifier = Modifier) {
    val ctx = LocalContext.current
    // 2026-11-23: cached by the TITLE - the key is only a list position ("annas:0"), so every later
    // search showed the first search's covers ("all books get the Rendezvous with Rama cover")
    val cacheKey = "web-${server.take(8)}-${title.trim().lowercase().hashCode().toUInt().toString(16)}"
    var bmp by remember(cacheKey) { mutableStateOf(ImageCache.peek(cacheKey)) }
    LaunchedEffect(server, cacheKey) {
        if (bmp != null) return@LaunchedEffect
        bmp = ImageCache.load(cacheKey) {
            withContext(Dispatchers.IO) {
                val f = File(ctx.cacheDir, "covers3").apply { mkdirs() }.resolve("$cacheKey.jpg")
                if (f.exists()) f.readBytes().takeIf { it.isNotEmpty() }
                else Repo.booksCover(server, title)?.also { f.writeBytes(it) }
            }
        }
    }
    val hue = WEB_HUES[(title.hashCode().toLong() and 0x7fffffff).toInt() % WEB_HUES.size]
    Box(modifier.aspectRatio(2f / 3f).clip(RoundedCornerShape(8.dp))
        .background(Brush.linearGradient(listOf(Color.hsv(hue, .45f, .42f), Color.hsv(hue, .5f, .24f)))),
        contentAlignment = Alignment.Center) {
        val b = bmp
        if (b != null) Image(b.asImageBitmap(), null, Modifier.fillMaxSize(), contentScale = ContentScale.Crop)
        else Text(title, color = Color.White, fontSize = 11.sp, fontWeight = FontWeight.Bold,
            textAlign = TextAlign.Center, maxLines = 4, overflow = TextOverflow.Ellipsis, modifier = Modifier.padding(5.dp))
    }
}

private fun stars(v: Any?): String {
    val n = when (v) {
        is Number -> v.toDouble()
        is String -> v.toDoubleOrNull() ?: 0.0
        else -> 0.0
    }
    return if (n > 0) "★ ${String.format("%.1f", n)}" else ""
}

/** Tap any manga search hit for its cover, chapter count, description, rating, tags and author. */
@Composable
fun MangaDetailsScreen(id: String, mid: String, nav: NavHostController,
                       onClose: (() -> Unit)? = null, onOpenSimilar: ((String, String) -> Unit)? = null) {
    val scope = rememberCoroutineScope()
    // Owner 2026-11-29: static states live in the nav entry, so opening a "More like this" series (or a chapter)
    // and coming Back does not reload the details page or lose the scroll position.
    var d by rememberNavCached<JSONObject?>("manga-detail:$id:$mid", null)
    RememberOpened(d?.let { it.optString("title_top").ifBlank { it.optString("title") } }, "mangadetail/${Uri.encode(id)}/${Uri.encode(mid)}")
    var err by rememberNavCached<String?>("manga-detail-err:$id:$mid", null)
    var msg by rememberNavCached<String?>("manga-detail-msg:$id:$mid", null)
    // Owner 2026-11-29: the liked / want-to-read shelf is saved on the computer and never downloads chapters.
    var savedKey by rememberNavCached("manga-detail-savekey:$id:$mid", "")
    var savedStatus by rememberNavCached("manga-detail-savestatus:$id:$mid", "")
    var scroll by rememberNavCached("manga-detail-scroll:$id:$mid", 0)
    var overlayMid by rememberNavCached<String?>("manga-detail-overlay:$id:$mid", null)
    // 2026-12-06 (owner): the site to follow from; blank = the best one the server found (newest chapters)
    var pickMid by rememberNavCached("manga-detail-pick:$id:$mid", "")
    var bestMid by remember { mutableStateOf("") }   // 2026-12-18 (I9): what "best pick" really is
    val scrollState = rememberScrollState(initial = scroll)
    DisposableEffect(scrollState) { onDispose { scroll = scrollState.value } }
    val state = remember(id) { BookState(id) }
    // 2026-12-23 (owner: "join both of the manga info pages"): a series you already have opens as MangaScreen's page - the same
    // page, with your chapters in it. A tap on the shelf hands the series over, so nothing is asked again first.
    var mine by rememberNavCached("manga-detail-mine:$id:$mid", MangaOpen.series?.takeIf { it.first == mid }?.second)
    var mineNote by remember(mid) { mutableStateOf<String?>(null) }
    var known by rememberNavCached("manga-detail-known:$id:$mid", false)
    mine?.let { s -> MangaScreen(id, nav, only = s, note = mineNote, onClose = onClose); return }
    var chaptersY by remember { mutableStateOf(0) }
    LaunchedEffect(id, mid) {
        // 2026-11-30 (owner): four serial round trips made the details screen feel empty. Ask together and paint
        // the title/cover as soon as the details reply lands; the small state checks can finish behind it.
        coroutineScope {
            val stateJob = async { runCatching { state.load() } }
            val detailsJob = if (d == null) async { runCatching { Repo.mangaDetails(id, mid) } } else null
            val followJob = async { runCatching { Repo.mangaState(id) } }
            val libJob = async { runCatching { Repo.mangaLibrary(id) }.getOrNull() }
            val likesJob = async { runCatching { Repo.mangaLikes(id)?.optJSONArray("items").objects() } }
            detailsJob?.await()
                ?.onSuccess { d = it; err = null }
                ?.onFailure { err = it.message ?: "Could not load this series" }
            val follows = followJob.await().getOrNull()?.optJSONArray("following").objects()
            val shelf = libJob.await()?.optJSONArray("series").objects()
            val phone = withContext(Dispatchers.IO) { runCatching { offlineMangaLibrary(Repo.app, id).optJSONArray("series").objects() }.getOrDefault(emptyList()) }
            MangaFacts.mine(withFollowStatus(mergePhoneShelf(shelf, phone), follows), mid, d)?.let { mine = it; return@coroutineScope }
            val f = MangaFacts.mine(follows, mid, d)
            if (f != null) { mine = JSONObject(f.toString()).put("mid", f.optString("id")); return@coroutineScope }   // followed, nothing saved yet
            known = true
            likesJob.await().getOrDefault(emptyList()).let { rows ->
                val hit = rows.firstOrNull { it.optString("key") == mid || it.optString("id") == mid }
                savedKey = hit?.optString("key").orEmpty()
                savedStatus = hit?.optString("status").orEmpty()
            }
            stateJob.await()
        }
    }
    fun openSimilar(nextMid: String, nextTitle: String) {
        if (onOpenSimilar != null) onOpenSimilar(nextMid, nextTitle) else overlayMid = nextMid
    }

    /** Save/unsave on the computer's no-download shelf. No follow, no chapter feed, no files. */
    fun toggleSave(m: JSONObject, status: String) {
        scope.launch {
            runCatching { mangaSaveToggle(id, mid, m, status, savedKey, savedStatus, state) }
                .onSuccess { (k, s, say) -> savedKey = k; savedStatus = s; msg = say }
                .onFailure { msg = it.message ?: "Could not save that series" }
        }
    }
    val phone = PhoneOnly.isPhone(id)
    val online = !mid.contains(':')   // MangaDex: the phone can read it without following
    fun follow(m: JSONObject) {
        val followId = pickMid.ifBlank { bestMid.ifBlank { mid } }
        scope.launch {
            runCatching { Repo.mangaFollow(id, followId, m.optString("title"), m.optString("cover")) }
                .onSuccess {
                    mineNote = if (phone) "Following on this phone. Tap Read to start; ⤓ keeps a chapter for offline."
                               else "Following — every chapter is downloading on the computer."
                    mine = JSONObject().put("id", followId).put("mid", followId).put("title", m.optString("title")).put("cover", m.optString("cover")).put("status", "to_read")
                }
                .onFailure { msg = it.message ?: "Could not follow that series" }
        }
    }
    fun readFirst() {
        scope.launch {
            // 2026-12-06 (owner): nothing saved yet - read it straight from MangaDex on the phone (also with no server
            // at all). Starts at the first chapter; Next follows MangaDex's list.
            msg = "Opening chapter 1…"
            val first = runCatching { PhoneManga.chapterRows(mid) }.getOrNull().orEmpty().lastOrNull()
            if (first != null) { msg = null; nav.navigate("read/${Uri.encode(id)}/manga/${Uri.encode(first.optString("iid"))}?series=${Uri.encode(mid)}") }
            else msg = "No English chapters to read online here — Follow it to get them from the other sites."
        }
    }
    Box(Modifier.fillMaxSize()) {
    // Back closes an open "More like this" first; only then does it return to the SAME search list (nothing is popped
    // but this details page - the search text and results underneath are untouched).
    BackHandler(enabled = overlayMid != null) { overlayMid = null }
    Column(Modifier.fillMaxSize().padding(horizontal = 16.dp)) {
        val m = d
        MangaTop(if (scrollState.value > 500) m?.let { MangaFacts.titles(it, "", "").first }.orEmpty() else "", { if (onClose != null) onClose() else nav.popBackStack() }, onFind = null) { close ->
            if (m != null) {
                MangaMenuItem(if (savedStatus == "liked") "Remove from Liked" else "Like") { close(); toggleSave(m, "liked") }
                MangaMenuItem(if (savedStatus == "want") "Remove from Want to read" else "Want to read") { close(); toggleSave(m, "want") }
            }
        }
        Column(Modifier.weight(1f).fillMaxWidth().verticalScroll(scrollState), verticalArrangement = Arrangement.spacedBy(14.dp)) {
            err?.let { Text(it, color = Bad, fontSize = 13.sp) }
            if (m == null && err == null) Lbl("Loading this series…")
            m?.let {
                MangaHead(id, mid, "", "", m, 0)
                msg?.let { Text(it, color = P.acc, fontSize = 13.sp) }
                if (known) Hint("Manga downloads are English only.")
                if (known && !phone) WhereToRead(id, m.optString("title"), pickMid, { bestMid = it }) { pickMid = it }
                Column(Modifier.onGloballyPositioned { chaptersY = it.positionInParent().y.toInt() }, verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    if (known) {
                        Text("Chapters", fontSize = 16.sp, fontWeight = FontWeight.SemiBold, color = P.text)
                        if (online) OnlineChapters(id, mid, m.optString("title"), nav)
                        else Hint("Follow it and the chapters are saved on the computer.")
                    }
                }
                SimilarRow(id, "manga", m.optString("title"), nav, onOpenManga = ::openSimilar)
                Hint("Details come from ${m.optString("source_name").ifBlank { "the manga sites" }}.")
            }
        }
        if (m != null && known) {
            val toChapters: () -> Unit = { scope.launch { scrollState.animateScrollTo(chaptersY) } }
            if (online) MangaBar("Follow", { follow(m) }, toChapters, "Read Ch 1") { readFirst() }
            else MangaBar(if (savedStatus == "want") "✓ Want" else "Want to read", { toggleSave(m, "want") }, toChapters, if (phone) "Follow" else "Follow & download") { follow(m) }
        }
    }
    // More like this stays over this page instead of replacing it. Closing it returns to the same scroll position.
    overlayMid?.let { nextMid ->
        androidx.compose.ui.window.Dialog(onDismissRequest = { overlayMid = null },
            properties = androidx.compose.ui.window.DialogProperties(usePlatformDefaultWidth = false)) {
            Box(Modifier.fillMaxSize().background(P.bg)) {
                MangaDetailsScreen(id, nextMid, nav, onClose = { overlayMid = null },
                    onOpenSimilar = { m2, _ -> overlayMid = m2 })
            }
        }
    }
    }
}

/** Tap any book search hit (or a book on your shelf) for its cover and details. */
@Composable
fun BookDetailsScreen(id: String, mode: String, key: String, nav: NavHostController) {
    val scope = rememberCoroutineScope()
    var d by remember { mutableStateOf<JSONObject?>(null) }
    RememberOpened(d?.optString("title"), "bookdetail/${Uri.encode(id)}/${Uri.encode(mode)}/${Uri.encode(key)}")
    var local by remember { mutableStateOf<LibItem?>(null) }
    var err by remember { mutableStateOf<String?>(null) }
    var msg by remember { mutableStateOf<String?>(null) }
    var liked by remember { mutableStateOf(false) }
    val state = remember(id) { BookState(id) }
    LaunchedEffect(id, mode, key) {
        if (mode == "local") {
            val list = attempt { Repo.libraryList(id, "books") }.getOrNull()
            val item = list?.map(LibItem::of)?.firstOrNull { it.id == key }
            if (item == null) {
                err = if (list == null) "The server did not answer - check the connection and try again." else "That book is no longer in the library."
                return@LaunchedEffect
            }
            local = item
            runCatching { state.load() }
            liked = state.prefs.optJSONObject("liked")?.optBoolean(key) == true
            val meta = runCatching { Repo.libraryBookMeta(id, key) }.getOrNull()
            d = JSONObject().put("title", meta?.optString("title").takeUnless { it.isNullOrBlank() } ?: item.title)
                .put("author", meta?.optString("author").orEmpty())
                .put("series", meta?.optString("series").orEmpty())
                .put("folder", item.folder).put("ext", item.ext.uppercase())
        } else runCatching { d = Repo.booksDetails(id, key) }.onFailure { err = it.message ?: "Could not load this book" }
    }
    Scaffold(topBar = { HlBackHeader("Book details", { nav.popBackStack() }, "BOOKS // DETAILS") }) { pad ->
        Column(Modifier.padding(pad).fillMaxSize().verticalScroll(rememberScrollState()).padding(16.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp)) {
            err?.let { Text(it, color = Bad, fontSize = 13.sp) }
            msg?.let { Text(it, color = P.acc, fontSize = 13.sp) }
            d?.let { b ->
                val title = b.optString("title").ifBlank { key }
                Row(verticalAlignment = Alignment.Top) {
                    if (mode == "local" && local != null) BookCover(id, local!!, Modifier.width(104.dp).then(if (P.glass) Modifier.posterGlow(P.acc) else Modifier))   // B1
                    else WebBookCover(id, title, title, Modifier.width(104.dp).then(if (P.glass) Modifier.posterGlow(P.acc) else Modifier))
                    Spacer(Modifier.width(12.dp))
                    Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(5.dp)) {
                        Text(title, fontSize = 19.sp, fontWeight = FontWeight.Bold, maxLines = 3)
                        val bits = listOfNotNull(
                            b.optString("author").takeIf { it.isNotBlank() },
                            b.optString("year").takeIf { it.isNotBlank() },
                            stars(b.opt("rating")).takeIf { it.isNotBlank() },
                            if (b.optInt("pages") > 0) "${b.optInt("pages")} pages" else null,
                            if (mode == "local") b.optString("ext").ifBlank { local?.ext?.uppercase().orEmpty() } else null,
                        )
                        Lbl(bits.joinToString(" · ").ifBlank { "Book" }, color = P.acc)
                        val categories = b.optJSONArray("categories")
                        if (categories != null && categories.length() > 0)
                            Lbl((0 until categories.length()).joinToString(" · ") { categories.optString(it) })
                    }
                }
                val desc = b.optString("description")
                if (desc.isNotBlank()) { GroupLbl("About"); Text(desc, fontSize = 13.sp, color = P.text) }
                if (mode == "local") Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    HlButton("Read", fill = true, small = true) {
                        nav.navigate("read/${Uri.encode(id)}/books/${Uri.encode(key)}")
                    }
                    HlButton(if (liked) "♥ Liked" else "♡ Like", small = true, color = if (liked) Bad else null) {
                        scope.launch {
                            runCatching { state.load() }
                            val box = state.prefs.optJSONObject("liked") ?: JSONObject().also { state.prefs.put("liked", it) }
                            val now = !liked
                            if (now) box.put(key, true) else box.remove(key)
                            liked = now
                            state.save()
                            msg = if (now) "Liked — this book will weigh into For you." else "Removed from your likes."
                        }
                    }
                } else HlButton("Add to my library", fill = true, small = true) {
                    scope.launch {
                        runCatching {
                            val cards = Repo.booksFind(id, title)?.optJSONArray("cards").objects()
                            if (cards.isEmpty()) msg = "That book was not found on the mirror."
                            else {
                                Repo.booksFindGrab(id, title, 0)
                                msg = "Added “${cards.first().optString("title")}” to your library."
                            }
                        }.onFailure { msg = it.message ?: "Could not add that book" }
                    }
                }
                SimilarRow(id, "books", BookSearchAsk.termFor(title), nav)
                Hint(if (mode == "local") "Your own book: description and rating come from the online book record when one matches."
                     else "Cover and details come from the public book record through your server.")
            }
        }
    }
}

/** "For you" for books and manga. 2026-11-29 (owner: For You and Recommended were two copies and neither
 *  loaded): one screen, ForYouScreen; this route name is kept for old links. */
@Composable
fun RecommendScreen(id: String, kind: String, nav: NavHostController) = ForYouScreen(id, kind, nav)

/** Manga seeds: series read or liked on this phone plus recently read ones (the agent adds the follows). */
internal suspend fun mangaSeedTitles(id: String): List<String> {
    val places = BookState(id)
    runCatching { places.load() }
    val liked = places.prefs.optJSONObject("liked")
    val library = runCatching { Repo.mangaLibrary(id) }.getOrNull()?.optJSONArray("series").objects().orEmpty()
    val readTitles = library.filter { s ->
        val key = s.optString("id")
        liked?.optBoolean(key) == true || s.optJSONArray("items").objects().any { c -> places.isStarted(c.optString("iid")) }
    }.map { it.optString("title") }
    val recent = runCatching { Repo.mangaState(id) }.getOrNull()?.optJSONArray("recent").objects().map { it.optString("title") }.orEmpty()
    return (readTitles + recent).filter { it.isNotBlank() }.distinct().take(6)
}


/** 2026-12-06 (owner: manga without the server): MangaDex's English chapters, read on the phone or kept for offline.
 *  Folded by default so opening a series stays one quick request. */
@Composable
private fun OnlineChapters(id: String, mid: String, title: String, nav: NavHostController) {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    var rows by rememberNavCached<List<JSONObject>?>("manga-online-rows:$id:$mid", null)
    var shown by remember { mutableStateOf(30) }
    var note by remember { mutableStateOf<String?>(null) }
    var keeping by remember { mutableStateOf<String?>(null) }
    var kept by remember { mutableStateOf(0) }
    LaunchedEffect(mid) {
        if (rows == null) rows = runCatching { PhoneManga.chapterRows(mid) }.onFailure { note = "The site did not answer." }.getOrNull()
    }
    val list = rows
    when {
        list == null && note == null -> Lbl("Loading chapters…")
        list.isNullOrEmpty() -> EmptyArt(EmptyKind.BOOK, note ?: "No English chapters here", "Follow & download gets them from the other sites.")
        else -> {
            Lbl("${list.size} chapters · read here, or ⤓ to keep one on this phone", mono = true)
            list.take(shown).forEach { c ->
                val iid = c.optString("iid")
                val have = kept >= 0 && OfflineBooks.has(ctx, id, iid)
                Row(Modifier.fillMaxWidth().clickable { nav.navigate("read/${Uri.encode(id)}/manga/${Uri.encode(iid)}?series=${Uri.encode(mid)}") }
                    .padding(vertical = 6.dp), verticalAlignment = Alignment.CenterVertically) {
                    Column(Modifier.weight(1f)) {
                        Text("Ch ${c.optString("chapter").ifBlank { "?" }}" + c.optString("title").let { if (it.isBlank()) "" else " · $it" },
                            fontSize = 14.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
                        Lbl(listOf(c.optString("date"), "${c.optInt("pages")} pages", if (have) "on this phone" else "").filter { it.isNotBlank() }.joinToString(" · "))
                    }
                    if (!have) HlButton(if (keeping == iid) "…" else "⤓", small = true, enabled = keeping == null) {
                        keeping = iid
                        scope.launch {
                            runCatching { PhoneOnly.keepChapter(ctx, id, iid, "$title - Ch ${c.optString("chapter")}", title) }
                                .onFailure { note = it.message ?: "Could not keep that chapter" }
                            keeping = null; kept++
                        }
                    }
                }
            }
            if (list.size > shown) HlButton("Show more", small = true) { shown += 50 }
        }
    }
}


/** 2026-12-06 (owner: "give options to pick which site, or make the agent pick the best source with the newest chapters,
 *  or mix sources"): every site that has this series, newest chapter and how many; "Best" is preselected. Missing
 *  chapters are filled from the other sites after following (the server's gap filler). */
@Composable
private fun WhereToRead(id: String, title: String, picked: String, onBest: (String) -> Unit = {}, onPick: (String) -> Unit) {
    var rows by remember(title) { mutableStateOf<List<JSONObject>?>(null) }
    var note by remember { mutableStateOf("") }
    LaunchedEffect(title) {
        val r = runCatching { Repo.mangaSources(id, title) }.getOrNull()
        rows = r?.optJSONArray("items").objects()
        note = r?.optString("note").orEmpty()
    }
    val list = rows ?: run { Lbl("Checking every site for this series…"); return }
    if (list.isEmpty()) return
    GroupLbl("Where to read")
    val best = list.first().optString("id")
    LaunchedEffect(best) { onBest(best) }
    val current = picked.ifBlank { best }
    list.take(7).forEach { r ->
        val rid = r.optString("id")
        val on = rid == current
        Row(Modifier.fillMaxWidth().clip(RoundedCornerShape(14.dp)).background(if (on) P.acc.copy(alpha = .16f) else Color.Transparent)
            .clickable { onPick(if (rid == best) "" else rid) }.padding(horizontal = 10.dp, vertical = 8.dp), verticalAlignment = Alignment.CenterVertically) {
            Text(if (on) "●" else "○", color = if (on) P.acc else P.mute, fontSize = 14.sp)
            Column(Modifier.weight(1f).padding(start = 10.dp)) {
                Text(r.optString("source_name") + if (rid == best) "  · best pick" else "", fontSize = 14.sp, fontWeight = if (on) FontWeight.SemiBold else FontWeight.Normal)
                Lbl(listOf(if (!r.isNull("latest")) "up to ch ${r.optDouble("latest").let { if (it % 1.0 == 0.0) it.toInt().toString() else it.toString() }}" else "",
                    "${r.optInt("count")} chapters").filter { it.isNotBlank() }.joinToString(" · "))
                // 2026-12-17: the site's translation quality - what "best" is chosen by first (agent _source_rank)
                r.optString("quality_label").takeIf { it.isNotBlank() }?.let { ql ->
                    val q = r.optInt("quality", 1)
                    Text(ql, fontSize = 12.sp, color = when (q) { 3 -> Good; 2 -> P.text; else -> Warn })
                }
            }
        }
    }
    if (note.isNotBlank()) Hint(note)
}
