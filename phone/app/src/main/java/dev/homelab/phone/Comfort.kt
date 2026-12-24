package dev.homelab.phone

import androidx.compose.foundation.gestures.draggable
import kotlinx.coroutines.launch
import androidx.compose.ui.layout.layout

import androidx.compose.ui.layout.onSizeChanged

import androidx.compose.ui.input.nestedscroll.nestedScroll

import androidx.compose.ui.draw.clipToBounds

import android.content.Context
import android.os.Build
import android.os.VibrationEffect
import android.os.Vibrator
import android.os.VibratorManager
import androidx.compose.animation.core.RepeatMode
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.tween
import androidx.compose.foundation.background
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.compositionLocalOf
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.SaveableStateHolder
import androidx.compose.runtime.saveable.rememberSaveableStateHolder
import androidx.compose.runtime.SideEffect
import androidx.compose.runtime.setValue
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.ViewModelStore
import androidx.lifecycle.ViewModelStoreOwner
import androidx.lifecycle.viewmodel.compose.LocalViewModelStoreOwner
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.Density
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp

/*
 * 2026-11-22, the owner's UI picks: haptic feedback with a strength setting (Off / Light / Medium / Strong),
 * a text-size setting for the whole app, skeleton loaders instead of "Loading…", and empty states with one clear action.
 */

/** Taps you can feel. Strength 0 = off, 1 light, 2 medium, 3 strong (Settings › Feel). */
object Haptics {
    var strength by mutableStateOf(1)
        private set
    private var loaded = false

    fun load(ctx: Context) {
        if (loaded) return
        loaded = true
        strength = ctx.getSharedPreferences("comfort", Context.MODE_PRIVATE).getInt("haptics", 1)
    }

    fun set(ctx: Context, s: Int) {
        strength = s.coerceIn(0, 3)
        ctx.getSharedPreferences("comfort", Context.MODE_PRIVATE).edit().putInt("haptics", strength).apply()
        tap(ctx)
    }

    /** 2026-12-02 (J12, owner pick): a distinct feel for three kinds of event, scaled by the Haptics strength setting. */
    enum class Cue { DONE, NEEDS_YOU, ERROR }

    /** timings (ms, starting with the pause before the first buzz) and which slots buzz; pure, tested in HapticCueTest. */
    internal fun pattern(c: Cue): Pair<LongArray, BooleanArray> = when (c) {
        Cue.DONE -> longArrayOf(0, 18) to booleanArrayOf(false, true)                       // one soft tap
        Cue.NEEDS_YOU -> longArrayOf(0, 30, 90, 30) to booleanArrayOf(false, true, false, true)   // two taps
        Cue.ERROR -> longArrayOf(0, 380) to booleanArrayOf(false, true)                     // one long buzz
    }

    private fun vibrator(ctx: Context): Vibrator = if (Build.VERSION.SDK_INT >= 31) ctx.getSystemService(VibratorManager::class.java).defaultVibrator
        else @Suppress("DEPRECATION") ctx.getSystemService(Vibrator::class.java)

    fun cue(c: Cue, ctx: Context = Repo.app) {
        if (strength <= 0) return
        runCatching {
            val v = vibrator(ctx)
            val (timings, on) = pattern(c)
            val amp = when (strength) { 1 -> 90; 2 -> 170; else -> 255 }
            val amps = IntArray(timings.size) { if (on[it] && v.hasAmplitudeControl()) amp else if (on[it]) VibrationEffect.DEFAULT_AMPLITUDE else 0 }
            v.vibrate(VibrationEffect.createWaveform(timings, amps, -1))
        }
    }

    /** Idea 13 (2026-12-07): the lightest possible tick, for list items passing under the finger (no sound). */
    fun tick(ctx: Context = Repo.app) {
        if (strength <= 0) return
        runCatching {
            val v = vibrator(ctx)
            if (Build.VERSION.SDK_INT >= 29) v.vibrate(VibrationEffect.createPredefined(VibrationEffect.EFFECT_TICK))
            else v.vibrate(VibrationEffect.createOneShot(4L, if (v.hasAmplitudeControl()) 40 else VibrationEffect.DEFAULT_AMPLITUDE))
        }
    }

    fun tap(ctx: Context = Repo.app) {
        FeelPrefs.click()   // 2026-12-06 (owner pick): optional soft sounds
        if (strength <= 0) return
        runCatching {
            val v = vibrator(ctx)
            val (ms, amp) = when (strength) { 1 -> 8L to 50; 2 -> 14L to 140; else -> 24L to 255 }
            v.vibrate(VibrationEffect.createOneShot(ms, if (v.hasAmplitudeControl()) amp else VibrationEffect.DEFAULT_AMPLITUDE))
        }
    }
}

/** The whole app's text size, on top of Android's own (Settings › Text size). */
object TextSize {
    var scale by mutableFloatStateOf(1f)
        private set
    val steps = listOf(0.9f to "Small", 1f to "Normal", 1.15f to "Large", 1.3f to "Huge")

    fun load(ctx: Context) { scale = ctx.getSharedPreferences("comfort", Context.MODE_PRIVATE).getFloat("text", 1f) }
    fun set(ctx: Context, s: Float) {
        scale = s
        ctx.getSharedPreferences("comfort", Context.MODE_PRIVATE).edit().putFloat("text", s).apply()
    }
}

/** Wrap the app's content: applies the text-size setting. */
@Composable
fun ComfortProvider(content: @Composable () -> Unit) {
    val d = LocalDensity.current
    CompositionLocalProvider(LocalDensity provides Density(d.density, d.fontScale * TextSize.scale)) { content() }
}

/** Grey shapes that gently pulse while a list loads (instead of a bare "Loading…"). */
@Composable
fun Skeleton(rows: Int = 4, modifier: Modifier = Modifier) {
    val p = ThemeState.palette
    val t = rememberInfiniteTransition(label = "skeleton")
    val a = t.animateFloat(0.35f, 0.8f, infiniteRepeatable(tween(800), RepeatMode.Reverse), label = "pulse")
    Column(modifier.fillMaxWidth().graphicsLayer { alpha = a.value }, verticalArrangement = Arrangement.spacedBy(12.dp)) {
        repeat(rows) { i ->
            Row(verticalAlignment = Alignment.CenterVertically) {
                Box(Modifier.size(44.dp).clip(RoundedCornerShape(10.dp)).background(p.fill))
                Column(Modifier.padding(start = 12.dp).fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    Box(Modifier.fillMaxWidth(if (i % 2 == 0) 0.7f else 0.55f).height(12.dp).clip(RoundedCornerShape(6.dp)).background(p.fill))
                    Box(Modifier.fillMaxWidth(0.4f).height(10.dp).clip(RoundedCornerShape(5.dp)).background(p.fill))
                }
            }
        }
    }
}

/** A friendly empty state: what is missing, and the one thing to do about it. */
@Composable
fun EmptyState(title: String, text: String, action: String? = null, onAction: () -> Unit = {}) {
    val p = ThemeState.palette
    Column(Modifier.fillMaxWidth().padding(vertical = 28.dp, horizontal = 12.dp), horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Box(Modifier.size(52.dp).clip(RoundedCornerShape(18.dp)).background(p.acc.copy(alpha = 0.15f)), contentAlignment = Alignment.Center) {
            IconText("✦", fontSize = 22.sp, lineHeight = 27.sp, color = p.acc)
        }
        Text(title, fontSize = 17.sp, fontWeight = FontWeight.SemiBold, color = p.text, textAlign = TextAlign.Center)
        Text(text, fontSize = 13.sp, color = p.mute, textAlign = TextAlign.Center)
        if (action != null) HlButton(action, fill = true, onClick = onAction)
    }
}


/** Pull down to refresh (review 2, #12): wraps a scrolling page; the spinner shows for at least half a second. */
@OptIn(androidx.compose.material3.ExperimentalMaterial3Api::class)
@Composable
fun Refreshable(onRefresh: () -> Unit, modifier: Modifier = Modifier, content: @Composable () -> Unit) {
    var refreshing by androidx.compose.runtime.remember { mutableStateOf(false) }
    androidx.compose.runtime.LaunchedEffect(refreshing) { if (refreshing) { kotlinx.coroutines.delay(700); refreshing = false } }
    val ptr = androidx.compose.material3.pulltorefresh.rememberPullToRefreshState()   // 2026-12-08: the moon, no black disc
    androidx.compose.material3.pulltorefresh.PullToRefreshBox(isRefreshing = refreshing, state = ptr, indicator = { OrbitPullIndicator(ptr, refreshing) },
        onRefresh = { refreshing = true; Haptics.tap(); onRefresh() }, modifier = modifier) { content() }
}


/** 2026-11-23 (owner: "more area for viewing"): a block of controls above a scrolling list that slides away while
 *  you scroll the list down and comes back on the way up. `top` is the controls, `content` the scrolling list. */
@Composable
fun CollapsingTop(modifier: Modifier = Modifier, top: @Composable () -> Unit, content: @Composable () -> Unit) {
    val topPx = androidx.compose.runtime.remember { androidx.compose.runtime.mutableFloatStateOf(0f) }
    val offset = androidx.compose.runtime.remember { androidx.compose.runtime.mutableFloatStateOf(0f) }
    val boxPx = androidx.compose.runtime.remember { androidx.compose.runtime.mutableFloatStateOf(0f) }
    val conn = androidx.compose.runtime.remember {
        object : androidx.compose.ui.input.nestedscroll.NestedScrollConnection {
            fun move(dy: Float): Float {
                // 2026-12-18 (owner): controls stay in place; they only slide away when they are so tall (over half the
                // screen) that the list below would have no room - the Downloads fix of 2026-12-17
                if (KEEP_HEADERS && topPx.floatValue < boxPx.floatValue * 0.5f) { offset.floatValue = 0f; return 0f }
                val next = (offset.floatValue + dy).coerceIn(-topPx.floatValue, 0f)
                val used = next - offset.floatValue
                offset.floatValue = next
                return used
            }
            override fun onPreScroll(available: androidx.compose.ui.geometry.Offset, source: androidx.compose.ui.input.nestedscroll.NestedScrollSource) =
                if (available.y < 0) androidx.compose.ui.geometry.Offset(0f, move(available.y)) else androidx.compose.ui.geometry.Offset.Zero
            override fun onPostScroll(consumed: androidx.compose.ui.geometry.Offset, available: androidx.compose.ui.geometry.Offset,
                                      source: androidx.compose.ui.input.nestedscroll.NestedScrollSource) =
                if (available.y > 0) androidx.compose.ui.geometry.Offset(0f, move(available.y)) else androidx.compose.ui.geometry.Offset.Zero
        }
    }
    Column(modifier.clipToBounds().nestedScroll(conn).layout { m, c ->
        boxPx.floatValue = c.maxHeight.toFloat()
        val hide = -offset.floatValue.toInt()
        val p = m.measure(c.copy(minHeight = c.maxHeight + hide, maxHeight = c.maxHeight + hide))
        layout(c.maxWidth, c.maxHeight) { p.place(0, -hide) }
    }) {
        // 2026-12-17 (owner: "can't scroll down in Downloads"): a header taller than the screen left the list no room, and
        // the header itself didn't scroll - dragging the header now slides it away too
        val drag = androidx.compose.foundation.gestures.rememberDraggableState { dy -> conn.move(dy) }
        Box(Modifier.onSizeChanged { topPx.floatValue = it.height.toFloat() }
            .draggable(drag, androidx.compose.foundation.gestures.Orientation.Vertical)) { top() }
        Box(Modifier.weight(1f)) { content() }
    }
}

/** Bumped by every pull-to-refresh. A screen that fetches its own data can add this to a `LaunchedEffect` key
 *  to reload in place; PageRefresh also keeps rememberSaveable/nav-cached state outside its remount, so screens
 *  that only key on their id still come back with the same tab, opened series and scroll position. */
val LocalRefreshTick = compositionLocalOf { 0 }

/** A private ViewModelStore for one refreshed visit; its values are copied back to the nav entry on dispose. */
internal class RefreshVmOwner : ViewModelStoreOwner {
    override val viewModelStore = ViewModelStore()
}

/** 2026-11-23 (owner): pull down on any main page to reload it. With a server id it re-checks just that server;
 *  without one it only rebuilds the visible page. A pull-to-refresh must never reset every route or cancel
 *  another page's long-running book/film/manga load (owner report 2026-11-26).
 *
 *  2026-11-29 bug: the old `key(tick)` threw away Read's tab and Manga's opened series, so a refresh on a chapter
 *  list landed back on Books. Refresh is now two-phase: the first key change lets every `rememberNavCached` flush
 *  its *current* value (a series can be opened without navigating, so the nav cache may lag behind the screen),
 *  then the visit keys are copied into a fresh ViewModelStore and the page remounts there with its data keys gone.
 *  rememberSaveable state (tabs, chapter filter, scroll) lives in a holder outside both keys. */
@OptIn(androidx.compose.material3.ExperimentalMaterial3Api::class)
@Composable
fun PageRefresh(serverId: String?, modifier: Modifier = Modifier, content: @Composable () -> Unit) {
    var refreshing by remember { mutableStateOf(false) }
    // 2026-11-30 (owner: "back from the manga reader goes to Books, only after a pull-down refresh"): these keys
    // name the saved page state. As plain `remember` they went back to 0 while the reader was open, the restored
    // page looked under the wrong key and Read started over on its first tab. Saveable keeps them across that trip.
    var tick by androidx.compose.runtime.saveable.rememberSaveable { mutableIntStateOf(0) }
    var ownerEpoch by androidx.compose.runtime.saveable.rememberSaveable { mutableIntStateOf(0) }
    var pendingRefresh by remember { mutableStateOf(false) }
    var refreshedOwner by remember { mutableStateOf<ViewModelStoreOwner?>(null) }
    val scope = rememberCoroutineScope()
    val navOwner = LocalViewModelStoreOwner.current
    val fallbackOwner = remember { RefreshVmOwner() }
    // The holder must outlive both remounts: otherwise Back from a reader would lose the tab/scroll that
    // Navigation's own holder used to keep. Store it beside the visit state in the nav-entry ViewModel.
    val freshHolder = rememberSaveableStateHolder()
    val persistentCache = navOwner?.let { ViewModelProvider(it)[ScreenCacheVM::class.java] }
        ?: ViewModelProvider(fallbackOwner)[ScreenCacheVM::class.java]
    @Suppress("UNCHECKED_CAST")
    val saved = persistentCache.values.getOrPut("refresh:holder") { freshHolder } as SaveableStateHolder
    val owner = refreshedOwner ?: navOwner ?: fallbackOwner
    val cache = remember(owner) { ViewModelProvider(owner)[ScreenCacheVM::class.java] }
    // Phase 2 runs after phase 1's disposal has written the *current* opened series/folder/path into `cache`.
    LaunchedEffect(tick) {
        if (!pendingRefresh) return@LaunchedEffect
        pendingRefresh = false
        val nextOwner = RefreshVmOwner()
        ViewModelProvider(nextOwner)[ScreenCacheVM::class.java].values.putAll(RefreshState.preservedCache(cache.values))
        refreshedOwner = nextOwner
        ownerEpoch = RefreshState.nextTick(ownerEpoch)
    }
    // Navigation owns the real entry cache. Mirror the refreshed visit back into it so Back from a reader
    // restores freshly loaded data instead of the values the old composition wrote when phase 1 disposed.
    SideEffect {
        if (navOwner != null && owner !== navOwner) runCatching {
            ViewModelProvider(navOwner)[ScreenCacheVM::class.java].values.putAll(cache.values)
        }
    }
    // 2026-12-06 (owner pick): the pull indicator is a little orbit
    val ptr = androidx.compose.material3.pulltorefresh.rememberPullToRefreshState()
    androidx.compose.material3.pulltorefresh.PullToRefreshBox(isRefreshing = refreshing, modifier = modifier, state = ptr,
        indicator = { OrbitPullIndicator(ptr, refreshing) }, onRefresh = {
        refreshing = true; Haptics.tap()
        scope.launch {
            when (RefreshPolicy.reconnectScope(serverId)) {
                ReconnectScope.SERVER -> runCatching { serverId?.let { Repo.reconnect(it) } }  // one server only
                ReconnectScope.PAGE_ONLY -> Unit   // rebuild this page, leave every connection alone
            }
            pendingRefresh = true
            Kept.clear()   // a pull-down always asks the server again
            tick = RefreshState.nextTick(tick)
            kotlinx.coroutines.delay(400)
            refreshing = false
        }
    }) {
        CompositionLocalProvider(LocalRefreshTick provides tick) {
            saved.SaveableStateProvider(RefreshState.PAGE_KEY) {
                CompositionLocalProvider(LocalViewModelStoreOwner provides owner) {
                    key(tick, ownerEpoch) { content() }
                }
            }
        }
        // Composed after the keyed content so its onDispose runs after the screens' own cache flushes.
        DisposableEffect(navOwner, owner, cache) {
            onDispose {
                if (navOwner != null && owner !== navOwner) runCatching {
                    ViewModelProvider(navOwner)[ScreenCacheVM::class.java].values.putAll(cache.values)
                }
            }
        }
    }
}

// ---------------------------------------------------------------------------- loading looks (2026-11-23)
// Owner: "if something is slow to open, at least show something nice while waiting, so it feels instant".

/** A placeholder block that softly pulses while its real content loads. */
@Composable
fun Skeleton(modifier: Modifier, corner: androidx.compose.ui.unit.Dp = 12.dp) {
    val t = androidx.compose.animation.core.rememberInfiniteTransition(label = "skeleton")
    val a = t.animateFloat(0.35f, 0.8f, androidx.compose.animation.core.infiniteRepeatable(
        androidx.compose.animation.core.tween(750), androidx.compose.animation.core.RepeatMode.Reverse), label = "pulse")
    // 2026-12-06 (owner pick): a light passes over the placeholder (Glass orbit); other looks keep the pulse
    androidx.compose.foundation.layout.Box(modifier.clip(androidx.compose.foundation.shape.RoundedCornerShape(corner))
        .then(if (ThemeState.palette.glass) Modifier.shimmer() else ThemeState.palette.surf2.let { c -> Modifier.drawBehind { drawRect(c.copy(alpha = a.value)) } }))
}

/** List-shaped placeholder: [n] rows with a square on the left and two text lines. */
@Composable
fun SkeletonRows(n: Int = 6, modifier: Modifier = Modifier) {
    androidx.compose.foundation.layout.Column(modifier.fillMaxWidth(), verticalArrangement = androidx.compose.foundation.layout.Arrangement.spacedBy(10.dp)) {
        repeat(n) {
            androidx.compose.foundation.layout.Row(verticalAlignment = androidx.compose.ui.Alignment.CenterVertically) {
                Skeleton(Modifier.size(46.dp))
                androidx.compose.foundation.layout.Spacer(Modifier.width(12.dp))
                androidx.compose.foundation.layout.Column(Modifier.weight(1f), verticalArrangement = androidx.compose.foundation.layout.Arrangement.spacedBy(6.dp)) {
                    Skeleton(Modifier.fillMaxWidth(0.7f).height(14.dp), 6.dp)
                    Skeleton(Modifier.fillMaxWidth(0.4f).height(11.dp), 6.dp)
                }
            }
        }
    }
}

/** Poster-grid placeholder: [rows] rows of three 2:3 tiles. */
@Composable
fun SkeletonPosters(rows: Int = 2, modifier: Modifier = Modifier) {
    androidx.compose.foundation.layout.Column(modifier.fillMaxWidth(), verticalArrangement = androidx.compose.foundation.layout.Arrangement.spacedBy(10.dp)) {
        repeat(rows) {
            androidx.compose.foundation.layout.Row(horizontalArrangement = androidx.compose.foundation.layout.Arrangement.spacedBy(10.dp)) {
                repeat(3) { Skeleton(Modifier.weight(1f).aspectRatio(2f / 3f)) }
            }
        }
    }
}

/** Content fades in and rises a few dp whenever [key] changes (a series opened, a tab switched). */
@Composable
fun Modifier.appear(key: Any?): Modifier {
    val a = androidx.compose.runtime.remember(key) { androidx.compose.animation.core.Animatable(0f) }
    androidx.compose.runtime.LaunchedEffect(key) { a.animateTo(1f, androidx.compose.animation.core.tween(220)) }
    return this.graphicsLayer { alpha = a.value; translationY = (1f - a.value) * 18.dp.toPx() }
}


/** Idea 4 (2026-12-07): the page-turn effect in the manga reader and the book reader's tap-to-turn. Off by default. */
object PageTurn {
    var on by androidx.compose.runtime.mutableStateOf(false)
        private set
    /** -1 / 1 while a book page is turning (the reader draws a passing shade), 0 at rest. */
    val sweep = androidx.compose.animation.core.Animatable(0f)
    fun load(ctx: Context) { on = ctx.getSharedPreferences("ui", Context.MODE_PRIVATE).getBoolean("page_turn", false) }
    fun set(ctx: Context, v: Boolean) { on = v; ctx.getSharedPreferences("ui", Context.MODE_PRIVATE).edit().putBoolean("page_turn", v).apply() }
    suspend fun flash(dir: Int) { sweep.snapTo(dir.toFloat()); sweep.animateTo(0f, androidx.compose.animation.core.tween(300)) }
}


/** 2026-12-18 (owner: "fix the slow reappearing in all windows and pages"): a section inside a long list forgets its
 *  data when it scrolls out of view, so it came back empty and waited for the server. State made with keptState lives
 *  for the whole app session (a pull-down refresh clears it), so the section shows at once and just refreshes. */
object Kept {
    internal val map = java.util.concurrent.ConcurrentHashMap<String, androidx.compose.runtime.MutableState<Any?>>()
    fun clear() = map.clear()
}

@Suppress("UNCHECKED_CAST")
@Composable
fun <T> keptState(key: String, init: T): androidx.compose.runtime.MutableState<T> =
    remember(key) { Kept.map.getOrPut(key) { mutableStateOf<Any?>(init) } as androidx.compose.runtime.MutableState<T> }
