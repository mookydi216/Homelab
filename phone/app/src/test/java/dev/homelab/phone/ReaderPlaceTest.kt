package dev.homelab.phone

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Test

/** Owner report 2026-11-27: an audiobook's saved place must reopen the matching book page. */
class ReaderPlaceTest {
    @Test fun audioPlaceOpensTheSyncedPage() {
        val pos = JSONObject().put("i", -1).put("f", 0.25).put("ms", 60_000L)
        assertEquals(25, readerStartPage(pos, 101))
    }

    @Test fun textPlaceWinsAndStaysInsideTheBook() {
        assertEquals(7, readerStartPage(JSONObject().put("i", 7).put("f", 0.9), 100))
        assertEquals(99, readerStartPage(JSONObject().put("i", 500), 100))
        assertEquals(0, readerStartPage(null, 100))
    }
}
