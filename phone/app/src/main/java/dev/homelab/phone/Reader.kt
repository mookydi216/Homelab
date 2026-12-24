package dev.homelab.phone

import androidx.compose.ui.draw.drawWithContent
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import android.content.Context
import android.graphics.Bitmap
import androidx.compose.foundation.Image
import androidx.compose.foundation.clickable
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.ui.draw.clip
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyListState
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.derivedStateOf
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.ColorFilter
import androidx.compose.ui.graphics.ColorMatrix
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.Hyphens
import androidx.compose.ui.text.style.LineBreak
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import androidx.compose.foundation.gestures.animateScrollBy
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.ui.input.pointer.pointerInput
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.io.File

/** Downloads a library book once (in pieces) and keeps it in the app's cache. */
object BookCache {
    private fun file(ctx: Context, server: String, iid: String, size: Long, convert: Boolean) =
        File(ctx.cacheDir, "books").apply { mkdirs() }.resolve("${server.take(8)}-$iid-$size${if (convert) "-conv" else ""}.bin")

    /** `convert` = ask the server for an epub made from this book (for a Kindle file we cannot read ourselves).
     *  2.66: an opened book goes into the recently-opened offline cache (BookAutoCache) - downloaded now, on any network,
     *  because you opened it; the least recently opened cached book is removed to make room. */
    suspend fun fetch(ctx: Context, server: String, item: LibItem, kind: String = "books", convert: Boolean = false, progress: (Float) -> Unit): File = withContext(Dispatchers.IO) {
        val iid = item.id
        val size = item.size
        val now = System.currentTimeMillis()
        if (!convert) BookAutoCache.opened(ctx, server, iid, now)
        if (!convert && OfflineBooks.has(ctx, server, iid)) {
            if (!OfflineBooks.isLocal(iid)) BookAutoCache.schedule(ctx, server, iid)   // the next in its series, on unmetered Wi-Fi
            return@withContext OfflineBooks.file(ctx, server, iid)
        }
        // 2026-11-23: another Homelab app (Books mini app / the full app) already keeps it - read it from there, no download
        if (!convert && !OfflineBooks.isLocal(iid)) OfflineShare.bookFile(ctx, server, iid)?.let { return@withContext it }
        val f = file(ctx, server, iid, size, convert)
        if (!convert && !OfflineBooks.isLocal(iid) && BookAutoCache.limit(ctx) > 0) {
            OfflineBooks.download(ctx, server, item, auto = true, opened = now, from = f.takeIf { it.exists() && it.length() > 0 }, kind = kind, progress = progress)
            BookAutoCache.trim(ctx, setOf("${server.take(8)}|$iid"))
            BookAutoCache.schedule(ctx, server, iid)
            return@withContext OfflineBooks.file(ctx, server, iid)
        }
        if (f.exists() && f.length() > 0) return@withContext f
        val part = File(f.path + ".part")
        part.outputStream().use { out ->
            var off = 0L
            while (true) {
                val chunk = Repo.libraryRead(server, kind, iid, off, LibrarySource.PIECE, convert)
                out.write(chunk)
                off += chunk.size
                if (size > 0) progress((off.toFloat() / size).coerceAtMost(1f))
                if (chunk.size < LibrarySource.PIECE) break
            }
        }
        part.renameTo(f)
        f
    }
}

private val flushScope = kotlinx.coroutines.CoroutineScope(kotlinx.coroutines.SupervisorJob() + kotlinx.coroutines.Dispatchers.IO)

/** Reading position, bookmarks and look, kept on the server (the same data the web reader uses). */
class BookState(private val server: String) {
    var root = JSONObject().put("pos", JSONObject()).put("marks", JSONObject()).put("prefs", JSONObject())
    /** Epoch ms of the last *successful* server read or write, for the reader's "Progress synced" line. */
    var lastSync: Long = 0L
        private set
    // a copy is kept on the phone: it is what the reader uses with no connection, and the server gets it back on the next save
    private val local get() = Repo.app.getSharedPreferences("books_state", Context.MODE_PRIVATE)

    /** An open reader and the read-aloud service each hold their own BookState for the same book. Whoever saves takes the
     *  other's newer places along, so a copy loaded earlier never winds a book back. */
    private fun takeNewerPlaces() {
        val pos = root.getJSONObject("pos")
        newest.forEach { (key, place) ->
            val id = key.removePrefix("$server|")
            if (id == key) return@forEach
            val had = pos.optJSONObject(id)
            if (if (had == null) prefs.optJSONObject("read")?.opt(id) != false else place.optLong("at") > had.optLong("at")) pos.put(id, place)
        }
    }

    private fun place(id: String, o: JSONObject) {
        root.getJSONObject("pos").put(id, o)
        newest["$server|$id"] = o
    }

    private companion object { val newest = java.util.concurrent.ConcurrentHashMap<String, JSONObject>() }

    /** The phone's own copy only - instant, no network (3.23: the manga reader opens with this, then refreshes). */
    fun loadLocal() {
        val j = runCatching { JSONObject(local.getString(server.take(8), "")!!) }.getOrNull() ?: return
        root = JSONObject().put("pos", j.optJSONObject("pos") ?: JSONObject()).put("marks", j.optJSONObject("marks") ?: JSONObject()).put("prefs", j.optJSONObject("prefs") ?: JSONObject())
    }
    suspend fun load() {
        val remote = runCatching { Repo.booksState(server) }.getOrNull()
        val cachedPrefs = runCatching {
            JSONObject(local.getString(server.take(8), "") ?: "{}").optJSONObject("prefs")
        }.getOrNull()
        val mine = runCatching { JSONObject(local.getString(server.take(8), "")!!) }.getOrNull()
        val j = remote ?: mine ?: return
        // 2026-11-30 (owner): an older device's books state can omit continue_manga. Keep this phone's choice.
        val prefs = ContinuePrefs.preserved(j.optJSONObject("prefs"), cachedPrefs)
        // 2026-12-07 (owner: "when I get back, update the server with everything I read"): the server's copy used to
        // replace this phone's, so pages read and chapters marked while offline were lost. Both are merged now, the newer
        // entry (its `at`) winning per book / chapter, and what only this phone knew is sent back.
        val pos = mergeNewer(j.optJSONObject("pos"), if (remote != null) mine?.optJSONObject("pos") else null)
        val marks = mergeNewer(j.optJSONObject("marks"), if (remote != null) mine?.optJSONObject("marks") else null)
        // chapters marked read on this phone while offline (prefs.read, no timestamp): a "read" here stays read
        var readWon = false
        if (remote != null) mine?.optJSONObject("prefs")?.optJSONObject("read")?.let { myRead ->
            val read = prefs.optJSONObject("read") ?: JSONObject().also { prefs.put("read", it) }
            myRead.keys().forEach { k -> if (myRead.optBoolean(k) && !read.optBoolean(k)) { read.put(k, true); readWon = true } }
        }
        root = JSONObject().put("pos", pos.first).put("marks", marks.first).put("prefs", prefs)
        local.edit().putString(server.take(8), root.toString()).apply()
        if (remote != null) lastSync = System.currentTimeMillis()
        if (remote != null && (pos.second || marks.second || readWon)) runCatching { Repo.booksSave(server, root) }
    }

    /** remote + local, per key the entry with the larger `at` (a plain value counts as at = 0). -> (merged, local won any). */
    private fun mergeNewer(remote: JSONObject?, mine: JSONObject?): Pair<JSONObject, Boolean> {
        val out = JSONObject((remote ?: JSONObject()).toString())
        var changed = false
        mine?.keys()?.forEach { k ->
            val l = mine.opt(k)
            val r = out.opt(k)
            val la = (l as? JSONObject)?.optLong("at") ?: 0L
            val ra = (r as? JSONObject)?.optLong("at") ?: 0L
            if (r == null || la > ra) { out.put(k, l); changed = true }
        }
        return out to changed
    }
    suspend fun save() {
        takeNewerPlaces()
        local.edit().putString(server.take(8), root.toString()).apply()
        val reply = runCatching { Repo.booksSave(server, root) }.getOrNull()
        if (reply != null) lastSync = System.currentTimeMillis()
    }
    /** The phone copy only (instant). Review MEDIA-03: page turns write this at once and the server later. */
    fun saveLocal() { takeNewerPlaces(); local.edit().putString(server.take(8), root.toString()).apply() }
    /** Send the latest state to the server from a scope that outlives the screen (reader closed / Back). */
    fun flushInBackground() { flushScope.launch { runCatching { save() } } }
    /** The last place the owner was, per book, as a small marker inside `prefs` (no new top-level
     *  keys - the server owns the /v1/books/state schema). Carries `at` like `pos`/marks do, so a
     *  newer marker wins when another device syncs its copy. Called after every mark change. */
    fun setLast(id: String, i: Int, f: Float) {
        root.getJSONObject("prefs").put("last", JSONObject().put(id,
            JSONObject().put("i", i).put("f", f.toDouble()).put("at", System.currentTimeMillis())))
    }
    val prefs get() = root.getJSONObject("prefs")
    fun pos(id: String): JSONObject? = root.getJSONObject("pos").optJSONObject(id)
    fun setPos(id: String, i: Int, f: Float) {
        place(id, JSONObject().put("i", i).put("f", f.toDouble()).put("at", System.currentTimeMillis()))
        ReadingPace.update("$server|$id", f)   // 2026-12-07 (picks 21, 32): learn the reading pace on the phone
    }
    /** Manga "mark all up to here read": a separate flag in prefs so we don't fake a last-page position.
     *  Stored with the same books state the phone and watch already sync. */
    fun readMarks(): JSONObject = prefs.optJSONObject("read") ?: JSONObject().also { prefs.put("read", it) }
    /** Undo "read": no read mark and no saved place (2026-11-23, manga chapter menu). */
    // 2026-11-30: `false` (not a removed key) so the server's read-mark merge knows this is an explicit "unread"
    fun setUnread(id: String) { readMarks().put(id, false); root.getJSONObject("pos").remove(id); newest.remove("$server|$id") }
    /** Read to the end, or marked read. A chapter that was only opened, or left halfway, is still unread (owner, 2026-12-24). */
    fun isRead(id: String): Boolean = RandomPick.finished(pos(id)?.optDouble("f", 0.0), readMarks().optBoolean(id))
    fun isStarted(id: String): Boolean = pos(id) != null || readMarks().optBoolean(id)
    fun setRead(id: String) { if (id.isNotBlank()) readMarks().put(id, true) }
    /** Same shape as [setPos] (`i = -1` marks "not a block index"), plus the exact millisecond
     * position - an audiobook (owner request, 2026-11-10: "add the offline book reading as audio
     * file i can resume") needs finer resume precision than the shared `f` fraction alone gives. */
    fun setAudioPos(id: String, ms: Long, f: Float) {
        place(id, JSONObject().put("i", -1).put("f", f.toDouble()).put("at", System.currentTimeMillis()).put("ms", ms))
    }
    /** The player saves its exact ms to the phone copy at once, not only through the server PUT. If the
     *  server is slow or offline, reopening the book still resumes from here (owner report 2026-11-27). */
    fun saveAudioLocal(id: String, ms: Long, f: Float) {
        setAudioPos(id, ms, f)
        saveLocal()
    }
    fun marks(id: String): JSONArray = root.getJSONObject("marks").optJSONArray(id) ?: JSONArray().also { root.getJSONObject("marks").put(id, it) }
}

private val INVERT = ColorFilter.colorMatrix(ColorMatrix(floatArrayOf(
    -1f, 0f, 0f, 0f, 255f, 0f, -1f, 0f, 0f, 255f, 0f, 0f, -1f, 0f, 255f, 0f, 0f, 0f, 1f, 0f)))

/** Clock time for the sleep timer and the last successful progress sync. */
private fun clockTime(ms: Long): String =
    java.text.SimpleDateFormat("HH:mm", java.util.Locale.getDefault()).format(java.util.Date(ms))

/** Chapter-list time from a cue's start (exact) or a word-count estimate (labelled "approx."). */
private fun mmss(ms: Long): String {
    val s = (ms / 1_000L).coerceAtLeast(0L)
    return "%02d:%02d".format(s / 60L, s % 60L)
}

/** How many words come before each block (and, last, in the whole book). Pictures have none. */
internal fun wordsBefore(blocks: List<Block>): IntArray {
    val out = IntArray(blocks.size + 1)
    blocks.forEachIndexed { i, b ->
        var words = 0
        if (b.kind != 2) {
            var inWord = false
            for (c in b.text) {
                val space = c == ' ' || c in '\t'..'\r'
                if (!space && !inWord) words++
                inWord = !space
            }
        }
        out[i + 1] = out[i] + words
    }
    return out
}

/** Open the page the owner was last at. A listen-only place has `i = -1` and an exact `ms`/fraction,
 *  so the reader follows the audiobook's page instead of starting at the top. */
internal fun readerStartPage(pos: JSONObject?, count: Int): Int {
    val i = pos?.optInt("i", -1) ?: -1
    if (i >= 0) return i.coerceAtMost((count - 1).coerceAtLeast(0))
    val f = (pos?.optDouble("f", 0.0) ?: 0.0).toFloat().coerceIn(0f, 1f)
    return (f * (count - 1).coerceAtLeast(0)).toInt()
}

/**
 * The native book reader: epub, fb2 and txt as running text; pdf and comic archives (cbz, zip, and rar / cbr / djvu
 * after the server converts them) as pages. Dark mode, text size, contents, bookmarks, search and the place you stopped.
 * mobi / azw / azw3 are read natively too (plain compression); copy-protected or very old ones open in the web reader.
 */
@Composable
fun ReaderScreen(id: String, iid: String, nav: NavHostController, kind: String = "books", openDialog: String = "") {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    // 2026-11-29: the book watcher's look and identity survive an immersive trip back from another screen.
    val cacheKey = "$id:$iid:$kind"
    var item by rememberNavCached<LibItem?>("book-item:$cacheKey", null)
    var bookLoaded by rememberNavCached("book-loaded:$cacheKey", false)
    var progress by remember { mutableFloatStateOf(0f) }
    var doc by remember { mutableStateOf<BookDoc?>(null) }
    var error by remember { mutableStateOf<String?>(null) }
    val state = remember(id) { BookState(id) }
    var dark by rememberNavCached("book-dark:$cacheKey", "auto")
    // 2.80 "Listen with" (owner: choose between automatic reading and the generated audiobook file, in the book settings)
    var listenMode by rememberNavCached("book-listen:$cacheKey", "tts")      // tts | audio | ask
    var listenVar by rememberNavCached("book-listenvar:$cacheKey", "")          // which audiobook: "" = same-name file, "AI narration", ...
    var fontSp by rememberNavCached("book-font:$cacheKey", 18)
    var fam by rememberNavCached("book-fam:$cacheKey", 0)         // 0 serif (book look), 1 sans
    var lh by rememberNavCached("book-lh:$cacheKey", 14)         // line height in tenths of the text size (14 = tight book-style leading)
    var gap by rememberNavCached("book-gap:$cacheKey", 0)         // space between paragraphs, dp (0 = like a printed book: indent only)
    var just by rememberNavCached("book-just:$cacheKey", 1)        // 0 left-aligned (even word gaps), 1 justified
    var ind by rememberNavCached("book-ind:$cacheKey", 0)         // 1 = first-line indent when there is no gap; 0 = flush paragraphs (each just starts a new line)
    var mar by rememberNavCached("book-mar:$cacheKey", 32)        // side margin, dp
    var theme by rememberNavCached("book-theme:$cacheKey", "paper")    // paper | sepia | custom
    var bgR by rememberNavCached("book-bgr:$cacheKey", 250)        // custom background colour, 0-255 each (text colour is picked for contrast)
    var bgG by rememberNavCached("book-bgg:$cacheKey", 247)
    var bgB by rememberNavCached("book-bgb:$cacheKey", 240)
    var ui by remember { mutableStateOf(true) }
    var wordAt by remember { mutableStateOf<Int?>(null) }
    var dialog by remember(openDialog) { mutableStateOf(openDialog) }
    var viaServer by remember { mutableStateOf(false) }
    var reloadKey by remember { mutableIntStateOf(0) }   // a blank/empty file can be retried without leaving the screen
    val list = rememberLazyListState()
    val sysDark = androidx.compose.foundation.isSystemInDarkTheme()
    val night = dark == "on" || (dark == "auto" && sysDark)

    // Listen-to-this-book (owner request, 2026-11-09): android.speech.tts.TextToSpeech reads the
    // book aloud, in the same place manual reading left off, and keeps that place as it goes (see
    // BookTts.kt's own doc comment for why no separate save path is needed for this).
    val bookTts = remember { BookTts(ctx) }  // only for voice previews ("Test" buttons) - actual reading runs in ReadAloudService so it survives this screen closing
    var ttsReady by remember { mutableStateOf(false) }
    LaunchedEffect(Unit) { ttsReady = bookTts.init() }
    DisposableEffect(Unit) { onDispose { bookTts.shutdown() } }
    // Reflects ReadAloudService's state - it may already be reading this book from before this
    // screen reopened, or keep reading after this screen closes (owner request, 2026-11-09:
    // "make the book reading work on background").
    val serviceListening by ReadAloud.listening.collectAsState()
    val servicePaused by ReadAloud.paused.collectAsState()
    val serviceBookKey by ReadAloud.bookKey.collectAsState()
    val serviceBlock by ReadAloud.currentBlock.collectAsState()
    val serviceIsAudio by ReadAloud.isAudioFile.collectAsState()
    val sleepAt by ReadAloud.sleepAt.collectAsState()
    val sleepChapter by ReadAloud.sleepAtChapterEnd.collectAsState()
    val resumeFocus by ReadAloud.resumeAfterFocus.collectAsState()
    val speedNow by ReadAloud.speed.collectAsState()
    var syncAt by remember { mutableStateOf(0L) }
    var syncMsg by remember { mutableStateOf("") }
    val thisBookPlaying = serviceListening && serviceBookKey == "$id|$iid"
    // Planning the AI reading plan against a long book can take a real, visible moment (matching
    // every flagged paragraph) before the service actually starts, so the icon needs its own instant
    // feedback the moment the button is tapped - waiting on the service's own state alone (as a
    // previous version of this did) made the button look broken rather than just working (owner
    // report, 2026-11-10: "i press the read button but nothing happens and the button dont change
    // the icon").
    var preparing by remember { mutableStateOf(false) }
    val listening = (thisBookPlaying && !servicePaused) || preparing
    var listenError by remember { mutableStateOf("") }
    LaunchedEffect(thisBookPlaying) { if (thisBookPlaying) preparing = false }
    // Safety net: if the service never actually starts (e.g. its own TextToSpeech engine fails to
    // init), "preparing" must not get stuck forever with no way back to a normal, tappable icon.
    LaunchedEffect(preparing) {
        if (preparing) {
            delay(20_000)
            if (preparing && !thisBookPlaying) { preparing = false; listenError = "Couldn't start reading - try again." }
        }
    }
    var voicePrefs by remember { mutableStateOf(VoicePrefs()) }
    var aiPlan by remember { mutableStateOf<JSONObject?>(null) }   // the server's cached plan, once fetched
    var aiPlanStatus by remember { mutableStateOf("") }            // "", "none", "queued", "running", "done", "error"
    var aiPlanError by remember { mutableStateOf("") }             // the server's own reason, e.g. "Ollama doesn't have the model" - shown instead of a generic message

    LaunchedEffect(id, iid, viaServer, reloadKey) {
        runCatching {
            error = null
            state.load()
            syncAt = state.lastSync
            dark = state.prefs.optString("ndark", "auto"); fontSp = state.prefs.optInt("nfont", 18)
            listenMode = state.prefs.optString("nlisten", "tts"); listenVar = state.prefs.optString("nlistenvar", "")
            fam = state.prefs.optInt("nfam", 0); lh = state.prefs.optInt("nlh", 14); gap = state.prefs.optInt("ngap", 0); just = state.prefs.optInt("njust", 1); ind = state.prefs.optInt("nindent", 0); mar = state.prefs.optInt("nmar", 32); theme = state.prefs.optString("ntheme", "paper")
            bgR = state.prefs.optInt("nbgr", 250); bgG = state.prefs.optInt("nbgg", 247); bgB = state.prefs.optInt("nbgb", 240)
            voicePrefs = VoicePrefs.from(state.prefs)
            val offline = OfflineBooks.find(ctx, id, iid)
            // 2.88: a book kept on the phone before its audiobook was added has no audio info in its saved copy -
            // ask the server for the current one (else "Audiobook file" silently fell back to the automatic voice)
            val list = if (offline == null || !offline.hasAudio) runCatching { Repo.libraryListOrNull(id, kind) }.getOrNull() else null
            val fresh = list?.map(LibItem::of)?.firstOrNull { b -> b.id == iid }
            val it = when {
                offline != null && fresh != null -> offline.copy(audioSize = fresh.audioSize, audioVariants = fresh.audioVariants)
                // Review MEDIA-12: a server that did not answer is not "gone from the library".
                else -> offline ?: fresh ?: error(if (list == null) "the server did not answer - check the connection and try again"
                    else "not in the library any more")
            }
            item = it
            val file = BookCache.fetch(ctx, id, it, kind, viaServer) { p -> progress = p }
            if (file.length() == 0L) throw java.io.IOException("The downloaded file was empty — tap Try again.")
            val d = withContext(Dispatchers.IO) { BookParsers.open(file, it.ext, it.title) }
            if (d == null) { error = if (it.ext in setOf("mobi", "azw3", "azw", "prc") && !viaServer) "mobi" else "This format cannot be read here (${it.ext})."; return@runCatching }
            doc = d
        }.onFailure { error = it.message ?: "Could not open the book" }
    }
    DisposableEffect(Unit) {
        onDispose {
            // Epubs hold a ZipFile open for their images; close it when leaving the reader (owner report 2026-11-22).
            when (val d = doc) {
                is PageDoc -> d.close()
                is TextDoc -> d.close()
                else -> Unit
            }
        }
    }
    LaunchedEffect(doc) {
        if (doc !is TextDoc) return@LaunchedEffect
        val st = runCatching { Repo.readingPlan(id, iid) }.getOrNull()
        aiPlanStatus = st?.optString("status", "none") ?: "none"
        aiPlanError = st?.optString("error", "") ?: ""
        aiPlan = st?.optJSONObject("plan")
    }
    // stops only the preview instance ("Test" buttons) - the actual reading, if any, is owned by
    // ReadAloudService and keeps going after this screen is gone, on purpose.
    DisposableEffect(Unit) { onDispose { bookTts.stop() } }
    val count = when (val d = doc) { is TextDoc -> d.blocks.size; is PageDoc -> d.count; else -> 0 }
    LaunchedEffect(doc) {
        val to = readerStartPage(state.pos(iid), count)
        if (doc != null && to in 1 until count) list.scrollToItem(to)
    }
    // follow along while this book is the one ReadAloudService is reading (whether playback was
    // started from this screen, or was already running when the screen reopened)
    LaunchedEffect(thisBookPlaying, serviceBlock) {
        if (thisBookPlaying && serviceBlock >= 0) runCatching { list.animateScrollToItem(serviceBlock) }
    }
    // Asked when it matters, not remembered: listening can start and stop while this book stays open.
    fun audioHere() = ReadAloud.listening.value && ReadAloud.isAudioFile.value && ReadAloud.bookKey.value == "$id|$iid"
    val placed = remember(doc) { intArrayOf(-1) }   // the paragraph or page kept last; -1 until the saved place is on screen
    /** Keeps the place when it moved. Standing still is not news: a fresh time would beat the place another device saved. */
    fun keepPlace() {
        val i = list.firstVisibleItemIndex
        if (i == placed[0]) return
        placed[0] = i
        val f = if (count > 1) i / (count - 1f) else 0f
        // an audiobook keeps its own exact ms position (saved by ReadAloud) - a text position here would wipe it
        if (!audioHere()) state.setPos(iid, i, f)
        state.setLast(iid, i, f)
    }
    // save the place the moment the app goes to the background (it can be killed there), not only every few seconds
    val owner = androidx.compose.ui.platform.LocalLifecycleOwner.current
    DisposableEffect(owner, doc) {
        val ob = androidx.lifecycle.LifecycleEventObserver { _, e ->
            if (e == androidx.lifecycle.Lifecycle.Event.ON_STOP && doc != null && placed[0] >= 0) {
                keepPlace()
                scope.launch { state.save() }
            }
        }
        owner.lifecycle.addObserver(ob); onDispose { owner.lifecycle.removeObserver(ob) }
    }
    // remember the place: every few seconds while reading, and once a minute while nothing moves (it was the whole state every 2 s)
    LaunchedEffect(doc) {
        var savedAt = 0L
        while (doc != null) {
            delay(2_000)
            val before = placed[0]
            keepPlace()
            val now = android.os.SystemClock.elapsedRealtime()
            if (placed[0] == before && now - savedAt < 60_000) continue
            savedAt = now
            state.save()
            syncAt = state.lastSync
        }
    }
    DisposableEffect(doc) {
        val open = doc   // not `doc` below: by then it is the next value, and opening a book would save "page 1" over the place
        onDispose { if (open != null && placed[0] >= 0) { keepPlace(); state.saveLocal(); state.flushInBackground() } }
    }

    // A custom background overrides the day/night choice entirely - the reader picks light or dark text for it automatically,
    // the same way a printed book's paper colour decides its ink colour, rather than asking for two colours to match by hand.
    val customBg = if (theme == "custom") Color(bgR / 255f, bgG / 255f, bgB / 255f) else null
    val luminance = if (customBg != null) 0.299f * bgR / 255f + 0.587f * bgG / 255f + 0.114f * bgB / 255f else 0f
    val bg = customBg ?: (if (night) (if (ThemeState.palette.dark) ThemeState.palette.bg else Color(0xFF16181B)) else if (theme == "sepia") Color(0xFFF3E9D2) else Color(0xFFFAF7F0))
    val fg = if (customBg != null) (if (luminance > 0.5f) Color(0xFF1C1B1A) else Color(0xFFD8D4CC))
        else if (night) Color(0xFFD8D4CC) else if (theme == "sepia") Color(0xFF3A2E1C) else Color(0xFF1C1B1A)

    /** Chapter start block indexes, passed to the service so "sleep at end of chapter" can notice
     *  the playing block crossing into the next chapter (TTS and generated audiobook cues both have
     *  block indexes). */
    fun chapterStarts(): List<Int> = (doc as? TextDoc)?.chapters?.map { it.second }?.sorted().orEmpty()

    // One explicit sync action: pull the server copy (newest `pos` wins there, by `at`), then push
    // this screen's copy back, and say when it last worked. Same /v1/books/state transport as the
    // automatic 2s/4s saves - no new sync path invented here.
    val syncNow: () -> Unit = {
        scope.launch {
            runCatching { state.load() }
            state.save()
            syncAt = state.lastSync
            syncMsg = if (state.lastSync > 0) "Progress synced at ${clockTime(state.lastSync)}"
                      else "Sync failed - saved on this phone only"
        }
    }

    // Plans the blocks here (needs `doc`/`aiPlan`, already loaded in this screen) and hands them to
    // ReadAloudService, which does the actual speaking - so it keeps going after this screen closes.
    // `restart = true` is the "skip ahead" path (owner request, 2026-11-10: "i alsow want to be
    // able to skip haed on the book and the reading just starts on my book position") - bypasses
    // the thisBookPlaying guard specifically so a paused session can be replaced with a fresh one
    // from wherever the owner has since scrolled to, instead of plain resume always continuing from
    // the old spot. ReadAloudService.beginPlayback() already cancels any previous job as its first
    // step, so handing it a new PlaybackRequest is enough - no explicit stop needed first.
    fun startListening(restart: Boolean = false) {
        // Guards against the exact thing that just happened to the owner on the un-fixed build
        // (2026-11-10): tapping a slow-to-respond button again (and again) queued up several of
        // these, and one that was still mid-flight finished and started playback well after the
        // owner had given up and moved on - "it out of nowhere started voice reading." The icon/
        // perf fixes above make a single tap fast now, but this stops a repeat tap from ever
        // queuing a second one regardless.
        if (preparing || (thisBookPlaying && !restart)) return
        val td = doc as? TextDoc ?: run { listenError = "This isn't a format that can be read aloud."; return }
        val fromBlock = list.firstVisibleItemIndex.coerceAtLeast(0)
        preparing = true
        listenError = ""
        scope.launch {
            try {
                val blocks = withContext(Dispatchers.Default) { ReadingPlanner.planWithAi(td, aiPlan, fromBlock, voicePrefs.characters) }
                ReadAloud.start(ctx, id, iid, (doc?.title ?: item?.title ?: "Book"), blocks, voicePrefs, count, chapterStarts())
            } catch (e: Exception) {
                preparing = false
                listenError = "Couldn't start reading: ${e.message ?: e::class.simpleName}"
            }
        }
    }

    Box(Modifier.fillMaxSize().background(bg)) {
        val d = doc
        val empty = when (d) {
            is TextDoc -> d.blocks.isEmpty()
            is PageDoc -> d.count <= 0
            else -> false
        }
        when {
            error == "mobi" -> Column(Modifier.align(Alignment.Center).padding(24.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                Text("This Kindle file is copy-protected or uses old compression. The server can convert it to EPUB for this reader.", color = fg)
                OutlinedButton(onClick = { viaServer = true }) { Text("Convert it on the server") }
            }
            error != null -> Text(error!!, color = fg, modifier = Modifier.align(Alignment.Center).padding(24.dp))
            d == null -> Column(Modifier.align(Alignment.Center).padding(24.dp)) {
                Text(item?.title ?: "Opening…", color = fg)
                LinearProgressIndicator(progress = { progress }, modifier = Modifier.fillMaxWidth().padding(top = 12.dp))
            }
            empty -> Column(Modifier.align(Alignment.Center).padding(24.dp), verticalArrangement = Arrangement.spacedBy(12.dp),
                horizontalAlignment = Alignment.CenterHorizontally) {
                Text("“${item?.title ?: "This book"}” opened, but it has no readable text or pages.", color = fg, textAlign = TextAlign.Center)
                Lbl((item?.ext ?: "").uppercase() + " · " + android.text.format.Formatter.formatFileSize(ctx, item?.size ?: 0), color = ThemeState.palette.mute)
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    OutlinedButton(onClick = { doc = null; error = null; progress = 0f; reloadKey++ }) { Text("Try again") }
                    if (item?.ext in setOf("mobi", "azw3", "azw", "prc", "djvu", "rar", "docx") && !viaServer)
                        OutlinedButton(onClick = { doc = null; error = null; viaServer = true; reloadKey++ }) { Text("Convert on server") }
                }
            }
            d is TextDoc -> {
                // 3.91 (owner's picks 1 + 2): hold a paragraph to see what its words mean, or to keep it as a quote
                TextReader(d, list, ReadLook(fontSp, fam, lh, gap, mar, just == 1, ind == 1), fg, onHold = { wordAt = it }) { ui = !ui }
                wordAt?.let { i -> d.blocks.getOrNull(i)?.takeIf { it.kind == 0 }?.let { b -> WordSheet(id, b.text, item?.title.orEmpty(), iid, i) { wordAt = null } } }
            }
            d is PageDoc -> PageReader(d, list, night) { ui = !ui }
        }
        // 2.93 redesign A: round buttons on top, a player card at the bottom (was a row of text symbols over the text)
        val listenNow: () -> Unit = {
                    when {
                        listening -> ReadAloud.togglePause(ctx) // actively speaking -> pause
                        thisBookPlaying -> { // paused - resume in place, unless the owner has since scrolled elsewhere to skip ahead/back
                            // an audiobook file has no per-block position to compare against (its
                            // own playback position, not the text scroll, is what resumes it), so
                            // the skip-ahead drift check only applies to live TTS.
                            // 2.88: the automatic voice is paused but "Audiobook file" is chosen now - switch to the file
                            if (!serviceIsAudio && listenMode == "audio" && item?.hasAudio == true) {
                                val vs = item?.audioVariants.orEmpty(); val ch = vs.firstOrNull { v -> v.first == listenVar } ?: vs.firstOrNull()
                                ReadAloud.stop(ctx); ReadAloud.startAudio(ctx, id, iid, item!!.title, ch?.third ?: item!!.audioSize, ch?.first ?: "", chapterStarts())
                            }
                            else if (!serviceIsAudio && kotlin.math.abs(list.firstVisibleItemIndex - serviceBlock) > 2) startListening(restart = true)
                            else ReadAloud.togglePause(ctx)
                        }
                        else -> {
                            val it2 = item
                            val variants = it2?.audioVariants.orEmpty()
                            val chosen = variants.firstOrNull { v -> v.first == listenVar } ?: variants.firstOrNull()
                            when {
                                listenMode == "ask" && it2?.hasAudio == true -> dialog = "listen"
                                listenMode == "audio" && it2?.hasAudio == true ->
                                    ReadAloud.startAudio(ctx, id, iid, it2.title, chosen?.third ?: it2.audioSize, chosen?.first ?: "", chapterStarts())
                                it2?.hasAudio == true -> ReadAloud.startAudio(ctx, id, iid, it2.title, chosen?.third ?: it2.audioSize, chosen?.first ?: "", chapterStarts())
                                else -> startListening()
                            }
                        }
                    }
                }
        val canListen = d is TextDoc && (ttsReady || item?.hasAudio == true)
        @Composable fun RoundBtn(label: String, desc: String, onClick: () -> Unit) =
            Box(Modifier.size(44.dp).clip(RoundedCornerShape(22.dp)).background(fg.copy(alpha = .08f)).clickable(onClick = onClick)
                .semantics { contentDescription = desc }, contentAlignment = Alignment.Center) { Text(label, color = fg, fontSize = 17.sp) }
        if (ui) Row(Modifier.fillMaxWidth().background(bg.copy(alpha = .96f)).statusBarsPadding().padding(horizontal = 12.dp, vertical = 8.dp).align(Alignment.TopCenter),
            verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            RoundBtn("‹", "Back") { nav.popBackStack() }
            Text(doc?.title ?: item?.title ?: "", color = fg, maxLines = 1, overflow = androidx.compose.ui.text.style.TextOverflow.Ellipsis,
                modifier = Modifier.weight(1f), fontWeight = FontWeight.SemiBold, fontSize = 16.sp)
            if (d != null) {
                if (d is TextDoc && d.chapters.isNotEmpty()) RoundBtn("☰", "Contents") { dialog = "toc" }
                RoundBtn("Aa", "Look") { dialog = "look" }
                // Sync progress across phone/watch/TV with one tap, plus the last time it worked.
                RoundBtn("↻", "Sync progress now") { syncNow() }
                if (syncAt > 0) Text("Synced ${clockTime(syncAt)}", color = fg.copy(alpha = .6f), fontSize = 11.sp,
                    modifier = Modifier.semantics { contentDescription = "Progress synced at ${clockTime(syncAt)}" })
                var more by remember { mutableStateOf(false) }
                Box {
                    RoundBtn("⋯", "More") { more = true }
                    androidx.compose.material3.DropdownMenu(more, { more = false }) {
                        androidx.compose.material3.DropdownMenuItem(text = { Text("Bookmarks") }, onClick = { more = false; dialog = "marks" })
                        if (d is TextDoc) androidx.compose.material3.DropdownMenuItem(text = { Text("Find in book") }, onClick = { more = false; dialog = "find" })
                        androidx.compose.material3.DropdownMenuItem(text = { Text("Sync progress now") }, onClick = { more = false; syncNow() })
                        if (thisBookPlaying) androidx.compose.material3.DropdownMenuItem(text = { Text("Sleep timer and speed") }, onClick = { more = false; dialog = "sleep" })
                    }
                }
            }
        }
        // the player card: what is reading, where, and the controls
        if (thisBookPlaying && d != null) {
            val pos by ReadAloud.posMs.collectAsState(); val dur by ReadAloud.durMs.collectAsState(); val tot by ReadAloud.totalBlocks.collectAsState()
            fun t(ms: Long): String { val x = ms / 1000; return if (x >= 3600) "%d:%02d:%02d".format(x / 3600, x % 3600 / 60, x % 60) else "%d:%02d".format(x / 60, x % 60) }
            val frac = if (serviceIsAudio) (if (dur > 0) pos.toFloat() / dur else 0f) else (if (tot > 0) serviceBlock.toFloat() / tot else 0f)
            val card = if (night || (customBg != null && luminance <= 0.5f)) Color(0xFF23262B) else Color.White
            val acc = ThemeState.palette.acc
            Column(Modifier.align(Alignment.BottomCenter).navigationBarsPadding().padding(12.dp).fillMaxWidth().clip(RoundedCornerShape(22.dp))
                .background(card).padding(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                // 2.96 (owner): drag the bar to jump back or forward (audiobook file); the time shows while dragging
                var dragging by remember { mutableStateOf<Float?>(null) }
                if (serviceIsAudio && dur > 0) androidx.compose.material3.Slider(
                    value = dragging ?: frac.coerceIn(0f, 1f),
                    onValueChange = { dragging = it },
                    onValueChangeFinished = { dragging?.let { f -> ReadAloud.seekBy(ctx, (f * dur).toLong() - pos) }; dragging = null },
                    colors = androidx.compose.material3.SliderDefaults.colors(thumbColor = acc, activeTrackColor = acc, inactiveTrackColor = fg.copy(alpha = .15f)),
                    modifier = Modifier.fillMaxWidth().height(28.dp))
                else Box(Modifier.fillMaxWidth().height(4.dp).clip(RoundedCornerShape(2.dp)).background(fg.copy(alpha = .15f))) {
                    Box(Modifier.fillMaxWidth(frac.coerceIn(0f, 1f)).height(4.dp).clip(RoundedCornerShape(2.dp)).background(acc))
                }
                dragging?.let { f -> Text("Go to " + t((f * dur).toLong()), color = acc, fontSize = 13.sp, fontWeight = FontWeight.SemiBold) }
                Row(Modifier.fillMaxWidth()) {
                    Text(if (serviceIsAudio) t(pos) else "¶ ${serviceBlock + 1}", color = fg.copy(alpha = .7f), fontSize = 12.sp)
                    Text((if (serviceIsAudio) "Audiobook file · ${speedNow}×" else "Automatic voice") +
                        if (sleepAt > 0) " · ⏱ ${clockTime(sleepAt)} (${(sleepAt - System.currentTimeMillis()) / 60_000 + 1}m)"
                        else if (sleepChapter) " · ⏱ end of chapter" else "",
                        color = fg.copy(alpha = .7f), fontSize = 12.sp, modifier = Modifier.weight(1f), textAlign = androidx.compose.ui.text.style.TextAlign.Center)
                    Text(if (serviceIsAudio && dur > 0) "-" + t(dur - pos) else "${(frac * 100).toInt()}%", color = fg.copy(alpha = .7f), fontSize = 12.sp)
                }
                Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.SpaceBetween) {
                    Box(Modifier.height(40.dp).clip(RoundedCornerShape(20.dp)).background(acc.copy(alpha = .14f)).clickable { dialog = "sleep" }
                        .padding(horizontal = 16.dp), contentAlignment = Alignment.Center) { Text(if (serviceIsAudio) "${speedNow}×" else "Voice", color = acc, fontSize = 13.sp, fontWeight = FontWeight.SemiBold) }
                    if (serviceIsAudio) TextButton(onClick = { ReadAloud.seekBy(ctx, -30_000) }) { Text("−30", color = fg, fontWeight = FontWeight.SemiBold) }
                    Box(Modifier.size(64.dp).clip(RoundedCornerShape(32.dp)).background(acc).clickable { ReadAloud.togglePause(ctx) }
                        .semantics { contentDescription = if (servicePaused) "Play" else "Pause" }, contentAlignment = Alignment.Center) {
                        Text(if (servicePaused) "▶" else "❚❚", color = ThemeState.palette.bg, fontSize = 20.sp, fontWeight = FontWeight.Bold)
                    }
                    if (serviceIsAudio) TextButton(onClick = { ReadAloud.seekBy(ctx, 30_000) }) { Text("+30", color = fg, fontWeight = FontWeight.SemiBold) }
                    // 2026-12-07 (pick 30): a ring that empties as the sleep timer runs; shake the phone to add 10 minutes
                    val sleepTotal by ReadAloud.sleepTotal.collectAsState()
                    ShakeToExtend(sleepAt > 0 && thisBookPlaying) { ReadAloud.addSleep(ctx, 10); Haptics.tap(ctx) }
                    Box(Modifier.height(40.dp).clip(RoundedCornerShape(20.dp)).background(acc.copy(alpha = .14f)).clickable { dialog = "sleep" }
                        .padding(horizontal = if (sleepAt > 0) 6.dp else 16.dp), contentAlignment = Alignment.Center) {
                        if (sleepAt > 0) SleepRing(sleepAt, sleepTotal, acc)
                        else Text(if (sleepChapter) "Chapter end" else "Sleep", color = acc, fontSize = 13.sp, fontWeight = FontWeight.SemiBold)
                    }
                }
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    if (d is TextDoc && serviceIsAudio) Box(Modifier.weight(1f).height(44.dp).clip(RoundedCornerShape(22.dp)).border(1.dp, fg.copy(alpha = .25f), RoundedCornerShape(22.dp))
                        .clickable { ReadAloud.seekBlock(ctx, list.firstVisibleItemIndex, (d as TextDoc).blocks.size) }, contentAlignment = Alignment.Center) {
                        Text("Play from this page", color = fg, fontSize = 14.sp)
                    }
                    if (d is TextDoc && !serviceIsAudio && kotlin.math.abs(list.firstVisibleItemIndex - serviceBlock) > 2) Box(Modifier.weight(1f).height(44.dp)
                        .clip(RoundedCornerShape(22.dp)).border(1.dp, fg.copy(alpha = .25f), RoundedCornerShape(22.dp)).clickable { startListening(restart = true) }, contentAlignment = Alignment.Center) {
                        Text("Read from this page", color = fg, fontSize = 14.sp)
                    }
                    Box(Modifier.height(44.dp).clip(RoundedCornerShape(22.dp)).border(1.dp, fg.copy(alpha = .25f), RoundedCornerShape(22.dp))
                        .clickable { ReadAloud.stop(ctx) }.padding(horizontal = 18.dp), contentAlignment = Alignment.Center) { Text("Stop", color = fg, fontSize = 14.sp) }
                }
            }
        } else if (ui && canListen) {
            // not reading aloud: one "Listen" pill
            Row(Modifier.align(Alignment.BottomEnd).navigationBarsPadding().padding(16.dp).clip(RoundedCornerShape(26.dp))
                .background(ThemeState.palette.acc).clickable { listenNow() }.padding(horizontal = 20.dp, vertical = 13.dp),
                verticalAlignment = Alignment.CenterVertically) {
                IconText(if (item?.hasAudio == true) "🎧  Listen" else "▶  Listen", color = ThemeState.palette.bg, fontSize = 15.sp, fontWeight = FontWeight.SemiBold)
            }
        }
        if (ui && d != null && count > 1) {
            val shown by remember { derivedStateOf { list.firstVisibleItemIndex } }
            Text(if (d is TextDoc) "${((shown + 1) * 100 / count)} %" else "${shown + 1} / $count", color = fg.copy(alpha = .7f), fontSize = 12.sp, modifier = Modifier.align(if (thisBookPlaying) Alignment.TopEnd else Alignment.BottomStart).navigationBarsPadding().padding(start = 16.dp, bottom = 20.dp, top = 70.dp, end = 16.dp).background(bg.copy(alpha = .9f)).padding(6.dp))
        }
        if (listenError.isNotBlank()) {
            LaunchedEffect(listenError) { delay(5_000); listenError = "" }
            Text(listenError, color = Color.White, fontSize = 13.sp,
                 modifier = Modifier.align(Alignment.BottomCenter).background(Color(0xFFB00020)).padding(10.dp).clickable { listenError = "" })
        }
        if (syncMsg.isNotBlank()) {
            LaunchedEffect(syncMsg) { delay(4_000); syncMsg = "" }
            Text(syncMsg, color = fg, fontSize = 13.sp,
                 modifier = Modifier.align(Alignment.TopCenter).statusBarsPadding().padding(top = 60.dp)
                     .background(bg.copy(alpha = .95f)).padding(10.dp).clickable { syncMsg = "" })
        }
    }

    val d = doc
    when (dialog) {
        "toc" -> if (d is TextDoc) {
            // Exact times only exist for an audiobook this phone generated (AudiobookCues maps a
            // block to its real start ms). For live TTS show a clearly-labelled estimate from word
            // counts at the chosen reading speed - an estimate, not a promise.
            val rows = remember(d, voicePrefs.rate) {
                val cues = AudiobookCues.load(ctx, id, iid)
                val wordsPerMinute = (160f * voicePrefs.rate.coerceIn(0.5f, 2f)).coerceAtLeast(1f)
                val before = if (cues.isEmpty()) wordsBefore(d.blocks) else IntArray(1)
                d.chapters.map { (title, start) ->
                    val atMs = if (cues.isNotEmpty()) {
                        cues.firstOrNull { it.blockIndex >= start }?.startMs ?: cues.last().startMs
                    } else (before[start.coerceIn(0, d.blocks.size)].toDouble() * 60_000.0 / wordsPerMinute).toLong()
                    "$title  ·  ${if (cues.isNotEmpty()) mmss(atMs) else "approx. ${mmss(atMs)}"}"
                }
            }
            ListDialog("Contents", rows, { dialog = "" }) { i -> scope.launch { list.scrollToItem(d.chapters[i].second) }; dialog = "" }
        }
        "marks" -> {
            val marks = state.marks(iid)
            val labels = (0 until marks.length()).map { marks.getJSONObject(it).optString("label") }
            AlertDialog(onDismissRequest = { dialog = "" }, title = { Text("Bookmarks") },
                text = { Column(Modifier.heightIn(max = 420.dp).verticalScroll(rememberScrollState())) {
                    OutlinedButton(onClick = {
                        val i = list.firstVisibleItemIndex
                        val f = if (count > 1) i / (count - 1f) else 0f
                        val label = (d as? TextDoc)?.chapters?.lastOrNull { it.second <= i }?.first ?: "Page ${i + 1}"
                        marks.put(JSONObject().put("i", i).put("f", f.toDouble()).put("label", "$label · ${i + 1}").put("at", System.currentTimeMillis()))
                        state.setLast(iid, i, f)   // last marker follows every bookmark change
                        scope.launch { state.save() }; dialog = ""
                    }) { Text("Bookmark this place") }
                    labels.forEachIndexed { n, l -> Row(verticalAlignment = Alignment.CenterVertically) {
                        Text(l, Modifier.weight(1f).clickable { scope.launch { list.scrollToItem(marks.getJSONObject(n).optInt("i")) }; dialog = "" }.padding(vertical = 8.dp))
                        TextButton(onClick = {
                            marks.remove(n)
                            val i = list.firstVisibleItemIndex
                            state.setLast(iid, i, if (count > 1) i / (count - 1f) else 0f)
                            scope.launch { state.save() }; dialog = ""
                        }) { IconText("✕") }
                    } }
                } }, confirmButton = { TextButton(onClick = { dialog = "" }) { Text("Close") } })
        }
        "find" -> if (d is TextDoc) FindDialog(d, { dialog = "" }) { i -> scope.launch { list.scrollToItem(i) }; dialog = "" }
        "voices" -> VoiceSettingsDialog(bookTts, voicePrefs, aiPlanStatus, aiPlanError, onStartAiPlan = {
            scope.launch {
                runCatching { Repo.readingPlanStart(id, iid) }
                aiPlanStatus = "queued"
                aiPlanError = ""
                // poll every few seconds until the background job on the server finishes or fails
                repeat(200) {
                    delay(4_000)
                    val st = runCatching { Repo.readingPlan(id, iid) }.getOrNull() ?: return@repeat
                    aiPlanStatus = st.optString("status", aiPlanStatus)
                    aiPlanError = st.optString("error", "")
                    aiPlan = st.optJSONObject("plan")
                    if (aiPlanStatus == "done" || aiPlanStatus == "error") return@launch
                }
            }
        }, onGenerate = {
            val td = doc as? TextDoc
            val it = item
            if (td != null && it != null) scope.launch {
                val blocks = withContext(Dispatchers.Default) { ReadingPlanner.planWithAi(td, aiPlan, 0, voicePrefs.characters) }
                AudiobookGen.start(ctx, id, iid, it.title, it.folder, blocks, voicePrefs)
            }
            dialog = ""
        }, dismiss = { dialog = "" }) { picked -> voicePrefs = picked; picked.saveTo(state.prefs); scope.launch { state.save() } }
        "sleep" -> AlertDialog(onDismissRequest = { dialog = "" }, title = { Text("Sleep timer and speed") },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    Text("Stop reading after", fontSize = 13.sp)
                    @OptIn(ExperimentalLayoutApi::class)
                    FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        listOf(0 to "Off", 15 to "15 min", 30 to "30 min", 45 to "45 min", 60 to "1 h", 90 to "1 h 30").forEach { (m, l) ->
                            OutlinedButton(onClick = { ReadAloud.setSleep(ctx, m); dialog = "" }) { Text(l) }
                        }
                        // One-shot: the service pauses when the playing block crosses into the next
                        // chapter (from the chapter starts passed with the playback request).
                        OutlinedButton(onClick = {
                            if (sleepChapter) ReadAloud.cancelSleep() else ReadAloud.setSleepAtChapterEnd()
                            dialog = ""
                        }) { IconText(if (sleepChapter) "✓ End of chapter (tap to cancel)" else "End of chapter") }
                    }
                    OutlinedButton(onClick = { ReadAloud.setResumeAfterFocus(!resumeFocus) }) {
                        IconText(if (resumeFocus) "✓ Resume after a call or interruption" else "Resume after a call or interruption")
                    }
                    if (serviceIsAudio) {
                        Text("Speed (audiobook file)", fontSize = 13.sp)
                        @OptIn(ExperimentalLayoutApi::class)
                        FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                            listOf(0.8f, 1f, 1.1f, 1.25f, 1.5f, 1.75f, 2f).forEach { v ->
                                OutlinedButton(onClick = { ReadAloud.setSpeed(v) }) { Text((if (speedNow == v) "● " else "") + "${v}×") }
                            }
                        }
                    } else Text("The automatic voice's speed is under Aa › Reading voices.", fontSize = 12.sp)
                }
            },
            confirmButton = { TextButton(onClick = { dialog = "" }) { Text("Done") } })
        "listen" -> AlertDialog(onDismissRequest = { dialog = "" }, title = { Text("Listen with") },
            text = { Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                OutlinedButton(onClick = { dialog = ""; startListening() }, Modifier.fillMaxWidth()) { IconText("🔊 Automatic voice (from this page)") }
                val it2 = item
                val vs = it2?.audioVariants.orEmpty().ifEmpty { if (it2?.hasAudio == true) listOf(Triple("", "Audiobook", it2.audioSize)) else emptyList() }
                vs.forEach { (k, l, sz) ->
                    OutlinedButton(onClick = { dialog = ""; if (it2 != null) ReadAloud.startAudio(ctx, id, iid, it2.title, sz, k, chapterStarts()) }, Modifier.fillMaxWidth()) { IconText("🎧 $l") }
                }
            } },
            confirmButton = { TextButton(onClick = { dialog = "" }) { Text("Cancel") } })
        "look" -> AlertDialog(onDismissRequest = { dialog = "" }, title = { Text("Look") },
            text = { Column(Modifier.heightIn(max = 420.dp).verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(8.dp)) {
                // owner 2026-11-29: "Dark off" wrapped letter by letter - one label, three equal short buttons
                Text("Dark mode", fontWeight = FontWeight.SemiBold)
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    listOf("auto" to "Auto", "on" to "On", "off" to "Off").forEach { (m, l) ->
                        OutlinedButton(onClick = { dark = m; state.prefs.put("ndark", m); scope.launch { state.save() } },
                            modifier = Modifier.weight(1f), contentPadding = PaddingValues(horizontal = 4.dp, vertical = 6.dp)) {
                            Text(if (m == dark) "● $l" else l, maxLines = 1, softWrap = false)
                        }
                    }
                }
                if (d is TextDoc) {
                    @Composable fun step(label: String, value: String, minus: () -> Unit, plus: () -> Unit) = Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        Text(label, Modifier.weight(1f)); OutlinedButton(onClick = minus) { Text("−") }; Text(value); OutlinedButton(onClick = plus) { Text("+") }
                    }
                    fun put(k: String, v: Int) { state.prefs.put(k, v); scope.launch { state.save() } }
                    step("Text size", "$fontSp", { fontSp = (fontSp - 2).coerceAtLeast(12); put("nfont", fontSp) }, { fontSp = (fontSp + 2).coerceAtMost(40); put("nfont", fontSp) })
                    step("Line spacing", "%.1f".format(lh / 10f), { lh = (lh - 1).coerceAtLeast(12); put("nlh", lh) }, { lh = (lh + 1).coerceAtMost(24); put("nlh", lh) })
                    step("Between paragraphs", "$gap", { gap = (gap - 2).coerceAtLeast(0); put("ngap", gap) }, { gap = (gap + 2).coerceAtMost(40); put("ngap", gap) })
                    step("Side margin", "$mar", { mar = (mar - 4).coerceAtLeast(8); put("nmar", mar) }, { mar = (mar + 4).coerceAtMost(64); put("nmar", mar) })
                    OutlinedButton(onClick = { dialog = "voices" }) { IconText("🔊 Reading voices…") }
                    Text("Listen with", fontWeight = FontWeight.SemiBold)
                    @OptIn(ExperimentalLayoutApi::class)
                    FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        listOf("tts" to "Automatic voice", "audio" to "Audiobook file", "ask" to "Ask each time").forEach { (k, l) ->
                            OutlinedButton(onClick = { listenMode = k; state.prefs.put("nlisten", k); scope.launch { state.save() } }) { Text(if (listenMode == k) "● $l" else l) }
                        }
                    }
                    val vs = item?.audioVariants.orEmpty()
                    if (item?.hasAudio != true) Text("This book has no audiobook file: the automatic voice reads it.", fontSize = 12.sp)
                    else if (vs.size > 1) {
                        Text("Which audiobook", fontSize = 12.sp)
                        @OptIn(ExperimentalLayoutApi::class)
                        FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                            vs.forEach { (k, l, _) ->
                                val on = listenVar == k || (listenVar.isBlank() && k == vs.first().first)
                                OutlinedButton(onClick = { listenVar = k; state.prefs.put("nlistenvar", k); scope.launch { state.save() } }) { Text(if (on) "● $l" else l) }
                            }
                        }
                    }
                    @OptIn(ExperimentalLayoutApi::class)
                    FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        OutlinedButton(onClick = { fam = if (fam == 0) 1 else 0; put("nfam", fam) }) { Text(if (fam == 0) "Serif" else "Sans") }
                        OutlinedButton(onClick = { just = 1 - just; put("njust", just) }) { Text(if (just == 1) "Justified" else "Left") }
                        // only shows when "Between paragraphs" is 0 (a gap already marks the paragraph)
                        OutlinedButton(onClick = { ind = 1 - ind; put("nindent", ind) }) { Text(if (ind == 1) "Indent" else "No indent") }
                        OutlinedButton(onClick = {
                            theme = when (theme) { "paper" -> "sepia"; "sepia" -> "custom"; else -> "paper" }
                            state.prefs.put("ntheme", theme); scope.launch { state.save() }
                        }) { Text(if (theme == "custom") "Background: custom" else "Paper: $theme") }
                    }
                    if (theme == "custom") {
                        fun putColor() { state.prefs.put("nbgr", bgR); state.prefs.put("nbgg", bgG); state.prefs.put("nbgb", bgB); scope.launch { state.save() } }
                        Text("Background colour", style = MaterialTheme.typography.bodySmall)
                        @OptIn(ExperimentalLayoutApi::class)
                        FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                            listOf("Black" to Triple(0, 0, 0), "Charcoal" to Triple(28, 27, 26), "White" to Triple(255, 255, 255),
                                "Cream" to Triple(250, 247, 240), "Sepia" to Triple(243, 233, 210), "Mint" to Triple(214, 232, 214),
                                "Sky" to Triple(214, 228, 240), "Rose" to Triple(248, 225, 231)).forEach { (_, rgb) ->
                                val (r, g, b) = rgb
                                Box(Modifier.size(28.dp).clip(CircleShape).background(Color(r / 255f, g / 255f, b / 255f))
                                    .border(1.dp, if (bgR == r && bgG == g && bgB == b) MaterialTheme.colorScheme.primary else Color(0x33808080), CircleShape)
                                    .clickable { bgR = r; bgG = g; bgB = b; putColor() })
                            }
                        }
                        step("Red", "$bgR", { bgR = (bgR - 8).coerceAtLeast(0); putColor() }, { bgR = (bgR + 8).coerceAtMost(255); putColor() })
                        step("Green", "$bgG", { bgG = (bgG - 8).coerceAtLeast(0); putColor() }, { bgG = (bgG + 8).coerceAtMost(255); putColor() })
                        step("Blue", "$bgB", { bgB = (bgB - 8).coerceAtLeast(0); putColor() }, { bgB = (bgB + 8).coerceAtMost(255); putColor() })
                    }
                }
            } }, confirmButton = { TextButton(onClick = { dialog = "" }) { Text("Done") } })
    }
}

/** Tap the right third to turn a screenful forward, the left third to go back, the middle to show or hide the bar. */
@Composable
private fun Modifier.pageTaps(list: LazyListState, sections: Boolean, onHold: ((Int) -> Unit)? = null, toggle: () -> Unit): Modifier {
    val scope = rememberCoroutineScope()
    // idea 4: a shade sweeps across like a turning page (only while PageTurn.sweep runs)
    return drawWithContent {
        drawContent()
        val v = PageTurn.sweep.value
        if (v != 0f) {
            val shade = androidx.compose.ui.graphics.Color.Black.copy(alpha = .45f * kotlin.math.abs(v))
            val x = if (v > 0) size.width * v else size.width * (1f + v)
            drawRect(androidx.compose.ui.graphics.Brush.horizontalGradient(
                if (v > 0) listOf(androidx.compose.ui.graphics.Color.Transparent, shade) else listOf(shade, androidx.compose.ui.graphics.Color.Transparent),
                startX = x - size.width * .25f, endX = x + size.width * .25f))
        }
    }.pointerInput(list) {
        detectTapGestures(onLongPress = if (onHold == null) null else { o ->
            // the list item under the finger (its offset counts from the top of the list's window)
            list.layoutInfo.visibleItemsInfo.firstOrNull { o.y >= it.offset && o.y < it.offset + it.size }?.let { onHold(it.index) }
        }) { o ->
            val h = list.layoutInfo.viewportSize.height * 0.88f
            when {
                o.x > size.width * 0.67f -> { scope.launch { list.animateScrollBy(h) }; if (PageTurn.on) scope.launch { PageTurn.flash(1) } }
                o.x < size.width * 0.33f -> { scope.launch { list.animateScrollBy(-h) }; if (PageTurn.on) scope.launch { PageTurn.flash(-1) } }
                else -> toggle()
            }
        }
    }
}

/** How the running text looks (kept per account on the server). */
private data class ReadLook(val sp: Int, val family: Int, val lineTenths: Int, val gapDp: Int, val marginDp: Int, val justify: Boolean = false, val indent: Boolean = false)

/** Running text laid out like a printed book: serif, justified with hyphenation, and paragraphs marked by a gap, by a
 *  first-line indent (gap 0 + indent on), or by nothing but a fresh line (gap 0 + indent off). No indent right after a heading,
 *  and a cut-up long paragraph reads as one paragraph again. */
@Composable
private fun TextReader(d: TextDoc, list: LazyListState, look: ReadLook, fg: Color, onHold: ((Int) -> Unit)? = null, toggle: () -> Unit) {
    val family = if (look.family == 0) FontFamily.Serif else FontFamily.Default
    val body = androidx.compose.ui.text.TextStyle(
        fontFamily = family, color = fg, fontSize = look.sp.sp, lineHeight = (look.sp * look.lineTenths / 10f).sp,
        textAlign = if (look.justify) TextAlign.Justify else TextAlign.Start, hyphens = if (look.justify) Hyphens.Auto else Hyphens.None, lineBreak = LineBreak.Paragraph)
    LazyColumn(Modifier.fillMaxSize().pageTaps(list, true, onHold, toggle), state = list,
        contentPadding = androidx.compose.foundation.layout.PaddingValues(start = look.marginDp.dp, end = look.marginDp.dp, top = 64.dp, bottom = 64.dp)) {
        itemsIndexed(d.blocks) { i, b ->
            when (b.kind) {
                1 -> Text(b.text, style = body.copy(fontSize = (look.sp + 5).sp, lineHeight = (look.sp * 1.45f + 8).sp, fontWeight = FontWeight.Bold, textAlign = TextAlign.Center, hyphens = Hyphens.None),
                    modifier = Modifier.fillMaxWidth().padding(top = if (i == 0) 8.dp else 44.dp, bottom = 22.dp))
                2 -> {
                    // A failed decode (unsupported format, OOM, broken zip entry) must not take down the app.
                    // Show a small placeholder instead of leaving the reader blank or crashing on scroll.
                    val imageState by produceState<Pair<Bitmap?, Boolean>?>(null, b.text) {
                        val decoded = withContext(Dispatchers.IO) { runCatching { d.picture(b.text) }.getOrNull() }
                        value = decoded to (decoded == null)
                    }
                    val bitmap = imageState?.first
                    if (bitmap != null) {
                        Image(bitmap.asImageBitmap(), null, Modifier.fillMaxWidth().padding(vertical = 18.dp), contentScale = ContentScale.FillWidth)
                    } else {
                        Box(Modifier.fillMaxWidth().height(if (imageState?.second == true) 96.dp else 180.dp),
                            contentAlignment = Alignment.Center) {
                            Text(if (imageState?.second == true) "Image unavailable" else "…",
                                color = fg.copy(alpha = .6f), fontSize = 13.sp)
                        }
                    }
                }
                else -> {
                    val prev = d.blocks.getOrNull(i - 1)?.kind
                    val indent = !b.cont && prev == 0 && look.gapDp == 0 && look.indent   // with a gap between paragraphs no indent is needed
                    Text(b.text, style = body.copy(textIndent = androidx.compose.ui.text.style.TextIndent(firstLine = if (indent) (look.sp * 1.5f).sp else 0.sp)),
                        modifier = Modifier.fillMaxWidth().padding(top = if (b.cont || prev != 0) 0.dp else look.gapDp.dp))
                }
            }
        }
    }
}

@Composable
private fun PageReader(d: PageDoc, list: LazyListState, night: Boolean, toggle: () -> Unit) {
    val width = (LocalConfiguration.current.screenWidthDp * LocalContext.current.resources.displayMetrics.density).toInt().coerceIn(600, 1600)
    // A visible gap between pages (was 2.dp - pages ran straight into each other with nothing to
    // tell you one ended and the next began) plus a little breathing room at either side.
    LazyColumn(Modifier.fillMaxSize().pageTaps(list, false, toggle = toggle), state = list, verticalArrangement = Arrangement.spacedBy(14.dp),
        contentPadding = androidx.compose.foundation.layout.PaddingValues(horizontal = 6.dp, vertical = 8.dp)) {
        itemsIndexed(List(d.count) { it }) { _, i ->
            val bmp by produceState<Bitmap?>(null, i) { value = withContext(Dispatchers.IO) { d.render(i, width) } }
            val b = bmp
            if (b != null) Image(b.asImageBitmap(), null, Modifier.fillMaxWidth(), contentScale = ContentScale.FillWidth, colorFilter = if (night) INVERT else null)
            else Box(Modifier.fillMaxWidth().padding(vertical = 120.dp), contentAlignment = Alignment.Center) { Text("…", color = Color.Gray) }
        }
    }
}

@Composable
private fun ListDialog(title: String, rows: List<String>, dismiss: () -> Unit, pick: (Int) -> Unit) {
    AlertDialog(onDismissRequest = dismiss, title = { Text(title) },
        text = { LazyColumn { itemsIndexed(rows) { i, r -> Text(r, Modifier.fillMaxWidth().clickable { pick(i) }.padding(vertical = 9.dp), maxLines = 2) } } },
        confirmButton = { TextButton(onClick = dismiss) { Text("Close") } })
}

@Composable
private fun FindDialog(d: TextDoc, dismiss: () -> Unit, pick: (Int) -> Unit) {
    var q by remember { mutableStateOf("") }
    val hits = remember(q) { if (q.length < 2) emptyList() else d.blocks.withIndex().filter { it.value.kind != 2 && it.value.text.contains(q, ignoreCase = true) }.take(80) }
    AlertDialog(onDismissRequest = dismiss, title = { Text("Search in this book") },
        text = { Column {
            OutlinedTextField(q, { q = it }, singleLine = true, label = { Text("Word or phrase") })
            LazyColumn(Modifier.padding(top = 8.dp)) {
                itemsIndexed(hits) { _, h ->
                    val t = h.value.text; val at = t.indexOf(q, ignoreCase = true).coerceAtLeast(0)
                    Text("…" + t.substring((at - 30).coerceAtLeast(0), (at + 60).coerceAtMost(t.length)) + "…", Modifier.fillMaxWidth().clickable { pick(h.index) }.padding(vertical = 7.dp), maxLines = 3)
                }
            }
        } }, confirmButton = { TextButton(onClick = dismiss) { Text("Close") } })
}
