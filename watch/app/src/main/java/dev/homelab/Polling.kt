package dev.homelab

/** Small pure helpers for bounded polling loops (watch screens and listen control). */
object Poll {
    /** Delay before the next attempt after `failures` consecutive failures. */
    fun backoff(failures: Int, baseMs: Long, capMs: Long): Long {
        if (failures <= 0) return baseMs
        var d = baseMs
        repeat(failures) { d = minOf(d * 2, capMs) }
        return d
    }

    /** Fast while active, slow when idle; failures always back off from the appropriate interval. */
    fun interval(active: Boolean, failures: Int, activeMs: Long, idleMs: Long, capMs: Long): Long =
        backoff(failures, if (active) activeMs else idleMs, capMs)
}
