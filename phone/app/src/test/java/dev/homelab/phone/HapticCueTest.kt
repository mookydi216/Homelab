package dev.homelab.phone

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class HapticCueTest {
    @Test fun threeDistinctPatterns() {
        val done = Haptics.pattern(Haptics.Cue.DONE)
        val needs = Haptics.pattern(Haptics.Cue.NEEDS_YOU)
        val err = Haptics.pattern(Haptics.Cue.ERROR)
        assertEquals(1, done.second.count { it })           // one tap
        assertEquals(2, needs.second.count { it })          // two taps with a gap
        assertEquals(1, err.second.count { it })            // one buzz ...
        assertTrue(err.first.max() > 10 * done.first.max()) // ... that is much longer
        listOf(done, needs, err).forEach { assertEquals(it.first.size, it.second.size) }
    }
}
