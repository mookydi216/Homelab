package dev.homelab.phone

import org.junit.Assert.assertEquals
import org.junit.Test

class TunnelRuleTest {
    private fun with(kinds: Set<String>, block: () -> Unit) {
        val saved = TunnelRule.allowed
        TunnelRule.allowed = kinds
        try { block() } finally { TunnelRule.allowed = saved }
    }

    @Test fun defaultsAllowBooksAndRefusePhotosAndVideos() = with(TunnelRule.DEFAULT) {
        assertEquals(TunnelRule.OK, TunnelRule.kind("/v1/cloud/read?path=Books/novel.epub&offset=0", 0))
        assertEquals(TunnelRule.HEAVY, TunnelRule.kind("/v1/sync/chunk?path=a/b.jpg&offset=0", 100))
        assertEquals(TunnelRule.VIDEO, TunnelRule.kind("/v1/cloud/read?path=f.mkv", 0))
        assertEquals(TunnelRule.HEAVY, TunnelRule.kind("/v1/notes/save", 2 * 1024 * 1024))
        assertEquals(TunnelRule.OK, TunnelRule.kind("/v1/albums/1/thumb", 0))
    }

    @Test fun kindsCanBeSwitchedOn() = with(setOf("books", "photos", "sync", "videos")) {
        assertEquals(TunnelRule.OK, TunnelRule.kind("/v1/sync/chunk?path=a/b.jpg&offset=0", 100))
        assertEquals(TunnelRule.OK, TunnelRule.kind("/v1/cloud/read?path=f.mkv", 0))
        assertEquals(TunnelRule.HEAVY, TunnelRule.kind("/v1/cloud/zip?path=Photos", 0))   // archives still off
        assertEquals(TunnelRule.HEAVY, TunnelRule.kind("/v1/cloud/read?path=song.mp3", 0)) // audio still off
    }

    @Test fun bigOnlyWhenAllowed() {
        with(setOf("big")) { assertEquals(TunnelRule.OK, TunnelRule.kind("/v1/notes/save", 5 * 1024 * 1024)) }
        with(emptySet()) { assertEquals(TunnelRule.HEAVY, TunnelRule.kind("/v1/notes/save", 5 * 1024 * 1024)) }
    }
}
