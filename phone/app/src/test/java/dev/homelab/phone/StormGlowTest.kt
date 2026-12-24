package dev.homelab.phone

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import kotlin.math.abs

class StormGlowTest {
    private val frames = (0..60 * 120).map { stormGlow(it / 60f).alpha }

    @Test fun staysDim() { assertTrue(frames.max() in .05f..STORM_MAX) }

    @Test fun neverJumps() { assertTrue(frames.zipWithNext().all { (a, b) -> abs(a - b) < .01f }) }

    @Test fun isMostlyDark() {
        assertTrue(frames.count { it > 0f } < frames.size * .35f)
        assertEquals(0f, stormGlow(STORM_LASTS + 1f).alpha, 0f)
    }
}
