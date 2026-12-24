package dev.homelab.phone

import androidx.compose.foundation.layout.width


import android.net.Uri
import android.widget.Toast
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Settings
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import kotlinx.coroutines.launch
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import kotlinx.coroutines.delay
import org.json.JSONObject

/*
 * The Server tab (2.60, owner: "the old server screen is old, not good and out of place: fix it, remodel the app").
 * One place per server with six sections in a single chip row:
 *   Status   - approvals, alerts, meters, power, trends, drives/backups/services, file health and the other reports
 *   Network  - internet check, speed test, devices on the network
 *   Run      - actions, schedules, containers (and game streaming, only when the server reports Sunshine)
 *   Apps     - the Docker services (AdGuard, Immich, Paperless, qBittorrent, Ollama…), torrent downloads, web apps
 *   Claude   - a Claude Code session in the SSH terminal (new, or resume the main one)
 *   Admin    - manager, ad blocking, connection, rename/forget, the leftover Tools
 * The old Command hub and server screen both lead here.
 */

private val P get() = ThemeState.palette

/** The tmux commands the Claude page types into the terminal. Always inside tmux (survives the phone leaving, a
 *  second tap re-attaches) and with Remote Control on, so the Claude app can pick the session up too. */
// 2.88: Claude runs as a background service on the server (claude-bg@<name>.service, its own tmux - see ~/.local/bin/cbg),
// so it keeps working after the app closes, the connection drops or the Homelab agent restarts. Detach: Ctrl+B then D.
const val CLAUDE_NEW = "~/.local/bin/cbg new"
const val CLAUDE_RESUME = "~/.local/bin/cbg last"
const val CLAUDE_STAYS = "Claude keeps running on the server; open it again here or in the Claude app."

/** Old "server/{id}?tab=N" numbers (notifications, quick actions, Base) to the page that shows it now. */
private fun pageOf(tab: Int): String = when (tab) {
    5 -> "system"; 6 -> "network"; 7 -> "actions"; 8 -> "schedules"; 3 -> "containers"; 4 -> "apps"; 2 -> "game"
    9 -> "processes"; 10 -> "claude"; else -> "status"
}

private val PAGE_TITLE = mapOf("status" to "Overview", "system" to "System", "network" to "Network", "actions" to "Actions",
    "schedules" to "Schedule", "containers" to "Containers", "apps" to "Apps & services", "game" to "Game streaming",
    "claude" to "Claude", "admin" to "Admin", "processes" to "Processes", "run" to "Run")

/**
 * The Server tab (2.61, owner: "keep the server tab, just add another tab at the bottom so there are 5 ... with a good
 * setup like the rest of the app"). Laid out like Library and Command: a status panel, two-column tiles that each open
 * a full page (Status, Network, Run, Apps & services, Claude, Admin; Game only with Sunshine), the server's own report
 * panels as rows, and a tools row. Command is unchanged from before 2.60.
 */
@Composable
fun ServerHubScreen(nav: NavHostController) {
    val servers by Repo.servers.collectAsState()
    val links by Repo.links.collectAsState()
    val ovs by Repo.overviews.collectAsState()
    val routes by Repo.api.routes.collectAsState()
    val missing by Features.missing.collectAsState()
    val ctx = LocalContext.current
    val r = rememberRunner()
    val s = Focus.resolve(servers, links)
    PageRefresh(Focus.resolve(servers, links)?.id) { Column(Modifier.fillMaxSize()) {
        HlHeader("Homelab // Server", "", lead = s?.let { sv -> { ServerPicker(servers, sv, inline = true) } })
        if (s == null) { NoServerYet { nav.navigate("add") }; return@Column }   // 2026-12-08: pill in the header row
        val id = s.id
        val enc = Uri.encode(id)
        val ov = ovs[id]
        val online = links[id]?.online == true
        val gone = missing[id] ?: emptySet()
        fun page(p: String) = nav.navigate("srv/$enc/$p")
        var isManager by remember(id) { mutableStateOf(ManagerCache.get(id)) }
        LaunchedEffect(id, online) {
            if (!online) return@LaunchedEffect
            runCatching { isManager = Repo.managerState(id)?.optBoolean("is_manager") == true }
            runCatching { Features.probe(id, "files") { Repo.filesRoots(id) } }
            runCatching { Features.probe(id, "torrents") { Repo.torrentSettings(id) } }
        }
        AlertHides.hidden.collectAsState().value
        Column(Modifier.weight(1f).verticalScroll(hubScroll("serverhub")).padding(horizontal = 16.dp).padding(bottom = 16.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp)) {
            if (!online) Panel(onClick = { page("status") }) {   // offline: how to get it back (online: the boxes are enough)
                PanelHead(s.name, "○ Offline", Bad)
                Lbl(links[id]?.error ?: "Not reachable", mono = true)
                Spacer(Modifier.height(6.dp))
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    HlButton(if (r.busy) "Reconnecting…" else "Reconnect", fill = true, enabled = !r.busy) {
                        r.run { Toast.makeText(ctx, Repo.reconnect(id), Toast.LENGTH_LONG).show() }
                    }
                    if (s.mac.isNotBlank()) HlButton("Wake up") { r.run { r.error = Lan.wake(ctx, s) } }
                }
            }
            r.error?.let { ErrorFix(it) }
            // 2026-12-13 (owner: "make sure the phone can work completely by itself as a standalone server"): "This phone"
            // has no Docker, logs, accounts or services to manage - it gets its own panel instead of server tiles that
            // could only fail.
            if (PhoneOnly.isPhone(id)) { PhoneServerPanel(nav); return@Column }
            FeatureSearch(s, nav, isManager)
            ServerMenu(s, nav, isManager)
        }
    }
    }  // PageRefresh
}

/** Run: the three kinds of things the server runs, as tiles. */
@Composable
private fun RunPage(id: String, nav: NavHostController) {
    val enc = Uri.encode(id)
    Column(Modifier.verticalScroll(rememberScrollState()).padding(horizontal = 16.dp).padding(bottom = 16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        BigTiles(listOf(
            Triple(Ico.BOLT, "Actions" to "Run a saved command, see recent jobs") { nav.navigate("srv/$enc/actions") },
            Triple(Ico.CLOCK, "Schedule" to "Actions that run by themselves") { nav.navigate("srv/$enc/schedules") },
            Triple(Ico.BOX, "Containers" to "Docker: start, stop, logs") { nav.navigate("srv/$enc/containers") },
            Triple(Ico.MODULES, "Modules" to "Home Assistant, cameras, add-ons") { nav.navigate("modules/$enc") },
        ))
    }
}

/** "server/{id}?tab=N" (Base cards, alerts, notifications, quick actions): the page that tab became. */
@Composable
fun ServerScreen(id: String, nav: NavHostController, startTab: Int = 0) = ServerPage(id, pageOf(startTab), nav)

/** One section of a server, full page with a back arrow ("srv/{id}/{page}"). */
@Composable
fun ServerPage(id: String, page: String, nav: NavHostController) {
    val servers by Repo.servers.collectAsState()
    val s = servers.firstOrNull { it.id == id } ?: return
    val ovs by Repo.overviews.collectAsState()
    val ov = ovs[id]
    val confirm = rememberConfirm()
    DisposableEffect(id) {
        Repo.openServer = id
        Focus.id = id
        Repo.kick(id)
        onDispose { if (Repo.openServer == id) Repo.openServer = null }
    }
    var isManager by remember(id) { mutableStateOf(ManagerCache.get(id)) }
    LaunchedEffect(id, ov != null) { runCatching { isManager = Repo.managerState(id)?.optBoolean("is_manager") == true } }
    Column(Modifier.fillMaxSize()) {
        HlBackHeader(PAGE_TITLE[page] ?: "Server", { nav.popBackStack() }, kicker = "Server // " + s.name)
        val needsOv = page in setOf("status", "system", "network", "actions", "schedules", "containers", "game")
        if (needsOv && ov == null) { Offline(s); return@Column }
        when (page) {
            "status" -> StatusSection(s, ov, nav)
            "system" -> {
                val r = rememberRunner()
                var logUnit by remember { mutableStateOf<String?>(null) }
                LazyColumn(contentPadding = PaddingValues(14.dp, 4.dp, 14.dp, 16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    item(key = "power") { PowerCard(id) }   // 2026-12-06 (P7) power use over the day
                    systemItems(id, ov!!, confirm, r, logUnit) { logUnit = it }
                }
            }
            "network" -> NetworkTab(id)
            "actions" -> ActionsTab(id, ov!!, nav, confirm)
            "schedules" -> SchedulesTab(id)
            "containers" -> ContainersTab(id, ov!!, nav)
            "game" -> GameNightTab(id, s, ov!!)
            "apps" -> AppsSection(s, ov, nav, isManager)
            "claude" -> ClaudeSection(s, nav)
            "processes" -> ProcessesTab(id, confirm)
            "run" -> RunPage(id, nav)
            else -> AdminSection(s, nav, isManager)
        }
    }
}

@Composable
private fun Offline(s: Server) {
    val links by Repo.links.collectAsState()
    val r = rememberRunner()
    val ctx = LocalContext.current
    Column(Modifier.padding(16.dp)) {
        Panel {
            PanelHead(s.name, if (links[s.id] == null) "… Connecting" else "○ Offline", if (links[s.id] == null) Warn else Bad, small = true)
            Lbl(links[s.id]?.error ?: "Not connected", mono = true)
            Spacer(Modifier.height(8.dp))
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                HlButton(if (r.busy) "Reconnecting…" else "Reconnect", fill = true, enabled = !r.busy) {
                    r.run { Toast.makeText(ctx, Repo.reconnect(s.id), Toast.LENGTH_LONG).show() }
                }
                if (s.mac.isNotBlank()) HlButton("Wake up") { r.run { r.error = Lan.wake(ctx, s) } }
            }
            r.error?.let { ErrorFix(it) }
        }
    }
}

// ---------------------------------------------------------------------------- Status

@Composable
private fun StatusSection(s: Server, ov: Overview?, nav: NavHostController) {
    if (ov == null) { Offline(s); return }
    val id = s.id
    val ctx = LocalContext.current
    val r = rememberRunner()
    val confirm = rememberConfirm()
    val routes by Repo.api.routes.collectAsState()
    val links by Repo.links.collectAsState()
    val online = links.isOnline(id)
    var history by remember(id) { mutableStateOf<History?>(null) }
    var chatWait by remember(id) { mutableStateOf<List<JSONObject>>(emptyList()) }
    var wakeMsg by remember(id) { mutableStateOf<String?>(null) }
    AlertHides.hidden.collectAsState().value
    LaunchedEffect(id) { while (true) { runCatching { history = Repo.history(id) }; delay(30_000) } }
    LaunchedEffect(id) { while (true) { runCatching { chatWait = Repo.chatWaiting(id) }; delay(8_000) } }
    LazyColumn(contentPadding = PaddingValues(14.dp, 4.dp, 14.dp, 16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        item(key = "orbit") { OrbitHealth(ov) }   // 2026-12-06 (idea 7, owner pick)
        item(key = "power-use") { PowerStrip(id, Modifier.padding(horizontal = 4.dp, vertical = 2.dp)) }   // 2026-12-08 owner: power on the overview
        itemsSafe(ov.pendingAccess, key = { "pa" + it.aid }) { a ->
            AlertStrip(if (a.aid.startsWith("web:")) "◆ Web sign-in" else if (a.aid.startsWith("desk:")) "◆ Desktop app" else if (a.aid.startsWith("drop:")) "◆ File received" else if (a.aid.startsWith("linkblk:")) "◆ Receive link paused" else "◆ Pen",
                a.text, P.acc2, content = {
                    Lbl("Allow only if this is you connecting now.")
                    Spacer(Modifier.height(6.dp))
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        HlButton("Deny", color = Bad) { r.run { Repo.approveAccess(id, a.aid, false); Repo.kick(id) } }
                        HlButton("Allow", fill = true) { r.run { Repo.approveAccess(id, a.aid, true); Repo.kick(id) } }
                    }
                })
        }
        itemsSafe(chatWait, key = { "cw" + it.optString("who") }) { w ->
            AlertStrip("◆ Claude for ${w.optString("who")}", w.optString("x"), P.acc2, content = {
                Spacer(Modifier.height(6.dp))
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    HlButton("Deny", color = Bad) { r.run { Repo.chatDecide(id, w.optString("who"), false); chatWait = chatWait - w } }
                    HlButton("Allow", fill = true) { r.run { Repo.chatDecide(id, w.optString("who"), true); chatWait = chatWait - w } }
                }
            })
        }
        items(AlertHides.visible(id, ov.alerts), key = { "al" + it.id }) { a -> SwipeAlert(id, a, nav = nav) }
        item(key = "hiddenal") { HiddenAlertsLink(id, ov.dismissed) }
        item(key = "meters") {
            Panel {
                // 2026-12-20: connected, but the numbers stopped coming: say how old they are
                val old = Repo.overviewAge(id).takeIf { online && it > 0 && System.currentTimeMillis() - it > 180_000 }
                PanelHead(s.name, if (old != null) "○ Old numbers" else if (online) "● Online" else "○ Offline", if (old != null) Warn else if (online) Good else Bad)
                Lbl(if (old != null) "last known ${agoShort(old)} ago" else if (online) listOfNotNull("via ${routes[id] ?: "…"}", "up ${uptimeLabel(ov.uptime)}", ov.temp?.let { "$it °C" },
                    "↓ ${rateLabel(ov.rx)}", "↑ ${rateLabel(ov.tx)}").joinToString(" · ") else {
                    val age = Repo.overviewAge(id)
                    "not reachable" + if (age > 0) " · last known ${agoShort(age)} ago" else ""
                }, mono = true)
                if (!online) {
                    Spacer(Modifier.height(8.dp))
                    AgentWakeButton(s, r) { wakeMsg = it }
                    wakeMsg?.let { Lbl(it, color = Good) }
                    r.error?.let { Lbl(it, color = Bad) }
                }
                Spacer(Modifier.height(4.dp))
                Meter("CPU", ov.cpu, "${ov.cpu}% · load ${ov.load.joinToString(" ")}")
                Meter("Memory", ov.mem)
                ov.disks.forEach { d -> Meter(d.label + (if (d.total > 0) " · ${bytesLabel(d.total)}" else ""), d.percent) }
                ov.gpu?.let { g -> Meter("GPU", g.optInt("u"), "${g.optInt("u")}% · ${g.optInt("mu")}/${g.optInt("mt")} MB · ${g.optInt("t")} °C") }
            }
        }
        item(key = "power") {
            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                HlButton("Sleep", Modifier.weight(1f)) { confirm.ask("Put ${s.name} to sleep?") { r.run { Repo.power(id, "sleep") } } }
                HlButton("Restart", Modifier.weight(1f)) { confirm.ask("Restart ${s.name}?") { r.run { Repo.power(id, "restart") } } }
                HlButton("Shut down", Modifier.weight(1f), color = Bad) { confirm.ask("Shut down ${s.name}?") { r.run { Repo.power(id, "shutdown") } } }
            }
            r.error?.let { ErrorFix(it) }
        }
        history?.let { h ->
            item(key = "h1") { LineChart("CPU & RAM", listOf(h.cpu to MaterialTheme.colorScheme.primary, h.mem to Warn), max = 100f, label = "CPU ━  RAM ━") }
            item(key = "h2") { LineChart("Network", listOf(h.rx to Good, h.tx to MaterialTheme.colorScheme.tertiary), label = "peak ↓ ${rateLabel(h.rx.maxOrNull() ?: 0)}") }
            if (h.temp.any { it > 0 }) item(key = "h3") { LineChart("Temperature", listOf(h.temp to Bad), label = "max ${h.temp.maxOrNull()} °C") }
        }
        // 2026-11-22: Overview is status only. Those reports are tiles on Health / Server settings now.
    }
}

@Composable
fun ProcessesScreen(id: String, nav: NavHostController) {
    val confirm = rememberConfirm()
    Column(Modifier.fillMaxSize()) {
        HlBackHeader("Processes", { nav.popBackStack() }, kicker = "Server // Status")
        ProcessesTab(id, confirm)
    }
}

// ---------------------------------------------------------------------------- Apps & services

/** What we know how to open for a service (by its id or name). */
private fun serviceLink(svc: JSONObject): Pair<String, String>? {
    val key = (svc.optString("id") + " " + svc.optString("name")).lowercase()
    return when {
        "immich" in key -> "People" to "gallery-people"
        "qbit" in key || "torrent" in key -> "Downloads" to "downloads"
        "paperless" in key -> "Search documents" to "files"
        "ollama" in key -> "AI features" to "panel-ai"
        else -> null
    }
}

@Composable
private fun AppsSection(s: Server, ov: Overview?, nav: NavHostController, isManager: Boolean) {
    val id = s.id
    val ctx = LocalContext.current
    val enc = Uri.encode(id)
    var services by remember(id) { mutableStateOf<List<JSONObject>?>(null) }
    var tick by remember { mutableIntStateOf(0) }
    LaunchedEffect(id, tick) {
        runCatching { Features.probe(id, "services") { Repo.servicesList(id) } }.getOrNull()?.let { services = rowsIn(it, "services", "items") }
        if (Features.has(id, "torrents")) runCatching { Features.probe(id, "torrents") { Repo.torrentSettings(id) } }
    }
    fun go(where: String) = when (where) {
        "gallery-people" -> nav.navigate("people/$enc")
        "downloads" -> nav.navigate("downloads/$enc")
        "files" -> nav.navigate("files/$enc")
        "panel-ai" -> nav.navigate("panel/$enc/ai")
        else -> {}
    }
    LazyColumn(contentPadding = PaddingValues(14.dp, 4.dp, 14.dp, 16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        item(key = "tiles") {
            val docs = rememberPanels(id).orEmpty().any { it.optString("id") == "documents" }
            BigTiles(buildList {
                if (isManager && Features.has(id, "torrents")) add(Triple(Ico.DOWNLOAD, "Downloads" to "Torrents: pause, resume, seeding") { go("downloads") })
                if (isManager && Features.has(id, "immich")) add(Triple(Ico.PHOTO, "People" to "Name the faces Immich found") { go("gallery-people") })
                if (docs) add(Triple(Ico.NOTES, "Documents" to "Paperless: search inside documents") { nav.navigate("panel/$enc/documents") })
                if (isManager) add(Triple(Ico.CHIP, "AI" to "Local AI features and Ollama") { go("panel-ai") })
            })
        }
        services?.let { list ->
            item(key = "svch") { GroupLbl("Services (${list.count { it.optBoolean("up") }}/${list.size} up)") }
            itemsSafe(list, key = { "svc" + it.optString("id") + it.optString("name") }) { svc ->
                val up = svc.optBoolean("up")
                Panel {
                    PanelHead(svc.optString("name").ifBlank { svc.optString("id") }, if (up) "● Up" else "○ " + svc.optString("state").ifBlank { "Down" }, if (up) Good else Bad, small = true)
                    if (svc.optString("state").isNotBlank() && up) Lbl(svc.optString("state"), mono = true)
                    Row(horizontalArrangement = Arrangement.spacedBy(6.dp), modifier = Modifier.padding(top = 6.dp)) {
                        serviceLink(svc)?.let { (label, where) -> HlButton(label, small = true, fill = true) { go(where) } }
                        val url = svc.optString("url")
                        if (url.isNotBlank()) HlButton("Open web page", small = true) { openUrl(ctx, url) }
                    }
                }
            }
        }
        if (ov != null && ov.apps.isNotEmpty()) {
            item(key = "wah") { GroupLbl("Web apps") }
            itemsSafe(ov.apps, key = { "wa" + it.name }) { a ->
                ListRow(a.name, (if (a.ok) "Up · ${a.ms} ms" else "Not answering") + " · " + a.url, onClick = { openUrl(ctx, a.url) }) {
                    if (a.container.isNotBlank()) HlButton("Container", small = true) { nav.navigate("container/$enc/" + Uri.encode(a.container)) }
                }
            }
            item(key = "wan") { Lbl("Web apps open on the home Wi-Fi (local addresses).") }
        }
        // 2026-11-22: the "More" rows are gone - each has its tile (Modules: Server › Home; Screens, Other machines:
        // Machines; OpenCode, Model manager: AI; Get apps: Control).
    }
}

// ---------------------------------------------------------------------------- Claude

@Composable
private fun ClaudeSection(s: Server, nav: NavHostController) {
    val enc = Uri.encode(s.id)
    Column(Modifier.verticalScroll(rememberScrollState()).padding(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
        Panel {
            PanelHead("Claude Code", null)
            Text("Opens the SSH terminal on ${s.name} and starts Claude Code inside tmux, so it keeps running if the phone " +
                "disconnects. Come back with the same button to pick it up again.", fontSize = 13.sp)
            Spacer(Modifier.height(10.dp))
            HlButton("New Claude session", Modifier.fillMaxWidth(), fill = true) { nav.navigate("terminal/$enc?run=" + Uri.encode(CLAUDE_NEW)) }
            Spacer(Modifier.height(8.dp))
            HlButton("Resume the last session", Modifier.fillMaxWidth()) { nav.navigate("terminal/$enc?run=" + Uri.encode(CLAUDE_RESUME)) }
            Spacer(Modifier.height(8.dp))
            HlButton("Plain terminal", Modifier.fillMaxWidth()) { nav.navigate("terminal/$enc") }
        }
        // 2.90: recent conversations - each opens in the background mode (keeps running when the app closes)
        var recent by remember { mutableStateOf<List<org.json.JSONObject>>(emptyList()) }
        LaunchedEffect(s.id) { recent = runCatching { Repo.claudeSessions(s.id)?.optJSONArray("sessions").objects() }.getOrDefault(emptyList()) }
        if (recent.isNotEmpty()) {
            GroupLbl("Recent sessions")
            recent.forEach { c ->
                Panel(onClick = { nav.navigate("terminal/$enc?run=" + Uri.encode("~/.local/bin/cbg " + c.optString("id"))) }) {
                    PanelHead(c.optString("title"), if (c.optBoolean("running")) "● running" else agoShort(c.optLong("at")) + " ago",
                        if (c.optBoolean("running")) Good else ThemeState.palette.mute, small = true)
                    Lbl(c.optString("folder") + " · " + c.optString("id").take(8) +
                        if (c.optBoolean("running")) " · open elsewhere: resuming here runs it twice" else "", mono = true)
                }
            }
        }
        Lbl("Runs as a background service: closing the app or losing the connection does not stop it. On SSH: cbg new · cbg last · cbg ls", mono = true)
        Hint(CLAUDE_STAYS + " Closing the app, losing the connection or tapping Disconnect only drops the phone's link; " +
            "Remote Control is on, so the session also shows in the Claude app. The first time, the terminal asks to allow this phone's SSH key.")
    }
}

// ---------------------------------------------------------------------------- Admin

@Composable
private fun AdminSection(s: Server, nav: NavHostController, isManager: Boolean) {
    val id = s.id
    val enc = Uri.encode(id)
    val ctx = LocalContext.current
    val r = rememberRunner()
    val confirm = rememberConfirm()
    var editingTunnel by remember { mutableStateOf(false) }
    var editingTs by remember { mutableStateOf(false) }
    var renaming by remember { mutableStateOf(false) }
    var colouring by remember { mutableStateOf(false) }
    if (colouring) ServerAccentDialog(id, s.name) { colouring = false }
    if (editingTunnel) TunnelDialog(s) { editingTunnel = false }
    if (editingTs) TailscaleDialog(s) { editingTs = false }
    if (renaming) {
        var name by remember { mutableStateOf(s.name) }
        AlertDialog(onDismissRequest = { renaming = false }, title = { Text("Name on this phone") },
            text = { OutlinedTextField(name, { name = it }, singleLine = true) },
            confirmButton = { TextButton(onClick = { Repo.saveServer(s.copy(name = name)); renaming = false }) { Text("Save") } })
    }
    // 2026-11-22 (owner: "remove this settings wall"): power + one connection card. Devices and lockdown live in
    // Manager, Files in the Files tab, Tools under Health, Guides and app settings in Settings - no repeat rows here.
    Column(Modifier.verticalScroll(rememberScrollState()).padding(horizontal = 16.dp).padding(bottom = 16.dp),
        verticalArrangement = Arrangement.spacedBy(10.dp)) {
        GroupLbl("Power")
        PowerCard(s.id)   // 2026-12-08 (owner: "where is the power usage shown?"): here too, not only under System
        Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            HlButton("Wake", Modifier.weight(1f), fill = true) { r.run { r.error = Lan.wake(ctx, s) } }
            HlButton("Restart agent", Modifier.weight(1f)) {
                confirm.ask(restartAgentQuestion(ctx, s)) { r.run { Toast.makeText(ctx, Repo.restartAgent(id), Toast.LENGTH_LONG).show() } }
            }
            HlButton("Stop agent", Modifier.weight(1f), color = Bad) {
                confirm.ask("Stop the Homelab agent only? The PC stays on.") {
                    r.run { Toast.makeText(ctx, Repo.stopAgent(id), Toast.LENGTH_LONG).show() }
                }
            }
        }
        r.error?.let { ErrorFix(it) }
        GroupLbl("Connection")
        Panel {
            listOf("Home Wi-Fi" to s.lanUrl.ifBlank { "unknown" }, "Tunnel" to s.url.ifBlank { "none" },
                "Tailscale" to s.tsUrl.ifBlank { "not set up" }).forEach { (k, v) ->
                Row(Modifier.fillMaxWidth().padding(vertical = 3.dp)) {
                    Text(k, fontSize = 13.sp, color = ThemeState.palette.mute, modifier = Modifier.width(96.dp))
                    Text(v, fontSize = 13.sp, color = ThemeState.palette.text, maxLines = 1,
                        overflow = androidx.compose.ui.text.style.TextOverflow.Ellipsis, modifier = Modifier.weight(1f))
                }
            }
            Spacer(Modifier.height(6.dp))
            Row(Modifier.sideScroll(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                HlButton("Reconnect", small = true) { r.run { Toast.makeText(ctx, Repo.reconnect(id), Toast.LENGTH_LONG).show() } }
                HlButton("Change tunnel", small = true) { editingTunnel = true }
                HlButton("Set Tailscale tunnel", small = true) { editingTs = true }
                HlButton("Rename", small = true) { renaming = true }
                HlButton("Colour", small = true) { colouring = true }
                HlButton("Forget", small = true, color = Bad) {
                    confirm.ask("Forget ${s.name} on this phone?") { Repo.removeServer(id); Focus.id = null }
                }
            }
        }
    }
}


/** 2026-12-06 (P7, owner: "record wattage and power usage over the day"): now, today's curve, the last 7 days.
 *  Real sensors only (the server's CPU package, or a smart plug through Home Assistant); otherwise it says how to add one. */
@Composable
private fun PowerCard(id: String) {
    var p by remember(id) { mutableStateOf<org.json.JSONObject?>(null) }
    LaunchedEffect(id) { p = runCatching { Repo.metricsPower(id) }.getOrNull() }
    val d = p ?: return
    val P = ThemeState.palette
    Panel {
        PanelHead("Power", d.optString("source").ifBlank { "no sensor" }, if (d.isNull("now")) Warn else Good, small = true)
        d.optString("setup").takeIf { it.isNotBlank() }?.let { Lbl(it) }
        val days = d.optJSONArray("days").objects()
        if (!d.isNull("now")) {
            val today = days.firstOrNull()
            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                KvBox("Now", "${d.optDouble("now").toInt()} W", Modifier.weight(1f))
                KvBox("Today", today?.takeIf { !it.isNull("kwh") }?.let { "%.2f kWh".format(it.optDouble("kwh")) } ?: "–", Modifier.weight(1f))
                KvBox("Peak", today?.takeIf { !it.isNull("peak_w") }?.let { "${it.optDouble("peak_w").toInt()} W" } ?: "–", Modifier.weight(1f))
            }
            val w = d.optJSONObject("today")?.optJSONArray("watts")
            val pts = (0 until (w?.length() ?: 0)).mapNotNull { i -> if (w!!.isNull(i)) null else w.optDouble(i).toFloat() }
            if (pts.size > 2) {
                val acc = P.acc
                androidx.compose.foundation.Canvas(Modifier.fillMaxWidth().height(64.dp).padding(top = 6.dp)) {
                    val mx = (pts.maxOrNull() ?: 1f).coerceAtLeast(1f)
                    val path = androidx.compose.ui.graphics.Path()
                    pts.forEachIndexed { i, v ->
                        val x = size.width * i / (pts.size - 1); val y = size.height * (1f - v / mx)
                        if (i == 0) path.moveTo(x, y) else path.lineTo(x, y)
                    }
                    drawPath(path, acc, style = androidx.compose.ui.graphics.drawscope.Stroke(2.dp.toPx()))
                }
                Lbl("Today, midnight to now", mono = true)
            }
            days.drop(1).take(6).forEach { r ->
                if (!r.isNull("kwh")) Lbl("${r.optString("day")} · ${"%.2f".format(r.optDouble("kwh"))} kWh · avg ${r.optDouble("avg_w").toInt()} W" +
                    (if (r.has("eur")) " · €${r.optDouble("eur")}" else ""), mono = true)
            }
        }
    }
}

/** One shared reading of /v1/metrics/power per server, at most once a minute (Home and Status both show it). */
internal object PowerNow {
    private val last = java.util.concurrent.ConcurrentHashMap<String, Pair<Long, org.json.JSONObject>>()
    fun peek(id: String) = last[id]?.second
    suspend fun get(id: String): org.json.JSONObject? {
        last[id]?.let { (at, j) -> if (System.currentTimeMillis() - at < 60_000L) return j }
        return runCatching { Repo.metricsPower(id) }.getOrNull()?.also { last[id] = System.currentTimeMillis() to it }
    }
}

/**
 * 2026-12-08 (owner: "make power usage appear in the homepage status and the overview page"; improvement 10 "today's kWh
 * and cost on the Server tab's first screen, plus a weekly line"): one line - watts now, today's kWh and cost, the week's
 * kWh - and the last 7 days as small bars (today brightest). Nothing is drawn when the server has no power sensor.
 */
@Composable
fun PowerStrip(id: String, modifier: Modifier = Modifier) {
    var d by remember(id) { mutableStateOf(PowerNow.peek(id)) }
    LaunchedEffect(id) { while (true) { PowerNow.get(id)?.let { d = it }; kotlinx.coroutines.delay(60_000) } }
    val j = d ?: return
    if (j.isNull("now")) return
    val p = ThemeState.palette
    val days = j.optJSONArray("days").objects().filter { !it.isNull("kwh") }
    val today = days.firstOrNull()
    val week = days.take(7).sumOf { it.optDouble("kwh") }
    val eur = today?.takeIf { it.has("eur") }?.optDouble("eur")
    Row(modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(10.dp)) {
        // 2026-12-08 (owner: "the power is wrong"): without a wall-plug meter the only reading is the CPU package (RAPL),
        // which is a part of what the machine draws - say so instead of passing it off as the server's power
        val cpuOnly = j.optString("source").contains("RAPL", true) || j.optString("source").contains("CPU", true)
        IconText("⚡ ${if (cpuOnly) "CPU " else ""}${j.optDouble("now").toInt()} W", color = p.acc, fontSize = 15.sp, iconSize = 15.dp)
        Text(listOfNotNull(today?.let { "%.2f kWh today".format(it.optDouble("kwh")) }, eur?.let { "€%.2f".format(it) },
            if (days.size > 1) "%.2f kWh this week".format(week) else null, if (cpuOnly) "CPU only - add a smart plug for the whole server" else null).joinToString(" · "),
            fontSize = 12.sp, color = p.mute, maxLines = 1, overflow = androidx.compose.ui.text.style.TextOverflow.Ellipsis, modifier = Modifier.weight(1f))
        val bars = days.take(7).reversed().map { it.optDouble("kwh").toFloat() }
        if (bars.size > 1) androidx.compose.foundation.Canvas(Modifier.width(52.dp).height(18.dp)) {
            val mx = bars.max().coerceAtLeast(.01f)
            val bw = size.width / bars.size
            bars.forEachIndexed { i, v ->
                val h = (v / mx) * size.height
                drawRoundRect(p.acc.copy(alpha = if (i == bars.lastIndex) 1f else .4f), topLeft = androidx.compose.ui.geometry.Offset(i * bw + bw * .18f, size.height - h),
                    size = androidx.compose.ui.geometry.Size(bw * .64f, h), cornerRadius = androidx.compose.ui.geometry.CornerRadius(2f, 2f))
            }
        }
    }
}


/** The Server tab of "This phone": what this phone holds and does as its own server. */
@Composable
private fun PhoneServerPanel(nav: NavHostController) {
    val ctx = LocalContext.current
    val tick by OfflineMedia.changes.collectAsState()
    val dir = remember(tick) { OfflineMedia.dir(ctx) }
    val used = remember(tick) { offlineVideos(OfflineMedia.all(ctx), PhoneOnly.ID).sumOf { it.size } +
        OfflineBooks.list(ctx, PhoneOnly.ID, localToo = false).sumOf { it.size } }
    val scope = androidx.compose.runtime.rememberCoroutineScope()
    var msg by remember { mutableStateOf<String?>(null) }
    var busy by remember { mutableStateOf(false) }
    Panel {
        PanelHead("This phone", "● Server", Good)
        Lbl("Homelab keeps ${bytesLabel(used)} here · ${bytesLabel(dir.usableSpace)} free of ${bytesLabel(dir.totalSpace)}", mono = true)
        Lbl("Last look for new chapters: " + PhoneWatch.lastRun(ctx).let { if (it == 0L) "never" else java.text.DateFormat.getDateTimeInstance().format(java.util.Date(it)) })
    }
    CompactTiles(listOf(
        Triple(PIco.DOWNLOAD, "Phone downloads") { nav.navigate("phonetorrents") },
        Triple(PIco.BOX, "Kept on this phone") { nav.navigate("downloaded") },
        Triple(PIco.FIND, "No-server settings") { nav.navigate("settings") },
    ))
    HlButton(if (busy) "Looking…" else "Look for new chapters and episodes now", fill = true, enabled = !busy) {
        busy = true; msg = "Looking…"
        scope.launch { msg = runCatching { PhoneWatch.run(ctx) }.getOrElse { friendlyError(it) }; busy = false }
    }
    msg?.let { Lbl(it) }
    Hint("Only a real Homelab server does: other manga sites, Sonarr/Radarr wanted lists, transcoding, AI, photo backup, accounts, Docker and VMs.")
}
