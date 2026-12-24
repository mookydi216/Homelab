package dev.homelab.phone

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class HomeSubnetTest {
    private fun ip(vararg b: Int) = ByteArray(b.size) { b[it].toByte() }

    @Test fun sameHomeNetwork() = assertTrue(sameSubnet24(ip(192, 168, 1, 40), ip(192, 168, 1, 171)))
    @Test fun otherNetwork() = assertFalse(sameSubnet24(ip(192, 168, 0, 40), ip(192, 168, 1, 171)))
    @Test fun ipv6IsNotHome() = assertFalse(sameSubnet24(ByteArray(16), ip(192, 168, 1, 171)))
}
