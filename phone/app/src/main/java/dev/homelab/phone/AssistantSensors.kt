package dev.homelab.phone

import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import android.hardware.Sensor
import android.hardware.SensorEvent
import android.hardware.SensorEventListener
import android.hardware.SensorManager
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.withTimeoutOrNull
import org.json.JSONObject
import kotlin.coroutines.resume

/**
 * 2026-12-02 (owner: "add GPS and other sensors for the assistant to know position and etc."): one small sample every
 * ~15 minutes (the Find-my-phone worker also carries it) to `POST /v1/assistant/sensors`: position + speed, battery,
 * network kind, steps today, ambient light, air pressure. Its own switch (Assistant > Location & sensors), separate from
 * Find my phone. The server turns it into named places (home / school / work), trips and "where am I".
 */
object AssistantSensors {
    private fun sp(ctx: Context) = ctx.getSharedPreferences("asst_sensors", Context.MODE_PRIVATE)
    fun enabled(ctx: Context) = sp(ctx).getBoolean("on", false)

    fun setEnabled(ctx: Context, on: Boolean) {
        sp(ctx).edit().putBoolean("on", on).apply()
        LocationWorker.schedule(ctx)
    }

    fun stepsAllowed(ctx: Context) = android.os.Build.VERSION.SDK_INT < 29 ||
        ctx.checkSelfPermission(Manifest.permission.ACTIVITY_RECOGNITION) == PackageManager.PERMISSION_GRANTED

    /** Which network the phone is on: wifi / cell / ethernet / none. */
    internal fun netKind(ctx: Context): String {
        val cm = ctx.getSystemService(ConnectivityManager::class.java) ?: return "none"
        val caps = cm.getNetworkCapabilities(cm.activeNetwork) ?: return "none"
        return when {
            caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) -> "wifi"
            caps.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET) -> "ethernet"
            caps.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR) -> "cell"
            else -> "none"
        }
    }

    /** First reading of a sensor, or null if the phone has none / it stays silent for [ms]. */
    private suspend fun once(ctx: Context, type: Int, ms: Long = 1500): FloatArray? {
        val sm = ctx.getSystemService(SensorManager::class.java) ?: return null
        val sensor = sm.getDefaultSensor(type) ?: return null
        return withTimeoutOrNull(ms) {
            suspendCancellableCoroutine<FloatArray?> { k ->
                val l = object : SensorEventListener {
                    override fun onSensorChanged(e: SensorEvent) { sm.unregisterListener(this); if (k.isActive) k.resume(e.values.clone()) }
                    override fun onAccuracyChanged(s: Sensor?, a: Int) {}
                }
                k.invokeOnCancellation { sm.unregisterListener(l) }
                if (!sm.registerListener(l, sensor, SensorManager.SENSOR_DELAY_NORMAL)) k.resume(null)
            }
        }
    }

    /** Steps since local midnight: the step counter counts since boot, so the first reading of a day is the baseline. */
    internal fun stepsToday(ctx: Context, counter: Float, day: String): Int {
        val p = sp(ctx)
        var base = p.getFloat("steps_base", -1f)
        if (p.getString("steps_day", "") != day || base < 0f || counter < base) {
            base = counter
            p.edit().putString("steps_day", day).putFloat("steps_base", base).apply()
        }
        return (counter - base).toInt().coerceAtLeast(0)
    }

    /** The sample as the server wants it (pure given its inputs; tested in AssistantSensorsTest). */
    internal fun body(lat: Double?, lon: Double?, acc: Float?, speed: Float?, alt: Double?, bearing: Float?,
                      batt: Pair<Int, Boolean>?, net: String, steps: Int?, light: Float?, pressure: Float?): JSONObject {
        val b = JSONObject().put("net", net)
        if (lat != null && lon != null) {
            b.put("lat", lat).put("lon", lon)
            acc?.let { b.put("acc", it.toDouble()) }
            speed?.let { b.put("speed", it.toDouble()) }
            alt?.let { b.put("alt", it) }
            bearing?.let { b.put("bearing", it.toDouble()) }
        }
        batt?.let { b.put("batt", it.first).put("chg", it.second) }
        steps?.let { b.put("steps", it) }
        light?.let { b.put("light", it.toDouble()) }
        pressure?.let { b.put("pressure", it.toDouble()) }
        return b
    }

    suspend fun report(ctx: Context, s: Server): JSONObject? {
        if (!enabled(ctx)) return null
        val loc = PhoneLocation.fix(ctx)
        val steps = if (stepsAllowed(ctx)) once(ctx, Sensor.TYPE_STEP_COUNTER)?.firstOrNull()
            ?.let { stepsToday(ctx, it, java.text.SimpleDateFormat("yyyy-MM-dd", java.util.Locale.US).format(java.util.Date())) } else null
        val light = once(ctx, Sensor.TYPE_LIGHT, 800)?.firstOrNull()
        val pressure = once(ctx, Sensor.TYPE_PRESSURE, 800)?.firstOrNull()
        val b = body(loc?.latitude, loc?.longitude, loc?.accuracy?.takeIf { loc.hasAccuracy() }, loc?.speed?.takeIf { loc.hasSpeed() },
            loc?.altitude?.takeIf { loc.hasAltitude() }, loc?.bearing?.takeIf { loc.hasBearing() },
            PhoneLocation.battery(ctx), netKind(ctx), steps, light, pressure)
        return Repo.api.call(s, "POST", "/v1/assistant/sensors", b)
    }
}
