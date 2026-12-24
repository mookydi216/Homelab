package dev.homelab.phone

import android.net.Uri
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.OutlinedTextField
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import org.json.JSONObject

/**
 * 2026-12-07 (owner: "improve the dongle screen to be much more organized, easy to use and nice to look at"). Was the
 * server-made panel (panels.py "dongle"): one long column of big buttons. Same server routes (routes_dongle.py), now:
 * Overview (status + four quick actions) · Tunnel home · USB key · Setup & care.
 */
@Composable
fun DongleScreen(id: String, nav: NavHostController) {
    val confirm = rememberConfirm()   // 2026-12-22 (QoL 9)
    val r = rememberRunner()
    var tab by rememberSaveable { mutableStateOf("overview") }
    var st by keptState<JSONObject?>("DongleScreen.DongleScreen.st:$id", null)
    var vpn by keptState<JSONObject?>("DongleScreen.DongleScreen.vpn:$id", null)
    var tick by remember { mutableIntStateOf(0) }
    var msg by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(id, tick) {
        r.run {
            st = Repo.callAny(id, "GET", "/v1/dongle") as? JSONObject
            vpn = runCatching { Repo.callAny(id, "GET", "/v1/dongle/vpn") as? JSONObject }.getOrNull()
        }
    }
    fun post(path: String, body: JSONObject = JSONObject(), done: String) {
        r.run { Repo.callAny(id, "POST", path, body, timeout = 120_000); msg = done; tick++ }
    }
    val p = ThemeState.palette
    Column(Modifier.fillMaxSize()) {
        HlBackHeader("T-Dongle", { nav.popBackStack() }, kicker = "Machines // USB stick")
        ChipRow {
            listOf("overview" to "Overview", "tunnel" to "Tunnel home", "usb" to "USB key", "setup" to "Setup & care").forEach { (k, l) -> HlChip(l, tab == k) { tab = k } }
        }
        Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(horizontal = 16.dp).padding(bottom = 24.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp)) {
            val s = st
            msg?.let { Lbl(it) }
            r.error?.let { ErrorFix(it) }
            when (tab) {
                "overview" -> {
                    // status card: a big state dot + the plain-words line, then the facts in two columns
                    val online = s?.optBoolean("online") == true
                    Panel {
                        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                            Box(Modifier.size(14.dp).clip(CircleShape).background(if (online) Good else if (s?.optBoolean("found") == true) Warn else p.mute))
                            Column(Modifier.weight(1f)) {
                                Text(if (online) "Online" else if (s == null) "Checking…" else "Not reachable", fontSize = 18.sp, fontWeight = FontWeight.SemiBold)
                                Lbl(s?.optString("line").orEmpty().ifBlank { "Plugged into USB power, it joins your Wi-Fi by itself." })
                            }
                        }
                        Row(Modifier.fillMaxWidth().padding(top = 10.dp)) {
                            Fact("Address", s?.optString("ip").orEmpty().ifBlank { "—" }, Modifier.weight(1f))
                            Fact("Firmware", s?.optJSONObject("firmware")?.optString("on_dongle").orEmpty().ifBlank { "—" }, Modifier.weight(1f))
                        }
                        Lbl("The screen stays dark to save it: press the button once to show the status for 10 s, twice for its hotspot password.")
                    }
                    GroupLbl("Quick actions")
                    Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                        ActionTile("⌕", "Find it", "on the network", Modifier.weight(1f)) { post("/v1/dongle/find", done = "Looked for the dongle.") }
                        ActionTile("⇣", "Copy to SD", "~/Dongle → card", Modifier.weight(1f)) { post("/v1/dongle/sync", done = "Copying ~/Dongle to its SD card.") }
                    }
                    var mac by rememberSaveable { mutableStateOf("") }
                    var light by rememberSaveable { mutableStateOf(true) }
                    Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                        ActionTile("⏻", "Wake the PC", mac.takeLast(8), Modifier.weight(1f)) {
                            post("/v1/dongle/command", JSONObject().put("kind", "wol").put("mac", mac), "Wake signal sent through the dongle.")
                        }
                        ActionTile(if (light) "●" else "○", if (light) "Light on" else "Light off", "tap to switch", Modifier.weight(1f)) {
                            light = !light
                            post("/v1/dongle/command", JSONObject().put("kind", "led").put("value", if (light) "on" else "off"), if (light) "Status light on." else "Status light off.")
                        }
                    }
                    OutlinedTextField(mac, { mac = it.trim() }, singleLine = true, label = { Text("Computer to wake (MAC address)") }, modifier = Modifier.fillMaxWidth())
                }
                "tunnel" -> {
                    val v = vpn
                    Panel {
                        PanelHead("Tunnel home", v?.optString("line")?.ifBlank { null }, if (v?.optBoolean("on") == true) Good else p.mute)
                        Lbl("A computer or watch on the dongle's Wi-Fi reaches this server at 10.77.0.1 from anywhere. Hotspot devices get internet through it too.")
                        if (v != null) {
                            Row(Modifier.fillMaxWidth().padding(top = 6.dp)) {
                                Fact("Home address", v.optString("host").ifBlank { "automatic" }, Modifier.weight(1f))
                                Fact("Using", v.optString("use").ifBlank { "—" }, Modifier.weight(1f))
                            }
                        }
                        Row(horizontalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.padding(top = 8.dp)) {
                            HlButton("Turn on", small = true) { post("/v1/dongle/vpn", JSONObject().put("on", true), "Tunnel on.") }
                            HlButton("Turn off", small = true) { post("/v1/dongle/vpn", JSONObject().put("on", false), "Tunnel off.") }
                        }
                    }
                    GroupLbl("Away networks")
                    v?.optJSONArray("networks").objects().forEach { n ->
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            Text(n.optString("ssid"), modifier = Modifier.weight(1f))
                            HlButton("Remove", small = true) { confirm.ask("Remove the network “${n.optString("ssid")}”?") { post("/v1/dongle/networks/${Uri.encode(n.optString("slot"))}/remove", done = "Removed ${n.optString("ssid")}.") } }
                        }
                    }
                    var ssid by rememberSaveable { mutableStateOf("") }
                    var pw by remember { mutableStateOf("") }
                    OutlinedTextField(ssid, { ssid = it }, singleLine = true, label = { Text("Add a network (hotel, phone hotspot)") }, modifier = Modifier.fillMaxWidth())
                    OutlinedTextField(pw, { pw = it }, singleLine = true, visualTransformation = PasswordVisualTransformation(), label = { Text("Its password") }, modifier = Modifier.fillMaxWidth())
                    HlButton("Add network", small = true, enabled = ssid.isNotBlank()) {
                        post("/v1/dongle/networks", JSONObject().put("ssid", ssid).put("pass", pw), "Added $ssid."); ssid = ""; pw = ""
                    }
                }
                "usb" -> {
                    Panel {
                        PanelHead("USB key", null)
                        Lbl("Use Homelab on any computer through its own internet, with nothing installed: in Chrome or Edge open your Homelab address + /ui/key, plug the dongle in over USB and type its PIN.")
                    }
                    var pin by remember { mutableStateOf("") }
                    OutlinedTextField(pin, { pin = it.filter { c -> c.isLetterOrDigit() }.take(32) }, singleLine = true, visualTransformation = PasswordVisualTransformation(),
                        label = { Text("PIN (4-32 letters or digits)") }, modifier = Modifier.fillMaxWidth())
                    HlButton("Set up the USB key (at home)", fill = true, enabled = pin.length >= 4) { post("/v1/dongle/usbkey", JSONObject().put("pin", pin), "USB key ready."); pin = "" }
                    HlButton("Switch the USB key off (lost dongle)", small = true, color = Bad) { post("/v1/dongle/usbkey/remove", done = "USB key switched off.") }
                }
                else -> {
                    Panel {
                        PanelHead("First time", null)
                        listOf("Plug it into USB power.", "Join the Wi-Fi \"Homelab-Dongle-Setup\" (password on its screen).",
                            "Open 192.168.4.1 and enter your home Wi-Fi and the key below.", "Files in ~/Dongle on the server go to its SD card.")
                            .forEachIndexed { i, t -> Text("${i + 1}.  $t", fontSize = 14.sp) }
                        var show by remember { mutableStateOf(false) }
                        Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.padding(top = 6.dp)) {
                            Text("Key: " + if (show) s?.optString("key").orEmpty() else "•••••••• (tap to show)", fontSize = 13.sp,
                                modifier = Modifier.weight(1f).clickable { show = !show })
                        }
                    }
                    GroupLbl("Care")
                    Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                        ActionTile("⇪", "Update firmware", "safe: rolls back", Modifier.weight(1f)) { post("/v1/dongle/command", JSONObject().put("kind", "update"), "Firmware sent; it restarts by itself.") }
                        ActionTile("↻", "Restart it", "", Modifier.weight(1f)) { post("/v1/dongle/command", JSONObject().put("kind", "reboot"), "Restarting the dongle.") }
                    }
                    HlButton("Make a new key", small = true) { post("/v1/dongle/key", done = "New key made and sent to the dongle.") }
                }
            }
        }
    }
}

@Composable
private fun Fact(label: String, value: String, modifier: Modifier = Modifier) = Column(modifier) {
    Lbl(label.uppercase())
    Text(value, fontSize = 15.sp, fontWeight = FontWeight.Medium)
}

@Composable
private fun ActionTile(glyph: String, title: String, sub: String, modifier: Modifier = Modifier, onClick: () -> Unit) {
    val p = ThemeState.palette
    Column(modifier.height(96.dp).clip(RoundedCornerShape(p.radius.dp)).background(p.surf.copy(alpha = OrbitColors.frostAlpha))
        .clickable { Haptics.tap(); onClick() }.padding(14.dp), verticalArrangement = Arrangement.SpaceBetween) {
        Text(glyph, fontSize = 22.sp, lineHeight = 27.sp, color = p.acc)
        Column {
            Text(title, fontSize = 14.sp, fontWeight = FontWeight.SemiBold)
            if (sub.isNotBlank()) Lbl(sub)
        }
    }
}
