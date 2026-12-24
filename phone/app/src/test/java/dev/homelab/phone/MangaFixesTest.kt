package dev.homelab.phone

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** 2026-12-01 owner fixes: archived manga hidden, MangaDex-like info, END badge, dates, list spot, no mobile data. */
class MangaFixesTest {
    @Test fun archivedMangaAreLeftOut() {
        val archived = setOf("mid-1", "Old Series")
        assertTrue(RandomPick.mangaArchived(JSONObject().put("id", "mid-1"), archived))
        assertTrue(RandomPick.mangaArchived(JSONObject().put("title", "Old Series"), archived))
        assertTrue(RandomPick.mangaArchived(JSONObject().put("status", "read"), emptySet()))
        assertFalse(RandomPick.mangaArchived(JSONObject().put("id", "mid-2").put("status", "reading"), archived))
    }

    @Test fun publicationAndStats() {
        val d = JSONObject().put("status", "completed").put("year", 2019).put("rating", 9.391).put("follows", 21000).put("chapters", "49")
        assertEquals("PUBLICATION: 2019, COMPLETED" to true, MangaInfo.publication(d))
        assertEquals("★ 9.39 · 21k follows · last ch. 49", MangaInfo.statsLine(d))
        assertEquals("" to false, MangaInfo.publication(JSONObject()))
    }

    @Test fun endOnlyOnTheLastChapterOfAFinishedSeries() {
        val done = JSONObject().put("status", "completed").put("chapters", "49")
        val all = listOf(JSONObject().put("chapter", "48"), JSONObject().put("chapter", "49"))
        assertTrue(MangaInfo.isFinal(all[1], done, all))
        assertFalse(MangaInfo.isFinal(all[0], done, all))
        assertFalse(MangaInfo.isFinal(all[1], JSONObject().put("status", "ongoing"), all))
        assertFalse(MangaInfo.isFinal(all[1], null, all))
        // no last-chapter number from MangaDex: the highest one here
        assertTrue(MangaInfo.isFinal(all[1], JSONObject().put("status", "completed"), all))
    }

    @Test fun dateFallsBackToWhenItWasSaved() {
        val today = java.time.LocalDate.now().toString()
        assertEquals("released today", MangaInfo.dateLabel(JSONObject().put("date", today)))
        // 2026-12-02: the date is the release date; the day a chapter was saved is never shown
        assertNull(MangaInfo.dateLabel(JSONObject().put("mtime", System.currentTimeMillis() / 1000)))
        assertNull(MangaInfo.dateLabel(JSONObject()))
    }

    @Test fun listSpotWaitsForItems() {
        assertFalse(ScrollRestore.ready(ScrollSpot(30, 0), 0))
        assertFalse(ScrollRestore.ready(ScrollSpot(30, 0), 30))
        assertTrue(ScrollRestore.ready(ScrollSpot(30, 12), 31))
        assertFalse(ScrollRestore.ready(null, 100))
    }

    @Test fun mobileDataIsCellularOrMetered() {
        assertTrue(SyncNet.mobile(cellular = true, metered = true))
        assertTrue(SyncNet.mobile(cellular = false, metered = true))   // a phone hotspot
        assertFalse(SyncNet.mobile(cellular = false, metered = false))
    }
}
