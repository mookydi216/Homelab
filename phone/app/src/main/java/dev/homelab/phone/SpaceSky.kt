package dev.homelab.phone

import android.content.Context
import android.graphics.RuntimeShader
import android.hardware.Sensor
import android.hardware.SensorEvent
import android.hardware.SensorEventListener
import android.hardware.SensorManager
import android.os.Build
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.size
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.runtime.withFrameNanos
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.graphics.drawscope.rotate
import androidx.compose.ui.graphics.drawscope.drawIntoCanvas
import androidx.compose.ui.graphics.nativeCanvas
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalLifecycleOwner
import androidx.compose.ui.unit.IntOffset
import androidx.compose.ui.unit.IntSize
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlin.math.cos
import kotlin.math.pow
import kotlin.math.sin
import kotlin.random.Random

/**
 * 2026-12-06 (owner picked "Glass orbit", Mars Dusk): the live sky behind every screen. Fully generated (owner: "don't
 * use real images; the generated picture you had before was already good"):
 *  1. Android 13+: an AGSL shader (the preview's nebula: domain-warped gradient noise, ridged gas filaments, dust lanes,
 *     three star-forming knots, filmic tone) that slowly flows; older phones: the same nebula made once on the CPU,
 *     drifting.
 *  2. On top, drawn live: twinkling stars at three depths with tilt parallax, a three-armed spiral galaxy whose inner
 *     stars orbit faster than the outer ones, drifting dust and the occasional comet.
 * The tint follows the cover of what is playing ([SkyTint]). Everything stops in the background, with "Remove
 * animations" or Battery saver on, or when Settings > Look > Sky motion is Still.
 */
object SkyPrefs {
    private fun sp(ctx: Context) = ctx.getSharedPreferences("ui", Context.MODE_PRIVATE)
    var motion by mutableFloatStateOf(1f)          // 0 still, 1 calm, 2 lively
    /** 2026-12-07 (owner picks S1/S4/S5): which sky - nebula (the original), nest (Star Nest), aurora, galaxy. */
    // 2026-12-08 (owner pick D: "put the spiral galaxy over the nebula, or let me click several and put them over each
    // other"): the skies are layers. The first picked (in KINDS order) is the ground, the others are added over it.
    var kinds by mutableStateOf(listOf("nebula"))
    val kind get() = kinds.first()
    val KINDS = listOf("nebula" to "Nebula", "nest" to "Star Nest", "aurora" to "Aurora", "galaxy" to "Spiral galaxy")
    fun load(ctx: Context) {
        motion = sp(ctx).getFloat("sky_motion", 1f)
        val raw = sp(ctx).getString("sky_layers", null) ?: sp(ctx).getString("sky_kind", "nebula") ?: "nebula"
        kinds = KINDS.map { it.first }.filter { it in raw.split(',') }.ifEmpty { listOf("nebula") }
    }
    private fun save(ctx: Context) = sp(ctx).edit().putString("sky_layers", kinds.joinToString(",")).putString("sky_kind", kinds.first()).apply()
    fun setKind(ctx: Context, k: String) { kinds = listOf(k); save(ctx) }
    /** Tap a sky to add it as a layer or take it away (one always stays). */
    fun toggle(ctx: Context, k: String) {
        val next = if (k in kinds) kinds - k else kinds + k
        kinds = KINDS.map { it.first }.filter { it in next }.ifEmpty { listOf(k) }; save(ctx)
    }
    fun setMotion(ctx: Context, m: Float) { motion = m; sp(ctx).edit().putFloat("sky_motion", m).apply() }
}

/** Idea 10: while music or an audiobook plays, the sky takes the cover's colour (null = the look's own). */
object SkyTint { var color by mutableStateOf<Color?>(null) }

// 2026-12-07 (owner picks from Orbit Picks): three more skies. Star Nest is Pablo Roman Andrioli's (Kali) shader, MIT licence;
// aurora and galaxy were written for Homelab. All take the look's colours (acc, acc2, bg).
private const val SKY_HEAD = """
uniform float2 R; uniform float T; uniform half3 acc; uniform half3 acc2; uniform half3 bg;
float h1(float2 p) { return fract(sin(dot(p, float2(127.1, 311.7))) * 43758.5453); }
float n2(float2 p) { float2 i = floor(p); float2 f = fract(p); f = f * f * (3.0 - 2.0 * f);
  return mix(mix(h1(i), h1(i + float2(1, 0)), f.x), mix(h1(i + float2(0, 1)), h1(i + float2(1, 1)), f.x), f.y); }
float fbm(float2 p) { float s = 0.0; float a = 0.5; for (int i = 0; i < 5; i++) { s += a * n2(p); p = p * 2.03 + float2(1.7, 9.2); a *= 0.5; } return s; }
float stars(float2 u, float d) { float2 g = floor(u * d); float2 f = fract(u * d); float r = h1(g); float2 c = float2(h1(g + 3.1), h1(g + 7.7));
  return smoothstep(0.06, 0.0, length(f - c)) * step(0.86, r) * (0.6 + 0.4 * sin(T * 2.0 + r * 40.0)); }
"""
private const val SKY_NEST = SKY_HEAD + """
half4 main(float2 fc) {
  float2 uv = fc / R - 0.5; uv.y *= R.y / R.x; float3 dir = float3(uv * 0.8, 1.0); float t = T * 0.01 + 0.25;
  float a1 = 0.5; float a2 = 0.8; float2x2 r1 = float2x2(cos(a1), sin(a1), -sin(a1), cos(a1)); float2x2 r2 = float2x2(cos(a2), sin(a2), -sin(a2), cos(a2));
  dir.xz = r1 * dir.xz; dir.xy = r2 * dir.xy; float3 fr = float3(1.0, 0.5, 0.5) + float3(t * 2.0, t, -2.0); fr.xz = r1 * fr.xz; fr.xy = r2 * fr.xy;
  float s = 0.1; float fade = 1.0; float3 v = float3(0.0);
  for (int r = 0; r < 12; r++) {
    float3 p = fr + s * dir * 0.5; p = abs(float3(0.85) - mod(p, float3(1.7))); float pa = 0.0; float a = 0.0;
    for (int i = 0; i < 14; i++) { p = abs(p) / dot(p, p) - 0.53; a += abs(length(p) - pa); pa = length(p); }
    float dm = max(0.0, 0.3 - a * a * 0.001); a *= a * a; if (r > 6) { fade *= 1.0 - dm; }
    v += fade; v += float3(s, s * s, s * s * s * s) * a * 0.0015 * fade; fade *= 0.73; s += 0.1;
  }
  v = mix(float3(length(v)), v, 0.85) * 0.01;
  float3 tint = mix(float3(1.0), float3(acc) * 1.6, 0.35);
  return half4(half3(v * tint) + bg * 0.4, 1.0);
}
"""
private const val SKY_AURORA = SKY_HEAD + """
half4 main(float2 fc) {
  float2 u = float2(fc.x / R.x, 1.0 - fc.y / R.y); float t = T * 0.05;
  float3 c = mix(float3(bg) * 0.6, float3(bg) * 1.3 + 0.02, u.y);
  c += stars(u * float2(R.x / R.y, 1.0), 30.0) * 0.7 * u.y;
  for (int i = 0; i < 3; i++) {
    float fi = float(i); float x = u.x * 2.2 + fi * 1.3; float band = fbm(float2(x + t * (1.0 + fi * 0.3), t * 0.5 + fi));
    float yc = 0.62 + 0.12 * sin(x * 1.7 + t * 2.0 + fi) + 0.1 * band;
    float cur = smoothstep(0.16, 0.0, abs(u.y - yc)) * smoothstep(yc - 0.25, yc, u.y);
    float rays = 0.6 + 0.4 * n2(float2(u.x * 90.0 + fi * 13.0, t * 3.0));
    float3 col = mix(float3(0.25, 0.95, 0.6), float3(acc2), fi * 0.45);
    c += col * cur * rays * (0.35 + 0.5 * band);
  }
  c = mix(c, float3(bg) * 0.3, smoothstep(0.22, 0.12, u.y));
  return half4(half3(c), 1.0);
}
"""
private const val SKY_GALAXY = SKY_HEAD + """
half4 main(float2 fc) {
  float2 u = (float2(fc.x, R.y - fc.y) - 0.5 * R) / R.y; u -= float2(0.08, 0.1); float t = T * 0.02;
  float c0 = cos(0.9); float s0 = sin(0.9); u = float2(c0 * u.x - s0 * u.y, s0 * u.x + c0 * u.y); u.y *= 1.8;
  float r = length(u); float a = atan(u.y, u.x);
  float arm = 0.5 + 0.5 * cos(2.0 * (a - log(r + 0.001) * 2.6 + t * 3.0)); float dust = fbm(float2(a * 2.0, r * 9.0) - t);
  float dens = pow(arm, 3.0) * exp(-r * 3.2) * (0.4 + 0.9 * dust);
  float3 c = float3(bg) * 0.8 + float3(acc) * dens * 1.7 + float3(1.0, 0.85, 0.65) * exp(-r * r * 90.0) * 1.3;
  c += float3(acc2) * pow(arm, 6.0) * exp(-r * 2.0) * 0.25;
  c += stars(fc / R.y + 3.0, 24.0) * 0.7;
  return half4(half3(c), 1.0);
}
"""

// 2026-12-06 (owner: "don't use real images; the generated picture you had before was already good"): the preview's
// nebula (domain-warped gradient noise, ridged filaments, dust lanes, star-forming knots, filmic tone) ported to AGSL.
internal const val NEBULA = """
uniform float2 R;
uniform float T;
uniform float seed;
uniform float pw;
uniform half3 c1; uniform half3 c2; uniform half3 c3; uniform half3 c4; uniform half3 bg;
float2 h2(float2 p){ float3 q=fract(float3(p.xyx)*float3(.1031,.1030,.0973)); q+=dot(q,q.yzx+33.33); return fract((q.xx+q.yz)*q.zy)*2.-1.; }
float gn(float2 p){ float2 i=floor(p), f=fract(p); float2 u=f*f*f*(f*(f*6.-15.)+10.);
  return mix(mix(dot(h2(i),f),dot(h2(i+float2(1,0)),f-float2(1,0)),u.x), mix(dot(h2(i+float2(0,1)),f-float2(0,1)),dot(h2(i+float2(1,1)),f-float2(1,1)),u.x),u.y)*.5+.5; }
float fbm(float2 p){ float v=0., a=.5; for(int i=0;i<6;i++){ v+=a*gn(p); p=float2(.8*p.x-.6*p.y, .6*p.x+.8*p.y)*2.02+float2(1.7,9.2); a*=.5; } return v; }
float ridge(float2 p){ float v=0., a=.5; for(int i=0;i<4;i++){ float n=1.-abs(gn(p)*2.-1.); v+=a*n*n; p=float2(.8*p.x-.6*p.y, .6*p.x+.8*p.y)*2.1+float2(3.1,1.3); a*=.5; } return v; }
half3 tone(half3 x){ x*=1.1; return (x*(2.51*x+.03))/(x*(2.43*x+.59)+.14); }
half4 main(float2 fc){
  float2 uv=float2(fc.x/R.x, 1.-fc.y/R.y);
  float2 p=float2(uv.x*R.x/R.y, uv.y)*2.2+seed; float t=T*.018;
  float2 q=float2(fbm(p+float2(0.,t)), fbm(p+float2(5.2,1.3)-t*.6));
  float2 r=float2(fbm(p+3.2*q+float2(1.7,9.2)+t*.5), fbm(p+3.2*q+float2(8.3,2.8)-t*.35));
  float f=fbm(p+3.*r);
  float gas=smoothstep(.36,.9,f);
  float fil=pow(ridge(p*1.6+r*1.8+t*.2),3.)*smoothstep(.3,.7,f);
  float lane=smoothstep(.52,.78,fbm(p*2.1+r*1.4-t*.25))*smoothstep(.3,.6,f);
  half3 col=mix(c2,c1,half(clamp(f*1.6-.3,0.,1.))); col=mix(col,c3,half(clamp(length(r)-.35,0.,1.)*.8));
  half3 o=bg + col*half(gas*1.25*pw) + mix(c1,c4,.5)*half(fil*1.35*pw);
  o*=half(1.-.8*lane);
  for(int k=0;k<3;k++){ float fk=float(k); float2 c=float2(.25+.28*fk,.25+.22*fk)+.03*float2(sin(t*1.3+fk),cos(t*1.1+fk*2.));
    float d=length((uv-c)*float2(R.x/R.y,1.)); o+=c4*half(exp(-d*d*140.)*.55*pw*gas)+c1*half(exp(-d*9.)*.12*pw); }
  o=tone(o);
  float v=1.-.6*pow(length(uv-.5)*1.25,2.2); o*=half(v);
  return half4(o,1.);
}"""

private class Star(val x: Float, val y: Float, val z: Float, val tw: Float, val ts: Float, val tint: Int, val big: Boolean)
private class GalP(val r: Float, val a: Float, val s: Float, val core: Boolean)
private class Dust(var x: Float, var y: Float, val vx: Float, val vy: Float, val s: Float, val ph: Float)
private class Comet(var x: Float, var y: Float, val vx: Float, val vy: Float, val trail: ArrayDeque<Offset> = ArrayDeque())

private val STAR_COLS = listOf(Color(0xFFFFF8F0), Color(0xFFAFCDFF), Color(0xFFFFD6AA))

@Composable
fun SpaceSky(bg: Color, acc: Color, acc2: Color, modifier: Modifier = Modifier) {
    val ctx = LocalContext.current
    val owner = LocalLifecycleOwner.current
    // 2026-12-17 (owner: "the background sometimes moves and sometimes doesn't"): "Remove animations" and Battery saver
    // were read once, when the sky first appeared - a phone that opened the app in Battery saver kept a frozen sky until
    // the app was killed. Both are re-read on every resume and when Battery saver flips; Battery saver now only slows the
    // sky (like a warm phone) instead of stopping it, since Sky motion is the owner's own choice.
    fun noAnim() = runCatching { android.provider.Settings.Global.getFloat(ctx.contentResolver, android.provider.Settings.Global.ANIMATOR_DURATION_SCALE, 1f) == 0f }.getOrDefault(false)
    fun saver() = runCatching { ctx.getSystemService(android.os.PowerManager::class.java).isPowerSaveMode }.getOrDefault(false)
    var still by remember { mutableStateOf(noAnim()) }
    var saving by remember { mutableStateOf(saver()) }
    DisposableEffect(Unit) {
        val rx = object : android.content.BroadcastReceiver() {
            override fun onReceive(c: Context, i: android.content.Intent) { saving = saver() }
        }
        runCatching { ctx.registerReceiver(rx, android.content.IntentFilter(android.os.PowerManager.ACTION_POWER_SAVE_MODE_CHANGED)) }
        onDispose { runCatching { ctx.unregisterReceiver(rx) } }
    }
    var resumed by remember { mutableStateOf(true) }
    DisposableEffect(owner) {
        val obs = LifecycleEventObserver { _, e ->
            resumed = e.targetState.isAtLeast(Lifecycle.State.RESUMED)
            if (e == Lifecycle.Event.ON_RESUME) { still = noAnim(); saving = saver() }
        }
        owner.lifecycle.addObserver(obs); onDispose { owner.lifecycle.removeObserver(obs) }
    }
    // older phones (no AGSL): one CPU-made nebula picture, made once, drifting slowly
    var cpuNebula by remember { mutableStateOf<ImageBitmap?>(null) }
    LaunchedEffect(acc, acc2, bg) {
        if (Build.VERSION.SDK_INT < 33) cpuNebula = withContext(Dispatchers.Default) { cpuNebulaBitmap(bg, acc, acc2) }
    }
    // tilt parallax (gentle, low-passed; off when still)
    var tiltX by remember { mutableFloatStateOf(0f) }
    var tiltY by remember { mutableFloatStateOf(0f) }
    // 2026-12-07 (owner: "the app gets slow after a while, only a restart helps"): the sky redrew the whole screen
    // 30 times a second forever, warming the phone until Android throttled it. Each frame is now far cheaper; the rate is
    // set in the tick below and drops while the phone reports it is warm.
    var warm by remember { mutableStateOf(false) }
    DisposableEffect(Unit) {
        val pm = ctx.getSystemService(android.os.PowerManager::class.java)
        val l = if (Build.VERSION.SDK_INT >= 29) android.os.PowerManager.OnThermalStatusChangedListener { st ->
            warm = st >= android.os.PowerManager.THERMAL_STATUS_MODERATE } else null
        if (Build.VERSION.SDK_INT >= 29 && l != null) { warm = pm.currentThermalStatus >= android.os.PowerManager.THERMAL_STATUS_MODERATE; pm.addThermalStatusListener(l) }
        onDispose { if (Build.VERSION.SDK_INT >= 29 && l != null) pm.removeThermalStatusListener(l) }
    }
    // 2026-12-08 (owner: "the background froze again"): warm no longer stops the sky - it slows to 4 fps
    val live = !still && SkyPrefs.motion > 0f && resumed
    // 2026-12-08 (owner: "Mars Dusk is slow, the other looks are fast", S24 Ultra): the tilt sensor wrote Compose state ~60
    // times a second, so the nebula, the stars and every cover with the holo sheen redrew at sensor speed, not at the
    // sky's 12 fps. The sensor now only fills this array; the frame tick below publishes it (and only when it moved).
    val rawTilt = remember { FloatArray(2) }
    DisposableEffect(live) {
        val sm = ctx.getSystemService(SensorManager::class.java)
        val sensor = sm?.getDefaultSensor(Sensor.TYPE_GRAVITY) ?: sm?.getDefaultSensor(Sensor.TYPE_ACCELEROMETER)
        val l = object : SensorEventListener {
            override fun onSensorChanged(e: SensorEvent) {
                rawTilt[0] += ((e.values[0] / 9.81f).coerceIn(-1f, 1f) - rawTilt[0]) * .06f
                rawTilt[1] += ((e.values[1] / 9.81f - .6f).coerceIn(-1f, 1f) - rawTilt[1]) * .06f
            }
            override fun onAccuracyChanged(s: Sensor?, a: Int) {}
        }
        if (live && sensor != null) sm.registerListener(l, sensor, SensorManager.SENSOR_DELAY_UI)
        onDispose { sm?.unregisterListener(l) }
    }
    var time by remember { mutableFloatStateOf(Random.nextFloat() * 1000f) }
    LaunchedEffect(live) {
        var last = 0L
        // 2026-12-08: sleep between frames instead of waking on every vsync (120 Hz on the S24 Ultra kept the main thread
        // busy and stopped the screen from dropping to its low idle refresh rate)
        // 2026-12-08 (owner: "the app is fast now but the animation is very choppy and low fps"): with the cheap drawing
        // (star sprites, batched galaxy, small nebula layer) the sky can afford 30 fps on Calm and 60 on Lively (12 when the
        // phone is warm). The sleep ends a few ms before the frame is due and then waits for vsync, so frames are evenly
        // spaced (sleeping the whole interval and then waiting for vsync made the uneven, jerky steps).
        var due = 0L
        while (live) {
            val step = if (warm || saving) 83_000_000L else if (SkyPrefs.motion >= 2f) 16_600_000L else 33_300_000L
            val wait = (due - System.nanoTime()) / 1_000_000L - 4L
            if (wait > 0) kotlinx.coroutines.delay(wait)
            withFrameNanos { n ->
                due = n + step   // the frame time is on System.nanoTime's clock
                time += (if (last == 0L) 0.033f else ((n - last) / 1e9f).coerceAtMost(.5f)) * SkyPrefs.motion
                last = n
                SkyClock.t = time
                if (kotlin.math.abs(rawTilt[0] - tiltX) > .004f || kotlin.math.abs(rawTilt[1] - tiltY) > .004f) {
                    tiltX = rawTilt[0]; tiltY = rawTilt[1]; Tilt.x = tiltX; Tilt.y = tiltY
                }
            }
        }
    }
    val tint = SkyTint.color
    val kinds = SkyPrefs.kinds
    val shader = remember { if (Build.VERSION.SDK_INT >= 33) runCatching { RuntimeShader(NEBULA) }.getOrNull() else null }
    val layers = remember(kinds) {
        if (Build.VERSION.SDK_INT < 33) emptyList()
        else kinds.filter { it != "nebula" }.mapNotNull { k -> runCatching { RuntimeShader(when (k) { "nest" -> SKY_NEST; "aurora" -> SKY_AURORA; else -> SKY_GALAXY }) }.getOrNull() }
    }
    val withNebula = "nebula" in kinds || layers.isEmpty()
    val galaxyShader = "galaxy" in kinds && layers.isNotEmpty()
    val r = remember { Random(42) }
    val stars = remember { List(240) { val z = r.nextFloat(); Star(r.nextFloat(), r.nextFloat(), if (z < .6f) .35f else if (z < .9f) .65f else 1f, r.nextFloat() * 6.28f, .4f + r.nextFloat() * 2f, if (r.nextFloat() < .18f) 1 else if (r.nextFloat() < .15f) 2 else 0, r.nextFloat() < .06f) } }
    val gal = remember { List(700) { i -> val rad = r.nextFloat().pow(.65f); GalP(rad, (i % 3) * 2.094f + rad * 5.4f + (r.nextFloat() - .5f) * (.25f + .6f * (1 - rad)), .6f + r.nextFloat() * 1.2f, rad < .18f) } }
    val dust = remember { List(30) { Dust(r.nextFloat(), r.nextFloat(), (r.nextFloat() - .5f) * .003f, .0015f + r.nextFloat() * .003f, .6f + r.nextFloat() * 1.6f, r.nextFloat() * 6.28f) } }
    val comets = remember { mutableListOf<Comet>() }
    // 2026-12-08 speed: one soft-dot picture per star colour, made once (was 240 new gradient shaders every frame), and the
    // galaxy's 700 points drawn as three batches (core / inner / outer) from reused arrays (was 700 separate circles)
    val sprites = remember { STAR_COLS.map { starSprite(it) } }
    val galBuf = remember { Array(3) { FloatArray(gal.size * 2) } }
    val galPaint = remember { Array(3) { android.graphics.Paint().apply { isAntiAlias = true; strokeCap = android.graphics.Paint.Cap.ROUND } } }

    Box(modifier.fillMaxSize()) {
        // 1: the nebula - live AGSL shader on 13+, else the CPU picture drifting.
        // 2026-12-08 (owner: "the nebula makes the app slow and sluggish"): the shader runs ~40 noise lookups a pixel, so
        // it now draws into a layer a third of the screen's size that is stretched up (a soft cloud loses nothing).
        val lowRes = Build.VERSION.SDK_INT >= 33
        androidx.compose.foundation.layout.BoxWithConstraints(Modifier.fillMaxSize()) {
        val k = if (lowRes) 3f else 1f
        Canvas(Modifier.size(maxWidth / k, maxHeight / k).align(androidx.compose.ui.Alignment.TopStart).graphicsLayer {
            compositingStrategy = androidx.compose.ui.graphics.CompositingStrategy.Offscreen
            transformOrigin = androidx.compose.ui.graphics.TransformOrigin(0f, 0f); scaleX = k; scaleY = k
        }) {
            val sh = shader
            if (Build.VERSION.SDK_INT >= 33 && (layers.isNotEmpty() || sh != null)) {
                var first = true
                if (withNebula && sh != null) {
                val (c1, c2, c3) = nebulaColors(acc, acc2)
                sh.setFloatUniform("R", size.width, size.height)
                sh.setFloatUniform("T", time + tiltX * 3f)
                sh.setFloatUniform("seed", 3.7f)
                sh.setFloatUniform("pw", 1f)
                sh.setFloatUniform("c1", c1.red, c1.green, c1.blue); sh.setFloatUniform("c2", c2.red, c2.green, c2.blue)
                sh.setFloatUniform("c3", c3.red, c3.green, c3.blue); sh.setFloatUniform("c4", acc2.red, acc2.green, acc2.blue)
                sh.setFloatUniform("bg", bg.red * .7f, bg.green * .7f, bg.blue * .7f)
                drawRect(androidx.compose.ui.graphics.ShaderBrush(sh))
                first = false
                }
                // the other picked skies go over it, added with Screen so dark parts let the layer below show through
                for (pk in layers) {
                    pk.setFloatUniform("R", size.width, size.height)
                    pk.setFloatUniform("T", time + tiltX * 3f)
                    pk.setFloatUniform("acc", acc.red, acc.green, acc.blue)
                    pk.setFloatUniform("acc2", acc2.red, acc2.green, acc2.blue)
                    pk.setFloatUniform("bg", bg.red, bg.green, bg.blue)
                    drawRect(androidx.compose.ui.graphics.ShaderBrush(pk), blendMode = if (first) androidx.compose.ui.graphics.BlendMode.SrcOver else androidx.compose.ui.graphics.BlendMode.Screen)
                    first = false
                }
            } else {
                drawRect(bg)
                val img = cpuNebula
                if (img != null) {
                    val cover = maxOf(size.width / img.width, size.height / img.height) * 1.25f
                    val w = img.width * cover; val h = img.height * cover
                    val panX = (w - size.width) * (.5f + .45f * sin(time * .01f)) + tiltX * 18.px()
                    val panY = (h - size.height) * (.5f + .35f * cos(time * .008f)) + tiltY * 18.px()
                    drawImage(img, srcOffset = IntOffset.Zero, srcSize = IntSize(img.width, img.height),
                        dstOffset = IntOffset(-panX.toInt(), -panY.toInt()), dstSize = IntSize(w.toInt(), h.toInt()),
                        filterQuality = androidx.compose.ui.graphics.FilterQuality.High)
                }
            }
        }
        }
        // readability: the look's ground over the photo, darker at the top and bottom, tinted by the playing cover
        Canvas(Modifier.fillMaxSize()) {
            val t = tint ?: acc
            drawRect(Brush.verticalGradient(0f to bg.copy(alpha = .45f), .45f to bg.copy(alpha = .12f), 1f to bg.copy(alpha = .5f)))
            drawRect(Brush.radialGradient(listOf(t.copy(alpha = .16f), Color.Transparent), center = Offset(size.width * .7f, size.height * .25f), radius = size.width * .9f))
            drawRect(Brush.radialGradient(listOf(Color.Transparent, bg.copy(alpha = .55f)), radius = size.maxDimension * .75f))
        }
        // 2026-12-07 (picks 50, 51): the weather outside and the light of the hour
        WeatherLayer { time }
        // 3: stars, galaxy, dust, comets (whenever the nebula is one of the layers; the dot galaxy steps aside when the
        // spiral galaxy sky is layered over it)
        if (withNebula) Canvas(Modifier.fillMaxSize()) {
            val w = size.width
            val h = size.height
            val px = tiltX * 10.px()
            val py = tiltY * 10.px()
            // galaxy
            val gx = w * .68f + px * .4f
            val gy = h * .2f + py * .4f
            val rg = w * .34f
            if (!galaxyShader) rotate(-24f, Offset(gx, gy)) {
                drawOval(Brush.radialGradient(listOf(acc2.copy(alpha = .45f), acc2.copy(alpha = .08f), Color.Transparent), center = Offset(gx, gy), radius = rg * .45f),
                    topLeft = Offset(gx - rg * .45f, gy - rg * .45f * .36f), size = Size(rg * .9f, rg * .9f * .36f))
                val n = IntArray(3)
                for (p in gal) {
                    val a = p.a + time * .035f / (.2f + p.r)
                    val b = if (p.core) 0 else if (p.r > .55f) 2 else 1
                    val buf = galBuf[b]
                    buf[n[b]++] = gx + cos(a) * p.r * rg
                    buf[n[b]++] = gy + sin(a) * p.r * rg * .36f
                }
                val cols = intArrayOf(0x8CFFD6AA.toInt(), 0x4DFFF4E8, 0x33AFCDFF)   // core .55, inner ~.30, outer ~.20
                val widths = floatArrayOf(3.4f, 2.4f, 2.2f)
                drawIntoCanvas { cv ->
                    for (b in 0..2) if (n[b] > 0) {
                        val pt = galPaint[b]; pt.color = cols[b]; pt.strokeWidth = widths[b]
                        cv.nativeCanvas.drawPoints(galBuf[b], 0, n[b], pt)
                    }
                }
            }
            // pick 56: stars near a finger brighten and drift away from it, settling back over ~1.5 s
            val touchK = if (LookPrefs.touchStars && SkyTouch.x >= 0f) (1f - (android.os.SystemClock.uptimeMillis() - SkyTouch.at) / 1500f).coerceIn(0f, 1f) else 0f
            val tx = SkyTouch.x
            val ty = SkyTouch.y
            val reach = 130.px()
            for (s in stars) {
                var y = ((s.y * h + time * 6f * s.z + py * s.z) % h + h) % h
                var x = s.x * w + px * s.z
                var a = (.35f + .65f * (.5f + .5f * sin(s.tw + time * 1.9f * s.ts))) * s.z
                if (touchK > 0f) {
                    val dx = x - tx; val dy = y - ty
                    val d = kotlin.math.sqrt(dx * dx + dy * dy)
                    if (d < reach && d > 1f) {
                        val f = (1f - d / reach) * touchK
                        x += dx / d * f * 46.px(); y += dy / d * f * 46.px()
                        a = minOf(1f, a + f)
                    }
                }
                val c = STAR_COLS[s.tint]
                val rr = s.z * (if (s.big) 2.2f else 1.2f)
                val d = maxOf(2, (rr * 7f).toInt())
                drawImage(sprites[s.tint], srcOffset = IntOffset.Zero, srcSize = IntSize(SPRITE, SPRITE),
                    dstOffset = IntOffset((x - d / 2f).toInt(), (y - d / 2f).toInt()), dstSize = IntSize(d, d), alpha = a.coerceIn(0f, 1f))
                if (s.big && s.z == 1f) {
                    drawLine(c.copy(alpha = a * .35f), Offset(x - 9f, y), Offset(x + 9f, y), 1f)
                    drawLine(c.copy(alpha = a * .35f), Offset(x, y - 9f), Offset(x, y + 9f), 1f)
                }
            }
            for (d in dust) {
                val x = ((d.x + d.vx * time) % 1f + 1f) % 1f * w
                val y = ((d.y + d.vy * time) % 1f + 1f) % 1f * h
                drawCircle(acc2.copy(alpha = .10f + .06f * sin(time * 2f + d.ph)), d.s * 2f, Offset(x, y))
            }
            if (live && comets.size < 1 && Random.nextFloat() < .0025f) comets += Comet(-20f, Random.nextFloat() * h * .5f, 2.4f + Random.nextFloat() * 2f, .7f + Random.nextFloat())
            val it = comets.iterator()
            while (it.hasNext()) {
                val c = it.next()
                if (live) { c.x += c.vx; c.y += c.vy; c.trail.addLast(Offset(c.x, c.y)); if (c.trail.size > 45) c.trail.removeFirst() }
                c.trail.forEachIndexed { i, o -> if (i > 0) { val f = i / c.trail.size.toFloat(); drawLine(Color(0xFFFFF2E4).copy(alpha = f * .6f), c.trail[i - 1], o, f * 2.2f) } }
                if (c.x > w + 60 || c.y > h + 60) it.remove()
            }
        }
    }
}

/** The nebula's three gas colours from the look's accents (owner's sliders: nebula shift -12, range 46). */
internal fun nebulaColors(acc: Color, acc2: Color): Triple<Color, Color, Color> {
    val h = FloatArray(3); android.graphics.Color.colorToHSV(acc.toArgbCompat(), h)
    fun hsl(hue: Float, s: Float, l: Float): Color {
        val hh = ((hue % 360f) + 360f) % 360f
        val c = (1 - kotlin.math.abs(2 * l - 1)) * s
        val x = c * (1 - kotlin.math.abs((hh / 60f) % 2 - 1)); val m = l - c / 2
        val (r, g, b) = when ((hh / 60).toInt()) { 0 -> Triple(c, x, 0f); 1 -> Triple(x, c, 0f); 2 -> Triple(0f, c, x); 3 -> Triple(0f, x, c); 4 -> Triple(x, 0f, c); else -> Triple(c, 0f, x) }
        return Color(r + m, g + m, b + m)
    }
    val base = h[0] - 12f
    return Triple(hsl(base, .78f, .5f), hsl(base - 21f, .7f, .22f), hsl(base + 46f, .6f, .56f))
}

private fun Color.toArgbCompat(): Int = android.graphics.Color.argb((alpha * 255).toInt(), (red * 255).toInt(), (green * 255).toInt(), (blue * 255).toInt())

/** The same nebula made on the CPU once (phones before Android 13), small, then smoothly scaled up. */
private fun cpuNebulaBitmap(bg: Color, acc: Color, acc2: Color): ImageBitmap {
    val w = 240; val h = 520
    val (c1, c2, c3) = nebulaColors(acc, acc2)
    val rnd = Random(7)
    val g = Array(64 * 64) { val a = rnd.nextFloat() * 6.2832f; floatArrayOf(cos(a), sin(a)) }
    fun gn(x: Float, y: Float): Float {
        val xi = kotlin.math.floor(x).toInt(); val yi = kotlin.math.floor(y).toInt(); val xf = x - xi; val yf = y - yi
        fun grad(ix: Int, iy: Int, dx: Float, dy: Float): Float { val v = g[(ix and 63) * 64 + (iy and 63)]; return v[0] * dx + v[1] * dy }
        fun fade(t: Float) = t * t * t * (t * (t * 6 - 15) + 10)
        val u = fade(xf); val v = fade(yf)
        val a = grad(xi, yi, xf, yf) + (grad(xi + 1, yi, xf - 1, yf) - grad(xi, yi, xf, yf)) * u
        val b = grad(xi, yi + 1, xf, yf - 1) + (grad(xi + 1, yi + 1, xf - 1, yf - 1) - grad(xi, yi + 1, xf, yf - 1)) * u
        return (a + (b - a) * v) * .5f + .5f
    }
    fun fbm(x0: Float, y0: Float): Float { var x = x0; var y = y0; var v = 0f; var a = .5f
        repeat(5) { v += a * gn(x, y); val nx = (.8f * x - .6f * y) * 2.02f + 1.7f; y = (.6f * x + .8f * y) * 2.02f + 9.2f; x = nx; a *= .5f }; return v }
    val px = IntArray(w * h)
    for (j in 0 until h) for (i in 0 until w) {
        val x = i / h.toFloat() * 2.2f; val y = j / h.toFloat() * 2.2f
        val qx = fbm(x, y); val qy = fbm(x + 5.2f, y + 1.3f)
        val f = fbm(x + 3f * qx, y + 3f * qy)
        val gas = ((f - .36f) / .54f).coerceIn(0f, 1f).let { it * it * (3 - 2 * it) }
        val t = (f * 1.6f - .3f).coerceIn(0f, 1f)
        var r = c2.red + (c1.red - c2.red) * t; var gg = c2.green + (c1.green - c2.green) * t; var b = c2.blue + (c1.blue - c2.blue) * t
        val k = (kotlin.math.sqrt(qx * qx + qy * qy) - .9f).coerceIn(0f, .8f)
        r += (c3.red - r) * k; gg += (c3.green - gg) * k; b += (c3.blue - b) * k
        val R = (bg.red * .7f + r * gas * 1.2f).coerceIn(0f, 1f); val G = (bg.green * .7f + gg * gas * 1.2f).coerceIn(0f, 1f); val B = (bg.blue * .7f + b * gas * 1.2f).coerceIn(0f, 1f)
        px[j * w + i] = android.graphics.Color.rgb((R * 255).toInt(), (G * 255).toInt(), (B * 255).toInt())
    }
    return android.graphics.Bitmap.createBitmap(px, w, h, android.graphics.Bitmap.Config.ARGB_8888).asImageBitmap()
}

private fun Int.px(): Float = this * android.content.res.Resources.getSystem().displayMetrics.density

private const val SPRITE = 32

/** A soft star dot (bright centre, a quarter-bright halo, clear edge) in one colour; drawn scaled with an alpha. */
private fun starSprite(c: Color): ImageBitmap {
    val b = android.graphics.Bitmap.createBitmap(SPRITE, SPRITE, android.graphics.Bitmap.Config.ARGB_8888)
    val argb = c.toArgbCompat()
    val rgb = argb and 0x00FFFFFF
    val p = android.graphics.Paint().apply {
        isAntiAlias = true
        shader = android.graphics.RadialGradient(SPRITE / 2f, SPRITE / 2f, SPRITE / 2f,
            intArrayOf(0xFF000000.toInt() or rgb, 0x40000000 or rgb, rgb), floatArrayOf(0f, .5f, 1f), android.graphics.Shader.TileMode.CLAMP)
    }
    android.graphics.Canvas(b).drawCircle(SPRITE / 2f, SPRITE / 2f, SPRITE / 2f, p)
    return b.asImageBitmap()
}


/** Idea 19 (2026-12-07): the phone's tilt, shared so tiles can float a little above the sky (read in graphicsLayer only,
 *  so a change redraws without recomposing). */
object Tilt {
    var x by mutableFloatStateOf(0f)
    var y by mutableFloatStateOf(0f)
}
