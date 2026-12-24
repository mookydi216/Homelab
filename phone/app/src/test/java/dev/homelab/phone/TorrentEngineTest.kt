package dev.homelab.phone

import dev.homelab.phone.torrent.Bencode
import dev.homelab.phone.torrent.Engine
import dev.homelab.phone.torrent.Magnet
import dev.homelab.phone.torrent.Meta
import dev.homelab.phone.torrent.hex
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import java.net.InetAddress
import java.net.InetSocketAddress
import kotlin.random.Random

/** 2026-12-09: the phone's own torrent client, proven on the loopback: a seeding engine and a downloading engine. */
class TorrentEngineTest {
    private fun tmp(name: String) = kotlin.io.path.createTempDirectory(name).toFile()

    private fun content(): File {
        val root = tmp("seed")
        val dir = File(root, "Show S01").apply { mkdirs() }
        File(dir, "ep1.mkv").writeBytes(Random(1).nextBytes(150_000))
        File(dir, "sub/ep1.ass").apply { parentFile!!.mkdirs() }.writeBytes(Random(2).nextBytes(3_333))
        File(dir, "empty.txt").writeBytes(ByteArray(0))
        File(dir, "ep2.mkv").writeBytes(Random(3).nextBytes(97_001))
        return dir
    }

    private fun waitFor(ms: Long, cond: () -> Boolean): Boolean {
        val end = System.currentTimeMillis() + ms
        while (System.currentTimeMillis() < end) { if (cond()) return true; Thread.sleep(100) }
        return cond()
    }

    @Test fun bencodeRoundTripAndInfoHash() {
        val dir = content()
        val t = Meta.create(dir, 16 * 1024, listOf("udp://tracker.example:1337/announce"))
        val m = Meta.fromTorrent(t)
        assertEquals("Show S01", m.name)
        assertEquals(4, m.files.size)
        assertEquals(150_000L + 3_333 + 97_001, m.total)
        assertEquals(listOf("udp://tracker.example:1337/announce"), m.trackers)
        val back = Bencode.decode(Bencode.encode(Bencode.decode(t)))
        assertTrue(back is Map<*, *>)
        assertEquals(40, m.infoHash.hex().length)
    }

    @Test fun magnetParsing() {
        val hex = "c12fe1c06bba254a9dc9f519b335aa7c1367a88a"
        val m = Magnet.parse("magnet:?xt=urn:btih:$hex&dn=Some+Show&tr=udp%3A%2F%2Ftracker.example%3A80")
        assertEquals(hex, m.hash.hex())
        assertEquals("Some Show", m.name)
        assertEquals(listOf("udp://tracker.example:80"), m.trackers)
        val b32 = Magnet.parse("magnet:?xt=urn:btih:YEX6DQDLXISUVHOJ6UM3GNNKPQJWPKEK")
        assertEquals(hex, b32.hash.hex())
    }

    @Test fun downloadsAMultiFileTorrentFromAnotherEngine() {
        val dir = content()
        val torrent = Meta.create(dir, 16 * 1024)
        val seeder = Engine(0, bindLocalOnly = true)
        val leecher = Engine(0, bindLocalOnly = true)
        try {
            val s = seeder.add(torrent, dir.parentFile!!)
            assertTrue("the seeder has every piece", s.done)
            val out = tmp("leech")
            val l = leecher.add(torrent, out)
            leecher.addPeer(l.hex, InetSocketAddress(InetAddress.getLoopbackAddress(), seeder.listenPort))
            assertTrue("download finished (status ${l.status}, ${l.progress})", waitFor(30_000) { l.done })
            for (name in listOf("ep1.mkv", "sub/ep1.ass", "ep2.mkv", "empty.txt"))
                assertArrayEquals(name, File(dir, name).readBytes(), File(out, "Show S01/$name").readBytes())
            assertTrue(s.uploaded.get() >= 250_000)
        } finally { seeder.close(); leecher.close() }
    }

    @Test fun aMagnetGetsItsInfoFromThePeerThenDownloads() {
        val dir = content()
        val torrent = Meta.create(dir, 32 * 1024)
        val seeder = Engine(0, bindLocalOnly = true)
        val leecher = Engine(0, bindLocalOnly = true)
        try {
            val s = seeder.add(torrent, dir.parentFile!!)
            val out = tmp("leech-magnet")
            val l = leecher.addMagnet("magnet:?xt=urn:btih:${s.hex}&dn=Show", out)
            leecher.addPeer(l.hex, InetSocketAddress(InetAddress.getLoopbackAddress(), seeder.listenPort))
            assertTrue("info fetched from the peer", waitFor(20_000) { l.meta != null })
            assertEquals("Show S01", l.name)
            assertTrue("download finished (status ${l.status})", waitFor(30_000) { l.done })
            assertArrayEquals(File(dir, "ep2.mkv").readBytes(), File(out, "Show S01/ep2.mkv").readBytes())
        } finally { seeder.close(); leecher.close() }
    }

    @Test fun resumeFindsThePiecesAlreadyOnDisk() {
        val dir = content()
        val torrent = Meta.create(dir, 16 * 1024)
        val e = Engine(0, bindLocalOnly = true)
        try {
            val j = e.add(torrent, dir.parentFile!!)
            assertEquals(1f, j.progress)
            assertEquals(0L, j.left)
        } finally { e.close() }
    }
}
