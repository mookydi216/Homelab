package dev.homelab.phone

import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.foundation.gestures.detectVerticalDragGestures
import android.media.AudioManager
import androidx.compose.animation.core.LinearEasing
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.tween
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxScope
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.SwipeToDismissBox
import androidx.compose.material3.SwipeToDismissBoxValue
import androidx.compose.material3.pulltorefresh.PullToRefreshState
import androidx.compose.material3.rememberSwipeToDismissBoxState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.composed
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.input.nestedscroll.NestedScrollConnection
import androidx.compose.ui.input.nestedscroll.NestedScrollSource
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import kotlinx.coroutines.launch
import kotlin.math.cos
import kotlin.math.sin

/*
 * 2026-12-06 (owner picks, round 6 of the Glass orbit preview): shared pieces for
 * swipe rows, orbit pull-to-refresh, shimmer, tucking titles, peek card, status island, alert sheet with fixes,
 * command bar, gentle sounds. Each is used by the screens noted at its definition.
 */

// ------------------------------------------------------------------------ Loading that shimmers
/** A soft light passing over a placeholder (Skeleton / SkeletonPosters / SkeletonRows use it). */
fun Modifier.shimmer(): Modifier = composed {
    val t = rememberInfiniteTransition(label = "shimmer")
    val x by t.animateFloat(-1f, 2f, infiniteRepeatable(tween(1400, easing = LinearEasing)), label = "x")
    val base = ThemeState.palette.surf2
    // x is read while drawing, so a waiting page only redraws the light instead of rebuilding every placeholder
    this.drawBehind {
        drawRect(Brush.linearGradient(listOf(base.copy(alpha = .55f), Color.White.copy(alpha = .10f), base.copy(alpha = .55f)),
            start = Offset(x * 600f - 300f, 0f), end = Offset(x * 600f, 200f)))
    }
}

// ------------------------------------------------------------------------ Pull to refresh: the moon
/**
 * 2026-12-08 (owner: "make the refresh icon when you pull the page down have some moon and not have a black
 * background"; preview Orbit Previews V "P"): a moon with no disc behind it drops in as you pull; its lit side grows
 * from a thin crescent to full at the refresh point, then it glows and slowly turns while the page reloads.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun BoxScope.OrbitPullIndicator(state: PullToRefreshState, refreshing: Boolean) {
    val frac = state.distanceFraction
    if (!refreshing && frac <= 0f) return
    val t = rememberInfiniteTransition(label = "moonpull")
    val spin by t.animateFloat(0f, 360f, infiniteRepeatable(tween(4000, easing = LinearEasing)), label = "spin")
    val pulse by t.animateFloat(.75f, 1f, infiniteRepeatable(tween(900), androidx.compose.animation.core.RepeatMode.Reverse), label = "pulse")
    val lit = if (refreshing) 1f else frac.coerceIn(0f, 1f)
    val moon = Color(0xFFF6E4CF)
    val shade = Color(0xFF785040)
    Canvas(Modifier.align(Alignment.TopCenter).padding(top = (frac.coerceAtMost(1.2f) * 34).dp + 4.dp).size(52.dp)
        .graphicsLayer { alpha = if (refreshing) 1f else (frac * 1.6f).coerceIn(0f, 1f); compositingStrategy = androidx.compose.ui.graphics.CompositingStrategy.Offscreen }) {
        val glowK = if (refreshing) pulse else lit * lit
        val c = Offset(size.width / 2, size.height / 2)
        val r = size.minDimension * .3f
        drawCircle(Brush.radialGradient(listOf(Color(0xFFFFD6AA).copy(alpha = .45f * glowK), Color.Transparent), c, r * 1.7f), r * 1.7f, c)
        drawCircle(moon.copy(alpha = .16f), r, c)                                   // the unlit moon, faint
        // the lit part: a full disc with a second disc cut out of it that slides away as you pull
        drawCircle(moon, r, c)
        drawCircle(Color.Black, r * 1.02f, c - Offset(r * 2f * lit, 0f), blendMode = androidx.compose.ui.graphics.BlendMode.DstOut)
        val a = Math.toRadians((if (refreshing) spin else frac * 120f).toDouble())
        listOf(Triple(.32f, -.22f, .15f), Triple(-.15f, .35f, .11f), Triple(.45f, .38f, .09f)).forEach { (x, y, s) ->   // craters turn with it
            val ox = (x * cos(a) - y * sin(a)).toFloat() * r; val oy = (x * sin(a) + y * cos(a)).toFloat() * r
            drawCircle(shade.copy(alpha = .35f * lit), s * r, c + Offset(ox, oy))
        }
    }
}

// ------------------------------------------------------------------------ Swipe actions on rows
/** Swipe right / left on a row; a coloured strip with the word shows before you let go. The row stays (no dismiss). */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun SwipeRow(right: Pair<String, () -> Unit>?, left: Pair<String, () -> Unit>?, content: @Composable () -> Unit) {
    val p = ThemeState.palette
    val onRight by rememberUpdatedState(right)   // the state keeps its first lambda, the row's item can change
    val onLeft by rememberUpdatedState(left)
    val state = rememberSwipeToDismissBoxState(confirmValueChange = { v ->
        when (v) {
            SwipeToDismissBoxValue.StartToEnd -> onRight?.second?.invoke()
            SwipeToDismissBoxValue.EndToStart -> onLeft?.second?.invoke()
            else -> {}
        }
        if (v != SwipeToDismissBoxValue.Settled) Haptics.cue(Haptics.Cue.DONE)
        false   // spring back: the action ran, the list itself updates
    }, positionalThreshold = { it * .35f })
    SwipeToDismissBox(state, enableDismissFromStartToEnd = right != null, enableDismissFromEndToStart = left != null,
        backgroundContent = {
            // 2026-12-07 (owner screenshot): with glass rows the action layer showed through when nothing was swiped.
            // It is drawn only while the row is actually moving.
            if (state.dismissDirection == SwipeToDismissBoxValue.Settled) return@SwipeToDismissBox
            val toRight = state.dismissDirection == SwipeToDismissBoxValue.StartToEnd
            val label = if (toRight) right?.first else left?.first
            Box(Modifier.fillMaxSize().clip(RoundedCornerShape(p.radius.dp))
                .background(if (toRight) p.good.copy(alpha = .35f) else p.acc.copy(alpha = .30f)).padding(horizontal = 18.dp),
                contentAlignment = if (toRight) Alignment.CenterStart else Alignment.CenterEnd) {
                Text(label.orEmpty(), fontWeight = FontWeight.SemiBold, color = p.text)
            }
        }) { content() }
}

// ------------------------------------------------------------------------ Big title that tucks away
/** 0 = page at the top (big title), 1 = scrolled (small title). Fed by the NavHost's nested scroll in MainActivity. */
object TitleTuck {
    var frac by mutableFloatStateOf(0f)
    private var offset = 0f
    val connection = object : NestedScrollConnection {
        override fun onPostScroll(consumed: Offset, available: Offset, source: NestedScrollSource): Offset {
            offset = (offset - consumed.y).coerceIn(0f, 240f)
            if (consumed.y > 0f && available.y > 0f) offset = 0f    // pulled past the top
            frac = (offset / 240f).coerceIn(0f, 1f)
            return Offset.Zero
        }
    }
    fun reset() { offset = 0f; frac = 0f }
}

// ------------------------------------------------------------------------ Peek a cover (single tap, owner)
/** A floating card over the page with the cover, a short summary and the main buttons; Open goes to the full page. */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun PeekCard(title: String, sub: String, summary: String, cover: @Composable (Modifier) -> Unit,
             primary: Pair<String, () -> Unit>?, open: () -> Unit, onDismiss: () -> Unit,
             rate: Triple<String, String, String>? = null,
             openLabel: String = "Open", extra: List<Pair<String, () -> Unit>> = emptyList(), note: String = "") {
    val p = ThemeState.palette
    // 2026-12-07 (pick 28, swipe to rate): rate = (server, kind, key). Swipe the cover up = liked, down = not for me;
    // it is the same rating as the 👍 / 👎 buttons, so the assistant learns from it.
    val scope = androidx.compose.runtime.rememberCoroutineScope()
    var drag by remember { mutableFloatStateOf(0f) }
    var rated by remember { mutableIntStateOf(0) }
    fun send(v: Int) {
        val (sid, kind, key) = rate ?: return
        rated = v
        Haptics.tap()
        scope.launch { runCatching { Repo.callAny(sid, "POST", "/v1/assistant/rate", org.json.JSONObject().put("kind", kind).put("key", key)
            .put("title", title).put("rating", v)) } }
    }
    ModalBottomSheet(onDismissRequest = onDismiss, containerColor = p.surf.copy(alpha = .96f)) {
        Column(Modifier.fillMaxWidth().padding(horizontal = 20.dp).padding(bottom = 26.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
            Row(horizontalArrangement = Arrangement.spacedBy(14.dp)) {
                Box {
                    cover(Modifier.width(110.dp).graphicsLayer { translationY = drag * .5f; rotationZ = drag / 60f }
                        .then(if (rate != null) Modifier.pointerInput(Unit) {
                            detectVerticalDragGestures(onDragEnd = {
                                if (drag < -70.dp.toPx()) send(1) else if (drag > 70.dp.toPx()) send(-1)
                                drag = 0f
                            }, onDragCancel = { drag = 0f }) { ch, dy -> ch.consume(); drag += dy }
                        } else Modifier))
                    if (rated != 0) IconText(if (rated == 1) "👍" else "👎", color = Color.White, iconSize = 34.dp, modifier = Modifier.align(Alignment.Center))   // pick A1
                }
                Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    Text(title, fontSize = 18.sp, fontWeight = FontWeight.Bold, color = p.text, maxLines = 3, overflow = TextOverflow.Ellipsis)
                    if (sub.isNotBlank()) Text(sub, fontSize = 13.sp, color = p.mute)
                    if (summary.isNotBlank()) Text(summary, fontSize = 13.sp, color = p.text, maxLines = 6, overflow = TextOverflow.Ellipsis)
                }
            }
            if (note.isNotBlank()) Text(note, fontSize = 12.sp, color = p.acc)
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                primary?.let { (l, go) -> HlButton(l, fill = true) { onDismiss(); go() } }
                HlButton(openLabel) { onDismiss(); open() }
            }
            // 2026-12-17: more actions on their own row (e.g. "Find a torrent" on a season pick)
            if (extra.isNotEmpty()) Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                extra.forEach { (l, go) -> HlButton(l, small = true) { onDismiss(); go() } }
            }
            if (rate != null) Text(when (rated) { 1 -> "Liked. The assistant will suggest more like this."; -1 -> "Noted: not for you. It won't be suggested."
                else -> "Swipe the cover up if you liked it, down if not." }, fontSize = 12.sp, color = p.mute)
        }
    }
}

// ------------------------------------------------------------------------ Status island
/** A small glass pill at the top of the main pages: what is running now (downloads, jobs, music). Tap to see more. */
@Composable
fun BoxScope.StatusIsland(nav: NavHostController) {
    val p = ThemeState.palette
    val ovs by Repo.overviews.collectAsState()
    val st by Playback.state.collectAsState()
    val id = Focus.id ?: return
    val ov = ovs[id]
    val jobs = ov?.jobs.orEmpty().filter { !it.done }
    val music = st.current?.takeIf { st.playing }?.title
    val parts = listOfNotNull(
        jobs.takeIf { it.isNotEmpty() }?.let { "${it.size} running" },
        music?.let { "♪ $it" },
    )
    if (parts.isEmpty()) return
    var open by remember { mutableStateOf(false) }
    Column(Modifier.align(Alignment.TopCenter).statusBarsPadding().padding(top = 2.dp).clip(RoundedCornerShape(if (open) 18.dp else 50.dp))
        .background(p.surf.copy(alpha = .88f)).clickable { open = !open }.padding(horizontal = 14.dp, vertical = 6.dp),
        horizontalAlignment = Alignment.CenterHorizontally) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Box(Modifier.size(7.dp).clip(RoundedCornerShape(50)).background(p.good))
            Spacer(Modifier.width(7.dp))
            Text(parts.joinToString(" · "), fontSize = 12.sp, color = p.text, maxLines = 1, overflow = TextOverflow.Ellipsis)
        }
        if (open) {
            jobs.take(4).forEach { Text(it.name, fontSize = 12.sp, color = p.mute, maxLines = 1, overflow = TextOverflow.Ellipsis) }
            Text("Open downloads ›", fontSize = 12.sp, color = p.acc, modifier = Modifier.clickable { nav.navigate("downloadshub/" + android.net.Uri.encode(id)) }.padding(top = 4.dp))
        }
    }
}


// ------------------------------------------------------------------------ One place for alerts + one-tap fixes
/** Alert id -> (group, fix label, what it does, action). Ids come from agent server_app.active_alerts(). */
internal fun alertFix(id: String, text: String): Triple<String, String, String>? = when {
    id.startsWith("c:") && id.endsWith(":down") -> Triple("Services", "Restart", "Starts ${id.split(":")[1]} again; its data stays")
    id.startsWith("c:") && id.endsWith(":unhealthy") -> Triple("Services", "Restart", "Restarts ${id.split(":")[1]}; its data stays")
    id.startsWith("d:") -> Triple("Disks", "Space saver", "Shows what can be moved or freed")
    id.startsWith("smart:") -> Triple("Disks", "Look", "Opens the drive's health")
    id.startsWith("a:") -> Triple("Services", "Look", "Opens the app's health")
    id == "temp" -> Triple("Server", "Look", "Opens the machine's health")
    id.startsWith("sec") || text.contains("device", true) -> Triple("Security", "Look", "Opens the security centre")
    else -> null
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun AlertsSheet(id: String, nav: NavHostController, onDismiss: () -> Unit) {
    val p = ThemeState.palette
    val ovs by Repo.overviews.collectAsState()
    AlertHides.hidden.collectAsState().value   // recompose when they are hidden
    val alerts = AlertHides.visible(id, ovs[id]?.alerts.orEmpty())
    val scope = rememberCoroutineScope()
    val ctx = LocalContext.current
    var done by remember { mutableStateOf(setOf<String>()) }
    val enc = android.net.Uri.encode(id)
    ModalBottomSheet(onDismissRequest = onDismiss, containerColor = p.surf.copy(alpha = .96f)) {
        Column(Modifier.fillMaxWidth().verticalScroll(rememberScrollState()).padding(horizontal = 16.dp).padding(bottom = 24.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                Text("Alerts · ${alerts.size}", fontSize = 18.sp, fontWeight = FontWeight.Bold, color = p.text, modifier = Modifier.weight(1f))
                ClearAllAlerts(id, alerts)
            }
            if (alerts.isEmpty()) EmptyArt(EmptyKind.CHECK, "All good", "Nothing needs you right now.")
            alerts.groupBy { alertFix(it.id, it.text)?.first ?: "Other" }.forEach { (group, rows) ->
                GroupLbl(group)
                rows.forEach { a ->
                    val fix = alertFix(a.id, a.text)
                    Row(Modifier.fillMaxWidth().clip(RoundedCornerShape(14.dp)).background(p.surf2.copy(alpha = .7f)).padding(10.dp),
                        verticalAlignment = Alignment.CenterVertically) {
                        Box(Modifier.width(4.dp).height(34.dp).clip(RoundedCornerShape(2.dp))
                            .background(if (group in setOf("Services", "Security")) p.bad else p.warn))
                        Column(Modifier.weight(1f).padding(horizontal = 10.dp)) {
                            Text(a.text, fontSize = 14.sp, color = p.text)
                            fix?.let { Text(if (a.id in done) "Done" else it.third, fontSize = 12.sp, color = p.mute) }
                        }
                        if (fix != null && a.id !in done) HlButton(fix.second, small = true, fill = true) {
                            when {
                                a.id.startsWith("c:") -> scope.launch { runCatching { Repo.docker(id, a.id.split(":")[1], "restart") }
                                    .onSuccess { done = done + a.id }
                                    .onFailure { android.widget.Toast.makeText(ctx, friendlyError(it), android.widget.Toast.LENGTH_LONG).show() } }
                                a.id.startsWith("d:") -> { onDismiss(); nav.navigate("storage/$enc") }
                                a.id.startsWith("smart:") || a.id == "temp" || a.id.startsWith("a:") -> { onDismiss(); nav.navigate("health/$enc") }
                                else -> { onDismiss(); nav.navigate("security/$enc") }
                            }
                        }
                    }
                }
            }
        }
    }
}

// ------------------------------------------------------------------------ Quick command bar
/** Type what you want: actions (Wake the PC, Pause downloads...), pages, or search everything. Opened by pulling
 *  down from the top of a main page. */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun CommandBar(nav: NavHostController, onDismiss: () -> Unit) {
    val p = ThemeState.palette
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    var q by remember { mutableStateOf("") }
    var msg by remember { mutableStateOf<String?>(null) }
    val focus = remember { FocusRequester() }
    val s = Focus.resolve(Repo.servers.value, Repo.links.value)
    LaunchedEffect(Unit) { runCatching { focus.requestFocus() } }
    ModalBottomSheet(onDismissRequest = onDismiss, containerColor = p.surf.copy(alpha = .96f)) {
        Column(Modifier.fillMaxWidth().padding(horizontal = 16.dp).padding(bottom = 24.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            SearchField(q, { q = it }, singleLine = true, label = { Text("Do or find anything") },
                keyboardOptions = KeyboardOptions(imeAction = ImeAction.Search),
                keyboardActions = KeyboardActions(onSearch = { s?.let { onDismiss(); nav.navigate("find/" + android.net.Uri.encode(it.id) + "?q=" + android.net.Uri.encode(q.trim())) } }),
                modifier = Modifier.fillMaxWidth().focusRequester(focus))
            val words = q.trim().lowercase()
            if (words.length >= 2 && s != null) {
                val acts = PALETTE_ACTIONS.filter { a -> words.split(" ").all { w -> a.label.lowercase().contains(w) || a.words.contains(w) } }.take(4)
                acts.forEach { a ->
                    CmdRow(Ico.BOLT, a.label, "Action") { CmdFavs.used("a:" + a.label); scope.launch { msg = runCatching { a.run(s) }.getOrElse { it.message ?: "Failed" } } }
                }
                searchFeatures(q, true).take(5).forEach { f ->
                    CmdRow(f.icon, f.name, f.where) { CmdFavs.used("f:" + f.name); onDismiss(); nav.openFeature(ctx, s, f) }
                }
                CmdRow("🔍", "Search everything for “${q.trim()}”", "Find") {
                    onDismiss(); nav.navigate("find/" + android.net.Uri.encode(s.id) + "?q=" + android.net.Uri.encode(q.trim()))
                }
            } else {
                // 2026-12-07 (pick 33): what you use most, one tap away; plus focus and hush
                val favs = CmdFavs.top(5)
                if (favs.isNotEmpty() && s != null) {
                    Text("Your favourites", fontSize = 12.sp, color = p.mute)
                    favs.forEach { key ->
                        if (key.startsWith("f:")) FEATURES.firstOrNull { it.name == key.removePrefix("f:") }?.let { f ->
                            CmdRow(f.icon, f.name, "★ " + f.where) { CmdFavs.used(key); onDismiss(); nav.openFeature(ctx, s, f) } }
                        else PALETTE_ACTIONS.firstOrNull { it.label == key.removePrefix("a:") }?.let { a ->
                            CmdRow(Ico.BOLT, a.label, "★ Action") { CmdFavs.used(key); scope.launch { msg = runCatching { a.run(s) }.getOrElse { it.message ?: "Failed" } } } }
                    }
                }
                CmdRow(Ico.LOCATE, if (FocusMode.on) "Leave focus mode" else "Focus mode", "Hide the dock and extras") { FocusMode.toggle(ctx); onDismiss() }
                CmdRow(Ico.CLOCK, "Hush for an hour", "Hold downloads, quiet alerts") { Hush.start(ctx); onDismiss() }
                Text("Try “wake pc”, “pause downloads”, “frieren”, “splats”.", fontSize = 12.sp, color = p.mute)
            }
            msg?.let { Text(it, fontSize = 13.sp, color = p.acc) }
        }
    }
}

@Composable
private fun CmdRow(icon: String, label: String, kind: String, go: () -> Unit) {
    val p = ThemeState.palette
    Row(Modifier.fillMaxWidth().clip(RoundedCornerShape(12.dp)).clickable { Haptics.tap(); go() }.padding(horizontal = 6.dp, vertical = 10.dp),
        verticalAlignment = Alignment.CenterVertically) {
        // icon: a line-icon path (features and actions) or a single symbol
        Box(Modifier.size(30.dp).clip(RoundedCornerShape(9.dp)).background(p.acc.copy(alpha = .14f)), contentAlignment = Alignment.Center) {
            if (icon.length > 3 && icon.first() == 'M') LineIcon(icon, p.acc, 18.dp, box = 22f) else Text(icon, fontSize = 15.sp)
        }
        Spacer(Modifier.width(10.dp))
        Text(label, fontSize = 15.sp, color = p.text, modifier = Modifier.weight(1f), maxLines = 1, overflow = TextOverflow.Ellipsis)
        Text(kind, fontSize = 11.sp, color = p.mute)
    }
}

// ------------------------------------------------------------------------ Feel: gentle taps and sounds
object FeelPrefs {
    private fun sp() = Repo.app.getSharedPreferences("comfort", android.content.Context.MODE_PRIVATE)
    var sounds by mutableStateOf(runCatching { sp().getBoolean("sounds", false) }.getOrDefault(false))
        private set
    fun switchSounds(on: Boolean) { sounds = on; sp().edit().putBoolean("sounds", on).apply(); if (on) click() }
    /** A soft system click (respects the phone's own "touch sounds" volume). */
    fun click() {
        if (!sounds) return
        runCatching { Repo.app.getSystemService(AudioManager::class.java).playSoundEffect(AudioManager.FX_KEY_CLICK, .35f) }
    }
}

// ------------------------------------------------------------------------ Warm night reading
/** True between 20:00 and 07:00 when the owner has not turned it off (books reader; manga keeps true colours). */
object NightWarm {
    private fun sp() = Repo.app.getSharedPreferences("comfort", android.content.Context.MODE_PRIVATE)
    var enabled by mutableStateOf(runCatching { sp().getBoolean("night_warm", true) }.getOrDefault(true))
        private set
    fun set(on: Boolean) { enabled = on; sp().edit().putBoolean("night_warm", on).apply() }
    fun now(): Boolean { val h = java.time.LocalTime.now().hour; return enabled && (h >= 20 || h < 7) }
}

/** One dot on the chapter timeline, with the line running through it. */
@Composable
fun TimelineDot(read: Boolean, started: Boolean) {
    val p = ThemeState.palette
    Canvas(Modifier.width(22.dp).fillMaxHeightCompat()) {
        val x = size.width / 2
        drawLine(p.mute.copy(alpha = .3f), Offset(x, 0f), Offset(x, size.height), 2.dp.toPx())
        val c = Offset(x, size.height / 2)
        val col = when { read -> p.mute; started -> p.acc; else -> p.acc2 }
        if (started) drawCircle(p.acc.copy(alpha = .3f), 9.dp.toPx(), c)
        drawCircle(col, 5.dp.toPx(), c)
    }
}

private fun Modifier.fillMaxHeightCompat() = this.fillMaxHeight()

// ------------------------------------------------------------------------ First-run tour (owner pick)
/** Four short glass cards over the sky, once per phone (Settings can show it again by clearing "tour"). */
@Composable
fun FirstRunTour() {
    val sp = remember { Repo.app.getSharedPreferences("ui", android.content.Context.MODE_PRIVATE) }
    var show by remember { mutableStateOf(!sp.getBoolean("tour_v1", false)) }
    if (!show) return
    val p = ThemeState.palette
    val cards = listOf(
        Triple(EmptyKind.ORBIT, "Welcome to Homelab", "Your server, films, books, manga, games and files, with an assistant that helps quietly."),
        Triple(EmptyKind.SEARCH, "Pull down to do anything", "Pull from the top of a main page: type “wake pc”, “pause downloads” or a title."),
        Triple(EmptyKind.BELL, "One place for alerts", "The bell on Home lists what needs you, each with its one-tap fix."),
        Triple(EmptyKind.HEART, "Make it yours", "Hold a tile to pin it to Home and drag to arrange. Settings changes the sky and sounds."),
    )
    var page by remember { mutableStateOf(0) }
    fun finish() { sp.edit().putBoolean("tour_v1", true).apply(); show = false }
    androidx.compose.ui.window.Dialog(onDismissRequest = { finish() }) {
        Column(Modifier.fillMaxWidth().clip(RoundedCornerShape(28.dp)).background(p.surf.copy(alpha = .94f)).padding(22.dp),
            horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.spacedBy(10.dp)) {
            val (art, title, line) = cards[page]
            EmptyArt(art, title, line)
            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                cards.indices.forEach { i -> Box(Modifier.height(5.dp).width(if (i == page) 18.dp else 6.dp).clip(RoundedCornerShape(3.dp)).background(if (i == page) p.acc else p.mute.copy(alpha = .4f))) }
            }
            HlButton(if (page < cards.size - 1) "Next" else "Start", fill = true) { if (page < cards.size - 1) page++ else finish() }
            Text("Skip", fontSize = 13.sp, color = p.mute, modifier = Modifier.clickable { finish() }.padding(6.dp))
        }
    }
}


/** 2026-12-07 (pick 33): how often each command-bar entry is used ("f:<feature>" / "a:<action>"). */
internal object CmdFavs {
    private fun sp() = Repo.app.getSharedPreferences("cmd_favs", android.content.Context.MODE_PRIVATE)
    fun used(key: String, times: Int = 1) { runCatching { sp().edit().putInt(key, sp().getInt(key, 0) + times).apply() } }
    fun top(n: Int): List<String> = runCatching { sp().all.entries.mapNotNull { e -> (e.value as? Int)?.let { e.key to it } }
        .sortedByDescending { it.second }.take(n).map { it.first } }.getOrDefault(emptyList())
}
