package dev.homelab.phone

/**
 * A small VT100 / xterm terminal: turns what the shell prints (text plus escape codes) into a grid of
 * cells, so full-screen programs such as `top`, `nano` and `htop` work (I6). Pure Kotlin on purpose,
 * so it is unit-tested off the phone (VtTest).
 *
 * Covers what those programs use: cursor moves, erase / insert / delete, scroll regions, the
 * alternate screen, colours (16, 256 and 24-bit), bold / underline / inverse, DEC line drawing, tab
 * stops, auto-wrap, and the replies to "where is the cursor?" / "what are you?". [reply] sends those
 * answers back to the shell.
 */
class Vt(cols: Int = 80, rows: Int = 24, private val reply: (String) -> Unit = {}) {
    /** One character cell. Colours: -1 = default, 0..255 = palette, 0x1000000 or more = 24-bit RGB. */
    data class Cell(val ch: Char = ' ', val fg: Int = -1, val bg: Int = -1, val bold: Boolean = false,
                    val underline: Boolean = false, val inverse: Boolean = false)

    var cols = cols
        private set
    var rows = rows
        private set
    var cursorRow = 0
        private set
    var cursorCol = 0
        private set
    var cursorVisible = true
        private set
    /** Arrow keys send ESC O A (application mode) instead of ESC [ A. */
    var appCursorKeys = false
        private set
    var altScreen = false
        private set

    private var main = blank(rows)
    private var alt = blank(rows)
    private val grid get() = if (altScreen) alt else main
    /** Lines that scrolled off the top of the main screen (newest last). */
    val scrollback = ArrayList<Array<Cell>>()

    private var pen = Cell()
    private var top = 0
    private var bottom = rows - 1
    private var wrapPending = false
    private var autoWrap = true
    private var originMode = false
    private var lineDrawing = false
    private var saved = IntArray(2)
    private var savedPen = Cell()
    private var tabs = BooleanArray(cols) { it % 8 == 0 }

    // parser state
    private var state = 0  // 0 text, 1 ESC, 2 CSI, 3 OSC, 4 charset, 5 OSC/DCS ESC
    private val params = StringBuilder()

    private fun blank(n: Int) = ArrayList<Array<Cell>>().apply { repeat(n) { add(Array(cols) { Cell() }) } }
    private fun blankCell() = Cell(bg = pen.bg)

    fun row(r: Int): Array<Cell> = grid[r]

    /** Feed what the shell printed (already decoded from UTF-8). */
    fun feed(text: String) {
        for (c in text) put(c)
        if (scrollback.size > 2000) scrollback.subList(0, scrollback.size - 2000).clear()
    }

    private fun put(c: Char) {
        when (state) {
            0 -> text(c)
            1 -> escape(c)
            2 -> if (c in '@'..'~') { csi(c); state = 0 } else params.append(c)
            3 -> when (c) { '\u0007' -> state = 0; '\u001b' -> state = 5; else -> {} }  // OSC: window title, ignored
            4 -> { lineDrawing = c == '0'; state = 0 }                                   // ESC ( 0 / ESC ( B
            5 -> state = 0                                                                // the "\" of ESC \
        }
    }

    private fun text(c: Char) {
        when (c) {
            '\u001b' -> state = 1
            '\r' -> { cursorCol = 0; wrapPending = false }
            '\n', '\u000b', '\u000c' -> lineFeed()
            '\b' -> { if (cursorCol > 0) cursorCol--; wrapPending = false }
            '\t' -> { cursorCol = nextTab(); wrapPending = false }
            '\u0007', '\u0000', '\u000e', '\u000f' -> {}
            else -> if (c >= ' ') print(c)
        }
    }

    private fun print(raw: Char) {
        val c = if (lineDrawing) DEC_GRAPHICS[raw] ?: raw else raw
        if (wrapPending) {
            wrapPending = false
            cursorCol = 0
            lineFeed()
        }
        grid[cursorRow][cursorCol] = pen.copy(ch = c)
        if (cursorCol == cols - 1) wrapPending = autoWrap else cursorCol++
    }

    private fun lineFeed() {
        wrapPending = false
        if (cursorRow == bottom) scrollUp(1) else if (cursorRow < rows - 1) cursorRow++
    }

    /** Lines from [from] to [bottom] move up; what leaves the top of the main screen goes to the scrollback. */
    private fun scrollUp(n: Int, from: Int = top) {
        repeat(n) {
            val gone = grid.removeAt(from)
            if (!altScreen && from == 0) scrollback += gone
            grid.add(bottom, Array(cols) { blankCell() })
        }
    }

    private fun scrollDown(n: Int, from: Int = top) {
        repeat(n) {
            grid.removeAt(bottom)
            grid.add(from, Array(cols) { blankCell() })
        }
    }

    private fun nextTab(): Int {
        var c = cursorCol + 1
        while (c < cols - 1 && !tabs[c]) c++
        return c.coerceAtMost(cols - 1)
    }

    private fun escape(c: Char) {
        state = 0
        when (c) {
            '[' -> { state = 2; params.clear() }
            ']', 'P', '_', '^' -> state = 3
            '(', ')', '*', '+' -> state = 4
            '7' -> saveCursor()
            '8' -> restoreCursor()
            'D' -> lineFeed()
            'E' -> { cursorCol = 0; lineFeed() }
            'M' -> { wrapPending = false; if (cursorRow == top) scrollDown(1) else if (cursorRow > 0) cursorRow-- }
            'H' -> tabs[cursorCol] = true
            'c' -> reset()
            '=', '>' -> {}  // keypad modes
        }
    }

    private fun saveCursor() { saved = intArrayOf(cursorRow, cursorCol); savedPen = pen }
    private fun restoreCursor() {
        cursorRow = saved[0].coerceIn(0, rows - 1); cursorCol = saved[1].coerceIn(0, cols - 1); pen = savedPen; wrapPending = false
    }

    private fun reset() {
        main = blank(rows); alt = blank(rows); altScreen = false; pen = Cell(); top = 0; bottom = rows - 1
        cursorRow = 0; cursorCol = 0; cursorVisible = true; appCursorKeys = false; autoWrap = true; originMode = false
        lineDrawing = false; tabs = BooleanArray(cols) { it % 8 == 0 }
    }

    private fun csi(final: Char) {
        val raw = params.toString()
        val private = raw.startsWith("?")
        val nums = raw.trimStart('?', '>', '=').split(';').map { it.toIntOrNull() ?: -1 }
        // capped: a huge count (a binary file printed by accident) would overflow or loop for minutes
        fun p(i: Int, default: Int = 1) = nums.getOrNull(i)?.takeIf { it > 0 }?.coerceAtMost(9999) ?: default
        fun p0(i: Int) = nums.getOrNull(i)?.takeIf { it >= 0 } ?: 0
        if (private && (final == 'h' || final == 'l')) return modes(nums, final == 'h')
        if (raw.startsWith(">")) { if (final == 'c') reply("\u001b[>0;0;0c"); return }
        when (final) {
            'A' -> moveTo(cursorRow - p(0), cursorCol)
            'B', 'e' -> moveTo(cursorRow + p(0), cursorCol)
            'C', 'a' -> moveTo(cursorRow, cursorCol + p(0))
            'D' -> moveTo(cursorRow, cursorCol - p(0))
            'E' -> moveTo(cursorRow + p(0), 0)
            'F' -> moveTo(cursorRow - p(0), 0)
            'G', '`' -> moveTo(cursorRow, p(0) - 1)
            'd' -> moveTo((if (originMode) top else 0) + p(0) - 1, cursorCol)
            'H', 'f' -> moveTo((if (originMode) top else 0) + p(0) - 1, p(1) - 1)
            'J' -> eraseDisplay(p0(0))
            'K' -> eraseLine(p0(0))
            'L' -> if (cursorRow in top..bottom) scrollDown(p(0).coerceAtMost(bottom - cursorRow + 1), cursorRow)
            'M' -> if (cursorRow in top..bottom) deleteLines(p(0).coerceAtMost(bottom - cursorRow + 1))
            'P' -> deleteChars(p(0))
            '@' -> insertChars(p(0))
            'X' -> for (c in cursorCol until (cursorCol + p(0)).coerceAtMost(cols)) grid[cursorRow][c] = blankCell()
            'S' -> scrollUp(p(0).coerceAtMost(bottom - top + 1))
            'T' -> scrollDown(p(0).coerceAtMost(bottom - top + 1))
            'r' -> {
                top = (p(0) - 1).coerceIn(0, rows - 1); bottom = (p(1, rows) - 1).coerceIn(0, rows - 1)
                if (top >= bottom) { top = 0; bottom = rows - 1 }
                moveTo(if (originMode) top else 0, 0)
            }
            'm' -> sgr(nums)
            's' -> saveCursor()
            'u' -> restoreCursor()
            'n' -> when (p0(0)) {
                6 -> reply("\u001b[${cursorRow + 1 - (if (originMode) top else 0)};${cursorCol + 1}R")
                5 -> reply("\u001b[0n")
            }
            'c' -> reply("\u001b[?1;2c")
            'g' -> if (p0(0) == 3) tabs.fill(false) else tabs[cursorCol] = false
            // 'h' / 'l' 4 (insert mode) is rarely used: typing always overwrites
        }
    }

    private fun modes(nums: List<Int>, on: Boolean) {
        for (m in nums) when (m) {
            1 -> appCursorKeys = on
            6 -> { originMode = on; moveTo(if (on) top else 0, 0) }
            7 -> autoWrap = on
            25 -> cursorVisible = on
            47, 1047 -> switchScreen(on, false)
            1049 -> switchScreen(on, true)
        }
    }

    private fun switchScreen(on: Boolean, saveCursor: Boolean) {
        if (on == altScreen) return
        if (on) {
            if (saveCursor) saveCursor()
            alt = blank(rows)
            altScreen = true
        } else {
            altScreen = false
            if (saveCursor) restoreCursor()
        }
        top = 0; bottom = rows - 1; wrapPending = false
    }

    private fun moveTo(r: Int, c: Int) {
        val (lo, hi) = if (originMode) top to bottom else 0 to rows - 1
        cursorRow = r.coerceIn(lo, hi); cursorCol = c.coerceIn(0, cols - 1); wrapPending = false
    }

    private fun eraseLine(mode: Int) {
        val line = grid[cursorRow]
        val range = when (mode) { 0 -> cursorCol until cols; 1 -> 0..cursorCol; else -> 0 until cols }
        for (c in range) line[c] = blankCell()
    }

    private fun eraseDisplay(mode: Int) {
        when (mode) {
            0 -> { eraseLine(0); for (r in cursorRow + 1 until rows) grid[r] = Array(cols) { blankCell() } }
            1 -> { eraseLine(1); for (r in 0 until cursorRow) grid[r] = Array(cols) { blankCell() } }
            2 -> for (r in 0 until rows) grid[r] = Array(cols) { blankCell() }
            3 -> scrollback.clear()
        }
    }

    private fun deleteLines(n: Int) {
        repeat(n) {
            grid.removeAt(cursorRow)
            grid.add(bottom, Array(cols) { blankCell() })
        }
    }

    private fun deleteChars(n: Int) {
        val line = grid[cursorRow]
        for (c in cursorCol until cols) line[c] = if (c + n < cols) line[c + n] else blankCell()
    }

    private fun insertChars(n: Int) {
        val line = grid[cursorRow]
        for (c in cols - 1 downTo cursorCol) line[c] = if (c - n >= cursorCol) line[c - n] else blankCell()
    }

    private fun sgr(nums: List<Int>) {
        var i = 0
        val list = nums.ifEmpty { listOf(0) }
        while (i < list.size) {
            when (val n = list[i].coerceAtLeast(0)) {
                0 -> pen = Cell()
                1 -> pen = pen.copy(bold = true)
                22 -> pen = pen.copy(bold = false)
                4 -> pen = pen.copy(underline = true)
                24 -> pen = pen.copy(underline = false)
                7 -> pen = pen.copy(inverse = true)
                27 -> pen = pen.copy(inverse = false)
                in 30..37 -> pen = pen.copy(fg = n - 30)
                in 90..97 -> pen = pen.copy(fg = n - 90 + 8)
                39 -> pen = pen.copy(fg = -1)
                in 40..47 -> pen = pen.copy(bg = n - 40)
                in 100..107 -> pen = pen.copy(bg = n - 100 + 8)
                49 -> pen = pen.copy(bg = -1)
                38, 48 -> {
                    val color = when (list.getOrNull(i + 1)) {
                        5 -> list.getOrNull(i + 2)?.coerceIn(0, 255).also { i += 2 }
                        2 -> {
                            val (r, g, b) = Triple(list.getOrNull(i + 2) ?: 0, list.getOrNull(i + 3) ?: 0, list.getOrNull(i + 4) ?: 0)
                            i += 4
                            0x1000000 or ((r and 255) shl 16) or ((g and 255) shl 8) or (b and 255)
                        }
                        else -> null
                    }
                    if (color != null) pen = if (n == 38) pen.copy(fg = color) else pen.copy(bg = color)
                }
            }
            i++
        }
    }

    /** New window size (the phone turned, the keyboard opened): keep what fits, like xterm does. */
    fun resize(newCols: Int, newRows: Int) {
        if (newCols == cols && newRows == rows || newCols < 2 || newRows < 2) return
        fun fit(g: ArrayList<Array<Cell>>, active: Boolean, history: Boolean): ArrayList<Array<Cell>> {
            val lines = g.map { old -> Array(newCols) { c -> if (c < cols) old[c] else Cell() } }.toMutableList()
            while (lines.size > newRows) {
                // Fewer rows: drop empty space below the cursor first, then lines off the top.
                if (active && cursorRow >= newRows) { val gone = lines.removeAt(0); if (history) scrollback += gone; cursorRow-- }
                else lines.removeAt(lines.size - 1)
            }
            while (lines.size < newRows) lines.add(Array(newCols) { Cell() })
            return ArrayList(lines)
        }
        main = fit(main, !altScreen, true)
        alt = fit(alt, altScreen, false)
        cols = newCols; rows = newRows
        top = 0; bottom = rows - 1
        tabs = BooleanArray(cols) { it % 8 == 0 }
        cursorRow = cursorRow.coerceIn(0, rows - 1); cursorCol = cursorCol.coerceIn(0, cols - 1); wrapPending = false
    }

    /** The screen as plain text (tests, copying). */
    fun text(): String = (0 until rows).joinToString("\n") { r -> String(CharArray(cols) { grid[r][it].ch }).trimEnd() }

    /** What a key should send, given the cursor-key mode. */
    fun key(k: Key): String {
        val ss = if (appCursorKeys) "\u001bO" else "\u001b["
        return when (k) {
            Key.UP -> ss + "A"; Key.DOWN -> ss + "B"; Key.RIGHT -> ss + "C"; Key.LEFT -> ss + "D"
            Key.HOME -> ss + "H"; Key.END -> ss + "F"
            Key.PAGE_UP -> "\u001b[5~"; Key.PAGE_DOWN -> "\u001b[6~"; Key.DELETE -> "\u001b[3~"
            Key.ESC -> "\u001b"; Key.TAB -> "\t"; Key.ENTER -> "\r"; Key.BACKSPACE -> "\u007f"
        }
    }

    enum class Key { UP, DOWN, LEFT, RIGHT, HOME, END, PAGE_UP, PAGE_DOWN, DELETE, ESC, TAB, ENTER, BACKSPACE }

    companion object {
        /** DEC special graphics (ESC ( 0): the line-drawing set used for boxes and menus. */
        val DEC_GRAPHICS = mapOf(
            'j' to '┘', 'k' to '┐', 'l' to '┌', 'm' to '└', 'n' to '┼', 'q' to '─', 't' to '├', 'u' to '┤',
            'v' to '┴', 'w' to '┬', 'x' to '│', 'a' to '▒', '`' to '◆', 'f' to '°', 'g' to '±', 'o' to '⎺',
            's' to '⎽', 'y' to '≤', 'z' to '≥', '{' to 'π', '|' to '≠', '}' to '£', '~' to '·',
        )

        /** Ctrl+letter, as a terminal sends it (Ctrl-C = 0x03). */
        fun ctrl(c: Char): String = when (val u = c.uppercaseChar()) {
            in '@'..'_' -> (u.code - 64).toChar().toString()
            '?' -> "\u007f"
            else -> c.toString()
        }
    }
}
