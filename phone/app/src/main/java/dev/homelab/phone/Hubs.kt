package dev.homelab.phone

import android.net.Uri
import android.widget.Toast
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import org.json.JSONObject
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController

// The four bottom-bar sections. Base is ServersScreen; the other three show the server in Focus.

@Composable
fun LocateHub(nav: NavHostController) {
    val servers by Repo.servers.collectAsState()
    val links by Repo.links.collectAsState()
    val s = Focus.resolve(servers, links)
    if (s == null) {
        Column(Modifier.fillMaxSize()) { HlHeader("Find // Track", "Find Watch"); NoServerYet { nav.navigate("add") } }
        return
    }
    // 2.82: boxes as in the approved preview; the map and the watch live in the locator screen they open
    val ctx = LocalContext.current
    var isManager by remember(s.id) { mutableStateOf(ManagerCache.get(s.id)) }
    LaunchedEffect(s.id) { runCatching { isManager = Repo.managerState(s.id)?.optBoolean("is_manager") == true } }
    val enc = Uri.encode(s.id)
    fun launch(pkg: String) {
        val i = ctx.packageManager.getLaunchIntentForPackage(pkg)
        if (i != null) ctx.startActivity(i.addFlags(android.content.Intent.FLAG_ACTIVITY_NEW_TASK)) else nav.navigate("getapps/$enc")
    }
    Column(Modifier.fillMaxSize()) {
        HlHeader("Homelab // Locate", "Locate")
        ServerPicker(servers, s)
        Column(Modifier.weight(1f).verticalScroll(rememberScrollState()).padding(horizontal = 16.dp).padding(bottom = 16.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp)) {
            FeatureSearch(s, nav, isManager)
            GroupLbl("Find")
            CompactTiles(listOf(
                Triple(PIco.LOCATE, "Map & watch") { nav.navigate("locator/$enc") },
                Triple(PIco.SCREEN, "Watch Finder") { launch("dev.homelab.finder") },
            ))
            GroupLbl("Cards and mesh")
            CompactTiles(listOf(
                Triple(PIco.CHIP, "Mesh cards") { launch("dev.t1000e.companion") },
            ))
        }
    }
}

/**
 * Library: everything you open to read, watch, listen to or keep - notes, books, movies, music, photos, files - and the
 * tools next to them. 2.61: the same page as before 2.60 (owner: "like it was before but more buttons for new stuff"),
 * plus tiles for the file manager, people, documents, retro, voice memos and any other server panel placed in the library.
 */
@Composable
fun LibraryHub(nav: NavHostController) {
    val servers by Repo.servers.collectAsState()
    val links by Repo.links.collectAsState()
    val missing by Features.missing.collectAsState()
    val s = Focus.resolve(servers, links)
    Column(Modifier.fillMaxSize()) {
        HlHeader("Homelab // Library", "Library")
        if (s == null) { NoServerYet { nav.navigate("add") }; return@Column }
        val id = Uri.encode(s.id)
        var isManager by remember(s.id) { mutableStateOf(ManagerCache.get(s.id)) }
        LaunchedEffect(s.id) { runCatching { isManager = Repo.managerState(s.id)?.optBoolean("is_manager") == true } }
        LaunchedEffect(s.id) { runCatching { Features.probe(s.id, "files") { Repo.filesRoots(s.id) } } }
        val gone = missing[s.id] ?: emptySet()
        val panels = rememberPanels(s.id).orEmpty().filter { placeOf(it) == "library" }
        fun panel(pid: String) = panels.firstOrNull { it.optString("id") == pid }
        ServerPicker(servers, s)
        Column(Modifier.weight(1f).verticalScroll(rememberScrollState()).padding(horizontal = 16.dp).padding(bottom = 16.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp)) {
            GroupLbl("Yours")
            BigTiles(buildList {
                add(Triple(Ico.NOTES, "Notes" to "Cards, checklists, drawings") { nav.navigate("notes/$id") })
                add(Triple(Ico.BOOKS, "Books" to "epub, mobi, azw3, pdf") { nav.navigate("library/$id/books") })
                add(Triple(Ico.BOOKS, "Manga" to "Follow a series, chapters download themselves") { nav.navigate("manga/$id") })
                add(Triple(Ico.MOVIES, "Movies" to if ("jellyfin" in gone) "Streams from the PC" else "Jellyfin: posters, resume everywhere") { nav.navigate("movies/$id") })
                // Owner request 2026-11-22: Series is its own page, separate from Movies and Anime.
                add(Triple(Ico.MOVIES, "Series" to "TV shows and episodes, separate from anime") { nav.navigate("series/$id") })
                // Owner request 2026-11-22: two separate Anime pages beside Movies / Series.
                add(Triple(Ico.MOVIES, "Anime" to "Watch list, episodes and new episodes") { nav.navigate("anime/$id") })
                add(Triple(Ico.DOWNLOAD, "Anime downloads" to "Prowlarr search into qBittorrent's anime category") { nav.navigate("animedownloads/$id") })
                add(Triple(Ico.MOVIES, "YouTube" to "Videos you downloaded from YouTube") { nav.navigate("videowatcher/$id") })
                if (isManager) add(Triple(Ico.SCREEN, "TV & console" to "HDMI: game stream, desktop, films, music") { nav.navigate("tv/$id") })
                if (isManager && "arr" !in gone) add(Triple(Ico.DOWNLOAD, "Movie downloads" to "Radarr: find a film, it downloads") { nav.navigate("arr/$id/radarr") })
                if (isManager && "arr" !in gone) add(Triple(Ico.DOWNLOAD, "TV downloads" to "Sonarr: follow shows, episodes download") { nav.navigate("arr/$id/sonarr") })
                if (isManager && "arr" !in gone) add(Triple(Ico.DOWNLOAD, "Music downloads" to "Lidarr: artists and albums") { nav.navigate("arr/$id/lidarr") })
                if (isManager && "arr" !in gone) add(Triple(Ico.DOWNLOAD, "Book downloads" to "LazyLibrarian: ebooks and audiobooks") { nav.navigate("arr/$id/lazylibrarian") })
                add(Triple(Ico.MUSIC, "Music" to "Queue keeps playing") { nav.navigate("library/$id/music") })
                add(Triple(Ico.MUSIC, "Surround sound" to "Room, speakers, mic calibration") { nav.navigate("surround/$id") })
                add(Triple(Ico.PHOTO, "Photos" to "By month, with editor") { nav.navigate("gallery/$id") })
                add(Triple(Ico.FOLDER, "Files" to "Your cloud folders") { nav.navigate("cloud/$id") })
                add(Triple(Ico.DOWNLOAD, "Saved pages" to "Share a link to Homelab to keep a page") { nav.navigate("pages/$id") })
                add(Triple(Ico.DOWNLOAD, "Downloaded" to "Kept on this phone for offline") { nav.navigate("downloaded") })
            })
            // ---- new in 2.60/2.61, same style
            val more = buildList<Triple<String, Pair<String, String>, () -> Unit>> {
                if ("files" !in gone) add(Triple(Ico.CHIP, "File manager" to "Every disk: browse, search, trash") { nav.navigate("files/$id") })
                if ("immich" !in gone) add(Triple(Ico.PHOTO, "People" to (panel("people")?.optString("sub")?.ifBlank { null } ?: "Name the faces Immich found")) { nav.navigate("people/$id") })
                panel("documents")?.let { p -> add(Triple(Ico.NOTES, "Documents" to p.optString("sub")) { nav.navigate("panel/$id/documents") }) }
                panel("photos")?.let { p -> add(Triple(Ico.PHOTO, "Photo search" to p.optString("sub")) { nav.navigate("panel/$id/photos") }) }
                add(Triple(Ico.GAME, "Retro games" to (panel("retro")?.optString("sub")?.ifBlank { null } ?: "Systems, box art, saves, BIOS")) { nav.navigate("retro/$id") })
                panel("memos")?.let { p -> add(Triple(Ico.MUSIC, "Voice memos" to "Written out, searchable") { nav.navigate(if ("memosearch" in gone) "panel/$id/memos" else "memos/$id") }) }
                if (isManager && "ask" !in gone) add(Triple(Ico.CLAUDE, "Ask your documents" to "Answers from Paperless and your notes") { nav.navigate("ask/$id") })
                if (isManager && "subtitles" !in gone) add(Triple(Ico.MOVIES, "Subtitles" to "Portuguese and English for the films") { nav.navigate("subtitles/$id") })
                panels.filter { it.optString("id") !in setOf("people", "documents", "photos", "retro", "memos") }.forEach { p ->
                    add(Triple(Ico.LIST, p.optString("title") to p.optString("sub")) { nav.navigate("panel/$id/" + Uri.encode(p.optString("id"))) })
                }
            }
            if (more.isNotEmpty()) { GroupLbl("More"); BigTiles(more) }
            GroupLbl("Tools")
            TileGrid(buildList {
                add(Triple(Ico.CAMERA, "Camera") { nav.navigate("camera/$id") })
                add(Triple(Ico.SCREEN, "Screens") { nav.navigate("screens/$id") })
                add(Triple(Ico.SYNC, "Auto-sync") { nav.navigate("sync/$id") })
                add(Triple(Ico.DOWNLOAD, "Get apps") { nav.navigate("getapps/$id") })
                add(Triple(Ico.FOLDER, "All files") { nav.navigate("files/$id") })   // 2.93: the native Files screen, not the web page
                // managers get the native file tools (convert, compress, PDF...) like Server > File tools; others the web page
                add(Triple(Ico.EDIT, "File tools") {
                    nav.navigate("convert/${android.net.Uri.encode(id)}")   // 2.93: native file tools for everyone (the server checks the account)
                })
                if (isManager && "torrents" !in gone) add(Triple(Ico.DOWNLOAD, "Torrents") { nav.navigate("downloads/$id") })
            })
        }
    }
}

/** Retro handhelds: the server's panel, with the way into the Retro web page. */
@Composable
fun RetroScreen(id: String, nav: NavHostController) {
    Column(Modifier.fillMaxSize()) {
        HlBackHeader("Retro", { nav.popBackStack() }, kicker = "Library // Retro")
        PanelBody(id, "retro", Modifier.weight(1f)) {
            HlButton("Games, BIOS and saves", Modifier.fillMaxWidth(), fill = true) { nav.navigate("retro/${Uri.encode(id)}") }   // 2.93: native
        }
    }
}

/** People (Immich) as its own page. */
@Composable
fun PeopleScreen(id: String, nav: NavHostController) {
    Column(Modifier.fillMaxSize()) {
        HlBackHeader("People", { nav.popBackStack() }, kicker = "Library // Photos")
        PeopleBody(id, Modifier.weight(1f))
    }
}

/** Two big tiles to a row: icon, name and one line about it. */
@Composable
internal fun BigTiles(tiles: List<Triple<String, Pair<String, String>, () -> Unit>>) {
    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        tiles.chunked(2).forEach { row ->
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                row.forEach { (icon, text, go) ->
                    Panel(Modifier.weight(1f), onClick = go) {
                        LineIcon(icon, ThemeState.palette.acc, 28.dp)
                        Spacer(Modifier.height(8.dp))
                        Lbl(text.first, color = ThemeState.palette.text)
                        Text(text.second, fontSize = 11.5.sp, color = ThemeState.palette.mute)
                    }
                }
                repeat(2 - row.size) { Spacer(Modifier.weight(1f)) }
            }
        }
    }
}

private fun NavHostController.tab(id: String, tab: Int) = navigate("server/${Uri.encode(id)}?tab=$tab")

/** Command: approvals, power, every section of the server, and the connection. */
@Composable
fun CommandScreen(nav: NavHostController) {
    val servers by Repo.servers.collectAsState()
    val links by Repo.links.collectAsState()
    val ovs by Repo.overviews.collectAsState()
    val routes by Repo.api.routes.collectAsState()
    val ctx = LocalContext.current
    val confirm = rememberConfirm()
    val r = rememberRunner()
    val s = Focus.resolve(servers, links)
    Column(Modifier.fillMaxSize()) {
        HlHeader("Homelab // Command", "Command")
        if (s == null) { NoServerYet { nav.navigate("add") }; return@Column }
        Column(Modifier.padding(horizontal = 16.dp)) { UpdateBanner() }
        ServerPicker(servers, s)
        val id = s.id
        val ov = ovs[id]
        val online = links[id]?.online == true
        var isManager by remember(id) { mutableStateOf(ManagerCache.get(id)) }
        LaunchedEffect(id, online) { if (online) runCatching { isManager = Repo.managerState(id)?.optBoolean("is_manager") == true } }
        var editingTunnel by remember { mutableStateOf(false) }
        var editingTs by remember { mutableStateOf(false) }
        var renaming by remember { mutableStateOf(false) }
        if (editingTunnel) TunnelDialog(s) { editingTunnel = false }
        if (editingTs) TailscaleDialog(s) { editingTs = false }
        if (renaming) {
            var name by remember { mutableStateOf(s.name) }
            AlertDialog(
                onDismissRequest = { renaming = false },
                title = { Text("Name on this phone") },
                text = { OutlinedTextField(name, { name = it }, singleLine = true) },
                confirmButton = { TextButton(onClick = { Repo.saveServer(s.copy(name = name)); renaming = false }) { Text("Save") } },
            )
        }
        Column(Modifier.weight(1f).verticalScroll(rememberScrollState()).padding(horizontal = 16.dp).padding(bottom = 16.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Panel(onClick = { nav.tab(id, 0) }) {
                PanelHead(s.name, if (online) "● Online" else "○ Offline", if (online) Good else Bad)
                Lbl(if (online) "Connected via ${routes[id] ?: "…"}" + (if (isManager) " · manager device" else "")
                    else links[id]?.error ?: "Not reachable", mono = true)
                if (!online) {
                    Spacer(Modifier.height(6.dp))
                    HlButton(if (r.busy) "Reconnecting…" else "Reconnect", fill = true, enabled = !r.busy) {
                        r.run { android.widget.Toast.makeText(ctx, Repo.reconnect(id), android.widget.Toast.LENGTH_LONG).show() }
                    }
                }
            }
            r.error?.let { ErrorFix(it) }
            ov?.pendingAccess?.forEach { a ->
                AlertStrip(if (a.aid.startsWith("web:")) "◆ Web sign-in" else if (a.aid.startsWith("desk:")) "◆ Desktop app" else if (a.aid.startsWith("drop:")) "◆ File received" else if (a.aid.startsWith("linkblk:")) "◆ Receive link paused" else "◆ Pen",
                    a.text, ThemeState.palette.acc2, content = {
                        Spacer(Modifier.height(6.dp))
                        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            HlButton("Deny", color = Bad) { r.run { Repo.approveAccess(id, a.aid, false); Repo.kick(id) } }
                            HlButton("Allow", fill = true) { r.run { Repo.approveAccess(id, a.aid, true); Repo.kick(id) } }
                        }
                    })
            }

            var chatWait by remember(id) { mutableStateOf<List<JSONObject>>(emptyList()) }
            LaunchedEffect(id, online, isManager, ov?.pendingAccess?.size) {
                if (online && isManager) {
                    while (true) { runCatching { chatWait = Repo.chatWaiting(id) }; kotlinx.coroutines.delay(5_000) }
                }
            }
            chatWait.forEach { w ->
                AlertStrip("◆ Claude for ${w.optString("who")}", w.optString("x"), ThemeState.palette.acc2, content = {
                    Spacer(Modifier.height(6.dp))
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        HlButton("Deny", color = Bad) { r.run { Repo.chatDecide(id, w.optString("who"), false); chatWait = chatWait - w } }
                        HlButton("Allow", fill = true) { r.run { Repo.chatDecide(id, w.optString("who"), true); chatWait = chatWait - w } }
                    }
                })
            }

            GroupLbl("Power")
            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                HlButton("Wake", Modifier.weight(1f), fill = true) { r.run { r.error = Lan.wake(ctx, s) } }
                HlButton("Sleep", Modifier.weight(1f), enabled = online) { confirm.ask("Put ${s.name} to sleep?") { r.run { Repo.power(id, "sleep") } } }
                HlButton("Restart", Modifier.weight(1f), enabled = online) { confirm.ask("Restart ${s.name}?") { r.run { Repo.power(id, "restart") } } }
                HlButton("Off", Modifier.weight(1f), color = Bad, enabled = online) { confirm.ask("Shut down ${s.name}?") { r.run { Repo.power(id, "shutdown") } } }
            }
            ListRow("Restart agent", "Restart only the Homelab service on the PC (if something seems stuck)", onClick = {
                if (online) confirm.ask(restartAgentQuestion(ctx, s)) {
                    r.run { android.widget.Toast.makeText(ctx, Repo.restartAgent(id), android.widget.Toast.LENGTH_LONG).show() }
                }
            }, enabled = !r.busy)
            ListRow("Stop agent", "Shut off the Homelab agent only — the PC keeps running", onClick = {
                if (online) confirm.ask("Stop the Homelab agent only? The PC stays on. You can start it again from the server.") {
                    r.run { android.widget.Toast.makeText(ctx, Repo.stopAgent(id), android.widget.Toast.LENGTH_LONG).show() }
                }
            }, enabled = !r.busy)

            GroupLbl("Monitor")
            TileGrid(listOf(
                Triple(Ico.BASE, "Overview") { nav.tab(id, 0) },
                Triple(Ico.CHIP, "System") { nav.tab(id, 5) },
                Triple(Ico.NET, "Network") { nav.tab(id, 6) },
                Triple(Ico.LIST, "Processes") { nav.tab(id, 9) },
            ))
            GroupLbl("Run")
            TileGrid(listOfNotNull(
                Triple(Ico.BOLT, "Actions") { nav.tab(id, 7) },
                Triple(Ico.CLOCK, "Schedule") { nav.tab(id, 8) },
                Triple(Ico.BOX, "Containers") { nav.tab(id, 3) },
                Triple(Ico.APPS, "Apps") { nav.tab(id, 4) },
                Triple(Ico.MODULES, "Modules") { nav.navigate("modules/" + Uri.encode(id)) },
                if (ov?.gaming != null) Triple(Ico.GAME, "Game") { nav.tab(id, 2) } else null,   // only with Sunshine (2.61)
                Triple(Ico.CLAUDE, "Claude") { nav.tab(id, 10) },
                Triple(Ico.SCREEN, "Screens") { nav.navigate("screens/${Uri.encode(id)}") },
                Triple(Ico.SCREEN, "TV & console") { nav.navigate("tv/${Uri.encode(id)}") },
            ))
            GroupLbl("Admin")
            TileGrid(buildList<Triple<String, String, () -> Unit>> {
                add(Triple(Ico.PROTECT, "Protection") { nav.navigate("protect/" + Uri.encode(id)) })
                if (isManager) add(Triple(Ico.COMMAND, "Manager") { nav.navigate("manager/" + Uri.encode(id)) })
                add(Triple(Ico.DOWNLOAD, "Get apps") { nav.navigate("getapps/" + Uri.encode(id)) })
                add(Triple(Ico.LIST, "Guides") { nav.navigate("guides") })
            })

            GroupLbl("Connection")
            Column {
                ListRow("Reconnect", "Start the connection over: find the PC on Wi-Fi, learn a new tunnel", onClick = {
                    r.run { android.widget.Toast.makeText(ctx, Repo.reconnect(id), android.widget.Toast.LENGTH_LONG).show() }
                })
                ListRow("Tunnel address", s.url.ifBlank { "none" }, onClick = { editingTunnel = true })
                ListRow("Tailscale tunnel", s.tsUrl.ifBlank { "not set up" }, onClick = { editingTs = true })
                ListRow("Wi-Fi address", s.lanUrl.ifBlank { "unknown" })
                ListRow("Rename", s.name, onClick = { renaming = true })
                ListRow("Forget this server", "Remove it from this phone", onClick = {
                    confirm.ask("Forget ${s.name} on this phone?") { Repo.removeServer(id); Focus.id = null }
                })
                ListRow("App settings", "Look, alerts, updates", onClick = { nav.navigate("settings") })
            }
        }
    }
}
