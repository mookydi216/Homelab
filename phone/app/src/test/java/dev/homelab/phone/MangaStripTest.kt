package dev.homelab.phone

import android.graphics.*
import kotlinx.coroutines.runBlocking
import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class MangaStripTest {
    @Test fun slicesCoverThePageOnce() {
        for (h in listOf(1, 900, 1600, 2399, 2400, 15466, 30000)) {
            val s = slicesOf(3, h); assertEquals(0, s.first().top); assertEquals(h, s.last().bottom)
            s.zipWithNext { a, b -> assertEquals(a.bottom, b.top) }; assertTrue("$h", s.all { it.bottom - it.top <= SLICE_ROWS * 3 / 2 }); assertEquals(s.size, s.map { it.key }.toSet().size)
        }
        // neighbours share an edge at any width and zoom: the heights add up to the whole page, with no line in between
        val s = slicesOf(0, 15466); for (w in listOf(1080f, 923f, 1080f * 1.37f)) assertEquals(stripEdge(15466, 800, w), s.sumOf { stripEdge(it.bottom, 800, w) - stripEdge(it.top, 800, w) })
    }

    @Test fun stripOrPages() {
        assertTrue(looksLikeStrip(listOf(800 to 15466, 800 to 9000, 800 to 1200))); assertTrue(looksLikeStrip(listOf(800 to 2400, 800 to 900)))
        assertFalse(looksLikeStrip(listOf(1080 to 1535, 1080 to 1535, 2160 to 1535))); assertFalse(looksLikeStrip(emptyList())); assertFalse(looksLikeStrip(listOf(0 to 0)))
    }

    @Test fun aTallPageKeepsItsFullSize() = runBlocking {
        val src = Bitmap.createBitmap(600, 5000, Bitmap.Config.ARGB_8888); Canvas(src).apply { drawColor(Color.RED); drawRect(0f, 3200f, 600f, 5000f, Paint().apply { color = Color.BLUE }) }
        val png = java.io.ByteArrayOutputStream().also { src.compress(Bitmap.CompressFormat.PNG, 100, it) }.toByteArray()
        for (stored in listOf(true, false)) {        // from the file, and from an already drawn page (PDF)
            val doc = PageDoc("", 1, { _, _ -> src }, {}).apply { if (stored) raw = { png } }
            val p = StripPages(doc, 1080); p.measure(0); assertEquals(600 to 5000, p.sizes[0])
            val got = slicesOf(0, 5000).map { p.load(it)!! }; assertEquals(5000, got.sumOf { it.height }); assertTrue(got.all { it.width == 600 })
            assertEquals(Color.RED, got.first().getPixel(300, 10)); assertEquals(Color.BLUE, got.last().getPixel(300, got.last().height - 5)); p.close()
        }
        val broken = StripPages(PageDoc("", 1, { _, _ -> null }, {}).apply { raw = { null } }, 1080); broken.measure(0); assertTrue(broken.failed[0] == true)
    }

    @Test fun theModeAndThePlaceAreRemembered() {
        val ctx = org.robolectric.RuntimeEnvironment.getApplication()
        assertNull(MangaNav.seriesStrip(ctx, "s")); MangaNav.rememberSeries(ctx, "s", rtl = true); MangaNav.rememberSeries(ctx, "s", strip = false)
        assertEquals(false, MangaNav.seriesStrip(ctx, "s")); assertEquals(true, MangaNav.seriesRtl(ctx, "s"))
        StripPlace.put(ctx, "c", 4, .62f); assertEquals(.62f, StripPlace.get(ctx, "c", 4), .001f); assertEquals(0f, StripPlace.get(ctx, "c", 5), 0f)
    }
}
