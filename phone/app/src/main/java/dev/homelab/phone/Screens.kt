@file:OptIn(ExperimentalMaterial3Api::class)

package dev.homelab.phone

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.util.LruCache
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.Send
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.Notifications
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material.icons.filled.Settings
import androidx.compose.material3.AssistChip
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilledTonalButton
import androidx.compose.material3.FilterChip
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.RadioButton
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Switch
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.key
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.delay
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

private fun NavHostController.go(vararg parts: String) = navigate(parts.joinToString("/") { android.net.Uri.encode(it) })

/** Runs a server call and keeps the last error to show. */
class Runner(private val scope: kotlinx.coroutines.CoroutineScope) {
    var error by mutableStateOf<String?>(null)
    var busy by mutableStateOf(false)
    private var running = 0
    fun run(block: suspend () -> Unit) {
        error = null
        running++
        busy = true
        scope.launch {
            // Leaving the page cancels the call; that is not an error and must not buzz.
            runCatching { block() }.onFailure { if (isActive) { error = it.message ?: "Failed"; Haptics.cue(Haptics.Cue.ERROR) } }
            running--
            busy = running > 0
        }
    }
}

/** runCatching for coroutines: a cancelled job stops here instead of going on as if the call had failed.
 *  A time-out inside [block] still counts as a failure. */
internal suspend inline fun <T> attempt(block: () -> T): Result<T> =
    runCatching(block).onFailure { currentCoroutineContext().ensureActive() }

@Composable
fun rememberRunner(): Runner {
    val scope = rememberCoroutineScope()
    return remember { Runner(scope) }
}

@Composable
internal fun ErrorText(r: Runner) {
    r.error?.let { Text(it, color = Bad, style = MaterialTheme.typography.bodySmall, modifier = Modifier.padding(8.dp)) }
}

@Composable
private fun BackBar(title: String, nav: NavHostController, actions: @Composable () -> Unit = {}) =
    HlBackHeader(title, { nav.popBackStack() }) { actions() }

// ---------------------------------------------------------------------------- servers

@Composable
fun ServersScreen(nav: NavHostController) {
    val servers by Repo.servers.collectAsState()
    val ovs by Repo.overviews.collectAsState()
    val links by Repo.links.collectAsState()
    val routes by Repo.api.routes.collectAsState()
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    val r = rememberRunner()
    var toast by remember { mutableStateOf<String?>(null) }
    val focus = Focus.resolve(servers, links)
    var homeManager by remember(focus?.id) { mutableStateOf(false) }
    LaunchedEffect(focus?.id) { focus?.let { runCatching { homeManager = Repo.managerState(it.id)?.optBoolean("is_manager") == true } } }
    AlertHides.hidden.collectAsState().value   // recompose when a warning is swiped away or restored
    PageRefresh(focus?.id) { Column(Modifier.fillMaxSize()) {
        // 2026-12-06 (owner pick "one place for alerts"): a bell with the count opens every alert grouped, with fixes
        var alertSheet by remember { mutableStateOf(false) }
        if (servers.isNotEmpty()) FirstRunTour()   // 2026-12-06 (owner pick)
        if (alertSheet && focus != null) AlertsSheet(focus.id, nav) { alertSheet = false }
        HlHeader("Homelab // Home", "", Icons.Default.Settings, "Settings", { nav.navigate("settings") }) {
            val ovNow = focus?.let { Repo.overviews.collectAsState().value[it.id] }
            if (ovNow != null) Box {
                IconBox(Icons.Default.Notifications, "Alerts") { alertSheet = true }
                val warnCount = AlertHides.visible(focus.id, ovNow.alerts).count { !it.id.startsWith("done:") }
                if (warnCount > 0) Text("$warnCount", fontSize = 10.sp, color = ThemeState.palette.bg, fontWeight = FontWeight.Bold,
                    modifier = Modifier.align(Alignment.TopEnd).clip(RoundedCornerShape(50)).background(ThemeState.palette.acc).padding(horizontal = 5.dp))
            }
            if (servers.isNotEmpty()) IconBox(Icons.Default.Refresh, "Reconnect") {
                r.run {
                    // 2026-11-26: only reconnect servers that are actually offline. Reconnecting every server
                    // (and cancelling all calls) used to kill long book/film/manga loads that were still running.
                    val offline = servers.filter { links[it.id]?.online != true }
                    val lines = mutableListOf<String>()
                    for (s in offline) lines += "${s.name}: " + Repo.reconnect(s.id)
                    toast = if (offline.isEmpty()) "All servers connected" else lines.joinToString("\n")
                }
            }
            // 2026-12-07: one + for both (the floating + overlapped the page): drop anything, or add a server
            var addMenu by remember { mutableStateOf(false) }
            var drop by remember { mutableStateOf(false) }
            Box {
                IconBox(Icons.Default.Add, "Add") { addMenu = true }
                androidx.compose.material3.DropdownMenu(addMenu, { addMenu = false }) {
                    if (homeManager) androidx.compose.material3.DropdownMenuItem(text = { Text("Drop anything (note, link, idea…)") }, onClick = { addMenu = false; drop = true })
                    androidx.compose.material3.DropdownMenuItem(text = { Text("Add a server") }, onClick = { addMenu = false; nav.navigate("add") })
                }
            }
            if (drop) DropDialog { drop = false }
        }
        // 2.81: Home as in the approved preview - search, status panel, Needs you, Yours (no link strip / briefing card)
        // 2.93 (design A): the search stays at the top of Home, outside the list (it scrolled away before)
        focus?.let { f -> androidx.compose.foundation.layout.Box(Modifier.padding(horizontal = 16.dp).padding(bottom = 8.dp)) {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) { FeatureSearch(f, nav, homeManager) } } }
        val homeList = androidx.compose.foundation.lazy.rememberLazyListState()
        HubScrollTop("servers", homeList)   // nav pick 2: re-tap Home = scroll to top
        LazyColumn(Modifier.weight(1f), state = homeList, contentPadding = PaddingValues(16.dp, 0.dp, 16.dp, 16.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
            item(key = "update") { UpdateBanner() }
            if (servers.isEmpty()) item { NoServerYet { nav.navigate("add") } }
            toast?.let { item { Text(it, color = MaterialTheme.colorScheme.primary, fontSize = 13.sp) } }
            r.error?.let { item { Text(it, color = Bad, fontSize = 13.sp) } }
            servers.forEach { s ->
                val ov = ovs[s.id]
                val link = links[s.id]
                val online = links.isOnline(s.id)
                val up = online && ov != null
                item(key = s.id) {
                    if (ov != null) {
                        // The pill and this card now use the same live link state. Cached numbers are still
                        // useful when offline, but HomeStatusPanel labels them as last-known, never "up".
                        Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                            HomeStatusPanel(s, ov, online) { Focus.id = s.id; nav.go("srv", s.id, "status") }
                            if (!online) AgentWakeButton(s, r) { toast = it }
                        }
                    } else {
                        Panel(onClick = { Focus.id = s.id; nav.toHub(Hub.SERVER) }) {
                            PanelHead(s.name, if (link == null) "… Connecting" else "○ Offline", if (link == null) Warn else Bad, small = true)
                            Lbl(when {
                                link == null -> "Looking for it…"
                                link.seen > 0 -> "Last seen ${agoShort(link.seen)} ago"
                                else -> link.error ?: "Not reachable"
                            }, mono = true)
                            Spacer(Modifier.height(8.dp))
                            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                if (link != null) HlButton(if (r.busy) "Reconnecting…" else "Reconnect", enabled = !r.busy) {
                                    r.run { toast = Repo.reconnect(s.id) }
                                }
                                if (s.mac.isNotBlank()) HlButton(if (s.game) "Wake & get ready" else "Wake up", fill = true) {
                                    if (s.game) Repo.wakeAndPrepare(s.id) else scope.launch { toast = Lan.wake(ctx, s) }
                                }
                                AgentWakeButton(s, r) { toast = it }
                            }
                        }
                    }
                }
                if (up && s.id == focus?.id && homeManager) item(key = s.id + "living") { LivingHeader(s.id) }   // 2026-12-02 (J1)
                if (up && s.id == focus?.id) item(key = s.id + "devices") { DeviceStrip(s.id, ov) }   // pick 35 (2026-12-07)
                if (up && s.id == focus?.id) item(key = s.id + "toggles") { QuickToggles(s.id, homeManager) { nav.navigate("inbox/" + android.net.Uri.encode(s.id)) } }   // idea 7 (2026-12-07)
                if (up && s.id == focus?.id) item(key = s.id + "tonight") { TonightStack(s.id, nav) }   // idea 2 (2026-12-07)
                if (up && s.id == focus?.id) item(key = s.id + "hero") { ContinueHero(s, nav) }   // 2026-12-02 (J5)
                if (up && s.id == focus?.id) item(key = s.id + "continue") { HomeContinue(s, nav) }   // 2.93: design A's Continue row
                if (up && s.id == focus?.id) item(key = s.id + "recent") { RecentOpenedRow(s.id, nav) }   // 2026-12-22 (QoL 2)
                if (up) {
                    val shownAlerts = AlertHides.visible(s.id, ov!!.alerts)
                    // The morning briefing is a card of its own above "Needs you", not one long alert line.
                    val brief = shownAlerts.firstOrNull { it.id.startsWith("brief:") }
                    val needs = shownAlerts.count { !it.id.startsWith("brief:") } + ov.pendingAccess.size
                    if (brief != null) item(key = s.id + "brief") { MorningCard(s.id, brief, nav) }
                    if (s.id == focus?.id && homeManager) item(key = s.id + "fornow") { AssistantForNowCard(s.id, nav) }   // 2026-11-30 assistant
                    if (s.id == focus?.id && homeManager) item(key = s.id + "inetdown") { InternetDownBanner(s.id) }   // 2026-12-02 (H16)
                    if (s.id == focus?.id && homeManager) item(key = s.id + "wherewasi") { WhereWasICard(s.id) }   // 2026-12-02 (E1)
                    if (s.id == focus?.id && homeManager) item(key = s.id + "seasondone") { SeasonFinishedCard(s.id) }   // 2026-12-02 (B4)
                    if (s.id == focus?.id && homeManager) item(key = s.id + "mesh") { MeshHomeRow(s.id) }   // 2026-12-02 mesh devices
                    item(key = s.id + "needs") { GroupLbl(if (needs == 0) "Needs you · all clear" else "Needs you · $needs") }
                    itemsSafe(ov.pendingAccess, key = { s.id + it.aid }) { a ->
                        AlertStrip(if (a.aid.startsWith("web:")) "◆ Web sign-in" else if (a.aid.startsWith("desk:")) "◆ Desktop app" else if (a.aid.startsWith("linkblk:")) "◆ Receive link paused" else if (a.aid.startsWith("drop:")) "◆ File received" else "◆ Pen",
                            a.text, P2.acc2, content = {
                                Spacer(Modifier.height(6.dp))
                                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                    HlButton("Deny", color = Bad) { r.run { Repo.approveAccess(s.id, a.aid, false); Repo.kick(s.id) } }
                                    HlButton("Allow", fill = true) { r.run { Repo.approveAccess(s.id, a.aid, true); Repo.kick(s.id) } }
                                }
                            })
                    }
                    // 2026-12-02 (J3, owner pick): the alerts are a swipe deck (right = fix, left = later), see AlertDeck.kt
                    item(key = s.id + "deck") {
                        AlertDeck(s.id, shownAlerts.filter { !it.id.startsWith("brief:") }, nav) { a ->
                            Focus.id = s.id
                            // Security alerts belong on the Security center, not the Overview tab. An unknown
                            // network device goes straight to its "Mark as known" dialog (owner request).
                            when {
                                a.id.startsWith("sec:dev:") -> nav.navigate("security/${android.net.Uri.encode(s.id)}/${android.net.Uri.encode(a.id.removePrefix("sec:dev:"))}")
                                a.id.startsWith("sec:") || a.id.startsWith("net:") -> nav.navigate("security/${android.net.Uri.encode(s.id)}")
                                // 2026-11-23 (owner: "View takes me to Overview, not the backups page"): each kind of
                                // alert opens the page that can fix it
                                a.id.startsWith("bk:") || a.id.startsWith("backup:") -> nav.navigate("backups/${android.net.Uri.encode(s.id)}")
                                a.id.startsWith("d:") -> nav.navigate("storage/${android.net.Uri.encode(s.id)}")
                                a.id.startsWith("c:") -> nav.go("srv", s.id, "containers")
                                a.id.startsWith("ready:") || a.id.startsWith("sort:") || a.id.startsWith("j:") ->
                                    nav.navigate("downloads/${android.net.Uri.encode(s.id)}")
                                // 2026-12-02 (owner): "missing files" / bit-rot alerts open File health with every file listed
                                a.id.startsWith("rot:") -> nav.navigate("panel/${android.net.Uri.encode(s.id)}/sentinel")
                                a.id.startsWith("acctreq:") -> nav.navigate("accounts/${android.net.Uri.encode(s.id)}")
                                a.id == "wan" || a.id == "temp" || a.id.startsWith("svc:") || a.id.startsWith("a:") ->
                                    nav.navigate("health/${android.net.Uri.encode(s.id)}")
                                else -> nav.go("srv", s.id, "status")
                            }
                        }
                    }
                    item(key = s.id + "hidden") { HiddenAlertsLink(s.id, ov.dismissed) }
                    item(key = s.id + "inbox") {
                        LaunchedEffect(ov.alerts) { AlertLog.record(s.id, ov.alerts) }
                        TextButton(onClick = { nav.navigate("alertsinbox/" + android.net.Uri.encode(s.id)) }) { Text("Alert history (30 days) ›") }
                    }
                }
                if (s.id == focus?.id) item(key = "suggest") { HomeSuggestions(s, nav, homeManager) }
                // 2026-12-17 (picks 1, 22; approved preview "Home cards"): phone nearly full, game mode
                if (s.id == focus?.id) item(key = "lowspace") { LowSpaceCard(s.id, nav) }
                if (up && s.id == focus?.id && homeManager) item(key = "gamemode") { GameModeCard(s.id) }
                if (s.id == focus?.id) item(key = "yours") {
                    HomeYours(s, nav, homeManager, ov?.actions ?: emptyList()) { toast = it }
                }
                if (s.id == focus?.id) item(key = "finddev") { FindDevicesCard(nav) }
                // 2026-12-07 (picks 38, 34): photos from this day in past years; today's timeline
                if (up && s.id == focus?.id && homeManager) item(key = "onthisday") { OnThisDayCard(s.id) }
                if (s.id == focus?.id) item(key = "today") {
                    TextButton(onClick = { nav.navigate("today/" + android.net.Uri.encode(s.id)) }) { Text("Today's timeline ›") }
                }
            }
        }
    }
    }  // PageRefresh
}

/** "Update available" strip: shown as soon as the server offers a newer version of this app. */
@Composable
fun UpdateBanner() {
    CrashBanner()
    val avail by Updater.available.collectAsState()
    val status by Updater.status.collectAsState()
    val (_, name, sid) = avail ?: return
    val ctx = LocalContext.current
    AlertStrip("⬆ Update available", "Homelab $name is ready on your server." + (status?.let { " $it" } ?: ""),
        Good, action = "Update") {
        val s = Repo.server(sid) ?: return@AlertStrip
        if (!Updater.mayInstall(ctx)) { ctx.startActivity(Updater.allowIntent(ctx)); return@AlertStrip }
        Updater.installNow(ctx, s)
    }
}

/** "The app closed unexpectedly last time" with the saved stack trace: Copy it (to send it on) or dismiss it. */
@Composable
fun CrashBanner() {
    val ctx = LocalContext.current
    var text by remember { mutableStateOf(CrashLog.last(ctx)) }
    val t = text ?: return
    val clip = androidx.compose.ui.platform.LocalClipboardManager.current
    var open by remember { mutableStateOf(false) }
    AlertStrip("⚠ The app closed unexpectedly last time", t.lineSequence().drop(1).firstOrNull().orEmpty().take(160), Warn,
        content = {
            if (open) Text(t.take(3000), fontSize = 10.sp, fontFamily = androidx.compose.ui.text.font.FontFamily.Monospace)
            Row(Modifier.sideScroll(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                // 2026-12-08 (owner: "easily start Claude Code on error"): hand the crash to Claude Code on the server
                HlButton("✨ Fix with Claude Code", small = true, fill = true) { startClaudeFix(ctx, null, null, "The app crashed. Stack trace:\n" + t.take(6000)); CrashLog.clear(ctx); text = null }
                HlButton("Copy details", small = true) { clip.setText(androidx.compose.ui.text.AnnotatedString(t)) }
                HlButton(if (open) "Hide" else "Show", small = true) { open = !open }
                HlButton("Dismiss", small = true) { CrashLog.clear(ctx); text = null }
            }
        })
}

private val P2 get() = ThemeState.palette

/** The confirm text for "Restart agent", with the one catch: a free quick tunnel changes address. */
fun restartAgentQuestion(ctx: android.content.Context, s: Server) =
    "Restart the Homelab agent on ${s.name}? The PC keeps running; the app reconnects by itself in about a minute." +
        if (!Net.onWifi(ctx) && s.url.contains("trycloudflare")) " You're away from home on a free quick tunnel: its address " +
            "changes, so you may only get back in once you're on home Wi-Fi." else ""

/** "192.168.1.50" from the saved Wi-Fi address. */
fun hostOf(s: Server): String? = s.lanUrl.substringAfter("//").substringBefore(':').takeIf { it.isNotBlank() }

fun agoShort(ms: Long): String {
    val m = ((System.currentTimeMillis() - ms) / 60_000).coerceAtLeast(0)
    return when { m < 1 -> "moments"; m < 60 -> "${m}m"; m < 1440 -> "${m / 60}h ${m % 60}m"; else -> "${m / 1440}d ${m % 1440 / 60}h" }
}

/** Switch to one of the four bottom-bar sections. */
fun NavHostController.toHub(h: Hub) = navigate(h.route) {
    popUpTo("servers") { saveState = true }
    launchSingleTop = true
    restoreState = true
}

@Composable
fun AddServerScreen(nav: NavHostController) {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    val status by Lan.status.collectAsState()
    var found by remember { mutableStateOf<List<Lan.Found>?>(null) }
    var picked by remember { mutableStateOf<Lan.Found?>(null) }
    var words by remember { mutableStateOf("") }
    var url by remember { mutableStateOf("") }
    var addrWords by remember { mutableStateOf("") }
    var error by remember { mutableStateOf<String?>(null) }
    fun scan() {
        error = null
        found = null
        scope.launch { runCatching { found = Lan.scan(ctx) }.onFailure { error = it.message; found = emptyList() } }
    }
    LaunchedEffect(Unit) { scan() }
    Scaffold(topBar = { BackBar("Add server", nav) }) { pad ->
        Column(Modifier.padding(pad).padding(16.dp).verticalScroll(rememberScrollState()).imePadding()) {
            SectionTitle("On this Wi-Fi")
            status?.let { Text(it) }
            found?.let { list ->
                if (list.isEmpty() && error == null) Text("No servers found. Is the agent running (install.sh)?")
                list.forEach { f ->
                    GlassListItem(
                        headlineContent = { Text(f.name) },
                        supportingContent = { Text(if (f.pairable) "${f.base} · pairing open" else "${f.base} · run ./pair.sh on it first") },
                        leadingContent = { Dot(if (f.pairable) Good else Warn) },
                        modifier = Modifier.clickable { picked = f },
                    )
                }
            }
            OutlinedButton(onClick = ::scan) { Text("Scan again") }
            picked?.let { f ->
                SectionTitle("Pair with ${f.name}")
                Text("Type the five words that install.sh (or ./pair.sh) printed.")
                OutlinedTextField(words, { words = it }, label = { Text("pairing words") }, singleLine = true, modifier = Modifier.fillMaxWidth())
                Button(onClick = {
                    error = null
                    scope.launch {
                        runCatching { Lan.pair(f, words) }
                            .onSuccess { Repo.saveServer(it); nav.popBackStack() }
                            .onFailure { error = it.message }
                    }
                }) { Text("Pair") }
            }
            SectionTitle("Or add by address")
            Text("The server's address (its tunnel, or http://ip:8791) and the five pairing words. Works away from home too.", style = MaterialTheme.typography.bodySmall)
            OutlinedTextField(url, { url = it }, label = { Text("https://… or http://192.168.…") }, singleLine = true, modifier = Modifier.fillMaxWidth())
            OutlinedTextField(addrWords, { addrWords = it }, label = { Text("pairing words") }, singleLine = true, modifier = Modifier.fillMaxWidth())
            val clip = androidx.compose.ui.platform.LocalClipboardManager.current
            TextButton(onClick = {
                // paste: the words (and the address, if "Server: <address>" came with them)
                val t = clip.getText()?.text.orEmpty()
                Regex("(?i)server:\\s*(\\S+)").find(t)?.let { url = it.groupValues[1] }
                val w = Regex("(?i)pairing words:\\s*(.+)").find(t)?.groupValues?.get(1) ?: t.takeIf { !it.contains("://") }.orEmpty()
                addrWords = w.trim().replace(Regex("\\s+"), " ")
            }) { Text("Paste words from clipboard") }
            OutlinedButton(enabled = url.isNotBlank() && addrWords.isNotBlank(), onClick = {
                error = null
                scope.launch {
                    runCatching { Lan.pair(Lan.lookup(url), addrWords) }
                        .onSuccess { Repo.saveServer(it); nav.popBackStack() }
                        .onFailure { error = it.message ?: "Could not pair" }
                }
            }) { Text("Pair") }
            error?.let { Text(it, color = Bad) }
        }
    }
}

// ---------------------------------------------------------------------------- server sections (shown by ServerHub.kt)

@Composable
internal fun ContainersTab(id: String, ov: Overview, nav: NavHostController) {
    var query by rememberSaveable { mutableStateOf("") }
    var filter by rememberSaveable { mutableIntStateOf(0) }
    val list = ov.containers.filter { c ->
        (query.isBlank() || Fuzzy.matches(query, c.name) || c.image.contains(query, true)) &&
            when (filter) { 1 -> c.running; 2 -> !c.running; 3 -> c.bad; else -> true }
    }
    Column {
        if (ov.dockerError.isNotBlank()) Text(ov.dockerError, color = Bad, modifier = Modifier.padding(16.dp))
        SearchField(query, { query = it }, label = { Text("Search containers") }, singleLine = true,
            modifier = Modifier.fillMaxWidth().padding(horizontal = 16.dp))
        Row(Modifier.sideScroll().padding(horizontal = 12.dp), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            listOf("All ${ov.containers.size}", "Running ${ov.containers.count { it.running }}",
                "Stopped ${ov.containers.count { !it.running }}", "Problems ${ov.containers.count { it.bad }}").forEachIndexed { i, label ->
                FilterChip(selected = filter == i, onClick = { filter = i }, label = { Text(label) })
            }
        }
        LazyColumn {
            itemsSafe(list, key = { it.name }) { c ->
                GlassListItem(
                    headlineContent = { Text(c.name) },
                    supportingContent = { Text("${c.status}\n${c.image}", maxLines = 2, overflow = TextOverflow.Ellipsis) },
                    leadingContent = { Dot(if (c.bad) Bad else if (c.running) Good else Color.Gray, 12) },
                    trailingContent = { if (c.ports.isNotEmpty()) Text(c.ports.joinToString(" "), style = MaterialTheme.typography.labelSmall) },
                    modifier = Modifier.clickable { nav.go("container", id, c.name) },
                )
                HorizontalDivider()
            }
        }
    }
}

@Composable
internal fun AppsTab(id: String, ov: Overview, nav: NavHostController) {
    val ctx = LocalContext.current
    LazyColumn {
        if (ov.apps.isEmpty()) item { Text("Add [[apps]] in the agent's config.toml, or publish ports from containers.", modifier = Modifier.padding(16.dp)) }
        itemsSafe(ov.apps, key = { it.name }) { a ->
            GlassListItem(
                headlineContent = { Text(a.name) },
                supportingContent = { Text(if (a.ok) "Up · ${a.ms} ms${if (a.code > 0) " · HTTP ${a.code}" else ""}\n${a.url}" else "Not answering\n${a.url}") },
                leadingContent = { Dot(if (a.ok) Good else Bad, 12) },
                trailingContent = {
                    Row {
                        if (a.container.isNotBlank()) TextButton(onClick = { nav.go("container", id, a.container) }) { Text("Container") }
                        TextButton(onClick = { openUrl(ctx, a.url) }) { Text("Open") }
                    }
                },
            )
            HorizontalDivider()
        }
        item { Text("“Open” works on the home Wi-Fi (these are local addresses).", style = MaterialTheme.typography.bodySmall, modifier = Modifier.padding(16.dp)) }
    }
}

@Composable
internal fun ActionsTab(id: String, ov: Overview, nav: NavHostController, confirm: Confirm) {
    val r = rememberRunner()
    LazyColumn(contentPadding = PaddingValues(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        item { OutlinedButton(onClick = { nav.navigate("actionsedit/" + android.net.Uri.encode(id)) }) { Text("Add or change actions") } }
        item { OutlinedButton(onClick = { nav.navigate("compute/" + android.net.Uri.encode(id)) }) { Text("Other machines (gaming PC, AI)") } }
        if (ov.actions.isEmpty()) item { Text("No actions yet. Add one with the button above (managers), or list [[actions]] in the agent's config.toml.") }
        itemsSafe(ov.actions, key = { it.id }) { a ->
            Panel {
                Row(Modifier, verticalAlignment = Alignment.CenterVertically) {
                    Column(Modifier.weight(1f)) {
                        Text(a.name, fontWeight = FontWeight.SemiBold)
                        if (a.background) Text("Starts in the background", style = MaterialTheme.typography.bodySmall)
                    }
                    Button(onClick = {
                        val go = { r.run { nav.go("job", id, Repo.runAction(id, a.id)) } }
                        if (a.confirm) confirm.ask("Run “${a.name}”?") { go() } else go()
                    }) { Text("Run") }
                }
            }
        }
        item { ErrorText(r) }
        if (ov.jobs.isNotEmpty()) {
            item { SectionTitle("Recent") }
            itemsSafe(ov.jobs, key = { "j" + it.id }) { j ->
                GlassListItem(
                    headlineContent = { Text(j.name) },
                    supportingContent = { Text(if (!j.done) "Running…" else if (j.code == 0) "Done" else "Exit ${j.code}") },
                    leadingContent = { Dot(if (!j.done) Warn else if (j.code == 0) Good else Bad) },
                    modifier = Modifier.clickable { nav.go("job", id, j.id) },
                )
            }
        }
    }
}

@Composable
internal fun ProcessesTab(id: String, confirm: Confirm) {
    var procs by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    val r = rememberRunner()
    LaunchedEffect(id) {
        while (true) {
            runCatching { procs = Repo.processes(id) ?: emptyList() }
            delay(4_000)
        }
    }
    LazyColumn {
        item {
            Row(Modifier.padding(horizontal = 16.dp, vertical = 8.dp)) {
                Text("Process", Modifier.weight(1f), fontWeight = FontWeight.SemiBold)
                Text("CPU", Modifier.width(56.dp), fontWeight = FontWeight.SemiBold)
                Text("RAM", Modifier.width(56.dp), fontWeight = FontWeight.SemiBold)
            }
        }
        itemsSafe(procs, key = { it.optInt("pid") }) { p ->
            Row(
                Modifier.fillMaxWidth().clickable {
                    confirm.ask("End ${p.optString("n")} (PID ${p.optInt("pid")})?") { r.run { Repo.kill(id, p.optInt("pid")) } }
                }.padding(horizontal = 16.dp, vertical = 10.dp),
            ) {
                Column(Modifier.weight(1f)) {
                    Text(p.optString("n"), maxLines = 1, overflow = TextOverflow.Ellipsis)
                    Text("PID ${p.optInt("pid")} · ${p.optString("u")}", style = MaterialTheme.typography.bodySmall)
                }
                Text("${p.optDouble("c")}%", Modifier.width(56.dp))
                Text("${p.optDouble("m")}%", Modifier.width(56.dp))
            }
            HorizontalDivider()
        }
        item { ErrorText(r) }
        item { Text("Tap a process to end it.", style = MaterialTheme.typography.bodySmall, modifier = Modifier.padding(16.dp)) }
    }
}

// ---------------------------------------------------------------------------- container & job

@Composable
fun ContainerScreen(id: String, name: String, nav: NavHostController) {
    val ovs by Repo.overviews.collectAsState()
    val c = ovs[id]?.containers?.firstOrNull { it.name == name }
    val s = Repo.server(id)
    val ctx = LocalContext.current
    var lines by rememberSaveable { mutableIntStateOf(100) }
    var detail by remember { mutableStateOf<JSONObject?>(null) }
    var refresh by remember { mutableIntStateOf(0) }
    val r = rememberRunner()
    val confirm = rememberConfirm()
    LaunchedEffect(name, lines, refresh) { runCatching { detail = Repo.container(id, name, lines) } }
    Scaffold(topBar = { BackBar(name, nav) { IconButton(onClick = { refresh++ }) { Icon(Icons.Default.Refresh, "Refresh") } } }) { pad ->
        Column(Modifier.padding(pad).padding(16.dp).verticalScroll(rememberScrollState())) {
            Panel {
                Column {
                    StatusLine(if (c?.bad == true) Bad else if (c?.running == true) Good else Color.Gray, c?.status ?: "…")
                    Text(c?.image ?: "", style = MaterialTheme.typography.bodySmall)
                    detail?.optJSONObject("stats")?.takeIf { it.length() > 0 }?.let { st ->
                        Spacer(Modifier.height(8.dp))
                        Text("CPU ${st.optString("cpu")}   RAM ${st.optString("memp")} (${st.optString("mem")})")
                        Text("Net ${st.optString("net")}   Disk ${st.optString("io")}   PIDs ${st.optString("pids")}", style = MaterialTheme.typography.bodySmall)
                    }
                    Spacer(Modifier.height(8.dp))
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        if (c?.running == true) {
                            Button(onClick = { confirm.ask("Restart $name?") { r.run { Repo.docker(id, name, "restart"); refresh++ } } }) { Text("Restart") }
                            OutlinedButton(onClick = { confirm.ask("Stop $name?") { r.run { Repo.docker(id, name, "stop"); refresh++ } } },
                                colors = ButtonDefaults.outlinedButtonColors(contentColor = Bad)) { Text("Stop") }
                        } else {
                            Button(onClick = { r.run { Repo.docker(id, name, "start"); refresh++ } }) { Text("Start") }
                        }
                    }
                    if (r.busy) Text("Working…")
                    ErrorText(r)
                    c?.ports?.takeIf { it.isNotEmpty() }?.let { ports ->
                        val host = s?.lanUrl?.substringAfter("//")?.substringBefore(':').orEmpty()
                        Row(Modifier.sideScroll(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                            ports.forEach { p -> AssistChip(onClick = { openUrl(ctx, "http://$host:$p") }, label = { Text("Open :$p") }) }
                        }
                    }
                }
            }
            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                listOf(50, 100, 200).forEach { n -> FilterChip(selected = lines == n, onClick = { lines = n }, label = { Text("$n lines") }) }
            }
            key(lines) {
                LiveLog("Logs") { after, errors -> Repo.containerLogsFollow(id, name, lines, after, errors) }
            }
        }
    }
}

@Composable
fun JobScreen(id: String, jobId: String, nav: NavHostController) {
    var job by remember { mutableStateOf<Job?>(null) }
    var gone by remember { mutableStateOf(false) }
    LaunchedEffect(jobId) {
        // Review DL-03: stop on 404 (job forgotten by an older agent) and back off on errors instead of 1 s forever.
        var wait = 1_000L
        while (true) {
            val got = runCatching { Repo.job(id, jobId) }
            got.onSuccess { job = it; wait = 1_000L }
            if ((got.exceptionOrNull() as? Api.HttpError)?.code == 404) { gone = true; break }
            if (job?.done == true) break
            if (got.isFailure) wait = (wait * 2).coerceAtMost(15_000L)
            delay(wait)
        }
    }
    val j = job
    Scaffold(topBar = { BackBar(j?.name ?: "Job", nav) }) { pad ->
        Column(Modifier.padding(pad).padding(16.dp).verticalScroll(rememberScrollState())) {
            StatusLine(
                if (gone) Bad else if (j?.done != true) Warn else if (j.code == 0) Good else Bad,
                when { gone -> "The server no longer knows this job (it restarted). Run it again if needed."
                    j == null -> "Loading…"; !j.done -> "Running…"; j.code == 0 -> "Finished"
                    j.code == -1 -> "Stopped: the server restarted while it ran"; else -> "Failed (exit ${j.code})" },
            )
            Spacer(Modifier.height(8.dp))
            Text(
                j?.out?.joinToString("\n")?.ifBlank { "(no output)" } ?: "",
                fontFamily = FontFamily.Monospace, fontSize = 12.sp, color = ThemeState.palette.text,
                modifier = Modifier.fillMaxWidth().background(ThemeState.palette.fill, RoundedCornerShape(10.dp)).padding(10.dp),
            )
        }
    }
}

// ---------------------------------------------------------------------------- settings

/** 2026-12-20 (owner: "very long, very crowded, hard to understand"): the phone's settings as a short menu; every entry is a small page
 *  of its own. What belongs to reading, watching or downloading lives there now; [route] leads to it when somebody searches here. */
internal class SettingsPart(val key: String, val title: String, val sub: String, val words: String, val route: String = "")
/** How alerts arrive while the app is closed; the place in the list is what is saved. */
internal val ALERT_WAYS = listOf("Off", "Check every 15 minutes", "Instant (keeps a tiny connection open)", "Push (a UnifiedPush app such as ntfy; no Google)")

internal val SETTINGS_PARTS = listOf(
    SettingsPart("theme", "Theme and colours", "Look, light or dark, high contrast, night colours", "copper aurora sakura nordic sunset arcade calm tonal forest oled black colour blind color"),
    SettingsPart("text", "Language and text size", "Portuguese, Spanish, French, German; bigger letters", "font big small idioma lingua sprache langue"),
    SettingsPart("sky", "Sky and effects", "Background, stars, motion, icons", "wallpaper nebula galaxy animation look extras"),
    SettingsPart("touch", "Sound and touch", "Vibration, soft sounds", "haptic vibrate click feel"),
    SettingsPart("alerts", "Notifications", "Alerts while the app is closed, alert digest", "push quiet ntfy notification"),
    SettingsPart("away", "Take it with you", "Keep what you follow on this phone for when you are away", "offline anime manga books download travel send back"),
    SettingsPart("alone", "Without the server", "Use the app on this phone alone", "no-server mode standalone"),
    SettingsPart("shortcuts", "Shortcuts", "NFC tags, widget buttons", "tag home screen widget"),
    SettingsPart("connection", "Connection and data", "Tailscale, data used, encryption", "vpn tunnel wifi security traffic"),
    SettingsPart("updates", "App updates", "New versions of this app", "version install"),
    SettingsPart("move", "Move to a new phone", "Take everything with you", "transfer copy new device"),
    SettingsPart("", "Reading settings", "Read › More", "page turn effect warm night books cache kept", "group/{id}/read"),
    SettingsPart("", "Watching settings", "Watch › More", "skip intro recap series episodes", "group/{id}/watch"),
    SettingsPart("", "Download quality", "Server › Downloads", "4k 2k 1080p original compact films series", "downloadshub/{id}"),
)

/** Settings that sit at the bottom of the place they belong to. */
@Composable
internal fun PlaceSettings(gid: String) {
    val ctx = LocalContext.current
    if (gid == "read") {
            GroupLbl("Settings")
            SwitchRow("Page turn effect", "Manga pages flip in; book pages get a turning shade", PageTurn.on) { PageTurn.set(ctx, it) }
            SwitchRow("Warm reading at night", "From 20:00 to 07:00 book pages turn warmer and the reader's bars dim", NightWarm.enabled) { NightWarm.set(it) }
            SectionTitle("Books on this phone")
            BookCacheSetting()
    }
    if (gid == "watch") {
            GroupLbl("Settings")
            var autoSkip by remember { mutableStateOf(PlayLanguage.autoSkip(ctx)) }   // 2026-12-08 improvement 9
            SwitchRow("Skip intros and recaps by themselves", "Only where the server found them; the Skip button stays for the rest", autoSkip) { PlayLanguage.setAutoSkip(ctx, it); autoSkip = it }
    }
    if (gid == "downloads") {
            SectionTitle("Download quality")
            Text("Default quality for new films and series. Every Add & download button also has the choice.",
                style = MaterialTheme.typography.bodySmall)
            var qFilm by remember { mutableStateOf(DownloadQuality.default(film = true)) }
            var qSeries by remember { mutableStateOf(DownloadQuality.default(film = false)) }
            Lbl("Films", modifier = Modifier.padding(top = 6.dp))
            QualityPicker(qFilm, { qFilm = it; DownloadQuality.setDefault(true, it) })
            Lbl("Series and anime", modifier = Modifier.padding(top = 6.dp))
            QualityPicker(qSeries, { qSeries = it; DownloadQuality.setDefault(false, it) })
    }
}

@Composable
fun SettingsScreen(nav: NavHostController, part: String = "") {
    val prefs = Repo.prefs
    val ctx = LocalContext.current
    var alerts by remember { mutableIntStateOf(prefs.alerts) }
    var autoTs by remember { mutableStateOf(prefs.autoTailscale) }
    val allServers by Repo.servers.collectAsState()
    val allLinks by Repo.links.collectAsState()
    val focus = Focus.resolve(allServers, allLinks)
    var q by remember { mutableStateOf("") }
    // 2026-12-21: the shortcut entries (Reading settings…) have key "", so part "" must not match them: it is the main menu
    val here = SETTINGS_PARTS.firstOrNull { it.key.isNotEmpty() && it.key == part }
    Scaffold(topBar = { BackBar(here?.title ?: "Settings", nav) }) { pad ->
        Column(Modifier.padding(pad).verticalScroll(rememberScrollState()).padding(16.dp)) {
            if (here == null) {
                SearchField(q, { q = it }, placeholder = { Text("Search settings: dark, theme, alerts…") }, singleLine = true, modifier = Modifier.fillMaxWidth())
                val open = { to: String ->
                    if ("{id}" in to) focus?.let { fs -> nav.navigate(to.replace("{id}", android.net.Uri.encode(fs.id))) }
                    else nav.navigate(if (to == "guides") to else "settings/$to")
                }
                if (q.isBlank()) SettingsHome { open(it) }
                else {
                    val hits = SETTINGS_PARTS.filter { Fuzzy.matches(q, it.title + " " + it.sub + " " + it.words) || Fuzzy.matches(q, Lang.tr(it.title) + " " + Lang.tr(it.sub)) }
                    if (hits.isEmpty()) Lbl("Nothing called “$q” here.")
                    hits.forEach { p -> ListRow(p.title, p.sub, onClick = { open(p.route.ifEmpty { p.key }) }) }
                }
            } else Panel {
            if (part == "theme") {
            SectionTitle("Theme")
            ChipRow { AppTheme.entries.forEach { th -> HlChip(th.label, ThemeState.theme == th) { ThemeState.set(ctx, th) } } }
            Text(ThemeState.theme.blurb, style = MaterialTheme.typography.bodySmall, color = ThemeState.palette.mute)
            SectionTitle("Light or dark")
            ChipRow { ThemeMode.entries.forEach { m -> HlChip(m.label, ThemeState.mode == m) { ThemeState.setMode(ctx, m) } } }
            if (ThemeState.theme == AppTheme.ORBIT) {
                // 2026-12-07 (owner: "add the color picker to settings")
                SectionTitle("Colours")
                ChipRow { OrbitColors.PRESETS.forEach { (name, pk) -> HlChip(name, OrbitColors.pick == pk) { OrbitColors.set(ctx, pk) } } }
                val pk = OrbitColors.pick
                listOf(Triple("Accent", pk.accH, 0f..360f), Triple("Second accent", pk.acc2H, 0f..360f), Triple("Background tint", pk.bgH, 0f..360f),
                    Triple("Background brightness", pk.bgL, 2f..20f), Triple("Frost (see-through cards)", pk.frost, 35f..85f)).forEachIndexed { i, (label, v, range) ->
                    Lbl("$label · ${v.toInt()}")
                    androidx.compose.material3.Slider(v, { nv ->
                        OrbitColors.set(ctx, when (i) { 0 -> pk.copy(accH = nv); 1 -> pk.copy(acc2H = nv); 2 -> pk.copy(bgH = nv); 3 -> pk.copy(bgL = nv); else -> pk.copy(frost = nv) })
                    }, valueRange = range)
                }
                TextButton(onClick = { OrbitColors.set(ctx, OrbitColors.MARS) }) { Text("Back to Mars Dusk") }
            }
            SwitchRow("Colour-blind friendly signals", "Good, check and bad become blue, yellow and orange", ThemeState.safe) { ThemeState.setSafe(ctx, it) }
            SwitchRow("Colours from the cover", "The accent follows the artwork of what is playing", ThemeState.followCover) { ThemeState.setFollowCover(ctx, it) }
            SwitchRow("Night colours", "23:00 to 07:00: warm amber text and a darker sky", NightColours.on) { NightColours.set(ctx, it) }
            focus?.let { fs -> ListRow("More themes", "The Extras store: themes, looks and shortcut packs", onClick = { nav.navigate("extras/" + android.net.Uri.encode(fs.id)) }) }
            }
            if (part == "text") {
            SectionTitle("Language")
            ChipRow { (listOf("" to "Follow the phone", "en" to "English") + remember { Lang.available(ctx) }).forEach { (k, l) -> HlChip(l, Lang.choice == k) { Lang.set(ctx, k) } } }
            SectionTitle("Text size")
            ChipRow { TextSize.steps.forEach { (v, l) -> HlChip(l, TextSize.scale == v) { TextSize.set(ctx, v) } } }
            }
            if (part == "sky") {
            // 2026-12-06: the Glass orbit sky (SpaceSky.kt)
            if (ThemeState.palette.backdrop == Backdrop.SPACE) {
                Lbl("Sky")
                // 2026-12-08 (pick D): tap several to stack them - e.g. Nebula + Spiral galaxy puts the galaxy over the nebula
                ChipRow { SkyPrefs.KINDS.forEach { (k, l) -> HlChip(l, k in SkyPrefs.kinds) { SkyPrefs.toggle(ctx, k) } } }
                Text("Tap more than one to layer them. Each extra layer costs a little speed.", style = MaterialTheme.typography.bodySmall, color = ThemeState.palette.mute)
                Lbl("Sky motion")
                ChipRow {
                    listOf(0f to "Still", 1f to "Calm", 2f to "Lively").forEach { (v, l) -> HlChip(l, SkyPrefs.motion == v) { SkyPrefs.setMotion(ctx, v) } }
                }
                // 2026-12-07 (pick 39): the same sky as the phone's live wallpaper
                HlButton("Use the sky as wallpaper") {
                    runCatching {
                        ctx.startActivity(android.content.Intent(android.app.WallpaperManager.ACTION_CHANGE_LIVE_WALLPAPER)
                            .putExtra(android.app.WallpaperManager.EXTRA_LIVE_WALLPAPER_COMPONENT,
                                android.content.ComponentName(ctx, SkyWallpaperService::class.java)))
                    }.onFailure { runCatching { ctx.startActivity(android.content.Intent(android.app.WallpaperManager.ACTION_LIVE_WALLPAPER_CHOOSER)) } }
                }
            }
            // 2026-12-07 (Orbit Picks III): icon style and the look extras, each can be switched off
            SectionTitle("Look extras")
            LookExtrasSettings()
            }
            if (part == "away") {
            // 2026-12-08 (owner: "save all the followed mangas to the phone ... same for animes and books; when I get back,
            // update the server with all the new info"): Away.kt
            var keepF by remember { mutableStateOf(Away.keepOn(ctx)) }
            SwitchRow("Keep what you follow on this phone", "Every unread chapter of the manga you follow, the next episodes of your anime and the books you are reading are copied to the phone whenever it can reach the server (home Wi-Fi, hotspot or Tailscale - never mobile internet). Without the server they still open, and what you read or change meanwhile goes to the server when it is back.", keepF) {
                Away.setKeep(ctx, it); keepF = it
            }
            var ahead by remember { mutableStateOf(Away.animeAhead(ctx)) }
            var leaveW by remember { mutableStateOf(Away.leaveWatched(ctx)) }   // improvement 2
            SwitchRow("Watched episodes leave the phone", "2 days after Jellyfin counts an episode as watched, its phone copy is removed. A series can keep them (its page, Season row).", leaveW) {
                Away.setLeaveWatched(ctx, it); leaveW = it
            }
            Lbl("Anime episodes kept ahead")
            ChipRow { listOf(1, 3, 5, 10).forEach { n -> HlChip("$n", ahead == n) { Away.setAnimeAhead(ctx, n); ahead = n } } }
            val pend by Away.pending.collectAsState()
            focus?.let { fs ->
                val waiting = pend[fs.id] ?: 0
                if (waiting > 0) Text("$waiting change(s) made away from the server are waiting to be sent.", style = MaterialTheme.typography.bodySmall, color = ThemeState.palette.acc)
                var keepMsg by remember { mutableStateOf<String?>(null) }
                var working by remember { mutableStateOf(false) }
                val sc = rememberCoroutineScope()
                // 2026-12-08 (owner: "a button to easily download all mangas to the phone, and a button to move everything
                // back to the server with all the info from while it was offline")
                HlButton("⤓ Download all manga to this phone", fill = true, enabled = !working, modifier = Modifier.fillMaxWidth()) {
                    Away.bg.launch { working = true; keepMsg = runCatching { Away.topUp(ctx, fs.id, force = true, allManga = true) { keepMsg = it } }.getOrElse { it.message ?: "Could not start" }; working = false }
                }
                Text("Every unread chapter of every series on the server, plus the next episodes of what you watch and the books you are reading. Read chapters are skipped to save room.",
                    style = MaterialTheme.typography.bodySmall, color = ThemeState.palette.mute)
                HlButton("⤒ Send everything back to the server", enabled = !working, modifier = Modifier.fillMaxWidth()) {
                    Away.bg.launch { working = true; keepMsg = "Sending…"; keepMsg = runCatching { Away.sendBack(fs.id) }.getOrElse { it.message ?: "Could not send" }; working = false }
                }
                Text("Follows, likes, statuses, what you read, watched and listened to while the server was away. This also happens by itself when the server is back.",
                    style = MaterialTheme.typography.bodySmall, color = ThemeState.palette.mute)
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    HlButton("Only what I follow", small = true, enabled = !working) { Away.bg.launch { working = true; keepMsg = runCatching { Away.topUp(ctx, fs.id, force = true) { keepMsg = it } }.getOrElse { it.message ?: "Could not check" }; working = false } }
                    HlButton("Downloads on the phone", small = true) { nav.navigate("downloaded") }
                }
                keepMsg?.let { Text(it, style = MaterialTheme.typography.bodySmall, color = ThemeState.palette.acc) }
            }
            }
            if (part == "alone") {
            var noServer by remember { mutableStateOf(PhoneOnly.noServer) }
            // 2026-12-08 (owner: "when I turn on no-server mode, first make a copy of all the manga and anime on the server and
            // my progress, so I can keep looking for new releases and read correctly; no files, just progress and lists")
            var snapMsg by remember { mutableStateOf<String?>(null) }
            var snapAsk by remember { mutableStateOf(false) }
            val realServer = focus?.takeIf { !PhoneOnly.isPhone(it.id) } ?: allServers.firstOrNull { !PhoneOnly.isPhone(it.id) }
            fun snapshot(then: () -> Unit = {}) {
                val sv = realServer ?: run { snapMsg = "No server to copy from."; return }
                Away.bg.launch {
                    snapMsg = "Copying…"
                    snapMsg = runCatching { PhoneOnly.snapshotFrom(sv.id) { snapMsg = it } }.getOrElse { "Could not copy: " + (it.message ?: "no answer") }
                    kotlinx.coroutines.withContext(kotlinx.coroutines.Dispatchers.Main) { then() }
                }
            }
            SwitchRow("Use the app without the server", "Manga and anime come straight from the internet to this phone; what is kept on the phone still plays. Switch off to go back to your server.", noServer) {
                if (it && realServer != null) snapAsk = true else { PhoneOnly.setNoServer(it); noServer = it }
            }
            if (snapAsk) androidx.compose.material3.AlertDialog(onDismissRequest = { snapAsk = false },
                title = { Text("Copy your lists first?") },
                text = { Text("Copies the manga you follow (and the last chapter you read in each), your liked shelf, your reading places and your anime list (with the next episode of each) from ${realServer?.name ?: "the server"} to this phone. No files - so the app keeps finding new chapters and knows where you are. Takes a few seconds.") },
                confirmButton = { HlButton("Copy, then switch", small = true, fill = true) { snapAsk = false; snapshot { PhoneOnly.setNoServer(true); noServer = true } } },
                dismissButton = { HlButton("Switch without copying", small = true) { snapAsk = false; PhoneOnly.setNoServer(true); noServer = true } })
            if (realServer != null) HlButton("⇅ Copy my manga and anime lists to this phone", small = true) { snapshot() }
            // 2026-12-17 (phone-only pick 5): back to the server - what you followed while on this phone
            if (realServer != null && (PhoneOnly.follows().isNotEmpty() || PhoneOnly.animeList().isNotEmpty())) HlButton("⇅ Hand what I followed on this phone to the server", small = true) {
                Away.bg.launch { snapMsg = runCatching { PhoneOnly.handTo(realServer.id) { snapMsg = it } }.getOrElse { "Could not hand over: " + (it.message ?: "no answer") } }
            }
            Text("Last copy: " + PhoneOnly.snapshotLabel(), style = MaterialTheme.typography.bodySmall, color = ThemeState.palette.mute)
            snapMsg?.let { Text(it, style = MaterialTheme.typography.bodySmall, color = ThemeState.palette.acc) }
            // 2026-12-13 (owner: "standalone phone mode works almost completely like the server"): PhoneWatch.kt
            Lbl("While on this phone only (every 6 h on Wi-Fi)")
            var pwManga by remember { mutableStateOf(PhoneWatch.mangaOn(ctx)) }
            SwitchRow("Save new chapters of the manga you follow", "Like the server's follow list: new English chapters from MangaDex come to this phone with a notification.", pwManga) {
                PhoneWatch.setMangaOn(ctx, it); pwManga = it
            }
            var pwAnime by remember { mutableStateOf(PhoneWatch.animeOn(ctx)) }
            SwitchRow("Download new episodes of your anime", "Like Sonarr: when a new episode of an anime in your list airs, the best-seeded 1080p release starts in this phone's torrent downloads.", pwAnime) {
                PhoneWatch.setAnimeOn(ctx, it); pwAnime = it
            }
            var pwMsg by remember { mutableStateOf<String?>(null) }
            val pwScope = androidx.compose.runtime.rememberCoroutineScope()
            HlButton("Look for new chapters and episodes now", small = true) {
                pwMsg = "Looking…"; pwScope.launch { pwMsg = runCatching { PhoneWatch.run(ctx) }.getOrElse { friendlyError(it) } }
            }
            pwMsg?.let { Text(it, style = MaterialTheme.typography.bodySmall, color = ThemeState.palette.acc) }
            Text("Only the server does: other manga sites, film/series wanted lists, transcoding, AI, photos backup, Docker and VMs.",
                style = MaterialTheme.typography.bodySmall, color = ThemeState.palette.mute)
            }
            if (part == "updates") {
            val upd by Updater.status.collectAsState()
            val ur = rememberRunner()
            var auto by remember { mutableStateOf(prefs.autoUpdate) }
            Row(Modifier.fillMaxWidth().clickable { auto = !auto; prefs.autoUpdate = auto }, verticalAlignment = Alignment.CenterVertically) {
                Switch(checked = auto, onCheckedChange = { auto = it; prefs.autoUpdate = it })
                Text("  Install new versions from your server automatically", style = MaterialTheme.typography.bodyMedium)
            }
            var wifiOnly by remember { mutableStateOf(prefs.updateWifiOnly) }
            Row(Modifier.fillMaxWidth().clickable { wifiOnly = !wifiOnly; prefs.updateWifiOnly = wifiOnly }, verticalAlignment = Alignment.CenterVertically) {
                Switch(checked = wifiOnly, onCheckedChange = { wifiOnly = it; prefs.updateWifiOnly = it })
                Text("  Only on Wi-Fi (updates are about 40 MB)", style = MaterialTheme.typography.bodyMedium)
            }
            Text("Installed: version ${runCatching { ctx.packageManager.getPackageInfo(ctx.packageName, 0).versionName }.getOrNull()}" +
                (upd?.let { " · $it" } ?: ""), style = MaterialTheme.typography.bodySmall)
            if (!Updater.mayInstall(ctx)) {
                Text("Android must allow Homelab to install its own updates (once).", style = MaterialTheme.typography.bodySmall, color = Warn)
                TextButton(onClick = { ctx.startActivity(Updater.allowIntent(ctx)) }) { Text("Allow updates") }
            }
            TextButton(enabled = !ur.busy && Repo.servers.value.isNotEmpty(), onClick = {
                Updater.installNow(ctx, Repo.servers.value.first())
            }) { Text(if (ur.busy) "Checking…" else "Check for updates now") }
            ur.error?.let { ErrorFix(it) }
            }
            if (part == "touch") {
            SectionTitle("Feel (vibration on taps)")
            ChipRow { listOf("Off", "Light", "Medium", "Strong").forEachIndexed { i, l -> HlChip(l, Haptics.strength == i) { Haptics.set(ctx, i) } } }
            SwitchRow("Soft sounds", "A quiet click on taps, pulls and finished things (uses the phone's touch-sound volume)", FeelPrefs.sounds) { FeelPrefs.switchSounds(it) }
            }
            if (part == "alerts") {
            SectionTitle("Alerts while the app is closed")
            ALERT_WAYS.forEachIndexed { i, label ->
                Row(Modifier.fillMaxWidth().heightIn(min = 44.dp).clickable { alerts = i; AlertService.choose(ctx, i) }, verticalAlignment = Alignment.CenterVertically) {
                    RadioButton(selected = alerts == i, onClick = null)
                    Text(label, modifier = Modifier.padding(start = 10.dp))
                }
            }
            if (alerts == 3) PushSetup()
            var digestOn by remember { mutableStateOf(Alerts.digest(ctx)) }
            SwitchRow("Alert digest", if (digestOn) "One summary notification collects ordinary alerts; security and Approve/Deny still come one by one"
                else "Every alert is its own notification", digestOn) { on -> digestOn = on; Alerts.setDigest(ctx, on) }
            }
            if (part == "shortcuts") {
            ListRow("NFC tags", "Hold the phone to a tag to open a page or start an action", onClick = { (Focus.resolve(Repo.servers.value, Repo.links.value)?.id)?.let { nav.navigate("nfc/" + android.net.Uri.encode(it)) } })
            SectionTitle("Home screen widget")
            Text("Add Homelab widgets from the home screen's widget list: status, quick actions, alert count, Continue, Downloads and Health. " +
                "They refresh with the app's own sync. The four quick-action buttons:", style = MaterialTheme.typography.bodySmall)
            var quick by remember { mutableStateOf(Widgets.quick(ctx)) }
            quick.forEachIndexed { slot, cur ->
                Lbl("Button ${slot + 1}")
                ChipRow { Widgets.ACTIONS.forEach { (k, label) -> HlChip(label, cur == k) { quick = quick.toMutableList().also { it[slot] = k }; Widgets.setQuick(ctx, quick) } } }
            }
            }
            if (part == "connection") {
            SectionTitle("Connection")
            SwitchRow("Automatic Tailscale", if (autoTs)
                "Turn on the phone's Tailscale VPN once when a big file would otherwise use the tunnel; never turns it off"
                else "Off by default; the manual “Turn on Tailscale” button stays available", autoTs) { on ->
                autoTs = on
                prefs.autoTailscale = on
            }
            // 2026-12-06 (P8): opt-in; only when the server's home address answers in its own Wi-Fi subnet
            val tsPrefs = remember { ctx.getSharedPreferences("prefs", android.content.Context.MODE_PRIVATE) }
            var tsOffHome by remember { mutableStateOf(tsPrefs.getBoolean("ts_auto_off_home", false)) }
            SwitchRow("Tailscale off at home", if (tsOffHome) "Turns the phone's Tailscale off when you are on the home Wi-Fi (at most every 30 min). " +
                "It comes back on by itself for big files away from home." else "Off: Tailscale stays as you left it", tsOffHome) { on ->
                tsOffHome = on; tsPrefs.edit().putBoolean("ts_auto_off_home", on).apply()
            }
            SectionTitle("Data")
            Text("Used by this app: ${sizeLabel(prefs.trafficBytes)} (estimated)")
            TextButton(onClick = { prefs.trafficBytes = 0 }) { Text("Reset") }
            SectionTitle("Security")
            Text(
                "Everything between this phone and your servers is end-to-end encrypted (AES-256-GCM). " +
                    "Servers only run the actions you list in their config.toml.",
                style = MaterialTheme.typography.bodySmall,
            )
            }
            if (part == "move") {
            PhoneMoveSection()   // 2026-12-09 (idea 27): move everything to a new phone
            }
            }
        }
    }
}

// ---------------------------------------------------------------------------- game PC

/** Wake & get ready for Moonlight, with Sunshine controls when [full]. */
@Composable
fun GameCard(s: Server, full: Boolean = false) {
    val ovs by Repo.overviews.collectAsState()
    val links by Repo.links.collectAsState()
    val progress by Repo.gameStatus.collectAsState()
    val ctx = LocalContext.current
    val g = ovs[s.id]?.gaming
    val online = links[s.id]?.online == true
    val ready = online && g?.ready == true
    val confirm = rememberConfirm()
    val r = rememberRunner()
    val line = progress[s.id] ?: when {
        !online -> "Off"
        g == null -> "Checking…"
        g.state == "ready" -> "Ready for Moonlight"
        g.state == "streaming" -> "Streaming now"
        g.service != "running" -> "Sunshine is stopped"
        else -> "Sunshine is starting"
    }
    Column {
        Text("Game streaming", fontWeight = FontWeight.SemiBold)
        StatusLine(if (ready) Good else if (online) Warn else Color.Gray, line)
        StreamQualityPanel(s.id, compact = true)
        Spacer(Modifier.height(6.dp))
        Row(Modifier.sideScroll(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            if (!ready) Button(onClick = { Repo.wakeAndPrepare(s.id) }) { Text(if (online) "Get ready" else "Wake & get ready") }
            FilledTonalButton(onClick = { openMoonlight(ctx) }) { Text("Open Moonlight") }
            if (full && online && g != null) {
                OutlinedButton(onClick = { confirm.ask("Restart Sunshine on ${s.name}?") { r.run { Repo.gaming(s.id, "restart") } } }) { Text("Restart Sunshine") }
                OutlinedButton(onClick = { confirm.ask("Put ${s.name} to sleep?") { r.run { Repo.power(s.id, "sleep") } } }) { Text("Sleep PC") }
            }
        }
        ErrorText(r)
        if (full && s.mac.isBlank()) {
            Text("Waking needs the PC's network address: pair it once while it's on.", style = MaterialTheme.typography.bodySmall)
        }
    }
}

/** Opens Moonlight, or its Play Store page if it isn't installed. */
fun openMoonlight(ctx: android.content.Context) {
    val launch = ctx.packageManager.getLaunchIntentForPackage("com.limelight")
    if (launch != null) ctx.startActivity(launch.addFlags(android.content.Intent.FLAG_ACTIVITY_NEW_TASK))
    else openUrl(ctx, "https://play.google.com/store/apps/details?id=com.limelight")
}

// ---------------------------------------------------------------------------- game night

/** One button: wake the PC, wait for Sunshine, start the chosen game, open Moonlight. */
@Composable
internal fun GameNightTab(id: String, s: Server, ov: Overview) {
    val ctx = LocalContext.current
    val progress by Repo.gameStatus.collectAsState()
    val links by Repo.links.collectAsState()
    var games by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var friends by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var friendsNote by remember { mutableStateOf<String?>(null) }
    var query by rememberSaveable { mutableStateOf("") }
    var picked by rememberSaveable { mutableStateOf<String?>(null) }
    val r = rememberRunner()
    val online = links[id]?.online == true
    LaunchedEffect(id, online) {
        if (online) {
            runCatching { games = Repo.steamGames(id) ?: emptyList() }
            attempt { friends = Repo.steamFriends(id) ?: emptyList() }.onFailure { friendsNote = it.message }
        }
    }
    // When the PC is ready, start the picked game and hand over to Moonlight.
    LaunchedEffect(progress[id], picked) {
        val game = picked
        if (game != null && progress[id]?.startsWith("Ready") == true) {
            r.run { Repo.steamLaunch(id, game); openMoonlight(ctx); picked = null }
        }
    }
    LazyColumn(contentPadding = PaddingValues(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
        item { Panel { Column { GameCard(s, full = true) } } }
        item { Panel { StreamQualityPanel(id) } }
        item {
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(10.dp), verticalAlignment = Alignment.CenterVertically) {
                HlButton("Cover grid", small = true) { AppNavigator.nav?.navigate("gamesgrid/${android.net.Uri.encode(id)}") }
                Text("Box art, and when each game was last used", style = MaterialTheme.typography.bodySmall)
            }
        }
        item {
            Text(
                if (picked != null) "Will start ${games.firstOrNull { it.optString("id") == picked }?.optString("n") ?: "the game"} as soon as the PC is ready."
                else "Pick a game: it starts on the PC and Moonlight opens. If the PC is off, it's woken first.",
                style = MaterialTheme.typography.bodySmall,
            )
        }
        item { ErrorText(r) }
        if (friends.isNotEmpty() || friendsNote != null) {
            item { SectionTitle("Friends online") }
            friendsNote?.let { item { Text(it, style = MaterialTheme.typography.bodySmall) } }
            itemsSafe(friends.filter { it.optInt("me") == 0 && it.optString("st") != "offline" },
                key = { it.optString("id").ifBlank { it.optString("n") + it.optString("mac") } }) { f ->
                GlassListItem(
                    headlineContent = { Text(f.optString("n")) },
                    supportingContent = { Text(f.optString("game").ifBlank { f.optString("st") }) },
                    leadingContent = { Dot(if (f.optString("game").isNotBlank()) Good else Color(0xFF64B5F6)) },
                )
            }
        }
        item { SectionTitle("Library (${games.size})") }
        item { SearchField(query, { query = it }, label = { Text("Find a game") }, singleLine = true, modifier = Modifier.fillMaxWidth()) }
        if (!online && games.isEmpty()) item { Text("The PC is off: wake it to load the library.", style = MaterialTheme.typography.bodySmall) }
        itemsSafe(games.filter { query.isBlank() || Fuzzy.matches(query, it.optString("n")) }, key = { it.optString("id") }) { g ->
            GlassListItem(
                headlineContent = { Text(g.optString("n")) },
                supportingContent = { Text(sizeLabel(g.optLong("sz"))) },
                trailingContent = {
                    Button(onClick = {
                        if (online && ov.gaming?.ready == true) r.run { Repo.steamLaunch(id, g.optString("id")); openMoonlight(ctx) }
                        else { picked = g.optString("id"); Repo.wakeAndPrepare(id) }
                    }) { Text("Play") }
                },
            )
        }
    }
}

// ---------------------------------------------------------------------------- steam cover grid

/** Small in-memory cache for Steam's public header art (no Coil / Glide; plain BitmapFactory). */
private object SteamArt {
    private const val CACHE_KB = 24 * 1024
    private val mem = object : LruCache<String, Bitmap>(CACHE_KB) {
        override fun sizeOf(key: String, value: Bitmap): Int = value.byteCount / 1024
    }

    suspend fun get(appId: String): Bitmap? = withContext(Dispatchers.IO) {
        if (appId.isEmpty() || !appId.all { it.isDigit() }) return@withContext null
        val url = "https://cdn.akamai.steamstatic.com/steam/apps/$appId/header.jpg"
        mem.get(url)?.let { return@withContext it }
        val bmp = runCatching {
            val conn = java.net.URL(url).openConnection().apply { connectTimeout = 6000; readTimeout = 6000 }
            conn.getInputStream().use { BitmapFactory.decodeStream(it) }
        }.getOrNull()
        if (bmp != null) mem.put(url, bmp)
        bmp
    }
}

/** Best effort: the agent reports `t` (appmanifest mtime = library Updated), not Steam's real last-play time.
 *  If a future agent adds `lp` / `last_played`, that value is used and labelled honestly. */
private fun steamDateLine(g: JSONObject): String {
    val lp = when {
        g.has("lp") -> g.optLong("lp")
        g.has("last_played") -> g.optLong("last_played")
        else -> 0L
    }
    val t = g.optLong("t")
    val value = if (lp > 0) lp else t
    if (value <= 0) return "Date unknown"
    // host_monitor writes Unix seconds; tolerate milliseconds from a future agent too.
    val ms = if (value < 100_000_000_000L) value * 1000 else value
    val text = runCatching { SimpleDateFormat("yyyy-MM-dd", Locale.getDefault()).format(Date(ms)) }.getOrNull() ?: return "Date unknown"
    return if (lp > 0) "Last played $text" else "Updated $text (last play not reported)"
}

/** One Steam header, or a title card when there is no art / no connection. */
@Composable
private fun SteamGameCard(appId: String, title: String, dateLine: String, size: String, onClick: () -> Unit) {
    val art by produceState<Bitmap?>(null, appId) { value = SteamArt.get(appId) }
    Column(Modifier.clip(RoundedCornerShape(12.dp)).background(P2.surf).clickable(onClick = onClick)) {
        Box(Modifier.fillMaxWidth().aspectRatio(460f / 215f).clip(RoundedCornerShape(topStart = 12.dp, topEnd = 12.dp))
            .background(P2.acc.copy(alpha = 0.25f)), contentAlignment = Alignment.Center) {
            val b = art
            if (b != null) Image(b.asImageBitmap(), null, Modifier.fillMaxWidth(), contentScale = ContentScale.Crop)
            else Text(title, fontSize = 13.sp, fontWeight = FontWeight.SemiBold, color = P2.text,
                textAlign = androidx.compose.ui.text.style.TextAlign.Center, maxLines = 3, overflow = TextOverflow.Ellipsis,
                modifier = Modifier.padding(8.dp))
        }
        Column(Modifier.padding(horizontal = 8.dp, vertical = 6.dp), verticalArrangement = Arrangement.spacedBy(2.dp)) {
            Text(title, fontSize = 12.sp, fontWeight = FontWeight.SemiBold, maxLines = 2, overflow = TextOverflow.Ellipsis)
            Text(dateLine, fontSize = 10.sp, color = P2.mute, maxLines = 2)
            if (size.isNotBlank()) Text(size, fontSize = 10.sp, color = P2.mute, maxLines = 1, overflow = TextOverflow.Ellipsis)
        }
    }
}

/** Visual Steam shelf: cover art from Steam's public CDN, plus an honest date line and the same Play flow as Game night. */
@Composable
fun GamesGridScreen(id: String, nav: NavHostController) {
    val ctx = LocalContext.current
    val r = rememberRunner()
    val links by Repo.links.collectAsState()
    val progress by Repo.gameStatus.collectAsState()
    val ovs by Repo.overviews.collectAsState()
    var games by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var query by remember { mutableStateOf("") }
    var note by remember { mutableStateOf<String?>(null) }
    var picked by remember { mutableStateOf<String?>(null) }
    val online = links[id]?.online == true
    LaunchedEffect(id, online) {
        note = null
        if (online) runCatching { games = Repo.steamGames(id) ?: emptyList() }
            .onFailure { note = "Could not load the Steam library: ${it.message ?: "no connection"}" }
    }
    LaunchedEffect(progress[id], picked) {
        val app = picked
        if (app != null && progress[id]?.startsWith("Ready") == true) {
            r.run { Repo.steamLaunch(id, app); openMoonlight(ctx); picked = null }
        }
    }
    Scaffold(topBar = { HlBackHeader("Steam covers", { nav.popBackStack() }, kicker = "GAMES // LIBRARY") }) { pad ->
        Column(Modifier.padding(pad).fillMaxSize()) {
            SearchField(query, { query = it }, label = { Text("Find a game") }, singleLine = true, modifier = Modifier.fillMaxWidth())
            note?.let { Text(it, style = MaterialTheme.typography.bodySmall, color = Warn) }
            if (!online && games.isEmpty()) Text("The PC is off: wake it from Game night to load the library.", style = MaterialTheme.typography.bodySmall)
            ErrorText(r)
            StreamQualityPanel(id, compact = true)
            val shown = games.filter { query.isBlank() || Fuzzy.matches(query, it.optString("n")) }
            if (shown.isEmpty() && online) Text("No Steam games found (or none match the search).", style = MaterialTheme.typography.bodySmall)
            LazyVerticalGrid(GridCells.Adaptive(120.dp), modifier = Modifier.weight(1f), contentPadding = PaddingValues(12.dp),
                horizontalArrangement = Arrangement.spacedBy(10.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                itemsSafe(shown, key = { it.optString("id") }) { g ->
                    val app = g.optString("id")
                    SteamGameCard(app, g.optString("n"), steamDateLine(g), sizeLabel(g.optLong("sz")), onClick = {
                        if (online && ovs[id]?.gaming?.ready == true) r.run { Repo.steamLaunch(id, app); openMoonlight(ctx) }
                        else { picked = app; Repo.wakeAndPrepare(id) }
                    })
                }
            }
        }
    }
}

// ---------------------------------------------------------------------------- system

/** Drives (SMART), backups and services, as rows of the Status list. */
internal fun androidx.compose.foundation.lazy.LazyListScope.systemItems(id: String, ov: Overview, confirm: Confirm, r: Runner,
                                                                        logUnit: String?, showLog: (String?) -> Unit) {
    run {
        item {
            Text("Homelab server " + ov.serverVersion.ifBlank { "2.2 or older" } +
                " · update it in Server › Updates › App updates",
                style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
        item { SectionTitle("Drives (SMART)") }
        if (ov.drives.isEmpty()) item { Text("No SMART data: install smartmontools on the server (install.sh does).", style = MaterialTheme.typography.bodySmall) }
        itemsSafe(ov.drives, key = { it.optString("dev").ifBlank { it.optString("m") } }) { d ->
            GlassListItem(
                headlineContent = { Text(d.optString("m")) },
                supportingContent = {
                    Text(listOfNotNull(
                        d.optString("dev"),
                        if (d.optInt("ok") == 1) "healthy" else "FAILING",
                        d.optInt("t").takeIf { it > 0 }?.let { "$it °C" },
                        if (!d.isNull("wear") && d.has("wear")) "${d.optInt("wear")}% worn" else null,
                        d.optInt("rs").takeIf { it > 0 }?.let { "$it reallocated sectors" },
                        d.optInt("h").takeIf { it > 0 }?.let { "${it / 24} days powered on" },
                    ).joinToString(" · "))
                },
                leadingContent = { Dot(if (d.optInt("ok") != 1) Bad else if (d.optInt("rs") > 0) Warn else Good, 12) },
            )
        }
        item { SectionTitle("Backups") }
        if (ov.backups.isEmpty()) item { Text("Add [[backups]] to config.toml to watch them.", style = MaterialTheme.typography.bodySmall) }
        itemsSafe(ov.backups, key = { it.optString("n") }) { b ->
            GlassListItem(
                headlineContent = { Text(b.optString("n")) },
                supportingContent = { Text(if (b.isNull("age")) "Nothing found" else "Last ${b.optDouble("age").toInt()} h ago (limit ${b.optDouble("max").toInt()} h)") },
                leadingContent = { Dot(if (b.optInt("ok") == 1) Good else Bad, 12) },
            )
        }
        item { SectionTitle("Services") }
        if (ov.services.isEmpty()) item { Text("Add services = [\"nginx\", …] to config.toml.", style = MaterialTheme.typography.bodySmall) }
        itemsSafe(ov.services, key = { it.optString("u") }) { u ->
            val unit = u.optString("u")
            GlassListItem(
                headlineContent = { Text(unit.removeSuffix(".service")) },
                supportingContent = { Text("${u.optString("a")} (${u.optString("s")}) · ${u.optString("d")}", maxLines = 2) },
                leadingContent = { Dot(when (u.optString("a")) { "active" -> Good; "failed" -> Bad; else -> Color.Gray }, 12) },
                trailingContent = {
                    Row {
                        TextButton(onClick = { showLog(if (logUnit == unit) null else unit) }) { Text("Logs") }
                        if (u.optInt("mine") == 1) {
                            val verb = if (u.optString("a") == "active") "restart" else "start"
                            TextButton(onClick = { confirm.ask("${verb.replaceFirstChar { it.uppercase() }} $unit?") { r.run { Repo.service(id, unit, verb) } } }) {
                                Text(verb.replaceFirstChar { it.uppercase() })
                            }
                        }
                    }
                },
            )
        }
        item { ErrorText(r) }
        logUnit?.let { unit ->
            item { LiveLog("Logs · ${unit.removeSuffix(".service")}") { after, errors -> Repo.serviceLogsFollow(id, unit, 120, after, errors) } }
        }
    }
}

// ---------------------------------------------------------------------------- network

@Composable
internal fun NetworkTab(id: String) {
    var data by keptState<JSONObject?>("Screens.NetworkTab.data:$id", null)
    var naming by remember { mutableStateOf<JSONObject?>(null) }
    naming?.let { dev ->
        NameDeviceDialog(id, dev) { n -> if (n != null) dev.put("n", n); naming = null }
    }
    val r = rememberRunner()
    LaunchedEffect(id) { r.run { data = Repo.network(id, false) } }
    val d = data
    LazyColumn(contentPadding = PaddingValues(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        item {
            Panel {
                Column {
                    d?.optJSONObject("wan")?.let { w ->
                        StatusLine(if (w.optInt("ok") == 1) Good else Bad, if (w.optInt("ok") == 1) "Internet OK · ${w.optInt("ms")} ms to Cloudflare" else "Internet is down")
                    }
                    d?.optJSONObject("speed")?.takeIf { it.has("down") }?.let { sp ->
                        Text("Download ${sp.optDouble("down")} Mbit/s (last test)", style = MaterialTheme.typography.bodyMedium)
                    }
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        Button(enabled = !r.busy, onClick = { r.run { Repo.speedtest(id); data = Repo.network(id, false) } }) { Text(if (r.busy) "Working…" else "Speed test") }
                        OutlinedButton(enabled = !r.busy, onClick = { r.run { data = Repo.network(id, true) } }) { Text("Scan network") }
                    }
                    ErrorText(r)
                }
            }
        }
        item { ServerWifiPanel(id) }
        d?.optJSONArray("new").objects().takeIf { it.isNotEmpty() }?.let { news ->
            item { SectionTitle("New devices") }
            itemsSafe(news, key = { it.optString("mac").ifBlank { it.optString("ip") } }) { n ->
                StatusLine(Warn, "${n.optString("n").ifBlank { "Unknown" }} · ${n.optString("ip")} · ${n.optString("mac")}")
            }
        }
        val devices = d?.optJSONArray("d").objects()
        // 2026-12-07 (pick 25): the network as moons around the server; unknown devices in amber. Tap one to name it.
        if (devices.isNotEmpty()) item {
            val newMacs = d?.optJSONArray("new").objects().map { it.optString("mac") }.toSet()
            val shown = remember(devices, newMacs) { devices.filter { it.optInt("me") != 1 }.map { JSONObject(it.toString()).put("known", it.optString("mac") !in newMacs) } }
            NetworkOrbit(shown) { picked -> devices.firstOrNull { it.optString("mac") == picked.optString("mac") && it.optString("ip") == picked.optString("ip") }?.let { naming = it } }
        }
        item { SectionTitle("${devices.size} devices") }
        itemsSafe(devices, key = { it.optString("mac").ifBlank { it.optString("ip") } }) { dev ->
            GlassListItem(
                headlineContent = { Text(dev.optString("n").ifBlank { "Unknown device" } + if (dev.optInt("me") == 1) " (this server)" else "") },
                supportingContent = { Text("${dev.optString("ip")} · ${dev.optString("mac")} · tap to name") },
                modifier = Modifier.clickable { naming = dev },
            )
        }
    }
}

// ---------------------------------------------------------------------------- schedules

@Composable
internal fun SchedulesTab(id: String) {
    val confirm = rememberConfirm()   // 2026-12-22 (QoL 9)
    var data by keptState<JSONObject?>("Screens.SchedulesTab.data:$id", null)
    val r = rememberRunner()
    var what by remember { mutableStateOf<JSONObject?>(null) }
    var at by rememberSaveable { mutableStateOf("02:00") }
    val days = remember { mutableStateListOf(0, 1, 2, 3, 4, 5, 6) }
    var idle by remember { mutableStateOf(true) }
    var pickOpen by remember { mutableStateOf(false) }
    LaunchedEffect(id) { r.run { data = Repo.schedules(id) } }
    val names = listOf("Mo", "Tu", "We", "Th", "Fr", "Sa", "Su")
    LazyColumn(contentPadding = PaddingValues(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        itemsSafe(data?.optJSONArray("s").objects() ?: emptyList(), key = { it.optString("id") }) { s ->
            val on = s.optInt("on") == 1
            GlassListItem(
                headlineContent = { Text("${s.optString("at")} · ${s.optString("label")}") },
                supportingContent = {
                    val d = s.optJSONArray("days")?.let { a -> (0 until a.length()).joinToString(" ") { names.getOrNull(a.optInt(it, -1)).orEmpty() } }.orEmpty()
                    Text(d + (if (s.optInt("idle") == 1) " · only if idle" else "") + (s.optString("last").takeIf { it.isNotBlank() }?.let { "\nLast: $it" } ?: ""))
                },
                leadingContent = { Dot(if (on) Good else Color.Gray, 12) },
                trailingContent = {
                    Row {
                        TextButton(onClick = { r.run { Repo.saveSchedule(id, JSONObject(s.toString()).put("on", if (on) 0 else 1)); data = Repo.schedules(id) } }) { Text(if (on) "Pause" else "Resume") }
                        TextButton(onClick = { confirm.ask("Delete the schedule “${s.optString("label")}”?") { r.run { Repo.deleteSchedule(id, s.optString("id")); data = Repo.schedules(id) } } }) { Text("Delete") }
                    }
                },
            )
        }
        item { SectionTitle("New schedule") }
        item {
            Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                OutlinedButton(onClick = { pickOpen = true }, modifier = Modifier.fillMaxWidth()) { Text(what?.optString("n") ?: "What to run…") }
                androidx.compose.material3.DropdownMenu(expanded = pickOpen, onDismissRequest = { pickOpen = false }) {
                    data?.optJSONArray("targets").objects().forEach { t ->
                        androidx.compose.material3.DropdownMenuItem(text = { Text(t.optString("n")) }, onClick = { what = t; pickOpen = false })
                    }
                }
                OutlinedTextField(at, { at = it }, label = { Text("Time (HH:MM, 24 h)") }, singleLine = true)
                Row(Modifier.sideScroll(), horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                    names.forEachIndexed { i, n -> FilterChip(selected = i in days, onClick = { if (i in days) days.remove(i) else days.add(i) }, label = { Text(n) }) }
                }
                Row(verticalAlignment = Alignment.CenterVertically) {
                    androidx.compose.material3.Checkbox(checked = idle, onCheckedChange = { idle = it })
                    Text("Only if the machine is idle (low CPU, not streaming)")
                }
                Button(enabled = what != null && days.isNotEmpty(), onClick = {
                    val w = what!!
                    r.run {
                        Repo.saveSchedule(id, JSONObject().put("what", w.optString("w")).put("label", w.optString("n")).put("at", at.trim())
                            .put("days", org.json.JSONArray(days.sorted())).put("idle", if (idle) 1 else 0))
                        data = Repo.schedules(id)
                        what = null
                    }
                }) { Text("Add schedule") }
                ErrorText(r)
            }
        }
    }
}

// ---------------------------------------------------------------------------- live logs

private const val LOG_CHARS = 200_000   // the whole text is laid out again on every new line, so a day of following must not pile up

/** Follows a log live by polling with the server's cursor. `fetch(after, errors)` returns the
 *  server reply ({logs, cursor}); passing the last cursor back gets only new lines. */
@Composable
private fun LiveLog(title: String, fetch: suspend (after: String, errors: Boolean) -> JSONObject?) {
    var follow by remember { mutableStateOf(true) }
    var errorsOnly by remember { mutableStateOf(false) }
    var text by remember { mutableStateOf("") }
    var cursor by remember { mutableStateOf("") }
    val scroll = rememberScrollState()
    // (Re)load from scratch whenever the Errors filter flips.
    LaunchedEffect(errorsOnly) {
        text = ""; cursor = ""
        runCatching { fetch("", errorsOnly) }.getOrNull()?.let {
            text = it.optString("logs"); cursor = it.optString("cursor")
        }
    }
    // While following, poll for new lines after the cursor.
    LaunchedEffect(follow, errorsOnly) {
        while (follow) {
            delay(3_000)
            val from = cursor
            val o = runCatching { fetch(from, errorsOnly) }.getOrNull() ?: continue
            if (cursor != from) continue   // the reload above landed meanwhile and already has these lines
            val chunk = o.optString("logs")
            val c = o.optString("cursor")
            if (chunk.isNotBlank()) text = (if (text.isBlank()) chunk else "$text\n$chunk").let { all ->
                if (all.length <= LOG_CHARS) all else all.takeLast(LOG_CHARS).substringAfter('\n') }
            if (c.isNotBlank()) cursor = c
        }
    }
    LaunchedEffect(text) { if (follow) runCatching { scroll.animateScrollTo(scroll.maxValue) } }
    Column(Modifier.fillMaxWidth()) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            SectionTitle(title)
            Spacer(Modifier.weight(1f))
            FilterChip(selected = errorsOnly, onClick = { errorsOnly = !errorsOnly }, label = { Text("Errors") })
            Spacer(Modifier.width(8.dp))
            FilterChip(selected = follow, onClick = { follow = !follow }, label = { Text(if (follow) "Following" else "Paused") })
        }
        Text(
            text.ifBlank { "(empty)" }, fontFamily = FontFamily.Monospace, fontSize = 11.sp, color = ThemeState.palette.text,
            modifier = Modifier.fillMaxWidth().heightIn(max = 340.dp)
                .background(ThemeState.palette.fill, RoundedCornerShape(10.dp)).padding(10.dp).verticalScroll(scroll),
        )
    }
}


/** Shows how this phone reaches the PC, and lets you paste a new tunnel address by hand. */
@Composable
internal fun TunnelDialog(s: Server, onDone: () -> Unit) {
    val clip = androidx.compose.ui.platform.LocalClipboardManager.current
    val routes by Repo.api.routes.collectAsState()
    var url by remember { mutableStateOf(s.url) }
    androidx.compose.material3.AlertDialog(
        onDismissRequest = onDone,
        title = { Text("Connection to ${s.name}") },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text("Now using: " + (routes[s.id] ?: "—"), style = MaterialTheme.typography.bodySmall)
                Text("Home Wi-Fi address: " + s.lanUrl.ifBlank { "—" }, style = MaterialTheme.typography.bodySmall)
                Text("The quick tunnel gets a new address whenever the PC restarts. At home the app picks it up " +
                    "by itself; away from home, paste the new one here.",
                    style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                OutlinedTextField(url, { url = it }, label = { Text("Tunnel address") }, singleLine = true,
                    modifier = Modifier.fillMaxWidth())
                TextButton(onClick = { clip.getText()?.text?.trim()?.let { url = it } }) { Text("Paste") }
            }
        },
        confirmButton = {
            TextButton(enabled = url.isNotBlank(), onClick = { Repo.setTunnel(s.id, url); onDone() }) { Text("Save") }
        },
        dismissButton = { TextButton(onClick = onDone) { Text("Cancel") } },
    )
}

/** 2026-11-28 (owner: “Add a set tailscale tunnel button”): save this server's Tailscale address by hand when the
 *  automatic address is missing. The address stays on this phone and is never sent to the server as a setting. */
@Composable
internal fun TailscaleDialog(s: Server, onDone: () -> Unit) {
    val clip = androidx.compose.ui.platform.LocalClipboardManager.current
    val routes by Repo.api.routes.collectAsState()
    var url by remember { mutableStateOf(s.tsUrl) }
    androidx.compose.material3.AlertDialog(
        onDismissRequest = onDone,
        title = { Text("Tailscale tunnel for ${s.name}") },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text("Now using: " + (routes[s.id] ?: "—"), style = MaterialTheme.typography.bodySmall)
                Text("Saved Tailscale address: " + s.tsUrl.ifBlank { "not set up" },
                    style = MaterialTheme.typography.bodySmall)
                Text("The app normally learns this from the server. If it says “not set up”, paste this server's " +
                    "Tailscale address — its 100.x address or *.ts.net name, with :8791 if you leave the port out.",
                    style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                OutlinedTextField(url, { url = it }, label = { Text("Tailscale address") }, singleLine = true,
                    modifier = Modifier.fillMaxWidth())
                Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    TextButton(onClick = { clip.getText()?.text?.trim()?.let { url = it } }) { Text("Paste") }
                    TextButton(onClick = { url = "" }) { Text("Clear") }
                }
            }
        },
        confirmButton = {
            TextButton(onClick = { Repo.setTailscale(s.id, url); onDone() }) { Text("Save") }
        },
        dismissButton = { TextButton(onClick = onDone) { Text("Cancel") } },
    )
}


/** Push (F1): the address to give the push app, and how far the set-up got. */
@Composable
private fun PushSetup() {
    val ctx = LocalContext.current
    val clip = androidx.compose.ui.platform.LocalClipboardManager.current
    val status by Push.status.collectAsState()
    var address by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(Unit) {
        val s = Repo.servers.value.firstOrNull() ?: return@LaunchedEffect
        address = runCatching { Repo.pushState(s.id)?.optJSONArray("servers")?.optString(0) }.getOrNull()?.takeIf { it.isNotBlank() }
    }
    Column(Modifier.padding(start = 8.dp, top = 4.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Text("1. Install a UnifiedPush app (ntfy from F-Droid works). 2. In it, set the default server to your Homelab " +
            "server's push address below (or keep ntfy.sh). 3. Come back here.", style = MaterialTheme.typography.bodySmall)
        address?.let { a ->
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(a, style = MaterialTheme.typography.bodySmall, fontFamily = androidx.compose.ui.text.font.FontFamily.Monospace,
                    modifier = Modifier.weight(1f))
                TextButton(onClick = { clip.setText(androidx.compose.ui.text.AnnotatedString(a)) }) { Text("Copy") }
            }
        } ?: Text("(Your server's push address appears here once it has a tunnel or a fixed address.)",
            style = MaterialTheme.typography.bodySmall)
        if (status.isNotBlank()) Text(status, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.primary)
        TextButton(onClick = { Push.enable(ctx) }) { Text(if (Push.distributors(ctx).isEmpty()) "Check again" else "Register again") }
    }
}
