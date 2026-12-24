package dev.homelab.phone

import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.FilterChip
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.focus.focusRequester
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import org.json.JSONObject

/**
 * The one books search bar (owner, 2026-11-21: "no giant block — everything in a search bar at the top that works
 * both for finding already downloaded books or, if not on the device, searching online for both ebook and audiobook").
 *
 * Order of search: (1) books already downloaded / on this phone, (2) online ebooks from the owner's Annas mirror
 * and the free public-domain sites, (3) online audiobooks through Prowlarr. Every result has a one-tap action:
 * open the local book, or grab/add the online one on the server so it lands in your library.
 */
@OptIn(ExperimentalFoundationApi::class)
@Composable
fun UnifiedBookSearch(id: String, local: List<LibItem>, nav: NavHostController, onChanged: suspend () -> Unit,
                      modifier: Modifier = Modifier, more: (@Composable () -> Unit)? = null,
                      autoFocus: Boolean = false, onTyping: (String) -> Unit = {}) {
    val scope = rememberCoroutineScope()
    var q by remember { mutableStateOf("") }
    var searched by remember { mutableStateOf("") }
    var filter by remember { mutableStateOf("all") }
    var localHits by remember { mutableStateOf<List<LibItem>>(emptyList()) }
    // Saved author (when present) is only needed to keep two authors' identically named series apart.
    var seriesAuthors by remember { mutableStateOf<Map<String, String>>(emptyMap()) }
    var ebookHits by remember { mutableStateOf<List<BookHit>>(emptyList()) }
    var audioHits by remember { mutableStateOf<List<BookHit>>(emptyList()) }
    var prowlToken by remember { mutableStateOf("") }
    var status by remember { mutableStateOf<String?>(null) }
    var ebookToken by remember { mutableStateOf("") }
    var busy by remember { mutableStateOf(false) }
    var menuHit by remember { mutableStateOf<BookHit?>(null) }
    var menuLocal by remember { mutableStateOf<LibItem?>(null) }
    val done = remember { mutableSetOf<String>() }
    val focus = remember { androidx.compose.ui.focus.FocusRequester() }
    LaunchedEffect(autoFocus) { if (autoFocus) runCatching { focus.requestFocus() } }
    if (autoFocus) TakeRecentSearch { q = it }
    LaunchedEffect(q) { onTyping(q) }
    // "Look for the e-book" from a book's long-press menu fills this search (2026-11-23)
    val asked by BookSearchAsk.q.collectAsState()
    LaunchedEffect(asked) { asked?.let {
        q = it
        filter = BookSearchAsk.filter.value ?: "all"
        BookSearchAsk.q.value = null
        BookSearchAsk.filter.value = null
    } }
    // A later search opened from another tab must not inherit this book's download hint.
    DisposableEffect(Unit) {
        onDispose {
            BookSearchAsk.bookId.value = null
            BookSearchAsk.bookTitle.value = null
        }
    }
    // The saved sidecar is the only source of "author" for a LibItem. A failed/offline lookup just leaves
    // authors unknown, which is fine: grouping then falls back to the series name alone.
    LaunchedEffect(id) {
        seriesAuthors = runCatching { Repo.booksMetaAll(id) }.getOrNull()?.let(::bookSearchAuthors).orEmpty()
    }

    LaunchedEffect(id, q) {
        val term = q.trim()
        if (term.length < 2) {
            searched = ""; localHits = emptyList(); ebookHits = emptyList(); audioHits = emptyList(); status = null
            busy = false   // the box can be emptied in the middle of a search
            return@LaunchedEffect
        }
        delay(400)
        searched = term
        busy = true
        status = "Searching…"
        // 2026-11-22: every source at once, each showing its results as soon as it answers; "Nothing found"
        // only after all of them finished (it used to say so first and fill in later). eBooks now also come
        // from the indexers (Prowlarr "books"), since the mirror and the free sites rarely have newer books.
        localHits = emptyList(); ebookHits = emptyList(); audioHits = emptyList()
        val annasHits = mutableListOf<BookHit>(); val freeHits = mutableListOf<BookHit>(); val idxHits = mutableListOf<BookHit>()
        fun mergeEbooks() { ebookHits = (annasHits + idxHits + freeHits).take(30) }
        kotlinx.coroutines.coroutineScope {
            // attempt, not runCatching: a search replaced by the next letter must not empty the new one's results or tokens
            launch {   // 1. already on the device / in the library
                val onPhone = local.filter { Fuzzy.matches(term, it.title + " " + it.folder) }
                localHits = onPhone.take(20)
                val found = attempt { Repo.libraryFind(id, "books", term) }.getOrNull()
                    ?.optJSONArray("items").objects().orEmpty()
                // If the server decorates find rows with author, use it too (the sidecar call may have failed).
                seriesAuthors = seriesAuthors + found.associate { r ->
                    r.optString("id") to r.optString("author")
                }.filterValues { it.isNotBlank() }
                val fromServer = found.map(LibItem::of)
                localHits = (onPhone + fromServer).distinctBy { it.id }.take(20)
            }
            launch {   // 2a. the owner's mirror
                attempt { Repo.booksFind(id, term) }.getOrNull()?.let { r ->
                    val cards = r.optJSONArray("cards")
                    if (cards != null) for (i in 0 until cards.length()) cards.optJSONObject(i)?.let { c ->
                        annasHits += BookHit("annas:$i:" + c.optString("title"), c.optString("title"),
                            listOf(c.optString("sub"), c.optString("detail")).filter { it.isNotBlank() }.joinToString(" · "),
                            "eBook · Annas", "annas", index = i)
                    }
                    mergeEbooks()
                }
            }
            launch {   // 2b. the free public-domain sites
                attempt { Repo.booksOpenSearch(id, term) }.getOrDefault(emptyList()).forEach { b ->
                    freeHits += BookHit("free:" + b.optString("source") + b.optString("id"), b.optString("title"),
                        listOf(b.optString("author"), b.optString("site").ifBlank { when (b.optString("source")) { "gutenberg" -> "Gutenberg"; "archive" -> "Internet Archive"; else -> "Standard Ebooks" } })
                            .filter { it.isNotBlank() }.joinToString(" · "), "eBook · Free", "free", row = b)
                }
                mergeEbooks()
            }
            launch {   // 2c. eBooks through the indexers
                val pr = attempt { Repo.prowlarrSearch(id, term, "books") }.getOrNull()
                ebookToken = pr?.optString("token").orEmpty()
                pr?.optJSONArray("items").objects().forEachIndexed { i, a ->
                    idxHits += BookHit("ebook:$i:" + a.optString("title"), a.optString("title"),
                        listOf(a.optString("indexer"), a.optString("size")).filter { it.isNotBlank() }.joinToString(" · "),
                        "eBook", "ebook", index = a.optInt("n", i))
                }
                mergeEbooks()
            }
            launch {   // 3. audiobooks through the indexers
                val pr = attempt { Repo.prowlarrSearch(id, term, "audiobooks") }.getOrNull()
                prowlToken = pr?.optString("token").orEmpty()
                audioHits = pr?.optJSONArray("items").objects().mapIndexed { i, a ->
                    BookHit("audio:$i:" + a.optString("title"), a.optString("title"),
                        listOf(a.optString("indexer"), a.optString("size")).filter { it.isNotBlank() }.joinToString(" · "),
                        "Audiobook", "audio", index = a.optInt("n", i))
                }.orEmpty().take(20)
            }
        }
        if (localHits.isEmpty() && ebookHits.isEmpty() && audioHits.isEmpty()) {
            // 2026-11-22 (owner): a small typo should still find the book - try the closest title the server knows
            val fix = attempt { Repo.searchFix(id, term, "books") }.getOrNull()?.optString("fix").orEmpty()
            if (fix.isNotBlank() && !fix.equals(term, ignoreCase = true)) {
                status = "Nothing for “$term” - searching “$fix”"
                q = fix
                return@LaunchedEffect
            }
        }
        status = if (localHits.isEmpty() && ebookHits.isEmpty() && audioHits.isEmpty()) "Nothing found online or on your device." else null
        busy = false
    }

    fun grab(hit: BookHit) {
        if (hit.key in done) return
        status = "Adding “${hit.title}”…"
        // Capture the book hint *now*: leaving this screen clears it, and the coroutine may start later.
        val hintId = BookSearchAsk.bookId.value.orEmpty()
        val hintTitle = BookSearchAsk.bookTitle.value.orEmpty()
        scope.launch {
            val res: Result<Any?> = when (hit.kind) {
                "annas" -> runCatching { Repo.booksFindGrab(id, searched, hit.index) }
                "free" -> runCatching { Repo.booksOpenGet(id, hit.row ?: JSONObject()) }
                "audio" -> runCatching { Repo.prowlarrGrab(id, prowlToken, hit.index, "audiobooks", hintId, hintTitle) }
                "ebook" -> runCatching { Repo.prowlarrGrab(id, ebookToken, hit.index, "books") }
                else -> Result.failure(Exception("unknown source"))
            }
            if (res.isSuccess) { done.add(hit.key); status = "Added to your library."; onChanged() }
            else status = "Could not add that one: " + friendlyError(res.exceptionOrNull() ?: Exception("unknown error"))
        }
    }

    Column(modifier, verticalArrangement = Arrangement.spacedBy(6.dp)) {
        OutlinedTextField(q, { q = it }, singleLine = true,
            label = { Text("Search books, eBooks & audiobooks") },
            placeholder = { Text("Title or author — on device first, then online") },
            trailingIcon = {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    if (busy) Text("…", style = MaterialTheme.typography.bodySmall)
                    else if (q.isNotEmpty()) ClearX { q = "" }
                    more?.invoke()   // the library's ⋮ lives here inside Read, instead of an empty header row
                }
            },
            keyboardOptions = androidx.compose.foundation.text.KeyboardOptions(imeAction = androidx.compose.ui.text.input.ImeAction.Search),
            keyboardActions = androidx.compose.foundation.text.KeyboardActions(onSearch = { /* debounced search above */ }),
            modifier = Modifier.fillMaxWidth().focusRequester(focus))
        if (q.trim().length >= 2) Row(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalAlignment = Alignment.CenterVertically) {
            listOf("all" to "All", "device" to "On device", "ebook" to "eBooks", "audio" to "Audiobooks").forEach { (k, label) ->
                FilterChip(filter == k, { filter = k }, label = { Text(label, maxLines = 1, overflow = TextOverflow.Ellipsis) })
            }
        }
        status?.let { Text(it, style = MaterialTheme.typography.bodySmall) }
        Column(Modifier.fillMaxWidth().heightIn(max = 360.dp).verticalScroll(rememberScrollState()),
            verticalArrangement = Arrangement.spacedBy(2.dp)) {
            if (filter == "all" || filter == "device") {
                if (localHits.isNotEmpty()) GroupLbl("On your device / in your library")
                // 2026-11-30 (#4): volumes of one saved series become a single card that opens the series
                // page BooksUi already has. Singles and unknown rows keep the old one-tap row untouched.
                val byId = localHits.associateBy { it.id }
                seriesRows(localHits, seriesAuthors).take(if (filter == "device") 20 else 6).forEach { entry ->
                    when (entry) {
                        is BookSearchRow.Series -> SeriesSearchCard(id, entry.group, byId, nav)
                        is BookSearchRow.Volume -> {
                            val b = byId[entry.volume.id] ?: return@forEach
                            Row(Modifier.fillMaxWidth().combinedClickable(
                                onClick = {
                                    nav.navigate("bookdetail/${android.net.Uri.encode(id)}/local/${android.net.Uri.encode(b.id)}")
                                },
                                onLongClick = { menuLocal = b },
                            ).padding(vertical = 8.dp), verticalAlignment = Alignment.CenterVertically) {
                                BookCover(id, b, Modifier.width(44.dp), 0)
                                Spacer(Modifier.width(8.dp))
                                Column(Modifier.weight(1f)) {
                                    Text(b.title, style = MaterialTheme.typography.bodyMedium, maxLines = 2)
                                    Text(listOf(b.folder, b.ext.uppercase()).filter { it.isNotBlank() }.joinToString(" · "),
                                        style = MaterialTheme.typography.bodySmall, maxLines = 1, overflow = TextOverflow.Ellipsis)
                                }
                                TextButton(onClick = {
                                    nav.navigate("read/${android.net.Uri.encode(id)}/books/${android.net.Uri.encode(b.id)}")
                                }) { Text("Read") }
                            }
                        }
                    }
                }
            }
            if (filter == "all" || filter == "ebook") {
                if (ebookHits.isNotEmpty()) GroupLbl("Online eBooks")
                ebookHits.take(if (filter == "ebook") 20 else 6).forEach { hit ->
                    SearchHitRow(id, hit, hit.key in done, nav, { grab(hit) }) { menuHit = hit }
                }
            }
            if (filter == "audio") {   // your own audiobooks first (they sit next to the book), then online ones
                val mine = localHits.filter { it.hasAudio }
                if (mine.isNotEmpty()) GroupLbl("Your audiobooks")
                mine.forEach { b ->
                    Row(Modifier.fillMaxWidth().combinedClickable(
                        onClick = {
                            nav.navigate("bookdetail/${android.net.Uri.encode(id)}/local/${android.net.Uri.encode(b.id)}")
                        },
                        onLongClick = { menuLocal = b },
                    ).padding(vertical = 8.dp), verticalAlignment = Alignment.CenterVertically) {
                        BookCover(id, b, Modifier.width(44.dp), 0)
                        Spacer(Modifier.width(8.dp))
                        Text(b.title, style = MaterialTheme.typography.bodyMedium, maxLines = 2, modifier = Modifier.weight(1f))
                        TextButton(onClick = {
                            nav.navigate("bookdetail/${android.net.Uri.encode(id)}/local/${android.net.Uri.encode(b.id)}")
                        }) { Text("Listen") }
                    }
                }
            }
            if (filter == "all" || filter == "audio") {
                if (audioHits.isNotEmpty()) GroupLbl("Online audiobooks")
                audioHits.take(if (filter == "audio") 20 else 6).forEach { hit ->
                    SearchHitRow(id, hit, hit.key in done, nav, { grab(hit) }) { menuHit = hit }
                }
            }
        }
        Spacer(Modifier.height(2.dp))
    }

    // Owner 2026-11-26: long press works on search results too. Local rows get the actions that make sense
    // for a book already in the library; online rows get a safe subset (no rename/delete before it is ours).
    menuLocal?.let { b ->
        val ctx = androidx.compose.ui.platform.LocalContext.current
        AlertDialog(onDismissRequest = { menuLocal = null },
            title = { Text(b.title, maxLines = 2) },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(2.dp)) {
                    TextButton(onClick = {
                        nav.navigate("bookdetail/${android.net.Uri.encode(id)}/local/${android.net.Uri.encode(b.id)}")
                        menuLocal = null
                    }) { Text("Details") }
                    TextButton(onClick = {
                        nav.navigate("read/${android.net.Uri.encode(id)}/books/${android.net.Uri.encode(b.id)}")
                        menuLocal = null
                    }) { Text("Read") }
                    if (b.hasAudio) TextButton(onClick = {
                        ReadAloud.startAudio(ctx, id, b.id, b.title, b.audioSize)
                        menuLocal = null
                    }) { Text("Play audiobook") }
                    TextButton(onClick = {
                        BookSearchAsk.start(BookSearchAsk.termFor(b.title), bookId = b.id, bookTitle = b.title)
                        menuLocal = null
                    }) { Text("Look for the e-book") }
                    TextButton(onClick = {
                        BookSearchAsk.start(BookSearchAsk.termFor(b.title), "audio", b.id, b.title)
                        menuLocal = null
                    }) { IconText("🎧 Search for an audiobook") }
                }
            },
            confirmButton = { TextButton(onClick = { menuLocal = null }) { Text("Close") } })
    }
    menuHit?.let { hit ->
        AlertDialog(onDismissRequest = { menuHit = null },
            title = { Text(hit.title, maxLines = 2) },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(2.dp)) {
                    TextButton(onClick = {
                        nav.navigate("bookdetail/${android.net.Uri.encode(id)}/online/${android.net.Uri.encode(hit.title)}")
                        menuHit = null
                    }) { Text("Details") }
                    TextButton(onClick = { grab(hit); menuHit = null }) {
                        Text(if (hit.key in done) "Added" else if (hit.kind == "audio") "Grab audiobook" else "Add to library")
                    }
                    TextButton(onClick = {
                        BookSearchAsk.start(BookSearchAsk.termFor(hit.title))
                        menuHit = null
                    }) { Text("Look for the e-book") }
                    TextButton(onClick = {
                        BookSearchAsk.start(BookSearchAsk.termFor(hit.title), "audio", bookTitle = hit.title)
                        menuHit = null
                    }) { IconText("🎧 Search for an audiobook") }
                }
            },
            confirmButton = { TextButton(onClick = { menuHit = null }) { Text("Close") } })
    }
}

@OptIn(ExperimentalFoundationApi::class)
@Composable
private fun SearchHitRow(id: String, hit: BookHit, added: Boolean, nav: NavHostController,
                        onAdd: () -> Unit, onLongClick: () -> Unit) {
    val p = ThemeState.palette
    Row(Modifier.fillMaxWidth().combinedClickable(
        onClick = {
            nav.navigate("bookdetail/${android.net.Uri.encode(id)}/online/${android.net.Uri.encode(hit.title)}")
        },
        onLongClick = onLongClick,
    ).padding(vertical = 8.dp), verticalAlignment = Alignment.CenterVertically) {
        WebBookCover(id, hit.title, hit.key, Modifier.width(44.dp))
        Spacer(Modifier.width(8.dp))
        Column(Modifier.weight(1f)) {
            Text(hit.title, style = MaterialTheme.typography.bodyMedium, color = p.text, maxLines = 2)
            Text(listOf(hit.badge, hit.sub).filter { it.isNotBlank() }.joinToString(" · "),
                style = MaterialTheme.typography.bodySmall, color = p.mute, maxLines = 1, overflow = TextOverflow.Ellipsis)
        }
        TextButton(enabled = !added, onClick = onAdd) { Text(if (added) "Added" else if (hit.kind == "audio") "Grab" else "Add") }
    }
}

/** One card standing in for a whole saved series in search. Taps open the same series page the shelf uses. */
@Composable
private fun SeriesSearchCard(id: String, group: BookSearchSeriesGroup, byId: Map<String, LibItem>,
                             nav: NavHostController, modifier: Modifier = Modifier) {
    val p = ThemeState.palette
    Row(modifier.fillMaxWidth().clip(RoundedCornerShape(12.dp)).background(p.surf.copy(alpha = .62f)).clickable {
        nav.navigate("bookseries/${android.net.Uri.encode(id)}/${android.net.Uri.encode(group.name)}")
    }.padding(horizontal = 10.dp, vertical = 8.dp), verticalAlignment = Alignment.CenterVertically) {
        Box(Modifier.width(52.dp).height(68.dp)) {
            val covers = group.volumes.take(3).mapNotNull { byId[it.id] }
            // A small stack/fan of the first covers, newest on top.
            covers.drop(1).reversed().forEachIndexed { i, b ->
                BookCover(id, b, Modifier.width(40.dp).align(Alignment.CenterStart)
                    .offset(x = (i * 5).dp, y = (-(i + 1) * 3).dp), 0)
            }
            covers.firstOrNull()?.let { b ->
                BookCover(id, b, Modifier.width(40.dp).align(Alignment.CenterEnd), 0)
            }
        }
        Spacer(Modifier.width(10.dp))
        Column(Modifier.weight(1f)) {
            Text("Series", color = p.acc, fontSize = 10.sp, fontWeight = FontWeight.SemiBold)
            Text(group.name, color = p.text, style = MaterialTheme.typography.bodyMedium, maxLines = 2)
            Text("${group.count} books", color = p.mute, style = MaterialTheme.typography.bodySmall, maxLines = 1, overflow = TextOverflow.Ellipsis)
        }
    }
}

/** [key] holds the title, not only the place in the list: "Added" must not stick to row 3 of the next search. */
private data class BookHit(
    val key: String, val title: String, val sub: String, val badge: String,
    val kind: String, val row: JSONObject? = null, val index: Int = -1,
)

// ---- Pure search-side series grouping (no Android/Compose types, so it is unit tested directly) ----

/** The bits of a local hit needed to decide whether it joins a series card. */
internal data class BookSearchVolume(
    val id: String, val title: String, val series: String, val author: String = "",
)

/** A saved series with two or more visible volumes. [name] is the untouched saved name used in the route. */
internal data class BookSearchSeriesGroup(
    val name: String, val key: String, val volumes: List<BookSearchVolume>,
) {
    val count get() = volumes.size
}

internal sealed interface BookSearchRow {
    data class Volume(val volume: BookSearchVolume) : BookSearchRow
    data class Series(val group: BookSearchSeriesGroup) : BookSearchRow
}

internal object BookSearchSeries {
    /** Case/punctuation-insensitive: lower-case, every run of non-alphanumerics becomes one space. */
    internal fun normalize(raw: String?): String = (raw ?: "").lowercase().replace(OTHER, " ").trim()

    private val OTHER = Regex("[^a-z0-9]+")

    /** Series name plus author when the row has one; a blank series can never form a group. */
    internal fun key(series: String?, author: String? = null): String {
        val s = normalize(series)
        if (s.isBlank()) return ""
        val a = normalize(author)
        return if (a.isBlank()) s else "$s|$a"
    }

    /**
     * Ordered rows for the search list: every 2+ volume series becomes one [BookSearchRow.Series] at the
     * position of its first volume, and later volumes are dropped. Singles and unknown series stay as
     * [BookSearchRow.Volume] rows in their original order, so one-tap behaviour is unchanged for them.
     */
    internal fun rows(items: List<BookSearchVolume>): List<BookSearchRow> {
        val counts = HashMap<String, Int>()
        val names = LinkedHashMap<String, String>()
        val members = LinkedHashMap<String, MutableList<BookSearchVolume>>()
        items.forEach { v ->
            val k = key(v.series, v.author)
            if (k.isEmpty()) return@forEach
            counts[k] = (counts[k] ?: 0) + 1
            names.putIfAbsent(k, v.series.trim())
            members.getOrPut(k) { mutableListOf() }.add(v)
        }
        val emitted = HashSet<String>()
        val out = ArrayList<BookSearchRow>(items.size)
        items.forEach { v ->
            val k = key(v.series, v.author)
            if (k.isEmpty() || (counts[k] ?: 0) < 2) out += BookSearchRow.Volume(v)
            else if (emitted.add(k)) out += BookSearchRow.Series(
                BookSearchSeriesGroup(names.getValue(k), k, members.getValue(k)))
        }
        return out
    }
}

/** Saved author by book id from `/v1/library/books/metadata`; failures simply mean "author unknown". */
internal fun bookSearchAuthors(root: JSONObject?): Map<String, String> {
    val all = root?.optJSONObject("items") ?: return emptyMap()
    val out = HashMap<String, String>()
    for (id in all.keys()) out[id] = all.optJSONObject(id)?.optString("author").orEmpty()
    return out
}

/** Bridge from the library rows the search screen already has to the pure grouping helper above. */
internal fun seriesRows(items: List<LibItem>, authors: Map<String, String>): List<BookSearchRow> =
    BookSearchSeries.rows(items.map { BookSearchVolume(it.id, it.title, it.series, authors[it.id].orEmpty()) })

/** A search handed to the Books search bar from elsewhere (the long-press menu's "Look for the e-book").
 *  The book it came from travels with it: grabbing an audiobook then remembers that e-book so the
 *  server bundles the finished download with it instead of leaving a bare audio file. */
object BookSearchAsk {
    val q = kotlinx.coroutines.flow.MutableStateFlow<String?>(null)
    val bookId = kotlinx.coroutines.flow.MutableStateFlow<String?>(null)
    val bookTitle = kotlinx.coroutines.flow.MutableStateFlow<String?>(null)
    /** "Find an audiobook" opens the same search already on the Audiobooks chip. */
    val filter = kotlinx.coroutines.flow.MutableStateFlow<String?>(null)

    /** Every handoff resets the book context: a search opened from the Audiobooks tab (or any later
     *  search) must not inherit a previous book's "bundle this download" hint. `q` is set last so the
     *  search screen sees all four values when its LaunchedEffect fires. */
    fun start(term: String, filter: String = "all", bookId: String = "", bookTitle: String = "") {
        this.bookId.value = bookId.ifBlank { null }
        this.bookTitle.value = bookTitle.ifBlank { null }
        this.filter.value = filter
        this.q.value = term
    }

    private val LIBGEN = Regex("""^\s*(?:\[[^\]]*\]\s*)?([^{]+)\{([^}]*)\}""")
    private val BRACKETS = Regex("""\s*[\(\[].*$""")
    private val AI_VOICE = Regex("""\s*-\s*AI narration\s*$""", RegexOption.IGNORE_CASE)

    /** The book's own name without the download clutter: "Title -- Author -- 2017 -- ..." -> "Title Author". */
    fun termFor(title: String): String {
        // 3.24: LibGen names - "[Series 1 - Series 1] Title{Author}(2016, Publisher){12345}" - became a search for
        // "[Series 1 - Series" (owner screenshot). Drop the leading [series] tag, take {Author}, drop the rest.
        val lg = LIBGEN.find(title)
        if (lg != null && !title.contains(" -- ")) {
            val name = lg.groupValues[1].replace("_ ", ": ").replace(BRACKETS, "").trim()
            val author = lg.groupValues[2].takeIf { a -> a.isNotBlank() && !a.trim().first().isDigit() }
                ?.substringBefore(';')?.substringBefore(',')?.trim().orEmpty()
            if (name.isNotBlank()) return listOf(name, author).filter { it.isNotBlank() }.joinToString(" ")
        }
        val parts = title.replace(AI_VOICE, "").split(" -- ").map { it.trim() }
        val name = parts.first().replace("_ ", ": ").replace(BRACKETS, "").trim()
        val author = parts.getOrNull(1)?.takeIf { !it.first().isDigit() }?.substringBefore(';')?.substringBefore(',')?.trim().orEmpty()
        return listOf(name.ifBlank { parts.first() }, author).filter { it.isNotBlank() }.joinToString(" ")
    }
}
