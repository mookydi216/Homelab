package dev.homelab

import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import java.nio.file.Files

/** Owner 2026-11-26: Mickey7 is valid on the server but the watch reported a damaged file. */
class AudioFileCheckTest {
    private fun box(type: String, payload: ByteArray): ByteArray {
        val size = 8 + payload.size
        return byteArrayOf((size ushr 24).toByte(), (size ushr 16).toByte(), (size ushr 8).toByte(), size.toByte()) +
            type.toByteArray() + payload
    }

    private fun mp4File(withMoov: Boolean): File {
        val f = Files.createTempFile("homelab-audio", ".m4a").toFile()
        val bytes = box("ftyp", "M4A ".toByteArray()) + box("mdat", ByteArray(64) { it.toByte() }) +
            if (withMoov) box("moov", ByteArray(24)) else ByteArray(0)
        f.writeBytes(bytes)
        return f
    }

    @Test
    fun aCompleteMp4WithItsIndexPasses() {
        val f = mp4File(true)
        assertNull(AudioFileCheck.verify(f, "m4a", f.length()))
        assertTrue(AudioFileCheck.hasMoov(f))
    }

    @Test
    fun truncatedAndMetadataMismatchAreRejected() {
        val good = mp4File(true)
        val cut = mp4File(false)
        assertTrue(AudioFileCheck.verify(cut, "m4a", cut.length())!!.contains("index"))
        assertFalse(AudioFileCheck.hasMoov(cut))
        assertTrue(AudioFileCheck.verify(good, "m4a", good.length() + 1)!!.contains("only"))
        assertTrue(AudioFileCheck.verify(File(good.path + ".missing"), "m4a", good.length())!!.contains("not on the watch"))
    }

    @Test
    fun plainMp3NeedsOnlyItsLength() {
        val f = Files.createTempFile("homelab-audio", ".mp3").toFile()
        f.writeBytes("ID3".toByteArray() + ByteArray(100))
        assertNull(AudioFileCheck.verify(f, "mp3", f.length()))
    }

    @Test
    fun aBareAacStreamHasNoIndexAndIsFine() {
        val f = Files.createTempFile("homelab-audio", ".aac").toFile()
        f.writeBytes(byteArrayOf(0xFF.toByte(), 0xF1.toByte()) + ByteArray(100))
        assertNull(AudioFileCheck.verify(f, "aac", f.length()))
    }

    @Test
    fun shortOrOverflowingPiecesAreNeverWritten() {
        assertTrue(AudioFileCheck.chunkOk(0, 100, 250, 100))
        assertFalse(AudioFileCheck.chunkOk(0, 100, 250, 99))     // short piece
        assertFalse(AudioFileCheck.chunkOk(200, 100, 250, 100))  // past expected size
        assertFalse(AudioFileCheck.chunkOk(0, 100, 250, 0))
    }
}
