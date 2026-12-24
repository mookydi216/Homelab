package dev.homelab.phone

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** Pure state checks for shared multi-select; no Compose UI or device needed. */
class SelectionUiTest {
    private data class Row(val id: String)

    private val key: (Row) -> String = { it.id }

    @Test fun selectAllIsAdditiveAndIgnoresRowsWithNoId() {
        val state = SelectionState(key)
        state.toggle(Row("a"))
        state.selectAll(listOf(Row("b"), Row(""), Row("c")))
        assertTrue(state.active)
        assertEquals(setOf("a", "b", "c"), state.selected)
        state.toggle(Row("b"))
        assertEquals(setOf("a", "c"), state.selected)
    }

    @Test fun clearLeavesNoActiveSelection() {
        val state = SelectionState(key)
        state.selectAll(listOf(Row("x"), Row("y")))
        assertTrue(state.active)
        state.clear()
        assertFalse(state.active)
        assertEquals(emptySet<String>(), state.selected)
    }
}
