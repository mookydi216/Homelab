package dev.homelab

import org.junit.Assert.assertEquals
import org.junit.Test

class RopeConstraintTest {
    @Test
    fun ropeOnlyConstrainsToThePreviousNode() {
        assertEquals(-1, ropeLeftIndex(SimKind.ROPE, 5))
        assertEquals(4, ropeUpIndex(SimKind.ROPE, 5, 0))
        assertEquals(-1, ropeUpIndex(SimKind.ROPE, 0, 0))
    }

    @Test
    fun clothKeepsPinnedRowAndWrapsAtRowEdges() {
        assertEquals(-1, ropeLeftIndex(SimKind.CLOTH, 11))
        assertEquals(11, ropeLeftIndex(SimKind.CLOTH, 12))
        assertEquals(-1, ropeUpIndex(SimKind.CLOTH, 10, 11))
        assertEquals(0, ropeUpIndex(SimKind.CLOTH, 11, 11))
        assertEquals(1, ropeUpIndex(SimKind.CLOTH, 12, 11))
    }
}
