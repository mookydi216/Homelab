package dev.homelab

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** Owner 2026-11-26: a small search bar for audiobooks on the watch. */
class AudiobookSearchTest {
    private val raw = "Mickey7 -- Ashton, Edward -- 2022 -- Orbit -- Anna's Archive"

    @Test
    fun emptyQueryShowsEverything() {
        assertTrue(audiobookMatches(raw, ""))
        assertTrue(audiobookMatches(raw, "   "))
    }

    @Test
    fun matchesTitleAndAuthorAfterCleanup() {
        assertTrue(audiobookMatches(raw, "mickey"))
        assertTrue(audiobookMatches(raw, "edward"))
        assertTrue(audiobookMatches(raw, "Mickey7 Ashton"))
        assertFalse(audiobookMatches(raw, "Hyperion"))
    }

    @Test
    fun joinedPartsAndAiVoiceAreSearchable() {
        assertTrue(audiobookMatches("And Another Thing Disc 1 - AI narration", "another thing"))
        assertTrue(audiobookMatches("And Another Thing Disc 1 - AI narration", "ai voice"))
    }
}
