package dev.homelab.phone

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.ColorMatrix
import android.graphics.ColorMatrixColorFilter
import android.graphics.Paint
import android.graphics.pdf.PdfDocument
import android.net.Uri
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.core.content.FileProvider
import androidx.navigation.NavHostController
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.io.File

/*
 * 2026-11-22, feature 15: scan a document with the phone's camera straight into Paperless. Take one photo per page,
 * each page is turned upright-sized, optionally made black-and-white for clean text, and everything becomes one
 * PDF that Paperless OCRs and files. Nothing is kept on the phone afterwards.
 *
 * 2026-11-29: this is now the one Documents page - a card per Paperless document (thumb, title, date, tags),
 * live search, a camera button that uploads one photo in one tap, and the old multi-page scanner under "Scan pages".
 */

private val P get() = ThemeState.palette

/** One document card, ready to draw. No Android types here so the mapping and search can be unit-tested. */
internal data class DocCard(
    val id: String,
    val title: String,
    val date: String,
    val tags: List<String>,
    val snippet: String,
    val download: String,
) {
    val thumb: String get() = "/v1/paperless/doc/$id/thumb"
}

internal object DocumentsUi {
    /** Server rows of /v1/paperless/recent or /v1/paperless/search -> cards. */
    fun cards(root: JSONObject?): List<DocCard> {
        val rows = root?.optJSONArray("results") ?: return emptyList()
        return (0 until rows.length()).mapNotNull { i ->
            val d = rows.optJSONObject(i) ?: return@mapNotNull null
            val id = d.opt("id").let { if (it == null || it == JSONObject.NULL) "" else it.toString() }
            if (id.isBlank()) return@mapNotNull null
            val title = d.optString("title").ifBlank { d.optString("file_name").ifBlank { "Untitled document" } }
            val date = d.optString("created").ifBlank { d.optString("added") }.take(10)
            val names = strings(d.optJSONArray("tag_names"))
            val tags = if (names.isNotEmpty()) names else strings(d.optJSONArray("tags")).map {
                it.toIntOrNull()?.let { n -> "Tag $n" } ?: it
            }
            DocCard(id, title, date, tags, d.optString("snippet"),
                d.optString("download").ifBlank { "/v1/paperless/doc/$id/download" })
        }
    }

    /** Words in the title, date, tags and OCR snippet; every typed word must match somewhere. */
    fun filter(cards: List<DocCard>, query: String): List<DocCard> {
        val words = words(query)
        if (words.isEmpty()) return cards
        return cards.filter { card ->
            val hay = words(listOf(card.title, card.date, card.tags.joinToString(" "), card.snippet).joinToString(" "))
            words.all { it in hay }
        }
    }

    private fun strings(a: org.json.JSONArray?): List<String> = when {
        a == null -> emptyList()
        else -> (0 until a.length()).mapNotNull { i ->
            val v = a.opt(i)
            if (v == null || v == JSONObject.NULL) null else v.toString().trim().takeIf { it.isNotBlank() }
        }
    }

    private fun words(s: String): List<String> = Regex("[^\\p{L}\\p{N}]+").replace(s.lowercase(), " ")
        .split(' ').filter { it.isNotBlank() }
}

@Composable
fun ScanDocScreen(id: String, nav: NavHostController) = DocumentsScreen(id, nav)

/** Paperless documents: cards with a real thumbnail, search, camera upload and the multi-page scanner. */
@Composable
fun DocumentsScreen(id: String, nav: NavHostController) {
    val ctx = LocalContext.current
    val r = rememberRunner()
    var pages by remember { mutableStateOf<List<File>>(emptyList()) }
    var title by remember { mutableStateOf("") }
    var mono by remember { mutableStateOf(true) }
    var msg by remember { mutableStateOf<String?>(null) }
    var next by remember { mutableStateOf<File?>(null) }
    var scanning by remember { mutableStateOf(false) }
    var q by remember { mutableStateOf("") }
    var cards by remember { mutableStateOf<List<DocCard>>(emptyList()) }
    var loadError by remember { mutableStateOf<String?>(null) }
    var loading by remember { mutableStateOf(true) }
    var reload by remember { mutableIntStateOf(0) }
    val dir = remember { File(ctx.cacheDir, "open/scan").apply { mkdirs() } }
    val shoot = rememberLauncherForActivityResult(ActivityResultContracts.TakePicture()) { ok ->
        val f = next
        if (ok && f != null && f.length() > 0) {
            if (scanning) pages = pages + f
            else r.run {
                val pdf = withContext(Dispatchers.Default) { makePdf(listOf(f), false) }
                val name = "Photo " + java.text.SimpleDateFormat("yyyy-MM-dd HH-mm", java.util.Locale.US).format(java.util.Date())
                Repo.paperlessUpload(id, "$name.pdf", name, pdf)
                f.delete()
                msg = "Sent “$name” to Paperless. It appears here once it has been read."
                reload++
            }
        } else f?.delete()
    }
    fun shootInto(f: File) {
        next = f
        runCatching { shoot.launch(FileProvider.getUriForFile(ctx, ctx.packageName + ".files", f)) }
            .onFailure { msg = "No camera app answered: ${it.message}" }
    }
    LaunchedEffect(id, q, reload) {
        val term = q.trim()
        if (term.length >= 2) delay(350)
        loading = true
        loadError = null
        val path = if (term.length >= 2)
            "/v1/paperless/search?q=${Uri.encode(term)}&size=40"
        else "/v1/paperless/recent?size=40"
        runCatching { Repo.callAny(id, "GET", path) as? JSONObject }
            .onSuccess { cards = DocumentsUi.filter(DocumentsUi.cards(it), q) }
            .onFailure { loadError = friendlyError(it); cards = emptyList() }
        loading = false
    }

    Column(Modifier.fillMaxSize()) {
        HlBackHeader("Documents", { nav.popBackStack() }, kicker = "Paperless") {
            TextButton(onClick = { scanning = !scanning }) { Text(if (scanning) "Documents" else "Scan pages") }
        }
        if (loading && cards.isEmpty()) Skeleton()
        loadError?.let { Text(it, color = Bad, fontSize = 13.sp, modifier = Modifier.padding(horizontal = 16.dp)) }
        if (!scanning) {
            HlSearchBar(q, { q = it }, "Title, a word inside a document, a tag or a date…")
            if (loading) Lbl("Searching documents…", color = P.acc, modifier = Modifier.padding(horizontal = 16.dp))
            if (!loading && cards.isEmpty()) EmptyArt(EmptyKind.FOLDER, "No documents yet", "Take a photo below, or share a file to Homelab.")
            LazyColumn(Modifier.weight(1f).padding(horizontal = 16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                items(cards, key = { it.id }) { card -> DocCardView(id, card, nav) }
                item(key = "add") {
                    Panel {
                        GroupLbl("Add a document")
                        Lbl("Take one photo: it becomes a PDF and Paperless reads it.")
                        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            HlButton("Take a photo", fill = true, enabled = !r.busy) {
                                shootInto(File(dir, "photo_${System.currentTimeMillis()}.jpg"))
                            }
                            HlButton("Scan pages") { scanning = true }
                        }
                        if (r.busy) Lbl("Sending photo…", color = P.acc)
                        msg?.let { Text(it, color = Good, fontSize = 13.sp) }
                        r.error?.let { ErrorFix(it, 13.sp) }
                    }
                }
            }
        } else {
            Column(Modifier.weight(1f).verticalScroll(rememberScrollState()).padding(horizontal = 16.dp).padding(bottom = 16.dp),
                verticalArrangement = Arrangement.spacedBy(10.dp)) {
                Lbl("Photograph each page flat and well lit. The pages become one PDF; Paperless reads the text and files it.")
                OutlinedTextField(title, { title = it }, label = { Text("Title (e.g. Electricity bill November)") }, singleLine = true,
                    modifier = Modifier.fillMaxWidth())
                SwitchRow("Black and white", "Sharper text, smaller file", mono) { mono = it }
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    HlButton(if (pages.isEmpty()) "Take the first page" else "Add page ${pages.size + 1}", fill = true) {
                        shootInto(File(dir, "page_${System.currentTimeMillis()}.jpg"))
                    }
                    if (pages.isNotEmpty()) HlButton("Remove last") { pages.lastOrNull()?.delete(); pages = pages.dropLast(1) }
                }
                if (pages.isNotEmpty()) {
                    Row(Modifier.sideScroll(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        pages.forEachIndexed { i, f ->
                            val thumb = remember(f) { BitmapFactory.decodeFile(f.path, BitmapFactory.Options().apply { inSampleSize = 8 }) }
                            Column {
                                if (thumb != null) Image(thumb.asImageBitmap(), "Page ${i + 1}", Modifier.width(90.dp).height(120.dp))
                                Lbl("Page ${i + 1}")
                            }
                        }
                    }
                    HlButton(if (r.busy) "Sending…" else "Send ${pages.size} page(s) to Paperless", Modifier.fillMaxWidth(), fill = true, enabled = !r.busy) {
                        r.run {
                            val pdf = withContext(Dispatchers.Default) { makePdf(pages, mono) }
                            val name = (title.ifBlank { "Scan " + java.text.SimpleDateFormat("yyyy-MM-dd HH-mm", java.util.Locale.US).format(java.util.Date()) })
                            Repo.paperlessUpload(id, "$name.pdf", name, pdf)
                            pages.forEach { it.delete() }
                            pages = emptyList()
                            msg = "Sent “$name” to Paperless (${pdf.size / 1024} KB). It appears here once it is read."
                            reload++
                        }
                    }
                }
                msg?.let { Text(it, color = Good, fontSize = 13.sp) }
                r.error?.let { ErrorFix(it, 13.sp) }
            }
        }
    }
}

/** One card: thumbnail on the left, title, date, snippet and tag pills on the right. */
@Composable
private fun DocCardView(server: String, card: DocCard, nav: NavHostController) {
    var bitmap by remember(card.id) { mutableStateOf<Bitmap?>(ImageCache.peek("paperless-thumb:$server:${card.id}")) }
    LaunchedEffect(server, card.id) {
        bitmap = ImageCache.load("paperless-thumb:$server:${card.id}", 180) { Repo.bytesAt(server, card.thumb) }
    }
    Panel(onClick = {
        // Files already knows how to fetch and open a Paperless document; hand it over instead of a second viewer.
        FindOpen.doc = server to JSONObject().put("id", card.id).put("title", card.title).put("download", card.download)
        nav.navigate("files/" + Uri.encode(server))
    }) {
        Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
            Box(Modifier.size(64.dp).clip(RoundedCornerShape(10.dp)).background(P.fill).border(1.dp, P.line, RoundedCornerShape(10.dp)),
                contentAlignment = Alignment.Center) {
                val b = bitmap
                if (b != null) Image(b.asImageBitmap(), "Thumbnail of ${card.title}", Modifier.fillMaxSize().clip(RoundedCornerShape(10.dp)))
                else Text("DOC", fontSize = 10.sp, color = P.mute)
            }
            Column(Modifier.weight(1f)) {
                Text(card.title, fontSize = 15.sp, fontWeight = FontWeight.SemiBold, color = P.text,
                    maxLines = 2, overflow = TextOverflow.Ellipsis)
                Lbl(card.date.ifBlank { "Date unknown" })
                if (card.snippet.isNotBlank()) Text(card.snippet, fontSize = 12.sp, color = P.mute,
                    maxLines = 2, overflow = TextOverflow.Ellipsis)
                if (card.tags.isNotEmpty()) Row(Modifier.sideScroll(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    card.tags.forEach { Tag(it, P.acc) }
                }
            }
        }
    }
}

/** One A4-proportioned PDF page per photo, ~150 dpi, JPEG-compressed inside the PDF canvas. */
private fun makePdf(pages: List<File>, mono: Boolean): ByteArray {
    val doc = PdfDocument()
    pages.forEachIndexed { i, f ->
        val opts = BitmapFactory.Options().apply { inJustDecodeBounds = true }
        BitmapFactory.decodeFile(f.path, opts)
        var sample = 1
        while (maxOf(opts.outWidth, opts.outHeight) / sample > 2200) sample *= 2
        val src = BitmapFactory.decodeFile(f.path, BitmapFactory.Options().apply { inSampleSize = sample }) ?: return@forEachIndexed
        val bmp = if (src.width > src.height) {   // a sideways photo of a portrait page
            val m = android.graphics.Matrix().apply { postRotate(90f) }
            Bitmap.createBitmap(src, 0, 0, src.width, src.height, m, true)
        } else src
        // page size in PDF points (1/72 in): A4 width, height from the photo's proportions
        val w = 595
        val h = (w * bmp.height / bmp.width.toFloat()).toInt()
        val page = doc.startPage(PdfDocument.PageInfo.Builder(w, h, i + 1).create())
        val paint = Paint(Paint.FILTER_BITMAP_FLAG).apply {
            if (mono) colorFilter = ColorMatrixColorFilter(ColorMatrix().apply {
                setSaturation(0f)
                postConcat(ColorMatrix(floatArrayOf(1.6f, 0f, 0f, 0f, -60f, 0f, 1.6f, 0f, 0f, -60f, 0f, 0f, 1.6f, 0f, -60f, 0f, 0f, 0f, 1f, 0f)))
            })
        }
        page.canvas.drawBitmap(bmp, null, android.graphics.Rect(0, 0, w, h), paint)
        doc.finishPage(page)
    }
    val out = ByteArrayOutputStream()
    doc.writeTo(out)
    doc.close()
    return out.toByteArray()
}
