package dev.homelab.phone

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.Slider
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import org.json.JSONObject

/*
 * Lights and scenes (2.64): the server's own lamps and scenes plus Home Assistant's lights, switches, scenes and
 * scripts (server 2.4.44, /v1/home and /v1/home/entities). Switch, dim, run. Without Home Assistant connected the screen
 * says how to connect it.
 */

private val P get() = ThemeState.palette

@Composable
fun HomeLightsScreen(id: String, nav: NavHostController) {
    val r = rememberRunner()
    var found by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var searched by remember { mutableStateOf(false) }
    var home by keptState<JSONObject?>("HomeLights.HomeLightsScreen.home:$id", null)
    var ha by keptState<JSONObject?>("HomeLights.HomeLightsScreen.ha:$id", null)
    var tick by remember { mutableIntStateOf(0) }
    var room by remember { mutableStateOf("") }
    LaunchedEffect(id, tick) {
        r.run {
            home = Repo.home(id)
            ha = runCatching { Features.probe(id, "hass") { Repo.homeEntities(id, "light,switch,fan,cover,scene,script,climate,media_player,lock") } }.getOrNull()
        }
    }
    val devices = home?.optJSONArray("devices").objects()
    val haById = ha?.optJSONArray("entities").objects().associateBy { it.optString("id") }
    val rooms = devices.map { it.optString("room") }.filter { it.isNotBlank() }.distinct().sorted()
    Column(Modifier.fillMaxSize()) {
        HlBackHeader("Lights and scenes", { nav.popBackStack() }, kicker = "Server // Home")
        LazyColumn(Modifier.weight(1f), contentPadding = PaddingValues(14.dp, 4.dp, 14.dp, 16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            if (ha != null && !ha!!.optBoolean("configured")) item {
                AlertStrip("◆ Home Assistant", "Not connected. Add Home Assistant's address and a long-lived access token under Server › Server settings › Integrations (kind \"hass\") to switch its lights and run its scenes here.",
                    P.acc2, action = "Integrations") { nav.navigate("panel/" + android.net.Uri.encode(id) + "/integrations") }
            }
            home?.optString("ha_error")?.takeIf { it.isNotBlank() }?.let { e -> item { Text("Home Assistant: $e", color = Bad, fontSize = 12.sp) } }
            r.error?.let { e -> item { Text(e, color = Bad, fontSize = 12.sp) } }
            val scenes = home?.optJSONArray("scenes")?.strings().orEmpty()
            val haScenes = home?.optJSONArray("ha_scenes").objects()
            if (scenes.isNotEmpty() || haScenes.isNotEmpty()) item {
                Column {
                    GroupLbl("Scenes")
                    ChipRow {
                        scenes.forEach { sc -> HlChip(sc, false) { r.run { Repo.homeScene(id, sc); tick++ } } }
                        haScenes.forEach { sc -> HlChip(sc.optString("name"), false) { r.run { Repo.homeHa(id, sc.optString("id"), "run"); tick++ } } }
                    }
                }
            }
            if (rooms.size > 1) item { ChipRow { HlChip("All", room == "") { room = "" }; rooms.forEach { x -> HlChip(x, room == x) { room = x } } } }
            val shown = devices.filter { room.isBlank() || it.optString("room") == room }
            // 2026-12-07 (owner: "connect my own smart lights"): find WiZ / Yeelight / Shelly lights on this network
            item {
                Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    HlButton(if (r.busy) "Looking…" else "Find lights on this network", small = true, enabled = !r.busy) {
                        r.run { found = Repo.callAny(id, "GET", "/v1/home/discover", timeout = 40_000).let { it as? JSONObject }?.optJSONArray("lights").objects(); searched = true }
                    }
                    if (searched && found.isEmpty()) Hint("No Govee, WiZ, Yeelight or Shelly lights answered. Govee needs \"LAN Control\" on for each light in the Govee Home app; Yeelight needs \"LAN control\" on in its app; " +
                        "other brands can join through Home Assistant. The server must be on the same Wi-Fi as the lights.")
                    found.forEach { f ->
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            Column(Modifier.weight(1f)) {
                                Text(f.optString("name"), fontSize = 14.sp)
                                Lbl("${f.optString("type")} · ${f.optString("ip")}", mono = true)
                            }
                            if (f.optBoolean("added")) Lbl("added")
                            else HlButton("Add", small = true) {
                                r.run {
                                    Repo.callAny(id, "POST", "/v1/home/devices", JSONObject().put("name", f.optString("name"))
                                        .put("type", f.optString("type")).put("room", "").put("config", f.optJSONObject("config") ?: JSONObject()))
                                    f.put("added", true); tick++
                                }
                            }
                        }
                    }
                }
            }
            if (home != null && shown.isEmpty()) item { Hint("No lights yet. Tap Find lights on this network or connect Home Assistant.") }
            itemsSafe(shown, key = { it.optString("id") }) { d ->
                val did = d.optString("id")
                val ent = if (did.startsWith("ha:")) haById[did.removePrefix("ha:")] else null
                var on by remember(d.toString()) { mutableStateOf(d.optBoolean("on", d.optString("state") == "on")) }
                Panel {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Column(Modifier.weight(1f)) {
                            Text(d.optString("name").ifBlank { did }, fontSize = 14.sp)
                            Lbl(listOf(d.optString("room"), if (did.startsWith("ha:")) "Home Assistant" else d.optString("type"),
                                d.optString("state").takeIf { it.isNotBlank() && it != "on" && it != "off" }.orEmpty()).filter { it.isNotBlank() }.joinToString(" · "))
                        }
                        HlSwitch(on) { want -> on = want; r.run { Repo.homeSet(id, did, JSONObject().put("on", want)) } }
                    }
                    val dimmable = ent?.has("brightness_pct") == true || d.has("bri")
                    if (dimmable && on) {
                        var bri by remember(did) { mutableFloatStateOf((ent?.optInt("brightness_pct") ?: d.optInt("bri", 100)).toFloat()) }
                        Slider(bri, { bri = it }, valueRange = 1f..100f, modifier = Modifier.fillMaxWidth(),
                            onValueChangeFinished = { r.run { Repo.homeSet(id, did, JSONObject().put("bri", bri.toInt())) } })
                    }
                }
            }
            // Home Assistant entities that aren't lights/switches in /v1/home (fans, covers, scripts…): one-tap
            val extra = ha?.optJSONArray("entities").objects().filter { e ->
                e.optString("domain") !in setOf("light", "switch", "scene") && devices.none { it.optString("id") == "ha:" + e.optString("id") } && e.optString("can").isNotBlank()
            }
            if (extra.isNotEmpty()) {
                item { GroupLbl("More from Home Assistant") }
                itemsSafe(extra, key = { "x" + it.optString("id") }) { e ->
                    ListRow(e.optString("name"), listOf(e.optString("domain"), e.optString("state") + e.optString("unit")).joinToString(" · ")) {
                        HlButton(if (e.optString("can") == "run") "Run" else "Toggle", small = true) {
                            r.run { Repo.homeHa(id, e.optString("id"), if (e.optString("can") == "run") "run" else "toggle"); tick++ }
                        }
                    }
                }
            }
        }
    }
}
