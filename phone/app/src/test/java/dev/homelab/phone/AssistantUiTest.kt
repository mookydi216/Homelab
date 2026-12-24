package dev.homelab.phone

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** 2026-11-30: the habit assistant's screen helpers. */
class AssistantUiTest {
    @Test fun levelsFallBackToAsk() {
        val st = JSONObject().put("autonomy", JSONObject().put("media", "auto"))
        assertEquals("auto", AssistantUi.level(st, "media"))
        assertEquals("suggest", AssistantUi.level(st, "home"))
        assertEquals("suggest", AssistantUi.level(null, "media"))
    }

    @Test fun flagsReadSqliteIntsAndBooleans() {
        assertTrue(AssistantUi.flag(JSONObject().put("undone", 1), "undone"))
        assertTrue(AssistantUi.flag(JSONObject().put("undone", true), "undone"))
        assertFalse(AssistantUi.flag(JSONObject().put("undone", 0), "undone"))
        assertFalse(AssistantUi.flag(JSONObject(), "undone"))
    }

    @Test fun homeShowsThreeAndTimesReadWell() {
        assertEquals(3, AssistantUi.homeRows(List(5) { JSONObject() }).size)
        assertEquals("72%", AssistantUi.pct(0.724))
        val now = 1_000_000_000_000L
        assertEquals("just now", AssistantUi.ago(now / 1000.0, now))
        assertEquals("5 min ago", AssistantUi.ago(now / 1000.0 - 300, now))
        assertEquals("2 h ago", AssistantUi.ago(now / 1000.0 - 7200, now))
        assertEquals(8, AssistantUi.AREAS.size)
    }
}

class RecallUiTest {
    @Test fun daysAndLabels() {
        val d = RecallUi.days(1_800_000_000_000L, 3)
        assertEquals(3, d.size)
        assertEquals("Today", d[0].second)
        assertEquals("Yesterday", d[1].second)
        assertEquals("Gaming PC", RecallUi.screenName("gaming"))
        assertEquals("Server", RecallUi.screenName("pc"))
        assertEquals("2 MB", RecallUi.size(2L shl 20))
        assertEquals("1.5 GB", RecallUi.size(3L shl 29))
    }
}

class RecallPhoneNameTest {
    @Test fun phoneScreenName() = assertEquals("Phone", RecallUi.screenName("phone"))
}
