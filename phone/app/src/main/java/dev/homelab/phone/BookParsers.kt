package dev.homelab.phone

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.pdf.PdfRenderer
import android.os.ParcelFileDescriptor
import android.text.Html
import android.util.Base64
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import org.xmlpull.v1.XmlPullParser
import org.xmlpull.v1.XmlPullParserFactory
import java.io.ByteArrayInputStream
import java.io.File
import java.io.StringReader
import java.util.zip.ZipFile

/** What the native reader shows: running text (epub, fb2, txt) or fixed pages (pdf, comic archives). */
sealed interface BookDoc {
    val title: String
}

/** kind 0 = paragraph, 1 = heading, 2 = picture (text = path inside the archive / id). */
/** `cont` = this block continues the paragraph before it (a long paragraph that was cut for reading): no gap, no first-line indent. */
data class Block(val kind: Int, val text: String, val cont: Boolean = false)

class TextDoc(
    override val title: String,
    val blocks: List<Block>,
    val chapters: List<Pair<String, Int>>,          // title to first block
    val picture: (String) -> Bitmap?,
    val close: () -> Unit = {},                      // epub keeps a ZipFile open for pictures
) : BookDoc

class PageDoc(override val title: String, val count: Int, val render: suspend (Int, Int) -> Bitmap?, val close: () -> Unit) : BookDoc {
    /** The page's picture file as stored, for the long-strip reader (MangaStrip.kt); null for a PDF. */
    var raw: (suspend (Int) -> ByteArray?)? = null
}

object BookParsers {
    private val pdfLock = Mutex()

    /** Pick the parser by what the file really is (its first bytes), with the extension for plain text and fb2.
     *  An ebook whose HTML body yields no text but does contain scans is opened as pages instead of a blank screen. */
    fun open(file: File, ext: String, fallbackTitle: String): BookDoc? = openRaw(file, ext, fallbackTitle).let { raw ->
        val doc = if (raw is TextDoc && raw.blocks.isEmpty())
            runCatching { comic(file, fallbackTitle) }.getOrNull()?.let { pages ->
                if (pages.count > 0) { raw.close(); pages } else { pages.close(); raw }
            } ?: raw
        else raw
        if (doc is TextDoc) breakUp(doc) else doc
    }

    /** A converted file may arrive as .txt under an old extension: recognise clean UTF-8/ASCII without trusting it. */
    private fun looksLikeText(head: ByteArray): Boolean {
        if (head.isEmpty()) return false
        val sample = head.copyOf(minOf(head.size, 2048))
        if (sample.any { it == 0.toByte() }) return false
        val printable = sample.count { b ->
            val v = b.toInt() and 0xff
            v == 0x0a || v == 0x0d || v == 0x09 || v >= 0x20
        }
        return printable.toDouble() / sample.size > 0.90
    }

    private val SENTENCE_END = Regex("(?<=[.!?…”\"’)])\\s+")

    /** Very long paragraphs (some ebooks keep a whole scene in one) are cut at sentence ends into readable pieces. */
    fun breakUp(d: TextDoc): TextDoc {
        val out = ArrayList<Block>(d.blocks.size + 64)
        val at = IntArray(d.blocks.size + 1)
        d.blocks.forEachIndexed { i, b ->
            at[i] = out.size
            if (b.kind != 0 || b.text.length <= 700) { out += b; return@forEachIndexed }
            val cur = StringBuilder()
            var first = true
            for (sent in b.text.split(SENTENCE_END)) {
                if (cur.length >= 420) { out += Block(0, cur.toString().trim(), cont = !first); first = false; cur.setLength(0) }
                cur.append(sent).append(' ')
            }
            if (cur.isNotBlank()) out += Block(0, cur.toString().trim(), cont = !first)
        }
        at[d.blocks.size] = out.size
        return TextDoc(d.title, out, d.chapters.map { it.first to at[it.second.coerceIn(0, d.blocks.size)] }, d.picture, d.close)
    }

    private fun openRaw(file: File, ext: String, fallbackTitle: String): BookDoc? {
        val head = file.inputStream().use { it.readNBytes(4096) }
        return when {
            head.size >= 4 && String(head, 0, 4, Charsets.ISO_8859_1) == "%PDF" -> pdf(file, fallbackTitle)
            head.size >= 2 && head[0] == 'P'.code.toByte() && head[1] == 'K'.code.toByte() ->
                if (ZipFile(file).use { it.getEntry("META-INF/container.xml") != null }) epub(file, fallbackTitle) else comic(file, fallbackTitle)
            ext in setOf("mobi", "azw", "azw3", "prc") -> Mobi.open(file, fallbackTitle)
            ext == "fb2" -> fb2(file, fallbackTitle)
            ext == "txt" || looksLikeText(head) -> txt(file, fallbackTitle)
            else -> null
        }
    }

    // ---- txt
    fun txt(file: File, title: String): TextDoc {
        val text = file.readText(Charsets.UTF_8)
        val blocks = text.replace("\r", "").split(Regex("\n\\s*\n")).map { it.replace("\n", " ").trim() }.filter { it.isNotEmpty() }.map { Block(0, it) }
        return TextDoc(title, blocks, emptyList(), picture = { null })
    }

    // ---- pdf (Android's own renderer)
    fun pdf(file: File, title: String): PageDoc {
        val pfd = ParcelFileDescriptor.open(file, ParcelFileDescriptor.MODE_READ_ONLY)
        val r = try { PdfRenderer(pfd) } catch (e: Exception) { pfd.close(); throw e }   // damaged or password-protected
        return PageDoc(title, r.pageCount, { i, width ->
            pdfLock.withLock {
                runCatching {   // a damaged page, or the book closed while this one was waiting its turn
                    r.openPage(i).use { p ->
                        val h = (width.toFloat() * p.height / p.width).toInt().coerceAtLeast(1)
                        Bitmap.createBitmap(width, h, Bitmap.Config.ARGB_8888).also {
                            it.eraseColor(android.graphics.Color.WHITE)
                            p.render(it, null, null, PdfRenderer.Page.RENDER_MODE_FOR_DISPLAY)
                        }
                    }
                }.getOrNull()
            }
        }, { runCatching { r.close(); pfd.close() } })
    }

    // ---- comic archives (cbz, zip of pictures)
    fun comic(file: File, title: String): PageDoc {
        val zip = ZipFile(file)
        val names = zip.entries().asSequence().filter { !it.isDirectory && it.name.substringAfterLast('.').lowercase() in IMG }.map { it.name }
            .map { it to natural(it) }.toList().sortedBy { it.second }.map { it.first }
        return PageDoc(title, names.size, { i, width ->
            runCatching {
                val name = names.getOrNull(i) ?: return@runCatching null
                val bytes = zip.getInputStream(zip.getEntry(name)).use { it.readBytes() }
                decodeComicPage(bytes, width, name)
            }.onFailure { android.util.Log.w("BookParsers", "Could not read comic page ${names.getOrNull(i)}", it) }.getOrNull()
        }, { runCatching { zip.close() } }).apply {
            raw = { i -> names.getOrNull(i)?.let { n -> zip.getInputStream(zip.getEntry(n)).use { it.readBytes() } } }
        }
    }

    /** One page image fetched on its own (page-by-page manga reading) - same decoder as pages inside a .cbz. */
    fun decodePage(bytes: ByteArray, label: String): Bitmap? = decodeComicPage(bytes, 0, label)

    /**
     * Owner report 2026-11-22: page 1 of a 1440x2046 PNG (named .jpg in the CBZ) still showed
     * "could not be decoded" with the density-scaling decode. Density scaling is fragile on some
     * Android builds and large PNGs, so use the boring, predictable path: read the dimensions with
     * `inJustDecodeBounds`, pick a power-of-two `inSampleSize`, and turn density scaling OFF.
     * A second, smaller RGB_565 attempt and a stream decode cover decoder/OOM quirks.
     */
    private fun decodeComicPage(bytes: ByteArray, width: Int, label: String): Bitmap? {
        if (bytes.isEmpty()) return null
        val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
        BitmapFactory.decodeByteArray(bytes, 0, bytes.size, bounds)
        val w = bounds.outWidth
        val h = bounds.outHeight
        if (w <= 0 || h <= 0) {
            android.util.Log.w("BookParsers", "No image bounds for $label (${bounds.outMimeType}, ${bytes.size} bytes)")
            return null
        }
        // 2026-11-23 (owner: "the manga are a bit low quality ... don't half resolution"): this used to cap the LONG
        // side at 1200 px, so every 1080x1535 page was halved to 540x767 and stretched back up. Now pages always
        // decode at their full, original resolution; only a giant scan over ~16 MP (64 MB of pixels, too big to draw)
        // is reduced. `width` is no longer used for scaling.
        var sample = 1
        while (sample < 32 && (w / sample).toLong() * (h / sample) > 16_000_000L) sample *= 2
        fun options(s: Int, config: Bitmap.Config) = BitmapFactory.Options().apply {
            inSampleSize = s
            inPreferredConfig = config
            inScaled = false
        }
        val first = BitmapFactory.decodeByteArray(bytes, 0, bytes.size, options(sample, Bitmap.Config.ARGB_8888))
        if (first != null) return first
        val smaller = (sample * 2).coerceAtMost(64)
        return BitmapFactory.decodeByteArray(bytes, 0, bytes.size, options(smaller, Bitmap.Config.RGB_565))
            ?: BitmapFactory.decodeStream(ByteArrayInputStream(bytes), null, options(smaller, Bitmap.Config.ARGB_8888))
            ?: run {
                android.util.Log.w("BookParsers", "All decode attempts failed for $label (${bounds.outMimeType}, ${w}x${h}, ${bytes.size} bytes)")
                null
            }
    }

    private val IMG = setOf("jpg", "jpeg", "png", "gif", "webp", "bmp")
    private val DIGITS = Regex("\\d+")
    private fun natural(s: String) = s.lowercase().replace(DIGITS) { it.value.padStart(8, '0') }

    // Owner report 2026-11-22: reading the Voyager Golden Record epub crashed while scrolling to an image.
    // Its 72 scans are up to 6960x7402 — ~196 MB of pixels each when decoded as ARGB_8888. The reader shows
    // them at screen width, so decode at a bounded sample size instead of full resolution.
    private const val EPUB_IMAGE_MAX_PX = 1100

    private fun decodeScaledZipImage(zip: ZipFile, path: String): Bitmap? = runCatching {
        val e = zip.getEntry(path) ?: return@runCatching null
        val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
        zip.getInputStream(e).use { BitmapFactory.decodeStream(it, null, bounds) }
        if (bounds.outWidth <= 0 || bounds.outHeight <= 0) return@runCatching null
        var sample = 1
        while (sample < 64 && maxOf(bounds.outWidth, bounds.outHeight) / sample > EPUB_IMAGE_MAX_PX) sample *= 2
        val opts = BitmapFactory.Options().apply {
            inSampleSize = sample
            inPreferredConfig = Bitmap.Config.ARGB_8888
        }
        zip.getInputStream(e).use { BitmapFactory.decodeStream(it, null, opts) }
    }.onFailure { android.util.Log.w("BookParsers", "Could not decode epub image $path", it) }.getOrNull()

    // ---- epub
    fun epub(file: File, fallbackTitle: String): TextDoc {
        val zip = ZipFile(file)
        return try { epub(zip, fallbackTitle) } catch (e: Exception) { zip.close(); throw e }
    }

    /** A link inside an epub: percent-encoded, but a "+" is just a plus (URLDecoder alone turns it into a space). */
    internal fun decodeHref(part: String): String =
        runCatching { java.net.URLDecoder.decode(part.replace("+", "%2B"), "UTF-8") }.getOrDefault(part)

    private fun epub(zip: ZipFile, fallbackTitle: String): TextDoc {
        fun text(path: String) = zip.getEntry(path)?.let { e -> zip.getInputStream(e).use { String(it.readBytes(), Charsets.UTF_8) } }
        val container = text("META-INF/container.xml") ?: error("not an epub")
        val opfPath = Regex("full-path=\"([^\"]+)\"").find(container)?.groupValues?.get(1) ?: error("no package file")
        val base = opfPath.substringBeforeLast('/', "")
        fun resolve(from: String, href: String): String {
            val dir = from.substringBeforeLast('/', "")
            val parts = ArrayList<String>()
            (if (href.startsWith("/")) href.removePrefix("/") else if (dir.isEmpty()) href else "$dir/$href").substringBefore('#').split('/').forEach {
                if (it == "..") { if (parts.isNotEmpty()) parts.removeAt(parts.size - 1) } else if (it != ".") parts.add(decodeHref(it))
            }
            return parts.joinToString("/")
        }
        val manifest = HashMap<String, Triple<String, String, String>>()   // id -> (href, type, properties)
        val spine = ArrayList<String>()
        var title = fallbackTitle
        val xp = XmlPullParserFactory.newInstance().newPullParser()
        xp.setInput(StringReader(text(opfPath) ?: error("no package file")))
        var ev = xp.eventType
        while (ev != XmlPullParser.END_DOCUMENT) {
            if (ev == XmlPullParser.START_TAG) when (xp.name) {
                "item" -> manifest[xp.getAttributeValue(null, "id")] = Triple(xp.getAttributeValue(null, "href") ?: "", xp.getAttributeValue(null, "media-type") ?: "", xp.getAttributeValue(null, "properties") ?: "")
                "itemref" -> spine += xp.getAttributeValue(null, "idref")
                "title" -> if (title == fallbackTitle) runCatching { title = xp.nextText().trim().ifBlank { fallbackTitle } }
            }
            ev = xp.next()
        }
        // chapter names from the contents file (epub3 nav or epub2 ncx)
        val names = HashMap<String, String>()
        val nav = manifest.values.firstOrNull { it.third.contains("nav") }
        val ncx = manifest.values.firstOrNull { it.second == "application/x-dtbncx+xml" }
        if (nav != null) {
            val p = resolve(opfPath, nav.first)
            Regex("<a[^>]*href=\"([^\"]+)\"[^>]*>(.*?)</a>", RegexOption.DOT_MATCHES_ALL).findAll(text(p).orEmpty()).forEach {
                names.putIfAbsent(resolve(p, it.groupValues[1]), Html.fromHtml(it.groupValues[2], Html.FROM_HTML_MODE_COMPACT).toString().trim())
            }
        } else if (ncx != null) {
            val p = resolve(opfPath, ncx.first)
            Regex("<navLabel>\\s*<text>(.*?)</text>.*?<content[^>]*src=\"([^\"]+)\"", RegexOption.DOT_MATCHES_ALL).findAll(text(p).orEmpty()).forEach {
                names.putIfAbsent(resolve(p, it.groupValues[2]), Html.fromHtml(it.groupValues[1], Html.FROM_HTML_MODE_COMPACT).toString().trim())
            }
        }
        val blocks = ArrayList<Block>()
        val chapters = ArrayList<Pair<String, Int>>()
        spine.forEachIndexed { n, idref ->
            val item = manifest[idref] ?: return@forEachIndexed
            if (!item.second.contains("html")) return@forEachIndexed
            val path = resolve(opfPath, item.first)
            val html = text(path) ?: return@forEachIndexed
            chapters += (names[path] ?: "Section ${n + 1}") to blocks.size
            blocks += htmlBlocks(html) { src -> resolve(path, src) }
        }
        return TextDoc(title, blocks, chapters,
            picture = { path -> decodeScaledZipImage(zip, path) },
            close = { runCatching { zip.close() } })
    }

    // Markers that must survive Html.fromHtml: it collapses every run of whitespace (newlines included) into one space,
    // and its TagSoup parser silently drops control characters (\u0001 etc.), so they are private-use characters instead.
    private const val PARA = ''   // paragraph break
    private const val HEAD = ''   // the piece after it is a heading
    private const val PIC = ''    // the piece after it is a picture path

    private val DROPPED = Regex("(?is)<(script|style|svg)[^>]*>.*?</\\1>")
    private val TAG_OR_TEXT = Regex("<[^>]*>|[^<]+")
    private val BLANK_LINE = Regex("\\n[ \\t\\r]*\\n")
    private val IMG_TAG = Regex("(?is)<img[^>]*?(?:src|href)=\"([^\"]+)\"[^>]*>")
    private val IMAGE_TAG = Regex("(?is)<image[^>]*?href=\"([^\"]+)\"[^>]*>")
    private val HEADING_OPEN = Regex("(?is)<h[1-6][^>]*>")
    private val HEADING_CLOSE = Regex("(?is)</h[1-6]>")
    private val BREAK_TAG = Regex("(?is)</?(p|div|li|tr|blockquote|section|br)[^>]*>")
    private val PIECE_END = Regex("$PARA|\\n\\s*\\n")
    private val LINE_WRAP = Regex("\\s*\\n\\s*")

    /** Chapter html -> paragraphs, headings and pictures (everything else is dropped). */
    fun htmlBlocks(html: String, pic: (String) -> String): List<Block> {
        var body = html.substringAfter("<body", html).substringAfter('>', html).substringBeforeLast("</body>")
        // many covers are a photo inside a drawing: keep the photo, drop the drawing
        body = body.replace(DROPPED) { m -> if (m.groupValues[1].equals("svg", true)) IMAGE_TAG.findAll(m.value).joinToString("") { it.value } else " " }
        // Some books keep a whole chapter in one tag and mark paragraphs only with blank lines in the text itself.
        body = body.replace(TAG_OR_TEXT) { m -> if (m.value.startsWith("<")) m.value else m.value.replace(BLANK_LINE, "$PARA") }
        body = body.replace(IMG_TAG) { "$PARA$PIC" + pic(it.groupValues[1]) + "$PARA" }
        body = body.replace(IMAGE_TAG) { "$PARA$PIC" + pic(it.groupValues[1]) + "$PARA" }
        body = body.replace(HEADING_OPEN, "$PARA$HEAD").replace(HEADING_CLOSE, "$PARA")
        body = body.replace(BREAK_TAG, "$PARA")
        val plain = Html.fromHtml(body, Html.FROM_HTML_MODE_COMPACT).toString().replace(' ', ' ')
        return plain.replace("\r", "").split(PIECE_END).map { it.replace(LINE_WRAP, " ").trim() }.filter { it.isNotEmpty() }
            .map { s ->
                when {
                    s.startsWith(PIC) -> Block(2, s.drop(1).trim())
                    s.startsWith(HEAD) -> Block(1, s.drop(1).trim())
                    else -> Block(0, s)
                }
            }.filter { it.kind == 2 || it.text.isNotEmpty() }
    }

    // ---- fb2
    private val SPACES = Regex("\\s+")

    fun fb2(file: File, fallbackTitle: String): TextDoc = file.inputStream().buffered().use { fb2(it, fallbackTitle) }

    private fun fb2(input: java.io.InputStream, fallbackTitle: String): TextDoc {
        val xp = XmlPullParserFactory.newInstance().newPullParser()
        xp.setInput(input, null)
        val blocks = ArrayList<Block>()
        val chapters = ArrayList<Pair<String, Int>>()
        val images = HashMap<String, ByteArray>()
        var title = fallbackTitle
        var inTitle = false
        var inBinary: String? = null
        val para = StringBuilder()
        fun flush(kind: Int) { val s = para.toString().replace(SPACES, " ").trim(); para.setLength(0); if (s.isNotEmpty()) blocks += Block(kind, s) }
        var ev = xp.eventType
        var depthTitleInfo = false
        while (ev != XmlPullParser.END_DOCUMENT) {
            when (ev) {
                XmlPullParser.START_TAG -> when (xp.name) {
                    "title-info" -> depthTitleInfo = true
                    "book-title" -> if (depthTitleInfo) title = xp.nextText().trim().ifBlank { fallbackTitle }
                    "title" -> inTitle = true
                    "binary" -> inBinary = xp.getAttributeValue(null, "id")
                    "image" -> { val href = xp.getAttributeValue(null, "href") ?: xp.getAttributeValue("http://www.w3.org/1999/xlink", "href"); if (href != null) blocks += Block(2, href.removePrefix("#")) }
                    "empty-line" -> {}
                }
                XmlPullParser.TEXT -> if (inBinary != null) { images[inBinary!!] = Base64.decode(xp.text.trim(), Base64.DEFAULT) } else para.append(xp.text)
                XmlPullParser.END_TAG -> when (xp.name) {
                    "title-info" -> depthTitleInfo = false
                    "p", "v", "subtitle", "text-author" -> flush(if (inTitle) 1 else 0)
                    "title" -> { flush(1); inTitle = false; blocks.lastOrNull { it.kind == 1 }?.let { chapters += it.text.take(80) to (blocks.size - 1) } }
                    "binary" -> inBinary = null
                }
            }
            ev = xp.next()
        }
        return TextDoc(title, blocks, chapters, picture = { id -> images[id]?.let { BitmapFactory.decodeByteArray(it, 0, it.size) } })
    }
}
