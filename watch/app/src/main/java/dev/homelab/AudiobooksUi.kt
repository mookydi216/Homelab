package dev.homelab

import android.content.Context
import android.content.Intent
import android.provider.Settings
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.wear.compose.foundation.lazy.items
import androidx.wear.compose.material.Chip
import androidx.wear.compose.material.ChipDefaults
import androidx.wear.compose.material.CompactChip
import androidx.wear.compose.material.ListHeader
import androidx.wear.compose.material.Text
import kotlinx.coroutines.launch
import org.json.JSONObject

private fun roomLabel(bytes: Long): String =
    if (bytes >= 1_000_000_000) "%.1f GB".format(bytes / 1_000_000_000.0) else sizeLabel(bytes)

/** Watch search: every typed word must appear in the readable title. Empty query shows everything. */
internal fun audiobookMatches(title: String, query: String): Boolean {
    val q = query.trim().lowercase()
    if (q.isEmpty()) return true
    val t = BookName.clean(title).lowercase()
    return q.split(Regex("\\s+")).all { t.contains(it) }
}

private fun openBluetooth(ctx: Context) {
    runCatching { ctx.startActivity(Intent(Settings.ACTION_BLUETOOTH_SETTINGS).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) }
}

/**
 * Audiobooks on the watch (owner request, 2026-11-11: "make sure i can dowload some audiobooks to
 * the watch"): what is playing, what is already on the watch, and what the server has to download.
 * The first two work with no server in reach - see Audiobooks.kt.
 */
@Composable
fun AudiobooksScreen(id: String) {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    val shelf by Shelf.books.collectAsState()
    val fetch by Shelf.fetch.collectAsState()
    val waiting by Shelf.waiting.collectAsState()
    val error by Shelf.error.collectAsState()
    val now by Player.now.collectAsState()
    var remote by remember { mutableStateOf<List<JSONObject>?>(null) }
    var remoteError by remember { mutableStateOf<String?>(null) }
    var loading by remember { mutableStateOf(false) }
    var open by remember { mutableStateOf<String?>(null) }
    var volume by remember { mutableIntStateOf(Player.volume()) }
    var output by remember { mutableStateOf(Player.output()) }
    var free by remember { mutableLongStateOf(Shelf.free()) }
    var placeMsg by remember { mutableStateOf<String?>(null) }
    var syncing by remember { mutableStateOf(false) }
    var query by remember { mutableStateOf("") }
    var searching by remember { mutableStateOf(false) }

    fun load(refresh: Boolean) {
        if (loading) return
        loading = true
        scope.launch {
            runCatching { Repo.audiobooks(id, refresh) }
                .onSuccess {
                    remote = it
                    remoteError = null
                }
                .onFailure { remoteError = it.message ?: "Can't reach the server" }
            loading = false
        }
    }
    LaunchedEffect(id) { load(false) }
    LaunchedEffect(Unit) {
        while (true) {
            output = Player.output()
            volume = Player.volume()
            free = Shelf.free()
            Repo.pause(3_000)
        }
    }

    // Worked out only when the lists or the search change: `now` redraws this screen every second while a book plays.
    val filter = if (searching) query else ""
    val mine = remember(shelf, filter) { shelf.filter { audiobookMatches(it.title, filter) }.sortedBy { it.title.lowercase() } }
    val rest = remember(remote, shelf, filter, id) {
        val have = shelf.map { it.key }.toSet()
        remote.orEmpty().filter { Shelf.key(id, it.optString("id")) !in have && audiobookMatches(it.optString("title"), filter) }
            .sortedBy { BookName.clean(it.optString("title")).lowercase() }
    }

    Screen {
        item { ListHeader { Text("Audiobooks") } }
        error?.let { e -> item(key = "error") { Notice(e) { Shelf.error.value = null } } }

        // ------------------------------------------------------------------ search (owner 2026-11-26)
        item(key = "search-toggle") {
            CompactChip(
                onClick = { searching = !searching; if (!searching) query = "" },
                label = { Text(if (searching) "✕ Close search" else "🔎 Search audiobooks") },
                colors = ChipDefaults.secondaryChipColors(),
                modifier = Modifier.fillMaxWidth(),
            )
        }
        if (searching) {
            item(key = "search-input") {
                Column(Modifier.fillMaxWidth().background(Color(0xFF2A2A2A)).padding(10.dp)) {
                    BasicTextField(
                        value = query,
                        onValueChange = { query = it },
                        textStyle = TextStyle(color = Color.White, fontSize = 13.sp),
                        singleLine = true,
                        modifier = Modifier.fillMaxWidth(),
                    )
                    Text(if (query.isBlank()) "Type a title or author" else "Showing matches for “${query.trim()}”",
                        fontSize = 11.sp, color = Dim)
                }
            }
            item(key = "search-clear") {
                CompactChip(onClick = { query = "" }, label = { Text("Clear search") },
                    colors = ChipDefaults.secondaryChipColors(), modifier = Modifier.fillMaxWidth())
            }
        }

        // ------------------------------------------------------------------ playing now
        now?.let { n ->
            item(key = "now-title") {
                Column(Modifier.fillMaxWidth(), horizontalAlignment = Alignment.CenterHorizontally) {
                    Text(BookName.clean(n.title), fontSize = 13.sp, fontWeight = FontWeight.Bold, textAlign = TextAlign.Center, maxLines = 2, overflow = TextOverflow.Ellipsis)
                    Text(
                        if (!n.ready) "Opening…" else clockLabel(n.posMs) + (if (n.durMs > 0) " / " + clockLabel(n.durMs) else ""),
                        fontSize = 12.sp, color = Dim, textAlign = TextAlign.Center,
                    )
                }
            }
            item(key = "now-play") {
                Chip(
                    onClick = { Player.toggle() },
                    label = { Text(if (n.playing) "⏸ Pause" else "▶ Play") },
                    colors = ChipDefaults.primaryChipColors(backgroundColor = Teal, contentColor = OnTeal),
                    modifier = Modifier.fillMaxWidth(),
                )
            }
            item(key = "now-skip") {
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    CompactChip(onClick = { Player.seekBy(-30_000) }, label = { Text("−30 s") }, colors = ChipDefaults.secondaryChipColors(), modifier = Modifier.weight(1f))
                    CompactChip(onClick = { Player.seekBy(30_000) }, label = { Text("+30 s") }, colors = ChipDefaults.secondaryChipColors(), modifier = Modifier.weight(1f))
                }
            }
            item(key = "now-jump") {
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    CompactChip(onClick = { Player.seekBy(-300_000) }, label = { Text("−5 min") }, colors = ChipDefaults.secondaryChipColors(), modifier = Modifier.weight(1f))
                    CompactChip(onClick = { Player.seekBy(300_000) }, label = { Text("+5 min") }, colors = ChipDefaults.secondaryChipColors(), modifier = Modifier.weight(1f))
                }
            }
            item(key = "now-speed") {
                val sp by Player.speed.collectAsState()
                val sl by Player.sleepAt.collectAsState()
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    // tap to step through the speeds / the sleep times
                    CompactChip(onClick = { val all = listOf(1f, 1.25f, 1.5f, 1.75f, 2f, 0.8f); Player.setSpeed(all[(all.indexOf(sp) + 1).mod(all.size)]) },
                        label = { Text("${sp}×") }, colors = ChipDefaults.secondaryChipColors(), modifier = Modifier.weight(1f))
                    CompactChip(onClick = {
                        val left = if (sl > 0) ((sl - System.currentTimeMillis()) / 60_000 + 1).toInt() else 0
                        Player.setSleep(when { left <= 0 -> 15; left <= 15 -> 30; left <= 30 -> 60; else -> 0 })
                    }, label = { Text(if (sl > 0) "⏱ ${(sl - System.currentTimeMillis()) / 60_000 + 1} min" else "⏱ Sleep") },
                        colors = ChipDefaults.secondaryChipColors(), modifier = Modifier.weight(1f))
                }
            }
            item(key = "now-volume") {
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(6.dp), verticalAlignment = Alignment.CenterVertically) {
                    CompactChip(onClick = { volume = Player.volume(-1) }, label = { Text("Vol −") }, colors = ChipDefaults.secondaryChipColors(), modifier = Modifier.weight(1f))
                    Text("$volume%", fontSize = 12.sp, color = Dim)
                    CompactChip(onClick = { volume = Player.volume(1) }, label = { Text("Vol +") }, colors = ChipDefaults.secondaryChipColors(), modifier = Modifier.weight(1f))
                }
            }
            if (output != "headphones") {
                item(key = "now-output") {
                    Notice(
                        if (output == "speaker") "Playing on the watch speaker · tap to connect headphones"
                        else "No headphones connected · tap to connect some",
                        WarnTint,
                    ) { openBluetooth(ctx) }
                }
            }
            item(key = "now-stop") {
                Chip(
                    onClick = { Player.stop() },
                    label = { Text("⏹ Stop") },
                    secondaryLabel = { Text("Your place is kept") },
                    colors = ChipDefaults.secondaryChipColors(),
                    modifier = Modifier.fillMaxWidth(),
                )
            }
        }

        // ------------------------------------------------------------------ on this watch
        if (searching && mine.isEmpty()) item(key = "mine-none") {
            Text("No downloaded book matches that search", fontSize = 11.sp, color = Dim)
        }
        if (mine.isNotEmpty()) item(key = "mine-head") { Text("On this watch", fontSize = 12.sp, color = Dim) }
        if (mine.isNotEmpty()) item(key = "place-sync") {
            Chip(
                onClick = {
                    if (!PlaceSync.canPush()) {
                        placeMsg = "Connect to Wi-Fi to send your places"
                    } else {
                        syncing = true
                        scope.launch {
                            val n = runCatching { PlaceSync.pushAll() }.getOrDefault(0)
                            placeMsg = if (n > 0) "Sent $n place${if (n == 1) "" else "s"} to the server" else "Every place is already up to date"
                            syncing = false
                        }
                    }
                },
                label = { Text(if (syncing) "Syncing…" else "↥ Sync places to server") },
                secondaryLabel = { Text(placeMsg ?: if (PlaceSync.canPush()) "All stored books · Wi-Fi" else "Connect to Wi-Fi to sync") },
                colors = ChipDefaults.secondaryChipColors(),
                modifier = Modifier.fillMaxWidth(),
            )
        }
        items(mine, key = { "l" + it.key }) { b ->
            val fetching = fetch?.takeIf { it.key == b.key }
            val queued = b.key in waiting
            Column(Modifier.fillMaxWidth()) {
                Chip(
                    onClick = {
                        open = if (open == b.key && (!b.done || now?.key == b.key)) null else b.key
                        when {
                            b.done -> Player.play(ctx, b)
                            fetching == null && !queued -> DownloadService.start(ctx, b)
                        }
                    },
                    label = { Text(BookName.clean(b.title), maxLines = 2, overflow = TextOverflow.Ellipsis) },
                    secondaryLabel = {
                        Text(
                            when {
                                fetching != null -> "⬇ ${fetching.got * 100 / fetching.total.coerceAtLeast(1)}% · ${sizeLabel(fetching.got)} of ${sizeLabel(fetching.total)}"
                                queued -> "Waiting its turn"
                                !b.done -> "Stopped at ${Shelf.got(b) * 100 / b.size.coerceAtLeast(1)}% · tap to carry on"
                                now?.key == b.key -> if (now?.playing == true) "Playing" else "Paused"
                                b.posMs > 0 -> "At ${clockLabel(b.posMs)}" + (if (b.durMs > 0) " of ${clockLabel(b.durMs)}" else "")
                                else -> sizeLabel(b.size) + " · tap to play"
                            },
                            maxLines = 2,
                        )
                    },
                    colors = if (b.done) ChipDefaults.chipColors(backgroundColor = GoodTint) else ChipDefaults.chipColors(backgroundColor = InfoTint),
                    modifier = Modifier.fillMaxWidth(),
                )
                if (open == b.key) {
                    if (b.done && b.posMs > 0) {
                        Chip(
                            onClick = { Player.play(ctx, b, fromStart = true) },
                            label = { Text("↺ From the start") },
                            colors = ChipDefaults.secondaryChipColors(),
                            modifier = Modifier.fillMaxWidth(),
                        )
                    }
                    if (fetching != null || queued) {
                        ConfirmChip("Stop the download", "What arrived stays, to carry on later", danger = false, confirm = false) {
                            DownloadService.cancel(b.key)
                        }
                    }
                    ConfirmChip("Delete from watch", "Frees ${sizeLabel(Shelf.got(b))}") {
                        Shelf.remove(b.key)
                        open = null
                        free = Shelf.free()
                    }
                }
            }
        }

        // ------------------------------------------------------------------ on the server
        item(key = "server-head") {
            Text("On ${Repo.server(id)?.name ?: "the server"} · ${roomLabel(free)} free here", fontSize = 12.sp, color = Dim, textAlign = TextAlign.Center)
        }
        val list = remote
        when {
            list == null && remoteError != null -> item(key = "server-error") {
                Notice(remoteError + (if (mine.any { it.done }) " · the books on this watch still play" else ""), WarnTint) { load(false) }
            }
            list == null -> item(key = "server-wait") { Text("Looking…", fontSize = 12.sp, color = Dim) }
            list.isEmpty() -> item(key = "server-none") {
                Text(
                    "No audio files in the server's books folders yet. Put .m4a, .m4b or .mp3 files there, then tap Look again.",
                    fontSize = 12.sp, color = Dim, textAlign = TextAlign.Center,
                )
            }
            else -> {
                if (rest.isEmpty()) item(key = "server-all") {
                    Text(if (searching && query.isNotBlank()) "No server book matches that search"
                         else "Everything is on this watch already", fontSize = 12.sp, color = Dim, textAlign = TextAlign.Center)
                }
                items(rest, key = { "r" + it.optString("id") }) { a ->
                    val size = a.optLong("size")
                    val fits = free - size >= Shelf.RESERVE
                    Chip(
                        onClick = {
                            val aid = a.optString("id")
                            if (a.optBoolean("broken")) {
                                Shelf.error.value = "${BookName.clean(a.optString("title"))}: the file on the server is damaged. Get it again on the phone."
                            } else if (!fits) {
                                Shelf.error.value = "${BookName.clean(a.optString("title"))} needs ${roomLabel(size)}; the watch has ${roomLabel(free)} free. Delete a book here first."
                            } else {
                                DownloadService.start(ctx, LocalBook(Shelf.key(id, aid), id, aid, BookName.clean(a.optString("title")), a.optString("ext"), size))
                                open = Shelf.key(id, aid)
                            }
                        },
                        label = { Text(BookName.clean(a.optString("title")), maxLines = 2, overflow = TextOverflow.Ellipsis) },
                        secondaryLabel = {
                            Text((if (a.optBoolean("broken")) "⚠ damaged · " else if (fits) "⬇ " else "Too big · ") + roomLabel(size) + " · " +
                                (if (a.optInt("parts") > 1) "${a.optInt("parts")} parts in one · " else "") + a.optString("ext") +
                                (if (a.optBoolean("has_book")) " · has the book" else ""), maxLines = 1)
                        },
                        colors = ChipDefaults.secondaryChipColors(),
                        modifier = Modifier.fillMaxWidth(),
                    )
                }
            }
        }
        item(key = "server-again") {
            Chip(
                onClick = { load(true) },
                label = { Text(if (loading) "Looking…" else "↻ Look again") },
                colors = ChipDefaults.secondaryChipColors(),
                modifier = Modifier.fillMaxWidth(),
            )
        }
    }
}
