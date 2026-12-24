package dev.homelab.phone

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/** Book search: saved series metadata collapses 2+ volumes into one card; singles stay ordinary rows. */
class BookSearchSeriesTest {
    private fun vol(id: String, series: String, author: String = "", title: String = "Book $id") =
        BookSearchVolume(id, title, series, author)

    @Test fun normalizeIgnoresCaseAndPunctuation() {
        val expected = BookSearchSeries.normalize("Dungeon Crawler Carl")
        assertEquals(expected, BookSearchSeries.normalize("dungeon-crawler_carl!"))
        assertEquals(expected, BookSearchSeries.normalize("  DUNGEON   CRAWLER   CARL  "))
        assertEquals(expected, BookSearchSeries.normalize("Dungeon.Crawler/Carl"))
        assertEquals("", BookSearchSeries.normalize(null))
        assertEquals("", BookSearchSeries.normalize("!! ..."))
    }

    @Test fun keyUsesAuthorOnlyWhenPresent() {
        val series = "The Murderbot Diaries"
        assertEquals("the murderbot diaries", BookSearchSeries.key(series))
        assertEquals("the murderbot diaries", BookSearchSeries.key(series, "  "))
        assertEquals("the murderbot diaries|martha wells", BookSearchSeries.key(series, "Martha. Wells"))
        assertTrue(BookSearchSeries.key("---", "Martha Wells").isEmpty())
        assertTrue(BookSearchSeries.key("", "").isEmpty())
    }

    @Test fun twoOrMoreVolumesBecomeOneCardAtTheFirstPosition() {
        val first = vol("a", "Dungeon Crawler Carl", title = "Dungeon Crawler Carl")
        val middle = vol("b", "Alpha", title = "Unrelated book")
        val second = vol("c", "dungeon-crawler-carl", title = "Carl's Doomsday Scenario")
        val third = vol("d", "DUNGEON  CRAWLER  CARL!", title = "The Dungeon Anarchist's Cookbook")

        val rows = BookSearchSeries.rows(listOf(first, middle, second, third))

        assertEquals(2, rows.size)
        assertTrue(rows[0] is BookSearchRow.Series)
        val group = (rows[0] as BookSearchRow.Series).group
        // The untouched saved name is what the series-page route needs.
        assertEquals("Dungeon Crawler Carl", group.name)
        assertEquals(3, group.count)
        assertEquals(listOf("a", "c", "d"), group.volumes.map { it.id })
        assertTrue(rows[1] is BookSearchRow.Volume)
        assertEquals("b", (rows[1] as BookSearchRow.Volume).volume.id)
    }

    @Test fun singlesAndUnknownSeriesStayInPlace() {
        val items = listOf(
            vol("s1", "Bobiverse", title = "We Are Legion"),
            vol("u1", "", title = "Loose file one"),
            vol("u2", "---", title = "Loose file two"),
            vol("s2", "Project Hail Mary", title = "A standalone"),
        )

        val rows = BookSearchSeries.rows(items)

        assertEquals(4, rows.size)
        assertEquals(items.map { it.id }, rows.map { (it as BookSearchRow.Volume).volume.id })
    }

    @Test fun sameSeriesByDifferentAuthorsDoesNotMerge() {
        val items = listOf(
            vol("a", "The Chronicles", "Author One"),
            vol("b", "the chronicles!", "Author Two"),
            vol("c", "The Chronicles", "author one"),
        )

        val rows = BookSearchSeries.rows(items)

        assertEquals(2, rows.size)
        assertTrue(rows[0] is BookSearchRow.Series)
        val group = (rows[0] as BookSearchRow.Series).group
        assertEquals(listOf("a", "c"), group.volumes.map { it.id })
        assertEquals("b", (rows[1] as BookSearchRow.Volume).volume.id)
    }

    @Test fun bridgeUsesSavedSeriesAndMapAuthor() {
        val items = listOf(
            LibItem("1", "Carl 1", "f", "epub", 1).copy(series = "Dungeon Crawler Carl"),
            LibItem("2", "Carl 2", "f", "epub", 1).copy(series = "Dungeon crawler carl!"),
            LibItem("3", "Other", "f", "epub", 1).copy(series = ""),
        )
        val authors = mapOf("1" to "Matt Dinniman", "2" to "MATT DINNIMAN")

        val rows = seriesRows(items, authors)

        assertEquals(2, rows.size)
        val group = (rows[0] as BookSearchRow.Series).group
        assertEquals(2, group.count)
        assertEquals("Matt Dinniman", group.volumes.first().author)
        assertTrue(rows[1] is BookSearchRow.Volume)
    }

    @Test fun authorMapReadsTheMetadataSidecar() {
        val root = JSONObject().put("items", JSONObject()
            .put("book1", JSONObject().put("title", "Carl 1").put("author", "Matt Dinniman"))
            .put("book2", JSONObject().put("author", "")))

        val authors = bookSearchAuthors(root)

        assertEquals("Matt Dinniman", authors["book1"])
        assertEquals("", authors["book2"])
        assertTrue(bookSearchAuthors(null).isEmpty())
        assertTrue(bookSearchAuthors(JSONObject()).isEmpty())
    }
}
