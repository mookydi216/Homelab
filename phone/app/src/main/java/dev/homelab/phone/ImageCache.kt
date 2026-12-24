package dev.homelab.phone

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.util.LruCache
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.Deferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.async
import java.util.concurrent.ConcurrentHashMap

/**
 * One cover/poster cache for the grids (review PHONE-07 / MEDIA-04).
 *
 * Before, each cover composable read its disk file and decoded the full-size image on every appearance,
 * and two tiles of the same series could start two downloads. Now: a memory LRU (1/8 of the app heap),
 * one in-flight load per key that every tile awaits, and a decode sampled down to about the tile size.
 */
object ImageCache {
    private val mem = object : LruCache<String, Bitmap>(
        (Runtime.getRuntime().maxMemory() / 1024 / 8).toInt().coerceIn(8 * 1024, 64 * 1024)) {
        override fun sizeOf(key: String, value: Bitmap) = value.byteCount / 1024
    }
    private val inflight = ConcurrentHashMap<String, Deferred<Bitmap?>>()
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)

    fun peek(key: String): Bitmap? = mem.get(key)

    /** Cached bitmap for [key], or one shared [fetch] + sampled decode. Never throws. */
    suspend fun load(key: String, maxDim: Int = 512, fetch: suspend () -> ByteArray?): Bitmap? {
        mem.get(key)?.let { return it }
        val job = inflight.computeIfAbsent(key) {
            scope.async(start = CoroutineStart.LAZY) {
                try {
                    runCatching { fetch() }.getOrNull()?.let { decode(it, maxDim) }?.also { mem.put(key, it) }
                } finally {
                    inflight.remove(key)
                }
            }
        }
        job.start()
        return runCatching { job.await() }.getOrNull()
    }

    /** Drop cached bitmaps whose key starts with [prefix] (a replaced cover). */
    fun forget(prefix: String) {
        mem.snapshot().keys.filter { it.startsWith(prefix) }.forEach { mem.remove(it) }
    }

    /** Decode at a power-of-two sample so the longer side stays at least [maxDim] px. */
    fun decode(bytes: ByteArray, maxDim: Int): Bitmap? = runCatching {
        val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
        BitmapFactory.decodeByteArray(bytes, 0, bytes.size, bounds)
        var sample = 1
        val longest = maxOf(bounds.outWidth, bounds.outHeight)
        while (longest / (sample * 2) >= maxDim) sample *= 2
        BitmapFactory.decodeByteArray(bytes, 0, bytes.size, BitmapFactory.Options().apply { inSampleSize = sample })
    }.getOrNull()
}
