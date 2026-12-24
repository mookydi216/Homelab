@file:OptIn(ExperimentalMaterial3Api::class, androidx.compose.foundation.ExperimentalFoundationApi::class)

package dev.homelab.phone

import kotlinx.coroutines.launch

import androidx.compose.ui.unit.sp

import androidx.compose.foundation.layout.height

import androidx.compose.foundation.layout.Spacer

import androidx.compose.foundation.layout.size

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.net.Uri
import android.util.LruCache
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.gestures.detectTransformGestures
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.GridItemSpan
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.items
import androidx.compose.ui.draw.clip
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.layout.heightIn
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.Checkbox
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Slider
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.ColorMatrix
import androidx.compose.ui.graphics.ColorFilter
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.navigation.NavHostController
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.sync.Semaphore
import kotlinx.coroutines.sync.withPermit
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.text.DateFormat
import java.util.Date

/** One cloud media item from /v1/media/library. */
data class MediaItem(val path: String, val size: Long, val mtime: Long, val kind: String, val cat: String = "")

/** Small in-memory thumbnail cache + a limit on parallel fetches so scrolling doesn't flood the link. */
private object Thumbs {
    val cache = object : LruCache<String, Bitmap>(24 * 1024 * 1024) {
        override fun sizeOf(key: String, value: Bitmap) = value.byteCount
    }
    val gate = Semaphore(4)
    val failed = HashSet<String>()

    suspend fun get(id: String, path: String, size: Int, stamp: String = ""): Bitmap? {
        val key = "$id|$path|$stamp|$size"
        cache.get(key)?.let { return it }
        if (key in failed) return null
        val disk = "g|$id|$path|$stamp|$size"   // 3.24 (B5): also kept on the phone between app starts
        withContext(Dispatchers.IO) { ThumbDisk.get(disk) }?.let { bytes ->
            withContext(Dispatchers.Default) { BitmapFactory.decodeByteArray(bytes, 0, bytes.size) }?.let { cache.put(key, it); return it }
        }
        return gate.withPermit {
            runCatching {
                val bytes = Repo.mediaThumb(id, path, size)
                withContext(Dispatchers.IO) { ThumbDisk.put(disk, bytes) }
                withContext(Dispatchers.Default) { BitmapFactory.decodeByteArray(bytes, 0, bytes.size) }
            }.onFailure {
                currentCoroutineContext().ensureActive()                                  // scrolled away: no failure
                if (it is Api.HttpError && it.code in 400..499) failed += key             // no preview; being offline is not final
            }.getOrNull()?.also { cache.put(key, it) }
        }
    }
}

@Composable
fun GalleryScreen(id: String, nav: NavHostController, tools: Boolean = false, embedded: Boolean = false) {
    val r = rememberRunner()
    val ctx = LocalContext.current
    var cat by remember { mutableStateOf(GalleryFilter.saved(ctx)) }          // All / Photos / Videos / Screenshots, remembered on this phone
    var counts by remember { mutableStateOf<Map<String, Int>?>(null) }        // null = an older server (no categories, no counts)
    val items = remember { mutableStateListOf<MediaItem>() }
    var total by remember { mutableIntStateOf(0) }
    var tick by remember { mutableIntStateOf(0) }
    var open by remember { mutableStateOf<MediaItem?>(null) }
    val selected = remember { mutableStateListOf<String>() }
    var selectMode by remember { mutableStateOf(tools) }   // "Photo tools" opens straight into picking
    val selecting = selectMode || selected.isNotEmpty()
    var dialog by remember { mutableStateOf("") }          // "", "batch", "stack"
    var note by remember { mutableStateOf<String?>(null) }
    val confirm = rememberConfirm()
    fun toggle(m: MediaItem) { if (m.path in selected) selected.remove(m.path) else selected.add(m.path) }
    fun done(msg: String) { note = msg; selected.clear(); selectMode = false; dialog = ""; tick++ }
    val pickFolder = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocumentTree()) { tree: Uri? ->
        val paths = selected.toList()
        if (tree != null) r.run {
            val dir = android.provider.DocumentsContract.buildDocumentUriUsingTree(tree,
                android.provider.DocumentsContract.getTreeDocumentId(tree))
            var n = 0
            for (p in paths) {
                val data = Repo.mediaOriginal(id, p)
                val written = withContext(Dispatchers.IO) {
                    val f = android.provider.DocumentsContract.createDocument(ctx.contentResolver, dir,
                        "application/octet-stream", p.substringAfterLast('/')) ?: return@withContext false
                    ctx.contentResolver.openOutputStream(f)?.use { it.write(data) }
                    true
                }
                if (!written) continue
                note = "Downloading… ${++n} of ${paths.size}"
            }
            done("Saved $n file(s) to the phone")
        }
    }

    suspend fun load(offset: Int) {
        val asked = cat
        val d = Repo.mediaLibrary(id, offset, asked) ?: return
        if (cat != asked || (offset > 0 && offset != items.size)) return   // another filter or a refresh came in between
        total = d.optInt("total")
        counts = GalleryFilter.parseCounts(d.optJSONObject("counts"))
        val fixed = GalleryFilter.normalize(cat, counts != null)
        if (fixed != cat) { cat = fixed; return }                                  // e.g. Screenshots saved, but this server cannot classify them
        val got = d.optJSONArray("items").objects().map {
            MediaItem(it.optString("p"), it.optLong("size"), it.optLong("mtime"), it.optString("kind"), it.optString("cat"))
        }
        if (offset == 0) items.clear()
        val known = items.mapTo(HashSet()) { it.path }                      // pages shift when a new photo arrives; a double key crashes the grid
        items.addAll(got.filter { known.add(it.path) })
    }
    LaunchedEffect(id, cat, tick) { r.run { load(0) } }

    open?.let { item ->
        ViewerScreen(id, item, onClose = { open = null }, onChanged = { open = null; tick++ },
            onConvert = Repo.profileName[id]?.let { acct -> { open = null
                nav.navigate("convert/${Uri.encode(id)}?root=${Uri.encode("cloud:$acct")}&path=${Uri.encode(item.path)}") } })
        return
    }

    if (dialog == "batch") BatchEditDialog(selected.size, r.busy, onDismiss = { dialog = "" }) { ops ->
        val paths = selected.toList()
        r.run {
            val res = Repo.mediaBatch(id, paths, ops)
            val ok = res?.optJSONArray("done")?.length() ?: 0
            val bad = res?.optJSONArray("failed")?.length() ?: 0
            done("Made $ok new cop" + (if (ok == 1) "y" else "ies") + if (bad > 0) " · $bad couldn't be read" else "")
        }
    }
    if (dialog == "album") {
        var albumsList by remember { mutableStateOf<List<JSONObject>?>(null) }
        LaunchedEffect(Unit) {
            albumsList = runCatching { Repo.albums(id)?.optJSONArray("albums").objects() }.getOrDefault(emptyList())
                .filter { it.optString("role").ifBlank { "owner" } in setOf("owner", "write") }
        }
        AlertDialog(onDismissRequest = { dialog = "" }, title = { Text("Add ${selected.size} to an album") },
            text = {
                Column(Modifier.heightIn(max = 380.dp).verticalScroll(rememberScrollState())) {
                    when {
                        albumsList == null -> Text("Loading albums…")
                        albumsList!!.isEmpty() -> Text("No albums yet - make one on the Albums tab first.")
                        else -> albumsList!!.forEach { a ->
                            TextButton(enabled = !r.busy, onClick = {
                                val paths = selected.toList()
                                r.run {
                                    val res = Repo.albumAddFromCloud(id, a.optString("id"), paths)
                                    val n = res?.optJSONArray("added")?.length() ?: 0
                                    val bad = res?.optJSONArray("failed")?.length() ?: 0
                                    done("Added $n to ${a.optString("name")}" + if (bad > 0) " ($bad could not be added)" else "")
                                }
                            }) { Text(a.optString("name"), maxLines = 1, overflow = TextOverflow.Ellipsis) }
                        }
                    }
                }
            },
            confirmButton = {}, dismissButton = { TextButton(onClick = { dialog = "" }) { Text("Cancel") } })
    }
    if (dialog == "stack") {
        var mode by remember { mutableStateOf("median") }
        var align by remember { mutableStateOf(true) }
        AlertDialog(onDismissRequest = { dialog = "" },
            title = { Text("Stack ${selected.size} photos") },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(2.dp)) {
                    Text("Shots of the same scene become ONE new picture.", style = MaterialTheme.typography.bodySmall)
                    listOf("median" to "Median — removes people / cars passing through",
                        "mean" to "Average — less noise in low light",
                        "lighten" to "Lighten — star trails, light painting",
                        "darken" to "Darken").forEach { (k, label) ->
                        FilterChip(selected = mode == k, onClick = { mode = k }, label = { Text(label) })
                    }
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Checkbox(align, { align = it }); Text("Line up hand-held shots")
                    }
                }
            },
            confirmButton = {
                TextButton(enabled = !r.busy, onClick = {
                    val paths = items.filter { it.path in selected }.sortedBy { it.mtime }.map { it.path }
                    r.run {
                        val res = Repo.mediaStack(id, paths, mode, align)
                        done("Stacked into ${res?.optString("dst")?.substringAfterLast('/')}")
                    }
                }) { Text(if (r.busy) "Stacking…" else "Stack") }
            },
            dismissButton = { TextButton(onClick = { dialog = "" }) { Text("Cancel") } })
    }

    Scaffold(topBar = {
        if (selecting) TopAppBar(title = { Text(if (selected.isEmpty()) "Tap photos to pick" else "${selected.size} selected") },
            navigationIcon = { IconButton(onClick = { selected.clear(); selectMode = false }) { IconText("✕", style = MaterialTheme.typography.titleLarge) } },
            actions = { TextButton(onClick = { items.forEach { if (it.path !in selected) selected.add(it.path) } }) { Text("All") } })
        else if (!embedded) HlBackHeader("Gallery", { nav.popBackStack() }, kicker = "Library // Gallery")   // Albums / Select float over the grid
    }, bottomBar = {
        if (selecting) {
            val images = items.count { it.path in selected && it.kind == "image" }
            Row(Modifier.fillMaxWidth().background(MaterialTheme.colorScheme.surfaceVariant).padding(8.dp)
                .sideScroll(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                OutlinedButton(enabled = !r.busy && selected.isNotEmpty(), onClick = { dialog = "album" }) { Text("Add to album") }
                OutlinedButton(enabled = !r.busy, onClick = { pickFolder.launch(null) }) { Text("Download") }
                OutlinedButton(enabled = !r.busy && images in 2..32, onClick = { dialog = "stack" }) { Text("Stack") }
                OutlinedButton(enabled = !r.busy && images > 0, onClick = { dialog = "batch" }) { Text("Resize / convert") }
                if (images == 1) OutlinedButton(enabled = !r.busy, onClick = {
                    open = items.firstOrNull { it.path in selected }; selected.clear(); selectMode = false
                }) { Text("Edit") }
                OutlinedButton(enabled = !r.busy, onClick = {
                    val paths = selected.toList()
                    confirm.ask("Delete ${paths.size} item(s)? They go to the cloud's trash and can be restored.") {
                        r.run { paths.forEach { Repo.mediaDelete(id, it) }; done("Moved ${paths.size} to the trash") }
                    }
                }) { Text("Delete", color = Bad) }
            }
        }
    }) { pad ->
        Column(Modifier.padding(pad).fillMaxSize()) {
            Row(Modifier.sideScroll().padding(horizontal = 12.dp, vertical = 4.dp), horizontalArrangement = Arrangement.spacedBy(8.dp),
                verticalAlignment = Alignment.CenterVertically) {
                GalleryFilter.chips(counts != null).forEach { (k, label) ->
                    FilterChip(selected = cat == k, onClick = { cat = k; GalleryFilter.save(ctx, k) }, label = { Text(GalleryFilter.chipLabel(label, counts, k)) })
                }
                if (counts == null) Text("$total", style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
            r.error?.let { Text(it, color = Bad, style = MaterialTheme.typography.bodySmall, modifier = Modifier.padding(12.dp)) }
            note?.let { Text(it, color = Good, style = MaterialTheme.typography.bodySmall, modifier = Modifier.padding(horizontal = 12.dp)) }
            if (selecting) Text("Pick photos, then: Stack (2–32 shots of one scene → one cleaner picture), " +
                "Resize / convert (size, file type, quality), Edit (one photo), Download or Delete.",
                style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant,
                modifier = Modifier.padding(horizontal = 12.dp))
            if (!r.busy && items.isEmpty() && r.error == null) {
                Text(if (cat == GalleryFilter.ALL) "Nothing here yet. Turn on Auto-sync to back up the camera, or upload from the Cloud tab."
                     else "No ${GalleryFilter.chips(true).first { it.first == cat }.second.lowercase()} here. Pick All to see everything.",
                    modifier = Modifier.padding(16.dp), color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
            // 2026-11-23 (owner's Samsung-style preview): a dense 4-across grid under big day headings, floating
            // Albums / Select buttons and a round "back to top" button.
            val grid = androidx.compose.foundation.lazy.grid.rememberLazyGridState()
            val scope = androidx.compose.runtime.rememberCoroutineScope()
            val days by remember { androidx.compose.runtime.derivedStateOf {
                val f = java.text.SimpleDateFormat("yyyyMMdd", java.util.Locale.US)
                items.groupBy { f.format(Date(it.mtime * 1000)) }
            } }
            Box(Modifier.fillMaxSize()) {
                LazyVerticalGrid(GridCells.Fixed(4), Modifier.fillMaxSize(), state = grid,
                    horizontalArrangement = Arrangement.spacedBy(2.dp), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                    days.forEach { (day, list) ->
                        item(key = "day-$day", span = { GridItemSpan(maxLineSpan) }) {
                            Row(Modifier.fillMaxWidth().padding(start = 14.dp, end = 14.dp, top = 18.dp, bottom = 8.dp),
                                verticalAlignment = Alignment.Bottom) {
                                Text(dayLabel(list.first().mtime), Modifier.weight(1f), fontSize = 24.sp, lineHeight = 29.sp,
                                    fontWeight = androidx.compose.ui.text.font.FontWeight.Bold)
                                Text("${list.size} item" + (if (list.size == 1) "" else "s"), fontSize = 12.sp,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant)
                            }
                        }
                        list.forEach { m ->
                            item(key = m.path) {
                                Tile(id, m, checked = m.path in selected,
                                    onClick = { if (selecting) toggle(m) else open = m }, onLongClick = { toggle(m) })
                            }
                        }
                    }
                    if (items.size < total) item(span = { GridItemSpan(maxLineSpan) }) {
                        LaunchedEffect(items.size) { r.run { load(items.size) } }
                        Text("Loading more…", Modifier.padding(16.dp))
                    }
                    item(span = { GridItemSpan(maxLineSpan) }) { Spacer(Modifier.height(96.dp)) }
                }
                if (!selecting) Row(Modifier.align(Alignment.TopEnd).padding(10.dp).clip(androidx.compose.foundation.shape.RoundedCornerShape(28.dp))
                    .background(MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.94f)).padding(horizontal = 4.dp)) {
                    if (!embedded) TextButton(onClick = { nav.navigate("albums/" + Uri.encode(id)) }) { Text("Albums") }   // Photos has an Albums tab
                    TextButton(onClick = { selectMode = true }) { Text("Select") }
                }
                val scrolled by androidx.compose.runtime.remember { androidx.compose.runtime.derivedStateOf { grid.firstVisibleItemIndex > 12 } }
                if (scrolled && !selecting) Box(Modifier.align(Alignment.BottomCenter).padding(bottom = 24.dp).size(56.dp)
                    .clip(androidx.compose.foundation.shape.CircleShape).background(MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.94f))
                    .clickable { scope.launch { grid.animateScrollToItem(0) } }, contentAlignment = Alignment.Center) {
                    Text("⌃", fontSize = 26.sp, lineHeight = 32.sp, color = MaterialTheme.colorScheme.onSurface)
                }
            }
        }
    }
}

private fun dayKey(epoch: Long): String = java.text.SimpleDateFormat("yyyyMMdd", java.util.Locale.US).format(Date(epoch * 1000))

/** "Today", "Yesterday", "Fri 20 Nov", or with the year when it isn't this year. */
private fun dayLabel(epoch: Long): String {
    val c = java.util.Calendar.getInstance(); val now = java.util.Calendar.getInstance()
    c.timeInMillis = epoch * 1000
    val sameYear = c.get(java.util.Calendar.YEAR) == now.get(java.util.Calendar.YEAR)
    val yesterday = java.util.Calendar.getInstance().apply { add(java.util.Calendar.DAY_OF_YEAR, -1) }
    return when {
        dayKey(epoch) == dayKey(now.timeInMillis / 1000) -> "Today"
        dayKey(epoch) == dayKey(yesterday.timeInMillis / 1000) -> "Yesterday"
        sameYear -> java.text.SimpleDateFormat("EEE d MMM", java.util.Locale.getDefault()).format(c.time)
        else -> java.text.SimpleDateFormat("d MMM yyyy", java.util.Locale.getDefault()).format(c.time)
    }
}

@Composable
private fun Tile(id: String, m: MediaItem, checked: Boolean, onClick: () -> Unit, onLongClick: () -> Unit) {
    var bmp by remember(m.path) { mutableStateOf<Bitmap?>(null) }
    LaunchedEffect(m.path) { bmp = Thumbs.get(id, m.path, 320, "${m.mtime}-${m.size}") }   // videos: a frame (when the PC has ffmpeg)
    Box(Modifier.aspectRatio(1f).background(MaterialTheme.colorScheme.surfaceVariant)
        .combinedClickable(onClick = onClick, onLongClick = onLongClick)
        .graphicsLayer { val k = if (checked) 0.86f else 1f; scaleX = k; scaleY = k },
        contentAlignment = Alignment.Center) {
        val b = bmp
        if (b != null) Image(b.asImageBitmap(), m.path, Modifier.fillMaxSize(), contentScale = ContentScale.Crop)
        else Text(if (m.kind == "video") "▶" else if (m.cat == GalleryFilter.SCREENSHOT) "📱" else "🖼", style = MaterialTheme.typography.headlineSmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant)
        if (m.kind == "video") Text("▶", color = androidx.compose.ui.graphics.Color.White, fontSize = 11.sp,
            modifier = Modifier.align(Alignment.BottomStart).padding(5.dp)
                .background(androidx.compose.ui.graphics.Color.Black.copy(alpha = 0.45f), androidx.compose.foundation.shape.RoundedCornerShape(4.dp))
                .padding(horizontal = 4.dp))
        if (checked) Text("✔", color = androidx.compose.ui.graphics.Color.White, style = MaterialTheme.typography.titleMedium,
            modifier = Modifier.align(Alignment.TopEnd).padding(4.dp)
                .background(MaterialTheme.colorScheme.primary, androidx.compose.foundation.shape.CircleShape).padding(horizontal = 6.dp))
    }
}

/** Full screen: pinch-zoom preview, info, download, delete, and the photo editor (saves a copy). */
@Composable
private fun ViewerScreen(id: String, m: MediaItem, onClose: () -> Unit, onChanged: () -> Unit, onConvert: (() -> Unit)? = null) {
    val ctx = LocalContext.current
    val r = rememberRunner()
    val confirm = rememberConfirm()
    var bmp by remember { mutableStateOf<Bitmap?>(null) }
    var editing by remember { mutableStateOf(false) }
    var note by remember { mutableStateOf<String?>(null) }
    var zoom by remember { mutableFloatStateOf(1f) }
    var pan by remember { mutableStateOf(androidx.compose.ui.geometry.Offset.Zero) }
    LaunchedEffect(m.path) { bmp = Thumbs.get(id, m.path, 1024, "${m.mtime}-${m.size}") }
    // videos (I13): played from a cached download; converted on the PC as a new file
    var video by remember { mutableStateOf<java.io.File?>(null) }
    var fetching by remember { mutableStateOf<Float?>(null) }
    var converting by remember { mutableStateOf<String?>(null) }

    // 2026-11-29: RouteBadge's manual/auto Tailscale turn-on calls this again so a video that failed over the
    // tunnel restarts on the new route without making the owner tap Play a second time.
    fun fetchVideo() {
        if (m.kind != "video" || video != null || fetching != null) return
        r.run {
            fetching = 0f
            try { video = Repo.mediaToCache(id, m.path, m.size, m.mtime) { fetching = it } } finally { fetching = null }
        }
    }

    var bytes by remember { mutableStateOf<ByteArray?>(null) }
    val save = rememberLauncherForActivityResult(ActivityResultContracts.CreateDocument("application/octet-stream")) { uri: Uri? ->
        val data = bytes; bytes = null
        if (uri != null && data != null) r.run { withContext(Dispatchers.IO) { ctx.contentResolver.openOutputStream(uri)?.use { it.write(data) } }; note = "Saved to the phone" }
    }

    if (editing) {
        PhotoEditor(id, m.path, onClose = { editing = false }) { saved ->
            editing = false
            note = "Saved a copy: $saved"
            onChanged()
        }
        return
    }

    val name = m.path.substringAfterLast('/')
    Scaffold(topBar = {
        HlBackHeader(name, { onClose() }, kicker = "Cloud // Gallery") {
            if (onConvert != null) androidx.compose.material3.TextButton(onClick = onConvert) { Text("Convert…") }
        }
    }) { pad ->
        Column(Modifier.padding(pad).fillMaxSize()) {
            Box(Modifier.weight(1f).fillMaxWidth().background(androidx.compose.ui.graphics.Color.Black)
                .pointerInput(Unit) {
                    detectTransformGestures { _, p, z, _ -> zoom = (zoom * z).coerceIn(1f, 6f); pan = if (zoom == 1f) androidx.compose.ui.geometry.Offset.Zero else pan + p }
                }, contentAlignment = Alignment.Center) {
                val b = bmp
                val v = video
                if (v != null) {
                    androidx.compose.ui.viewinterop.AndroidView(factory = { c ->
                        android.widget.VideoView(c).apply {
                            setMediaController(android.widget.MediaController(c).also { it.setAnchorView(this) })
                            setVideoPath(v.absolutePath)
                            setOnPreparedListener { start() }
                        }
                    }, modifier = Modifier.fillMaxSize())
                } else if (b != null) {
                    Image(b.asImageBitmap(), name, Modifier.fillMaxSize().graphicsLayer {
                        scaleX = zoom; scaleY = zoom; translationX = pan.x; translationY = pan.y
                    }, contentScale = ContentScale.Fit)
                } else {
                    Text(if (m.kind == "video") "▶ Video" else "Loading…",
                        color = androidx.compose.ui.graphics.Color.White)
                }
                fetching?.let { f ->
                    Text("Downloading ${(f * 100).toInt()}%", color = androidx.compose.ui.graphics.Color.White,
                        modifier = Modifier.align(Alignment.BottomCenter).padding(8.dp))
                }
            }
            Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                Text("${m.path} · ${"%.1f".format(m.size / 1e6)} MB",
                    style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant, maxLines = 2)
                Text(DateFormat.getDateTimeInstance(DateFormat.MEDIUM, DateFormat.SHORT).format(Date(m.mtime * 1000)),
                    style = MaterialTheme.typography.bodySmall)
                RouteBadge(id, onRetry = { fetchVideo() })   // originals: home Wi-Fi, else Tailscale, else tunnel
                Row(Modifier.sideScroll(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    if (m.kind == "image") Button(onClick = { editing = true }) { Text("Edit") }
                    if (m.kind == "video" && video == null) Button(enabled = fetching == null, onClick = { fetchVideo() }) { Text("▶ Play") }
                    if (m.kind == "video") {
                        var sizes by remember { mutableStateOf(false) }
                        Box {
                            OutlinedButton(enabled = converting == null, onClick = { sizes = true }) { Text(converting ?: "Convert…") }
                            androidx.compose.material3.DropdownMenu(sizes, { sizes = false }) {
                                listOf(1080, 720, 480).forEach { h ->
                                    androidx.compose.material3.DropdownMenuItem(text = { Text("MP4 · ${h}p") }, onClick = {
                                        sizes = false
                                        r.run {
                                            val job = Repo.mediaVideoConvert(id, m.path, h)?.optString("job").orEmpty()
                                            converting = "Converting…"
                                            while (true) {
                                                kotlinx.coroutines.delay(1500)
                                                val j = Repo.mediaVideoJob(id, job) ?: break
                                                when (j.optString("state")) {
                                                    "running" -> converting = "Converting ${(j.optDouble("progress") * 100).toInt()}%"
                                                    "done" -> { note = "Saved ${j.optString("dst").substringAfterLast('/')}"; onChanged(); break }
                                                    else -> { r.error = j.optString("error"); break }
                                                }
                                            }
                                            converting = null
                                        }
                                    })
                                }
                            }
                        }
                    }
                    OutlinedButton(enabled = !r.busy, onClick = {
                        r.run { bytes = Repo.mediaOriginal(id, m.path); save.launch(name) }
                    }) { Text(if (r.busy) "Downloading…" else "Download original") }
                    var sharing by remember { mutableStateOf(false) }
                    OutlinedButton(onClick = { sharing = true }) { Text("Share link…") }
                    if (sharing) ShareDialog(id, m.path, false) { sharing = false }
                    OutlinedButton(onClick = {
                        confirm.ask("Delete $name? It goes to the cloud's trash and can be restored.") {
                            r.run { Repo.mediaDelete(id, m.path); onChanged() }
                        }
                    }) { Text("Delete", color = Bad) }
                }
                note?.let { Text(it, style = MaterialTheme.typography.bodySmall, color = Good) }
                r.error?.let { Text(it, style = MaterialTheme.typography.bodySmall, color = Bad) }
            }
        }
    }
}
