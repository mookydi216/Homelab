package dev.homelab.phone

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/** 2026-12-03 (owner): downloaded mangas/books/animes always prefer the offline copy - not only when the storage
 *  kind matches exactly. A download kept as "jf" is found for "movies"/"series"/"anime", a book kept as "books" is
 *  found when asked as "manga", and an audiobook in "music" is found for "audiobook". */
class OfflineFirstTest {
    @Test fun requestedKindComesFirst() {
        assertEquals("jf", offlineKindCandidates("jf").first())
        assertEquals("movies", offlineKindCandidates("movies").first())
        assertEquals("books", offlineKindCandidates("books").first())
        assertEquals("audiobook", offlineKindCandidates("audiobook").first())
    }

    @Test fun videoAliasesShareOnePool() {
        val v = offlineKindCandidates("anime")
        assertTrue(v.contains("anime"))
        assertTrue(v.contains("jf"))
        assertTrue(v.contains("movies"))
        assertTrue(v.contains("series"))
        // all video aliases lead back to the same id, no duplicates
        assertEquals(v.size, v.distinct().size)
    }

    @Test fun booksAndMangaShareTheBookStore() {
        assertEquals(listOf("books"), offlineKindCandidates("books"))
        // manga chapters are kept in the book store; another app may store them under "manga" too
        assertEquals(listOf("manga", "books"), offlineKindCandidates("manga"))
    }

    @Test fun audiobookNeverFallsBackToTheEbookStore() {
        val a = offlineKindCandidates("audiobook")
        assertTrue(a.contains("audiobook"))
        assertTrue(a.contains("music"))
        assertTrue(!a.contains("books"))   // that store holds the e-book, not the audio
    }

    @Test fun unknownKindIsJustItself() {
        assertEquals(listOf("music"), offlineKindCandidates("music"))
    }
}
