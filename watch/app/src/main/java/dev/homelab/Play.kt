package dev.homelab

import android.content.Context
import android.hardware.Sensor
import android.hardware.SensorEvent
import android.hardware.SensorEventListener
import android.hardware.SensorManager
import android.os.VibrationEffect
import android.os.Vibrator
import androidx.compose.foundation.background
import androidx.compose.foundation.focusable
import androidx.compose.foundation.gestures.detectDragGestures
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.MutableState
import androidx.compose.runtime.State
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.runtime.key
import androidx.compose.runtime.withFrameNanos
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.input.rotary.onRotaryScrollEvent
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import androidx.wear.compose.material.CompactChip
import androidx.wear.compose.material.ListHeader
import androidx.wear.compose.material.Text
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.collect
import kotlin.random.Random

/**
 * Play & calm (owner request 2026-11-23): 10 small games and 20 calm / fidget / simulation pieces for waiting, class
 * or focusing. Everything runs on the watch alone - no server, no network. Games keep a best score on the watch.
 * The games are in PlayGames.kt, the calm pieces in PlayCalm.kt; this file has the list and the shared helpers.
 */
data class PlayItem(val key: String, val name: String, val hint: String)

val PLAY_GAMES = listOf(
    PlayItem("merge", "Tile merge", "Swipe to join equal tiles"),
    PlayItem("reaction", "Reaction tap", "Tap the moment it turns green"),
    PlayItem("pairs", "Memory pairs", "Find the six pairs"),
    PlayItem("snake", "Snake", "Crown or tap a side to turn"),
    PlayItem("simon", "Colour echo", "Repeat the growing sequence"),
    PlayItem("slide", "Number slide", "Put 1-8 in order"),
    PlayItem("maths", "Quick maths", "30 seconds of sums"),
    PlayItem("beat", "Tap the beat", "Feel the beat, keep it going"),
    PlayItem("mines", "Mines", "Tap to open, hold to flag"),
    PlayItem("stack", "Stack", "Tap to drop the block"),
    PlayItem("rubik", "Rubik's cube", "Tap a face · swipe or crown to turn"),
)

val PLAY_CALM = listOf(
    PlayItem("breathe", "Breathing guide", "Breathe with the circle"),
    PlayItem("bubbles", "Bubble wrap", "Pop them all"),
    PlayItem("spinner", "Fidget spinner", "Flick or turn the crown"),
    PlayItem("sand", "Sand", "Tilt the watch"),
    PlayItem("lava", "Lava lamp", "Slow floating blobs"),
    PlayItem("rain", "Rain on glass", "Drops running down"),
    PlayItem("zen", "Zen garden", "Draw in the sand · double tap rakes it"),
    PlayItem("pendulum", "Pendulum wave", "In and out of step"),
    PlayItem("stars", "Starfield", "Crown sets the speed"),
    PlayItem("swirl", "Particle swirl", "Touch and drag"),
    PlayItem("fireflies", "Fireflies", "They come to your finger"),
    PlayItem("pond", "Ripple pond", "Tap the water"),
    PlayItem("toggles", "Clicky switches", "Flip them"),
    PlayItem("twist", "Colour twist", "Tap a corner to turn 4 tiles"),
    PlayItem("focus", "Focus timer", "25 min work · 5 min rest"),
    PlayItem("beads", "Counting beads", "Crown or tap to slide one"),
    PlayItem("kaleido", "Kaleidoscope", "Draw a mirrored pattern"),
    PlayItem("balls", "Gravity balls", "Tilt to roll them"),
    PlayItem("fireworks", "Fireworks", "Tap the sky"),
    PlayItem("ground", "Box breathing · 5-4-3-2-1", "Guided calm-down steps"),
)

@Composable
fun PlayScreen(nav: NavHostController) = Screen {
    item { ListHeader { Text("Play & calm", fontWeight = FontWeight.Bold) } }
    // 2026-12-02 (K4): the owner's Chaos Lab already has a Wear OS build with all 29 GPU worlds (fractals with deep zoom, slime,
    // fluid, sand, lenia, ...). Open it from here when it is installed instead of keeping a second, weaker copy of each world.
    item(key = "chaoslab") {
        val ctx = LocalContext.current
        NavChip("Chaos Lab · 29 worlds", "Opens the Chaos Lab watch app", secondary = true) {
            val launch = ctx.packageManager.getLaunchIntentForPackage("com.chaoslab.wear")
            if (launch != null) ctx.startActivity(launch.addFlags(android.content.Intent.FLAG_ACTIVITY_NEW_TASK))
            else android.widget.Toast.makeText(ctx, "Install the Chaos Lab watch app first", android.widget.Toast.LENGTH_LONG).show()
        }
    }
    item { Text("Games", fontSize = 13.sp, color = Accent) }
    PLAY_GAMES.forEach { g ->
        item(key = g.key) { NavChip(g.name, Best.label(g.key) ?: g.hint, secondary = true) { nav.navigate("play/${g.key}") } }
    }
    item { Text("Calm & fidget", fontSize = 13.sp, color = Accent) }
    PLAY_CALM.forEach { c ->
        item(key = c.key) { NavChip(c.name, c.hint, secondary = true) { nav.navigate("play/${c.key}") } }
    }
    item { Text("Simulations", fontSize = 13.sp, color = Accent) }
    PLAY_SIMS.forEach { s ->
        item(key = s.key) { NavChip(s.name, s.hint, secondary = true) { nav.navigate("play/${s.key}") } }
    }
}

/**
 * Every game and simulation gets the same three controls: back to the Play menu, reset the piece,
 * and cycle sound off / low / full. Recomposing with a new [resetTick] clears each game's own state,
 * so no piece needs to implement its own reset button.
 */
@Composable
fun PlayPiece(key: String, nav: NavHostController? = null) {
    var resetTick by remember(key) { mutableIntStateOf(0) }
    var soundLevel by remember { mutableIntStateOf(WatchSound.level) }
    val soundText = when (soundLevel) {
        WatchSound.OFF -> "♪ off"
        WatchSound.LOW -> "♪ low"
        else -> "♪ full"
    }
    DisposableEffect(Unit) {
        WatchSound.load()
        soundLevel = WatchSound.level
        if (WatchSound.enabled) WatchSound.startMusic()
        onDispose { WatchSound.stopMusic() }
    }
    // Stop the ambient bed the moment an audiobook starts; resume when it stops.
    LaunchedEffect(Unit) {
        Player.now.collect { now ->
            if (now?.playing == true) WatchSound.stopMusic()
            else if (WatchSound.enabled) WatchSound.startMusic()
        }
    }
    Box(Modifier.fillMaxSize().background(Field)) {
        key(resetTick) {
            when (key) {
                "merge" -> MergeGame(); "reaction" -> ReactionGame(); "pairs" -> PairsGame(); "snake" -> SnakeGame()
                "simon" -> SimonGame(); "slide" -> SlideGame(); "maths" -> MathsGame(); "beat" -> BeatGame()
                "mines" -> MinesGame(); "stack" -> StackGame(); "rubik" -> RubikGame()
                "breathe" -> BreatheCalm(); "bubbles" -> BubblesCalm(); "spinner" -> SpinnerCalm(); "sand" -> SandCalm()
                "lava" -> LavaCalm(); "rain" -> RainCalm(); "zen" -> ZenCalm(); "pendulum" -> PendulumCalm()
                "stars" -> StarsCalm(); "swirl" -> SwirlCalm(); "fireflies" -> FirefliesCalm(); "pond" -> PondCalm()
                "toggles" -> TogglesCalm(); "twist" -> TwistCalm(); "focus" -> FocusCalm(); "beads" -> BeadsCalm()
                "kaleido" -> KaleidoCalm(); "balls" -> BallsCalm(); "fireworks" -> FireworksCalm(); "ground" -> GroundCalm()
                else -> SimKind.values().firstOrNull { it.name.equals(key, ignoreCase = true) }?.let { SimPiece(it) }
                    ?: Centered { Small("Unknown play item") }
            }
        }
        Row(
            Modifier.align(Alignment.TopCenter).padding(top = 4.dp),
            horizontalArrangement = Arrangement.spacedBy(2.dp),
        ) {
            CompactChip(onClick = {
                WatchSound.back()
                nav?.let { if (!it.popBackStack()) it.navigate("play") }
            }, label = { Text("← menu") })
            CompactChip(onClick = { resetTick++; WatchSound.reset() }, label = { Text("↻") })
            CompactChip(
                onClick = {
                    val next = WatchSound.cycle()
                    soundLevel = next
                    if (next != WatchSound.OFF) WatchSound.startMusic()
                    WatchSound.click()
                },
                label = { Text(soundText) }
            )
        }
    }
}

// ------------------------------------------------------------------------------------------------ shared helpers

/** Best scores, kept on the watch. */
object Best {
    private fun sp() = Shelf.app.getSharedPreferences("play", Context.MODE_PRIVATE)
    private val labels = mapOf("merge" to "Best tile", "reaction" to "Best", "pairs" to "Fewest flips", "snake" to "Best length",
        "simon" to "Best run", "slide" to "Fewest moves", "maths" to "Best", "beat" to "Closest", "mines" to "Fastest",
        "stack" to "Highest", "rubik" to "Fewest turns")
    private val units = mapOf("reaction" to " ms", "beat" to " ms off", "mines" to " s")
    private val lowerWins = setOf("reaction", "pairs", "slide", "beat", "mines", "rubik")

    fun get(key: String): Int? = runCatching { sp().getInt(key, -1) }.getOrDefault(-1).takeIf { it >= 0 }

    /** Store [v] if it beats the old best. Returns true for a new best. */
    fun offer(key: String, v: Int): Boolean {
        val old = get(key)
        val better = old == null || (if (key in lowerWins) v < old else v > old)
        if (better) runCatching { sp().edit().putInt(key, v).apply() }
        return better
    }

    fun label(key: String): String? = get(key)?.let { "${labels[key] ?: "Best"}: $it${units[key] ?: ""}" }
}

fun buzz(ctx: Context, ms: Long = 18, strength: Int = VibrationEffect.DEFAULT_AMPLITUDE) {
    runCatching { ctx.getSystemService(Vibrator::class.java)?.vibrate(VibrationEffect.createOneShot(ms, strength)) }
}

/** Seconds since this piece opened, updated every frame - reading it in a Canvas redraws every frame. */
@Composable
fun rememberClock(): State<Float> {
    val t = remember { mutableFloatStateOf(0f) }
    LaunchedEffect(Unit) {
        // Review WATCH-05: about 30 updates a second (was every frame): half the redraws, same look on a watch.
        val start = withFrameNanos { it }
        var last = 0L
        while (true) withFrameNanos { now ->
            if (now - last >= 32_000_000L) { last = now; t.floatValue = (now - start) / 1e9f }
        }
    }
    return t
}

/** Which way is down on the screen, from the watch's tilt (x right, y down), about -1..1 each. */
@Composable
fun rememberTilt(): State<Offset> {
    val ctx = LocalContext.current
    val st = remember { mutableStateOf(Offset(0f, 1f)) }
    DisposableEffect(Unit) {
        val sm = ctx.getSystemService(SensorManager::class.java)
        val l = object : SensorEventListener {
            // Review WATCH-05: ~16 Hz (SENSOR_DELAY_UI) and a small dead band, so a still wrist writes nothing.
            override fun onSensorChanged(e: SensorEvent) {
                val next = Offset(-e.values[0] / 9.81f, e.values[1] / 9.81f)
                if ((next - st.value).getDistance() > 0.015f) st.value = next
            }
            override fun onAccuracyChanged(s: Sensor?, a: Int) {}
        }
        sm?.getDefaultSensor(Sensor.TYPE_ACCELEROMETER)?.let { sm.registerListener(l, it, SensorManager.SENSOR_DELAY_UI) }
        onDispose { sm?.unregisterListener(l) }
    }
    return st
}

/** Turning the crown / bezel calls [on] with the scroll amount. */
@Composable
fun Modifier.crown(on: (Float) -> Unit): Modifier {
    val f = remember { FocusRequester() }
    LaunchedEffect(Unit) { runCatching { f.requestFocus() } }
    return this.onRotaryScrollEvent { on(it.verticalScrollPixels); true }.focusRequester(f).focusable()
}

/** Keep the screen on while a timer or game needs it. */
@Composable
fun KeepScreenOn(on: Boolean = true) {
    val view = androidx.compose.ui.platform.LocalView.current
    DisposableEffect(on) { view.keepScreenOn = on; onDispose { view.keepScreenOn = false } }
}

@Composable
fun Centered(content: @Composable () -> Unit) =
    Box(Modifier.fillMaxSize().padding(18.dp), contentAlignment = Alignment.Center) { content() }

@Composable
fun Small(text: String, color: Color = Dim) = Text(text, fontSize = 12.sp, color = color, textAlign = TextAlign.Center)

@Composable
fun Cell(size: Int, color: Color, round: Boolean = false, modifier: Modifier = Modifier, content: @Composable () -> Unit = {}) =
    Box(modifier.size(size.dp).clip(if (round) CircleShape else RoundedCornerShape(6.dp)).background(color), contentAlignment = Alignment.Center) { content() }

val PALETTE = listOf(Color(0xFFEF5350), Color(0xFF42A5F5), Color(0xFF66BB6A), Color(0xFFFFCA28), Color(0xFFAB47BC), Color(0xFF26C6DA))
