package dev.homelab.phone

import android.accessibilityservice.AccessibilityService
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.graphics.Bitmap
import android.os.BatteryManager
import android.os.Build
import android.os.PowerManager
import android.provider.Settings
import android.view.Display
import android.view.accessibility.AccessibilityEvent
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import org.json.JSONObject
import java.io.File
import java.net.URLEncoder
import kotlin.coroutines.resume

/*
 * 2026-12-01 (owner: "screen recall for the phone too" - accessibility approach). The phone's own screenshots join
 * the server's Screen recall timeline as a third screen ("Phone"), with the app that was open.
 * - Only while the screen is on and unlocked, at most every 10 s, and only when the picture changed (or every 5 min
 *   while it keeps changing a little). Apps on the skip list are never captured; Android makes protected screens
 *   (banking, passwords, FLAG_SECURE) black by itself.
 * - Pictures wait in the app's private folder and go to the server only over home Wi-Fi or Tailscale (never the
 *   public tunnel). Pause, "only while charging", and the skip list live in Screen recall on the phone.
 * - Android 11+ (AccessibilityService.takeScreenshot). The owner switches it on once in Settings > Accessibility.
 */

internal object PhoneRecall {
    private const val PREFS = "phone_recall"
    const val INTERVAL_MS = 10_000L
    const val FORCE_MS = 5 * 60_000L
    const val CHANGE = 6.0
    const val SMALL_CHANGE = 1.0

    private fun p(ctx: Context) = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
    fun enabled(ctx: Context) = p(ctx).getBoolean("enabled", true)
    fun setEnabled(ctx: Context, on: Boolean) = p(ctx).edit().putBoolean("enabled", on).apply()
    fun chargingOnly(ctx: Context) = p(ctx).getBoolean("charging_only", false)
    fun setChargingOnly(ctx: Context, on: Boolean) = p(ctx).edit().putBoolean("charging_only", on).apply()
    fun pausedUntil(ctx: Context) = p(ctx).getLong("paused_until", 0L)
    fun pause(ctx: Context, minutes: Int) =
        p(ctx).edit().putLong("paused_until", if (minutes <= 0) 0L else System.currentTimeMillis() + minutes * 60_000L).apply()
    fun skip(ctx: Context): Set<String> = p(ctx).getStringSet("skip", emptySet()) ?: emptySet()
    fun setSkip(ctx: Context, pkgs: Set<String>) = p(ctx).edit().putStringSet("skip", pkgs.toSet()).apply()

    fun queueDir(ctx: Context) = File(ctx.filesDir, "recall-queue").apply { mkdirs() }
    fun pending(ctx: Context) = queueDir(ctx).listFiles { f -> f.name.endsWith(".webp") }?.size ?: 0

    /** Is our accessibility service switched on in Settings? */
    fun serviceOn(ctx: Context): Boolean {
        val want = ComponentName(ctx, RecallAccessibilityService::class.java).flattenToString()
        val list = Settings.Secure.getString(ctx.contentResolver, Settings.Secure.ENABLED_ACCESSIBILITY_SERVICES).orEmpty()
        return list.split(':').any { it.equals(want, ignoreCase = true) }
    }

    fun openSettings(ctx: Context) = ctx.startActivity(Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))

    /** Should a picture be taken right now? Pure, so the rules are testable. */
    fun shouldCapture(enabled: Boolean, interactive: Boolean, locked: Boolean, pausedUntil: Long, now: Long,
                      chargingOnly: Boolean, charging: Boolean, pkg: String?, skip: Set<String>, ownPkg: String): Boolean =
        enabled && interactive && !locked && now >= pausedUntil && (!chargingOnly || charging) &&
            !pkg.isNullOrBlank() && pkg !in skip && pkg != "com.android.systemui"

    /** Keep this picture? A visible change, or a little change after 5 minutes - but only while someone is using the
     *  phone. 2026-12-07 (owner: "don't generate new images of just the home screen when there is no user activity"):
     *  with no touch / scroll / typing / app switch for [IDLE_MS], nothing is saved (a clock or live wallpaper ticking
     *  on the home screen is not activity). */
    fun keep(diff: Double, sinceLastSavedMs: Long, sinceActivityMs: Long = 0L): Boolean =
        sinceActivityMs < IDLE_MS && (diff >= CHANGE || (diff >= SMALL_CHANGE && sinceLastSavedMs >= FORCE_MS))

    const val IDLE_MS = 45_000L

    fun thumb(b: Bitmap): IntArray {
        val small = Bitmap.createScaledBitmap(b, 64, 36, true)
        val px = IntArray(64 * 36)
        small.getPixels(px, 0, 64, 0, 0, 64, 36)
        return IntArray(px.size) { i -> val c = px[i]; ((c shr 16 and 255) * 3 + (c shr 8 and 255) * 6 + (c and 255)) / 10 }
    }

    fun diff(a: IntArray?, b: IntArray): Double {
        if (a == null || a.size != b.size) return 255.0
        var s = 0L
        for (i in a.indices) s += kotlin.math.abs(a[i] - b[i])
        return s.toDouble() / b.size
    }

    /** Only the home Wi-Fi or Tailscale, never the tunnel. */
    fun privateRoute(route: String?): Boolean = route == "Wi-Fi" || route == "Tailscale"

    /** Why the last send stopped ("" = it did not). */
    @Volatile var lastError = ""

    private val sending = Mutex()   // "send now" on the page can meet the automatic one: both would send the same pictures

    /** The server answered, but not about this picture (signed out, busy, disk full): it stays in the queue. */
    internal fun tryLater(e: Api.HttpError) = e is Api.NoServer || e.code in setOf(401, 403, 429, 502, 503, 504, 507)

    /** Send what waits in the queue (oldest first). Returns how many went. */
    suspend fun upload(ctx: Context, max: Int = 30): Int = sending.withLock { sendQueue(ctx, max) }

    private suspend fun sendQueue(ctx: Context, max: Int): Int {
        if (!Repo.ready()) Repo.init(ctx.applicationContext)
        val s = Focus.resolve(Repo.servers.value, Repo.links.value) ?: return 0
        // 2026-12-07 (owner: "it says not on home Wi-Fi when the phone is on home Wi-Fi"): the remembered route was the
        // last one used (often the tunnel, from a call made while away). Ask the home address directly first.
        if (!privateRoute(Repo.api.routes.value[s.id])) {
            if (runCatching { Repo.api.probeLan(s) }.getOrDefault(false)) Repo.api.preferLan(s)
            else if (!runCatching { Net.localOk(ctx, s.id) }.getOrDefault(false)) { lastError = "the server is not reachable on this Wi-Fi"; return 0 }
        }
        var sent = 0
        val files = queueDir(ctx).listFiles { f -> f.name.endsWith(".webp") }?.sortedBy { it.name } ?: return 0
        for (f in files.take(max)) {
            val info = File(f.path.removeSuffix(".webp") + ".json")
            val meta = runCatching { JSONObject(info.readText()) }.getOrDefault(JSONObject())
            val ts = f.name.removeSuffix(".webp").toLongOrNull() ?: continue
            val path = "/v1/recall/upload?ts=${ts / 1000.0}&app=" + URLEncoder.encode(meta.optString("app"), "UTF-8")
            val r = attempt { Repo.api.callRaw(s, "POST", path, f.readBytes()) }
            // 2026-12-08: one picture the server refuses (too big, broken) used to block the whole queue - and the
            // page then said "not on home Wi-Fi". Refused ones are dropped; only a connection problem stops the run.
            val e = r.exceptionOrNull()
            if (e is Api.HttpError && !tryLater(e)) { lastError = friendlyError(e); f.delete(); info.delete(); continue }
            if (e != null) { lastError = friendlyError(e); break }
            lastError = ""
            f.delete(); info.delete()
            sent++
        }
        return sent
    }

    /** Pictures that wait longer than a week are dropped (the phone was away from home all that time). */
    fun trimQueue(ctx: Context, keepMs: Long = 7 * 86_400_000L) {
        val cut = System.currentTimeMillis() - keepMs
        queueDir(ctx).listFiles()?.forEach { f -> if ((f.name.substringBefore('.').toLongOrNull() ?: 0L) < cut) f.delete() }
    }
}

class RecallAccessibilityService : AccessibilityService() {
    private var scope: CoroutineScope? = null
    @Volatile private var pkg: String? = null
    @Volatile private var label: String = ""
    private var lastThumb: IntArray? = null
    private var lastSaved = 0L
    private var lastUpload = 0L

    override fun onServiceConnected() {
        super.onServiceConnected()
        scope?.cancel()
        scope = CoroutineScope(SupervisorJob() + Dispatchers.Default).also { sc -> sc.launch { loop() } }
    }

    @Volatile private var lastActivity = System.currentTimeMillis()

    override fun onAccessibilityEvent(event: AccessibilityEvent?) {
        if (event == null) return
        lastActivity = System.currentTimeMillis()   // a tap, scroll, typing or app switch = someone is using the phone
        if (event.eventType != AccessibilityEvent.TYPE_WINDOW_STATE_CHANGED) return
        val p = event.packageName?.toString() ?: return
        if (p == pkg) return
        pkg = p
        label = runCatching { packageManager.getApplicationLabel(packageManager.getApplicationInfo(p, 0)).toString() }.getOrDefault(p)
    }

    override fun onInterrupt() {}

    override fun onDestroy() { scope?.cancel(); scope = null; super.onDestroy() }

    private fun charging(): Boolean = (getSystemService(BATTERY_SERVICE) as BatteryManager).isCharging

    private suspend fun loop() {
        while (scope?.isActive == true) {
            runCatching { tick() }
            delay(PhoneRecall.INTERVAL_MS)
        }
    }

    private suspend fun tick() {
        val now = System.currentTimeMillis()
        if (now - lastUpload > 120_000L) {
            lastUpload = now
            PhoneRecall.trimQueue(this)
            if (PhoneRecall.pending(this) > 0) runCatching { PhoneRecall.upload(this) }
        }
        if (Build.VERSION.SDK_INT < 30) return
        val power = getSystemService(POWER_SERVICE) as PowerManager
        val keyguard = getSystemService(KEYGUARD_SERVICE) as android.app.KeyguardManager
        if (!PhoneRecall.shouldCapture(PhoneRecall.enabled(this), power.isInteractive, keyguard.isKeyguardLocked,
                PhoneRecall.pausedUntil(this), now, PhoneRecall.chargingOnly(this), charging(), pkg,
                PhoneRecall.skip(this), packageName)) return
        if (now - lastActivity >= PhoneRecall.IDLE_MS) return
        val shot = screenshot() ?: return
        val scaled = if (shot.width > 1080) Bitmap.createScaledBitmap(shot, 1080, shot.height * 1080 / shot.width, true) else shot
        val t = PhoneRecall.thumb(scaled)
        if (!PhoneRecall.keep(PhoneRecall.diff(lastThumb, t), now - lastSaved, now - lastActivity)) return
        lastThumb = t
        lastSaved = now
        val dir = PhoneRecall.queueDir(this)
        // the picture gets its real name last: a send running right now takes every .webp it sees
        File(dir, "$now.json").writeText(JSONObject().put("app", label).put("pkg", pkg).toString())
        val tmp = File(dir, "$now.tmp")
        tmp.outputStream().use { scaled.compress(Bitmap.CompressFormat.WEBP_LOSSY, 60, it) }
        tmp.renameTo(File(dir, "$now.webp"))
    }

    @androidx.annotation.RequiresApi(30)
    private suspend fun screenshot(): Bitmap? = suspendCancellableCoroutine { cont ->
        takeScreenshot(Display.DEFAULT_DISPLAY, mainExecutor, object : TakeScreenshotCallback {
            override fun onSuccess(result: ScreenshotResult) {
                val hb = result.hardwareBuffer
                val bmp = runCatching {
                    Bitmap.wrapHardwareBuffer(hb, result.colorSpace)?.copy(Bitmap.Config.ARGB_8888, false)
                }.getOrNull()
                hb.close()
                if (cont.isActive) cont.resume(bmp)
            }
            override fun onFailure(errorCode: Int) { if (cont.isActive) cont.resume(null) }
        })
    }
}
