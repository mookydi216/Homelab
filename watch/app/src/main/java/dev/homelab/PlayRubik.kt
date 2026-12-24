package dev.homelab

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.gestures.detectDragGestures
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.wear.compose.material.Text
import kotlin.math.abs
import kotlin.random.Random

/** One sticker: position on the cube surface, its outward normal and its colour (face index). */
internal data class Sticker(
    val x: Int, val y: Int, val z: Int,
    val nx: Int, val ny: Int, val nz: Int,
    val color: Int,
)

internal fun newCube(): List<Sticker> {
    val out = mutableListOf<Sticker>()
    fun face(nx: Int, ny: Int, nz: Int, color: Int) {
        for (a in -1..1) for (b in -1..1) {
            // All three axes use ±2, so a sticker on an edge belongs to two layers and really moves
            // between faces when either of those faces is turned.
            val a2 = a * 2
            val b2 = b * 2
            val px = if (nx != 0) nx * 2 else a2
            val py = if (ny != 0) ny * 2 else if (nz != 0) b2 else a2
            val pz = if (nz != 0) nz * 2 else b2
            out += Sticker(px, py, pz, nx, ny, nz, color)
        }
    }
    face(0, 1, 0, 0)   // U
    face(0, -1, 0, 1)  // D
    face(0, 0, 1, 2)   // F
    face(0, 0, -1, 3)  // B
    face(1, 0, 0, 4)   // R
    face(-1, 0, 0, 5)  // L
    return out
}

private fun faceOf(s: Sticker): Int = when {
    s.ny == 1 -> 0
    s.ny == -1 -> 1
    s.nz == 1 -> 2
    s.nz == -1 -> 3
    s.nx == 1 -> 4
    else -> 5
}

/** row, column of this sticker inside its own 3x3 face. */
private fun gridPos(s: Sticker): Pair<Int, Int> = when (faceOf(s)) {
    0 -> (s.z + 2) / 2 to (s.x + 2) / 2
    1 -> (2 - s.z) / 2 to (s.x + 2) / 2 // D's top edge touches F in the net
    2 -> (2 - s.y) / 2 to (s.x + 2) / 2
    3 -> (2 - s.y) / 2 to (2 - s.x) / 2
    4 -> (2 - s.y) / 2 to (2 - s.z) / 2
    else -> (2 - s.y) / 2 to (s.z + 2) / 2
}

private fun rotateSticker(s: Sticker, axis: Char, sign: Int): Sticker = when (axis) {
    'X' -> if (sign > 0) s.copy(y = -s.z, z = s.y, ny = -s.nz, nz = s.ny)
           else s.copy(y = s.z, z = -s.y, ny = s.nz, nz = -s.ny)
    'Y' -> if (sign > 0) s.copy(x = s.z, z = -s.x, nx = s.nz, nz = -s.nx)
           else s.copy(x = -s.z, z = s.x, nx = -s.nz, nz = s.nx)
    else -> if (sign > 0) s.copy(x = -s.y, y = s.x, nx = -s.ny, ny = s.nx)
            else s.copy(x = s.y, y = -s.x, nx = s.ny, ny = -s.nx)
}

internal fun turnFace(cube: List<Sticker>, face: Int, clockwise: Boolean): List<Sticker> {
    val axis = when (face) { 0, 1 -> 'Y'; 2, 3 -> 'Z'; else -> 'X' }
    val layer = if (face == 0 || face == 2 || face == 4) 2 else -2
    // Viewed from outside, clockwise is -90° about a positive axis and +90° about a negative axis.
    val base = if (clockwise) -1 else 1
    val sign = if (layer > 0) base else -base
    // Keep every sticker outside the turned layer: only its own (up to 21) stickers are rebuilt.
    val out = cube.toMutableList()
    for (i in out.indices) {
        val s = out[i]
        val inLayer = when (axis) { 'X' -> s.x == layer; 'Y' -> s.y == layer; else -> s.z == layer }
        if (inLayer) out[i] = rotateSticker(s, axis, sign)
    }
    return out
}

private fun oneColour(mask: Int) = mask != 0 && mask and (mask - 1) == 0

/** One pass, six bitmasks: no per-face filter/map/distinct allocations. */
internal fun isSolved(cube: List<Sticker>): Boolean {
    var u = 0; var d = 0; var f = 0; var b = 0; var r = 0; var l = 0
    for (s in cube) {
        val bit = 1 shl s.color
        when (faceOf(s)) {
            0 -> u = u or bit
            1 -> d = d or bit
            2 -> f = f or bit
            3 -> b = b or bit
            4 -> r = r or bit
            else -> l = l or bit
        }
    }
    return oneColour(u) && oneColour(d) && oneColour(f) && oneColour(b) && oneColour(r) && oneColour(l)
}

/**
 * Rubik's cube on the watch: an unfolded six-face net. Tap a face to select it, tap it again (or swipe,
 * or turn the crown) to twist it, double tap to shuffle. Every twist is haptic + a generated click;
 * solving plays a chime. Back, reset and sound are supplied by the play stage around this composable.
 */
@Composable
fun RubikGame() {
    val ctx = LocalContext.current
    var cube by remember { mutableStateOf(newCube()) }
    var selected by remember { mutableIntStateOf(2) }
    var moves by remember { mutableIntStateOf(0) }
    var dragX by remember { mutableIntStateOf(0) }
    var lastCrown by remember { mutableLongStateOf(0L) }

    fun turn(face: Int, clockwise: Boolean) {
        val next = turnFace(cube, face, clockwise)
        cube = next
        moves++
        buzz(ctx, 12)
        WatchSound.click()
        if (isSolved(next)) {
            Best.offer("rubik", moves)
            WatchSound.chime()
            buzz(ctx, 180, 180)
        }
    }

    fun scramble() {
        var s = newCube()
        repeat(24) { s = turnFace(s, Random.nextInt(6), Random.nextBoolean()) }
        cube = s
        moves = 0
        WatchSound.reset()
    }

    KeepScreenOn()
    Box(
        Modifier.fillMaxSize()
            .crown {
                val now = System.currentTimeMillis()
                if (abs(it) > 8f && now - lastCrown > 180L) {
                    lastCrown = now
                    turn(selected, it > 0f)
                }
            }
            .pointerInput(Unit) {
                detectTapGestures(
                    onDoubleTap = { scramble() },
                    onTap = { p ->
                        val f = faceAt(p.x, p.y, size.width.toFloat(), size.height.toFloat())
                        if (f < 0) return@detectTapGestures
                        if (f == selected) turn(f, true) else { selected = f; WatchSound.click() }
                    }
                )
            }
            .pointerInput(Unit) {
                detectDragGestures(
                    onDragStart = { dragX = 0 },
                    onDragEnd = {
                        if (abs(dragX) > 28) turn(selected, dragX > 0)
                    }
                ) { _, d -> dragX += d.x.toInt() }
            },
        contentAlignment = Alignment.Center
    ) {
        Canvas(Modifier.fillMaxSize()) {
            drawRect(Color(0xFF0B0E14))
            val cell = minOf(size.width / 12f, size.height / 9f)
            val ox = (size.width - cell * 12f) / 2f
            val oy = (size.height - cell * 9f) / 2f
            val faceOrigin = arrayOf(3 to 0, 3 to 6, 3 to 3, 9 to 3, 6 to 3, 0 to 3)
            // face plates
            faceOrigin.forEachIndexed { f, (cx, cy) ->
                drawRoundRect(
                    if (f == selected) Color(0x33FFFFFF) else Color(0x11223344),
                    Offset(ox + cx * cell - 3f, oy + cy * cell - 3f),
                    Size(cell * 3 + 6f, cell * 3 + 6f),
                    CornerRadius(5f)
                )
            }
            cube.forEach { s ->
                val (r, c) = gridPos(s)
                val (cx, cy) = faceOrigin[faceOf(s)]
                val left = ox + (cx + c) * cell
                val top = oy + (cy + r) * cell
                val pad = cell * 0.06f
                drawRoundRect(Color(0xFF05070A), Offset(left - pad, top - pad), Size(cell + pad * 2, cell + pad * 2), CornerRadius(cell * 0.12f))
                val base = PALETTE[s.color % PALETTE.size]
                drawRoundRect(base, Offset(left, top), Size(cell - pad * 2, cell - pad * 2), CornerRadius(cell * 0.1f))
                drawRect(Color(0x44FFFFFF), Offset(left + 2f, top + 2f), Size(cell - pad * 4, cell * 0.18f))
                drawRect(Color(0x33000000), Offset(left + 2f, top + cell - pad * 2 - cell * 0.18f - 2f), Size(cell - pad * 4, cell * 0.18f))
            }
        }
        Text(
            "Face ${selected + 1} · $moves turns\ntap again / swipe / crown · double tap shuffle",
            fontSize = 9.sp,
            color = Color(0xDDFFFFFF),
            textAlign = TextAlign.Center,
            modifier = Modifier.align(Alignment.BottomCenter).padding(bottom = 26.dp)
        )
    }
}

/** Which face of the unfolded net was tapped, or -1 for the gaps between faces. */
private fun faceAt(x: Float, y: Float, w: Float, h: Float): Int {
    // The Canvas draws a 12x9 net; map the tap into that same net.
    val cell = minOf(w / 12f, h / 9f)
    val ox = (w - cell * 12f) / 2f
    val oy = (h - cell * 9f) / 2f
    val cx = ((x - ox) / cell).toInt()
    val cy = ((y - oy) / cell).toInt()
    val origin = arrayOf(3 to 0, 3 to 6, 3 to 3, 9 to 3, 6 to 3, 0 to 3)
    origin.forEachIndexed { f, (fx, fy) ->
        if (cx in fx until fx + 3 && cy in fy until fy + 3) return f
    }
    return -1
}
