package dev.homelab.phone

import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** Pure helpers behind the Task 7 music playlist/recommendation/recognition UI. */
class MusicPlaylistUiTest {

    @Test fun mosaicUsesFirstFourCoversThenFallsBack() {
        assertEquals(listOf("a", "b", "c", "d"), playlistMosaicCovers(listOf("a", "b", "c", "d", "e"), 4))
        assertEquals(listOf("a", "b"), playlistMosaicCovers(listOf("a", "", "b"), 4))
        assertEquals(emptyList<String>(), playlistMosaicCovers(listOf("", " "), 4))
    }

    @Test fun playlistDurationFormatsMinutesAndHours() {
        assertEquals("0 min", formatPlaylistDurationMs(0))
        assertEquals("3 min", formatPlaylistDurationMs(3 * 60_000L))
        assertEquals("1 h 12 min", formatPlaylistDurationMs((72 * 60_000L)))
        assertEquals("2 h 0 min", formatPlaylistDurationMs(2 * 60 * 60_000L))
    }

    @Test fun recommendationRowStateTracksDownloadAndAdd() {
        val start = RecommendationRowState(id = "x", title = "T", artist = "A")
        assertFalse(start.busy)
        assertFalse(start.added)
        assertFalse(start.failed)

        val busy = start.asBusy()
        assertTrue(busy.busy)
        assertFalse(busy.added)

        val done = busy.asAdded()
        assertFalse(done.busy)
        assertTrue(done.added)

        val failed = start.asFailed("nope")
        assertFalse(failed.busy)
        assertTrue(failed.failed)
        assertEquals("nope", failed.message)
    }

    @Test fun recognitionResultStateMapsFoundAndMissing() {
        val found = recognizeUiStateFromJson(JSONObject()
            .put("found", true)
            .put("title", "Song")
            .put("artist", "Artist")
            .put("album", "Album")
            .put("cover", "https://img")
            .put("url", "https://song"))
        assertTrue(found is RecognizeUiState.Found)
        found as RecognizeUiState.Found
        assertEquals("Song", found.title)
        assertEquals("Artist", found.artist)
        assertEquals("Album", found.album)

        val missing = recognizeUiStateFromJson(JSONObject().put("found", false).put("message", "nope"))
        assertTrue(missing is RecognizeUiState.NotFound)
        assertEquals("nope", (missing as RecognizeUiState.NotFound).message)

        val fallback = recognizeUiStateFromJson(JSONObject().put("found", false))
        assertEquals("Couldn't find this song — try closer to the speaker", (fallback as RecognizeUiState.NotFound).message)
    }

    @Test fun playlistSongMenuShowsRemoveOnlyInPlaylist() {
        val inPlaylist = playlistSongMenuActions(inPlaylist = true, hasAlbum = true, hasArtist = true)
        assertTrue(inPlaylist.contains("Remove from this playlist"))
        assertTrue(inPlaylist.contains("Add to playlist…"))

        val outside = playlistSongMenuActions(inPlaylist = false, hasAlbum = false, hasArtist = false)
        assertFalse(outside.contains("Remove from this playlist"))
        assertFalse(outside.contains("Go to album"))
        assertFalse(outside.contains("Go to artist"))
    }

    @Test fun recognizeResponseParsesFriendlyTransportErrors() {
        assertEquals("HTTP 500", recognizeFriendlyMessage(null, "HTTP 500"))
        assertEquals("Couldn't find this song — try closer to the speaker", recognizeFriendlyMessage(null))
        assertEquals("No microphone access", recognizeFriendlyMessage(
            JSONObject().put("message", "No microphone access"), "HTTP 500"))
    }

    @Test fun songDownloadBodyCarriesTagsAndBoundsDuration() {
        val body = songDownloadBody(" Song ", " Artist ", "", "https://cover", 999_999_999L)
        assertEquals("Song", body.optString("title"))
        assertEquals("Artist", body.optString("artist"))
        assertEquals("Artist", body.optString("album"))   // no album: use the artist so tracks group sensibly
        assertEquals("https://cover", body.optString("cover"))
        assertEquals(3_600_000L, body.optLong("ms"))
        assertEquals("Unknown artist", songDownloadBody("Song", "  ").optString("artist"))
    }

    @Test fun savedSongIdAcceptsLibraryAndJobReplies() {
        assertEquals("new1", savedSongId(JSONObject().put("id", "new1")))
        assertEquals("new2", savedSongId(JSONObject().put("new_ids", JSONArray().put("new2"))))
        assertEquals("", savedSongId(JSONObject().put("ok", true)))
        assertEquals("", savedSongId(null))
    }
}
