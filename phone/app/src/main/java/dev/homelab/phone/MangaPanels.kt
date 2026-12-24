package dev.homelab.phone

import android.graphics.Bitmap
import android.graphics.RectF

/**
 * 2026-12-07 (owner pick 27, "panel-by-panel manga"): finds the panels of a manga page by its gutters - the plain
 * white (or black) strips between panels. The page is shrunk to 320 px wide, then cut into rows along empty
 * horizontal strips, each row into panels along empty vertical strips, and each panel once more into rows (for
 * stacked panels inside a tall column). Pieces smaller than 3 % of the page are dropped. Pages where no gutters are
 * found (splash pages, full-bleed art) return an empty list and the reader simply shows the whole page.
 *
 * Pure logic on an IntArray, so it is unit-testable without Android bitmaps ([detect] on raw pixels).
 */
object MangaPanels {
    private const val W = 320

    fun detect(bmp: Bitmap, rtl: Boolean): List<RectF> {
        val h = (bmp.height * W / bmp.width.toFloat()).toInt().coerceAtLeast(1)
        val small = Bitmap.createScaledBitmap(bmp, W, h, true)
        val px = IntArray(W * h)
        small.getPixels(px, 0, W, 0, 0, W, h)
        if (small != bmp) small.recycle()
        return detect(px, W, h, rtl)
    }

    /** [argb] row-major pixels of a w x h page. Rects are fractions of the page (0..1). */
    fun detect(argb: IntArray, w: Int, h: Int, rtl: Boolean): List<RectF> {
        val gray = IntArray(w * h) { val c = argb[it]; ((c shr 16 and 255) * 30 + (c shr 8 and 255) * 59 + (c and 255) * 11) / 100 }
        // the page's ground: the median of the outer frame
        val frame = buildList { for (x in 0 until w) { add(gray[x]); add(gray[(h - 1) * w + x]) }; for (y in 0 until h) { add(gray[y * w]); add(gray[y * w + w - 1]) } }.sorted()
        val bg = frame[frame.size / 2]
        fun plain(v: Int) = kotlin.math.abs(v - bg) < 32

        fun rowEmpty(y: Int, x0: Int, x1: Int): Boolean {
            var bad = 0; val allow = (x1 - x0) / 40 + 1
            for (x in x0 until x1) if (!plain(gray[y * w + x])) { if (++bad > allow) return false }
            return true
        }
        fun colEmpty(x: Int, y0: Int, y1: Int): Boolean {
            var bad = 0; val allow = (y1 - y0) / 40 + 1
            for (y in y0 until y1) if (!plain(gray[y * w + x])) { if (++bad > allow) return false }
            return true
        }
        // cut [a, b) into the runs that are not empty, where `empty(i)` says a line is a gutter
        fun runs(a: Int, b: Int, empty: (Int) -> Boolean): List<IntArray> {
            val out = mutableListOf<IntArray>()
            var start = -1
            for (i in a until b) {
                val e = empty(i)
                if (!e && start < 0) start = i
                if (e && start >= 0) { if (i - start >= 6) out += intArrayOf(start, i); start = -1 }
            }
            if (start >= 0 && b - start >= 6) out += intArrayOf(start, b)
            return out
        }
        val pieces = mutableListOf<IntArray>()   // x0, y0, x1, y1
        for (r in runs(0, h) { rowEmpty(it, 0, w) }) {
            val cols = runs(0, w) { colEmpty(it, r[0], r[1]) }.let { if (rtl) it.reversed() else it }
            for (c in cols) {
                val sub = runs(r[0], r[1]) { rowEmpty(it, c[0], c[1]) }
                if (sub.size > 1) sub.forEach { s -> pieces += intArrayOf(c[0], s[0], c[1], s[1]) }
                else pieces += intArrayOf(c[0], r[0], c[1], r[1])
            }
        }
        val min = w * h * .03f
        val kept = pieces.filter { (it[2] - it[0]).toFloat() * (it[3] - it[1]) >= min }
        if (kept.size <= 1) return emptyList()
        return kept.map { RectF(it[0] / w.toFloat(), it[1] / h.toFloat(), it[2] / w.toFloat(), it[3] / h.toFloat()) }
    }
}
