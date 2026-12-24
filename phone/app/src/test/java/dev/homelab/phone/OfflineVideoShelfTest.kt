package dev.homelab.phone

import org.junit.Assert.assertEquals
import org.junit.Test

/** Only finished video copies are offered when the server cannot be reached. */
class OfflineVideoShelfTest {
    private fun entry(id: String, server: String = "srv-1", kind: String = "jf", state: String = "done") =
        OfflineEntry("$server|$kind|$id", server, kind, id, "Episode $id", "mkv", 1000L, state, 1000L, "")

    @Test fun keepsOnlyFinishedFilmsSeriesAndAnime() {
        val rows = offlineVideos(listOf(
            entry("a"), entry("b", kind = "movies"), entry("c", state = "downloading"),
            entry("d", kind = "music"), entry("e", server = "other"),
        ), "srv-1")
        assertEquals(listOf("a", "b"), rows.map { it.id })
    }

    @Test fun oneRowPerItemEvenWhenASharedCopyAppearsTwice() {
        val rows = offlineVideos(listOf(entry("a"), entry("a", kind = "movies")), "srv-1")
        assertEquals(1, rows.size)
    }
}
