package dev.homelab.phone

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** 2026-11-30: the phone Tor browser's address and engine helpers. */
class TorUiTest {
    @Test fun addressesSearchAndOnion() {
        assertEquals("https://example.com/a", TorUi.normalize(" https://example.com/a "))
        assertEquals("https://example.com", TorUi.normalize("example.com"))
        assertEquals("http://abc.onion/x", TorUi.normalize("abc.onion/x"))
        assertTrue(TorUi.normalize("stardew valley wiki").startsWith(TorUi.SEARCH + "?q=stardew"))
        assertTrue(TorUi.normalize("localhost").startsWith(TorUi.SEARCH))
        assertEquals("", TorUi.normalize("  "))
    }

    @Test fun serverAddressesHomeFirstThenTailscale() {
        assertEquals(listOf("192.168.1.50", "100.64.0.10"),
            TorUi.candidates("http://192.168.1.50:8791", "http://100.64.0.10:8791"))
        assertEquals(listOf("192.168.1.50"), TorUi.candidates("http://192.168.1.50:8791", ""))
    }

    @Test fun bootstrapAndAllowedLinks() {
        assertEquals(85, TorUi.bootstrapPct("NOTICE BOOTSTRAP PROGRESS=85 TAG=ap_conn SUMMARY=\"x\""))
        assertEquals(0, TorUi.bootstrapPct(null))
        assertTrue(TorUi.allowed("http://x.onion"))
        assertFalse(TorUi.allowed("intent://scan#Intent;end"))
        assertFalse(TorUi.allowed("market://details?id=x"))
    }
}
