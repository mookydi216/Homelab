package dev.homelab.phone

import android.content.Context
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.net.Uri
import android.os.BatteryManager
import androidx.compose.animation.core.Animatable
import androidx.compose.animation.core.LinearEasing
import androidx.compose.animation.core.tween
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.detectHorizontalDragGestures
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.layout.onGloballyPositioned
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import androidx.navigation.NavHostController
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.text.SimpleDateFormat
import java.util.Calendar
import java.util.Locale

// =====================================================================================================================
// 21 / 32 (owner picks, Orbit Picks II): reading pace. Learned on the phone only, from how far you get while reading.
// =====================================================================================================================

internal object ReadingPace {
    private fun sp() = Repo.app.getSharedPreferences("pace", Context.MODE_PRIVATE)
    private fun today(): String = SimpleDateFormat("yyyy-MM-dd", Locale.US).format(System.currentTimeMillis())
    private const val GAP_MS = 5 * 60_000L   // a pause longer than this ends a reading session

    /** Called whenever a book or chapter position is saved (BookState.setPos). key = "server|item". */
    fun update(key: String, f: Float) {
        runCatching {
            val s = sp()
            val now = System.currentTimeMillis()
            val parts = s.getString("b:$key", null)?.split(',')
            var active = parts?.getOrNull(0)?.toLongOrNull() ?: 0L
            var prog = parts?.getOrNull(1)?.toFloatOrNull() ?: 0f
            val lastF = parts?.getOrNull(2)?.toFloatOrNull() ?: f
            val lastAt = parts?.getOrNull(3)?.toLongOrNull() ?: 0L
            val e = s.edit()
            if (lastAt > 0 && now - lastAt in 1 until GAP_MS && f > lastF) {
                active += now - lastAt
                prog += f - lastF
                val d = "d:" + today()
                e.putLong(d, s.getLong(d, 0L) + (now - lastAt))
            }
            if (lastF < .97f && f >= .97f) { val c = "c:" + today(); e.putInt(c, s.getInt(c, 0) + 1) }
            if (lastAt == 0L || now - lastAt >= GAP_MS) TodayLog.reading(key)
            e.putString("b:$key", "$active,$prog,$f,$now").apply()
        }
    }

    /** Minutes still to read at your own pace on this book, or null until there is enough to go on. */
    fun minutesLeft(key: String, f: Float): Int? {
        val parts = sp().getString("b:$key", null)?.split(',') ?: return null
        val active = parts.getOrNull(0)?.toLongOrNull() ?: return null
        val prog = parts.getOrNull(1)?.toFloatOrNull() ?: return null
        if (active < 3 * 60_000L || prog < .01f) return null
        val perMs = prog / active
        return (((1f - f).coerceAtLeast(0f) / perMs) / 60_000f).toInt().coerceAtLeast(1)
    }

    /** Average minutes read per reading day over the last two weeks. */
    private fun minutesPerDay(): Float? {
        val s = sp()
        val c = Calendar.getInstance()
        val fmt = SimpleDateFormat("yyyy-MM-dd", Locale.US)
        val days = (0 until 14).map { c.timeInMillis = System.currentTimeMillis() - it * 86_400_000L; s.getLong("d:" + fmt.format(c.time), 0L) }.filter { it > 0 }
        if (days.isEmpty()) return null
        return days.sum() / days.size / 60_000f
    }

    private fun chaptersPerDay(): Float? {
        val s = sp()
        val fmt = SimpleDateFormat("yyyy-MM-dd", Locale.US)
        val days = (0 until 14).map { s.getInt("c:" + fmt.format(System.currentTimeMillis() - it * 86_400_000L), 0) }.filter { it > 0 }
        if (days.isEmpty()) return null
        return days.sum().toFloat() / days.size
    }

    fun duration(min: Int): String = if (min >= 60) "${min / 60} h" + (if (min % 60 > 0) " ${min % 60} min" else "") else "$min min"

    private fun inDays(days: Float): String = when {
        days <= 1f -> "done today"
        days < 1.6f -> "done tomorrow"
        else -> "done in ${kotlin.math.ceil(days).toInt()} days"
    }

    /** 21 + 32: "2 h 10 min left · done in 4 days" (null until the phone has seen you read this book a little). */
    fun label(key: String, f: Float): String? {
        val m = minutesLeft(key, f) ?: return null
        val perDay = minutesPerDay()
        return duration(m) + " left" + (perDay?.takeIf { it > 1f }?.let { " · " + inDays(m / it) } ?: "")
    }

    /** 32 for a manga series: "12 chapters left · done in 4 days". */
    fun seriesLabel(unread: Int): String? {
        if (unread <= 0) return null
        val perDay = chaptersPerDay() ?: return "$unread chapter${if (unread == 1) "" else "s"} left"
        return "$unread chapter${if (unread == 1) "" else "s"} left · " + inDays(unread / perDay)
    }
}

// =====================================================================================================================
// 34: Today - one timeline of what happened today: alerts, reading, things kept on the phone.
// =====================================================================================================================

internal object TodayLog {
    private fun sp() = Repo.app.getSharedPreferences("today_log", Context.MODE_PRIVATE)
    private fun day(t: Long) = SimpleDateFormat("yyyy-MM-dd", Locale.US).format(t)

    fun add(kind: String, text: String, route: String = "") {
        runCatching {
            val now = System.currentTimeMillis()
            val k = day(now)
            val arr = runCatching { JSONArray(sp().getString(k, "[]")) }.getOrDefault(JSONArray())
            if (arr.length() > 0 && arr.getJSONObject(arr.length() - 1).optString("text") == text) return
            arr.put(JSONObject().put("t", now).put("kind", kind).put("text", text).put("route", route))
            val e = sp().edit().putString(k, arr.toString())
            sp().all.keys.filter { it < day(now - 3 * 86_400_000L) }.forEach { e.remove(it) }   // keep three days
            e.apply()
        }
    }

    /** A reading session started; the title is filled in later from the shelf when it is known. */
    fun reading(key: String) = add("read", key)

    fun today(): List<JSONObject> = runCatching { JSONArray(sp().getString(day(System.currentTimeMillis()), "[]")) }
        .getOrDefault(JSONArray()).let { a -> (0 until a.length()).map { a.getJSONObject(it) } }
}

private fun startOfToday(): Long = Calendar.getInstance().apply {
    set(Calendar.HOUR_OF_DAY, 0); set(Calendar.MINUTE, 0); set(Calendar.SECOND, 0); set(Calendar.MILLISECOND, 0) }.timeInMillis

@Composable
fun TodayScreen(id: String, nav: NavHostController) {
    val ctx = LocalContext.current
    val p = ThemeState.palette
    var rows by remember(id) { mutableStateOf<List<Triple<Long, String, String>>?>(null) }   // time, icon, text
    LaunchedEffect(id) {
        val since = startOfToday()
        val out = mutableListOf<Triple<Long, String, String>>()
        AlertLog.all(id).filter { it.optLong("t") >= since }.forEach { out += Triple(it.optLong("t"), "⚠", it.optString("x").take(140)) }
        val titles = withContext(Dispatchers.Default) {
            runCatching { Repo.libraryList(id, "books").map(LibItem::of).associate { it.id to it.title } }.getOrDefault(emptyMap())
        }
        TodayLog.today().forEach { e ->
            val text = e.optString("text")
            when (e.optString("kind")) {
                "read" -> {
                    val item = text.substringAfter('|')
                    if (text.substringBefore('|') == id || '|' !in text) out += Triple(e.optLong("t"), "📖", "Reading " + (titles[item] ?: "a manga chapter"))
                }
                else -> out += Triple(e.optLong("t"), "•", text)
            }
        }
        OfflineMedia.all(ctx).filter { it.state == "done" && it.done >= since }.forEach { out += Triple(it.done, "⤓", "Kept on the phone: " + it.title) }
        if (Hush.active(ctx)) out += Triple(Hush.until(ctx) - 3_600_000L, "🤫", "Hushed for an hour")
        rows = out.sortedByDescending { it.first }
    }
    androidx.compose.foundation.layout.Column(Modifier.fillMaxSize()) {
        HlBackHeader("Today", { nav.popBackStack() }, kicker = "What happened today")
        val list = rows
        when {
            list == null -> Skeleton(5)
            list.isEmpty() -> EmptyState("A quiet day", "Alerts, reading and things you keep on the phone show here as they happen.")
            else -> LazyColumn(Modifier.fillMaxSize().padding(horizontal = 16.dp)) {
                list.forEachIndexed { i, (t, icon, text) ->
                    item(key = "$t$i") {
                        Row(Modifier.fillMaxWidth().height(androidx.compose.foundation.layout.IntrinsicSize.Min)) {
                            Text(SimpleDateFormat("HH:mm", Locale.getDefault()).format(t), fontSize = 12.sp, color = p.mute, modifier = Modifier.width(48.dp).padding(top = 12.dp))
                            Box(Modifier.width(26.dp).fillMaxHeight(), contentAlignment = Alignment.TopCenter) {
                                Box(Modifier.width(2.dp).fillMaxHeight().background(p.line))
                                Box(Modifier.padding(top = 12.dp).size(14.dp).clip(CircleShape).background(if (i == 0) p.acc else p.surf2).border(1.dp, p.acc.copy(alpha = .5f), CircleShape))   // solid: covers the line behind it
                            }
                            Panel(Modifier.padding(vertical = 4.dp)) { Text("$icon  $text", fontSize = 13.sp, color = p.text) }
                        }
                    }
                }
            }
        }
    }
}

// =====================================================================================================================
// 35: device strip - phone, watch, dongle and server as chips across the top of Home.
// =====================================================================================================================

@Composable
fun DeviceStrip(id: String, ov: Overview?) {
    val ctx = LocalContext.current
    val p = ThemeState.palette
    var strip by remember(id) { mutableStateOf<JSONObject?>(null) }
    var tick by remember { mutableIntStateOf(0) }
    LaunchedEffect(id, tick) { strip = runCatching { Repo.devicesStrip(id) }.getOrNull(); kotlinx.coroutines.delay(120_000); tick++ }
    val bm = remember { ctx.getSystemService(BatteryManager::class.java) }
    val phonePct = remember(tick) { runCatching { bm?.getIntProperty(BatteryManager.BATTERY_PROPERTY_CAPACITY) }.getOrNull() }
    val charging = remember(tick) { runCatching { bm?.isCharging == true }.getOrDefault(false) }
    Row(Modifier.fillMaxWidth().sideScroll(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        @Composable fun chip(icon: String, name: String, value: String, low: Boolean = false) {
            Row(Modifier.clip(RoundedCornerShape(18.dp)).background(p.surf.copy(alpha = .6f)).padding(horizontal = 12.dp, vertical = 7.dp),
                verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                EmojiIcon.path(icon)?.let { IconDisc(it, if (low) p.bad else p.acc, 22.dp) } ?: Text(icon, fontSize = 13.sp)   // 2026-12-08
                Text(name, fontSize = 12.sp, color = p.text, fontWeight = FontWeight.Medium)
                Text(value.removeSuffix(" ⚡"), fontSize = 12.sp, color = if (low) p.bad else p.mute)
                if (value.endsWith(" ⚡")) LineIcon("M13 2L4 14h7l-1 8 9-12h-7z", p.good, 13.dp, 24f)
            }
        }
        chip("📱", "Phone", (phonePct?.let { "$it%" } ?: "") + if (charging) " ⚡" else "", (phonePct ?: 100) <= 20 && !charging)
        strip?.optJSONArray("devices").objects().filter { it.optString("kind") != "phone" }.forEach { d ->
            val lvl = d.opt("level")?.toString()?.toDoubleOrNull()?.toInt()
            chip(if (d.optString("kind") == "watch") "⌚" else "◉", d.optString("name").take(14),
                (lvl?.let { "$it%" } ?: "–") + if (d.optBoolean("charging")) " ⚡" else "", lvl != null && lvl <= 20 && !d.optBoolean("charging"))
        }
        strip?.optJSONObject("dongle")?.takeIf { it.optBoolean("found") }?.let { chip("🔑", "Dongle", if (it.optBoolean("online")) "on" else "unplugged") }
        ov?.let { chip("🖥", "Server", "${it.cpu}% CPU" + (it.temp?.let { t -> " · $t°" } ?: ""), (it.temp ?: 0) >= 85) }
    }
}

// =====================================================================================================================
// 29: release calendar strip - the coming week of episodes and films.
// =====================================================================================================================

@Composable
fun ReleaseStrip(id: String) {
    val p = ThemeState.palette
    var days by remember(id) { mutableStateOf<List<JSONObject>>(emptyList()) }
    var pick by remember { mutableIntStateOf(0) }
    LaunchedEffect(id) { days = runCatching { Repo.upcoming(id)?.optJSONArray("days").objects() }.getOrNull().orEmpty() }
    if (days.isEmpty() || days.all { it.optJSONArray("items").objects().isEmpty() }) return
    val dayFmt = SimpleDateFormat("EEE", Locale.getDefault())
    val parse = SimpleDateFormat("yyyy-MM-dd", Locale.US)
    Panel {
        PanelHead("This week", null, small = true)
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
            days.forEachIndexed { i, d ->
                val date = runCatching { parse.parse(d.optString("date")) }.getOrNull()
                val n = d.optJSONArray("items").objects().size
                Column(Modifier.clip(RoundedCornerShape(14.dp)).background(if (i == pick) p.acc.copy(alpha = .22f) else Color.Transparent)
                    .clickable { pick = i }.padding(horizontal = 7.dp, vertical = 6.dp), horizontalAlignment = Alignment.CenterHorizontally) {
                    Text(if (i == 0) "Today" else date?.let { dayFmt.format(it) } ?: "", fontSize = 10.sp, color = p.mute)
                    Text(d.optString("date").takeLast(2).trimStart('0'), fontSize = 16.sp, fontWeight = FontWeight.SemiBold, color = if (i == pick) p.acc else p.text)
                    Row(horizontalArrangement = Arrangement.spacedBy(2.dp)) {
                        repeat(minOf(n, 3)) { Box(Modifier.size(4.dp).clip(CircleShape).background(p.acc)) }
                        if (n == 0) Box(Modifier.size(4.dp))
                    }
                }
            }
        }
        val items = days.getOrNull(pick)?.optJSONArray("items").objects()
        if (items.isEmpty()) Lbl("Nothing comes out that day.")
        items.take(6).forEach { it ->
            Text((when (it.optString("kind")) { "film" -> "🎬 "; "anime" -> "✦ "; else -> "📺 " }) + it.optString("title") +
                it.optString("sub").takeIf { s -> s.isNotBlank() }?.let { s -> "  ·  $s" }.orEmpty(),
                fontSize = 13.sp, color = p.text, maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.padding(top = 4.dp))
        }
    }
}

// =====================================================================================================================
// 23: what's new as stories - new chapters and episodes, tapped through full screen.
// =====================================================================================================================

internal class Story(val title: String, val line: String, val route: String, val art: @Composable (Modifier) -> Unit)

@Composable
fun StoriesRow(s: Server, nav: NavHostController) {
    val p = ThemeState.palette
    var stories by remember(s.id) { mutableStateOf<List<Story>>(emptyList()) }
    var open by remember { mutableStateOf(-1) }
    LaunchedEffect(s.id) {
        val enc = Uri.encode(s.id)
        val out = mutableListOf<Story>()
        kotlinx.coroutines.coroutineScope {
            val stJob = async { runCatching { Repo.mangaState(s.id) }.getOrNull() }
            val libJob = async { runCatching { Repo.mangaLibrary(s.id) }.getOrNull() }
            val jfJob = async { runCatching { Repo.jfItems(s.id, "", "", "Episode,Movie", 0, "DateCreated", 8)?.optJSONArray("items").objects() }.getOrNull() }
            val shelf = libJob.await()?.optJSONArray("series").objects()
            ContinueManga.recent(stJob.await(), shelf, 8).forEach { r ->
                out += Story(r.title, r.line, "read/$enc/manga/${Uri.encode(r.iid)}?series=${Uri.encode(r.mid)}") { m -> MangaCover(s.id, r.mid, r.title, m) }
            }
            jfJob.await().orEmpty().forEach { j ->
                val series = j.optString("series").takeIf { it.isNotBlank() && it != "null" }
                out += Story(series ?: j.optString("name"), if (series != null) "New episode · " + j.optString("name") else "New film",
                    "jfplay/$enc/${Uri.encode(j.optString("id"))}?start=0") { m -> Poster(s.id, j, m, 500) }
            }
        }
        stories = out
    }
    if (stories.isEmpty()) return
    Row(Modifier.fillMaxWidth().sideScroll(), horizontalArrangement = Arrangement.spacedBy(12.dp)) {
        stories.forEachIndexed { i, st ->
            Column(Modifier.width(66.dp).clickable { open = i }, horizontalAlignment = Alignment.CenterHorizontally) {
                Box(Modifier.size(62.dp).clip(CircleShape).background(Brush.sweepGradient(listOf(p.acc, p.acc2, p.acc))).padding(2.5.dp)
                    .clip(CircleShape).background(p.bg).padding(2.dp).clip(CircleShape)) {
                    st.art(Modifier.fillMaxSize())
                }
                Text(st.title, fontSize = 10.sp, color = p.text, maxLines = 1, overflow = TextOverflow.Ellipsis)
            }
        }
    }
    if (open >= 0) StoriesViewer(stories, open, { open = -1 }) { route -> open = -1; nav.navigate(route) }
}

@Composable
private fun StoriesViewer(stories: List<Story>, start: Int, close: () -> Unit, go: (String) -> Unit) {
    var at by remember { mutableIntStateOf(start) }
    val prog = remember { Animatable(0f) }
    LaunchedEffect(at) {
        prog.snapTo(0f)
        prog.animateTo(1f, tween(5000, easing = LinearEasing))
        if (at < stories.size - 1) at++ else close()
    }
    Dialog(onDismissRequest = close, properties = DialogProperties(usePlatformDefaultWidth = false)) {
        val st = stories[at]
        Box(Modifier.fillMaxSize().background(Color.Black).pointerInput(at) {
            detectTapGestures { o -> if (o.x < size.width / 3) { if (at > 0) at-- } else if (at < stories.size - 1) at++ else close() }
        }) {
            st.art(Modifier.fillMaxSize().graphicsLayer { alpha = .9f })
            Box(Modifier.fillMaxSize().background(Brush.verticalGradient(0f to Color.Black.copy(alpha = .55f), .25f to Color.Transparent, .6f to Color.Transparent, 1f to Color.Black.copy(alpha = .85f))))
            Row(Modifier.fillMaxWidth().statusBarsPadding().padding(10.dp), horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                stories.indices.forEach { i ->
                    Box(Modifier.weight(1f).height(3.dp).clip(RoundedCornerShape(2.dp)).background(Color.White.copy(alpha = .3f))) {
                        Box(Modifier.fillMaxHeight().fillMaxWidth(when { i < at -> 1f; i == at -> prog.value; else -> 0f }).background(Color.White))
                    }
                }
            }
            Column(Modifier.align(Alignment.BottomStart).padding(20.dp).padding(bottom = 24.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                Text(st.line, color = Color.White.copy(alpha = .8f), fontSize = 13.sp)
                Text(st.title, color = Color.White, fontSize = 24.sp, lineHeight = 29.sp, fontWeight = FontWeight.Bold, maxLines = 3, overflow = TextOverflow.Ellipsis)
                HlButton("Open", fill = true) { go(st.route) }
            }
        }
    }
}

// =====================================================================================================================
// 38: On this day - photos from today's date in past years, as a stack you swipe through.
// =====================================================================================================================

@Composable
fun OnThisDayCard(id: String) {
    val p = ThemeState.palette
    var items by remember(id) { mutableStateOf<List<JSONObject>>(emptyList()) }
    var at by remember { mutableIntStateOf(0) }
    LaunchedEffect(id) { items = runCatching { Repo.memories(id)?.optJSONArray("items").objects() }.getOrNull().orEmpty().take(30) }
    if (items.isEmpty()) return
    val cur = items[at % items.size]
    var bmp by remember(cur.optString("image")) { mutableStateOf<Bitmap?>(null) }
    LaunchedEffect(cur.optString("image")) {
        bmp = withContext(Dispatchers.IO) { runCatching { Repo.bytesAt(id, cur.optString("image")).let { BitmapFactory.decodeByteArray(it, 0, it.size) } }.getOrNull() }
    }
    var dx by remember { mutableStateOf(0f) }
    Panel {
        PanelHead("On this day", cur.optString("name").substringBefore(" ·"), p.acc, small = true)
        Box(Modifier.fillMaxWidth().height(210.dp), contentAlignment = Alignment.Center) {
            // the next two cards peek out behind, a little turned
            listOf(2, 1).forEach { k -> if (items.size > k) Box(Modifier.fillMaxWidth(.82f).fillMaxHeight(.92f)
                .graphicsLayer { rotationZ = k * 3.5f; translationX = k * 10f }.clip(RoundedCornerShape(16.dp)).background(p.surf2)) }   // solid: cards lie on each other
            Box(Modifier.fillMaxWidth(.82f).fillMaxHeight(.92f).graphicsLayer { translationX = dx; rotationZ = dx / 40f }
                .clip(RoundedCornerShape(16.dp)).background(p.surf2)   // solid: cards lie on each other
                .pointerInput(items.size) {
                    detectHorizontalDragGestures(onDragEnd = {
                        if (kotlin.math.abs(dx) > 90.dp.toPx()) at = (at + if (dx < 0) 1 else items.size - 1) % items.size
                        dx = 0f
                    }) { ch, d -> ch.consume(); dx += d }
                }) {
                bmp?.let { Image(it.asImageBitmap(), cur.optString("caption"), Modifier.fillMaxSize(), contentScale = ContentScale.Crop) }
            }
        }
        Lbl(cur.optString("name") + "  ·  ${at % items.size + 1} of ${items.size}")
    }
}

// =====================================================================================================================
// 37: focus mode - hides the dock and everything floating, leaving what you read or watch.
// =====================================================================================================================

object FocusMode {
    var on by mutableStateOf(false)
    fun toggle(ctx: Context) { on = !on; Haptics.tap(ctx) }
}

@Composable
fun androidx.compose.foundation.layout.BoxScope.FocusExitPill() {
    if (!FocusMode.on) return
    val ctx = LocalContext.current
    Text("Focus on · tap to leave", fontSize = 11.sp, color = ThemeState.palette.mute,
        modifier = Modifier.align(Alignment.TopCenter).statusBarsPadding().padding(top = 4.dp).clip(RoundedCornerShape(14.dp))
            .background(ThemeState.palette.surf.copy(alpha = .7f)).clickable { FocusMode.toggle(ctx) }.padding(horizontal = 12.dp, vertical = 5.dp))
}

// =====================================================================================================================
// 25: home network map - devices as moons around the server, coloured by what they are doing.
// =====================================================================================================================

@Composable
fun NetworkOrbit(devices: List<JSONObject>, onPick: (JSONObject) -> Unit) {
    val p = ThemeState.palette
    if (devices.isEmpty()) return
    val anim = remember { Animatable(0f) }
    LaunchedEffect(Unit) { anim.animateTo(1f, tween(900)) }
    val placed = remember(devices) {
        devices.take(40).mapIndexed { i, d ->
            val ring = i % 3
            val count = devices.take(40).count { devices.indexOf(it) % 3 == ring }.coerceAtLeast(1)
            val k = devices.take(40).filterIndexed { j, _ -> j % 3 == ring }.indexOf(d)
            Triple(d, ring, (k.toFloat() / count) * 6.283f + ring * .6f)
        }
    }
    Panel {
        PanelHead("Network map", "${devices.size} devices", p.acc, small = true)
        Box(Modifier.fillMaxWidth().aspectRatio(1f).pointerInput(placed) {
            detectTapGestures { o ->
                val cx = size.width / 2f; val cy = size.height / 2f; val r0 = size.width * .16f
                placed.minByOrNull { (_, ring, ang) ->
                    val rr = r0 + (ring + 1) * size.width * .1f
                    val x = cx + kotlin.math.cos(ang) * rr; val y = cy + kotlin.math.sin(ang) * rr
                    (x - o.x) * (x - o.x) + (y - o.y) * (y - o.y)
                }?.let { onPick(it.first) }
            }
        }) {
            Canvas(Modifier.fillMaxSize()) {
                val cx = size.width / 2f; val cy = size.height / 2f; val r0 = size.width * .16f
                for (ring in 0..2) drawCircle(p.line.copy(alpha = .5f), r0 + (ring + 1) * size.width * .1f, Offset(cx, cy), style = androidx.compose.ui.graphics.drawscope.Stroke(1f))
                drawCircle(Brush.radialGradient(listOf(p.acc, p.acc.copy(alpha = .1f)), Offset(cx, cy), r0 * .6f), r0 * .55f, Offset(cx, cy))
                for ((d, ring, ang) in placed) {
                    val rr = (r0 + (ring + 1) * size.width * .1f) * anim.value
                    val x = cx + kotlin.math.cos(ang) * rr; val y = cy + kotlin.math.sin(ang) * rr
                    val online = d.optBoolean("online", true)
                    val known = d.optBoolean("known", true)
                    val c = when { !online -> p.mute.copy(alpha = .5f); !known -> p.warn; else -> p.good }
                    drawCircle(c.copy(alpha = .25f), 11f, Offset(x, y))
                    drawCircle(c, 6f, Offset(x, y))
                }
            }
            Text("Server", fontSize = 11.sp, color = p.bg, fontWeight = FontWeight.Bold, modifier = Modifier.align(Alignment.Center))
        }
        Lbl("Green: known and online · amber: unknown · grey: offline. Tap a moon for its name.")
    }
}

// =====================================================================================================================
// 30: sleep timer ring for the audiobook bar; shake the phone to add 10 minutes.
// =====================================================================================================================

@Composable
fun SleepRing(sleepAt: Long, total: Long, color: Color, size: androidx.compose.ui.unit.Dp = 30.dp) {
    var now by remember { mutableStateOf(System.currentTimeMillis()) }
    LaunchedEffect(sleepAt) { while (sleepAt > 0) { now = System.currentTimeMillis(); kotlinx.coroutines.delay(1000) } }
    val left = ((sleepAt - now).toFloat() / total.coerceAtLeast(1)).coerceIn(0f, 1f)
    Box(contentAlignment = Alignment.Center) {
        Canvas(Modifier.size(size)) {
            val sw = 3.dp.toPx()
            drawCircle(color.copy(alpha = .2f), radius = this.size.minDimension / 2 - sw / 2, style = androidx.compose.ui.graphics.drawscope.Stroke(sw))
            drawArc(color, -90f, 360f * left, false, topLeft = Offset(sw / 2, sw / 2),
                size = androidx.compose.ui.geometry.Size(this.size.width - sw, this.size.height - sw),
                style = androidx.compose.ui.graphics.drawscope.Stroke(sw, cap = androidx.compose.ui.graphics.StrokeCap.Round))
        }
        Text("${((sleepAt - now) / 60_000 + 1).coerceAtLeast(0)}", fontSize = 10.sp, color = color, fontWeight = FontWeight.Bold)
    }
}

/** Listens for a firm shake while a sleep timer runs and adds 10 minutes each time (at most once every 2 s). */
@Composable
fun ShakeToExtend(active: Boolean, onShake: () -> Unit) {
    val ctx = LocalContext.current
    val shaken by androidx.compose.runtime.rememberUpdatedState(onShake)
    androidx.compose.runtime.DisposableEffect(active) {
        val sm = ctx.getSystemService(android.hardware.SensorManager::class.java)
        val acc = sm?.getDefaultSensor(android.hardware.Sensor.TYPE_LINEAR_ACCELERATION)
        var last = 0L
        val l = object : android.hardware.SensorEventListener {
            override fun onSensorChanged(e: android.hardware.SensorEvent) {
                val g = kotlin.math.sqrt(e.values[0] * e.values[0] + e.values[1] * e.values[1] + e.values[2] * e.values[2])
                val now = System.currentTimeMillis()
                if (g > 14f && now - last > 2000) { last = now; shaken() }
            }
            override fun onAccuracyChanged(s: android.hardware.Sensor?, a: Int) {}
        }
        if (active && acc != null) sm.registerListener(l, acc, android.hardware.SensorManager.SENSOR_DELAY_UI)
        onDispose { sm?.unregisterListener(l) }
    }
}

// =====================================================================================================================
// 31: ambient now-playing - phone turned sideways while music plays.
// =====================================================================================================================

@Composable
fun AmbientNowPlaying(title: String, artist: String, positionMs: Long, durationMs: Long, playing: Boolean,
                      art: @Composable (Modifier) -> Unit, onToggle: () -> Unit) {
    val p = ThemeState.palette
    val bars = remember { List(28) { kotlin.random.Random.nextFloat() } }
    var t by remember { mutableStateOf(0f) }
    LaunchedEffect(playing) { while (playing) { androidx.compose.runtime.withFrameNanos { t = it / 1e9f } } }
    Row(Modifier.fillMaxSize().padding(28.dp).clickable { onToggle() }, verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(32.dp)) {
        art(Modifier.fillMaxHeight().aspectRatio(1f).clip(RoundedCornerShape(20.dp)))
        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(10.dp)) {
            Text(title, fontSize = 30.sp, lineHeight = 37.sp, fontWeight = FontWeight.Bold, color = Color.White, maxLines = 2, overflow = TextOverflow.Ellipsis)
            Text(artist, fontSize = 18.sp, color = Color.White.copy(alpha = .75f), maxLines = 1, overflow = TextOverflow.Ellipsis)
            Spacer(Modifier.height(8.dp))
            // a soft visualizer: no microphone needed, it breathes with the music's position
            Canvas(Modifier.fillMaxWidth().height(70.dp)) {
                val w = size.width / bars.size
                bars.forEachIndexed { i, b ->
                    val h = if (playing) (.25f + .75f * (.5f + .5f * kotlin.math.sin(t * (1.5f + b * 2.5f) + i * .7f)) * (.4f + b * .6f)) else .12f
                    drawRoundRect(p.acc.copy(alpha = .35f + .5f * b), topLeft = Offset(i * w + w * .2f, size.height * (1 - h)),
                        size = androidx.compose.ui.geometry.Size(w * .6f, size.height * h), cornerRadius = androidx.compose.ui.geometry.CornerRadius(w * .3f))
                }
            }
            if (durationMs > 0) CometProgress(positionMs.toFloat() / durationMs)
            Text(if (playing) "Tap to pause · turn the phone upright for the full player" else "Paused · tap to play", fontSize = 12.sp, color = Color.White.copy(alpha = .6f))
        }
    }
}

// =====================================================================================================================
// 60: constellations - covers in one series joined by faint star lines (drawn behind a row or grid of covers).
// =====================================================================================================================

/** Collects the centre of each cover (in this box) and joins them in order with a thin line and star dots. */
class ConstellationState { val points = androidx.compose.runtime.mutableStateMapOf<Int, Offset>() }

fun Modifier.constellationPoint(state: ConstellationState, index: Int, box: () -> androidx.compose.ui.layout.LayoutCoordinates?): Modifier =
    this.then(Modifier.onGloballyPositioned { c ->
        val b = box() ?: return@onGloballyPositioned
        if (!b.isAttached || !c.isAttached) return@onGloballyPositioned
        val o = b.localPositionOf(c, Offset(c.size.width / 2f, c.size.height / 2f))
        if (state.points[index] != o) state.points[index] = o
    })

fun Modifier.constellationLines(state: ConstellationState): Modifier = this.then(Modifier.drawBehind {
    if (!LookPrefs.constellations) return@drawBehind
    val pts = state.points.toSortedMap().values.toList()
    val c = ThemeState.palette.acc2
    // the covers hide their own centres, so the stars sit in the gaps: one halfway along each line
    for (i in 1 until pts.size) {
        drawLine(c.copy(alpha = .3f), pts[i - 1], pts[i], 1.2f)
        val m = Offset((pts[i - 1].x + pts[i].x) / 2, (pts[i - 1].y + pts[i].y) / 2)
        drawCircle(c.copy(alpha = .2f), 8f, m); drawCircle(Color.White.copy(alpha = .8f), 2.2f, m)
    }
})
