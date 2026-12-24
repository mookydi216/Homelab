package dev.homelab.phone

import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.draw.clipToBounds

import androidx.compose.ui.input.nestedscroll.nestedScroll

import androidx.compose.ui.layout.layout

import androidx.compose.ui.layout.onSizeChanged

import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.foundation.gestures.detectHorizontalDragGestures
import androidx.compose.foundation.gestures.detectDragGestures

import android.net.Uri
import androidx.compose.foundation.background
import androidx.compose.material.icons.filled.Search
import androidx.compose.foundation.clickable
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import kotlinx.coroutines.async
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.delay
import org.json.JSONObject

/*
 * 2026-11-22 - the owner's UI-review picks: one place per kind of thing.
 *   Watch (Films / Series / Anime / Videos), Read (Books / Manga / Music), Downloads (one search for everything),
 *   Photos, Machines (a card per computer, with the gaming PC's numbers), Health (status tiles, problems first),
 *   Server settings (tiles, out of the phone's own Settings), Manager (everything manager-only, hidden from others),
 *   AI (chats first) and Home's own pinned grid ("Pin to Home" on a long press of any tile).
 * Pages that already existed are shown inside these places with LocalInHub = true: their own back header steps
 * aside and only their action buttons (⋮, Files, ...) stay.
 */

private val P get() = ThemeState.palette

/** What this phone may see on a server: a signed-in account's rules, or everything for a paired owner device. */
object Access {
    fun perms(id: String): Set<String>? = Repo.profilePerms[id]?.toSet()
    fun can(id: String, kind: String): Boolean = PhoneOnly.isPhone(id) || (perms(id)?.let { kind in it } ?: true)
    // 2026-12-13: "This phone" is the owner's own server - always the manager (Anime, settings, downloads)
    fun manager(id: String, isManagerDevice: Boolean) = PhoneOnly.isPhone(id) || isManagerDevice || perms(id)?.contains("manage") == true
    /** A signed-in account allowed [kind] (null perms = no account signed in, so not this case). */
    fun account(id: String, kind: String) = perms(id)?.contains(kind) == true
}

/** Tabs across the top of a place; scrolls when they do not fit. */
@Composable
private fun PlaceTabs(tabs: List<Pair<String, String>>, current: String, onPick: (String) -> Unit, extra: @Composable () -> Unit = {}) {
    val tabsPx = LocalTabsHeight.current
    Row(Modifier.fillMaxWidth().onSizeChanged { tabsPx?.floatValue = it.height.toFloat() }
        .sideScroll().padding(horizontal = 16.dp).padding(bottom = 8.dp),
        horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
        tabs.forEach { (k, label) -> HlChip(label, current == k) { onPick(k) } }
        extra()
    }
}

/** The shared frame of a place: header, server picker, tabs, then the open page with LocalInHub. */
@Composable
private fun Place(title: String, nav: NavHostController, body: @Composable (Server, Boolean) -> Unit) {
    val servers by Repo.servers.collectAsState()
    val (s, isManagerDevice, _) = rememberHubState()
    // 2026-11-22 (owner): the title, server pill and tabs scroll away with the page and come back on the way up.
    // The whole column is laid out taller by what is hidden and moved up by it; scrolling content inside is
    // pre-empted (collapse first when going down) and post-filled (expand only once the list is at its top).
    val headPx = remember { androidx.compose.runtime.mutableFloatStateOf(0f) }
    val tabsPx = remember { androidx.compose.runtime.mutableFloatStateOf(0f) }
    val offset = remember { androidx.compose.runtime.mutableFloatStateOf(0f) }
    val conn = remember {
        object : androidx.compose.ui.input.nestedscroll.NestedScrollConnection {
            fun move(dy: Float): Float {
                // 2026-12-18 (owner: "make sure it doesn't disappear when you scroll down as it isn't needed", and the
                // menus took a while to come back on the way up): the title, server pill and tabs now always stay.
                if (KEEP_HEADERS) return 0f
                val max = headPx.floatValue + tabsPx.floatValue
                val next = (offset.floatValue + dy).coerceIn(-max, 0f)
                val used = next - offset.floatValue
                offset.floatValue = next
                return used
            }
            override fun onPreScroll(available: androidx.compose.ui.geometry.Offset, source: androidx.compose.ui.input.nestedscroll.NestedScrollSource) =
                if (available.y < 0) androidx.compose.ui.geometry.Offset(0f, move(available.y)) else androidx.compose.ui.geometry.Offset.Zero
            override fun onPostScroll(consumed: androidx.compose.ui.geometry.Offset, available: androidx.compose.ui.geometry.Offset,
                                      source: androidx.compose.ui.input.nestedscroll.NestedScrollSource) =
                if (available.y > 0) androidx.compose.ui.geometry.Offset(0f, move(available.y)) else androidx.compose.ui.geometry.Offset.Zero
        }
    }
    Column(Modifier.fillMaxSize().statusBarsPadding().clipToBounds().nestedScroll(conn).layout { m, c ->   // the status bar stays clear
        val hide = -offset.floatValue.toInt()
        val p = m.measure(c.copy(minHeight = c.maxHeight + hide, maxHeight = c.maxHeight + hide))
        layout(c.maxWidth, c.maxHeight) { p.place(0, -hide) }
    }) {
        Column(Modifier.onSizeChanged { headPx.floatValue = it.height.toFloat() }) {
            // UI pick 2: one search on every place - Find anything (inside everything on the server)
            // 2026-12-08 (owner: "remove the giant Read Watch Files Home Server text on top"): the dock already says where you are
            // 2026-12-08 (owner: "fix the spacing in the top"): the frame already clears the status bar (the header did it a
            // second time), and the server pill sits in the header row instead of a row of its own
            HlHeader("Homelab", "", androidx.compose.material.icons.Icons.Filled.Search, "Search",
                { s?.let { nav.navigate("find/" + Uri.encode(it.id)) } }, insets = false,
                lead = s?.let { sv -> { ServerPicker(servers, sv, inline = true) } })
        }
        if (s == null) { NoServerYet { nav.navigate("add") }; return@Column }
        CompositionLocalProvider(LocalTabsHeight provides tabsPx) {
            PageRefresh(s.id) { Column { body(s, Access.manager(s.id, isManagerDevice)) } }
        }
    }
}

/** 2026-12-18: headers and tabs never scroll away (owner). */
internal const val KEEP_HEADERS = true

/** PlaceTabs reports its height here so the place frame can hide the tabs together with the title. */
private val LocalTabsHeight = androidx.compose.runtime.staticCompositionLocalOf<androidx.compose.runtime.MutableFloatState?> { null }

// ---------------------------------------------------------------------------- Watch

@Composable
fun WatchHub(nav: NavHostController) = Place("Watch", nav) { s, mgr ->
    val tabs = buildList {
        if (Access.can(s.id, "movies")) add("movies" to "Films")
        if (Access.can(s.id, "series")) add("series" to "Series")
        // 2026-11-23: also for a signed-in account that is allowed anime (the server lets it read the anime list)
        if (mgr || (Access.perms(s.id) != null && Access.can(s.id, "anime"))) add("anime" to "Anime")
        add("youtube" to "YouTube")   // 2026-11-23: owner moved YouTube videos into Watch
        if (mgr) add("games" to "Games")   // 2026-12-06 (owner): Games (PC, retro, RomM play) had no menu entry
    }
    if (tabs.isEmpty()) { Hint("This account has no films, series or anime. A manager can switch them on under Server › People and devices › Accounts."); return@Place }
    var tab by rememberSaveable(s.id) { mutableStateOf(tabs.first().first) }
    if (tabs.none { it.first == tab }) tab = tabs.first().first
    androidx.activity.compose.BackHandler(enabled = tab != tabs.first().first) { tab = tabs.first().first }   // UI pick 7
    var week by rememberSaveable { mutableStateOf(false) }   // pick 29 (2026-12-07): the coming week's releases
    PlaceTabs(tabs, tab, { tab = it }) {
        TextButton(onClick = { week = !week }) { Text(if (week) "Week ▴" else "Week") }
        if (mgr) TextButton(onClick = { nav.navigate("tv/${Uri.encode(s.id)}") }) { Text("TV") }
        if (mgr) TextButton(onClick = { nav.navigate("downloadshub/${Uri.encode(s.id)}") }) { Text("＋ Get") }
        TextButton(onClick = { nav.navigate("group/${Uri.encode(s.id)}/watch") }) { Text("More") }
    }
    if (week) Box(Modifier.padding(horizontal = 16.dp).padding(bottom = 8.dp)) { ReleaseStrip(s.id) }
    CompositionLocalProvider(LocalInHub provides true) {
        Box(Modifier.fillMaxSize().swipeTabs(tabs.map { it.first }, tab) { tab = it }) {
            // 2026-12-22 (nav pick 2): tapping the open tab again starts its page from the top
            androidx.compose.runtime.key(HubReselect.tick["watchhub"] ?: 0) { when (tab) {
                "movies" -> MoviesScreen(s.id, nav)
                "series" -> SeriesScreen(s.id, nav)
                "youtube" -> VideoWatcherScreen(s.id, nav)
                "games" -> RetroHome(s.id, nav, embedded = true)
                else -> AnimeScreen(s.id, nav)
            } }
        }
    }
}

// ---------------------------------------------------------------------------- Read (books, manga, music)

@Composable
fun ReadHub(nav: NavHostController) = Place("Read", nav) { s, _ ->
    // 2026-12-07 (pick 49): titles in the Read tab use a book serif while it is open
    androidx.compose.runtime.DisposableEffect(Unit) { ReadType.inRead = true; onDispose { ReadType.inRead = false } }
    val tabs = buildList {
        if (Access.can(s.id, "books")) { add("books" to "Books"); add("manga" to "Manga") }
        if (Access.can(s.id, "music")) add("music" to "Music")
    }
    if (tabs.isEmpty()) { Hint("This account has no books or music. A manager can switch them on under Server › People and devices › Accounts."); return@Place }
    var tab by rememberSaveable(s.id) { mutableStateOf(tabs.first().first) }
    if (tabs.none { it.first == tab }) tab = tabs.first().first
    androidx.activity.compose.BackHandler(enabled = tab != tabs.first().first) { tab = tabs.first().first }   // UI pick 7
    PlaceTabs(tabs, tab, { tab = it }) { TextButton(onClick = { nav.navigate("group/${Uri.encode(s.id)}/read") }) { Text("More") } }
    CompositionLocalProvider(LocalInHub provides true) {
        Box(Modifier.fillMaxSize().swipeTabs(tabs.map { it.first }, tab) { tab = it }) {
            // 2026-12-22 (nav pick 2): tapping the open tab again starts its page from the top
            androidx.compose.runtime.key(HubReselect.tick["readhub"] ?: 0) { when (tab) {
                "books" -> LibraryScreen(s.id, "books", nav)
                "manga" -> MangaScreen(s.id, nav)
                else -> LibraryScreen(s.id, "music", nav)
            } }
        }
    }
}

// ---------------------------------------------------------------------------- Downloads: one search for everything

private data class GetHit(val kind: String, val label: String, val title: String, val line: String, val token: String, val n: Int)

@Composable
fun DownloadsHubScreen(id: String, nav: NavHostController) {
    val enc = Uri.encode(id)
    var q by rememberSaveable { mutableStateOf("") }
    var hits by remember { mutableStateOf<List<GetHit>>(emptyList()) }
    var busy by remember { mutableStateOf(false) }
    var msg by remember { mutableStateOf<String?>(null) }
    var got by remember { mutableStateOf<Set<String>>(emptySet()) }
    var filter by remember { mutableStateOf("all") }
    val r = rememberRunner()
    LaunchedEffect(q) {
        val term = q.trim()
        if (term.length < 2) { hits = emptyList(); return@LaunchedEffect }
        delay(500)
        busy = true
        msg = "Searching every indexer…"
        hits = coroutineScope {
            listOf("movies" to "Film", "tv" to "Series", "music" to "Music", "books" to "Book", "audiobooks" to "Audiobook").map { (k, label) ->
                async {
                    val res = runCatching { Repo.prowlarrSearch(id, term, k) }.getOrNull()
                    val token = res?.optString("token").orEmpty()
                    res?.optJSONArray("items").objects().mapIndexed { i, o ->
                        GetHit(k, label, o.optString("title"), listOfNotNull(o.optString("indexer").ifBlank { null },
                            o.optString("size").takeIf { it.isNotBlank() && it != "0" }, o.optInt("seeders").takeIf { it > 0 }?.let { "▲ $it" })
                            .joinToString(" · "), token, o.optInt("n", i))
                    }.take(12)
                }
            }.flatMap { it.await() }
        }
        busy = false
        msg = if (hits.isEmpty()) "Nothing found. Try the title with its year or the author." else null
    }
    Column(Modifier.fillMaxSize()) {
        HlBackHeader("Downloads", { nav.popBackStack() }, kicker = "Get anything")
        Box(Modifier.padding(horizontal = 16.dp, vertical = 10.dp)) {
            HlSearchBar(q, { q = it }, "Film, series, album, book or audiobook…")
        }
        if (q.isBlank()) {
            Column(Modifier.weight(1f).verticalScroll(rememberScrollState()).padding(horizontal = 16.dp).padding(bottom = 16.dp),
                verticalArrangement = Arrangement.spacedBy(10.dp)) {
                Repo.server(id)?.let { GroupBody(it, "downloads", nav, true) }
                PlaceSettings("downloads")
            }
            return@Column
        }
        // PHONE-09: search results can be 100+ rows; only compose the visible ones with stable keys.
        val kinds = listOf("all" to "All") + hits.map { it.kind to it.label + "s" }.distinct()
        val shown = hits.filter { filter == "all" || it.kind == filter }.groupBy { it.label }
        androidx.compose.foundation.lazy.LazyColumn(Modifier.weight(1f).padding(horizontal = 16.dp).padding(bottom = 16.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp)) {
            item(key = "filters") {
                Row(Modifier.sideScroll(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    kinds.forEach { (k, l) -> HlChip(l, filter == k) { filter = k } }
                }
            }
            item(key = "status") {
                msg?.let { Lbl(it, color = if (busy) P.acc else P.mute) }
                r.error?.let { ErrorFix(it) }
            }
            shown.forEach { (label, list) ->
                item(key = "group:$label") { GroupLbl(label + "s") }
                itemsSafe(list, key = { it.kind + "|" + it.n + "|" + it.title }) { h ->
                    val key = h.token + h.kind + h.n   // numbers start again with every search
                    Panel {
                        Text(h.title, fontSize = 14.sp, color = P.text, maxLines = 2, overflow = TextOverflow.Ellipsis)
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            Lbl(h.line, modifier = Modifier.weight(1f))
                            if (key in got) Lbl("Added ✓", color = Good)
                            else HlButton("Get", small = true, fill = true) {
                                r.run { Repo.prowlarrGrab(id, h.token, h.n, h.kind); got = got + key; msg = "Sent to the download queue. It shows under In progress." }
                            }
                        }
                    }
                }
            }
        }
    }
}

// ---------------------------------------------------------------------------- Photos

/**
 * Photos (owner 2026-11-29): one page instead of Photos + Gallery, laid out like Samsung Gallery - a bottom bar
 * with Photos / Albums / Collections / Menu. Collections holds People and On this day; the Menu holds the rarer
 * tools (search, duplicates, camera, photo tools) so the grid itself stays clean.
 */
@Composable
fun PhotosHubScreen(id: String, nav: NavHostController) {
    var tab by rememberSaveable { mutableStateOf("photos") }
    var collection by rememberSaveable { mutableStateOf("people") }
    androidx.activity.compose.BackHandler(enabled = tab != "photos") { tab = "photos" }
    val enc = Uri.encode(id)
    Column(Modifier.fillMaxSize()) {
        HlBackHeader(when (tab) { "albums" -> "Albums"; "collections" -> "Collections"; "menu" -> "Photos"; "search" -> "Search"; "camera" -> "Camera"; else -> "Photos" },
            { if (tab != "photos") tab = "photos" else nav.popBackStack() }, kicker = "Media") {
            TextButton(onClick = { tab = "search" }) { Text("Search") }
        }
        if (tab == "collections") PlaceTabs(listOf("people" to "People", "memories" to "On this day"), collection, { collection = it })
        CompositionLocalProvider(LocalInHub provides true) {
            Box(Modifier.weight(1f).fillMaxWidth()) {
                when (tab) {
                    "photos" -> GalleryScreen(id, nav, embedded = true)
                    "albums" -> AlbumsScreen(id, nav)
                    "collections" -> if (collection == "people") PeopleScreen(id, nav) else PanelBody(id, "memories", Modifier.fillMaxSize())
                    "search" -> PanelBody(id, "photos", Modifier.fillMaxSize())
                    "camera" -> CameraScreen(id, nav)
                    else -> Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(16.dp),
                        verticalArrangement = Arrangement.spacedBy(10.dp)) {
                        @Composable fun entry(title: String, sub: String, go: () -> Unit) = Panel(onClick = go) {
                            Text(title, fontSize = 15.sp, color = P.text)
                            Text(sub, fontSize = 12.sp, color = P.mute)
                        }
                        entry("Search", "Find photos by what is in them, places and dates") { tab = "search" }
                        entry("Duplicates", "Find copies and pick which to keep") { nav.navigate("dupes/$enc") }
                        entry("Photo tools", "Select many, convert, edit") { nav.navigate("gallery/$enc?select=1") }
                        entry("Camera", "Take a photo straight into Homelab") { tab = "camera" }
                        // 2026-12-06 (owner: "the splat page is only reachable through search")
                        entry("3D splats", "Turn a video or photos into a 3D scene (made on the gaming PC)") { nav.navigate("splats/$enc") }
                        entry("Phone photo sync", "Back up this phone's camera roll") { nav.navigate("sync/$enc") }
                    }
                }
            }
        }
        // the bottom bar
        Row(Modifier.fillMaxWidth().background(P.surf.copy(alpha = .62f)).navigationBarsPadding().padding(vertical = 6.dp),
            horizontalArrangement = Arrangement.SpaceEvenly) {
            listOf("photos" to "Photos", "albums" to "Albums", "collections" to "Collections", "menu" to "≡  Menu").forEach { (k, l) ->
                val on = tab == k || (k == "menu" && tab in setOf("search", "camera"))
                Text(l, fontSize = 13.sp, fontWeight = if (on) FontWeight.Bold else FontWeight.Normal,
                    color = if (on) P.text else P.mute,
                    modifier = Modifier.clip(RoundedCornerShape(50)).background(if (on) P.acc.copy(alpha = 0.16f) else Color.Transparent)
                        .clickable { tab = k }.padding(horizontal = 14.dp, vertical = 8.dp))
            }
        }
    }
}

// ---------------------------------------------------------------------------- Machines: one card per computer

@Composable
fun MachinesScreen(id: String, nav: NavHostController) {
    val enc = Uri.encode(id)
    val ovs by Repo.overviews.collectAsState()
    val ov = ovs[id]
    var pc by keptState<JSONObject?>("Places.MachinesScreen.pc:$id", null)
    var tick by remember { mutableIntStateOf(0) }
    val r = rememberRunner()
    LaunchedEffect(id, tick) {
        runCatching { Features.probe(id, "gamingpc") { Repo.gpc(id) } }.onSuccess { pc = it }   // one missed answer keeps the card
        delay(10_000); tick++   // live numbers while the page is open
    }
    Column(Modifier.fillMaxSize()) {
        HlBackHeader("Machines", { nav.popBackStack() }, kicker = "Server")
        Column(Modifier.weight(1f).verticalScroll(rememberScrollState()).padding(horizontal = 16.dp).padding(bottom = 16.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp)) {
            // the server itself
            Panel {
                PanelHead(Repo.server(id)?.name ?: "Server", if (ov != null) "ON" else "…", if (ov != null) Good else P.mute)
                if (ov != null) {
                    Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        KvBox("CPU", "${ov.cpu}%", Modifier.weight(1f))
                        KvBox("Memory", "${ov.mem}%", Modifier.weight(1f))
                        KvBox("Disk", "${ov.mainDisk?.percent ?: 0}%", Modifier.weight(1f), color = if ((ov.mainDisk?.percent ?: 0) > 90) Bad else P.text)
                    }
                    Lbl(listOfNotNull(ov.temp?.let { "$it °C" }, "up ${ov.uptime / 86400} d ${ov.uptime % 86400 / 3600} h",
                        "${ov.containers.count { it.running }} containers").joinToString(" · "))
                }
                Spacer(Modifier.height(6.dp))
                Row(Modifier.sideScroll(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    HlButton("Screen", small = true) { nav.navigate("screens/$enc") }
                    HlButton("Terminal", small = true) { nav.navigate("terminal/$enc") }
                    HlButton("Containers", small = true) { nav.navigate("srv/$enc/containers") }
                    HlButton("Power", small = true) { nav.navigate("srv/$enc/admin") }
                }
            }
            // the gaming PC
            pc?.let { g ->
                val h = g.optJSONObject("helper")
                val gpu = h?.optJSONObject("gpu")
                val on = g.optBoolean("online")
                Panel {
                    PanelHead(h?.optString("name")?.ifBlank { null } ?: "Gaming PC", if (on) "ON" else "ASLEEP", if (on) Good else P.mute)
                    Lbl(g.optString("line"))
                    if (on && h != null) {
                        Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                            h.optInt("cpu", -1).takeIf { it >= 0 }?.let { KvBox("CPU", "$it%", Modifier.weight(1f)) }
                            if (h.has("ram_used_gb")) KvBox("RAM", "${h.optDouble("ram_used_gb")}/${h.optDouble("ram_total_gb")} GB", Modifier.weight(1f))
                            gpu?.let { KvBox("GPU", "${it.optInt("util")}%", Modifier.weight(1f), color = if (it.optInt("util") > 85) Warn else P.text) }
                        }
                        gpu?.let {
                            Lbl(listOfNotNull(it.optString("name"),
                                "VRAM ${"%.1f".format(it.optDouble("mem_used") / 1024)}/${"%.1f".format(it.optDouble("mem_total") / 1024)} GB",
                                it.optDouble("power_w").takeIf { w -> !w.isNaN() && w > 0 }?.let { w -> "${w.toInt()} W" },
                                it.optDouble("temp_c").takeIf { t -> !t.isNaN() && t > 0 }?.let { t -> "${t.toInt()} °C" }).joinToString(" · "))
                            HlProgress((it.optDouble("mem_used") / it.optDouble("mem_total").coerceAtLeast(1.0)).toFloat())
                        }
                        h.optJSONArray("ollama_loaded")?.strings()?.takeIf { it.isNotEmpty() }?.let { Lbl("AI loaded: " + it.joinToString(", ")) }
                        h.optJSONArray("games")?.strings()?.takeIf { it.isNotEmpty() }?.let { Lbl("Playing: " + it.joinToString(", "), color = P.acc) }
                        if (!h.has("cpu")) Lbl("CPU and RAM appear after the PC helper is updated (re-run the installer on the PC).", color = P.mute)
                    }
                    Spacer(Modifier.height(6.dp))
                    Row(Modifier.sideScroll(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        if (!on) HlButton("Wake", small = true, fill = true) { r.run { Repo.gpcWake(id); tick++ } }
                        else HlButton("Sleep", small = true) { r.run { Repo.gpcSleep(id); tick++ } }
                        HlButton("Gaming PC page", small = true) { nav.navigate("gamingpc/$enc") }
                        HlButton("Game streaming", small = true) { nav.navigate("tv/$enc") }
                    }
                }
            }
            r.error?.let { ErrorFix(it) }
            Repo.server(id)?.let { GroupBody(it, "machines", nav, true) }
        }
    }
}

// ---------------------------------------------------------------------------- Health: tiles, problems first

@Composable
fun HealthScreen(id: String, nav: NavHostController) {
    val enc = Uri.encode(id)
    val ctx = LocalContext.current
    val s = Repo.server(id)
    var isManager by remember(id) { mutableStateOf(ManagerCache.get(id)) }
    LaunchedEffect(id) { runCatching { isManager = Repo.managerState(id)?.optBoolean("is_manager") == true } }
    val ovs by Repo.overviews.collectAsState()
    val ov = ovs[id]
    Column(Modifier.fillMaxSize()) {
        HlBackHeader("Health", { nav.popBackStack() }, kicker = "Server")
        if (ov == null) { Lbl("Waiting for the server…", modifier = Modifier.padding(16.dp)); return@Column }
        data class T(val name: String, val line: String, val level: Int, val route: String)   // level 0 ok, 1 look, 2 act
        val disk = ov.disks.filterNot { it.mount.startsWith("/run/media") || it.mount.startsWith("/media/") }.maxByOrNull { it.percent }
        val badDrives = ov.drives.count { !it.optBoolean("ok", true) }
        val badBackups = ov.backups.count { !it.optBoolean("ok", true) }
        val badContainers = ov.containers.count { it.bad }
        val failed = ov.services.count { it.optString("a") == "failed" }
        val newDevices = ov.lan?.optJSONArray("new")?.length() ?: 0
        val tiles = listOf(
            T("Disks", disk?.let { "${it.label} ${it.percent}% full" } ?: "–", if ((disk?.percent ?: 0) >= 95) 2 else if ((disk?.percent ?: 0) >= 85) 1 else 0, "storage/$enc"),
            T("Drives", if (badDrives > 0) "$badDrives need attention" else "${ov.drives.size} healthy", if (badDrives > 0) 2 else 0, "storage/$enc"),
            T("Backups", if (badBackups > 0) "$badBackups failed or old" else "${ov.backups.size} up to date", if (badBackups > 0) 2 else 0, "panel/$enc/backupreport"),
            T("Containers", if (badContainers > 0) "$badContainers stopped badly" else "${ov.containers.count { it.running }} running", if (badContainers > 0) 1 else 0, "srv/$enc/containers"),
            T("Services", if (failed > 0) "$failed failed" else "${ov.services.size} fine", if (failed > 0) 2 else 0, "srv/$enc/status"),
            T("Network", if (newDevices > 0) "$newDevices unknown device(s)" else (ov.lan?.optJSONObject("wan")?.takeIf { it.has("ok") }?.let { w -> if (w.optBoolean("ok") || w.optInt("ok") == 1) "Internet ${w.optInt("ms")} ms" else "Internet down" } ?: "OK"),
                if (ov.lan?.optJSONObject("wan")?.takeIf { it.has("ok") }?.let { it.optBoolean("ok") || it.optInt("ok") == 1 } == false) 2 else if (newDevices > 0) 1 else 0, "security/$enc"),
            T("CPU / memory", "CPU ${ov.cpu}% · memory ${ov.mem}%", if (ov.mem >= 95 || ov.cpu >= 95) 1 else 0, "procs/$enc"),
            T("Temperature", ov.temp?.let { "$it °C" } ?: "–", if ((ov.temp ?: 0) >= 85) 2 else if ((ov.temp ?: 0) >= 75) 1 else 0, "srv/$enc/status"),
            T("Alerts", if (ov.alerts.isEmpty()) "None" else "${ov.alerts.size} open", if (ov.alerts.isNotEmpty()) 1 else 0, "alertsinbox/$enc"),
            T("Logs", "Agent log", 0, "logs/$enc"),
        ).sortedByDescending { it.level }
        Refreshable({ Repo.kick(id) }, Modifier.weight(1f)) {
        Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(horizontal = 16.dp).padding(bottom = 16.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp)) {
            val worst = tiles.maxOf { it.level }
            Panel {
                PanelHead(when (worst) { 2 -> "Something needs you"; 1 -> "A few things to look at"; else -> "All good" },
                    null, when (worst) { 2 -> Bad; 1 -> Warn; else -> Good })
                Lbl(tiles.filter { it.level > 0 }.joinToString(" · ") { it.name + ": " + it.line }.ifBlank { "Disks, backups, services and the network are fine." })
                Spacer(Modifier.height(6.dp))
                // feature 20: one tap hands the problems to the AI agent (OpenCode, full tools); it asks before risky steps
                HlButton(if (worst > 0) "Fix it for me (AI agent)" else "Ask the AI agent to check everything", small = true, fill = worst > 0) {
                    startAgentChat(ctx, nav, id, "Health check of this server. The phone shows: " +
                        tiles.joinToString("; ") { it.name + " = " + it.line } +
                        ". Investigate anything that is not fine with your tools, fix what is safe to fix, and ask me before anything " +
                        "destructive (deleting data, restarting services, sudo). End with a short list: what you found, what you fixed, what I must do.")
                }
                // 2026-12-08 (owner): the same, handed to Claude Code on the server instead of OpenCode
                if (worst > 0) HlButton("✨ Fix with Claude Code", small = true) {
                    startClaudeFix(ctx, nav, id, "Health check problems: " + tiles.filter { it.level > 0 }.joinToString("; ") { it.name + " = " + it.line })
                }
            }
            tiles.chunked(2).forEach { pair ->
                Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                    pair.forEach { t ->
                        val c = when (t.level) { 2 -> Bad; 1 -> Warn; else -> Good }
                        Column(Modifier.weight(1f).height(92.dp).clip(RoundedCornerShape(16.dp)).background(P.surf.copy(alpha = .62f))
                            .clickable { nav.navigate(t.route) }.padding(12.dp), verticalArrangement = Arrangement.SpaceBetween) {
                            Row(verticalAlignment = Alignment.CenterVertically) {
                                Box(Modifier.width(8.dp).height(8.dp).clip(RoundedCornerShape(4.dp)).background(c))
                                Spacer(Modifier.width(8.dp))
                                Text(t.name, fontSize = 14.sp, fontWeight = FontWeight.SemiBold, color = P.text)
                            }
                            Text(t.line, fontSize = 12.sp, color = if (t.level > 0) c else P.mute, maxLines = 2, overflow = TextOverflow.Ellipsis)
                        }
                    }
                    if (pair.size == 1) Spacer(Modifier.weight(1f))
                }
            }
            // 2026-11-22: these server reports used to be rows at the bottom of Overview; they are tiles now.
            if (s != null) {
                GroupBody(s, "health", nav, isManager)
            }
        }
        }
    }
}

// ---------------------------------------------------------------------------- Server settings (out of the phone's Settings)

@Composable
fun ServerSettingsScreen(id: String, nav: NavHostController) {
    val enc = Uri.encode(id)
    var annas by remember { mutableStateOf(false) }
    if (annas) AnnasMirrorDialog(id) { annas = false }
    val panels = rememberPanels(id).orEmpty().filter { placeOf(it) == "settings" && it.optString("id") !in Menu.placed && it.optString("id") !in Menu.NAMED_PANELS }
    Column(Modifier.fillMaxSize()) {
        HlBackHeader("Server settings", { nav.popBackStack() }, kicker = Repo.server(id)?.name ?: "Server")
        Column(Modifier.weight(1f).verticalScroll(rememberScrollState()).padding(horizontal = 16.dp).padding(bottom = 16.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp)) {
            Repo.server(id)?.let { GroupBody(it, "setup", nav, true) }
            CompactTiles(buildList {
                add(Triple(PIco.BOOKS, "Book sources") { annas = true })
                panels.forEach { p -> add(Triple(panelIcon(p.optString("id")), p.optString("title")) { nav.navigate("panel/$enc/${Uri.encode(p.optString("id"))}") }) }
            })
            // 2026-12-13 (owner): "use the phone as storage" for every anime and manga, from the server's own settings too
            GroupLbl("Phone as storage")
            PhoneStorageSwitches(id, listOf("anime", "manga"))
        }
    }
}

// ---------------------------------------------------------------------------- Manager: every manager-only thing, in one place

@Composable
fun ManagerHubScreen(id: String, nav: NavHostController) {
    val ctx = LocalContext.current
    val s = Repo.server(id)
    var isManagerDevice by remember(id) { mutableStateOf(ManagerCache.get(id)) }
    var checked by remember(id) { mutableStateOf(false) }
    LaunchedEffect(id) {
        runCatching { isManagerDevice = Repo.managerState(id)?.optBoolean("is_manager") == true; ManagerCache.put(id, isManagerDevice) }
        checked = true
    }
    Column(Modifier.fillMaxSize()) {
        HlBackHeader("Manager", { nav.popBackStack() }, kicker = "Only for managers")
        // 2026-12-07 (owner: "takes a good while to load the icons and squares"): the tiles waited for the manager check
        // (slow over the tunnel). A phone known to be a manager draws them at once; the check only confirms it.
        if (s == null || (!checked && !isManagerDevice)) return@Column
        if (!Access.manager(id, isManagerDevice)) { Hint("Only the manager phone or a manager account can open this."); return@Column }
        Column(Modifier.weight(1f).verticalScroll(rememberScrollState()).padding(horizontal = 16.dp).padding(bottom = 16.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp)) {
            // 2026-12-20: these live in their own groups on the Server tab now; old pins and links still land here
            listOf("people", "security", "updates").forEach { GroupBody(s, it, nav, true) }
        }
    }
}

// ---------------------------------------------------------------------------- AI: chats first

@Composable
fun AiHubScreen(id: String, nav: NavHostController) {
    var tab by rememberSaveable { mutableStateOf("chats") }
    androidx.activity.compose.BackHandler(enabled = tab != "chats") { tab = "chats" }
    Column(Modifier.fillMaxSize()) {
        HlBackHeader("AI", { nav.popBackStack() }, kicker = "Local AI · OpenCode · Claude")
        // "Documents" belongs in Files (Paperless); this tab is the document *question* screen, so name it honestly.
    // 2026-12-07 (owner): "Remove workshop" - the tab and its entry points are gone; the server loop stays off.
    PlaceTabs(listOf("chats" to "Chats", "models" to "Models", "docs" to "Ask your documents", "more" to "More", "pages" to "All AI pages"), tab, { tab = it })
        CompositionLocalProvider(LocalInHub provides true) {
            Box(Modifier.fillMaxSize()) {
                when (tab) {
                    "chats" -> AiChatListScreen(id, nav)
                    "models" -> ModelManagerScreen(id, nav)
                    "docs" -> AskScreen(id, nav)
                    "pages" -> Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                        Repo.server(id)?.let { GroupBody(it, "ai", nav, Access.manager(id, ManagerCache.get(id))) } }
                    else -> AiScreen(id, nav)
                }
            }
        }
    }
}

// ---------------------------------------------------------------------------- Home's own grid ("Pin to Home")

/** Tiles pinned to Home. Old labels still work; migrated quick actions use `q:`/`f:`/`act:` tokens. */
object TilePins {
    private const val KEY = "home_pins"
    private const val QUICK_DONE = "quick_migrated:"
    private val DEFAULT = listOf("Downloads", "Watch", "Read", "AI", "Photos", "Machines")
    var pins by mutableStateOf<List<String>>(emptyList())
        private set
    private var loaded = false

    private fun sp() = Repo.app.getSharedPreferences("home", android.content.Context.MODE_PRIVATE)

    fun load(server: String = "") {
        if (!loaded) {
            loaded = true
            pins = sp().getString(KEY, null)?.split("\n")?.filter { it.isNotBlank() } ?: DEFAULT
            // 2026-11-23: YouTube moved into Watch (owner) - take its Home tile away once; pinning it again still works
            if (!sp().getBoolean("yt_moved", false)) {
                pins = pins.filter { it != "YouTube" }
                sp().edit().putString(KEY, pins.joinToString("\n")).putBoolean("yt_moved", true).apply()
            }
        }
        // One-time migration: every server that had a saved Quick actions choice, plus the server now on screen
        // (which supplies the default choice even if the owner never opened the old Edit dialog).
        Repo.app.getSharedPreferences("quick", android.content.Context.MODE_PRIVATE).all.keys
            .filter { it.startsWith("k:") }.forEach { migrate(it.removePrefix("k:")) }
        if (server.isNotBlank()) migrate(server)
    }

    private fun migrate(server: String) {
        if (server.isBlank() || sp().getBoolean(QUICK_DONE + server, false)) return
        val moved = QuickPrefs.get(Repo.app, server).map { QuickPins.fromKey(it, server) }
        pins = (pins + moved).distinct()
        sp().edit().putString(KEY, pins.joinToString("\n")).putBoolean(QUICK_DONE + server, true).apply()
    }

    /** Edit mode for "Yours" - kept here, not in the screen, so removing a tile (which redraws Home) can't drop it. */
    var editing by mutableStateOf(false)

    /** Move a pinned tile [by] places (-1 = earlier, 1 = later). Owner request 2026-11-23: edit "Yours" by long press. */
    fun move(token: String, by: Int) {
        load()
        val l = pins.toMutableList(); val i = l.indexOf(token); val j = i + by
        if (i < 0 || j !in l.indices) return
        l.removeAt(i); l.add(j, token)
        pins = l; sp().edit().putString(KEY, l.joinToString("\n")).apply()
    }

    fun remove(token: String) {
        load()
        pins = pins - token; sp().edit().putString(KEY, pins.joinToString("\n")).apply()
    }

    fun toggle(token: String): Boolean {
        load()
        val now = if (token in pins) pins - token else pins + token   // never truncate: migrated actions must stay
        pins = now
        sp().edit().putString(KEY, now.joinToString("\n")).apply()
        return token in now
    }

    /** Toggle by a tile's LABEL (the long-press sheets know only that). Removes whatever token already shows as this
     *  label - a built-in quick tile's q:<key> included - so e.g. "Media" (q:cloud) can actually be taken off Home. */
    fun toggleLabel(label: String) {
        load()
        val here = pins.filter { it == label || it == "f:$label" ||
            (it.startsWith("q:") && (it.removePrefix("q:") == label.lowercase() || BUILTIN_QUICK_LABEL[it.removePrefix("q:")] == label)) }
        val now = if (here.isNotEmpty()) pins - here.toSet() else pins + preferredPinToken(label)
        pins = now
        sp().edit().putString(KEY, now.joinToString("\n")).apply()
    }
}

private data class HomeTile(val token: String, val label: String, val icon: String, val open: () -> Unit)

/** The pinned grid: two columns of wide tiles like a music app's quick grid. */
@OptIn(androidx.compose.foundation.ExperimentalFoundationApi::class)
@Composable
fun HomePinned(s: Server, nav: NavHostController, isManager: Boolean,
               actions: List<Action> = emptyList(), toast: (String) -> Unit = {}) {
    val ctx = LocalContext.current
    LaunchedEffect(s.id) { TilePins.load(s.id) }
    val quick = rememberQuickDefs(s, actions, nav, toast)
    // Resolve pins back to their original tap, whether they were old feature labels or migrated quick actions.
    val tiles = TilePins.pins.mapNotNull { token ->
        val d = when {
            token.startsWith("q:") -> quick.firstOrNull { it.key == token.removePrefix("q:") }
            token.startsWith("act:") -> {
                val (who, aid) = QuickPins.parseAction(token) ?: return@mapNotNull null
                if (who == s.id) quick.firstOrNull { it.key == "act:$aid" } else null
            }
            token.startsWith("f:") -> FEATURES
                .firstOrNull { it.name == token.removePrefix("f:") && (isManager || !it.manager) }
                ?.let { QuickDef(token, shortName(it), it.icon) { nav.openFeature(ctx, s, it) } }
            else -> FEATURES
                .firstOrNull { (shortName(it) == token || it.name == token) && (isManager || !it.manager) }
                ?.let { QuickDef(token, shortName(it), it.icon) { nav.openFeature(ctx, s, it) } }
        }
        d?.let { token to it }
    }.distinctBy { it.second.label }.map { (token, d) -> HomeTile(token, d.label, d.icon, d.go) }

    // 2026-11-23 fix (owner: after removing a tile, editing closed and holding a tile no longer worked until the app
    // restarted): the edit switch lives in TilePins, and every tile is keyed by its pin so its gestures follow it.
    val editing = TilePins.editing
    androidx.activity.compose.BackHandler(enabled = editing) { TilePins.editing = false }
    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            GroupLbl("Yours")
            Spacer(Modifier.weight(1f))
            if (editing) TextButton(onClick = { TilePins.editing = false }) { Text("Done") }
            else if (LookPrefs.bento && tiles.size >= 4) TextButton(onClick = { TilePins.editing = true }) { Text("Arrange") }
            else Lbl("hold a tile, then drag to move it", color = P.mute)
        }
        // 2026-12-07 (pick 55, bento Home): your first pinned tile is big, the next two stack beside it. Hold one to
        // arrange them as before (editing shows the plain rows).
        if (!editing && LookPrefs.bento && tiles.size >= 4) BentoTiles(tiles.map { Triple(it.icon, it.label, it.open) })
        else tiles.chunked(2).forEach { pair ->
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                pair.forEachIndexed { i, tile -> androidx.compose.runtime.key(tile.token) {
                    // 2026-12-06 (owner pick "arrange Home by dragging"): in edit mode drag a tile; it moves one place each
                    // half tile sideways (or a whole row up/down), the others make room
                    var drag by remember { mutableStateOf(androidx.compose.ui.geometry.Offset.Zero) }
                    Row(Modifier.weight(1f).height(56.dp)
                        .graphicsLayer { translationX = drag.x; translationY = drag.y; if (editing) rotationZ = if (i % 2 == 0) -.6f else .6f }
                        .clip(RoundedCornerShape(12.dp)).background(if (P.glass) P.surf.copy(alpha = .7f) else P.surf)
                        .then(if (editing) Modifier.pointerInput(tile.token) {
                            detectDragGestures(onDragEnd = { drag = androidx.compose.ui.geometry.Offset.Zero },
                                onDragCancel = { drag = androidx.compose.ui.geometry.Offset.Zero }) { change, amount ->
                                change.consume(); drag += amount
                                val w = size.width.toFloat(); val h = size.height.toFloat()
                                when {
                                    drag.x > w * .55f -> { TilePins.move(tile.token, 1); drag = drag.copy(x = drag.x - w); Haptics.tap() }
                                    drag.x < -w * .55f -> { TilePins.move(tile.token, -1); drag = drag.copy(x = drag.x + w); Haptics.tap() }
                                    drag.y > h * .8f -> { TilePins.move(tile.token, 2); drag = drag.copy(y = drag.y - h); Haptics.tap() }
                                    drag.y < -h * .8f -> { TilePins.move(tile.token, -2); drag = drag.copy(y = drag.y + h); Haptics.tap() }
                                }
                            }
                        } else Modifier)
                        .combinedClickable(onClick = { if (!TilePins.editing) tile.open() }, onLongClick = { Haptics.tap(); TilePins.editing = true }),
                        verticalAlignment = Alignment.CenterVertically) {
                        Box(Modifier.width(52.dp).fillMaxSize(),   // 2026-12-07: one glass tile, no darker/lighter halves
                            contentAlignment = Alignment.Center) { LineIcon(tile.icon, P.acc, 22.dp, box = 24f) }
                        Spacer(Modifier.width(10.dp))
                        Text(tile.label, fontSize = 13.sp, fontWeight = FontWeight.SemiBold, color = P.text, maxLines = 2,
                            overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f).padding(end = 4.dp))
                        if (editing) {
                            val first = TilePins.pins.indexOf(tile.token) == 0
                            val last = TilePins.pins.indexOf(tile.token) == TilePins.pins.size - 1
                            Text("◀", color = if (first) P.mute else P.acc, fontSize = 15.sp,
                                modifier = Modifier.clickable(enabled = !first) { TilePins.move(tile.token, -1) }.padding(6.dp))
                            Text("▶", color = if (last) P.mute else P.acc, fontSize = 15.sp,
                                modifier = Modifier.clickable(enabled = !last) { TilePins.move(tile.token, 1) }.padding(6.dp))
                            Text("✕", color = Bad, fontSize = 15.sp,
                                modifier = Modifier.clickable { TilePins.remove(tile.token) }.padding(start = 2.dp, end = 8.dp, top = 6.dp, bottom = 6.dp))
                        }
                    }
                } }
                if (pair.size == 1) Spacer(Modifier.weight(1f))
            }
        }
    }
}

fun shortName(f: Feat) = f.name.substringBefore(" (").substringBefore(" /")

/** Home's "Find my devices" card (Locate left the bottom bar; it is one tap from Home). */
@Composable
fun FindDevicesCard(nav: NavHostController) {
    Row(Modifier.fillMaxWidth().clip(RoundedCornerShape(16.dp)).background(P.surf.copy(alpha = .62f)).clickable { nav.navigate("locate") }.padding(16.dp),
        verticalAlignment = Alignment.CenterVertically) {
        LineIcon(PIco.LOCATE, P.acc, 24.dp, box = 24f)
        Spacer(Modifier.width(12.dp))
        Column(Modifier.weight(1f)) {
            Text("Find my devices", fontSize = 15.sp, fontWeight = FontWeight.SemiBold, color = P.text)
            Lbl("Phone, watch and cards on the map · ring one")
        }
        Text("›", fontSize = 20.sp, color = P.mute)
    }
}

@Suppress("unused") private val unusedColor = Color.Unspecified


/** Opens a new Agent-mode chat that sends [text] by itself (feature 20 and other "ask the AI" buttons). */
fun startAgentChat(ctx: android.content.Context, nav: NavHostController, id: String, text: String) {
    val c = AiChats.new("").put("mode", "oc").put("pending", text).put("title", text.take(50))
    AiChats.save(ctx, c)
    nav.navigate("aichat/${Uri.encode(id)}/${c.optString("id")}")
}


// ---------------------------------------------------------------------------- review 2 #14: offline badge
/** A small ⤓ on anything kept on this phone (it opens with no connection). */
@Composable
fun OfflineBadge(modifier: Modifier = Modifier) {
    Text("⤓", fontSize = 11.sp, color = P.bg, modifier = modifier.padding(4.dp).clip(RoundedCornerShape(50)).background(P.good)
        .padding(horizontal = 5.dp, vertical = 1.dp))
}

/** The slim "Offline" banner on every screen when the server in focus cannot be reached. */
@Composable
fun OfflineBanner() {
    val servers by Repo.servers.collectAsState()
    val links by Repo.links.collectAsState()
    val s = Focus.resolve(servers, links) ?: return
    val l = links[s.id] ?: return
    if (l.online || l.seen == 0L) return
    Text("Offline · ${s.name} can't be reached - showing what's on this phone", fontSize = 12.sp, color = P.text,
        modifier = Modifier.fillMaxWidth().background(P.warn.copy(alpha = 0.25f)).statusBarsPadding().padding(horizontal = 16.dp, vertical = 6.dp))
}

// ---------------------------------------------------------------------------- review 2 #8: changes with the time of day
object UseLog {
    private fun sp() = Repo.app.getSharedPreferences("use_log", android.content.Context.MODE_PRIVATE)
    fun part(h: Int = java.util.Calendar.getInstance().get(java.util.Calendar.HOUR_OF_DAY)) =
        when (h) { in 5..10 -> "morning"; in 11..16 -> "day"; in 17..21 -> "evening"; else -> "night" }
    fun opened(name: String) { val k = part() + "|" + name; sp().edit().putInt(k, sp().getInt(k, 0) + 1).apply() }
    fun top(n: Int): List<String> = sp().all.filter { it.key.startsWith(part() + "|") }.entries
        .sortedByDescending { (it.value as? Int) ?: 0 }.map { it.key.substringAfter("|") }.take(n)
}

@Composable
fun HomeSuggestions(s: Server, nav: NavHostController, isManager: Boolean) {
    val ctx = LocalContext.current
    val part = UseLog.part()
    val defaults = when (part) {
        "morning" -> listOf("Briefing", "Health", "Read")
        "day" -> listOf("Downloads", "Files", "AI")
        "evening" -> listOf("Watch", "Music", "Read")
        else -> listOf("Read", "Music", "Health")
    }
    val names = (UseLog.top(3) + defaults).distinct().take(4)
    val feats = names.mapNotNull { n -> FEATURES.firstOrNull { shortName(it) == n || it.name == n } }.filter { isManager || !it.manager }
    if (feats.isEmpty()) return
    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        GroupLbl("For this ${if (part == "day") "afternoon" else part}")
        Row(Modifier.sideScroll(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            feats.forEach { f ->
                Row(Modifier.clip(RoundedCornerShape(50)).background(P.surf.copy(alpha = .62f)).clickable { nav.openFeature(ctx, s, f) }
                    .padding(horizontal = 14.dp, vertical = 10.dp), verticalAlignment = Alignment.CenterVertically) {
                    LineIcon(f.icon, P.acc, 18.dp, box = 24f)
                    Spacer(Modifier.width(8.dp))
                    Text(shortName(f), fontSize = 13.sp, color = P.text)
                }
            }
        }
    }
}

// ---------------------------------------------------------------------------- review 2 #9: alerts inbox
private const val ALERT_LOG_TTL_MS = 30L * 86400_000
private const val ALERT_LOG_MAX = 300

/** PHONE-08 / PHONE-BUG-03: null means prefs are already up to date, so callers skip the disk write. */
internal fun mergeAlertLog(stored: List<JSONObject>, alerts: List<Alert>, now: Long): List<JSONObject>? {
    if (alerts.isEmpty()) return null
    val known = stored.mapTo(HashSet()) { it.optString("id") }
    val fresh = alerts.filter { it.id !in known }
    val merged = stored.toMutableList()
    fresh.forEach { merged.add(JSONObject().put("id", it.id).put("x", it.text).put("t", now)) }
    val keep = merged.filter { now - it.optLong("t") < ALERT_LOG_TTL_MS }.takeLast(ALERT_LOG_MAX)
    if (fresh.isEmpty() && keep.size == stored.size && keep.indices.all { keep[it] === stored[it] }) return null
    return keep
}

object AlertLog {
    private fun sp() = Repo.app.getSharedPreferences("alert_log", android.content.Context.MODE_PRIVATE)
    fun record(serverId: String, alerts: List<Alert>) {
        val arr = runCatching { org.json.JSONArray(sp().getString(serverId, "[]")) }.getOrDefault(org.json.JSONArray())
        val stored = (0 until arr.length()).map { arr.getJSONObject(it) }
        val updated = mergeAlertLog(stored, alerts, System.currentTimeMillis()) ?: return
        sp().edit().putString(serverId, org.json.JSONArray(updated).toString()).apply()
    }
    fun all(serverId: String): List<JSONObject> = runCatching { org.json.JSONArray(sp().getString(serverId, "[]")) }
        .getOrDefault(org.json.JSONArray()).let { a -> (0 until a.length()).map { a.getJSONObject(it) } }.sortedByDescending { it.optLong("t") }
    fun lastRead(serverId: String) = sp().getLong("read_$serverId", 0)
    fun markRead(serverId: String) = sp().edit().putLong("read_$serverId", System.currentTimeMillis()).apply()
    /** Idea 14: what an alert is about. */
    fun group(id: String) = when {
        id.startsWith("d:") || id.startsWith("smart:") || id.startsWith("freeze:") -> "Drives"
        id.startsWith("c:") || id.startsWith("a:") -> "Containers and apps"
        id.startsWith("sec:") || id.startsWith("net:") || id.startsWith("blk:") -> "Network and security"
        id.startsWith("ready:") || id.startsWith("sort:") || id.startsWith("j:") -> "Downloads"
        id.startsWith("temp") || id.startsWith("t:") -> "Temperature"
        else -> kind(id)
    }

    /** 2 = urgent (failing drive, service down), 1 = look at it, 0 = for information. */
    fun severity(id: String) = when {
        id.startsWith("smart:") || id.startsWith("freeze:") || id.contains(":down") || id.startsWith("sec:dev") -> 2
        id.startsWith("d:") || id.contains("unhealthy") || id.startsWith("temp") || id.startsWith("a:") -> 1
        else -> 0
    }

    fun kind(id: String) = when {
        id.startsWith("sec:") || id.startsWith("net:") || id.startsWith("blk:") -> "Security"
        id.startsWith("ready:") || id.startsWith("sort:") || id.startsWith("j:") -> "Downloads"
        id.startsWith("brief:") -> "Briefing"
        else -> "Health"
    }
}

@Composable
fun AlertsInboxScreen(id: String, nav: NavHostController) {
    var filter by rememberSaveable { mutableStateOf("All") }
    var tick by remember { mutableIntStateOf(0) }
    val rows = remember(tick) { AlertLog.all(id) }
    val read = remember(tick) { AlertLog.lastRead(id) }
    Column(Modifier.fillMaxSize()) {
        HlBackHeader("Alerts", { nav.popBackStack() }, kicker = "Last 30 days") {
            TextButton(onClick = { AlertLog.markRead(id); tick++ }) { Text("Mark all read") }
        }
        PlaceTabs(listOf("All", "Security", "Downloads", "Health", "Briefing").map { it to it }, filter, { filter = it })
        val shown = rows.filter { filter == "All" || AlertLog.kind(it.optString("id")) == filter }
        if (shown.isEmpty()) { EmptyState("No alerts", "Nothing ${if (filter == "All") "" else filter.lowercase() + " "}in the last 30 days."); return@Column }
        androidx.compose.foundation.lazy.LazyColumn(Modifier.weight(1f).padding(horizontal = 16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            // idea 14 (2026-12-07): grouped by what they are about (drives, containers, network...), each with a coloured
            // edge for how serious it is
            val groups = shown.groupBy { AlertLog.group(it.optString("id")) }
            groups.forEach { (group, list) ->
            item(key = "g:$group") { GroupLbl("$group · ${list.size}") }
            itemsSafe(list, key = { it.optString("id") }) { a ->
                val unread = a.optLong("t") > read
                val sev = AlertLog.severity(a.optString("id"))
                Row(Modifier.fillMaxWidth().clip(RoundedCornerShape(14.dp)).background(P.surf.copy(alpha = .62f))
                    .drawBehind { drawRect(when (sev) { 2 -> P.bad; 1 -> P.warn; else -> P.good }, size = androidx.compose.ui.geometry.Size(4.dp.toPx(), size.height)) }
                    .padding(12.dp), verticalAlignment = Alignment.Top) {
                    Box(Modifier.padding(top = 5.dp).width(8.dp).height(8.dp).clip(RoundedCornerShape(4.dp))
                        .background(if (unread) P.acc else P.fill))
                    Spacer(Modifier.width(10.dp))
                    Column(Modifier.weight(1f)) {
                        Text(a.optString("x"), fontSize = 13.sp, color = P.text, maxLines = 4, overflow = TextOverflow.Ellipsis)
                        Lbl(AlertLog.kind(a.optString("id")) + " · " + java.text.SimpleDateFormat("EEE d MMM HH:mm", java.util.Locale.getDefault()).format(java.util.Date(a.optLong("t"))))
                    }
                }
            }
            }
        }
    }
}


/** Review 2 #4: swipe left/right on an empty part of the page for the next tab. Rows that scroll sideways keep
 *  their own swipe (they take the drag first), so only a "free" swipe changes the tab. */
fun Modifier.swipeTabs(keys: List<String>, current: String, onPick: (String) -> Unit): Modifier = pointerInput(keys, current) {
    var total = 0f
    detectHorizontalDragGestures(
        onDragStart = { total = 0f },
        onDragEnd = {
            val i = keys.indexOf(current)
            val limit = 120.dp.toPx()
            when {
                total < -limit && i < keys.size - 1 -> { Haptics.tap(); onPick(keys[i + 1]) }
                total > limit && i > 0 -> { Haptics.tap(); onPick(keys[i - 1]) }
            }
        },
    ) { _: androidx.compose.ui.input.pointer.PointerInputChange, dx: Float -> total += dx }
}

// ---------------------------------------------------------------------------- 2026-12-08: Fix with Claude Code
/**
 * Owner 2026-12-08: "make sure I can easily start Claude Code on error for you to fix the problem" + improvement 13
 * "Fix it buttons on every error". Opens a chat with the server's Claude Code session (mode "agent") that already holds
 * the problem, the screen it happened on and the app version, and tells Claude where the handoff is.
 */
fun startClaudeFix(ctx: android.content.Context, nav: NavHostController?, id: String?, problem: String) {
    val n = nav ?: AppNavigator.nav ?: return
    val server = id ?: Focus.id ?: return
    val ver = runCatching { ctx.packageManager.getPackageInfo(ctx.packageName, 0).versionName }.getOrNull().orEmpty()
    val where = runCatching { n.currentBackStackEntry?.destination?.route }.getOrNull().orEmpty()
    val text = "Something went wrong in the Homelab phone app $ver (screen: $where).\n\n$problem\n\n" +
        "Read the newest entry at the top of ~/projects/kicad-projects/Homelab-github/docs/LINUX-SERVER-HANDOFF.md first " +
        "(house rules: the server is on phone 4G - no external downloads; ask before deleting data, rebooting or sudo). " +
        "Find the cause on the server or in the app source, fix what is safe, and add what you did to the top of the handoff."
    val c = AiChats.new("").put("mode", "agent").put("pending", text).put("title", "Fix: " + problem.take(44))
    AiChats.save(ctx, c)
    n.navigate("aichat/${Uri.encode(server)}/${c.optString("id")}")
}

/** An error line with its fix button (improvement 13): the message, then "Fix with Claude Code". */
@Composable
fun ErrorFix(text: String, fontSize: androidx.compose.ui.unit.TextUnit = 12.sp) {
    val ctx = androidx.compose.ui.platform.LocalContext.current
    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Text(text, color = Bad, fontSize = fontSize)
        HlButton("✨ Fix with Claude Code", small = true, color = P.acc) { startClaudeFix(ctx, null, null, text) }
    }
}


/**
 * 2026-12-08 (owner pick, improvement 3 "one badge on every cover"): ✓ when the item is on this phone, ⤓ NN% while it is
 * on its way (queued, downloading or paused), nothing when it is only on the server. Reads the phone's own list only.
 */
@Composable
fun CoverBadge(server: String, kind: String, itemId: String, modifier: Modifier = Modifier) {
    if (itemId.isBlank()) return
    val ctx = androidx.compose.ui.platform.LocalContext.current
    val tick by OfflineMedia.changes.collectAsState()
    val e = remember(tick, server, itemId) { OfflineMedia.entry(ctx, server, kind, itemId) }
    val phone = e?.state == "done" || (kind != "jf" && OfflineBooks.has(ctx, server, itemId))
    val label = when {
        phone -> "✓"
        e == null || e.state == "error" -> return
        e.size > 0 -> "⤓ ${(e.done * 100 / e.size).toInt()}%"
        else -> "⤓"
    }
    Text(label, fontSize = 10.sp, color = P.bg, modifier = modifier.padding(4.dp).clip(RoundedCornerShape(50))
        .background(if (phone) P.good else P.acc).padding(horizontal = 6.dp, vertical = 1.dp))
}


/** 2026-12-17: game mode (server game_mode.py) - while a PC game runs, heavy services pause to free memory. */
@Composable
fun GameModeCard(id: String) {
    val r = rememberRunner()
    var gm by keptState<JSONObject?>("Places.GameModeCard.gm:$id", null)
    LaunchedEffect(id) { while (true) { gm = runCatching { Repo.gameMode(id) }.getOrNull() ?: gm; kotlinx.coroutines.delay(15_000) } }
    val g = gm ?: return
    if (!g.optBoolean("available", true)) return
    val held = g.optJSONArray("held")?.let { a -> (0 until a.length()).map { a.optString(it) } }.orEmpty()
    val mode = g.optString("mode", "auto")
    Panel {
        PanelHead("Game mode", if (held.isNotEmpty()) "GAMING" else null, if (held.isNotEmpty()) Warn else Good)
        Lbl(when {
            held.isNotEmpty() && g.optString("game").isNotBlank() ->
                "${g.optString("game")} is running · ${held.size} services paused to free memory"
            held.isNotEmpty() -> "${held.size} services paused"
            mode == "off" -> "Off: services keep running while you play."
            else -> "Pauses Immich, Paperless, RomM, voice, Forgejo and ESPHome while a game runs, then starts them again."
        })
        Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            listOf("off" to "Off", "auto" to "Auto", "on" to "On").forEach { (k, label) ->
                HlChip(label, mode == k) { r.run { gm = Repo.gameModeSet(id, k) } }
            }
        }
        if (held.isNotEmpty()) Lbl("Paused: " + held.joinToString(", ") { it.substringBefore('_').substringBefore("-1").replaceFirstChar { c -> c.uppercase() } }.let { it })
        r.error?.let { ErrorFix(it) }
    }
}
