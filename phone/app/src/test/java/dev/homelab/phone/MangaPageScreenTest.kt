package dev.homelab.phone

import android.graphics.Bitmap
import android.graphics.Canvas
import android.view.View
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.navigation.compose.NavHost
import androidx.navigation.compose.composable
import androidx.navigation.compose.rememberNavController
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/** 2026-12-23: the one manga page opens and draws, for a series from the shelf and for one only found in Search (no server here). */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
// the made-up package gives this test a sandbox of its own: Compose keeps one screen clock per sandbox, and a second screen
// test in the same one (StripTouchTest) would never be drawn
@Config(sdk = [34], qualifiers = "w411dp-h891dp-420dpi", instrumentedPackages = ["dev.homelab.mangapagetest"])
class MangaPageScreenTest {
    @Test fun opensFromTheShelfAndFromSearch() {
        Repo.app = org.robolectric.RuntimeEnvironment.getApplication()
        val items = JSONArray((1..12).map { JSONObject().put("id", "c$it").put("iid", "i$it").put("chapter", "$it").put("title", "Chapter $it").put("have", true) })
        MangaOpen.series = "m1" to JSONObject().put("id", "m1").put("mid", "m1").put("title", "Kuma Kuma Kuma Bear").put("title_en", "The Bears Bear a Bare Kuma").put("status", "reading").put("items", items)
        var mid by mutableStateOf("m1")
        val a = Robolectric.buildActivity(ComponentActivity::class.java).setup().get()
        a.setContent {
            val nav = rememberNavController()
            Box(Modifier.fillMaxSize().background(ThemeState.palette.bg)) {
                NavHost(nav, "page") { composable("page") { key(mid) { MangaDetailsScreen("srv", mid, nav) } } }
            }
        }
        val shelf = draw(a, "shelf")
        mid = "atsu:x"
        val search = draw(a, "search")
        assertTrue("the page with chapters is empty", shelf > 100)
        assertTrue("the page from Search is empty", search > 20)
    }

    /** How many different colours the screen has. */
    private fun draw(a: ComponentActivity, name: String): Int {
        val main = Shadows.shadowOf(android.os.Looper.getMainLooper())
        repeat(12) { main.idleFor(java.time.Duration.ofMillis(250)); Thread.sleep(60) }
        val v = a.window.decorView
        v.measure(View.MeasureSpec.makeMeasureSpec(1080, View.MeasureSpec.EXACTLY), View.MeasureSpec.makeMeasureSpec(2340, View.MeasureSpec.EXACTLY)); v.layout(0, 0, 1080, 2340)
        main.idle()
        val b = Bitmap.createBitmap(1080, 2340, Bitmap.Config.ARGB_8888); v.draw(Canvas(b))
        val out = java.io.File("build/manga-page").apply { mkdirs() }
        java.io.File(out, "$name.png").outputStream().use { b.compress(Bitmap.CompressFormat.PNG, 100, it) }
        return IntArray(1080 * 2340).also { b.getPixels(it, 0, 1080, 0, 0, 1080, 2340) }.toSet().size
    }
}
