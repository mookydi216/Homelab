package dev.homelab.phone

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Test

/** Status pill: a sealed agent answer means online; the tunnel endpoint alone never does. */
class ConnectionProbeTest {
    @Test fun healthOrSyncMeansOnline() {
        assertTrue(ConnectionProbe.online(syncOk = true, healthOk = false))
        assertTrue(ConnectionProbe.online(syncOk = false, healthOk = true))
        assertFalse(ConnectionProbe.online(syncOk = false, healthOk = false))
    }

    @Test fun healthyAgentHasNoErrorEvenIfSyncFailed() {
        assertEquals("", ConnectionProbe.reason("sync timed out", null, true, "Tunnel"))
    }

    @Test fun deviceRefusalIsShownVerbatim() {
        val why = ConnectionProbe.reason("device-key rejected: pair again", "rejected", false, "Wi-Fi")
        assertTrue(why.contains("pair again"))
    }

    @Test fun tunnelAndTailscaleReachabilityExplainThemselves() {
        assertTrue(ConnectionProbe.reason(null, "timeout", false, "Tunnel").contains("open the app on home Wi-Fi", true))
        assertTrue(ConnectionProbe.reason(null, "timeout", false, "Tailscale").contains("home Wi-Fi", true))
    }

    @Test fun plainFailureFallsBackToTheErrorText() {
        assertEquals("Not reachable", ConnectionProbe.reason(null, null, false, "Wi-Fi"))
        assertEquals("Connection refused", ConnectionProbe.reason("Connection refused", null, false, null))
    }

    @Test fun contactErrorIsKeptWhenHealthAlsoFails() {
        val why = ConnectionProbe.reason(null, "timeout", false, "Tunnel", "device-key-required: pair again")
        assertTrue(why.contains("pair again"))
    }

    @Test fun firstFailureGetsOneBoundedGraceWindow() {
        val now = System.currentTimeMillis()
        val links = mapOf("s" to Link(true, null, now, recovering = true, failedAt = now))
        assertTrue(links.isRecovering("s", now + 1_000L))
        assertFalse(links.isRecovering("s", now + ConnectionProbe.RECOVER_MS + 1L))
    }

    @Test fun failedSyncPaintsAmberButDoesNotDeclareOffline() {
        val now = System.currentTimeMillis()
        val online = mapOf("s" to Link(true, null, now - 1_000L))
        val recovering = online.withSyncRecovery("s", now)
        assertTrue(recovering.isOnline("s", now))
        assertTrue(recovering.isRecovering("s", now))
        assertTrue(recovering.getValue("s").online)
        // A second slow poll does not extend the grace window or hide a real probe failure.
        assertSame(recovering, recovering.withSyncRecovery("s", now + 1_000L))
        val offline = mapOf("s" to Link(false, "timeout", now, failedAt = now))
        assertSame(offline, offline.withSyncRecovery("s", now + 1_000L))
    }

    @Test fun reconnectKeepsTheLastGoodLinkSoRefreshCannotPaintARedPill() {
        val now = 1_000_000L
        val online = mapOf("s" to Link(true, null, now - 5_000L))
        val after = online.withReconnectStart("s", now)
        assertTrue(after.isOnline("s", now))
        assertTrue(after.getValue("s").recovering)
        assertEquals(now, after.getValue("s").failedAt)
        // Live work during the recheck clears the amber grace without turning the pill red.
        val live = after.withLiveSuccess("s", now + 1_000L)
        assertTrue(live.isOnline("s", now + 1_000L))
        assertFalse(live.isRecovering("s", now + 1_000L))
        // A server that was already down is not made healthy by a reconnect attempt.
        val offline = mapOf("s" to Link(false, "down", now - 5_000L, failedAt = now - 5_000L))
        assertSame(offline, offline.withReconnectStart("s", now))
    }

    @Test fun onlyAuthenticatedWorkIsLiveProof() {
        assertTrue(isStatusPollingPath("/v1/sync?e=x&s=1"))
        assertTrue(isStatusPollingPath("/v1/contact"))
        assertTrue(isStatusPollingPath("/v1/health?x=1"))
        assertFalse(isStatusPollingPath("/v1/screen/target/frame?w=800"))
        assertFalse(isStatusPollingPath("/v1/sync/chunk?path=a"))   // real cloud work, not a status poll
        // The tunnel address endpoint answers before the device check; it must not make the pill green.
        assertFalse(isLiveProofPath("/v1/tunnel"))
        assertFalse(isLiveProofPath("/v1/tunnel?x=1"))
        assertTrue(isLiveProofPath("/v1/screen/target/frame?w=800"))
        assertTrue(isLiveProofPath("/v1/ticket"))
    }

    @Test fun liveRequestKeepsPillOnlineAfterFailedSyncAndThenExpires() {
        val now = 1_000_000L
        val failed = mapOf("s" to Link(true, null, now - 1_000L, recovering = true, failedAt = now))
        assertTrue(failed.isOnline("s", now))
        val live = failed.withLiveSuccess("s", now + 1_000L)
        assertTrue(live.isOnline("s", now + 1_000L))
        assertFalse(live.isRecovering("s", now + 1_000L))
        assertEquals(now + 1_000L, live["s"]?.seen)
        // Frames arrive many times a second: don't republish the flow on every one.
        assertSame(live, live.withLiveSuccess("s", now + 2_000L))
        // The live proof is bounded: the amber override expires. The link stays online because only a
        // failed contact/health probe - not a slow sync - is allowed to declare it unreachable.
        val later = now + LIVE_OK_TTL_MS + 2_000L
        assertTrue(live.isOnline("s", later))
        assertFalse(live.isRecovering("s", later))
    }

    @Test fun syncSuccessDoesNotEraseLiveEvidence() {
        val now = 1_000_000L
        val afterSync = mapOf("s" to Link(false, null, now, liveAt = now)).withSyncSuccess("s", now + 1_000L)
        assertTrue(afterSync.isOnline("s", now + 1_000L))
        assertEquals(now, afterSync["s"]?.liveAt)
        // A later failed sync may paint amber; the still-fresh live request keeps the pill green.
        val marked = afterSync + ("s" to afterSync.getValue("s").copy(online = true, recovering = true, failedAt = now + 2_000L))
        assertTrue(marked.isOnline("s", now + 2_000L))
        assertFalse(marked.isRecovering("s", now + 2_000L))
    }
}
