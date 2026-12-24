package dev.homelab.phone

import android.graphics.*
import android.os.Looper
import android.os.SystemClock
import android.view.MotionEvent
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.size
import androidx.compose.runtime.*
import androidx.compose.ui.unit.dp
import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/** The long strip on a real (simulated) screen: opens at the right page, scrolls, taps, zooms, and goes on at the end. */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [34], qualifiers = "w400dp-h800dp-mdpi")
class StripTouchTest {
    private val colours = listOf(Color.RED, Color.GREEN, Color.BLUE)
    private fun png(c: Int) = java.io.ByteArrayOutputStream().also { Bitmap.createBitmap(200, 2500, Bitmap.Config.ARGB_8888).apply { eraseColor(c) }.compress(Bitmap.CompressFormat.PNG, 100, it) }.toByteArray()

    @Test fun opensScrollsZoomsAndGoesOn() {
        val app = org.robolectric.RuntimeEnvironment.getApplication()
        shadowOf(app.packageManager).addActivityIfNotPresent(android.content.ComponentName(app, ComponentActivity::class.java))
        val act = Robolectric.buildActivity(ComponentActivity::class.java).setup().get()
        val files = colours.map { png(it) }
        val doc = PageDoc("", 3, { _, _ -> null }, {}).apply { raw = { files[it] } }
        var reads = 0; doc.raw = { reads++; files[it] }; var composed = 0
        var page by mutableIntStateOf(1); var bars = 0; var next = 0; var prev = 0
        act.setContent { androidx.compose.foundation.layout.Box(androidx.compose.ui.Modifier.size(20.dp).background(androidx.compose.ui.graphics.Color.Magenta)); SideEffect { composed++ }; 
            StripView(doc, "t", page, { page = it }, { bars++ }, { next++ }, { prev++ }) }
        val view = act.window.decorView; val looper = shadowOf(Looper.getMainLooper())
        fun pump(ms: Int = 400) { repeat(ms / 16) { looper.idleFor(java.time.Duration.ofMillis(16)); Thread.sleep(16) } }
        fun shot(): Bitmap { val b = Bitmap.createBitmap(view.width, view.height, Bitmap.Config.ARGB_8888); view.draw(Canvas(b)); return b }
        fun middle(): Int { val b = Bitmap.createBitmap(view.width, view.height, Bitmap.Config.ARGB_8888); view.draw(Canvas(b)); return b.getPixel(b.width / 2, b.height / 2) }
        fun until(what: String, ok: () -> Boolean) { val end = System.nanoTime() + 20_000_000_000; while (!ok()) { if (System.nanoTime() > end) fail(what + " (page $page, middle ${Integer.toHexString(middle())}, reads $reads, composed $composed, view ${view.width}x${view.height}, corner ${Integer.toHexString(shot().getPixel(5, 5))})"); pump(100) } }
        fun touch(a: Int, y: Float, down: Long) { val e = MotionEvent.obtain(down, SystemClock.uptimeMillis(), a, 200f, y, 0); view.dispatchTouchEvent(e); e.recycle() }
        fun drag(from: Float, to: Float) { val d = SystemClock.uptimeMillis(); touch(MotionEvent.ACTION_DOWN, from, d); for (i in 1..12) { pump(16); touch(MotionEvent.ACTION_MOVE, from + (to - from) * i / 12, d) }; pump(200); touch(MotionEvent.ACTION_MOVE, to, d); touch(MotionEvent.ACTION_UP, to, d); pump() }
        fun tap(y: Float) { val d = SystemClock.uptimeMillis(); touch(MotionEvent.ACTION_DOWN, y, d); pump(32); touch(MotionEvent.ACTION_UP, y, d) }

        until("opens at page 2") { middle() == Color.GREEN }; assertEquals(1, page)
        tap(400f); pump(600); assertEquals("a tap in the middle shows the bars", 1, bars)
        tap(780f); pump(900); assertEquals("a tap at the bottom moves on, it does not open the bars", 1, bars); assertTrue("the place is kept", StripPlace.get(act, "t", 1) > .08f)
        tap(400f); pump(64); tap(400f); pump(800); assertEquals(Color.GREEN, middle()); assertEquals(1, page)          // zoomed in and out on the spot
        tap(400f); pump(64); tap(400f); pump(800); assertEquals(1, page); assertEquals(1, bars)
        page = 2; until("the slider goes to page 3") { middle() == Color.BLUE }
        page = 0; until("and back to page 1") { middle() == Color.RED }; assertEquals(0, prev)
        var n = 0; while (next == 0 && n++ < 60) drag(700f, 100f)
        assertEquals("pulling at the end opens the next chapter once", 1, next); assertEquals(2, page); assertEquals(0, prev)
    }
}
