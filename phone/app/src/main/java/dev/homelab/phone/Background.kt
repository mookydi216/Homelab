package dev.homelab.phone

import android.Manifest
import android.app.Application
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.NetworkType
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch
import java.util.concurrent.TimeUnit

class App : Application() {
    // PHONE-10: worker registration is not needed for the first frame; keep it off the cold-start main path.
    private val appScope = CoroutineScope(SupervisorJob() + Dispatchers.Default)

    override fun onCreate() {
        super.onCreate()
        CrashLog.install(this)
        Haptics.load(this)
        TextSize.load(this)
        Overview.appCode = runCatching { packageManager.getPackageInfo(packageName, 0).let { if (android.os.Build.VERSION.SDK_INT >= 28) it.longVersionCode else @Suppress("DEPRECATION") it.versionCode.toLong() } }.getOrDefault(0L)
        Repo.init(this)
        OneDevice.adopt(this)   // mini apps: be the same device as the full app (no-op in the full app)
        ThemeState.load(this)
        Alerts.createChannel(this)
        appScope.launch {
            runCatching {
                AlertWorker.schedule(this@App)
                LocationWorker.schedule(this@App)
                PresenceWorker.schedule(this@App)
                runCatching { CleanupWorker.schedule(this@App) }   // 2026-12-17: weekly "free up space" suggestion
            }
        }
    }
}

/** 2026-11-22: a crash on the owner's phone left nothing to read (no cable for logcat). The next start now shows
 *  what went wrong, with a Copy button, in the "update available" spot of every app (phone and mini apps). */
object CrashLog {
    private const val FILE = "last-crash.txt"
    fun install(ctx: android.content.Context) {
        val app = ctx.applicationContext
        val previous = Thread.getDefaultUncaughtExceptionHandler()
        Thread.setDefaultUncaughtExceptionHandler { t, e ->
            runCatching {
                val info = runCatching { app.packageManager.getPackageInfo(app.packageName, 0) }.getOrNull()
                val text = "${app.packageName} ${info?.versionName} · Android ${android.os.Build.VERSION.RELEASE} · " +
                    "${android.os.Build.MANUFACTURER} ${android.os.Build.MODEL} · thread ${t.name}\n" +
                    android.util.Log.getStackTraceString(e).take(12_000)
                java.io.File(app.filesDir, FILE).writeText(text)
            }
            previous?.uncaughtException(t, e)
        }
    }
    fun last(ctx: android.content.Context): String? = runCatching {
        java.io.File(ctx.filesDir, FILE).takeIf { it.exists() }?.readText()
    }.getOrNull()
    fun clear(ctx: android.content.Context) { runCatching { java.io.File(ctx.filesDir, FILE).delete() } }
}

object Alerts {
    private const val CHANNEL = "homelab"
    const val EXTRA_SERVER = "server"

    fun createChannel(ctx: Context) {
        ctx.getSystemService(NotificationManager::class.java)
            .createNotificationChannel(NotificationChannel(CHANNEL, "Server alerts", NotificationManager.IMPORTANCE_HIGH))
    }

    private fun digestPrefs(ctx: Context) = ctx.getSharedPreferences("alert_digest", Context.MODE_PRIVATE)
    fun digest(ctx: Context) = digestPrefs(ctx).getBoolean("on", false)
    fun setDigest(ctx: Context, on: Boolean) = digestPrefs(ctx).edit().putBoolean("on", on).apply()
    /** Opening the app empties the digest (its lines were seen). */
    fun clearDigest(ctx: Context) {
        val sp = digestPrefs(ctx)
        val lines = sp.all.keys.filter { it.startsWith("lines_") }
        if (lines.isNotEmpty()) sp.edit().apply { lines.forEach { remove(it) } }.apply()
    }

    /** Remove a notification whose situation is over (e.g. a pen request that timed out). */
    fun cancel(ctx: Context, serverId: String, alertId: String) {
        ctx.getSystemService(NotificationManager::class.java).cancel((serverId + alertId).hashCode())
    }

    fun notify(ctx: Context, s: Server, all: List<Alert>) {
        // 2026-12-07 (pick 36, two-finger hush): for an hour only security and Approve/Deny alerts get through
        val alerts = if (Hush.active(ctx)) all.filter { it.id.startsWith("access:") || it.id.startsWith("sec:") } else all
        if (alerts.isEmpty()) return
        if (Build.VERSION.SDK_INT >= 33 &&
            ctx.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
        ) return
        val open = PendingIntent.getActivity(
            ctx, s.id.hashCode(), Intent(ctx, MainActivity::class.java).putExtra(EXTRA_SERVER, s.id),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
        val nm = ctx.getSystemService(NotificationManager::class.java)
        // 2026-11-22 alert digest: everything that needs no action right now goes into ONE summary notification
        // that collects the lines until you open it; security, a dead internet line and Approve/Deny stay separate.
        val urgent = { a: Alert -> a.id.startsWith("access:") || a.id.startsWith("sec:") || a.id.startsWith("freeze:") || a.id == "wan" }
        if (digest(ctx) && alerts.count { !urgent(it) } > 0) {
            val sp = digestPrefs(ctx)
            val lines = (sp.getString("lines_" + s.id, "")!!.split("\n").filter { it.isNotBlank() } + alerts.filterNot(urgent).map { it.text.take(120) })
                .distinct().takeLast(20)
            sp.edit().putString("lines_" + s.id, lines.joinToString("\n")).apply()
            val style = Notification.InboxStyle().setBigContentTitle("${lines.size} alerts from ${s.name}")
            lines.takeLast(7).forEach { style.addLine(it) }
            nm.notify((s.id + "digest").hashCode(), Notification.Builder(ctx, CHANNEL).setSmallIcon(R.drawable.ic_stat_homelab)
                .setContentTitle("${s.name}: ${lines.size} alerts").setContentText(lines.last()).setStyle(style)
                .setContentIntent(open).setAutoCancel(true).setOnlyAlertOnce(true).build())
        }
        for (a in alerts.filter { !digest(ctx) || urgent(it) }) {
            val b = Notification.Builder(ctx, CHANNEL).setSmallIcon(R.drawable.ic_stat_homelab)
                .setContentTitle(s.name).setContentText(a.text).setContentIntent(open).setAutoCancel(true)
            if (a.id.startsWith("access:")) {   // a pen connect/enrol: Approve / Deny right on the notification
                val aid = a.id.removePrefix("access:")
                b.addAction(AccessActionReceiver.action(ctx, s.id, aid, true, (s.id + a.id).hashCode()))
                b.addAction(AccessActionReceiver.action(ctx, s.id, aid, false, (s.id + a.id).hashCode()))
            }
            nm.notify((s.id + a.id).hashCode(), b.build())
        }
    }
}

/** Handles the Approve / Deny buttons on a pen-access notification. */
class AccessActionReceiver : BroadcastReceiver() {
    override fun onReceive(ctx: Context, intent: Intent) {
        val server = intent.getStringExtra("server") ?: return
        val aid = intent.getStringExtra("aid") ?: return
        val ok = intent.getBooleanExtra("ok", false)
        val notifId = intent.getIntExtra("notif", 0)
        ctx.getSystemService(NotificationManager::class.java).cancel(notifId)
        val pending = goAsync()
        CoroutineScope(Dispatchers.IO).launch {
            try {
                runCatching { Repo.approveAccess(server, aid, ok) }
                Repo.kick(server)
            } finally {
                pending.finish()
            }
        }
    }

    companion object {
        fun action(ctx: Context, server: String, aid: String, ok: Boolean, notifId: Int): Notification.Action {
            val intent = Intent(ctx, AccessActionReceiver::class.java)
                .putExtra("server", server).putExtra("aid", aid).putExtra("ok", ok).putExtra("notif", notifId)
            val pi = PendingIntent.getBroadcast(
                ctx, (server + aid + ok).hashCode(), intent,
                PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
            )
            return Notification.Action.Builder(null, if (ok) "Approve" else "Deny", pi).build()
        }
    }
}

class AlertWorker(ctx: Context, params: WorkerParameters) : CoroutineWorker(ctx, params) {
    override suspend fun doWork(): Result {
        // 1 = every 15 minutes; 3 = push, with this check as the fallback (and run at once on a push)
        if (Repo.prefs.alerts !in listOf(1, 3) || Repo.foreground) return Result.success()
        Repo.servers.value.forEach { s -> runCatching { Repo.syncOnce(s, quiet = true, waitSeconds = 0) } }
        return Result.success()
    }

    companion object {
        fun schedule(ctx: Context) {
            val wm = WorkManager.getInstance(ctx)
            if (Repo.prefs.alerts !in listOf(1, 3)) {
                wm.cancelUniqueWork("alerts")
                return
            }
            wm.enqueueUniquePeriodicWork(
                "alerts", ExistingPeriodicWorkPolicy.UPDATE,
                PeriodicWorkRequestBuilder<AlertWorker>(15, TimeUnit.MINUTES)
                    .setConstraints(Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build()).build(),
            )
        }
    }
}

/** Instant alerts: one quiet long-poll per server, answered only when something important changes. */
class AlertService : Service() {
    // BG-01: parsing a sync response and publishing widgets must never run on Main.
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
    private var started = false

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        getSystemService(NotificationManager::class.java)
            .createNotificationChannel(NotificationChannel("live", "Live connection", NotificationManager.IMPORTANCE_MIN))
        val n = Notification.Builder(this, "live").setSmallIcon(R.drawable.ic_stat_homelab)
            .setContentTitle("Watching your servers")
            .setContentIntent(PendingIntent.getActivity(this, 1, Intent(this, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE))
            .setOngoing(true).build()
        if (Build.VERSION.SDK_INT >= 34) startForeground(7, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_REMOTE_MESSAGING)
        else startForeground(7, n)
        if (!started) {
            started = true
            scope.launch { loop() }
        }
        return START_STICKY
    }

    private suspend fun loop() {
        while (true) {
            when {
                Repo.prefs.alerts != 2 -> {
                    stopSelf()
                    return
                }
                Repo.foreground -> {
                    // The app runs its own foreground sync; wait for the background transition and resume at once.
                    Repo.foregroundFlow.first { !it }   // suspends until Repo.foreground turns false
                }
                Repo.servers.value.isEmpty() -> delay(60_000)
                else -> for (s in Repo.servers.value) {
                    try {
                        Repo.syncOnce(s, quiet = true, waitSeconds = 80 / Repo.servers.value.size.coerceAtLeast(1))
                    } catch (e: CancellationException) {
                        throw e
                    } catch (e: Exception) {
                        delay(10_000)
                    }
                }
            }
        }
    }

    override fun onDestroy() {
        scope.cancel()
        super.onDestroy()
    }

    companion object {
        fun sync(ctx: Context) {
            val intent = Intent(ctx, AlertService::class.java)
            if (Repo.prefs.alerts == 2) runCatching { ctx.startForegroundService(intent) } else ctx.stopService(intent)
            AlertWorker.schedule(ctx)
        }

        /** Settings: how alerts arrive from now on (a place in [ALERT_WAYS]). */
        fun choose(ctx: Context, way: Int) {
            if (Repo.prefs.alerts == 3 && way != 3) Push.disable(ctx)
            Repo.prefs.alerts = way
            sync(ctx)
            if (way == 3) Push.enable(ctx)
        }
    }
}

class BootReceiver : BroadcastReceiver() {
    override fun onReceive(ctx: Context, intent: Intent) {
        if (intent.action == Intent.ACTION_BOOT_COMPLETED) runCatching { Agenda.schedule(ctx) }   // 3.91: alarms do not survive a restart
        if (intent.action == Intent.ACTION_BOOT_COMPLETED && Repo.prefs.alerts == 2) {
            runCatching { ctx.startForegroundService(Intent(ctx, AlertService::class.java)) }
        }
    }
}
