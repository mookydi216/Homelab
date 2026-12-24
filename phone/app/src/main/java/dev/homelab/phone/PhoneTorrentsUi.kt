package dev.homelab.phone

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.OutlinedTextField
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/** Torrents › On this phone (2026-12-09): search, add (magnet / .torrent), and the phone's own downloads. */
@Composable
fun PhoneTorrentsScreen(nav: NavHostController, embedded: Boolean = false) {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    val confirm = rememberConfirm()
    val tick by PhoneTorrents.changes.collectAsState()
    var now by remember { mutableStateOf(0) }
    LaunchedEffect(Unit) { while (true) { delay(1_000); now++ } }   // live speeds
    val jobs = remember(tick, now) { PhoneTorrents.jobs(ctx) }
    var q by remember { mutableStateOf("") }
    var kind by remember { mutableStateOf("anime") }
    var hits by remember { mutableStateOf<List<PhoneTorrents.Hit>>(emptyList()) }
    var searching by remember { mutableStateOf(false) }
    var msg by remember { mutableStateOf<String?>(null) }
    var magnet by remember { mutableStateOf("") }
    val pick = androidx.activity.compose.rememberLauncherForActivityResult(
        androidx.activity.result.contract.ActivityResultContracts.OpenDocument()) { uri ->
        if (uri != null) scope.launch {
            msg = withContext(Dispatchers.IO) {
                runCatching {
                    val b = ctx.contentResolver.openInputStream(uri)!!.use { it.readBytes() }
                    "Added: " + PhoneTorrents.addTorrent(ctx, b).name
                }.getOrElse { "Could not open that file: ${it.message}" }
            }
        }
    }
    fun search() {
        if (q.isBlank()) return
        searching = true; msg = null
        scope.launch {
            runCatching { PhoneTorrents.search(q, kind) }
                .onSuccess { hits = it; if (it.isEmpty()) msg = "Nothing found for “$q”." }
                .onFailure { msg = "Search failed: ${it.message}" }
            searching = false
        }
    }
    Column(Modifier.fillMaxSize()) {
        if (!embedded) HlBackHeader("Torrents on this phone", { nav.popBackStack() }, kicker = "Downloads // This phone")
        LazyColumn(Modifier.fillMaxSize(), contentPadding = PaddingValues(16.dp, 4.dp, 16.dp, 24.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            item(key = "search") {
                Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    Lbl("Downloads straight to this phone over its own internet. Files go to Files › This phone › Torrents.")
                    // 2026-12-17 (phone-only pick 1): separate switches; Wi-Fi only is on by default
                    var wifi by remember { mutableStateOf(PhoneTorrents.wifiOnly(ctx)) }
                    var charging by remember { mutableStateOf(PhoneTorrents.chargingOnly(ctx)) }
                    var limit by remember { mutableStateOf(PhoneTorrents.limitKb(ctx)) }
                    SwitchRow("Only on Wi-Fi", "No mobile data for torrents.", wifi) { wifi = it; PhoneTorrents.setWifiOnly(ctx, it) }
                    SwitchRow("Only while charging", null, charging) { charging = it; PhoneTorrents.setChargingOnly(ctx, it) }
                    ChipRow {
                        listOf(0 to "No speed limit", 512 to "512 KB/s", 2048 to "2 MB/s", 5120 to "5 MB/s").forEach { (kb, l) ->
                            HlChip(l, limit == kb) { limit = kb; PhoneTorrents.setLimitKb(ctx, kb) }
                        }
                    }
                    PhoneTorrents.waitReason(ctx)?.takeIf { jobs.isNotEmpty() }?.let { Lbl("$it · they start by themselves.", color = Warn) }
                    SearchField(q, { q = it }, singleLine = true, modifier = Modifier.fillMaxWidth(),
                        placeholder = { Text("Search anime, manga, films, series…") },
                        keyboardActions = androidx.compose.foundation.text.KeyboardActions(onSearch = { search() }),
                        keyboardOptions = androidx.compose.foundation.text.KeyboardOptions(imeAction = androidx.compose.ui.text.input.ImeAction.Search))
                    ChipRow {
                        listOf("anime" to "Anime", "manga" to "Manga", "films" to "Films", "series" to "Series", "all" to "Everything").forEach { (k, l) ->
                            HlChip(l, kind == k) { kind = k; if (q.isNotBlank()) search() }
                        }
                    }
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
                        HlButton(if (searching) "Searching…" else "Search", small = true, fill = true, enabled = !searching && q.isNotBlank()) { search() }
                        HlButton("Open .torrent file", small = true) { pick.launch(arrayOf("application/x-bittorrent", "application/octet-stream", "*/*")) }
                    }
                    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        OutlinedTextField(magnet, { magnet = it }, singleLine = true, modifier = Modifier.weight(1f),
                            placeholder = { Text("Paste a magnet link") })
                        HlButton("Add", small = true, enabled = magnet.startsWith("magnet:", true)) {
                            msg = runCatching { "Added: " + PhoneTorrents.addMagnet(ctx, magnet).name }.getOrElse { it.message }
                            magnet = ""
                        }
                    }
                    msg?.let { Text(it, fontSize = 12.sp, color = ThemeState.palette.acc) }
                }
            }
            if (hits.isNotEmpty()) item(key = "hits-h") { GroupLbl("Results · ${hits.size}") }
            items(hits.take(60), key = { "h" + it.magnet.hashCode() }) { h ->
                Panel {
                    Text(h.name, fontSize = 13.sp, maxLines = 3, overflow = TextOverflow.Ellipsis)
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Lbl("${bytesLabel(h.size)} · ${h.seeders} seeding · ${h.leechers} getting · ${h.source}", mono = true,
                            modifier = Modifier.weight(1f))
                        HlButton("Download", small = true, fill = true) {
                            msg = runCatching { "Downloading: " + PhoneTorrents.addMagnet(ctx, h.magnet, kind).name }.getOrElse { it.message }
                        }
                    }
                }
            }
            item(key = "jobs-h") {
                val down = jobs.sumOf { it.rateDown }; val up = jobs.sumOf { it.rateUp }
                GroupLbl(if (jobs.isEmpty()) "On this phone · nothing yet" else "On this phone · ${jobs.size} · ↓ ${bytesLabel(down)}/s ↑ ${bytesLabel(up)}/s")
            }
            items(jobs, key = { "j" + it.hex }) { j ->
                Panel {
                    Text(j.name, fontSize = 14.sp, fontWeight = FontWeight.SemiBold, maxLines = 2, overflow = TextOverflow.Ellipsis)
                    val m = j.meta
                    Lbl(listOfNotNull(
                        if (j.paused) "paused" else j.status,
                        m?.let { "${bytesLabel(j.haveBytes)} of ${bytesLabel(it.total)}" },
                        "${(j.progress * 100).toInt()}%",
                        if (!j.paused) "↓ ${bytesLabel(j.rateDown)}/s ↑ ${bytesLabel(j.rateUp)}/s" else null,
                        "${j.peers.size} peer(s)",
                        j.error.takeIf { it.isNotBlank() && j.peers.isEmpty() }).joinToString(" · "), mono = true)
                    HlProgress(j.progress)
                    Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        if (!j.done) HlButton(if (j.paused) "Resume" else "Pause", small = true) { PhoneTorrents.pause(ctx, j.hex, !j.paused) }
                        else HlButton(if (j.paused) "Seed again" else "Stop seeding", small = true) { PhoneTorrents.pause(ctx, j.hex, !j.paused) }
                        HlButton("Remove", small = true, color = Bad) {
                            confirm.ask("Remove “${j.name.take(50)}”? The downloaded files stay unless you also delete them.") {
                                PhoneTorrents.remove(ctx, j.hex, deleteFiles = false)
                            }
                        }
                        HlButton("Remove + files", small = true, color = Bad) {
                            confirm.ask("Remove “${j.name.take(50)}” and delete its files from this phone?") {
                                PhoneTorrents.remove(ctx, j.hex, deleteFiles = true)
                            }
                        }
                    }
                }
            }
        }
    }
}
