package dev.homelab.phone

import android.content.Context
import android.net.Uri
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.width
import androidx.compose.ui.graphics.Color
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
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Checkbox
import androidx.compose.material3.OutlinedTextField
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
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import kotlinx.coroutines.delay
import org.json.JSONObject

/*
 * Torrents (2.60): magnet links and .torrent files shared to Homelab go to the server's qBittorrent (/v1/torrents),
 * and the Downloads screen lists them with pause / resume / delete and a seeding switch.
 */

private val P get() = ThemeState.palette

/** What another app shared: a magnet link, or a .torrent file (name + bytes). Picked up by [TorrentAddScreen]. */
object TorrentShare {
    @Volatile var magnet: String? = null
    @Volatile var file: Pair<String, ByteArray>? = null
    @Volatile var files: List<Pair<String, ByteArray>> = emptyList()   // mass selection from the Files/app picker

    val MAGNET = Regex("magnet:\\?[^\\s\"'<>]+", RegexOption.IGNORE_CASE)

    /** Reads a shared/opened .torrent (content:// or file://); null when it isn't one. */
    fun readTorrent(ctx: Context, uri: Uri, type: String?): Pair<String, ByteArray>? = runCatching {
        var name = uri.lastPathSegment?.substringAfterLast('/') ?: "download.torrent"
        ctx.contentResolver.query(uri, null, null, null, null)?.use { c ->
            if (c.moveToFirst()) c.getColumnIndex(android.provider.OpenableColumns.DISPLAY_NAME).takeIf { it >= 0 }?.let { name = c.getString(it) ?: name }
        }
        if (type != "application/x-bittorrent" && !name.endsWith(".torrent", true)) return null
        val bytes = ctx.contentResolver.openInputStream(uri)?.use { it.readBytes() } ?: return null
        if (bytes.isEmpty() || bytes.size > 8 shl 20 || bytes[0] != 'd'.code.toByte()) return null   // bencoded dictionary
        name to bytes
    }.getOrNull()

    /** Read a whole multi-selection, keeping only real .torrent files (one bad pick never blocks the rest). */
    fun readTorrents(ctx: Context, uris: List<Uri>): List<Pair<String, ByteArray>> =
        uris.mapNotNull { readTorrent(ctx, it, null) }.distinctBy { it.first }
}

private val CATEGORIES = listOf("movies" to "Movies", "music" to "Music", "books" to "Books", "other" to "Other")

/** "Send to the server": choose the server and where it goes, then add it. */
@Composable
fun TorrentAddScreen(nav: NavHostController) {
    val servers by Repo.servers.collectAsState()
    val links by Repo.links.collectAsState()
    val r = rememberRunner()
    var s by remember { mutableStateOf(Focus.resolve(servers, links)) }
    val magnet = remember { TorrentShare.magnet }
    val file = remember { TorrentShare.file }
    val files = remember { TorrentShare.files }
    var cat by remember { mutableStateOf("movies") }
    var done by remember { mutableStateOf<String?>(null) }
    Column(Modifier.fillMaxSize()) {
        HlBackHeader("Send torrent", { nav.popBackStack() }, kicker = "Share // Downloads")
        Column(Modifier.verticalScroll(rememberScrollState()).padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Panel {
                PanelHead(when {
                    files.isNotEmpty() -> "${files.size} torrent files"
                    file != null -> "Torrent file"
                    else -> "Magnet link"
                }, null)
                Text(if (files.isNotEmpty()) files.joinToString(", ") { it.first }
                    else file?.first ?: magnetName(magnet.orEmpty()), fontSize = 13.sp, maxLines = 3, overflow = TextOverflow.Ellipsis)
            }
            if (magnet == null && file == null && files.isEmpty()) Hint("Nothing to send: share a magnet link or a .torrent file to Homelab.")
            if (servers.size > 1) { GroupLbl("Server"); ChipRow { servers.forEach { x -> HlChip(x.name, x.id == s?.id) { s = x } } } }
            GroupLbl("Put it in")
            ChipRow { CATEGORIES.forEach { (k, label) -> HlChip(label, cat == k) { cat = k } } }
            r.error?.let { ErrorFix(it) }
            done?.let { Text(it, color = Good, fontSize = 13.sp) }
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                HlButton(if (r.busy) "Sending…" else "Send to server", fill = true,
                    enabled = s != null && !r.busy && done == null && (magnet != null || file != null || files.isNotEmpty())) {
                    val sv = s ?: return@HlButton
                    r.run {
                        val body = JSONObject().put("category", cat)
                        if (files.isNotEmpty()) {
                            val arr = org.json.JSONArray()
                            files.forEach { (n, bytes) -> arr.put(JSONObject().put("filename", n)
                                .put("data", android.util.Base64.encodeToString(bytes, android.util.Base64.NO_WRAP))) }
                            body.put("torrents", arr)
                        } else if (file != null) {
                            body.put("torrent", android.util.Base64.encodeToString(file.second, android.util.Base64.NO_WRAP)).put("filename", file.first)
                        } else body.put("magnet", magnet)
                        val reply = Features.probe(sv.id, "torrents") { Repo.torrentAdd(sv.id, body) }
                        if (reply == null && !Features.has(sv.id, "torrents")) throw java.io.IOException("${sv.name} can't take torrents yet: update the Homelab server.")
                        TorrentShare.magnet = null; TorrentShare.file = null; TorrentShare.files = emptyList()
                        done = "Sent to ${sv.name}"
                    }
                }
                // 2026-12-09: or download it with the phone's own torrent client
                if (done == null && (magnet != null || file != null || files.isNotEmpty())) HlButton("Download on this phone") {
                    runCatching {
                        when {
                            files.isNotEmpty() -> files.forEach { (_, bytes) -> PhoneTorrents.addTorrent(nav.context, bytes) }
                            file != null -> PhoneTorrents.addTorrent(nav.context, file.second)
                            else -> PhoneTorrents.addMagnet(nav.context, magnet!!)
                        }
                    }.onSuccess {
                        TorrentShare.magnet = null; TorrentShare.file = null; TorrentShare.files = emptyList()
                        nav.navigate("phonetorrents") { popUpTo("torrentadd") { inclusive = true } }
                    }.onFailure { done = "Could not add it: ${it.message}" }
                }
                if (done != null && s != null) HlButton("Open Downloads") { nav.navigate("downloads/" + Uri.encode(s!!.id)) { popUpTo("torrentadd") { inclusive = true } } }
            }
        }
    }
}

private fun magnetName(m: String) = Regex("[?&]dn=([^&]+)").find(m)?.groupValues?.get(1)?.let { Uri.decode(it.replace('+', ' ')) } ?: m

private fun rate(b: Long) = if (b <= 0) "0" else rateLabel(b)

private fun eta(sec: Long) = when {
    sec <= 0 || sec >= 8_640_000 -> ""
    sec >= 3600 -> "${sec / 3600}h ${sec % 3600 / 60}m left"
    sec >= 60 -> "${sec / 60}m left"
    else -> "${sec}s left"
}

/** The server's torrents: progress, speed, pause/resume/delete, add more, and the seeding switch. */
@Composable
fun DownloadsScreen(id: String, nav: NavHostController) {
    // 2026-12-09: in phone-only mode the Torrents screen is the phone's own client
    if (PhoneOnly.isPhone(id)) { PhoneTorrentsScreen(nav); return }
    val ctx = LocalContext.current
    val r = rememberRunner()
    val confirm = rememberConfirm()
    var list by keptState<List<JSONObject>?>("Torrents.DownloadsScreen.list:$id", null)
    var settings by keptState<JSONObject?>("Torrents.DownloadsScreen.settings:$id", null)
    var missing by remember { mutableStateOf(false) }
    var tick by remember { mutableIntStateOf(0) }
    var adding by remember { mutableStateOf(false) }
    var notice by remember { mutableStateOf<String?>(null) }
    var deleting by remember { mutableStateOf<JSONObject?>(null) }
    var noVpnAsk by remember { mutableStateOf<JSONObject?>(null) }   // 2026-12-18 (F2): confirm before leaving the VPN
    var filter by remember { mutableStateOf("all") }
    var sorting by remember { mutableStateOf<JSONObject?>(null) }       // auto-sort (server 2.4.44): null = older server
    var showSorted by remember { mutableStateOf(false) }
    LaunchedEffect(id, tick) {
        while (true) {
            sorting = attempt { Features.probe(id, "dlsort") { Repo.downloads(id) } }.getOrNull() ?: sorting
            delay(15_000)
        }
    }
    LaunchedEffect(id, tick) {
        while (true) {
            attempt {
                val got = Features.probe(id, "torrents") { Repo.torrents(id) }
                if (got == null) { missing = true; return@LaunchedEffect }
                list = rowsIn(got, "torrents", "items", "t")
                if (settings == null) settings = runCatching { Repo.torrentSettings(id) }.getOrNull()
                r.error = null
            }.onFailure { r.error = friendlyError(it) }
            delay(3_000)
        }
    }
    // Mass upload: pick any number of .torrent files and add them all in one request.
    val pickFiles = rememberLauncherForActivityResult(ActivityResultContracts.OpenMultipleDocuments()) { uris ->
        if (uris.isEmpty()) return@rememberLauncherForActivityResult
        r.run {
            // a pick can come from a cloud drive: read it away from the screen's thread
            val found = kotlinx.coroutines.withContext(kotlinx.coroutines.Dispatchers.IO) { TorrentShare.readTorrents(ctx, uris) }
            if (found.isEmpty()) { r.error = "None of those are .torrent files"; return@run }
            val arr = org.json.JSONArray()
            found.forEach { (n, bytes) -> arr.put(JSONObject().put("filename", n)
                .put("data", android.util.Base64.encodeToString(bytes, android.util.Base64.NO_WRAP))) }
            val reply = Repo.torrentAdd(id, JSONObject().put("torrents", arr).put("category", "other"))
            val added = reply?.optInt("added", found.size) ?: found.size
            notice = "Added $added torrent${if (added == 1) "" else "s"}${if (found.size > added) " (${found.size - added} skipped)" else ""}"
            if (found.size < uris.size) r.error = "${uris.size - found.size} file(s) weren't .torrent files and were skipped"
            tick++
        }
    }
    if (adding) {
        var link by remember { mutableStateOf("") }
        var cat by remember { mutableStateOf("movies") }
        AlertDialog(onDismissRequest = { adding = false }, title = { Text("Add a magnet link") },
            text = {
                Column {
                    OutlinedTextField(link, { link = it.trim() }, label = { Text("magnet:?xt=… or a link to a .torrent") }, modifier = Modifier.fillMaxWidth())
                    ChipRow { CATEGORIES.forEach { (k, label) -> HlChip(label, cat == k) { cat = k } } }
                }
            },
            confirmButton = {
                TextButton(enabled = link.startsWith("magnet:", true) || link.startsWith("http"), onClick = {
                    adding = false
                    r.run { Repo.torrentAdd(id, JSONObject().put(if (link.startsWith("magnet:", true)) "magnet" else "url", link).put("category", cat)); tick++ }
                }) { Text("Add") }
            },
            dismissButton = { TextButton(onClick = { adding = false }) { Text("Cancel") } })
    }
    noVpnAsk?.let { t ->
        AlertDialog(onDismissRequest = { noVpnAsk = null }, title = { Text("Download without the VPN?") },
            text = { Text("“${t.optString("name")}” moves to the second qBittorrent, which uses your home internet directly: " +
                "other people in this torrent see your home address. It usually helps a stuck download find more peers. " +
                "What's already downloaded is kept. You can move it back any time.") },
            confirmButton = { TextButton({ val h = hashOf(t); noVpnAsk = null
                r.run { Repo.torrentVerb(id, h, "novpn"); notice = "Moved off the VPN"; tick++ } }) { Text("Move it") } },
            dismissButton = { TextButton({ noVpnAsk = null }) { Text("Cancel") } })
    }
    deleting?.let { t ->
        var files by remember { mutableStateOf(false) }
        AlertDialog(onDismissRequest = { deleting = null }, title = { Text("Remove ${t.optString("name")}?") },
            text = {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Checkbox(files, { files = it }); Text("Also delete the downloaded files")
                }
            },
            confirmButton = {
                TextButton(onClick = {
                    deleting = null
                    r.run { Repo.torrentDelete(id, hashOf(t), files); tick++ }
                }) { Text("Remove", color = Bad) }
            },
            dismissButton = { TextButton(onClick = { deleting = null }) { Text("Cancel") } })
    }
    Column(Modifier.fillMaxSize()) {
        HlBackHeader("Downloads", { nav.popBackStack() }, kicker = "Server // Downloads") {
            TextButton(onClick = { nav.navigate("phonetorrents") }) { Text("On this phone") }
        }
        if (missing) {
            Column(Modifier.padding(16.dp)) {
                Panel { PanelHead("Needs a server update", null); Text("This server doesn't have torrent downloads yet (qBittorrent behind the Homelab server).", fontSize = 13.sp) }
            }
            return@Column
        }
        // Owner requested revert 2026-11-22: the menus stay fixed above the list again, and only
        // the torrent rows scroll. This is the layout used before the 3.05 whole-page scroll change.
        // 2026-11-23 (owner: "more area for viewing"): the settings, sorting, add buttons and filters slide away
        // while you scroll the torrent list, and come back on the way up.
        var editLimits by remember { mutableStateOf(false) }
        val allRows = list.orEmpty()
        val activeCount = allRows.count { isActiveTorrent(it) }
        val queuedCount = allRows.count { isQueuedTorrent(it) }
        val shown = allRows.filter { downloadsVisible(filter, it) }
        CollapsingTop(Modifier.weight(1f), top = {
        Column(Modifier.padding(horizontal = 16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            settings?.let { st ->
                val seeding = st.optBoolean("seeding", true)
                SwitchRow("Seeding", if (seeding) "Finished downloads keep sharing" else "Finished downloads stop sharing", seeding) { on ->
                    r.run { settings = Repo.torrentSettingsSet(id, JSONObject().put("seeding", on)) ?: JSONObject(st.toString()).put("seeding", on) }
                }
                // 2026-11-23 (owner): editable seeding speed and how many torrents seed back at once
                if (seeding) {
                    val up = st.optInt("up_limit_kib")
                    val ratio = st.optDouble("ratio_limit", 0.0).takeIf { !st.isNull("ratio_limit") && it > 0 }
                    ListRow("Seeding limits", listOfNotNull(if (up > 0) "upload ${up} KiB/s" else "upload unlimited",
                        "${st.optInt("max_active_uploads")} seeding at once", ratio?.let { "stop at ratio %.1f".format(it) }).joinToString(" · "),
                        onClick = { editLimits = true })
                }
                if (editLimits) SeedLimitsDialog(st, onClose = { editLimits = false }) { body ->
                    editLimits = false
                    r.run { settings = Repo.torrentSettingsSet(id, body) }
                }
                // 2026-11-22: full speed only at night (01:00-08:00); during the day downloads crawl at 1 KiB/s
                val night = st.optBoolean("night_only")
                SwitchRow("Download only at night", if (night) "Full speed ${st.optInt("night_from", 1)}:00-${st.optInt("night_to", 8)}:00, almost paused by day"
                    else "Downloads run all day", night) { on ->
                    r.run { settings = Repo.torrentSettingsSet(id, JSONObject().put("night_only", on).put("night_from", 1).put("night_to", 8)) }
                }
            }
            sorting?.let { so ->
                val recs = so.optJSONArray("items").objects()
                val unsure = recs.filter { it.optString("state") == "unsure" || it.optString("state") == "error" }
                SwitchRow("Sort finished downloads into the library", "Movies, Music, Books, Games - linked, so seeding goes on",
                    so.optBoolean("enabled")) { on -> r.run { Repo.downloadsSettings(id, on); sorting = Repo.downloads(id) } }
                // 2026-12-17: only the first two "Couldn't sort" cards, the rest behind "Show N more" (they filled the screen)
                var allUnsure by remember { mutableStateOf(false) }
                if (unsure.size > 2) ListRow((if (allUnsure) "▾ " else "▸ ") + "${unsure.size} downloads couldn't be sorted",
                    if (allUnsure) "Show fewer" else "Show ${unsure.size - 2} more", onClick = { allUnsure = !allUnsure })
                (if (allUnsure) unsure else unsure.take(2)).forEach { u ->
                    AlertStrip("⚠ Couldn't sort", u.optString("name") + (u.optString("why").takeIf { it.isNotBlank() }?.let { ": $it" } ?: ""), content = {
                        Row(Modifier.padding(top = 6.dp).sideScroll(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                            // 2026-11-26: a season pack (e.g. "Lost in Space (2018) S01-S03 REPACK") used to
                            // offer only movie/music/book. It belongs in Videos/TV Shows, Season NN.
                            HlButton("Move to series", small = true) { r.run { Repo.downloadSort(id, u.optString("hash"), "series"); sorting = Repo.downloads(id) } }
                            listOf("game" to "Game", "movie" to "Movie", "music" to "Music", "book" to "Book").forEach { (k, label) ->
                                HlButton("Sort as $label", small = true) { r.run { Repo.downloadSort(id, u.optString("hash"), k); sorting = Repo.downloads(id) } }
                            }
                            HlButton("Leave it", small = true) { r.run { Repo.downloadIgnore(id, u.optString("hash")); sorting = Repo.downloads(id) } }
                        }
                    })
                }
                val done = recs.filter { it.optString("state") == "sorted" || it.optString("state") == "in_library" }
                if (done.isNotEmpty()) ListRow((if (showSorted) "▾ " else "▸ ") + "Filed into the library (${done.size})", null, onClick = { showSorted = !showSorted })
                if (showSorted) done.take(30).forEach { d ->
                    ListRow(d.optString("name"), listOf(d.optString("kind"), d.optString("dest").substringAfterLast("/home/").ifBlank { d.optString("state") })
                        .filter { it.isNotBlank() }.joinToString(" · "))
                }
                HlButton("Sort now", small = true) { r.run { Repo.downloadsRun(id); sorting = Repo.downloads(id) } }
            }
            Row(Modifier.padding(vertical = 6.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                HlButton("Add magnet", fill = true) { adding = true }
                HlButton("Add .torrent files") { pickFiles.launch(arrayOf("application/x-bittorrent", "application/octet-stream", "*/*")) }
                HlButton("Files") { nav.navigate("files/" + Uri.encode(id)) }
            }
            ChipRow {
                listOf("all" to "All ${allRows.size}", "active" to "Active ${activeCount}",
                    "queued" to "Waiting ${queuedCount}", "done" to "Done", "paused" to "Paused").forEach { (k, label) -> HlChip(label, filter == k) { filter = k } }
            }
            if (filter == "active") {
                when {
                    activeCount == 0 && queuedCount > 0 -> Text(
                        "Nothing is transferring right now - $queuedCount torrents are queued waiting for a slot. Check the Waiting tab.",
                        color = P.mute, fontSize = 12.sp)
                    activeCount > 0 && shown.none { it.optLong("dlspeed", it.optLong("down", 0L)) > 0 } -> Text(
                        "No bytes are moving right now. Active torrents are waiting on peers or metadata; $queuedCount more are queued.",
                        color = P.mute, fontSize = 12.sp)
                }
            }
            notice?.let { Text(it, color = Good, fontSize = 12.sp) }
            r.error?.let { Text(friendlyError(Exception(it)), color = Bad, fontSize = 12.sp) }
        }
            Spacer(Modifier.height(4.dp))
        }, content = {
        LazyColumn(Modifier.fillMaxSize().padding(horizontal = 16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            if (list == null) item { Skeleton() }
            else if (shown.isEmpty()) item { EmptyArt(EmptyKind.BOX, "No torrents here", "Share a magnet link or a .torrent file to Homelab, or add one above.") }
            itemsSafe(shown, key = { hashOf(it) }) { t ->
                val p = progressOf(t)
                val paused = isPaused(t)
                // 2026-12-06 (owner pick "downloads as rings"): Glass orbit shows a progress ring with the percent beside the name;
                // swipe right = pause/resume
                SwipeRow(right = (if (paused) "Resume" else "Pause") to { r.run { Repo.torrentVerb(id, hashOf(t), if (paused) "resume" else "pause"); tick++ } }, left = null) {
                Panel {
                    if (P.glass) Row(verticalAlignment = Alignment.CenterVertically) {
                        Box(contentAlignment = Alignment.Center) {
                            ProgressRing(p.coerceAtLeast(.01f), size = 40.dp)
                            Text("${(p * 100).toInt()}", fontSize = 10.sp, color = Color.White)
                        }
                        Spacer(Modifier.width(10.dp))
                        Column(Modifier.weight(1f)) { PanelHead(t.optString("name"), stateLabel(t), when { paused -> P.mute; p >= 1f -> Good; else -> P.acc }, small = true) }
                    } else {
                        PanelHead(t.optString("name"), stateLabel(t), when { paused -> P.mute; p >= 1f -> Good; else -> P.acc }, small = true)
                        HlProgress(p)
                    }
                    Spacer(Modifier.height(4.dp))
                    val size = t.optLong("size", t.optLong("total_size"))
                    Lbl(listOf("${(p * 100).toInt()}%", if (size > 0) bytesLabel(size) else "",
                        "↓ ${rate(t.optLong("dlspeed", t.optLong("down")))}", "↑ ${rate(t.optLong("upspeed", t.optLong("up")))}",
                        eta(t.optLong("eta")), t.optString("category")).filter { it.isNotBlank() }.joinToString(" · "), mono = true)
                    Spacer(Modifier.height(6.dp))
                    Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        if (paused) HlButton("Resume", small = true, fill = true) { r.run { Repo.torrentVerb(id, hashOf(t), "resume"); tick++ } }
                        else HlButton("Pause", small = true) { r.run { Repo.torrentVerb(id, hashOf(t), "pause"); tick++ } }
                        HlButton("Remove", small = true, color = Bad) { deleting = t }
                        // 2026-12-18 (owner picks E4 queue order, I3 better copy, F2 per-torrent VPN): one "More" menu
                        Box {
                            var more by remember { mutableStateOf(false) }
                            HlButton("More", small = true) { more = true }
                            androidx.compose.material3.DropdownMenu(more, { more = false }) {
                                val item = @Composable { label: String, act: () -> Unit ->
                                    androidx.compose.material3.DropdownMenuItem(text = { Text(label) }, onClick = { more = false; act() })
                                }
                                if (p < 1f) {
                                    item("Move to the top of the queue") { r.run { Repo.torrentVerb(id, hashOf(t), "top"); notice = "Moved to the top"; tick++ } }
                                    item("Move up") { r.run { Repo.torrentVerb(id, hashOf(t), "up"); tick++ } }
                                    item("Move down") { r.run { Repo.torrentVerb(id, hashOf(t), "down"); tick++ } }
                                    item("Move to the bottom") { r.run { Repo.torrentVerb(id, hashOf(t), "bottom"); tick++ } }
                                    item("Find a better copy") {
                                        r.run {
                                            val res = Repo.torrentVerb(id, hashOf(t), "better")
                                            notice = res?.optString("result").orEmpty().ifBlank { "Looked for a better copy" }.replace('_', ' ')
                                            tick++
                                        }
                                    }
                                }
                                if (t.optBoolean("vpn", true)) item("Download without the VPN…") { noVpnAsk = t }
                                else item("Back to the VPN") { r.run { Repo.torrentVerb(id, hashOf(t), "vpn"); notice = "Back on the VPN"; tick++ } }
                            }
                        }
                    }
                    if (!t.optBoolean("vpn", true)) Text("No VPN · uses the home connection", color = Warn, fontSize = 11.sp)
                }
                }
            }
            item { Spacer(Modifier.height(16.dp)) }
        }
        })
    }
}

private fun hashOf(t: JSONObject) = t.optString("hash").ifBlank { t.optString("id") }
private fun progressOf(t: JSONObject) = t.optDouble("progress", 0.0).toFloat().let { if (it > 1.001f) it / 100f else it }.coerceIn(0f, 1f)
private fun isPaused(t: JSONObject) = t.optBoolean("paused") || t.optString("state").let { it.startsWith("paused", true) || it.startsWith("stopped", true) }

// Owner 2026-11-27: a queued torrent is waiting for a qBittorrent slot. It must not be
// presented as "Downloading" or mixed into the active page.
// 2026-12-07 (owner screenshot: finished films at 100 % listed as "Waiting for a slot"): qBittorrent's queuedUP means
// "downloaded, waiting its turn to share". That is Done, not waiting - only unfinished queued torrents wait.
internal fun isQueuedTorrent(t: JSONObject) = t.optString("state").startsWith("queued", true) && progressOf(t) < 1f

internal fun isActiveTorrent(t: JSONObject): Boolean {
    if (isPaused(t) || isQueuedTorrent(t) || progressOf(t) >= 1f) return false
    val st = t.optString("state")
    if (st.contains("error", true) || st.contains("missing", true) || st.equals("seeding", true)) return false
    val active = setOf("downloading", "forcedDL", "metaDL", "checkingDL", "stalledDL", "allocating")
    val speed = t.optLong("dlspeed", t.optLong("down", 0L))
    return st in active || speed > 0
}

internal fun downloadsVisible(filter: String, t: JSONObject): Boolean = when (filter) {
    "active" -> isActiveTorrent(t)
    "queued" -> isQueuedTorrent(t)
    "done" -> progressOf(t) >= 1f
    "paused" -> isPaused(t)
    else -> true
}

private fun stateLabel(t: JSONObject): String {
    val st = t.optString("state")
    return when {
        isPaused(t) -> "Paused"
        isQueuedTorrent(t) -> "Waiting for a slot"
        st.contains("error", true) -> "Error"
        st.startsWith("queued", true) -> "Done · waiting to share"
        st.contains("up", true) || st == "seeding" -> "Seeding"
        progressOf(t) >= 1f -> "Done"
        st.contains("stalled", true) -> if (progressOf(t) >= 0.9f) "Stalled · nobody shares the last part" else "Stalled · no one sharing"
        st.contains("meta", true) -> "Finding the file's details"
        else -> "Downloading"
    }
}


/** Seeding limits (owner request 2026-11-23): upload speed, how many torrents seed at once, download slots, and an
 *  optional "stop sharing after N times the size". Empty or 0 speed = no limit. */
@Composable
private fun SeedLimitsDialog(st: JSONObject, onClose: () -> Unit, onSave: (JSONObject) -> Unit) {
    var up by remember { mutableStateOf(st.optInt("up_limit_kib").takeIf { it > 0 }?.toString().orEmpty()) }
    var seeds by remember { mutableStateOf(st.optInt("max_active_uploads", 3).toString()) }
    var dls by remember { mutableStateOf(st.optInt("max_active_downloads", 3).toString()) }
    var ratio by remember { mutableStateOf(if (st.isNull("ratio_limit")) "" else st.optDouble("ratio_limit").takeIf { it > 0 }?.toString().orEmpty()) }
    val num = androidx.compose.foundation.text.KeyboardOptions(keyboardType = androidx.compose.ui.text.input.KeyboardType.Number)
    androidx.compose.material3.AlertDialog(onDismissRequest = onClose, title = { Text("Seeding limits") }, text = {
        Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
            androidx.compose.material3.OutlinedTextField(up, { up = it.filter(Char::isDigit) }, singleLine = true, keyboardOptions = num,
                label = { Text("Upload speed, KiB/s (empty = no limit)") })
            androidx.compose.material3.OutlinedTextField(seeds, { seeds = it.filter(Char::isDigit) }, singleLine = true, keyboardOptions = num,
                label = { Text("Torrents seeding at once") })
            androidx.compose.material3.OutlinedTextField(dls, { dls = it.filter(Char::isDigit) }, singleLine = true, keyboardOptions = num,
                label = { Text("Torrents downloading at once") })
            androidx.compose.material3.OutlinedTextField(ratio, { ratio = it.filter { c -> c.isDigit() || c == '.' } }, singleLine = true,
                keyboardOptions = androidx.compose.foundation.text.KeyboardOptions(keyboardType = androidx.compose.ui.text.input.KeyboardType.Decimal),
                label = { Text("Stop after sharing N × the size (empty = never)") })
            Lbl("1 MB/s is about 1000 KiB/s. Seeding fewer torrents at once gives each one more of the upload speed.")
        }
    }, confirmButton = {
        TextButton(onClick = {
            onSave(JSONObject().put("up_limit_kib", up.toIntOrNull() ?: 0)
                .put("max_active_uploads", (seeds.toIntOrNull() ?: 3).coerceIn(1, 200))
                .put("max_active_downloads", (dls.toIntOrNull() ?: 3).coerceIn(1, 200))
                .put("ratio_limit", ratio.toDoubleOrNull()?.takeIf { it > 0 } ?: JSONObject.NULL))
        }) { Text("Save") }
    }, dismissButton = { TextButton(onClick = onClose) { Text("Cancel") } })
}
