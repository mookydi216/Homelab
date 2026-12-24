package dev.homelab.phone

import org.junit.Assert.assertEquals
import org.junit.Test

/** PHONE-BUG-06: filtered/reordered lists must have unique, stable keys. */
class StableKeysTest {
    private data class Row(val id: String, val name: String)

    @Test fun duplicateAndMissingIdsGetUniqueFallbacks() {
        val rows = listOf(Row("a", "first"), Row("a", "second"), Row("", "third"))
        val keys = safeKeys(rows) { it.id.ifBlank { null } }
        assertEquals(3, keys.toSet().size)
        assertEquals("a", keys[0])
        assertEquals(rows[1].name, rows[keys[1].toString().substringAfter('~').substringBefore('~').toInt()].name)
    }

    @Test fun keysDoNotDependOnListPositionForRealIds() {
        val rows = listOf(Row("x", "1"), Row("y", "2"))
        assertEquals(listOf("x", "y"), safeKeys(rows) { it.id })
        assertEquals(listOf("y", "x"), safeKeys(rows.reversed()) { it.id })
    }
}
