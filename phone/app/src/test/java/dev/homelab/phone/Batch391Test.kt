package dev.homelab.phone

import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import java.time.LocalDate

/** 3.91: word forms, lyric timing, calendar repeats and timetable, the menu places of the new pages. */
@RunWith(RobolectricTestRunner::class)
class Batch391Test {
    private val ctx = org.robolectric.RuntimeEnvironment.getApplication()

    @Test fun wordForms() {
        assertEquals(listOf("stopped", "stopp", "stop", "stoppe"), Dictionary.candidates("“Stopped,”", emptyList()))
        assertTrue("went" in Dictionary.candidates("went", listOf("go")) && "go" in Dictionary.candidates("went", listOf("go")))
        assertEquals("cities", Dictionary.candidates("cities", emptyList())[0]); assertTrue("city" in Dictionary.candidates("cities", emptyList()))
        assertFalse(Dictionary.ready(ctx))
    }

    @Test fun lyricTiming() {
        val t = listOf(1000L, 5000L, 9000L)
        assertEquals(-1, lyricLine(t, 0)); assertEquals(0, lyricLine(t, 1000)); assertEquals(1, lyricLine(t, 8999)); assertEquals(2, lyricLine(t, 60_000)); assertEquals(-1, lyricLine(emptyList(), 5))
    }

    private fun ev(vararg kv: Pair<String, Any>) = JSONObject().put("title", "t").apply { kv.forEach { (k, v) -> put(k, v) } }
    private fun days(e: JSONObject, a: String, b: String) = Agenda.between(listOf(e), LocalDate.parse(a), LocalDate.parse(b)).map { it.start.toLocalDate().toString() }

    @Test fun calendarRepeatsLikeTheServer() {
        assertEquals(listOf("2026-03-31", "2026-05-31"), days(ev("start" to "2026-01-31", "end" to "2026-01-31", "all_day" to true, "repeat" to "month"), "2026-02-01", "2026-05-31"))
        assertEquals(listOf("2028-02-29"), days(ev("start" to "2020-02-29", "end" to "2020-02-29", "all_day" to true, "repeat" to "year"), "2026-01-01", "2028-12-31"))
        assertEquals(listOf("2026-01-05", "2026-01-19"), days(ev("start" to "2026-01-05T09:00", "end" to "2026-01-05T10:00", "repeat" to "week", "until" to "2026-01-19",
            "skip" to org.json.JSONArray(listOf("2026-01-12"))), "2026-01-01", "2026-03-01"))
        assertEquals(listOf("2026-01-01"), days(ev("start" to "2026-01-01", "end" to "2026-01-03", "all_day" to true), "2026-01-03", "2026-01-09"))
        assertEquals(listOf("2026-06-01", "2026-06-02"), days(ev("start" to "2010-01-01T08:00", "end" to "2010-01-01T09:00", "repeat" to "day"), "2026-06-01", "2026-06-02"))
        assertEquals(emptyList<String>(), days(ev("start" to "2026-06-01", "end" to "2026-06-01", "gone" to true), "2026-06-01", "2026-06-02"))
    }

    @Test fun calendarStoreKeepsChangesUntilSent() {
        Agenda.put(ctx, "s1", JSONObject().put("title", "Dentist").put("start", "2099-01-01T10:00").put("end", "2099-01-01T11:00"))
        val s = Agenda.load(ctx, "s1"); val id = s.events.keys.single()
        assertEquals(setOf(id), s.waiting); Agenda.remove(ctx, "s1", id); assertTrue(Agenda.load(ctx, "s1").events.getValue(id).optBoolean("gone"))
    }

    @Test fun timetable() {
        val w = JSONObject("""{"activeId":"a","calendars":[{"id":"a","slots":[{"s":"08:00","e":"09:00"},{"s":"09:00","e":"10:00"},{"s":"10:30","e":"11:30"}],
            "days":[[{"n":"Math"},{"n":"Math"},{"n":"Art","loc":"B2"}],[null,null,null],[],[],[],[],[]]}]}""")
        assertEquals(listOf(Triple("Math", "08:00", "10:00"), Triple("Art", "10:30", "11:30")), Agenda.lessons(w, 1)); assertEquals(emptyList<Any>(), Agenda.lessons(w, 2)); assertEquals(emptyList<Any>(), Agenda.lessons(null, 1))
    }

    @Test fun newPagesHaveTheirPlace() {
        assertEquals("Files", Menu.whereIs("Photo clean-up")); assertEquals("Server › Messages and calendar", Menu.whereIs("Calendar"))
        for (p in listOf("quotes", "mangatext", "kicad", "parts", "uptime", "catalogue", "canary", "versions", "spare", "sunrise", "tvframe", "contacts", "agenda")) assertTrue(p, p in Menu.placed)
        assertEquals("/a?x=1&w=2", sized("/a?x=1", "w=2")); assertEquals("/a?w=2", sized("/a", "w=2"))
    }
}
