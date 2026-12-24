package dev.homelab.phone

import java.io.File
import org.junit.Assert.assertTrue
import org.junit.Test

/** Owner 2026-11-29: "More like this" opens over the current manga page, not in its place. */
class MangaOverlayTest {
    private fun source(name: String): String = listOf(
        File("src/main/java/dev/homelab/phone/$name"),
        File("app/src/main/java/dev/homelab/phone/$name"),
    ).firstOrNull { it.isFile }?.readText()
        ?: error("Could not find $name from ${System.getProperty("user.dir")}")

    @Test
    fun chapterPageKeepsItsStateBehindTheOverlay() {
        val ui = source("MangaUi.kt")
        assertTrue(ui.contains("similarMid by rememberNavCached"))
        assertTrue(ui.contains("onOpenManga = { nextMid, _ -> similarMid = nextMid }"))
        assertTrue(ui.contains("similarMid != null -> similarMid = null"))
        assertTrue(ui.contains("DialogProperties(usePlatformDefaultWidth = false)"))
    }

    @Test
    fun detailsPageReopensAtTheSameScrollPosition() {
        val details = source("DetailsUi.kt")
        assertTrue(details.contains("manga-detail-scroll:\$id:\$mid"))
        assertTrue(details.contains("onOpenManga = ::openSimilar"))
        assertTrue(details.contains("onClose = { overlayMid = null }"))
    }
}
