package dev.homelab.phone

import android.Manifest
import android.annotation.SuppressLint
import android.app.Activity
import android.content.Context
import android.content.pm.ActivityInfo
import android.content.pm.PackageManager
import android.graphics.Matrix
import android.graphics.SurfaceTexture
import android.hardware.camera2.CameraCaptureSession
import android.hardware.camera2.CameraCharacteristics
import android.hardware.camera2.CameraDevice
import android.hardware.camera2.CameraManager
import android.hardware.camera2.CaptureRequest
import android.os.Handler
import android.os.HandlerThread
import android.util.Size
import android.view.Surface
import android.view.TextureView
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Slider
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.PathEffect
import androidx.compose.ui.graphics.drawscope.DrawScope
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.nativeCanvas
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.onSizeChanged
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.viewinterop.AndroidView
import kotlinx.coroutines.delay
import kotlin.math.abs
import kotlin.math.atan
import kotlin.math.atan2
import kotlin.math.cos
import kotlin.math.hypot
import kotlin.math.max
import kotlin.math.sin
import kotlin.math.sqrt
import kotlin.math.tan

private val P get() = ThemeState.palette

/**
 * Pure projection maths for the AR sky (unit-testable on the JVM).
 *
 * World frame: x = East, y = North, z = Up. SensorManager's matrix R maps device -> world, so a world vector
 * w is seen in device axes as R^T w. In portrait the screen x axis is device +X, screen y (down) is device -Y,
 * and the back camera looks along device -Z.
 */
object ArMath {
    fun world(altDeg: Double, azDeg: Double): DoubleArray {
        val alt = Math.toRadians(altDeg); val az = Math.toRadians(azDeg)
        return doubleArrayOf(cos(alt) * sin(az), cos(alt) * cos(az), sin(alt))
    }

    fun toDevice(r: DoubleArray, w: DoubleArray) = doubleArrayOf(
        r[0] * w[0] + r[3] * w[1] + r[6] * w[2],
        r[1] * w[0] + r[4] * w[1] + r[7] * w[2],
        r[2] * w[0] + r[5] * w[1] + r[8] * w[2])

    fun toWorld(r: DoubleArray, d: DoubleArray) = doubleArrayOf(
        r[0] * d[0] + r[1] * d[1] + r[2] * d[2],
        r[3] * d[0] + r[4] * d[1] + r[5] * d[2],
        r[6] * d[0] + r[7] * d[1] + r[8] * d[2])

    /** Screen point for a world direction, or null when it is behind the camera. [f] = focal length in pixels. */
    fun project(r: DoubleArray, w: DoubleArray, cx: Float, cy: Float, f: Float): Offset? {
        val d = toDevice(r, w)
        val depth = -d[2]
        if (depth < 0.05) return null
        return Offset(cx + f * (d[0] / depth).toFloat(), cy - f * (d[1] / depth).toFloat())
    }

    /** The sky direction under a screen point (for tap-to-align and tap-to-identify). */
    fun unproject(r: DoubleArray, p: Offset, cx: Float, cy: Float, f: Float): AstroMath.AltAz {
        val d = doubleArrayOf(((p.x - cx) / f).toDouble(), (-(p.y - cy) / f).toDouble(), -1.0)
        val n = sqrt(d[0] * d[0] + d[1] * d[1] + d[2] * d[2])
        val w = toWorld(r, doubleArrayOf(d[0] / n, d[1] / n, d[2] / n))
        return AstroMath.AltAz(Math.toDegrees(kotlin.math.asin(w[2].coerceIn(-1.0, 1.0))),
                               AstroMath.norm360(Math.toDegrees(atan2(w[0], w[1]))))
    }

    /** Direction on screen toward an off-screen object (unit vector in screen axes, y down). */
    fun offscreenArrow(r: DoubleArray, w: DoubleArray): Offset {
        val d = toDevice(r, w)
        var x = d[0]; var y = -d[1]
        if (-d[2] < 0) { if (abs(x) + abs(y) < 1e-6) { y = 1.0 } }
        val n = hypot(x, y).coerceAtLeast(1e-9)
        return Offset((x / n).toFloat(), (y / n).toFloat())
    }
}

/** Back-camera live preview into a TextureView, plus the lens' real field of view for the overlay. */
class ArCamera(private val ctx: Context) {
    private var thread: HandlerThread? = null
    private var handler: Handler? = null
    private var device: CameraDevice? = null
    private var session: CameraCaptureSession? = null
    /** Marks the open request that is still wanted; null after stop() or an error. */
    private var wanted: Any? = null
    var previewSize: Size? = null; private set
    /** Field of view (degrees) along the sensor's long and short sides. */
    var fovLong = 65.0; private set
    var fovShort = 50.0; private set

    /** False when there is no usable back camera. Camera2 also throws when another app holds the camera. */
    fun start(view: TextureView, boost: Boolean, onReady: () -> Unit): Boolean =
        runCatching { open(view, boost, onReady) }.getOrElse { wanted = null; stop(); false }

    @SuppressLint("MissingPermission")
    private fun open(view: TextureView, boost: Boolean, onReady: () -> Unit): Boolean {
        val cm = ctx.getSystemService(CameraManager::class.java) ?: return false
        val id = cm.cameraIdList.firstOrNull {
            runCatching { cm.getCameraCharacteristics(it)[CameraCharacteristics.LENS_FACING] == CameraCharacteristics.LENS_FACING_BACK }.getOrDefault(false)
        } ?: return false
        val ch = cm.getCameraCharacteristics(id)
        val focal = ch[CameraCharacteristics.LENS_INFO_AVAILABLE_FOCAL_LENGTHS]?.firstOrNull()?.toDouble()
        val phys = ch[CameraCharacteristics.SENSOR_INFO_PHYSICAL_SIZE]
        if (focal != null && focal > 0 && phys != null) {
            fovLong = Math.toDegrees(2 * atan(max(phys.width, phys.height) / (2 * focal)))
            fovShort = Math.toDegrees(2 * atan(minOf(phys.width, phys.height) / (2 * focal)))
        }
        val map = ch[CameraCharacteristics.SCALER_STREAM_CONFIGURATION_MAP] ?: return false
        // 4:3 like the sensor, so the field of view above applies to the whole preview.
        val sizes = map.getOutputSizes(SurfaceTexture::class.java).filter { abs(it.width * 3 - it.height * 4) < 8 }
        val size = sizes.filter { it.width <= 1920 }.maxByOrNull { it.width * it.height } ?: sizes.minByOrNull { it.width } ?: return false
        previewSize = size
        val tex = view.surfaceTexture ?: return false
        val own = HandlerThread("astro-ar-cam").also { it.start() }
        thread = own
        handler = Handler(own.looper)
        tex.setDefaultBufferSize(size.width, size.height)
        val surface = Surface(tex)
        val token = Any()
        wanted = token
        cm.openCamera(id, object : CameraDevice.StateCallback() {
            override fun onOpened(c: CameraDevice) {
                val late = synchronized(this@ArCamera) { if (wanted === token) { device = c; false } else true }
                if (late) { c.close(); own.quitSafely(); return }
                @Suppress("DEPRECATION")
                runCatching { c.createCaptureSession(listOf(surface), object : CameraCaptureSession.StateCallback() {
                    override fun onConfigured(s: CameraCaptureSession) {
                        session = s
                        val b = runCatching { c.createCaptureRequest(CameraDevice.TEMPLATE_PREVIEW) }.getOrNull()?.apply {
                            addTarget(surface)
                            if (boost) {   // night boost: longer frames so bright stars show in the preview
                                runCatching { set(CaptureRequest.CONTROL_AE_MODE, CaptureRequest.CONTROL_AE_MODE_OFF) }
                                runCatching { set(CaptureRequest.SENSOR_EXPOSURE_TIME, 125_000_000L) }
                                runCatching { set(CaptureRequest.SENSOR_SENSITIVITY, 3200) }
                                runCatching { set(CaptureRequest.CONTROL_AF_MODE, CaptureRequest.CONTROL_AF_MODE_OFF) }
                                runCatching { set(CaptureRequest.LENS_FOCUS_DISTANCE, 0f) }   // infinity
                            } else {
                                runCatching { set(CaptureRequest.CONTROL_AE_MODE, CaptureRequest.CONTROL_AE_MODE_ON) }
                                runCatching { set(CaptureRequest.CONTROL_AF_MODE, CaptureRequest.CONTROL_AF_MODE_CONTINUOUS_PICTURE) }
                            }
                        } ?: return   // closed meanwhile
                        runCatching { s.setRepeatingRequest(b.build(), null, handler) }
                        view.post(onReady)
                    }
                    override fun onConfigureFailed(s: CameraCaptureSession) { session = null }
                }, handler) }
            }
            override fun onDisconnected(c: CameraDevice) = gone(c)
            override fun onError(c: CameraDevice, error: Int) = gone(c)
            private fun gone(c: CameraDevice) {
                c.close()
                synchronized(this@ArCamera) { if (wanted === token) { wanted = null; device = null } }
                own.quitSafely()
            }
        }, handler)
        return true
    }

    @Synchronized
    fun stop() {
        val stillOpening = wanted != null && device == null   // onOpened then closes the camera and ends the thread
        wanted = null
        runCatching { session?.close() }; session = null
        runCatching { device?.close() }; device = null
        if (!stillOpening) runCatching { thread?.quitSafely() }
        thread = null
        handler = null
    }
}

private val HORIZON = (0..360 step 3).map { ArMath.world(0.0, it.toDouble()) }
private val COMPASS = listOf("N", "NE", "E", "SE", "S", "SW", "W", "NW").mapIndexed { i, name -> name to ArMath.world(0.0, i * 45.0) }
private val ALTITUDE_RINGS = listOf(30.0, 60.0).map { alt -> (0..360 step 4).map { ArMath.world(alt, it.toDouble()) } }

private data class ArObj(val obj: SkyObject, val alt: Double, val az: Double, val w: DoubleArray)

/**
 * AR sky: live camera with the sky drawn over it (owner request 2026-11-29). Stars, planets, Moon, deep-sky targets,
 * constellation figures, horizon and compass points follow the phone. Tap an object for details; pick a target
 * and an arrow leads you to it; "Align" fixes compass error by tapping where a bright star really is.
 * Without the camera (permission off, no camera) it works as a planetarium on a dark background.
 */
@Composable
fun ArSkyView(lat: Double, lon: Double, target: String, onTarget: (String) -> Unit, night: Boolean) {
    val ctx = LocalContext.current
    val prefs = remember { ctx.getSharedPreferences("astro", Context.MODE_PRIVATE) }
    val pose = rememberSkyPose(ctx, fast = true)
    var camOk by remember { mutableStateOf(androidx.core.content.ContextCompat.checkSelfPermission(ctx, Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED) }
    var cameraOn by remember { mutableStateOf(prefs.getBoolean("ar_camera", true)) }
    var boost by remember { mutableStateOf(false) }
    var labels by remember { mutableStateOf(prefs.getBoolean("ar_labels", true)) }
    var figures by remember { mutableStateOf(prefs.getBoolean("ar_figures", true)) }
    var guides by remember { mutableStateOf(prefs.getBoolean("ar_guides", true)) }
    var deepSky by remember { mutableStateOf(prefs.getBoolean("ar_dso", true)) }
    var aligning by remember { mutableStateOf(false) }
    var azOff by remember { mutableFloatStateOf(prefs.getFloat("ar_az_off", 0f)) }
    var altOff by remember { mutableFloatStateOf(prefs.getFloat("ar_alt_off", 0f)) }
    var zoom by remember { mutableFloatStateOf(prefs.getFloat("ar_zoom", 1f)) }
    var selected by remember { mutableStateOf<SkyObject?>(null) }
    var now by remember { mutableLongStateOf(System.currentTimeMillis()) }
    var size by remember { mutableStateOf(androidx.compose.ui.geometry.Size.Zero) }
    val cam = remember { ArCamera(ctx) }
    var texView by remember { mutableStateOf<TextureView?>(null) }
    var camLive by remember { mutableStateOf(false) }
    val ask = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { ok -> camOk = ok; if (ok) cameraOn = true }

    // Portrait only while the AR view is open: the sensor-to-screen mapping assumes it.
    DisposableEffect(Unit) {
        val act = ctx as? Activity
        val before = act?.requestedOrientation
        act?.requestedOrientation = ActivityInfo.SCREEN_ORIENTATION_PORTRAIT
        onDispose { if (act != null && before != null) act.requestedOrientation = before; cam.stop() }
    }
    LaunchedEffect(Unit) { while (true) { delay(5_000); now = System.currentTimeMillis() } }

    val jd = AstroMath.julianDate(now)
    // Milky Way centre line and the ecliptic, as world vectors (refreshed with the objects).
    val guideLines = remember(lat, lon, now) {
        fun line(points: List<AstroMath.Pos>) = points.map { val aa = AstroMath.altAz(it, lat, lon, jd); ArMath.world(aa.altDeg, aa.azDeg) }
        listOf(line((0..360 step 4).map { AstroMath.galactic(it.toDouble(), 0.0) }),
               line((0..360 step 4).map { AstroMath.ecliptic(it.toDouble()) }))
    }
    val objs = remember(lat, lon, now, deepSky) {
        (AstroCatalog.STARS + (if (deepSky) AstroCatalog.DSO else emptyList()) + AstroMath.solarSystem(jd)).map {
            val aa = AstroMath.altAz(it, lat, lon, jd)
            ArObj(it, aa.altDeg, aa.azDeg, ArMath.world(aa.altDeg, aa.azDeg))
        }
    }
    val byName = remember(objs) { objs.associateBy { it.obj.name } }
    fun shifted(o: ArObj): DoubleArray =
        if (azOff == 0f && altOff == 0f) o.w else ArMath.world((o.alt + altOff).coerceIn(-90.0, 90.0), o.az + azOff)

    // Focal length in screen pixels: the preview is centre-cropped from a 4:3 portrait image whose long side
    // (the sensor's) runs down the screen. Without a camera, a 60 degree view is drawn.
    val focal: Float = run {
        if (size.width <= 0f) return@run 1f
        val ps = cam.previewSize
        if (camLive && ps != null) {
            val cw = minOf(ps.width, ps.height).toFloat(); val chh = max(ps.width, ps.height).toFloat()
            val s = max(size.width / cw, size.height / chh)
            ((s * chh / 2f) / tan(Math.toRadians(cam.fovLong / 2)).toFloat()) * zoom
        } else (size.height / 2f) / tan(Math.toRadians(30.0)).toFloat() * zoom
    }

    Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
        // Owner 2026-11-29: an obvious on/off for the live camera (off = dark planetarium, also saves battery).
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            Text("Live camera", fontSize = 15.sp, modifier = Modifier.weight(1f))
            if (!camOk) HlButton("Allow camera", small = true) { ask.launch(Manifest.permission.CAMERA) }
            else HlSwitch(cameraOn) { on -> cameraOn = on; prefs.edit().putBoolean("ar_camera", on).apply() }
        }
        val att = pose.value
        val tgt = remember(target, now) { AstroCatalog.byName(target) ?: AstroMath.solarSystem(jd).firstOrNull { it.name == target } }
        // About 60 % of the screen, so the info card and controls below stay reachable on small phones.
        val arHeight = (androidx.compose.ui.platform.LocalConfiguration.current.screenHeightDp * 0.6f).coerceIn(320f, 620f).dp
        Box(Modifier.fillMaxWidth().height(arHeight).clip(RoundedCornerShape(10.dp)).background(Color(0xFF02060D))
            .onSizeChanged { size = androidx.compose.ui.geometry.Size(it.width.toFloat(), it.height.toFloat()) }) {
            if (cameraOn && camOk) {
                AndroidView({ c -> TextureView(c).also { tv ->
                    texView = tv
                    tv.surfaceTextureListener = object : TextureView.SurfaceTextureListener {
                        override fun onSurfaceTextureAvailable(st: SurfaceTexture, w: Int, h: Int) {
                            camLive = cam.start(tv, boost) { fitPreview(tv, cam.previewSize) }
                        }
                        override fun onSurfaceTextureSizeChanged(st: SurfaceTexture, w: Int, h: Int) { fitPreview(tv, cam.previewSize) }
                        override fun onSurfaceTextureDestroyed(st: SurfaceTexture): Boolean { cam.stop(); camLive = false; return true }
                        override fun onSurfaceTextureUpdated(st: SurfaceTexture) = Unit
                    }
                } }, Modifier.fillMaxSize())
            }
            val r = att.rotation
            Canvas(Modifier.fillMaxSize().pointerInput(objs, azOff, altOff, focal, aligning, selected) {
                detectTapGestures { tap ->
                    val cx = size.width / 2f; val cy = size.height / 2f
                    val rr = pose.value.rotation
                    if (aligning) {
                        val sel = selected ?: return@detectTapGestures
                        val o = objs.firstOrNull { it.obj.name == sel.name } ?: return@detectTapGestures
                        val seen = ArMath.unproject(rr, tap, cx, cy, focal)
                        azOff = AstroMath.norm180(seen.azDeg - o.az).toFloat()
                        altOff = (seen.altDeg - o.alt).toFloat().coerceIn(-15f, 15f)
                        prefs.edit().putFloat("ar_az_off", azOff).putFloat("ar_alt_off", altOff).apply()
                        aligning = false
                        return@detectTapGestures
                    }
                    selected = objs.mapNotNull { o -> ArMath.project(rr, shifted(o), cx, cy, focal)?.let { o to (it - tap).getDistance() } }
                        .filter { it.second < 70f }.minByOrNull { it.second }?.first?.obj
                }
            }) {
                val cx = size.width / 2f; val cy = size.height / 2f
                val red = night
                val lineCol = if (red) Color(0x66FF3B30) else Color(0x5590CAF9)
                val starCol = if (red) Color(0xFFFF6B5E) else Color(0xFFFFF8E7)
                val planetCol = if (red) Color(0xFFFF8A65) else Color(0xFFFFD54F)
                val dsoCol = if (red) Color(0xFFE57373) else Color(0xFF80DEEA)
                val textCol = if (red) Color(0xFFFF8A80) else Color(0xFFE3F2FD)
                // horizon + compass points
                var prev: Offset? = null
                for (w in HORIZON) {
                    val p = ArMath.project(r, w, cx, cy, focal)
                    if (p != null && prev != null && (p - prev).getDistance() < size.width) drawLine(lineCol.copy(alpha = 0.9f), prev, p, 2f)
                    prev = p
                }
                for ((label, w) in COMPASS) {
                    ArMath.project(r, w, cx, cy, focal)?.let { label(this, label, it + Offset(-10f, -12f), textCol, if (label.length == 1) 40f else 28f) }
                }
                // altitude rings every 30 degrees (dashed)
                for (ring in ALTITUDE_RINGS) {
                    var pp: Offset? = null
                    for (w in ring) {
                        val p = ArMath.project(r, w, cx, cy, focal)
                        if (p != null && pp != null && (p - pp).getDistance() < size.width / 2)
                            drawLine(lineCol.copy(alpha = 0.35f), pp, p, 1f, pathEffect = PathEffect.dashPathEffect(floatArrayOf(8f, 10f)))
                        pp = p
                    }
                }
                if (guides) {
                    val band = if (red) Color(0x33FF6E6E) else Color(0x33C5B9FF)
                    val ecl = if (red) Color(0x88FFAB91) else Color(0x88FFD54F)
                    for ((i, pts) in guideLines.withIndex()) {
                        var pp: Offset? = null
                        for (w in pts) {
                            val p = ArMath.project(r, w, cx, cy, focal)
                            if (p != null && pp != null && (p - pp).getDistance() < size.width)
                                if (i == 0) drawLine(band, pp, p, 46f) else drawLine(ecl, pp, p, 2f, pathEffect = PathEffect.dashPathEffect(floatArrayOf(14f, 10f)))
                            pp = p
                        }
                    }
                }
                if (figures) for ((_, lines) in AstroCatalog.CONSTELLATIONS) for ((a, b) in lines) {
                    val oa = byName[a] ?: continue; val ob = byName[b] ?: continue
                    val pa = ArMath.project(r, shifted(oa), cx, cy, focal) ?: continue
                    val pb = ArMath.project(r, shifted(ob), cx, cy, focal) ?: continue
                    drawLine(lineCol, pa, pb, 2f)
                }
                for (o in objs) {
                    val p = ArMath.project(r, shifted(o), cx, cy, focal) ?: continue
                    if (p.x < -50 || p.y < -50 || p.x > size.width + 50 || p.y > size.height + 50) continue
                    val below = o.alt < 0
                    val a = if (below) 0.35f else 1f
                    when (o.obj.kind) {
                        "star" -> drawCircle(starCol, (6.5 - o.obj.mag * 1.3).coerceIn(2.0, 9.0).toFloat(), p, alpha = a)
                        "planet" -> { val rr = if (o.obj.mag > 5) 5f else 8f
                            drawCircle(planetCol, rr, p, alpha = a); drawCircle(planetCol, rr + 5f, p, alpha = a * 0.5f, style = Stroke(2f)) }
                        "moon" -> drawCircle(Color(0xFFECEFF1), 18f, p, alpha = a)
                        "sun" -> { drawCircle(Color(0xFFFFB300), 20f, p, alpha = a); drawCircle(Color(0xFFFF5722), 30f, p, alpha = a, style = Stroke(3f)) }
                        else -> drawCircle(dsoCol, 10f, p, alpha = a, style = Stroke(2f, pathEffect = PathEffect.dashPathEffect(floatArrayOf(5f, 5f))))
                    }
                    val show = labels && (o.obj.kind != "star" || o.obj.mag < 1.6 || o.obj.name == selected?.name || o.obj.name == target)
                    if (show) label(this, o.obj.name, p + Offset(12f, -10f), textCol.copy(alpha = a), 30f)
                    if (o.obj.name == selected?.name) drawCircle(textCol, 26f, p, style = Stroke(3f))
                    if (o.obj.name == target) drawCircle(Color(0xFF66BB6A), 34f, p, style = Stroke(3f, pathEffect = PathEffect.dashPathEffect(floatArrayOf(10f, 6f))))
                }
                // Find: an arrow from the centre toward the target when it is not on screen.
                if (tgt != null) {
                    val o = byName[tgt.name]
                    if (o != null) {
                        val p = ArMath.project(r, shifted(o), cx, cy, focal)
                        val onScreen = p != null && p.x in 0f..size.width && p.y in 0f..size.height
                        if (!onScreen) {
                            val dir = ArMath.offscreenArrow(r, shifted(o))
                            val tip = Offset(cx, cy) + dir * (minOf(size.width, size.height) * 0.38f)
                            val base = Offset(cx, cy) + dir * (minOf(size.width, size.height) * 0.22f)
                            drawLine(Color(0xFF66BB6A), base, tip, 8f)
                            val side = Offset(-dir.y, dir.x) * 22f
                            drawLine(Color(0xFF66BB6A), tip, tip - dir * 30f + side, 8f)
                            drawLine(Color(0xFF66BB6A), tip, tip - dir * 30f - side, 8f)
                            label(this, tgt.name, tip + Offset(10f, 10f), Color(0xFF66BB6A), 32f)
                        }
                    }
                }
                // centre reticle
                drawCircle(textCol.copy(alpha = 0.5f), 18f, Offset(cx, cy), style = Stroke(1.5f))
                drawLine(textCol.copy(alpha = 0.5f), Offset(cx - 30f, cy), Offset(cx - 18f, cy), 1.5f)
                drawLine(textCol.copy(alpha = 0.5f), Offset(cx + 18f, cy), Offset(cx + 30f, cy), 1.5f)
            }
            // status line
            Column(Modifier.align(Alignment.TopStart).padding(8.dp)) {
                Text(if (att.valid) "Pointing alt ${att.altDeg.toInt()}° · az ${att.azDeg.toInt()}° ${compass(att.azDeg)}" else "Waiting for the motion sensors…",
                    color = if (night) Color(0xFFFF8A80) else Color.White, fontSize = 12.sp)
                if (att.valid && !att.compassOk) Text("Compass is unsure: wave the phone in a figure 8", color = Color(0xFFFFB74D), fontSize = 11.sp)
                if (aligning) Text("Align: tap where ${selected?.name ?: "the selected star"} really is", color = Color(0xFF66BB6A), fontSize = 12.sp)
            }
        }
        // info card for the selected object
        selected?.let { s ->
            val aa = AstroMath.altAz(s, lat, lon, jd)
            val rs = remember(s.name, lat, lon, now / 600_000L) { AstroMath.riseSet(s.name, s.raH, s.decDeg, lat, lon, now) }
            val fmt = java.text.SimpleDateFormat("HH:mm", java.util.Locale.getDefault())
            Panel {
                PanelHead(s.name, when (s.kind) { "star" -> "star · mag ${s.mag}"; "planet" -> "planet"; "moon" -> "Moon · ${s.note}"; "sun" -> "Sun"; else -> s.note })
                Text("Now ${aa.altDeg.toInt()}° up, az ${aa.azDeg.toInt()}° ${compass(aa.azDeg)}", fontSize = 13.sp)
                Text(when {
                    rs.circumpolar -> "Never sets here · highest ${rs.transitAltDeg.toInt()}° at ${rs.transitMs?.let { fmt.format(java.util.Date(it)) } ?: "-"}"
                    rs.neverUp -> "Does not rise here in the next day"
                    else -> "Rises ${rs.riseMs?.let { fmt.format(java.util.Date(it)) } ?: "-"} · highest ${rs.transitAltDeg.toInt()}° at " +
                        "${rs.transitMs?.let { fmt.format(java.util.Date(it)) } ?: "-"} · sets ${rs.setMs?.let { fmt.format(java.util.Date(it)) } ?: "-"}"
                }, fontSize = 12.sp, color = P.mute)
                if (s.kind == "sun") Text("Never look at or point a camera/telescope at the Sun without a proper solar filter.", fontSize = 12.sp, color = P.bad)
                Row(horizontalArrangement = Arrangement.spacedBy(6.dp), modifier = Modifier.padding(top = 4.dp)) {
                    HlButton(if (s.name == target) "Target set" else "Find this", small = true) { onTarget(s.name) }
                    if (s.kind == "star" || s.kind == "planet" || s.kind == "moon")
                        HlButton("Align on it", small = true) { aligning = true }
                    HlButton("Close", small = true) { selected = null }
                }
            }
        }
        ChipRow {
            if (camOk && cameraOn) HlChip("Night boost", boost) { boost = !boost; cam.stop(); texView?.surfaceTexture?.let { camLive = cam.start(texView!!, boost) { fitPreview(texView!!, cam.previewSize) } } }
            HlChip("Names", labels) { labels = !labels; prefs.edit().putBoolean("ar_labels", labels).apply() }
            HlChip("Figures", figures) { figures = !figures; prefs.edit().putBoolean("ar_figures", figures).apply() }
            HlChip("Milky Way + ecliptic", guides) { guides = !guides; prefs.edit().putBoolean("ar_guides", guides).apply() }
            HlChip("Deep sky", deepSky) { deepSky = !deepSky; prefs.edit().putBoolean("ar_dso", deepSky).apply() }
            if (azOff != 0f || altOff != 0f) HlChip("Reset align", false) {
                azOff = 0f; altOff = 0f; prefs.edit().putFloat("ar_az_off", 0f).putFloat("ar_alt_off", 0f).apply()
            }
        }
        Text("Scale ${"%.2f".format(zoom)}× (match the drawn stars to the camera if your lens differs)", fontSize = 11.sp, color = P.mute)
        Slider(zoom, { zoom = it; prefs.edit().putFloat("ar_zoom", it).apply() }, valueRange = 0.7f..1.4f)
        Text("Hold the phone upright and look through it. Tap a star or planet for details, \"Find this\" for an arrow to it, " +
             "and \"Align on it\" then tap the real star to correct the compass. Night boost lengthens camera exposures so bright stars show.",
            fontSize = 11.sp, color = P.mute)
    }
}

private fun compass(az: Double): String = listOf("N", "NE", "E", "SE", "S", "SW", "W", "NW")[(((az + 22.5) % 360) / 45).toInt().coerceIn(0, 7)]

/** Shared by all labels: they are drawn on the main thread, many per frame. */
private val labelPaint by lazy { android.graphics.Paint().apply { isAntiAlias = true; setShadowLayer(4f, 0f, 0f, android.graphics.Color.BLACK) } }

private fun label(scope: DrawScope, text: String, at: Offset, color: Color, px: Float) {
    labelPaint.color = android.graphics.Color.argb((color.alpha * 255).toInt(), (color.red * 255).toInt(), (color.green * 255).toInt(), (color.blue * 255).toInt())
    labelPaint.textSize = px
    scope.drawContext.canvas.nativeCanvas.drawText(text, at.x, at.y, labelPaint)
}

/** Centre-crop the 4:3 camera image into the view without stretching (TextureView stretches by default). */
private fun fitPreview(view: TextureView, size: Size?) {
    size ?: return
    val vw = view.width.toFloat(); val vh = view.height.toFloat()
    if (vw <= 0 || vh <= 0) return
    val cw = minOf(size.width, size.height).toFloat(); val ch = max(size.width, size.height).toFloat()   // portrait content
    val s = max(vw / cw, vh / ch)
    val m = Matrix()
    m.setScale(s * cw / vw, s * ch / vh, vw / 2f, vh / 2f)
    view.setTransform(m)
}
