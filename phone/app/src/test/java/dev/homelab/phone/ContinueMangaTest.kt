package dev.homelab.phone

import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** Owner 2026-11-30: new manga chapters belong in Home's Continue row, and the switch must stay put. */
class ContinueMangaTest {
    private fun row(iid: String, mid: String, chapter: String, at: Long, title: String = "Raw title") = JSONObject()
        .put("iid", iid).put("mid", mid).put("chapter", chapter).put("title", title).put("at", at)

    @Test fun downloadedChapterWithNoReadingPositionStillShows() {
        val state = JSONObject().put("recent", JSONArray().put(row("iid-22", "m1", "22", 1_700_000_000L)))
        val shelf = listOf(JSONObject().put("mid", "m1").put("title", "No Game No Life")
            .put("title_en", "No Game No Life"))
        val cards = ContinueManga.recent(state, shelf)
        assertEquals(1, cards.size)
        assertEquals("iid-22", cards[0].iid)
        assertEquals("m1", cards[0].mid)
        assertEquals("No Game No Life", cards[0].title)
        assertEquals("New manga chapter · Ch 22", cards[0].line)
        assertTrue("server seconds become milliseconds", cards[0].at > 1_000_000_000_000L)
    }

    @Test fun oneCardPerSeriesAndNewestFirst() {
        val state = JSONObject().put("recent", JSONArray()
            .put(row("old", "m1", "20", 1_600_000_000L))
            .put(row("new", "m1", "21", 1_700_000_000L))
            .put(row("other", "m2", "3", 1_690_000_000L)))
        val cards = ContinueManga.recent(state, emptyList())
        assertEquals(2, cards.size)
        assertEquals("new", cards[0].iid)
        assertEquals("other", cards[1].iid)
        assertEquals("Raw title", cards[0].title)   // no shelf row yet: use the chapter's own title
    }

    @Test fun missingServerKeyNeverTurnsTheSwitchOn() {
        assertFalse(ContinuePrefs.resolve(null, false))
        assertFalse(ContinuePrefs.resolve(JSONObject().put("theme", "dark"), false))
        assertTrue(ContinuePrefs.resolve(JSONObject().put(ContinuePrefs.KEY, true), false))
        assertFalse(ContinuePrefs.resolve(JSONObject().put(ContinuePrefs.KEY, false), true))
    }

    @Test fun booksStateRefreshKeepsPhoneChoiceWhenKeyIsMissing() {
        val remote = JSONObject().put("theme", "dark")
        val out = ContinuePrefs.preserved(remote, JSONObject().put(ContinuePrefs.KEY, false))
        assertFalse(out.optBoolean(ContinuePrefs.KEY, true))
        assertEquals("dark", out.optString("theme"))
        assertTrue("an explicit new choice still wins", ContinuePrefs
            .preserved(JSONObject().put(ContinuePrefs.KEY, true), JSONObject().put(ContinuePrefs.KEY, false))
            .optBoolean(ContinuePrefs.KEY))
    }
}
