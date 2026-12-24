package dev.homelab

import android.content.Context
import android.net.Uri
import android.os.Bundle
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.NetworkType
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import org.json.JSONObject
import java.time.LocalDate
import java.util.concurrent.TimeUnit

/*
 * 2.25 (2026-12-20, owner's pick 16): the "Week calendar" watch app's timetable lives on the server too (the phone shows its lessons
 * on each day, and a change made anywhere comes back here), and the server calendar's next two weeks show in Week calendar.
 * Week calendar opens a door only for apps signed with the same key (dev.weekcal.permission.SHARE). Nothing happens when it is
 * not installed, or when this watch is not a manager of the server (the calendar is the owner's).
 */
object WeekcalSync {
    private val DOOR: Uri = Uri.parse("content://dev.weekcal.share")

    fun installed(ctx: Context) = runCatching { ctx.packageManager.getPackageInfo("dev.weekcal", 0) }.isSuccess

    suspend fun run(ctx: Context): String {
        if (!installed(ctx)) return "Week calendar is not on this watch"
        val s = Repo.servers.value.firstOrNull() ?: return "No server"
        val cr = ctx.contentResolver
        val here = cr.call(DOOR, "get", null, null) ?: return "Week calendar did not answer"
        val body = JSONObject().put("at", here.getLong("at"))
            .put("doc", here.getString("doc")?.let { runCatching { JSONObject(it) }.getOrNull() } ?: JSONObject.NULL)
            .put("reminders", here.getString("reminders")?.let { runCatching { JSONObject(it) }.getOrNull() } ?: JSONObject())
        if (here.getLong("at") == 0L) body.put("doc", JSONObject.NULL)          // never changed here: the server's copy (if any) wins
        val back = Repo.agenda(s.id, "POST", "/v1/agenda/week", body) ?: return "No answer"
        var line = "timetable in step"
        if (back.optLong("at") > here.getLong("at") && back.optJSONObject("doc") != null) {
            val put = Bundle().apply { putString("doc", back.getJSONObject("doc").toString()); putString("reminders", back.optJSONObject("reminders")?.toString() ?: "{}"); putLong("at", back.optLong("at")) }
            if (cr.call(DOOR, "put", null, put)?.getBoolean("taken") == true) line = "timetable updated from the server"
        }
        val today = LocalDate.now()
        val rows = Repo.agenda(s.id, "GET", "/v1/agenda/between?a=$today&b=${today.plusDays(14)}")?.optJSONArray("rows")
        if (rows != null) {
            val slim = org.json.JSONArray()
            for (i in 0 until minOf(rows.length(), 200)) rows.getJSONObject(i).let { e ->
                slim.put(JSONObject().put("title", e.optString("title")).put("start", e.optString("start")).put("end", e.optString("end")).put("all_day", e.optBoolean("all_day")).put("place", e.optString("place")))
            }
            cr.call(DOOR, "events", null, Bundle().apply { putString("events", slim.toString()) })
            line += ", ${slim.length()} events"
        }
        return line
    }
}

class WeekcalWorker(ctx: Context, params: WorkerParameters) : CoroutineWorker(ctx, params) {
    override suspend fun doWork(): Result {
        runCatching { WeekcalSync.run(applicationContext) }
        return Result.success()
    }

    companion object {
        fun schedule(ctx: Context) {
            if (!WeekcalSync.installed(ctx)) return
            WorkManager.getInstance(ctx).enqueueUniquePeriodicWork("weekcal", ExistingPeriodicWorkPolicy.KEEP,
                PeriodicWorkRequestBuilder<WeekcalWorker>(60, TimeUnit.MINUTES)
                    .setConstraints(Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build()).build())
        }
    }
}
