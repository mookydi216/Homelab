package dev.homelab.phone

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class RefreshPolicyTest {
    @Test fun ordinaryPagesGetPullToRefresh() {
        assertTrue(RefreshPolicy.applies("machines/{id}"))
        assertTrue(RefreshPolicy.applies("srv/{id}/status"))
        assertTrue(RefreshPolicy.applies("mangahub"))
        assertTrue(RefreshPolicy.applies("albums/{id}"))
        assertTrue(RefreshPolicy.applies("security/{id}/{mac}"))
    }

    @Test fun pagesThatAlreadyRefreshOrAreImmersiveAreLeftAlone() {
        listOf("servers", "readhub", "fileshub", "files/{id}", "movies/{id}", "library/{id}/{kind}",
            "read/{id}/books/{iid}", "read/{id}/books/{iid}?dialog=voices", "play/{id}/{kind}/{iid}",
            "bookseries/{id}/{name}", "terminal/{id}", "queue/{id}",
            "find/{id}?q=hi", "radarrsearch/{id}", "torrentadd").forEach { route ->
            assertFalse("$route should not get a second pull-to-refresh", RefreshPolicy.applies(route))
        }
    }

    @Test fun refreshNeverChoosesAGlobalReset() {
        // Owner 2026-11-26: a slow book/film/manga load must not be cut off by refreshing another page.
        assertEquals(ReconnectScope.SERVER, RefreshPolicy.reconnectScope("server-1"))
        assertEquals(ReconnectScope.PAGE_ONLY, RefreshPolicy.reconnectScope(null))
        assertEquals(ReconnectScope.PAGE_ONLY, RefreshPolicy.reconnectScope(""))
    }
}
