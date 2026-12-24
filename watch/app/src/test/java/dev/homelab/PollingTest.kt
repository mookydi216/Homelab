package dev.homelab

import org.junit.Assert.assertEquals
import org.junit.Test

class PollingTest {
    @Test
    fun backoffStartsAtBaseAndIsCapped() {
        assertEquals(1_500L, Poll.backoff(0, 1_500L, 10_000L))
        assertEquals(3_000L, Poll.backoff(1, 1_500L, 10_000L))
        assertEquals(6_000L, Poll.backoff(2, 1_500L, 10_000L))
        assertEquals(10_000L, Poll.backoff(10, 1_500L, 10_000L))
    }

    @Test
    fun idlePollingIsSlowerThanActive() {
        assertEquals(3_000L, Poll.interval(true, 0, 3_000L, 12_000L, 60_000L))
        assertEquals(12_000L, Poll.interval(false, 0, 3_000L, 12_000L, 60_000L))
        assertEquals(24_000L, Poll.interval(false, 1, 3_000L, 12_000L, 60_000L))
        assertEquals(60_000L, Poll.interval(false, 10, 3_000L, 12_000L, 60_000L))
    }
}
