package dev.homelab.phone

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** 2026-12-01: phone Screen recall rules (no Android needed). */
class PhoneRecallTest {
    private fun cap(enabled: Boolean = true, interactive: Boolean = true, locked: Boolean = false, paused: Long = 0,
                    chargingOnly: Boolean = false, charging: Boolean = false, pkg: String? = "com.whatsapp",
                    skip: Set<String> = emptySet()) =
        PhoneRecall.shouldCapture(enabled, interactive, locked, paused, 1_000_000L, chargingOnly, charging, pkg, skip, "dev.homelab.phone")

    @Test fun onlyWhenOnUnlockedNotPausedNotSkipped() {
        assertTrue(cap())
        assertFalse(cap(enabled = false))
        assertFalse(cap(interactive = false))
        assertFalse(cap(locked = true))
        assertFalse(cap(paused = 2_000_000L))
        assertFalse(cap(chargingOnly = true))
        assertTrue(cap(chargingOnly = true, charging = true))
        assertFalse(cap(skip = setOf("com.whatsapp")))
        assertFalse(cap(pkg = "com.android.systemui"))
        assertFalse(cap(pkg = null))
    }

    @Test fun keepsVisibleChangesAndASlowChangeEveryFiveMinutes() {
        assertTrue(PhoneRecall.keep(10.0, 0))
        assertFalse(PhoneRecall.keep(3.0, 60_000))
        assertTrue(PhoneRecall.keep(3.0, PhoneRecall.FORCE_MS))
        assertFalse(PhoneRecall.keep(0.5, PhoneRecall.FORCE_MS))
        assertEquals(255.0, PhoneRecall.diff(null, IntArray(4)), 0.0)
        assertEquals(5.0, PhoneRecall.diff(intArrayOf(0, 10), intArrayOf(5, 5)), 0.0)
    }

    @Test fun uploadsNeverGoThroughTheTunnel() {
        assertTrue(PhoneRecall.privateRoute("Wi-Fi"))
        assertTrue(PhoneRecall.privateRoute("Tailscale"))
        assertFalse(PhoneRecall.privateRoute("Tunnel"))
        assertFalse(PhoneRecall.privateRoute(null))
    }
}
