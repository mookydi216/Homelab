package dev.homelab.phone

import java.io.File
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** Owner 2026-11-30: pull-to-refresh was still missing in the mini apps. Guard the lite nav graph and policy. */
class LiteRefreshRouteTest {
    private fun source(relative: String): String {
        val candidates = listOf(
            File(relative),
            File("../$relative"),
            File("app/$relative"),
            File("../../$relative"),
        )
        return candidates.firstOrNull { it.isFile }?.readText()
            ?: error("Could not find $relative from ${System.getProperty("user.dir")}")
    }

    private val liteNav = source("lite/app/src/main/java/dev/homelab/phone/MainActivity.kt")
    private val shared = source("phone/app/src/main/java/dev/homelab/phone/SharedNavigation.kt")
    private val phoneNav = source("phone/app/src/main/java/dev/homelab/phone/MainActivity.kt")

    @Test fun everyLiteRouteUsesTheLiteRefreshPolicy() {
        assertTrue("lite still has un-wrapped routes", !liteNav.contains("AddRefresh(this,"))
        assertTrue(liteNav.contains("LiteRefresh(this, \"home\")"))
        listOf(
            "LiteRefresh(this, \"readhub/{id}\")",
            "LiteRefresh(this, \"library/{id}/{kind}\")",
            "LiteRefresh(this, \"aichats/{id}\")",
            // These two declare nav arguments, so match the route prefix rather than the whole call.
            "LiteRefresh(this, \"web/{id}/{page}?mgr={mgr}\"",
            "LiteRefresh(this, \"notes/{id}\")",
            "LiteRefresh(this, \"gallery/{id}?select={select}\"",
            "LiteRefresh(this, \"video/{id}\")",
        ).forEach { assertTrue("missing $it", liteNav.contains(it)) }
    }

    @Test fun litePolicyCoversToolRootsWithoutTouchingImmersivePages() {
        assertTrue(shared.contains("fun appliesLite("))
        assertTrue(shared.contains("liteToolRoots"))
        listOf("home", "readhub", "library", "aichats", "web").forEach {
            assertTrue("tool root $it is not force-enabled", shared.contains("\"$it\""))
        }
        assertFalse(phoneNav.contains("LiteRefresh(this,"))
        assertTrue("full app must keep AddRefresh", phoneNav.contains("AddRefresh(this,"))
    }

    @Test fun liteHomeIsScrollableSoPullGesturesReachTheRefreshBox() {
        assertTrue("LiteHome has no nested-scroll child", liteNav.contains("verticalScroll(rememberScrollState())"))
    }
}
