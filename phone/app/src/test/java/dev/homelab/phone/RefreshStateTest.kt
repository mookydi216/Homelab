package dev.homelab.phone

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotSame
import org.junit.Assert.assertTrue
import org.junit.Test

/** 2026-11-29 owner bug: pull-to-refresh on Read > Manga chapters threw the owner back to Books. */
class RefreshStateTest {
    @Test fun refreshHoistsVisitStateAndDropsStaleShelves() {
        val cache = mutableMapOf<String, Any?>(
            "opened:s1" to "series-7",       // keep: the manga series whose chapters are on screen
            "chapters:s1" to 3,              // keep: that series' chapter list
            "note:s1" to "No English yet",
            "similar:s1:series-7" to "other-series",
            "lib-kind:s1:books" to "books",
            "lib-kinds:s1" to listOf("books", "music"),
            "grid:s1:books" to true,
            "byFolder:s1" to false,
            "bySeries:s1" to false,
            "sort:s1" to "recent",
            "book-font:s1:book" to 18,
            "manga-detail-scroll:s1:mid" to 12,
            "manga-detail-overlay:s1:mid" to "chapter-9",
            "jf:s1:movies:lib" to "lib-1",
            "jf:s1:movies:path" to listOf("folder-2"),
            "jf:s1:movies:open" to "series-3",
            "jf:s1:movies:browseAll" to true,
            "jf:s1:movies:feedScroll" to 14,
            "loaded:s1" to true,
            "state:s1" to "stale",
            "library:s1" to "stale",
            "hits:s1" to "stale",
            "lib-items:s1:books" to listOf("stale"),
            "lib-loaded:s1:books" to true,
            "items:s1:books" to listOf("stale"),
            "home:s1:false" to "stale",
            "details:s1:key" to "stale",
            "jf:s1:movies:items" to listOf("stale"),
            "jf:s1:movies:feed" to "stale",
        )
        val kept = RefreshState.preservedCache(cache)
        assertEquals(
            setOf("opened:s1", "chapters:s1", "note:s1", "similar:s1:series-7", "lib-kind:s1:books",
                "lib-kinds:s1", "grid:s1:books", "byFolder:s1", "bySeries:s1", "sort:s1", "book-font:s1:book",
                "manga-detail-scroll:s1:mid", "manga-detail-overlay:s1:mid", "jf:s1:movies:lib",
                "jf:s1:movies:path", "jf:s1:movies:open", "jf:s1:movies:browseAll", "jf:s1:movies:feedScroll"),
            kept.keys,
        )
        assertEquals("series-7", kept["opened:s1"])
        assertEquals(3, kept["chapters:s1"])
        assertEquals(14, kept["jf:s1:movies:feedScroll"])
        assertFalse(kept.containsKey("loaded:s1"))
        assertFalse(kept.containsKey("lib-items:s1:books"))
        assertFalse(kept.containsKey("jf:s1:movies:items"))
        assertFalse(kept.containsKey("jf:s1:movies:feed"))
    }

    @Test fun hoistingNeverMutatesTheNavEntryCache() {
        val cache = mutableMapOf<String, Any?>("opened:s1" to "series-7", "loaded:s1" to true)
        val kept = RefreshState.preservedCache(cache)
        assertNotSame(cache, kept)
        kept["opened:s1"] = "changed"
        kept["loaded:s1"] = false
        assertEquals("series-7", cache["opened:s1"])
        assertEquals(true, cache["loaded:s1"])
    }

    @Test fun refreshTickAlwaysAdvancesAndPageKeyIsStable() {
        assertEquals(0, RefreshState.nextTick(-1))
        assertEquals(1, RefreshState.nextTick(0))
        assertEquals(4, RefreshState.nextTick(3))
        assertTrue(RefreshState.nextTick(9) > 9)
        assertEquals("page", RefreshState.PAGE_KEY)
        assertTrue(RefreshState.shouldPreserve("opened:server-1"))
        assertFalse(RefreshState.shouldPreserve("loaded:server-1"))
    }

    @Test fun liteToolRootsGetRefreshButImmersivePagesDoNot() {
        // Ordinary pages still use the phone policy, so the full app's own refresh holders are not doubled.
        assertTrue(RefreshPolicy.applies("manga/{id}"))
        assertTrue(RefreshPolicy.applies("video/{id}"))
        assertTrue(RefreshPolicy.applies("albums/{id}"))
        assertTrue(RefreshPolicy.applies("sync/{id}"))
        assertFalse(RefreshPolicy.applies("library/{id}/{kind}"))
        assertFalse(RefreshPolicy.applies("readhub/{id}"))
        assertFalse(RefreshPolicy.applies("aichats/{id}"))
        assertFalse(RefreshPolicy.applies("web/{id}/claude?mgr=1"))

        // In a mini app those same routes ARE the landing page and have no screen-level PageRefresh,
        // so the lite policy must wrap them. Immersive children stay excluded.
        assertTrue(RefreshPolicy.appliesLite("home"))
        assertTrue(RefreshPolicy.appliesLite("readhub/{id}"))
        assertTrue(RefreshPolicy.appliesLite("library/{id}/{kind}"))
        assertTrue(RefreshPolicy.appliesLite("aichats/{id}"))
        assertTrue(RefreshPolicy.appliesLite("web/{id}/claude?mgr=1"))
        assertFalse(RefreshPolicy.appliesLite("read/{id}/manga/{iid}?series=x"))
        assertFalse(RefreshPolicy.appliesLite("play/{id}/music/{iid}"))
        assertFalse(RefreshPolicy.appliesLite("note/{id}/{nid}"))
        assertFalse(RefreshPolicy.appliesLite("aichat/{id}/{cid}"))
    }
}
