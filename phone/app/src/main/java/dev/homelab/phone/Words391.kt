package dev.homelab.phone

import android.content.Context
import android.database.sqlite.SQLiteDatabase
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalClipboardManager
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.font.FontStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.io.File

/*
 * 3.91 (2026-12-20, owner's picks 1, 2 and 8): hold a paragraph in a book to see what a word means (an English dictionary kept on
 * the phone, so it works offline) or to keep the passage as a quote; and song lyrics that follow the music.
 */

/** WordNet 3.1 as one SQLite file, made by the server (dictionary.py) and fetched once. The same look-up as the server's. */
object Dictionary {
    private const val NAME = "dictionary-en.db"
    private val ENDINGS = listOf("ies" to "y", "ves" to "f", "es" to "", "es" to "e", "s" to "", "ied" to "y", "ed" to "", "ed" to "e", "ing" to "", "ing" to "e",
        "er" to "", "er" to "e", "ier" to "y", "est" to "", "est" to "e", "iest" to "y", "'s" to "", "ly" to "")

    private val EXAMPLE = Regex("\"([^\"]+)\"")

    data class Meaning(val of: String, val kind: String, val text: String, val example: String, val same: String)

    fun file(ctx: Context) = File(ctx.filesDir, NAME)
    fun ready(ctx: Context) = file(ctx).length() > 1_000_000

    suspend fun fetch(ctx: Context, id: String) = withContext(Dispatchers.IO) {
        val b = Repo.bytesAt(id, "/v1/dictionary/file")
        require(b.size > 1_000_000 && String(b, 0, 15) == "SQLite format 3") { "The dictionary did not come through. Try again." }
        val tmp = File(ctx.filesDir, "$NAME.part")
        tmp.writeBytes(b)
        require(tmp.renameTo(file(ctx))) { "No room for the dictionary on this phone" }
    }

    fun clean(w: String) = w.lowercase().replace('’', '\'').trim { !it.isLetterOrDigit() }

    fun candidates(word: String, irregular: List<String>): List<String> {
        val w = clean(word)
        val out = mutableListOf(w)
        out += irregular
        for ((end, put) in ENDINGS) if (w.endsWith(end) && w.length - end.length >= 2) {
            val stem = w.dropLast(end.length) + put
            out += stem
            if (end in setOf("ed", "ing", "er", "est") && put.isEmpty() && stem.length > 3 && stem.last() == stem[stem.length - 2]) out += stem.dropLast(1)
        }
        return out.filter { it.isNotEmpty() }.distinct()
    }

    /** (the word looked up, its meanings). "stopped" gives its own meaning and those of "stop". */
    fun lookup(ctx: Context, word: String, limit: Int = 8): Pair<String, List<Meaning>> {
        val w = clean(word)
        SQLiteDatabase.openDatabase(file(ctx).path, null, SQLiteDatabase.OPEN_READONLY).use { db ->
            val irregular = db.rawQuery("SELECT w FROM form WHERE f=?", arrayOf(w)).use { c -> buildList { while (c.moveToNext()) add(c.getString(0)) } }
            val out = mutableListOf<Meaning>()
            var base = w
            for (c in candidates(word, irregular)) {
                val rows = db.rawQuery("SELECT m.kind, m.text, m.same FROM word w JOIN mean m ON m.id=w.id WHERE w.w=? ORDER BY w.rank DESC LIMIT ?", arrayOf(c, "$limit")).use { cur ->
                    buildList { while (cur.moveToNext()) add(Triple(cur.getString(0), cur.getString(1), cur.getString(2).orEmpty())) }
                }
                if (rows.isNotEmpty() && out.isEmpty()) base = c
                out += rows.map { (k, t, s) ->
                    Meaning(if (c == w) "" else c, k, t.split("; \"")[0], EXAMPLE.find(t)?.groupValues?.get(1).orEmpty(),
                        s.split(", ").filter { it.isNotBlank() && it.lowercase() != c }.joinToString(", "))
                }
                if (rows.isNotEmpty() && c != w) break
            }
            return base to out.take(limit + 4)
        }
    }
}

/** The words of a paragraph to tap, what the tapped one means, and "keep as a quote". */
@OptIn(ExperimentalLayoutApi::class)
@Composable
fun WordSheet(id: String, text: String, book: String, iid: String, block: Int, onClose: () -> Unit) {
    val ctx = LocalContext.current
    val clip = LocalClipboardManager.current
    val r = rememberRunner()
    var word by remember { mutableStateOf<String?>(null) }
    var found by remember { mutableStateOf<Pair<String, List<Dictionary.Meaning>>?>(null) }
    var have by remember { mutableStateOf(Dictionary.ready(ctx)) }
    var said by remember { mutableStateOf<String?>(null) }
    val p = ThemeState.palette
    LaunchedEffect(word, have) {
        val w = word ?: return@LaunchedEffect
        found = null
        if (have) found = withContext(Dispatchers.IO) { runCatching { Dictionary.lookup(ctx, w) }.getOrNull() }
    }
    AlertDialog(onDismissRequest = onClose,
        title = { Text(found?.first ?: word ?: "This passage", maxLines = 1, overflow = TextOverflow.Ellipsis) },
        text = {
            Column(Modifier.heightIn(max = 520.dp).verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                if (word == null) {
                    Text("Tap a word to see what it means", fontSize = 12.sp, color = p.mute)
                    FlowRow(horizontalArrangement = Arrangement.spacedBy(4.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                        text.split(Regex("\\s+")).filter { Dictionary.clean(it).any(Char::isLetter) }.take(400).forEach { w ->
                            Text(w, Modifier.clip(RoundedCornerShape(6.dp)).clickable { word = w }.padding(horizontal = 4.dp, vertical = 3.dp), fontSize = 15.sp)
                        }
                    }
                } else if (!have) {
                    Text("The dictionary is not on this phone yet. It is 21 MB, fetched once, and then works without a connection.", fontSize = 13.sp)
                    HlButton(if (r.busy) "Fetching…" else "Get the dictionary", enabled = !r.busy) { r.run { Dictionary.fetch(ctx, id); have = true } }
                } else found?.let { (_, rows) ->
                    if (rows.isEmpty()) Text("Not in the dictionary (it knows English words).", fontSize = 13.sp)
                    rows.forEach { m ->
                        Column {
                            Text(listOf(m.kind, m.of.takeIf { it.isNotBlank() }?.let { "of \"$it\"" }).filterNotNull().joinToString(" · "), fontSize = 11.sp, color = p.acc)
                            Text(m.text, fontSize = 14.sp)
                            if (m.example.isNotBlank()) Text("\"${m.example}\"", fontSize = 13.sp, fontStyle = FontStyle.Italic, color = p.mute)
                            if (m.same.isNotBlank()) Text("Same as: ${m.same}", fontSize = 12.sp, color = p.mute)
                        }
                    }
                } ?: Text("…")
                said?.let { Text(it, fontSize = 12.sp, color = p.good) }
                r.error?.let { ErrorFix(it) }
            }
        },
        confirmButton = {
            if (word != null) TextButton(onClick = { word = null; found = null }) { Text("Other word") }
            else TextButton(onClick = {
                r.run { Repo.callAny(id, "POST", "/v1/quotes", JSONObject().put("text", text).put("book", book).put("iid", iid).put("block", block)); said = "Kept in Read › More › Quotes" }
            }, enabled = !r.busy && said == null) { Text("Keep as a quote") }
        },
        dismissButton = {
            Row2 {
                if (word == null) TextButton(onClick = { clip.setText(AnnotatedString(text)); said = "Copied" }) { Text("Copy") }
                TextButton(onClick = onClose) { Text("Close") }
            }
        })
}

@Composable
private fun Row2(content: @Composable () -> Unit) = androidx.compose.foundation.layout.Row(verticalAlignment = Alignment.CenterVertically) { content() }

/** Timed lyrics (an .lrc beside the song, else LRCLIB through the server): the line being sung is bright and kept in view. */
@Composable
fun LyricsView(id: String, songId: String, title: String, artist: String, positionMs: Long, durationMs: Long, modifier: Modifier = Modifier) {
    var got by remember(songId) { mutableStateOf<JSONObject?>(null) }
    var failed by remember(songId) { mutableStateOf(false) }
    LaunchedEffect(songId) {
        runCatching {
            Repo.callAny(id, "GET", "/v1/lyrics/${android.net.Uri.encode(songId)}?title=${android.net.Uri.encode(title)}&artist=${android.net.Uri.encode(artist)}&s=${durationMs / 1000}") as? JSONObject
        }.onSuccess { got = it ?: JSONObject() }.onFailure { failed = true }
    }
    val lines = remember(got) { got?.optJSONArray("lines").objects().map { it.optLong("t") to it.optString("x") } }
    val starts = remember(lines) { lines.map { it.first } }
    val now = lyricLine(starts, positionMs)
    val list = rememberLazyListState()
    LaunchedEffect(now) { if (now >= 0) runCatching { list.animateScrollToItem((now - 2).coerceAtLeast(0)) } }
    Box(modifier, contentAlignment = Alignment.Center) {
        when {
            failed -> Text("The lyrics could not be fetched.", color = Color.White.copy(alpha = .7f))
            got == null -> Text("…", color = Color.White)
            lines.isNotEmpty() -> LazyColumn(Modifier.fillMaxWidth(), state = list, verticalArrangement = Arrangement.spacedBy(10.dp)) {
                itemsIndexed(lines) { i, (_, x) ->
                    Text(x.ifBlank { "♪" }, Modifier.fillMaxWidth(), fontSize = if (i == now) 22.sp else 18.sp, lineHeight = 26.sp, textAlign = TextAlign.Center,
                        fontWeight = if (i == now) FontWeight.Bold else FontWeight.Normal, color = Color.White.copy(alpha = if (i == now) 1f else .55f))
                }
            }
            got!!.optString("plain").isNotBlank() -> Text(got!!.optString("plain"), Modifier.fillMaxWidth().verticalScroll(rememberScrollState()),
                color = Color.White, fontSize = 17.sp, lineHeight = 24.sp, textAlign = TextAlign.Center)
            else -> Text("No lyrics found for this song.", color = Color.White.copy(alpha = .7f), style = MaterialTheme.typography.bodyMedium)
        }
    }
}

/** The line sung at [pos] (ms): the last one that has started, -1 before the first. */
internal fun lyricLine(starts: List<Long>, pos: Long): Int {
    var at = -1
    for ((i, t) in starts.withIndex()) if (t <= pos) at = i else break
    return at
}
