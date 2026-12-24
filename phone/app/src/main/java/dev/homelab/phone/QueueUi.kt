package dev.homelab.phone

import androidx.compose.foundation.background
import androidx.compose.foundation.gestures.detectDragGesturesAfterLongPress
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import org.json.JSONArray

/**
 * Up-next editor (2026-11-21): the playing queue is a local list you can reorder, trim, replace with a named
 * server-side playlist, and then Apply in one go. Playback.queue itself is only touched on Apply (or by Playback
 * itself), so a half-finished edit can never disturb the music that is playing behind this screen.
 */
@Composable
fun QueueEditorScreen(id: String, nav: NavHostController) {
    val ctx = LocalContext.current
    val r = rememberRunner()
    val initial = remember { (Playback.queue.takeIf { Playback.kind == "music" } ?: emptyList()).toList() }
    val list = remember { mutableStateListOf<LibItem>().also { it.addAll(initial) } }
    var status by remember { mutableStateOf<String?>(null) }
    var showSave by remember { mutableStateOf(false) }
    var saveName by remember { mutableStateOf("") }
    var showLoad by remember { mutableStateOf(false) }
    var playlists by remember { mutableStateOf<List<String>>(emptyList()) }
    var confirmClear by remember { mutableStateOf(false) }

    // Nothing playing? The editor is still useful as a queue builder from the server's music library.
    LaunchedEffect(id) {
        if (initial.isEmpty()) {
            runCatching { (Repo.libraryList(id, "music") ?: emptyList()).map(LibItem::of) }
                .onSuccess { list.clear(); list.addAll(it) }
                .onFailure { e ->
                    list.clear(); list.addAll(offlineItems(ctx, id, "music"))
                    status = e.message ?: "Could not load the library"
                }
        }
    }

    fun move(from: Int, to: Int) {
        if (from !in list.indices || to !in list.indices || from == to) return
        val item = list.removeAt(from)
        list.add(to, item)
    }

    Scaffold(topBar = { HlBackHeader("Queue", { nav.popBackStack() }, kicker = "Music // Up next") }) { pad ->
        Column(Modifier.padding(pad).fillMaxSize().padding(horizontal = 12.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Column {
                Text(if (initial.isNotEmpty()) "Up next (${list.size})" else "Build a queue (${list.size})",
                    fontSize = 20.sp, fontWeight = FontWeight.Bold, color = MusicC.on)
                Repo.server(id)?.name?.takeIf { it.isNotBlank() }?.let {
                    Text(it, fontSize = 11.sp, color = MusicC.sub)
                }
            }
            Row(Modifier.fillMaxWidth().sideScroll(),
                horizontalArrangement = Arrangement.spacedBy(6.dp), verticalAlignment = Alignment.CenterVertically) {
                HlButton("Apply", small = true, color = MusicC.on) {
                    Playback.setQueue(ctx, list.toMutableList())
                    nav.popBackStack()
                }
                HlButton("Save as playlist", small = true, color = MusicC.on, enabled = list.isNotEmpty()) {
                    saveName = "Queue " + java.text.SimpleDateFormat("yyyy-MM-dd HH:mm", java.util.Locale.getDefault())
                        .format(java.util.Date())
                    showSave = true
                }
                HlButton("Load playlist", small = true, color = MusicC.on) {
                    showLoad = true
                    r.run {
                        val a = Repo.playlists(id)?.optJSONArray("items") ?: JSONArray()
                        playlists = (0 until a.length()).mapNotNull { i ->
                            a.optJSONObject(i)?.optString("name")?.takeIf { it.isNotBlank() }
                        }
                        if (playlists.isEmpty()) status = "No saved playlists on this server yet"
                    }
                }
                HlButton("Clear", small = true, color = MusicC.on, enabled = list.isNotEmpty()) { confirmClear = true }
            }
            r.error?.let { ErrorFix(it) }
            status?.let { Text(it, color = MusicC.sub, style = MaterialTheme.typography.bodySmall) }
            Text("Tap Apply to make this the playing order. Saved playlists live on the server.",
                fontSize = 11.sp, color = MusicC.sub)

            // A plain scrollable Column keeps this simple and correct - no LazyColumn state to fight a drag.
            val rowPx = with(LocalDensity.current) { 64.dp.toPx() }
            val playingId = Playback.current?.id
            Column(Modifier.weight(1f).verticalScroll(rememberScrollState())) {
                if (list.isEmpty()) Text(if (initial.isNotEmpty()) "Queue is empty." else "Loading tracks…",
                    fontSize = 12.sp, color = MusicC.sub)
                list.forEachIndexed { i, item ->
                    key(item.id) {
                        // A plain holder (not Compose state) follows this row across reorders, so the drag
                        // gesture keeps running instead of being cancelled by a new pointerInput key.
                        val row = remember { object { var index: Int = 0 } }
                        row.index = i
                        Row(Modifier.fillMaxWidth()
                            .pointerInput(item.id) {
                                var total = 0f
                                detectDragGesturesAfterLongPress(
                                    onDragStart = { total = 0f },
                                    onDrag = { change, drag ->
                                        change.consume()
                                        total += drag.y
                                        val steps = (total / rowPx).toInt()
                                        if (steps != 0) {
                                            val to = (row.index + steps).coerceIn(0, list.lastIndex)
                                            if (to != row.index) {
                                                val moved = list.removeAt(row.index)
                                                list.add(to, moved)
                                                total = 0f      // reset after a swap
                                            } else if (kotlin.math.abs(total) > rowPx * 2) total = 0f
                                        }
                                    },
                                    onDragEnd = { },
                                    onDragCancel = { },
                                )
                            }
                            .background(if (item.id == playingId) MusicC.bg.copy(alpha = 0.55f) else Color.Transparent)
                            .padding(horizontal = 4.dp, vertical = 6.dp),
                            verticalAlignment = Alignment.CenterVertically) {
                            Text("#${i + 1}", fontSize = 11.sp, color = MusicC.a, modifier = Modifier.width(30.dp))
                            LineIcon(Ico.LIST, MusicC.sub, 18.dp)   // long-press handle
                            Spacer(Modifier.width(6.dp))
                            Column(Modifier.weight(1f)) {
                                Text(item.title, fontSize = 14.sp, color = MusicC.on, maxLines = 2,
                                    overflow = TextOverflow.Ellipsis,
                                    fontWeight = if (item.id == playingId) FontWeight.Bold else FontWeight.Normal)
                                Text(listOf(item.folder.takeIf { f -> f.isNotBlank() }, item.ext.uppercase(), size(item.size))
                                    .filterNotNull().joinToString(" · "),
                                    fontSize = 11.sp, color = MusicC.sub, maxLines = 1, overflow = TextOverflow.Ellipsis)
                            }
                            TextButton(onClick = { move(i, i - 1) }, enabled = i > 0) { Text("▲", color = MusicC.sub) }
                            TextButton(onClick = { move(i, i + 1) }, enabled = i < list.lastIndex) { Text("▼", color = MusicC.sub) }
                            TextButton(onClick = { list.removeAt(i); status = "Removed ${item.title}" }) { IconText("✕", color = MusicC.b) }
                        }
                    }
                }
            }
        }
    }

    if (showSave) AlertDialog(
        onDismissRequest = { showSave = false },
        title = { Text("Save as playlist") },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                OutlinedTextField(saveName, { saveName = it }, singleLine = true,
                    label = { Text("Playlist name") }, modifier = Modifier.fillMaxWidth())
                Text("Saved on ${Repo.server(id)?.name ?: "this server"} as named JSON (${list.size} tracks).",
                    style = MaterialTheme.typography.bodySmall)
            }
        },
        confirmButton = {
            TextButton(onClick = {
                val name = saveName.trim()
                if (name.isBlank()) status = "Give the playlist a name"
                else r.run {
                    val res = Repo.playlistSave(id, name, JSONArray(list.map { it.id }))
                    val savedName = res?.optString("name", name) ?: name
                    val savedCount = res?.optInt("count", list.size) ?: list.size
                    status = "Saved \"$savedName\" ($savedCount tracks)"
                    showSave = false
                }
            }) { Text("Save") }
        },
        dismissButton = { TextButton(onClick = { showSave = false }) { Text("Cancel") } },
    )

    if (showLoad) AlertDialog(
        onDismissRequest = { showLoad = false },
        title = { Text("Load playlist") },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState())) {
                if (playlists.isEmpty()) Text("No saved playlists on this server yet.", style = MaterialTheme.typography.bodySmall)
                playlists.forEach { name ->
                    TextButton(onClick = {
                        showLoad = false
                        r.run {
                            val arr = Repo.playlist(id, name)?.optJSONArray("ids") ?: JSONArray()
                            val wanted = LinkedHashSet<String>()
                            for (k in 0 until arr.length()) {
                                val iid = arr.optString(k)
                                if (iid.isNotBlank()) wanted.add(iid)
                            }
                            val fromServer = runCatching { (Repo.libraryList(id, "music") ?: emptyList()).map(LibItem::of) }
                                .getOrDefault(emptyList())
                            val byId = (fromServer + list).associateBy { it.id }
                            val replacement = wanted.mapNotNull { byId[it] }   // keep only ids still in the library
                            if (replacement.isEmpty()) status = "None of \"$name\" is in the library any more"
                            else {
                                list.clear(); list.addAll(replacement)
                                status = "Loaded \"$name\" (${replacement.size} tracks)"
                            }
                        }
                    }) { Text(name, modifier = Modifier.fillMaxWidth()) }
                }
            }
        },
        confirmButton = { TextButton(onClick = { showLoad = false }) { Text("Close") } },
    )

    if (confirmClear) AlertDialog(
        onDismissRequest = { confirmClear = false },
        title = { Text("Clear the queue?") },
        text = { Text("Removes ${list.size} entries from the editor. Tap Apply to make the new order play.") },
        confirmButton = {
            TextButton(onClick = { list.clear(); confirmClear = false; status = "Queue cleared - tap Apply" }) { Text("Clear") }
        },
        dismissButton = { TextButton(onClick = { confirmClear = false }) { Text("Cancel") } },
    )
}
