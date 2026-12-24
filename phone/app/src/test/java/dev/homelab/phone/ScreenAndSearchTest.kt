package dev.homelab.phone

import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class ScreenAndSearchTest {
    private fun move(down: Boolean) = JSONObject().put("type", "move").put("down", down).put("x", 0.1).put("y", 0.2)

    @Test fun onlyMovesWithTheSameButtonAreMerged() {
        assertTrue(sameMove(move(true), move(true)))
        assertFalse(sameMove(move(true), move(false)))                       // letting go must always be sent
        assertFalse(sameMove(move(true), JSONObject().put("type", "tap")))
    }

    private fun row(id: String, title: String, vararg names: String) =
        JSONObject().put("id", id).put("title", title).put("names", JSONArray(names.toList()))

    @Test fun oneResultPerSeries() {
        val online = listOf(row("a", "Hoshikita Kirara wa Kiramekitai!", "Kirara Hoshikita Wants to Shine!"), row("b", "Other"))
        val extras = listOf(row("w1", "Kirara Hoshikita wants to shine"), row("w2", "Exact one"))
        assertEquals(listOf(listOf("w2"), listOf("a", "w1"), listOf("b")),
            groupManga("exact ONE", online, extras).map { g -> g.map { it.optString("id") } })
    }
}
