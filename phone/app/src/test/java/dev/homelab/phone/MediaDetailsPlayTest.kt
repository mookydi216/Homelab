package dev.homelab.phone

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/** Owner report 2026-11-27: anime episodes need Play, and Continue must reopen at the saved second. */
class MediaDetailsPlayTest {
    private fun episode(id: String, seconds: Double, file: Boolean = true) = JSONObject()
        .put("play_id", id).put("resume_s", seconds).put("has_file", file)
        .put("season_number", 1).put("episode_number", 4)

    @Test fun playButtonOnlyForFilesOnDisk() {
        assertEquals("jf-4", animePlayId(episode("jf-4", 0.0)))
        assertEquals("", animePlayId(episode("jf-4", 10.0, file = false)))
        assertEquals("", animePlayId(JSONObject().put("has_file", true)))
    }

    @Test fun continueUsesTheExactSavedSecond() {
        assertEquals(642L, animePlayStart(episode("jf-4", 642.25)))
        assertEquals(0L, animePlayStart(episode("jf-4", -5.0)))
        assertEquals(0L, animePlayStart(episode("", 90.0)))
        assertEquals("10:42", playTimeLabel(642L))
        assertEquals("1:02:03", playTimeLabel(3723L))
    }

    @Test fun episodePreviewAndDescriptionAreOptional() {
        val withExtras = episode("jf-4", 0.0)
            .put("preview", "/v1/jellyfin/image/jf-4?type=Backdrop").put("overview", "The journey continues.")
        assertEquals("/v1/jellyfin/image/jf-4?type=Backdrop", episodePreview(withExtras))
        assertEquals("The journey continues.", episodeOverview(withExtras))
        assertEquals("", episodePreview(episode("jf-5", 0.0)))
        assertEquals("", episodeOverview(episode("jf-5", 0.0).put("overview", "null")))
    }

    @Test fun continuePicksTheEpisodeActuallyBeingWatched() {
        val episodes = listOf(
            episode("jf-2", 120.0),
            episode("jf-3", 900.0),
            episode("jf-4", 30.0, file = false),   // a file must exist to play it
            episode("", 9999.0),                   // no Jellyfin id: not playable
            episode("jf-5", 0.0))
        assertEquals("jf-3", animePlayId(animeContinueEpisode(episodes)!!))
        assertNull(animeContinueEpisode(listOf(episode("jf-1", 0.0), episode("jf-2", 5.0, false))))
    }

    @Test fun nextEpisodeSkipsUnavailableOnesAndKeepsSeriesOrder() {
        val episodes = listOf(
            episode("jf-5", 0.0).put("episode_number", 5),
            episode("jf-3", 0.0).put("episode_number", 3),
            episode("jf-4", 0.0, file = false).put("episode_number", 4),
            episode("jf-6", 0.0).put("episode_number", 6))
        val current = episode("jf-3", 0.0).put("episode_number", 3)
        assertEquals("jf-5", animePlayId(animeNextEpisode(episodes, current)!!))
        assertNull(animeNextEpisode(episodes, episodes.last()))
    }

    @Test fun playRouteExtrasCarryTheNextEpisodesOwnSavedSecond() {
        val episodes = listOf(
            episode("jf-3", 12.5).put("episode_number", 3),
            episode("jf-5", 42.75).put("episode_number", 5))
        assertEquals(Pair("jf-5", 42L), episodePlayExtras(episodes, episodes.first()))
        assertNull(episodePlayExtras(episodes, episodes.last()))
    }
}
