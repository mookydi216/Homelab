package dev.homelab.phone

import okhttp3.OkHttpClient
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotSame
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Test

/** PHONE-11: reuse clients for the same timeout and don't write traffic prefs on every request. */
class NetworkCachingTest {
    @Test fun trafficWritesAreBatched() {
        assertFalse(trafficFlushDue(10_000L, 1_000L))
        assertTrue(trafficFlushDue(11_000L, 1_000L))
    }

    @Test fun clientForTimeoutKeepsTheSharedPoolAndExactTimeout() {
        val base = OkHttpClient()
        val short = okHttpClientFor(base, 3_000)
        val long = okHttpClientFor(base, 120_000)
        assertNotSame(short, long)
        assertEquals(3_000, short.readTimeoutMillis)
        assertEquals(120_000, long.readTimeoutMillis)
        assertSame(base.connectionPool, short.connectionPool)
        assertSame(base.dispatcher, long.dispatcher)
    }
}
