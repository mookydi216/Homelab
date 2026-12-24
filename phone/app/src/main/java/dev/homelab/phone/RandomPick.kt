package dev.homelab.phone

import org.json.JSONObject

/**
 * "Pick something for me" (owner 2026-11-30): a random series / anime / film / book series / manga series, skipping
 * what is already finished - watched films and shows, read book series, and manga read to the end with no new
 * chapter. Pure functions, so the rules are JVM-tested; the pages only call them and open the result.
 */
internal object RandomPick {
    /** A Jellyfin film or series the owner has not finished (Jellyfin's own `played`, or ~all of it watched). */
    fun unwatched(row: JSONObject): Boolean =
        !row.optBoolean("played") && row.optDouble("played_pct", 0.0) < 95.0

    fun <T> pick(rows: List<T>, rnd: kotlin.random.Random = kotlin.random.Random.Default, ok: (T) -> Boolean): T? =
        rows.filter(ok).takeIf { it.isNotEmpty() }?.random(rnd)

    /** A manga series counts when at least one saved chapter is unread (a new chapter is an unread one). */
    fun mangaHasUnread(series: JSONObject, isRead: (String) -> Boolean): Boolean =
        series.optJSONArray("items").objects().any { c -> c.optString("iid").let { it.isNotBlank() && !isRead(it) } }

    /** [place] = how far (0..1) the reader got, null = never opened. */
    fun finished(place: Double?, marked: Boolean): Boolean = marked || (place ?: 0.0) >= 0.98

    /** Number of unread saved chapters of a series that has at least one started or read chapter; else 0. */
    fun mangaUnreadInProgress(series: JSONObject, isStarted: ((String) -> Boolean)? = null, isRead: (String) -> Boolean): Int {
        val iids = series.optJSONArray("items").objects().map { it.optString("iid") }.filter { it.isNotBlank() }
        return if (iids.any { isStarted?.invoke(it) == true || isRead(it) }) iids.count { !isRead(it) } else 0
    }

    /** 2026-12-18 (owner: "mangas set to reading but they don't appear in unread even though I haven't started them"):
     *  a series tagged Reading counts from its first chapter; any other series only once it is started. */
    fun mangaUnreadCount(series: JSONObject, status: String, isStarted: ((String) -> Boolean)? = null, isRead: (String) -> Boolean): Int =
        if (status == "reading") series.optJSONArray("items").objects().map { it.optString("iid") }
            .count { it.isNotBlank() && !isRead(it) }
        else mangaUnreadInProgress(series, isStarted, isRead)

    /** 2026-12-02 (owner): "New" = released in the last 7 days (the release date, not the download date). Without a
     *  release date only a chapter saved in the last day counts, so a backfill of old chapters never floods the tab. */
    fun mangaIsNew(published: String, savedAtMs: Long, nowMs: Long = System.currentTimeMillis()): Boolean {
        val d = runCatching { java.time.LocalDate.parse(published.take(10)) }.getOrNull()
        if (d != null) {
            val days = java.time.temporal.ChronoUnit.DAYS.between(d, java.time.Instant.ofEpochMilli(nowMs)
                .atZone(java.time.ZoneId.systemDefault()).toLocalDate())
            return days in -1..7
        }
        return nowMs - savedAtMs in 0..86_400_000L
    }

    /** A series is "being read" when it is marked reading or at least one of its chapters was started / read. */
    fun mangaBeingRead(status: String, chapterIids: List<String>, isRead: (String) -> Boolean): Boolean =
        status == "reading" || chapterIids.any { it.isNotBlank() && isRead(it) }

    /** 2026-12-01 (owner): archived (long storage, status "read") series never count, on any list. */
    fun mangaArchived(series: JSONObject, archived: Set<String>): Boolean =
        series.optString("status") == "read" ||
            listOf("mid", "id", "title").any { k -> series.optString(k).let { it.isNotBlank() && it in archived } }

    /** A book series counts when any of its books is not finished. */
    fun <B> seriesHasUnread(books: List<B>, finished: (B) -> Boolean): Boolean = books.any { !finished(it) }

    const val NOTHING = "Everything here is already watched or read - nothing left to pick."
}
