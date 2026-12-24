package dev.homelab

import androidx.compose.ui.graphics.Color
import org.junit.Assert.assertEquals
import org.junit.Test

class SimDrawPaletteTest {
    @Test
    fun alphaPaletteIsQuantisedButKeepsTheBaseColour() {
        val base = Color(0xFF52D6A0)
        assertEquals(0.5f, faded(base, 0.5f).alpha, 0.01f)
        assertEquals(base.red, faded(base, 0.5f).red, 0.001f)
        assertEquals(base.green, faded(base, 0.5f).green, 0.001f)
        assertEquals(0f, faded(base, -1f).alpha, 0.001f)
        assertEquals(1f, faded(base, 2f).alpha, 0.001f)
    }
}
