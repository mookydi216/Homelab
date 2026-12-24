package dev.homelab.phone

import android.net.Uri
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import kotlinx.coroutines.launch
import org.json.JSONObject

/**
 * Audiobooks (owner request 2026-11-23): every audiobook on the server in one list, whether it sits next to its
 * e-book, is an "AI narration" copy or is a bare audio file. Tap to play; hold for keep on phone, find the e-book,
 * open the book, or delete the audio file (it goes to the library's trash folder; the e-book stays).
 */
@OptIn(androidx.compose.foundation.ExperimentalFoundationApi::class)
@Composable
fun AudiobooksScreen(id: String, nav: NavHostController) {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    val P = ThemeState.palette
    var rows by keptState<List<JSONObject>?>("AudiobooksUi.AudiobooksScreen.rows:$id", null)
    var books by remember { mutableStateOf<Map<String, LibItem>>(emptyMap()) }
    var meta by remember { mutableStateOf<Map<String, BookMetaView>>(emptyMap()) }
    var bySeries by remember { mutableStateOf(false) }
    var q by remember { mutableStateOf("") }
    var msg by remember { mutableStateOf<String?>(null) }
    var menu by remember { mutableStateOf<JSONObject?>(null) }
    var confirm by remember { mutableStateOf<JSONObject?>(null) }
    var tick by remember { mutableIntStateOf(0) }
    LaunchedEffect(id, tick) {
        runCatching {
            rows = Repo.audiobooks(id, refresh = tick > 0)?.optJSONArray("items").objects()
            books = runCatching { (Repo.libraryList(id, "books") ?: emptyList()).map(LibItem::of).associateBy { it.id } }
                .getOrDefault(emptyMap())
            // Same sidecar as the Books shelf: audiobooks get their e-book's series and reading order.
            meta = runCatching { Repo.booksMetaAll(id)?.let(::parseBookMeta) ?: emptyMap() }.getOrDefault(emptyMap())
        }.onFailure { msg = friendlyError(it) }
    }
    fun nice(o: JSONObject) = BookSearchAsk.termFor(o.optString("title")).ifBlank { o.optString("title") } +
        if (o.optString("variant").isNotBlank() || o.optString("title").contains("AI narration", true)) " · AI voice" else ""
    fun bookOf(o: JSONObject) = books[o.optString("book")]
    fun order(o: JSONObject): String {
        val b = bookOf(o)
        return BookSeries.label(BookSeries.numberOf(b?.title ?: o.optString("title"), meta[o.optString("book")]))
    }
    fun seriesOf(o: JSONObject): String {
        val b = bookOf(o)
        return BookSeries.seriesOf(b?.title ?: o.optString("title"), meta[o.optString("book")]).orEmpty()
    }
    fun play(o: JSONObject) {
        if (o.optBoolean("broken")) { msg = "${nice(o)}: the file on the server is damaged (a download that stopped early) - delete it and get it again."; return }
        val b = books[o.optString("book")]
        // 2026-11-23 (3.23): an audiobook with no e-book - or a book in many parts the server joined into one - plays
        // by its own id; the server's audio_read accepts audiobook ids, so the same player and resume place work
        if (b == null) { ReadAloud.startAudio(ctx, id, o.optString("id"), nice(o), o.optLong("size")); msg = "Playing ${nice(o)}"; return }
        ReadAloud.startAudio(ctx, id, b.id, b.title, o.optLong("size"), o.optString("variant"))
        msg = "Playing ${nice(o)}"
    }
    Column(Modifier.fillMaxSize()) {
        HlBackHeader("Audiobooks", { nav.popBackStack() }, kicker = "Media // Audiobooks")
        Refreshable({ tick++ }, Modifier.weight(1f)) {
            val all = remember(rows) { rows.orEmpty().map { it to nice(it).lowercase() }.sortedBy { it.second }.map { it.first } }
            val shown = all.filter { Fuzzy.matches(q, it.optString("title") + " " + it.optString("folder")) }
            val groups: List<Pair<String, List<JSONObject>>> = if (bySeries)
                shown.groupBy { seriesOf(it) }.toList().sortedWith(compareBy({ it.first.isBlank() }, { it.first.lowercase() }))
                    .map { it.first to it.second.sortedWith(compareBy<JSONObject> {
                        BookSeries.numberOf(bookOf(it)?.title ?: it.optString("title"), meta[it.optString("book")]) ?: Float.MAX_VALUE
                    }.thenBy { nice(it).lowercase() }) }
            else listOf("" to shown)
            LazyColumn(Modifier.fillMaxSize(), contentPadding = PaddingValues(16.dp, 0.dp, 16.dp, 16.dp),
                verticalArrangement = Arrangement.spacedBy(8.dp)) {
                item(key = "head") {
                    Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                        HlSearchBar(q, { q = it }, "Search audiobooks")
                        Lbl("${all.size} audiobooks · ${sizeLabel(all.sumOf { it.optLong("size") })} · tap to play, hold for more")
                        TextButton(onClick = { bySeries = !bySeries }) {
                            Text(if (bySeries) "All audiobooks" else "Group by series (reading order)", maxLines = 1, softWrap = false)
                        }
                        msg?.let { Text(it, fontSize = 12.sp, color = P.acc) }
                    }
                }
                if (rows == null) item(key = "wait") { SkeletonRows(6) }
                groups.forEach { (name, list) ->
                    if (bySeries) item(key = "group-$name") {
                        Text((name.ifBlank { "NO SERIES" }).uppercase(), color = P.mute, fontSize = 12.sp, letterSpacing = 1.sp)
                    }
                    itemsSafe(list, key = { it.optString("id") }) { o ->
                        val n = order(o)
                        Row(Modifier.fillMaxWidth().clip(RoundedCornerShape(12.dp)).background(P.surf.copy(alpha = .62f))
                            .combinedClickable(onClick = { play(o) }, onLongClick = { menu = o }).padding(12.dp),
                            verticalAlignment = Alignment.CenterVertically) {
                            IconText("🎧", fontSize = 20.sp, modifier = Modifier.padding(end = 10.dp))
                            Column(Modifier.weight(1f)) {
                                Text(if (bySeries && n.isNotBlank()) "#$n ${nice(o)}" else nice(o),
                                    fontSize = 14.sp, fontWeight = FontWeight.SemiBold, color = P.text, maxLines = 2, overflow = TextOverflow.Ellipsis)
                                Lbl(listOf(if (o.optBoolean("broken")) "⚠ damaged file" else "", o.optString("ext").uppercase(), sizeLabel(o.optLong("size")),
                                    if (o.optInt("parts") > 1) "${o.optInt("parts")} parts in one" else "",
                                    if (books.containsKey(o.optString("book"))) "with the e-book" else "audio only",
                                    if (OfflineMedia.entry(ctx, id, "audiobook", o.optString("book")) != null) "on this phone" else "")
                                    .filter { it.isNotBlank() }.joinToString(" · "))
                            }
                            Text("⋮", fontSize = 18.sp, color = P.mute, modifier = Modifier.clickable { menu = o }.padding(8.dp))
                        }
                    }
                }
                if (rows != null && shown.isEmpty()) item(key = "none") {
                    Hint(if (all.isEmpty()) "No audiobooks yet. Grab one in Books (search, Audiobooks filter) or put .m4b / .mp3 files in the books folder."
                         else "No audiobook matches “$q”.")
                }
            }
        }
    }
    menu?.let { o ->
        val b = books[o.optString("book")]
        AlertDialog(onDismissRequest = { menu = null }, title = { Text(nice(o), maxLines = 2) }, text = {
            Column(Modifier.heightIn(max = 420.dp).verticalScroll(rememberScrollState())) {
                TextButton(onClick = { menu = null; play(o) }) { Text("▶ Play") }
                if (b != null) TextButton(onClick = { menu = null; nav.navigate("bookdetail/${Uri.encode(id)}/local/${Uri.encode(b.id)}") }) { Text("Open the book page") }
                if (b != null) {
                    val kept = OfflineMedia.entry(ctx, id, "audiobook", b.id)
                    if (kept == null) TextButton(onClick = {
                        menu = null
                        msg = OfflineMedia.keep(ctx, id, "audiobook", b, o.optLong("size")) ?: "Downloading to this phone on Wi-Fi (Read › More › Kept on this phone)"
                    }) { Text("Keep on this phone") }
                    else TextButton(onClick = { menu = null; OfflineMedia.remove(ctx, kept.key); msg = "Removed from this phone (still on the server)" }) { Text("Remove from this phone") }
                }
                if (b == null) TextButton(onClick = {
                    menu = null
                    BookSearchAsk.start(BookSearchAsk.termFor(o.optString("title")))
                    nav.navigate("search/${Uri.encode(id)}/books")
                }) { IconText("🔎 Look for the e-book") }
                TextButton(onClick = { menu = null; confirm = o }) { Text("Delete the audiobook…", color = Bad) }
            }
        }, confirmButton = {}, dismissButton = { TextButton(onClick = { menu = null }) { Text("Close") } })
    }
    confirm?.let { o ->
        AlertDialog(onDismissRequest = { confirm = null }, title = { Text("Delete this audiobook?") },
            text = { Text("${nice(o)} (${sizeLabel(o.optLong("size"))}) goes to the books folder's trash on the server, so it can be put back from the PC. The e-book stays.") },
            confirmButton = {
                TextButton(onClick = {
                    val aid = o.optString("id"); confirm = null
                    scope.launch {
                        msg = runCatching { Repo.audiobookDelete(id, aid); rows = rows?.filter { it.optString("id") != aid }; "Moved to the trash" }
                            .getOrElse { friendlyError(it) }
                    }
                }) { Text("Delete", color = Bad) }
            }, dismissButton = { TextButton(onClick = { confirm = null }) { Text("Cancel") } })
    }
}
