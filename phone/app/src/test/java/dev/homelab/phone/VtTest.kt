package dev.homelab.phone

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class VtTest {
    private fun vt(cols: Int = 10, rows: Int = 4, replies: MutableList<String> = mutableListOf()) = Vt(cols, rows) { replies += it }

    @Test
    fun plainTextWrapsAndScrolls() {
        val v = vt()
        v.feed("hello\r\nworld\r\n0123456789AB")
        assertEquals("hello\nworld\n0123456789\nAB", v.text())
        v.feed("\r\nnext")
        assertEquals("world\n0123456789\nAB\nnext", v.text())
        assertEquals("hello", String(CharArray(5) { v.scrollback.last()[it].ch }))
    }

    @Test
    fun cursorMovesAndErases() {
        val v = vt()
        v.feed("abcdef\u001b[1;3H")                   // row 1, column 3
        assertEquals(0, v.cursorRow); assertEquals(2, v.cursorCol)
        v.feed("\u001b[K")                            // erase to the end of the line
        assertEquals("ab", v.text().lines()[0])
        v.feed("\u001b[2J\u001b[4;10HX")               // clear, then the last cell
        assertEquals("\n\n\n         X", v.text())
        v.feed("\u001b[A\u001b[3DY")                   // up one, left three
        assertEquals("      Y", v.text().lines()[2])
    }

    @Test
    fun colorsAndAttributes() {
        val v = vt()
        v.feed("\u001b[1;31mR\u001b[38;5;208mO\u001b[38;2;1;2;3mT\u001b[0mn")
        val r = v.row(0)
        assertTrue(r[0].bold); assertEquals(1, r[0].fg)
        assertEquals(208, r[1].fg)
        assertEquals(0x1000000 or (1 shl 16) or (2 shl 8) or 3, r[2].fg)
        assertEquals(-1, r[3].fg); assertFalse(r[3].bold)
        v.feed("\u001b[7;44mI")
        assertTrue(v.row(0)[4].inverse); assertEquals(4, v.row(0)[4].bg)
    }

    @Test
    fun alternateScreenKeepsTheShell() {
        val v = vt(cols = 20)
        v.feed("$ top\r\n")
        v.feed("\u001b[?1049h\u001b[H\u001b[2Jtop - 10:00")   // what top / nano do
        assertTrue(v.altScreen)
        assertEquals("top - 10:00", v.text().lines()[0])
        v.feed("\u001b[?1049l")
        assertFalse(v.altScreen)
        assertEquals("$ top", v.text().lines()[0])
        assertEquals(1, v.cursorRow)
    }

    @Test
    fun scrollRegionLikeAPager() {
        val v = vt(rows = 5)
        v.feed("head\r\n1\r\n2\r\n3\r\nfoot")
        v.feed("\u001b[2;4r\u001b[4;1H\n")            // region rows 2-4, line feed at its bottom
        assertEquals("head\n2\n3\n\nfoot", v.text())
        v.feed("\u001b[2;1H\u001b[L")                 // insert a line at the top of the region
        assertEquals("head\n\n2\n3\nfoot", v.text())
        v.feed("\u001b[M")                            // and delete it again
        assertEquals("head\n2\n3\n\nfoot", v.text())
        assertTrue(v.scrollback.isEmpty())           // nothing from inside a region goes to the history
    }

    @Test
    fun insertDeleteCharsAndLineDrawing() {
        val v = vt()
        v.feed("abcdef\r\u001b[2C\u001b[2P")          // delete "cd"
        assertEquals("abef", v.text().lines()[0])
        v.feed("\u001b[2@")                           // insert two blanks
        assertEquals("ab  ef", v.text().lines()[0])
        v.feed("\r\n\u001b(0lqk\u001b(B")              // a box corner in DEC graphics
        assertEquals("┌─┐", v.text().lines()[1])
    }

    @Test
    fun answersCursorAndDeviceQueries() {
        val replies = mutableListOf<String>()
        val v = vt(replies = replies)
        v.feed("\u001b[3;5H\u001b[6n\u001b[c")
        assertEquals(listOf("\u001b[3;5R", "\u001b[?1;2c"), replies)
    }

    @Test
    fun keysFollowTheCursorKeyMode() {
        val v = vt()
        assertEquals("\u001b[A", v.key(Vt.Key.UP))
        v.feed("\u001b[?1h")
        assertEquals("\u001bOA", v.key(Vt.Key.UP))
        assertEquals("\u0003", Vt.ctrl('c'))
        assertEquals("\u001a", Vt.ctrl('Z'))
    }

    @Test
    fun resizeKeepsTheCursorLine() {
        val v = vt(cols = 10, rows = 4)
        v.feed("1\r\n2\r\n3\r\n4")
        v.resize(12, 2)
        assertEquals("3\n4", v.text())
        assertEquals(1, v.cursorRow)
        v.resize(12, 4)
        assertEquals(12, v.cols)
        assertEquals("3\n4\n\n", v.text())
    }

    @Test
    fun oscTitlesAreIgnored() {
        val v = vt()
        v.feed("\u001b]0;user@pc: ~\u0007ok\u001b]2;t\u001b\\!")
        assertEquals("ok!", v.text().lines()[0])
    }
}
