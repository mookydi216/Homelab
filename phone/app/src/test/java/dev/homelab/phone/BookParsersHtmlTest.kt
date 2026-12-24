package dev.homelab.phone

import android.text.Html
import org.junit.Assert.assertEquals
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/** Runs the real android.text.Html (TagSoup + HtmlToSpannedConverter) under Robolectric. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = android.app.Application::class)
class BookParsersHtmlTest {
    private fun blocks(html: String) = BookParsers.htmlBlocks(html) { "img/$it" }

    /** Why htmlBlocks can't rely on newlines or control characters as markers. */
    @Test fun fromHtmlCollapsesNewlinesAndDropsControlChars() {
        assertEquals("One. Two.\n", Html.fromHtml("<div>One.\n\nTwo.</div>", Html.FROM_HTML_MODE_COMPACT).toString())
        assertEquals("AB\n", Html.fromHtml("<div>A\u0001B</div>", Html.FROM_HTML_MODE_COMPACT).toString())
        assertEquals("AB\n", Html.fromHtml("<div>AB</div>", Html.FROM_HTML_MODE_COMPACT).toString())
    }

    @Test fun perParagraphTagsSplit() {
        val b = blocks("<html><body><h1 class=\"c\">Chapter <i>1</i></h1>\n  <p>First one.</p>\n  <p>Second one.</p><p class=\"x\">Third\nline wrapped.</p></body></html>")
        assertEquals(listOf(Block(1, "Chapter 1"), Block(0, "First one."), Block(0, "Second one."), Block(0, "Third line wrapped.")), b)
    }

    @Test fun blankLineParagraphsInsideOneWrapper() {
        val b = blocks("<html><body><div>Paragraph one sentence.\n\nParagraph two sentence.\r\n \r\nThree <b>bold</b>.</div></body></html>")
        assertEquals(listOf(Block(0, "Paragraph one sentence."), Block(0, "Paragraph two sentence."), Block(0, "Three bold.")), b)
    }

    @Test fun picturesAndBreaks() {
        val b = blocks("<body><p>Before<br/>after &amp; more&nbsp;text</p><img alt=\"x\" src=\"a.jpg\"/><p>End.</p></body>")
        assertEquals(listOf(Block(0, "Before"), Block(0, "after & more text"), Block(2, "img/a.jpg"), Block(0, "End.")), b)
    }

    /** Cover pages are often a photo inside an svg drawing; the drawing's own text and shapes are not part of the book. */
    @Test fun aPhotoInsideADrawingIsKept() {
        val b = blocks("""<body><svg viewBox="0 0 1 1"><title>x</title><image width="1" xlink:href="cover.jpg"/></svg><p>One.</p><svg><path d="M0"/></svg><p>Two.</p></body>""")
        assertEquals(listOf(2 to "img/cover.jpg", 0 to "One.", 0 to "Two."), b.map { it.kind to it.text })
    }

    @Test fun uprightPhotosAreTurned() {
        assertEquals(listOf(0, 0, 180, 90, 270), listOf(0, 1, 3, 6, 8).map(::degreesToTurn))
    }
}
