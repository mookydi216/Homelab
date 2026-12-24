package dev.homelab.phone

import org.junit.Assert.assertEquals
import org.junit.Test

class HomeHeroTest {
    @Test fun heroLineSaysEpisodeAndTimeLeft() {
        assertEquals("Episode 7 · 12 min left", heroLine(1, 7, 1440, 720 + 0 * 1))   // 24 min episode, 12 min watched
        assertEquals("Episode 3 · Season 2 · 20 min left", heroLine(2, 3, 1800, 600))
        assertEquals("Film · 40 min left", heroLine(null, null, 7200, 4800))
        assertEquals("Film", heroLine(null, 0, null, null))
    }
}
