package dev.homelab.phone

import org.junit.Assert.assertEquals
import org.junit.Test

class RatingsTest {
    @Test fun tappingTheActiveOneClearsIt() {
        assertEquals(1, Ratings.next(0, 1))
        assertEquals(0, Ratings.next(1, 1))
        assertEquals(-1, Ratings.next(1, -1))
    }
}
