@file:OptIn(androidx.compose.material3.ExperimentalMaterial3Api::class)

package dev.homelab.phone

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import androidx.compose.ui.text.style.TextOverflow
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.items
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.FilterChip
import androidx.compose.material3.ListItem
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.navigation.NavHostController
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.sync.Semaphore
import kotlinx.coroutines.sync.withPermit
import kotlinx.coroutines.withContext
import org.json.JSONObject

/*
 * Shared albums (F4): one account turns a cloud folder into an album (Files ⋮ → Make album…) and adds
 * other accounts as viewers or contributors. Gallery → Albums lists yours and the ones shared with you.
 * The files stay in the owner's cloud; contributors can add, never delete or overwrite.
 */

private val albumThumbs = Semaphore(4)

/** Files ⋮ → Make album… on a folder. */
@Composable
fun MakeAlbumDialog(id: String, path: String, onDone: (String?) -> Unit) {
    val r = rememberRunner()
    var name by remember { mutableStateOf(path.substringAfterLast('/')) }
    AlertDialog(
        onDismissRequest = { onDone(null) },
        title = { Text("Make an album") },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Hint("The folder /$path becomes an album you can share with other accounts on this server. " +
                    "The files stay in your cloud.")
                OutlinedTextField(name, { name = it.take(60) }, singleLine = true, label = { Text("Album name") })
                r.error?.let { ErrorFix(it) }
            }
        },
        confirmButton = {
            TextButton(enabled = !r.busy && name.isNotBlank(), onClick = {
                r.run { onDone(Repo.albumCreate(id, path, name.trim())?.optString("id")) }
            }) { Text("Make album") }
        },
        dismissButton = { TextButton(onClick = { onDone(null) }) { Text("Cancel") } },
    )
}

/** Gallery → Albums: mine first, then the ones shared with me. */
@Composable
fun AlbumsScreen(id: String, nav: NavHostController) {
    val r = rememberRunner()
    var list by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    LaunchedEffect(id) { r.run { list = Repo.albums(id).list("albums") } }
    Scaffold(topBar = { HlBackHeader("Albums", { nav.popBackStack() }, kicker = "Cloud // Albums") }) { pad ->
        Column(Modifier.padding(pad).padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Hint("Make an album from a folder: Files → ⋮ on the folder → Make album…, then add people.")
            if (list.isEmpty() && !r.busy) Text("No albums yet.")
            list.forEach { a ->
                val role = a.optString("role")
                GlassListItem(
                    headlineContent = { IconText("🖼 " + a.optString("name"), maxLines = 1, overflow = TextOverflow.Ellipsis) },
                    supportingContent = {
                        Text(when (role) {
                            "owner" -> "yours · shared with ${a.optInt("count")}"
                            "write" -> "from ${a.optString("owner")} · you can add photos"
                            else -> "from ${a.optString("owner")} · view only"
                        })
                    },
                    modifier = Modifier.clickable { nav.navigate("album/" + android.net.Uri.encode(id) + "/" + a.optString("id")) },
                )
            }
            r.error?.let { ErrorFix(it) }
        }
    }
}

/** One album: its photos and videos, Add (owner and contributors), People (owner), Leave / Stop sharing. */
@Composable
fun AlbumScreen(id: String, aid: String, nav: NavHostController) {
    val ctx = LocalContext.current
    val r = rememberRunner()
    val confirm = rememberConfirm()
    var album by remember { mutableStateOf<JSONObject?>(null) }
    val items = remember { mutableStateListOf<MediaItem>() }
    var total by remember { mutableIntStateOf(0) }
    var tick by remember { mutableIntStateOf(0) }
    var open by remember { mutableStateOf<MediaItem?>(null) }
    var people by remember { mutableStateOf(false) }
    var note by remember { mutableStateOf<String?>(null) }
    suspend fun load(offset: Int) {
        val d = Repo.albumMedia(id, aid, offset) ?: return
        total = d.optInt("total")
        if (offset == 0) items.clear()
        items.addAll(d.list("items").map { MediaItem(it.optString("p"), it.optLong("size"), it.optLong("mtime"), it.optString("kind")) })
    }
    LaunchedEffect(id, aid, tick) {
        r.run {
            album = Repo.albums(id).list("albums").firstOrNull { it.optString("id") == aid }
            load(0)
        }
    }
    val role = album?.optString("role").orEmpty()
    val add = rememberLauncherForActivityResult(ActivityResultContracts.GetMultipleContents()) { uris ->
        if (uris.isNotEmpty()) r.run {
            var added = 0
            uris.forEachIndexed { i, uri ->
                note = "Adding ${i + 1} of ${uris.size}…"
                val (name, data) = withContext(Dispatchers.IO) { displayName(ctx, uri) to ctx.contentResolver.openInputStream(uri)?.use { it.readBytes() } }
                if (data == null) return@forEachIndexed
                Repo.albumAdd(id, aid, name, data)
                added++
            }
            note = "Added $added"; tick++
        }
    }
    open?.let { m -> AlbumViewer(id, aid, m) { open = null }; return }
    Scaffold(topBar = { HlBackHeader(album?.optString("name") ?: "Album", { nav.popBackStack() }, kicker = "Cloud // Album") }) { pad ->
        Column(Modifier.padding(pad).fillMaxSize()) {
            Row(Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 4.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                if (role == "owner" || role == "write") OutlinedButton(enabled = !r.busy, onClick = { add.launch("image/*") }) { Text("Add photos") }
                if (role == "owner") OutlinedButton(onClick = { people = true }) { Text("People") }
                if (role.isNotBlank()) OutlinedButton(onClick = {
                    confirm.ask(if (role == "owner") "Stop sharing this album? The folder and its photos stay in your cloud."
                        else "Leave this album? You won't see it any more.") {
                        r.run { Repo.albumDelete(id, aid); nav.popBackStack() }
                    }
                }) { Text(if (role == "owner") "Stop sharing" else "Leave", color = Bad) }
            }
            Text(when (role) {
                "owner" -> "Your album · ${album?.optInt("count") ?: 0} people · $total items"
                "write" -> "${album?.optString("owner")}'s album · you can add photos · $total items"
                else -> "${album?.optString("owner")}'s album · view only · $total items"
            }, style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant,
                modifier = Modifier.padding(horizontal = 12.dp))
            note?.let { Text(it, color = Good, style = MaterialTheme.typography.bodySmall, modifier = Modifier.padding(horizontal = 12.dp)) }
            r.error?.let { Text(it, color = Bad, style = MaterialTheme.typography.bodySmall, modifier = Modifier.padding(12.dp)) }
            LazyVerticalGrid(GridCells.Adaptive(110.dp), Modifier.fillMaxSize().padding(2.dp),
                horizontalArrangement = Arrangement.spacedBy(2.dp), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                itemsSafe(items, key = { it.path }) { m -> AlbumTile(id, aid, m) { open = m } }
                if (items.size < total) item {
                    LaunchedEffect(items.size) { r.run { load(items.size) } }
                    Text("…", Modifier.padding(16.dp))
                }
            }
        }
    }
    if (people) PeopleDialog(id, aid, album) { changed -> people = false; if (changed) tick++ }
}

@Composable
private fun AlbumTile(id: String, aid: String, m: MediaItem, onClick: () -> Unit) {
    var bmp by remember(m.path) { mutableStateOf<Bitmap?>(null) }
    LaunchedEffect(m.path) {
        bmp = albumThumbs.withPermit {
            runCatching {
                val b = Repo.albumThumb(id, aid, m.path, 320)
                withContext(Dispatchers.Default) { BitmapFactory.decodeByteArray(b, 0, b.size) }
            }.getOrNull()
        }
    }
    Box(Modifier.aspectRatio(1f).background(MaterialTheme.colorScheme.surfaceVariant).clickable(onClick = onClick),
        contentAlignment = Alignment.Center) {
        val b = bmp
        if (b != null) Image(b.asImageBitmap(), m.path, Modifier.fillMaxSize(), contentScale = ContentScale.Crop)
        else Text(if (m.kind == "video") "▶" else "🖼", style = MaterialTheme.typography.headlineSmall)
    }
}

/** A photo full size (videos: Download to watch), with Download. */
@Composable
private fun AlbumViewer(id: String, aid: String, m: MediaItem, onClose: () -> Unit) {
    val ctx = LocalContext.current
    val r = rememberRunner()
    var bmp by remember { mutableStateOf<Bitmap?>(null) }
    var bytes by remember { mutableStateOf<ByteArray?>(null) }
    val save = rememberLauncherForActivityResult(ActivityResultContracts.CreateDocument("application/octet-stream")) { uri ->
        val data = bytes
        if (uri != null && data != null) r.run { withContext(Dispatchers.IO) { ctx.contentResolver.openOutputStream(uri)?.use { it.write(data) } } }
    }
    LaunchedEffect(m.path) {
        if (m.kind == "image") r.run {
            val b = Repo.albumThumb(id, aid, m.path, 1024)
            bmp = withContext(Dispatchers.Default) { BitmapFactory.decodeByteArray(b, 0, b.size) }
        }
    }
    androidx.activity.compose.BackHandler(onBack = onClose)
    Scaffold(topBar = { HlBackHeader(m.path.substringAfterLast('/'), onClose, kicker = "Cloud // Album") }) { pad ->
        Column(Modifier.padding(pad).fillMaxSize()) {
            Box(Modifier.weight(1f).fillMaxWidth().background(androidx.compose.ui.graphics.Color.Black), contentAlignment = Alignment.Center) {
                val b = bmp
                if (b != null) Image(b.asImageBitmap(), m.path, Modifier.fillMaxSize(), contentScale = ContentScale.Fit)
                else Text(if (m.kind == "video") "▶ Video — download to watch" else "Loading…", color = androidx.compose.ui.graphics.Color.White)
            }
            Row(Modifier.padding(12.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                OutlinedButton(enabled = !r.busy, onClick = {
                    r.run { bytes = Repo.albumRead(id, aid, m.path); save.launch(m.path.substringAfterLast('/')) }
                }) { Text(if (r.busy) "Downloading…" else "Download") }
            }
            r.error?.let { Text(it, color = Bad, style = MaterialTheme.typography.bodySmall, modifier = Modifier.padding(12.dp)) }
        }
    }
}

/** The owner adds accounts by name (view only / can add) and removes them. */
@Composable
private fun PeopleDialog(id: String, aid: String, album: JSONObject?, onDone: (Boolean) -> Unit) {
    val r = rememberRunner()
    var members by remember { mutableStateOf(album.list("members")) }
    var name by remember { mutableStateOf("") }
    var write by remember { mutableStateOf(false) }
    var changed by remember { mutableStateOf(false) }
    AlertDialog(
        onDismissRequest = { onDone(changed) },
        title = { Text("People in this album") },
        text = {
            Column(Modifier.heightIn(max = 420.dp).verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(6.dp)) {
                if (members.isEmpty()) Hint("Nobody yet. Add an account of this server by its name.")
                members.forEach { m ->
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Text(m.optString("name") + if (m.optString("role") == "write") " · can add" else " · view only",
                            Modifier.weight(1f))
                        TextButton(onClick = {
                            r.run { Repo.albumMemberRemove(id, aid, m.optString("name")); members = members - m; changed = true }
                        }) { Text("Remove", color = Bad) }
                    }
                }
                OutlinedTextField(name, { name = it.trim().take(40) }, singleLine = true, label = { Text("Account name") })
                Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    FilterChip(!write, { write = false }, label = { Text("View only") })
                    FilterChip(write, { write = true }, label = { Text("Can add photos") })
                }
                r.error?.let { ErrorFix(it) }
            }
        },
        confirmButton = {
            TextButton(enabled = name.isNotBlank() && !r.busy, onClick = {
                r.run {
                    members = Repo.albumMember(id, aid, name, if (write) "write" else "read").list("members")
                    name = ""; changed = true
                }
            }) { Text("Add") }
        },
        dismissButton = { TextButton(onClick = { onDone(changed) }) { Text("Done") } },
    )
}

private fun displayName(ctx: android.content.Context, uri: android.net.Uri): String {
    var name = "photo.jpg"
    runCatching {
        ctx.contentResolver.query(uri, null, null, null, null)?.use { cr ->
            val i = cr.getColumnIndex(android.provider.OpenableColumns.DISPLAY_NAME)
            if (i >= 0 && cr.moveToFirst()) name = cr.getString(i) ?: name
        }
    }
    return name
}
