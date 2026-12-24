package dev.homelab.phone

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Switch
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import org.json.JSONObject

/**
 * 2026-12-07 (owner): "connect the server to a different Wi-Fi through the phone app so I don't have to fool around
 * in the files" + "stop all agent downloads until I tell you to resume". Lives in Server > Health > Network.
 * Server side: routes_net.py (/v1/manager/wifi*, /v1/manager/net/hold, /v1/network/{mac}/name).
 */
@Composable
internal fun ServerWifiPanel(id: String) {
    val confirm = rememberConfirm()   // 2026-12-22 (QoL 9)
    val r = rememberRunner()
    var st by keptState<JSONObject?>("NetworkWifi.ServerWifiPanel.st:$id", null)
    var scan by keptState<JSONObject?>("NetworkWifi.ServerWifiPanel.scan:$id", null)
    var hold by remember { mutableStateOf<JSONObject?>(null) }
    var pick by remember { mutableStateOf<String?>(null) }
    var typed by remember { mutableStateOf("") }
    var pw by remember { mutableStateOf("") }
    var done by remember { mutableStateOf("") }
    LaunchedEffect(id) { r.run { hold = Repo.netHold(id); st = Repo.wifiStatus(id) } }

    Panel {
        Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
            Text("Hold downloads", style = MaterialTheme.typography.titleMedium)
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(if (hold?.optBoolean("on") == true) "On — the server isn't downloading anything big" else "Off — downloads run as usual",
                    Modifier.weight(1f), style = MaterialTheme.typography.bodyMedium)
                Switch(hold?.optBoolean("on") == true, { on -> r.run { hold = Repo.netHoldSet(id, on) } }, enabled = !r.busy)
            }
            Hint("For when the server is on a phone hotspot. Manga, books, subtitles, updates and model downloads wait; " +
                "WhatsApp, alerts, the AI and everything at home keep working. It stays on until you switch it off.")
            // 2026-12-17: the download apps (VPN, qBittorrent, Radarr/Sonarr..., Stacks) are stopped separately and only
            // start again on this tap. Newest unfinished downloads go first.
            val stopped = hold?.optJSONArray("apps_stopped")?.length() ?: 0
            when {
                hold?.optBoolean("apps_starting") == true -> Hint("Starting the download apps… (a few minutes, the VPN comes first)")
                stopped > 0 && hold?.optBoolean("on") != true -> {
                    Hint("The download apps are stopped ($stopped). Start them to download again; the newest downloads go first.")
                    Button(enabled = !r.busy, onClick = { r.run { hold = Repo.netResume(id, true) } }) { Text("Start download apps") }
                }
                stopped > 0 -> Hint("Switching the hold off also offers to start the stopped download apps.")
            }
            LaunchedEffect(hold?.optBoolean("apps_starting")) {
                while (hold?.optBoolean("apps_starting") == true) { kotlinx.coroutines.delay(10_000); runCatching { hold = Repo.netHold(id) } }
            }
        }
    }
    Panel {
        Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
            Text("Server Wi-Fi", style = MaterialTheme.typography.titleMedium)
            val s = st
            if (s != null && !s.optBoolean("installed", true)) {
                Hint("One-time setup on the server (needs your password once):\nsudo sh ~/homelab/tools/wifi/on-4g-setup.sh")
            } else if (s != null) {
                Text(if (s.optString("ssid").isNotBlank()) "Connected to ${s.optString("ssid")}" else "Not on Wi-Fi (${s.optString("state").lowercase()})",
                    style = MaterialTheme.typography.bodyMedium)
                val saved = s.optJSONArray("saved")?.let { a -> (0 until a.length()).map { a.optString(it) } } ?: emptyList()
                if (saved.isNotEmpty()) Hint("Saved: " + saved.joinToString(", ") + ". The server joins whichever is in range.")
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    Button(enabled = !r.busy, onClick = { r.run { scan = Repo.wifiScan(id) } }) { Text(if (r.busy) "Looking…" else "Find networks") }
                    OutlinedButton(enabled = !r.busy, onClick = { pick = ""; typed = ""; pw = "" }) { Text("Type a name") }
                }
                scan?.optJSONArray("networks").objects().forEach { n ->
                    val name = n.optString("ssid")
                    Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.fillMaxWidth()) {
                        Column(Modifier.weight(1f)) {
                            Text(name, style = MaterialTheme.typography.bodyLarge)
                            Hint("${bars(n.optInt("signal"))} · " + (if (n.optBoolean("secure")) "password" else "open") +
                                (if (n.optBoolean("saved")) " · saved" else ""))
                        }
                        if (n.optBoolean("saved") && name != s.optString("ssid")) {
                            TextButton(enabled = !r.busy, onClick = { confirm.ask("Forget the Wi-Fi “$name”? Its password is removed from the server.") { r.run { st = Repo.wifiForget(id, name)?.put("installed", true) } } }) { Text("Forget") }
                        }
                        TextButton(enabled = !r.busy, onClick = { pick = name; typed = name; pw = "" }) { Text(if (n.optBoolean("saved")) "Change" else "Join") }
                    }
                }
                if (done.isNotBlank()) Hint(done)
            }
            ErrorText(r)
        }
    }
    if (pick != null) {
        AlertDialog(
            onDismissRequest = { pick = null },
            title = { Text(if (pick.isNullOrBlank()) "Add a Wi-Fi network" else "Join $pick") },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    if (pick.isNullOrBlank()) OutlinedTextField(typed, { typed = it.take(32) }, singleLine = true, label = { Text("Network name") })
                    OutlinedTextField(pw, { pw = it.take(63) }, singleLine = true, visualTransformation = PasswordVisualTransformation(),
                        label = { Text("Password (empty for an open network)") })
                    Hint("The other saved networks stay. If the server loses its connection, the old settings come back by themselves after about a minute.")
                }
            },
            confirmButton = {
                TextButton(enabled = typed.isNotBlank() && !r.busy, onClick = {
                    val ssid = typed.trim(); pick = null
                    r.run { st = Repo.wifiAdd(id, ssid, pw)?.put("installed", true); done = "Saved $ssid." ; pw = "" }
                }) { Text("Save and connect") }
            },
            dismissButton = { TextButton(onClick = { pick = null }) { Text("Cancel") } },
        )
    }
}

private fun bars(dbm: Int): String = when {
    dbm >= -55 -> "▂▄▆█ strong"
    dbm >= -67 -> "▂▄▆ good"
    dbm >= -75 -> "▂▄ weak"
    else -> "▂ very weak"
}

/** Tap a device in the list to name it (owner 2026-12-07: "just click on a device I see and name it"). */
@Composable
internal fun NameDeviceDialog(id: String, dev: JSONObject, onDone: (String?) -> Unit) {
    val r = rememberRunner()
    var name by remember { mutableStateOf(dev.optString("n")) }
    AlertDialog(
        onDismissRequest = { onDone(null) },
        title = { Text("Name this device") },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Hint("${dev.optString("ip")} · ${dev.optString("mac")}")
                OutlinedTextField(name, { name = it.take(60) }, singleLine = true, label = { Text("Name, e.g. Living room TV") })
                ErrorText(r)
            }
        },
        confirmButton = {
            TextButton(enabled = !r.busy, onClick = { r.run { Repo.networkName(id, dev.optString("mac"), name.trim()); onDone(name.trim()) } }) { Text("Save") }
        },
        dismissButton = { TextButton(onClick = { onDone(null) }) { Text("Cancel") } },
    )
}
