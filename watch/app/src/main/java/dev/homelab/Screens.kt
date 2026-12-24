package dev.homelab

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import androidx.wear.compose.foundation.lazy.items
import androidx.wear.compose.material.Chip
import androidx.wear.compose.material.ChipDefaults
import androidx.wear.compose.material.CompactChip
import androidx.wear.compose.material.ListHeader
import androidx.wear.compose.material.Text
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import org.json.JSONObject

private fun go(nav: NavHostController, vararg parts: String) =
    nav.navigate(parts.joinToString("/") { android.net.Uri.encode(it) })

/** ~5 minutes of fast/slow job-detail polling at most, then a terminal state. */
private const val JOB_POLL_LIMIT = 60

/** Runs a server call from the UI and reports failure as text. */
@Composable
private fun rememberRunner(): Pair<String?, (suspend () -> Unit) -> Unit> {
    val scope = rememberCoroutineScope()
    var message by remember { mutableStateOf<String?>(null) }
    return message to { block ->
        message = null
        scope.launch { runCatching { block() }.onFailure { message = it.message ?: "Failed" } }
    }
}

// ---------------------------------------------------------------------------- home

@Composable
fun HomeScreen(nav: NavHostController) {
    val servers by Repo.servers.collectAsState()
    val ovs by Repo.overviews.collectAsState()
    val links by Repo.links.collectAsState()
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    var wakeStatus by remember { mutableStateOf<String?>(null) }
    val update by Updater.available.collectAsState()
    val updStatus by Updater.status.collectAsState()
    Screen {
        item { ListHeader { Text("Homelab", fontWeight = FontWeight.Bold) } }
        if (servers.isEmpty()) {
            item { Text("Add your server: run agent/install.sh on it, then tap below.", fontSize = 12.sp, textAlign = TextAlign.Center) }
        }
        // Carry the server id with each request: names are not unique in the field.
        val pending = servers.flatMap { s -> ovs[s.id]?.pendingAccess?.map { Triple(s.id, s.name, it) } ?: emptyList() }
        items(pending, key = { "pa" + it.first + it.third.aid }) { (sid, name, p) ->
            // Stable fallback only for stale entries whose server is no longer paired.
            val targetId = Repo.server(sid)?.id ?: servers.firstOrNull { it.name == name }?.id ?: return@items
            Column(Modifier.fillMaxWidth()) {
                Notice("$name — " + (if (p.aid.startsWith("web:")) "" else "pen: ") + p.text, GoodTint)
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    CompactChip(onClick = { scope.launch { runCatching { Repo.approveAccess(targetId, p.aid, true) }; Repo.kick(targetId) } },
                        label = { Text("Approve") }, colors = ChipDefaults.primaryChipColors(backgroundColor = Accent, contentColor = Field), modifier = Modifier.weight(1f))
                    CompactChip(onClick = { scope.launch { runCatching { Repo.approveAccess(targetId, p.aid, false) }; Repo.kick(targetId) } },
                        label = { Text("Deny") }, colors = ChipDefaults.secondaryChipColors(), modifier = Modifier.weight(1f))
                }
            }
        }
        update?.let { (_, name, sid) ->
            item(key = "update") {
                Chip(
                    onClick = {
                        val srv = Repo.server(sid) ?: return@Chip
                        if (!Updater.mayInstall(ctx)) runCatching { ctx.startActivity(Updater.allowIntent(ctx)) }
                        scope.launch { Updater.status.value = runCatching { Updater.check(ctx, srv, install = true) }.getOrElse { it.message ?: "Failed" } }
                    },
                    label = { Text("⬆ Update to $name", maxLines = 1) },
                    secondaryLabel = { Text(updStatus ?: "Tap to install", maxLines = 2) },
                    colors = ChipDefaults.primaryChipColors(backgroundColor = Accent, contentColor = Field),
                    modifier = Modifier.fillMaxWidth(),
                )
            }
        }
        val alerts = servers.flatMap { s -> ovs[s.id]?.alerts?.map { s.name to it.text } ?: emptyList() }
        items(alerts.take(4)) { (name, text) -> Notice("$name: $text", WarnTint) }
        items(servers.filter { it.game }, key = { "g" + it.id }) { s -> GameChip(s, nav) }
        items(servers.filterNot { it.game }, key = { it.id }) { s ->
            val ov = ovs[s.id]
            val link = links[s.id]
            val online = link?.online == true
            Chip(
                onClick = { go(nav, "server", s.id) },
                label = { Text(s.name, maxLines = 1) },
                secondaryLabel = {
                    Text(
                        when {
                            link == null -> "Connecting…"
                            !online -> "Offline · open to wake"
                            ov == null -> "Online"
                            else -> "CPU ${ov.cpu}% · RAM ${ov.mem}%" + (ov.temp?.let { " · $it°" } ?: "") +
                                " · ${ov.containers.count { it.running }}/${ov.containers.size} up"
                        },
                        maxLines = 2,
                    )
                },
                icon = { Dot(if (!online) Red else if (ov?.pendingAccess?.isNotEmpty() == true) Accent else if (ov?.alerts?.isNotEmpty() == true) Amber else Accent) },
                colors = ChipDefaults.secondaryChipColors(),
                modifier = Modifier.fillMaxWidth(),
            )
        }
        wakeStatus?.let { item { Text(it, fontSize = 12.sp) } }
        // 2026-11-23 (owner): games and calm pieces that work with no server at all
        item(key = "play") { NavChip("🎮 Play & calm", "${PLAY_GAMES.size + PLAY_CALM.size + PLAY_SIMS.size} games, calm & simulations") { nav.navigate("play") } }
        // Audiobooks already on the watch play with no server in reach, so they get a way in from here.
        item {
            val shelf by Shelf.books.collectAsState()
            val playing by Player.now.collectAsState()
            val mine = shelf.filter { it.done }
            if (mine.isNotEmpty()) {
                NavChip("🎵 Audiobooks", playing?.let { (if (it.playing) "Playing: " else "Paused: ") + it.title } ?: "${mine.size} on this watch") {
                    go(nav, "audiobooks", playing?.let { p -> shelf.firstOrNull { it.key == p.key }?.sid } ?: mine.first().sid)
                }
            }
        }
        item {
            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                CompactChip(onClick = { nav.navigate("add") }, label = { Text("+ Server") })
                CompactChip(onClick = { nav.navigate("settings") }, label = { Text("Settings") }, colors = ChipDefaults.secondaryChipColors())
            }
        }
        // Quick wake for offline servers right from home.
        servers.filter { links[it.id]?.online == false && it.mac.isNotBlank() }.forEach { s ->
            item {
                CompactChip(
                    onClick = { scope.launch { wakeStatus = Lan.wake(ctx, s) } },
                    label = { Text("⏻ Wake ${s.name}", fontSize = 12.sp) },
                    colors = ChipDefaults.primaryChipColors(backgroundColor = Teal, contentColor = OnTeal),
                )
            }
        }
    }
}

// ---------------------------------------------------------------------------- server

@Composable
fun ServerScreen(id: String, nav: NavHostController) {
    val servers by Repo.servers.collectAsState()
    val ovs by Repo.overviews.collectAsState()
    val links by Repo.links.collectAsState()
    val routes by Repo.api.routes.collectAsState()
    val s = servers.firstOrNull { it.id == id } ?: return
    val ov = ovs[id]
    val link = links[id]
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    var wakeStatus by remember { mutableStateOf<String?>(null) }
    var mods by remember(id) { mutableStateOf(0) }
    var meshOn by remember(id) { mutableStateOf(false) }
    LaunchedEffect(id) {
        val (n, mesh) = Repo.serverFeatures(id)
        mods = n
        meshOn = mesh
    }
    DisposableEffect(id) {
        Repo.openServer = id
        Repo.kick(id)
        onDispose { if (Repo.openServer == id) Repo.openServer = null }
    }
    Screen {
        item { ListHeader { Text(s.name, fontWeight = FontWeight.Bold, maxLines = 1) } }
        item {
            Text(
                when {
                    link?.online == true -> "Up ${ov?.let { uptimeLabel(it.uptime) } ?: ""} · " + if (routes[id] == "wifi") "Wi-Fi" else "tunnel"
                    link?.online == false -> "Offline: ${link.error ?: ""}"
                    else -> "Connecting…"
                },
                fontSize = 11.sp, color = Dim, textAlign = TextAlign.Center, maxLines = 2,
            )
        }
        item {
            var refreshing by remember { mutableStateOf(false) }
            Chip(
                onClick = { if (!refreshing) scope.launch { refreshing = true; runCatching { Repo.refreshNow(id) }; refreshing = false } },
                label = { Text(if (refreshing) "Refreshing…" else "↻ Refresh", fontSize = 13.sp) },
                colors = ChipDefaults.secondaryChipColors(),
                modifier = Modifier.fillMaxWidth(),
            )
        }
        if (link?.online != true && s.mac.isNotBlank()) {
            item {
                Chip(
                    onClick = { scope.launch { wakeStatus = Lan.wake(ctx, s) } },
                    label = { Text("⏻ Wake up") },
                    secondaryLabel = { Text(wakeStatus ?: "Wake-on-LAN · home Wi-Fi only") },
                    colors = ChipDefaults.primaryChipColors(backgroundColor = Teal, contentColor = OnTeal),
                    modifier = Modifier.fillMaxWidth(),
                )
            }
        }
        if (ov != null) {
            item { Bar("CPU", ov.cpu, "${ov.cpu}% · load ${ov.load.firstOrNull() ?: 0}") }
            item { Bar("RAM", ov.mem) }
            items(ov.disks.take(3)) { d -> Bar("Disk ${d.mount}", d.percent) }
            item {
                Text(
                    listOfNotNull(
                        ov.temp?.let { "$it °C" },
                        "↓ ${rateLabel(ov.rx)}  ↑ ${rateLabel(ov.tx)}",
                        ov.gpu?.let { "GPU ${it.optInt("u")}% · ${it.optInt("t")} °C" },
                    ).joinToString("\n"),
                    fontSize = 12.sp, textAlign = TextAlign.Center,
                )
            }
            items(ov.pendingAccess, key = { "pa" + it.aid }) { p ->
                Column(Modifier.fillMaxWidth()) {
                    Notice((if (p.aid.startsWith("web:")) "" else "Pen: ") + p.text, GoodTint)
                    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        CompactChip(
                            onClick = { scope.launch { runCatching { Repo.approveAccess(id, p.aid, true) }; Repo.kick(id) } },
                            label = { Text("Approve") },
                            colors = ChipDefaults.primaryChipColors(backgroundColor = Accent, contentColor = Field),
                            modifier = Modifier.weight(1f),
                        )
                        CompactChip(
                            onClick = { scope.launch { runCatching { Repo.approveAccess(id, p.aid, false) }; Repo.kick(id) } },
                            label = { Text("Deny") },
                            colors = ChipDefaults.secondaryChipColors(),
                            modifier = Modifier.weight(1f),
                        )
                    }
                }
            }
            items(ov.alerts) { a -> Notice(a.text, WarnTint) }
            item {
                NavChip(
                    "Containers",
                    if (ov.dockerError.isNotBlank()) ov.dockerError
                    else "${ov.containers.count { it.running }} running · ${ov.containers.size} total" +
                        (ov.containers.count { it.bad }.takeIf { it > 0 }?.let { " · $it need attention" } ?: ""),
                ) { go(nav, "containers", id) }
            }
            item { NavChip("Apps", "${ov.apps.count { it.ok }}/${ov.apps.size} answering") { go(nav, "apps", id) } }
            item { NavChip("Actions", if (ov.actions.isEmpty()) "Add some in config.toml" else "${ov.actions.size} buttons") { go(nav, "actions", id) } }
            item { NavChip("Processes", "Top CPU and memory") { go(nav, "procs", id) } }
            item {
                NavChip(
                    "System",
                    listOfNotNull(
                        ov.drives.takeIf { it.isNotEmpty() }?.let { d -> "${d.count { it.optInt("ok") == 1 }}/${d.size} drives OK" },
                        ov.backups.takeIf { it.isNotEmpty() }?.let { b -> "${b.count { it.optInt("ok") == 1 }}/${b.size} backups fresh" },
                        ov.services.takeIf { it.isNotEmpty() }?.let { s -> "${s.size} services" },
                    ).joinToString(" · ").ifBlank { "Disks · backups · services" },
                ) { go(nav, "system", id) }
            }
            item {
                NavChip("Network", ov.lan?.let { l ->
                    "${l.optInt("n")} devices" + (l.optJSONObject("wan")?.let { w -> if (w.optInt("ok") == 1) " · internet ${w.optInt("ms")} ms" else " · internet down" } ?: "")
                } ?: "Devices · speed test") { go(nav, "network", id) }
            }
            item { NavChip("Schedules", if (ov.schedules > 0) "${ov.schedules} set" else "Timed actions (add on the phone)") { go(nav, "schedules", id) } }
            item {
                // Claude Watch (Code sessions, chats, usage) runs on this app's connection: open it, or get it from the server
                val ctx = androidx.compose.ui.platform.LocalContext.current
                val have = remember { runCatching { ctx.packageManager.getPackageInfo("dev.clawatch", 0); true }.getOrDefault(false) }
                val st by Updater.status.collectAsState()
                val (_, runIt) = rememberRunner()
                NavChip("Claude Code", if (have) "Sessions, chats and usage: opens Claude Watch" else (st ?: "Get Claude Watch from your server"), secondary = true) {
                    if (have) ctx.packageManager.getLaunchIntentForPackage("dev.clawatch")?.let { ctx.startActivity(it.addFlags(android.content.Intent.FLAG_ACTIVITY_NEW_TASK)) }
                    else if (!Updater.mayInstall(ctx)) ctx.startActivity(Updater.allowIntent(ctx))
                    else Repo.server(id)?.let { srv -> runIt { Updater.status.value = Updater.getApp(ctx, srv, "clawatch", "dev.clawatch") } }
                }
            }
            if (ov.claudeOn) {
                item {
                    NavChip(
                        "Ask Claude",
                        when {
                            ov.claudePending -> "Needs your OK"
                            ov.claudeStatus == "run" -> "Working…"
                            else -> "Anything else, by voice"
                        },
                    ) { go(nav, "claude", id) }
                }
            }
            if (ov.gaming != null) {
                item { NavChip("🎮 Game streaming", gameLine(ov.gaming, null)) { go(nav, "game", id) } }
                item { QualityLine(id) }
            }
            item { NavChip("Power", "Sleep · restart · shut down") { go(nav, "power", id) } }
        }
        item {
            val sharing by Loc.sharing.collectAsState()
            NavChip("📍 Find my watch", if (sharing) "Sharing location · on" else "Share this watch on a map") { go(nav, "locator", id) }
        }
        item { NavChip("📱 Find my phone", "Ring a phone, flash, last-known place") { go(nav, "findphone", id) } }
        item { NavChip("🤖 Local AI chat", "Talk to your own model · nothing leaves your machines") { go(nav, "aichat", id) } }
        item { NavChip("🧪 AI workshop", "Start, stop and steer the AI workshop") { go(nav, "localai", id) } }
        item { NavChip("🎧 Listen to book", "Pause, resume or stop the phone's reading") { go(nav, "listen", id) } }
        item {
            val shelf by Shelf.books.collectAsState()
            val n = shelf.count { it.done }
            NavChip("🎵 Audiobooks", if (n > 0) "$n on this watch · play without the phone" else "Download to this watch and play") { go(nav, "audiobooks", id) }
        }
        if (mods > 0) item { NavChip("🧩 Modules", "$mods · weather, cameras, alarms…") { go(nav, "modules", id) } }
        // Also shown with a T1000-E saved for Bluetooth: the Mesh screens then work with the server out of reach.
        if (meshOn || MeshBle.savedAddress != null) item { NavChip("🛰️ Mesh · T1000-E", "Messages, nodes, my card") { go(nav, "mesh", id) } }
        item { NavChip("Server options", "Rename · forget", secondary = true) { go(nav, "options", id) } }
    }
}

@Composable
fun NavChip(label: String, detail: String, secondary: Boolean = false, onClick: () -> Unit) {
    Chip(
        onClick = onClick,
        label = { Text(label) },
        secondaryLabel = { Text(detail, maxLines = 2, overflow = TextOverflow.Ellipsis) },
        colors = if (secondary) ChipDefaults.secondaryChipColors() else ChipDefaults.chipColors(backgroundColor = InfoTint),
        modifier = Modifier.fillMaxWidth(),
    )
}

// ---------------------------------------------------------------------------- docker

@Composable
fun ContainersScreen(id: String, nav: NavHostController) {
    val ovs by Repo.overviews.collectAsState()
    val list = ovs[id]?.containers.orEmpty()
    Screen {
        item { ListHeader { Text("Containers") } }
        if (list.isEmpty()) item { Text(ovs[id]?.dockerError?.ifBlank { "No containers" } ?: "…", color = Dim) }
        items(list, key = { it.name }) { c ->
            Chip(
                onClick = { go(nav, "container", id, c.name) },
                label = { Text(c.name, maxLines = 1) },
                secondaryLabel = { Text(c.status, maxLines = 1) },
                icon = { Dot(if (c.bad) Red else if (c.running) Accent else Dim) },
                colors = ChipDefaults.secondaryChipColors(),
                modifier = Modifier.fillMaxWidth(),
            )
        }
    }
}

@Composable
fun ContainerScreen(id: String, name: String) {
    val ovs by Repo.overviews.collectAsState()
    val c = ovs[id]?.containers?.firstOrNull { it.name == name }
    var detail by remember { mutableStateOf<JSONObject?>(null) }
    var showLogs by remember { mutableStateOf(false) }
    val (message, run) = rememberRunner()
    var done by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(name, showLogs) { runCatching { detail = Repo.container(id, name, if (showLogs) 30 else 0) } }
    Screen {
        item { ListHeader { Text(name, maxLines = 2) } }
        item { Text(c?.status ?: "…", fontSize = 12.sp, color = if (c?.bad == true) Red else Dim, textAlign = TextAlign.Center) }
        item { Text(c?.image ?: "", fontSize = 10.sp, color = Dim, maxLines = 2, textAlign = TextAlign.Center) }
        detail?.optJSONObject("stats")?.takeIf { it.length() > 0 }?.let { st ->
            item {
                Text(
                    "CPU ${st.optString("cpu")} · RAM ${st.optString("memp")}\n${st.optString("mem")}\nNet ${st.optString("net")}",
                    fontSize = 11.sp, textAlign = TextAlign.Center,
                )
            }
        }
        if (c?.running == true) {
            item { ConfirmChip("Restart") { run { Repo.docker(id, name, "restart"); done = "Restarted ✓" } } }
            item { ConfirmChip("Stop") { run { Repo.docker(id, name, "stop"); done = "Stopped" } } }
        } else {
            item { ConfirmChip("Start", danger = false, confirm = false) { run { Repo.docker(id, name, "start"); done = "Started ✓" } } }
        }
        (message ?: done)?.let { item { Text(it, fontSize = 12.sp) } }
        if (!showLogs) {
            item {
                CompactChip(onClick = { showLogs = true }, label = { Text("Show logs") }, colors = ChipDefaults.secondaryChipColors())
            }
        } else {
            item {
                Text(
                    detail?.optString("logs")?.ifBlank { "(no output)" } ?: "Loading…",
                    fontSize = 9.sp, fontFamily = FontFamily.Monospace,
                    modifier = Modifier.fillMaxWidth().background(FieldSurface, RoundedCornerShape(10.dp)).padding(6.dp),
                )
            }
        }
    }
}

// ---------------------------------------------------------------------------- apps

@Composable
fun AppsScreen(id: String, nav: NavHostController) {
    val ctx = LocalContext.current
    val ovs by Repo.overviews.collectAsState()
    val apps = ovs[id]?.apps.orEmpty()
    Screen {
        item { ListHeader { Text("Apps") } }
        if (apps.isEmpty()) item { Text("Add [[apps]] in config.toml, or publish ports from containers", fontSize = 12.sp, color = Dim, textAlign = TextAlign.Center) }
        items(apps, key = { it.name }) { a ->
            Chip(
                onClick = { openOnPhone(ctx, a.url) },
                label = { Text(a.name, maxLines = 1) },
                secondaryLabel = {
                    Text(
                        (if (a.ok) "Up · ${a.ms} ms" + (if (a.code > 0) " · ${a.code}" else "") else "Not answering") + " · tap: open on phone",
                        maxLines = 1,
                    )
                },
                icon = { Dot(if (a.ok) Accent else Red) },
                colors = ChipDefaults.secondaryChipColors(),
                modifier = Modifier.fillMaxWidth(),
            )
        }
    }
}

// ---------------------------------------------------------------------------- actions & jobs

@Composable
fun ActionsScreen(id: String, nav: NavHostController) {
    val ovs by Repo.overviews.collectAsState()
    val ov = ovs[id]
    val (message, run) = rememberRunner()
    Screen {
        item { ListHeader { Text("Actions") } }
        if (ov?.actions.isNullOrEmpty()) {
            item { Text("Add [[actions]] to agent/config.toml on the server", fontSize = 12.sp, color = Dim, textAlign = TextAlign.Center) }
        }
        items(ov?.actions.orEmpty(), key = { it.id }) { a ->
            ConfirmChip(a.name, if (a.background) "Starts in the background" else null, danger = false, confirm = a.confirm) {
                run { go(nav, "job", id, Repo.runAction(id, a.id)) }
            }
        }
        message?.let { item { Text(it, fontSize = 12.sp, color = Red) } }
        if (!ov?.jobs.isNullOrEmpty()) {
            item { ListHeader { Text("Recent") } }
            items(ov!!.jobs, key = { "j" + it.id }) { j ->
                Chip(
                    onClick = { go(nav, "job", id, j.id) },
                    label = { Text(j.name, maxLines = 1) },
                    secondaryLabel = { Text(if (!j.done) "Running…" else if (j.code == 0) "Done" else "Exit ${j.code}") },
                    icon = { Dot(if (!j.done) Amber else if (j.code == 0) Accent else Red) },
                    colors = ChipDefaults.secondaryChipColors(),
                    modifier = Modifier.fillMaxWidth(),
                )
            }
        }
    }
}

@Composable
fun JobScreen(id: String, jobId: String) {
    var job by remember { mutableStateOf<Job?>(null) }
    var jobError by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(jobId) {
        var attempts = 0
        var failures = 0
        while (attempts < JOB_POLL_LIMIT && jobError == null) {
            val result = runCatching { Repo.job(id, jobId) }
            val j = result.getOrNull()
            attempts++
            when {
                j?.done == true -> { job = j; jobError = null; return@LaunchedEffect }
                j != null -> {
                    job = j
                    failures = 0
                    // A long-running job is still worth following, but only for a bounded window.
                    if (attempts >= JOB_POLL_LIMIT) {
                        jobError = "Still running — see Recent on Actions"
                    } else delay(Poll.backoff(0, 1_500L, 10_000L))
                }
                else -> {
                    // A 404 means the job is gone: stop after a short grace for a just-created job.
                    val e = result.exceptionOrNull()
                    val missing = e is Api.HttpError && (e.code == 404 || e.code == 410)
                    failures++
                    // The sync overview may already carry the finished job even if the detail call failed.
                    val known = Repo.overviews.value[id]?.jobs?.firstOrNull { it.id == jobId }
                    if (known?.done == true) { job = known; jobError = null; return@LaunchedEffect }
                    if (missing || failures >= 3 || attempts >= JOB_POLL_LIMIT) {
                        jobError = if (missing) "Job no longer on server" else "Job unavailable — try again"
                    } else delay(Poll.backoff(failures, 1_500L, 10_000L))
                }
            }
            if (jobError != null) break
        }
    }
    val j = job
    Screen {
        item { ListHeader { Text(j?.name ?: "…", maxLines = 2) } }
        item {
            val err = jobError
            Text(
                when {
                    err != null -> err
                    j == null -> "Loading…"
                    !j.done -> "Running…"
                    j.code == 0 -> "Finished ✓"
                    else -> "Failed (exit ${j.code})"
                },
                color = if (err != null || j?.done == true && j.code != 0) Red else Accent, fontSize = 13.sp,
            )
        }
        item {
            Text(
                j?.out?.joinToString("\n")?.ifBlank { "(no output)" } ?: "",
                fontSize = 9.sp, fontFamily = FontFamily.Monospace,
                modifier = Modifier.fillMaxWidth().background(FieldSurface, RoundedCornerShape(10.dp)).padding(6.dp),
            )
        }
    }
}

// ---------------------------------------------------------------------------- processes

@Composable
fun ProcessesScreen(id: String) {
    var procs by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var tick by remember { mutableIntStateOf(0) }
    val (message, run) = rememberRunner()
    LaunchedEffect(tick) {
        while (true) {
            runCatching { procs = Repo.processes(id) ?: emptyList() }
            Repo.pause(5_000)
        }
    }
    Screen {
        item { ListHeader { Text("Processes") } }
        items(procs, key = { it.optInt("pid") }) { p ->
            ConfirmChip(
                "${p.optString("n")}  ${p.optDouble("c")}%",
                "PID ${p.optInt("pid")} · RAM ${p.optDouble("m")}% · ${p.optString("u")} · tap twice to end",
            ) { run { Repo.kill(id, p.optInt("pid")); tick++ } }
        }
        message?.let { item { Text(it, fontSize = 12.sp, color = Red) } }
    }
}

// ---------------------------------------------------------------------------- claude

@Composable
fun ClaudeScreen(id: String) {
    val ovs by Repo.overviews.collectAsState()
    val ov = ovs[id]
    var entries by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var perm by remember { mutableStateOf<JSONObject?>(null) }
    var status by remember { mutableStateOf("idle") }
    val (message, run) = rememberRunner()
    val stamp = "${ov?.claudeStatus}:${ov?.claudePending}"
    LaunchedEffect(stamp) {
        // Fetch on every change the server reports, and keep polling briefly while it works.
        do {
            runCatching {
                val v = Repo.claude(id, -1)
                entries = v?.optJSONArray("m").objects()
                perm = v?.optJSONObject("pm")
                status = v?.optString("st") ?: "idle"
            }
            if (status == "run") Repo.pause(2_000)
        } while (status == "run")
    }
    val ask = rememberTextInput("Ask Claude about this server") { text -> run { Repo.ask(id, text, entries.isEmpty()) } }
    val askNew = rememberTextInput("New question") { text -> run { Repo.ask(id, text, true) } }
    val denyWhy = rememberTextInput("What should Claude do instead?") { reason ->
        run { Repo.claudeAnswer(id, JSONObject().put("a", "deny").put("msg", reason)) }
    }
    Screen {
        item { ListHeader { Text("Ask Claude") } }
        items(entries.takeLast(20), key = { it.optInt("i") }) { e ->
            when (e.optString("r")) {
                "u" -> Text(
                    e.optString("x"), fontSize = 13.sp,
                    modifier = Modifier.fillMaxWidth().background(InfoTint, RoundedCornerShape(12.dp)).padding(8.dp),
                )
                "t" -> Text("› " + e.optString("x"), fontSize = 10.sp, color = Dim, fontFamily = FontFamily.Monospace, maxLines = 3)
                "e" -> Text(e.optString("x"), fontSize = 11.sp, color = Red)
                else -> Text(e.optString("x").replace("**", ""), fontSize = 13.sp)
            }
        }
        perm?.let { p ->
            item {
                Column(
                    Modifier.fillMaxWidth().background(WarnTint, RoundedCornerShape(14.dp)).padding(8.dp),
                    horizontalAlignment = Alignment.CenterHorizontally,
                ) {
                    Text("Claude wants to use", fontSize = 11.sp, color = Amber)
                    Text(p.optString("x"), fontSize = 12.sp, fontWeight = FontWeight.Bold)
                    Text(p.optString("d"), fontSize = 9.sp, fontFamily = FontFamily.Monospace, maxLines = 14)
                }
            }
            item {
                Row(horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                    CompactChip(onClick = { run { Repo.claudeAnswer(id, JSONObject().put("a", "allow")) } }, label = { Text("Allow") },
                        colors = ChipDefaults.primaryChipColors(backgroundColor = Teal, contentColor = OnTeal))
                    CompactChip(onClick = { run { Repo.claudeAnswer(id, JSONObject().put("a", "deny")) } }, label = { Text("Deny") },
                        colors = ChipDefaults.chipColors(backgroundColor = BadTint))
                }
            }
            item { CompactChip(onClick = denyWhy, label = { Text("Deny & say why…", fontSize = 11.sp) }, colors = ChipDefaults.secondaryChipColors()) }
        }
        if (status == "run") item { Text("Claude is working…", color = Accent, fontSize = 12.sp) }
        message?.let { item { Text(it, fontSize = 12.sp, color = Red) } }
        item {
            Chip(
                onClick = ask, label = { Text(if (entries.isEmpty()) "Ask" else "Reply") },
                secondaryLabel = { Text("Voice or keyboard") },
                colors = ChipDefaults.primaryChipColors(backgroundColor = Teal, contentColor = OnTeal), modifier = Modifier.fillMaxWidth(),
            )
        }
        if (status == "run" || status == "perm") {
            item { CompactChip(onClick = { run { Repo.claudeStop(id) } }, label = { Text("Stop") }, colors = ChipDefaults.secondaryChipColors()) }
        }
        if (entries.isNotEmpty()) {
            item { CompactChip(onClick = askNew, label = { Text("New conversation", fontSize = 11.sp) }, colors = ChipDefaults.secondaryChipColors()) }
        }
    }
}

// ---------------------------------------------------------------------------- power

@Composable
fun PowerScreen(id: String) {
    val s = Repo.server(id)
    val ctx = LocalContext.current
    val (message, run) = rememberRunner()
    var done by remember { mutableStateOf<String?>(null) }
    Screen {
        item { ListHeader { Text("Power · ${s?.name ?: ""}", maxLines = 1) } }
        item { ConfirmChip("Sleep", "Wake it again from this watch (home Wi-Fi)") { run { Repo.power(id, "sleep"); done = "Going to sleep…" } } }
        item { ConfirmChip("Restart") { run { Repo.power(id, "restart"); done = "Restarting…" } } }
        item { ConfirmChip("Shut down", "Wake-on-LAN can start it again if the BIOS allows") { run { Repo.power(id, "shutdown"); done = "Shutting down…" } } }
        if (s != null && s.mac.isNotBlank()) {
            item {
                ConfirmChip("⏻ Wake up", "Wake-on-LAN · ${s.mac}", danger = false, confirm = false) {
                    run { done = Lan.wake(ctx, s) }
                }
            }
        }
        (message ?: done)?.let { item { Text(it, fontSize = 12.sp, textAlign = TextAlign.Center) } }
    }
}

// ---------------------------------------------------------------------------- add / options / settings

@Composable
fun AddServerScreen(nav: NavHostController) {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    val lanStatus by Lan.status.collectAsState()
    var found by remember { mutableStateOf<List<Lan.Found>?>(null) }
    var picked by remember { mutableStateOf<Lan.Found?>(null) }
    var message by remember { mutableStateOf<String?>(null) }
    val askWords = rememberTextInput("Say the 5 pairing words") { words ->
        val f = picked ?: return@rememberTextInput
        scope.launch {
            runCatching { Lan.pair(ctx, f, words) }
                .onSuccess { Repo.saveServer(it); nav.popBackStack() }
                .onFailure { message = it.message }
        }
    }
    // Manual add: for a PC reached by its tunnel/address, at home or away. Type its address, then say the
    // five pairing words - the same pairing as the Wi-Fi scan. No access token is ever typed.
    var manualUrl by remember { mutableStateOf<String?>(null) }
    val askManualWords = rememberTextInput("Say the 5 pairing words") { words ->
        val url = manualUrl?.takeIf { it.isNotBlank() } ?: run { message = "Enter the address first"; return@rememberTextInput }
        scope.launch {
            runCatching { Lan.pair(ctx, Lan.lookup(ctx, url), words) }
                .onSuccess { Repo.saveServer(it); nav.popBackStack() }
                .onFailure { message = it.message ?: "Could not pair" }
        }
    }
    val askUrl = rememberTextInput("PC address (https://… or http://ip:8791)") { url ->
        manualUrl = url.trim()
        askManualWords()
    }
    LaunchedEffect(Unit) {
        found = Lan.discover(ctx) ?: run { message = "Couldn't turn on Wi-Fi"; emptyList() }
    }
    Screen {
        item { ListHeader { Text("Add server") } }
        lanStatus?.let { item { Text(it, fontSize = 12.sp, color = Accent) } }
        val known = Repo.servers.value.map { it.id }.toSet()
        found?.let { list ->
            if (list.isEmpty()) {
                item { Text("No servers found on this Wi-Fi. Is the agent running (install.sh)?", fontSize = 12.sp, textAlign = TextAlign.Center) }
            }
            items(list, key = { it.base }) { f ->
                Chip(
                    onClick = {
                        picked = f
                        if (f.pairable) askWords() else message = "Pairing is closed: run ./pair.sh on ${f.name}, then try again"
                    },
                    label = { Text(f.name) },
                    secondaryLabel = {
                        Text(
                            if (f.fingerprint in known) "Already added · tap to re-pair"
                            else if (f.pairable) "Tap, then say its 5 words" else "Run ./pair.sh on it first",
                            maxLines = 2,
                        )
                    },
                    colors = ChipDefaults.secondaryChipColors(),
                    modifier = Modifier.fillMaxWidth(),
                )
            }
            item {
                CompactChip(
                    onClick = { found = null; scope.launch { found = Lan.discover(ctx) ?: emptyList() } },
                    label = { Text("Search again") }, colors = ChipDefaults.secondaryChipColors(),
                )
            }
        }
        item {
            NavChip("Enter manually", "Add a PC by its address + token (away from home)", secondary = true, onClick = askUrl)
        }
        message?.let { item { Text(it, fontSize = 12.sp, color = Red, textAlign = TextAlign.Center) } }
    }
}

@Composable
fun ServerOptionsScreen(id: String, nav: NavHostController) {
    val s = Repo.server(id) ?: return
    val rename = rememberTextInput("Name on this watch") { Repo.saveServer(s.copy(name = it)) }
    var isManager by remember { mutableStateOf(false) }
    LaunchedEffect(id) { runCatching { isManager = Repo.managerState(id)?.optBoolean("is_manager") == true } }
    Screen {
        item { ListHeader { Text(s.name) } }
        item { NavChip("Rename", "On this watch only", secondary = true, onClick = rename) }
        item { NavChip("Connection", "Tunnel & Wi-Fi address · refresh or edit") { go(nav, "connection", id) } }
        // The manager surface only shows on the manager device (the server also enforces this).
        if (isManager) item { NavChip("Manager / security", "Lockdown · connections · devices") { go(nav, "manager", id) } }
        item { Text("Wi-Fi: ${s.lanUrl.ifBlank { "unknown" }}\nTunnel: ${s.url.ifBlank { "none" }}\nMAC: ${s.mac.ifBlank { "unknown" }}", fontSize = 10.sp, color = Dim, textAlign = TextAlign.Center) }
        item { ConfirmChip("Forget this server") { Repo.removeServer(id); nav.popBackStack("home", false) } }
    }
}

/** Normalise a typed address: keep an existing scheme, else assume https for a tunnel, http for LAN. */
private fun normUrl(raw: String, tunnel: Boolean): String {
    val t = raw.trim()
    return when {
        t.isBlank() -> ""
        t.startsWith("http://") || t.startsWith("https://") -> t.trimEnd('/')
        else -> (if (tunnel) "https://" else "http://") + t.trimEnd('/')
    }
}

private fun hostOf(url: String): String =
    url.substringAfter("://", url).substringBefore('/').substringBefore(':').ifBlank { "server" }

/**
 * See and change how this watch reaches the PC — without re-pairing (the token/id stay, so the PC is
 * never forgotten). Refresh the Cloudflare tunnel on home Wi-Fi, or paste a new tunnel / Wi-Fi address
 * by hand (useful away from home when the quick-tunnel URL has changed).
 */
@Composable
fun ConnectionScreen(id: String, nav: NavHostController) {
    val servers by Repo.servers.collectAsState()
    val s = servers.firstOrNull { it.id == id } ?: return
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    var status by remember { mutableStateOf<String?>(null) }
    var busy by remember { mutableStateOf(false) }
    val setTunnel = rememberTextInput("Tunnel address (https://…)") { v ->
        val u = normUrl(v, tunnel = true)
        Repo.saveServer(s.copy(url = u)); status = if (u.isBlank()) "Tunnel cleared" else "Tunnel set ✓"
    }
    val setLan = rememberTextInput("Wi-Fi address (http://ip:8791)") { v ->
        val u = normUrl(v, tunnel = false)
        Repo.saveServer(s.copy(lanUrl = u)); status = if (u.isBlank()) "Wi-Fi address cleared" else "Wi-Fi address set ✓"
    }
    Screen {
        item { ListHeader { Text("Connection", fontWeight = FontWeight.Bold) } }
        item { Text(s.name, fontSize = 12.sp, color = Dim, textAlign = TextAlign.Center) }
        item {
            Text(
                "Tunnel:\n${s.url.ifBlank { "none" }}\n\nWi-Fi:\n${s.lanUrl.ifBlank { "unknown" }}",
                fontSize = 10.sp, color = Dim, textAlign = TextAlign.Center,
                modifier = Modifier.fillMaxWidth().background(FieldSurface, RoundedCornerShape(12.dp)).padding(8.dp),
            )
        }
        item {
            Chip(
                onClick = {
                    if (busy) return@Chip
                    busy = true; status = "Looking on home Wi-Fi…"
                    scope.launch {
                        val fresh = runCatching { Lan.refresh(ctx, s) }.getOrNull()
                        status = when {
                            fresh == null -> "Couldn't reach it — be on the home Wi-Fi and try again."
                            fresh.url == s.url && fresh.lanUrl == s.lanUrl -> "Already up to date ✓"
                            else -> { Repo.saveServer(fresh); "Updated from the server ✓" }
                        }
                        busy = false
                    }
                },
                label = { Text(if (busy) "Refreshing…" else "↻ Refresh tunnel", fontSize = 13.sp) },
                secondaryLabel = { Text("Fetch the new address (home Wi-Fi)", maxLines = 2) },
                colors = ChipDefaults.primaryChipColors(backgroundColor = Teal, contentColor = OnTeal),
                modifier = Modifier.fillMaxWidth(),
            )
        }
        item { NavChip("Set tunnel address…", "Paste a new Cloudflare URL by hand", secondary = true, onClick = setTunnel) }
        item { NavChip("Set Wi-Fi address…", "e.g. http://192.168.1.50:8791", secondary = true, onClick = setLan) }
        status?.let { item { Text(it, fontSize = 12.sp, color = Accent, textAlign = TextAlign.Center) } }
    }
}

@Composable
fun SettingsScreen() {
    val prefs = Repo.prefs
    val ctx = LocalContext.current
    var alerts by remember { mutableIntStateOf(prefs.alerts) }
    var lte by remember { mutableStateOf(prefs.alertsOnLte) }
    var traffic by remember { mutableStateOf(prefs.trafficBytes) }
    Screen {
        item { ListHeader { Text("Settings") } }
        item {
            NavChip(
                "Alerts: " + listOf("Off", "Every 15 min", "Instant")[alerts],
                listOf("No notifications while closed", "Checks each server every 15 min", "Container down, app down, disk full… right away")[alerts],
                secondary = true,
            ) {
                alerts = (alerts + 1) % 3
                prefs.alerts = alerts
                AlertService.sync(ctx)
            }
        }
        item { NavChip("Alerts on LTE: " + if (lte) "Yes" else "No", if (lte) "Also uses the watch's own data" else "Only Wi-Fi or via your phone", secondary = true) { lte = !lte; prefs.alertsOnLte = lte } }
        item {
            val ctx = androidx.compose.ui.platform.LocalContext.current
            var sleep by remember { mutableStateOf(prefs.sleepTrack) }
            NavChip("Sleep tracking: " + if (sleep) "On" else "Off", if (sleep) "A quick motion check every 15 min at night" else "Wear it to bed; the server counts hours asleep", secondary = true) {
                sleep = !sleep; prefs.sleepTrack = sleep; SleepWorker.schedule(ctx)
            }
        }
        item { ListHeader { Text("Text size ${Zoom.percent}%") } }
        item {
            Row(horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                CompactChip(onClick = { Zoom.set(Zoom.scale - 0.1f) }, label = { Text("A−") })
                CompactChip(onClick = { Zoom.set(1f) }, label = { Text("Reset") }, colors = ChipDefaults.secondaryChipColors())
                CompactChip(onClick = { Zoom.set(Zoom.scale + 0.1f) }, label = { Text("A+") })
            }
        }
        item { NavChip("Look: ${Look.theme.label}", "Tap to try the next theme", secondary = true) { Look.next(ctx) } }
        item { NavChip("Data used: ${sizeLabel(traffic)}", "Estimated · tap to reset", secondary = true) { prefs.trafficBytes = 0; traffic = 0 } }
        item {
            var auto by remember { mutableStateOf(prefs.autoUpdate) }
            NavChip("App updates: " + if (auto) "Auto" else "Off",
                if (auto) "Installs new versions from your server (on Wi-Fi)" else "Only when you check", secondary = true) {
                auto = !auto; prefs.autoUpdate = auto
            }
        }
        item {
            val upd by Updater.status.collectAsState()
            val scope = rememberCoroutineScope()
            val installed = runCatching { ctx.packageManager.getPackageInfo(ctx.packageName, 0).versionName }.getOrNull()
            NavChip("Check for updates", upd ?: "Installed: version $installed", secondary = true) {
                val s = Repo.servers.value.firstOrNull() ?: return@NavChip
                if (!Updater.mayInstall(ctx)) runCatching { ctx.startActivity(Updater.allowIntent(ctx)) }
                scope.launch { Updater.status.value = runCatching { Updater.check(ctx, s, install = true) }.getOrElse { it.message ?: "Failed" } }
            }
        }
    }
}

// ---------------------------------------------------------------------------- game PC

fun gameLine(g: Gaming?, online: Boolean?): String = when {
    online == false -> "Off · tap to wake & get ready"
    g == null -> "Checking…"
    g.state == "ready" -> "Ready for Moonlight ✓"
    g.state == "streaming" -> "Streaming now"
    g.service != "running" -> "Sunshine is stopped"
    else -> "Sunshine is starting"
}

/** One honest line of Sunshine counters. A zero is "not reported", never a real measurement. */
private fun qualityText(q: JSONObject): String {
    val state = q.optString("state").ifBlank { "down" }
    if (!q.optBoolean("on", true) || q.optJSONObject("pc")?.optBoolean("online", true) == false) return "Streaming host off"
    if (!q.optBoolean("available") || state != "streaming") return "No stream counters · $state"
    val parts = mutableListOf<String>()
    q.optInt("bitrate_kbps").takeIf { it > 0 }?.let { parts += "$it kbps" }
    q.optInt("latency_ms").takeIf { it > 0 }?.let { parts += "$it ms" }
    q.optInt("dropped_frames").takeIf { it > 0 }?.let { parts += "$it lost" }
    q.optInt("fps").takeIf { it > 0 }?.let { parts += "$it fps" }
    return if (parts.isEmpty()) "Streaming · no counters yet" else parts.joinToString(" · ")
}

/** Polls /v1/gaming/quality only while on screen, online and ready/streaming; back off while down. */
@Composable
fun QualityLine(id: String) {
    var quality by remember { mutableStateOf<JSONObject?>(null) }
    val ovs by Repo.overviews.collectAsState()
    val links by Repo.links.collectAsState()
    val gaming = ovs[id]?.gaming
    val ready = gaming?.ready == true
    val online = links[id]?.online == true
    LaunchedEffect(id, ready, online) {
        if (!ready || !online) return@LaunchedEffect
        var failures = 0
        while (true) {
            val result = runCatching { Repo.gamingQuality(id) }
            val q = result.getOrNull()
            if (q != null) quality = q
            // Host down / no stream is as uninteresting as a failed request: poll slowly.
            val down = q != null && (!q.optBoolean("on", true) ||
                q.optJSONObject("pc")?.optBoolean("online", true) == false ||
                q.optString("state").ifBlank { "down" } == "down")
            failures = if (q != null && !down) 0 else failures + 1
            Repo.pause(Poll.backoff(failures, 4_000L, 60_000L))
        }
    }
    val q = quality ?: return
    Text(qualityText(q), fontSize = 10.sp, color = Dim, textAlign = TextAlign.Center)
    val gpuUtil = q.optJSONObject("pc")?.optJSONObject("gpu")?.optInt("u") ?: 0
    if (gpuUtil > 0) Text("GPU $gpuUtil%", fontSize = 10.sp, color = Dim, textAlign = TextAlign.Center)
}

@Composable
fun GameChip(s: Server, nav: NavHostController) {
    val ovs by Repo.overviews.collectAsState()
    val links by Repo.links.collectAsState()
    val progress by Repo.gameStatus.collectAsState()
    val g = ovs[s.id]?.gaming
    val online = links[s.id]?.online
    Chip(
        onClick = { go(nav, "game", s.id) },
        label = { Text("🎮 ${s.name}", maxLines = 1) },
        secondaryLabel = { Text(progress[s.id] ?: gameLine(g, online), maxLines = 2) },
        icon = { Dot(if (online != true) Dim else if (g?.ready == true) Accent else Amber) },
        colors = ChipDefaults.chipColors(backgroundColor = InfoTint),
        modifier = Modifier.fillMaxWidth(),
    )
}

/** Wake the gaming PC, get Sunshine ready, buzz when Moonlight can connect. */
@Composable
fun GameScreen(id: String, nav: NavHostController) {
    val servers by Repo.servers.collectAsState()
    val ovs by Repo.overviews.collectAsState()
    val links by Repo.links.collectAsState()
    val progress by Repo.gameStatus.collectAsState()
    val s = servers.firstOrNull { it.id == id } ?: return
    val ov = ovs[id]
    val g = ov?.gaming
    val online = links[id]?.online == true
    val (message, run) = rememberRunner()
    DisposableEffect(id) {
        Repo.openServer = id
        Repo.kick(id)
        onDispose { if (Repo.openServer == id) Repo.openServer = null }
    }
    Screen {
        item { ListHeader { Text("🎮 ${s.name}", fontWeight = FontWeight.Bold, maxLines = 1) } }
        item {
            Text(
                progress[id] ?: gameLine(g, links[id]?.online),
                fontSize = 16.sp, textAlign = TextAlign.Center,
                color = if (online && g?.ready == true) Accent else Color.White,
            )
        }
        if (online && ov != null) {
            item {
                Text(
                    "CPU ${ov.cpu}% · RAM ${ov.mem}%" + (ov.gpu?.let { " · GPU ${it.optInt("u")}% ${it.optInt("t")}°" } ?: ""),
                    fontSize = 11.sp, color = Dim, textAlign = TextAlign.Center,
                )
            }
        }
        item { QualityLine(id) }
        if (!online || g?.ready != true) {
            item {
                Chip(
                    onClick = { Repo.wakeAndPrepare(id) },
                    label = { Text(if (online) "Get ready" else "Wake & get ready") },
                    secondaryLabel = { Text("Buzzes when Moonlight can connect") },
                    colors = ChipDefaults.primaryChipColors(backgroundColor = Teal, contentColor = OnTeal),
                    modifier = Modifier.fillMaxWidth(),
                )
            }
        }
        if (online && g != null) {
            item { ConfirmChip("Restart Sunshine", "If Moonlight can't connect or the stream froze") { run { Repo.gaming(id, "restart") } } }
            item { ConfirmChip("Sleep PC", "Wake it again from here") { run { Repo.power(id, "sleep") } } }
            item { ConfirmChip("Shut down PC") { run { Repo.power(id, "shutdown") } } }
        }
        message?.let { item { Text(it, fontSize = 12.sp, color = Red, textAlign = TextAlign.Center) } }
        if (ov?.steam == true) item { NavChip("Games & friends", "Launch a game · who's online") { go(nav, "games", id) } }
        item { NavChip("PC details", "Stats, processes, actions", secondary = true) { go(nav, "server", id) } }
        if (s.mac.isBlank()) item { Text("Wake needs the PC's network address: pair it once while it's on.", fontSize = 10.sp, color = Dim, textAlign = TextAlign.Center) }
    }
}


// ---------------------------------------------------------------------------- manager / security

/**
 * Manager-only security surface (Pillar 1). The server only returns the device/connection list and
 * lockdown controls to the manager device, so a non-manager just sees a notice — nothing is hidden
 * client-side that the server would reveal.
 */
@Composable
fun ManagerScreen(id: String, nav: NavHostController) {
    var state by remember { mutableStateOf<JSONObject?>(null) }
    var tick by remember { mutableIntStateOf(0) }
    val (message, run) = rememberRunner()
    var note by remember { mutableStateOf<String?>(null) }
    var picked by remember { mutableStateOf<String?>(null) }  // device whose Make / Remove manager chip is open
    LaunchedEffect(id, tick) { runCatching { state = Repo.managerState(id) }.onFailure { note = it.message } }
    val s = state
    val isMgr = s?.optBoolean("is_manager") == true
    val lock = s?.optJSONObject("lockdown")
    val locked = lock?.optBoolean("on") == true
    val liftCode = rememberTextInput("Master control code") { code ->
        run { Repo.lockdownLift(id, code.filter { it.isDigit() }); note = "Lockdown lifted ✓"; tick++ }
    }
    Screen {
        item { ListHeader { Text("Manager", fontWeight = FontWeight.Bold) } }
        when {
            s == null -> item { Text(note ?: "Loading…", color = Dim, fontSize = 12.sp, textAlign = TextAlign.Center) }
            !isMgr -> item { Text("This device isn't the manager.\nUse the manager device or the server.", color = Dim, fontSize = 12.sp, textAlign = TextAlign.Center) }
            else -> {
                item {
                    Text(
                        if (locked) "⚠ LOCKDOWN ACTIVE" else "Network normal",
                        color = if (locked) Red else Accent, fontWeight = FontWeight.Bold, textAlign = TextAlign.Center,
                    )
                }
                lock?.optString("reason")?.takeIf { it.isNotBlank() }?.let {
                    item { Text(it, fontSize = 11.sp, color = Dim, textAlign = TextAlign.Center) }
                }
                item {
                    Text(
                        "Enforcement: " + if (s.optBoolean("enforce")) "ON" else "off — set security_enforce=true on the server",
                        fontSize = 10.sp, color = Dim, textAlign = TextAlign.Center,
                    )
                }
                if (locked) {
                    item {
                        Chip(onClick = liftCode, label = { Text("Lift lockdown…") },
                            secondaryLabel = { Text("Enter the master control code") },
                            colors = ChipDefaults.primaryChipColors(backgroundColor = Teal, contentColor = OnTeal), modifier = Modifier.fillMaxWidth())
                    }
                }
                item {
                    Chip(onClick = { nav.navigate("pairwords/" + android.net.Uri.encode(id)) },
                        label = { Text("Pair a new device") }, secondaryLabel = { Text("Show fresh pairing words") },
                        colors = ChipDefaults.secondaryChipColors(), modifier = Modifier.fillMaxWidth())
                }
                if (!locked) {
                    item { ConfirmChip("Enter lockdown", "Blocks every other device · kills all connections") { run { Repo.lockdownEnter(id); note = "Lockdown ON"; tick++ } } }
                }
                val conns = s.optJSONArray("connections").objects()
                item { ListHeader { Text("Connections (${conns.size})") } }
                if (conns.isEmpty()) item { Text("None active", fontSize = 11.sp, color = Dim, textAlign = TextAlign.Center) }
                conns.forEach { cjo ->
                    item {
                        ConfirmChip(
                            cjo.optString("name").ifBlank { cjo.optString("ip").ifBlank { "device" } },
                            "${cjo.optString("ip")} · tap twice to kill",
                        ) { run { Repo.killConnection(id, cjo.optString("cid")); tick++ } }
                    }
                }
                // Enrolled devices plus phones/watches that have talked to the PC but aren't enrolled yet
                // (making one a manager enrols it).
                val enrolled = s.optJSONArray("devices").objects()
                val ids = enrolled.map { it.optString("id") }.toSet()
                val devs = enrolled + s.optJSONArray("seen").objects()
                    .filter { it.optString("id") !in ids && it.optString("kind") in setOf("phone", "watch") }
                item { ListHeader { Text("Devices (${devs.size})") } }
                devs.forEach { d ->
                    val did = d.optString("id")
                    val me = did == Repo.prefs.deviceId
                    val isMgr = d.optString("role") == "manager"
                    val name = d.optString("name").ifBlank { d.optString("kind").ifBlank { "device" } }
                    item {
                        Chip(
                            onClick = { picked = if (picked == did) null else did },
                            label = { Text(if (me) "$name (this watch)" else name, maxLines = 1) },
                            secondaryLabel = { Text((if (isMgr) "manager" else d.optString("role").ifBlank { "not enrolled" }) +
                                if (d.optBoolean("disabled")) " · disabled" else "", maxLines = 1) },
                            icon = { Dot(if (isMgr) Accent else Teal) },
                            colors = ChipDefaults.secondaryChipColors(), modifier = Modifier.fillMaxWidth(),
                        )
                    }
                    if (picked == did) item {
                        ConfirmChip(
                            if (isMgr) "Remove manager" else "Make manager",
                            if (isMgr) (if (me) "This watch loses manager rights" else "Takes its manager rights away")
                            else "It can lock down and approve sign-ins",
                        ) {
                            run {
                                Repo.setManager(id, did, !isMgr, d.optString("name"))
                                note = if (isMgr) "$name is no longer a manager" else "$name is now a manager ✓"
                                picked = null; tick++
                            }
                        }
                    }
                }
            }
        }
        note?.let { item { Text(it, fontSize = 12.sp, color = Accent, textAlign = TextAlign.Center) } }
        message?.let { item { Text(it, fontSize = 12.sp, color = Red, textAlign = TextAlign.Center) } }
    }
}

/** Fresh pairing words from a manager watch: single use, 10 minutes, never sent to the new device. */
@Composable
fun PairWordsScreen(id: String) {
    val (message, run) = rememberRunner()
    var words by remember { mutableStateOf<String?>(null) }
    var until by remember { mutableStateOf(0L) }
    var left by remember { mutableStateOf(0L) }
    var tick by remember { mutableIntStateOf(0) }
    LaunchedEffect(id, tick) {
        run {
            val res = Repo.pairingWords(id)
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
    Screen {
        item { ListHeader { Text("Pair a device") } }
        val w = words
        if (w != null && left > 0) {
            w.split(" ").forEach { word ->
                item { Text(word, fontSize = 18.sp, fontWeight = FontWeight.Bold, color = Accent, textAlign = TextAlign.Center) }
            }
            item { Text("%d:%02d left · works once".format(left / 60, left % 60), fontSize = 11.sp, color = Dim, textAlign = TextAlign.Center) }
            item { Text("New device: Add server → this PC → the words", fontSize = 10.sp, color = Dim, textAlign = TextAlign.Center) }
        } else {
            item { Text(if (w == null) "Getting words…" else "Expired or cancelled", fontSize = 12.sp, color = Dim, textAlign = TextAlign.Center) }
        }
        item {
            Chip(onClick = { tick++ }, label = { Text("New words") },
                colors = ChipDefaults.primaryChipColors(backgroundColor = Teal, contentColor = OnTeal), modifier = Modifier.fillMaxWidth())
        }
        if (w != null && left > 0) item {
            Chip(onClick = { run { Repo.pairingCancel(id); until = 0L; left = 0L } }, label = { Text("Cancel") },
                colors = ChipDefaults.secondaryChipColors(), modifier = Modifier.fillMaxWidth())
        }
        message?.let { item { Text(it, fontSize = 12.sp, color = Red, textAlign = TextAlign.Center) } }
    }
}

/** Opens a web app in the paired phone's browser (handy: the watch has no real browser). */
fun openOnPhone(ctx: android.content.Context, url: String) {
    val intent = android.content.Intent(android.content.Intent.ACTION_VIEW, android.net.Uri.parse(url))
        .addCategory(android.content.Intent.CATEGORY_BROWSABLE)
    runCatching { androidx.wear.remote.interactions.RemoteActivityHelper(ctx).startRemoteActivity(intent) }
    android.widget.Toast.makeText(ctx, "Opening on your phone…", android.widget.Toast.LENGTH_SHORT).show()
}

// ---------------------------------------------------------------------------- system: disks, backups, services

@Composable
fun SystemScreen(id: String) {
    val ovs by Repo.overviews.collectAsState()
    val ov = ovs[id]
    val (message, run) = rememberRunner()
    var logs by remember { mutableStateOf<Pair<String, String>?>(null) }
    Screen {
        item { ListHeader { Text("System") } }
        item { ListHeader { Text("Drives") } }
        if (ov?.drives.isNullOrEmpty()) item { Text("No SMART data (install smartmontools)", fontSize = 11.sp, color = Dim, textAlign = TextAlign.Center) }
        ov?.drives?.forEach { d ->
            item {
                Chip(
                    onClick = {},
                    label = { Text(d.optString("m"), maxLines = 1) },
                    secondaryLabel = {
                        Text(
                            listOfNotNull(
                                if (d.optInt("ok") == 1) "Healthy" else "FAILING",
                                d.optInt("t").takeIf { it > 0 }?.let { "$it °C" },
                                d.optInt("wear", -1).takeIf { it >= 0 && !d.isNull("wear") }?.let { "$it% worn" },
                                d.optInt("h").takeIf { it > 0 }?.let { "${it / 24} days on" },
                            ).joinToString(" · "),
                            maxLines = 2,
                        )
                    },
                    icon = { Dot(if (d.optInt("ok") != 1) Red else if ((d.optInt("rs")) > 0) Amber else Accent) },
                    colors = ChipDefaults.secondaryChipColors(), modifier = Modifier.fillMaxWidth(),
                )
            }
        }
        if (!ov?.backups.isNullOrEmpty()) {
            item { ListHeader { Text("Backups") } }
            ov!!.backups.forEach { b ->
                item {
                    Chip(
                        onClick = {},
                        label = { Text(b.optString("n"), maxLines = 1) },
                        secondaryLabel = { Text(if (b.isNull("age")) "Not found" else "${b.optDouble("age").toInt()} h ago · limit ${b.optDouble("max").toInt()} h") },
                        icon = { Dot(if (b.optInt("ok") == 1) Accent else Red) },
                        colors = ChipDefaults.secondaryChipColors(), modifier = Modifier.fillMaxWidth(),
                    )
                }
            }
        }
        if (!ov?.services.isNullOrEmpty()) {
            item { ListHeader { Text("Services") } }
            ov!!.services.forEach { u ->
                val unit = u.optString("u")
                val active = u.optString("a") == "active"
                item {
                    ConfirmChip(
                        unit.removeSuffix(".service"),
                        "${u.optString("a")} (${u.optString("s")})" + if (u.optInt("mine") == 1) " · tap twice: ${if (active) "restart" else "start"}" else "",
                        danger = false,
                        confirm = u.optInt("mine") == 1,
                    ) {
                        if (u.optInt("mine") == 1) run { Repo.service(id, unit, if (active) "restart" else "start") }
                    }
                }
                item {
                    CompactChip(onClick = { run { logs = unit to Repo.serviceLogs(id, unit, 30) } },
                        label = { Text("Logs: ${unit.removeSuffix(".service")}", fontSize = 10.sp) }, colors = ChipDefaults.secondaryChipColors())
                }
            }
        }
        logs?.let { (unit, text) ->
            item { Text(unit, fontSize = 11.sp, color = Dim) }
            item {
                Text(text.ifBlank { "(empty)" }, fontSize = 8.sp, fontFamily = FontFamily.Monospace,
                    modifier = Modifier.fillMaxWidth().background(FieldSurface, RoundedCornerShape(10.dp)).padding(6.dp))
            }
        }
        message?.let { item { Text(it, fontSize = 11.sp, color = Red) } }
    }
}

// ---------------------------------------------------------------------------- network

@Composable
fun NetworkScreen(id: String) {
    var data by remember { mutableStateOf<JSONObject?>(null) }
    val (message, run) = rememberRunner()
    var speed by remember { mutableStateOf<String?>(null) }
    val ovs by Repo.overviews.collectAsState()
    // The overview carries the LAN summary: show it now, then fill in the device list.
    val lan = ovs[id]?.lan
    LaunchedEffect(id) { run { data = Repo.network(id, false) } }
    val d = data
    Screen {
        item { ListHeader { Text("Network") } }
        (d?.optJSONObject("wan") ?: lan?.optJSONObject("wan"))?.let { w ->
            item { Text(if (w.optInt("ok") == 1) "Internet OK · ${w.optInt("ms")} ms" else "Internet DOWN", color = if (w.optInt("ok") == 1) Accent else Red, fontSize = 13.sp) }
        }
        item {
            val last = (d?.optJSONObject("speed") ?: lan?.optJSONObject("speed"))?.optDouble("down")?.takeIf { !it.isNaN() && it > 0 }
            CompactChip(
                onClick = { speed = "Testing…"; run { speed = "↓ ${Repo.speedtest(id)?.optDouble("down")} Mbit/s" } },
                label = { Text(speed ?: last?.let { "↓ $it Mbit/s · test again" } ?: "Speed test", fontSize = 11.sp) },
                colors = ChipDefaults.secondaryChipColors(),
            )
        }
        (d?.optJSONArray("new") ?: lan?.optJSONArray("new")).objects().takeIf { it.isNotEmpty() }?.let { news ->
            item { ListHeader { Text("New devices") } }
            news.forEach { n -> item { Notice("${n.optString("n").ifBlank { n.optString("ip") }} · ${n.optString("mac")}", WarnTint) } }
        }
        val devices = d?.optJSONArray("d").objects()
        item { ListHeader { Text("${if (d != null) devices.size else lan?.optInt("n") ?: 0} devices${if (d == null) " · summary" else ""}") } }
        devices.forEach { dev ->
            item {
                Column(Modifier.fillMaxWidth().padding(vertical = 2.dp)) {
                    Text(dev.optString("n").ifBlank { dev.optString("ip") } + if (dev.optInt("me") == 1) " (this server)" else "", fontSize = 12.sp, maxLines = 1)
                    Text("${dev.optString("ip")} · ${dev.optString("mac")}", fontSize = 9.sp, color = Dim)
                }
            }
        }
        if (d == null && message == null) item { Text("Loading device list…", fontSize = 11.sp, color = Dim) }
        item { CompactChip(onClick = { run { data = Repo.network(id, true) } }, label = { Text("Scan again") }, colors = ChipDefaults.secondaryChipColors()) }
        message?.let { item { Text(it, fontSize = 11.sp, color = Red) } }
    }
}

// ---------------------------------------------------------------------------- schedules

@Composable
fun SchedulesScreen(id: String) {
    var data by remember { mutableStateOf<JSONObject?>(null) }
    val (message, run) = rememberRunner()
    LaunchedEffect(id) { run { data = Repo.schedules(id) } }
    val list = data?.optJSONArray("s").objects()
    val days = listOf("Mo", "Tu", "We", "Th", "Fr", "Sa", "Su")
    Screen {
        item { ListHeader { Text("Schedules") } }
        if (list.isEmpty()) item { Text("None yet. Add them in the Homelab phone app.", fontSize = 11.sp, color = Dim, textAlign = TextAlign.Center) }
        list.forEach { s ->
            item {
                val on = s.optInt("on") == 1
                Chip(
                    onClick = { run { Repo.saveSchedule(id, JSONObject(s.toString()).put("on", if (on) 0 else 1)); data = Repo.schedules(id) } },
                    label = { Text("${s.optString("at")} · ${s.optString("label")}", maxLines = 2) },
                    secondaryLabel = {
                        val d = s.optJSONArray("days")?.let { a -> (0 until a.length()).joinToString(" ") { days[a.getInt(it)] } }.orEmpty()
                        Text((if (on) "On" else "Off") + " · $d" + (if (s.optInt("idle") == 1) " · only if idle" else "") + " · tap to switch", maxLines = 2)
                    },
                    icon = { Dot(if (on) Accent else Dim) },
                    colors = ChipDefaults.secondaryChipColors(), modifier = Modifier.fillMaxWidth(),
                )
            }
        }
        message?.let { item { Text(it, fontSize = 11.sp, color = Red) } }
    }
}

// ---------------------------------------------------------------------------- games & friends

@Composable
fun GamesScreen(id: String) {
    var games by remember { mutableStateOf<List<JSONObject>?>(null) }
    var friends by remember { mutableStateOf<List<JSONObject>?>(null) }
    var friendsNote by remember { mutableStateOf<String?>(null) }
    val (message, run) = rememberRunner()
    var started by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(id) {
        run { games = Repo.steamGames(id) }
        runCatching { friends = Repo.steamFriends(id) }.onFailure { friendsNote = it.message }
    }
    Screen {
        item { ListHeader { Text("Games & friends") } }
        val online = friends.orEmpty().filter { it.optInt("me") == 0 && it.optString("st") != "offline" }
        item { ListHeader { Text("Friends online (${online.size})") } }
        friendsNote?.let { item { Text(it, fontSize = 10.sp, color = Dim, textAlign = TextAlign.Center) } }
        online.forEach { f ->
            item {
                Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                    Dot(if (f.optString("game").isNotBlank()) Accent else Teal, 8)
                    Text("  " + f.optString("n") + (f.optString("game").takeIf { it.isNotBlank() }?.let { " · $it" } ?: " · ${f.optString("st")}"),
                        fontSize = 12.sp, maxLines = 2)
                }
            }
        }
        item { ListHeader { Text("Play (${games?.size ?: 0})") } }
        started?.let { item { Text(it, fontSize = 11.sp, color = Accent, textAlign = TextAlign.Center) } }
        games.orEmpty().forEach { g ->
            item {
                ConfirmChip(g.optString("n"), "Starts on the PC · open Moonlight to play", danger = false) {
                    run { Repo.steamLaunch(id, g.optString("id")); started = "Starting ${g.optString("n")}…" }
                }
            }
        }
        message?.let { item { Text(it, fontSize = 11.sp, color = Red) } }
    }
}
