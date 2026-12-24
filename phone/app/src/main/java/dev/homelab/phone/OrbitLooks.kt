package dev.homelab.phone

import android.content.Context
import android.os.Build
import android.os.SystemClock
import android.widget.Toast
import androidx.compose.animation.core.Animatable
import androidx.compose.animation.core.LinearEasing
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.tween
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.Spacer
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.composed
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.draw.drawWithContent
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.BlendMode
import androidx.compose.ui.graphics.BlurEffect
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.addOutline
import androidx.compose.ui.graphics.drawOutline
import androidx.compose.ui.graphics.PathMeasure
import androidx.compose.ui.graphics.Shape
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.TileMode
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.input.nestedscroll.NestedScrollConnection
import androidx.compose.ui.input.nestedscroll.NestedScrollSource
import androidx.compose.ui.input.nestedscroll.nestedScroll
import androidx.compose.ui.input.pointer.PointerEventPass
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlin.random.Random

/**
 * 2026-12-07 (owner picks from "Orbit Picks III", 41-60): the look extras. Each one can be switched off in
 * Settings > Look > Extras; all are on by default except where noted.
 */
object LookPrefs {
    /** key, label, explanation - the switches shown in Settings. */
    val ITEMS = listOf(
        Triple("holo", "Holographic covers", "A soft rainbow sheen on covers that moves as you tilt the phone"),
        Triple("bleed", "Colour bleed glass", "Glass cards pick up the sky's colour along their edges"),
        Triple("coverGlow", "Cover glow", "Covers cast a soft glow in their own colour"),
        Triple("livingEdge", "Living edge", "A slow light runs round the card you are on"),
        Triple("liquidDock", "Liquid dock", "The dock's highlight flows from tab to tab"),
        Triple("bookType", "Book type in Read", "The Read tab uses a book serif for titles"),
        Triple("weatherSky", "Weather in the sky", "Rain, snow, cloud or fog over the sky when it is like that outside"),
        Triple("realSky", "Real sky outside", "The sky follows the sun: dawn colours, bright days, dark nights"),
        Triple("lamp", "Lamp light", "Light falls from the top: cards are brighter on top with a soft shadow below"),
        Triple("cometBars", "Comet progress bars", "Progress bars get a bright head and a fading tail"),
        Triple("touchStars", "Stars that answer touch", "Stars near your finger brighten and drift away"),
        Triple("bento", "Bento Home", "Home's pinned tiles in mixed sizes: your most used one is big"),
        Triple("cinematic", "Cinematic Watch hero", "The top film fills the screen and slides slower than the page"),
        Triple("constellations", "Constellations", "Books in a series are joined by faint star lines"),
    )
    private val flags = mutableStateMapOf<String, Boolean>()
    var iconStyle by mutableStateOf("line")
        private set
    val ICON_STYLES = listOf("line" to "Line", "duo" to "Duotone", "fill" to "Filled")

    private fun on(k: String) = flags[k] ?: true
    val holo get() = on("holo")
    val bleed get() = on("bleed")
    val focusBlur get() = false   // 2026-12-08 (owner: "remove the scroll blur")
    val coverGlow get() = on("coverGlow")
    val livingEdge get() = on("livingEdge")
    val liquidDock get() = on("liquidDock")
    val bookType get() = on("bookType")
    val weatherSky get() = on("weatherSky")
    val realSky get() = on("realSky")
    val lamp get() = on("lamp")
    val cometBars get() = on("cometBars")
    val touchStars get() = on("touchStars")
    val bento get() = on("bento")
    val cinematic get() = on("cinematic")
    val constellations get() = on("constellations")

    fun isOn(k: String) = on(k)
    private fun sp(ctx: Context) = ctx.getSharedPreferences("ui", Context.MODE_PRIVATE)
    fun load(ctx: Context) {
        val s = sp(ctx)
        ITEMS.forEach { (k, _, _) -> flags[k] = s.getBoolean("lx_$k", true) }
        iconStyle = s.getString("lx_icons", "line") ?: "line"
    }
    fun set(ctx: Context, k: String, v: Boolean) { flags[k] = v; sp(ctx).edit().putBoolean("lx_$k", v).apply() }
    fun setIcons(ctx: Context, v: String) { iconStyle = v; sp(ctx).edit().putString("lx_icons", v).apply() }
}

/** Settings > Look: the extras switches and the icon style chips (pick 58). */
@Composable
fun LookExtrasSettings() {
    val ctx = LocalContext.current
    Lbl("Icon style")
    ChipRow { LookPrefs.ICON_STYLES.forEach { (k, l) -> HlChip(l, LookPrefs.iconStyle == k) { LookPrefs.setIcons(ctx, k) } } }
    Spacer(Modifier.height(4.dp))
    Lbl("Extras")
    LookPrefs.ITEMS.forEach { (k, label, sub) -> SwitchRow(label, sub, LookPrefs.isOn(k)) { LookPrefs.set(ctx, k, it) } }
}

// ------------------------------------------------------------------ 43: paper grain behind "Ink and paper"

@Composable
fun PaperGrain(ink: Color, modifier: Modifier = Modifier) {
    val dots = remember { val r = Random(7); List(1800) { Triple(r.nextFloat(), r.nextFloat(), r.nextFloat()) } }
    Canvas(modifier) {
        for ((x, y, a) in dots) drawCircle(ink.copy(alpha = .025f + a * .045f), radius = .6f + a * .9f, center = Offset(x * size.width, y * size.height))
        drawRect(Brush.radialGradient(listOf(Color.Transparent, ink.copy(alpha = .08f)), radius = size.maxDimension * .8f))
    }
}

// ------------------------------------------------------------------ 45 / 56 / 36: what the root sees of touches and scrolling

/** 45: the last time anything scrolled (uptime ms). */
object ScrollDim { var lastKick by mutableLongStateOf(0L) }

/** 56: where a finger is on the screen (root coordinates, -1 = none) and when it last moved. */
// 2026-12-08 (owner: "Mars Dusk is slow, the other looks are fast"): plain fields, not Compose state - a finger moving at
// 120 Hz used to redraw the whole star layer on every move. The sky reads them on its own tick.
object SkyTouch {
    @Volatile var x = -1f
    @Volatile var y = -1f
    @Volatile var at = 0L
}

/** The sky's clock (seconds), advanced only on the sky's own slow tick, so effects that follow it share one frame rate. */
object SkyClock { var t by mutableFloatStateOf(0f) }

/** Watches the whole app without taking anything away from it: scrolls (focus blur), finger position (touch stars)
 *  and a two-finger swipe down (hush). */
fun Modifier.skyWatchers(): Modifier = composed {
    val ctx = LocalContext.current
    val conn = remember {
        object : NestedScrollConnection {
            override fun onPostScroll(consumed: Offset, available: Offset, source: NestedScrollSource): Offset {
                if (consumed.y != 0f) {
                    val n = SystemClock.uptimeMillis()
                    if (n - ScrollDim.lastKick > 200) ScrollDim.lastKick = n
                }
                return Offset.Zero
            }
        }
    }
    nestedScroll(conn).pointerInput(Unit) {
        val hushDist = 140.dp.toPx()
        awaitPointerEventScope {
            var startY = -1f
            var fired = false
            while (true) {
                val e = awaitPointerEvent(PointerEventPass.Initial)
                val down = e.changes.filter { it.pressed }
                if (down.isNotEmpty()) { SkyTouch.x = down[0].position.x; SkyTouch.y = down[0].position.y; SkyTouch.at = SystemClock.uptimeMillis() }
                if (down.size == 2) {
                    val y = (down[0].position.y + down[1].position.y) / 2
                    if (startY < 0) { startY = y; fired = false }
                    else if (!fired && y - startY > hushDist) { fired = true; Hush.start(ctx) }
                } else startY = -1f
            }
        }
    }
}

/** 45: the sky softens while you scroll and clears again a moment after you stop. */
fun Modifier.skyFocusBlur(): Modifier = composed {
    val anim = remember { Animatable(0f) }
    val kick = ScrollDim.lastKick
    LaunchedEffect(kick) {
        if (kick == 0L || !LookPrefs.focusBlur) return@LaunchedEffect
        anim.animateTo(1f, tween(240))
        delay(650)
        anim.animateTo(0f, tween(900))
    }
    graphicsLayer {
        val v = anim.value
        renderEffect = if (Build.VERSION.SDK_INT >= 31 && v > .02f) BlurEffect(v * 12.dp.toPx(), v * 12.dp.toPx(), TileMode.Clamp) else null
    }.drawWithContent {
        drawContent()
        val v = anim.value
        if (v > .02f) drawRect(Color.Black.copy(alpha = .2f * v))
    }
}

/** 36: two fingers down = an hour of quiet. The server holds downloads (it lifts the hold by itself after the hour,
 *  and leaves a longer hold you set alone); only security and Approve/Deny alerts reach the phone. */
object Hush {
    private fun sp(ctx: Context) = ctx.getSharedPreferences("ui", Context.MODE_PRIVATE)
    fun active(ctx: Context) = sp(ctx).getLong("hush_until", 0L) > System.currentTimeMillis()
    fun until(ctx: Context) = sp(ctx).getLong("hush_until", 0L)
    fun start(ctx: Context) {
        sp(ctx).edit().putLong("hush_until", System.currentTimeMillis() + 3_600_000L).apply()
        Haptics.tap(ctx)
        Toast.makeText(ctx, "Quiet for an hour: downloads held, only security alerts", Toast.LENGTH_SHORT).show()
        val id = Focus.id ?: Repo.servers.value.firstOrNull()?.id ?: return
        CoroutineScope(Dispatchers.IO).launch { runCatching { Repo.netHoldFor(id, 60) } }
    }
    fun stop(ctx: Context) { sp(ctx).edit().remove("hush_until").apply() }
}

// ------------------------------------------------------------------ 57: comet progress bars

@Composable
fun CometProgress(fraction: Float) {
    val p = ThemeState.palette
    val f = fraction.coerceIn(0f, 1f)
    Canvas(Modifier.fillMaxWidth().padding(top = 8.dp).height(6.dp)) {
        val h = size.height
        drawRoundRect(p.surf2, cornerRadius = CornerRadius(h / 2))
        val x = size.width * f
        if (x <= 0f) return@Canvas
        drawRoundRect(Brush.horizontalGradient(listOf(p.acc.copy(alpha = .18f), p.acc.copy(alpha = .6f), p.acc), startX = 0f, endX = x),
            size = Size(x, h), cornerRadius = CornerRadius(h / 2))
        val r = h * 1.5f
        drawCircle(Brush.radialGradient(listOf(Color.White.copy(alpha = .95f), p.acc.copy(alpha = .55f), Color.Transparent), center = Offset(x, h / 2), radius = r),
            radius = r, center = Offset(x, h / 2))
    }
}

// ------------------------------------------------------------------ 42 / 52: glass edges and lamp light

/** 52: a soft shadow under each glass card (drawn outside the card, so it goes before the clip). */
fun Modifier.lampShadow(shape: Shape): Modifier = drawBehind {
    if (!LookPrefs.lamp) return@drawBehind
    val inset = 8.dp.toPx()
    val top = size.height - 4.dp.toPx()
    drawRoundRect(Brush.verticalGradient(listOf(Color.Black.copy(alpha = if (ThemeState.palette.dark) .28f else .1f), Color.Transparent),
        startY = top, endY = top + 16.dp.toPx()),
        topLeft = Offset(inset, top), size = Size(size.width - inset * 2, 16.dp.toPx()), cornerRadius = CornerRadius(12.dp.toPx()))
}

/** 42 + 52: inside the card - a brighter top (lamp) and the sky's colour along the edge (bleed). */
fun Modifier.glassBleed(shape: Shape): Modifier = drawWithContent {
    val p = ThemeState.palette
    if (LookPrefs.lamp) drawRect(Brush.verticalGradient(0f to Color.White.copy(alpha = if (p.dark) .06f else .25f), .45f to Color.Transparent))
    drawContent()
    if (LookPrefs.bleed) {
        val tint = SkyTint.color ?: p.acc
        val outline = shape.createOutline(size, layoutDirection, this)
        drawOutline(outline, Brush.linearGradient(listOf(tint.copy(alpha = .5f), Color.Transparent, p.acc2.copy(alpha = .38f)),
            start = Offset.Zero, end = Offset(size.width, size.height)), style = Stroke(2.dp.toPx()))
    }
}

// ------------------------------------------------------------------ 41 / 46: covers

/** 46: a glow in the cover's own colour around it. Put it before the cover's size and clip. */
fun Modifier.coverGlow(bmp: android.graphics.Bitmap?): Modifier = composed {
    val c = remember(bmp) { bmp?.let { tintFromBitmap(it) }?.let { Color(it) } }
    if (c == null || !LookPrefs.coverGlow) this else drawBehind {
        val pad = 12.dp.toPx()
        drawRoundRect(Brush.radialGradient(listOf(c.copy(alpha = if (ThemeState.palette.dark) .5f else .3f), Color.Transparent),
            center = Offset(size.width / 2, size.height * .58f), radius = size.maxDimension * .72f),
            topLeft = Offset(-pad, -pad), size = Size(size.width + pad * 2, size.height + pad * 2), cornerRadius = CornerRadius(pad * 2))
    }
}

private val HOLO = listOf(Color.Transparent, Color(0x26FF6EC7), Color(0x2678E0FF), Color(0x26B8FF8A), Color(0x26FFE28A), Color.Transparent)

/** 41: a rainbow sheen over a cover that slides with the phone's tilt. Put it after the clip. */
fun Modifier.holo(): Modifier = drawWithContent {
    drawContent()
    if (!LookPrefs.holo) return@drawWithContent
    val s = Tilt.x * .7f + Tilt.y * .4f
    val w = size.width
    drawRect(Brush.linearGradient(HOLO, start = Offset(w * (-.8f + s), 0f), end = Offset(w * (1.4f + s), size.height)), blendMode = BlendMode.Screen)
}

// ------------------------------------------------------------------ 47: living edge

/** A short light that slowly runs round the card's edge. */
fun Modifier.livingEdge(shape: Shape): Modifier = composed {
    if (!LookPrefs.livingEdge || SkyPrefs.motion == 0f) return@composed this
    val acc = ThemeState.palette.acc
    val path = remember { Path() }
    val seg = remember { Path() }
    val pm = remember { PathMeasure() }
    drawWithContent {
        drawContent()
        path.reset(); path.addOutline(shape.createOutline(size, layoutDirection, this))
        pm.setPath(path, false)
        val len = pm.length
        if (len <= 0f) return@drawWithContent
        val piece = len * .14f
        val start = len * ((SkyClock.t / 7f) % 1f)   // one lap per 7 s on the sky's tick (was its own 120 Hz animation)
        seg.reset()
        pm.getSegment(start, minOf(len, start + piece), seg, true)
        if (start + piece > len) pm.getSegment(0f, start + piece - len, seg, true)
        drawPath(seg, acc.copy(alpha = .22f), style = Stroke(6.dp.toPx(), cap = StrokeCap.Round))
        drawPath(seg, acc.copy(alpha = .85f), style = Stroke(1.6.dp.toPx(), cap = StrokeCap.Round))
    }
}

// ------------------------------------------------------------------ 49: book type in Read

object ReadType {
    var inRead by mutableStateOf(false)
    val active get() = inRead && LookPrefs.bookType
}

// ------------------------------------------------------------------ 55: bento Home tiles

/** The most used tile is big (two thirds wide, two rows tall), the next two stack beside it, the rest in threes. */
@Composable
fun BentoTiles(tiles: List<Triple<String, String, () -> Unit>>, counts: Map<String, String> = emptyMap()) {
    if (tiles.size < 4) { CompactTiles(tiles, counts); return }
    Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
        Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            val (i0, l0, g0) = tiles[0]
            FrameTile(i0, l0, Modifier.weight(2f).height(234.dp), counts[l0], 0, big = true, onClick = g0)
            Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                tiles.subList(1, 3).forEachIndexed { k, (i, l, g) -> FrameTile(i, l, Modifier.fillMaxWidth(), counts[l], k + 1, onClick = g) }
            }
        }
        CompactTiles(tiles.drop(3), counts)
    }
}
