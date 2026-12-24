package dev.homelab.phone

import org.junit.Assert.assertEquals
import org.junit.Assert.assertSame
import org.junit.Test

/** PHONE-05 / PHONE-BUG-02: probing a feature that is already in its current state must not emit. */
class FeatureProbeTest {
    @Test fun absentFeatureStaysAbsentWithoutNewMap() {
        val state = mapOf("s" to setOf("other"))
        assertSame(state, state.withFeature("s", "feature", true))
        assertSame(emptyMap<String, Set<String>>(), emptyMap<String, Set<String>>().withFeature("s", "feature", true))
    }

    @Test fun missingFeatureStaysMissingWithoutNewMap() {
        val state = mapOf("s" to setOf("feature"))
        assertSame(state, state.withFeature("s", "feature", false))
    }

    @Test fun realChangesProduceUpdatedMap() {
        val empty = emptyMap<String, Set<String>>()
        assertEquals(mapOf("s" to setOf("feature")), empty.withFeature("s", "feature", false))
        assertEquals(empty, empty.withFeature("s", "feature", false).withFeature("s", "feature", true))
        val two = mapOf("s" to setOf("a", "b"))
        assertEquals(mapOf("s" to setOf("b")), two.withFeature("s", "a", true))
        assertEquals(mapOf("s" to setOf("a")), two.withFeature("s", "b", true))
    }
}
