package dev.homelab.phone

import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** Series/Anime separation (owner 2026-11-26): Sonarr's `anime` tag is the only authority. */
class MediaSplitTest {
    private fun row(title: String) = JSONObject().put("name", title)

    @Test fun parseReadsBothSetsAndFailsOpen() {
        val titles = MediaSplit.parse(JSONObject()
            .put("anime", JSONArray(listOf("attack on titan", "vinland saga 2019")))
            .put("series", JSONArray(listOf("breaking bad")))
            .put("available", true))
        assertTrue(titles.available)
        assertTrue(MediaSplit.isAnime("Attack on Titan (2013) 1080p", titles))
        assertTrue(MediaSplit.isSeries("Breaking Bad", titles))
        // Sonarr offline / old agent: empty sets must show every row, never blank a page.
        assertFalse(MediaSplit.parse(JSONObject().put("available", false)).available)
        assertEquals(2, MediaSplit.withinSeries(listOf(row("Attack on Titan"), row("Breaking Bad")),
            MediaTitles()).size)
    }

    @Test fun seriesHidesAnimeByYearAndPrefixButNotLooseSubstring() {
        val titles = MediaTitles(anime = setOf("vinland saga 2019", "attack on titan"),
            series = setOf("breaking bad", "lost in space 2018"))
        val rows = listOf(row("Vinland Saga"), row("Attack on Titan Season 2"), row("Breaking Bad"), row("Lost in Space"))
        assertEquals(listOf("Breaking Bad", "Lost in Space"),
            MediaSplit.withinSeries(rows, titles).map { it.optString("name") })
        // The other direction: ordinary series cannot appear on Anime. A short "Lost" is not enough evidence
        // to hide it (fail open), but the full show name is.
        assertEquals(listOf("Vinland Saga", "Attack on Titan Season 2", "Lost"),
            MediaSplit.withinAnime(rows.take(2) + row("Lost"), titles).map { it.optString("name") })
        assertTrue(MediaSplit.withinAnime(listOf(row("Lost in Space S02")), titles).isEmpty())
        assertEquals(listOf("Breaking Bad"),
            MediaSplit.withinSeriesTitles(listOf("Attack on Titan", "Breaking Bad"), titles))
        assertTrue(MediaSplit.withinSeriesTitles(listOf("Lost"), titles).contains("Lost"))
    }

    @Test fun episodeRowsUseSeriesName() {
        val titles = MediaTitles(anime = setOf("frieren"))
        val e = JSONObject().put("seriesName", "Frieren").put("name", "S01E02")
        assertTrue(MediaSplit.isAnime(e.optString("seriesName").ifBlank { e.optString("name") }, titles))
        assertTrue(MediaSplit.withinSeries(listOf(e), titles).isEmpty())
    }

    @Test fun activeMediaTorrentsAreHiddenFromTheMainShelves() {
        val torrents = listOf(
            JSONObject().put("name", "Dune Part Two (2024) 1080p").put("progress", 42)
                .put("state", "downloading").put("category", "movies"),
            JSONObject().put("name", "Frieren S02 1080p").put("progress", 10)
                .put("state", "stalledDL").put("category", "anime"),
            JSONObject().put("name", "Old Movie").put("progress", 100)
                .put("state", "seeding").put("category", "movies"),
            JSONObject().put("name", "An Audiobook").put("progress", 20)
                .put("state", "downloading").put("category", "books"))
        val active = PartialDownloads.active(torrents)
        assertEquals(listOf("Dune Part Two (2024) 1080p", "Frieren S02 1080p"), active)
        val rows = listOf(row("Dune Part Two"), row("Frieren"), row("Old Movie"), row("Lost"))
        assertEquals(listOf("Old Movie", "Lost"),
            PartialDownloads.completeOnly(rows, active).map { it.optString("name") })
        // A failed/offline torrent is not "partial"; it must not blank a library row.
        assertTrue(PartialDownloads.active(listOf(JSONObject().put("name", "Dune Part Two")
            .put("progress", 60).put("state", "error").put("dlspeed", 0))).isEmpty())
    }
}
