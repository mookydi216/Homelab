package dev.homelab.phone

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.graphics.BitmapFactory
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.io.File

/**
 * 2026-12-17 (owner picks 1, 4, 5, 20): the phone as a storage unit, the careful way.
 *  - Low space: under [reserveGb] free, the automatic "keep on phone" pass (Away.topUp) stops moving new things here and
 *    says so (Storage page + Home). Things the owner taps by hand still download.
 *  - Watched episodes that leave the phone (Away.sweepWatched) are listed for 7 days with "Bring back" (re-download).
 *  - Covers of everything kept on the phone are saved next to it (files dir, not the cache Android may clear), so the
 *    Downloaded shelves show covers with no server.
 *  - When the last queued piece of a series finishes, one notification with the series' cover: "<series> is on your phone".
 */
object PhoneSpace {
    private fun prefs(ctx: Context) = ctx.getSharedPreferences("phonespace", Context.MODE_PRIVATE)

    // ---------------------------------------------------------------------------------------------------- low space
    fun reserveGb(ctx: Context) = prefs(ctx).getInt("reserve_gb", 8)
    fun setReserveGb(ctx: Context, gb: Int) = prefs(ctx).edit().putInt("reserve_gb", gb.coerceIn(1, 64)).apply()
    private fun target(ctx: Context) = (if (useSd(ctx)) sdDir(ctx) else null) ?: OfflineMedia.dir(ctx)
    fun free(ctx: Context) = target(ctx).usableSpace
    fun total(ctx: Context) = target(ctx).totalSpace
    fun low(ctx: Context) = free(ctx) < reserveGb(ctx) * 1_000_000_000L
    fun lowText(ctx: Context) = "Phone almost full: ${bytesLabel(free(ctx))} free of ${bytesLabel(total(ctx))}. " +
        "Moving new things to the phone is paused until ${reserveGb(ctx)} GB is free."

    // ---------------------------------------------------------------------------------------------------- SD card (phone-only 7)
    /** The app's folder on a removable SD card, or null when there is none. */
    fun sdDir(ctx: Context): File? = ctx.getExternalFilesDirs("offline").drop(1).firstOrNull { d ->
        d != null && android.os.Environment.getExternalStorageState(d) == android.os.Environment.MEDIA_MOUNTED
    }?.apply { mkdirs() }
    fun useSd(ctx: Context) = prefs(ctx).getBoolean("use_sd", false)
    fun setUseSd(ctx: Context, on: Boolean) = prefs(ctx).edit().putBoolean("use_sd", on).apply()

    // ---------------------------------------------------------------------------------------------------- weekly clean-up (phone-only 8)
    /** What could go to free space: watched episodes still here, and things kept over 60 days and never opened since. */
    fun cleanupSuggestions(ctx: Context): List<OfflineEntry> {
        val old = System.currentTimeMillis() - 60L * 86_400_000L
        return OfflineMedia.all(ctx).filter { it.state == "done" && !it.key.contains("|pt|") }.filter { e ->
            (e.kind == "jf" && Away.watchedAt(ctx, e.key) > 0) ||
                (OfflineMedia.orderOf(ctx, e.key) in 1 until old && e.kind == "jf")
        }.filterNot { PhoneStorage.isRelayed(ctx, it.id) }   // the only copy: never suggested
            .sortedByDescending { it.size }
    }

    fun cleanUp(ctx: Context, items: List<OfflineEntry>) {
        items.forEach { e -> if (e.kind == "jf") rememberLeft(ctx, e) }                // "Bring back" works for these too
        OfflineMedia.removeMany(ctx, items.map { it.key })
    }

    // ---------------------------------------------------------------------------------------------------- watched, undo
    private const val UNDO_DAYS = 7

    /** Called just before Away.sweepWatched removes an episode. */
    fun rememberLeft(ctx: Context, e: OfflineEntry) {
        val a = left(ctx).filter { it.optString("key") != e.key }.toMutableList()
        a += e.json().put("key", e.key).put("folder", OfflineMedia.folderOf(ctx, e.key)).put("at", System.currentTimeMillis())
        prefs(ctx).edit().putString("left", JSONArray(a.takeLast(300)).toString()).apply()
    }

    fun left(ctx: Context): List<JSONObject> {
        val cut = System.currentTimeMillis() - UNDO_DAYS * 86_400_000L
        val a = runCatching { JSONArray(prefs(ctx).getString("left", "[]")) }.getOrDefault(JSONArray())
        return (0 until a.length()).mapNotNull { a.optJSONObject(it) }.filter { it.optLong("at") > cut }
    }

    /** "Bring back": queue it again, and keep it from leaving again by itself for this series. */
    fun bringBack(ctx: Context, o: JSONObject): String? {
        val item = LibItem(o.optString("id"), o.optString("title"), o.optString("folder"), o.optString("ext"), o.optLong("size"))
        val err = OfflineMedia.keep(ctx, o.optString("server"), o.optString("kind"), item, o.optLong("size"))
        if (err == null) {
            val rest = left(ctx).filter { it.optString("key") != o.optString("key") }
            prefs(ctx).edit().putString("left", JSONArray(rest).toString()).apply()
            if (o.optString("title").contains(" · ")) Away.setKeepsWatched(ctx, o.optString("title").substringBefore(" · "), true)
        }
        return err
    }

    // ---------------------------------------------------------------------------------------------------- offline covers
    private fun coverDir(ctx: Context) = File(ctx.filesDir, "offline-covers").apply { mkdirs() }
    private fun safe(s: String) = s.replace(Regex("[^A-Za-z0-9._-]"), "_").take(120)
    /** Manga chapters are library books (the shelves ask CoverCache for kind "books"). */
    fun coverFile(ctx: Context, server: String, kind: String, id: String) =
        File(coverDir(ctx), "${safe(server.take(8))}-${if (kind == "manga") "books" else kind}-${safe(id)}.jpg")

    /** Save the cover of something now kept on the phone (once). */
    suspend fun keepCover(ctx: Context, e: OfflineEntry): File? = withContext(Dispatchers.IO) {
        val f = coverFile(ctx, e.server, e.kind, e.id)
        if (f.isFile && f.length() > 0) return@withContext f
        val bytes = runCatching {
            when (e.kind) {
                "jf" -> Repo.jfImage(e.server, "Items/${e.id}/Images/Primary", 360)
                "manga", "books" -> Repo.libraryCover(e.server, e.id, "books")
                else -> null
            }
        }.getOrNull()?.takeIf { it.size > 100 }
        bytes?.let { f.writeBytes(it); f }
    }

    // ---------------------------------------------------------------------------------------------------- episode details
    // 2026-12-17 (pick 14): an episode kept on the phone plays with no server, so its intro / recap / credits marks and
    // series name are saved with it - skip intro and the per-show dub/sub choice then work offline too.
    private fun metaFile(ctx: Context, server: String, id: String) = File(ctx.filesDir, "offline-meta/${safe(server.take(8))}-${safe(id)}.json")
    fun meta(ctx: Context, server: String, id: String): JSONObject? =
        runCatching { JSONObject(metaFile(ctx, server, id).readText()) }.getOrNull()
    suspend fun keepMeta(ctx: Context, server: String, id: String): JSONObject? = withContext(Dispatchers.IO) {
        meta(ctx, server, id) ?: runCatching { Repo.jfItem(server, id) }.getOrNull()?.also { m ->
            metaFile(ctx, server, id).apply { parentFile?.mkdirs() }.writeText(m.toString())
        }
    }

    // ---------------------------------------------------------------------------------------------------- series moved
    fun seriesOf(e: OfflineEntry, folder: String) = when {
        e.kind == "manga" && folder.isNotBlank() -> folder
        e.title.contains(" · ") -> e.title.substringBefore(" · ")
        else -> ""
    }

    /** After one download finished: if nothing more of its series is waiting, tell the owner once, with the cover. */
    suspend fun afterDone(ctx: Context, e: OfflineEntry) {
        runCatching { keepCover(ctx, e) }
        if (e.kind == "jf") runCatching { keepMeta(ctx, e.server, e.id) }
        val folder = OfflineMedia.folderOf(ctx, e.key)
        val series = seriesOf(e, folder)
        if (series.isBlank()) return
        val same = OfflineMedia.all(ctx).filter { it.server == e.server && seriesOf(it, OfflineMedia.folderOf(ctx, it.key)) == series }
        if (same.any { it.state == "queued" || it.state == "downloading" }) return
        val done = same.count { it.state == "done" }
        if (done < 2) return                                      // one-offs don't need a notification
        val tag = "moved-${e.server.take(8)}-$series"
        val last = prefs(ctx).getInt(tag, 0)
        if (last == done) return                                   // already told about exactly this
        prefs(ctx).edit().putInt(tag, done).apply()
        val what = if (e.kind == "manga") "chapters" else if (e.kind == "jf") "episodes" else "items"
        val cover = coverFile(ctx, e.server, e.kind, e.id).takeIf { it.isFile }?.let { BitmapFactory.decodeFile(it.path) }
        val nm = ctx.getSystemService(NotificationManager::class.java)
        nm.createNotificationChannel(NotificationChannel("moved", "Moved to the phone", NotificationManager.IMPORTANCE_DEFAULT))
        val open = PendingIntent.getActivity(ctx, tag.hashCode(),
            Intent(ctx, MainActivity::class.java).putExtra("go", "downloaded").addFlags(Intent.FLAG_ACTIVITY_NEW_TASK),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        val n = Notification.Builder(ctx, "moved").setSmallIcon(android.R.drawable.stat_sys_download_done)
            .setContentTitle("$series is on your phone").setContentText("$done $what, ready offline")
            .setContentIntent(open).setAutoCancel(true)
            .apply { if (cover != null) setLargeIcon(cover).setStyle(Notification.BigPictureStyle().bigPicture(cover)) }
            .build()
        runCatching { nm.notify(tag.hashCode(), n) }
    }
}


/** Once a week: if more than 1 GB could be freed, one notification that opens Storage (nothing is removed by itself). */
class CleanupWorker(ctx: Context, params: androidx.work.WorkerParameters) : androidx.work.CoroutineWorker(ctx, params) {
    override suspend fun doWork(): Result {
        val ctx = applicationContext
        val items = PhoneSpace.cleanupSuggestions(ctx)
        val bytes = items.sumOf { it.size }
        if (bytes < 1_000_000_000L) return Result.success()
        val nm = ctx.getSystemService(NotificationManager::class.java)
        nm.createNotificationChannel(NotificationChannel("cleanup", "Free up space", NotificationManager.IMPORTANCE_LOW))
        val server = items.first().server
        val open = PendingIntent.getActivity(ctx, 7731, Intent(ctx, MainActivity::class.java)
            .putExtra("go", "phonestorage").putExtra("server", server).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        runCatching {
            nm.notify(7731, Notification.Builder(ctx, "cleanup").setSmallIcon(android.R.drawable.ic_menu_delete)
                .setContentTitle("Free ${bytesLabel(bytes)} on this phone")
                .setContentText("${items.size} watched or long-kept episodes could go. Tap to choose.")
                .setContentIntent(open).setAutoCancel(true).build())
        }
        return Result.success()
    }

    companion object {
        fun schedule(ctx: Context) {
            androidx.work.WorkManager.getInstance(ctx).enqueueUniquePeriodicWork("cleanup-weekly",
                androidx.work.ExistingPeriodicWorkPolicy.KEEP,
                androidx.work.PeriodicWorkRequestBuilder<CleanupWorker>(7, java.util.concurrent.TimeUnit.DAYS).build())
        }
    }
}
