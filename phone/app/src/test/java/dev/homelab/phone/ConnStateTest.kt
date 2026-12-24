package dev.homelab.phone

import org.junit.Assert.assertEquals
import org.junit.Test

class ConnStateTest {
    @Test fun firstProbeIsConnectingNotDown() = assertEquals(ConnState("connecting…", 1), connState(null, null, false))

    @Test fun recoveringWinsOverOnline() =
        assertEquals("reconnecting…", connState(Link(true), BigRoute.LAN, recovering = true).label)

    @Test fun routeIsNamed() {
        assertEquals(ConnState("home Wi-Fi", 0), connState(Link(true), BigRoute.LAN, false))
        assertEquals(ConnState("Tailscale", 0), connState(Link(true), BigRoute.TS, false))
        assertEquals(1, connState(Link(true), BigRoute.TUNNEL, false).tone)
    }

    @Test fun downIsRed() = assertEquals(ConnState("not reachable", 2), connState(Link(false, "x"), null, false))
}
