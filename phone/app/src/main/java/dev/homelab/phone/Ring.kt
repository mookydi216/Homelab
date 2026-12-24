package dev.homelab.phone

import android.Manifest
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.hardware.camera2.CameraCharacteristics
import android.hardware.camera2.CameraManager
import android.media.AudioAttributes
import android.media.AudioManager
import android.media.RingtoneManager
import android.os.Build
import android.os.Handler
import android.os.Looper
import org.json.JSONObject
import kotlin.math.roundToInt

/**
 * Find my phone (F6): when the watch asks, the agent tells this phone on its next sync and it rings
 * with the alarm sound (over the alarm volume, so a phone on silent still rings) until Stop or a minute.
 * Feature 60: a ring may escalate (louder + faster vibration over ~30 s) and switch on the camera flash.
 */
object Ringer {
    private const val CHANNEL = "ring"
    private const val ID = 0x5249
    private const val ESCALATE_MS = 30_000L
    private const val STEPS = 15

    // The ramp/torch are cleaned up by stop(), the Stop action and the notification's delete intent.
    private val handler = Handler(Looper.getMainLooper())
    private var ramp: Runnable? = null
    private var torchId: String? = null
    private var baseVolume = -1
    private var loudVolume = -1
    private var fromText = ""
    private var extraText = ""
    private var timeoutMs = 60_000L
    private var tier = 0

    private fun channelName(t: Int) = if (t == 0) CHANNEL else "$CHANNEL$t"

    /**
     * Channels are immutable once created, so the three vibration speeds get three channels; the
     * escalating ring moves between them as it gets louder. All use the alarm sound / alarm volume.
     */
    private fun channels(ctx: Context) {
        val patterns = listOf(
            longArrayOf(0, 700, 500, 700),   // slow
            longArrayOf(0, 450, 300, 450),   // medium
            longArrayOf(0, 250, 150, 250),   // fast
        )
        val sound = RingtoneManager.getDefaultUri(RingtoneManager.TYPE_ALARM)
        val attrs = AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_ALARM)
            .setContentType(AudioAttributes.CONTENT_TYPE_SONIFICATION).build()
        val mgr = ctx.getSystemService(NotificationManager::class.java)
        patterns.forEachIndexed { index, pattern ->
            val ch = NotificationChannel(channelName(index), "Find my phone", NotificationManager.IMPORTANCE_HIGH).apply {
                description = "Rings when your watch looks for this phone"
                setSound(sound, attrs)
                enableVibration(true)
                vibrationPattern = pattern
                setBypassDnd(true)  // only if the user allows it for this channel
            }
            mgr.createNotificationChannel(ch)
        }
    }

    private fun notify(ctx: Context) {
        val stop = PendingIntent.getBroadcast(ctx, ID, Intent(ctx, RingStopReceiver::class.java),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        val text = buildString {
            append("${fromText.ifBlank { "Your watch" }} is looking for this phone")
            if (extraText.isNotBlank()) append(" · $extraText")
        }
        val n = Notification.Builder(ctx, channelName(tier)).setSmallIcon(R.drawable.ic_stat_homelab)
            .setContentTitle("Here I am!")
            .setContentText(text)
            .setCategory(Notification.CATEGORY_ALARM)
            .setContentIntent(stop).setDeleteIntent(stop).setAutoCancel(true)
            .addAction(Notification.Action.Builder(null, "Stop", stop).build())
            .setTimeoutAfter(timeoutMs)
            .build()
        n.flags = n.flags or Notification.FLAG_INSISTENT  // the sound repeats until Stop
        ctx.getSystemService(NotificationManager::class.java).notify(ID, n)
    }

    /** Backwards-compatible entry point (the old /v1/sync payload only had "from"). */
    fun ring(ctx: Context, from: String) = ring(ctx, from, JSONObject())

    /** Full payload: {"from", "t", "mode", "flash", "duration"} from take_ring(). */
    fun ring(ctx: Context, from: String, opts: JSONObject) {
        if (Build.VERSION.SDK_INT >= 33 &&
            ctx.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
        ) return
        stop(ctx)  // a new ring replaces (and fully cleans up) any previous one
        fromText = from
        tier = 0
        extraText = ""
        val duration = runCatching { opts.optInt("duration", 60) }.getOrDefault(60)
        timeoutMs = duration.coerceIn(10, 300) * 1000L
        if (opts.optBoolean("flash", false)) {
            extraText = if (startTorch(ctx)) "flash on" else "no flash on this phone"
        }
        channels(ctx)
        notify(ctx)
        if (opts.optString("mode", "normal") == "escalate") startRamp(ctx)
    }

    /** Small hook for Repo.syncOnce: hand it the whole "ring" object, context comes from Repo.app. */
    fun consume(r: JSONObject) {
        val ctx = runCatching { Repo.app }.getOrNull() ?: return
        ring(ctx, r.optString("from"), r)
    }

    /** Alarm volume climbs to max over ~30 s; vibration speeds up at two thresholds. */
    private fun startRamp(ctx: Context) {
        val am = ctx.getSystemService(AudioManager::class.java) ?: return
        baseVolume = runCatching { am.getStreamVolume(AudioManager.STREAM_ALARM) }.getOrDefault(0)
        loudVolume = runCatching { am.getStreamMaxVolume(AudioManager.STREAM_ALARM) }.getOrDefault(baseVolume)
        var step = 0
        val r = object : Runnable {
            override fun run() {
                val f = (step.toFloat() / STEPS).coerceIn(0f, 1f)
                runCatching {
                    val target = baseVolume + ((loudVolume - baseVolume) * f).roundToInt()
                    am.setStreamVolume(AudioManager.STREAM_ALARM, target.coerceIn(baseVolume, loudVolume), 0)
                    val next = when {
                        f < 0.34f -> 0
                        f < 0.67f -> 1
                        else -> 2
                    }
                    if (next != tier) { tier = next; notify(ctx) }  // switch to the faster vibration channel
                }
                step++
                if (step <= STEPS) handler.postDelayed(this, ESCALATE_MS / STEPS.toLong())
            }
        }
        ramp = r
        handler.post(r)
    }

    private fun cancelRamp(ctx: Context) {
        ramp?.let { handler.removeCallbacks(it) }
        ramp = null
        if (baseVolume >= 0) runCatching {
            ctx.getSystemService(AudioManager::class.java)
                ?.setStreamVolume(AudioManager.STREAM_ALARM, baseVolume, 0)
        }
        baseVolume = -1
        loudVolume = -1
        tier = 0
    }

    /** true when a torch was actually switched on; a phone with no flash simply reports that. */
    private fun startTorch(ctx: Context): Boolean {
        if (Build.VERSION.SDK_INT < 23) return false
        return try {
            val cm = ctx.getSystemService(Context.CAMERA_SERVICE) as? CameraManager ?: return false
            val id = cm.cameraIdList.firstOrNull { cam ->
                runCatching { cm.getCameraCharacteristics(cam).get(CameraCharacteristics.FLASH_INFO_AVAILABLE) == true }
                    .getOrDefault(false)
            } ?: return false
            cm.setTorchMode(id, true)
            torchId = id
            true
        } catch (e: Exception) {
            false  // camera in use, permission missing, no flash - never fail the ring itself
        }
    }

    private fun stopTorch(ctx: Context) {
        val id = torchId ?: return
        torchId = null
        if (Build.VERSION.SDK_INT < 23) return
        runCatching {
            (ctx.getSystemService(Context.CAMERA_SERVICE) as? CameraManager)?.setTorchMode(id, false)
        }
    }

    fun stop(ctx: Context) {
        ctx.getSystemService(NotificationManager::class.java).cancel(ID)
        cancelRamp(ctx)
        stopTorch(ctx)
        extraText = ""
        fromText = ""
    }
}

class RingStopReceiver : BroadcastReceiver() {
    override fun onReceive(ctx: Context, intent: Intent) = Ringer.stop(ctx)
}
