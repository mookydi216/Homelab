package dev.homelab.phone

import java.io.File
import java.security.MessageDigest

/**
 * 3.24 (review B5): small thumbnails kept on the phone between app starts - Gallery and Files used to keep them in
 * memory only, so every app start downloaded every thumbnail again. Keyed by server + file + its date/size + the
 * thumbnail size, so a changed file gets a new one. At most ~100 MB; the least recently used go first.
 */
object ThumbDisk {
    private const val MAX_BYTES = 100L * 1024 * 1024
    @Volatile private var writes = 0

    private fun dir(): File = File(Repo.app.cacheDir, "thumbs").apply { mkdirs() }

    private fun fileFor(key: String): File {
        val h = MessageDigest.getInstance("SHA-1").digest(key.toByteArray()).joinToString("") { "%02x".format(it) }
        return File(dir(), "$h.jpg")
    }

    /** The saved thumbnail, or null. Marks it as recently used. */
    fun get(key: String): ByteArray? = runCatching {
        val f = fileFor(key)
        if (!f.isFile || f.length() == 0L) return null
        f.readBytes().also { f.setLastModified(System.currentTimeMillis()) }
    }.getOrNull()

    fun put(key: String, bytes: ByteArray) {
        if (bytes.isEmpty() || bytes.size > 2 * 1024 * 1024) return
        runCatching {
            val f = fileFor(key)
            val tmp = File(f.path + ".tmp")
            tmp.writeBytes(bytes)
            tmp.renameTo(f)
        }
        if (++writes % 50 == 0) trim()
    }

    private fun trim() = runCatching {
        val files = dir().listFiles()?.filter { it.isFile } ?: return@runCatching
        var total = files.sumOf { it.length() }
        if (total <= MAX_BYTES) return@runCatching
        for (f in files.sortedBy { it.lastModified() }) {
            if (total <= MAX_BYTES * 8 / 10) break
            total -= f.length()
            f.delete()
        }
    }
}
