package dev.homelab.phone

import android.net.Uri
import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.background
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import org.json.JSONObject

/*
 * 2026-12-20 (owner: "I should be able to find what I want through common sense", "access everything without needing search"):
 * the whole menu in one place. Every page of the app and every page the server offers is in exactly one group; MenuTest fails
 * when a page is in none or in two. A new page = one line here.
 *
 * An entry is a feature's name (FEATURES), or "panel:<id>" for a page the server draws.
 * [inside]: pages that are tabs or buttons of [route] itself, so they need no tile of their own.
 */
class MenuGroup(val id: String, val title: String, val sub: String, val icon: String, val parts: List<Pair<String, List<String>>> = emptyList(),
                val route: ((String) -> String)? = null, val inside: List<String> = emptyList(), val manager: Boolean = true)

object Menu {
    val SERVER: List<Pair<String, List<MenuGroup>>> = listOf(
        "How is it going" to listOf(
            MenuGroup("health", "Health", "Status, backups, containers, network, logs", PIco.PULSE, listOf(
                "Look closer" to listOf("Status", "Network", "History and trends", "File health", "Weekly digest", "panel:uptime", "panel:deps", "panel:activity"),
                "What runs" to listOf("Containers", "Processes", "Logs"),
                "Backups and care" to listOf("Backups", "panel:backupreport", "panel:servercare", "panel:upkeep", "Reports and tools")),
                route = { "health/$it" }, inside = listOf("panel:services"), manager = false),
            MenuGroup("alerts", "Alerts", "Inbox and alert rules", PIco.ALERT, listOf("" to listOf("Alerts inbox", "Alert rules")), manager = false),
            MenuGroup("briefing", "Briefing", "The morning summary and its settings", PIco.CLOCK, route = { "briefing/$it" }, inside = listOf("Briefing", "panel:briefing"))),
        "Computers and files" to listOf(
            MenuGroup("machines", "Machines", "Gaming PC, screens, terminal, programs", PIco.SCREEN, listOf(
                "Computers" to listOf("Gaming PC", "Wake the gaming PC", "Put the gaming PC to sleep", "Other machines", "T-Dongle"),
                "Use them" to listOf("Screens", "Terminal", "Apps & services", "panel:catalogue", "Custom programs", "panel:sandbox")),
                route = { "machines/$it" }, inside = listOf("panel:dongle")),
            MenuGroup("storage", "Storage", "Drives, every device, duplicates", PIco.STORAGE, listOf(
                "Space" to listOf("Drives and mirror (SafeBox)", "Storage on every device", "Storage per account"),
                "Make room" to listOf("Duplicates", "panel:mediadupes")), inside = listOf("panel:duplicates")),
            MenuGroup("downloads", "Downloads", "Search, running now, torrents", PIco.DOWNLOAD, listOf(
                "Going on" to listOf("Transfers", "Torrents (qBittorrent)", "Torrents on this phone", "Add a torrent", "Import list"),
                "Wanted lists" to listOf("Movie downloads (Radarr)", "Series downloads (Sonarr)", "Anime downloads", "Music downloads (Lidarr)",
                    "Book downloads (LazyLibrarian)", "All indexers (Prowlarr)"),
                "When to download" to listOf("Download only at night: on", "Download all day: on")),
                route = { "downloadshub/$it" }, inside = listOf("panel:torrents"))),
        "Ask and talk" to listOf(
            MenuGroup("ai", "AI", "Chats, models, AI switches", PIco.CLAUDE, listOf(
                "AI" to listOf("Local AI chat", "Claude", "AI page", "AI features", "Ask your documents", "Screen recall")), route = { "aihub/$it" }, manager = false),
            MenuGroup("assistant", "Assistant", "Habits, suggestions, what it did", PIco.CLOCK, route = { "assistant/$it" }, inside = listOf("Assistant")),
            MenuGroup("messages", "Messages and calendar", "Email, WhatsApp, texts, contacts, calendar", PIco.SEND, listOf(
                "Write" to listOf("Email", "WhatsApp"), "Your phone's" to listOf("panel:phonebackup", "panel:calllog", "panel:contacts"), "Plan" to listOf("Calendar")),
                inside = listOf("panel:agenda"))),
        "Safety" to listOf(
            MenuGroup("passwords", "Passwords", "Logins, 2FA codes, locked files", PIco.VAULT, route = { "vault/$it" },
                inside = listOf("Vault", "Passwords", "Authenticator", "Locked files")),
            MenuGroup("security", "Security", "Unknown devices, lockdown, ad blocking", PIco.PROTECT, listOf("" to listOf(
                "Security center", "Devices and lockdown", "Security events", "Ad blocking", "Tunnel rules", "panel:canary")), inside = listOf("panel:adblock")),
            MenuGroup("people", "People and devices", "Accounts, pair, names, SSH keys", PIco.DEVICES, listOf("" to listOf(
                "Accounts", "Pair a device", "Name devices", "SSH keys", "panel:recorders")))),
        "House and hobbies" to listOf(
            MenuGroup("home", "Smart home", "Lights, cameras, speakers", PIco.MODULES, listOf("" to listOf("Lights", "panel:sunrise", "Modules", "Surround sound", "Home & away")),
                inside = listOf("panel:lights"), manager = false),
            MenuGroup("games", "Games", "Retro games, button layouts, clips", PIco.GAME, listOf("" to listOf("Retro games", "panel:layouts", "panel:clips")),
                inside = listOf("panel:retro"), manager = false),
            MenuGroup("threed", "3D", "Printer, models, splats", PIco.BOX, listOf("" to listOf("panel:printer", "panel:models3d", "3D splats"))),
            MenuGroup("making", "Electronics", "KiCad boards, parts drawer", PIco.BOX, listOf("" to listOf("panel:kicad", "panel:parts"))),
            MenuGroup("maps", "Maps and stars", "Find devices, trip maps, star map", PIco.MAP, listOf("" to listOf(
                "Find my phone / watch / cards", "Trip maps", "Astro / stargazing")), manager = false),
            MenuGroup("tor", "Tor browser", "Private browsing", PIco.PROTECT, route = { "torbrowser/$it" }, inside = listOf("Tor browser"), manager = false)),
        "Set up" to listOf(
            MenuGroup("setup", "Server settings", "Power, connections, book sources", PIco.GEAR, listOf(
                "Server" to listOf("Power and connection", "Integrations", "Setup checklist"),
                "Automation" to listOf("Actions", "Schedule", "Edit actions")), route = { "serversettings/$it" }, inside = listOf("Power use", "Server settings")),
            MenuGroup("updates", "Updates", "Apps, containers, other servers", PIco.SYNC, listOf("" to listOf("panel:containercare", "Other servers", "panel:spare")), manager = false),
            MenuGroup("app", "This app", "Look, language, alerts, guides", PIco.APPS, listOf("" to listOf("App settings", "App updates", "Get apps", "Extras store", "Guides")), manager = false)),
    )

    /** The groups behind Watch, Read and Files. */
    val TABS: List<MenuGroup> = listOf(
        MenuGroup("watch", "More to watch", "TV, subtitles, videos on this phone", PIco.MOVIES, listOf(
            "Watch" to listOf("TV & console", "panel:tvframe", "Videos on this phone"), "Subtitles" to listOf("Subtitles", "Auto-subtitles", "panel:words")),
            inside = listOf("Watch", "Movies", "Series", "Anime", "YouTube", "panel:subtitles"), manager = false),
        MenuGroup("read", "More to read", "Audiobooks, notes, saved pages", PIco.BOOKS, listOf(
            "Read and listen" to listOf("Audiobooks", "Saved pages", "Kept on this phone"), "Write" to listOf("Notes", "Voice memos"),
            "Your reading" to listOf("panel:quotes", "panel:mangatext", "panel:authors", "panel:anilist"),
            "Care" to listOf("panel:mangacare", "panel:deadlinks")),
            inside = listOf("Read", "Books", "Manga", "Music", "panel:memos"), manager = false),
        MenuGroup("files", "Files", "Everything you keep", PIco.FOLDER, listOf(
            "Open" to listOf("File manager", "Cloud folders", "Documents (Paperless)", "Photos", "Offline Vault (Kiwix)", "Find anything"),
            "Bring in and send" to listOf("Scan a document", "Send to Homelab", "Auto-sync", "Share links", "Clipboard history"),
            "Tools" to listOf("Convert and compress (file tools)", "Photo clean-up", "panel:versions", "Camera (Nikon)")),
            inside = listOf("People (faces)", "Albums", "Photo search", "panel:photos", "panel:people", "panel:memories", "panel:documents"), manager = false),
    )

    val ALL: List<MenuGroup> = SERVER.flatMap { it.second } + TABS
    fun group(id: String): MenuGroup? = ALL.firstOrNull { it.id == id }
    /** Server pages that have a place in the menu; anything else a newer server offers shows under Health › Reports and tools. */
    val placed: Set<String> = ALL.flatMap { g -> g.parts.flatMap { it.second } + g.inside }.filter { it.startsWith("panel:") }.map { it.removePrefix("panel:") }.toSet()
    /** Server pages that a feature of the same kind already opens ("panel/<server>/<id>"). */
    val NAMED_PANELS: Set<String> by lazy { FEATURES.mapNotNull { f -> Regex("^panel/x/(\\w+)$").find(f.go("x"))?.groupValues?.get(1) }.toSet() }
    /** Pages that are the menu itself. */
    val SELF = setOf("Health", "Machines", "AI", "Downloads", "Manager area")

    fun open(nav: NavHostController, id: String, g: MenuGroup) = nav.navigate(g.route?.invoke(Uri.encode(id)) ?: "group/${Uri.encode(id)}/${g.id}")

    /** Where a feature lives, as the user walks there: "Server › Security". */
    fun whereIs(name: String): String? = ALL.firstOrNull { g -> name in g.inside || g.parts.any { name in it.second } }?.let { g ->
        when (g.id) { "watch" -> "Watch › More"; "read" -> "Read › More"; "files" -> "Files"; else -> "Server › ${g.title}" } }
}

/** A group's pages as tiles under small headings. Nothing is drawn for a page this account or this server does not have. */
@Composable
fun GroupBody(s: Server, gid: String, nav: NavHostController, isManager: Boolean, counts: Map<String, String> = emptyMap()) {
    val g = Menu.group(gid) ?: return
    val ctx = LocalContext.current
    val panels = rememberPanels(s.id).orEmpty().associateBy { it.optString("id") }
    g.parts.forEach { (head, names) ->
        val tiles = names.mapNotNull { n ->
            if (n.startsWith("panel:")) panels[n.removePrefix("panel:")]?.let { p ->
                Triple(menuPanelIcon(p.optString("id")), p.optString("title")) { nav.navigate("panel/${Uri.encode(s.id)}/${Uri.encode(p.optString("id"))}") } }
            else tilesFor(listOf(n), isManager) { nav.openFeature(ctx, s, it) }.firstOrNull()
        }
        if (tiles.isNotEmpty()) { if (head.isNotBlank()) GroupLbl(head); CompactTiles(tiles, counts) }
    }
}

private fun menuPanelIcon(id: String) = when (id) {
    "printer" -> PIco.BOX; "models3d" -> PIco.APPS; "clips" -> PIco.YOUTUBE; "layouts" -> PIco.GAME; "words" -> PIco.EDIT
    "mangacare", "servercare", "upkeep" -> PIco.CHECK; "containercare" -> PIco.BOX; "deadlinks" -> PIco.NET
    "deps" -> PIco.TUNNEL; "activity" -> PIco.LIST; "backupreport" -> PIco.CHECK; "sandbox" -> PIco.TERMINAL; "mediadupes" -> PIco.MOVIES
    else -> panelIcon(id)
}

/** One group as a page ("group/{id}/{gid}"). */
@Composable
fun GroupScreen(id: String, gid: String, nav: NavHostController) {
    val s = Repo.server(id); val g = Menu.group(gid)
    var isManager by remember(id) { mutableStateOf(ManagerCache.get(id)) }
    LaunchedEffect(id) { runCatching { isManager = Repo.managerState(id)?.optBoolean("is_manager") == true } }
    Column(Modifier.fillMaxSize()) {
        HlBackHeader(g?.title ?: "Server", { nav.popBackStack() }, kicker = when (gid) { "watch" -> "Watch"; "read" -> "Read"; else -> "Server" })
        if (s == null || g == null) return@Column
        Column(Modifier.weight(1f).verticalScroll(rememberScrollState()).padding(horizontal = 16.dp).padding(bottom = 16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
            GroupBody(s, gid, nav, Access.manager(id, isManager))
            PlaceSettings(gid)
        }
    }
}

/** The Server tab: groups under plain headings, two to a row, each saying what is inside. */
@Composable
fun ServerMenu(s: Server, nav: NavHostController, isManager: Boolean) {
    val ovs by Repo.overviews.collectAsState(); val ov = ovs[s.id]
    var dl by remember(s.id) { mutableStateOf<String?>(null) }
    LaunchedEffect(s.id, isManager) {
        if (!isManager) return@LaunchedEffect
        runCatching {
            val active = (Repo.torrents(s.id) as? JSONObject)?.optJSONArray("torrents").objects().orEmpty().filter { !it.optBoolean("done") }
            if (active.isNotEmpty()) dl = "${(active.sumOf { it.optDouble("progress") } * 100 / active.size).toInt()}%"
            Widgets.setDownloads(Repo.app, dl?.removeSuffix("%")?.toIntOrNull() ?: -1)
        }
    }
    val alerts = ov?.let { AlertHides.visible(s.id, it.alerts).size } ?: 0
    // 2026-12-21 (owner: "remove the descriptions… the look before was good"): the old 3-a-row tiles, under the new headings
    val counts = buildMap { if (alerts > 0) put("Alerts", alerts.toString()); dl?.let { put("Downloads", it) } }
    Menu.SERVER.forEach { (head, groups) ->
        val shown = groups.filter { isManager || !it.manager }
        if (shown.isEmpty()) return@forEach
        GroupLbl(head)
        CompactTiles(shown.map { g -> Triple(g.icon, g.title) { Menu.open(nav, s.id, g) } }, counts)
    }
}

/** A long word ("Transferências") gets smaller letters instead of being cut in two. [fits] = letters that fit at [base]. */
internal fun tileFont(label: String, base: Float, fits: Float): Float {
    val longest = Lang.tr(label).split(' ', '-', '\n').maxOfOrNull { it.length } ?: 0
    return if (longest <= fits) base else maxOf(base * .62f, base * fits / longest)
}
