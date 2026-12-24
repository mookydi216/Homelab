package dev.homelab.phone

import android.content.Context
import android.content.Intent
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.net.Uri
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.detectDragGestures
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.lazy.staggeredgrid.LazyVerticalStaggeredGrid
import androidx.compose.foundation.lazy.staggeredgrid.StaggeredGridCells
import androidx.compose.foundation.lazy.staggeredgrid.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.material3.*
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.border
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.lazy.staggeredgrid.StaggeredGridItemSpan
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.layout.onSizeChanged
import androidx.compose.foundation.verticalScroll
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.TextRange
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.withStyle
import androidx.compose.ui.text.font.FontStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.OffsetMapping
import androidx.compose.ui.text.input.TextFieldValue
import androidx.compose.ui.text.input.VisualTransformation
import androidx.compose.ui.text.style.TextDecoration
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import androidx.navigation.NavHostController
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.io.ByteArrayOutputStream
import java.io.File

/** Card colours (index 0 = the theme's own surface). The text on a coloured card is always dark. */
private val CARD = listOf(Color.Unspecified, Color(0xFFFFF3B0), Color(0xFFFFD6D6), Color(0xFFD6F5D6), Color(0xFFD6E8FF),
    Color(0xFFE8D9FF), Color(0xFFFFE4C4), Color(0xFFD3EFEF))
private val INK = Color(0xFF1C1B1A)

private val CARD_PICTURE = Regex("!\\[[^\\]]*\\]\\([^)]*\\)")
private val CARD_HEADING = Regex("(?m)^#+ ")
private val CARD_MARKS = Regex("[*]|- \\[[ xX]\\] ")
private val BOLD = Regex("\\*\\*(.+?)\\*\\*")
private val ITALIC = Regex("(?<!\\*)\\*(?!\\*)(.+?)(?<!\\*)\\*(?!\\*)")
private val PICTURE = Regex("!\\[[^\\]]*\\]\\(nimg:[^)]*\\)")
private val INLINE = Regex("\\*\\*(.+?)\\*\\*|(?<!\\*)\\*(?!\\*)(.+?)(?<!\\*)\\*(?!\\*)|~~(.+?)~~")

/** Syncs in the background after a note is saved or deleted (the screen may already be gone). */
object NotesSync {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    fun later(ctx: Context, server: String) { val app = ctx.applicationContext; scope.launch { runCatching { NotesStore(app, server).sync() } } }
}

/** Pictures of notes: downloaded once, then kept in the cache folder. */
object NoteImages {
    private val mem = object : android.util.LruCache<String, Bitmap>(16 * 1024 * 1024) {   // by size, not count (2026-12-07)
        override fun sizeOf(key: String, value: Bitmap) = value.byteCount }
    suspend fun get(ctx: Context, server: String, name: String): Bitmap? = withContext(Dispatchers.IO) {
        mem.get(name)?.let { return@withContext it }
        val f = File(ctx.cacheDir, "noteimg").apply { mkdirs() }.resolve(name)
        val bytes = if (f.exists()) f.readBytes() else runCatching {
            Repo.noteImage(server, name).also { b -> val t = File(f.path + ".tmp"); t.writeBytes(b); t.renameTo(f) }   // half a file would stay a broken picture
        }.getOrNull() ?: return@withContext null
        val o = BitmapFactory.Options().apply { inJustDecodeBounds = true }
        BitmapFactory.decodeByteArray(bytes, 0, bytes.size, o)
        var sample = 1
        while (o.outWidth / (sample * 2) >= 1200) sample *= 2
        BitmapFactory.decodeByteArray(bytes, 0, bytes.size, BitmapFactory.Options().apply { inSampleSize = sample })?.also { mem.put(name, it) }
    }

    /** A picked photo -> JPEG no wider than 1600 px, small enough to send. */
    fun shrink(ctx: Context, uri: Uri): ByteArray? {
        val raw = ctx.contentResolver.openInputStream(uri)?.use { it.readBytes() } ?: return null
        val o = BitmapFactory.Options().apply { inJustDecodeBounds = true }
        BitmapFactory.decodeByteArray(raw, 0, raw.size, o)
        var sample = 1
        while (o.outWidth / (sample * 2) >= 1600) sample *= 2
        val bmp = BitmapFactory.decodeByteArray(raw, 0, raw.size, BitmapFactory.Options().apply { inSampleSize = sample }) ?: return null
        return ByteArrayOutputStream().also { bmp.compress(Bitmap.CompressFormat.JPEG, 85, it) }.toByteArray()
    }
}

@Composable
private fun cardColor(i: Int) = if (i in 1 until CARD.size) CARD[i] else ThemeState.palette.surf
@Composable
private fun cardInk(i: Int) = if (i in 1 until CARD.size) INK else ThemeState.palette.text

// ---------------------------------------------------------------------------- the list

/** The month a note is filed under in the list ("This month", "September 2026"). */
private fun monthLabel(ms: Long): String {
    val c = java.util.Calendar.getInstance(); val n = java.util.Calendar.getInstance(); c.timeInMillis = ms
    if (c.get(java.util.Calendar.YEAR) == n.get(java.util.Calendar.YEAR) && c.get(java.util.Calendar.MONTH) == n.get(java.util.Calendar.MONTH)) return "This month"
    return java.text.SimpleDateFormat("MMMM yyyy", java.util.Locale.getDefault()).format(java.util.Date(ms))
}

/** The note's first line becomes the new name. */
private fun renamed(body: String, name: String): String {
    val lines = body.lines().toMutableList()
    val i = lines.indexOfFirst { it.isNotBlank() }
    if (i < 0) return "# $name"
    lines[i] = "# $name"
    return lines.joinToString("\n")
}

private fun shareNotes(ctx: Context, list: List<NoteRec>) {
    val text = list.joinToString("\n\n---\n\n") { it.body.replace(Regex("!\\[[^\\]]*\\]\\(nimg:[^)]*\\)\\n?"), "").trim() }
    val send = Intent(Intent.ACTION_SEND).setType("text/plain").putExtra(Intent.EXTRA_TEXT, text)
        .putExtra(Intent.EXTRA_SUBJECT, if (list.size == 1) list[0].title else "${list.size} notes")
    ctx.startActivity(Intent.createChooser(send, "Share").addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
}

/**
 * All notes as cards (grid or list) under month headings, pinned first. The menu button on the left opens the
 * drawer (all / favourites, import, sync, settings); a long press on a note gives rename, share, delete and
 * "select several".
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun NotesScreen(id: String, nav: NavHostController) {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    val store = remember(id) { NotesStore(ctx, id) }
    var notes by remember { mutableStateOf(store.all()) }
    var q by remember { mutableStateOf("") }
    var searching by remember { mutableStateOf(false) }
    var syncing by remember { mutableStateOf(false) }
    var msg by remember { mutableStateOf<String?>(null) }
    var favOnly by remember { mutableStateOf(false) }
    var menuOpen by remember { mutableStateOf(false) }
    val picked = remember { mutableStateListOf<String>() }
    var actionFor by remember { mutableStateOf<NoteRec?>(null) }
    var renaming by remember { mutableStateOf<NoteRec?>(null) }
    var deleting by remember { mutableStateOf<List<NoteRec>?>(null) }
    val drawer = rememberDrawerState(DrawerValue.Closed)
    val prefs = remember { ctx.getSharedPreferences("notes_ui", Context.MODE_PRIVATE) }
    var grid by remember { mutableStateOf(prefs.getBoolean("grid", true)) }
    var syncJob by remember { mutableStateOf<kotlinx.coroutines.Job?>(null) }
    fun sync() {
        if (syncJob?.isActive == true) return
        syncJob = scope.launch {
            syncing = true; msg = null
            runCatching { store.sync() }.onSuccess { msg = it.ifBlank { null } }.onFailure { msg = "Offline - your notes are kept on this phone and sync later. (${it.message ?: ""})" }
            notes = store.all(); syncing = false
        }
    }
    val import = rememberLauncherForActivityResult(ActivityResultContracts.OpenMultipleDocuments()) { uris ->
        if (uris.isNotEmpty()) scope.launch { val n = withContext(Dispatchers.IO) { var n = 0; for (u in uris) runCatching {
            val text = ctx.contentResolver.openInputStream(u)?.use { it.readBytes().toString(Charsets.UTF_8) } ?: return@runCatching
            val title = ctx.contentResolver.query(u, null, null, null, null)?.use { c ->
                if (c.moveToFirst()) c.getColumnIndex(android.provider.OpenableColumns.DISPLAY_NAME).takeIf { it >= 0 }?.let { c.getString(it) } else null
            }?.substringBeforeLast('.') ?: "Imported"
            Thread.sleep(2) // ids are made from the clock
            store.save(NoteRec(store.newId(), if (text.trimStart().startsWith("# ")) text else "# $title\n\n$text"))
            n++
        }; n }
            notes = store.all(); msg = "$n note${if (n == 1) "" else "s"} imported"; sync()
        }
    }
    LaunchedEffect(id) { notes = store.all(); sync() }
    // coming back from the editor
    val entry = nav.currentBackStackEntry
    LaunchedEffect(entry) { notes = store.all() }
    val selecting = picked.isNotEmpty()
    BackHandler(selecting) { picked.clear() }
    BackHandler(drawer.isOpen) { scope.launch { drawer.close() } }
    val shown = remember(notes, q, favOnly) {
        val words = q.lowercase().split(' ').filter { it.isNotBlank() }
        notes.filter { n -> (!favOnly || n.pin) && words.all { w -> Fuzzy.matches(w, n.body) } }
    }
    val groups = shown.groupBy { if (it.pin) "Favorites" else monthLabel(it.edited) }
    fun refresh() { notes = store.all(); NotesSync.later(ctx, id) }
    ModalNavigationDrawer(drawerState = drawer, gesturesEnabled = !selecting, drawerContent = {
        ModalDrawerSheet {
            Row(Modifier.fillMaxWidth().padding(start = 20.dp, end = 8.dp, top = 12.dp), verticalAlignment = Alignment.CenterVertically) {
                Text("Notes", fontSize = 22.sp, lineHeight = 27.sp, fontWeight = FontWeight.SemiBold, modifier = Modifier.weight(1f))
                IconButton(onClick = { scope.launch { drawer.close() }; nav.navigate("settings") }) { Icon(Icons.Default.Settings, "Settings") }
            }
            Spacer(Modifier.height(8.dp))
            NavigationDrawerItem(label = { Text("All notes") }, selected = !favOnly, badge = { Text("${notes.size}") }, icon = { Icon(Icons.Default.Menu, null) },
                onClick = { favOnly = false; scope.launch { drawer.close() } }, modifier = Modifier.padding(horizontal = 12.dp))
            NavigationDrawerItem(label = { Text("Favorites") }, selected = favOnly, badge = { Text("${notes.count { it.pin }}") }, icon = { Icon(Icons.Default.Star, null) },
                onClick = { favOnly = true; scope.launch { drawer.close() } }, modifier = Modifier.padding(horizontal = 12.dp))
            HorizontalDivider(Modifier.padding(16.dp))
            NavigationDrawerItem(label = { Text(if (grid) "Show as list" else "Show as grid") }, selected = false,
                onClick = { grid = !grid; prefs.edit().putBoolean("grid", grid).apply(); scope.launch { drawer.close() } }, modifier = Modifier.padding(horizontal = 12.dp))
            NavigationDrawerItem(label = { Text("Import text files") }, selected = false,
                onClick = { scope.launch { drawer.close() }; import.launch(arrayOf("text/*", "application/octet-stream")) }, modifier = Modifier.padding(horizontal = 12.dp))
            NavigationDrawerItem(label = { Text(if (syncing) "Syncing…" else "Sync now") }, selected = false,
                onClick = { if (syncing) return@NavigationDrawerItem; scope.launch { drawer.close() }; sync() }, modifier = Modifier.padding(horizontal = 12.dp))
        }
    }) {
        Scaffold(
            topBar = {
                Row(Modifier.fillMaxWidth().statusBarsPadding().padding(horizontal = 6.dp, vertical = 6.dp), verticalAlignment = Alignment.CenterVertically) {
                    if (selecting) {
                        IconButton(onClick = { picked.clear() }) { Icon(Icons.Default.Close, "Cancel") }
                        Text("${picked.size} selected", fontSize = 20.sp, fontWeight = FontWeight.SemiBold, modifier = Modifier.weight(1f))
                        TextButton(onClick = { picked.clear(); picked.addAll(shown.map { it.id }) }) { Text("All") }
                        IconButton(onClick = { shareNotes(ctx, notes.filter { it.id in picked }); picked.clear() }) { Icon(Icons.Default.Share, "Share") }
                        IconButton(onClick = { deleting = notes.filter { it.id in picked } }) { Icon(Icons.Default.Delete, "Delete") }
                    } else {
                        IconButton(onClick = { scope.launch { drawer.open() } }) { Icon(Icons.Default.Menu, "Menu") }
                        if (searching) {
                            SearchField(q, { q = it }, singleLine = true, placeholder = { Text("Search notes") }, modifier = Modifier.weight(1f), shape = RoundedCornerShape(24.dp))
                            IconButton(onClick = { searching = false; q = "" }) { Icon(Icons.Default.Close, "Close search") }
                        } else {
                            Text(if (favOnly) "Favorites" else "All notes", fontSize = 24.sp, lineHeight = 29.sp, fontWeight = FontWeight.SemiBold, modifier = Modifier.weight(1f), maxLines = 1, overflow = TextOverflow.Ellipsis)
                            IconButton(onClick = { searching = true }) { Icon(Icons.Default.Search, "Search") }
                            Box {
                                IconButton(onClick = { menuOpen = true }) { Icon(Icons.Default.MoreVert, "More") }
                                DropdownMenu(menuOpen, { menuOpen = false }) {
                                    DropdownMenuItem(text = { Text("Select notes") }, onClick = { menuOpen = false; shown.firstOrNull()?.let { picked.add(it.id) } })
                                    DropdownMenuItem(text = { Text(if (grid) "List view" else "Grid view") }, onClick = { menuOpen = false; grid = !grid; prefs.edit().putBoolean("grid", grid).apply() })
                                    DropdownMenuItem(text = { Text("Import") }, onClick = { menuOpen = false; import.launch(arrayOf("text/*", "application/octet-stream")) })
                                    DropdownMenuItem(text = { Text(if (syncing) "Syncing…" else "Sync") }, enabled = !syncing, onClick = { menuOpen = false; sync() })
                                }
                            }
                        }
                    }
                }
            },
            floatingActionButton = {
                if (!selecting) FloatingActionButton(onClick = { nav.navigate("note/${Uri.encode(id)}/new") }, shape = CircleShape) { Icon(Icons.Default.Edit, "New note") }
            },
        ) { pad ->
            Column(Modifier.padding(pad).fillMaxSize().padding(horizontal = 12.dp)) {
                msg?.let { Text(it, style = MaterialTheme.typography.bodySmall, color = ThemeState.palette.mute, modifier = Modifier.padding(vertical = 4.dp)) }
                if (shown.isEmpty()) Text(if (notes.isEmpty()) "No notes yet. Tap the pencil." else "Nothing found.", color = ThemeState.palette.mute, modifier = Modifier.padding(8.dp))
                LazyVerticalStaggeredGrid(StaggeredGridCells.Fixed(if (grid) 2 else 1), Modifier.fillMaxSize(),
                    verticalItemSpacing = 10.dp, horizontalArrangement = Arrangement.spacedBy(10.dp), contentPadding = PaddingValues(bottom = 96.dp)) {
                    groups.forEach { (label, list) ->
                        item(key = "h-$label", span = StaggeredGridItemSpan.FullLine) { Text(label, fontWeight = FontWeight.SemiBold, fontSize = 15.sp, modifier = Modifier.padding(start = 6.dp, top = 12.dp, bottom = 2.dp)) }
                        itemsSafe(list, key = { it.id }) { n ->
                            NoteCard(id, n, picked = n.id in picked, selecting = selecting,
                                open = { if (selecting) { if (n.id in picked) picked.remove(n.id) else picked.add(n.id) } else nav.navigate("note/${Uri.encode(id)}/${Uri.encode(n.id)}") },
                                hold = { if (selecting) { if (n.id in picked) picked.remove(n.id) else picked.add(n.id) } else actionFor = n })
                        }
                    }
                }
            }
        }
    }
    actionFor?.let { n ->
        AlertDialog(onDismissRequest = { actionFor = null }, title = { Text(n.title, maxLines = 1, overflow = TextOverflow.Ellipsis) }, text = {
            Column {
                for ((label, act) in listOf<Pair<String, () -> Unit>>(
                    "Rename" to { renaming = n },
                    "Share" to { shareNotes(ctx, listOf(n)) },
                    (if (n.pin) "Remove from favorites" else "Add to favorites") to { store.save(n.copy(pin = !n.pin)); refresh() },
                    "Select several" to { picked.add(n.id) },
                    "Delete" to { deleting = listOf(n) },
                )) Text(label, Modifier.fillMaxWidth().clickable { actionFor = null; act() }.padding(vertical = 12.dp), fontSize = 16.sp)
            }
        }, confirmButton = { TextButton(onClick = { actionFor = null }) { Text("Cancel") } })
    }
    renaming?.let { n ->
        var name by remember(n.id) { mutableStateOf(n.title) }
        AlertDialog(onDismissRequest = { renaming = null }, title = { Text("Rename note") },
            text = { OutlinedTextField(name, { name = it }, singleLine = true) },
            confirmButton = { TextButton(enabled = name.isNotBlank(), onClick = { store.save(n.copy(body = renamed(n.body, name.trim()))); renaming = null; refresh() }) { Text("Rename") } },
            dismissButton = { TextButton(onClick = { renaming = null }) { Text("Cancel") } })
    }
    deleting?.let { list ->
        AlertDialog(onDismissRequest = { deleting = null }, title = { Text(if (list.size == 1) "Delete “${list[0].title}”?" else "Delete ${list.size} notes?") },
            text = { Text("They are removed from this phone and the PC.") },
            confirmButton = { TextButton(onClick = { list.forEach { store.delete(it.id) }; picked.clear(); deleting = null; refresh() }) { Text("Delete") } },
            dismissButton = { TextButton(onClick = { deleting = null }) { Text("Cancel") } })
    }
}

@OptIn(ExperimentalFoundationApi::class)
@Composable
private fun NoteCard(server: String, n: NoteRec, picked: Boolean, selecting: Boolean, open: () -> Unit, hold: () -> Unit) {
    val ctx = LocalContext.current
    val ink = cardInk(n.color)
    val pic by produceState<Bitmap?>(null, n.image) { value = n.image?.let { NoteImages.get(ctx, server, it) } }
    val shape = RoundedCornerShape(20.dp)
    Column(Modifier.fillMaxWidth().combinedClickable(onClick = open, onLongClick = hold), horizontalAlignment = Alignment.CenterHorizontally) {
        Box(Modifier.fillMaxWidth()) {
            Column(Modifier.fillMaxWidth().heightIn(min = 110.dp).clip(shape).background(cardColor(n.color))
                .then(if (picked) Modifier.border(2.dp, ThemeState.palette.acc, shape) else Modifier)) {
                pic?.let { Image(it.asImageBitmap(), null, Modifier.fillMaxWidth().heightIn(max = 160.dp), contentScale = ContentScale.Crop) }
                val text = remember(n.body) { n.body.replace(CARD_PICTURE, "").replace(CARD_HEADING, "").replace(CARD_MARKS, "").trim() }
                if (text.isNotBlank()) Text(text, color = ink, fontSize = 14.sp, lineHeight = 20.sp, maxLines = 8, overflow = TextOverflow.Ellipsis, modifier = Modifier.padding(16.dp))
            }
            if (selecting) Box(Modifier.align(Alignment.TopStart).padding(8.dp).size(22.dp).clip(CircleShape)
                .background(if (picked) ThemeState.palette.acc else Color.Black.copy(alpha = .35f)), contentAlignment = Alignment.Center) {
                if (picked) Icon(Icons.Default.Check, null, tint = ThemeState.palette.bg, modifier = Modifier.size(16.dp))
            }
            if (n.pin && !selecting) Icon(Icons.Default.Star, "Favorite", tint = ink.copy(alpha = .7f), modifier = Modifier.align(Alignment.TopEnd).padding(8.dp).size(16.dp))
        }
        Text(n.title, fontWeight = FontWeight.SemiBold, fontSize = 15.sp, maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.padding(top = 8.dp, start = 4.dp, end = 4.dp))
        Text(java.text.SimpleDateFormat("dd/MM", java.util.Locale.getDefault()).format(java.util.Date(n.edited)) + if (n.dirty) "  ●" else "",
            color = ThemeState.palette.mute, fontSize = 12.sp, modifier = Modifier.padding(bottom = 6.dp))
    }
}

// ---------------------------------------------------------------------------- the editor

private fun styled(text: String, base: Color): AnnotatedString = buildAnnotatedString {
    append(text)
    var pos = 0
    text.split('\n').forEachIndexed { i, line ->
        val end = pos + line.length
        when {
            i == 0 && line.isNotBlank() || line.startsWith("#") -> addStyle(SpanStyle(fontWeight = FontWeight.Bold, fontSize = if (i == 0) 22.sp else 19.sp), pos, end)
        }
        BOLD.findAll(line).forEach { addStyle(SpanStyle(fontWeight = FontWeight.Bold), pos + it.range.first, pos + it.range.last + 1) }
        ITALIC.findAll(line).forEach { addStyle(SpanStyle(fontStyle = FontStyle.Italic), pos + it.range.first, pos + it.range.last + 1) }
        PICTURE.findAll(line).forEach { addStyle(SpanStyle(color = base.copy(alpha = .4f), fontSize = 11.sp), pos + it.range.first, pos + it.range.last + 1) }
        pos = end + 1
    }
}

private class NoteStyle(val ink: Color) : VisualTransformation {
    override fun filter(text: AnnotatedString) = androidx.compose.ui.text.input.TransformedText(styled(text.text, ink), OffsetMapping.Identity)
}

/** The inline marks of one line (**bold**, *italic*, ~~strike~~) for the reading view. */
private fun inline(line: String): AnnotatedString = buildAnnotatedString {
    var at = 0
    INLINE.findAll(line).forEach { m ->
        append(line.substring(at, m.range.first))
        when {
            m.groups[1] != null -> withStyle(SpanStyle(fontWeight = FontWeight.Bold)) { append(m.groupValues[1]) }
            m.groups[2] != null -> withStyle(SpanStyle(fontStyle = FontStyle.Italic)) { append(m.groupValues[2]) }
            else -> withStyle(SpanStyle(textDecoration = TextDecoration.LineThrough)) { append(m.groupValues[3]) }
        }
        at = m.range.last + 1
    }
    append(line.substring(at))
}

/** Enter on a list line carries the list on (or ends it when the line is empty). */
private fun continueList(old: TextFieldValue, new: TextFieldValue): TextFieldValue {
    if (new.text.length != old.text.length + 1 || new.selection.start == 0 || new.text[new.selection.start - 1] != '\n') return new
    val at = new.selection.start - 1
    val lineStart = new.text.lastIndexOf('\n', at - 1) + 1
    val line = new.text.substring(lineStart, at)
    val m = Regex("^(- \\[[ xX]\\] |- )").find(line) ?: return new
    return if (line.length == m.value.length) {   // an empty item: stop the list
        val t = new.text.removeRange(lineStart, at + 1).let { it }
        TextFieldValue(t.substring(0, lineStart) + "\n" + t.substring(lineStart), TextRange(lineStart + 1))
    } else {
        val prefix = if (m.value.startsWith("- [")) "- [ ] " else "- "
        TextFieldValue(new.text.substring(0, at + 1) + prefix + new.text.substring(at + 1), TextRange(at + 1 + prefix.length))
    }
}

private fun TextFieldValue.wrap(mark: String): TextFieldValue {
    val s = selection.min; val e = selection.max
    return if (s == e) copy(text = text.substring(0, s) + mark + mark + text.substring(e), selection = TextRange(s + mark.length))
    else copy(text = text.substring(0, s) + mark + text.substring(s, e) + mark + text.substring(e), selection = TextRange(s + mark.length, e + mark.length))
}

private fun TextFieldValue.linePrefix(prefix: String): TextFieldValue {
    val s = selection.min
    val ls = text.lastIndexOf('\n', s - 1) + 1
    val le = text.indexOf('\n', s).let { if (it < 0) text.length else it }
    val line = text.substring(ls, le)
    val strip = Regex("^(#{1,3} |- \\[[ xX]\\] |- )").find(line)?.value ?: ""
    val nl = if (strip == prefix) line.removePrefix(strip) else prefix + line.removePrefix(strip)
    return copy(text = text.substring(0, ls) + nl + text.substring(le), selection = TextRange(ls + nl.length))
}

private fun TextFieldValue.insertAtCursor(s: String): TextFieldValue {
    val i = selection.min
    val before = text.substring(0, i); val after = text.substring(selection.max)
    val pre = if (before.isEmpty() || before.endsWith("\n")) "" else "\n"
    return copy(text = before + pre + s + after, selection = TextRange(before.length + pre.length + s.length))
}

/** One note: reading view (tap a checkbox to tick it, tap the text to edit) and the editor with its toolbar. */
@Composable
fun NoteEditorScreen(id: String, nid: String, nav: NavHostController) {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    val store = remember(id) { NotesStore(ctx, id) }
    val noteId = remember(nid) { if (nid == "new") store.newId() else nid }
    val first = remember(noteId) { store.get(noteId) }
    var text by remember { mutableStateOf(TextFieldValue(first?.body ?: "")) }
    var pin by remember { mutableStateOf(first?.pin ?: false) }
    var color by remember { mutableIntStateOf(first?.color ?: 0) }
    var editing by remember { mutableStateOf(first == null || first.body.isBlank()) }
    var menu by remember { mutableStateOf(false) }
    var colors by remember { mutableStateOf(false) }
    var draw by remember { mutableStateOf(false) }
    var confirmDelete by remember { mutableStateOf(false) }
    var busy by remember { mutableStateOf<String?>(null) }
    var deleted by remember { mutableStateOf(false) }
    var changed by remember { mutableStateOf(false) }
    val focus = remember { androidx.compose.ui.focus.FocusRequester() }
    /** The text this page last read or stored: a different one on disk came from another device. */
    var lastBody by remember { mutableStateOf(first?.body) }

    fun persist() {
        if (deleted) return
        if (text.text.isBlank() && first == null) return                     // never keep an empty new note
        if (!changed && first != null) return
        val kept = store.get(noteId)
        // a sync may have sent our own text meanwhile; with the old time the next sync would see a conflict
        val base = if (kept != null && kept.body == lastBody) kept.base else first?.base ?: kept?.base ?: 0
        store.save(NoteRec(noteId, text.text, pin, color, base = base))
        lastBody = text.text
        changed = false
    }
    LaunchedEffect(text.text, pin, color) { if (changed) { delay(1200); persist() } }
    DisposableEffect(Unit) { onDispose { persist(); NotesSync.later(ctx, id) } }
    LaunchedEffect(editing) { if (editing) runCatching { focus.requestFocus() } }

    suspend fun addImage(bytes: ByteArray) {
        busy = "Adding picture…"
        runCatching { Repo.noteImageAdd(id, bytes) }
            .onSuccess { text = text.insertAtCursor("![](nimg:$it)\n"); changed = true; editing = true }
            .onFailure { android.widget.Toast.makeText(ctx, "Pictures need a connection to the server. ${it.message ?: ""}", android.widget.Toast.LENGTH_LONG).show() }
        busy = null
    }
    val pick = rememberLauncherForActivityResult(ActivityResultContracts.GetContent()) { uri ->
        if (uri != null) scope.launch { withContext(Dispatchers.IO) { NoteImages.shrink(ctx, uri) }?.let { addImage(it) } }
    }

    val bg = ThemeState.palette.bg
    val paper = if (color in 1 until CARD.size) CARD[color] else bg
    val ink = if (color in 1 until CARD.size) INK else ThemeState.palette.text
    Column(Modifier.fillMaxSize().background(paper).statusBarsPadding().imePadding().navigationBarsPadding()) {
        Row(Modifier.fillMaxWidth().padding(horizontal = 4.dp), verticalAlignment = Alignment.CenterVertically) {
            TextButton(onClick = { nav.popBackStack() }) { Text("←", color = ink, fontSize = 20.sp) }
            Spacer(Modifier.weight(1f))
            busy?.let { Text(it, color = ink.copy(alpha = .6f), fontSize = 12.sp) }
            TextButton(onClick = { pin = !pin; changed = true }) { IconText(if (pin) "📌" else "📍", fontSize = 18.sp) }
            TextButton(onClick = { editing = !editing; if (!editing) persist() }) { Text(if (editing) "Done" else "Edit", color = ink) }
            Box {
                TextButton(onClick = { menu = true }) { Text("⋮", color = ink, fontSize = 20.sp) }
                DropdownMenu(menu, { menu = false }) {
                    DropdownMenuItem(text = { Text("Colour") }, onClick = { menu = false; colors = true })
                    DropdownMenuItem(text = { Text("Share as text") }, onClick = {
                        menu = false
                        ctx.startActivity(Intent.createChooser(Intent(Intent.ACTION_SEND).setType("text/plain").putExtra(Intent.EXTRA_TEXT, text.text), null))
                    })
                    DropdownMenuItem(text = { Text("Delete", color = Bad) }, onClick = { menu = false; confirmDelete = true })
                }
            }
        }
        if (editing) {
            BasicTextField(text, { text = continueList(text, it); changed = true },
                Modifier.weight(1f).fillMaxWidth().padding(horizontal = 16.dp).focusRequester(focus).verticalScroll(rememberScrollState()),
                textStyle = TextStyle(color = ink, fontSize = 16.sp, lineHeight = 24.sp), cursorBrush = SolidColor(ink),
                visualTransformation = NoteStyle(ink),
                decorationBox = { inner -> Box { if (text.text.isEmpty()) Text("Title\nWrite something…", color = ink.copy(alpha = .4f), fontSize = 16.sp, lineHeight = 24.sp); inner() } })
            Row(Modifier.fillMaxWidth().background(ThemeState.palette.fill).sideScroll().padding(horizontal = 6.dp),
                verticalAlignment = Alignment.CenterVertically) {
                val tc = ThemeState.palette.text
                @Composable fun Tool(label: String, weight: FontWeight = FontWeight.Normal, on: () -> Unit) =
                    TextButton(onClick = { on(); changed = true }) { Text(label, color = tc, fontWeight = weight, fontSize = 17.sp) }
                Tool("B", FontWeight.Black) { text = text.wrap("**") }
                Tool("I") { text = text.wrap("*") }
                Tool("H") { text = text.linePrefix("# ") }
                Tool("•") { text = text.linePrefix("- ") }
                Tool("☑") { text = text.linePrefix("- [ ] ") }
                TextButton(onClick = { pick.launch("image/*") }) { IconText("🖼", fontSize = 18.sp) }
                TextButton(onClick = { draw = true }) { IconText("✎", fontSize = 20.sp, color = tc) }
            }
        } else {
            NoteView(id, text.text, ink, Modifier.weight(1f), onEdit = { editing = true }) { line ->
                // tick or untick the checkbox on that line
                val lines = text.text.split('\n').toMutableList()
                lines[line] = lines[line].let { l -> if (Regex("^(\\s*- \\[) \\]").containsMatchIn(l)) l.replaceFirst("[ ]", "[x]") else l.replaceFirst(Regex("\\[[xX]\\]"), "[ ]") }
                text = TextFieldValue(lines.joinToString("\n")); changed = true; persist()
            }
        }
    }
    if (colors) AlertDialog(onDismissRequest = { colors = false }, confirmButton = { TextButton(onClick = { colors = false }) { Text("Close") } },
        title = { Text("Note colour") }, text = {
            Row(Modifier.sideScroll(), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                CARD.indices.forEach { i ->
                    Box(Modifier.size(38.dp).clip(CircleShape).background(if (i == 0) ThemeState.palette.fill else CARD[i])
                        .clickable { color = i; changed = true; colors = false }, contentAlignment = Alignment.Center) { if (i == color) IconText("✓", color = INK) }
                }
            }
        })
    if (confirmDelete) AlertDialog(onDismissRequest = { confirmDelete = false },
        confirmButton = { TextButton(onClick = { confirmDelete = false; deleted = true; store.delete(noteId); NotesSync.later(ctx, id); nav.popBackStack() }) { Text("Delete", color = Bad) } },
        dismissButton = { TextButton(onClick = { confirmDelete = false }) { Text("Cancel") } }, title = { Text("Delete this note?") })
    if (draw) DrawDialog(onCancel = { draw = false }) { png -> draw = false; scope.launch { addImage(png) } }
}


/** The reading view: headings, ticking checklists, bullets, pictures. */
@Composable
private fun NoteView(server: String, body: String, ink: Color, modifier: Modifier, onEdit: () -> Unit, onTick: (Int) -> Unit) {
    val lines = remember(body) { body.split('\n') }
    LazyColumn(modifier.fillMaxWidth().clickable(onClick = onEdit), contentPadding = PaddingValues(16.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
        itemsIndexed(lines) { i, l ->
            val img = NoteRec.IMG.find(l)
            val box = Regex("^(\\s*)- \\[([ xX])\\] (.*)").find(l)
            when {
                img != null -> {
                    val ctx = LocalContext.current
                    val bmp by produceState<Bitmap?>(null, img.groupValues[1]) { value = NoteImages.get(ctx, server, img.groupValues[1]) }
                    bmp?.let { Image(it.asImageBitmap(), null, Modifier.fillMaxWidth().clip(RoundedCornerShape(10.dp)), contentScale = ContentScale.FillWidth) }
                        ?: Text("[picture]", color = ink.copy(alpha = .5f))
                }
                box != null -> Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.padding(start = (box.groupValues[1].length * 6).dp)) {
                    Checkbox(box.groupValues[2] != " ", { onTick(i) }, colors = CheckboxDefaults.colors(checkedColor = ThemeState.palette.acc, uncheckedColor = ink.copy(alpha = .6f)))
                    Text(inline(box.groupValues[3]), color = ink.copy(alpha = if (box.groupValues[2] != " ") .5f else 1f), fontSize = 16.sp,
                        textDecoration = if (box.groupValues[2] != " ") TextDecoration.LineThrough else null)
                }
                l.startsWith("### ") || l.startsWith("## ") || l.startsWith("# ") || (i == 0 && l.isNotBlank()) ->
                    Text(inline(l.trimStart('#', ' ')), color = ink, fontWeight = FontWeight.Bold, fontSize = if (i == 0) 24.sp else 19.sp, modifier = Modifier.padding(top = if (i == 0) 0.dp else 8.dp))
                l.startsWith("- ") -> Text(inline("•  " + l.drop(2)), color = ink, fontSize = 16.sp, lineHeight = 24.sp)
                l.isBlank() -> Spacer(Modifier.height(8.dp))
                else -> Text(inline(l), color = ink, fontSize = 16.sp, lineHeight = 24.sp)
            }
        }
    }
}

// ---------------------------------------------------------------------------- handwriting

private class Ink(val color: Color, val width: Float) { val pts = mutableStateListOf<Offset>() }

/** A sheet to write or draw on with a finger or pen; Save adds it to the note as a picture. */
@Composable
private fun DrawDialog(onCancel: () -> Unit, onSave: (ByteArray) -> Unit) {
    val strokes = remember { mutableStateListOf<Ink>() }
    var color by remember { mutableStateOf(Color.Black) }
    var width by remember { mutableFloatStateOf(6f) }
    var size by remember { mutableStateOf(androidx.compose.ui.unit.IntSize(1, 1)) }
    Dialog(onDismissRequest = onCancel, properties = DialogProperties(usePlatformDefaultWidth = false)) {
        Column(Modifier.fillMaxSize().background(Color.White).statusBarsPadding().navigationBarsPadding()) {
            Row(Modifier.fillMaxWidth().padding(4.dp), verticalAlignment = Alignment.CenterVertically) {
                TextButton(onClick = onCancel) { Text("Cancel", color = Color.Black) }
                TextButton(onClick = { if (strokes.isNotEmpty()) strokes.removeAt(strokes.size - 1) }) { Text("Undo", color = Color.Black) }
                TextButton(onClick = { strokes.clear() }) { Text("Clear", color = Color.Black) }
                Spacer(Modifier.weight(1f))
                TextButton(onClick = { onSave(render(strokes.toList(), size.width, size.height)) }, enabled = strokes.isNotEmpty()) { Text("Save", fontWeight = FontWeight.Bold) }
            }
            Canvas(Modifier.weight(1f).fillMaxWidth().background(Color(0xFFFFFEFA))
                .onSizeChanged { size = it }
                .pointerInput(color, width) {
                    detectDragGestures(onDragStart = { strokes.add(Ink(color, width).also { s -> s.pts.add(it) }) },
                        onDrag = { ch, _ -> strokes.lastOrNull()?.pts?.add(ch.position); ch.consume() })
                }) {
                strokes.forEach { s ->
                    if (s.pts.size == 1) drawCircle(s.color, s.width / 2, s.pts[0])
                    else s.pts.zipWithNext().forEach { (a, b) -> drawLine(s.color, a, b, s.width, StrokeCap.Round) }
                }
            }
            Row(Modifier.fillMaxWidth().padding(8.dp), horizontalArrangement = Arrangement.spacedBy(10.dp), verticalAlignment = Alignment.CenterVertically) {
                listOf(Color.Black, Color(0xFF1E5EFF), Color(0xFFD62828), Color(0xFF1B9E4B), Color(0xFFF59E0B), Color.White).forEach { c ->
                    Box(Modifier.size(32.dp).clip(CircleShape).background(c).clickable { color = c; if (c == Color.White) width = 24f else if (width > 14f) width = 6f }
                        .then(if (c == color) Modifier.background(Color.Transparent) else Modifier), contentAlignment = Alignment.Center) {
                        if (c == color) Text(if (c == Color.White) "▭" else "✓", color = if (c == Color.Black || c == Color(0xFF1E5EFF)) Color.White else Color.Black, fontSize = 14.sp)
                        else if (c == Color.White) Text("▭", color = Color.Gray, fontSize = 14.sp)
                    }
                }
                Spacer(Modifier.weight(1f))
                listOf(3f, 6f, 12f).forEach { w -> TextButton(onClick = { width = w }) { Text("●", fontSize = (8 + w).sp, color = if (width == w) Color.Black else Color.LightGray) } }
            }
        }
    }
}

private fun render(strokes: List<Ink>, w: Int, h: Int): ByteArray {
    val scale = 1200f / w.coerceAtLeast(1)
    val bmp = Bitmap.createBitmap(1200, (h * scale).toInt().coerceAtLeast(1), Bitmap.Config.ARGB_8888)
    val c = android.graphics.Canvas(bmp)
    c.drawColor(android.graphics.Color.rgb(255, 254, 250))
    val p = android.graphics.Paint(android.graphics.Paint.ANTI_ALIAS_FLAG).apply { strokeCap = android.graphics.Paint.Cap.ROUND; style = android.graphics.Paint.Style.STROKE }
    strokes.forEach { s ->
        p.color = android.graphics.Color.argb(255, (s.color.red * 255).toInt(), (s.color.green * 255).toInt(), (s.color.blue * 255).toInt())
        p.strokeWidth = s.width * scale
        if (s.pts.size == 1) { p.style = android.graphics.Paint.Style.FILL; c.drawCircle(s.pts[0].x * scale, s.pts[0].y * scale, s.width * scale / 2, p); p.style = android.graphics.Paint.Style.STROKE }
        else s.pts.zipWithNext().forEach { (a, b) -> c.drawLine(a.x * scale, a.y * scale, b.x * scale, b.y * scale, p) }
    }
    return ByteArrayOutputStream().also { bmp.compress(Bitmap.CompressFormat.PNG, 100, it) }.toByteArray()
}
