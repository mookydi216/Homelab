package dev.homelab

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.detectDragGestures
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.size
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.drawscope.rotate
import androidx.compose.ui.graphics.toArgb
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.wear.compose.material.Text
import kotlinx.coroutines.delay
import kotlin.math.PI
import kotlin.math.abs
import kotlin.math.cos
import kotlin.math.hypot
import kotlin.math.sin
import kotlin.math.sqrt
import kotlin.random.Random

private class P(var x: Float, var y: Float, var vx: Float = 0f, var vy: Float = 0f, var life: Float = 1f, val c: Color = Color.White, var r: Float = 3f)

private const val RAIN_MAX_DROPS = 250
private const val RAIN_MAX_SPLASHES = 80
private const val FIREWORKS_MAX_SPARKS = 500
private const val KALEIDO_MAX_POINTS = 100
private val KALEIDO_ROTATIONS = (0 until 8).map { k ->
    val a = k * PI / 4
    cos(a).toFloat() to sin(a).toFloat()
}

/** Calm screens share one cached background brush per size/colour set: no per-frame gradient objects. */
private var calmBgW = -1f
private var calmBgH = -1f
private var calmBgKey = 0L
private var calmBgBrush: Brush? = null
private fun calmVertical(w: Float, h: Float, top: Color, bottom: Color): Brush {
    val key = (top.toArgb().toLong() shl 32) or (bottom.toArgb().toLong() and 0xffff_ffffL)
    if (calmBgW != w || calmBgH != h || calmBgKey != key) {
        calmBgBrush = Brush.verticalGradient(listOf(top, bottom))
        calmBgW = w; calmBgH = h; calmBgKey = key
    }
    return calmBgBrush!!
}
private fun calmRadial(w: Float, h: Float, inner: Color, outer: Color, radius: Float): Brush {
    val key = (inner.toArgb().toLong() shl 32) or (outer.toArgb().toLong() and 0xffff_ffffL) xor radius.toRawBits().toLong()
    if (calmBgW != w || calmBgH != h || calmBgKey != key) {
        calmBgBrush = Brush.radialGradient(listOf(inner, outer), Offset(w / 2, h / 2), radius)
        calmBgW = w; calmBgH = h; calmBgKey = key
    }
    return calmBgBrush!!
}

/** A frame-driven particle world: [step] runs once per frame with the seconds since the last one. */
@Composable
private fun rememberStep(step: (Float) -> Unit): androidx.compose.runtime.IntState {
    val tick = remember { mutableIntStateOf(0) }
    LaunchedEffect(Unit) {
        var last = androidx.compose.runtime.withFrameNanos { it }
        while (true) androidx.compose.runtime.withFrameNanos { now -> step(((now - last) / 1e9f).coerceAtMost(0.05f)); last = now; tick.intValue++ }
    }
    return tick   // read it while drawing: read here, the whole screen is built again for every picture
}

// ------------------------------------------------------------------------------------------------ 1. Breathing guide
@Composable
fun BreatheCalm() {
    val ctx = LocalContext.current
    var phase by remember { mutableFloatStateOf(0f) }
    var cycle by remember { mutableFloatStateOf(10f) } // 40% in, 60% out
    var running by remember { mutableStateOf(true) }
    val inhale = phase < cycle * 0.4f
    val s = if (inhale) phase / (cycle * 0.4f) else 1f - (phase - cycle * 0.4f) / (cycle * 0.6f)
    rememberStep { dt ->
        if (running) {
            val before = phase < cycle * 0.4f
            phase = (phase + dt) % cycle
            val after = phase < cycle * 0.4f
            if (before != after) {
                buzz(ctx, if (after) 40 else 20)
                WatchSound.click()
            }
        }
    }
    KeepScreenOn()
    Box(
        Modifier.fillMaxSize()
            .crown {
                cycle = (cycle + it / 120f).coerceIn(6f, 18f)
                phase = phase % cycle
                WatchSound.click()
            }
            .pointerInput(Unit) { detectTapGestures { running = !running; WatchSound.click() } },
        contentAlignment = Alignment.Center
    ) {
        Canvas(Modifier.fillMaxSize()) {
            val r = size.minDimension * (0.16f + 0.24f * s)
            drawCircle(calmRadial(size.width, size.height, Color(0xFF4FC3F7), Color(0xFF1A237E), r), r)
            for (k in 1..3) drawCircle(Color(0x44B3E5FC), r + k * 9f, center, style = Stroke(1.5f))
            drawCircle(Color(0x22FFFFFF), r * 0.35f, center)
        }
        Column(horizontalAlignment = Alignment.CenterHorizontally) {
            Text(if (running) if (inhale) "Breathe in" else "Breathe out" else "Paused", fontSize = 15.sp, color = Color.White)
            Small("tap: pause · crown: pace")
        }
    }
}

// ------------------------------------------------------------------------------------------------ 2. Bubble wrap
@Composable
fun BubblesCalm() {
    val ctx = LocalContext.current
    val popped = remember { mutableStateListOf<Int>() }
    LaunchedEffect(popped.size) { if (popped.size == 25) { delay(600); popped.clear() } }
    Column(Modifier.fillMaxSize(), horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.Center) {
        for (r in 0 until 5) {
            Row(horizontalArrangement = Arrangement.spacedBy(3.dp)) {
                for (c in 0 until 5) {
                    val i = r * 5 + c
                    Cell(25, if (i in popped) Color(0xFF263040) else faded(Color(0xFF90CAF9), 0.75f), round = true,
                        modifier = Modifier.clickable(enabled = i !in popped) { popped += i; buzz(ctx, 25, 255) })
                }
            }
            Spacer(Modifier.height(3.dp))
        }
    }
}

// ------------------------------------------------------------------------------------------------ 3. Fidget spinner
@Composable
fun SpinnerCalm() {
    val ctx = LocalContext.current
    var angle by remember { mutableFloatStateOf(0f) }
    var speed by remember { mutableFloatStateOf(0f) }
    var lastClick by remember { mutableFloatStateOf(0f) }
    rememberStep { dt ->
        angle += speed * dt; speed *= (1f - 0.35f * dt)
        if (abs(speed) < 2f) speed = 0f
        if (abs(angle - lastClick) > 120f && abs(speed) > 60f) { lastClick = angle; buzz(ctx, 4, 60) }
    }
    Box(Modifier.fillMaxSize().crown { speed += it * 4f }.pointerInput(Unit) {
        detectDragGestures { c, d -> c.consume(); val r = c.position - Offset(size.width / 2f, size.height / 2f); speed += (r.x * d.y - r.y * d.x) / (r.getDistance() + 1f) * 6f }
    }) {
        Canvas(Modifier.fillMaxSize()) {
            rotate(angle) {
                val R = size.minDimension * 0.22f
                for (k in 0 until 3) {
                    val a = k * 2 * PI / 3
                    val p = center + Offset((cos(a) * R).toFloat(), (sin(a) * R).toFloat())
                    drawLine(Color(0xFF5C6BC0), center, p, 22f, StrokeCap.Round)
                    drawCircle(PALETTE[k], R * 0.42f, p)
                    drawCircle(Color(0xFF0B0E14), R * 0.2f, p)
                }
                drawCircle(Color(0xFFB0BEC5), R * 0.3f, center)
            }
        }
        Box(Modifier.fillMaxSize(), contentAlignment = Alignment.BottomCenter) { Small("${(abs(speed) / 6).toInt()} rpm") }
    }
}

// ------------------------------------------------------------------------------------------------ 4. Sand (tilt)
@Composable
fun SandCalm() {
    val tilt by rememberTilt()
    var touch by remember { mutableStateOf<Offset?>(null) }
    val grains = remember { List(260) { P(Random.nextFloat() * 0.6f + 0.2f, Random.nextFloat() * 0.3f + 0.6f, c = faded(Color(0xFFE0B26A), 0.7f + Random.nextFloat() * 0.3f)) } }
    val tick = rememberStep { dt ->
        val tx = touch?.let { (it.x - 0.5f) * 2f } ?: tilt.x
        val ty = touch?.let { (it.y - 0.5f) * 2f } ?: tilt.y
        grains.forEach { g ->
            g.vx = (g.vx + tx * dt * 1.5f) * 0.9f; g.vy = (g.vy + ty * dt * 1.5f) * 0.9f
            g.x += g.vx * dt * 3f + (Random.nextFloat() - 0.5f) * 0.002f; g.y += g.vy * dt * 3f
            val dx = g.x - 0.5f; val dy = g.y - 0.5f; val d = hypot(dx, dy)
            if (d > 0.42f) { g.x = 0.5f + dx / d * 0.42f; g.y = 0.5f + dy / d * 0.42f; g.vx *= -0.2f; g.vy *= -0.2f }
        }
    }
    Canvas(Modifier.fillMaxSize().pointerInput(Unit) {
        detectDragGestures(
            onDragStart = { touch = Offset(it.x / size.width, it.y / size.height); WatchSound.click() },
            onDragEnd = { touch = null }
        ) { c, _ -> c.consume(); touch = Offset(c.position.x / size.width, c.position.y / size.height) }
    }) {
        tick.intValue
        drawCircle(Color(0xFF151B26), size.minDimension * 0.45f, center)
        grains.forEach { drawCircle(it.c, 3.2f, Offset(it.x * size.width, it.y * size.height)) }
        touch?.let { drawCircle(Color(0x44FFFFFF), 12f, Offset(it.x * size.width, it.y * size.height)) }
    }
}

// ------------------------------------------------------------------------------------------------ 5. Lava lamp
@Composable
fun LavaCalm() {
    val ctx = LocalContext.current
    val t by rememberClock()
    var speed by remember { mutableFloatStateOf(1f) }
    val drops = remember { mutableStateListOf<P>() }
    rememberStep { dt ->
        drops.forEach { d -> d.y -= dt * 0.05f * speed; d.life -= dt * 0.35f }
        drops.removeAll { it.life <= 0f }
    }
    KeepScreenOn()
    Box(
        Modifier.fillMaxSize()
            .crown {
                speed = (speed + it / 500f).coerceIn(0.2f, 3f)
                WatchSound.click()
            }
            .pointerInput(Unit) {
                detectTapGestures(onDoubleTap = { drops.clear() }) { p ->
                    drops += P(p.x / size.width, p.y / size.height, vy = -0.04f, life = 1f, c = PALETTE.random(), r = 6f + Random.nextFloat() * 8f)
                    buzz(ctx, 12, 80)
                    WatchSound.click()
                }
            }
    ) {
        Canvas(Modifier.fillMaxSize()) {
            val tt = t * speed
            drawRect(calmVertical(size.width, size.height, Color(0xFF2A0A3A), Color(0xFF4A0E2E)))
            for (k in 0 until 7) {
                val y = (0.5f + 0.42f * sin(tt * (0.11f + k * 0.017f) + k * 1.7f)) * size.height
                val x = (0.5f + 0.25f * sin(tt * (0.07f + k * 0.011f) + k)) * size.width
                val r = size.minDimension * (0.09f + 0.05f * sin(tt * 0.3f + k))
                val at = Offset(x, y)
                drawCircle(Brush.radialGradient(listOf(Color(0xFFFF7043), faded(Color(0xFFFF7043), 0f)), at, r * 1.6f), r * 1.6f, at)
                drawCircle(Color(0x44FFAB91), r * 1.9f, at, style = Stroke(1.5f))
            }
            drops.forEach { d ->
                val at = Offset(d.x * size.width, d.y * size.height)
                drawCircle(Brush.radialGradient(listOf(faded(d.c, d.life), Color.Transparent), at, d.r * 3f), d.r * 3f, at)
                drawCircle(faded(Color.White, d.life * 0.5f), d.r * 0.3f, at)
            }
        }
        Box(Modifier.fillMaxSize(), contentAlignment = Alignment.BottomCenter) { Small("tap: add wax · crown: speed") }
    }
}

// ------------------------------------------------------------------------------------------------ 6. Rain on glass
@Composable
fun RainCalm() {
    val ctx = LocalContext.current
    val drops = remember { mutableStateListOf<P>() }
    val splashes = remember { mutableStateListOf<P>() }
    var density by remember { mutableFloatStateOf(12f) }
    var spawn by remember { mutableFloatStateOf(0f) }
    fun addDrop(d: P) { while (drops.size >= RAIN_MAX_DROPS) drops.removeAt(0); drops += d }
    fun addSplash(s: P) { while (splashes.size >= RAIN_MAX_SPLASHES) splashes.removeAt(0); splashes += s }
    val tick = rememberStep { dt ->
        // Time-based accumulator: a steady spawn rate at any frame rate, with bounded pools.
        spawn += dt * density
        while (spawn >= 1f) {
            spawn -= 1f
            addDrop(P(Random.nextFloat(), -0.05f, vy = 0.02f + Random.nextFloat() * 0.05f, r = 2f + Random.nextFloat() * 4f))
        }
        drops.forEach { d -> d.y += d.vy * dt * (1f + d.r / 3f); if (Random.nextFloat() < dt * 2) d.vy *= 2.4f; d.x += (Random.nextFloat() - 0.5f) * 0.002f }
        drops.removeAll { it.y > 1.1f }
        splashes.forEach { s -> s.life -= dt * 0.8f; s.r += dt * 24f }
        splashes.removeAll { it.life <= 0f }
    }
    KeepScreenOn()
    Box(
        Modifier.fillMaxSize()
            .crown {
                density = (density + it / 80f).coerceIn(2f, 40f)
                WatchSound.click()
            }
            .pointerInput(Unit) {
                detectTapGestures { p ->
                    val at = Offset(p.x / size.width, p.y / size.height)
                    repeat(4) { addDrop(P(at.x + (Random.nextFloat() - 0.5f) * 0.08f, at.y, vy = 0.05f + Random.nextFloat() * 0.06f, r = 3f + Random.nextFloat() * 4f)) }
                    addSplash(P(at.x, at.y, life = 1f, c = Color(0xFFB3E5FC), r = 3f))
                    buzz(ctx, 15, 70)
                    WatchSound.click()
                }
            }
            .pointerInput(Unit) {
                detectDragGestures { c, _ ->
                    c.consume()
                    val at = Offset(c.position.x / size.width, c.position.y / size.height)
                    drops.removeAll { hypot(it.x - at.x, it.y - at.y) < 0.07f }
                    addSplash(P(at.x, at.y, life = 0.7f, c = Color(0xFFE1F5FE), r = 2f))
                }
            }
    ) {
        Canvas(Modifier.fillMaxSize()) {
            tick.intValue
            drawRect(calmVertical(size.width, size.height, Color(0xFF1B2838), Color(0xFF0E1621)))
            drops.forEach { d ->
                val p = Offset(d.x * size.width, d.y * size.height)
                drawLine(Color(0x55B3E5FC), p - Offset(0f, d.r * 6), p, d.r * 0.6f, StrokeCap.Round)
                drawCircle(Color(0xAAE1F5FE), d.r, p)
            }
            splashes.forEach { s ->
                val at = Offset(s.x * size.width, s.y * size.height)
                drawCircle(faded(s.c, s.life * 0.5f), s.r, at, style = Stroke(1.5f))
            }
        }
        Box(Modifier.fillMaxSize(), contentAlignment = Alignment.BottomCenter) { Small("tap: rain · drag: wipe · crown: density") }
    }
}

// ------------------------------------------------------------------------------------------------ 7. Zen garden
@Composable
fun ZenCalm() {
    val strokes = remember { mutableStateListOf<List<Offset>>() }
    var cur by remember { mutableStateOf<List<Offset>>(emptyList()) }
    Canvas(Modifier.fillMaxSize().pointerInput(Unit) {
        detectTapGestures(onDoubleTap = { strokes.clear() })
    }.pointerInput(Unit) {
        detectDragGestures(onDragStart = { cur = listOf(it) }, onDragEnd = { strokes += cur; cur = emptyList() }) { c, _ -> c.consume(); cur = cur + c.position }
    }) {
        drawRect(Color(0xFFD7C7A3))
        for (k in 0 until 14) drawLine(Color(0xFFC9B68D), Offset(0f, k * size.height / 14), Offset(size.width, k * size.height / 14), 2f)
        drawCircle(Color(0xFF6D6A63), size.minDimension * 0.07f, Offset(size.width * 0.68f, size.height * 0.36f))
        (strokes + listOf(cur)).forEach { s ->
            if (s.size > 1) for (off in listOf(-6f, 0f, 6f)) {
                val path = Path().apply { moveTo(s[0].x + off, s[0].y + off); s.drop(1).forEach { lineTo(it.x + off, it.y + off) } }
                drawPath(path, Color(0xFFAE9A6E), style = Stroke(3f, cap = StrokeCap.Round))
            }
        }
    }
}

// ------------------------------------------------------------------------------------------------ 8. Pendulum wave
@Composable
fun PendulumCalm() {
    var phase by remember { mutableFloatStateOf(0f) }
    var speed by remember { mutableFloatStateOf(1f) }
    var count by remember { mutableIntStateOf(12) }
    rememberStep { dt -> phase += dt * speed }
    KeepScreenOn()
    Box(
        Modifier.fillMaxSize()
            .crown {
                speed = (speed + it / 400f).coerceIn(0.1f, 3f)
                WatchSound.click()
            }
            .pointerInput(Unit) {
                detectTapGestures(
                    onDoubleTap = {
                        count = if (count >= 16) 8 else count + 4
                        WatchSound.reset()
                    }
                ) {
                    phase = 0f
                    WatchSound.click()
                }
            }
    ) {
        Canvas(Modifier.fillMaxSize()) {
            val pivot = Offset(size.width / 2, size.height * 0.12f)
            for (k in 0 until count) {
                val period = 60f / (30 + k)
                val a = 0.5f * sin(2 * PI.toFloat() * phase / period)
                val aPrev = 0.5f * sin(2 * PI.toFloat() * (phase - 0.06f) / period)
                val len = size.height * (0.32f + k * 0.03f)
                val bob = pivot + Offset(sin(a) * len, cos(a) * len)
                val trail = pivot + Offset(sin(aPrev) * len, cos(aPrev) * len)
                drawLine(Color(0x33FFFFFF), pivot, trail, 1f)
                drawLine(Color(0x88FFFFFF), trail, bob, 2f)
                drawCircle(Brush.radialGradient(listOf(faded(PALETTE[k % PALETTE.size], 0.5f), Color.Transparent), bob, 24f), 24f, bob)
                drawCircle(PALETTE[k % PALETTE.size], 7f, bob)
            }
        }
        Box(Modifier.fillMaxSize(), contentAlignment = Alignment.BottomCenter) { Small("tap: restart · double tap: count · crown: speed") }
    }
}

// ------------------------------------------------------------------------------------------------ 9. Starfield
@Composable
fun StarsCalm() {
    var speed by remember { mutableFloatStateOf(0.4f) }
    val stars = remember { List(160) { floatArrayOf(Random.nextFloat() * 2 - 1, Random.nextFloat() * 2 - 1, Random.nextFloat()) } }
    val tick = rememberStep { dt -> stars.forEach { s -> s[2] -= dt * speed; if (s[2] <= 0.02f) { s[0] = Random.nextFloat() * 2 - 1; s[1] = Random.nextFloat() * 2 - 1; s[2] = 1f } } }
    KeepScreenOn()
    Canvas(Modifier.fillMaxSize().crown { speed = (speed + it / 400f).coerceIn(0.05f, 2.5f) }) {
        tick.intValue
        stars.forEach { s ->
            val p = center + Offset(s[0] / s[2] * size.width * 0.25f, s[1] / s[2] * size.height * 0.25f)
            drawCircle(faded(Color.White, (1f - s[2]).coerceIn(0.1f, 1f)), (1f - s[2]) * 3.5f + 0.5f, p)
        }
    }
}

// ------------------------------------------------------------------------------------------------ 10. Particle swirl
@Composable
fun SwirlCalm() {
    var touch by remember { mutableStateOf<Offset?>(null) }
    val ps = remember { List(220) { P(Random.nextFloat(), Random.nextFloat(), c = PALETTE[it % PALETTE.size]) } }
    val tick = rememberStep { dt ->
        val target = touch
        ps.forEach { p ->
            if (target != null) {
                val dx = target.x - p.x; val dy = target.y - p.y; val d = hypot(dx, dy) + 0.02f
                p.vx += (dx / d * 0.9f - dy / d * 1.4f) * dt; p.vy += (dy / d * 0.9f + dx / d * 1.4f) * dt
            }
            p.vx *= 0.97f; p.vy *= 0.97f; p.x = (p.x + p.vx * dt + 1f) % 1f; p.y = (p.y + p.vy * dt + 1f) % 1f
        }
    }
    Canvas(Modifier.fillMaxSize().pointerInput(Unit) {
        detectDragGestures(onDragStart = { touch = Offset(it.x / size.width, it.y / size.height) }, onDragEnd = { touch = null }) { c, _ ->
            c.consume(); touch = Offset(c.position.x / size.width, c.position.y / size.height)
        }
    }) {
        tick.intValue
        ps.forEach { drawCircle(faded(it.c, 0.8f), 2.6f, Offset(it.x * size.width, it.y * size.height)) }
    }
}

// ------------------------------------------------------------------------------------------------ 11. Fireflies
@Composable
fun FirefliesCalm() {
    var touch by remember { mutableStateOf<Offset?>(null) }
    val t by rememberClock()
    val flies = remember { List(26) { P(Random.nextFloat(), Random.nextFloat(), life = Random.nextFloat() * 6f) } }
    val tick = rememberStep { dt ->
        flies.forEach { f ->
            f.vx += (Random.nextFloat() - 0.5f) * dt * 0.6f; f.vy += (Random.nextFloat() - 0.5f) * dt * 0.6f
            touch?.let { g -> f.vx += (g.x - f.x) * dt * 0.8f; f.vy += (g.y - f.y) * dt * 0.8f }
            f.vx *= 0.96f; f.vy *= 0.96f; f.x = (f.x + f.vx * dt).coerceIn(0f, 1f); f.y = (f.y + f.vy * dt).coerceIn(0f, 1f)
        }
    }
    KeepScreenOn()
    Canvas(Modifier.fillMaxSize().pointerInput(Unit) {
        detectDragGestures(onDragStart = { touch = Offset(it.x / size.width, it.y / size.height) }, onDragEnd = { touch = null }) { c, _ ->
            c.consume(); touch = Offset(c.position.x / size.width, c.position.y / size.height)
        }
    }) {
        tick.intValue
        drawRect(calmVertical(size.width, size.height, Color(0xFF07101F), Color(0xFF0D1F14)))
        flies.forEach { f ->
            val glow = (0.5f + 0.5f * sin(t * 2.2f + f.life)).coerceIn(0f, 1f)
            val p = Offset(f.x * size.width, f.y * size.height)
            drawCircle(Brush.radialGradient(listOf(faded(Color(0xFFDCE775), glow), Color.Transparent), p, 18f), 18f, p)
            drawCircle(faded(Color(0xFFF0F4C3), glow), 2.5f, p)
        }
    }
}

// ------------------------------------------------------------------------------------------------ 12. Ripple pond
@Composable
fun PondCalm() {
    val ctx = LocalContext.current
    val t by rememberClock()
    val rings = remember { mutableStateListOf<Triple<Offset, Float, Color>>() }
    Canvas(Modifier.fillMaxSize().pointerInput(Unit) {
        detectTapGestures { rings += Triple(it, t, PALETTE[rings.size % PALETTE.size]); buzz(ctx, 12, 80); if (rings.size > 14) rings.removeAt(0) }
    }) {
        drawRect(calmRadial(size.width, size.height, Color(0xFF0D3B4F), Color(0xFF06202B), size.minDimension))
        rings.forEach { (p, born, c) ->
            val age = t - born
            if (age < 4f) for (k in 0 until 3) {
                val r = (age - k * 0.3f) * size.minDimension * 0.22f
                if (r > 0) drawCircle(faded(c, (1f - age / 4f) * 0.7f), r, p, style = Stroke(2.5f))
            }
        }
    }
}

// ------------------------------------------------------------------------------------------------ 13. Clicky switches
@Composable
fun TogglesCalm() {
    val ctx = LocalContext.current
    val on = remember { mutableStateListOf(*Array(8) { false }) }
    Column(Modifier.fillMaxSize(), horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.Center) {
        for (r in 0 until 4) {
            Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                for (c in 0 until 2) {
                    val i = r * 2 + c
                    Box(Modifier.clickable { on[i] = !on[i]; buzz(ctx, if (on[i]) 22 else 12, 255) }) {
                        Canvas(Modifier.size(52.dp, 28.dp)) {
                            drawRoundRect(if (on[i]) Accent else Color(0xFF2A3344), cornerRadius = androidx.compose.ui.geometry.CornerRadius(size.height / 2))
                            drawCircle(Color.White, size.height * 0.38f, Offset(if (on[i]) size.width - size.height / 2 else size.height / 2, size.height / 2))
                        }
                    }
                }
            }
            Spacer(Modifier.height(8.dp))
        }
    }
}

// ------------------------------------------------------------------------------------------------ 14. Colour twist
@Composable
fun TwistCalm() {
    val ctx = LocalContext.current
    fun solvedGrid() = List(16) { i -> (i / 8) * 2 + (i % 4) / 2 }
    fun rotate(g: List<Int>, r: Int, c: Int): List<Int> {
        val m = g.toMutableList(); val a = r * 4 + c; val b = a + 1; val d = a + 4; val e = a + 5
        m[b] = g[a]; m[e] = g[b]; m[d] = g[e]; m[a] = g[d]; return m
    }
    fun mixed(): List<Int> { var g = solvedGrid(); repeat(30) { g = rotate(g, Random.nextInt(3), Random.nextInt(3)) }; return g }
    var grid by remember { mutableStateOf(mixed()) }
    var turns by remember { mutableIntStateOf(0) }
    val done = grid == solvedGrid()
    Column(Modifier.fillMaxSize(), horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.Center) {
        Small(if (done) "Sorted in $turns turns · tap to mix" else "Tap a tile: it and the 3 to its lower-right turn", if (done) Accent else Dim)
        Spacer(Modifier.height(4.dp))
        for (r in 0 until 4) {
            Row(horizontalArrangement = Arrangement.spacedBy(3.dp)) {
                for (c in 0 until 4) Cell(28, PALETTE[grid[r * 4 + c]], modifier = Modifier.clickable {
                    if (done) { grid = mixed(); turns = 0; return@clickable }
                    grid = rotate(grid, r.coerceAtMost(2), c.coerceAtMost(2)); turns++; buzz(ctx, 10)
                })
            }
            Spacer(Modifier.height(3.dp))
        }
    }
}

// ------------------------------------------------------------------------------------------------ 15. Focus timer
@Composable
fun FocusCalm() {
    val ctx = LocalContext.current
    var work by remember { mutableIntStateOf(25) }
    var endAt by remember { mutableLongStateOf(0L) }
    var resting by remember { mutableStateOf(false) }
    var now by remember { mutableLongStateOf(System.currentTimeMillis()) }
    LaunchedEffect(endAt) {
        while (endAt > 0) {
            now = System.currentTimeMillis()
            if (now >= endAt) {
                buzz(ctx, 600); resting = !resting
                endAt = System.currentTimeMillis() + (if (resting) 5 else work) * 60_000L
            }
            delay(500)
        }
    }
    KeepScreenOn(endAt > 0)
    val left = ((endAt - now) / 1000).coerceAtLeast(0)
    Column(Modifier.fillMaxSize().crown { if (endAt == 0L) work = (work + if (it > 0) 1 else -1).coerceIn(5, 90) },
        horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.Center) {
        if (endAt == 0L) {
            Text("$work min", fontSize = 28.sp, fontWeight = FontWeight.Bold, color = Color.White)
            Small("focus, then 5 min rest · crown changes it")
            Spacer(Modifier.height(8.dp))
            Cell(70, Accent, round = true, modifier = Modifier.clickable { resting = false; endAt = System.currentTimeMillis() + work * 60_000L }) { Text("Start", color = Color.Black) }
        } else {
            Small(if (resting) "Rest" else "Focus", Accent)
            Text("%d:%02d".format(left / 60, left % 60), fontSize = 34.sp, fontWeight = FontWeight.Bold, color = Color.White)
            Spacer(Modifier.height(8.dp))
            Cell(60, Color(0xFF37474F), round = true, modifier = Modifier.clickable { endAt = 0L }) { Text("Stop", color = Color.White) }
        }
    }
}

// ------------------------------------------------------------------------------------------------ 16. Counting beads
@Composable
fun BeadsCalm() {
    val ctx = LocalContext.current
    var count by remember { mutableIntStateOf(0) }
    var acc by remember { mutableFloatStateOf(0f) }
    var anim by remember { mutableFloatStateOf(0f) }
    fun next() { count++; anim = 1f; buzz(ctx, if (count % 27 == 0) 60 else 14, 200) }
    val tick = rememberStep { dt -> anim = (anim - dt * 4f).coerceAtLeast(0f) }
    Box(Modifier.fillMaxSize().crown { acc += it; if (abs(acc) > 30) { next(); acc = 0f } }.clickable { next() }) {
        Canvas(Modifier.fillMaxSize()) {
            tick.intValue
            val R = size.minDimension * 0.36f
            for (k in 0 until 27) {
                val a = (k + anim) / 27f * 2 * PI - PI / 2
                drawCircle(if (k == 0) Color(0xFFFFCA28) else Color(0xFF8D6E63), if (k == 0) 9f else 7f,
                    center + Offset((cos(a) * R).toFloat(), (sin(a) * R).toFloat()))
            }
        }
        Centered { Text("$count", fontSize = 30.sp, fontWeight = FontWeight.Bold, color = Color.White) }
    }
}

// ------------------------------------------------------------------------------------------------ 17. Kaleidoscope
@Composable
fun KaleidoCalm() {
    val pts = remember { mutableStateListOf<Pair<Offset, Color>>() }
    var hue by remember { mutableFloatStateOf(0f) }
    Canvas(Modifier.fillMaxSize().pointerInput(Unit) {
        detectTapGestures(onDoubleTap = { pts.clear() })
    }.pointerInput(Unit) {
        detectDragGestures { c, _ ->
            c.consume(); hue = (hue + 2f) % 360f
            pts += (c.position - Offset(size.width / 2f, size.height / 2f)) to Color.hsv(hue, 0.7f, 1f)
            if (pts.size > KALEIDO_MAX_POINTS) pts.removeAt(0)
        }
    }) {
        pts.forEach { (p, c) ->
            val fadedC = faded(c, 0.8f)
            KALEIDO_ROTATIONS.forEach { (cs, sn) ->
                val qx = p.x * cs - p.y * sn
                val qy = p.x * sn + p.y * cs
                drawCircle(fadedC, 3.5f, center + Offset(qx, qy))
                drawCircle(fadedC, 3.5f, center + Offset(qx, -qy))
            }
        }
    }
    if (pts.isEmpty()) Centered { Small("Draw with your finger\ndouble tap clears") }
}

// ------------------------------------------------------------------------------------------------ 18. Gravity balls
@Composable
fun BallsCalm() {
    val ctx = LocalContext.current
    val tilt by rememberTilt()
    var touch by remember { mutableStateOf<Offset?>(null) }
    val balls = remember { List(7) { P(0.5f + (Random.nextFloat() - 0.5f) * 0.3f, 0.5f + (Random.nextFloat() - 0.5f) * 0.3f, c = PALETTE[it % PALETTE.size], r = 0.05f + Random.nextFloat() * 0.03f) } }
    val tick = rememberStep { dt ->
        val tx = touch?.let { (it.x - 0.5f) * 2f } ?: tilt.x
        val ty = touch?.let { (it.y - 0.5f) * 2f } ?: tilt.y
        balls.forEach { b ->
            b.vx += tx * dt * 1.2f; b.vy += ty * dt * 1.2f; b.vx *= 0.995f; b.vy *= 0.995f
            b.x += b.vx * dt; b.y += b.vy * dt
            val dx = b.x - 0.5f; val dy = b.y - 0.5f; val d = sqrt(dx * dx + dy * dy); val lim = 0.45f - b.r
            if (d > lim) {
                val nx = dx / d; val ny = dy / d; val dot = b.vx * nx + b.vy * ny
                if (dot > 0.15f) { buzz(ctx, 8, 60); WatchSound.click() }
                if (dot > 0) { b.vx -= 1.7f * dot * nx; b.vy -= 1.7f * dot * ny }
                b.x = 0.5f + nx * lim; b.y = 0.5f + ny * lim
            }
        }
    }
    Canvas(Modifier.fillMaxSize().pointerInput(Unit) {
        detectDragGestures(
            onDragStart = { touch = Offset(it.x / size.width, it.y / size.height); WatchSound.click() },
            onDragEnd = { touch = null }
        ) { c, _ -> c.consume(); touch = Offset(c.position.x / size.width, c.position.y / size.height) }
    }) {
        tick.intValue
        drawCircle(Color(0xFF151B26), size.minDimension * 0.45f, center)
        balls.forEach { b -> drawCircle(b.c, b.r * size.minDimension, Offset(b.x * size.width, b.y * size.height)) }
        touch?.let { drawCircle(Color(0x44FFFFFF), 12f, Offset(it.x * size.width, it.y * size.height)) }
    }
}

// ------------------------------------------------------------------------------------------------ 19. Fireworks
@Composable
fun FireworksCalm() {
    val ctx = LocalContext.current
    val sparks = remember { mutableStateListOf<P>() }
    val tick = rememberStep { dt ->
        sparks.forEach { s -> s.vy += dt * 0.25f; s.x += s.vx * dt; s.y += s.vy * dt; s.life -= dt * 0.6f }
        sparks.removeAll { it.life <= 0f }
    }
    Canvas(Modifier.fillMaxSize().pointerInput(Unit) {
        detectTapGestures { p ->
            buzz(ctx, 30, 120)
            val c = PALETTE.random()
            repeat(60) {
                val a = Random.nextFloat() * 2 * PI.toFloat(); val v = 0.1f + Random.nextFloat() * 0.25f
                sparks += P(p.x / size.width, p.y / size.height, cos(a) * v, sin(a) * v, c = if (Random.nextInt(5) == 0) Color.White else c)
            }
            // Cap the spark pool so enthusiastic tapping cannot grow the draw list without bound.
            while (sparks.size > FIREWORKS_MAX_SPARKS) sparks.removeAt(0)
        }
    }) {
        tick.intValue
        sparks.forEach { s -> drawCircle(faded(s.c, s.life), 2.5f, Offset(s.x * size.width, s.y * size.height)) }
    }
    if (sparks.isEmpty()) Centered { Small("Tap the sky") }
}

// ------------------------------------------------------------------------------------------------ 20. Box breathing + 5-4-3-2-1
@Composable
fun GroundCalm() {
    val ctx = LocalContext.current
    var mode by remember { mutableStateOf("") }
    var step by remember { mutableIntStateOf(0) }
    val t by rememberClock()
    var started by remember { mutableFloatStateOf(0f) }
    val senses = listOf("5 things you can SEE", "4 things you can TOUCH", "3 things you can HEAR", "2 things you can SMELL",
        "1 thing you can TASTE", "Well done. Breathe out slowly.")
    when (mode) {
        "" -> Column(Modifier.fillMaxSize(), horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.Center) {
            Cell(120, Color(0xFF283593), modifier = Modifier.clickable { mode = "box"; started = t }) {
                Text("Box breathing\n4·4·4·4", color = Color.White, fontSize = 13.sp, textAlign = TextAlign.Center)
            }
            Spacer(Modifier.height(6.dp))
            Cell(120, Color(0xFF2E7D32), modifier = Modifier.clickable { mode = "senses"; step = 0 }.height(44.dp)) {
                Text("5-4-3-2-1", color = Color.White, fontSize = 13.sp)
            }
        }
        "box" -> {
            KeepScreenOn()
            val e = t - started; val side = ((e / 4f).toInt()) % 4; val f = (e % 4f) / 4f
            var lastSide by remember { mutableIntStateOf(-1) }
            if (side != lastSide) { lastSide = side; buzz(ctx, 30) }
            Box(Modifier.fillMaxSize().clickable { mode = "" }, contentAlignment = Alignment.Center) {
                Canvas(Modifier.fillMaxSize()) {
                    val s = size.minDimension * 0.5f; val tl = center - Offset(s / 2, s / 2)
                    drawRect(Color(0x553949AB), tl, Size(s, s), style = Stroke(4f))
                    val corners = listOf(tl, tl + Offset(s, 0f), tl + Offset(s, s), tl + Offset(0f, s))
                    val a = corners[side]; val b = corners[(side + 1) % 4]
                    drawCircle(Color(0xFF90CAF9), 9f, a + (b - a) * f)
                }
                Text(listOf("In", "Hold", "Out", "Hold")[side], fontSize = 16.sp, color = Color.White)
            }
        }
        else -> Box(Modifier.fillMaxSize().clickable { if (step < senses.size - 1) { step++; buzz(ctx, 20) } else mode = "" }, contentAlignment = Alignment.Center) {
            Column(horizontalAlignment = Alignment.CenterHorizontally) {
                Text(senses[step], fontSize = 16.sp, color = Color.White, textAlign = TextAlign.Center)
                Spacer(Modifier.height(6.dp))
                Small(if (step < senses.size - 1) "Name them, then tap" else "Tap to finish")
            }
        }
    }
}
