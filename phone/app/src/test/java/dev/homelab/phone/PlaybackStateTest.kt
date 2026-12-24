package dev.homelab.phone

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

/** Task 6: the music bar shows observable player state, and Stop really empties it. */
class PlaybackStateTest {
    private val a = LibItem("a", "First song", "Artist/Album", "mp3", 1000)
    private val b = LibItem("b", "Second song", "Artist/Other", "mp3", 2000)
    private val started = reducePlayState(PlayState(), PlayEvent.Item(a, "music"))

    @Test fun itemShowsTheSongAndResetsProgress() {
        val mid = reducePlayState(started, PlayEvent.Progress(30_000, 200_000))
        val next = reducePlayState(mid, PlayEvent.Item(b, "music"))
        assertEquals("b", next.current?.id)
        assertEquals("music", next.kind)
        assertEquals(0L, next.positionMs)
        assertEquals(0L, next.durationMs)
    }

    @Test fun playPauseKeepsTheSongAndItsPlace() {
        val mid = reducePlayState(started, PlayEvent.Progress(12_345, 200_000))
        val playing = reducePlayState(mid, PlayEvent.Playing(true))
        assertTrue(playing.playing)
        assertEquals("a", playing.current?.id)
        assertEquals(12_345L, playing.positionMs)
        assertFalse(reducePlayState(playing, PlayEvent.Playing(false)).playing)
        assertEquals(12_345L, reducePlayState(playing, PlayEvent.Playing(false)).positionMs)
    }

    @Test fun progressNeverGoesNegative() {
        val mid = reducePlayState(started, PlayEvent.Progress(-5, -1))
        assertEquals(0L, mid.positionMs)
        assertEquals(0L, mid.durationMs)
    }

    @Test fun stopClearsEverythingIncludingQueueState() {
        val mid = reducePlayState(reducePlayState(started, PlayEvent.Playing(true)), PlayEvent.Progress(9, 100))
        val stopped = reducePlayState(mid, PlayEvent.Stop)
        assertEquals(PlayState(), stopped)
        assertNull(stopped.current)
        assertFalse(stopped.playing)
        assertEquals("", stopped.kind)
        // Playback.stop() mirrors this reducer for the real player: the queue must be empty too.
        val source = listOf("src/main/java/dev/homelab/phone/Library.kt", "app/src/main/java/dev/homelab/phone/Library.kt")
            .map(::File).first { it.isFile }.readText()
        assertTrue("stop() must publish the empty state", source.contains("update(PlayEvent.Stop)"))
        assertTrue("stop() must clear the queue", source.contains("queue = emptyList(); index = -1; kind = \"\""))
    }

    @Test fun tickerOnlyRunsWhilePlayingOffThePlayerPage() {
        assertFalse(musicBarTicker(started, "home"))
        assertTrue(musicBarTicker(started.copy(playing = true), "home"))
        assertFalse(musicBarTicker(started.copy(playing = true), "play/s1/music/a"))
        assertFalse(musicBarTicker(started.copy(playing = true, kind = "books"), "home"))
    }

    @Test fun trackTimeIsFriendly() {
        assertEquals("0:00", trackTime(-1))
        assertEquals("3:07", trackTime(187_000))
        assertEquals("1:02:03", trackTime(3_723_000))
    }

    @Test fun musicFolderPartsFallBackGracefully() {
        assertEquals("Artist" to "Album", musicFolderParts("/Artist/Album/"))
        assertEquals("Artist" to "", musicFolderParts("Artist"))
        assertEquals("" to "", musicFolderParts(""))
    }

    @Test fun coverTintSkipsTransparentPixels() {
        assertNull(coverTintArgb(intArrayOf(0, 0)))
        val tint = coverTintArgb(intArrayOf(0xFFFF0000.toInt(), 0))!!
        assertEquals(0xFF shl 24, tint and (0xFF shl 24))
        assertEquals(0x6B, (tint shr 16) and 0xFF)   // red averaged (255) then darkened for white text
        assertEquals(0x00, (tint shr 8) and 0xFF)
        assertEquals(0x00, tint and 0xFF)
    }
}
