package dev.homelab.phone

import android.content.Intent
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.net.Uri
import android.util.LruCache
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.activity.compose.BackHandler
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
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.sync.Semaphore
import kotlinx.coroutines.sync.withPermit
import kotlinx.coroutines.withContext
import org.json.JSONObject

/*
 * Find anything (2.69): one search box over everything on the server - files, photos (the photo index + Immich's smart
 * search, faces and text in pictures), books, notes and voice memos, Paperless documents, mesh messages and Claude
 * conversations - through GET /v1/find (agent routes_find.py). Base > the search line at the top.
 *
 * Typing waits 300 ms, then asks twice: a quick call (every source gets 0.9 s on the server, so the first results show
 * within about a second), then a full one; sources still working ("slow": a cold Immich, a busy Claude bridge) are asked
 * again a few times. A new keystroke cancels all of that (the LaunchedEffect restarts). Tapping a result opens the
 * screen that already shows that thing: Files (image viewer / player / open), the reader, the note editor, Paperless
 * (download + open, as in Files), People; mesh and Claude messages show in a sheet with a button to their app.
 */

private val P get() = ThemeState.palette

// ---------------------------------------------------------------------------- parsing (unit-tested, no Android)

data class FindHit(val kind: String, val id: String, val title: String, val snippet: String, val thumb: String, val time: Long,
                   val open: JSONObject)

data class FindGroup(val kind: String, val label: String, val more: Boolean, val hits: List<FindHit>)

/** [slow] / [failed] = source names still working / that failed (sources that are "off" are not mentioned). */
data class FindAnswer(val groups: List<FindGroup>, val pending: Boolean, val slow: List<String>, val failed: List<String>,
                      /** the server fixed a typo and searched these words instead */ val fixed: String = "")

object FindParse {
    /** URL-encodes like Uri.encode (spaces as %20), without Android, so the unit tests can run it. */
    fun enc(s: String): String = java.net.URLEncoder.encode(s, "UTF-8").replace("+", "%20")

    val KINDS = listOf("" to "All", "file" to "Files", "photo" to "Photos", "book" to "Books", "note" to "Notes",
        "doc" to "Documents", "mesh" to "Mesh", "claude" to "Claude")

    private val SOURCE_NAMES = mapOf("file" to "Files", "immich-smart" to "Immich", "immich-ocr" to "Immich text",
        "immich-people" to "Immich people", "book" to "Books", "doc" to "Paperless", "mesh" to "Mesh", "claude" to "Claude")

    fun sourceName(key: String) = SOURCE_NAMES[key] ?: SOURCE_NAMES[key.substringBefore(':')] ?: key.substringBefore(':').replaceFirstChar { it.uppercase() }

    fun hit(o: JSONObject) = FindHit(o.optString("kind"), o.optString("id"), o.optString("title"), o.optString("snippet"),
        o.optString("thumb"), o.optDouble("time", 0.0).let { if (it.isNaN()) 0L else (it * 1000).toLong() }, o.optJSONObject("open") ?: JSONObject())

    fun answer(o: JSONObject?): FindAnswer {
        if (o == null) return FindAnswer(emptyList(), false, emptyList(), emptyList())
        val groups = o.optJSONArray("groups").objects().map { g ->
            FindGroup(g.optString("kind"), g.optString("label").ifBlank { g.optString("kind") }, g.optBoolean("more"),
                g.optJSONArray("results").objects().map(::hit))
        }.filter { it.hits.isNotEmpty() }
        val st = o.optJSONObject("status") ?: JSONObject()
        val slow = ArrayList<String>(); val failed = ArrayList<String>()
        st.keys().forEach { k ->
            when (st.optJSONObject(k)?.optString("state")) {
                "slow" -> slow += sourceName(k)
                "error" -> failed += sourceName(k)
            }
        }
        return FindAnswer(groups, o.optBoolean("pending") || slow.isNotEmpty(), slow.distinct().sorted(), failed.distinct().sorted(), o.optString("fixed"))
    }

    /** A later answer for the same words: keep what the earlier one had for sources that are still slow now. */
    fun merge(old: FindAnswer?, new: FindAnswer): FindAnswer {
        if (old == null) return new
        val kinds = new.groups.map { it.kind }.toSet()
        val keep = if (new.pending) old.groups.filter { it.kind !in kinds } else emptyList()
        return new.copy(groups = new.groups + keep)
    }

    /** The app screen (a nav route) for a result, or null when it needs more than a route (Files, Paperless, a sheet). */
    fun route(server: String, open: JSONObject): String? {
        val id = enc(server)
        return when (open.optString("screen")) {
            "book" -> "read/$id/books/${enc(open.optString("iid"))}"
            "note" -> "note/$id/${enc(open.optString("nid"))}"
            "memos" -> "memos/$id"
            "people" -> "people/$id"
            "gallery" -> "gallery/$id"
            else -> null
        }
    }

    /** A Files entry for an `open.screen == "file"` result. */
    fun entry(open: JSONObject): FEntry {
        val path = open.optString("path").trimStart('/')
        val name = path.substringAfterLast('/')
        val dir = open.optBoolean("dir")
        return FEntry(open.optString("root"), path, name, dir, open.optLong("size"), 0L,
            if (dir) "dir" else open.optString("kind").ifBlank { kindOf(name) })
    }

    fun path(q: String, kinds: String, fast: Boolean, limit: Int = 8): String =
        "/v1/find?q=${enc(q)}&limit=$limit" + (if (kinds.isNotBlank()) "&kinds=${enc(kinds)}" else "") + (if (fast) "&fast=1" else "")
}

/** What Files should open once it is shown (a search result handed over): a file, or a Paperless document. */
object FindOpen {
    @Volatile var file: Pair<String, FEntry>? = null       // server id -> the entry
    @Volatile var doc: Pair<String, JSONObject>? = null    // server id -> {id, title, download}

    fun takeFile(server: String): FEntry? = file?.takeIf { it.first == server }?.second?.also { file = null }
    fun takeDoc(server: String): JSONObject? = doc?.takeIf { it.first == server }?.second?.also { doc = null }
}

// ---------------------------------------------------------------------------- thumbnails

private object FindThumbs {
    val cache = object : LruCache<String, Bitmap>(10 * 1024 * 1024) { override fun sizeOf(key: String, value: Bitmap) = value.byteCount }
    val gate = Semaphore(4)
    val failed = HashSet<String>()
    suspend fun get(server: String, path: String): Bitmap? {
        val key = "$server|$path"
        cache.get(key)?.let { return it }
        if (key in failed) return null
        return gate.withPermit {
            attempt {
                val b = Repo.bytesAt(server, path)
                withContext(Dispatchers.Default) { BitmapFactory.decodeByteArray(b, 0, b.size) }
            }.onSuccess { if (it != null) cache.put(key, it) else failed.add(key) }
                // only the server's own "no" is final; a lost connection may work on the next look
                .onFailure { if (it is Api.HttpError && it.code in 400..499) failed.add(key) }
                .getOrNull()
        }
    }
}

private fun kindIco(kind: String) = when (kind) {
    "file" -> Ico.FOLDER; "photo" -> Ico.PHOTO; "book" -> Ico.BOOKS; "note" -> Ico.NOTES; "doc" -> Ico.LIST
    "mesh" -> Ico.NET; "claude" -> Ico.CLAUDE; else -> Ico.BOX
}

@Composable
private fun HitThumb(server: String, h: FindHit) {
    var bmp by remember(h.thumb) { mutableStateOf(if (h.thumb.isBlank()) null else FindThumbs.cache.get("$server|${h.thumb}")) }
    if (h.thumb.isNotBlank() && bmp == null) LaunchedEffect(h.thumb) { bmp = FindThumbs.get(server, h.thumb) }
    Box(Modifier.size(46.dp).clip(panelShape()).background(P.fill), contentAlignment = Alignment.Center) {
        bmp?.let { Image(it.asImageBitmap(), null, Modifier.fillMaxSize(), contentScale = ContentScale.Crop) } ?: LineIcon(kindIco(h.kind), P.mute, 22.dp)
    }
}

// ---------------------------------------------------------------------------- Base entry + the screen

/** The search line at the top of Base: opens Find anything for the server in focus. */
@Composable
fun FindEntry(onClick: () -> Unit) {
    val shape = pillShape()
    Row(Modifier.fillMaxWidth().clip(shape).background(P.surf.copy(alpha = .62f)).border(1.dp, P.line, shape).clickable(onClick = onClick)
        .padding(horizontal = 12.dp, vertical = 9.dp), verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        LineIcon("M4 10a6 6 0 1 0 12 0a6 6 0 1 0 -12 0M15 15l5 5", P.mute, 18.dp, 24f)   // 2026-12-08: no emoji
        Text("Find anything: files, photos, books, notes, documents…", fontSize = 13.sp, color = P.mute, maxLines = 1,
            overflow = TextOverflow.Ellipsis, fontFamily = bodyFont)
    }
}

private fun findAgo(ms: Long): String = if (ms <= 0) "" else java.text.SimpleDateFormat("d MMM yyyy", java.util.Locale.getDefault()).format(java.util.Date(ms))

@Composable
fun FindScreen(id: String, nav: NavHostController, initial: String = "") {
    val ctx = LocalContext.current
    var q by rememberSaveable { mutableStateOf(initial) }
    var kinds by rememberSaveable { mutableStateOf("") }
    var answer by remember { mutableStateOf<FindAnswer?>(null) }
    var busy by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    // improvement 7: typedAs = what was typed before a typo fix, fixedTo = the fix searched instead, exact = searched as typed
    var typedAs by remember { mutableStateOf<String?>(null) }
    var fixedTo by remember { mutableStateOf<String?>(null) }
    var exact by remember { mutableStateOf<String?>(null) }
    var sheet by remember { mutableStateOf<FindHit?>(null) }
    // Back should close the result sheet first, then leave Find (owner report 2026-11-22).
    BackHandler(enabled = sheet != null) { sheet = null }
    val focus = remember { FocusRequester() }
    LaunchedEffect(answer) { answer?.takeIf { it.groups.isNotEmpty() && q.trim().length >= 2 }?.let { FindRecents.add(ctx, q.trim()) } }
    LaunchedEffect(Unit) { runCatching { focus.requestFocus() } }

    // Debounced; a new q / kind cancels this whole block (stale calls are dropped with it).
    LaunchedEffect(id, q, kinds) {
        val term = q.trim()
        if (fixedTo != null && !term.equals(fixedTo, true)) { typedAs = null; fixedTo = null }
        if (exact != null && !term.equals(exact, true)) exact = null
        if (term.length < 2) { answer = null; busy = false; error = null; return@LaunchedEffect }
        delay(300)
        val s = Repo.server(id) ?: run { error = "This server is gone"; return@LaunchedEffect }
        busy = true; error = null
        var last: FindAnswer? = null
        suspend fun ask(fast: Boolean): Boolean = attempt {
            val a = FindParse.answer(Repo.api.call(s, "GET", FindParse.path(term, kinds, fast), null, if (fast) 15_000 else 30_000))
            last = FindParse.merge(last, a); answer = last; error = null
            a.pending
        }.getOrElse { if (last == null) error = friendlyError(it); true }
        if (ask(fast = true)) {
            var more = ask(fast = false)
            var tries = 0
            while (more && tries < 6) { delay(2500); more = ask(fast = false); tries++ }
        }
        // 2026-12-08 (improvement 7 "search that forgives typos"): nothing found -> ask the server's spelling fixer over every
        // library's names ("yakusa" -> "yakuza") and search that instead, saying so
        if (last?.groups?.isEmpty() == true && fixedTo == null && exact == null) {
            val fix = listOf("manga", "anime", "tv", "movies", "books", "music").firstNotNullOfOrNull { k ->
                attempt { Repo.searchFix(id, term, k)?.optString("fix") }.getOrNull()?.takeIf { it.isNotBlank() && !it.equals(term, true) }
            }
            if (fix != null) { typedAs = term; fixedTo = fix; q = fix }
        }
        busy = false
    }

    fun open(h: FindHit) {
        val o = h.open
        FindParse.route(id, o)?.let { nav.navigate(it); return }
        when (o.optString("screen")) {
            "file" -> { FindOpen.file = id to FindParse.entry(o); nav.navigate("files/${Uri.encode(id)}") }
            "doc" -> { FindOpen.doc = id to o; nav.navigate("files/${Uri.encode(id)}") }
            else -> sheet = h
        }
    }

    sheet?.let { h ->
        val pkg = if (h.kind == "mesh") "dev.t1000e.companion" else "dev.clawatch.phone"
        val launch = remember(pkg) { runCatching { ctx.packageManager.getLaunchIntentForPackage(pkg) }.getOrNull()
            ?: if (h.kind == "claude") runCatching { ctx.packageManager.getLaunchIntentForPackage("dev.homelab.claude") }.getOrNull() else null }
        AlertDialog(onDismissRequest = { sheet = null },
            title = { Text(h.title, maxLines = 2, overflow = TextOverflow.Ellipsis) },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    if (h.time > 0) Lbl(findAgo(h.time), mono = true)
                    val from = h.open.optString("from")
                    if (from.isNotBlank()) Lbl(from)
                    Text(h.open.optString("text").ifBlank { h.snippet }, fontSize = 14.sp)
                }
            },
            confirmButton = {
                if (launch != null) TextButton(onClick = { sheet = null; runCatching { ctx.startActivity(launch.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) } }) {
                    Text(if (h.kind == "mesh") "Open T1000 Companion" else "Open Claude")
                }
            },
            dismissButton = { TextButton(onClick = { sheet = null }) { Text("Close") } })
    }

    Column(Modifier.fillMaxSize()) {
        HlBackHeader("Find anything", { nav.popBackStack() }, kicker = "Homelab // Find")
        Column(Modifier.padding(horizontal = 16.dp)) {
            OutlinedTextField(q, { q = it }, singleLine = true, placeholder = { Text("Words, a name, a place…") },
                modifier = Modifier.fillMaxWidth().focusRequester(focus))
            ChipRow { FindParse.KINDS.forEach { (k, label) -> HlChip(label, kinds == k) { kinds = k } } }
            val a = answer
            val line = when {
                error != null -> null
                busy && a == null -> "Searching…"
                a != null && a.slow.isNotEmpty() -> "Still looking in " + a.slow.joinToString(", ") + "…"
                else -> null
            }
            line?.let { Lbl(it, modifier = Modifier.padding(bottom = 4.dp)) }
            error?.let { Text(it, color = Bad, fontSize = 12.sp, modifier = Modifier.padding(bottom = 4.dp)) }
            typedAs?.let { t -> Text("Showing results for \"${q.trim()}\" - you typed \"$t\". Tap to search that exactly.", fontSize = 12.sp, color = P.acc,
                modifier = Modifier.padding(bottom = 4.dp).clickable { exact = t; typedAs = null; fixedTo = null; q = t }) }
        }
        LazyColumn(Modifier.weight(1f), contentPadding = PaddingValues(14.dp, 4.dp, 14.dp, 16.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            val a = answer
            if (q.trim().length < 2) item {
                Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    // idea 8 (2026-12-07): your last searches, one tap to run again
                    val recent = remember { FindRecents.all(ctx) }
                    if (recent.isNotEmpty()) {
                        Lbl("Recent")
                        ChipRow { recent.forEach { r -> HlChip(r, false) { q = r } } }
                    }
                    Hint("One search over files, photos (also what is in them, faces and text in pictures), books, notes and voice memos, documents, mesh messages and Claude conversations.")
                }
            }
            if (a != null && a.fixed.isNotBlank() && a.groups.isNotEmpty()) item {
                Lbl("Showing results for “${a.fixed}”", color = ThemeState.palette.acc)
            }
            if (q.trim().length < 2) Unit
            else if (a != null && a.groups.isEmpty() && !busy) item { Hint("Nothing found for that." + if (a.failed.isNotEmpty()) " (Couldn't ask: ${a.failed.joinToString(", ")})" else "") }
            a?.groups?.forEach { g ->
                item(key = "g:" + g.kind) {
                    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                        GroupLbl(g.label + " · " + g.hits.size + if (g.more) "+" else "")
                        if (g.more && kinds.isBlank()) TextButton(onClick = { kinds = g.kind }) { Text("More", fontSize = 12.sp) }
                    }
                }
                itemsSafe(g.hits, key = { "h:" + g.kind + ":" + it.id }) { h ->
                    Panel(onClick = { open(h) }) {
                        Row(horizontalArrangement = Arrangement.spacedBy(10.dp), verticalAlignment = Alignment.CenterVertically) {
                            HitThumb(id, h)
                            Column(Modifier.weight(1f)) {
                                Text(h.title, fontSize = 14.sp, maxLines = 1, overflow = TextOverflow.Ellipsis, fontFamily = bodyFont)
                                if (h.snippet.isNotBlank()) Text(h.snippet, fontSize = 12.sp, color = P.mute, maxLines = 2, overflow = TextOverflow.Ellipsis)
                                if (h.time > 0 && h.kind != "photo") Lbl(findAgo(h.time), mono = true)
                            }
                        }
                    }
                }
            }
            if (a != null && a.failed.isNotEmpty() && a.groups.isNotEmpty()) item { Lbl("Couldn't ask: " + a.failed.joinToString(", ")) }
        }
    }
}


/** Idea 8 (2026-12-07): the last 8 searches that found something, newest first (this phone only). */
internal object FindRecents {
    private fun sp(ctx: android.content.Context) = ctx.getSharedPreferences("find_recents", android.content.Context.MODE_PRIVATE)
    fun all(ctx: android.content.Context): List<String> =
        runCatching { org.json.JSONArray(sp(ctx).getString("q", "[]")).let { a -> (0 until a.length()).map { a.getString(it) } } }.getOrDefault(emptyList())
    fun add(ctx: android.content.Context, q: String) {
        val list = (listOf(q) + all(ctx).filterNot { it.equals(q, true) }).take(8)
        sp(ctx).edit().putString("q", org.json.JSONArray(list).toString()).apply()
    }
}
