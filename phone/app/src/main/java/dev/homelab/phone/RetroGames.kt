package dev.homelab.phone

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.net.Uri
import android.util.LruCache
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.GridItemSpan
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.items
import androidx.compose.foundation.lazy.grid.rememberLazyGridState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.derivedStateOf
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.ui.platform.LocalContext
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Semaphore
import kotlinx.coroutines.sync.withPermit
import kotlinx.coroutines.withContext
import org.json.JSONObject

/*
 * Retro games (2.70): a native screen over the server's ROM library (routes_retro.py catalogue: /v1/retro/systems,
 * games, game, art, bios/status, saves/list, saves/restore, devices, activity). Replaces the Retro web page.
 * Systems grid -> games (search, sort, box art) -> game (saves, move, delete); BIOS / Saves / Devices tabs.
 */

private val P get() = ThemeState.palette
private val artCache = LruCache<String, Bitmap>(160)
private val artMiss = HashSet<String>()
private val artGate = Semaphore(3)

private fun hexColor(s: String, fallback: Color): Color = runCatching { Color(android.graphics.Color.parseColor(s)) }.getOrDefault(fallback)

private fun sizeText(b: Long): String = when {
    b >= 1L shl 30 -> "%.1f GB".format(b / (1024.0 * 1024 * 1024))
    b >= 1L shl 20 -> "%.0f MB".format(b / (1024.0 * 1024))
    b >= 1024 -> "%.0f KB".format(b / 1024.0)
    else -> "$b B"
}

internal fun retroAgo(t: Long): String {
    if (t <= 0) return "never"
    val s = System.currentTimeMillis() / 1000 - t
    return when { s < 90 -> "just now"; s < 5400 -> "${s / 60} min ago"; s < 129600 -> "${s / 3600} h ago"; else -> "${s / 86400} days ago" }
}

@Composable
private fun BoxArt(id: String, system: String, rom: String, color: Color, title: String, modifier: Modifier = Modifier) {
    val key = "$system/$rom"
    var bmp by remember(key) { mutableStateOf(artCache.get(key)) }
    LaunchedEffect(key) {
        if (bmp != null || key in artMiss) return@LaunchedEffect
        repeat(4) { attempt ->
            val got = runCatching {
                artGate.withPermit { withContext(Dispatchers.IO) { Repo.retroArt(id, system, rom, if (attempt == 0) 0.0 else 6.0) } }
            }.getOrNull()
            if (got != null && got.size > 64) {
                BitmapFactory.decodeByteArray(got, 0, got.size)?.let { artCache.put(key, it); bmp = it }
                return@LaunchedEffect
            }
            if (got != null && got.isEmpty()) { artMiss += key; return@LaunchedEffect }  // 404: no art for it
            delay(1500L * (attempt + 1))
        }
    }
    Box(modifier.clip(RoundedCornerShape(if (P.round) 8.dp else 0.dp)).background(color.copy(alpha = 0.25f)), contentAlignment = Alignment.Center) {
        val b = bmp
        if (b != null) Image(b.asImageBitmap(), title, Modifier.fillMaxSize(), contentScale = ContentScale.Crop)
        else Text(title.take(2).uppercase(), color = color, fontSize = 22.sp, lineHeight = 27.sp, fontWeight = FontWeight.Bold)
    }
}

// ---------------------------------------------------------------------------- home: systems + tabs

/** The game on this phone: Downloads/Homelab Retro/<system>/<rom> (where emulator apps can find it), then "Open in". */
@Composable
private fun PhoneRomCopy(id: String, system: String, rom: String, size: Long) {
    val confirm = rememberConfirm()   // 2026-12-22 (QoL 9)
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    val name = rom.substringAfterLast('/')
    var have by remember(rom) { mutableStateOf(RetroOnPhone.find(ctx, system, name)) }
    var progress by remember { mutableStateOf<Float?>(null) }
    var err by remember { mutableStateOf<String?>(null) }
    val p = progress
    when {
        p != null -> { Lbl("Downloading to this phone… ${(p * 100).toInt()}%"); LinearProgressIndicator(progress = { p }, Modifier.fillMaxWidth()) }
        have != null -> Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            HlButton("Open in emulator", small = true) { RetroOnPhone.open(ctx, have!!) }
            HlButton("Remove from phone", small = true) { confirm.ask("Remove this game from the phone? It stays on the server.") { have?.let { RetroOnPhone.remove(ctx, it) }; have = null } }
        }
        else -> HlButton("Download to phone (${sizeText(size)})", small = true) {
            err = null
            scope.launch {
                progress = 0f
                runCatching { RetroOnPhone.download(ctx, id, system, rom, size) { progress = it } }
                    .onSuccess { have = it }.onFailure { err = it.message ?: "Download failed" }
                progress = null
            }
        }
    }
    err?.let { Lbl(if ("roms-lan-only" in it) "Games only download on your home Wi-Fi." else it) }
    Lbl("Saved in Downloads › Homelab Retro › $system. Point RetroArch or Lemuroid at that folder once.")
}

@Composable
fun RetroHome(id: String, nav: NavHostController, embedded: Boolean = false) {
    val r = rememberRunner()
    var tab by remember { mutableIntStateOf(0) }
    var systems by remember { mutableStateOf<JSONObject?>(null) }
    var missing by remember { mutableStateOf(false) }
    LaunchedEffect(id) {
        r.run {
            val got = Features.probe(id, "retro_catalog") { Repo.retroSystems(id) }
            if (got == null) missing = true else systems = got
        }
    }
    Column(Modifier.fillMaxSize()) {
        if (!embedded) HlBackHeader("Games", { nav.popBackStack() }, kicker = "Library // Games")
        if (missing) {
            Column(Modifier.padding(16.dp)) {
                Panel { PanelHead("Needs a server update", null); Text("This server has no game catalogue yet.", fontSize = 13.sp) }
                Lbl("Update the Homelab agent on the server (Server > Power and connection > Update) and open this page again.")
            }
            return@Column
        }
        // 2026-12-06 (owner): games pages like the movie / manga pages (GamesHub.kt). PC games and Play come first.
        GamesBand(listOf("PC games", "Play in browser", "Retro systems", "Get retro", "Saves", "Handhelds", "BIOS")[tab],
            listOf("Find, download and track PC games · saves sync through Homelab", "Your ROMs in RomM's player · saves come back to the handhelds",
                "Every system on the server, synced to the handhelds", "Search console and retro releases",
                "Every save with its history", "Paired handhelds", "System files the emulators need")[tab])
        ChipRow { listOf("PC games", "Play", "Systems", "Get retro", "Saves", "Handhelds", "BIOS").forEachIndexed { i, t -> HlChip(t, tab == i) { tab = i } } }
        r.error?.let { Text(it, color = Bad, fontSize = 12.sp, modifier = Modifier.padding(horizontal = 16.dp)) }
        when (tab) {
            0 -> PcGamesHub(id)
            1 -> RommPlayHub(id, nav)
            2 -> RetroSystems(id, systems, nav)
            3 -> RetroReleasesHub(id)
            4 -> RetroSaves(id)
            5 -> RetroDevices(id, nav)
            else -> RetroBios(id)
        }
    }
}

@Composable
private fun RetroSystems(id: String, data: JSONObject?, nav: NavHostController) {
    if (data == null) { SkeletonPosters(2, Modifier.padding(16.dp)); return }
    val list = data.optJSONArray("systems").objects().filter { it.optInt("count") > 0 }
    val games = list.filter { it.optString("kind") != "apps" }
    val other = list.filter { it.optString("kind") == "apps" }
    LazyVerticalGrid(GridCells.Adaptive(150.dp), Modifier.fillMaxSize(), contentPadding = PaddingValues(14.dp),
        horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        item(span = { GridItemSpan(maxLineSpan) }) {
            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                KvBox("Games", "${data.optInt("total")}", Modifier.weight(1f))
                KvBox("Library", sizeText(data.optLong("size")), Modifier.weight(1f))
                KvBox("Free", sizeText(data.optLong("free_bytes")), Modifier.weight(1f))
            }
        }
        itemsSafe(games, key = { it.optString("id") }) { s -> SystemTile(s) { nav.navigate("retrosys/${Uri.encode(id)}/${Uri.encode(s.optString("id"))}") } }
        if (other.isNotEmpty()) {
            item(span = { GridItemSpan(maxLineSpan) }) { GroupLbl("Apps and tools") }
            itemsSafe(other, key = { "o" + it.optString("id") }) { s -> SystemTile(s) { nav.navigate("retrosys/${Uri.encode(id)}/${Uri.encode(s.optString("id"))}") } }
        }
    }
}

@Composable
private fun SystemTile(s: JSONObject, onClick: () -> Unit) {
    val c = hexColor(s.optString("color"), P.acc)
    Panel(onClick = onClick) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Box(Modifier.size(10.dp).clip(RoundedCornerShape(5.dp)).background(c))
            Text("  " + s.optString("maker").ifBlank { " " }, fontSize = 11.sp, color = P.mute, maxLines = 1, overflow = TextOverflow.Ellipsis)
        }
        Text(s.optString("name"), fontSize = 15.sp, fontWeight = FontWeight.SemiBold, maxLines = 2, overflow = TextOverflow.Ellipsis)
        Lbl("${s.optInt("count")} · ${sizeText(s.optLong("size"))}" + if (s.optInt("bios", 0) > 0) " · BIOS ✗" else "", mono = true)
    }
}

// ---------------------------------------------------------------------------- one system: games

@Composable
fun RetroSystemScreen(id: String, system: String, nav: NavHostController) {
    val items = remember(system) { mutableStateListOf<JSONObject>() }
    var total by remember(system) { mutableIntStateOf(-1) }
    var q by remember { mutableStateOf("") }
    var sort by remember { mutableStateOf("name") }
    var loading by remember { mutableStateOf(false) }
    var err by remember { mutableStateOf<String?>(null) }
    val info = remember(system) { mutableStateOf<JSONObject?>(null) }
    val grid = rememberLazyGridState()
    suspend fun load(reset: Boolean) {
        if (loading) return
        loading = true
        runCatching {
            val off = if (reset) 0 else items.size
            val got = Repo.retroGames(id, system, q.trim(), sort, off, 60)
            if (reset) items.clear()
            items += got?.optJSONArray("items").objects()
            total = got?.optInt("total") ?: 0
            err = null
        }.onFailure { err = it.message }
        loading = false
    }
    LaunchedEffect(system, sort, q) { delay(if (q.isBlank()) 0 else 350); load(true) }
    val nearEnd by remember { derivedStateOf { (grid.layoutInfo.visibleItemsInfo.lastOrNull()?.index ?: 0) >= items.size - 12 } }
    LaunchedEffect(nearEnd, items.size) { if (nearEnd && items.size in 1 until total) load(false) }
    LaunchedEffect(system) { runCatching { info.value = Repo.retroSystems(id)?.optJSONArray("systems").objects().firstOrNull { it.optString("id") == system } } }
    val sysName = info.value?.optString("name") ?: system
    val color = hexColor(info.value?.optString("color").orEmpty(), P.acc)
    Column(Modifier.fillMaxSize()) {
        HlBackHeader(sysName, { nav.popBackStack() }, kicker = "Retro // ${if (total >= 0) "$total games" else "…"}")
        SearchField(q, { q = it }, singleLine = true, label = { Text("Search $sysName") },
            modifier = Modifier.fillMaxWidth().padding(horizontal = 16.dp))
        ChipRow { listOf("name" to "A–Z", "recent" to "Newest", "size" to "Biggest").forEach { (k, l) -> HlChip(l, sort == k) { sort = k } } }
        err?.let { Text(it, color = Bad, fontSize = 12.sp, modifier = Modifier.padding(horizontal = 16.dp)) }
        if (total == 0 && !loading) Lbl(if (q.isBlank()) "No games here yet." else "Nothing matches \"$q\".", modifier = Modifier.padding(16.dp))
        LazyVerticalGrid(GridCells.Adaptive(108.dp), Modifier.fillMaxSize(), state = grid, contentPadding = PaddingValues(14.dp),
            horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
            itemsSafe(items, key = { it.optString("rom") }) { g ->
                Column(Modifier.clickable { nav.navigate("retrogame/${Uri.encode(id)}/${Uri.encode(system)}/${Uri.encode(g.optString("rom"))}") }) {
                    BoxArt(id, system, g.optString("rom"), color, g.optString("title"), Modifier.fillMaxWidth().aspectRatio(0.75f))
                    Text(g.optString("title"), fontSize = 12.sp, maxLines = 2, overflow = TextOverflow.Ellipsis, modifier = Modifier.padding(top = 3.dp))
                    Lbl(sizeText(g.optLong("size")), mono = true)
                }
            }
        }
    }
}

// ---------------------------------------------------------------------------- one game

@Composable
fun RetroGameScreen(id: String, system: String, rom: String, nav: NavHostController) {
    val r = rememberRunner()
    var g by remember { mutableStateOf<JSONObject?>(null) }
    var confirmDelete by remember { mutableStateOf(false) }
    var renaming by remember { mutableStateOf(false) }
    var newName by remember { mutableStateOf("") }
    LaunchedEffect(system, rom) { r.run { g = Repo.retroGame(id, system, rom) } }
    val x = g
    Column(Modifier.fillMaxSize()) {
        HlBackHeader(x?.optString("title") ?: rom.substringAfterLast('/'), { nav.popBackStack() }, kicker = "Retro // ${x?.optJSONObject("system_info")?.optString("name") ?: system}")
        Column(Modifier.verticalScroll(rememberScrollState()).padding(horizontal = 16.dp).padding(bottom = 16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            r.error?.let { ErrorFix(it) }
            if (x == null) { Skeleton(); return@Column }
            val color = hexColor(x.optJSONObject("system_info")?.optString("color").orEmpty(), P.acc)
            Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                BoxArt(id, system, rom, color, x.optString("title"), Modifier.size(120.dp, 160.dp))
                Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    Text(x.optString("title"), fontSize = 17.sp, fontWeight = FontWeight.SemiBold)
                    Lbl(".${x.optString("ext")} · ${sizeText(x.optLong("size"))}", mono = true)
                    if (x.optString("folder").isNotBlank()) Lbl("Collection: ${x.optString("folder")}")
                    Lbl("Added ${retroAgo(x.optLong("mtime"))}")
                    // 2026-12-17 (retro idea 9): counted by the handhelds while the game is open
                    x.optJSONObject("playtime")?.optDouble("minutes", 0.0)?.takeIf { it >= 1 }?.let { m ->
                        Lbl("Played " + (if (m >= 90) "%.1f h".format(m / 60) else "${m.toInt()} min") + " · last ${retroAgo(x.optJSONObject("playtime")!!.optLong("last"))}")
                    }
                }
            }
            GroupLbl("Play it")
            Panel {
                val queued = x.optJSONArray("queued").objects()
                if (queued.isNotEmpty()) Lbl("Waiting to install on: " + queued.joinToString { it.optString("name").ifBlank { it.optString("device") } })
                // 2026-12-17: send it to a paired handheld (it downloads on its next sync, home Wi-Fi), or keep it on
                // this phone and open it in an emulator app (RetroArch, Lemuroid...).
                var handhelds by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
                LaunchedEffect(id) { handhelds = runCatching { Repo.retroDevices(id)?.optJSONArray("devices").objects() }.getOrDefault(emptyList()) }
                handhelds.filter { d -> queued.none { it.optString("device") == d.optString("id") } }.forEach { d ->
                    HlButton("Send to ${d.optString("name").ifBlank { "handheld" }}", small = true) {
                        r.run { Repo.retroQueueAdd(id, d.optString("id"), system, rom); g = Repo.retroGame(id, system, rom) }
                    }
                }
                PhoneRomCopy(id, system, rom, x.optLong("size"))
            }
            GameNote(id, "$system/$rom")
            val saves = x.optJSONArray("saves").objects()
            GroupLbl("Saves (${saves.size})")
            if (saves.isEmpty()) Lbl("No saves synced for this game yet.")
            saves.forEach { s -> SaveRow(id, s, r) { r.run { g = Repo.retroGame(id, system, rom) } } }
            GroupLbl("Manage")
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                HlButton("Rename", small = true) { newName = rom.substringAfterLast('/'); renaming = true }
                HlButton("Delete", small = true, color = Bad) { confirmDelete = true }
            }
        }
    }
    if (renaming) AlertDialog(onDismissRequest = { renaming = false }, title = { Text("Rename game file") },
        text = { OutlinedTextField(newName, { newName = it }, singleLine = true) },
        confirmButton = { TextButton(onClick = {
            renaming = false
            val dir = rom.substringBeforeLast('/', "")
            val to = if (dir.isBlank()) newName.trim() else "$dir/${newName.trim()}"
            r.run { Repo.retroMove(id, system, rom, system, to); nav.popBackStack() }
        }) { Text("Rename") } },
        dismissButton = { TextButton(onClick = { renaming = false }) { Text("Cancel") } })
    if (confirmDelete) AlertDialog(onDismissRequest = { confirmDelete = false }, title = { Text("Delete this game?") },
        text = { Text("The ROM file is removed from the server. Saves are kept.") },
        confirmButton = { TextButton(onClick = { confirmDelete = false; r.run { Repo.retroDelete(id, system, rom); nav.popBackStack() } }) { Text("Delete", color = Bad) } },
        dismissButton = { TextButton(onClick = { confirmDelete = false }) { Text("Cancel") } })
}

// ---------------------------------------------------------------------------- tabs

@Composable
private fun RetroBios(id: String) {
    var data by keptState<JSONObject?>("RetroGames.RetroBios.data:$id", null)
    var err by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(id) { runCatching { data = Repo.retroBios(id) }.onFailure { err = it.message } }
    Column(Modifier.verticalScroll(rememberScrollState()).padding(16.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
        err?.let { Text(it, color = Bad, fontSize = 12.sp) }
        val systems = data?.optJSONArray("systems").objects().filter { it.optJSONArray("files")?.length() ?: 0 > 0 }
        if (data != null && systems.isEmpty()) Lbl("None of your systems needs a BIOS file.")
        systems.forEach { s ->
            Panel {
                PanelHead(s.optString("name"), if (s.optBoolean("ok")) "OK" else "${s.optInt("missing")} missing", if (s.optBoolean("ok")) P.good else P.warn, small = true)
                s.optJSONArray("files").objects().forEach { f ->
                    val st = f.optString("state")
                    Text((if (st == "ok") "✓ " else if (st == "other") "≈ " else "✗ ") + f.optString("file") +
                        if (f.optString("need") != "required") "  (${f.optString("need")})" else "",
                        fontSize = 13.sp, color = when (st) { "ok" -> P.good; "other" -> P.warn; else -> if (f.optString("need") == "required") P.bad else P.mute })
                }
            }
        }
        Lbl("Add BIOS files in Files › Retro › bios › <system>.")
    }
}

@Composable
private fun SaveRow(id: String, s: JSONObject, r: Runner, after: () -> Unit) {
    var open by remember { mutableStateOf(false) }
    var versions by remember { mutableStateOf<List<JSONObject>?>(null) }
    val slot = s.optString("slot")
    LaunchedEffect(open) { if (open && versions == null) versions = runCatching { Repo.retroSaveVersions(id, slot)?.optJSONArray("versions").objects() }.getOrNull() ?: s.optJSONArray("versions").objects() }
    val t = s.optLong("updated_ts", s.optLong("t", s.optLong("mtime")))
    ListRow(slot.substringAfterLast('/'), "last ${retroAgo(t)}" + s.optString("updated_by_label").let { if (it.isNotBlank()) " · $it" else "" }, onClick = { open = !open })
    if (open) versions.orEmpty().take(10).forEachIndexed { i, v ->
        Row(Modifier.fillMaxWidth().padding(start = 12.dp), verticalAlignment = Alignment.CenterVertically) {
            Lbl("v${v.optInt("version")} · ${retroAgo(v.optLong("ts", v.optLong("t", v.optLong("time"))))} · ${sizeText(v.optLong("size"))}" + if (i == 0) " · current" else "",
                modifier = Modifier.weight(1f), mono = true)
            if (i > 0) TextButton(onClick = { r.run { Repo.retroRestore(id, slot, v.optInt("version")); after() } }) { Text("Restore") }
        }
    }
}

/** 2026-12-18 (owner: "make the saves tab look way better", "a bunch of weird files"): one card per game with its
 *  picture - PC games and handheld games together - instead of a list of raw file names. The server leaves out logs,
 *  crash dumps, screenshots and Steam's marker file. Tap a game: its files, each with its kept versions and Restore. */
@Composable
private fun RetroSaves(id: String) {
    val r = rememberRunner()
    var q by remember { mutableStateOf("") }
    var filter by remember { mutableStateOf("all") }
    var games by keptState<List<JSONObject>?>("RetroGames.RetroSaves.games:$id", null)
    var open by remember { mutableStateOf<JSONObject?>(null) }
    suspend fun load() { games = Repo.retroSavesGames(id, q)?.optJSONArray("games").objects() }
    LaunchedEffect(q) { if (q.isNotEmpty()) delay(300); r.run { load() } }
    val list = games.orEmpty().filter { filter == "all" || it.optString("kind") == filter }
    LazyVerticalGrid(GridCells.Adaptive(150.dp), Modifier.fillMaxSize(), contentPadding = PaddingValues(14.dp),
        horizontalArrangement = Arrangement.spacedBy(10.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
        item(span = { GridItemSpan(maxLineSpan) }) {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                if (q.isBlank()) PcSavesPanel(id)
                SearchField(q, { q = it }, singleLine = true, label = { Text("Search saves") }, modifier = Modifier.fillMaxWidth())
                val all = games.orEmpty()
                LazyRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    items(listOf("all" to "All ${all.size}", "pc" to "PC ${all.count { it.optString("kind") == "pc" }}",
                        "retro" to "Handheld ${all.count { it.optString("kind") == "retro" }}")) { (k, label) -> HlChip(label, filter == k) { filter = k } }
                }
                r.error?.let { ErrorFix(it) }
                if (games == null) SkeletonPosters(2)
                else if (list.isEmpty()) EmptyArt(EmptyKind.GAME, if (q.isBlank()) "No saves synced yet" else "No saves match")
            }
        }
        items(list, key = { it.optString("key") }) { g -> SaveGameCard(id, g) { open = g } }
    }
    open?.let { g -> SaveGameSheet(id, g, r, { open = null }) { r.run { load() } } }
}

@Composable
private fun SaveGameCard(id: String, g: JSONObject, onClick: () -> Unit) {
    val pc = g.optString("kind") == "pc"
    Column(Modifier.clip(RoundedCornerShape(14.dp)).background(P.fill).clickable(onClick = onClick)) {
        Box {
            val m = Modifier.fillMaxWidth().aspectRatio(460f / 215f)
            when {
                pc && g.optString("art").isNotBlank() -> ArrWebPoster(g.optString("art"), g.optString("title"), m, w = 460)
                g.optString("rom").isNotBlank() -> BoxArt(id, g.optString("system"), g.optString("rom"), P.acc, g.optString("title"), m)
                else -> Box(m.background((if (pc) P.acc else P.acc2).copy(alpha = .22f)), contentAlignment = Alignment.Center) {
                    Text(g.optString("title").take(2).uppercase(), fontSize = 22.sp, fontWeight = FontWeight.Bold, color = if (pc) P.acc else P.acc2)
                }
            }
            Box(Modifier.align(Alignment.TopEnd).padding(6.dp).clip(RoundedCornerShape(50)).background(P.bg.copy(alpha = .75f))
                .padding(horizontal = 8.dp, vertical = 2.dp)) {
                Text(if (pc) "PC" else g.optString("system").ifBlank { "Handheld" }.uppercase(), fontSize = 10.sp, color = if (pc) P.acc else P.acc2, maxLines = 1, overflow = TextOverflow.Ellipsis)
            }
        }
        Column(Modifier.padding(horizontal = 10.dp, vertical = 8.dp)) {
            Text(g.optString("title"), fontSize = 13.sp, fontWeight = FontWeight.SemiBold, maxLines = 1, overflow = TextOverflow.Ellipsis)
            Text("${g.optInt("files")} file${if (g.optInt("files") == 1) "" else "s"} · ${retroAgo(g.optLong("updated"))}" +
                g.optString("by").let { if (it.isNotBlank()) " · $it" else "" }, fontSize = 11.sp, color = P.mute, maxLines = 1, overflow = TextOverflow.Ellipsis)
        }
    }
}

@Composable
private fun SaveGameSheet(id: String, g: JSONObject, r: Runner, close: () -> Unit, after: () -> Unit) {
    val pc = g.optString("kind") == "pc"
    var slot by remember { mutableStateOf<String?>(null) }
    var versions by remember { mutableStateOf<List<JSONObject>?>(null) }
    var copy by remember { mutableStateOf(false) }
    var note by remember { mutableStateOf<String?>(null) }
    var picks by remember { mutableStateOf<List<Int>>(emptyList()) }   // 2026-12-18 (I4): two versions to compare
    var comparing by remember { mutableStateOf(false) }
    LaunchedEffect(slot) { picks = emptyList(); comparing = false }
    LaunchedEffect(slot) { versions = null; slot?.let { s -> versions = runCatching { Repo.retroSaveVersions(id, s)?.optJSONArray("versions").objects() }.getOrNull() } }
    val slots = g.optJSONArray("slots").objects()
    AlertDialog(onDismissRequest = close, title = { Text(g.optString("title")) },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                if (pc && g.optString("art").isNotBlank()) ArrWebPoster(g.optString("art"), g.optString("title"), Modifier.fillMaxWidth().aspectRatio(460f / 215f), w = 460)
                Lbl("${slots.size} file(s) · last saved ${retroAgo(g.optLong("updated"))}" + g.optString("by").let { if (it.isNotBlank()) " by $it" else "" })
                Lbl("Tap a file to see its kept versions. Restoring makes that version the newest; the handhelds pick it up on their next sync.")
                slots.forEach { s ->
                    val name = s.optString("slot").let { if (pc) it.split('/').drop(2).joinToString("/") else it.substringAfterLast('/') }
                    val here = slot == s.optString("slot")
                    Column(Modifier.fillMaxWidth().clip(RoundedCornerShape(10.dp)).background(if (here) P.acc.copy(alpha = .12f) else P.surf2)
                        .clickable { slot = if (here) null else s.optString("slot") }.padding(horizontal = 10.dp, vertical = 6.dp)) {
                        Text(name, fontSize = 13.sp, maxLines = 2, overflow = TextOverflow.Ellipsis)
                        Text("${retroAgo(s.optLong("updated_ts"))} · ${sizeText(s.optLong("size"))}" + s.optString("by").let { if (it.isNotBlank()) " · $it" else "" },
                            fontSize = 11.sp, color = P.mute)
                        if (here) {
                            val vs = versions
                            if (vs == null) Lbl("Loading versions…")
                            else if (vs.isEmpty()) Lbl("No older versions kept.")
                            else {
                                if (vs.size > 1) TextButton(onClick = { comparing = !comparing; picks = emptyList() }) {
                                    Text(if (comparing) "Cancel compare" else "Compare two versions") }
                                if (comparing) Lbl("Tap two versions to see them side by side.")
                                vs.take(10).forEachIndexed { i, v ->
                                    val ver = if (i == 0) 0 else v.optInt("version")
                                    val chosen = ver in picks
                                    Row(Modifier.fillMaxWidth().clip(RoundedCornerShape(8.dp))
                                        .background(if (chosen) P.acc.copy(alpha = .18f) else androidx.compose.ui.graphics.Color.Transparent)
                                        .clickable(enabled = comparing) { picks = (if (chosen) picks - ver else (picks + ver).takeLast(2)) },
                                        verticalAlignment = Alignment.CenterVertically) {
                                        Lbl("v${v.optInt("version")} · ${retroAgo(v.optLong("ts"))} · ${sizeText(v.optLong("size"))}" + if (i == 0) " · current" else "",
                                            modifier = Modifier.weight(1f), mono = true)
                                        if (i > 0 && !comparing) TextButton(onClick = { r.run { Repo.retroRestore(id, s.optString("slot"), v.optInt("version"))
                                            note = "Restored v${v.optInt("version")} of $name."; slot = null; after() } }) { Text("Restore") }
                                    }
                                }
                                if (comparing && picks.size == 2) SaveCompare(id, s.optString("slot"), vs, picks.sorted())
                            }
                        }
                    }
                }
                note?.let { Text(it, fontSize = 12.sp, color = P.good) }
            }
        },
        confirmButton = { if (pc) TextButton(onClick = { copy = true }) { Text("Copy to PC") } },
        dismissButton = { TextButton(onClick = close) { Text("Close") } })
    if (copy) PcCopyBack(id, g.optString("key").removePrefix("pc:"), g.optString("title"), r, { copy = false }) { note = it }
}


@Composable
private fun HandheldShot(id: String, device: String) {
    var bmp by remember(device) { mutableStateOf<android.graphics.Bitmap?>(null) }
    var label by remember(device) { mutableStateOf("") }
    LaunchedEffect(device) {
        val slots = runCatching { Repo.retroManifest(id)?.optJSONObject("slots") }.getOrNull() ?: return@LaunchedEffect
        val newest = slots.keys().asSequence().filter { it.startsWith("shots/$device/") }
            .maxByOrNull { slots.optJSONObject(it)?.optLong("updated_ts") ?: 0L } ?: return@LaunchedEffect
        label = newest.substringAfterLast('/') + " · " + retroAgo(slots.optJSONObject(newest)?.optLong("updated_ts") ?: 0L)
        bmp = withContext(Dispatchers.IO) { Repo.retroSaveBytes(id, newest)?.let { BitmapFactory.decodeByteArray(it, 0, it.size) } }
    }
    bmp?.let {
        Image(it.asImageBitmap(), "Screenshot", Modifier.fillMaxWidth().aspectRatio(it.width.toFloat() / it.height).clip(RoundedCornerShape(12.dp)),
            contentScale = ContentScale.Fit)
        Lbl(label)
    }
}

/** 2026-12-17 (owner: "games like OMORI to the R36H or R6"): PC games from Downloads (~/Games/PC) that PortMaster has a native
 *  port of can go to the handhelds - the server stages the port + the game's files, the handheld copies them with Device ›
 *  Get PortMaster ports. Windows-only games are listed as such, so it's clear why they can't go. */
@Composable
private fun PcGamesForHandhelds(id: String) {
    var games by keptState<List<JSONObject>?>("RetroGames.PcGamesForHandhelds.games:$id", null)
    var tick by remember { mutableIntStateOf(0) }
    val scope = rememberCoroutineScope()
    LaunchedEffect(id, tick) {
        while (true) {
            games = runCatching { Repo.retroPcPorts(id)?.optJSONArray("games").objects() }.getOrNull() ?: games
            if (games.orEmpty().none { it.optJSONObject("job")?.optString("state") == "working" }) break
            kotlinx.coroutines.delay(5_000)
        }
    }
    val list = games ?: return
    if (list.isEmpty()) return
    Panel {
        PanelHead("PC games on handhelds", "${list.count { it.has("port") }} of ${list.size} can go", P.acc, small = true)
        list.forEach { g ->
            val job = g.optJSONObject("job")
            val state = job?.optString("state").orEmpty()
            Row(Modifier.fillMaxWidth().padding(vertical = 4.dp), verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f)) {
                    Text(g.optString("game"), fontSize = 14.sp, color = P.text)
                    Lbl(when {
                        !g.has("port") -> "Windows only - no handheld version (PortMaster has no port)"
                        state == "working" -> "Preparing: " + job!!.optString("step")
                        state == "error" -> "Couldn't prepare: " + job!!.optString("why")
                        state == "waiting" -> "Waiting: " + job!!.optString("why")
                        g.optBoolean("staged") -> "✓ Ready - on the handheld: Device › Get PortMaster ports"
                        else -> "PortMaster port: " + g.optString("title")
                    })
                }
                if (g.has("port") && state != "working") HlButton(if (g.optBoolean("staged")) "Again" else "Prepare", small = true) {
                    scope.launch { runCatching { Repo.retroPcPortStage(id, g.optString("game")) }; tick++ }
                }
            }
        }
        Lbl("Handhelds copy prepared games over home Wi-Fi or Tailscale. Needs PortMaster on the handheld (dArkOS has it).")
    }
}

/** 2026-12-22 (owner: "download the PortMaster version of games like Celeste and The Binding of Isaac to the R36H").
 *  Browse PortMaster's whole catalogue and pull a ready-to-run port straight to the server; the handheld then copies
 *  it with Device › Get PortMaster ports. Ports that need your own copy of the game (full Celeste, Isaac Rebirth) say so
 *  and are not downloadable here - those go through PC games above, where you supply the copy you own. */
@Composable
private fun PortMasterCatalog(id: String) {
    var query by keptState("RetroGames.PmCatalog.q:$id", "")
    var readyOnly by keptState("RetroGames.PmCatalog.ready:$id", true)
    var ports by keptState<List<JSONObject>?>("RetroGames.PmCatalog.ports:$id", null)
    var tick by remember { mutableIntStateOf(0) }
    val scope = rememberCoroutineScope()
    LaunchedEffect(id, query, readyOnly, tick) {
        delay(300)   // debounce typing
        ports = runCatching { Repo.retroPmCatalog(id, query, readyOnly)?.optJSONArray("ports").objects() }.getOrNull() ?: ports
        while (ports.orEmpty().any { it.optJSONObject("job")?.optString("state") == "working" }) {
            delay(5_000)
            ports = runCatching { Repo.retroPmCatalog(id, query, readyOnly)?.optJSONArray("ports").objects() }.getOrNull() ?: ports
        }
    }
    Panel {
        PanelHead("PortMaster catalogue", "download to the handhelds", P.acc, small = true)
        OutlinedTextField(query, { query = it }, singleLine = true, modifier = Modifier.fillMaxWidth(),
            label = { Text("Search ports - e.g. Celeste, Isaac") })
        Row(verticalAlignment = Alignment.CenterVertically) {
            androidx.compose.material3.Checkbox(readyOnly, { readyOnly = it })
            Lbl("Only ports I can download now (no game copy needed)")
        }
        val list = ports
        when {
            list == null -> Lbl("Loading…")
            list.isEmpty() -> Lbl(if (query.isBlank()) "Type a game name to search PortMaster's catalogue." else "No matching ports.")
            else -> list.take(60).forEach { p ->
                val job = p.optJSONObject("job"); val st = job?.optString("state").orEmpty()
                val ready = p.optBoolean("ready")
                Row(Modifier.fillMaxWidth().padding(vertical = 4.dp), verticalAlignment = Alignment.CenterVertically) {
                    Column(Modifier.weight(1f)) {
                        Text(p.optString("title"), fontSize = 14.sp, color = P.text)
                        Lbl(when {
                            st == "working" -> "Downloading: " + job!!.optString("step")
                            st == "error" -> "Couldn't get it: " + job!!.optString("why")
                            p.optBoolean("staged") -> "✓ On the server - handheld: Device › Get PortMaster ports"
                            ready -> "Ready to run - no game copy needed"
                            else -> "Needs your own copy - " + p.optString("inst").take(120)
                        })
                    }
                    if (ready && st != "working")
                        HlButton(if (p.optBoolean("staged")) "Again" else "Download", small = true) {
                            scope.launch { runCatching { Repo.retroPmGet(id, p.optString("port")) }; tick++ }
                        }
                }
            }
        }
        Lbl("Ready-to-run ports download to the server; the handheld copies them with Device › Get PortMaster ports. Games that need your own copy go through PC games above.")
    }
}

/** 2026-12-17 (owner picks: Wi-Fi tools, power, health): what the handheld reported on its last sync. */
@Composable
private fun HandheldTelemetry(rp: JSONObject) {
    val bits = listOfNotNull(
        rp.optString("wifi_ssid").takeIf { it.isNotBlank() }?.let { s -> "Wi-Fi $s" + (rp.optInt("wifi_dbm", 0).takeIf { it != 0 }?.let { " · $it dBm" } ?: "") },
        rp.optInt("time_left_min", -1).takeIf { it > 0 }?.let { "${it / 60} h ${"%02d".format(it % 60)} left" },
        rp.optDouble("temp_c", Double.NaN).takeIf { !it.isNaN() }?.let { "${it.toInt()} °C" },
        rp.optString("governor").takeIf { it.isNotBlank() }?.let { mapOf("saver" to "battery saver", "performance" to "fast").getOrElse(it) { it } },
        rp.optLong("sleep_at").takeIf { it > System.currentTimeMillis() / 1000 }?.let {
            "sleeps " + java.text.SimpleDateFormat("HH:mm", java.util.Locale.getDefault()).format(java.util.Date(it * 1000)) },
        rp.optInt("unsent_saves", 0).takeIf { it > 0 }?.let { "$it saves waiting" },
    )
    if (bits.isNotEmpty()) Lbl(bits.joinToString(" · "), mono = true)
    rp.optString("warnings").split(" | ").filter { it.isNotBlank() }.forEach { Lbl("⚠ $it", color = Warn) }
}

/** The names and order retro-gui.py and the quick panel use. */
internal val HANDHELD_THEMES = linkedMapOf("steam" to "Steam", "orbit" to "Orbit", "copper" to "Copper", "aurora" to "Aurora",
    "forest" to "Forest", "sunset" to "Sunset", "arcade" to "Arcade", "tonal" to "Calm blue")
internal val HANDHELD_ACCENTS = listOf("From the theme", "Blue", "Orange", "Green", "Red", "Purple", "Pink")

/** Theme and highlight colour of a handheld: its Homelab Retro app and its quick panel share them. */
@Composable
internal fun HandheldLook(theme: String, accent: String, close: () -> Unit, use: (String, Int) -> Unit) {
    var t by remember { mutableStateOf(theme.takeIf { it in HANDHELD_THEMES } ?: "orbit") }
    var a by remember { mutableIntStateOf((accent.toIntOrNull() ?: 0).takeIf { it in HANDHELD_ACCENTS.indices } ?: 0) }
    AlertDialog(onDismissRequest = close, title = { Text("Look") },
        text = { Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            GroupLbl("Theme")
            HANDHELD_THEMES.entries.chunked(3).forEach { row -> Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                row.forEach { (key, name) -> HlChip(name, t == key) { t = key } } } }
            GroupLbl("Highlight colour")
            HANDHELD_ACCENTS.withIndex().chunked(3).forEach { row -> Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                row.forEach { (i, name) -> HlChip(name, a == i) { a = i } } } }
            Lbl("For Homelab Retro and the quick panel on this handheld.")
        } },
        confirmButton = { TextButton(onClick = { use(t, a) }) { Text("Use") } },
        dismissButton = { TextButton(onClick = close) { Text("Cancel") } })
}

/** 2026-12-17 (owner pick: phone remote): the handheld picks these up within 2 minutes while its app runs. */
@Composable
private fun HandheldRemote(id: String, d: JSONObject, nav: NavHostController) {
    val r = rememberRunner()
    var sent by remember { mutableStateOf<String?>(null) }
    var showResult by remember { mutableStateOf<JSONObject?>(null) }
    var sleepPick by remember { mutableStateOf(false) }
    var lookPick by remember { mutableStateOf(false) }
    val report = d.optJSONObject("report")
    val dev = d.optString("id")
    fun send(action: String, arg: String = "", label: String) =
        r.run { Repo.retroRemote(id, dev, action, arg); sent = "$label sent - it runs within 2 minutes while the handheld is on." }
    LazyRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
        item { HlButton("Sync now", small = true, enabled = !r.busy) { send("sync", label = "Sync") } }
        item { HlButton("Terminal", small = true) {
            if (d.optBoolean("shell")) nav.navigate("console/${Uri.encode(id)}/${Uri.encode(dev)}?name=" + Uri.encode(d.optString("name")))
            else sent = "The handheld is not waiting for the phone. On it, open Homelab Retro > Device and turn on Control from the phone. Then refresh this page."
        } }
        item { HlButton("Update app", small = true, enabled = !r.busy) { send("update", label = "App update (works over the tunnel too)") } }
        item { HlButton("Speed test", small = true, enabled = !r.busy) { send("speedtest", label = "Speed test") } }
        item { HlButton("Health", small = true, enabled = !r.busy) { send("health", label = "Health check") } }
        item { HlButton("Sleep timer", small = true, enabled = !r.busy) { sleepPick = true } }
        // a handheld that reports its highlight colour can also take one
        if (report?.has("accent") == true) item { HlButton("Look", small = true, enabled = !r.busy) { lookPick = true } }
        item { HlButton("Upload its games", small = true, enabled = !r.busy) { send("upload_roms", label = "Upload of all its games (home Wi-Fi)") } }
        item { HlButton("Logs", small = true, enabled = !r.busy) { send("logs", label = "Logs request") } }
        item { HlButton("Restart app", small = true, enabled = !r.busy) { send("restart", label = "Restart") } }
    }
    val pending = d.optJSONArray("remote")?.length() ?: 0
    if (pending > 0) Lbl("$pending command(s) waiting for the handheld")
    sent?.let { Lbl(it) }
    r.error?.let { ErrorFix(it) }
    d.optJSONArray("remote_results").objects().takeLast(3).reversed().forEach { res ->
        ListRow(res.optString("action").replaceFirstChar { it.uppercase() } + " · " + retroAgo(res.optLong("at")),
            res.optString("text").lineSequence().firstOrNull { it.isNotBlank() }.orEmpty().take(80), onClick = { showResult = res })
    }
    showResult?.let { res ->
        AlertDialog(onDismissRequest = { showResult = null }, title = { Text(res.optString("action").replaceFirstChar { it.uppercase() }) },
            text = { Text(res.optString("text").takeLast(4000), fontSize = 11.sp, fontFamily = androidx.compose.ui.text.font.FontFamily.Monospace,
                modifier = Modifier.verticalScroll(rememberScrollState())) },
            confirmButton = { TextButton(onClick = { showResult = null }) { Text("Close") } })
    }
    if (lookPick) HandheldLook(report?.optString("theme").orEmpty(), report?.optString("accent").orEmpty(), { lookPick = false }) { theme, accent ->
        lookPick = false; send("look", "$theme $accent", "Look")
    }
    if (sleepPick) AlertDialog(onDismissRequest = { sleepPick = false }, title = { Text("Sleep timer") },
        text = { Column { listOf(15, 30, 60, 90).forEach { m ->
            TextButton(onClick = { sleepPick = false; send("sleep_timer", "$m", "Sleep timer $m min") }) { Text("$m minutes") } }
            TextButton(onClick = { sleepPick = false; send("cancel_sleep", label = "Cancel sleep") }) { Text("Turn the timer off") } } },
        confirmButton = { TextButton(onClick = { sleepPick = false }) { Text("Close") } })
}

@Composable
internal fun RetroDevices(id: String, nav: NavHostController) {
    var data by keptState<JSONObject?>("RetroGames.RetroDevices.data:$id", null)
    var played by remember { mutableIntStateOf(-1) }
    var err by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(id) {
        runCatching { data = Repo.retroDevices(id) }.onFailure { err = it.message }
        runCatching {
            val days = Repo.retroActivity(id)?.optJSONObject("days") ?: JSONObject()
            val since = java.time.LocalDate.now().minusDays(30).toString()
            played = days.keys().asSequence().count { it >= since && days.optInt(it) > 0 }
        }
    }
    Column(Modifier.verticalScroll(rememberScrollState()).padding(16.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
        err?.let { Text(it, color = Bad, fontSize = 12.sp) }
        val devs = data?.optJSONArray("devices").objects()
        PcGamesForHandhelds(id)
        PortMasterCatalog(id)
        StartupPictures(id)
        if (data != null && devs.isEmpty()) Lbl("No handheld paired yet. Open Ports › Homelab Retro on it and type the code from Server › People and devices › Pair a device.")
        devs.forEach { d ->
            Panel {
                PanelHead(d.optString("name"), retroAgo(d.optLong("last_seen")), P.acc, small = true)
                Lbl("Last sync ${retroAgo(d.optLong("last_sync"))} · last save ${retroAgo(d.optLong("last_save"))} · ${d.optInt("saves")} saves", mono = true)
                val q = d.optJSONArray("queue")
                if ((q?.length() ?: 0) > 0) Lbl("${q!!.length()} game(s) waiting to install")
                // 2026-12-17 (idea 18): the handheld's own report from its last sync
                d.optJSONObject("report")?.takeIf { it.length() > 0 }?.let { rp ->
                    val bat = rp.optInt("battery", -1)
                    val free = rp.optLong("free"); val total = rp.optLong("total")
                    Lbl(listOfNotNull(
                        if (bat >= 0) "Battery $bat%" + if (rp.optBoolean("charging")) " (charging)" else "" else null,
                        if (total > 0) "${sizeText(free)} free of ${sizeText(total)}" else null,
                        if (rp.has("clock_ok") && !rp.optBoolean("clock_ok")) "clock wrong" else null,
                    ).joinToString(" · "), color = if (bat in 0..19 && !rp.optBoolean("charging")) Warn else P.mute)
                    if (total > 0) LinearProgressIndicator(progress = { (1f - free.toFloat() / total).coerceIn(0f, 1f) }, Modifier.fillMaxWidth())
                }
                d.optJSONObject("report")?.takeIf { it.length() > 0 }?.let { HandheldTelemetry(it) }
                HandheldRemote(id, d, nav)
                // 2026-12-17 (retro idea 19): the newest screenshot from this handheld (RetroArch's screenshot hotkey)
                HandheldShot(id, d.optString("id"))
            }
        }
        data?.optJSONObject("portmaster")?.let { pm ->
            GroupLbl("PortMaster")
            Lbl("${pm.optJSONArray("ports")?.length() ?: 0} ports staged" + if (pm.optBoolean("installer")) " · installer ready" else "")
        }
        if (played >= 0) {
            GroupLbl("Activity")
            Lbl("Played on $played of the last 30 days")
        }
    }
}


/** 2026-12-17 (owner pick: game notes): one shared note per game - codes, where you left off - seen on the handhelds too. */
@Composable
private fun GameNote(id: String, game: String) {
    val r = rememberRunner()
    var note by remember { mutableStateOf<JSONObject?>(null) }
    var edit by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(game) { note = runCatching { Repo.retroNotes(id)?.optJSONObject("notes")?.optJSONObject(game) }.getOrNull() ?: JSONObject() }
    val n = note ?: return
    GroupLbl("Notes")
    Panel(onClick = { edit = n.optString("text") }) {
        if (n.optString("text").isBlank()) Lbl("Tap to add a note (passwords, where you left off, tips)…")
        else {
            Text(n.optString("text"), fontSize = 14.sp)
            Lbl("${n.optString("by")} · ${retroAgo(n.optLong("at"))}")
        }
    }
    edit?.let { t ->
        AlertDialog(onDismissRequest = { edit = null }, title = { Text("Note") },
            text = { OutlinedTextField(t, { edit = it }, minLines = 4, modifier = Modifier.fillMaxWidth()) },
            confirmButton = { TextButton(onClick = {
                val text = t; edit = null
                r.run { Repo.retroNoteSet(id, game, text); note = JSONObject().put("text", text).put("by", "phone").put("at", System.currentTimeMillis() / 1000) }
            }) { Text("Save") } },
            dismissButton = { TextButton(onClick = { edit = null }) { Text("Cancel") } })
    }
}


/** 2026-12-18 (owner pick I4): two kept versions of one save side by side - the picture RetroArch took around each one,
 *  when it was saved, its size and how much it changed. Version 0 = the current one. */
@Composable
private fun SaveCompare(id: String, slot: String, vs: List<JSONObject>, picks: List<Int>) {
    fun meta(v: Int) = if (v == 0) vs.first() else vs.firstOrNull { it.optInt("version") == v } ?: vs.first()
    Row(Modifier.fillMaxWidth().padding(top = 6.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        picks.sortedDescending().forEach { v ->
            val m = meta(v)
            var bmp by remember(slot, v) { mutableStateOf<android.graphics.Bitmap?>(null) }
            var tried by remember(slot, v) { mutableStateOf(false) }
            LaunchedEffect(slot, v) {
                bmp = Repo.retroSaveShot(id, slot, v)?.let { b -> android.graphics.BitmapFactory.decodeByteArray(b, 0, b.size) }
                tried = true
            }
            Column(Modifier.weight(1f).clip(RoundedCornerShape(10.dp)).background(P.fill).padding(6.dp)) {
                val b = bmp
                if (b != null) androidx.compose.foundation.Image(b.asImageBitmap(), "Picture", Modifier.fillMaxWidth().aspectRatio(4f / 3f))
                else Box(Modifier.fillMaxWidth().aspectRatio(4f / 3f).background(P.bg), contentAlignment = Alignment.Center) {
                    Text(if (tried) "No picture" else "…", fontSize = 11.sp, color = P.mute) }
                Text(if (v == 0) "Current" else "v$v", fontSize = 13.sp, fontWeight = androidx.compose.ui.text.font.FontWeight.SemiBold)
                Text(retroAgo(m.optLong("ts")), fontSize = 11.sp, color = P.mute)
                Text(sizeText(m.optLong("size")), fontSize = 11.sp, color = P.mute)
            }
        }
    }
    val a = meta(picks.max()); val b = meta(picks.min())
    val diff = a.optLong("size") - b.optLong("size")
    Lbl("Newer one is " + (if (diff == 0L) "the same size" else (if (diff > 0) "+" else "-") + sizeText(kotlin.math.abs(diff))) +
        " · " + ((a.optLong("ts") - b.optLong("ts")) / 3600).let { h -> if (h >= 48) "${h / 24} days" else "$h h" } + " apart")
}
