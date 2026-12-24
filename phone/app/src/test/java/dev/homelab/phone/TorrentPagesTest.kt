package dev.homelab.phone

import org.json.JSONObject
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** Owner 2026-11-27: active transfers and torrents waiting for a slot are separate pages. */
class TorrentPagesTest {
    private fun torrent(state: String, progress: Double = 0.0, dlspeed: Long = 0) = JSONObject()
        .put("name", state).put("state", state).put("progress", progress).put("dlspeed", dlspeed)

    @Test fun queuedTorrentsAreWaitingNotActive() {
        val queuedDl = torrent("queuedDL")
        val queuedUp = torrent("queuedUP", progress = 1.0)
        assertTrue(isQueuedTorrent(queuedDl))
        assertFalse("finished and only waiting to share: it is done, not waiting", isQueuedTorrent(queuedUp))
        assertFalse(isActiveTorrent(queuedDl))
        assertFalse(isActiveTorrent(queuedUp))
        assertTrue(downloadsVisible("queued", queuedDl))
        assertFalse(downloadsVisible("queued", queuedUp))
        assertTrue(downloadsVisible("done", queuedUp))
        assertFalse(downloadsVisible("active", queuedDl))
    }

    @Test fun onlyStartedDownloadsAreOnTheActivePage() {
        val downloading = torrent("downloading", 0.2, 1024)
        val forced = torrent("forcedDL", 0.1)
        val meta = torrent("metaDL")
        val stalled = torrent("stalledDL", 0.6)
        listOf(downloading, forced, meta, stalled).forEach {
            assertFalse(isQueuedTorrent(it))
            assertTrue("expected ${it.optString("state")} to be active", isActiveTorrent(it))
            assertTrue(downloadsVisible("active", it))
            assertFalse(downloadsVisible("queued", it))
        }
    }

    @Test fun pausedFinishedAndFailedTorrentsAreNotActive() {
        assertFalse(isActiveTorrent(torrent("pausedDL", 0.4)))
        assertFalse(isActiveTorrent(torrent("stoppedDL", 0.9)))
        assertFalse(isActiveTorrent(torrent("completed", 1.0)))
        assertFalse(isActiveTorrent(torrent("uploading", 1.0, 9000)))
        assertFalse(isActiveTorrent(torrent("error", 0.3)))
        assertFalse(isActiveTorrent(torrent("missingFiles", 0.3)))
        assertTrue(downloadsVisible("done", torrent("completed", 1.0)))
        assertTrue(downloadsVisible("paused", torrent("pausedDL", 0.4)))
        assertTrue(downloadsVisible("all", torrent("queuedDL")))
    }
}
