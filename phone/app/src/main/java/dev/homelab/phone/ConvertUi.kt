package dev.homelab.phone

import android.content.ContentValues
import android.content.Context
import android.content.Intent
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.pdf.PdfDocument
import android.net.Uri
import android.os.Build
import android.provider.MediaStore
import android.provider.OpenableColumns
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Switch
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject

/*
 * File tools (2.70): a native converter over the server's /v1/convert API (converter.py) - replaces the File tools web
 * page. Sources: files on the server (Files / Photos / Library "Convert…"), files picked on this phone (uploaded in
 * pieces), or files shared to Homelab. Pictures to JPEG/PNG/WebP and pictures to PDF run ON THE PHONE when the files
 * are on the phone; everything else runs on the server. Results are saved next to the original on the server and can
 * be saved to the phone's Downloads. "Share converter link" makes a public page (expiring) for converting files.
 */

private val P get() = ThemeState.palette

/** Files shared to Homelab with "Convert" or "Audiobooks" (SendTo.kt), picked up by the next File tools screen. */
object ConvertShare {
    @Volatile var pending: List<Uri> = emptyList()
    @Volatile var serverSources: List<JSONObject> = emptyList()   // multi-select in the server file manager -> {root, path}
    @Volatile var audiobook: Boolean = false   // share-to-audiobook: preselect the book target and Books import
    @Volatile var bookTitle: String = ""
}

/** One file to convert: on the server ([source] = {root,path}) or on this phone ([uri]). */
data class ConvSrc(val name: String, val size: Long, val source: JSONObject? = null, val uri: Uri? = null) {
    val ext get() = name.substringAfterLast('.', "").lowercase()
}

private val PHONE_IMAGE_OUT = mapOf("jpg" to Bitmap.CompressFormat.JPEG, "jpeg" to Bitmap.CompressFormat.JPEG, "png" to Bitmap.CompressFormat.PNG,
    "webp" to (if (Build.VERSION.SDK_INT >= 30) Bitmap.CompressFormat.WEBP_LOSSY else @Suppress("DEPRECATION") Bitmap.CompressFormat.WEBP))
private val PHONE_IMAGE_IN = setOf("jpg", "jpeg", "png", "webp", "bmp", "gif", "heic", "heif")

private fun convMime(name: String): String = when (name.substringAfterLast('.', "").lowercase()) {
    "jpg", "jpeg" -> "image/jpeg"; "png" -> "image/png"; "webp" -> "image/webp"; "gif" -> "image/gif"; "pdf" -> "application/pdf"
    "mp3" -> "audio/mpeg"; "m4a", "m4b" -> "audio/mp4"; "mp4" -> "video/mp4"; "txt" -> "text/plain"; "zip" -> "application/zip"
    "docx" -> "application/vnd.openxmlformats-officedocument.wordprocessingml.document"; "epub" -> "application/epub+zip"
    else -> "application/octet-stream"
}

/** A new file in the phone's Downloads/Homelab folder; [write] fills it. Returns where it went. */
fun saveToDownloads(ctx: Context, name: String, write: (java.io.OutputStream) -> Unit): String {
    if (Build.VERSION.SDK_INT >= 29) {
        val v = ContentValues().apply {
            put(MediaStore.Downloads.DISPLAY_NAME, name); put(MediaStore.Downloads.MIME_TYPE, convMime(name))
            put(MediaStore.Downloads.RELATIVE_PATH, "Download/Homelab"); put(MediaStore.Downloads.IS_PENDING, 1)
        }
        val uri = ctx.contentResolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, v) ?: throw java.io.IOException("can't save $name")
        try { ctx.contentResolver.openOutputStream(uri)!!.use(write) }
        catch (e: Exception) { runCatching { ctx.contentResolver.delete(uri, null, null) }; throw e }   // no half file left behind
        ctx.contentResolver.update(uri, ContentValues().apply { put(MediaStore.Downloads.IS_PENDING, 0) }, null, null)
    } else {
        @Suppress("DEPRECATION")
        val dir = java.io.File(android.os.Environment.getExternalStoragePublicDirectory(android.os.Environment.DIRECTORY_DOWNLOADS), "Homelab").apply { mkdirs() }
        java.io.File(dir, name).outputStream().use(write)
    }
    return "Downloads/Homelab/$name"
}

private fun nameSize(ctx: Context, uri: Uri): Pair<String, Long> {
    ctx.contentResolver.query(uri, null, null, null, null)?.use { c ->
        if (c.moveToFirst()) {
            val n = c.getColumnIndex(OpenableColumns.DISPLAY_NAME); val s = c.getColumnIndex(OpenableColumns.SIZE)
            return (if (n >= 0) c.getString(n) else "file") to (if (s >= 0) c.getLong(s) else -1L)
        }
    }
    return (uri.lastPathSegment ?: "file") to -1L
}

/** On the phone: pictures -> one format, or pictures -> one PDF. Returns the saved names. */
private fun convertOnPhone(ctx: Context, srcs: List<ConvSrc>, to: String, op: String, quality: Int, maxSide: Int): List<String> {
    fun load(s: ConvSrc): Bitmap {
        val raw = ctx.contentResolver.openInputStream(s.uri!!)!!.use { BitmapFactory.decodeStream(it) } ?: throw java.io.IOException("can't read ${s.name}")
        if (maxSide <= 0 || maxOf(raw.width, raw.height) <= maxSide) return raw
        val k = maxSide.toFloat() / maxOf(raw.width, raw.height)
        return Bitmap.createScaledBitmap(raw, (raw.width * k).toInt().coerceAtLeast(1), (raw.height * k).toInt().coerceAtLeast(1), true)
    }
    if (to == "pdf") {
        val doc = PdfDocument()
        srcs.forEachIndexed { i, s ->
            val b = load(s)
            val page = doc.startPage(PdfDocument.PageInfo.Builder(b.width, b.height, i + 1).create())
            page.canvas.drawBitmap(b, 0f, 0f, null); doc.finishPage(page)
        }
        val name = (if (srcs.size == 1) srcs[0].name.substringBeforeLast('.') else "pictures") + ".pdf"
        val where = saveToDownloads(ctx, name) { doc.writeTo(it) }
        doc.close()
        return listOf(where)
    }
    val fmt = PHONE_IMAGE_OUT[to] ?: throw IllegalArgumentException("not on the phone")
    return srcs.map { s ->
        val b = load(s)
        val out = if (to == "jpg" || to == "jpeg") Bitmap.createBitmap(b.width, b.height, Bitmap.Config.ARGB_8888).also {
            val c = android.graphics.Canvas(it); c.drawColor(android.graphics.Color.WHITE); c.drawBitmap(b, 0f, 0f, null)
        } else b
        saveToDownloads(ctx, s.name.substringBeforeLast('.') + "." + to) { out.compress(fmt, quality, it) }
    }
}

@Composable
fun ConvertScreen(id: String, nav: NavHostController, root: String = "", path: String = "", localUris: List<Uri> = emptyList()) {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    val srcs = remember { mutableStateListOf<ConvSrc>() }
    var targets by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var pick by remember { mutableStateOf<JSONObject?>(null) }
    var quality by remember { mutableStateOf("85") }
    var maxSide by remember { mutableStateOf("") }
    // audiobook editor: the book's metadata and one editable chapter title per source file
    var bookTitle by remember { mutableStateOf("") }
    var bookAuthor by remember { mutableStateOf("") }
    var intoBooks by remember { mutableStateOf(false) }
    var autoAudiobook by remember { mutableStateOf(false) }
    val chapterTitles = remember { mutableStateMapOf<String, String>() }
    var status by remember { mutableStateOf<String?>(null) }
    var busy by remember { mutableStateOf(false) }
    var progress by remember { mutableStateOf(-1f) }
    val jobs = remember { mutableStateListOf<JSONObject>() }
    var link by remember { mutableStateOf<String?>(null) }
    var missing by remember { mutableStateOf(false) }

    fun addUris(list: List<Uri>) = list.forEach { u -> val (n, s) = nameSize(ctx, u); srcs += ConvSrc(n, s, uri = u) }
    LaunchedEffect(root, path) {
        if (ConvertShare.serverSources.isNotEmpty()) {
            ConvertShare.serverSources.forEach { s ->
                val p = s.optString("path")
                srcs += ConvSrc(p.substringAfterLast('/'), -1, source = JSONObject().put("root", s.optString("root")).put("path", p))
            }
            ConvertShare.serverSources = emptyList()
        }
        if (root.isNotBlank() && path.isNotBlank() && srcs.none { it.source != null })
            srcs += ConvSrc(path.substringAfterLast('/'), -1, source = JSONObject().put("root", root).put("path", path))
        if (localUris.isNotEmpty() && srcs.isEmpty()) addUris(localUris)
        if (ConvertShare.pending.isNotEmpty() && srcs.isEmpty()) {
            addUris(ConvertShare.pending); ConvertShare.pending = emptyList()
            if (ConvertShare.audiobook) {
                bookTitle = ConvertShare.bookTitle
                autoAudiobook = true
                ConvertShare.audiobook = false
                ConvertShare.bookTitle = ""
            }
        }
    }
    val picker = rememberLauncherForActivityResult(ActivityResultContracts.OpenMultipleDocuments()) { addUris(it) }
    val exts = srcs.map { it.ext }
    LaunchedEffect(exts.joinToString(",")) {
        pick = null; targets = emptyList()
        if (exts.isEmpty()) return@LaunchedEffect
        runCatching { Features.probe(id, "convert") { Repo.convertTargets(id, exts) } }.onSuccess { t ->
            if (t == null) { missing = true; return@onSuccess }
            targets = if (exts.toSet().size == 1 && srcs.size == 1) t.optJSONArray("single").objects()
                else t.optJSONArray("multi").objects() + (if (exts.toSet().size == 1) t.optJSONArray("single").objects() else emptyList())
            if (autoAudiobook) {   // came from "Share to audiobooks": preselect the book, one chapter per file -> Books
                val book = targets.firstOrNull { it.optString("op") == "audiobook" && it.optString("to") == "m4b" }
                    ?: targets.firstOrNull { it.optString("op") == "audiobook" }
                if (book != null) { pick = book; intoBooks = true }
                autoAudiobook = false
            }
        }.onFailure { status = friendlyError(it) }
    }
    LaunchedEffect(id) {   // recent jobs, refreshed while any runs
        while (true) {
            runCatching { Repo.convertJobs(id)?.optJSONArray("jobs").objects() }.getOrNull()?.let { jobs.clear(); jobs += it.take(15) }
            delay(if (jobs.any { it.optString("status") in setOf("queued", "running") }) 2000 else 15000)
        }
    }
    val onPhone = srcs.isNotEmpty() && srcs.all { it.uri != null && it.ext in PHONE_IMAGE_IN } && pick?.let { p ->
        val op = p.optString("op"); val to = p.optString("to")
        (op.isBlank() && to in PHONE_IMAGE_OUT) || to == "pdf" && (op.isBlank() || op == "images_pdf")
    } == true

    fun run() {
        val p = pick ?: return
        busy = true; status = null; progress = -1f
        scope.launch {
            runCatching {
                val q = quality.toIntOrNull()?.coerceIn(1, 100) ?: 85
                val m = maxSide.toIntOrNull() ?: 0
                if (onPhone) {
                    val saved = withContext(Dispatchers.IO) { convertOnPhone(ctx, srcs.toList(), p.optString("to"), p.optString("op"), q, m) }
                    status = "Done on the phone: " + saved.joinToString()
                    return@runCatching
                }
                val sources = JSONArray()
                for ((i, s) in srcs.withIndex()) {
                    if (s.source != null) { sources.put(s.source); continue }
                    status = "Uploading ${s.name}…"
                    val up = withContext(Dispatchers.IO) { Repo.convertUpload(ctx, id, s.uri!!, s.name, s.size) { done -> progress = if (s.size > 0) done.toFloat() / s.size else -1f } }
                    sources.put(JSONObject().put("upload", up))
                    srcs[i] = s.copy(source = JSONObject().put("upload", up))
                }
                val opts = JSONObject().apply { if (m > 0) put("max", m); if (quality.isNotBlank()) put("quality", q) }
                if (p.optString("op") == "audiobook") {   // send the edited order + chapter names, not the file names
                    val order = JSONArray(); val titles = JSONArray()
                    srcs.forEach { s ->
                        order.put(s.name)
                        titles.put(chapterTitles[s.name]?.takeIf { it.isNotBlank() } ?: s.name.substringBeforeLast('.'))
                    }
                    opts.put("sort", false).put("order", order).put("chapter_titles", titles)
                    if (bookTitle.isNotBlank()) opts.put("title", bookTitle.trim())
                    if (bookAuthor.isNotBlank()) opts.put("author", bookAuthor.trim())
                }
                val body = JSONObject().put("sources", sources).put("to", p.optString("to")).put("options", opts)
                if (intoBooks && p.optString("op") == "audiobook") body.put("dest_library", "books")
                p.optString("op").takeIf { it.isNotBlank() }?.let { body.put("op", it) }
                val r = Repo.convertStart(id, body)
                status = "Converting on the server… (" + ((r?.optJSONArray("jobs")?.length() ?: 1)) + " job" + ")"
            }.onFailure { status = friendlyError(it) }
            busy = false; progress = -1f
        }
    }

    Column(Modifier.fillMaxSize()) {
        HlBackHeader("File tools", { nav.popBackStack() }, kicker = "Server // Convert")
        Column(Modifier.weight(1f).verticalScroll(rememberScrollState()).padding(horizontal = 16.dp).padding(bottom = 16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            if (missing) { Panel { PanelHead("Needs a server update", null); Text("This server has no converter yet.", fontSize = 13.sp) }; return@Column }
            GroupLbl("Files")
            if (srcs.isEmpty()) Lbl("Pick files on this phone, or use Convert… on a file in Files, Photos or the Library.")
            srcs.forEachIndexed { i, s ->
                ListRow(s.name, (if (s.uri != null) "on this phone" else "on the server") + if (s.size > 0) " · " + bytesLabel(s.size) else "") {
                    androidx.compose.material3.TextButton(onClick = { srcs.removeAt(i) }) { IconText("✕") }
                }
            }
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                HlButton("Pick from phone", small = true) { picker.launch(arrayOf("*/*")) }
                HlButton("Server files", small = true) { nav.navigate("files/${Uri.encode(id)}") }
            }
            if (srcs.isNotEmpty()) {
                GroupLbl("Turn into")
                if (targets.isEmpty()) Lbl("This kind of file can't be converted here.")
                ChipRow { targets.forEach { t -> HlChip(t.optString("label"), pick === t) { pick = t } } }
                pick?.optString("note")?.takeIf { it.isNotBlank() }?.let { Lbl(it) }
                val cat = pick?.optString("to").orEmpty()
                if (srcs.all { it.ext in PHONE_IMAGE_IN } && cat in setOf("jpg", "png", "webp", "pdf", "heic", "avif") || pick?.optString("op") == "resize") {
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        OutlinedTextField(maxSide, { maxSide = it.filter(Char::isDigit).take(5) }, singleLine = true, label = { Text("Longest side px") }, modifier = Modifier.weight(1f))
                        OutlinedTextField(quality, { quality = it.filter(Char::isDigit).take(3) }, singleLine = true, label = { Text("Quality 1-100") }, modifier = Modifier.weight(1f))
                    }
                }
                if (pick?.optString("op") == "audiobook") {
                    Panel {
                        PanelHead("Audiobook", null)
                        OutlinedTextField(bookTitle, { bookTitle = it }, singleLine = true, label = { Text("Book title") }, modifier = Modifier.fillMaxWidth())
                        OutlinedTextField(bookAuthor, { bookAuthor = it }, singleLine = true, label = { Text("Author (optional)") }, modifier = Modifier.fillMaxWidth())
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            Switch(intoBooks, { intoBooks = it })
                            Text("Import straight into the Books library")
                        }
                        Lbl("One chapter per file, played in this order. Rename a chapter, or use ↑ / ↓ to move it.")
                        srcs.forEachIndexed { i, s ->
                            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                                Text("${i + 1}.", fontSize = 12.sp, color = P.mute)
                                OutlinedTextField(chapterTitles[s.name] ?: s.name.substringBeforeLast('.'),
                                    { chapterTitles[s.name] = it }, singleLine = true, label = { Text(s.name.take(26)) }, modifier = Modifier.weight(1f))
                                androidx.compose.material3.TextButton(onClick = { if (i > 0) { val x = srcs.removeAt(i); srcs.add(i - 1, x) } }, enabled = i > 0) { Text("↑") }
                                androidx.compose.material3.TextButton(onClick = { if (i < srcs.size - 1) { val x = srcs.removeAt(i); srcs.add(i + 1, x) } }, enabled = i < srcs.size - 1) { Text("↓") }
                            }
                        }
                    }
                }
                if (pick != null) Lbl(if (onPhone) "Runs on this phone - nothing is uploaded." else "Runs on the server; the result is saved next to the original.")
                HlButton(if (busy) "Working…" else "Convert", fill = true, enabled = pick != null && !busy) { run() }
                if (busy && progress >= 0) LinearProgressIndicator(progress = { progress }, modifier = Modifier.fillMaxWidth())
            }
            status?.let { Text(it, fontSize = 13.sp, color = if (it.startsWith("Done") || it.startsWith("Converting")) Good else Bad) }
            if (jobs.isNotEmpty()) {
                GroupLbl("Recent conversions")
                jobs.forEach { j -> JobRow(id, j) { msg -> status = msg } }
            }
            GroupLbl("Share")
            Lbl("A link to a small converter page anyone can use (pictures convert in their browser; other files go to this server). It expires.")
            HlButton("Share converter link", small = true) {
                scope.launch {
                    runCatching { Repo.convertLink(id, 7) }.onSuccess { r ->
                        val url = r?.optString("url").orEmpty()
                        link = url.ifBlank { r?.optString("warning") }
                        if (url.isNotBlank()) ctx.startActivity(Intent.createChooser(Intent(Intent.ACTION_SEND).setType("text/plain")
                            .putExtra(Intent.EXTRA_TEXT, url), "Share converter link"))
                    }.onFailure { status = friendlyError(it) }
                }
            }
            link?.let { Lbl(it, mono = true) }
        }
    }
}

@Composable
private fun JobRow(id: String, j: JSONObject, say: (String) -> Unit) {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    val st = j.optString("status")
    val res = j.optJSONObject("result")
    val src = j.optJSONArray("sources").objects().firstOrNull()?.optString("name").orEmpty()
    Panel {
        Text("$src → .${j.optString("to")}", fontWeight = FontWeight.SemiBold, fontSize = 13.sp)
        when (st) {
            "queued", "running" -> {
                Lbl(j.optString("stage").ifBlank { st })
                val p = j.optDouble("progress", -1.0)
                if (p >= 0) LinearProgressIndicator(progress = { p.toFloat() }, modifier = Modifier.fillMaxWidth()) else LinearProgressIndicator(Modifier.fillMaxWidth())
            }
            "done" -> {
                val saved = res?.optJSONObject("saved")
                Lbl((res?.optString("name") ?: "") + " · " + bytesLabel(res?.optLong("size") ?: 0) +
                    (saved?.let { " · saved on the server in " + it.optString("path", it.optString("cloud")).substringBeforeLast('/', "/") } ?: ""), color = P.good)
                if (res != null) HlButton("Save to phone", small = true) {
                    scope.launch {
                        runCatching {
                            withContext(Dispatchers.IO) {
                                saveToDownloads(ctx, res.optString("name")) { out ->
                                    var off = 0L; val total = res.optLong("size"); val piece = 4 * 1024 * 1024
                                    while (off < total) { val b = kotlinx.coroutines.runBlocking { Repo.convertResult(id, j.optString("id"), off, piece) }; if (b.isEmpty()) throw java.io.IOException("the file ended early"); out.write(b); off += b.size }
                                }
                            }
                        }.onSuccess { say("Done: saved to $it") }.onFailure { say(friendlyError(it)) }
                    }
                }
            }
            else -> Lbl(j.optString("error").ifBlank { st }, color = P.bad)
        }
    }
}
