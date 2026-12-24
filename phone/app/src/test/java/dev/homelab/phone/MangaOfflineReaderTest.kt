package dev.homelab.phone

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/** Saved manga chapters appear in the reader's chapter picker even when the agent library call fails. */
class MangaOfflineReaderTest {
    @Test fun savedChaptersBecomePickerRows() {
        val saved = listOf(
            LibItem("ch-1", "Chapter 1", "", "cbz", 1000),
            LibItem("ch-25", "Chapter 25 (The Return)", "", "cbz", 1000),
            LibItem("ch-x", "Extra", "", "cbz", 1000),
        )
        val rows = offlineChapterRows(saved)
        assertEquals(3, rows.size)
        assertEquals("ch-1", rows[0].optString("iid"))
        assertEquals("1", rows[0].optString("chapter"))
        assertEquals("25", rows[1].optString("chapter"))
        assertEquals("", rows[2].optString("chapter"))
    }

    @Test fun offlineRowsCarryTheirSeriesFolder() {
        val rows = offlineChapterRows(listOf(
            LibItem("a1", "Ch 1 · A", "Series A", "cbz", 1000),
            LibItem("b1", "Ch 1 · B", "Series B", "cbz", 1000)))
        assertEquals("Series A", rows[0].optString("series"))
        assertEquals("Series B", rows[1].optString("series"))
    }

    @Test fun nextChapterNeverJumpsToAnotherManga() {
        fun row(iid: String, chapter: String, series: String) = org.json.JSONObject()
            .put("iid", iid).put("chapter", chapter).put("series", series)

        val rows = listOf(
            row("a1", "1", "Series A"),
            row("a2", "2", "Series A"),
            row("aX", "", "Series A"),   // an extra with no number must never become a destination
            row("b3", "3", "Series B"))
        val scoped = mangaChapterRowsForSeries(rows, setOf("Series A"))
        assertEquals(listOf("a1", "a2", "aX"), scoped.map { it.optString("iid") })

        assertEquals("a2", mangaAdjacentChapter(scoped, "a1", forward = true)?.optString("iid"))
        assertEquals("a1", mangaAdjacentChapter(scoped, "a2", forward = false)?.optString("iid"))
        assertNull(mangaAdjacentChapter(scoped, "a2", forward = true))
        assertNull(mangaAdjacentChapter(scoped, "missing", forward = true))
    }
}
