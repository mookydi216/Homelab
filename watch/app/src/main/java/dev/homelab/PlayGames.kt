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
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.wear.compose.material.Text
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlin.math.abs
import kotlin.random.Random

// ------------------------------------------------------------------------------------------------ 1. Tile merge
@Composable
fun MergeGame() {
    val ctx = LocalContext.current
    var grid by remember { mutableStateOf(spawn(spawn(IntArray(16)))) }
    var score by remember { mutableIntStateOf(0) }
    var drag by remember { mutableStateOf(Offset.Zero) }
    val over = (0 until 4).none { d -> move(grid, d).first.contentEquals(grid).not() }
    Column(Modifier.fillMaxSize().pointerInput(Unit) {
        detectDragGestures(onDragStart = { drag = Offset.Zero }, onDrag = { c, d -> c.consume(); drag += d }, onDragEnd = {
            val d = if (abs(drag.x) > abs(drag.y)) (if (drag.x < 0) 0 else 1) else (if (drag.y < 0) 2 else 3)
            if (maxOf(abs(drag.x), abs(drag.y)) > 30) {
                val (g, got) = move(grid, d)
                if (!g.contentEquals(grid)) { grid = spawn(g); score += got; if (got > 0) buzz(ctx, 12) }
            }
        })
    }, horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.Center) {
        Small(if (over) "No moves · tap to restart" else "Score $score", if (over) Accent else Dim)
        Spacer(Modifier.height(4.dp))
        for (r in 0 until 4) Row(horizontalArrangement = Arrangement.spacedBy(3.dp)) {
            for (c in 0 until 4) {
                val v = grid[r * 4 + c]
                val shade = if (v == 0) Color(0xFF1E2430) else PALETTE[(Integer.numberOfTrailingZeros(v) - 1) % PALETTE.size]
                Cell(30, shade, modifier = Modifier.clickable(enabled = over) { Best.offer("merge", grid.max()); grid = spawn(spawn(IntArray(16))); score = 0 }) {
                    if (v > 0) Text("$v", fontSize = if (v < 100) 13.sp else 10.sp, fontWeight = FontWeight.Bold, color = Color.White)
                }
            }
            Spacer(Modifier.height(3.dp))
        }
    }
    LaunchedEffect(over) { if (over) Best.offer("merge", grid.max()) }
}

private fun spawn(g: IntArray): IntArray {
    val free = g.indices.filter { g[it] == 0 }
    if (free.isEmpty()) return g
    return g.copyOf().also { it[free.random()] = if (Random.nextInt(10) == 0) 4 else 2 }
}

/** dir 0 left, 1 right, 2 up, 3 down. Returns the new grid and the points made. */
private fun move(g: IntArray, dir: Int): Pair<IntArray, Int> {
    val out = g.copyOf(); var pts = 0
    for (k in 0 until 4) {
        val idx = (0 until 4).map { i -> when (dir) { 0 -> k * 4 + i; 1 -> k * 4 + 3 - i; 2 -> i * 4 + k; else -> (3 - i) * 4 + k } }
        val vals = idx.map { g[it] }.filter { it != 0 }.toMutableList()
        val merged = mutableListOf<Int>(); var i = 0
        while (i < vals.size) {
            if (i + 1 < vals.size && vals[i] == vals[i + 1]) { merged += vals[i] * 2; pts += vals[i] * 2; i += 2 } else { merged += vals[i]; i++ }
        }
        idx.forEachIndexed { n, at -> out[at] = merged.getOrElse(n) { 0 } }
    }
    return out to pts
}

// ------------------------------------------------------------------------------------------------ 2. Reaction tap
@Composable
fun ReactionGame() {
    val ctx = LocalContext.current
    var phase by remember { mutableStateOf("idle") }     // idle, wait, go, done, early
    var goAt by remember { mutableLongStateOf(0L) }
    var result by remember { mutableIntStateOf(0) }
    LaunchedEffect(phase) {
        if (phase == "wait") { delay(Random.nextLong(1500, 4000)); goAt = System.nanoTime(); phase = "go"; buzz(ctx, 30) }
    }
    val color = when (phase) { "wait" -> Color(0xFF8E2A2A); "go" -> Color(0xFF2E7D32); else -> Color(0xFF1E2430) }
    Box(Modifier.fillMaxSize().clickable {
        when (phase) {
            "idle", "done", "early" -> phase = "wait"
            "wait" -> phase = "early"
            "go" -> { result = ((System.nanoTime() - goAt) / 1_000_000).toInt(); Best.offer("reaction", result); phase = "done" }
        }
    }, contentAlignment = Alignment.Center) {
        Cell(150, color, round = true) {
            Text(when (phase) {
                "idle" -> "Tap to start"; "wait" -> "Wait for green…"; "go" -> "TAP!"
                "early" -> "Too soon!\nTap to retry"; else -> "$result ms\n${Best.label("reaction")}"
            }, fontSize = 14.sp, color = Color.White, textAlign = androidx.compose.ui.text.style.TextAlign.Center)
        }
    }
}

// ------------------------------------------------------------------------------------------------ 3. Memory pairs
@Composable
fun PairsGame() {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    var deck by remember { mutableStateOf((listOf("★", "♥", "♦", "♣", "☀", "☂") * 2).shuffled()) }
    val open = remember { mutableStateListOf<Int>() }
    val found = remember { mutableStateListOf<Int>() }
    var flips by remember { mutableIntStateOf(0) }
    val won = found.size == deck.size
    Column(Modifier.fillMaxSize(), horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.Center) {
        Small(if (won) "Done in $flips flips · tap to replay" else "Flips $flips", if (won) Accent else Dim)
        Spacer(Modifier.height(4.dp))
        for (r in 0 until 3) {
            Row(horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                for (c in 0 until 4) {
                    val i = r * 4 + c
                    val shown = i in open || i in found
                    Cell(32, if (i in found) Color(0xFF2E7D32) else if (shown) Color(0xFF3949AB) else Color(0xFF263040),
                        modifier = Modifier.clickable {
                            if (won) { deck = deck.shuffled(); open.clear(); found.clear(); flips = 0; return@clickable }
                            if (shown || open.size >= 2) return@clickable
                            open += i; flips++
                            if (open.size == 2) {
                                if (deck[open[0]] == deck[open[1]]) { found += open; open.clear(); buzz(ctx, 25); if (found.size == deck.size) Best.offer("pairs", flips) }
                                else scope.launch { delay(650); open.clear() }
                            }
                        }) { if (shown) Text(deck[i], fontSize = 18.sp, color = Color.White) }
                }
            }
            Spacer(Modifier.height(4.dp))
        }
    }
}

private operator fun <T> List<T>.times(n: Int): List<T> = (1..n).flatMap { this }

// ------------------------------------------------------------------------------------------------ 4. Snake
@Composable
fun SnakeGame() {
    val ctx = LocalContext.current
    val n = 12
    var body by remember { mutableStateOf(listOf(6 to 6, 5 to 6, 4 to 6)) }
    var dir by remember { mutableIntStateOf(0) }            // 0 right, 1 down, 2 left, 3 up
    var food by remember { mutableStateOf(9 to 3) }
    var dead by remember { mutableStateOf(false) }
    var crownAcc by remember { mutableStateOf(0f) }
    KeepScreenOn(!dead)
    LaunchedEffect(dead) {
        while (!dead) {
            delay((230 - body.size * 4).coerceAtLeast(110).toLong())
            val (hx, hy) = body.first()
            val nh = when (dir) { 0 -> hx + 1 to hy; 1 -> hx to hy + 1; 2 -> hx - 1 to hy; else -> hx to hy - 1 }
            if (nh.first !in 0 until n || nh.second !in 0 until n || nh in body) { dead = true; buzz(ctx, 120); Best.offer("snake", body.size); break }
            body = if (nh == food) {
                buzz(ctx, 15)
                var f: Pair<Int, Int>
                do { f = Random.nextInt(n) to Random.nextInt(n) } while (f in body || f == nh)
                food = f; listOf(nh) + body
            } else listOf(nh) + body.dropLast(1)
        }
    }
    Box(Modifier.fillMaxSize().crown { d -> crownAcc += d; if (abs(crownAcc) > 40) { dir = (dir + if (crownAcc > 0) 1 else 3) % 4; crownAcc = 0f } }
        .pointerInput(dead) {
            detectTapGestures { p ->
                if (dead) { body = listOf(6 to 6, 5 to 6, 4 to 6); dir = 0; dead = false }
                else dir = (dir + if (p.x > size.width / 2) 1 else 3) % 4
            }
        }) {
        Canvas(Modifier.fillMaxSize()) {
            val side = size.minDimension * 0.72f; val cell = side / n
            val o = Offset((size.width - side) / 2, (size.height - side) / 2)
            drawRect(Color(0xFF151B26), o, Size(side, side))
            drawRoundRect(Color(0xFFFF7043), o + Offset(food.first * cell, food.second * cell), Size(cell, cell), CornerRadius(cell / 2))
            body.forEachIndexed { i, (x, y) ->
                drawRoundRect(if (i == 0) Color(0xFF9CCC65) else Color(0xFF66BB6A), o + Offset(x * cell + 1, y * cell + 1), Size(cell - 2, cell - 2), CornerRadius(3f))
            }
        }
        if (dead) Centered { Text("Length ${body.size}\n${Best.label("snake")}\nTap to play", fontSize = 13.sp, color = Color.White,
            textAlign = androidx.compose.ui.text.style.TextAlign.Center) }
    }
}

// ------------------------------------------------------------------------------------------------ 5. Colour echo
@Composable
fun SimonGame() {
    val ctx = LocalContext.current
    val seq = remember { mutableStateListOf<Int>() }
    var lit by remember { mutableIntStateOf(-1) }
    var pos by remember { mutableIntStateOf(0) }
    var phase by remember { mutableStateOf("idle") }   // idle, show, input, over
    LaunchedEffect(phase) {
        if (phase == "show") {
            delay(500)
            for (c in seq) { lit = c; buzz(ctx, 30); delay(450); lit = -1; delay(180) }
            pos = 0; phase = "input"
        }
    }
    Column(Modifier.fillMaxSize(), horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.Center) {
        Small(when (phase) { "idle" -> "Tap a colour to start"; "show" -> "Watch…"; "input" -> "Your turn (${pos + 1}/${seq.size})"
            else -> "Run ${seq.size - 1} · tap to retry" }, if (phase == "over") Accent else Dim)
        Spacer(Modifier.height(4.dp))
        for (r in 0 until 2) {
            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                for (c in 0 until 2) {
                    val k = r * 2 + c
                    Cell(58, PALETTE[k].copy(alpha = if (lit == k) 1f else 0.45f), modifier = Modifier.clickable {
                        when (phase) {
                            "idle", "over" -> { seq.clear(); seq += Random.nextInt(4); phase = "show" }
                            "input" -> {
                                lit = k; buzz(ctx, 15)
                                if (seq[pos] != k) { phase = "over"; Best.offer("simon", seq.size - 1); buzz(ctx, 150) }
                                else if (++pos == seq.size) { seq += Random.nextInt(4); phase = "show" }
                            }
                        }
                    })
                }
            }
            Spacer(Modifier.height(6.dp))
        }
    }
    LaunchedEffect(lit, phase) { if (phase == "input" && lit >= 0) { delay(200); lit = -1 } }
}

// ------------------------------------------------------------------------------------------------ 6. Number slide
@Composable
fun SlideGame() {
    val ctx = LocalContext.current
    fun shuffled(): List<Int> {
        val t = (1..8).toMutableList().also { it += 0 }
        repeat(150) { val b = t.indexOf(0); val m = neighbours(b).random(); t[b] = t[m]; t[m] = 0 }
        return t
    }
    var tiles by remember { mutableStateOf(shuffled()) }
    var moves by remember { mutableIntStateOf(0) }
    val solved = tiles == (1..8).toList() + 0
    Column(Modifier.fillMaxSize(), horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.Center) {
        Small(if (solved) "Solved in $moves · tap to play again" else "Moves $moves", if (solved) Accent else Dim)
        Spacer(Modifier.height(4.dp))
        for (r in 0 until 3) {
            Row(horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                for (c in 0 until 3) {
                    val i = r * 3 + c; val v = tiles[i]
                    Cell(40, if (v == 0) Color.Transparent else Color(0xFF3949AB), modifier = Modifier.clickable {
                        if (solved) { tiles = shuffled(); moves = 0; return@clickable }
                        val b = tiles.indexOf(0)
                        if (i in neighbours(b)) {
                            tiles = tiles.toMutableList().also { it[b] = v; it[i] = 0 }; moves++; buzz(ctx, 10)
                            if (tiles == (1..8).toList() + 0) Best.offer("slide", moves)
                        }
                    }) { if (v > 0) Text("$v", fontSize = 18.sp, fontWeight = FontWeight.Bold, color = Color.White) }
                }
            }
            Spacer(Modifier.height(4.dp))
        }
    }
}

private fun neighbours(i: Int) = listOfNotNull(if (i % 3 > 0) i - 1 else null, if (i % 3 < 2) i + 1 else null,
    if (i >= 3) i - 3 else null, if (i < 6) i + 3 else null)

// ------------------------------------------------------------------------------------------------ 7. Quick maths
@Composable
fun MathsGame() {
    val ctx = LocalContext.current
    fun question(): Triple<String, Int, List<Int>> {
        val a = Random.nextInt(2, 13); val b = Random.nextInt(2, 13)
        val (q, ans) = when (Random.nextInt(3)) { 0 -> "$a + $b" to a + b; 1 -> "${a + b} − $b" to a; else -> "$a × $b" to a * b }
        val opts = (setOf(ans) + generateSequence { ans + Random.nextInt(-6, 7) }.filter { it != ans && it >= 0 }.take(2)).shuffled()
        return Triple(q, ans, opts)
    }
    var q by remember { mutableStateOf(question()) }
    var score by remember { mutableIntStateOf(0) }
    var left by remember { mutableIntStateOf(-1) }      // -1 = not started
    LaunchedEffect(left > 0) { while (left > 0) { delay(1000); left-- }; if (left == 0) Best.offer("maths", score) }
    KeepScreenOn(left > 0)
    Column(Modifier.fillMaxSize(), horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.Center) {
        if (left <= 0) {
            Text(if (left == 0) "Score $score" else "Quick maths", fontSize = 18.sp, color = Color.White)
            Small(Best.label("maths") ?: "30 seconds")
            Spacer(Modifier.height(8.dp))
            Cell(90, Color(0xFF3949AB), round = true, modifier = Modifier.clickable { score = 0; q = question(); left = 30 }) { Text("Start", color = Color.White) }
        } else {
            Small("${left}s · $score right")
            Text(q.first, fontSize = 26.sp, fontWeight = FontWeight.Bold, color = Color.White)
            Spacer(Modifier.height(8.dp))
            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                q.third.forEach { o ->
                    Cell(46, Color(0xFF263040), round = true, modifier = Modifier.clickable {
                        if (o == q.second) { score++; buzz(ctx, 12) } else buzz(ctx, 80)
                        q = question()
                    }) { Text("$o", fontSize = 15.sp, color = Color.White) }
                }
            }
        }
    }
}

// ------------------------------------------------------------------------------------------------ 8. Tap the beat
@Composable
fun BeatGame() {
    val ctx = LocalContext.current
    var phase by remember { mutableStateOf("idle") }     // idle, listen, tap, done
    var interval by remember { mutableLongStateOf(700L) }
    var t0 by remember { mutableLongStateOf(0L) }
    val taps = remember { mutableStateListOf<Long>() }
    var flash by remember { mutableStateOf(false) }
    var result by remember { mutableIntStateOf(0) }
    LaunchedEffect(phase) {
        if (phase == "listen") {
            interval = Random.nextLong(520, 860)
            repeat(4) { flash = true; buzz(ctx, 40); t0 = System.currentTimeMillis(); delay(120); flash = false; delay(interval - 120) }
            taps.clear(); phase = "tap"
        }
    }
    Box(Modifier.fillMaxSize().clickable {
        when (phase) {
            "idle", "done" -> phase = "listen"
            "tap" -> {
                taps += System.currentTimeMillis(); buzz(ctx, 10)
                if (taps.size == 8) {
                    result = taps.mapIndexed { k, t -> abs(t - (t0 + (k + 1) * interval)) }.average().toInt()
                    Best.offer("beat", result); phase = "done"
                }
            }
        }
    }, contentAlignment = Alignment.Center) {
        Cell(140, if (flash) Accent else Color(0xFF1E2430), round = true) {
            Text(when (phase) {
                "idle" -> "Tap to start\nfeel 4 beats,\nthen tap 8 more"; "listen" -> "Feel the beat…"
                "tap" -> "Keep tapping\n${taps.size}/8"; else -> "$result ms off\n${Best.label("beat")}"
            }, fontSize = 13.sp, color = Color.White, textAlign = androidx.compose.ui.text.style.TextAlign.Center)
        }
    }
}

// ------------------------------------------------------------------------------------------------ 9. Mines
@Composable
fun MinesGame() {
    val ctx = LocalContext.current
    val n = 6; val count = 6
    var mines by remember { mutableStateOf(emptySet<Int>()) }
    val opened = remember { mutableStateListOf<Int>() }
    val flags = remember { mutableStateListOf<Int>() }
    var state by remember { mutableStateOf("play") }     // play, won, lost
    var started by remember { mutableLongStateOf(0L) }
    fun around(i: Int) = (-1..1).flatMap { dy -> (-1..1).map { dx -> dx to dy } }.filter { it != 0 to 0 }
        .map { (dx, dy) -> (i % n + dx) to (i / n + dy) }.filter { (x, y) -> x in 0 until n && y in 0 until n }.map { (x, y) -> y * n + x }
    fun open(i: Int) {
        if (i in opened || i in flags) return
        opened += i
        if (around(i).none { it in mines }) around(i).forEach { open(it) }
    }
    fun reset() { mines = emptySet(); opened.clear(); flags.clear(); state = "play" }
    Column(Modifier.fillMaxSize(), horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.Center) {
        Small(when (state) { "won" -> "Cleared! ${Best.label("mines")} · tap"; "lost" -> "Boom · tap to retry"; else -> "${count - flags.size} mines left" },
            if (state == "play") Dim else Accent)
        Spacer(Modifier.height(3.dp))
        for (r in 0 until n) {
            Row(horizontalArrangement = Arrangement.spacedBy(2.dp)) {
                for (c in 0 until n) {
                    val i = r * n + c
                    val isOpen = i in opened || (state == "lost" && i in mines)
                    val near = around(i).count { it in mines }
                    Cell(21, when { state == "lost" && i in mines -> Color(0xFFC62828); isOpen -> Color(0xFF2A3344); else -> Color(0xFF3F4B63) },
                        modifier = Modifier.pointerInput(state, mines, opened.size, flags.size) {
                            detectTapGestures(onLongPress = {
                                if (state == "play" && i !in opened) { if (i in flags) flags.remove(i) else flags += i; buzz(ctx, 20) }
                            }, onTap = {
                                if (state != "play") { reset(); return@detectTapGestures }
                                if (mines.isEmpty()) {
                                    mines = (0 until n * n).filter { it != i && it !in around(i) }.shuffled().take(count).toSet()
                                    started = System.currentTimeMillis()
                                }
                                if (i in flags) return@detectTapGestures
                                if (i in mines) { state = "lost"; buzz(ctx, 200) } else open(i)
                                if (state == "play" && opened.size == n * n - count) {
                                    state = "won"; Best.offer("mines", ((System.currentTimeMillis() - started) / 1000).toInt())
                                }
                            })
                        }) {
                        when {
                            state == "lost" && i in mines -> Text("✹", fontSize = 11.sp, color = Color.White)
                            i in flags -> Text("⚑", fontSize = 11.sp, color = Color(0xFFFFCA28))
                            isOpen && near > 0 -> Text("$near", fontSize = 11.sp, color = PALETTE[(near - 1) % PALETTE.size])
                        }
                    }
                }
            }
            Spacer(Modifier.height(2.dp))
        }
    }
}

// ------------------------------------------------------------------------------------------------ 10. Stack
@Composable
fun StackGame() {
    val ctx = LocalContext.current
    val clock by rememberClock()
    val layers = remember { mutableStateListOf(0.3f to 0.4f) }      // (left, width) as parts of the board width
    var since by remember { mutableStateOf(0f) }
    var over by remember { mutableStateOf(false) }
    val speed = 0.45f + layers.size * 0.03f
    val w = layers.last().second
    val travel = 1f - w
    val ph = ((clock - since) * speed / travel.coerceAtLeast(0.05f)) % 2f
    val x = (if (ph < 1f) ph else 2f - ph) * travel
    KeepScreenOn(!over)
    Box(Modifier.fillMaxSize().clickable {
        if (over) { layers.clear(); layers += 0.3f to 0.4f; over = false; since = clock; return@clickable }
        val (pl, pw) = layers.last()
        val l = maxOf(x, pl); val r = minOf(x + w, pl + pw)
        if (r <= l) { over = true; Best.offer("stack", layers.size - 1); buzz(ctx, 150) }
        else { layers += l to (r - l); since = clock; buzz(ctx, 15) }
    }) {
        Canvas(Modifier.fillMaxSize()) {
            val bw = size.width * 0.66f; val left = (size.width - bw) / 2; val h = size.height * 0.07f
            val shown = layers.takeLast(7)
            val base = size.height * 0.78f
            shown.forEachIndexed { k, (l, lw) ->
                drawRect(PALETTE[(layers.size - shown.size + k) % PALETTE.size], Offset(left + l * bw, base - k * h), Size(lw * bw, h - 2))
            }
            if (!over) drawRect(Color.White.copy(alpha = 0.85f), Offset(left + x * bw, base - shown.size * h), Size(w * bw, h - 2))
        }
        Box(Modifier.fillMaxSize(), contentAlignment = Alignment.TopCenter) {
            Column(horizontalAlignment = Alignment.CenterHorizontally) {
                Spacer(Modifier.height(30.dp))
                Small(if (over) "Height ${layers.size - 1} · tap to retry" else "Height ${layers.size - 1}", if (over) Accent else Dim)
            }
        }
    }
}
