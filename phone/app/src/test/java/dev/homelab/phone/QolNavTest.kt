package dev.homelab.phone

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** Owner picks 2026-12-22: recent searches, recently opened, and the peek on held tiles. */
class QolNavTest {
    @Test fun aLongerSearchReplacesTheHalfTypedOne() {
        assertEquals(listOf("naruto", "bleach"), mergeRecent(listOf("nar", "bleach"), "naruto"))
        assertEquals(listOf("Bleach", "naruto"), mergeRecent(listOf("naruto", "bleach"), "Bleach"))
        assertEquals(listOf("naruto"), mergeRecent(listOf("naruto"), " n "))
        assertEquals(8, (1..20).fold(emptyList<String>()) { l, i -> mergeRecent(l, "query $i x") }.size)
    }

    @Test fun recentlyOpenedKeepsOneEntryPerPage() {
        val a = mergeOpened(emptyList(), "Solo", "mangadetail/s/1")
        val b = mergeOpened(mergeOpened(a, "Files", "files/s"), "Solo\nLeveling", "mangadetail/s/1")
        assertEquals(listOf("Solo Leveling", "Files"), b.map { it.label })
        assertEquals(b, mergeOpened(b, "", "x"))
    }

    @Test fun aTilePeeksOnlyAtItsOwnKind() {
        assertTrue(peekMatches("Movies", "movies/s"))
        assertTrue(peekMatches("Books", "read/s/books/abc"))
        assertFalse(peekMatches("Books", "read/s/manga/abc?series=1"))
        assertTrue(peekMatches("Manga", "read/s/manga/abc?series=1"))
        assertFalse(peekMatches("Files", "read/s/books/abc"))
    }
}
