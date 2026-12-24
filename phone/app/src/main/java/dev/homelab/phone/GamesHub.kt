package dev.homelab.phone

import android.net.Uri
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.GridItemSpan
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.items
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.OutlinedTextField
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
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.TextUnit
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.delay
import org.json.JSONObject

/**
 * 2026-12-06 (owner): "Improve the new Questarr and RetroArr pages, looking like the movie, manga and book download pages
 * but for games and a bit different theme." Replaces OpenCode's text-only Discover / PC Games tabs (no second copy):
 *  - PC games (Questarr): search with Steam covers, Popular now / New / Deals rows, your games as a poster grid with a
 *    status badge; tapping a game opens a sheet with "Find downloads" (Prowlarr, best seeded first) like a film's.
 *  - Retro (RetroArr): release search for console games, added to qBittorrent's `retro-games` category.
 *  - Play (RomM): the ROM library with covers; tapping opens RomM's in-browser player; saves sync both ways.
 * The "games" look: the page uses the theme's second colour and an arcade-style header band.
 */
private val GameAcc get() = ThemeState.palette.acc2

private fun statusColor(s: String): Color = when (s) {
    "installed" -> Good
    "ready" -> ThemeState.palette.acc
    "downloading" -> Warn
    else -> ThemeState.palette.mute
}

/** 2026-12-07 (owner: "show download progress"): "Downloading 42 % · 12 min" when the server matched its torrent. */
private fun gameLabel(o: JSONObject): String {
    val st = o.optString("status")
    if (st != "downloading" || !o.has("progress")) return statusLabel(st)
    val pct = (o.optDouble("progress") * 100).toInt().coerceIn(0, 100)
    val eta = o.optLong("eta", -1L)
    val left = when { eta in 1 until 3600 -> " · ${eta / 60 + 1} min"; eta in 3600 until 8_640_000 -> " · ${eta / 3600} h"; else -> "" }
    return if (o.optString("dl_state").contains("stalled", true)) "Stalled $pct %" else "Downloading $pct %$left"
}

private fun statusLabel(s: String) = when (s) {
    "installed" -> "Installed"; "ready" -> "Ready for the PC"; "downloading" -> "Downloading"; "ignored" -> "Hidden"; else -> "Wanted"
}

private val P get() = ThemeState.palette

@Composable
internal fun GamesBand(title: String, line: String) {
    val P = ThemeState.palette
    Box(Modifier.fillMaxWidth().padding(horizontal = 14.dp, vertical = 6.dp).clip(RoundedCornerShape(18.dp))
        .background(Brush.linearGradient(listOf(GameAcc.copy(alpha = .28f), P.acc.copy(alpha = .12f), P.surf)))
        .padding(14.dp)) {
        Column(verticalArrangement = Arrangement.spacedBy(2.dp)) {
            Text(title, fontSize = 20.sp, fontWeight = FontWeight.Bold, color = P.text)
            Text(line, fontSize = 12.sp, color = P.mute)
        }
    }
}

/** The game's files are in the PortMaster folder on the server, so a console can copy it. */
private const val PORTMASTER_READY = "Ready for PortMaster"

@Composable
private fun PosterBadge(text: String, size: TextUnit, color: Color) =
    Text(text, fontSize = size, lineHeight = size * 1.25f, color = Color.White, fontWeight = FontWeight.SemiBold,
        modifier = Modifier.clip(RoundedCornerShape(8.dp)).background(color.copy(alpha = .9f)).padding(horizontal = 6.dp, vertical = 2.dp))

@Composable
private fun GamePoster(url: String, title: String, badge: String?, badgeColor: Color, onClick: () -> Unit, modifier: Modifier = Modifier, portMaster: Boolean = false) {
    Column(modifier.clickable(onClick = onClick), verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Box {
            ArrWebPoster(url, title, Modifier.fillMaxWidth().aspectRatio(2f / 3f))
            Column(Modifier.align(Alignment.TopStart).padding(6.dp), verticalArrangement = Arrangement.spacedBy(3.dp)) {
                if (badge != null) PosterBadge(badge, 10.sp, badgeColor)
                if (portMaster) PosterBadge(PORTMASTER_READY, 9.sp, Good)
            }
        }
        Text(title, fontSize = 13.sp, fontWeight = FontWeight.SemiBold, maxLines = 2, overflow = TextOverflow.Ellipsis, color = ThemeState.palette.text)
    }
}

// ------------------------------------------------------------------------------------------------ PC (Questarr)

@Composable
internal fun PcGamesHub(id: String) {
    val r = rememberRunner()
    var q by remember { mutableStateOf("") }
    var hits by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var popular by keptState<JSONObject?>("GamesHub.PcGamesHub.popular:$id", null)
    var mine by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var shelf by remember { mutableStateOf("top") }
    var open by remember { mutableStateOf<JSONObject?>(null) }
    var tick by remember { mutableIntStateOf(0) }
    var msg by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(id, tick) {
        mine = runCatching { Repo.pcGames(id)?.optJSONArray("items").objects() }.getOrDefault(emptyList())
        if (popular == null) popular = runCatching { Repo.pcGamePopular(id) }.getOrNull()
    }
    LaunchedEffect(q) {
        if (q.trim().length < 2) { hits = emptyList(); return@LaunchedEffect }
        delay(400)
        hits = runCatching { Repo.pcGameDiscover(id, q.trim())?.optJSONArray("items").objects() }.getOrDefault(emptyList())
    }
    fun add(g: JSONObject) = r.run {
        Repo.pcGameSave(id, JSONObject().put("title", g.optString("title")).put("status", "wanted").put("appid", g.optInt("appid"))
            .put("poster", g.optString("poster")).put("header", g.optString("header")).put("store", g.optString("store")))
        msg = "Added ${g.optString("title")} to your games. Open it to find downloads."; tick++
    }
    val owned = mine.associateBy { it.optInt("appid") }
    LazyVerticalGrid(GridCells.Adaptive(108.dp), Modifier.fillMaxSize(), contentPadding = PaddingValues(14.dp),
        horizontalArrangement = Arrangement.spacedBy(10.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
        item(span = { GridItemSpan(maxLineSpan) }) {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                SearchField(q, { q = it }, singleLine = true, label = { Text("Search PC games") }, modifier = Modifier.fillMaxWidth())
                msg?.let { Text(it, fontSize = 12.sp, color = ThemeState.palette.mute) }
                r.error?.let { ErrorFix(it) }
            }
        }
        if (q.trim().length >= 2) {
            if (hits.isEmpty()) item(span = { GridItemSpan(maxLineSpan) }) { EmptyArt(EmptyKind.SEARCH, "Searching the store…") }
            items(hits, key = { "h" + it.optInt("appid") }) { g ->
                val have = owned[g.optInt("appid")]
                GamePoster(g.optString("poster"), g.optString("title"), have?.let { gameLabel(it) } ?: g.optString("price").ifBlank { null },
                    have?.let { statusColor(it.optString("status")) } ?: GameAcc, { if (have != null) open = have else add(g) })
            }
        } else {
            val rows = popular?.optJSONArray(shelf).objects().orEmpty()
            item(span = { GridItemSpan(maxLineSpan) }) {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    ChipRow {
                        HlChip("Popular now", shelf == "top") { shelf = "top" }
                        HlChip("New", shelf == "new") { shelf = "new" }
                        HlChip("Deals", shelf == "deals") { shelf = "deals" }
                    }
                    LazyRow(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                        items(rows, key = { "p" + it.optInt("appid") }) { g ->
                            val have = owned[g.optInt("appid")]
                            GamePoster(g.optString("poster"), g.optString("title"), have?.let { gameLabel(it) } ?: g.optString("price").ifBlank { null },
                                have?.let { statusColor(it.optString("status")) } ?: GameAcc, { if (have != null) open = have else add(g) }, Modifier.width(112.dp))
                        }
                    }
                    SendToPcPanel(id)
                    GroupLbl("Your games")
                    if (mine.isEmpty()) EmptyArt(EmptyKind.GAME, "No PC games yet", "Search above or tap one in Popular now.")
                }
            }
            items(mine, key = { "m" + it.optString("id") }) { g ->
                GamePoster(g.optString("poster"), g.optString("title"), gameLabel(g), statusColor(g.optString("status")), { open = g }, portMaster = g.optBoolean("portmaster"))
            }
        }
    }
    open?.let { g -> PcGameSheet(id, g, onClose = { open = null; tick++ }) }
}

@Composable
private fun PcGameSheet(id: String, g: JSONObject, onClose: () -> Unit) {
    val ctx = LocalContext.current
    val r = rememberRunner()
    var releases by remember { mutableStateOf<List<JSONObject>?>(null) }
    var msg by remember { mutableStateOf<String?>(null) }
    var steamOpen by remember { mutableStateOf(false) }
    val gid = g.optString("id")
    AlertDialog(onDismissRequest = onClose,
        title = { Text(g.optString("title")) },
        text = {
            Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                if (g.optString("header").isNotBlank()) ArrWebPoster(g.optString("header"), g.optString("title"), Modifier.fillMaxWidth().aspectRatio(460f / 215f))
                Row(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalAlignment = Alignment.CenterVertically) {
                    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                        Tag(gameLabel(g), statusColor(g.optString("status")))
                        if (g.optBoolean("portmaster")) Tag(PORTMASTER_READY, Good)
                    }
                    if (g.optString("store").isNotBlank()) TextButton(onClick = { openUrl(ctx, g.optString("store")) }) { Text("Store page") }
                }
                ChipRow {
                    HlChip("Find downloads", false) { r.run { releases = Repo.pcGameReleases(id, gid)?.optJSONArray("items").objects() } }
                    // 2026-12-06 (owner): really copy the finished download to the gaming PC (E:/Games/Homelab), waking it if needed
                    HlChip("Send to gaming PC", false) { r.run { val j = Repo.gameSendToPc(id, JSONObject().put("gid", gid))
                        msg = "Copying to the gaming PC: ${j?.optString("dest")}. Progress shows under PC games › Sending." } }
                    if (g.optInt("appid") > 0) HlChip("Install with Steam", steamOpen) { steamOpen = !steamOpen }
                    HlChip("Installed", false) { r.run { Repo.pcGameSetStatus(id, gid, JSONObject().put("status", "installed")); msg = "Marked installed." } }
                    HlChip("Remove", false) { r.run { Repo.pcGameDelete(id, gid); onClose() } }
                }
                if (steamOpen) SteamInstallPanel(id, g.optInt("appid").toString())
                msg?.let { Text(it, fontSize = 12.sp, color = ThemeState.palette.mute) }
                r.error?.let { ErrorFix(it) }
                releases?.let { list ->
                    if (list.isEmpty()) Lbl("No releases found right now.")
                    androidx.compose.foundation.lazy.LazyColumn(Modifier.fillMaxWidth().padding(top = 4.dp).then(Modifier.width(400.dp)),
                        verticalArrangement = Arrangement.spacedBy(6.dp)) {
                        items(list.take(25)) { rel ->
                            val link = rel.optString("magnetUrl").ifBlank { rel.optString("downloadUrl") }
                            Row(Modifier.fillMaxWidth().clip(RoundedCornerShape(10.dp)).border(1.dp, ThemeState.palette.line, RoundedCornerShape(10.dp)).padding(8.dp),
                                verticalAlignment = Alignment.CenterVertically) {
                                Column(Modifier.weight(1f)) {
                                    Text(rel.optString("title"), fontSize = 12.sp, maxLines = 2, overflow = TextOverflow.Ellipsis)
                                    Lbl("${"%.1f".format(rel.optLong("size") / 1_073_741_824.0)} GB · ${rel.optInt("seeders")} seeds · ${rel.optString("indexer")}")
                                }
                                HlButton("Get", small = true, enabled = link.isNotBlank() && !r.busy) {
                                    r.run {
                                        val body = JSONObject().put("category", "pc-games")
                                        if (link.startsWith("magnet:")) body.put("magnet", link) else body.put("url", link)
                                        Repo.torrentAdd(id, body)
                                        Repo.pcGameSetStatus(id, gid, JSONObject().put("status", "downloading").put("release", rel.optString("title")))
                                        msg = "Downloading. It shows under Downloads and here as Downloading."
                                    }
                                }
                            }
                        }
                    }
                }
            }
        },
        confirmButton = { TextButton(onClick = onClose) { Text("Close") } })
}

/** What one PC's Steam says about a game, in a few words. */
internal fun steamInstallLabel(o: JSONObject?): String = when {
    o == null -> "Checking…"
    o.optBoolean("installed") -> "Installed ✓"
    o.optBoolean("downloading") -> if (o.optInt("pct") > 0) "Installing ${o.optInt("pct")} %" else "Waiting in Steam"
    o.optString("note").isNotBlank() -> o.optString("note")
    else -> "Not installed"
}

/** 2026-12-18 (owner: "add an option to install them to the gaming pc and or server … trough phone app"): Steam on either
 *  PC installs the game. Steam asks for the drive in its own window there, and only installs games the account owns. */
@Composable
private fun SteamInstallPanel(id: String, appId: String) {
    val r = rememberRunner()
    var st by remember { mutableStateOf<JSONObject?>(null) }
    var asked by remember { mutableStateOf("") }
    LaunchedEffect(id, appId) {
        while (true) {
            runCatching { Repo.steamInstallStatus(id, appId) }.getOrNull()?.let { st = it }
            delay(5_000)
        }
    }
    Panel {
        listOf("server" to "This PC (server)", "gaming" to "Gaming PC").forEach { (where, name) ->
            val o = st?.optJSONObject(where)
            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f)) {
                    Text(name, fontSize = 13.sp, fontWeight = FontWeight.SemiBold)
                    Lbl(steamInstallLabel(o))
                }
                if (o != null && o.optBoolean("available") && !o.optBoolean("installed") && !o.optBoolean("downloading"))
                    HlButton("Install", small = true, enabled = !r.busy) { r.run { asked = ""; Repo.steamInstall(id, appId, where); asked = name } }
            }
            if (o?.optBoolean("downloading") == true) HlProgress(o.optInt("pct") / 100f)
        }
        Lbl(if (asked.isNotBlank()) "Steam on $asked is asking where to install it. Confirm it there, or through Screen in this app."
            else "Works for games your Steam account owns.")
        r.error?.let { ErrorFix(it) }
    }
}

// ------------------------------------------------------------------------------------------------ Retro (RetroArr)

@Composable
internal fun RetroReleasesHub(id: String) {
    val r = rememberRunner()
    var q by remember { mutableStateOf("") }
    var items by keptState<List<JSONObject>?>("GamesHub.RetroReleasesHub.items:$id", null)
    var msg by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(q) {
        if (q.trim().length < 3) { items = null; return@LaunchedEffect }
        delay(600)
        val asked = q
        r.run {
            val found = Repo.retroGameSearch(id, asked.trim())?.optJSONArray("items").objects().sortedByDescending { it.optInt("seeders") }
            if (q == asked) items = found   // a slow answer to earlier letters must not replace a newer one
        }
    }
    androidx.compose.foundation.lazy.LazyColumn(Modifier.fillMaxSize(), contentPadding = PaddingValues(14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        item {
            SearchField(q, { q = it }, singleLine = true, label = { Text("Search retro / console games") }, modifier = Modifier.fillMaxWidth())
            Lbl("Downloads go to qBittorrent as “retro-games”. Put finished ROMs in a system folder and they show in Systems, on the handhelds and in Play.")
            msg?.let { Text(it, fontSize = 12.sp, color = ThemeState.palette.mute) }
            r.error?.let { ErrorFix(it) }
        }
        val list = items
        if (list == null) item { EmptyArt(EmptyKind.GAME, "Find a classic", "Type a game or a whole set, e.g. “Chrono Trigger” or “GBA collection”.") }
        else if (list.isEmpty()) item { EmptyArt(EmptyKind.SEARCH, "Nothing found", "Try the game's other name.") }
        else items(list.take(40)) { rel ->
            val link = rel.optString("magnetUrl").ifBlank { rel.optString("downloadUrl") }
            Row(Modifier.fillMaxWidth().clip(RoundedCornerShape(14.dp)).background(ThemeState.palette.fill).padding(10.dp),
                verticalAlignment = Alignment.CenterVertically) {
                Box(Modifier.width(44.dp).aspectRatio(1f).clip(RoundedCornerShape(10.dp)).background(Brush.linearGradient(listOf(GameAcc, ThemeState.palette.acc))),
                    contentAlignment = Alignment.Center) { IconText("🎮", fontSize = 20.sp) }
                Column(Modifier.weight(1f).padding(horizontal = 10.dp)) {
                    Text(rel.optString("title"), fontSize = 13.sp, maxLines = 2, overflow = TextOverflow.Ellipsis)
                    Lbl("${"%.1f".format(rel.optLong("size") / 1_073_741_824.0)} GB · ${rel.optInt("seeders")} seeds · ${rel.optString("indexer")}")
                }
                HlButton("Get", small = true, enabled = link.isNotBlank() && !r.busy) {
                    r.run {
                        val body = JSONObject().put("category", "retro-games")
                        if (link.startsWith("magnet:")) body.put("magnet", link) else body.put("url", link)
                        Repo.torrentAdd(id, body); msg = "Added to downloads (retro-games)."
                    }
                }
            }
        }
    }
}

// ------------------------------------------------------------------------------------------------ Play (RomM)

@Composable
internal fun RommPlayHub(id: String, nav: androidx.navigation.NavHostController) {
    val ctx = LocalContext.current
    val r = rememberRunner()
    var status by remember { mutableStateOf<JSONObject?>(null) }
    var roms by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var sync by remember { mutableStateOf<JSONObject?>(null) }
    var q by remember { mutableStateOf("") }
    var tick by remember { mutableIntStateOf(0) }
    LaunchedEffect(id, tick) {
        status = runCatching { Repo.rommStatus(id) }.getOrNull() ?: JSONObject().put("connected", false)
        if (status?.optBoolean("connected") == true) {
            roms = runCatching { Repo.rommRoms(id, q = q, limit = 200)?.optJSONArray("items").objects() }.getOrDefault(emptyList())
            sync = runCatching { Repo.rommSyncStatus(id) }.getOrNull()
        }
    }
    LazyVerticalGrid(GridCells.Adaptive(108.dp), Modifier.fillMaxSize(), contentPadding = PaddingValues(14.dp),
        horizontalArrangement = Arrangement.spacedBy(10.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
        item(span = { GridItemSpan(maxLineSpan) }) {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                if (status?.optBoolean("connected") != true) {
                    EmptyArt(EmptyKind.CLOUD, "RomM isn't connected", "Your server runs RomM on port 8998. Add it under Server › Integrations › RomM.")
                } else {
                    // 2026-12-08 (owner: "how to login? make it work inside the app"): RomM itself, signed in, in the app
                    HlButton("Open RomM here (signed in)", small = true) { nav.navigate("rommweb/${Uri.encode(id)}/home") }
                    SearchField(q, { q = it }, singleLine = true, label = { Text("Search your ROMs") }, modifier = Modifier.fillMaxWidth())
                    ChipRow {
                        HlChip("Search", false) { tick++ }
                        HlChip("Sync saves now", false) { r.run { sync = Repo.rommSyncNow(id); tick++ } }
                    }
                    sync?.let { s -> Lbl("Saves: ${s.optInt("pulled")} from the web player, ${s.optInt("pushed")} from handhelds last round · ${s.optInt("slots")} games linked", mono = true) }
                    Lbl("Tap a game to play it right here - the app signs in to RomM for you. Saves come back to your handhelds.")
                    r.error?.let { ErrorFix(it) }
                    if (roms.isEmpty()) EmptyArt(EmptyKind.GAME, "No ROMs yet", "Put ROMs in Games/Retro/roms/<system> on the server, or use Retro › Get.")
                }
            }
        }
        items(roms, key = { "r" + it.optString("id") }) { g ->
            GamePoster(g.optString("cover"), g.optString("name"), g.optString("platform_slug").uppercase().ifBlank { null }, GameAcc, {
                nav.navigate("rommweb/${Uri.encode(id)}/${Uri.encode(g.optString("id"))}")   // in the app, signed in (RommWeb.kt)
            })
        }
    }
}


/** 2026-12-06 (owner: "transfer the downloaded games from the server to the gaming PC"): finished game downloads with a
 *  Send button, and the copies running now with their progress. Copies go to E:/Games/Homelab on the PC. */
@Composable
private fun SendToPcPanel(id: String) {
    val r = rememberRunner()
    var finished by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var jobs by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var tick by remember { mutableIntStateOf(0) }
    LaunchedEffect(id, tick) {
        finished = runCatching { Repo.gameFinished(id, "pc")?.optJSONArray("items").objects() + Repo.gameFinished(id, "retro")?.optJSONArray("items").objects() }.getOrDefault(emptyList())
        while (true) {
            // one missed answer keeps the last progress instead of ending the updates
            runCatching { Repo.gameSendJobs(id)?.optJSONArray("items").objects() }.getOrNull()?.let { jobs = it }
            if (jobs.none { it.optString("state") in setOf("queued", "copying") }) break
            delay(5_000)
        }
    }
    if (finished.isEmpty() && jobs.isEmpty()) return
    Panel {
        PanelHead("Send to gaming PC", "E:/Games/Homelab", GameAcc, small = true)
        jobs.take(4).forEach { j ->
            val total = j.optLong("total").coerceAtLeast(1)
            Text(j.optString("name"), fontSize = 13.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
            HlProgress(j.optLong("bytes") / total.toFloat())
            Lbl(when (j.optString("state")) { "done" -> "On the PC ✓"; "failed" -> "Failed: " + j.optString("error"); "queued" -> "Waiting"
                else -> "${j.optLong("bytes") / 1_048_576} of ${total / 1_048_576} MB" })
        }
        finished.take(8).forEach { t ->
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(t.optString("name"), fontSize = 13.sp, maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f))
                HlButton("Send", small = true, enabled = !r.busy) { r.run { Repo.gameSendToPc(id, JSONObject().put("hash", t.optString("hash"))); tick++ } }
            }
        }
        r.error?.let { ErrorFix(it) }
    }
}


/**
 * 2026-12-17: saves of games on the PC (Stardew Valley, Terraria, Hollow Knight...) kept on the Homelab every 30 min,
 * found by each game's own save folder (Steam, GOG or any other copy). The PC's files are only ever read; "Copy to PC"
 * is the one way the Homelab's copy (e.g. a handheld's newer progress) goes back, and the PC's files are archived first.
 */
@Composable
internal fun PcSavesPanel(id: String) {
    // 2026-12-18 (owner: "the saved games section in its own place, not using up the main PC games screen"): moved to
    // the Saves tab as a compact header - the games themselves are cards in the Saves grid below it (no second list).
    val r = rememberRunner()
    var data by keptState<JSONObject?>("GamesHub.PcSavesPanel.data:$id", null)
    var ask by remember { mutableStateOf<JSONObject?>(null) }
    var note by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(id) { data = runCatching { Repo.pcGameSaves(id) }.getOrNull() ?: data }
    val d = data ?: return
    val list = d.optJSONArray("games").objects()
    val attn = list.filter { it.optInt("newer_elsewhere") > 0 || !it.optBoolean("on_pc") }
    Panel {
        PanelHead("PC game saves", "every 30 min", small = true)
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            SaveStat("${list.size}", "PC games", P.acc, Modifier.weight(1f))
            SaveStat("${list.sumOf { it.optInt("files") }}", "files kept", P.good, Modifier.weight(1f))
            SaveStat(if (attn.isNotEmpty()) "${attn.size}" else "✓", if (attn.isNotEmpty()) "need a look" else "all in sync",
                if (attn.isNotEmpty()) P.warn else P.good, Modifier.weight(1f))
        }
        Lbl("Last backup ${ago(d.optLong("last_scan"))}" + (if (d.optInt("auto") > 0) " · ${d.optInt("auto")} found automatically" else ""))
        attn.take(5).forEach { g ->
            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f)) {
                    Text(g.optString("name"), fontSize = 13.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
                    Text(saveState(g).first, fontSize = 11.sp, color = saveState(g).second)
                }
                HlButton("Copy to PC", small = true) { ask = g }
            }
        }
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
            HlButton(if (r.busy) "Backing up…" else "Back up now", small = true, enabled = !r.busy) {
                r.run { val res = Repo.pcGameSavesScan(id); data = res
                    val sent = res?.optJSONObject("sent")?.let { o -> o.keys().asSequence().sumOf { o.optInt(it) } } ?: 0
                    note = if (sent > 0) "Sent $sent changed files." else "Everything was already backed up." }
            }
            note?.let { Lbl(it) }
        }
        r.error?.let { ErrorFix(it) }
    }
    ask?.let { g -> PcCopyBack(id, g.optString("id"), g.optString("name"), r, { ask = null }) { note = it; r.run { data = Repo.pcGameSaves(id) } } }
}

/** "Copy to PC" (the one way saves go back to the PC), asked first: the PC's current files are archived before. */
@Composable
internal fun PcCopyBack(id: String, gid: String, name: String, r: Runner, close: () -> Unit, done: (String) -> Unit) {
    AlertDialog(onDismissRequest = close, title = { Text("Copy to the PC?") },
        text = { Text("The Homelab's newest $name saves replace the ones on the PC. The PC's current files are archived first, so this can be undone. Close the game on the PC before you do this.") },
        confirmButton = { TextButton(onClick = {
            close()
            r.run { val res = Repo.pcGameSavesToPc(id, gid); done("Copied ${res?.optInt("files")} files to the PC.") }
        }) { Text("Copy to PC") } },
        dismissButton = { TextButton(onClick = close) { Text("Cancel") } })
}

internal fun saveState(g: JSONObject): Pair<String, Color> = when {
    g.optInt("newer_elsewhere") > 0 -> "Newer on handheld" to P.warn
    !g.optBoolean("on_pc") -> "Only on Homelab" to P.acc2
    else -> "Backed up" to P.good
}

@Composable
internal fun SaveStat(value: String, label: String, color: Color, modifier: Modifier) {
    Column(modifier.clip(RoundedCornerShape(14.dp)).background(color.copy(alpha = .12f)).padding(horizontal = 10.dp, vertical = 8.dp)) {
        Text(value, fontSize = 20.sp, fontWeight = FontWeight.Bold, color = color)
        Text(label, fontSize = 11.sp, color = P.mute, maxLines = 1, overflow = TextOverflow.Ellipsis)
    }
}

