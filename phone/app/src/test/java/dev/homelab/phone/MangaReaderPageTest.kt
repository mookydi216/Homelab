package dev.homelab.phone

import org.junit.Assert.assertEquals
import org.junit.Test

/** Chapter turns must never render a page index left over from the previous chapter. */
class MangaReaderPageTest {
    @Test fun keepsAPageInsideItsOwnChapter() {
        assertEquals(0, mangaRenderPage(0, 12))
        assertEquals(6, mangaRenderPage(6, 12))
        assertEquals(11, mangaRenderPage(11, 12))
    }

    @Test fun keepsAnOldPageIndexInsideTheNewChapter() {
        // Owner report 2026-11-28: "Page 1 could not be decoded" on next AND previous chapter.
        assertEquals(7, mangaRenderPage(19, 8))
        assertEquals(7, mangaRenderPage(30, 8))
    }

    @Test fun anEmptyOrUnknownChapterHasNoValidPage() {
        assertEquals(0, mangaRenderPage(5, 0))
        assertEquals(0, mangaRenderPage(-3, 4))
    }

    @Test fun nextChapterComesFromTheCachedShelfWhenTheReaderListIsEmpty() {
        fun ch(iid: String, n: String) = org.json.JSONObject().put("iid", iid).put("chapter", n)
        val shelf = org.json.JSONObject().put("series", org.json.JSONArray()
            .put(org.json.JSONObject().put("title", "A").put("items", org.json.JSONArray().put(ch("a1", "1")).put(ch("a2", "2"))))
            .put(org.json.JSONObject().put("title", "B").put("items", org.json.JSONArray().put(ch("b1", "1")).put(ch("b2", "2")).put(ch("b3", "3")))))
        assertEquals("b3", adjacentFromShelf(shelf, "b2", forward = true)?.optString("iid"))   // the right series, not A's chapter 2
        assertEquals("b1", adjacentFromShelf(shelf, "b2", forward = false)?.optString("iid"))
        org.junit.Assert.assertNull(adjacentFromShelf(shelf, "a2", forward = true))          // last saved chapter: back to the list
        org.junit.Assert.assertNull(adjacentFromShelf(shelf, "zzz", forward = true))
        org.junit.Assert.assertNull(adjacentFromShelf(null, "a1", forward = true))
    }

    // Owner report 2026-12-19: page 2's picture stayed on screen under "7 / 20".
    @Test fun aPageNeverGetsAnotherPagesPicture() {
        val s = PageShelf<String>(100) { 10 }
        s.put(1, "two", 1)
        org.junit.Assert.assertNull(s[6])
        s.put(6, "seven", 6)
        assertEquals("seven", s[6])
        org.junit.Assert.assertNull(s[1])          // far away: let go
    }

    @Test fun keepsTheNeighboursWithinTheMemoryLimit() {
        val s = PageShelf<String>(20) { 10 }
        s.put(4, "e", 4); s.put(5, "f", 4); s.put(3, "d", 4)
        assertEquals(setOf(4, 5), s.pages())       // the next page matters more than the previous one
        val big = PageShelf<String>(5) { 10 }
        big.put(4, "e", 4); big.put(5, "f", 4)
        assertEquals(setOf(4), big.pages())        // the page being read always stays
    }

    @Test fun pagesFarAwayAreLetGo() {
        assertEquals(setOf(1, 2, 14), mangaStalePages(setOf(1, 2, 5, 7, 9, 13, 14), 7))
    }
}
