package dev.homelab

import android.Manifest
import android.app.Application
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.BroadcastReceiver
import android.content.Context
import org.json.JSONObject
import android.content.Intent
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder
import androidx.concurrent.futures.ResolvableFuture
import androidx.wear.protolayout.ActionBuilders
import androidx.wear.protolayout.ColorBuilders.argb
import androidx.wear.protolayout.DimensionBuilders.dp
import androidx.wear.protolayout.LayoutElementBuilders
import androidx.wear.protolayout.ModifiersBuilders
import androidx.wear.protolayout.ResourceBuilders
import androidx.wear.protolayout.TimelineBuilders
import androidx.wear.protolayout.material.ChipColors
import androidx.wear.protolayout.material.CompactChip
import androidx.wear.protolayout.material.Text
import androidx.wear.protolayout.material.Typography
import androidx.wear.protolayout.material.layouts.PrimaryLayout
import androidx.wear.tiles.RequestBuilders
import androidx.wear.tiles.TileBuilders
import androidx.wear.tiles.TileService
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.NetworkType
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import com.google.common.util.concurrent.ListenableFuture
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.async
import kotlinx.coroutines.launch
import java.util.concurrent.TimeUnit

class App : Application() {
    override fun onCreate() {
        super.onCreate()
        Repo.init(this)
        Look.load(this)
        MeshBle.init(this)
        Alerts.createChannel(this)
        AlertWorker.schedule(this)
        SleepWorker.schedule(this)
        WeekcalWorker.schedule(this)   // 2.25: Week calendar <-> the server's calendar
        Loc.init(this)
        Shelf.init(this)
    }
}

object Alerts {
    private const val CHANNEL = "homelab"
    const val EXTRA_SERVER = "server"

    fun createChannel(ctx: Context) {
        ctx.getSystemService(NotificationManager::class.java).createNotificationChannel(
            NotificationChannel(CHANNEL, "Server alerts", NotificationManager.IMPORTANCE_HIGH),
        )
    }

    /** Remove a notification whose situation is over (e.g. a pen request that timed out). */
    fun cancel(ctx: Context, serverId: String, alertId: String) {
        ctx.getSystemService(NotificationManager::class.java).cancel((serverId + alertId).hashCode())
    }

    /** "Someone is viewing your position" - who, on the watch's own screen. */
    fun viewed(ctx: Context, names: List<String>) {
        if (Build.VERSION.SDK_INT >= 33 &&
            ctx.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
        ) return
        val open = PendingIntent.getActivity(
            ctx, 77, Intent(ctx, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
        ctx.getSystemService(NotificationManager::class.java).notify(
            "viewed".hashCode(),
            Notification.Builder(ctx, CHANNEL)
                .setSmallIcon(R.drawable.ic_stat_homelab)
                .setContentTitle("Your position is being viewed")
                .setContentText(names.joinToString(", ") + (if (names.size == 1) " is" else " are") + " looking at where this watch is")
                .setContentIntent(open)
                .setAutoCancel(true)
                .build(),
        )
    }

    /** One notification per new look at the position: who and when (the newest check is the first row). */
    fun checked(ctx: Context, fresh: List<JSONObject>) {
        if (fresh.isEmpty()) return
        if (Build.VERSION.SDK_INT >= 33 &&
            ctx.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
        ) return
        val open = PendingIntent.getActivity(
            ctx, 78, Intent(ctx, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
        val fmt = java.text.SimpleDateFormat("EEE HH:mm", java.util.Locale.getDefault())
        val first = fresh.first()
        val who = first.optString("name").ifBlank { "Someone" }
        val text = if (fresh.size == 1) "$who · ${fmt.format(java.util.Date(first.optLong("ts") * 1000))}"
        else "${fresh.size} new checks · latest $who at ${fmt.format(java.util.Date(first.optLong("ts") * 1000))}"
        ctx.getSystemService(NotificationManager::class.java).notify(
            "checked".hashCode() + first.optInt("seq"),
            Notification.Builder(ctx, CHANNEL)
                .setSmallIcon(R.drawable.ic_stat_homelab)
                .setContentTitle("Someone checked this watch's position")
                .setContentText(text)
                .setContentIntent(open)
                .setAutoCancel(true)
                .build(),
        )
    }

    fun notify(ctx: Context, s: Server, alerts: List<Alert>) {
        if (Build.VERSION.SDK_INT >= 33 &&
            ctx.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
        ) return
        val open = PendingIntent.getActivity(
            ctx, s.id.hashCode(),
            Intent(ctx, MainActivity::class.java).putExtra(EXTRA_SERVER, s.id).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
        val nm = ctx.getSystemService(NotificationManager::class.java)
        for (a in alerts) {
            val b = Notification.Builder(ctx, CHANNEL)
                .setSmallIcon(R.drawable.ic_stat_homelab)
                .setContentTitle(s.name)
                .setContentText(a.text)
                .setContentIntent(open)
                .setAutoCancel(true)
            if (a.id.startsWith("access:")) {   // pen connect/enrol: Approve / Deny on the notification
                val aid = a.id.removePrefix("access:")
                val nid = (s.id + a.id).hashCode()
                b.addAction(AccessActionReceiver.action(ctx, s.id, aid, true, nid))
                b.addAction(AccessActionReceiver.action(ctx, s.id, aid, false, nid))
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
        ctx.getSystemService(NotificationManager::class.java).cancel(intent.getIntExtra("notif", 0))
        val pending = goAsync()
        CoroutineScope(Dispatchers.Main).launch {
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

/** The gentle option: one quiet check per server every 15 minutes. */
class AlertWorker(ctx: Context, params: WorkerParameters) : CoroutineWorker(ctx, params) {
    override suspend fun doWork(): Result {
        val prefs = Repo.prefs
        if (prefs.alerts != 1 || Repo.foreground) return Result.success()
        if (!prefs.alertsOnLte && Net.onCellular(applicationContext)) return Result.success()
        // Repo's maps belong to the main thread (the requests themselves run on IO)
        kotlinx.coroutines.withContext(Dispatchers.Main) {
            Repo.servers.value.forEach { s -> runCatching { Repo.syncOnce(s, quiet = true, waitSeconds = 0) } }
        }
        return Result.success()
    }

    companion object {
        fun schedule(ctx: Context) {
            val wm = WorkManager.getInstance(ctx)
            if (Repo.prefs.alerts != 1) {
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

/** Instant alerts: a quiet long-poll per server (answers only when something important changes). */
class AlertService : Service() {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main)
    private var started = false

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val nm = getSystemService(NotificationManager::class.java)
        nm.createNotificationChannel(NotificationChannel("live", "Live connection", NotificationManager.IMPORTANCE_MIN))
        val n = Notification.Builder(this, "live")
            .setSmallIcon(R.drawable.ic_stat_homelab)
            .setContentTitle("Watching your servers")
            .setContentIntent(PendingIntent.getActivity(this, 1, Intent(this, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE))
            .setOngoing(true)
            .build()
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
            val prefs = Repo.prefs
            when {
                prefs.alerts != 2 -> {
                    stopSelf()
                    return
                }
                Repo.foreground -> delay(5_000)
                !prefs.alertsOnLte && Net.onCellular(this) -> delay(60_000)
                else -> {
                    // 2.15 (review D5): every server is polled at the same time (each call returns at once if
                    // anything important changed, otherwise after up to 80 s) - one after another, an alert on the
                    // last server waited for all the others. All on the main thread, like before.
                    val list = Repo.servers.value
                    kotlinx.coroutines.coroutineScope {
                        list.map { s ->
                            async {
                                try {
                                    Repo.syncOnce(s, quiet = true, waitSeconds = 80)
                                } catch (e: CancellationException) {
                                    throw e
                                } catch (e: Exception) {
                                    delay(10_000)
                                }
                            }
                        }.forEach { it.await() }
                    }
                    if (list.isEmpty()) delay(60_000)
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
    }
}

class BootReceiver : BroadcastReceiver() {
    override fun onReceive(ctx: Context, intent: Intent) {
        if (intent.action == Intent.ACTION_BOOT_COMPLETED) {
            if (Repo.prefs.alerts == 2) runCatching { ctx.startForegroundService(Intent(ctx, AlertService::class.java)) }
            if (Repo.prefs.sharing) runCatching { ctx.startForegroundService(Intent(ctx, LocatorService::class.java)) }
        }
    }
}

// ---------------------------------------------------------------------------- tile

object Widgets {
    private var last: String? = null
    private var lastAt = 0L

    /** 2.15 (review D2): redraw the tile when servers, online count or alerts change - the CPU/RAM line alone
     *  refreshes it at most once a minute (it changed on every sync and woke the tile each time). */
    fun refresh(ctx: Context) {
        val g = Glance.now()
        Complications.changed(ctx, g)
        val sig = "${g.total}/${g.online}/${g.alerts}"
        val now = System.currentTimeMillis()
        if (sig == last && now - lastAt < 60_000L) return
        last = sig
        lastAt = now
        runCatching { TileService.getUpdater(ctx).requestUpdate(HomelabTileService::class.java) }
    }
}

internal data class Glance(val total: Int, val online: Int, val alerts: Int, val line: String) {
    companion object {
        fun now(): Glance {
            val servers = Repo.servers.value
            val links = Repo.links.value
            val ovs = Repo.overviews.value
            val online = servers.count { links[it.id]?.online == true }
            val alerts = servers.sumOf { ovs[it.id]?.alerts?.size ?: 0 }
            val first = servers.firstOrNull()?.let { ovs[it.id] }
            val line = first?.let { "CPU ${it.cpu}% · RAM ${it.mem}%" + (it.temp?.let { t -> " · $t°" } ?: "") } ?: ""
            return Glance(servers.size, online, alerts, line)
        }
    }
}

class HomelabTileService : TileService() {
    override fun onTileRequest(requestParams: RequestBuilders.TileRequest): ListenableFuture<TileBuilders.Tile> {
        val device = requestParams.deviceConfiguration
        val g = Glance.now()
        val open = ModifiersBuilders.Clickable.Builder().setId("open").setOnClick(
            ActionBuilders.LaunchAction.Builder().setAndroidActivity(
                ActionBuilders.AndroidActivity.Builder().setPackageName(packageName)
                    .setClassName(MainActivity::class.java.name).build(),
            ).build(),
        ).build()
        val headline = when {
            g.total == 0 -> "No servers yet"
            g.alerts > 0 -> "${g.alerts} alert${if (g.alerts == 1) "" else "s"}"
            else -> "${g.online}/${g.total} online"
        }
        val color = when {
            g.alerts > 0 -> 0xFFFFB300.toInt()
            g.total > 0 && g.online < g.total -> 0xFFE57373.toInt()
            else -> 0xFF3DDC84.toInt()
        }
        val layout = PrimaryLayout.Builder(device)
            .setPrimaryLabelTextContent(
                Text.Builder(this, "Homelab").setTypography(Typography.TYPOGRAPHY_CAPTION1).setColor(argb(0xFF9E9E9E.toInt())).build(),
            )
            .setContent(
                LayoutElementBuilders.Column.Builder()
                    .setHorizontalAlignment(LayoutElementBuilders.HORIZONTAL_ALIGN_CENTER)
                    .addContent(Text.Builder(this, headline).setTypography(Typography.TYPOGRAPHY_TITLE2).setColor(argb(color)).build())
                    .addContent(LayoutElementBuilders.Spacer.Builder().setHeight(dp(4f)).build())
                    .addContent(Text.Builder(this, g.line).setTypography(Typography.TYPOGRAPHY_CAPTION2).setColor(argb(0xFFFFFFFF.toInt())).build())
                    .build(),
            )
            .setPrimaryChipContent(
                CompactChip.Builder(this, "Open", open, device)
                    .setChipColors(ChipColors(argb(0xFF2E8B74.toInt()), argb(0xFFFFFFFF.toInt()))).build(),
            )
            .build()
        val tile = TileBuilders.Tile.Builder().setResourcesVersion("1").setFreshnessIntervalMillis(15 * 60_000)
            .setTileTimeline(TimelineBuilders.Timeline.fromLayoutElement(layout)).build()
        return ResolvableFuture.create<TileBuilders.Tile>().apply { set(tile) }
    }

    override fun onTileResourcesRequest(requestParams: RequestBuilders.ResourcesRequest): ListenableFuture<ResourceBuilders.Resources> =
        ResolvableFuture.create<ResourceBuilders.Resources>().apply { set(ResourceBuilders.Resources.Builder().setVersion("1").build()) }
}
