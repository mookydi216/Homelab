package dev.homelab.phone

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/** PHONE-08 / PHONE-BUG-03: unchanged alerts and unchanged pruning must not rewrite prefs. */
class AlertLogTest {
    private fun row(id: String, t: Long) = JSONObject().put("id", id).put("x", id).put("t", t)

    @Test fun sameAlertIdsDoNotNeedAWrite() {
        val stored = listOf(row("a", 1_000L))
        assertNull(mergeAlertLog(stored, listOf(Alert("a", "text")), 2_000L))
        assertNull(mergeAlertLog(emptyList(), emptyList(), 2_000L))
    }

    @Test fun newAlertIsAppended() {
        val updated = mergeAlertLog(listOf(row("a", 1_000L)), listOf(Alert("a", "x"), Alert("b", "new")), 2_000L)
        assertEquals(listOf("a", "b"), updated!!.map { it.optString("id") })
        assertEquals("new", updated[1].optString("x"))
        assertEquals(2_000L, updated[1].optLong("t"))
    }

    @Test fun expiredAndOverlongHistoryIsPrunedWithoutNewAlerts() {
        val now = 100L * 86400_000L
        assertNull(mergeAlertLog(listOf(row("fresh", now - 1_000L)), emptyList(), now))
        assertEquals(emptyList<JSONObject>(), mergeAlertLog(listOf(row("old", 1_000L)), listOf(Alert("old", "x")), now))
        val many = (0 until 305).map { row("a$it", now - it - 1L) }
        val kept = mergeAlertLog(many, listOf(Alert("a0", "x")), now)!!
        assertEquals(300, kept.size)
        assertEquals("a5", kept.first().optString("id"))
    }
}
