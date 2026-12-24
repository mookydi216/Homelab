package dev.homelab.phone

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import java.io.File

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = android.app.Application::class)
class MobiTest {
    @Test
    fun palmDecompressLiteralsRunsAndBackReferences() {
        // "hello " literals, then a back-reference: distance 6, length 5 -> "hello"
        val pair = (6 shl 3) or (5 - 3)
        val src = "hello ".toByteArray() + byteArrayOf((0x80 or (pair shr 8)).toByte(), (pair and 255).toByte()) +
            byteArrayOf(0xC0.toByte())
        // the last byte 0xC0 xor 0x80 = 0x40 '@' preceded by a space
        assertEquals("hello hello @", String(Mobi.palmDecompress(src)))
    }

    @Test
    fun rawRunCopiesTheNextBytes() {
        assertEquals("abc", String(Mobi.palmDecompress(byteArrayOf(3, 'a'.code.toByte(), 'b'.code.toByte(), 'c'.code.toByte()))))
    }

    @Test
    fun trailingEntriesAreCut() {
        // one trailing entry (flag bit 1) of total size 3 (varint byte 0x83 counts itself), plus data
        val rec = "text".toByteArray() + byteArrayOf(9, 9, 0x83.toByte())
        assertEquals(4, Mobi.trailingSize(rec, 2))
        // multibyte overlap (bit 0): last byte & 3 = 1 -> drop 2 bytes
        assertEquals(3, Mobi.trailingSize("abcd".toByteArray().let { it.copyOf(5).also { b -> b[3] = 'x'.code.toByte(); b[4] = 1 } }, 1))
    }

    @Test
    fun embedIndexIsBase32() {
        assertEquals(32, Mobi.embedIndex("10"))
        assertEquals(31, Mobi.embedIndex("0V"))
    }

    @Test
    fun headStripDoesNotEatHeader() {
        val cleaned = Mobi.cleanFlowHtml("<html><head><style>x</style></head><body><header aid=\"3Q282\">Chapter 2</header><p>Body two</p></body></html>")
        assertTrue(cleaned.contains("<header aid=\"3Q282\">Chapter 2</header>"))
        assertTrue(cleaned.contains("Body two"))
        assertFalse(cleaned.contains("<style>"))
    }

    @Test
    fun kf8CssFlowIsNotVisibleText() {
        val kf8 = "<html><head aid=\"1\"><link rel=\"stylesheet\" href=\"kindle:flow:0001?mime=text/css\"></head>" +
            "<body><h1>Begin Reading</h1><p>The real story.</p></body></html>" +
            "<html><head aid=\"2\"><header aid=\"3Q282\">Chapter 2</header><body><p>More story.</p></body></html>" +
            ".ach { display: block; font-size: 1em } .toc { list-style-type: none }@page { margin-bottom: 5pt }"
        val cleaned = Mobi.cleanFlowHtml(kf8)
        assertTrue(cleaned.contains("The real story."))
        assertTrue("More story. cleaned=$cleaned", cleaned.contains("More story."))
        assertFalse(cleaned.contains(".ach"))
        assertFalse(cleaned.contains("@page"))
        assertFalse(cleaned.contains("kindle:flow"))
    }

    @Test
    fun realMickey7KeepsTheNovel() {
        val book = File("/home/user/Books").walkTopDown().firstOrNull {
            it.isFile && it.name.startsWith("Mickey7") && it.extension.equals("azw3", true)
        }
        assumeTrue("real Mickey7 book not present", book != null)
        val raw = Mobi.read(book!!)
        assertNotNull("Mobi.read returned null", raw)
        assertTrue("clean length=${Mobi.cleanFlowHtml(raw!!.html).length} raw=${raw.html.length}", Mobi.cleanFlowHtml(raw.html).length > 100_000)
        val doc = Mobi.open(book!!, "Mickey7")
        assertNotNull(doc)
        assertTrue("only ${doc!!.blocks.size} blocks", doc.blocks.size > 100)
        assertFalse(doc.blocks.any { it.text.contains(".ach {") || it.text.contains("@page {") })
        assertTrue(doc.blocks.any { it.text.length > 200 })
    }
}
