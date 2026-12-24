package dev.homelab

import android.view.HapticFeedbackConstants
import android.view.InputDevice
import androidx.compose.animation.core.FastOutSlowInEasing
import androidx.compose.animation.core.animate
import androidx.compose.animation.core.tween
import androidx.compose.foundation.MutatePriority
import androidx.compose.foundation.background
import androidx.compose.foundation.focusable
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.gestures.scrollBy
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxScope
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.input.rotary.RotaryScrollEvent
import androidx.compose.ui.input.rotary.onRotaryScrollEvent
import androidx.compose.ui.platform.LocalView
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.lifecycle.compose.LifecycleResumeEffect
import androidx.wear.compose.foundation.lazy.AutoCenteringParams
import androidx.wear.compose.foundation.lazy.ScalingLazyColumn
import androidx.wear.compose.foundation.lazy.ScalingLazyListScope
import androidx.wear.compose.foundation.lazy.ScalingLazyListState
import androidx.wear.compose.foundation.lazy.rememberScalingLazyListState
import androidx.wear.compose.foundation.rememberActiveFocusRequester
import androidx.wear.compose.material.Chip
import androidx.wear.compose.material.ChipDefaults
import androidx.wear.compose.material.PositionIndicator
import androidx.wear.compose.material.Scaffold
import androidx.wear.compose.material.Text
import androidx.wear.compose.material.TimeText
import androidx.wear.compose.material.Vignette
import androidx.wear.compose.material.VignettePosition
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlin.math.abs
import kotlin.math.sign

// ---- Themes (same five as the phone; mock-ups in homelab-watch/design/theme-*.png) ----------------
// The rest of the app reads these names; they are getters over snapshot state, so picking a theme
// in Settings recolours everything at once.
enum class WatchTheme(val label: String) { BASIC("Basic"), FOREST("Forest"), SAND("Sand"), TACTICAL("Tactical"), HIGHTECH("High-tech") }

data class WatchPalette(
    val bg: Color, val surf: Color, val surf2: Color, val text: Color, val dim: Color,
    val good: Color, val chip: Color, val onChip: Color, val warn: Color, val bad: Color,
    val mono: Boolean = false,
)

private val Palettes = mapOf(
    WatchTheme.BASIC to WatchPalette(Color(0xFF000000), Color(0xFF1B1E23), Color(0xFF2A2F36), Color(0xFFECEEF1), Color(0xFF98A0AA),
        Color(0xFF3ECF8E), Color(0xFF2F6FE0), Color(0xFFFFFFFF), Color(0xFFF5A524), Color(0xFFF0605D)),
    WatchTheme.FOREST to WatchPalette(Color(0xFF0B0F0A), Color(0xFF161C12), Color(0xFF2A3022), Color(0xFFE7EADD), Color(0xFF9B9A86),
        Color(0xFF8FB24A), Color(0xFF4E7A5B), Color(0xFFF2EFE2), Color(0xFFCBA14B), Color(0xFFC0603F)),
    WatchTheme.SAND to WatchPalette(Color(0xFFE6DFCB), Color(0xFFF1ECDD), Color(0xFFDDD4BB), Color(0xFF2B2A1F), Color(0xFF6F6A52),
        Color(0xFF4F7A2A), Color(0xFF56662B), Color(0xFFF1ECDD), Color(0xFFB07A12), Color(0xFFA3361F)),
    WatchTheme.TACTICAL to WatchPalette(Color(0xFF0A0C09), Color(0xFF10140E), Color(0xFF1C2318), Color(0xFFD6E4C4), Color(0xFF7C8C6C),
        Color(0xFFA5D84A), Color(0xFFFF8A1F), Color(0xFF0A0C09), Color(0xFFFF8A1F), Color(0xFFFF4B3A), mono = true),
    WatchTheme.HIGHTECH to WatchPalette(Color(0xFF070B14), Color(0xFF111A2D), Color(0xFF1A2740), Color(0xFFE6F1FF), Color(0xFF7D93B5),
        Color(0xFF34D399), Color(0xFF22D3EE), Color(0xFF04101C), Color(0xFFFBBF24), Color(0xFFFB7185)),
)

object Look {
    var theme by mutableStateOf(WatchTheme.FOREST)
        private set
    val p: WatchPalette get() = Palettes.getValue(theme)

    fun load(ctx: android.content.Context) {
        val n = ctx.getSharedPreferences("ui", android.content.Context.MODE_PRIVATE).getString("theme", null)
        theme = WatchTheme.entries.firstOrNull { it.name == n } ?: WatchTheme.FOREST
    }

    fun next(ctx: android.content.Context) {
        theme = WatchTheme.entries[(theme.ordinal + 1) % WatchTheme.entries.size]
        ctx.getSharedPreferences("ui", android.content.Context.MODE_PRIVATE).edit().putString("theme", theme.name).apply()
    }
}

val Accent: Color get() = Look.p.good        // online, good, primary highlight
val Teal: Color get() = Look.p.chip          // primary action chips
val OnTeal: Color get() = Look.p.onChip
val Amber: Color get() = Look.p.warn         // attention
val Red: Color get() = Look.p.bad            // danger, offline
val Dim: Color get() = Look.p.dim            // muted text
val Field: Color get() = Look.p.bg           // the backdrop
val FieldSurface: Color get() = Look.p.surf  // raised surface (chips, panels)
val FieldSurface2: Color get() = Look.p.surf2 // gauge tracks
val OnField: Color get() = Look.p.text

/** Soft tinted panels (notices, cards) that read on both dark and light themes. */
private fun tint(c: Color, amount: Float = 0.30f) = androidx.compose.ui.graphics.lerp(Field, c, amount)
val BadTint: Color get() = tint(Red)
val WarnTint: Color get() = tint(Amber)
val GoodTint: Color get() = tint(Accent)
val InfoTint: Color get() = tint(Teal, 0.35f)

/**
 * Standard screen: round-friendly list, pinch-to-zoom, double-tap resets the zoom,
 * and the bezel/crown scrolls in steps (one click = a third of the screen).
 */
@OptIn(androidx.wear.compose.foundation.ExperimentalWearFoundationApi::class)
@Composable
fun Screen(
    state: ScalingLazyListState = rememberScalingLazyListState(),
    content: ScalingLazyListScope.() -> Unit,
) {
    val focus = rememberActiveFocusRequester()
    val scope = rememberCoroutineScope()
    val view = LocalView.current
    val scroller = remember(state) { RotaryScroller(state, scope) }
    Scaffold(
        timeText = { TimeText() },
        vignette = { Vignette(vignettePosition = VignettePosition.TopAndBottom) },
        positionIndicator = { PositionIndicator(scalingLazyListState = state) },
    ) {
        Zoomed {
            Box(Modifier.fillMaxSize().background(Field)) {
                ScalingLazyColumn(
                    modifier = Modifier.fillMaxSize()
                        .pinchToZoom()
                        .pointerInput(Unit) { detectTapGestures(onDoubleTap = { Zoom.set(1f) }) }
                        .onRotaryScrollEvent { e ->
                            val detent = isDetent(e)
                            scroller.scroll(e.verticalScrollPixels, detent)
                            if (detent) view.performHapticFeedback(HapticFeedbackConstants.CLOCK_TICK)
                            true
                        }
                        .focusRequester(focus)
                        .focusable(),
                    state = state,
                    contentPadding = PaddingValues(horizontal = 22.dp, vertical = 28.dp),
                    autoCentering = AutoCenteringParams(itemIndex = 0),
                    rotaryScrollableBehavior = null,
                    content = content,
                )
                ZoomBadge()
            }
        }
    }
    LifecycleResumeEffect(Unit) {
        runCatching { focus.requestFocus() }
        onPauseOrDispose { }
    }
}

private val detentDevices = HashMap<Int, Boolean>()

/** Galaxy bezels send one coarse step per click; smooth crowns send many small deltas. */
fun isDetent(e: RotaryScrollEvent): Boolean {
    val byDevice = detentDevices.getOrPut(e.inputDeviceId) {
        InputDevice.getDevice(e.inputDeviceId)?.name?.contains("bezel", ignoreCase = true) == true
    }
    return byDevice || abs(e.verticalScrollPixels) >= 40f
}

class RotaryScroller(private val state: ScalingLazyListState, private val scope: CoroutineScope) {
    private var leftover = 0f

    fun scroll(pixels: Float, detent: Boolean) {
        if (!detent) {
            scope.launch { state.scrollBy(pixels) }
            return
        }
        val total = state.layoutInfo.viewportSize.height * 0.33f * sign(pixels) + leftover
        leftover = 0f
        scope.launch {
            state.scroll(MutatePriority.UserInput) {
                var done = 0f
                try {
                    animate(0f, total, animationSpec = tween(160, easing = FastOutSlowInEasing)) { value, _ ->
                        scrollBy(value - done)
                        done = value
                    }
                } finally {
                    leftover += total - done
                }
            }
        }
    }
}

@Composable
fun BoxScope.ZoomBadge() {
    val changedAt = Zoom.changedAt
    var visible by remember { mutableStateOf(false) }
    LaunchedEffect(changedAt) {
        if (System.currentTimeMillis() - changedAt < 1_000) {
            visible = true
            delay(1_200)
            visible = false
        }
    }
    if (visible) {
        Text(
            "${Zoom.percent}%", fontSize = 13.sp,
            modifier = Modifier.align(Alignment.Center).background(Color(0xDD000000), RoundedCornerShape(12.dp))
                .padding(horizontal = 10.dp, vertical = 4.dp),
        )
    }
}

@Composable
fun Dot(color: Color, size: Int = 10) {
    Box(Modifier.size(size.dp).clip(CircleShape).background(color))
}

/** "CPU  ▓▓▓░░ 42%" bar; turns amber/red as it fills. */
@Composable
fun Bar(label: String, percent: Int, detail: String = "") {
    val color = when {
        percent >= 90 -> Red
        percent >= 75 -> Amber
        else -> Accent
    }
    Column(Modifier.fillMaxWidth().padding(horizontal = 6.dp)) {
        Row(Modifier.fillMaxWidth()) {
            Text(label, fontSize = 12.sp, modifier = Modifier.weight(1f))
            Text(detail.ifBlank { "$percent%" }, fontSize = 12.sp, color = Dim)
        }
        Box(Modifier.fillMaxWidth().height(5.dp).background(FieldSurface2, RoundedCornerShape(3.dp))) {
            Box(
                Modifier.fillMaxWidth(percent.coerceIn(0, 100) / 100f).height(5.dp)
                    .background(color, RoundedCornerShape(3.dp)),
            )
        }
    }
}

/** A chip that needs a second tap within 3 s for anything destructive. */
@Composable
fun ConfirmChip(label: String, secondary: String? = null, danger: Boolean = true, confirm: Boolean = true, onConfirm: () -> Unit) {
    var armed by remember { mutableStateOf(false) }
    LaunchedEffect(armed) {
        if (armed) {
            delay(3_000)
            armed = false
        }
    }
    Chip(
        onClick = {
            if (!confirm || armed) {
                armed = false
                onConfirm()
            } else armed = true
        },
        label = { Text(if (armed) "Tap again: $label" else label, maxLines = 2) },
        secondaryLabel = secondary?.let { s -> { Text(s, maxLines = 2) } },
        colors = if (armed || !danger) ChipDefaults.chipColors(backgroundColor = if (armed) Red else Teal, contentColor = OnTeal)
        else ChipDefaults.secondaryChipColors(),
        modifier = Modifier.fillMaxWidth(),
    )
}

@Composable
fun Notice(text: String, color: Color = BadTint, onClick: () -> Unit = {}) {
    Chip(
        onClick = onClick,
        label = { Text(text, fontSize = 12.sp, maxLines = 4) },
        colors = ChipDefaults.chipColors(backgroundColor = color, contentColor = OnField),
        modifier = Modifier.fillMaxWidth(),
    )
}
