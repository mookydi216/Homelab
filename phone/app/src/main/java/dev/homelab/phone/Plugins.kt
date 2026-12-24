@file:OptIn(ExperimentalMaterial3Api::class)

package dev.homelab.phone

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import androidx.compose.foundation.Image
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilterChip
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Switch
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
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.navigation.NavHostController
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject

private fun kindIcon(kind: String) = when (kind) {
    "weather" -> "🌦"; "camera" -> "📷"; "alarm" -> "🚨"; "sensor" -> "📟"; "link" -> "🔗"; "homeassistant" -> "🏠"; else -> "🧩"
}

/** Plugin tiles (weather stations, cameras, alarms…) the manager shared with you, on the Overview tab. */
@Composable
fun ModulesCard(id: String) {
    var list by remember(id) { mutableStateOf<List<JSONObject>>(emptyList()) }
    LaunchedEffect(id) { runCatching { list = Repo.modulesVisible(id)?.optJSONArray("modules").objects() } }
    if (list.isEmpty()) return
    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        SectionTitle("Modules")
        list.filter { it.optBoolean("enabled", true) }.forEach { m -> ModuleTile(id, m) }
    }
}

@Composable
private fun ModuleTile(id: String, m: JSONObject) {
    val mid = m.optString("id")
    val kind = m.optString("kind")
    val ctx = LocalContext.current
    val r = rememberRunner()
    val confirm = rememberConfirm()
    var tile by remember(mid) { mutableStateOf<JSONObject?>(null) }
    var img by remember(mid) { mutableStateOf<Bitmap?>(null) }
    var tick by remember { mutableIntStateOf(0) }
    LaunchedEffect(mid, tick) {
        if (kind == "link") return@LaunchedEffect
        while (true) {
            // not r.run: a module that is down would buzz the phone on every round, and the buttons would flicker
            attempt {
                if (kind == "camera") {
                    val b = Repo.moduleSnapshot(id, mid)
                    img = withContext(Dispatchers.Default) { BitmapFactory.decodeByteArray(b, 0, b.size) }
                } else tile = Repo.moduleTile(id, mid)
                Unit
            }.onSuccess { r.error = null }.onFailure { r.error = it.message ?: "Failed" }
            delay(if (kind == "camera") 15_000 else 30_000)
        }
    }
    Card(Modifier.fillMaxWidth()) {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(kindIcon(kind), style = MaterialTheme.typography.titleMedium)
                Text("  " + m.optString("name"), fontWeight = FontWeight.SemiBold, modifier = Modifier.weight(1f))
                tile?.optString("state")?.takeIf { it.isNotBlank() }?.let { st ->
                    Text(st.uppercase(), color = if (st.lowercase() in setOf("triggered", "alarm")) Bad else Good,
                        style = MaterialTheme.typography.labelMedium)
                }
            }
            tile?.optJSONArray("values").objects().forEach { v ->
                Row {
                    Text(v.optString("label"), Modifier.weight(1f), style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant)
                    Text("${v.opt("value")} ${v.optString("unit")}".trim(), fontWeight = FontWeight.SemiBold)
                }
            }
            tile?.optJSONArray("entities").objects().forEach { e ->
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text(e.optString("name"), Modifier.weight(1f), style = MaterialTheme.typography.bodyMedium)
                    when (e.optString("can")) {
                        "toggle" -> Switch(e.optString("state") in setOf("on", "open", "opening", "playing"), { _ ->
                            r.run { tile = JSONObject(tile.toString()).put("entities", Repo.haAct(id, mid, e.optString("id"), "toggle")?.optJSONArray("entities")) }
                        }, enabled = !r.busy && e.optString("state") != "unavailable")
                        "run" -> OutlinedButton(enabled = !r.busy, onClick = {
                            r.run { Repo.haAct(id, mid, e.optString("id"), "run"); tick++ }
                        }) { Text("Run") }
                        else -> Text("${e.optString("state")} ${e.optString("unit")}".trim(), fontWeight = FontWeight.SemiBold)
                    }
                }
            }
            img?.let { Image(it.asImageBitmap(), m.optString("name"), Modifier.fillMaxWidth().aspectRatio(16f / 9f), contentScale = ContentScale.Fit) }
            val actions = m.optJSONArray("actions") ?: JSONArray()
            Row(Modifier.sideScroll(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                if (kind == "link") m.optString("link").takeIf { it.isNotBlank() }?.let { url ->
                    Button(onClick = { openUrl(ctx, url) }) { Text("Open") }
                }
                for (i in 0 until actions.length()) {
                    val name = actions.optString(i)
                    OutlinedButton(enabled = !r.busy, onClick = {
                        confirm.ask("${m.optString("name")}: $name?") { r.run { Repo.moduleAction(id, mid, i); tick++ } }
                    }) { Text(name) }
                }
                if (kind != "link") TextButton(onClick = { tick++ }) { Text("↻") }
            }
            r.error?.let { ErrorFix(it) }
        }
    }
}

/** Manager: add, switch off, share and remove modules. */
@Composable
fun ModulesScreen(id: String, nav: NavHostController) {
    val r = rememberRunner()
    val confirm = rememberConfirm()
    var all by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var tick by remember { mutableIntStateOf(0) }
    var adding by remember { mutableStateOf(false) }
    var picking by remember { mutableStateOf<JSONObject?>(null) }
    picking?.let { m -> HaEntitiesDialog(id, m) { saved -> picking = null; if (saved) tick++ } }
    LaunchedEffect(tick) { r.run { all = Repo.managerModules(id)?.optJSONArray("modules").objects() } }
    Scaffold(topBar = {
        HlBackHeader("Modules", { nav.popBackStack() }, kicker = "Server // Modules")
    }) { pad ->
        Column(Modifier.padding(pad).fillMaxSize().verticalScroll(rememberScrollState()).padding(16.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp)) {
            Text("Tiles for your other projects — weather stations, cameras, alarms, sensors, links. The PC fetches " +
                "them, so their addresses (and any keys in them) never reach the phones and watches.",
                style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            r.error?.let { ErrorFix(it) }
            all.forEach { m ->
                val mid = m.optString("id")
                Card(Modifier.fillMaxWidth()) {
                    Row(Modifier.padding(12.dp), verticalAlignment = Alignment.CenterVertically) {
                        Text(kindIcon(m.optString("kind")), style = MaterialTheme.typography.titleMedium)
                        Column(Modifier.weight(1f).padding(start = 10.dp)) {
                            Text(m.optString("name"), fontWeight = FontWeight.SemiBold)
                            val shared = m.optJSONArray("profiles").let { a -> (0 until (a?.length() ?: 0)).map { a!!.optString(it) } }
                            Text(m.optString("kind") + " · " + if (shared.isEmpty()) "everyone" else shared.joinToString(),
                                style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                        }
                        if (m.optString("kind") == "homeassistant") TextButton(onClick = { picking = m }) { Text("Entities") }
                        Switch(m.optBoolean("enabled", true), { on -> r.run { Repo.moduleEnable(id, mid, on); tick++ } })
                        IconButton(onClick = { confirm.ask("Remove ${m.optString("name")}?") { r.run { Repo.moduleRemove(id, mid); tick++ } } }) {
                            IconText("🗑")
                        }
                    }
                }
            }
            if (!adding) Button(onClick = { adding = true }) { Text("Add a module") }
            else AddModule(onCancel = { adding = false }) { body -> r.run { Repo.moduleAdd(id, body); adding = false; tick++ } }
        }
    }
}

@Composable
private fun AddModule(onCancel: () -> Unit, onSave: (JSONObject) -> Unit) {
    var name by remember { mutableStateOf("") }
    var kind by remember { mutableStateOf("weather") }
    var url by remember { mutableStateOf("") }
    var fields by remember { mutableStateOf("") }
    var actions by remember { mutableStateOf("") }
    var share by remember { mutableStateOf("") }
    var token by remember { mutableStateOf("") }
    val isHa = kind == "homeassistant"
    Card(Modifier.fillMaxWidth()) {
        Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            OutlinedTextField(name, { name = it }, label = { Text("Name (e.g. Garden weather)") }, singleLine = true, modifier = Modifier.fillMaxWidth())
            Row(Modifier.sideScroll(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                listOf("weather", "sensor", "camera", "alarm", "link", "homeassistant", "custom").forEach { k ->
                    FilterChip(kind == k, { kind = k }, label = { Text("${kindIcon(k)} $k") })
                }
            }
            OutlinedTextField(url, { url = it }, singleLine = true, modifier = Modifier.fillMaxWidth(), label = {
                Text(when (kind) {
                    "camera" -> "Snapshot address (JPEG/PNG)"; "link" -> "Page to open"
                    "homeassistant" -> "Home Assistant address (http://homeassistant.local:8123)"; else -> "Address that returns JSON"
                })
            })
            if (isHa) {
                OutlinedTextField(token, { token = it.trim() }, singleLine = true, modifier = Modifier.fillMaxWidth(),
                    label = { Text("Long-lived access token") }, visualTransformation = androidx.compose.ui.text.input.PasswordVisualTransformation(),
                    supportingText = { Text("Home Assistant → your profile → Security → Long-lived access tokens. It stays on the PC.") })
                Text("Save, then tap Entities to pick the lights, switches, sensors and scenes for the tile.",
                    style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
            if (kind !in setOf("camera", "link", "homeassistant")) OutlinedTextField(fields, { fields = it }, modifier = Modifier.fillMaxWidth(),
                label = { Text("Values to show (optional)") },
                supportingText = { Text("One per line: key | Label | unit — e.g. main.temp | Temperature | °C") })
            if (kind !in setOf("link", "homeassistant")) OutlinedTextField(actions, { actions = it }, modifier = Modifier.fillMaxWidth(),
                label = { Text("Buttons (optional)") }, supportingText = { Text("One per line: Name | address (sent as POST)") })
            OutlinedTextField(share, { share = it }, singleLine = true, modifier = Modifier.fillMaxWidth(),
                label = { Text("Share with profiles (blank = everyone)") })
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Button(enabled = name.isNotBlank() && url.isNotBlank() && (!isHa || token.isNotBlank()), onClick = {
                    val cfg = JSONObject().put(if (kind == "camera") "snapshot_url" else "url", url.trim())
                    if (isHa) cfg.put("token", token).put("entities", JSONArray())
                    val f = JSONArray()
                    fields.lines().map { it.split('|').map(String::trim) }.filter { it[0].isNotBlank() }.forEach { p ->
                        f.put(JSONObject().put("key", p[0]).put("label", p.getOrElse(1) { "" }).put("unit", p.getOrElse(2) { "" }))
                    }
                    if (f.length() > 0) cfg.put("fields", f)
                    val a = JSONArray()
                    actions.lines().map { it.split('|').map(String::trim) }.filter { it.size >= 2 && it[1].isNotBlank() }.forEach { p ->
                        a.put(JSONObject().put("name", p[0]).put("url", p[1]).put("method", "POST"))
                    }
                    if (a.length() > 0) cfg.put("actions", a)
                    val mid = name.lowercase().replace(Regex("[^a-z0-9]+"), "-").trim('-').ifBlank { "module" } +
                        "-" + (System.currentTimeMillis() % 100000)
                    onSave(JSONObject().put("id", mid).put("name", name.trim()).put("kind", kind).put("config", cfg)
                        .put("profiles", JSONArray(share.split(',').map(String::trim).filter(String::isNotBlank))))
                }) { Text("Save") }
                TextButton(onClick = onCancel) { Text("Cancel") }
            }
        }
    }
}

/** Manager: pick which Home Assistant entities the tile shows (F5). The list also proves the address and token work. */
@Composable
private fun HaEntitiesDialog(id: String, m: JSONObject, onDone: (Boolean) -> Unit) {
    val r = rememberRunner()
    val mid = m.optString("id")
    var all by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    val chosen = remember { androidx.compose.runtime.mutableStateListOf<String>() }
    var filter by remember { mutableStateOf("") }
    LaunchedEffect(mid) {
        r.run {
            val d = Repo.haEntities(id, mid)
            all = d?.optJSONArray("entities").objects()
            val c = d?.optJSONArray("chosen")
            chosen.clear(); for (i in 0 until (c?.length() ?: 0)) chosen.add(c!!.optString(i))
        }
    }
    androidx.compose.material3.AlertDialog(
        onDismissRequest = { onDone(false) },
        title = { Text("Entities on ${m.optString("name")}") },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                SearchField(filter, { filter = it }, singleLine = true, label = { Text("Search") }, modifier = Modifier.fillMaxWidth())
                if (r.busy && all.isEmpty()) Text("Asking Home Assistant…")
                all.filter { filter.isBlank() || Fuzzy.matches(filter, it.optString("name")) || it.optString("id").contains(filter, true) }
                    .take(200).forEach { e ->
                        val eid = e.optString("id")
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            androidx.compose.material3.Checkbox(eid in chosen, { on -> if (on) chosen.add(eid) else chosen.remove(eid) })
                            Column(Modifier.weight(1f)) {
                                Text(e.optString("name"), style = MaterialTheme.typography.bodyMedium)
                                Text("$eid · ${e.optString("state")} ${e.optString("unit")}".trim(), style = MaterialTheme.typography.labelSmall,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant)
                            }
                        }
                    }
                r.error?.let { ErrorFix(it) }
            }
        },
        confirmButton = {
            TextButton(enabled = !r.busy && all.isNotEmpty(), onClick = {
                val cfg = JSONObject((m.optJSONObject("config") ?: JSONObject()).toString()).put("entities", JSONArray(chosen.toList()))
                r.run { Repo.moduleConfig(id, mid, cfg); onDone(true) }
            }) { Text("Save (${chosen.size})") }
        },
        dismissButton = { TextButton(onClick = { onDone(false) }) { Text("Cancel") } },
    )
}
