package dev.homelab.phone

import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Test

/** Task 4 (owner 2026-11-29): New episodes is downloaded-only; New anime rows read AniList airing data. */
class AnimeNewUiTest {
    private fun episode(title: String, hasFile: Boolean) = JSONObject()
        .put("title", title).put("has_file", hasFile).put("episode", 4)

    @Test fun onlyDownloadedEpisodesStayInTheNewRow() {
        val data = JSONObject().put("mine", JSONArray(listOf(
            episode("Frieren", true), episode("Frieren Again", false))))
        val titles = MediaTitles(series = setOf("breaking bad"))
        assertEquals(listOf("Frieren"), downloadedNewEpisodes(data, titles).map { it.optString("title") })
        assertEquals(emptyList<JSONObject>(), downloadedNewEpisodes(null, titles))
        val airingOnly = JSONObject().put("airing", JSONArray(listOf(episode("Not On My List", true))))
        assertEquals(emptyList<JSONObject>(), downloadedNewEpisodes(airingOnly, titles))
    }

    @Test fun newAnimeSubtitleUsesEpisodeAndTimeOrGenres() {
        val now = 1_700_200_000_000L
        assertEquals("Ep 5 · 2 days ago", animeNewSub(JSONObject()
            .put("episode", 5).put("aired", now / 1000 - 2 * 86_400), now))
        assertEquals("Ep 5 · yesterday", animeNewSub(JSONObject()
            .put("episode", 5).put("aired", now / 1000 - 86_400), now))
        assertEquals("Ep 5 · today", animeNewSub(JSONObject()
            .put("episode", 5).put("aired", now / 1000), now))
        assertEquals("Fantasy · Drama", animeNewSub(JSONObject()
            .put("genres", JSONArray(listOf("Fantasy", "Drama"))), now))
        assertEquals("", animeNewSub(JSONObject(), now))
    }

    @Test fun animeNewHasItsOwnMorePageLimit() {
        assertEquals(60, forYouLimit("anime_new"))
        assertEquals(60, forYouLimit("anime"))
        assertEquals(30, forYouLimit("manga"))
    }
}
