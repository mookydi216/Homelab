package dev.homelab.phone

import android.Manifest
import android.annotation.SuppressLint
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.location.Location
import android.location.LocationManager
import android.os.BatteryManager
import android.os.Build
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.NetworkType
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.withTimeoutOrNull
import org.json.JSONObject
import java.util.concurrent.TimeUnit
import kotlin.coroutines.resume

/**
 * Find my phone: when the owner switches "Share this phone's location" on for a server, this phone reports
 * where it is to that server (every 15 minutes, and at once when asked or when it is put in lost mode).
 * Switching it off tells the server to delete the stored position. Lost mode shows a message that stays on
 * the screen until the finder turns lost mode off.
 */
object PhoneLocation {
    private fun sp(ctx: Context) = ctx.getSharedPreferences("locshare", Context.MODE_PRIVATE)
    fun sharing(ctx: Context, id: String) = sp(ctx).getBoolean(id, false)

    fun allowed(ctx: Context) = ctx.checkSelfPermission(Manifest.permission.ACCESS_FINE_LOCATION) == PackageManager.PERMISSION_GRANTED ||
        ctx.checkSelfPermission(Manifest.permission.ACCESS_COARSE_LOCATION) == PackageManager.PERMISSION_GRANTED

    fun backgroundAllowed(ctx: Context) = Build.VERSION.SDK_INT < 29 ||
        ctx.checkSelfPermission(Manifest.permission.ACCESS_BACKGROUND_LOCATION) == PackageManager.PERMISSION_GRANTED

    /** Switch sharing for one server. Off = the server forgets this phone's position. */
    suspend fun set(ctx: Context, s: Server, on: Boolean) {
        sp(ctx).edit().putBoolean(s.id, on).putBoolean(FORGET + s.id, !on).apply()
        try {
            if (on) report(ctx, s) else {
                LostNotice.clear(ctx, s.id)
                forget(ctx, s)
            }
        } finally {
            LocationWorker.schedule(ctx)
        }
    }

    /** The server could not be reached when sharing was switched off: it still has the position and must be told. */
    fun toForget(ctx: Context, id: String) = sp(ctx).getBoolean(FORGET + id, false)

    suspend fun forget(ctx: Context, s: Server) {
        runCatching { Repo.api.call(s, "POST", "/v1/locator/report", JSONObject().put("consent", false)) }
            .onSuccess { if (!sharing(ctx, s.id)) sp(ctx).edit().remove(FORGET + s.id).apply() }
    }

    private const val FORGET = "forget "

    /** Send one position (or only the battery, when no fix is possible) and act on the answer. */
    suspend fun report(ctx: Context, s: Server): JSONObject? {
        if (!sharing(ctx, s.id)) return null
        val body = JSONObject().put("consent", true).put("name", Build.MODEL ?: "Phone")
        battery(ctx)?.let { (pct, chg) -> body.put("batt", pct).put("chg", chg) }
        fix(ctx)?.let { body.put("lat", it.latitude).put("lon", it.longitude).put("acc", it.accuracy.toDouble()) }
        val d = Repo.api.call(s, "POST", "/v1/locator/report", body) ?: return null
        onDirectives(ctx, s, d)
        return d
    }

    fun onDirectives(ctx: Context, s: Server, d: JSONObject) {
        val lost = d.optJSONObject("lost")
        if (lost != null && lost.optBoolean("on")) LostNotice.show(ctx, s, lost.optString("msg"), lost.optString("by"))
        else LostNotice.clear(ctx, s.id)
    }

    internal fun battery(ctx: Context): Pair<Int, Boolean>? {
        val bm = ctx.getSystemService(BatteryManager::class.java) ?: return null
        val pct = bm.getIntProperty(BatteryManager.BATTERY_PROPERTY_CAPACITY).takeIf { it in 0..100 } ?: return null
        return pct to bm.isCharging
    }

    /** A fresh fix if the system gives one within 20 s, else the newest last-known one. */
    @SuppressLint("MissingPermission")
    internal suspend fun fix(ctx: Context): Location? {
        if (!allowed(ctx)) return null
        val lm = ctx.getSystemService(LocationManager::class.java) ?: return null
        val providers = listOf(LocationManager.GPS_PROVIDER, LocationManager.NETWORK_PROVIDER, LocationManager.PASSIVE_PROVIDER)
            .filter { runCatching { lm.isProviderEnabled(it) }.getOrDefault(false) }
        if (Build.VERSION.SDK_INT >= 30) {
            for (p in providers.filter { it != LocationManager.PASSIVE_PROVIDER }) {
                val loc = withTimeoutOrNull(20_000) {
                    suspendCancellableCoroutine<Location?> { k ->
                        val cancel = android.os.CancellationSignal()
                        k.invokeOnCancellation { cancel.cancel() }
                        runCatching { lm.getCurrentLocation(p, cancel, ctx.mainExecutor) { k.resume(it) } }.onFailure { k.resume(null) }
                    }
                }
                if (loc != null) return loc
            }
        }
        return providers.mapNotNull { runCatching { lm.getLastKnownLocation(it) }.getOrNull() }.maxByOrNull { it.time }
    }
}

/** The lost-mode message: a high-priority notification that cannot be swiped away while lost mode is on. */
object LostNotice {
    private const val CHANNEL = "lost"

    fun show(ctx: Context, s: Server, msg: String, by: String) {
        if (Build.VERSION.SDK_INT >= 33 &&
            ctx.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
        ) return
        val nm = ctx.getSystemService(NotificationManager::class.java)
        nm.createNotificationChannel(NotificationChannel(CHANNEL, "Lost phone", NotificationManager.IMPORTANCE_HIGH).apply {
            description = "Shown when this phone is marked as lost"
            lockscreenVisibility = Notification.VISIBILITY_PUBLIC
        })
        val open = PendingIntent.getActivity(ctx, 0, Intent(ctx, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE)
        val text = msg.ifBlank { "If you found it, please call the owner." }
        val n = Notification.Builder(ctx, CHANNEL).setSmallIcon(R.drawable.ic_stat_homelab)
            .setContentTitle("This phone is lost")
            .setContentText(text)
            .setStyle(Notification.BigTextStyle().bigText(text + if (by.isNotBlank()) "\n(lost mode turned on by $by)" else ""))
            .setVisibility(Notification.VISIBILITY_PUBLIC)
            .setCategory(Notification.CATEGORY_ALARM)
            .setOngoing(true).setContentIntent(open)
            .build()
        nm.notify(id(s.id), n)
    }

    fun clear(ctx: Context, serverId: String) = ctx.getSystemService(NotificationManager::class.java).cancel(id(serverId))
    private fun id(serverId: String) = 0x4C00 + (serverId.hashCode() and 0xFF)
}

class LocationWorker(ctx: Context, params: WorkerParameters) : CoroutineWorker(ctx, params) {
    override suspend fun doWork(): Result {
        Repo.servers.value.filter { PhoneLocation.sharing(applicationContext, it.id) }
            .forEach { s -> runCatching { PhoneLocation.report(applicationContext, s) } }
        val late = Repo.servers.value.filter { PhoneLocation.toForget(applicationContext, it.id) }
        late.forEach { PhoneLocation.forget(applicationContext, it) }
        if (late.isNotEmpty()) schedule(applicationContext)   // nothing left to do: stops these visits
        // 2026-12-02: the assistant's own position + sensor sample (separate switch in Assistant)
        if (AssistantSensors.enabled(applicationContext)) {
            Repo.servers.value.forEach { s -> runCatching { AssistantSensors.report(applicationContext, s) } }
        }
        return Result.success()
    }

    companion object {
        fun schedule(ctx: Context) {
            val wm = WorkManager.getInstance(ctx)
            if (Repo.servers.value.none { PhoneLocation.sharing(ctx, it.id) || PhoneLocation.toForget(ctx, it.id) } && !AssistantSensors.enabled(ctx)) {
                wm.cancelUniqueWork("locshare")
                return
            }
            wm.enqueueUniquePeriodicWork(
                "locshare", ExistingPeriodicWorkPolicy.UPDATE,
                PeriodicWorkRequestBuilder<LocationWorker>(15, TimeUnit.MINUTES)
                    .setConstraints(Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build()).build(),
            )
        }
    }
}
