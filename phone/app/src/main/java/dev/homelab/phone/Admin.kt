@file:OptIn(ExperimentalMaterial3Api::class)

package dev.homelab.phone

import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Checkbox
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Switch
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalClipboardManager
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import org.json.JSONArray
import org.json.JSONObject

internal fun JSONObject?.list(key: String): List<JSONObject> = this?.optJSONArray(key).objects()

@Composable
internal fun AdminScaffold(title: String, nav: NavHostController, content: @Composable () -> Unit) {
    Scaffold(topBar = {
        HlBackHeader(title, { nav.popBackStack() }, kicker = "Server // Manager")
    }) { pad ->
        Column(
            Modifier.padding(pad).fillMaxSize().verticalScroll(rememberScrollState()).padding(16.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) { content() }
    }
}

@Composable
internal fun Hint(text: String) =
    Text(text, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)

// ---------------------------------------------------------------------------- dual-disk mirror + drive guard

@Composable
fun StorageScreen(id: String, nav: NavHostController) {
    val r = rememberRunner()
    val confirm = rememberConfirm()
    var st by keptState<JSONObject?>("Admin.StorageScreen.st:$id", null)
    var tick by remember { mutableIntStateOf(0) }
    var addPair by remember { mutableStateOf(false) }
    var lastRun by remember { mutableStateOf<String?>(null) }
    var picked by remember { mutableStateOf(setOf<String>()) }
    LaunchedEffect(id, tick) { r.run { st = Repo.storage(id) } }

    // Every edit posts the whole changed section; the agent rebuilds the guard + mirror live.
    fun save(body: JSONObject) = r.run { Repo.storageSet(id, body); tick++ }

    AdminScaffold("Drives & mirror", nav) {
        val s = st
        if (s == null) {
            Hint(r.error ?: "Loading…")
            return@AdminScaffold
        }
        if (Features.has(id, "manager")) SpaceSaverPanel(id)
        val settings = s.optJSONObject("settings") ?: JSONObject()
        val frozen = s.optJSONArray("frozen").strings().toSet()
        val reasons = s.optJSONObject("reasons") ?: JSONObject()
        val drives = s.list("drives")
        val mirror = settings.list("mirror")
        val groups = (0 until (settings.optJSONArray("drive_groups")?.length() ?: 0))
            .map { settings.getJSONArray("drive_groups").optJSONArray(it).strings() }

        // ---- frozen banner
        if (frozen.isNotEmpty()) {
            Card(Modifier.fillMaxWidth()) {
                Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    IconText("⚠ Writes frozen on ${frozen.size} drive(s)", color = Bad, fontWeight = FontWeight.Bold)
                    frozen.forEach { d -> Hint("$d — ${reasons.optString(d, "failing")}") }
                    Hint("Replace or check the drive, then thaw to allow writes again.")
                    OutlinedButton(onClick = {
                        confirm.ask("Thaw all drives? Only do this once the failing drive is dealt with.") { r.run { Repo.thaw(id, null); tick++ } }
                    }) { Text("Thaw all") }
                }
            }
        }

        // ---- drives (SMART)
        SectionTitle("Drives (${drives.size})")
        if (drives.isEmpty()) Hint("No SMART data (smartctl missing, or the first scan hasn't run yet).")
        drives.forEach { d ->
            val dev = d.optString("dev")
            val isFrozen = dev in frozen
            val bits = buildList<String> {
                d.optInt("t", -1).takeIf { it >= 0 && !d.isNull("t") }?.let { add("$it °C") }
                if (!d.isNull("wear")) add("wear ${d.optInt("wear")}%")
                if (!d.isNull("rs")) add("realloc ${d.optInt("rs")}")
                if (!d.isNull("h")) add("${d.optInt("h")} h")
            }
            GlassListItem(
                leadingContent = {
                    Checkbox(checked = dev in picked, onCheckedChange = { picked = if (it) picked + dev else picked - dev })
                },
                headlineContent = { Text(d.optString("m", dev)) },
                supportingContent = { Text((listOf(dev) + bits).joinToString(" · ")) },
                trailingContent = {
                    when {
                        isFrozen -> TextButton(onClick = { r.run { Repo.thaw(id, dev); tick++ } }) { Text("Thaw") }
                        d.optInt("ok", 1) == 0 -> Text("FAILING", color = Bad, fontWeight = FontWeight.Bold)
                        else -> Dot(Good)
                    }
                },
            )
        }

        // ---- protected groups
        SectionTitle("Protected together")
        Hint("If any drive in a group starts failing, writes freeze on the whole group — so a mirror never copies a dying disk over a good one.")
        groups.forEachIndexed { i, g ->
            GlassListItem(
                headlineContent = { Text(g.joinToString(" + ")) },
                trailingContent = {
                    TextButton(onClick = {
                        save(JSONObject().put("drive_groups", JSONArray(groups.filterIndexed { j, _ -> j != i }.map { JSONArray(it) })))
                    }) { Text("Remove") }
                },
            )
        }
        OutlinedButton(
            enabled = picked.size >= 2,
            onClick = {
                save(JSONObject().put("drive_groups", JSONArray((groups + listOf(picked.sorted())).map { JSONArray(it) })))
                picked = emptySet()
            },
        ) { Text(if (picked.size >= 2) "Group ${picked.size} ticked drives" else "Tick 2+ drives above to group them") }

        // ---- mirror pairs
        SectionTitle("Mirror (two-disk copy)")
        Hint("Each pair copies new and changed files from a folder on one drive to a folder on the other. Paths are on the PC, e.g. D:\\Photos → E:\\Photos.")
        if (mirror.isEmpty()) Hint("No pairs yet.")
        mirror.forEachIndexed { i, m ->
            GlassListItem(
                headlineContent = { Text(m.optString("src"), fontFamily = FontFamily.Monospace) },
                supportingContent = { Text("→ " + m.optString("dst"), fontFamily = FontFamily.Monospace) },
                trailingContent = {
                    TextButton(onClick = {
                        confirm.ask("Stop mirroring ${m.optString("src")}? Files already copied stay.") {
                            save(JSONObject().put("mirror", JSONArray(mirror.filterIndexed { j, _ -> j != i })))
                        }
                    }) { Text("Remove") }
                },
            )
        }
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            OutlinedButton(onClick = { addPair = true }) { Text("+ Add pair") }
            if (mirror.isNotEmpty()) {
                val pending = s.optJSONArray("mirror_pending")?.length() ?: 0
                Button(enabled = !r.busy, onClick = {
                    r.run {
                        val res = Repo.mirrorRun(id, verify = false)
                        lastRun = "Copied ${res?.optInt("copied") ?: 0} file(s), ${fmtBytes(res?.optLong("bytes") ?: 0)}" +
                            ((res?.optJSONArray("errors")?.length() ?: 0).takeIf { it > 0 }?.let { " · $it error(s)" } ?: "")
                        tick++
                    }
                }) { Text(if (r.busy) "Copying…" else "Run now ($pending)") }
            }
        }
        lastRun?.let { Hint(it) }

        // ---- limits
        SectionTitle("Failure limits")
        var realloc by remember(settings.toString()) { mutableStateOf(settings.optInt("reallocated_limit", 1).toString()) }
        var wear by remember(settings.toString()) { mutableStateOf(settings.optInt("wear_limit", 90).toString()) }
        var temp by remember(settings.toString()) { mutableStateOf(settings.optInt("drive_temp_limit", 60).toString()) }
        val num = KeyboardOptions(keyboardType = KeyboardType.Number)
        OutlinedTextField(realloc, { realloc = it.filter(Char::isDigit) }, label = { Text("Reallocated sectors ≥") }, singleLine = true, keyboardOptions = num, modifier = Modifier.fillMaxWidth())
        OutlinedTextField(wear, { wear = it.filter(Char::isDigit) }, label = { Text("SSD wear % ≥") }, singleLine = true, keyboardOptions = num, modifier = Modifier.fillMaxWidth())
        OutlinedTextField(temp, { temp = it.filter(Char::isDigit) }, label = { Text("Temperature °C ≥") }, singleLine = true, keyboardOptions = num, modifier = Modifier.fillMaxWidth())
        OutlinedButton(
            enabled = realloc.isNotEmpty() && wear.isNotEmpty() && temp.isNotEmpty(),
            onClick = {
                save(JSONObject().put("reallocated_limit", realloc.toInt()).put("wear_limit", wear.toInt())
                    .put("drive_temp_limit", temp.toInt()))
            },
        ) { Text("Save limits") }

        r.error?.let { ErrorFix(it) }
    }

    if (addPair) {
        var src by remember { mutableStateOf("") }
        var dst by remember { mutableStateOf("") }
        AlertDialog(
            onDismissRequest = { addPair = false },
            title = { Text("Mirror a folder") },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    OutlinedTextField(src, { src = it }, singleLine = true, label = { Text("From (e.g. D:\\Photos)") })
                    OutlinedTextField(dst, { dst = it }, singleLine = true, label = { Text("To (e.g. E:\\Photos)") })
                }
            },
            confirmButton = {
                TextButton(enabled = src.isNotBlank() && dst.isNotBlank() && src.trim() != dst.trim(), onClick = {
                    addPair = false
                    val cur = st?.optJSONObject("settings").list("mirror")
                    save(JSONObject().put("mirror", JSONArray(cur + JSONObject().put("src", src.trim()).put("dst", dst.trim()))))
                }) { Text("Add") }
            },
            dismissButton = { TextButton(onClick = { addPair = false }) { Text("Cancel") } },
        )
    }
}

private fun fmtBytes(b: Long): String = when {
    b >= 1L shl 30 -> "%.1f GB".format(b / (1L shl 30).toDouble())
    b >= 1L shl 20 -> "%.1f MB".format(b / (1L shl 20).toDouble())
    b >= 1L shl 10 -> "${b shr 10} KB"
    else -> "$b B"
}

// ---------------------------------------------------------------------------- multiple SSH access

@Composable
fun SshScreen(id: String, nav: NavHostController) {
    val r = rememberRunner()
    val confirm = rememberConfirm()
    val servers by Repo.servers.collectAsState()
    val host = servers.firstOrNull { it.id == id }?.lanUrl?.substringAfter("//")?.substringBefore(':').orEmpty()
    var st by keptState<JSONObject?>("Admin.SshScreen.st:$id", null)
    var tick by remember { mutableIntStateOf(0) }
    var adding by remember { mutableStateOf(false) }
    var enableOut by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(id, tick) {
        // poll while Windows installs OpenSSH in the background
        do {
            attempt { st = Repo.ssh(id) }.onFailure { r.error = it.message }
            val installing = st?.optJSONObject("server")?.optBoolean("installing") == true
            if (installing) kotlinx.coroutines.delay(10_000)
        } while (installing)
    }

    AdminScaffold("SSH access", nav) {
        val s = st
        if (s == null) {
            Hint(r.error ?: "Loading…")
            return@AdminScaffold
        }
        val server = s.optJSONObject("server") ?: JSONObject()
        val running = server.optBoolean("running")
        val installed = server.optBoolean("installed")
        val installing = server.optBoolean("installing")

        SectionTitle("SSH server")
        StatusLine(
            if (running) Good else if (installed) Warn else Bad,
            when {
                installing -> "Installing… Windows is downloading OpenSSH (can take several minutes)"
                running -> "Running on port ${server.optInt("port", 22)}"
                installed -> "Installed but stopped"
                else -> "Not installed"
            },
        )
        if (running && host.isNotBlank()) Hint("At home: ssh <windows-user>@$host")
        if (server.optString("last_result") == "failed") Hint("Last install attempt failed: " + server.optString("detail"))
        if (!running && !installing) {
            Button(enabled = !r.busy, onClick = {
                confirm.ask("Install and start OpenSSH Server on the PC? It opens port 22 on the private network only; logins are by key.") {
                    r.run {
                        val res = Repo.sshServerEnable(id)
                        enableOut = res?.optString("detail")?.ifBlank { null } ?: if (res?.optBoolean("ok") == true) "Started." else "Failed"
                        tick++
                    }
                }
            }) { Text(if (installed) "Start SSH server" else "Install & start SSH server") }
        }
        enableOut?.let { Hint(it) }

        val keys = s.list("keys")
        SectionTitle("Keys (${keys.size})")
        Hint("Everyone gets their own key, so you can switch one person off without touching the others.")
        if (keys.isEmpty()) Hint("No keys yet — add the public key (id_ed25519.pub) of each person or device that may log in.")
        keys.forEach { k ->
            val kid = k.optString("id")
            GlassListItem(
                headlineContent = { Text(k.optString("name")) },
                supportingContent = {
                    Text(k.optString("type").removePrefix("ssh-") + " · " + k.optString("fp").take(24) + "…",
                        fontFamily = FontFamily.Monospace, style = MaterialTheme.typography.bodySmall)
                },
                trailingContent = {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Switch(checked = k.optBoolean("enabled", true), onCheckedChange = { on ->
                            r.run { Repo.sshKeyEnable(id, kid, on); tick++ }
                        })
                        TextButton(onClick = {
                            confirm.ask("Remove ${k.optString("name")}'s key? They won't be able to log in any more.") {
                                r.run { Repo.sshKeyRemove(id, kid); tick++ }
                            }
                        }) { Text("Remove") }
                    }
                },
            )
        }
        OutlinedButton(onClick = { adding = true }) { Text("+ Add key") }

        r.error?.let { ErrorFix(it) }
    }

    if (adding) {
        val clip = LocalClipboardManager.current
        var name by remember { mutableStateOf("") }
        var key by remember { mutableStateOf("") }
        val looksOk = Regex("^(ssh-|ecdsa-|sk-)\\S+\\s+\\S+").containsMatchIn(key.trim())
        AlertDialog(
            onDismissRequest = { adding = false },
            title = { Text("Add SSH key") },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    OutlinedTextField(name, { name = it }, singleLine = true, label = { Text("Who / which device") })
                    OutlinedTextField(key, { key = it }, label = { Text("Public key (ssh-ed25519 AAAA…)") },
                        minLines = 3, maxLines = 6, textStyle = MaterialTheme.typography.bodySmall.copy(fontFamily = FontFamily.Monospace))
                    TextButton(onClick = { clip.getText()?.text?.let { key = it.trim() } }) { Text("Paste from clipboard") }
                    if (key.isNotBlank() && !looksOk) Text("That doesn't look like a public key line.", color = Warn,
                        style = MaterialTheme.typography.bodySmall)
                }
            },
            confirmButton = {
                TextButton(enabled = name.isNotBlank() && looksOk, onClick = {
                    adding = false
                    r.run { Repo.sshAdd(id, name.trim(), key.trim()); tick++ }
                }) { Text("Add") }
            },
            dismissButton = { TextButton(onClick = { adding = false }) { Text("Cancel") } },
        )
    }
}

// ---------------------------------------------------------------------------- manager home

internal fun ago(epochS: Long): String {
    if (epochS <= 0) return "never"
    val s = (System.currentTimeMillis() / 1000 - epochS).coerceAtLeast(0)
    return when {
        s < 60 -> "just now"
        s < 3600 -> "${s / 60} min ago"
        s < 86_400 -> "${s / 3600} h ago"
        else -> "${s / 86_400} d ago"
    }
}

private fun kindIcon(kind: String) = when (kind) {
    "watch" -> "⌚"
    "phone" -> "📱"
    "finder" -> "🔍"
    "pen" -> "🖊"
    else -> "❔"
}

private fun kindLabel(kind: String) = when (kind) {
    "watch" -> "Watch"
    "phone" -> "Phone"
    "finder" -> "Watch Finder · location only"
    else -> "Device"
}

@Composable
private fun ToolTile(icon: String, label: String, modifier: Modifier, onClick: () -> Unit) {
    Card(onClick = onClick, modifier = modifier) {
        Column(Modifier.fillMaxWidth().padding(vertical = 14.dp), horizontalAlignment = Alignment.CenterHorizontally) {
            Text(icon, style = MaterialTheme.typography.headlineSmall)
            Text(label, style = MaterialTheme.typography.labelMedium, maxLines = 1, overflow = TextOverflow.Ellipsis)
        }
    }
}

@Composable
fun ManagerScreen(id: String, nav: NavHostController) {
    val r = rememberRunner()
    val confirm = rememberConfirm()
    var st by keptState<JSONObject?>("Admin.ManagerScreen.st:$id", null)
    var tick by remember { mutableIntStateOf(0) }
    var liftOpen by remember { mutableStateOf(false) }
    var showAllLog by remember { mutableStateOf(false) }
    LaunchedEffect(id, tick) {
        // keep "online" fresh while the screen is open
        while (true) {
            attempt { st = Repo.managerState(id) }.onFailure { r.error = it.message }
            kotlinx.coroutines.delay(15_000)
        }
    }
    fun go(route: String) = nav.navigate("$route/" + android.net.Uri.encode(id))

    AdminScaffold("Devices and lockdown", nav) {
        val s = st
        when {
            s == null -> { Hint(r.error ?: "Loading…"); return@AdminScaffold }
            s.optBoolean("is_manager") != true -> { Hint("This device isn't the manager."); return@AdminScaffold }
        }
        s!!
        val lock = s.optJSONObject("lockdown")
        val locked = lock?.optBoolean("on") == true

        // ---- status
        Card(
            Modifier.fillMaxWidth(),
            colors = androidx.compose.material3.CardDefaults.cardColors(
                containerColor = if (locked) Bad.copy(alpha = 0.18f) else Good.copy(alpha = 0.12f)),
        ) {
            Row(Modifier.padding(16.dp), verticalAlignment = Alignment.CenterVertically) {
                IconText(if (locked) "🔒" else "🛡", style = MaterialTheme.typography.headlineMedium)
                Column(Modifier.weight(1f).padding(start = 12.dp)) {
                    Text(if (locked) "Lockdown active" else "All clear", fontWeight = FontWeight.Bold,
                        color = if (locked) Bad else Good, style = MaterialTheme.typography.titleMedium)
                    lock?.optString("reason")?.takeIf { it.isNotBlank() }?.let { Hint(it) }
                    Hint("Enforcement " + if (s.optBoolean("enforce")) "on" else "off")
                }
                if (locked) Button(onClick = { liftOpen = true }) { Text("Lift") }
                else OutlinedButton(onClick = {
                    confirm.ask("Enter lockdown? Every device except this one is cut off until you lift it.") {
                        r.run { Repo.lockdownEnter(id); tick++ }
                    }
                }) { Text("Lockdown") }
            }
        }

        // ---- tools
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            ToolTile("👤", "Accounts", Modifier.weight(1f)) { go("accounts") }
            ToolTile("💽", "Drives", Modifier.weight(1f)) { go("storage") }
            ToolTile("🔔", "Alert rules", Modifier.weight(1f)) { go("alertrules") }
        }
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            ToolTile("🔑", "SSH keys", Modifier.weight(1f)) { go("ssh") }
            ToolTile("⌨", "Terminal", Modifier.weight(1f)) { go("terminal") }
            ToolTile("🧩", "Modules", Modifier.weight(1f)) { go("modules") }
        }
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            ToolTile("⬆", "App updates", Modifier.weight(1f)) { go("appupdates") }
            ToolTile("🔒", "Passwords", Modifier.weight(1f)) { go("passwords") }
            ToolTile("➕", "Pair a device", Modifier.weight(1f)) { go("pairwords") }
        }
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            ToolTile("📜", "Logs", Modifier.weight(1f)) { go("logs") }
            ToolTile("🗄", "Backups", Modifier.weight(1f)) { go("backups") }
            ToolTile("🔐", "Vault", Modifier.weight(1f)) { go("vault") }
        }

        // ---- devices that actually talk to the agent
        // ---- blocked after too many wrong passwords: only a manager lets them in again
        val blocked = s.list("blocked")
        val blockedIds = blocked.map { it.optString("id") }.toSet()
        if (blocked.isNotEmpty()) {
            SectionTitle("Blocked · ${blocked.size}")
            blocked.forEach { b ->
                val who = b.optString("name").ifBlank { b.optString("id").take(8) }
                Card(Modifier.fillMaxWidth(), colors = androidx.compose.material3.CardDefaults.cardColors(
                    containerColor = Bad.copy(alpha = 0.12f))) {
                    Row(Modifier.padding(16.dp), verticalAlignment = Alignment.CenterVertically) {
                        Column(Modifier.weight(1f)) {
                            IconText("⛔ $who", fontWeight = FontWeight.SemiBold)
                            Hint("Too many wrong " + (if (b.optString("why") == "master") "master codes" else "account passwords") +
                                 " · " + ago(b.optLong("since")))
                        }
                        Button(onClick = {
                            confirm.ask("Unblock $who? It can then try passwords again.") {
                                r.run { Repo.unblock(id, b.optString("id")); tick++ }
                            }
                        }) { Text("Unblock") }
                    }
                }
            }
        }

        val seen = s.list("seen")
        val online = seen.count { it.optBoolean("online") }
        SectionTitle("Devices · $online online of ${seen.size}")
        if (seen.isEmpty()) Hint("No device has connected since this was added — they appear as soon as they talk to the PC.")
        seen.forEach { d ->
            val did = d.optString("id")
            val me = did == Repo.prefs.deviceId
            val kind = d.optString("kind")
            var menu by remember(did) { mutableStateOf(false) }
            var renaming by remember(did) { mutableStateOf(false) }
            var newName by remember(did) { mutableStateOf(d.optString("name")) }
            if (renaming) AlertDialog(
                onDismissRequest = { renaming = false },
                title = { Text("Name this device") },
                text = {
                    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        OutlinedTextField(newName, { newName = it.take(40) }, label = { Text("Name (e.g. Mum's phone)") }, singleLine = true, modifier = Modifier.fillMaxWidth())
                        if (d.optString("reported").isNotBlank() && d.optString("reported") != newName) Hint("It calls itself: ${d.optString("reported")}")
                    }
                },
                confirmButton = { TextButton({ renaming = false; r.run { Repo.setDeviceName(id, did, newName.trim()); tick++ } }) { Text("Save") } },
                dismissButton = { TextButton({ renaming = false }) { Text("Cancel") } },
            )
            Card(Modifier.fillMaxWidth()) {
                Row(Modifier.padding(start = 14.dp, top = 10.dp, bottom = 10.dp), verticalAlignment = Alignment.CenterVertically) {
                    Text(kindIcon(kind), style = MaterialTheme.typography.titleLarge)
                    Column(Modifier.weight(1f).padding(start = 12.dp)) {
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            Dot(if (d.optBoolean("online")) Good else MaterialTheme.colorScheme.outline, 8)
                            Text(
                                "  " + d.optString("name").ifBlank { kindLabel(kind) },
                                fontWeight = FontWeight.SemiBold, maxLines = 1,
                                overflow = androidx.compose.ui.text.style.TextOverflow.Ellipsis,
                            )
                        }
                        Hint(buildString {
                            append(kindLabel(kind))
                            if (me) append(" · this phone")
                            if (did in blockedIds) append(" · ⛔ blocked")
                            if (d.optString("role").isNotBlank()) append(" · ${d.optString("role")}")
                            if (kind == "phone" || kind == "watch") append(if (d.optBoolean("own_key")) " · 🔐 own key" else " · shared key")
                        })
                        Hint((if (d.optString("via") == "tunnel") "via tunnel" else "on Wi-Fi") + " · " +
                            d.optString("ip") + " · " + ago(d.optLong("last")))
                    }
                    IconButton(onClick = { menu = true }) { Text("⋮", style = MaterialTheme.typography.titleLarge) }
                    androidx.compose.material3.DropdownMenu(menu, { menu = false }) {
                        val isMgr = d.optString("role") == "manager"
                        androidx.compose.material3.DropdownMenuItem(
                            text = { Text("Name this device…") },
                            onClick = { menu = false; newName = d.optString("name"); renaming = true },
                        )
                        if (kind != "finder") androidx.compose.material3.DropdownMenuItem(
                            text = { Text(if (isMgr) "Remove manager" else "Make manager") },
                            onClick = {
                                menu = false
                                val who = d.optString("name").ifBlank { kindLabel(kind) }
                                confirm.ask(
                                    if (isMgr) "Take manager rights away from $who?"
                                    else "Make $who a manager? It can then see this screen, lock the network down and approve sign-ins.",
                                ) { r.run { Repo.setManager(id, did, !isMgr, d.optString("name")); tick++ } }
                            },
                        )
                        if (d.optBoolean("own_key") && !me) androidx.compose.material3.DropdownMenuItem(
                            text = { Text("Revoke its key (must pair again)") },
                            onClick = {
                                menu = false
                                val who = d.optString("name").ifBlank { kindLabel(kind) }
                                confirm.ask("Cut $who off now? Its key stops working at once; to use it again, pair it with new words.") {
                                    r.run { Repo.revokeKey(id, did); tick++ }
                                }
                            },
                        )
                        androidx.compose.material3.DropdownMenuItem(text = { Text(if (d.optBoolean("own_key")) "Forget + revoke its key" else "Forget (re-appears if it connects again)") }, onClick = {
                            menu = false; r.run { Repo.forgetSeen(id, did); tick++ }
                        })
                    }
                }
            }
        }

        // ---- pens
        val pens = s.list("pens")
        val penSessions = s.list("pen_sessions")
        if (pens.isNotEmpty()) {
            SectionTitle("Pens (${pens.size})")
            pens.forEach { p ->
                val sess = penSessions.firstOrNull { it.optString("fp") == p.optString("fp") }
                Card(Modifier.fillMaxWidth()) {
                    Row(Modifier.padding(16.dp), verticalAlignment = Alignment.CenterVertically) {
                        IconText("🖊", style = MaterialTheme.typography.titleLarge)
                        Column(Modifier.weight(1f).padding(start = 12.dp)) {
                            Row(verticalAlignment = Alignment.CenterVertically) {
                                Dot(if (sess != null) Good else MaterialTheme.colorScheme.outline, 8)
                                Text("  " + p.optString("name"), fontWeight = FontWeight.SemiBold)
                            }
                            Hint(when {
                                p.optBoolean("disabled") -> "disabled"
                                sess != null -> "in use · ${sess.optString("level")} · ${sess.optInt("left") / 60} min left"
                                else -> "last used " + ago(p.optLong("last"))
                            })
                        }
                    }
                }
            }
        }

        // ---- live streams (long-lived connections) — only when there are any
        val conns = s.list("connections")
        if (conns.isNotEmpty()) {
            SectionTitle("Live streams (${conns.size})")
            conns.forEach { c ->
                GlassListItem(headlineContent = { Text(c.optString("name").ifBlank { c.optString("ip") }) },
                    supportingContent = { Text(c.optString("ip") + " · since " + ago(c.optLong("started"))) },
                    trailingContent = { TextButton(onClick = { r.run { Repo.killConnection(id, c.optString("cid")); tick++ } }) { Text("End") } })
            }
        }

        // ---- security log
        val log = s.list("log")
        if (log.isNotEmpty()) {
            SectionTitle("Security log")
            (if (showAllLog) log else log.take(6)).forEach { e ->
                Row(Modifier.fillMaxWidth().padding(vertical = 2.dp)) {
                    Text(ago(e.optLong("t")), style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant, modifier = Modifier.padding(end = 8.dp))
                    Text(e.optString("k") + (e.optString("name").ifBlank { null }?.let { " · $it" } ?: "") +
                        (e.optString("x").ifBlank { null }?.let { " — $it" } ?: ""),
                        style = MaterialTheme.typography.bodySmall)
                }
            }
            if (log.size > 6) TextButton(onClick = { showAllLog = !showAllLog }) { Text(if (showAllLog) "Show less" else "Show all ${log.size}") }
        }
        r.error?.let { ErrorFix(it) }
    }

    if (liftOpen) {
        var code by remember { mutableStateOf("") }
        AlertDialog(
            onDismissRequest = { liftOpen = false },
            title = { Text("Lift lockdown") },
            text = { OutlinedTextField(code, { code = it }, singleLine = true, label = { Text("Master control code") },
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number)) },
            confirmButton = { TextButton(onClick = {
                liftOpen = false; r.run { Repo.lockdownLift(id, code.filter { it.isDigit() }); tick++ }
            }) { Text("Lift") } },
            dismissButton = { TextButton(onClick = { liftOpen = false }) { Text("Cancel") } },
        )
    }
}

// ---------------------------------------------------------------------------- manager: the PC's passwords

/**
 * New web UI and pen home passwords, sent inside the encrypted channel. The server keeps only a
 * salted key; the old password stops working at once and its browsers / pens are signed out.
 */
@Composable
fun PasswordsScreen(id: String, nav: NavHostController) {
    val r = rememberRunner()
    val confirm = rememberConfirm()
    var st by keptState<JSONObject?>("Admin.PasswordsScreen.st:$id", null)
    var tick by remember { mutableIntStateOf(0) }
    var editing by remember { mutableStateOf<String?>(null) }  // "web" | "pen"
    var done by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(id, tick) { r.run { st = Repo.passwordsState(id) } }

    AdminScaffold("Passwords", nav) {
        val s = st
        if (s == null) { Hint(r.error ?: "Loading…"); return@AdminScaffold }
        done?.let { Text(it, color = Good, style = MaterialTheme.typography.bodySmall) }
        SectionTitle("Web UI (browser)")
        Hint(if (s.optBoolean("web")) "On (username ${s.optString("web_user")}). Signing in from a browser needs the username, this password and your approval here."
             else "Off. Set a password to use this PC from any browser through the tunnel.")
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Button(onClick = { editing = "web" }) { Text(if (s.optBoolean("web")) "New password" else "Turn on") }
            if (s.optBoolean("web")) OutlinedButton(onClick = {
                confirm.ask("Turn the web UI off? Every browser is signed out.") {
                    r.run { Repo.setServerPassword(id, "web", ""); done = "Web UI turned off."; tick++ }
                }
            }) { Text("Turn off") }
        }
        SectionTitle("Pen home password")
        Hint(if (s.optBoolean("pen")) "Set. Pens connected with the old one must connect again."
             else "Not set — the pen can't connect until it is.")
        Button(onClick = { editing = "pen" }) { Text(if (s.optBoolean("pen")) "New password" else "Set password") }
        SectionTitle("Account passwords")
        Hint("Each account's password is changed in Accounts.")
        OutlinedButton(onClick = { nav.navigate("accounts/" + android.net.Uri.encode(id)) }) { Text("Open Accounts") }
        SectionTitle("Master control code")
        Hint(if (s.optBoolean("master")) "Set. It lifts lockdown and is never shown again. A new one can only be made on the PC " +
                 "(agent.py passwords), so a lost phone can't change it."
             else "Not set yet — run agent.py passwords on the PC.")
        r.error?.let { ErrorFix(it) }
    }

    editing?.let { which ->
        var pw by remember(which) { mutableStateOf("") }
        var again by remember(which) { mutableStateOf("") }
        var user by remember(which) { mutableStateOf(st?.optString("web_user").orEmpty().ifBlank { "admin" }) }
        val ok = pw.length >= 8 && pw == again && (which != "web" || user.isNotBlank())
        AlertDialog(
            onDismissRequest = { editing = null },
            title = { Text(if (which == "web") "Web UI password" else "Pen home password") },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    if (which == "web") OutlinedTextField(user, { user = it }, singleLine = true, label = { Text("Username for the browser sign-in") })
                    OutlinedTextField(pw, { pw = it }, singleLine = true, label = { Text("New password (8+ characters)") },
                        visualTransformation = androidx.compose.ui.text.input.PasswordVisualTransformation(),
                        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password))
                    OutlinedTextField(again, { again = it }, singleLine = true, label = { Text("Repeat it") },
                        isError = again.isNotEmpty() && again != pw,
                        visualTransformation = androidx.compose.ui.text.input.PasswordVisualTransformation(),
                        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password))
                }
            },
            confirmButton = { TextButton(enabled = ok, onClick = {
                editing = null
                r.run {
                    Repo.setServerPassword(id, which, pw, if (which == "web") user else "")
                    done = if (which == "web") "Web UI password changed — browsers using the old one are signed out."
                           else "Pen home password changed."
                    tick++
                }
            }) { Text("Save") } },
            dismissButton = { TextButton(onClick = { editing = null }) { Text("Cancel") } },
        )
    }
}

// ---------------------------------------------------------------------------- manager: logs

/** The newest lines of the agent's log and the security log (the server masks every secret first). */
@Composable
fun LogsScreen(id: String, nav: NavHostController) {
    val r = rememberRunner()
    val ctx = androidx.compose.ui.platform.LocalContext.current
    var data by keptState<JSONObject?>("Admin.LogsScreen.data:$id", null)
    var which by remember { mutableStateOf("agent") }
    var filter by remember { mutableStateOf("") }
    var tick by remember { mutableIntStateOf(0) }
    LaunchedEffect(id, tick) { r.run { data = Repo.managerLogs(id, 300) } }
    val lines: List<String> = remember(data, which, filter) { data?.let { d ->
        val clock = java.text.SimpleDateFormat("MM-dd HH:mm:ss", java.util.Locale.getDefault())
        if (which == "agent") d.optJSONArray("agent").let { a -> (0 until (a?.length() ?: 0)).map { a!!.optString(it) } }
        else d.list("security").map { e ->
            clock.format(java.util.Date(e.optLong("t") * 1000)) +
                "  ${e.optString("k")}  ${e.optString("x")}" + e.optString("name").takeIf { it.isNotBlank() }?.let { "  ($it)" }.orEmpty()
        }
    }.orEmpty().filter { filter.isBlank() || Fuzzy.matches(filter, it) } }

    AdminScaffold("Logs", nav) {
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
            androidx.compose.material3.FilterChip(which == "agent", { which = "agent" }, { Text("Agent") })
            androidx.compose.material3.FilterChip(which == "security", { which = "security" }, { Text("Security") })
            TextButton(onClick = { tick++ }) { Text("↻") }
            TextButton(enabled = lines.isNotEmpty(), onClick = {
                val send = android.content.Intent(android.content.Intent.ACTION_SEND).setType("text/plain")
                    .putExtra(android.content.Intent.EXTRA_SUBJECT, "Homelab $which log")
                    .putExtra(android.content.Intent.EXTRA_TEXT, lines.joinToString("\n"))
                ctx.startActivity(android.content.Intent.createChooser(send, "Share the log"))
            }) { Text("Share") }
        }
        SearchField(filter, { filter = it }, singleLine = true, label = { Text("Filter") }, modifier = Modifier.fillMaxWidth())
        data?.optString("source")?.takeIf { which == "agent" && it.isNotBlank() }?.let { Hint("From $it · secrets are hidden as •••") }
        if (data == null) Hint(r.error ?: "Loading…")
        else if (lines.isEmpty()) Hint(if (filter.isBlank()) "Nothing in this log yet." else "No line matches.")
        // newest last, like the file
        lines.takeLast(300).forEach { Text(it, fontFamily = FontFamily.Monospace, fontSize = 11.sp, softWrap = true) }
        r.error?.let { ErrorFix(it) }
    }
}

// ---------------------------------------------------------------------------- manager: pair a new device

/**
 * Fresh pairing words, to add a phone or watch without going to the PC. They are single use and
 * valid 10 minutes; the new device never receives them, it derives its key from them.
 */
@Composable
fun PairWordsScreen(id: String, nav: NavHostController) {
    val r = rememberRunner()
    var words by remember { mutableStateOf<String?>(null) }
    var until by remember { mutableStateOf(0L) }
    var left by remember { mutableStateOf(0L) }
    var tick by remember { mutableIntStateOf(0) }
    // 2026-12-17: "Handheld" = an 8-digit code typed on the R36H / Retroid's number pad (Homelab Retro)
    var handheld by remember { mutableStateOf(false) }
    LaunchedEffect(id, tick, handheld) {
        words = null
        r.run {
            val res = Repo.pairingWords(id, if (handheld) 8 else 0)
            words = res?.optString("words")?.takeIf { it.isNotBlank() }
            until = System.currentTimeMillis() + (res?.optLong("minutes", 10) ?: 10) * 60_000
        }
    }
    LaunchedEffect(until) {
        while (true) {
            left = ((until - System.currentTimeMillis()) / 1000).coerceAtLeast(0)
            if (left == 0L) break
            kotlinx.coroutines.delay(1000)
        }
    }

    AdminScaffold("Pair a new device", nav) {
        val w = words
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            FilterChip(!handheld, { handheld = false }, label = { Text("Phone or watch") })
            FilterChip(handheld, { handheld = true }, label = { Text("Retro handheld") })
        }
        when {
            w == null -> Hint(r.error ?: if (handheld) "Getting a code…" else "Getting words…")
            left == 0L -> Hint("This has expired or was cancelled. Get a new one to pair a device.")
            handheld -> {
                Hint("On the handheld: Ports → Homelab Retro → type this code with the number pad. One use, 10 minutes.")
                Card(Modifier.fillMaxWidth()) {
                    Column(Modifier.fillMaxWidth().padding(24.dp), horizontalAlignment = Alignment.CenterHorizontally) {
                        Text(w.chunked(4).joinToString("  "), style = MaterialTheme.typography.displaySmall,
                            fontWeight = FontWeight.Bold, fontFamily = FontFamily.Monospace)
                    }
                }
                Hint("Valid for ${left / 60}:${(left % 60).toString().padStart(2, '0')} more")
            }
            else -> {
                Hint("On the new phone or watch: Homelab → Add server → pick this PC → enter these words.")
                val ctx = LocalContext.current
                val clip = LocalClipboardManager.current
                Card(Modifier.fillMaxWidth().clickable {
                    clip.setText(androidx.compose.ui.text.AnnotatedString(w))
                    android.widget.Toast.makeText(ctx, "Words copied", android.widget.Toast.LENGTH_SHORT).show()
                }) {
                    Column(Modifier.fillMaxWidth().padding(20.dp), horizontalAlignment = Alignment.CenterHorizontally,
                        verticalArrangement = Arrangement.spacedBy(6.dp)) {
                        w.split(" ").forEach {
                            Text(it, style = MaterialTheme.typography.headlineMedium, fontWeight = FontWeight.Bold)
                        }
                    }
                }
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    Button(onClick = {
                        clip.setText(androidx.compose.ui.text.AnnotatedString(w))
                        android.widget.Toast.makeText(ctx, "Words copied", android.widget.Toast.LENGTH_SHORT).show()
                    }) { Text("Copy words") }
                    OutlinedButton(onClick = {
                        val url = Repo.server(id)?.url?.takeIf { it.isNotBlank() }
                        val text = (if (url != null) "Server: $url\n" else "") + "Pairing words: $w"
                        ctx.startActivity(android.content.Intent.createChooser(android.content.Intent(android.content.Intent.ACTION_SEND)
                            .setType("text/plain").putExtra(android.content.Intent.EXTRA_TEXT, text), "Send the words").addFlags(android.content.Intent.FLAG_ACTIVITY_NEW_TASK))
                    }) { Text("Send…") }
                }
                Hint("Tap the words to copy them. “Send…” shares the server address with the words, for adding by address.")
                Hint("Valid for %d:%02d more · they work once".format(left / 60, left % 60))
            }
        }
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Button(onClick = { tick++ }) { Text("New words") }
            if (w != null && left > 0) OutlinedButton(onClick = {
                r.run { Repo.pairingCancel(id); until = 0L; left = 0L }
            }) { Text("Cancel") }
        }
        Hint("New words replace any shown before, also on the PC. Only manager devices can see them.")
        r.error?.let { ErrorFix(it) }
    }
}

// ---------------------------------------------------------------------------- manager: every profile's cloud

/**
 * Read-only view of every profile's cloud. "Together" is one tree whose top level is each profile;
 * tapping a profile chip shows just that profile's cloud. Files can be downloaded, never changed.
 */
@Composable
fun AllCloudsScreen(id: String, nav: NavHostController) {
    val r = rememberRunner()
    val ctx = androidx.compose.ui.platform.LocalContext.current
    var profiles by remember { mutableStateOf<List<String>>(emptyList()) }
    var usage by remember { mutableStateOf<Map<String, Pair<Long, Long>>>(emptyMap()) }
    var path by remember { mutableStateOf("") }   // "" = all profiles; else "<profile>/<rel>"
    var entries by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var bytes by remember { mutableStateOf<ByteArray?>(null) }
    val save = androidx.activity.compose.rememberLauncherForActivityResult(
        androidx.activity.result.contract.ActivityResultContracts.CreateDocument("*/*")) { uri ->
        val b = bytes ?: return@rememberLauncherForActivityResult
        bytes = null
        if (uri != null) r.run {
            kotlinx.coroutines.withContext(kotlinx.coroutines.Dispatchers.IO) {
                (ctx.contentResolver.openOutputStream(uri) ?: throw java.io.IOException("The phone could not open that file")).use { it.write(b) }
            }
        }
    }

    LaunchedEffect(id) {
        r.run {
            profiles = Repo.managerProfiles(id)?.optJSONArray("profiles").objects().map { it.optString("name") }
            usage = profiles.associateWith { p ->
                runCatching { Repo.managerCloudList(id, p, "") }.getOrNull()
                    .let { (it?.optLong("used") ?: 0L) to (it?.optLong("quota") ?: 0L) }
            }
        }
    }
    val profile = path.substringBefore('/')
    val rel = path.substringAfter('/', "")
    LaunchedEffect(path) {
        if (path.isNotBlank()) r.run {
            val asked = path
            val got = Repo.managerCloudList(id, profile, rel)?.optJSONArray("entries").objects()
            if (path == asked) entries = got   // a slow older folder must not land in the one open now
        }
    }

    AdminScaffold("All clouds", nav) {
        Hint("Read-only: you can look and download, but only each profile can change its own files.")
        androidx.compose.foundation.lazy.LazyRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            item { androidx.compose.material3.FilterChip(selected = path.isBlank(), onClick = { path = "" }, label = { Text("Together") }) }
            items(profiles.size) { i ->
                val p = profiles[i]
                androidx.compose.material3.FilterChip(selected = profile == p && path.isNotBlank(), onClick = { path = p }, label = { Text(p) })
            }
        }
        if (path.isNotBlank()) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                TextButton(onClick = { path = if (rel.isBlank()) "" else "$profile/" + rel.substringBeforeLast('/', "") }) {
                    Text("⬆ Up")
                }
                IconText("☁ $profile/$rel", style = MaterialTheme.typography.labelMedium, maxLines = 1, overflow = TextOverflow.Ellipsis)
            }
        }
        if (path.isBlank()) {
            val total = usage.values.sumOf { it.first }
            Hint("${profiles.size} profiles · ${fmtBytes(total)} in total")
            if (profiles.isEmpty()) Hint(r.error ?: "No accounts yet.")
            OutlinedButton(onClick = { nav.navigate("accounts/" + android.net.Uri.encode(id)) }) { Text("Manage accounts") }
            profiles.forEach { p ->
                val (used, quota) = usage[p] ?: (0L to 0L)
                GlassListItem(
                    leadingContent = { IconText("👤", style = MaterialTheme.typography.titleLarge) },
                    headlineContent = { Text(p, fontWeight = FontWeight.SemiBold) },
                    supportingContent = { Text(fmtBytes(used) + if (quota > 0) " of ${fmtBytes(quota)}" else "") },
                    modifier = Modifier.clickable { path = p },
                )
            }
        } else {
            if (entries.isEmpty()) Hint(if (r.busy) "Loading…" else "Empty folder")
            entries.forEach { e ->
                val isDir = e.optBoolean("dir")
                val name = e.optString("name")
                val child = (if (rel.isBlank()) "" else "$rel/") + name
                GlassListItem(
                    leadingContent = { IconText(if (isDir) "📁" else "📄") },
                    headlineContent = { Text(name, maxLines = 1, overflow = TextOverflow.Ellipsis) },
                    supportingContent = { Text(if (isDir) "folder" else fmtBytes(e.optLong("size"))) },
                    trailingContent = {
                        if (!isDir) TextButton(onClick = {
                            r.run { bytes = Repo.managerCloudRead(id, profile, child); save.launch(name) }
                        }) { Text("Save") }
                    },
                    modifier = Modifier.clickable { if (isDir) path = "$profile/$child" },
                )
            }
        }
        r.error?.let { ErrorFix(it) }
    }
}
