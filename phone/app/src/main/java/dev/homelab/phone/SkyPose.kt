package dev.homelab.phone

import android.content.Context
import android.hardware.Sensor
import android.hardware.SensorEvent
import android.hardware.SensorEventListener
import android.hardware.SensorManager
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.State
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import kotlin.math.asin

/**
 * Where the back of the phone is pointing, in the same North/East/Up frame as the star solver.
 * [rotation] is SensorManager's row-major device -> world matrix (world x = East, y = North, z = Up).
 */
data class SkyAttitude(val altDeg: Double = 0.0, val azDeg: Double = 0.0, val rotation: DoubleArray = IDENTITY,
                       val valid: Boolean = false, val accuracy: Int = SensorManager.SENSOR_STATUS_UNRELIABLE) {
    companion object { val IDENTITY = doubleArrayOf(1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0) }

    /** The compass needs a figure-8 wave before it can be trusted (Android reports LOW / UNRELIABLE). */
    val compassOk: Boolean get() = accuracy >= SensorManager.SENSOR_STATUS_ACCURACY_MEDIUM
}

object SkyPoseMath {
    /**
     * Direction the BACK camera looks: device -Z (Android's +Z comes out of the screen toward the user).
     * 2026-11-29: the first version used +Z, so "aim the back of the phone at a star" recorded the opposite
     * point of the sky; the star fix and camera matcher now use -Z throughout.
     */
    fun backCamera(rot: DoubleArray): AstroMath.AltAz {
        val east = -rot[2]; val north = -rot[5]; val up = -rot[8]
        return AstroMath.AltAz(AstroMath.deg(asin(up.coerceIn(-1.0, 1.0))),
                               AstroMath.norm360(AstroMath.deg(kotlin.math.atan2(east, north))))
    }

    /** Low-pass filter for a rotation matrix (small steps, so element-wise blending stays close to orthonormal). */
    fun blend(prev: DoubleArray?, next: DoubleArray, keep: Double): DoubleArray =
        if (prev == null) next else DoubleArray(9) { prev[it] * keep + next[it] * (1.0 - keep) }
}

/**
 * Registers the rotation-vector sensor (gyro-fused, smooth) for the life of the Astro screen, falling back to
 * accelerometer + compass on phones without it. No GPS, no network.
 */
@Composable
fun rememberSkyPose(ctx: Context, fast: Boolean = false): State<SkyAttitude> {
    val state = remember { mutableStateOf(SkyAttitude()) }
    DisposableEffect(ctx, fast) {
        val mgr = ctx.getSystemService(SensorManager::class.java)
        val rv = mgr?.getDefaultSensor(Sensor.TYPE_ROTATION_VECTOR)
        val accel = mgr?.getDefaultSensor(Sensor.TYPE_ACCELEROMETER)
        val mag = mgr?.getDefaultSensor(Sensor.TYPE_MAGNETIC_FIELD)
        val listener = object : SensorEventListener {
            private var a: FloatArray? = null
            private var m: FloatArray? = null
            private val r = FloatArray(9)
            private val i = FloatArray(9)
            private var smooth: DoubleArray? = null
            private var accuracy = SensorManager.SENSOR_STATUS_UNRELIABLE
            override fun onSensorChanged(e: SensorEvent) {
                when (e.sensor.type) {
                    Sensor.TYPE_ROTATION_VECTOR -> SensorManager.getRotationMatrixFromVector(r, e.values)
                    Sensor.TYPE_ACCELEROMETER, Sensor.TYPE_MAGNETIC_FIELD -> {
                        if (rv != null) return
                        if (e.sensor.type == Sensor.TYPE_ACCELEROMETER) a = e.values.copyOf() else m = e.values.copyOf()
                        val av = a ?: return; val mv = m ?: return
                        if (!SensorManager.getRotationMatrix(r, i, av, mv)) return
                    }
                    else -> return
                }
                val rot = SkyPoseMath.blend(smooth, DoubleArray(9) { r[it].toDouble() }, if (rv != null) 0.55 else 0.8)
                smooth = rot
                val dir = SkyPoseMath.backCamera(rot)
                state.value = SkyAttitude(dir.altDeg, dir.azDeg, rot, true, accuracy)
            }
            override fun onAccuracyChanged(s: Sensor?, acc: Int) {
                if (s?.type == Sensor.TYPE_MAGNETIC_FIELD || s?.type == Sensor.TYPE_ROTATION_VECTOR) accuracy = acc
            }
        }
        val rate = if (fast) SensorManager.SENSOR_DELAY_GAME else SensorManager.SENSOR_DELAY_UI
        if (mgr != null) {
            if (rv != null) {
                mgr.registerListener(listener, rv, rate)
                mag?.let { mgr.registerListener(listener, it, SensorManager.SENSOR_DELAY_NORMAL) }   // accuracy reports only
            } else if (accel != null && mag != null) {
                mgr.registerListener(listener, accel, rate)
                mgr.registerListener(listener, mag, rate)
            }
        }
        onDispose { mgr?.unregisterListener(listener) }
    }
    return state
}
