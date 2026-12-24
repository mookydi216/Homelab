package dev.homelab

import java.io.File
import java.io.RandomAccessFile

/**
 * Owner 2026-11-26: Mickey7 played in the phone app but the watch said "the file is damaged or
 * incomplete". The server file was fine; the watch used to call a download "done" just because the
 * byte counter reached the expected size, and handed any local file to MediaPlayer unchecked.
 *
 * This is the cheap, Android-free check used both when a download finishes and before playback:
 * exact length, and for the MP4 family (m4a/m4b/mp4) a top-level `moov` index. The index can be
 * at the end of a large audiobook (Mickey7's is after a 500 MB `mdat`), so scan boxes by seeking,
 * never by reading the whole file into memory.
 */
internal object AudioFileCheck {
    private val MP4 = setOf("m4a", "m4b", "mp4")   // not .aac: that is a bare stream without any boxes

    /** Null means the copy is usable; otherwise a short reason for the user. */
    fun verify(file: File, ext: String, expected: Long): String? {
        if (!file.isFile) return "not on the watch"
        val actual = file.length()
        if (expected > 0 && actual != expected) {
            return "only ${label(actual)} of ${label(expected)} is on the watch"
        }
        if (ext.lowercase() !in MP4) return null
        return try {
            if (!hasMoov(file)) "the audio index is missing - the copy is incomplete" else null
        } catch (e: Exception) {
            "the copy can't be read (${e.javaClass.simpleName})"
        }
    }

    /** True when a top-level `moov` box exists. Returns false for truncated/cut-off files. */
    fun hasMoov(file: File): Boolean = RandomAccessFile(file, "r").use { f ->
        val total = f.length()
        var at = 0L
        var boxes = 0
        while (at + 8 <= total && boxes++ < 64) {
            f.seek(at)
            var size = (f.readInt().toLong() and 0xFFFF_FFFFL)
            val type = String(ByteArray(4).also { f.readFully(it) })
            if (size == 1L) size = f.readLong()          // 64-bit largesize
            if (size == 0L) size = total - at             // extends to EOF
            if (size < 8L || at + size > total) return false
            if (type == "moov") return true
            at += size
        }
        false
    }

    /** A chunk that is short, oversized or would pass the announced size must never be written. */
    fun chunkOk(got: Long, want: Long, expected: Long, pieceSize: Int): Boolean =
        pieceSize > 0 && want > 0 && pieceSize == want.toInt() && got >= 0 && got + pieceSize <= expected

    private fun label(bytes: Long): String = when {
        bytes >= 1_000_000_000 -> "%.2f GB".format(bytes / 1_000_000_000.0)
        bytes >= 1_000_000 -> "%.1f MB".format(bytes / 1_000_000.0)
        else -> "${bytes / 1_000} kB"
    }
}
