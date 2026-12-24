@file:OptIn(ExperimentalMaterial3Api::class)

package dev.homelab.phone

import android.Manifest
import android.bluetooth.BluetoothManager
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.provider.Settings
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.OutlinedTextField
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.Box
import androidx.compose.ui.draw.clip
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.clickable
import androidx.compose.foundation.background
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.core.content.ContextCompat
import androidx.navigation.NavHostController
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import org.json.JSONObject

private val P get() = ThemeState.palette

/**
 * TV & console (owner request, 2026-11-20): one page for what is on the living-room screen.
 * Game -> wake the Gaming PC, Sunshine and Moonlight on the TV. Computer screen -> the existing screen server.
 * Movie / console music -> Jellyfin sends the item to the chosen TV or console device. The phone is the remote.
 * Bluetooth or cable is how the console is physically connected; this page pairs/picks it and then plays through it.
 */
@Composable
fun TvScreen(id: String, nav: NavHostController) {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    var state by keptState<JSONObject?>("TvUi.TvScreen.state:$id", null)
    var devices by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var msg by remember { mutableStateOf<String?>(null) }
    var busy by remember { mutableStateOf(false) }
    var mediaTab by remember { mutableStateOf("movie") }     // movie | shows | music
    var query by remember { mutableStateOf("") }
    var items by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var launch by remember { mutableStateOf<JSONObject?>(null) }
    var btDevices by remember { mutableStateOf<List<String>>(emptyList()) }
    var link by remember { mutableStateOf<JSONObject?>(null) }
    val settings = state?.optJSONObject("settings")
    val showing = state?.optJSONObject("showing")

    fun reload() {
        scope.launch {
            runCatching { state = Repo.tvState(id) }.onFailure { msg = it.message ?: "Could not reach the server" }
            runCatching { devices = Repo.tvDevices(id)?.optJSONArray("devices").objects() }
            runCatching { link = Repo.tvLink(id) ?: state?.optJSONObject("link") }
        }
    }

    fun act(block: suspend () -> Unit) {
        busy = true
        scope.launch {
            runCatching { block() }.onFailure { msg = it.message ?: "That didn't work" }
            busy = false
            reload()
        }
    }

    fun cec(command: String, text: String = "") {
        act {
            val reply = Repo.tvCec(id, command, text)
            msg = when {
                reply?.optBoolean("ok") == false -> reply.optString("hint").ifBlank { "CEC command failed" }
                command == "standby" -> "The TV is going into standby."
                command == "active_source" -> "The TV should now show the server's HDMI input."
                else -> "CEC: ${reply?.optString("command") ?: command} sent."
            }
        }
    }

    fun show(source: String, item: String = "", title: String = "") {
        act {
            val body = JSONObject().put("source", source)
            if (item.isNotBlank()) body.put("item", item)
            if (title.isNotBlank()) body.put("title", title)
            val reply = Repo.tvShow(id, body)
            launch = reply?.optJSONObject("launch")
            msg = when (source) {
                "game" -> "Gaming PC is waking. Open Moonlight on the TV when it's ready."
                "desktop" -> "The computer's screen is ready. View it here or open the link on the TV."
                "music" -> "Music is playing on the console — use the remote below."
                else -> "Playing on the TV — use the remote below."
            }
        }
    }

    LaunchedEffect(id) { reload() }
    LaunchedEffect(id, mediaTab, query) {
        val term = query.trim()
        if (term.length < 2) { items = emptyList(); return@LaunchedEffect }
        delay(450)
        attempt {   // typing on cancels this search; that is not an error to show
            val type = if (mediaTab == "movie") "Movie" else if (mediaTab == "shows") "Series" else "Audio"
            items = Repo.jfItems(id, "", term, type, 0, "SortName")
                ?.optJSONArray("items").objects().take(30)
        }.onFailure { msg = it.message ?: "Could not search Jellyfin" }
    }

    val btPermission = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
        if (!granted) msg = "Bluetooth permission is needed to see paired devices. You can still use a cable."
    }
    fun listPaired() {
        // the permission only exists since Android 12; an older one always answers "denied"
        if (Build.VERSION.SDK_INT >= 31 && ContextCompat.checkSelfPermission(ctx, Manifest.permission.BLUETOOTH_CONNECT) != PackageManager.PERMISSION_GRANTED) {
            btPermission.launch(Manifest.permission.BLUETOOTH_CONNECT); return
        }
        val adapter = ContextCompat.getSystemService(ctx, BluetoothManager::class.java)?.adapter
        btDevices = runCatching { adapter?.bondedDevices?.map { it.name ?: it.address }.orEmpty() }
            .getOrElse { msg = "Couldn't read paired Bluetooth devices"; emptyList() }
    }

    val sources = state?.optJSONObject("sources")

    Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(horizontal = 16.dp)) {
        HlBackHeader("TV & console", { nav.popBackStack() }, kicker = "LIVING ROOM")
        Spacer(Modifier.height(4.dp))
        msg?.let { Text(it, fontSize = 12.sp, color = P.text) }
        TvBoxCard(id) { reload() }

        // ---- physical connection: this server is wired straight to the TV (HDMI and DisplayPort)
        GroupLbl("Connection · HDMI / DisplayPort")
        Panel {
            val output = link?.optString("output").orEmpty()
            PanelHead("Output", output.uppercase().ifBlank { "…" }, if (output.startsWith("hdmi")) P.acc else P.warn)
            ChipRow {
                link?.optJSONArray("ports").objects().forEach { p ->
                    HlChip(p.optString("label"), p.optString("id") == output) {
                        act {
                            val reply = Repo.tvLinkSelect(id, p.optString("id"))
                            val hints = reply?.optJSONArray("hints").objects().joinToString(" ") { it.optString("value") }
                            msg = "Output → ${p.optString("label")}${if (hints.isBlank()) "" else " · $hints"}"
                        }
                    }
                }
            }
            val detected = link?.optJSONObject("detected")
            val names = detected?.optJSONArray("displays").objects().joinToString(", ") { it.optString("name") }
            Lbl(if (names.isBlank()) "Displays seen by the server: ${detected?.optInt("count") ?: 0} (${detected?.optString("backend") ?: "unknown"})"
                else "Displays on the server: $names", mono = true)
            val cec = link?.optJSONObject("cec")
            Lbl("HDMI-CEC: ${if (cec?.optBoolean("enabled") == true) "on" else "off"}" +
                " · cec-client ${if (cec?.optBoolean("client") == true) "ready" else "not installed"}" +
                " · adapters ${cec?.optJSONArray("adapters")?.length() ?: 0}" +
                " · DDC/CI ${if (link?.optBoolean("ddc") == true) "ready" else "off"}", mono = true)
            link?.optString("hint").orEmpty().takeIf { it.isNotBlank() }?.let { Lbl(it, mono = true) }
            Row(Modifier.fillMaxWidth().sideScroll(),
                horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                HlButton("Power on", small = true) { cec("on") }
                HlButton("Standby", small = true) { cec("standby") }
                HlButton("Active source", small = true) { cec("active_source") }
                HlButton("Vol +", small = true) { cec("volume_up") }
                HlButton("Vol −", small = true) { cec("volume_down") }
                HlButton("Mute", small = true) { cec("mute") }
            }
            SwitchRow("HDMI-CEC", "Wake the TV and switch its HDMI input when streaming",
                settings?.optBoolean("cec_enabled") != false) { on ->
                act { Repo.tvSettingsSave(id, JSONObject().put("cec_enabled", on)) }
            }
            HlButton("Re-scan displays", small = true) {
                act {
                    val n = Repo.tvLinkScan(id)?.optJSONObject("detected")?.optInt("count") ?: 0
                    msg = "The server sees $n display(s)."
                }
            }
        }

        // ---- what is on the screen now + the phone remote
        Panel {
            PanelHead("On your TV", when {
                showing == null -> "Nothing selected"
                showing.optString("source") == "game" -> "Game stream"
                showing.optString("source") == "desktop" -> "Computer screen"
                else -> "${showing.optString("title")} · ${showing.optString("device_name")}"
            }, if (showing == null) P.mute else P.acc)
            if (showing != null) Lbl(showing.optString("hint"), mono = true)
            if (showing?.optString("source") == "game") {
                Spacer(Modifier.height(2.dp))
                StreamQualityPanel(id, compact = true)
            }
            Row(Modifier.fillMaxWidth().sideScroll(),
                horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                HlButton("Pause", small = true, enabled = !busy) { act { Repo.tvControl(id, JSONObject().put("command", "Pause")) } }
                HlButton("Resume", small = true, enabled = !busy) { act { Repo.tvControl(id, JSONObject().put("command", "resume")) } }
                HlButton("Stop", small = true, enabled = !busy) { act { Repo.tvOff(id) } }
                HlButton("Vol −", small = true, enabled = !busy) { act { Repo.tvControl(id, JSONObject().put("command", "volume").put("value", 20)) } }
                HlButton("Vol +", small = true, enabled = !busy) { act { Repo.tvControl(id, JSONObject().put("command", "volume").put("value", 70)) } }
            }
            launch?.optString("app")?.takeIf { it == "moonlight" }?.let {
                Spacer(Modifier.height(4.dp))
                HlButton("Open Moonlight", small = true) {
                    val app = ctx.packageManager.getLaunchIntentForPackage("com.limelight")
                    if (app != null) ctx.startActivity(app) else msg = "Install Moonlight on the phone or open it on the TV."
                }
            }
            launch?.optString("app")?.takeIf { it == "screen" }?.let {
                Spacer(Modifier.height(4.dp))
                HlButton("View & control the screen", small = true) { nav.navigate("screens/${Uri.encode(id)}") }
            }
        }

        // ---- owner 2026-11-29: a digital remote for the TV's Jellyfin app (arrows, OK, back, home, play, volume)
        val remoteDevice = showing?.optString("device")?.takeIf { it.isNotBlank() && it !in setOf("pc", "gaming_pc") }
            ?: devices.firstOrNull { it.optString("kind") == "tv" }?.optString("id")
            ?: devices.firstOrNull()?.optString("id")
        val remoteName = devices.firstOrNull { it.optString("id") == remoteDevice }?.optString("name")
            ?: showing?.optString("device_name").orEmpty()
        Panel {
            PanelHead("Remote", remoteName.ifBlank { "no TV app online" }, if (remoteDevice == null) P.mute else P.acc)
            fun key(cmd: String) {
                val d = remoteDevice ?: run { msg = "Open the Jellyfin app on the TV first."; return }
                act { Repo.tvControl(id, JSONObject().put("command", cmd).put("device", d)) }
            }
            @Composable fun pad(label: String, cmd: String, m: Modifier = Modifier) =
                Box(m.size(64.dp).clip(RoundedCornerShape(18.dp)).background(P.fill)
                    .clickable(enabled = remoteDevice != null) { key(cmd) }, contentAlignment = Alignment.Center) {
                    Text(label, fontSize = 20.sp, color = if (remoteDevice != null) P.text else P.mute)
                }
            Column(Modifier.fillMaxWidth().padding(top = 8.dp), horizontalAlignment = Alignment.CenterHorizontally,
                verticalArrangement = Arrangement.spacedBy(6.dp)) {
                pad("▲", "MoveUp")
                Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    pad("◀", "MoveLeft"); pad("OK", "Select"); pad("▶", "MoveRight")
                }
                pad("▼", "MoveDown")
                Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    pad("↩", "Back"); pad("⌂", "GoHome"); pad("☰", "ToggleContextMenu")
                }
                Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    pad("⏯", "PlayPause"); pad("🔉", "VolumeDown"); pad("🔊", "VolumeUp"); pad("🔇", "Mute")
                }
            }
        }

        // ---- the four things you can put on the TV
        GroupLbl("Put on the TV")
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            HlButton("🎮 Game", fill = true, small = true, enabled = !busy) { show("game") }
            HlButton("🖥 Desktop", fill = true, small = true, enabled = !busy) { show("desktop") }
        }
        Lbl(sources?.optJSONObject("game")?.optString("hint").orEmpty().ifBlank { "Wake the PC and stream a game." }, mono = true)
        if (busy) Lbl("Working…", color = P.acc)

        // ---- which device gets it
        GroupLbl("Devices")
        if (devices.isEmpty()) Hint("No TV or console is online in Jellyfin yet. Open the Jellyfin app once on the TV/console, then press “Check what's connected now”.")
        Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
            devices.forEach { d ->
                val isTv = d.optString("kind") == "tv"
                val isConsole = d.optString("kind") == "console"
                Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                    IconText(if (isTv) "📺" else if (isConsole) "🎮" else "▫", fontSize = 14.sp)
                    Spacer(Modifier.width(6.dp))
                    Text(d.optString("name") + if (isConsole) " (console)" else if (isTv) " (TV)" else "",
                        fontSize = 12.sp, maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f))
                    if (isConsole) HlButton("Console", small = true) {
                        act { Repo.tvSettingsSave(id, JSONObject().put("console_device", d.optString("id"))) }
                    } else HlButton("TV", small = true) {
                        act { Repo.tvSettingsSave(id, JSONObject().put("tv_device", d.optString("id"))) }
                    }
                }
            }
        }
        Lbl("Chosen: TV ${settings?.optString("tv_device").orEmpty().ifBlank { "–" }} · console ${settings?.optString("console_device").orEmpty().ifBlank { "–" }}", mono = true)

        // ---- pick a film / song from Jellyfin and send it to that device
        GroupLbl("From your library")
        Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            HlChip("Films → TV", mediaTab == "movie") { mediaTab = "movie"; items = emptyList() }
            HlChip("Shows → TV", mediaTab == "shows") { mediaTab = "shows"; items = emptyList() }
            HlChip("Music → console", mediaTab == "music") { mediaTab = "music"; items = emptyList() }
        }
        SearchField(query, { query = it }, singleLine = true,
            label = { Text("Search ${if (mediaTab == "movie") "films" else if (mediaTab == "shows") "shows" else "songs"}") },
            modifier = Modifier.fillMaxWidth())
        Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
            items.forEach { item ->
                Panel {
                    PanelHead(item.optString("name"), item.optString("year").ifBlank { item.optString("type") }, P.acc, small = true)
                    HlButton(if (mediaTab == "music") "Play on console" else "Share to TV", small = true, enabled = !busy) {
                        show(if (mediaTab == "music") "music" else "movie", item.optString("id"), item.optString("name"))
                    }
                }
            }
        }

        // ---- physical hookup: Bluetooth or cable, then the console plays through the homelab app
        GroupLbl("Connect the console")
        ChipRow {
            listOf("bluetooth", "cable", "none").forEach { c ->
                HlChip(c.replaceFirstChar { it.uppercase() }, settings?.optString("console_connection") == c) {
                    act { Repo.tvSettingsSave(id, JSONObject().put("console_connection", c)) }
                }
            }
        }
        Lbl("Bluetooth: pair the console with this phone or the PC once, then pick the console above and press “Play on console”. Cable: plug HDMI/audio into the TV or console and pick it the same way.", mono = true)
        HlButton("Paired Bluetooth devices", small = true) { listPaired() }
        if (btDevices.isNotEmpty()) Lbl(btDevices.joinToString(" · "), mono = true)
        HlButton("Open Bluetooth settings", small = true) {
            runCatching { ctx.startActivity(Intent(Settings.ACTION_BLUETOOTH_SETTINGS)) }
                .onFailure { msg = "Couldn't open Bluetooth settings" }
        }
        SwitchRow("Wake the PC for game streams", "Turns the Gaming PC on and starts Sunshine",
            settings?.optBoolean("auto_wake") != false) { on ->
            act { Repo.tvSettingsSave(id, JSONObject().put("auto_wake", on)) }
        }
        SwitchRow("Offer Moonlight", "Open the game-stream app after the PC is ready",
            settings?.optBoolean("launch_moonlight") != false) { on ->
            act { Repo.tvSettingsSave(id, JSONObject().put("launch_moonlight", on)) }
        }
        Lbl("Console: ${settings?.optString("console_name").orEmpty()} · connected by ${settings?.optString("console_connection").orEmpty()}", mono = true)
        HlButton("Check what's connected now", fill = true) { reload() }
        Spacer(Modifier.height(16.dp))
    }
}
