package dev.homelab.phone

import java.io.File
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** Owner 2026-11-30: "the manga page takes a really long time to show anything". Keep the fast path in source. */
class MangaSpeedTest {
    private fun source(name: String): String = listOf(
        File("app/src/main/java/dev/homelab/phone/$name"),
        File("src/main/java/dev/homelab/phone/$name"),
    ).firstOrNull { it.isFile }?.readText()
        ?: error("Could not find $name from ${System.getProperty("user.dir")}")

    private val manga = source("MangaUi.kt")
    private val details = source("DetailsUi.kt")

    @Test fun shelfPaintsFromCacheBeforeTheDiskWalkFinishes() {
        assertTrue("no shelf cache", manga.contains("object MangaShelfCache"))
        assertTrue("cached shelf is not seeded", manga.contains("val cached = MangaShelfCache.get(id)"))
        assertTrue("reading state is not local-first", manga.contains("places.loadLocal()"))
        assertTrue("page still waits for the shelf", manga.contains("loaded = true   // New/Following/Liked"))
        assertTrue(manga.contains("Lbl(\"Loading your downloaded manga…\""))
        assertFalse("status migration still does a second full reload",
            manga.contains("if (done && updates.length() > 0) reload()"))
    }

    @Test fun seriesDetailsRunsItsReadsTogether() {
        assertTrue("details calls are still serial", details.contains("coroutineScope {"))
        assertTrue("details reply is not launched early", details.contains("val detailsJob = if (d == null) async"))
        assertTrue("details still waits for books state first", !details.contains("runCatching { state.load() }\n        liked"))
    }

    @Test fun oneSeriesUsesOneCoverKey() {
        assertTrue("cover keys are inconsistent", manga.contains("fun coverKey(s: JSONObject): String"))
        assertTrue(manga.contains("MangaCover(id, coverKey(s), nameOf(s)"))
    }
}
