package dev.homelab.phone

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

/** Owner 2026-11-26/28: opt-in, bounded automatic Tailscale turn-on; never auto-disconnect. */
class AutoTailscaleTest {
    private val now = 1_000_000L

    @Before
    fun resetClaims() = AutoTailscale.resetClaimsForTest()

    @Test
    fun offByDefaultAndOnlyWhenItWouldHelp() {
        assertFalse(AutoTailscale.decide(false, true, false, true, BigRoute.TUNNEL, now, 0).start)
        assertFalse(AutoTailscale.decide(true, false, false, true, BigRoute.TUNNEL, now, 0).start)
        assertFalse(AutoTailscale.decide(true, true, false, false, BigRoute.TUNNEL, now, 0).start)
        assertTrue(AutoTailscale.decide(true, true, false, true, BigRoute.TUNNEL, now, 0).start)
        assertTrue(AutoTailscale.decide(true, true, false, true, null, now, 0).start)
    }

    @Test
    fun neverStartsOnWorkingWifiOrTailscale() {
        assertFalse(AutoTailscale.decide(true, true, false, true, BigRoute.LAN, now, 0).start)
        assertFalse(AutoTailscale.decide(true, true, true, true, BigRoute.TUNNEL, now, 0).start)
        assertFalse(AutoTailscale.decide(true, true, false, true, BigRoute.TS, now, 0).start)
    }

    @Test
    fun oneAttemptPerCooldown() {
        val at = now - AutoTailscale.COOLDOWN_MS
        assertTrue(AutoTailscale.decide(true, true, false, true, BigRoute.TUNNEL, now, at).start)
        assertFalse(AutoTailscale.decide(true, true, false, true, BigRoute.TUNNEL, now, at + 1).start)
        assertFalse(AutoTailscale.decide(true, true, false, true, BigRoute.TUNNEL, now, now).start)
    }

    @Test
    fun heavyOnlyAndSharedClaimEvenBeforePrefsFlush() {
        assertFalse(AutoTailscale.claimHeavy("s1", TunnelRule.OK, true, true, false, true, BigRoute.TUNNEL, now, 0L).start)
        assertTrue(AutoTailscale.claimHeavy("s1", TunnelRule.HEAVY, true, true, false, true, BigRoute.TUNNEL, now, 0L).start)
        // A second trigger (route badge or another heavy request) must not start Tailscale again.
        assertFalse(AutoTailscale.claimHeavy("s1", TunnelRule.HEAVY, true, true, false, true, BigRoute.TUNNEL, now, 0L).start)
        assertFalse(AutoTailscale.claimHeavy("s2", TunnelRule.HEAVY, true, true, false, true, BigRoute.TUNNEL, now, now).start)
        // A different server is still allowed its own bounded attempt.
        assertTrue(AutoTailscale.claimHeavy("s2", TunnelRule.HEAVY, true, true, false, true, BigRoute.TUNNEL, now, 0L).start)
    }

    @Test
    fun mediaPathsAlsoAskForTailscale() {
        assertTrue(TunnelRule.autoTarget("/v1/jellyfin/play/abc", 0))
        assertTrue(TunnelRule.autoTarget("/v1/library/manga/abc/read?offset=0&length=100", 0))
        assertTrue(TunnelRule.autoTarget("/v1/library/books/abc/audio_read?offset=0&length=100", 0))
        assertTrue(TunnelRule.autoTarget("/v1/anime", 0))
        assertTrue(TunnelRule.autoTarget("/v1/arr/popular?kind=anime", 0))
        assertTrue(TunnelRule.autoTarget("/v1/manga/library", 0))
        assertFalse(TunnelRule.autoTarget("/v1/opencode/status", 0))
        assertFalse(TunnelRule.autoTarget("/v1/media/progress", 0))
    }

    @Test
    fun videoTicketNeverUsesTheTunnel() {
        assertTrue(TunnelRule.kind("/v1/jellyfin/play/abc", 0) == TunnelRule.VIDEO)
        assertTrue(TunnelRule.kind("/v1/jellyfin/download/abc?offset=0&length=100", 0) == TunnelRule.VIDEO)
    }

    @Test
    fun badgeStateUsesAShortTtl() {
        assertFalse(tailscaleStateFresh(now, 0L))
        assertTrue(tailscaleStateFresh(now, now - 1_000L))
        assertFalse(tailscaleStateFresh(now, now - 10_000L))
    }
}
