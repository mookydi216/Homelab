package dev.homelab

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.gestures.detectDragGestures
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.withFrameNanos
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.toArgb
import androidx.compose.ui.graphics.drawscope.DrawScope
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.input.pointer.pointerInput
import kotlin.math.PI
import kotlin.math.abs
import kotlin.math.atan2
import kotlin.math.cos
import kotlin.math.hypot
import kotlin.math.max
import kotlin.math.min
import kotlin.math.sin
import kotlin.math.sqrt
import kotlin.math.roundToInt
import kotlin.random.Random

/**
 * Interactive simulations and antistress toys for the watch (owner request 2026-11-24).
 *
 * All pieces live behind one small frame-driven engine: every simulation keeps its own state, gets a
 * touch/drag pointer and a reset signal, and draws into the same Compose Canvas. The Physarum piece is
 * a CPU port of nicoptere/physarum (agents sense three trail sensors, turn, step and deposit; the trail
 * map diffuses and decays). The other ideas came from the interactive canvas collections listed in the
 * changelog. Nothing here needs the phone or the server.
 */
enum class SimKind(val label: String, val hint: String) {
    PHYSARUM("Physarum slime", "Drag to feed the slime mold"),
    BOIDS("Boids flock", "Drag to attract the flock"),
    BLACKHOLE("Black hole", "Tap to fire jets"),
    CHLADNI("Chladni plate", "Drag to change the pattern"),
    CLOTH("Cloth", "Drag the fabric"),
    DOG("Dog", "Tap to call · it sits when near"),
    FISHPOND("Fish pond", "Drag to scatter the fish"),
    GALAXY("Galaxy", "Drag to stir the stars"),
    GRASS("Grass & wind", "Drag to push the meadow"),
    LENSING("Gravity lens", "Drag the lens over stars"),
    BALLOON("Hot air balloon", "Tap the burner"),
    LIGHTNING("Lightning", "Tap for a new strike"),
    LORENZ("Lorenz attractor", "Drag to nudge"),
    MAGNET("Bar magnet", "Drag the magnet"),
    HORSESHOE("Horseshoe magnet", "Drag the magnet"),
    METEOR("Meteor shower", "Tap to launch one"),
    MURMURATION("Murmuration", "Drag through the flock"),
    NEURONS("Neurons", "Tap to start a signal"),
    NEWTON("Newton's cradle", "Drag a ball and let go"),
    ROPE("Pendulum chain", "Drag the end and fling"),
    SHEEPDOG("Sheepdog", "You are the dog"),
    SNAKEBOT("Segmented snake", "Move your finger"),
    SNOWFLAKE("Snowflakes", "Drag · tap to clear drifts"),
    SOLAR("Solar system", "Drag to speed up time"),
    SUBMARINE("Submarine", "Drive it with your finger"),
    SUNFLOWER("Sun plants", "Your finger is the sun"),
    WATERBOX("Water box", "Drag to slosh the water"),
    RIPPLEFIELD("Water surface", "Drag to make waves"),
    AUTUMN("Autumn leaves", "Tap for a gust"),
    BALLPIT("Ball pit", "Shove the balls"),
    BUBBLESIM("Bubbles", "Pop and swirl them"),
    ZENSAND("Zen sand", "Pour and sweep grains"),
    AURORA("Aurora", "Drag the light ribbons"),
    CODERAIN("Code rain", "Drag through the columns"),
    INK("Ink in water", "Drag to paint"),
    WORMHOLE("Wormhole", "Drag to bend the tunnel"),
    ALGAE("Bioluminescence", "Stir the glowing pool"),
    DNA("DNA helix", "Drag to twist"),
    PLASMA("Plasma", "Arcs follow your finger"),
    DOUBLEPENDULUM("Double pendulum", "Tap to kick"),
    NBODY("N-body waltz", "Tap to reseed"),
    STRANGE("Strange attractor", "Drag to spin"),
    JELLY("Jelly", "Poke the soft body"),
}

val PLAY_SIMS: List<PlayItem> = SimKind.values().map { PlayItem(it.name.lowercase(), it.label, it.hint) }

private fun rnd() = Random.nextFloat()
private fun wrap1(v: Float): Float = (v % 1f + 1f) % 1f

private const val BLACKHOLE_MAX = 400
private val PHYSARUM_COLOR = Color(0xFF52D6A0)
private val JET_COLOR = Color(0xFFFFAB91)

/** Neighbour indices for the rope/cloth constraint pass; -1 means "no neighbour" (no list allocation). */
internal fun ropeLeftIndex(kind: SimKind, i: Int): Int =
    if (kind == SimKind.CLOTH && i % 11 != 0 && i > 0) i - 1 else -1

internal fun ropeUpIndex(kind: SimKind, i: Int, start: Int): Int =
    if (kind == SimKind.CLOTH && i >= 11) i - 11 else if (i > start) i - 1 else -1

/** One constraint, applied to p and (unless pinned) q; no temporary lists or copies. */
private fun constrainRope(list: MutableList<A>, p: A, qi: Int, start: Int, target: Float) {
    val q = list[qi]
    val dx = q.x - p.x; val dy = q.y - p.y
    val d = max(0.001f, hypot(dx, dy))
    val diff = (d - target) * 0.5f
    if (qi >= start) { q.x -= dx / d * diff; q.y -= dy / d * diff }
    p.x += dx / d * diff; p.y += dy / d * diff
}

/** 17-step alpha palette per base colour: a few dozen Colors total instead of thousands per frame. */
private val alphaPalettes = HashMap<Int, Array<Color>>()
internal fun faded(base: Color, alpha: Float): Color {
    val bucket = (alpha.coerceIn(0f, 1f) * 16f).roundToInt()
    val palette = alphaPalettes.getOrPut(base.toArgb()) { Array(17) { base.copy(alpha = it / 16f) } }
    return palette[bucket]
}

private class A(
    var x: Float, var y: Float, var vx: Float = 0f, var vy: Float = 0f,
    var a: Float = 0f, var life: Float = 1f, var size: Float = 3f, var c: Color = Color.White,
)

private class SimState(val kind: SimKind) {
    var t = 0f
    val ps = mutableListOf<A>()
    val nodes = mutableListOf<A>()
    val lines = mutableListOf<FloatArray>()
    private var gw = 0
    private var gh = 0
    private var grid = FloatArray(0)
    private var tmp = FloatArray(0)
    private var seed = 0
    private var twist = 0f
    private var recycleIndex = 0 // black-hole jets reuse the same fixed pool
    private var bgW = -1f
    private var bgH = -1f
    private var bgTop: Color? = null
    private var bgBottom: Color? = null
    private var bgBrush: Brush? = null

    /** Static backgrounds depend only on size: rebuild them on resize, not on every frame. */
    private fun verticalBg(w: Float, h: Float, top: Color, bottom: Color): Brush {
        if (bgW != w || bgH != h || bgTop != top || bgBottom != bottom) {
            bgBrush = Brush.verticalGradient(listOf(top, bottom))
            bgW = w; bgH = h; bgTop = top; bgBottom = bottom
        }
        return bgBrush!!
    }

    private fun makeGrid(w: Int, h: Int) { gw = w; gh = h; grid = FloatArray(w * h); tmp = FloatArray(w * h) }
    private fun at(x: Int, y: Int) = y * gw + x
    private fun put(x: Float, y: Float, v: Float) {
        if (gw == 0) return
        val gx = (wrap1(x) * gw).toInt().coerceIn(0, gw - 1)
        val gy = (wrap1(y) * gh).toInt().coerceIn(0, gh - 1)
        grid[at(gx, gy)] = min(1f, grid[at(gx, gy)] + v)
    }
    private fun get(x: Float, y: Float): Float {
        if (gw == 0) return 0f
        val gx = (wrap1(x) * gw).toInt().coerceIn(0, gw - 1)
        val gy = (wrap1(y) * gh).toInt().coerceIn(0, gh - 1)
        return grid[at(gx, gy)]
    }
    private fun pt(x: Float, y: Float, vx: Float = 0f, vy: Float = 0f, a: Float = 0f, life: Float = 1f,
                  c: Color = PALETTE[rndTimes() % PALETTE.size], size: Float = 3f) =
        A(wrap1(x), wrap1(y), vx, vy, a = a, life = life, c = c, size = size)

    private var colorCounter = 0
    private fun rndTimes(): Int { colorCounter++; return colorCounter }

    fun reset() {
        t = 0f; ps.clear(); nodes.clear(); lines.clear(); gw = 0; grid = FloatArray(0); seed = 0; twist = 0f; recycleIndex = 0
        when (kind) {
            SimKind.PHYSARUM -> {
                makeGrid(64, 64)
                repeat(280) { ps += pt(rnd(), rnd(), a = rnd(), c = Color(0xFF7FFFD4), size = 2f) }
            }
            SimKind.BOIDS, SimKind.MURMURATION -> repeat(if (kind == SimKind.BOIDS) 72 else 110) {
                val a = rnd() * 2f * PI.toFloat()
                ps += pt(rnd(), rnd(), cos(a) * 0.12f, sin(a) * 0.12f, a = a, size = 3f)
            }
            SimKind.BLACKHOLE -> repeat(150) {
                val a = rnd() * 6.28f; val r = 0.08f + rnd() * 0.42f
                ps += A(0.5f + cos(a) * r, 0.5f + sin(a) * r, -sin(a) * (0.25f - r * 0.3f), cos(a) * (0.25f - r * 0.3f), life = rnd(), c = if (rnd() > 0.5f) Color(0xFFFFB74D) else Color(0xFF64B5F6), size = 2f)
            }
            SimKind.CHLADNI -> repeat(650) { ps += pt(rnd(), rnd(), c = Color(0xFFE6CFA1), size = 1.6f) }
            SimKind.CLOTH -> {
                val cols = 11; val rows = 11
                for (r in 0 until rows) for (c in 0 until cols) nodes += A(0.14f + c * 0.072f, 0.12f + r * 0.06f, size = 1f)
            }
            SimKind.DOG -> ps += A(0.5f, 0.5f, life = 0f, c = Color(0xFFD7CCC8), size = 10f)
            SimKind.FISHPOND -> repeat(30) {
                val a = rnd() * 6.28f
                ps += pt(rnd(), rnd(), cos(a) * 0.1f, sin(a) * 0.1f, a = a, c = Color(0xFFFFB74D), size = 4f)
            }
            SimKind.GALAXY -> repeat(240) {
                val arm = (it % 2) * PI.toFloat(); val r = pow01(rnd()) * 0.45f; val a = arm + r * 9f
                ps += pt(0.5f + cos(a) * r, 0.5f + sin(a) * r * 0.7f, a = r, c = PALETTE[it % PALETTE.size], size = 2f)
            }
            SimKind.GRASS -> repeat(70) { ps += pt(0.02f + it / 70f * 0.96f, 0.85f, a = rnd(), c = PALETTE[it % PALETTE.size], size = 2f) }
            SimKind.LENSING -> repeat(170) { ps += pt(rnd(), rnd(), c = Color.White.copy(alpha = 0.3f + rnd() * 0.7f), size = 1.5f + rnd() * 2f) }
            SimKind.BALLOON -> ps += A(0.5f, 0.3f, life = 1f, c = Color(0xFFEF5350), size = 16f)
            SimKind.LIGHTNING -> lines += listOf(floatArrayOf(0.5f, 0f, 0.5f, 0.5f))
            SimKind.LORENZ -> repeat(3) { ps += A(0.48f + it * 0.02f, 0.5f, life = 0.5f, c = PALETTE[it], size = 3f) }
            SimKind.STRANGE -> repeat(3) { ps += A(0.48f + it * 0.02f, 0.5f + it * 0.01f, life = 0.5f, c = PALETTE[it], size = 3f) }
            SimKind.MAGNET, SimKind.HORSESHOE -> repeat(90) {
                ps += A(0.2f + (it % 12) * 0.05f, 0.2f + (it / 12) * 0.07f, a = 0f, c = Color(0xFFB0BEC5), size = 2f)
            }
            SimKind.METEOR -> repeat(8) { ps += pt(rnd(), -rnd() * 0.5f, vx = 0.22f, vy = 0.32f, life = rnd(), c = Color(0xFFFFF59D), size = 2.5f) }
            SimKind.NEURONS -> {
                repeat(2) { g -> repeat(18) { ps += pt(0.2f + g * 0.6f + (rnd() - 0.5f) * 0.18f, 0.25f + rnd() * 0.5f, life = 0f, c = PALETTE[(g * 3 + it % 3)], size = 4f) } }
            }
            SimKind.NEWTON -> repeat(5) { ps += A(0.3f + it * 0.1f, 0.35f, a = 0f, c = Color(0xFF90A4AE), size = 9f) }
            SimKind.ROPE -> repeat(26) { nodes += A(0.5f, 0.1f + it * 0.028f, size = 2f) }
            SimKind.SHEEPDOG -> {
                ps += A(0.85f, 0.15f, c = Color(0xFF37474F), size = 8f)
                repeat(14) { ps += pt(0.2f + rnd() * 0.4f, 0.3f + rnd() * 0.4f, c = Color.White, size = 4f) }
            }
            SimKind.SNAKEBOT -> repeat(18) { ps += A(0.5f, 0.5f + it * 0.012f, c = PALETTE[it % PALETTE.size], size = 5f - it * 0.15f) }
            SimKind.SNOWFLAKE -> { makeGrid(48, 16); repeat(70) { ps += pt(rnd(), -rnd(), vx = (rnd() - 0.5f) * 0.05f, vy = 0.03f + rnd() * 0.05f, c = Color.White, size = 2f + rnd() * 3f) } }
            SimKind.SOLAR -> repeat(8) { ps += A(0.5f, 0.5f, a = 0.1f + it * 0.12f, c = PALETTE[it % PALETTE.size], size = 3f + (it % 3) * 2f) }
            SimKind.SUBMARINE -> {
                ps += A(0.5f, 0.5f, c = Color(0xFFFFD54F), size = 12f)
                repeat(40) { ps += pt(rnd(), rnd(), c = Color(0xFF80DEEA).copy(alpha = 0.5f), size = 1.5f) }
            }
            SimKind.SUNFLOWER -> repeat(12) { ps += A(0.05f + it * 0.08f, 0.9f, a = 0f, c = Color(0xFF66BB6A), size = 3f) }
            SimKind.WATERBOX -> { makeGrid(48, 48); repeat(210) { ps += pt(0.2f + rnd() * 0.6f, 0.5f + rnd() * 0.45f, c = Color(0xFF4FC3F7), size = 2.5f) } }
            SimKind.RIPPLEFIELD -> makeGrid(56, 56)
            SimKind.AUTUMN -> repeat(60) { ps += pt(rnd(), -rnd(), vx = (rnd() - 0.5f) * 0.05f, vy = 0.04f + rnd() * 0.06f, a = rnd() * 6.28f, c = PALETTE[it % 3], size = 4f) }
            SimKind.BALLPIT -> repeat(28) { val a = rnd() * 6.28f; ps += pt(0.15f + rnd() * 0.7f, 0.15f + rnd() * 0.7f, cos(a) * 0.1f, sin(a) * 0.1f, c = PALETTE[it % PALETTE.size], size = 8f + rnd() * 5f) }
            SimKind.BUBBLESIM -> repeat(34) { ps += pt(rnd(), rnd(), vy = -0.03f - rnd() * 0.06f, c = Color(0xFFB3E5FC).copy(alpha = 0.6f), size = 3f + rnd() * 7f) }
            SimKind.ZENSAND -> { makeGrid(52, 52); repeat(180) { ps += pt(0.5f + (rnd() - 0.5f) * 0.1f, 0.05f + rnd() * 0.2f, vy = 0.02f + rnd() * 0.04f, c = Color(0xFFE0B26A), size = 1.5f) } }
            SimKind.AURORA -> repeat(4) { lines += FloatArray(80) { 0f } }
            SimKind.CODERAIN -> repeat(14) { ps += A(0.02f + it * 0.07f, rnd(), vy = 0.08f + rnd() * 0.18f, life = rnd() * 8f, c = Color(0xFF69F0AE), size = 5f) }
            SimKind.INK -> { makeGrid(60, 60); put(0.5f, 0.5f, 1f) }
            SimKind.WORMHOLE -> repeat(160) { ps += A(0.5f + (rnd() - 0.5f) * 0.02f, 0.5f + (rnd() - 0.5f) * 0.02f, a = rnd(), life = rnd(), c = PALETTE[it % PALETTE.size], size = 2f) }
            SimKind.ALGAE -> repeat(190) { val a = rnd() * 6.28f; val r = rnd() * 0.4f; ps += A(0.5f + cos(a) * r, 0.5f + sin(a) * r, a = a, c = Color(0xFF69F0AE), size = 2f) }
            SimKind.DNA -> repeat(60) { ps += A(0.5f, 0.1f + it / 60f * 0.8f, life = it / 60f, c = PALETTE[it % PALETTE.size], size = 3f) }
            SimKind.PLASMA -> repeat(6) { lines += FloatArray(24) { 0f } }
            SimKind.DOUBLEPENDULUM -> { ps += A(0.5f, 0.35f, a = 1.2f, c = Color(0xFFEF5350), size = 6f); ps += A(0.5f, 0.55f, a = -0.6f, c = Color(0xFF42A5F5), size = 6f) }
            SimKind.NBODY -> repeat(5) {
                val a = rnd() * 6.28f; val r = 0.12f + rnd() * 0.28f
                ps += A(0.5f + cos(a) * r, 0.5f + sin(a) * r, -sin(a) * 0.12f, cos(a) * 0.12f, c = PALETTE[it], size = 5f)
            }
            SimKind.JELLY -> repeat(22) {
                val a = it / 22f * 6.28f
                nodes += A(0.5f + cos(a) * 0.12f, 0.55f + sin(a) * 0.12f, cos(a) * 0.02f, sin(a) * 0.02f, c = Color(0xFF81C784), size = 2f)
            }
        }
    }

    private fun pow01(v: Float) = v * v

    fun tap(p: Offset) {
        when (kind) {
            SimKind.BLACKHOLE -> {
                repeat(24) {
                    val a = it / 24f * 6.28f
                    val vx = cos(a) * 0.5f
                    val vy = sin(a) * 0.5f - 0.15f
                    if (ps.size < BLACKHOLE_MAX) {
                        ps += A(p.x, p.y, vx, vy, life = 1f, c = JET_COLOR, size = 2f)
                    } else {
                        // At the cap, overwrite the oldest slot instead of allocating/dropping particles.
                        val q = ps[recycleIndex]
                        recycleIndex = (recycleIndex + 1) % BLACKHOLE_MAX
                        q.x = p.x; q.y = p.y; q.vx = vx; q.vy = vy
                        q.life = 1f; q.c = JET_COLOR; q.size = 2f
                    }
                }
            }
            SimKind.LIGHTNING -> { lines.clear(); lines += floatArrayOf(0.5f, 0f, p.x, p.y) }
            SimKind.METEOR -> ps += A(p.x, -0.05f, vx = 0.16f, vy = 0.38f, life = 1f, c = Color(0xFFFFF59D), size = 5f)
            SimKind.NEURONS -> ps.forEach { it.life = if (rnd() > 0.7f) 1f else it.life }
            SimKind.DOUBLEPENDULUM -> { ps[0].a += (rnd() - 0.5f) * 1.6f; ps[1].a += (rnd() - 0.5f) * 2f }
            SimKind.NBODY -> reset()
            SimKind.SNOWFLAKE -> { for (i in grid.indices) grid[i] *= 0.3f }
            SimKind.AUTUMN -> ps.forEach { it.vx += 0.18f }
            SimKind.BALLOON -> ps[0].life = 1f
            SimKind.BUBBLESIM -> ps.removeAll { hypot(it.x - p.x, it.y - p.y) < 0.08f }
            SimKind.AURORA -> seed++
            SimKind.PLASMA -> seed++
            SimKind.JELLY -> nodes.forEach { it.vy -= 0.08f }
            SimKind.GRASS -> ps.forEach { g -> if (abs(g.x - p.x) < 0.12f) g.a += (g.x - p.x) * 2f }
            SimKind.CODERAIN -> ps.forEach { c -> if (abs(c.x - p.x) < 0.055f) { c.y = p.y; c.life = max(c.life, 3f) } }
            SimKind.DNA -> twist = (twist + (p.x - 0.5f) * 0.15f).coerceIn(-3f, 3f)
            else -> Unit
        }
    }

    fun step(dt: Float, ptr: Offset?, down: Boolean) {
        t += dt
        val px = ptr?.x?.coerceIn(0f, 1f) ?: -1f
        val py = ptr?.y?.coerceIn(0f, 1f) ?: -1f
        when (kind) {
            SimKind.PHYSARUM -> stepPhysarum(dt, px, py, down)
            SimKind.BOIDS, SimKind.MURMURATION -> stepBoids(dt, px, py, down)
            SimKind.BLACKHOLE -> ps.forEach { p ->
                val dx = 0.5f - p.x; val dy = 0.5f - p.y; val d = max(0.04f, hypot(dx, dy))
                p.vx += dx / d * dt * 0.02f; p.vy += dy / d * dt * 0.02f
                p.x += p.vx * dt; p.y += p.vy * dt
                p.life -= dt * 0.06f
                if (d < 0.06f || p.life <= 0f || p.x !in 0f..1f || p.y !in 0f..1f) {
                    val a = rnd() * 6.28f; val r = 0.35f + rnd() * 0.15f
                    p.x = 0.5f + cos(a) * r; p.y = 0.5f + sin(a) * r
                    p.vx = -sin(a) * 0.2f; p.vy = cos(a) * 0.2f; p.life = 1f
                }
            }
            SimKind.CHLADNI -> {
                val n = (2f + px * 3f).coerceIn(2f, 5f); val m = (2f + py * 3f).coerceIn(2f, 5f)
                ps.forEach { p ->
                    val d = 0.001f
                    val f = sin(n * PI.toFloat() * p.x) * sin(m * PI.toFloat() * p.y)
                    val fx = sin(n * PI.toFloat() * (p.x + d)) * sin(m * PI.toFloat() * p.y) - f
                    val fy = sin(n * PI.toFloat() * p.x) * sin(m * PI.toFloat() * (p.y + d)) - f
                    p.vx -= fx * dt * 0.9f; p.vy -= fy * dt * 0.9f
                    p.vx *= 0.86f; p.vy *= 0.86f
                    p.x = wrap1(p.x + p.vx * dt); p.y = wrap1(p.y + p.vy * dt)
                }
            }
            SimKind.CLOTH -> stepRope(nodes, dt, px, py, down, 11)
            SimKind.DOG -> {
                val d = ps[0]
                val dist = hypot(px - d.x, py - d.y)
                if (down && px >= 0f) { d.vx += (px - d.x) * dt * 1.6f; d.vy += (py - d.y) * dt * 1.6f; d.life = 1f }
                else if (dist < 0.09f) { d.vx *= 0.8f; d.vy *= 0.8f; d.life = max(0f, d.life - dt) }
                else { d.vx += (rnd() - 0.5f) * dt * 0.1f; d.vy += (rnd() - 0.5f) * dt * 0.1f; d.life = 0f }
                d.vx *= 0.9f; d.vy *= 0.9f
                d.x = (d.x + d.vx * dt).coerceIn(0.08f, 0.92f); d.y = (d.y + d.vy * dt).coerceIn(0.1f, 0.9f)
            }
            SimKind.FISHPOND -> ps.forEach { p ->
                val dx = p.x - px; val dy = p.y - py; val d = max(0.03f, hypot(dx, dy))
                if (down && d < 0.25f) { p.vx += dx / d * dt * 0.6f; p.vy += dy / d * dt * 0.6f }
                p.vx += (rnd() - 0.5f) * dt * 0.1f; p.vy += (rnd() - 0.5f) * dt * 0.1f
                p.vx *= 0.96f; p.vy *= 0.96f
                p.x = wrap1(p.x + p.vx * dt); p.y = wrap1(p.y + p.vy * dt)
                p.a = atan2(p.vy, p.vx)
            }
            SimKind.GALAXY -> ps.forEach { p ->
                val a = (0.12f + if (px >= 0f) px * 0.5f else 0.12f) * dt
                val dx = p.x - 0.5f; val dy = (p.y - 0.5f) / 0.7f
                p.x = 0.5f + dx * cos(a) - dy * sin(a); p.y = 0.5f + (dx * sin(a) + dy * cos(a)) * 0.7f
            }
            SimKind.GRASS -> ps.forEach { p ->
                val push = if (down && px >= 0f) (px - p.x) * 1.6f else 0f
                p.a += (rnd() - 0.5f) * dt * 0.4f + sin(t * 1.3f + p.x * 9f) * dt * 0.5f + push * dt
            }
            SimKind.LENSING -> Unit
            SimKind.BALLOON -> {
                val b = ps[0]
                if (down && px >= 0f) { b.vx += (px - b.x) * dt * 0.7f; b.vy += (py - b.y) * dt * 0.7f }
                b.vy -= (b.life - 0.4f) * dt * 0.2f; b.life = max(0f, b.life - dt * 0.12f)
                b.vx *= 0.94f; b.vy *= 0.94f
                b.x = (b.x + b.vx * dt).coerceIn(0.12f, 0.88f); b.y = (b.y + b.vy * dt).coerceIn(0.12f, 0.88f)
            }
            SimKind.LORENZ -> {
                // Normalised Lorenz system; p.life stores the z coordinate in 0..1.
                ps.forEach { p ->
                    val x = (p.x - 0.5f) * 24f; val y = (p.y - 0.5f) * 24f; val z = (p.life - 0.5f) * 48f
                    p.vx = 10f * (y - x); p.vy = x * (28f - z) - y
                    val vz = x * y - (8f / 3f) * z
                    p.x = wrap1(0.5f + (x + p.vx * dt * 0.006f) / 24f)
                    p.y = wrap1(0.5f + (y + p.vy * dt * 0.006f) / 24f)
                    p.life = wrap1(p.life + vz * dt * 0.0006f)
                    if (down) { p.x = wrap1(p.x + (px - 0.5f) * dt * 0.05f); p.y = wrap1(p.y + (py - 0.5f) * dt * 0.05f) }
                }
            }
            SimKind.MAGNET, SimKind.HORSESHOE -> {
                val mx = if (px >= 0f) px else 0.5f + sin(t) * 0.25f
                val my = if (py >= 0f) py else 0.5f + cos(t * 0.7f) * 0.15f
                ps.forEach { p ->
                    val dx1 = mx - 0.06f - p.x; val dy1 = my - p.y
                    val dx2 = mx + 0.06f - p.x; val dy2 = my - p.y
                    val d1 = max(0.02f, hypot(dx1, dy1)); val d2 = max(0.02f, hypot(dx2, dy2))
                    p.vx += (dx1 / d1 - dx2 / d2) * dt * 0.004f
                    p.vy += (dy1 / d1 - dy2 / d2) * dt * 0.004f
                    p.vx *= 0.9f; p.vy *= 0.9f
                    p.x = (p.x + p.vx * dt).coerceIn(0.05f, 0.95f); p.y = (p.y + p.vy * dt).coerceIn(0.05f, 0.95f)
                    p.a = atan2(my - p.y, mx - p.x) + PI.toFloat() / 2f
                }
            }
            SimKind.METEOR -> ps.forEach { p ->
                p.x += p.vx * dt; p.y += p.vy * dt; p.life -= dt * 0.1f
                if (p.y > 1f || p.life <= 0f) { p.x = rnd(); p.y = -0.05f; p.life = 1f }
            }
            SimKind.MURMURATION -> Unit
            SimKind.NEURONS -> ps.forEach { p ->
                if (p.life > 0f) {
                    p.life -= dt * 0.35f
                    val near = ps.filter { q -> q !== p && q.life <= 0f && hypot(q.x - p.x, q.y - p.y) < 0.12f }.takeIf { it.isNotEmpty() }?.random()
                    if (near != null && rnd() < dt * 4f) near.life = 1f
                }
            }
            SimKind.NEWTON -> {
                ps.forEachIndexed { i, p ->
                    if (down && px >= 0f && hypot(px - p.x, py - p.y) < 0.08f) { p.vx = (px - p.x) * 3f; p.vy = 0f }
                    p.vx += (0.5f - p.x) * dt * 3.2f - p.vx * dt * 0.12f
                    p.x += p.vx * dt
                }
                for (i in 0 until ps.size - 1) if (ps[i].x > 0.5f && ps[i + 1].vx <= 0f) {
                    val v = ps[i].vx; ps[i].vx = ps[i + 1].vx; ps[i + 1].vx = v
                }
            }
            SimKind.ROPE -> stepRope(nodes, dt, px, py, down, 0)
            SimKind.SHEEPDOG -> {
                val dog = ps[0]
                if (px >= 0f) { dog.x += (px - dog.x) * min(1f, dt * 4f); dog.y += (py - dog.y) * min(1f, dt * 4f) }
                ps.drop(1).forEach { s ->
                    val dx = s.x - dog.x; val dy = s.y - dog.y; val d = max(0.02f, hypot(dx, dy))
                    if (d < 0.18f) { s.vx += dx / d * dt * 0.8f; s.vy += dy / d * dt * 0.8f }
                    s.vx *= 0.92f; s.vy *= 0.92f
                    s.x = (s.x + s.vx * dt).coerceIn(0.05f, 0.95f); s.y = (s.y + s.vy * dt).coerceIn(0.05f, 0.95f)
                }
            }
            SimKind.SNAKEBOT -> {
                if (px >= 0f) {
                    ps[0].vx = (px - ps[0].x) * 2.4f; ps[0].vy = (py - ps[0].y) * 2.4f
                    ps[0].x = (ps[0].x + ps[0].vx * dt).coerceIn(0.02f, 0.98f)
                    ps[0].y = (ps[0].y + ps[0].vy * dt).coerceIn(0.02f, 0.98f)
                }
                for (i in 1 until ps.size) {
                    val a = ps[i - 1]; val b = ps[i]
                    val dx = a.x - b.x; val dy = a.y - b.y; val d = max(0.001f, hypot(dx, dy))
                    if (d > 0.022f) { b.x += dx / d * (d - 0.022f); b.y += dy / d * (d - 0.022f) }
                }
            }
            SimKind.SNOWFLAKE -> ps.forEach { p ->
                p.x += p.vx * dt + sin(t * 1.7f + p.y * 8f) * dt * 0.02f; p.y += p.vy * dt
                if (down && px >= 0f && hypot(px - p.x, py - p.y) < 0.12f) { p.vx += (p.x - px) * dt * 2f; p.vy += (p.y - py) * dt * 2f }
                if (p.y > 0.94f) { put(p.x, 0.98f, 0.5f); p.y = -0.02f; p.x = rnd() }
            }
            SimKind.SOLAR -> ps.forEachIndexed { i, p ->
                val scale = 1f + (px * 2f).coerceAtLeast(0f)
                p.a += (0.25f / (i + 1f)) * dt * scale
            }
            SimKind.SUBMARINE -> {
                val s = ps[0]
                if (px >= 0f) { s.vx += (px - s.x) * dt * 1.2f; s.vy += (py - s.y) * dt * 1.2f }
                s.vx *= 0.9f; s.vy *= 0.9f
                s.x = (s.x + s.vx * dt).coerceIn(0.08f, 0.92f); s.y = (s.y + s.vy * dt).coerceIn(0.08f, 0.92f)
                ps.drop(1).forEach { b -> b.y -= dt * 0.04f; if (b.y < 0f) { b.y = 1f; b.x = rnd() } }
            }
            SimKind.SUNFLOWER -> ps.forEachIndexed { i, p ->
                val target = if (px >= 0f) px else 0.5f + sin(t * 0.2f + i) * 0.25f
                p.a += ((target - p.x) * 2f - p.a) * dt * 1.2f
            }
            SimKind.WATERBOX -> ps.forEach { p ->
                p.vy += dt * 0.35f
                if (down && px >= 0f && hypot(px - p.x, py - p.y) < 0.15f) { p.vx += (p.x - px) * dt * 1.8f; p.vy += (p.y - py) * dt * 1.8f }
                p.vx *= 0.99f; p.vy *= 0.99f
                p.x += p.vx * dt; p.y += p.vy * dt
                if (p.x < 0.05f || p.x > 0.95f) { p.x = p.x.coerceIn(0.05f, 0.95f); p.vx *= -0.6f }
                if (p.y < 0.05f || p.y > 0.95f) { p.y = p.y.coerceIn(0.05f, 0.95f); p.vy *= -0.5f }
            }
            SimKind.RIPPLEFIELD -> {
                // away from the border cells: the wave step never updates those
                if (down && px >= 0f) put(px.coerceIn(0.03f, 0.97f), py.coerceIn(0.03f, 0.97f), 1.2f)
                // tmp holds the frame before this one; subtracting `grid` itself made the waves grow without end
                for (y in 1 until gh - 1) for (x in 1 until gw - 1) {
                    val i = at(x, y)
                    tmp[i] = ((grid[i - 1] + grid[i + 1] + grid[i - gw] + grid[i + gw]) * 0.5f - tmp[i]) * 0.995f
                }
                val now = tmp; tmp = grid; grid = now
            }
            SimKind.AUTUMN -> ps.forEach { p ->
                p.x += (p.vx + sin(t + p.y * 6f) * 0.02f) * dt; p.y += p.vy * dt; p.a += dt * 0.8f
                if (p.y > 1f) { p.y = -0.02f; p.x = rnd() }
                if (p.x !in 0f..1f) p.vx *= -1f
            }
            SimKind.BALLPIT -> {
                ps.forEach { p ->
                    p.vy += dt * 0.25f
                    if (down && px >= 0f && hypot(px - p.x, py - p.y) < 0.12f) { p.vx += (p.x - px) * dt * 2f; p.vy += (p.y - py) * dt * 2f }
                    p.vx *= 0.995f; p.vy *= 0.995f
                    p.x += p.vx * dt; p.y += p.vy * dt
                    if (p.x < 0.06f || p.x > 0.94f) { p.x = p.x.coerceIn(0.06f, 0.94f); p.vx *= -0.85f }
                    if (p.y < 0.06f || p.y > 0.94f) { p.y = p.y.coerceIn(0.06f, 0.94f); p.vy *= -0.75f }
                }
                for (i in ps.indices) for (j in i + 1 until ps.size) {
                    val a = ps[i]; val b = ps[j]; val dx = b.x - a.x; val dy = b.y - a.y; val d = hypot(dx, dy)
                    if (d in 0.001f..0.06f) { val push = (0.06f - d) * 0.5f; val nx = dx / d; val ny = dy / d; a.x -= nx * push; a.y -= ny * push; b.x += nx * push; b.y += ny * push }
                }
            }
            SimKind.BUBBLESIM -> ps.forEach { p ->
                if (down && px >= 0f) {
                    val dx = px - p.x; val dy = py - p.y; val d = max(0.02f, hypot(dx, dy))
                    if (d < 0.2f) { p.vx += (-dy / d) * dt * 0.5f; p.vy += (dx / d) * dt * 0.5f }
                }
                p.x += (p.vx + sin(t * 2f + p.y * 10f) * 0.01f) * dt; p.y += p.vy * dt
                if (p.y < -0.05f) { p.y = 1.05f; p.x = rnd() }
            }
            SimKind.ZENSAND -> {
                ps.forEach { p ->
                    p.vy += dt * 0.2f
                    if (down && px >= 0f && hypot(px - p.x, py - p.y) < 0.15f) { p.vx += (p.x - px) * dt * 1.5f; p.vy += (p.y - py) * dt * 1.5f }
                    p.x += p.vx * dt; p.y += p.vy * dt; p.vx *= 0.97f; p.vy *= 0.97f
                    if (p.y > 0.95f || (gw > 0 && get(p.x, p.y) > 0.05f)) { put(p.x, p.y, 0.25f); p.y = 0.02f; p.x = 0.5f + (rnd() - 0.5f) * 0.16f; p.vx = 0f; p.vy = 0.02f }
                }
            }
            SimKind.AURORA -> Unit
            SimKind.CODERAIN -> ps.forEach { p ->
                if (down && px >= 0f && abs(p.x - px) < 0.055f) {
                    p.y = py; p.vy = 0.22f + rnd() * 0.2f; p.life = max(p.life, 2f)
                }
                p.y += p.vy * dt; p.life -= dt
                if (p.y > 1f || p.life <= 0f) { p.y = -rnd() * 0.5f; p.life = 4f + rnd() * 6f }
            }
            SimKind.INK -> {
                if (down && px >= 0f) put(px, py, 0.25f)
                for (y in 1 until gh - 1) for (x in 1 until gw - 1) {
                    val i = at(x, y)
                    tmp[i] = grid[i] * 0.82f + (grid[i - 1] + grid[i + 1] + grid[i - gw] + grid[i + gw]) * 0.045f
                }
                for (y in 1 until gh - 1) for (x in 1 until gw - 1) grid[at(x, y)] = tmp[at(x, y)]
            }
            SimKind.WORMHOLE -> ps.forEach { p ->
                val dx = 0.5f - p.x; val dy = 0.5f - p.y; val d = max(0.02f, hypot(dx, dy))
                val bend = if (px >= 0f) (px - 0.5f) * 0.12f else 0f
                p.x = wrap1(p.x + dx / d * dt * 0.12f + bend * dt)
                p.y = wrap1(p.y + dy / d * dt * 0.12f)
                p.life -= dt * 0.22f
                if (d < 0.02f || p.life <= 0f) { val a = rnd() * 6.28f; p.x = 0.5f + cos(a) * 0.48f; p.y = 0.5f + sin(a) * 0.48f; p.life = 1f }
            }
            SimKind.ALGAE -> ps.forEachIndexed { i, p ->
                val a = p.a + dt * (0.3f + (i % 5) * 0.07f)
                val r = hypot(p.x - 0.5f, p.y - 0.5f)
                p.x = 0.5f + cos(a) * r + (if (down && px >= 0f) (px - 0.5f) * dt * 0.2f else 0f)
                p.y = 0.5f + sin(a) * r
                p.a = a
            }
            SimKind.DNA -> {
                if (down && px >= 0f) twist = (twist + (px - 0.5f) * dt * 1.2f).coerceIn(-3f, 3f)
                ps.forEach { p -> p.life = wrap1(p.life + dt * (0.08f + twist * 0.2f)) }
            }
            SimKind.PLASMA -> Unit
            SimKind.DOUBLEPENDULUM -> stepPendulum(dt)
            SimKind.NBODY -> {
                ps.forEachIndexed { i, a ->
                    ps.forEachIndexed { j, b ->
                        if (i != j) {
                            val dx = b.x - a.x; val dy = b.y - a.y; val d = max(0.03f, hypot(dx, dy))
                            val f = dt * 0.0012f / (d * d)
                            a.vx += dx * f; a.vy += dy * f
                        }
                    }
                    if (down && px >= 0f) { a.vx += (px - a.x) * dt * 0.2f; a.vy += (py - a.y) * dt * 0.2f }
                    a.vx *= 0.999f; a.vy *= 0.999f
                    a.x += a.vx * dt; a.y += a.vy * dt
                }
            }
            SimKind.STRANGE -> ps.forEach { p ->
                val x = (p.x - 0.5f) * 4f; val y = (p.y - 0.5f) * 4f; val z = p.life * 3f
                val dx = (z - 0.7f) * x - 3.5f * y
                val dy = 3.5f * x + (z - 0.7f) * y
                val dz = 0.6f + z - z * z * z / 3f - (x * x + y * y) * (1f + 1.5f * z) + 0.1f * z * x * x * x
                p.x = wrap1(0.5f + (x + dx * dt * 0.12f) / 4f)
                p.y = wrap1(0.5f + (y + dy * dt * 0.12f) / 4f)
                p.life = (z + dz * dt * 0.12f).coerceIn(0f, 2f) / 3f
                if (down) { p.x = wrap1(p.x + (py - 0.5f) * dt * 0.1f) }
            }
            SimKind.JELLY -> {
                nodes.forEach { p -> p.vy += dt * 0.25f; p.x += p.vx * dt; p.y += p.vy * dt; p.vx *= 0.98f; p.vy *= 0.98f }
                for (k in 0 until 3) for (i in nodes.indices) {
                    val a = nodes[i]; val b = nodes[(i + 1) % nodes.size]
                    val dx = b.x - a.x; val dy = b.y - a.y; val d = max(0.001f, hypot(dx, dy))
                    val diff = (d - 0.24f) * 0.5f
                    a.x += dx / d * diff; a.y += dy / d * diff; b.x -= dx / d * diff; b.y -= dy / d * diff
                }
                nodes.forEach { p -> if (p.y > 0.9f) { p.y = 0.9f; p.vy *= -0.6f } }
                if (down && px >= 0f) nodes.forEach { p -> if (hypot(px - p.x, py - p.y) < 0.12f) p.vy -= dt * 0.8f }
            }
            SimKind.LIGHTNING -> if (rnd() < dt * 2f) lines.clear()
            else -> Unit
        }
    }

    private fun stepPhysarum(dt: Float, px: Float, py: Float, down: Boolean) {
        if (down && px >= 0f) repeat(3) { put(px + (rnd() - 0.5f) * 0.04f, py + (rnd() - 0.5f) * 0.04f, 0.9f) }
        val sa = 0.38f; val so = 0.016f; val ss = 0.0045f
        ps.forEach { p ->
            val angle = p.a * 2f * PI.toFloat()
            fun sense(off: Float): Float {
                val a = angle + off
                return get(p.x + cos(a) * so, p.y + sin(a) * so)
            }
            val f = sense(0f); val fl = sense(-sa); val fr = sense(sa)
            when {
                f > fl && f > fr -> Unit
                f < fl && f < fr -> p.a = wrap1(p.a + (if (rnd() > 0.5f) 1f else -1f) * 0.055f)
                fl < fr -> p.a = wrap1(p.a + 0.055f)
                fl > fr -> p.a = wrap1(p.a - 0.055f)
            }
            val a2 = p.a * 2f * PI.toFloat()
            p.x = wrap1(p.x + cos(a2) * ss); p.y = wrap1(p.y + sin(a2) * ss)
            put(p.x, p.y, 0.35f)
        }
        for (y in 0 until gh) for (x in 0 until gw) {
            val i = at(x, y)
            var sum = grid[i] * 4f
            for (dx in -1..1) for (dy in -1..1) {
                val xx = (x + dx + gw) % gw; val yy = (y + dy + gh) % gh
                sum += grid[at(xx, yy)]
            }
            grid[i] = (sum / 13f * 0.93f).coerceIn(0f, 1f)
        }
    }

    private fun stepBoids(dt: Float, px: Float, py: Float, down: Boolean) {
        val dense = kind == SimKind.MURMURATION
        val rad = if (dense) 0.09f else 0.14f
        ps.forEach { p ->
            var sx = 0f; var sy = 0f; var ax = 0f; var ay = 0f; var cx = 0f; var cy = 0f; var n = 0
            ps.forEach { q ->
                if (q === p) return@forEach
                val dx = q.x - p.x; val dy = q.y - p.y
                if (abs(dx) < rad && abs(dy) < rad) {
                    val d = max(0.005f, hypot(dx, dy))
                    sx -= dx / d; sy -= dy / d; ax += q.vx; ay += q.vy; cx += q.x; cy += q.y; n++
                }
            }
            if (n > 0) {
                p.vx += (sx * 0.0016f + (ax / n - p.vx) * 0.9f + (cx / n - p.x) * 0.35f) * dt
                p.vy += (sy * 0.0016f + (ay / n - p.vy) * 0.9f + (cy / n - p.y) * 0.35f) * dt
            }
            if (down && px >= 0f) {
                val dx = px - p.x; val dy = py - p.y; val d = max(0.02f, hypot(dx, dy))
                val sign = if (dense) -1f else 1f
                p.vx += dx / d * dt * 0.18f * sign; p.vy += dy / d * dt * 0.18f * sign
            }
            val sp = hypot(p.vx, p.vy)
            if (sp > 0.3f) { p.vx *= 0.3f / sp; p.vy *= 0.3f / sp }
            p.vx *= 0.995f; p.vy *= 0.995f
            p.x = wrap1(p.x + p.vx * dt); p.y = wrap1(p.y + p.vy * dt)
            p.a = atan2(p.vy, p.vx)
        }
    }

    private fun stepRope(list: MutableList<A>, dt: Float, px: Float, py: Float, down: Boolean, pinnedRow: Int) {
        list.forEachIndexed { i, p ->
            if (i < pinnedRow) return@forEachIndexed
            p.vy += dt * 0.35f
            if (down && px >= 0f && i == list.size - 1 && hypot(px - p.x, py - p.y) < 0.2f) {
                p.x += (px - p.x) * min(1f, dt * 8f); p.y += (py - p.y) * min(1f, dt * 8f); p.vx = 0f; p.vy = 0f
            }
            p.x += p.vx * dt; p.y += p.vy * dt; p.vx *= 0.99f; p.vy *= 0.99f
        }
        val start = if (kind == SimKind.CLOTH) pinnedRow else 0
        val target = if (kind == SimKind.CLOTH) 0.072f else 0.028f
        for (pass in 0..3) for (i in start until list.size) {
            val p = list[i]
            val left = ropeLeftIndex(kind, i)
            if (left >= 0) constrainRope(list, p, left, start, target)
            val up = ropeUpIndex(kind, i, start)
            if (up >= 0) constrainRope(list, p, up, start, target)
        }
    }

    private fun stepPendulum(dt: Float) {
        val a = ps[0]; val b = ps[1]
        val ax = 0.5f + sin(a.a) * 0.16f; val ay = 0.25f + cos(a.a) * 0.16f
        val bx = ax + sin(a.a + b.a) * 0.16f; val by = ay + cos(a.a + b.a) * 0.16f
        a.vx += (ax - a.x) * dt * 14f - a.vx * dt * 0.1f
        a.vy += (ay - a.y) * dt * 14f - a.vy * dt * 0.1f
        b.vx += (bx - b.x) * dt * 14f - b.vx * dt * 0.1f
        b.vy += (by - b.y) * dt * 14f - b.vy * dt * 0.1f
        a.x += a.vx * dt; a.y += a.vy * dt; b.x += b.vx * dt; b.y += b.vy * dt
        a.a += dt * (0.9f + sin(t * 0.3f) * 0.2f); b.a += dt * (-1.2f + cos(t * 0.4f) * 0.3f)
    }

    fun draw(d: DrawScope, w: Float, h: Float, ptr: Offset?) {
        val px = ptr?.x?.times(w) ?: -1f
        val py = ptr?.y?.times(h) ?: -1f
        when (kind) {
            SimKind.PHYSARUM -> {
                val cw = w / gw; val ch = h / gh
                for (y in 0 until gh) for (x in 0 until gw) {
                    val v = grid[at(x, y)]
                    if (v > 0.03f) d.drawRect(faded(PHYSARUM_COLOR, v * 0.55f), Offset(x * cw, y * ch), Size(cw + 1f, ch + 1f))
                }
                ps.forEach { d.drawCircle(Color(0xFFB9F6CA), it.size, Offset(it.x * w, it.y * h)) }
            }
            SimKind.BOIDS, SimKind.MURMURATION -> {
                d.drawRect(verticalBg(w, h, Color(0xFF0B1A2B), Color(0xFF2A1208)))
                ps.forEach { p ->
                    val c = if (dense()) Color(0xFFFFCC80) else p.c
                    d.drawLine(faded(c, 0.25f), Offset(p.x * w - p.vx * 900f, p.y * h - p.vy * 900f), Offset(p.x * w, p.y * h), 2f, StrokeCap.Round)
                    d.drawCircle(c, p.size, Offset(p.x * w, p.y * h))
                }
            }
            SimKind.BLACKHOLE -> {
                d.drawCircle(Brush.radialGradient(listOf(Color(0xFFFFE0B2), Color(0xFF5D4037), Color.Transparent), Offset(w / 2, h / 2), w * 0.5f), w * 0.5f, Offset(w / 2, h / 2))
                d.drawCircle(Color(0xFF0B0E14), w * 0.07f, Offset(w / 2, h / 2))
                ps.forEach { p -> d.drawCircle(faded(p.c, 0.8f), p.size, Offset(p.x * w, p.y * h)) }
            }
            SimKind.CHLADNI -> {
                d.drawRect(Color(0xFF12161F))
                ps.forEach { p -> d.drawCircle(p.c, p.size, Offset(p.x * w, p.y * h)) }
                if (px >= 0f) d.drawCircle(Color(0x44FFFFFF), 10f, Offset(px, py))
            }
            SimKind.CLOTH -> {
                d.drawRect(Color(0xFF0A1018))
                for (r in 0 until 11) for (c in 0 until 11) {
                    val i = r * 11 + c; val p = nodes.getOrNull(i) ?: continue
                    if (c < 10) nodes.getOrNull(i + 1)?.let { d.drawLine(Color(0xFF64B5F6), Offset(p.x * w, p.y * h), Offset(it.x * w, it.y * h), 1.5f) }
                    if (r < 10) nodes.getOrNull(i + 11)?.let { d.drawLine(Color(0xFF9575CD), Offset(p.x * w, p.y * h), Offset(it.x * w, it.y * h), 1.5f) }
                }
                nodes.forEach { d.drawCircle(Color(0xFFB39DDB), 2.5f, Offset(it.x * w, it.y * h)) }
            }
            SimKind.DOG -> {
                val p = ps[0]; val at = Offset(p.x * w, p.y * h)
                d.drawCircle(Brush.radialGradient(listOf(Color(0x55FFD54F), Color.Transparent), at, 46f), 46f, at)
                d.drawCircle(p.c, p.size * 2f, at)
                d.drawCircle(p.c, p.size * 0.8f, at + Offset(-12f, -14f))
                d.drawCircle(p.c, p.size * 0.8f, at + Offset(12f, -14f))
                d.drawCircle(Color(0xFF263238), 2f, at + Offset(-8f, -2f))
                d.drawCircle(Color(0xFF263238), 2f, at + Offset(8f, -2f))
                d.drawCircle(if (p.life > 0f) Color(0xFFFFCA28) else Color(0x66FFFFFF), 3f, at + Offset(0f, 26f))
            }
            SimKind.FISHPOND -> {
                d.drawRect(verticalBg(w, h, Color(0xFF08243B), Color(0xFF03121F)))
                repeat(4) { k -> d.drawLine(Color(0x22B3E5FC), Offset(0f, h * (0.2f + k * 0.2f + sin(t + k) * 0.03f)), Offset(w, h * (0.2f + k * 0.2f)), 8f) }
                ps.forEach { p ->
                    val at = Offset(p.x * w, p.y * h)
                    d.drawCircle(p.c, p.size, at)
                    d.drawCircle(p.c, p.size * 0.5f, at + Offset(cos(p.a) * -10f, sin(p.a) * -10f))
                }
            }
            SimKind.GALAXY -> {
                d.drawRect(Color(0xFF050713))
                ps.forEach { p -> d.drawCircle(faded(p.c, 0.75f), p.size, Offset(p.x * w, p.y * h)) }
            }
            SimKind.GRASS -> {
                d.drawRect(verticalBg(w, h, Color(0xFF123322), Color(0xFF06140D)))
                ps.forEach { p ->
                    val base = Offset(p.x * w, p.y * h)
                    val tip = base + Offset(sin(t * 1.5f + p.x * 12f) * 22f + p.a * 12f, -h * (0.12f + p.size * 0.01f))
                    d.drawLine(p.c, base, tip, 3f, StrokeCap.Round)
                }
            }
            SimKind.LENSING -> {
                d.drawRect(Color(0xFF04050E))
                ps.forEach { p ->
                    var x = p.x * w; var y = p.y * h
                    if (px >= 0f) {
                        val dx = x - px; val dy = y - py; val dd = max(14f, hypot(dx, dy))
                        val bend = 2600f / dd
                        x -= dx / dd * bend; y -= dy / dd * bend
                    }
                    d.drawCircle(p.c, p.size, Offset(x, y))
                }
                if (px >= 0f) d.drawCircle(Color(0x33FFFFFF), 16f, Offset(px, py))
            }
            SimKind.BALLOON -> {
                d.drawRect(verticalBg(w, h, Color(0xFFFFAB91), Color(0xFF4A148C)))
                val b = ps[0]; val at = Offset(b.x * w, b.y * h)
                d.drawCircle(Brush.radialGradient(listOf(Color(0xFFFFCDD2), b.c), at, 40f), 34f, at)
                d.drawLine(Color(0xFFFFF3E0), at + Offset(0f, 32f), at + Offset(sin(t) * 8f, 82f), 2f)
                if (b.life > 0.6f) d.drawCircle(Color(0xFFFF8A65), 8f, at + Offset(0f, 86f))
            }
            SimKind.LIGHTNING -> {
                d.drawRect(Color(0xFF050914))
                lines.forEach { seg ->
                    if (seg.size >= 4) {
                        d.drawLine(Color(0x66829EFF), Offset(seg[0] * w, seg[1] * h), Offset(seg[2] * w, seg[3] * h), 9f, StrokeCap.Round)
                        d.drawLine(Color.White, Offset(seg[0] * w, seg[1] * h), Offset(seg[2] * w, seg[3] * h), 2f, StrokeCap.Round)
                    }
                }
                if (px >= 0f) {
                    var x = w / 2; var y = 0f
                    var k = 0
                    while (y < py) {
                        val nx = x + (px - x) * 0.12f + (rnd() - 0.5f) * 26f
                        val ny = y + h / 12f
                        d.drawLine(Color(0xAA82B1FF), Offset(x, y), Offset(nx, ny), 4f, StrokeCap.Round)
                        x = nx; y = ny; k++
                        if (k > 20) break
                    }
                }
            }
            SimKind.LORENZ, SimKind.STRANGE -> {
                d.drawRect(Color(0xFF070A14))
                ps.forEach { p -> d.drawCircle(faded(p.c, 0.8f), p.size, Offset(p.x * w, p.y * h)) }
                repeat(60) {
                    val x = (sin(t * 0.3f + it) * 0.3f + 0.5f) * w
                    val y = (cos(t * 0.2f + it * 1.7f) * 0.3f + 0.5f) * h
                    d.drawCircle(Color(0x22FFFFFF), 1.5f, Offset(x, y))
                }
            }
            SimKind.MAGNET, SimKind.HORSESHOE -> {
                d.drawRect(Color(0xFF0C1018))
                ps.forEach { p ->
                    val at = Offset(p.x * w, p.y * h)
                    d.drawLine(p.c, at - Offset(cos(p.a) * 5f, sin(p.a) * 5f), at + Offset(cos(p.a) * 5f, sin(p.a) * 5f), 2f)
                }
                val mx = if (px >= 0f) px else (0.5f + sin(t) * 0.25f) * w
                val my = if (py >= 0f) py else (0.5f + cos(t * 0.7f) * 0.15f) * h
                d.drawRoundRect(Color(0xFFE53935), Offset(mx - 24f, my - 8f), Size(48f, 16f), androidx.compose.ui.geometry.CornerRadius(4f))
                d.drawCircle(Color(0xFF42A5F5), 10f, Offset(mx - 24f, my))
                d.drawCircle(Color(0xFFEF5350), 10f, Offset(mx + 24f, my))
            }
            SimKind.METEOR -> {
                d.drawRect(verticalBg(w, h, Color(0x990B1024), Color(0x66102840)))
                ps.forEach { p ->
                    val at = Offset(p.x * w, p.y * h)
                    d.drawLine(faded(Color(0xFFFFE082), p.life), at - Offset(p.vx * 260f, p.vy * 260f), at, 3f, StrokeCap.Round)
                    d.drawCircle(Color.White, p.size, at)
                }
            }
            SimKind.NEURONS -> {
                d.drawRect(Color(0xFF0A0A18))
                ps.forEachIndexed { i, p ->
                    ps.forEachIndexed { j, q -> if (j > i && abs(p.x - q.x) < 0.2f) d.drawLine(Color(0x22AB47BC), Offset(p.x * w, p.y * h), Offset(q.x * w, q.y * h), 1f) }
                    val at = Offset(p.x * w, p.y * h)
                    val glow = p.life
                    if (glow > 0f) d.drawCircle(Brush.radialGradient(listOf(faded(p.c, glow), Color.Transparent), at, 26f), 26f, at)
                    d.drawCircle(p.c, p.size, at)
                }
            }
            SimKind.NEWTON -> {
                d.drawRect(Color(0xFF11151E))
                d.drawLine(Color(0xFF78909C), Offset(w / 2, 0f), Offset(w / 2, h * 0.35f), 3f)
                ps.forEach { p ->
                    val at = Offset(p.x * w, p.y * h)
                    d.drawLine(Color(0x668E9EB0), Offset(w / 2, 0f), at, 1f)
                    d.drawCircle(Brush.radialGradient(listOf(Color(0xFFECEFF1), Color(0xFF607D8B)), at, 22f), p.size, at)
                }
            }
            SimKind.ROPE -> {
                d.drawRect(Color(0xFF0B1018))
                for (i in 1 until nodes.size) d.drawLine(Color(0xFFFFB74D), Offset(nodes[i - 1].x * w, nodes[i - 1].y * h), Offset(nodes[i].x * w, nodes[i].y * h), 3f)
                nodes.forEach { d.drawCircle(Color(0xFFFFE082), it.size, Offset(it.x * w, it.y * h)) }
            }
            SimKind.SHEEPDOG -> {
                d.drawRect(verticalBg(w, h, Color(0xFF2E5030), Color(0xFF142A18)))
                d.drawRect(Color(0x33FFFFFF), Offset(w * 0.72f, h * 0.6f), Size(w * 0.24f, h * 0.32f))
                ps.drop(1).forEach { p -> d.drawCircle(Color.White, p.size, Offset(p.x * w, p.y * h)) }
                val dog = ps[0]
                d.drawCircle(Color(0xFF37474F), dog.size * 1.6f, Offset(dog.x * w, dog.y * h))
            }
            SimKind.SNAKEBOT -> {
                d.drawRect(Color(0xFF0B1410))
                ps.forEachIndexed { i, p -> d.drawCircle(p.c, p.size, Offset(p.x * w, p.y * h)) }
            }
            SimKind.SNOWFLAKE -> {
                d.drawRect(verticalBg(w, h, Color(0xFF1A2A3A), Color(0xFF0A111A)))
                val cw = w / gw; val ch = h / 16f
                for (y in 0 until 16) for (x in 0 until gw) {
                    val v = grid[at(x, y)]
                    if (v > 0.02f) d.drawRect(faded(Color(0xFFE3F4FF), v), Offset(x * cw, (15 - y) * ch), Size(cw + 1f, ch + 1f))
                }
                ps.forEach { p -> d.drawCircle(Color.White, p.size, Offset(p.x * w, p.y * h)) }
            }
            SimKind.SOLAR -> {
                d.drawRect(Color(0xFF060713))
                d.drawCircle(Brush.radialGradient(listOf(Color(0xFFFFF176), Color(0xFFF57F17), Color.Transparent), Offset(w / 2, h / 2), 70f), 60f, Offset(w / 2, h / 2))
                ps.forEachIndexed { i, p ->
                    val r = w * (0.1f + i * 0.045f)
                    d.drawCircle(Color(0x22FFFFFF), r, Offset(w / 2, h / 2), style = Stroke(1f))
                    d.drawCircle(p.c, p.size, Offset(w / 2 + cos(p.a) * r, h / 2 + sin(p.a) * r))
                }
            }
            SimKind.SUBMARINE -> {
                d.drawRect(verticalBg(w, h, Color(0xFF0B3A55), Color(0xFF03151F)))
                repeat(12) { k -> d.drawLine(Color(0xFF2E7D32), Offset(k * w / 12f, h), Offset(k * w / 12f + sin(t + k) * 14f, h * 0.6f), 6f, StrokeCap.Round) }
                ps.drop(1).forEach { b -> d.drawCircle(Color(0x88B3E5FC), b.size, Offset(b.x * w, b.y * h)) }
                val s = ps[0]
                d.drawRoundRect(s.c, Offset(s.x * w - 24f, s.y * h - 10f), Size(48f, 20f), androidx.compose.ui.geometry.CornerRadius(10f))
                d.drawCircle(Color(0xFF37474F), 6f, Offset(s.x * w + 10f, s.y * h))
            }
            SimKind.SUNFLOWER -> {
                d.drawRect(verticalBg(w, h, Color(0xFF1B3A1B), Color(0xFF0A1A0A)))
                val sun = if (px >= 0f) Offset(px, py) else Offset(w * (0.5f + sin(t * 0.2f) * 0.3f), h * 0.3f)
                d.drawCircle(Brush.radialGradient(listOf(Color(0xFFFFF176), Color.Transparent), sun, 90f), 70f, sun)
                ps.forEachIndexed { i, p ->
                    val base = Offset(p.x * w, p.y * h)
                    val tip = base + Offset(sin(p.a) * 34f, -h * (0.16f + (i % 3) * 0.03f))
                    d.drawLine(Color(0xFF66BB6A), base, tip, 3f, StrokeCap.Round)
                    d.drawCircle(Color(0xFFFFCA28), 6f, tip)
                }
            }
            SimKind.WATERBOX -> {
                d.drawRect(Color(0xFF06121E))
                ps.forEach { p -> d.drawCircle(faded(p.c, 0.8f), p.size, Offset(p.x * w, p.y * h)) }
            }
            SimKind.RIPPLEFIELD -> {
                val cw = w / gw; val ch = h / gh
                for (y in 0 until gh) for (x in 0 until gw) {
                    val v = grid[at(x, y)]
                    if (abs(v) > 0.01f) {
                        val c = if (v > 0f) Color(0xFF4FC3F7) else Color(0xFF1A237E)
                        d.drawRect(faded(c, min(0.8f, abs(v))), Offset(x * cw, y * ch), Size(cw + 1f, ch + 1f))
                    }
                }
            }
            SimKind.AUTUMN -> {
                d.drawRect(verticalBg(w, h, Color(0xFF6D4C41), Color(0xFF3E2723)))
                ps.forEach { p ->
                    val at = Offset(p.x * w, p.y * h)
                    d.drawRoundRect(p.c, at, Size(9f, 5f), androidx.compose.ui.geometry.CornerRadius(3f))
                }
            }
            SimKind.BALLPIT -> {
                d.drawRect(verticalBg(w, h, Color(0xFF263238), Color(0xFF0B0F14)))
                ps.forEach { p ->
                    val at = Offset(p.x * w, p.y * h)
                    d.drawCircle(Brush.radialGradient(listOf(p.c, Color(0xFF111111)), at, p.size), p.size, at)
                }
            }
            SimKind.BUBBLESIM -> {
                d.drawRect(verticalBg(w, h, Color(0xFF0B2B45), Color(0xFF04121F)))
                repeat(4) { k -> d.drawLine(Color(0x1122D3EE), Offset(w * (k / 4f + 0.1f), 0f), Offset(w * (k / 4f + 0.2f), h), 26f) }
                ps.forEach { p ->
                    val at = Offset(p.x * w, p.y * h)
                    d.drawCircle(Color(0x44B3E5FC), p.size, at, style = Stroke(1.5f))
                    d.drawCircle(Color(0x88E1F5FE), p.size * 0.25f, at + Offset(-p.size * 0.3f, -p.size * 0.3f))
                }
            }
            SimKind.ZENSAND -> {
                d.drawRect(Color(0xFFD7C7A3))
                val cw = w / gw; val ch = h / gh
                for (y in 0 until gh) for (x in 0 until gw) {
                    val v = grid[at(x, y)]
                    if (v > 0.02f) d.drawRect(Color(0xBB8D6B4F), Offset(x * cw, y * ch), Size(cw + 1f, ch + 1f))
                }
                ps.forEach { p -> d.drawCircle(Color(0xFFB8860B), p.size, Offset(p.x * w, p.y * h)) }
            }
            SimKind.AURORA -> {
                d.drawRect(verticalBg(w, h, Color(0xFF020611), Color(0xFF0A1730)))
                repeat(60) { i -> d.drawCircle(Color(0x88FFFFFF), 1f, Offset(rnd() * w, rnd() * h * 0.5f)) }
                for (k in 0 until 4) {
                    val path = Path()
                    for (i in 0 until 80) {
                        val x = i / 79f * w
                        val y = h * (0.2f + k * 0.13f) + sin(t * 0.7f + i * 0.08f + k + seed) * h * 0.08f
                        if (i == 0) path.moveTo(x, y) else path.lineTo(x, y)
                    }
                    d.drawPath(path, faded(PALETTE[k], 0.45f), style = Stroke(14f, cap = StrokeCap.Round))
                    d.drawPath(path, faded(Color.White, 0.12f), style = Stroke(4f))
                }
            }
            SimKind.CODERAIN -> {
                d.drawRect(Color(0xFF020A06))
                ps.forEach { p -> d.drawLine(faded(p.c, 0.8f), Offset(p.x * w, p.y * h - 26f), Offset(p.x * w, p.y * h), p.size, StrokeCap.Round) }
            }
            SimKind.INK -> {
                d.drawRect(Color(0xFFF3F0E8))
                val cw = w / gw; val ch = h / gh
                for (y in 0 until gh) for (x in 0 until gw) {
                    val v = grid[at(x, y)]
                    if (v > 0.02f) {
                        val col = PALETTE[((x / 10 + y / 10) % PALETTE.size)]
                        d.drawCircle(faded(col, min(0.6f, v)), cw, Offset(x * cw, y * ch))
                    }
                }
            }
            SimKind.WORMHOLE -> {
                d.drawRect(Color(0xFF03030A))
                ps.forEach { p ->
                    val at = Offset(p.x * w, p.y * h)
                    d.drawLine(faded(p.c, p.life), Offset(w / 2, h / 2), at, 1f)
                    d.drawCircle(p.c, p.size * p.life, at)
                }
            }
            SimKind.ALGAE -> {
                d.drawRect(Brush.radialGradient(listOf(Color(0xFF062A2A), Color(0xFF010A0A)), Offset(w / 2, h / 2), w))
                ps.forEach { p ->
                    val at = Offset(p.x * w, p.y * h)
                    d.drawCircle(Brush.radialGradient(listOf(faded(p.c, 0.55f), Color.Transparent), at, 16f), 16f, at)
                    d.drawCircle(p.c, p.size * 0.5f, at)
                }
            }
            SimKind.DNA -> {
                d.drawRect(Color(0xFF080B18))
                for (i in 0 until ps.size - 1) {
                    val a = ps[i]; val b = ps[i + 1]
                    d.drawLine(Color(0x44FFFFFF), Offset(a.x * w, a.y * h), Offset(b.x * w, b.y * h), 2f)
                }
                ps.forEach { p ->
                    val x = w * (0.5f + sin(p.life * 6.28f * 3f + t) * 0.3f)
                    d.drawCircle(p.c, p.size, Offset(x, p.y * h))
                }
            }
            SimKind.PLASMA -> {
                d.drawRect(Color(0xFF05050E))
                if (px >= 0f) {
                    repeat(4) {
                        var x = w / 2; var y = h / 4
                        var guard = 0
                        while (hypot(x - px, y - py) > 12f && guard++ < 40) {
                            val nx = x + (px - x) * 0.22f + (rnd() - 0.5f) * 30f
                            val ny = y + (py - y) * 0.22f + (rnd() - 0.5f) * 30f
                            d.drawLine(Color(0xAA42A5F5), Offset(x, y), Offset(nx, ny), 4f, StrokeCap.Round)
                            x = nx; y = ny
                            if (x < -50f || x > w + 50f || y > h + 50f) break
                        }
                    }
                }
            }
            SimKind.DOUBLEPENDULUM -> {
                d.drawRect(Color(0xFF080C14))
                val a = ps[0]; val b = ps[1]
                d.drawLine(Color(0x88FFFFFF), Offset(w / 2, h * 0.12f), Offset(a.x * w, a.y * h), 2f)
                d.drawLine(Color(0x88FFFFFF), Offset(a.x * w, a.y * h), Offset(b.x * w, b.y * h), 2f)
                d.drawCircle(a.c, a.size, Offset(a.x * w, a.y * h))
                d.drawCircle(b.c, b.size, Offset(b.x * w, b.y * h))
            }
            SimKind.NBODY -> {
                d.drawRect(Color(0xFF040610))
                ps.forEach { p ->
                    val at = Offset(p.x * w, p.y * h)
                    d.drawCircle(Brush.radialGradient(listOf(p.c, Color.Transparent), at, 30f), 22f, at)
                    d.drawCircle(p.c, p.size, at)
                }
            }
            SimKind.JELLY -> {
                d.drawRect(Brush.verticalGradient(listOf(Color(0xFF0D1C10), Color(0xFF050A06))))
                val path = Path()
                nodes.forEachIndexed { i, p -> if (i == 0) path.moveTo(p.x * w, p.y * h) else path.lineTo(p.x * w, p.y * h) }
                path.close()
                d.drawPath(path, Brush.radialGradient(listOf(Color(0xAA81C784), Color(0x443F915C)), Offset(w / 2, h / 2), w * 0.4f))
                nodes.forEach { d.drawCircle(Color(0xFFA5D6A7), 3f, Offset(it.x * w, it.y * h)) }
            }
        }
        if (ptr != null && kind !in setOf(SimKind.LENSING, SimKind.PLASMA, SimKind.CHLADNI)) {
            d.drawCircle(Color(0x33FFFFFF), 12f, Offset(px, py))
        }
    }

    private fun dense() = kind == SimKind.MURMURATION
}

@Composable
fun SimPiece(kind: SimKind) {
    val st = remember(kind) { SimState(kind).also { it.reset() } }
    val frame = remember(kind) { mutableIntStateOf(0) }
    val ptr = remember(kind) { mutableStateOf<Offset?>(null) }
    val down = remember(kind) { mutableStateOf(false) }
    LaunchedEffect(kind) {
        var last = withFrameNanos { it }
        while (true) withFrameNanos { now ->
            val dt = ((now - last) / 1e9f).coerceIn(0f, 0.05f)
            last = now
            st.step(dt, ptr.value, down.value)
            frame.intValue++
        }
    }
    KeepScreenOn()
    Canvas(Modifier.fillMaxSize().pointerInput(kind) {
        detectTapGestures { p ->
            val at = Offset(p.x / size.width, p.y / size.height)
            st.tap(at)
            ptr.value = null
            WatchSound.click()
        }
    }.pointerInput(kind) {   // its own block: detectTapGestures never returns
        detectDragGestures(
            onDragStart = { ptr.value = Offset(it.x / size.width, it.y / size.height); down.value = true; WatchSound.click() },
            onDragEnd = { down.value = false; ptr.value = null },
            onDragCancel = { down.value = false; ptr.value = null },
            onDrag = { c, _ -> c.consume(); ptr.value = Offset(c.position.x / size.width, c.position.y / size.height) }
        )
    }) {
        frame.intValue
        drawRect(Color(0xFF060912))
        st.draw(this, size.width, size.height, ptr.value)
    }
}
