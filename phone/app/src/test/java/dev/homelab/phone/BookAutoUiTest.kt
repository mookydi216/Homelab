package dev.homelab.phone

import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** Plain wording/picker helpers behind the one-tap book jobs (no Android or network needed). */
class BookAutoUiTest {
    private fun status(state: String, done: Int, total: Int, vararg rows: Pair<String, String>) = JSONObject()
        .put("state", state).put("done", done).put("total", total)
        .put("items", JSONArray().also { a -> rows.forEach { (title, st) -> a.put(JSONObject().put("title", title).put("state", st)) } })

    @Test fun progressLineFollowsTheServerJob() {
        assertEquals("Getting audiobooks… 1 of 3",
            bookAutoLine(status("running", 1, 3)).text)
        assertEquals("Getting books… 2 of 4",
            bookAutoLine(status("running", 2, 4), "book").text)

        val done = bookAutoLine(status("done", 3, 3, "Carl" to "grabbed", "Carl" to "had"))
        assertEquals("Done: 3 audiobooks on the way", done.text)
        assertTrue(done.good)

        val none = bookAutoLine(status("done", 1, 1, "Dune" to "none"))
        assertEquals("No audiobook found for Dune", none.text)
        assertFalse(none.good)

        val failed = bookAutoLine(status("done", 1, 1, "Dune" to "failed"))
        assertEquals("Could not get audiobook for Dune", failed.text)

        assertEquals("Starting…", bookAutoLine(null).text)
    }

    @Test fun fullSeriesAuthorComesFromSavedMetadataThenTheFilename() {
        val a = LibItem("a", "Dungeon Crawler Carl 1 -- Matt Dinniman -- 2021", "Dungeon Crawler Carl", "epub", 1000)
        val b = LibItem("b", "Dungeon Crawler Carl 2 -- Matt Dinniman -- 2022", "Dungeon Crawler Carl", "epub", 1000)
        assertEquals("Matt Dinniman", bookSeriesAuthor(listOf(a, b), emptyMap(), "Dungeon Crawler Carl"))

        val saved = mapOf("a" to BookMetaView(author = "Ann Leckie"))
        assertEquals("Ann Leckie", bookSeriesAuthor(listOf(a, b), saved, "Dungeon Crawler Carl"))

        val noFilenameAuthor = listOf(a.copy(title = "Book 1", folder = "Ursula K. Le Guin/Books"),
            b.copy(title = "Book 2", folder = "Ursula K. Le Guin/Books"))
        assertEquals("Ursula K. Le Guin", bookSeriesAuthor(noFilenameAuthor, emptyMap(), "Book"))
    }
}
