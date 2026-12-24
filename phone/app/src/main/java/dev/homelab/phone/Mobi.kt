package dev.homelab.phone

import android.graphics.BitmapFactory
import java.io.ByteArrayOutputStream
import java.io.File
import java.io.RandomAccessFile

/**
 * Kindle books (mobi, azw, azw3 / KF8) read natively: PalmDOC and HUFF/CDIC compression. Copy-protected (DRM) files
 * return null, and the reader then offers the web reader instead.
 */
object Mobi {
    private fun u16(b: ByteArray, o: Int) = ((b[o].toInt() and 255) shl 8) or (b[o + 1].toInt() and 255)
    private fun u32(b: ByteArray, o: Int) = (u16(b, o).toLong() shl 16 or u16(b, o + 2).toLong()).toInt()

    private fun u32l(b: ByteArray, o: Int) = u32(b, o).toLong() and 0xffffffffL

    /** HUFF/CDIC compression (the other kind Kindle files use): one code table (HUFF) plus phrase dictionaries (CDIC). */
    class Huff(huff: ByteArray, cdics: List<ByteArray>) {
        private val len = IntArray(256); private val term = BooleanArray(256); private val max1 = LongArray(256)
        private val minCode = LongArray(33); private val maxCode = LongArray(33)
        private val slices = ArrayList<ByteArray?>(); private val done = ArrayList<Boolean>()

        init {
            val off1 = u32(huff, 8); val off2 = u32(huff, 12)
            for (i in 0 until 256) {
                val v = u32l(huff, off1 + i * 4)
                val cl = (v and 0x1f).toInt()
                len[i] = cl; term[i] = (v and 0x80) != 0L
                max1[i] = (((v shr 8) + 1) shl (32 - cl)) - 1
            }
            for (cl in 1..32) {
                minCode[cl] = u32l(huff, off2 + (cl - 1) * 8) shl (32 - cl)
                maxCode[cl] = ((u32l(huff, off2 + (cl - 1) * 8 + 4) + 1) shl (32 - cl)) - 1
            }
            for (cd in cdics) {
                val phrases = u32(cd, 8); val bits = u32(cd, 12)
                val n = minOf(1 shl bits, phrases - slices.size)
                for (i in 0 until n) {
                    val o = u16(cd, 16 + i * 2)
                    val bl = u16(cd, 16 + o)
                    slices += cd.copyOfRange(18 + o, 18 + o + (bl and 0x7fff)); done += (bl and 0x8000) != 0
                }
            }
        }

        fun unpack(src: ByteArray, end: Int = src.size): ByteArray {
            val data = src.copyOf(end + 8)
            val out = ByteArrayOutputStream(end * 4)
            var bitsLeft = end * 8
            var pos = 0
            fun q(p: Int): Long { var x = 0L; for (k in 0 until 8) x = (x shl 8) or (data[p + k].toLong() and 255); return x }
            var x = q(0); var n = 32
            while (true) {
                if (n <= 0) { pos += 4; if (pos + 8 > data.size) break; x = q(pos); n += 32 }
                val code = (x ushr n) and 0xffffffffL
                var cl = len[(code ushr 24).toInt()]
                var mc = max1[(code ushr 24).toInt()]
                if (!term[(code ushr 24).toInt()]) {
                    while (cl < 32 && code < minCode[cl]) cl++
                    mc = maxCode[cl]
                }
                n -= cl; bitsLeft -= cl
                if (bitsLeft < 0 || cl == 0) break
                val r = ((mc - code) ushr (32 - cl)).toInt()
                if (r !in slices.indices) break
                if (!done[r]) { done[r] = true; slices[r] = unpack(slices[r]!!) }
                out.write(slices[r]!!)
            }
            return out.toByteArray()
        }
    }

    /** PalmDOC LZ77: literals, runs of 1-8 raw bytes, back-references, and "space + letter" pairs. */
    fun palmDecompress(src: ByteArray, end: Int = src.size): ByteArray {
        var buf = ByteArray(end * 4 + 64)
        var n = 0
        fun put(v: Int) { if (n == buf.size) buf = buf.copyOf(buf.size * 2); buf[n++] = v.toByte() }
        var i = 0
        while (i < end) {
            val c = src[i++].toInt() and 255
            when {
                c == 0 || c in 9..0x7f -> put(c)
                c in 1..8 -> { var k = 0; while (k < c && i < end) { put(src[i++].toInt() and 255); k++ } }
                c >= 0xc0 -> { put(' '.code); put(c xor 0x80) }
                else -> {
                    if (i >= end) break
                    val pair = (c shl 8) or (src[i++].toInt() and 255)
                    val dist = (pair shr 3) and 0x7ff
                    val len = (pair and 7) + 3
                    if (dist == 0 || dist > n) break
                    repeat(len) { put(buf[n - dist].toInt() and 255) }
                }
            }
        }
        return buf.copyOf(n)
    }

    /** Size of the extra data glued to the end of one text record (flags from the MOBI header). */
    fun trailingSize(rec: ByteArray, flags: Int): Int {
        var size = rec.size
        var f = flags shr 1
        while (f != 0) {
            if (f and 1 != 0 && size > 0) {
                var bit = 0; var result = 0; var p = size
                while (p > 0) {
                    val v = rec[p - 1].toInt() and 255
                    result = result or ((v and 0x7f) shl bit)
                    bit += 7; p--
                    if (v and 0x80 != 0 || bit >= 28) break
                }
                size -= result
            }
            f = f shr 1
        }
        if (flags and 1 != 0 && size > 0) size -= (rec[size - 1].toInt() and 3) + 1
        return size.coerceIn(0, rec.size)
    }

    /** kindle:embed:0007?mime=... uses base-32 digits 0-9 A-V. */
    fun embedIndex(s: String): Int = s.toIntOrNull(32) ?: 0

    class Book(val title: String, val html: String, val firstImage: Int, val records: (Int) -> ByteArray?, val kf8: Boolean)

    /** Record [i] of an open file; [offs] = where each record starts, plus the file's end. */
    private fun record(f: RandomAccessFile, offs: IntArray, i: Int): ByteArray? {
        if (i !in 0 until offs.size - 1 || offs[i + 1] < offs[i]) return null
        return ByteArray(offs[i + 1] - offs[i]).also { f.seek(offs[i].toLong()); f.readFully(it) }
    }

    /** Reads the file's records and glues the text back together; null when it is not a plain Kindle book. */
    fun read(file: File): Book? = RandomAccessFile(file, "r").use { f ->
        val head = ByteArray(78); f.readFully(head)
        val count = u16(head, 76)
        if (count < 2) return null
        val table = ByteArray(count * 8); f.readFully(table)
        val offs = IntArray(count + 1) { if (it < count) u32(table, it * 8) else f.length().toInt() }
        fun rec(i: Int) = record(f, offs, i)
        // a combined file keeps the old mobi first, then a BOUNDARY record, then the KF8 book: read the new one
        var base = 0
        for (i in 1 until count) { if (offs[i + 1] - offs[i] == 8 && rec(i)?.toString(Charsets.ISO_8859_1) == "BOUNDARY") { base = i + 1; break } }
        val r0 = rec(base) ?: return null
        if (r0.size < 24 || String(r0, 16, 4, Charsets.ISO_8859_1) != "MOBI") return null
        val compression = u16(r0, 0)
        if (compression != 1 && compression != 2 && compression != 17480) return null
        if (u16(r0, 12) != 0) return null                                   // encrypted
        val textRecords = u16(r0, 8)
        val hlen = u32(r0, 20)
        val utf8 = u32(r0, 28) == 65001
        val firstImage = if (r0.size >= 112) u32(r0, 108) else -1
        val flags = if (hlen >= 228 && r0.size >= 244) u16(r0, 242) else 0
        val version = u32(r0, 36)
        val huff = if (compression == 17480) {
            val at = u32(r0, 112); val num = u32(r0, 116)
            val first = listOf(base + at, at).firstOrNull { rec(it)?.let { r -> r.size > 8 && String(r, 0, 4, Charsets.ISO_8859_1) == "HUFF" } == true } ?: return null
            Huff(rec(first)!!, (1 until num).mapNotNull { rec(first + it) })
        } else null
        val text = ByteArrayOutputStream()
        for (i in 1..textRecords) {
            val r = rec(base + i) ?: break
            val end = trailingSize(r, flags)
            text.write(when { huff != null -> huff.unpack(r, end); compression == 2 -> palmDecompress(r, end); else -> r.copyOf(end) })
        }
        var title = ""
        val no = u32(r0, 84); val nl = u32(r0, 88)
        if (no > 0 && nl > 0 && no + nl <= r0.size) title = String(r0, no, nl, if (utf8) Charsets.UTF_8 else charset("windows-1252"))
        val html = String(text.toByteArray(), if (utf8) Charsets.UTF_8 else charset("windows-1252"))
        // pictures are read while the book is on screen, long after `f` is closed: open the file again for each
        Book(title, html, firstImage, { i -> RandomAccessFile(file, "r").use { g -> record(g, offs, i) } }, version >= 8 || base > 0)
    }

    private fun imageRecord(book: Book, n: Int): ByteArray? {
        val i = book.firstImage + n - 1
        if (book.firstImage < 0 || n < 1) return null
        return book.records(i)
    }

    /** KF8 files concatenate XHTML skeletons with loose chapter records between them. Strip only
     *  real `<head>` sections (the old `<head[^>]*>` also matched `<header>` and ate whole chapters)
     *  and drop the bare-CSS flow records after the last `</html>`. */
    internal fun cleanFlowHtml(html: String): String {
        val noHead = html.replace(Regex("(?is)<head(?:\\s[^>]*)?>.*?</head\\s*>"), " ")
        val lastHtml = noHead.lastIndexOf("</html>", ignoreCase = true)
        val scope = if (lastHtml >= 0) noHead.substring(0, lastHtml + 7) else noHead
        return scope.replace(Regex("(?is)</?(?:html|body)[^>]*>"), " ")
    }

    fun open(file: File, fallbackTitle: String): TextDoc? {
        val book = read(file) ?: return null
        var h = cleanFlowHtml(book.html)
        // pictures: old books point at a record number, new ones at kindle:embed:<base32>
        h = h.replace(Regex("(?is)<img[^>]*?recindex=\"0*(\\d+)\"[^>]*>")) { "<img src=\"rec:${it.groupValues[1]}\">" }
        h = h.replace(Regex("(?is)<img[^>]*?src=\"kindle:embed:([0-9A-Va-v]+)[^\"]*\"[^>]*>")) { "<img src=\"rec:${embedIndex(it.groupValues[1].uppercase())}\">" }
        val blocks = BookParsers.htmlBlocks("<body>$h</body>") { it }
        if (blocks.isEmpty()) return null
        val chapters = blocks.mapIndexedNotNull { i, b -> if (b.kind == 1 && b.text.length <= 80) b.text to i else null }
        return TextDoc(book.title.ifBlank { fallbackTitle }, blocks, chapters, picture = { path ->
            runCatching {
                val n = path.removePrefix("rec:").toInt()
                val bytes = imageRecord(book, n) ?: return@runCatching null
                BitmapFactory.decodeByteArray(bytes, 0, bytes.size)
            }.getOrNull()
        })
    }
}
