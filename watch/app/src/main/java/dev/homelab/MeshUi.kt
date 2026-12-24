package dev.homelab

import android.Manifest
import android.annotation.SuppressLint
import android.content.Context
import android.content.pm.PackageManager
import android.hardware.Sensor
import android.hardware.SensorEvent
import android.hardware.SensorEventListener
import android.hardware.SensorManager
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.rotate
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import androidx.wear.compose.foundation.lazy.items
import androidx.wear.compose.foundation.lazy.rememberScalingLazyListState
import androidx.wear.compose.material.Chip
import androidx.wear.compose.material.ChipDefaults
import androidx.wear.compose.material.CompactChip
import androidx.wear.compose.material.ListHeader
import androidx.wear.compose.material.Text
import com.google.android.gms.location.LocationServices
import kotlinx.coroutines.launch
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.withTimeoutOrNull
import org.json.JSONObject
import kotlin.coroutines.resume
import kotlin.math.atan2
import kotlin.math.cos
import kotlin.math.roundToInt
import kotlin.math.sin

/**
 * Mesh (Meshtastic / T1000-E), 2026-11-13. Two sources behind the same screens:
 *  - the server's mesh hub (default): fed by the T1000 Companion phone app and the server's own USB radio;
 *    sending goes through `POST /v1/mesh/send` (the USB radio sends Meshtastic channels/DMs at once, the
 *    phone app the rest) - see agent/routes_mesh.py;
 *  - the T1000-E itself over Bluetooth ([MeshBle]), on demand or automatically when the server can't be
 *    reached; what it hears is uploaded to the hub later.
 * Conversation ids are the T1000 Companion app's: `m:ch:N` channel, `m:dm:NUM` direct, `p:...` personal
 * mesh, `events` card events.
 */

private fun go(nav: NavHostController, vararg parts: String) = nav.navigate(parts.joinToString("/") { android.net.Uri.encode(it) })

private fun ago(epochMs: Long): String {
    if (epochMs <= 0) return "never"
    val mins = (System.currentTimeMillis() - epochMs) / 60_000
    return when {
        mins < 1 -> "now"
        mins < 60 -> "${mins}m ago"
        mins < 24 * 60 -> "${mins / 60}h ago"
        else -> "${mins / (24 * 60)}d ago"
    }
}

// ---- node JSON helpers (the phone app, the USB radio and this watch use slightly different keys) ----
private fun JSONObject.key() = optString("k").ifBlank { optString("key") }
private fun JSONObject.num() = key().removePrefix("m:").toLongOrNull() ?: optLong("n")
private fun JSONObject.name() = optString("l").trim().ifBlank { optString("s").ifBlank { "!%08x".format(num()) } }
private fun JSONObject.battery(): Int? = (opt("b") ?: opt("bat")).let { (it as? Number)?.toInt() }
private fun JSONObject.snr(): Double? = (opt("sn") ?: opt("snr")).let { (it as? Number)?.toDouble() }
private fun JSONObject.heard() = optLong("lh")
private fun JSONObject.lat(): Double? = if (has("la") && has("lo")) optDouble("la") else null
private fun JSONObject.lon(): Double? = if (has("la") && has("lo")) optDouble("lo") else null
private fun JSONObject.isT1000() = optString("hw").replace('_', ' ').contains("T1000", true)
private fun battLabel(b: Int?) = when {
    b == null -> ""
    b > 100 -> "🔌"
    else -> "🔋$b%"
}

private fun distLabel(m: Double) = if (m < 1000) "${m.roundToInt()} m" else if (m < 10_000) "%.1f km".format(m / 1000) else "${(m / 1000).roundToInt()} km"

private fun bearing(lat1: Double, lon1: Double, lat2: Double, lon2: Double): Double {
    val p1 = Math.toRadians(lat1); val p2 = Math.toRadians(lat2); val dl = Math.toRadians(lon2 - lon1)
    val y = sin(dl) * cos(p2)
    val x = cos(p1) * sin(p2) - sin(p1) * cos(p2) * cos(dl)
    return (Math.toDegrees(atan2(y, x)) + 360) % 360
}

private fun compassPoint(deg: Double) = listOf("N", "NE", "E", "SE", "S", "SW", "W", "NW")[((deg + 22.5) / 45).toInt() % 8]

/** Where the watch is: its own last fix, else the phone's last position from the hub. */
data class Here(val lat: Double, val lon: Double, val label: String)

@SuppressLint("MissingPermission")
private suspend fun watchFix(ctx: Context): Here? {
    if (ctx.checkSelfPermission(Manifest.permission.ACCESS_FINE_LOCATION) != PackageManager.PERMISSION_GRANTED &&
        ctx.checkSelfPermission(Manifest.permission.ACCESS_COARSE_LOCATION) != PackageManager.PERMISSION_GRANTED) return null
    return withTimeoutOrNull(5_000) {
        suspendCancellableCoroutine { cont ->
            LocationServices.getFusedLocationProviderClient(ctx).lastLocation
                .addOnSuccessListener { l -> cont.resume(l?.takeIf { System.currentTimeMillis() - it.time < 30 * 60_000 }?.let { Here(it.latitude, it.longitude, "from the watch") }) }
                .addOnFailureListener { cont.resume(null) }
        }
    }
}

/** One data layer for both sources; the screens don't care which one answered. */
object MeshData {
    val viaBle get() = MeshBle.connected
    @Volatile var nodesCache: List<JSONObject> = emptyList()
    @Volatile var here: Here? = null
    @Volatile var phonePos: Here? = null

    suspend fun locate(ctx: Context): Here? {
        here = watchFix(ctx) ?: here ?: phonePos
        return here
    }

    suspend fun summary(id: String): JSONObject? {
        if (viaBle) {
            val nodes = MeshBle.nodes.value.values.toList()
            val cut = System.currentTimeMillis() - 2 * 3600_000
            val last = MeshBle.messages.value.lastOrNull()
            return JSONObject().put("node_count", nodes.size).put("heard_2h", nodes.count { it.heard() >= cut })
                .put("last_message", last?.let { m ->
                    JSONObject().put("conv", m.optString("c")).put("title", MeshBle.convTitle(m.optString("c"))).put("t", m.optString("t"))
                        .put("ts", m.optLong("ts")).put("mine", m.optBoolean("m"))
                        .put("from", MeshBle.nodes.value["m:${m.optLong("f")}"]?.name() ?: "")
                })
                .put("mine", org.json.JSONArray(listOfNotNull(MeshBle.nodes.value["m:${MeshBle.myNum}"])))
        }
        val s = runCatching { Repo.meshSummary(id) }.getOrNull() ?: return null
        s.optJSONObject("phone_position")?.let { p ->
            if (System.currentTimeMillis() - p.optLong("t") < 30 * 60_000) phonePos = Here(p.optDouble("lat"), p.optDouble("lon"), "from the phone")
        }
        runCatching { MeshBle.flush(id) }
        return s
    }

    suspend fun convs(id: String): List<JSONObject>? {
        if (viaBle) {
            return MeshBle.messages.value.groupBy { it.optString("c") }.map { (c, ms) ->
                val l = ms.last()
                JSONObject().put("conv", c).put("title", MeshBle.convTitle(c)).put("count", ms.size).put("last_ts", l.optLong("ts"))
                    .put("last_text", l.optString("t")).put("last_mine", l.optBoolean("m"))
            }.sortedByDescending { it.optLong("last_ts") }
        }
        return runCatching { Repo.meshConvs(id) }.getOrNull()
    }

    suspend fun messages(id: String, conv: String): List<JSONObject>? =
        if (viaBle) MeshBle.messages.value.filter { it.optString("c") == conv }.takeLast(40)
        else runCatching { Repo.meshMessages(id, conv, 40) }.getOrNull()

    suspend fun nodes(id: String): List<JSONObject>? {
        val list = if (viaBle) MeshBle.nodes.value.values.toList() else runCatching { Repo.meshNodes(id) }.getOrNull() ?: return null
        return list.sortedByDescending { it.heard() }.also { nodesCache = it }
    }

    fun nodeName(num: Long): String? = (if (viaBle) MeshBle.nodes.value["m:$num"] else nodesCache.firstOrNull { it.num() == num })?.name()

    /** Sends and says how in a few words. */
    suspend fun send(id: String, conv: String, text: String): String {
        if (text.toByteArray().size > 200) return "Too long (200 bytes max)"
        if (viaBle) return if (MeshBle.send(conv, text)) "Sent via Bluetooth" else "Not sent: the card can't take it"
        return runCatching { Repo.meshSend(id, conv, text) }.fold(
            { r -> if (r?.optString("via") == "radio") "Sent by the home radio" else "Queued: the phone's app sends it" },
            { e -> if (MeshBle.savedAddress != null) "Server unreachable: connect to the T1000-E" else (e.message ?: "Failed") },
        )
    }
}

@Composable
private fun SourceLine(serverOk: Boolean?) {
    val st by MeshBle.state.collectAsState()
    val text = when {
        st == MeshBle.St.CONNECTED -> "Via Bluetooth · ${MeshBle.savedName}"
        st == MeshBle.St.CONNECTING || st == MeshBle.St.LOADING -> "Connecting to ${MeshBle.savedName}…"
        serverOk == true -> "Via Homelab"
        serverOk == false -> "Server unreachable"
        else -> "…"
    }
    Text(text, fontSize = 11.sp, color = if (serverOk == false && st != MeshBle.St.CONNECTED) Amber else Dim, textAlign = TextAlign.Center,
        modifier = Modifier.fillMaxWidth())
}

// ------------------------------------------------------------------------------------------- home

@Composable
fun MeshScreen(id: String, nav: NavHostController) {
    val ctx = LocalContext.current
    val ble by MeshBle.state.collectAsState()
    var s by remember { mutableStateOf<JSONObject?>(null) }
    var serverOk by remember { mutableStateOf<Boolean?>(null) }
    var autoTried by remember { mutableStateOf(false) }
    val askBt = rememberLauncherForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) { r ->
        if (r.values.all { it }) MeshBle.connect(ctx)
    }

    LaunchedEffect(id) {
        MeshBle.touch()
        while (true) {
            val r = MeshData.summary(id)
            if (!MeshData.viaBle) serverOk = r != null
            if (r != null) s = r
            // Server out of reach and a card is saved: reach the card directly, once per visit.
            val now = MeshBle.state.value
            if (serverOk == false && !autoTried && MeshBle.savedAddress != null &&
                (now == MeshBle.St.IDLE || now == MeshBle.St.FAILED)) {
                autoTried = true
                if (MeshBle.hasPermissions(ctx)) MeshBle.connect(ctx) else askBt.launch(MeshBle.permissions())
            }
            Repo.pause(if (MeshData.viaBle) 3_000 else 6_000)
        }
    }

    Screen {
        item { ListHeader { Text("Mesh") } }
        item { SourceLine(serverOk) }
        val sum = s
        if (sum == null) {
            item { Text(if (serverOk == false) "No data yet" else "Loading…", fontSize = 12.sp, color = Dim) }
        } else {
            item {
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceEvenly) {
                    Stat("${sum.optInt("heard_2h")}", "heard 2 h")
                    Stat("${sum.optInt("node_count")}", "nodes")
                }
            }
            val sos = sum.optInt("sos_count")
            if (sos > 0) item { Notice("🆘 $sos SOS logged", BadTint) { go(nav, "meshconv", id, "events") } }
            sum.optJSONObject("last_message")?.let { m ->
                item {
                    Chip(
                        onClick = { MeshBle.touch(); go(nav, "meshconv", id, m.optString("conv")) },
                        label = { Text(m.optString("title"), maxLines = 1) },
                        secondaryLabel = {
                            Text((if (m.optBoolean("mine")) "You: " else m.optString("from").let { if (it.isBlank()) "" else "$it: " }) +
                                m.optString("t") + " · " + ago(m.optLong("ts")), maxLines = 2, overflow = TextOverflow.Ellipsis)
                        },
                        colors = ChipDefaults.chipColors(backgroundColor = InfoTint),
                        modifier = Modifier.fillMaxWidth(),
                    )
                }
            }
            val events = sum.optJSONArray("events").objects().take(2)
            items(events) { e ->
                Notice((if (e.optBoolean("urgent")) "🆘 " else "📟 ") + e.optString("t") + " · " + ago(e.optLong("ts")),
                    if (e.optBoolean("urgent")) BadTint else FieldSurface) { go(nav, "meshconv", id, "events") }
            }
        }
        item { NavChip("💬 Messages", "Conversations · reply") { MeshBle.touch(); go(nav, "meshconvs", id) } }
        item { NavChip("📡 Nodes", "Last heard · battery · distance") { MeshBle.touch(); go(nav, "meshnodes", id) } }
        item {
            val card = s?.optJSONArray("mine").objects().firstOrNull { it.isT1000() }
            NavChip("🛰️ My T1000-E", card?.let { "${it.name()} ${battLabel(it.battery())} · ${ago(it.heard())}" } ?: "Battery · last position") {
                MeshBle.touch(); go(nav, "meshcard", id)
            }
        }
        item {
            NavChip(
                if (ble == MeshBle.St.CONNECTED) "🔵 T1000-E connected" else "🔵 Connect to T1000-E",
                MeshBle.detail.collectAsState().value.ifBlank { "Bluetooth, when the phone and server are out of reach" },
                secondary = true,
            ) { go(nav, "meshble", id) }
        }
    }
}

@Composable
private fun Stat(value: String, label: String) {
    Column(horizontalAlignment = Alignment.CenterHorizontally) {
        Text(value, fontSize = 26.sp, fontWeight = FontWeight.Bold, color = Accent)
        Text(label, fontSize = 10.sp, color = Dim)
    }
}

// ------------------------------------------------------------------------------------------- messages

@Composable
fun MeshConvsScreen(id: String, nav: NavHostController) {
    var convs by remember { mutableStateOf<List<JSONObject>?>(null) }
    LaunchedEffect(id) {
        MeshBle.touch()
        while (true) {
            MeshData.convs(id)?.let { convs = it }
            Repo.pause(5_000)
        }
    }
    Screen {
        item { ListHeader { Text("Messages") } }
        item { SourceLine(null) }
        val list = convs
        if (list == null) item { Text("Loading…", fontSize = 12.sp, color = Dim) }
        else if (list.isEmpty()) item { Text("No messages yet", fontSize = 12.sp, color = Dim) }
        else items(list, key = { it.optString("conv") }) { c ->
            Chip(
                onClick = { MeshBle.touch(); go(nav, "meshconv", id, c.optString("conv")) },
                label = { Text(c.optString("title"), maxLines = 1, overflow = TextOverflow.Ellipsis) },
                secondaryLabel = {
                    Text((if (c.optBoolean("last_mine")) "You: " else "") + c.optString("last_text") + " · " + ago(c.optLong("last_ts")),
                        maxLines = 2, overflow = TextOverflow.Ellipsis)
                },
                icon = { Text(if (c.optString("conv").contains(":dm:")) "👤" else if (c.optString("conv") == "events") "📟" else "#") },
                colors = ChipDefaults.secondaryChipColors(),
                modifier = Modifier.fillMaxWidth(),
            )
        }
        item {
            Chip(
                onClick = { MeshBle.touch(); go(nav, "meshconv", id, "m:ch:0") },
                label = { Text("✏️ New on primary channel") },
                colors = ChipDefaults.secondaryChipColors(),
                modifier = Modifier.fillMaxWidth(),
            )
        }
    }
}

private val QuickReplies = listOf("OK", "On my way", "Call me", "👍")

@Composable
fun MeshConvScreen(id: String, conv: String) {
    val scope = rememberCoroutineScope()
    val state = rememberScalingLazyListState()
    var msgs by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var status by remember { mutableStateOf("") }
    var sending by remember { mutableStateOf(false) }
    val canSend = conv != "events"
    val title = remember(conv) { if (conv.startsWith("m:dm:")) MeshData.nodeName(conv.removePrefix("m:dm:").toLongOrNull() ?: 0) ?: MeshBle.convTitle(conv) else MeshBle.convTitle(conv) }
    suspend fun reload() { MeshData.messages(id, conv)?.let { msgs = it } }
    LaunchedEffect(id, conv) {
        MeshBle.touch()
        while (true) {
            reload()
            Repo.pause(if (MeshData.viaBle) 2_000 else 5_000)
        }
    }
    LaunchedEffect(msgs.size) { if (msgs.isNotEmpty()) state.scrollToItem(msgs.size + 1) }  // newest at the bottom
    fun send(text: String) {
        if (sending) return
        sending = true
        status = "Sending…"
        scope.launch {
            status = MeshData.send(id, conv, text)
            sending = false
            reload()
        }
    }
    val type = rememberTextInput("Message") { send(it) }

    Screen(state) {
        item { ListHeader { Text(title, maxLines = 1, overflow = TextOverflow.Ellipsis) } }
        if (msgs.isEmpty()) item { Text("No messages yet", fontSize = 12.sp, color = Dim) }
        items(msgs, key = { it.optString("p") + "|" + it.optLong("ts") + "|" + it.optString("f") }) { m -> Bubble(m, conv) }
        if (canSend) {
            item {
                Chip(
                    onClick = { MeshBle.touch(); type() },
                    label = { Text(if (sending) "Sending…" else "🎤 Reply") },
                    secondaryLabel = { Text("Voice or keyboard", fontSize = 10.sp) },
                    colors = ChipDefaults.primaryChipColors(backgroundColor = Teal, contentColor = OnTeal),
                    modifier = Modifier.fillMaxWidth(),
                )
            }
            QuickReplies.chunked(2).forEach { pair ->
                item {
                    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                        pair.forEach { q ->
                            CompactChip(onClick = { MeshBle.touch(); send(q) }, label = { Text(q, maxLines = 1) },
                                colors = ChipDefaults.secondaryChipColors(), modifier = Modifier.weight(1f))
                        }
                    }
                }
            }
            if (conv.startsWith("p:") && MeshData.viaBle) item { Text("Personal mesh needs the phone app", fontSize = 10.sp, color = Amber) }
        }
        if (status.isNotBlank()) item { Text(status, fontSize = 11.sp, color = Dim, textAlign = TextAlign.Center) }
    }
}

@Composable
private fun Bubble(m: JSONObject, conv: String) {
    val mine = m.optBoolean("m") && m.opt("m") is Boolean
    val who = if (mine) "You" else MeshData.nodeName(m.optLong("f")) ?: if (conv == "events") "Card" else "!%08x".format(m.optLong("f"))
    val st = m.optString("s")
    Column(
        Modifier.fillMaxWidth().padding(horizontal = if (mine) 0.dp else 0.dp)
            .background(if (mine) InfoTint else if (m.optBoolean("u")) BadTint else FieldSurface, RoundedCornerShape(12.dp))
            .padding(horizontal = 9.dp, vertical = 5.dp),
        horizontalAlignment = if (mine) Alignment.End else Alignment.Start,
    ) {
        if (!conv.contains(":dm:") || !mine) Text(who, fontSize = 9.sp, color = Dim, maxLines = 1)
        Text(m.optString("t").filter { it >= ' ' || it == '\n' }, fontSize = 13.sp)
        Text(ago(m.optLong("ts")) + if (mine && st.isNotBlank()) " · " + st.lowercase() else "", fontSize = 9.sp, color = Dim)
    }
}

// ------------------------------------------------------------------------------------------- nodes

@Composable
fun MeshNodesScreen(id: String, nav: NavHostController) {
    val ctx = LocalContext.current
    var nodes by remember { mutableStateOf<List<JSONObject>?>(null) }
    var here by remember { mutableStateOf(MeshData.here) }
    LaunchedEffect(id) {
        MeshBle.touch()
        here = MeshData.locate(ctx)
        while (true) {
            MeshData.nodes(id)?.let { nodes = it }
            Repo.pause(10_000)
        }
    }
    Screen {
        item { ListHeader { Text("Nodes") } }
        item { Text(here?.let { "Distances ${it.label}" } ?: "No location: distances off", fontSize = 10.sp, color = Dim) }
        val list = nodes
        if (list == null) item { Text("Loading…", fontSize = 12.sp, color = Dim) }
        else items(list.take(60), key = { it.key() }) { n ->
            val h = here
            val dist = if (h != null && n.lat() != null) distLabel(LocatorService.meters(h.lat, h.lon, n.lat()!!, n.lon()!!)) else ""
            val parts = listOfNotNull(ago(n.heard()), battLabel(n.battery()).ifBlank { null },
                n.snr()?.let { "SNR %.0f".format(it) }, dist.ifBlank { null })
            Chip(
                onClick = { MeshBle.touch(); go(nav, "meshnode", id, n.key()) },
                label = { Text(n.name(), maxLines = 1, overflow = TextOverflow.Ellipsis) },
                secondaryLabel = { Text(parts.joinToString(" · "), maxLines = 2, fontSize = 11.sp) },
                icon = { Dot(if (System.currentTimeMillis() - n.heard() < 2 * 3600_000) Accent else Dim) },
                colors = ChipDefaults.secondaryChipColors(),
                modifier = Modifier.fillMaxWidth(),
            )
        }
    }
}

@Composable
fun MeshNodeScreen(id: String, key: String, nav: NavHostController) {
    val ctx = LocalContext.current
    var n by remember { mutableStateOf(MeshData.nodesCache.firstOrNull { it.key() == key } ?: MeshBle.nodes.value[key]) }
    var here by remember { mutableStateOf(MeshData.here) }
    LaunchedEffect(id, key) {
        MeshBle.touch()
        here = MeshData.locate(ctx)
        if (n == null) MeshData.nodes(id)?.firstOrNull { it.key() == key }?.let { n = it }
    }
    Screen {
        val node = n
        if (node == null) {
            item { Text("Node not found", color = Dim) }
            return@Screen
        }
        item { ListHeader { Text(node.name(), maxLines = 2, textAlign = TextAlign.Center) } }
        item { Text("!%08x".format(node.num()) + node.optString("hw").let { if (it.isBlank()) "" else " · " + it.replace('_', ' ') }, fontSize = 10.sp, color = Dim) }
        NodeFacts(node, here)
        if (node.num() != MeshBle.myNum || !MeshData.viaBle) {
            item {
                Chip(
                    onClick = { MeshBle.touch(); go(nav, "meshconv", id, "m:dm:${node.num()}") },
                    label = { Text("💬 Message") },
                    colors = ChipDefaults.primaryChipColors(backgroundColor = Teal, contentColor = OnTeal),
                    modifier = Modifier.fillMaxWidth(),
                )
            }
        }
    }
}

/** Battery, signal, last heard and where it is (distance + a compass arrow towards it). */
private fun androidx.wear.compose.foundation.lazy.ScalingLazyListScope.NodeFacts(node: JSONObject, here: Here?) {
    val rows = listOfNotNull(
        "Heard" to ago(node.heard()),
        node.battery()?.let { "Battery" to (if (it > 100) "on USB power" else "$it%") + node.optDouble("v").takeIf { v -> !v.isNaN() && v > 0 }?.let { v -> " · %.2f V".format(v) }.orEmpty() },
        node.snr()?.let { "SNR" to "%.1f dB".format(it) },
        node.optInt("h", -1).takeIf { it >= 0 }?.let { "Hops" to "$it" },
        node.optString("role").takeIf { it.isNotBlank() }?.let { "Role" to it.lowercase().replace('_', ' ') },
    )
    items(rows) { (k, v) ->
        Row(Modifier.fillMaxWidth().padding(horizontal = 8.dp)) {
            Text(k, fontSize = 12.sp, color = Dim, modifier = Modifier.weight(1f))
            Text(v, fontSize = 12.sp)
        }
    }
    val lat = node.lat()
    val lon = node.lon()
    if (lat == null || lon == null) {
        item { Text("No position", fontSize = 12.sp, color = Dim) }
        return
    }
    item { Text("Position ${ago(node.optLong("pt"))}", fontSize = 11.sp, color = Dim) }
    item { Text("%.5f, %.5f".format(lat, lon), fontSize = 12.sp) }
    if (here == null) {
        item { Text("Your location is unknown", fontSize = 10.sp, color = Dim) }
    } else {
        val d = LocatorService.meters(here.lat, here.lon, lat, lon)
        val b = bearing(here.lat, here.lon, lat, lon)
        item { Compass(b) }
        item {
            Text("${distLabel(d)} ${compassPoint(b)} (${b.roundToInt()}°)", fontSize = 15.sp, fontWeight = FontWeight.Bold, textAlign = TextAlign.Center)
        }
        item { Text("Distance ${here.label}", fontSize = 9.sp, color = Dim) }
    }
}

/** An arrow towards [bearingDeg]; turns with the watch when it has a compass (rotation-vector sensor). */
@Composable
private fun Compass(bearingDeg: Double) {
    val ctx = LocalContext.current
    var heading by remember { mutableFloatStateOf(Float.NaN) }
    DisposableEffect(Unit) {
        val sm = ctx.getSystemService(SensorManager::class.java)
        val sensor = sm?.getDefaultSensor(Sensor.TYPE_ROTATION_VECTOR)
        val rot = FloatArray(9); val ori = FloatArray(3)
        val l = object : SensorEventListener {
            override fun onSensorChanged(e: SensorEvent) {
                SensorManager.getRotationMatrixFromVector(rot, e.values)
                SensorManager.getOrientation(rot, ori)
                heading = ((Math.toDegrees(ori[0].toDouble()) + 360) % 360).toFloat()
            }
            override fun onAccuracyChanged(s: Sensor?, a: Int) {}
        }
        if (sensor != null) sm.registerListener(l, sensor, SensorManager.SENSOR_DELAY_UI)
        onDispose { sm?.unregisterListener(l) }
    }
    val angle = (bearingDeg - if (heading.isNaN()) 0f else heading).toFloat()
    val arrow = Accent
    Column(Modifier.fillMaxWidth(), horizontalAlignment = Alignment.CenterHorizontally) {
        Canvas(Modifier.size(54.dp).rotate(angle)) {
            val w = size.width; val h = size.height
            drawPath(Path().apply {
                moveTo(w / 2, 0f); lineTo(w * 0.82f, h); lineTo(w / 2, h * 0.74f); lineTo(w * 0.18f, h); close()
            }, arrow)
            drawCircle(arrow.copy(alpha = 0.25f), radius = w / 2, center = Offset(w / 2, h / 2), style = androidx.compose.ui.graphics.drawscope.Stroke(2f))
        }
        Text(if (heading.isNaN()) "arrow: north is up" else "arrow points the way", fontSize = 9.sp, color = Dim)
    }
}

// ------------------------------------------------------------------------------------------- my card

@Composable
fun MeshCardScreen(id: String, nav: NavHostController) {
    val ctx = LocalContext.current
    var mine by remember { mutableStateOf<List<JSONObject>?>(null) }
    var here by remember { mutableStateOf(MeshData.here) }
    LaunchedEffect(id) {
        MeshBle.touch()
        here = MeshData.locate(ctx)
        while (true) {
            MeshData.summary(id)?.let { s -> mine = s.optJSONArray("mine").objects().sortedByDescending { if (it.isT1000()) 1 else 0 } }
            Repo.pause(10_000)
        }
    }
    Screen {
        item { ListHeader { Text("My T1000-E") } }
        val list = mine
        if (list == null) item { Text("Loading…", fontSize = 12.sp, color = Dim) }
        else if (list.none { it.isT1000() }) item {
            Text("No T1000-E of yours known yet. Add its id to [mesh] my_nodes on the server, or pair it with the phone app.",
                fontSize = 11.sp, color = Dim, textAlign = TextAlign.Center)
        }
        list?.filter { it.isT1000() }?.forEach { card ->
            item {
                Column(
                    Modifier.fillMaxWidth().background(InfoTint, RoundedCornerShape(14.dp)).padding(8.dp),
                    horizontalAlignment = Alignment.CenterHorizontally,
                ) {
                    Text(card.name(), fontSize = 14.sp, fontWeight = FontWeight.Bold, maxLines = 1)
                    val b = card.battery()
                    Text(if (b == null) "Battery unknown" else if (b > 100) "🔌 charging" else "🔋 $b%", fontSize = 18.sp,
                        color = if (b != null && b <= 20) Red else OnField)
                    Text("Heard ${ago(card.heard())}", fontSize = 10.sp, color = Dim)
                }
            }
            NodeFacts(card, here)
            item {
                CompactChip(onClick = { MeshBle.touch(); go(nav, "meshnode", id, card.key()) }, label = { Text("Details") },
                    colors = ChipDefaults.secondaryChipColors())
            }
        }
        list?.filterNot { it.isT1000() }?.let { others ->
            if (others.isNotEmpty()) item { Text("Also yours: " + others.joinToString { it.name() }, fontSize = 10.sp, color = Dim, textAlign = TextAlign.Center) }
        }
    }
}

// ------------------------------------------------------------------------------------------- Bluetooth

@Composable
fun MeshBleScreen(id: String) {
    val ctx = LocalContext.current
    val st by MeshBle.state.collectAsState()
    val detail by MeshBle.detail.collectAsState()
    val found by MeshBle.found.collectAsState()
    val nodes by MeshBle.nodes.collectAsState()
    val scope = rememberCoroutineScope()
    var granted by remember { mutableStateOf(MeshBle.hasPermissions(ctx)) }
    val ask = rememberLauncherForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) { granted = MeshBle.hasPermissions(ctx) }
    LaunchedEffect(Unit) { MeshBle.touch() }
    Screen {
        item { ListHeader { Text("T1000-E Bluetooth") } }
        item { Text(MeshBle.savedAddress?.let { MeshBle.savedName } ?: "No card picked yet", fontSize = 13.sp, fontWeight = FontWeight.Bold) }
        if (detail.isNotBlank()) item {
            Text(detail, fontSize = 11.sp, color = if (st == MeshBle.St.FAILED) Amber else Dim, textAlign = TextAlign.Center)
        }
        if (!granted) {
            item {
                Chip(onClick = { ask.launch(MeshBle.permissions()) }, label = { Text("Allow Bluetooth") },
                    secondaryLabel = { Text("Needed to reach the card", fontSize = 10.sp) },
                    colors = ChipDefaults.primaryChipColors(backgroundColor = Teal, contentColor = OnTeal), modifier = Modifier.fillMaxWidth())
            }
            return@Screen
        }
        when (st) {
            MeshBle.St.CONNECTED -> {
                val me = nodes["m:${MeshBle.myNum}"]
                item { Text("${battLabel(me?.battery()).ifBlank { "Battery ?" }} · ${nodes.size} nodes", fontSize = 13.sp, color = Accent) }
                item { Text("Drops after 2 min without use", fontSize = 10.sp, color = Dim) }
                item { ConfirmChip("Disconnect", danger = false, confirm = false) { MeshBle.disconnect() } }
            }
            MeshBle.St.CONNECTING, MeshBle.St.LOADING -> item { ConfirmChip("Cancel", danger = false, confirm = false) { MeshBle.disconnect("Cancelled") } }
            else -> {
                if (MeshBle.savedAddress != null) item {
                    Chip(onClick = { MeshBle.connect(ctx) }, label = { Text("🔵 Connect") },
                        colors = ChipDefaults.primaryChipColors(backgroundColor = Teal, contentColor = OnTeal), modifier = Modifier.fillMaxWidth())
                }
                item {
                    Chip(onClick = { if (st == MeshBle.St.SCANNING) MeshBle.stopScan(ctx) else MeshBle.scan(ctx) },
                        label = { Text(if (st == MeshBle.St.SCANNING) "Scanning…" else "🔍 Find a T1000-E") },
                        secondaryLabel = { Text("First time: PIN 123456", fontSize = 10.sp) },
                        colors = ChipDefaults.secondaryChipColors(), modifier = Modifier.fillMaxWidth())
                }
                items(found, key = { it.first }) { (addr, name) ->
                    Chip(onClick = { MeshBle.connect(ctx, addr, name) }, label = { Text(name, maxLines = 1) },
                        secondaryLabel = { Text(addr, fontSize = 9.sp) }, colors = ChipDefaults.chipColors(backgroundColor = InfoTint),
                        modifier = Modifier.fillMaxWidth())
                }
            }
        }
        val pending = MeshBle.pendingUploads
        if (pending > 0) item {
            CompactChip(onClick = { scope.launch { MeshBle.flush(id) } }, label = { Text("Upload $pending to Homelab", fontSize = 11.sp) },
                colors = ChipDefaults.secondaryChipColors())
        }
        if (MeshBle.savedAddress != null && st != MeshBle.St.CONNECTED) item { ConfirmChip("Forget this card") { MeshBle.forget() } }
    }
}
