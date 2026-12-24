package dev.homelab.phone

import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.ByteArrayInputStream
import java.io.IOException
import java.io.InputStream

/** 2026-12-23 review: the rules behind sync, the offline queue and sharing (no Android needed). */
class PhoneCoreTest {
    /** Hands over at most 3 bytes per call and never skips, like some file providers do. */
    private class Slow(data: ByteArray) : InputStream() {
        private val inner = ByteArrayInputStream(data)
        override fun read(): Int = inner.read()
        override fun read(b: ByteArray, off: Int, len: Int): Int = inner.read(b, off, minOf(len, 3))
        override fun skip(n: Long): Long = 0
    }
    private val ten = ByteArray(10) { it.toByte() }

    @Test fun aSlowStreamStillFillsTheBuffer() {
        val buf = ByteArray(8)
        val s = Slow(ten)
        assertEquals(8, readFull(s, buf))
        assertArrayEquals(ten.copyOf(8), buf)
        assertEquals(2, readFull(s, buf))
        assertEquals(0, readFull(s, buf))
    }

    @Test fun skippingLandsOnTheRightByte() {
        val s = Slow(ten)
        skipFully(s, 7)
        assertEquals(7, s.read())
        assertTrue(runCatching { skipFully(s, 5) }.exceptionOrNull() is IOException)
    }

    @Test fun onlyUnchangedFilesMayBeFreed() {
        assertTrue(sentAsItIsNow(5, 100, 5, 90))
        assertFalse(sentAsItIsNow(5, 100, 6, 90))
        assertFalse(sentAsItIsNow(5, 100, 5, 101))
    }

    @Test fun aSentChangeLeavesTheQueueAndNothingElse() {
        fun c(p: String) = JSONObject().put("p", p)
        val q = JSONArray().put(c("a")).put(c("b")).put(c("a"))
        val rest = Away.without(q, c("a"))
        assertEquals(listOf("b", "a"), (0 until rest.length()).map { rest.getJSONObject(it).getString("p") })
        assertEquals(3, Away.without(q, c("other")).length())
    }

    @Test fun sharedFilesWithOneNameAllArrive() {
        val taken = HashSet<String>()
        assertEquals(listOf("a.jpg", "a (2).jpg", "a (3).jpg", "a", "a (2)"),
            listOf("a.jpg", "a.jpg", "a.jpg", "a", "a").map { freeName(it, taken) })
    }

    @Test fun aStoredChapterIsNotNewAgain() {
        assertFalse(PhoneWatch.isNewer(10.2, 10.2f.toDouble()))
        assertTrue(PhoneWatch.isNewer(10.3, 10.2f.toDouble()))
        assertEquals("ワンピース 2", PhoneWatch.norm("ワンピース: 2!"))
    }

    @Test fun onlyARefusalDropsAPicture() {
        assertFalse(PhoneRecall.tryLater(Api.HttpError(400, "not a picture")))
        assertTrue(PhoneRecall.tryLater(Api.HttpError(401, "sign in")))
        assertTrue(PhoneRecall.tryLater(Api.NoServer(502, "away")))
        assertTrue(noPicture(null)); assertTrue(noPicture(Api.HttpError(404, "none")))
        assertFalse(noPicture(IOException("no network"))); assertFalse(noPicture(Api.NoServer(530, "away")))
    }

    @Test fun aBrokenCodePeriodCountsAsThirty() {
        assertEquals(30, parseOtpAuth("otpauth://totp/A:b?secret=JBSWY3DPEHPK3PXP&period=0")!!.totpPeriod)
        assertEquals(60, parseOtpAuth("otpauth://totp/A:b?secret=JBSWY3DPEHPK3PXP&period=60")!!.totpPeriod)
    }

    @Test fun aSecondClashKeepsTheFirstCopy() {
        fun e(id: String, pw: String) = VaultEntry(id, id, "u", pw, "", "")
        val base = listOf(e("d", "old"), e("d-2", "first"))
        val r = mergeVault(base, listOf(e("d", "mine"), e("d-2", "first")), listOf(e("d", "theirs"), e("d-2", "first"))).associate { it.id to it.password }
        assertEquals(mapOf("d" to "mine", "d-2" to "first", "d-3" to "theirs"), r)
    }

    @Test fun aHugeScrollCountIsHarmless() {
        val v = Vt(10, 4)
        v.feed("ab\u001b[2147483647S\u001b[2147483647T\u001b[1;1H\u001b[2147483647Pok")
        assertEquals("ok", v.text().trim())
        assertTrue(v.scrollback.size <= 4)
    }
}
