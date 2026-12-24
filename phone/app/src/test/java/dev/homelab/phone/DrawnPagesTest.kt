package dev.homelab.phone

import android.content.Context
import android.graphics.Bitmap
import android.graphics.Canvas
import android.view.View
import android.view.ViewGroup
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.LocalContentColor
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.node.RootForTest
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.semantics.SemanticsNode
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.semantics.getOrNull
import androidx.compose.ui.text.TextLayoutResult
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.navigation.compose.NavHost
import androidx.navigation.compose.composable
import androidx.navigation.compose.rememberNavController
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/** 2026-12-24: draws the settings pages and the recent searches as the phone does and measures them: no text may be cut
 *  without "…", nothing may stick out of the screen, buttons must be big enough to hit. Pictures land in build/pages. */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [34], qualifiers = "w411dp-h891dp-420dpi", instrumentedPackages = ["dev.homelab.drawnpages"])
class DrawnPagesTest {
    private val main get() = Shadows.shadowOf(android.os.Looper.getMainLooper())

    @Test fun nothingIsCutOff() {
        val app: Context = org.robolectric.RuntimeEnvironment.getApplication()
        Repo.app = app as android.app.Application
        runCatching { Repo.init(app) }
        SkyPrefs.setMotion(app, 0f)
        SearchHistory.add("manga", "The Beautiful Girl Who Loves Eroge Wants to Talk About Everything With Me")
        SearchHistory.add("manga", "Kuma Kuma Kuma Bear")
        var page by mutableStateOf("")
        val a = Robolectric.buildActivity(ComponentActivity::class.java).setup().get()
        a.setContent {
            val nav = rememberNavController()
            // a still sky: the moving one would keep the test's clock busy for ever
            ThemeColours { Box(Modifier.fillMaxSize().background(Brush.verticalGradient(listOf(Color(0xFF2A1512), Color(0xFF4A2A20), Color(0xFF17100E))))) {
                CompositionLocalProvider(LocalContentColor provides ThemeState.palette.text) { ComfortProvider {
                NavHost(nav, "p") {
                    composable("p") {
                        key(page) { if (page == "recent") Column(Modifier.padding(16.dp)) { RecentSearches("manga") } else SettingsScreen(nav, page) }
                    }
                } }
                }
            } }
        }
        val wrong = mutableListOf<String>()
        for (p in listOf("") + SETTINGS_PARTS.map { it.key }.filter { it.isNotEmpty() } + "recent") {
            page = p
            draw(a, p.ifEmpty { "settings" })
            wrong += look(a, p.ifEmpty { "settings" })
        }
        TextSize.set(app, 1.3f); page = ""
        draw(a, "settings-huge"); wrong += look(a, "settings-huge")
        assertEquals(emptyList<String>(), wrong)
    }

    private fun draw(a: ComponentActivity, name: String) {
        repeat(8) { main.idleFor(java.time.Duration.ofMillis(250)); Thread.sleep(40) }
        val v = a.window.decorView
        v.measure(View.MeasureSpec.makeMeasureSpec(1080, View.MeasureSpec.EXACTLY), View.MeasureSpec.makeMeasureSpec(TALL, View.MeasureSpec.EXACTLY)); v.layout(0, 0, 1080, TALL)
        main.idle()
        val b = Bitmap.createBitmap(1080, TALL, Bitmap.Config.ARGB_8888); v.draw(Canvas(b))
        val out = java.io.File("build/pages").apply { mkdirs() }
        if (name == "recent") edge(b)
        java.io.File(out, "$name.png").outputStream().use { b.compress(Bitmap.CompressFormat.PNG, 100, it) }
    }

    /** The row of words must melt into the page: no thin dark or bright line where it ends. */
    private fun edge(b: Bitmap) {
        fun light(x: Int, y: Int) = b.getPixel(x, y).let { (it shr 16 and 255) + (it shr 8 and 255) + (it and 255) }
        val end = 1080 - 42
        for (y in 60..260 step 4) for (x in end - 4..end + 1) assertTrue("a line at the end of the recent searches ($x, $y)", kotlin.math.abs(light(x, y) - light(x + 1, y)) < 24)
    }

    private fun look(a: ComponentActivity, page: String): List<String> {
        val wrong = mutableListOf<String>(); var seen = 0
        fun visit(n: SemanticsNode, sideways: Boolean) {
            val side = sideways || n.config.getOrNull(SemanticsProperties.HorizontalScrollAxisRange) != null
            val words = n.config.getOrNull(SemanticsProperties.Text)?.joinToString(" ").orEmpty()
            if (words.isNotEmpty()) seen++
            val laid = mutableListOf<TextLayoutResult>()
            n.config.getOrNull(SemanticsActions.GetTextLayoutResult)?.action?.invoke(laid)
            laid.forEach { t -> if (t.layoutInput.overflow != TextOverflow.Ellipsis && (t.multiParagraph.didExceedMaxLines || t.multiParagraph.height > n.size.height + 3 || (0 until t.lineCount).any { t.getLineRight(it) - t.getLineLeft(it) > n.size.width + 3 })) wrong += "$page: “${words.take(40)}” is cut off" }
            val box = n.boundsInRoot
            if (!side && words.isNotEmpty() && n.positionInRoot.x + n.size.width > 1080) wrong += "$page: “${words.take(40)}” sticks out on the right"
            if (n.config.getOrNull(SemanticsActions.OnClick) != null && box.height > 1 && n.touchBoundsInRoot.bottom < TALL - 4 && n.touchBoundsInRoot.height < 36 * 2.625f) wrong += "$page: “${words.take(40)}” is too low to tap (${(n.touchBoundsInRoot.height / 2.625f).toInt()} dp)"
            n.children.forEach { visit(it, side) }
        }
        fun roots(v: View): List<RootForTest> = (if (v is RootForTest) listOf(v) else emptyList()) +
            if (v is ViewGroup) (0 until v.childCount).flatMap { roots(v.getChildAt(it)) } else emptyList()
        roots(a.window.decorView).forEach { visit(it.semanticsOwner.unmergedRootSemanticsNode, false) }
        assertTrue("$page is empty", seen > 1)
        return wrong
    }

    private companion object { const val TALL = 3600 }
}
