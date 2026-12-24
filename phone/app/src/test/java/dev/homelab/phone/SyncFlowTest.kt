package dev.homelab.phone

import org.junit.Assert.assertEquals
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Test

/** PHONE-06: a healthy poll inside the seen window leaves the links flow untouched. */
class SyncFlowTest {
    @Test fun healthyRepeatDoesNotEmit() {
        val state = mapOf("s" to Link(true, null, 1_000L))
        assertSame(state, state.withSyncSuccess("s", 4_000L))
        assertSame(state, state.withSyncSuccess("s", 5_999L))
    }

    @Test fun statusChangeOrStaleSeenPublishes() {
        val online = mapOf("s" to Link(true, null, 1_000L))
        val fresh = online.withSyncSuccess("s", 6_000L)
        assertEquals(6_000L, fresh["s"]?.seen)
        assertTrue(fresh !== online)
        val offline = mapOf("s" to Link(false, "timeout", 1_000L, recovering = true, failedAt = 4_000L))
        val recovered = offline.withSyncSuccess("s", 4_100L)
        assertTrue(recovered["s"]!!.online)
        assertEquals(0L, recovered["s"]!!.failedAt)
    }
}
