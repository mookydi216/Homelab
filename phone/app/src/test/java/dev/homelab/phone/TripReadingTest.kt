package dev.homelab.phone

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class TripReadingTest {
    @Test fun aChapterIsFinishedWhenMarkedReadOrAlmostAtTheEnd() {
        assertTrue(TripReading.finished(true, null))
        assertTrue(TripReading.finished(false, 0.97))
        assertTrue(TripReading.finished(false, 1.0))
        assertFalse(TripReading.finished(false, 0.5))
        assertFalse(TripReading.finished(false, null))
    }

    @Test fun sensorBodyOnlyCarriesWhatWasRead() {
        val b = AssistantSensors.body(38.7, -9.1, 12f, 1.5f, null, null, 54 to true, "wifi", 4000, null, 1008.5f)
        assertEquals(38.7, b.getDouble("lat"), 0.0)
        assertEquals(54, b.getInt("batt")); assertTrue(b.getBoolean("chg")); assertEquals("wifi", b.getString("net"))
        assertEquals(4000, b.getInt("steps")); assertFalse(b.has("light")); assertFalse(b.has("alt"))
        val noFix = AssistantSensors.body(null, null, null, null, null, null, null, "none", null, null, null)
        assertFalse(noFix.has("lat")); assertEquals("none", noFix.getString("net"))
    }

    @Test fun packRunWaitsForTheNextWeekdayMorning() {
        val zone = java.time.ZoneId.of("UTC")
        fun ms(y: Int, mo: Int, d: Int, h: Int, mi: Int) = java.time.ZonedDateTime.of(y, mo, d, h, mi, 0, 0, zone).toInstant().toEpochMilli()
        // Wednesday 2026-12-02 06:00, pack at 06:45 -> 45 min later the same day
        assertEquals(45 * 60_000L, TripWorker.delayUntil("06:45", ms(2026, 12, 2, 6, 0), zone))
        // Wednesday 07:00 -> Thursday 06:45
        assertEquals((23 * 60 + 45) * 60_000L, TripWorker.delayUntil("06:45", ms(2026, 12, 2, 7, 0), zone))
        // Friday 07:00 -> Monday 06:45 (the weekend is skipped)
        assertEquals((3 * 24 * 60 - 15) * 60_000L, TripWorker.delayUntil("06:45", ms(2026, 12, 4, 7, 0), zone))
    }
}
