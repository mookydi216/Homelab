package dev.homelab

import android.Manifest
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.os.BatteryManager
import android.os.Build
import android.os.IBinder
import android.os.PowerManager
import android.os.VibrationEffect
import android.os.Vibrator
import com.google.android.gms.location.CurrentLocationRequest
import com.google.android.gms.location.LocationServices
import com.google.android.gms.location.Priority
import com.google.android.gms.tasks.CancellationTokenSource
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.async
import kotlinx.coroutines.launch
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import kotlin.coroutines.resume
import kotlin.math.min

/**
 * Find-my-watch engine. A tiny foreground service shares this watch's position + battery with its
 * homelab server so a finder phone (a totally separate connection) can see it on a map.
 *
 * Power/data budget:
 *   * A real GPS fix is taken at most once per `interval` (default 5 min) and the new position is
 *     only *sent* when the watch has actually moved more than `minMove` (default 20 m); otherwise a
 *     few-byte battery heartbeat goes up instead. A forced position refresh every 15 min keeps the
 *     map honest even while the watch sits still.
 *   * "Boost" (the finder asking for updates more often, briefly) shortens the interval and drops the
 *     distance filter — the server hands these directives back on every report.
 *   * "Silence" withholds the coordinates (battery still reported, so you know it's alive).
 *   * "Locate now": between reports the loop long-polls the server (/v1/locator/wait), so a finder's
 *     request (or a boost/silence change) reaches the watch in seconds and it sends one fresh
 *     high-accuracy fix at once. The wearer can also force one from the watch ("Send location now").
 */
object Loc {
    val status = MutableStateFlow("Off")        // human-readable line for the screen
    val sharing = MutableStateFlow(false)       // is the service running?
    val silenced = MutableStateFlow(false)      // sharing paused (position withheld)
    val watched = MutableStateFlow(0L)          // timestamp a finder was last seen looking
    val lastSent = MutableStateFlow<JSONObject?>(null) // last report summary {lat,lon,batt,ts,beat}
    val boostUntil = MutableStateFlow(0L)
    val checkCount = MutableStateFlow(0)         // entries in the "who looked" history
    /** Set to wake the loop for one immediate high-accuracy fix (from the watch's own button). */
    internal val forceNow = kotlinx.coroutines.channels.Channel<Unit>(kotlinx.coroutines.channels.Channel.CONFLATED)

    /** "Send location now" on the watch: one fresh fix, sent straight away. */
    fun sendNow() { forceNow.trySend(Unit) }

    fun init(ctx: Context) {
        sharing.value = Repo.prefs.sharing
        if (Repo.prefs.sharing) start(ctx)
    }

    fun setSharing(ctx: Context, on: Boolean) {
        Repo.prefs.sharing = on
        sharing.value = on
        if (on) start(ctx) else stop(ctx)
    }

    private fun start(ctx: Context) {
        runCatching { ctx.startForegroundService(Intent(ctx, LocatorService::class.java)) }
    }

    private fun stop(ctx: Context) {
        ctx.stopService(Intent(ctx, LocatorService::class.java))
        status.value = "Off"
    }

    /** Set silence from either side; tells the server at once so the phone agrees, then the loop obeys. */
    fun setSilenced(on: Boolean) {
        silenced.value = on
        val id = Repo.prefs.locatorServerId.ifBlank { Repo.servers.value.firstOrNull()?.id ?: return }
        Repo.launch { runCatching { Repo.locatorSettings(id, JSONObject().put("silenced", on)) } }
    }
}

/**
 * Less battery for Find my watch (I15): what one round does, from the battery, whether the watch has
 * moved since its last fix, and what was asked. Pure, so it is unit-tested.
 */
object BatterySaver {
    enum class Plan { FIX, BEAT }

    /** FIX = take a GPS fix; BEAT = only report battery / "still here". The reason is for the status line. */
    fun plan(batt: Int, charging: Boolean, moved: Boolean, hasFix: Boolean, forced: Boolean, boosted: Boolean): Pair<Plan, String?> = when {
        forced || boosted -> Plan.FIX to null                                       // someone is looking: always
        !charging && batt in 0..10 -> Plan.BEAT to "battery low, GPS resting"
        !moved && hasFix -> Plan.BEAT to "not moving, GPS resting"
        else -> Plan.FIX to null
    }

    /** At 20 % or less (not charging) the wait between reports doubles, unless boosted. */
    fun interval(base: Int, batt: Int, charging: Boolean, boosted: Boolean): Int =
        if (!boosted && !charging && batt in 0..20) (base * 2).coerceAtMost(3600) else base
}

class LocatorService : Service() {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main)
    private var running = false
    private var wake: PowerManager.WakeLock? = null

    // Last position we actually SENT (for the move-threshold) and when.
    private var sentLat = Double.NaN
    private var sentLon = Double.NaN
    private var sentAt = 0L
    private var lastWarn = 0L
    private var lastViewerKey = ""
    private var lastViewerNotice = 0L
    // Significant motion (a one-shot sensor, re-armed after each fix): has the watch moved since? With
    // no such sensor it always counts as moved, as before.
    @Volatile private var moved = true
    private val motion = object : android.hardware.TriggerEventListener() {
        override fun onTrigger(event: android.hardware.TriggerEvent?) { moved = true }
    }

    private fun armMotion() {
        runCatching {
            val sm = getSystemService(android.hardware.SensorManager::class.java)
            val sensor = sm.getDefaultSensor(android.hardware.Sensor.TYPE_SIGNIFICANT_MOTION) ?: return
            moved = false
            sm.requestTriggerSensor(motion, sensor)
        }
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val nm = getSystemService(NotificationManager::class.java)
        nm.createNotificationChannel(NotificationChannel(CH, "Location sharing", NotificationManager.IMPORTANCE_MIN))
        val n = Notification.Builder(this, CH)
            .setSmallIcon(R.drawable.ic_stat_homelab)
            .setContentTitle("Sharing this watch's location")
            .setContentIntent(PendingIntent.getActivity(this, 2, Intent(this, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE))
            .setOngoing(true)
            .build()
        if (Build.VERSION.SDK_INT >= 34) startForeground(8, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_LOCATION)
        else startForeground(8, n)
        if (!running) {
            running = true
            // A partial wake lock keeps the CPU alive through Doze so the loop's delay()s fire and a
            // fix can complete with the screen off. Released in onDestroy (the ongoing FGS bounds it).
            runCatching {
                val pm = getSystemService(PowerManager::class.java)
                wake = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "homelab:locator").also {
                    it.setReferenceCounted(false)
                    it.acquire()
                }
            }
            scope.launch { loop() }
        }
        return START_STICKY
    }

    private suspend fun loop() {
        // First time up we don't know the server's directives yet; start from gentle defaults.
        var interval = 300
        var minMove = 20
        var forced = false   // a "locate now" (finder) or "send now" (wearer) is waiting to be answered
        while (Repo.prefs.sharing) {
            val id = Repo.prefs.locatorServerId.ifBlank { Repo.servers.value.firstOrNull()?.id }
            if (id == null) {
                Loc.status.value = "No server to share with"
                delay(15_000)
                continue
            }
            val prefs = Repo.prefs
            val (batt, charging) = battery()
            val silenced = Loc.silenced.value
            val body = JSONObject().put("name", Build.MODEL ?: "Watch").put("batt", batt).put("chg", charging)
            val summary = JSONObject().put("batt", batt).put("ts", System.currentTimeMillis())
            try {
                when {
                    silenced -> {
                        body.put("silenced", true)
                        Loc.status.value = "Paused · battery $batt%"
                        summary.put("beat", true).put("silenced", true)
                    }
                    else -> {
                        val boosted = Loc.boostUntil.value > System.currentTimeMillis()
                        val (plan, why) = BatterySaver.plan(batt, charging, moved, !sentLat.isNaN(), forced, boosted)
                        val fix = if (plan == BatterySaver.Plan.FIX) currentFix(highAccuracy = boosted || forced) else null
                        if (plan == BatterySaver.Plan.FIX && fix != null) armMotion()  // from here on: has it moved?
                        if (plan == BatterySaver.Plan.BEAT) {
                            Loc.status.value = "Still here · battery $batt% · $why"
                            summary.put("beat", true)
                        } else if (fix == null) {
                            Loc.status.value = "No GPS fix yet · battery $batt%"
                            summary.put("beat", true)
                        } else {
                            val moved = if (sentLat.isNaN()) Double.MAX_VALUE else meters(sentLat, sentLon, fix.first, fix.second)
                            val refreshDue = System.currentTimeMillis() - sentAt > 15 * 60_000
                            if (forced || boosted || moved >= minMove || refreshDue) {
                                body.put("lat", fix.first).put("lon", fix.second).put("acc", fix.third)
                                sentLat = fix.first; sentLon = fix.second; sentAt = System.currentTimeMillis()
                                Loc.status.value = "Shared · ±${fix.third.toInt()} m · battery $batt%"
                                summary.put("lat", fix.first).put("lon", fix.second)
                            } else {
                                // Hasn't moved enough to be worth the bytes — just a liveness beat.
                                Loc.status.value = "Still here · battery $batt%"
                                summary.put("beat", true)
                            }
                        }
                    }
                }
                val r = Repo.locatorReport(id, body)
                if (Repo.locatorViaWifi) Loc.status.value = Loc.status.value + " · via Wi-Fi"
                forced = false
                if (r != null) {
                    val boostedNow = r.optInt("boost", 0) > 0
                    interval = BatterySaver.interval(r.optInt("interval", interval).coerceIn(10, 3600), batt, charging, boostedNow)
                    if (r.optBoolean("locate", false)) forced = true  // asked while we were busy: go again
                    minMove = r.optInt("min_move", minMove)
                    val serverSilenced = r.optBoolean("silenced", silenced)
                    if (serverSilenced != Loc.silenced.value) Loc.silenced.value = serverSilenced
                    val boost = r.optInt("boost", 0)
                    Loc.boostUntil.value = if (boost > 0) System.currentTimeMillis() + boost * 1000L else 0L
                    if (r.optInt("check_seq", 0) > Repo.prefs.lastCheckSeq) syncChecks(id, r.optInt("check_seq", 0))
                    if (r.optBoolean("watched", false)) {
                        onWatched()
                        val names = r.optJSONArray("viewers")?.let { a -> (0 until a.length()).map { a.getString(it) } } ?: emptyList()
                        announceViewers(names)
                    }
                }
                Loc.lastSent.value = summary
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                Loc.status.value = "Can't reach server: ${e.message ?: "offline"}"
                if (forced) delay(15_000)  // still owed, but no GPS fix after GPS fix while the server is away
            }
            // The server's interval is already boost-aware (short while boosted, normal otherwise).
            if (!forced) forced = waitForNext(id, interval)
        }
        running = false
    }

    /**
     * Sit out [interval] seconds, but park on the server's long-poll so a finder's "locate now" (or a
     * boost / silence change) wakes us at once. Returns true when a fresh fix was asked for.
     */
    private suspend fun waitForNext(id: String, interval: Int): Boolean {
        val deadline = System.currentTimeMillis() + interval * 1000L
        while (true) {
            val left = deadline - System.currentTimeMillis()
            if (left <= 0) return false
            if (Loc.forceNow.tryReceive().isSuccess) return true
            val chunk = minOf(left / 1000, 90).toInt().coerceAtLeast(1)
            if (chunk < 5) { delay(left); return false }
            val started = System.currentTimeMillis()
            val d = try {
                kotlinx.coroutines.withTimeoutOrNull((chunk + 20) * 1000L) {
                    kotlinx.coroutines.coroutineScope {
                        val poll = async { Repo.locatorWait(id, chunk) }
                        kotlinx.coroutines.selects.select<JSONObject?> {
                            Loc.forceNow.onReceive { poll.cancel(); JSONObject().put("locate", true) }
                            poll.onAwait { it }
                        }
                    }
                }
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                null.also { delay(minOf(left, 30_000L)) }  // server unreachable: back off, keep the timer
            }
            if (d?.optBoolean("locate", false) == true) return true
            // Woken early by the server = something changed (boost started, silence toggled): report now.
            if (d != null && System.currentTimeMillis() - started < (chunk - 2) * 1000L) return false
        }
    }

    /** Someone has looked at the position since last time: fetch who and when, keep it in the history, notify once per new check. */
    private suspend fun syncChecks(id: String, seq: Int) {
        val last = Repo.prefs.lastCheckSeq
        val r = runCatching { Repo.locatorChecks(id, last) }.getOrNull() ?: return
        val rows = r.optJSONArray("checks") ?: return
        val fresh = (0 until rows.length()).map { rows.getJSONObject(it) }   // newest first
        if (fresh.isEmpty()) { Repo.prefs.lastCheckSeq = maxOf(last, r.optInt("seq", seq)); return }
        val hist = JSONArray()
        fresh.forEach { hist.put(it) }
        val old = Repo.prefs.checkHistory
        val known = last > 0 || old.length() > 0   // right after pairing the list is all old news: no notification
        for (i in 0 until old.length()) if (hist.length() < 100) hist.put(old.getJSONObject(i))
        Repo.prefs.checkHistory = hist
        Repo.prefs.lastCheckSeq = maxOf(last, r.optInt("seq", seq))
        Loc.checkCount.value = hist.length()
        if (known) runCatching { Alerts.checked(this, fresh) }
    }

    /** A real notification (not just a buzz) saying who is looking at the watch's position. Once per
     *  new set of viewers, and at most every 10 minutes for the same ones. */
    private fun announceViewers(names: List<String>) {
        if (names.isEmpty()) return
        val key = names.sorted().joinToString(",")
        val now = System.currentTimeMillis()
        if (key == lastViewerKey && now - lastViewerNotice < 10 * 60_000L) return
        lastViewerKey = key; lastViewerNotice = now
        runCatching { Alerts.viewed(this, names) }
    }

    private fun onWatched() {
        Loc.watched.value = System.currentTimeMillis()
        val now = System.currentTimeMillis()
        if (now - lastWarn < 30_000) return  // don't buzz more than every 30 s
        lastWarn = now
        runCatching {
            val v = getSystemService(Vibrator::class.java)
            if (Build.VERSION.SDK_INT >= 26) v?.vibrate(VibrationEffect.createOneShot(220, VibrationEffect.DEFAULT_AMPLITUDE))
            else @Suppress("DEPRECATION") v?.vibrate(220)
        }
    }

    /** A single low-cost fix. Balanced power normally; high accuracy only while boosted. Returns lat/lon/acc. */
    private suspend fun currentFix(highAccuracy: Boolean): Triple<Double, Double, Double>? {
        if (checkSelfPermission(Manifest.permission.ACCESS_FINE_LOCATION) != PackageManager.PERMISSION_GRANTED &&
            checkSelfPermission(Manifest.permission.ACCESS_COARSE_LOCATION) != PackageManager.PERMISSION_GRANTED
        ) {
            Loc.status.value = "Needs location permission"
            return null
        }
        val client = LocationServices.getFusedLocationProviderClient(this)
        val req = CurrentLocationRequest.Builder()
            .setPriority(if (highAccuracy) Priority.PRIORITY_HIGH_ACCURACY else Priority.PRIORITY_BALANCED_POWER_ACCURACY)
            .setMaxUpdateAgeMillis(if (highAccuracy) 0 else 90_000)  // a recent cached fix is fine when not boosted
            .setDurationMillis(25_000)
            .build()
        val cts = CancellationTokenSource()
        return withContext(Dispatchers.IO) {
            suspendCancellableCoroutine { cont ->
                cont.invokeOnCancellation { cts.cancel() }
                client.getCurrentLocation(req, cts.token)
                    .addOnSuccessListener { l -> cont.resume(l?.let { Triple(it.latitude, it.longitude, it.accuracy.toDouble()) }) }
                    .addOnFailureListener { cont.resume(null) }
            }
        }
    }

    private fun battery(): Pair<Int, Boolean> {
        val bm = getSystemService(BatteryManager::class.java)
        val pct = bm?.getIntProperty(BatteryManager.BATTERY_PROPERTY_CAPACITY)?.coerceIn(0, 100) ?: -1
        val status = registerReceiver(null, IntentFilter(Intent.ACTION_BATTERY_CHANGED))
        val plugged = (status?.getIntExtra(BatteryManager.EXTRA_PLUGGED, 0) ?: 0) != 0
        return pct to plugged
    }

    override fun onDestroy() {
        runCatching {
            val sm = getSystemService(android.hardware.SensorManager::class.java)
            sm.getDefaultSensor(android.hardware.Sensor.TYPE_SIGNIFICANT_MOTION)?.let { sm.cancelTriggerSensor(motion, it) }
        }
        scope.cancel()
        running = false
        runCatching { wake?.let { if (it.isHeld) it.release() } }
        wake = null
        super.onDestroy()
    }

    companion object {
        private const val CH = "locator"

        fun meters(lat1: Double, lon1: Double, lat2: Double, lon2: Double): Double {
            val r = 6_371_000.0
            val p1 = Math.toRadians(lat1); val p2 = Math.toRadians(lat2)
            val dp = Math.toRadians(lat2 - lat1); val dl = Math.toRadians(lon2 - lon1)
            val a = Math.sin(dp / 2) * Math.sin(dp / 2) + Math.cos(p1) * Math.cos(p2) * Math.sin(dl / 2) * Math.sin(dl / 2)
            return 2 * r * Math.asin(min(1.0, Math.sqrt(a)))
        }
    }
}
