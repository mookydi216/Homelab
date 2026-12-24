package dev.homelab

import dev.homelab.BatterySaver.Plan
import org.junit.Assert.assertEquals
import org.junit.Test

class BatterySaverTest {
    @Test
    fun aStillWatchOnlySendsHeartbeats() {
        assertEquals(Plan.BEAT, BatterySaver.plan(80, false, moved = false, hasFix = true, forced = false, boosted = false).first)
        // ...but the very first fix is always taken, and moving takes a new one
        assertEquals(Plan.FIX, BatterySaver.plan(80, false, moved = false, hasFix = false, forced = false, boosted = false).first)
        assertEquals(Plan.FIX, BatterySaver.plan(80, false, moved = true, hasFix = true, forced = false, boosted = false).first)
    }

    @Test
    fun lowBatteryRestsTheGpsUnlessSomeoneIsLooking() {
        assertEquals(Plan.BEAT, BatterySaver.plan(9, false, moved = true, hasFix = true, forced = false, boosted = false).first)
        assertEquals(Plan.FIX, BatterySaver.plan(9, true, moved = true, hasFix = true, forced = false, boosted = false).first)  // charging
        assertEquals(Plan.FIX, BatterySaver.plan(5, false, moved = false, hasFix = true, forced = true, boosted = false).first)  // locate now
        assertEquals(Plan.FIX, BatterySaver.plan(5, false, moved = false, hasFix = true, forced = false, boosted = true).first)
    }

    @Test
    fun theIntervalDoublesAtTwentyPercent() {
        assertEquals(300, BatterySaver.interval(300, 21, false, false))
        assertEquals(600, BatterySaver.interval(300, 20, false, false))
        assertEquals(300, BatterySaver.interval(300, 15, true, false))   // charging
        assertEquals(30, BatterySaver.interval(30, 15, false, true))     // boosted
        assertEquals(3600, BatterySaver.interval(3000, 10, false, false))
    }
}
