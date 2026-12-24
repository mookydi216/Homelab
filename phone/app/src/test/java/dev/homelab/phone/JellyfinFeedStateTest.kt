package dev.homelab.phone

import java.io.File
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** Task 5 (2026-11-29): Series must keep its feed on Back, and every show row must open jfdetail. */
class JellyfinFeedStateTest {
    private fun row(type: String = "Series", folder: Boolean = false, id: String = "s1"): JSONObject = JSONObject()
        .put("type", type).put("is_folder", folder).put("id", id)

    @Test fun seriesRowsOpenDetailEvenWhenJellyfinMarksThemAsFolders() {
        val folderSeries = row(folder = true)
        assertEquals(JfTapTarget.Detail, jfTapTarget(folderSeries, isSeriesPage = true))
        // Films share the same browse code: a Series row in that feed must not push a folder either.
        assertEquals(JfTapTarget.Detail, jfTapTarget(folderSeries, isSeriesPage = false))
    }

    @Test fun moviesAndEpisodesOpenDetailAndRealFoldersStillBrowse() {
        assertEquals(JfTapTarget.Detail, jfTapTarget(row("Movie", true), isSeriesPage = false))
        assertEquals(JfTapTarget.Detail, jfTapTarget(row("Episode"), isSeriesPage = false))
        assertEquals(JfTapTarget.Folder, jfTapTarget(row("Season", true), isSeriesPage = false))
        assertEquals(JfTapTarget.Folder, jfTapTarget(row("", true), isSeriesPage = false))
        // The Series shelf has no folder browser: a season-ish row goes to detail as well.
        assertEquals(JfTapTarget.Detail, jfTapTarget(row("Season", true), isSeriesPage = true))
    }

    @Test fun firstSuccessfulLoadWinsOverLaterProbeFailures() {
        val libs = listOf(JSONObject().put("id", "tvshows"))
        val loaded = jfLibraryAfterProbe(JfLibraryCache(), libs, featureMissing = false)
        assertTrue(loaded.loaded)
        assertEquals(libs, loaded.libs)

        val afterGlitch = jfLibraryAfterProbe(loaded, null, featureMissing = false)
        assertEquals(libs, afterGlitch.libs)
        assertFalse(afterGlitch.useFiles)
        assertEquals(JfLibraryView.Browse, jfLibraryView(afterGlitch, true, hasFileFallback = false))

        val after404 = jfLibraryAfterProbe(loaded, null, featureMissing = true)
        assertEquals(libs, after404.libs)
        assertEquals(JfLibraryView.Browse, jfLibraryView(after404, false, hasFileFallback = true))

        val afterEmptyAnswer = jfLibraryAfterProbe(loaded, emptyList(), featureMissing = false)
        assertEquals(libs, afterEmptyAnswer.libs)
        assertEquals(JfLibraryView.Browse, jfLibraryView(afterEmptyAnswer, true, false))
    }

    @Test fun earlyTransientFailureDoesNotShowTheEmptyFallback() {
        val waiting = jfLibraryAfterProbe(JfLibraryCache(), null, featureMissing = false)
        assertFalse(waiting.useFiles)
        assertEquals(JfLibraryView.Loading, jfLibraryView(waiting, true, hasFileFallback = false))
        assertEquals(JfLibraryView.Loading, jfLibraryView(waiting, true, hasFileFallback = true))
    }

    @Test fun aGenuinelyMissingLibraryStillUsesTheOldFileViews() {
        val noLibraries = jfLibraryAfterProbe(JfLibraryCache(), emptyList(), featureMissing = false)
        assertTrue(noLibraries.useFiles)
        assertEquals(JfLibraryView.Files, jfLibraryView(noLibraries, true, hasFileFallback = true))
        assertEquals(JfLibraryView.NoLibrary, jfLibraryView(noLibraries, true, hasFileFallback = false))

        val noFeature = jfLibraryAfterProbe(JfLibraryCache(), null, featureMissing = true)
        assertEquals(JfLibraryView.Offline, jfLibraryView(noFeature, false, hasFileFallback = true))

        // The Files button is an explicit choice and must not be overridden by the cached feed.
        val explicitFiles = JfLibraryCache(libs = listOf(row()), useFiles = true)
        assertEquals(JfLibraryView.Files, jfLibraryView(explicitFiles, true, hasFileFallback = true))
    }

    @Test fun browseWiresTheCachedStateAndTheSameTapRule() {
        val source = listOf(
            File("src/main/java/dev/homelab/phone/Jellyfin.kt"),
            File("app/src/main/java/dev/homelab/phone/Jellyfin.kt"),
        ).firstOrNull { it.isFile }?.readText()
            ?: error("Could not find Jellyfin.kt from ${System.getProperty("user.dir")}")
        assertTrue(source.contains("rememberNavCached<List<JSONObject>?>(\"\$browseKey:feed\", null)"))
        assertTrue(source.contains("rememberNavCached<JSONObject?>(\"\$browseKey:open\", null)"))
        assertTrue(source.contains("rememberNavCached<List<JSONObject>>(\"\$browseKey:path\", emptyList())"))
        assertTrue(source.contains("jfLibraryAfterProbe(library, found,"))
        assertTrue("hero, rows and grid must use the tap rule",
            source.contains("jfTapTarget(it, isSeriesPage)") && source.contains("jfTapTarget(it2, isSeriesPage)"))
        assertTrue("feed scroll survives jfdetail", source.contains("rememberNavCached(\"\$browseKey:feedScroll\", 0)"))
        assertTrue(source.contains("listState = feedListState"))
    }
}
