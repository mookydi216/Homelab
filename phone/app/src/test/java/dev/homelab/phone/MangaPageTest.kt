package dev.homelab.phone

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/** 2026-12-23: the one manga page, laid out like Atsu. */
class MangaPageTest {
    private val atsu = JSONObject("""{"title":"Kuma Kuma Kuma Bear","type":"Manga","status":"ongoing","year":"2018","author":"Kumanano, Sergei","chapters":"143","rating":7.58,
        "read_min":339,"genres":["Action","Comedy"],"themes":["Isekai","Action"],"tags":["Action","Comedy"],"names":["Kuma Kuma Kuma Bear","The Bears Bear a Bare Kuma","くまクマ熊ベアー"]}""")

    @Test fun statsLikeAtsu() = assertEquals(listOf("7.58/10", "143 chapters", "~5h 39m read time"), MangaFacts.stats(atsu, 12).map { it.second + it.third })

    @Test fun moreSavedChaptersThanTheSiteSays() = assertEquals(150, MangaFacts.chapters(atsu, 150))

    @Test fun readTimeIsEstimatedWithoutTheSitesNumber() {
        assertEquals("~24m", MangaFacts.duration(MangaFacts.readMinutes(JSONObject(), 10)))
        assertEquals("~2h", MangaFacts.duration(MangaFacts.readMinutes(null, 50)))
    }

    @Test fun nothingKnownShowsNothing() {
        assertEquals(emptyList<Any>(), MangaFacts.stats(null, 0)); assertEquals(emptyList<Any>(), MangaFacts.columns(JSONObject("""{"year":null,"status":""}""")))
    }

    @Test fun genresFirstThenOtherTags() = assertEquals(listOf("Action", "Comedy") to listOf("Isekai"), MangaFacts.tags(atsu))

    @Test fun olderServerSendsOneTagList() = assertEquals(listOf("A", "B") to emptyList<String>(), MangaFacts.tags(JSONObject("""{"tags":["A","B"]}""")))

    @Test fun japaneseNameOnTop() {
        assertEquals("Honzuki" to "Bookworm", MangaFacts.titles(JSONObject("""{"title_top":"Honzuki","title_sub":"Bookworm","title":"Bookworm"}"""), "Bookworm", ""))
        assertEquals("Honzuki" to "Bookworm", MangaFacts.titles(null, "Honzuki", "Bookworm"))
        assertEquals("Same" to "", MangaFacts.titles(null, "Same", "same"))
    }

    @Test fun otherNamesLeaveOutTheTitle() = assertEquals(listOf("くまクマ熊ベアー"), MangaFacts.otherNames(atsu, "Kuma Kuma Kuma Bear", "The Bears Bear a Bare Kuma"))

    @Test fun aSeriesYouHaveIsFoundByIdOrByItsExactName() {
        val rows = listOf(JSONObject("""{"id":"a","mid":"atsu:1","title":"Kuma Kuma Kuma Bear"}"""), JSONObject("""{"id":"b","mid":"m2","title":"Kuma Kuma Bear Biyori"}"""))
        assertEquals("b", MangaFacts.mine(rows, "m2", null)?.optString("id"))
        assertEquals("a", MangaFacts.mine(rows, "other", atsu)?.optString("id"))
        assertNull(MangaFacts.mine(rows, "other", JSONObject("""{"title":"Kuma"}""")))
        assertNull(MangaFacts.mine(listOf(JSONObject("""{"id":"x","title":""}""")), "other", JSONObject()))
    }
}
