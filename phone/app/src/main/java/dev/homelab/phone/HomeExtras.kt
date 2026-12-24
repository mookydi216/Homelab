package dev.homelab.phone

import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.size
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.foundation.gestures.detectVerticalDragGestures
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.graphics.Color
import androidx.compose.foundation.layout.Box
import androidx.compose.ui.Alignment
import androidx.compose.runtime.collectAsState
import android.content.Context
import android.os.BatteryManager
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import kotlinx.coroutines.launch
import org.json.JSONObject

/** Idea 7 (2026-12-07): the switches used most, one tap each, under the Home title. */
@Composable
fun QuickToggles(id: String, manager: Boolean, onTransfers: () -> Unit = {}) {
    val ctx = LocalContext.current
    val dlTick by OfflineMedia.changes.collectAsState()
    val upTick by UploadQueue.changes.collectAsState()
    val moving = remember(dlTick, upTick) { OfflineMedia.all(ctx).count { it.state == "downloading" || it.state == "queued" } + UploadQueue.queue(ctx).size }
    val scope = rememberCoroutineScope()
    var hold by remember(id) { mutableStateOf<Boolean?>(null) }
    var lights by remember(id) { mutableStateOf(false) }
    var quiet by remember(id) { mutableStateOf<Boolean?>(null) }
    LaunchedEffect(id) {
        if (manager) {
            hold = runCatching { (Repo.callAny(id, "GET", "/v1/manager/net/hold") as? JSONObject)?.optBoolean("on") }.getOrNull()
            quiet = runCatching { Repo.alertRules(id)?.optJSONObject("rules")?.optJSONObject("quiet")?.optBoolean("on") }.getOrNull()
        }
    }
    Row(Modifier.fillMaxWidth().sideScroll(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
        if (moving > 0) HlChip("⇅ $moving moving", true) { onTransfers() }   // was the floating ring tray
        if (manager && hold != null) HlChip(if (hold == true) "⏸ Downloads held" else "⇣ Downloads on", hold == true) {
            val next = hold != true; hold = next
            scope.launch { runCatching { Repo.callAny(id, "POST", "/v1/manager/net/hold", JSONObject().put("on", next)) }.onFailure { hold = !next } }
        }
        HlChip(if (lights) "💡 Lights on" else "💡 Lights off", lights) {
            val next = !lights; lights = next
            scope.launch { runCatching { Repo.callAny(id, "POST", "/v1/home/room/all/set", JSONObject().put("on", next)) }.onFailure { lights = !next } }
        }
        HlChip("◎ Focus", FocusMode.on) { FocusMode.toggle(ctx) }   // pick 37 (2026-12-07)
        HlChip(if (Hush.active(ctx)) "🤫 Hushed" else "🤫 Hush 1 h", Hush.active(ctx)) { if (Hush.active(ctx)) Hush.stop(ctx) else Hush.start(ctx) }   // pick 36
        HlChip(if (SkyPrefs.motion > 0f) "✦ Sky moving" else "✦ Sky still", SkyPrefs.motion > 0f) {
            SkyPrefs.setMotion(ctx, if (SkyPrefs.motion > 0f) 0f else 1f)
        }
        if (manager && quiet != null) HlChip(if (quiet == true) "🔕 Quiet hours" else "🔔 Alerts on", quiet == true) {
            val next = quiet != true; quiet = next
            scope.launch {
                runCatching {
                    val rules = Repo.alertRules(id)?.optJSONObject("rules") ?: return@runCatching
                    rules.optJSONObject("quiet")?.put("on", next)
                    Repo.alertRulesSave(id, rules)
                }.onFailure { quiet = !next }
            }
        }
    }
}

/** Idea 2 (2026-12-07): "Tonight" - one swipeable strip: next episode, next chapter, the briefing, the phone's battery. */
@Composable
fun TonightStack(id: String, nav: NavHostController) {
    val ctx = LocalContext.current
    var ep by remember(id) { mutableStateOf<JSONObject?>(null) }
    var brief by remember(id) { mutableStateOf("") }
    LaunchedEffect(id) {
        ep = runCatching { Repo.jfResume(id)?.optJSONArray("items").objects().firstOrNull() }.getOrNull()
        brief = runCatching { Repo.briefingLast(id)?.optString("text").orEmpty().lineSequence().firstOrNull { it.isNotBlank() }.orEmpty() }.getOrDefault("")
    }
    val manga = ContinueCache.get(id).firstOrNull { it.manga } ?: ContinueCache.get(id).firstOrNull()
    val battery = remember { ctx.getSystemService(BatteryManager::class.java)?.getIntProperty(BatteryManager.BATTERY_PROPERTY_CAPACITY) ?: -1 }
    val cards = buildList {
        ep?.let { e -> add(Triple("Next episode", listOfNotNull(e.optString("series_name").ifBlank { null }, e.optString("name")).joinToString(" · ")) {
            nav.navigate("jfdetail/${android.net.Uri.encode(id)}/${android.net.Uri.encode(e.optString("id"))}") }) }
        manga?.let { m -> add(Triple("Next to read", m.title + " · " + m.line) { nav.navigate(m.route) }) }
        if (brief.isNotBlank()) add(Triple("Today", brief) { nav.navigate("briefing/${android.net.Uri.encode(id)}") })
        if (battery in 0..100) add(Triple("This phone", "Battery $battery %" + if (battery < 25) " · charge before going out" else "") {})
    }
    if (cards.isEmpty()) return
    Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
        GroupLbl("Tonight")
        Row(Modifier.fillMaxWidth().sideScroll(), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            cards.forEach { (head, body, go) ->
                val p = ThemeState.palette
                Column(Modifier.width(220.dp).height(92.dp).clip(RoundedCornerShape(p.radius.dp)).background(p.surf.copy(alpha = OrbitColors.frostAlpha))
                    .clickable { go() }.padding(14.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    Text(head.uppercase(), fontSize = 10.sp, color = p.acc, fontWeight = FontWeight.SemiBold)
                    Text(body, fontSize = 14.sp, color = p.text, maxLines = 3, overflow = TextOverflow.Ellipsis)
                }
            }
        }
    }
}

/** Idea 20 (2026-12-07): a floating + on the main pages - type or paste anything and the assistant files it
 *  (POST /v1/capture: Notes, Diary, Ideas, Reminders, Saved pages, Watch later). Managers only. */
// 2026-12-07 (owner: "fix the overlapping icons and plus button"): no floating button any more - Home's header + opens it.
@Composable
fun DropDialog(onClose: () -> Unit) {
    val servers by Repo.servers.collectAsState()
    val links by Repo.links.collectAsState()
    val s = Focus.resolve(servers, links) ?: run { onClose(); return }
    val r = rememberRunner()
    var text by remember { mutableStateOf("") }
    var done by remember { mutableStateOf<String?>(null) }
    androidx.compose.material3.AlertDialog(onDismissRequest = onClose,
        title = { Text("Drop anything") },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                androidx.compose.material3.OutlinedTextField(text, { text = it }, label = { Text("A link, note, idea, to-do, your day…") }, modifier = Modifier.fillMaxWidth())
                done?.let { Lbl(it) }
                r.error?.let { ErrorFix(it) }
            }
        },
        confirmButton = {
            androidx.compose.material3.TextButton(enabled = text.isNotBlank() && !r.busy, onClick = {
                val t = text
                r.run {
                    val o = Repo.callAny(s.id, "POST", "/v1/capture", JSONObject().put("text", t).put("from", "bubble"), timeout = 60_000) as? JSONObject
                    val rows = o?.optJSONArray("results").objects().ifEmpty { listOfNotNull(o) }
                    done = "Filed in " + rows.joinToString(", ") { it.optString("label") }; text = ""
                }
            }) { Text(if (r.busy) "Filing…" else "File it") }
        },
        dismissButton = { androidx.compose.material3.TextButton(onClick = onClose) { Text("Close") } })
}

/**
 * 2026-12-08 (owner: "move the drop anything back to an orange button on the side, like before"): a small orange tab
 * on the right edge of the main pages, half off-screen so it covers nothing (the old floating + sat on top of the page).
 * Tap = Drop anything; drag it up or down to move it (the place is remembered). Managers only, like the dialog.
 */
@Composable
fun androidx.compose.foundation.layout.BoxScope.DropEdgeTab() {
    val ctx = androidx.compose.ui.platform.LocalContext.current
    val servers by Repo.servers.collectAsState()
    val links by Repo.links.collectAsState()
    val s = Focus.resolve(servers, links) ?: return
    var manager by remember(s.id) { mutableStateOf(ManagerCache.get(s.id)) }
    LaunchedEffect(s.id) { runCatching { manager = Repo.managerState(s.id)?.optBoolean("is_manager") == true } }
    if (!manager) return
    val sp = remember { ctx.getSharedPreferences("ui", android.content.Context.MODE_PRIVATE) }
    var frac by remember { mutableStateOf(sp.getFloat("drop_tab_y", .62f)) }
    var open by remember { mutableStateOf(false) }
    val p = ThemeState.palette
    androidx.compose.foundation.layout.BoxWithConstraints(Modifier.matchParentSize()) {
        val h = constraints.maxHeight.toFloat()
        val density = androidx.compose.ui.platform.LocalDensity.current
        Box(Modifier.align(Alignment.TopEnd)
            .offset { androidx.compose.ui.unit.IntOffset(0, (frac * h).toInt()) }
            .size(30.dp, 58.dp)
            .clip(RoundedCornerShape(topStart = 16.dp, bottomStart = 16.dp))
            .background(androidx.compose.ui.graphics.Brush.verticalGradient(listOf(Color(0xFFFF8A3D), Color(0xFFE5601F))))
            .pointerInput(Unit) {
                detectVerticalDragGestures(onDragEnd = { sp.edit().putFloat("drop_tab_y", frac).apply() }) { ch: androidx.compose.ui.input.pointer.PointerInputChange, dy: Float ->
                    ch.consume(); frac = (frac + dy / h).coerceIn(.12f, .82f)
                }
            }
            .clickable { Haptics.tap(); open = true }
            .semantics { contentDescription = "Drop anything" },
            contentAlignment = Alignment.Center) {
            LineIcon("M12 5v14M5 12h14", Color.White, 18.dp, 24f)
        }
    }
    if (open) DropDialog { open = false }
}
