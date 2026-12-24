package dev.homelab.phone

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** PHONE-13: no per-second composer when nothing musical is playing. */
class NowPlayingTest {
    @Test fun noMusicMeansNoTicker() {
        assertFalse(musicBarActive("", "home"))
        assertFalse(musicBarActive("files", "home"))
    }

    @Test fun activeMusicOffThePlayerPageKeepsTicking() {
        assertTrue(musicBarActive("music", "home"))
        assertFalse(musicBarActive("music", "play/s1/music/i1"))
    }
}
