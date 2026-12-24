package dev.homelab.phone

import android.content.Context
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.NetworkType
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import org.json.JSONObject
import java.util.concurrent.TimeUnit

/**
 * 2026-12-02 (owner: "make the assistant download to the phone the mangas it thinks I would like or new chapters, then
 * delete after reading, for reading on the trip to school or work").
 *
 * The server chooses (`GET /v1/assistant/trip/pack`: next chapters of what I'm reading, new chapters, series I liked);
 * the phone downloads them into the normal offline store flagged `trip`, and deletes each one as soon as it is read to
 * the end. A chapter the owner pins by hand ("Keep on this phone") loses the flag and is never deleted.
 * Runs every 3 h on Wi-Fi (and "Pack now"); the sweep (delete what is read) also runs whenever the Manga page opens.
 */
object TripReading {
    private fun sp(ctx: Context) = ctx.getSharedPreferences("trip_reading", Context.MODE_PRIVATE)
    fun enabled(ctx: Context) = sp(ctx).getBoolean("on", false)
    fun count(ctx: Context) = sp(ctx).getInt("n", 12).coerceIn(3, 40)

    fun setEnabled(ctx: Context, on: Boolean) { sp(ctx).edit().putBoolean("on", on).apply(); TripWorker.schedule(ctx) }
    fun setCount(ctx: Context, n: Int) { sp(ctx).edit().putInt("n", n.coerceIn(3, 40)).apply() }

    /** Read to the end: an explicit read mark, or a saved place at 97 %+ (same rule as the server's assistant_trip.finished). */
    internal fun finished(readMark: Boolean, fraction: Double?): Boolean = readMark || (fraction != null && fraction >= 0.97)

    internal fun finished(st: BookState, iid: String): Boolean =
        finished(st.readMarks().optBoolean(iid), st.pos(iid)?.optDouble("f", 0.0))

    /** Free the phone copies that are read. Local only - no network. Returns how many were deleted. */
    fun sweep(ctx: Context, server: String, st: BookState): Int {
        val done = OfflineBooks.tripEntries(ctx, server.take(8)).filter { finished(st, it) }
        OfflineBooks.removeMany(ctx, done.map { server to it })
        return done.size
    }

    class Result(val removed: Int, val added: Int, val waiting: Int, val note: String)

    /** Delete read ones, then top up to [count] unread trip chapters. [manual] also allows mobile data. */
    suspend fun sync(ctx: Context, s: Server, manual: Boolean = false): Result {
        if (!enabled(ctx) && !manual) return Result(0, 0, 0, "off")
        val st = BookState(s.id)
        st.load()
        val removed = sweep(ctx, s.id, st)
        val mine = OfflineBooks.tripEntries(ctx, s.id.take(8))
        val room = count(ctx) - mine.size
        if (room <= 0) return Result(removed, 0, mine.size, "full")
        if (!manual && SyncNet.onMobileData(ctx)) return Result(removed, 0, mine.size, "waiting for Wi-Fi")
        val have = OfflineBooks.downloaded(ctx, s.id).joinToString(",")
        val d = Repo.callAny(s.id, "GET", "/v1/assistant/trip/pack?n=$room&mb=${if (manual) 250 else 150}&have=${android.net.Uri.encode(have)}",
            timeout = 45_000) as? JSONObject ?: return Result(removed, 0, mine.size, "server did not answer")
        var added = 0
        val items = d.optJSONArray("items")
        for (i in 0 until (items?.length() ?: 0)) {
            val it = items!!.getJSONObject(i)
            val iid = it.optString("iid")
            if (iid.isBlank() || OfflineBooks.has(ctx, s.id, iid)) continue
            val item = LibItem(iid, "Ch ${it.optString("chapter")} · ${it.optString("title")}".trim(), it.optString("series"), "cbz",
                it.optLong("size"), it.optLong("mtime"))
            val ok = runCatching { OfflineBooks.download(ctx, s.id, item, kind = "manga", trip = true) }.isSuccess
            if (ok) added++
        }
        // 2026-12-09 (owner pick 21, "prefetch when leaving home"): the next unwatched episodes of what is being watched
        // come along too (2 per show, up to 4 shows from Continue watching); watched copies are cleared first when
        // "remove watched episodes" is on. They go through the normal download queue (Transfers).
        var eps = 0
        if (manual || !SyncNet.onMobileData(ctx)) {
            runCatching { Away.sweepWatched(ctx, s.id) }
            val shows = LinkedHashMap<String, String>()
            runCatching { Repo.jfResume(s.id)?.optJSONArray("items").objects() }.getOrNull().orEmpty().forEach { r ->
                val sid = r.optString("series_id").ifBlank { r.optString("parent_id") }
                if (r.optString("type") != "Movie" && sid.isNotBlank()) shows.putIfAbsent(sid, r.optString("series").ifBlank { r.optString("name") })
            }
            val want = ArrayList<Triple<String, LibItem, Long>>()
            for ((sid, name) in shows.entries.take(4)) {
                runCatching { Repo.jfItems(s.id, sid, "", "Episode", 0, "SortName", limit = 500)?.optJSONArray("items").objects() }.getOrNull().orEmpty()
                    .sortedWith(compareBy({ it.optInt("season") }, { it.optInt("episode") })).filter { !it.optBoolean("played") }.take(2)
                    .forEach { e -> want += Triple("jf", LibItem(e.optString("id"), "$name · ${e.optString("name")}", "", "mkv", e.optLong("size")), e.optLong("size")) }
            }
            eps = runCatching { OfflineMedia.keepMany(ctx, s.id, want).first }.getOrDefault(0)
        }
        if (added + eps > 0) Haptics.cue(Haptics.Cue.DONE)
        val note = listOfNotNull(added.takeIf { it > 0 }?.let { "packed $it chapter(s)" }, eps.takeIf { it > 0 }?.let { "$it episode(s) coming" })
            .joinToString(", ").ifBlank { "nothing new to pack" }
        return Result(removed, added, mine.size + added, note)
    }
}

class TripWorker(ctx: Context, params: WorkerParameters) : CoroutineWorker(ctx, params) {
    override suspend fun doWork(): Result {
        if (!TripReading.enabled(applicationContext)) return Result.success()
        Repo.servers.value.forEach { s ->
            runCatching { TripReading.sync(applicationContext, s) }
            runCatching { scheduleBeforeLeaving(applicationContext, s) }   // the next weekday's pre-leaving run
        }
        return Result.success()
    }

    companion object {
        /** Milliseconds from [nowMs] until the next weekday occurrence of "HH:mm" ([packAt]); pure, tested in TripReadingTest. */
        internal fun delayUntil(packAt: String, nowMs: Long, zone: java.time.ZoneId = java.time.ZoneId.systemDefault()): Long {
            val (h, m) = packAt.split(":").map { it.toInt() }
            var t = java.time.Instant.ofEpochMilli(nowMs).atZone(zone).withHour(h).withMinute(m).withSecond(0).withNano(0)
            while (t.toInstant().toEpochMilli() <= nowMs || t.dayOfWeek.value > 5) t = t.plusDays(1)
            return t.toInstant().toEpochMilli() - nowMs
        }

        /** 2026-12-02 (N2): one extra pack run shortly BEFORE the owner usually leaves home (the server learns the time from place_leave events). */
        suspend fun scheduleBeforeLeaving(ctx: Context, s: Server) {
            val d = runCatching { Repo.callAny(s.id, "GET", "/v1/assistant/leaving-time") as? org.json.JSONObject }.getOrNull() ?: return
            if (!d.optBoolean("known")) return
            val delay = runCatching { delayUntil(d.optString("pack_at"), System.currentTimeMillis()) }.getOrNull() ?: return
            WorkManager.getInstance(ctx).enqueueUniqueWork("trip-before-leaving", androidx.work.ExistingWorkPolicy.REPLACE,
                androidx.work.OneTimeWorkRequestBuilder<TripWorker>().setInitialDelay(delay, TimeUnit.MILLISECONDS)
                    .setConstraints(Constraints.Builder().setRequiredNetworkType(Net.localWork(ctx)).build()).build())
        }

        fun schedule(ctx: Context) {
            val wm = WorkManager.getInstance(ctx)
            if (!TripReading.enabled(ctx)) { wm.cancelUniqueWork("trip-reading"); return }
            wm.enqueueUniquePeriodicWork("trip-reading", ExistingPeriodicWorkPolicy.UPDATE,
                PeriodicWorkRequestBuilder<TripWorker>(3, TimeUnit.HOURS)
                    .setConstraints(Constraints.Builder().setRequiredNetworkType(Net.localWork(ctx)).setRequiresBatteryNotLow(true).build()).build())
        }
    }
}
