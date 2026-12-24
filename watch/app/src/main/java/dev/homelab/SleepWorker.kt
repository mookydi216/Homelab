package dev.homelab

import android.content.Context
import android.hardware.Sensor
import android.hardware.SensorEvent
import android.hardware.SensorEventListener
import android.hardware.SensorManager
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import kotlinx.coroutines.delay
import org.json.JSONArray
import org.json.JSONObject
import java.util.Calendar
import java.util.concurrent.TimeUnit
import kotlin.math.sqrt

/**
 * H10 sleep from the watch (opt-in: Settings > Sleep tracking). Every 15 minutes between 21:00 and 11:00 it listens to the
 * accelerometer for 15 s and keeps one sample {t, motion 0-1}. After 06:00, with at least 8 samples waiting, the night is sent
 * to POST /v1/sleep/samples and cleared. No heart-rate permission is used; nothing leaves the watch except to the owner's server.
 */
class SleepWorker(ctx: Context, params: WorkerParameters) : CoroutineWorker(ctx, params) {
    override suspend fun doWork(): Result {
        if (!Repo.prefs.sleepTrack) return Result.success()
        val now = Calendar.getInstance()
        val hour = now.get(Calendar.HOUR_OF_DAY)
        val night = hour >= 21 || hour < 11
        if (night) {
            val m = motionNow(applicationContext)
            if (m != null) addSample(now.timeInMillis / 1000, m)
        }
        if (hour in 6..10) upload()
        return Result.success()
    }

    private suspend fun motionNow(ctx: Context): Double? {
        val sm = ctx.getSystemService(SensorManager::class.java) ?: return null
        val acc = sm.getDefaultSensor(Sensor.TYPE_ACCELEROMETER) ?: return null
        val mags = ArrayList<Double>()
        val l = object : SensorEventListener {
            override fun onSensorChanged(e: SensorEvent) { mags += sqrt((e.values[0] * e.values[0] + e.values[1] * e.values[1] + e.values[2] * e.values[2]).toDouble()) }
            override fun onAccuracyChanged(s: Sensor?, a: Int) {}
        }
        sm.registerListener(l, acc, SensorManager.SENSOR_DELAY_NORMAL)
        try {
            delay(15_000)
        } finally {
            sm.unregisterListener(l)   // also when the system stops the worker halfway
        }
        if (mags.size < 10) return null
        val mean = mags.average()
        val variance = mags.sumOf { (it - mean) * (it - mean) } / mags.size
        return (variance / 0.5).coerceIn(0.0, 1.0)      // ~0 on a still wrist, 1 when moving a lot
    }

    private fun addSample(tSec: Long, motion: Double) {
        val arr = runCatching { JSONArray(Repo.prefs.sleepSamples) }.getOrDefault(JSONArray())
        arr.put(JSONObject().put("t", tSec).put("motion", "%.3f".format(java.util.Locale.US, motion).toDouble()))
        val keep = JSONArray()
        for (i in maxOf(0, arr.length() - 200) until arr.length()) keep.put(arr.get(i))
        Repo.prefs.sleepSamples = keep.toString()
    }

    private suspend fun upload() {
        val arr = runCatching { JSONArray(Repo.prefs.sleepSamples) }.getOrDefault(JSONArray())
        if (arr.length() < 8) return
        val ok = Repo.servers.value.any { s -> runCatching { Repo.sleepSamples(s.id, arr) }.isSuccess }
        if (ok) Repo.prefs.sleepSamples = "[]"
    }

    companion object {
        fun schedule(ctx: Context) {
            val wm = WorkManager.getInstance(ctx)
            if (!Repo.prefs.sleepTrack) { wm.cancelUniqueWork("sleep"); return }
            wm.enqueueUniquePeriodicWork("sleep", ExistingPeriodicWorkPolicy.UPDATE,
                PeriodicWorkRequestBuilder<SleepWorker>(15, TimeUnit.MINUTES).setConstraints(Constraints.Builder().build()).build())
        }
    }
}
