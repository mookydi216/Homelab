package dev.homelab.phone

import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Test

class DnsPacketTest {
    private fun udp(dst: Int, payload: ByteArray): ByteArray {
        val total = 28 + payload.size
        val p = ByteArray(total)
        p[0] = 0x45; p[2] = (total shr 8).toByte(); p[3] = total.toByte(); p[8] = 64; p[9] = 17
        byteArrayOf(10, 111, 0, 2).copyInto(p, 12)          // source = the phone
        byteArrayOf(10, 111, 0, 1).copyInto(p, 16)          // destination = our DNS
        p[20] = 0x9C.toByte(); p[21] = 0x40                  // source port 40000
        p[22] = (dst shr 8).toByte(); p[23] = dst.toByte()
        p[24] = ((8 + payload.size) shr 8).toByte(); p[25] = (8 + payload.size).toByte()
        payload.copyInto(p, 28)
        return p
    }

    @Test fun readsTheQuestionOfADnsPacket() {
        val q = DnsPacket.parse(udp(53, byteArrayOf(1, 2, 3, 4)))
        assertNotNull(q)
        assertArrayEquals(byteArrayOf(1, 2, 3, 4), q!!.payload)
    }

    @Test fun ignoresOtherPortsAndProtocols() {
        assertNull(DnsPacket.parse(udp(443, byteArrayOf(1))))
        val tcp = udp(53, byteArrayOf(1)).also { it[9] = 6 }
        assertNull(DnsPacket.parse(tcp))
    }

    @Test fun replySwapsAddressesAndPortsWithAValidHeaderChecksum() {
        val orig = udp(53, byteArrayOf(1, 2))
        val answer = byteArrayOf(9, 9, 9, 9, 9)
        val r = DnsPacket.reply(orig, DnsPacket.parse(orig)!!, answer)
        assertEquals(28 + answer.size, r.size)
        assertArrayEquals(byteArrayOf(10, 111, 0, 1), r.copyOfRange(12, 16))  // from the DNS
        assertArrayEquals(byteArrayOf(10, 111, 0, 2), r.copyOfRange(16, 20))  // to the phone
        assertEquals(53, ((r[20].toInt() and 0xFF) shl 8) or (r[21].toInt() and 0xFF))
        assertEquals(40000, ((r[22].toInt() and 0xFF) shl 8) or (r[23].toInt() and 0xFF))
        var sum = 0
        for (i in 0 until 20 step 2) sum += ((r[i].toInt() and 0xFF) shl 8) or (r[i + 1].toInt() and 0xFF)
        while (sum shr 16 != 0) sum = (sum and 0xFFFF) + (sum shr 16)
        assertEquals(0xFFFF, sum)
        assertArrayEquals(answer, r.copyOfRange(28, r.size))
    }
}
