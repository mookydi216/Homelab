package dev.homelab.phone

import java.io.File
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/** Owner 2026-11-29: the anime/movie/series watcher needs a real full screen button. */
class FullscreenPlayerTest {
    @Test fun labelFollowsState() {
        assertEquals("Full screen", fullscreenLabel(false))
        assertEquals("Exit full screen", fullscreenLabel(true))
    }

    @Test fun bothWatchersUseTheSameFullScreenControl() {
        fun screen(name: String): String = listOf(
            File("src/main/java/dev/homelab/phone/$name"),
            File("app/src/main/java/dev/homelab/phone/$name"),
        ).firstOrNull { it.isFile }?.readText()
            ?: error("Could not find $name from ${System.getProperty("user.dir")}")

        val jellyfin = screen("Jellyfin.kt")
        val library = screen("Library.kt")
        assertTrue("Jellyfin watcher has no full screen button", jellyfin.contains("rememberFullscreen()"))
        assertTrue("library player has no full screen button", library.contains("rememberFullscreen()"))
        assertTrue(jellyfin.contains("fullscreen.enter(ctx)"))
        assertTrue(library.contains("fullscreen.enter(ctx)"))
        assertTrue(jellyfin.contains("fullscreen.exit(ctx)"))
        assertTrue(library.contains("fullscreen.exit(ctx)"))
    }
}
