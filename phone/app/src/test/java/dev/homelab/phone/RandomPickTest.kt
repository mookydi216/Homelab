package dev.homelab.phone

import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class RandomPickTest {
    @Test fun watchedShowsAreSkipped() {
        val rows = listOf(JSONObject().put("id", "a").put("played", true),
            JSONObject().put("id", "b").put("played_pct", 99.0), JSONObject().put("id", "c"))
        repeat(20) { assertEquals("c", RandomPick.pick(rows, ok = RandomPick::unwatched)?.optString("id")) }
        assertNull(RandomPick.pick(rows.take(2), ok = RandomPick::unwatched))
    }

    @Test fun mangaReadToTheEndIsSkipped() {
        val s = JSONObject().put("items", JSONArray().put(JSONObject().put("iid", "1")).put(JSONObject().put("iid", "2")))
        assertFalse(RandomPick.mangaHasUnread(s) { true })
        assertTrue(RandomPick.mangaHasUnread(s) { it == "1" })           // chapter 2 is new / unread
    }

    @Test fun bookSeriesWithAnUnreadBookCounts() {
        assertTrue(RandomPick.seriesHasUnread(listOf(1, 2)) { it == 1 })
        assertFalse(RandomPick.seriesHasUnread(listOf(1, 2)) { true })
    }

    @Test fun unreadTabNeedsAStartedSeriesWithChaptersLeft() {
        val s = JSONObject().put("items", JSONArray().put(JSONObject().put("iid", "1")).put(JSONObject().put("iid", "2")).put(JSONObject().put("iid", "3")))
        assertEquals(0, RandomPick.mangaUnreadInProgress(s) { false })      // nothing read: not listed
        assertEquals(2, RandomPick.mangaUnreadInProgress(s) { it == "1" })  // one read, two left: listed
        assertEquals(0, RandomPick.mangaUnreadInProgress(s) { true })       // all read: not listed
    }

    /** 2026-12-18 (owner): tagged Reading = listed from the first chapter; To read = only once started. */
    @Test fun unreadTabListsReadingSeriesBeforeTheyAreStarted() {
        val s = JSONObject().put("items", JSONArray().put(JSONObject().put("iid", "1")).put(JSONObject().put("iid", "2")))
        assertEquals(2, RandomPick.mangaUnreadCount(s, "reading") { false })
        assertEquals(1, RandomPick.mangaUnreadCount(s, "reading") { it == "1" })
        assertEquals(0, RandomPick.mangaUnreadCount(s, "reading") { true })
        assertEquals(0, RandomPick.mangaUnreadCount(s, "to_read") { false })
    }

    @Test fun newMeansReleasedThisWeekNotDownloadedThisWeek() {
        val now = System.currentTimeMillis()
        val day = java.time.LocalDate.now()
        assertTrue(RandomPick.mangaIsNew(day.minusDays(2).toString(), now - 90L * 86_400_000L, now))   // released 2 days ago, saved long ago
        assertFalse(RandomPick.mangaIsNew(day.minusDays(40).toString(), now, now))                     // old chapter, backfilled just now
        assertTrue(RandomPick.mangaIsNew("", now - 3_600_000L, now))                                   // no date: only if saved in the last day
        assertFalse(RandomPick.mangaIsNew("", now - 3L * 86_400_000L, now))
    }

    @Test fun onlyMangaIAmReadingCountsForNew() {
        assertTrue(RandomPick.mangaBeingRead("reading", listOf("a"), { false }))
        assertTrue(RandomPick.mangaBeingRead("", listOf("a", "b"), { it == "b" }))
        assertFalse(RandomPick.mangaBeingRead("", listOf("a", "b"), { false }))
        assertFalse(RandomPick.mangaBeingRead("to_read", emptyList(), { true }))
    }

    /** Owner, 2026-12-24: a chapter that was opened but not finished (0 %) belongs in the unread lists. */
    @Test fun anOpenedChapterStaysUnread() {
        assertFalse(RandomPick.finished(0.0, false))
        assertFalse(RandomPick.finished(0.6, false))
        assertFalse(RandomPick.finished(null, false))
        assertTrue(RandomPick.finished(0.99, false))
        assertTrue(RandomPick.finished(0.0, true))
        val s = JSONObject("""{"items":[{"iid":"1"},{"iid":"2"}]}""")
        assertEquals(1, RandomPick.mangaUnreadCount(s, "", { true }) { it == "1" })     // 2 is open at 0 %
        assertEquals(2, RandomPick.mangaUnreadCount(s, "", { it == "1" }) { false })    // only started: listed
    }
}
