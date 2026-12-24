package dev.homelab.phone

import android.app.Dialog
import android.graphics.Bitmap
import android.graphics.Canvas
import android.os.Looper
import android.view.View
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.navigation.compose.rememberNavController
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import org.robolectric.shadows.ShadowDialog

/** The handhelds page with its startup pictures, the look picker and the GitHub row draw (no server here; build/retro-page has the pictures). */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
// a sandbox of its own, as in MangaPageScreenTest
@Config(sdk = [34], qualifiers = "w411dp-h891dp-420dpi", instrumentedPackages = ["dev.homelab.retropagetest"])
class RetroPageScreenTest {
    @Test fun pagesDraw() {
        Repo.app = org.robolectric.RuntimeEnvironment.getApplication()
        val pics = listOf("a" to 0xFF3355AA.toInt(), "b" to 0xFFAA5533.toInt()).map { (n, colour) ->
            PanelImages.cache.put("srv|/v1/retro/startup/picture?id=$n", Bitmap.createBitmap(400, 300, Bitmap.Config.ARGB_8888).apply { eraseColor(colour) })
            JSONObject().put("id", n).put("name", "Picture $n")
        }
        val now = System.currentTimeMillis() / 1000
        val device = JSONObject().put("id", "d1").put("name", "R36H").put("last_seen", now - 60).put("last_sync", now - 600).put("last_save", now - 3600).put("saves", 12).put("shell", true)
            .put("report", JSONObject().put("battery", 71).put("free", 9_000_000_000L).put("total", 60_000_000_000L).put("theme", "steam").put("accent", "2"))
        Kept.map["RetroStartup.StartupPictures.pics:srv"] = mutableStateOf<Any?>(pics)
        Kept.map["RetroGames.RetroDevices.data:srv"] = mutableStateOf<Any?>(JSONObject().put("devices", JSONArray().put(device)))
        Kept.map["AppUpdates.AppUpdatesScreen.server:srv"] = mutableStateOf<Any?>(JSONObject().put("version", "3.98.0"))
        Kept.map["AppUpdates.AppUpdatesScreen.github:srv"] = mutableStateOf<Any?>(JSONObject().put("repo", "name/project").put("latest", "3.99.0").put("newer", true))

        var page by mutableIntStateOf(0)
        val a = Robolectric.buildActivity(ComponentActivity::class.java).setup().get()
        a.setContent {
            val nav = rememberNavController()
            ThemeColours { Box(Modifier.fillMaxSize().background(ThemeState.palette.bg)) {
                when (page) { 0 -> RetroDevices("srv", nav); 3 -> ConsoleTerminalScreen("srv", "d1", "R36H", nav); 1 -> AppUpdatesScreen("srv", nav); else -> HandheldLook("steam", "2", {}) { _, _ -> } }
            } }
        }
        val handhelds = draw(a.window.decorView, "handhelds")
        page = 1
        val updates = draw(a.window.decorView, "app-updates")
        page = 3
        val console = draw(a.window.decorView, "console")
        assertTrue("console page is empty", console > 50)
        assertTrue("without a server it says so", Terminals.get("srv", "d1").state.value.startsWith("closed: "))
        assertTrue("the PC's terminal is a different one", Terminals.get("srv") !== Terminals.get("srv", "d1"))
        page = 2
        settle()
        val look: Dialog = ShadowDialog.getLatestDialog()
        val picker = draw(look.window!!.decorView, "look")
        assertTrue("handhelds page is empty", handhelds > 100)
        assertTrue("updates page is empty", updates > 50)
        assertTrue("look picker is empty", picker > 20)
        assertEquals(8, HANDHELD_THEMES.size)
        assertEquals(7, HANDHELD_ACCENTS.size)
    }

    private fun settle() = repeat(12) { Shadows.shadowOf(Looper.getMainLooper()).idleFor(java.time.Duration.ofMillis(250)); Thread.sleep(60) }

    /** How many different colours the picture has. */
    private fun draw(v: View, name: String): Int {
        settle()
        v.measure(View.MeasureSpec.makeMeasureSpec(1080, View.MeasureSpec.EXACTLY), View.MeasureSpec.makeMeasureSpec(2340, View.MeasureSpec.EXACTLY)); v.layout(0, 0, 1080, 2340)
        Shadows.shadowOf(Looper.getMainLooper()).idle()
        val b = Bitmap.createBitmap(1080, 2340, Bitmap.Config.ARGB_8888); v.draw(Canvas(b))
        val out = java.io.File("build/retro-page").apply { mkdirs() }
        java.io.File(out, "$name.png").outputStream().use { b.compress(Bitmap.CompressFormat.PNG, 100, it) }
        return IntArray(1080 * 2340).also { b.getPixels(it, 0, 1080, 0, 0, 1080, 2340) }.toSet().size
    }
}
