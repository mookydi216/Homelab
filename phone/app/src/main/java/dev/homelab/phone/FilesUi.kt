@file:kotlin.OptIn(androidx.compose.foundation.ExperimentalFoundationApi::class, androidx.compose.material3.ExperimentalMaterial3Api::class)

package dev.homelab.phone

import android.content.Context
import android.content.Intent
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.net.Uri
import android.provider.DocumentsContract
import android.util.LruCache
import android.webkit.MimeTypeMap
import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.annotation.OptIn
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.items
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.pager.HorizontalPager
import androidx.compose.foundation.pager.rememberPagerState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.Menu
import androidx.compose.material.icons.filled.MoreVert
import androidx.compose.material.icons.filled.Search
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.DrawerValue
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.ModalDrawerSheet
import androidx.compose.material3.ModalNavigationDrawer
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.TextButton
import androidx.compose.material3.rememberDrawerState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.media3.common.C
import androidx.media3.common.MediaItem
import androidx.media3.common.PlaybackException
import androidx.media3.common.Player
import androidx.media3.common.util.UnstableApi
import androidx.media3.datasource.BaseDataSource
import androidx.media3.datasource.DataSource
import androidx.media3.datasource.DataSpec
import androidx.media3.exoplayer.source.ProgressiveMediaSource
import androidx.media3.ui.PlayerView
import androidx.navigation.NavHostController
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.sync.Semaphore
import kotlinx.coroutines.sync.withPermit
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.io.File
import java.io.OutputStream

/*
 * Files (2.60, owner request 2026-11-11: "a complete graphical file manager and searcher inside the app, a new tab in
 * the Library"): the server's disks and folders, laid out like the phone's own Files app - breadcrumb, Images / Audio /
 * Videos / Documents chips, two-column folder grid or a list, side drawer with Recent, the kinds, Downloads and every
 * storage location with its free space. Server side: /v1/files/... (manager devices only).
 */

private val P get() = ThemeState.palette

data class FRoot(val id: String, val name: String, val hint: String, val total: Long, val free: Long, val used: Long, val kind: String) {
    companion object {
        fun of(o: JSONObject) = FRoot(o.optString("id"), o.optString("name").ifBlank { o.optString("id") }, o.optString("path_hint"),
            o.optLong("total"), o.optLong("free"), if (o.has("used") && !o.isNull("used")) o.optLong("used") else (o.optLong("total") - o.optLong("free")).coerceAtLeast(0),
            o.optString("kind"))
    }
}

data class FEntry(val root: String, val path: String, val name: String, val dir: Boolean, val size: Long, val mtime: Long, val kind: String) {
    val key get() = "$root|$path"

    companion object {
        fun child(root: String, parent: String, o: JSONObject): FEntry {
            val n = o.optString("name")
            val dir = o.optBoolean("dir") || o.optString("kind") == "dir"
            return FEntry(root, joinPath(parent, n), n, dir, o.optLong("size"), o.optLong("mtime"), if (dir) "dir" else o.optString("kind").ifBlank { kindOf(n) })
        }

        fun hit(o: JSONObject): FEntry {
            val p = o.optString("path").trimStart('/')
            val n = o.optString("name").ifBlank { p.substringAfterLast('/') }
            val dir = o.optBoolean("dir") || o.optString("kind") == "dir"
            return FEntry(o.optString("root"), p, n, dir, o.optLong("size"), o.optLong("mtime"), if (dir) "dir" else o.optString("kind").ifBlank { kindOf(n) })
        }
    }
}

fun joinPath(parent: String, name: String) = if (parent.isBlank() || parent == "/") name else parent.trimEnd('/') + "/" + name

/** Gaming PC folders are bridged read-only by the agent; never offer writes to them. */
private fun isGamingRoot(root: String) = root.startsWith("gpc:")

private val KIND_EXT = mapOf(
    "image" to "jpg jpeg png gif webp heic heif avif bmp tif tiff dng raw cr2 nef arw svg",
    "audio" to "mp3 flac wav m4a m4b aac ogg opus wma",
    "video" to "mp4 m4v mov mkv avi webm wmv flv mpg mpeg ts 3gp",
    "document" to "pdf epub mobi azw3 txt md rtf doc docx odt xls xlsx ods ppt pptx odp csv",
    "archive" to "zip 7z rar tar gz tgz bz2 xz iso",
    "apk" to "apk",
    "code" to "py kt java js ts c h cpp sh json xml html htm css yaml yml toml ini conf log",
).flatMap { (k, v) -> v.split(" ").map { it to k } }.toMap()

fun kindOf(name: String) = KIND_EXT[name.substringAfterLast('.', "").lowercase()] ?: "other"

fun mimeOf(name: String): String =
    MimeTypeMap.getSingleton().getMimeTypeFromExtension(name.substringAfterLast('.', "").lowercase()) ?: "application/octet-stream"

/** The permanent-delete button always asks twice; it must never look like the normal trash action. */
fun permanentDeleteQuestion(count: Int, hasFolder: Boolean) =
    "PERMANENTLY delete $count item(s)? They cannot be restored." + if (hasFolder) " Folders go with everything in them." else ""

fun bytesLabel(b: Long): String = when {
    b >= 1_000_000_000_000 -> "%.1f TB".format(b / 1e12)
    b >= 1_000_000_000 -> "%.1f GB".format(b / 1e9)
    else -> sizeLabel(b)
}

private fun dateLabel(mtime: Long): String {
    if (mtime <= 0) return ""
    val ms = if (mtime < 100_000_000_000L) mtime * 1000 else mtime
    return java.text.SimpleDateFormat("d MMM yyyy", java.util.Locale.getDefault()).format(java.util.Date(ms))
}

private fun kindIcon(kind: String) = when (kind) {
    "dir" -> Ico.FOLDER; "image" -> Ico.PHOTO; "audio" -> Ico.MUSIC; "video" -> Ico.MOVIES; "archive" -> Ico.BOX
    "apk" -> Ico.APPS; "code" -> Ico.TERMINAL; else -> Ico.NOTES
}

/** The kind chips, in the order the phone's own Files app shows them. */
private val KINDS = listOf("image" to "Images", "audio" to "Audio", "video" to "Videos", "document" to "Documents",
    "archive" to "Archives", "apk" to "APKs")

// ---------------------------------------------------------------------------- thumbnails

/** True when the server really has no picture ([e] null: it sent something that is no picture). A lost connection may work next time. */
internal fun noPicture(e: Throwable?) = e == null || (e is Api.HttpError && e !is Api.NoServer)

private object FThumbs {
    val cache = object : LruCache<String, Bitmap>(20 * 1024 * 1024) { override fun sizeOf(key: String, value: Bitmap) = value.byteCount }
    val gate = Semaphore(4)
    val failed = HashSet<String>()

    suspend fun get(id: String, e: FEntry, size: Int): Bitmap? {
        val key = "$id|${e.key}|${e.mtime}|$size"
        cache.get(key)?.let { return it }
        if (key in failed) return null
        val disk = "f|$key"   // 3.24 (B5): also kept on the phone between app starts
        if (size <= 320) withContext(Dispatchers.IO) { ThumbDisk.get(disk) }?.let { bytes ->
            withContext(Dispatchers.Default) { BitmapFactory.decodeByteArray(bytes, 0, bytes.size) }?.let { cache.put(key, it); return it }
        }
        return gate.withPermit {
            val r = attempt {
                val bytes = Repo.filesThumb(id, e.root, e.path, size)
                if (size <= 320) withContext(Dispatchers.IO) { ThumbDisk.put(disk, bytes) }
                withContext(Dispatchers.Default) { BitmapFactory.decodeByteArray(bytes, 0, bytes.size) }
            }
            r.getOrNull()?.also { cache.put(key, it) } ?: run { if (noPicture(r.exceptionOrNull())) failed += key; null }
        }
    }
}

@Composable
private fun FileThumb(id: String, e: FEntry, modifier: Modifier, iconSize: Int = 34) {
    var bmp by remember(e.key, e.mtime) { mutableStateOf<Bitmap?>(null) }
    if (e.kind == "image" || e.kind == "video") LaunchedEffect(e.key, e.mtime) { bmp = FThumbs.get(id, e, 320) }
    Box(modifier.background(P.fill), contentAlignment = Alignment.Center) {
        val b = bmp
        if (b != null) Image(b.asImageBitmap(), e.name, Modifier.fillMaxSize(), contentScale = ContentScale.Crop)
        else LineIcon(kindIcon(e.kind), if (e.dir) P.acc else P.mute, iconSize.dp)
        if (e.kind == "video" && b != null) LineIcon(Ico.PLAY, Color.White, 22.dp)
    }
}

// ---------------------------------------------------------------------------- background work (downloads, uploads)

/** Long copies run here, so they keep going when you leave the screen; [status] is the line the screen shows. */
object FileTasks {
    val status = MutableStateFlow<String?>(null)
    val busy = MutableStateFlow(false)
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)

    fun run(start: String, block: suspend (say: (String) -> Unit) -> String) {
        if (busy.value) { status.value = "Wait for the copy that is running: " + (status.value ?: ""); return }
        busy.value = true
        status.value = start
        scope.launch {
            status.value = runCatching { block { status.value = it } }.getOrElse { "Stopped: " + friendlyError(it) }
            busy.value = false
        }
    }
}

/** A server file into [out], 4 MB at a time. */
suspend fun copyFile(id: String, e: FEntry, out: OutputStream, progress: (Long) -> Unit) {
    val piece = 4 shl 20
    var off = 0L
    while (true) {
        val b = Repo.filesRead(id, e.root, e.path, off, piece)
        if (b.isEmpty()) break
        out.write(b)
        off += b.size
        progress(off)
        if ((e.size > 0 && off >= e.size) || b.size < piece) break
    }
}

private fun pct(done: Long, total: Long) = if (total > 0) " ${(done * 100 / total).coerceIn(0, 100)}%" else ""

/** Saves files and whole folders into a folder the user picked on the phone. Returns how many files were written. */
private suspend fun saveInto(ctx: Context, id: String, e: FEntry, dir: Uri, say: (String) -> Unit): Int {
    val cr = ctx.contentResolver
    if (e.dir) {
        val sub = DocumentsContract.createDocument(cr, dir, DocumentsContract.Document.MIME_TYPE_DIR, e.name) ?: return 0
        var n = 0
        Repo.filesList(id, e.root, e.path, "name", false)?.optJSONArray("entries").objects()
            .forEach { n += saveInto(ctx, id, FEntry.child(e.root, e.path, it), sub, say) }
        return n
    }
    val doc = DocumentsContract.createDocument(cr, dir, mimeOf(e.name), e.name) ?: return 0
    cr.openOutputStream(doc)?.use { out -> copyFile(id, e, out) { say("Downloading ${e.name}" + pct(it, e.size) + routeSuffix(id)) } }
    return 1
}

/** Which server file each cached copy is: another folder can hold a file of the same name and size. */
private val cachedFrom = java.util.concurrent.ConcurrentHashMap<String, String>()

/** A server file in the app's cache (for "open with" and installing APKs); a complete earlier copy is reused. */
private suspend fun toCache(ctx: Context, id: String, e: FEntry, say: (String) -> Unit): File {
    val dir = File(ctx.cacheDir, "open").apply { mkdirs() }
    dir.listFiles()?.filter { System.currentTimeMillis() - it.lastModified() > 86_400_000L }?.forEach { it.delete() }
    val f = File(dir, e.name.replace('/', '_'))
    val source = "$id|${e.key}|${e.mtime}"
    if (e.size > 0 && f.length() == e.size && cachedFrom[f.path] == source) return f
    cachedFrom.remove(f.path)
    val part = File(dir, f.name + ".part")
    part.outputStream().use { out -> copyFile(id, e, out) { say("Getting ${e.name}" + pct(it, e.size)) } }
    if (part.renameTo(f)) cachedFrom[f.path] = source
    return f
}

/** Hands a cached file to another app (documents) or the package installer (APKs). */
fun openLocal(ctx: Context, f: File, mime: String): String? = runCatching {
    val uri = androidx.core.content.FileProvider.getUriForFile(ctx, ctx.packageName + ".files", f)
    val i = Intent(Intent.ACTION_VIEW).setDataAndType(uri, mime).addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_ACTIVITY_NEW_TASK)
    ctx.startActivity(if (mime == "application/vnd.android.package-archive") i else Intent.createChooser(i, "Open ${f.name} with").addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
    null
}.getOrElse { "No app on this phone opens ${f.name}" }

/** The server's virus scan stopped an upload (refused, or kept in quarantine). */
class ScanRefused(message: String) : java.io.IOException(message)

/** What the upload scan says about a write reply, or null when the file is fine. Tolerant of the reply's shape:
 *  {scan: {status|result: infected|refused|quarantined, virus|signature|name}}, {quarantined: true}, {infected: "..."}… */
fun scanVerdict(name: String, reply: JSONObject?): String? {
    reply ?: return null
    val sc = reply.optJSONObject("scan") ?: reply.optJSONObject("antivirus") ?: reply
    val status = (sc.optString("status").ifBlank { sc.optString("result") }).lowercase()
    val virus = sc.optString("virus").ifBlank { sc.optString("signature").ifBlank { sc.optString("threat").ifBlank {
        sc.optString("infected").takeIf { it != "true" && it != "false" }.orEmpty() } } }
    val quarantined = sc.optBoolean("quarantined") || reply.optBoolean("quarantined") || status.contains("quarantin")
    val scanSaysNo = reply.optJSONObject("scan")?.let { it.has("ok") && !it.isNull("ok") && !it.optBoolean("ok") } == true
    val refused = scanSaysNo || sc.optBoolean("refused") || reply.optBoolean("refused") || status in setOf("infected", "refused", "blocked", "found") ||
        sc.optBoolean("infected") || virus.isNotBlank()
    if (!quarantined && !refused) return null
    val detail = reply.optJSONObject("scan")?.optString("detail").orEmpty().ifBlank { reply.optString("detail") }
    return "Virus scan stopped $name" + (if (virus.isNotBlank()) " ($virus)" else if (detail.isNotBlank()) " ($detail)" else "") +
        (if (quarantined) ": it was moved to quarantine on the server, not into the folder." else ": the server refused it.")
}

/** An HTTP error from the upload that is really the virus scan talking. */
private fun scanError(name: String, e: Throwable): String? {
    val m = e.message.orEmpty()
    return if (e is Api.HttpError && Regex("virus|malware|infect|quarantin|clamav|defender|threat|eicar|scan", RegexOption.IGNORE_CASE).containsMatchIn(m))
        "Virus scan stopped $name" + (m.substringAfter("virus scan:", "").trim().takeIf { it.isNotBlank() }?.let { " ($it)" } ?: ": $m") +
            ": it was not saved in the folder (kept in the server's trash as quarantine)." else null
}

/** Sends picked phone files into a server folder, in pieces (raw bytes; small pieces through the tunnel).
 *  A file the virus scan refuses is reported and the rest carry on; [stopped] collects those reports. */
internal suspend fun uploadInto(ctx: Context, id: String, root: String, folder: String, uris: List<Uri>, say: (String) -> Unit,
                               stopped: MutableList<String> = mutableListOf()): Int {
    var done = 0
    for (u in uris) {
        var name = "file"; var size = 0L
        // copies made by "Send to Homelab" are plain files: no provider answers for them, and all arrived named "file"
        if (u.scheme == "file") u.path?.let(::File)?.let { name = it.name; size = it.length() }
        else ctx.contentResolver.query(u, null, null, null, null)?.use { c ->
            if (c.moveToFirst()) {
                c.getColumnIndex(android.provider.OpenableColumns.DISPLAY_NAME).takeIf { it >= 0 }?.let { name = c.getString(it) ?: name }
                c.getColumnIndex(android.provider.OpenableColumns.SIZE).takeIf { it >= 0 }?.let { size = c.getLong(it) }
            }
        }
        val path = joinPath(folder, name)
        try { ctx.contentResolver.openInputStream(u)?.use { input ->
            // small pieces through the tunnel (its 1 MB limit), big ones at home
            val piece = if (Repo.api.routes.value[id] == "Tunnel") 700 * 1024 else 8 shl 20
            val buf = ByteArray(piece)
            var off = 0L
            while (true) {
                val n = readFull(input, buf)
                if (n <= 0 && off > 0) {   // size was unknown: an empty last piece says "complete" (and starts the scan)
                    val end = try { Repo.filesWrite(id, root, path, off, ByteArray(0), off, true) }
                        catch (e: Api.HttpError) { scanError(name, e)?.let { throw ScanRefused(it) } ?: throw e }
                    scanVerdict(name, end)?.let { throw ScanRefused(it) }
                    break
                }
                val last = n < piece || (size > 0 && off + n >= size)
                val reply = try { Repo.filesWrite(id, root, path, off, if (n == piece) buf else buf.copyOf(n), size, last) }
                    catch (e: Api.HttpError) { scanError(name, e)?.let { throw ScanRefused(it) } ?: throw e }
                scanVerdict(name, reply)?.let { throw ScanRefused(it) }
                off += n
                say("Uploading $name" + pct(off, size))
                if (last) break
            }
        } ?: continue } catch (e: ScanRefused) { stopped += e.message.orEmpty(); say(e.message.orEmpty()); continue }
        done++
    }
    return done
}

// ---------------------------------------------------------------------------- where you are

sealed class Loc {
    data class Folder(val root: String, val path: String) : Loc()
    data class Kind(val kind: String) : Loc()
    data object Recent : Loc()
    data object Search : Loc()
    data object Manga : Loc()   // Books/Manga, with cover art; chapters open in the existing reader
    data class Trash(val root: String) : Loc()
    /** 2026-12-07 (pick 24, smart folders): big | screens | pdf | week - sorted views, nothing is moved */
    data class Smart(val kind: String) : Loc()
}

/** Smart folders, in the order the chips show them. */
internal val SMART_FOLDERS = listOf("recent" to "Recent", "big" to "Big files", "screens" to "Screenshots", "pdf" to "PDFs", "week" to "This week")

/** Where Files should open next time (set by the smart-folder chips on the Files tab). */
internal object FilesStart { var pending: Loc? = null }

private object FilesPrefs {
    private fun p() = Repo.app.getSharedPreferences("files", Context.MODE_PRIVATE)
    var grid: Boolean
        get() = p().getBoolean("grid", true)
        set(v) = p().edit().putBoolean("grid", v).apply()
    var sort: String
        get() = p().getString("sort", "name") ?: "name"
        set(v) = p().edit().putString("sort", v).apply()
    var desc: Boolean
        get() = p().getBoolean("desc", false)
        set(v) = p().edit().putBoolean("desc", v).apply()
}

/** Files as its own screen (from the Server hub, the Downloads screen…). */
@Composable
fun FilesScreen(id: String, nav: NavHostController) {
    Column(Modifier.fillMaxSize()) {
        HlBackHeader("Files", { nav.popBackStack() }, kicker = "Library // Files")
        FilesBody(id, nav, Modifier.weight(1f))
    }
}

@Composable
fun FilesBody(id: String, nav: NavHostController, modifier: Modifier = Modifier) {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    val r = rememberRunner()
    val confirm = rememberConfirm()
    var roots by remember(id) { mutableStateOf<List<FRoot>?>(null) }
    var gaming by remember(id) { mutableStateOf<JSONObject?>(null) }
    var missing by remember(id) { mutableStateOf(false) }
    var stats by remember(id) { mutableStateOf<JSONObject?>(null) }
    var recent by remember(id) { mutableStateOf<List<FEntry>>(emptyList()) }
    val stack = remember(id) { mutableStateListOf<Loc>() }
    val loc = stack.lastOrNull()
    var entries by remember(id) { mutableStateOf<List<FEntry>>(emptyList()) }
    var loading by remember { mutableStateOf(false) }
    var tick by remember { mutableIntStateOf(0) }
    var grid by remember { mutableStateOf(FilesPrefs.grid) }
    var sort by remember { mutableStateOf(FilesPrefs.sort) }
    var desc by remember { mutableStateOf(FilesPrefs.desc) }
    val selected = remember(id) { mutableStateListOf<FEntry>() }
    var viewer by remember { mutableStateOf<Pair<List<FEntry>, Int>?>(null) }
    var menu by remember { mutableStateOf(false) }
    var dialog by remember { mutableStateOf("") }        // "", "mkdir", "rename", "move", "copy", "apk"
    var apk by remember { mutableStateOf<File?>(null) }
    var details by remember { mutableStateOf<FEntry?>(null) }   // the folder / file a long-press asked about
    var detailsInfo by remember { mutableStateOf<JSONObject?>(null) }   // /v1/files/folder: size, counts, last change inside
    var selMode by remember { mutableStateOf(false) }            // multi-select: long-press toggles, plain taps open (long-press asks first)
    val drawer = rememberDrawerState(DrawerValue.Closed)
    val task by FileTasks.status.collectAsState()
    val busy by FileTasks.busy.collectAsState()
    // search
    var q by remember { mutableStateOf("") }
    var qKind by remember { mutableStateOf<String?>(null) }
    var qScope by remember { mutableStateOf("all") }   // all | local | gaming
    var inside by remember { mutableStateOf(false) }
    var hits by remember { mutableStateOf<List<FEntry>>(emptyList()) }
    var docHits by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var searchNote by remember { mutableStateOf<String?>(null) }
    val gamingRoots = roots.orEmpty().filter { isGamingRoot(it.id) || it.kind == "gamingpc" }
    val localRoots = roots.orEmpty().filterNot { isGamingRoot(it.id) || it.kind == "gamingpc" }

    fun go(l: Loc) { selected.clear(); selMode = false; stack.add(l) }
    LaunchedEffect(Unit) { FilesStart.pending?.let { FilesStart.pending = null; go(if (it is Loc.Smart && it.kind == "recent") Loc.Recent else it) } }
    fun rootName(rid: String) = roots?.firstOrNull { it.id == rid }?.name ?: rid

    LaunchedEffect(id, tick) {
        r.run {
            val got = Features.probe(id, "files") { Repo.filesRoots(id) }
            if (got == null) { missing = true; return@run }
            missing = false
            roots = got.map(FRoot::of)
            runCatching { gaming = Repo.filesGamingPc(id) }
            runCatching { stats = Repo.filesStats(id) }
            runCatching { recent = rowsIn(Repo.filesRecent(id, 30), "results", "entries", "files", "items").map(FEntry::hit) }
        }
    }
    LaunchedEffect(id, loc, sort, desc, tick) {
        val l = loc ?: return@LaunchedEffect
        if (l is Loc.Search || l is Loc.Trash) return@LaunchedEffect
        loading = true
        entries = emptyList()
        r.error = null
        attempt {
            when (l) {
                is Loc.Folder -> Repo.filesList(id, l.root, l.path, sort, desc)?.let { d ->
                    val base = d.optString("path", l.path).trimStart('/')
                    d.optJSONArray("entries").objects().map { FEntry.child(l.root, base, it) }
                }.orEmpty()
                is Loc.Kind -> rowsIn(Repo.filesSearch(id, "", null, l.kind, 400), "results").map(FEntry::hit).let { sortLocal(it, sort, desc) }
                is Loc.Recent -> rowsIn(Repo.filesRecent(id, 200), "results", "entries", "files", "items").map(FEntry::hit)
                is Loc.Smart -> rowsIn(Repo.filesSmart(id, l.kind), "results").map(FEntry::hit)
                else -> emptyList()
            }
        }.onSuccess { entries = it }.onFailure { r.error = friendlyError(it) }
        loading = false
    }
    LaunchedEffect(id, loc, q, qKind, qScope, inside, gamingRoots, localRoots) {
        if (loc !is Loc.Search) return@LaunchedEffect
        delay(350)
        searchNote = null
        if (q.isBlank() && qKind == null && qScope == "all") { hits = emptyList(); docHits = emptyList(); return@LaunchedEffect }
        val scopeIds = when (qScope) {
            "gaming" -> gamingRoots.map { it.id }
            "local" -> localRoots.map { it.id }
            else -> emptyList()
        }
        attempt {
            val d = Repo.filesSearch(id, q.trim(), scopeIds.joinToString(",").ifBlank { null }, qKind, 200)
            hits = rowsIn(d, "results").map(FEntry::hit)
            val total = d?.optInt("total") ?: hits.size
            if (total > hits.size) searchNote = "Showing ${hits.size} of $total"
        }.onFailure { searchNote = friendlyError(it) }
        docHits = if (inside && q.trim().length >= 2) attempt { rowsIn(Repo.filesContentSearch(id, q.trim()), "results", "documents", "hits") }
            .getOrElse { searchNote = "Inside documents: " + friendlyError(it); emptyList() } else emptyList()
    }

    BackHandler(enabled = viewer != null || selected.isNotEmpty() || stack.isNotEmpty() || drawer.isOpen) {
        when {
            drawer.isOpen -> scope.launch { drawer.close() }
            viewer != null -> viewer = null
            selected.isNotEmpty() -> selected.clear()
            else -> stack.removeAt(stack.size - 1)
        }
    }

    val pickTree = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocumentTree()) { tree: Uri? ->
        val list = selected.toList()
        if (tree == null || list.isEmpty()) return@rememberLauncherForActivityResult
        selected.clear()
        FileTasks.run("Downloading ${list.size} item(s)…") { say ->
            val dir = DocumentsContract.buildDocumentUriUsingTree(tree, DocumentsContract.getTreeDocumentId(tree))
            var n = 0
            list.forEach { n += saveInto(ctx, id, it, dir, say) }
            "Saved $n file(s) to the phone"
        }
    }
    val pickUpload = rememberLauncherForActivityResult(ActivityResultContracts.OpenMultipleDocuments()) { uris ->
        val f = loc as? Loc.Folder ?: return@rememberLauncherForActivityResult
        if (uris.isEmpty()) return@rememberLauncherForActivityResult
        FileTasks.run("Uploading ${uris.size} file(s)…") { say ->
            val stopped = mutableListOf<String>()
            val n = uploadInto(ctx, id, f.root, f.path, uris, say, stopped)
            tick++
            if (stopped.isEmpty()) "Uploaded $n file(s) to ${rootName(f.root)}/${f.path}"
            else "Stopped: " + stopped.joinToString("  ") + (if (n > 0) "  ($n other file(s) uploaded)" else "")
        }
    }

    fun open(e: FEntry, among: List<FEntry>) {
        when {
            e.dir -> go(Loc.Folder(e.root, e.path))
            e.kind == "image" -> { val imgs = among.filter { it.kind == "image" }; viewer = imgs to imgs.indexOf(e).coerceAtLeast(0) }
            e.kind == "audio" || e.kind == "video" ->
                nav.navigate("fplay/${Uri.encode(id)}?root=${Uri.encode(e.root)}&path=${Uri.encode(e.path)}&size=${e.size}&kind=${e.kind}")
            e.kind == "apk" -> FileTasks.run("Getting ${e.name}…") { say -> apk = toCache(ctx, id, e, say); dialog = "apk"; "${e.name} is ready to install" }
            else -> FileTasks.run("Getting ${e.name}…") { say ->
                val f = toCache(ctx, id, e, say)
                withContext(Dispatchers.Main) { openLocal(ctx, f, mimeOf(e.name)) } ?: "Opened ${e.name}"
            }
        }
    }
    /** A Paperless hit without a file in a Files root: fetch its PDF (`download`) into the cache and open it. */
    fun openPaperless(d: JSONObject) {
        val path = d.optString("download").ifBlank { return }
        val name = (d.optString("title").ifBlank { "document-" + d.optString("id") }).replace(Regex("[\\\\/:*?\"<>|]"), "_")
            .let { if ('.' in it.takeLast(5)) it else "$it.pdf" }
        FileTasks.run("Getting $name…") { say ->
            val f = fetchToCache(ctx, path, name) { off, piece -> Repo.bytesAt(id, path + (if ('?' in path) "&" else "?") + "offset=$off&length=$piece") }
            say("Opening $name")
            withContext(Dispatchers.Main) { openLocal(ctx, f, mimeOf(f.name)) } ?: "Opened $name"
        }
    }
    fun toggle(e: FEntry) { if (selected.any { it.key == e.key }) selected.removeAll { it.key == e.key } else selected.add(e) }
    /** Owner request 2026-11-21: long-press opens the Download / Move / Copy / Rename / Details / Convert /
     *  Status / Delete menu (the existing selection bar), not the Details page on its own. Plain taps still open. */
    fun openActions(e: FEntry) {
        selected.clear()
        selected.add(e)
    }
    /** Long-press (while not selecting) asks about one item: a folder gets its aggregate from /v1/files/folder
     * (size, file / folder counts, the date of the last change inside it) - a plain file just shows its own. */
    fun openDetails(e: FEntry) {
        details = e
        detailsInfo = null
        if (e.dir) r.run {
            val d = Repo.filesFolder(id, e.root, e.path)
            if (d is JSONObject) detailsInfo = d
        }
    }
    // 2.69: a Find anything result handed over (FindAnything.kt): show its folder and open it
    LaunchedEffect(id) {
        FindOpen.takeFile(id)?.let { e -> go(Loc.Folder(e.root, if (e.dir) e.path else e.path.substringBeforeLast('/', ""))); if (!e.dir) open(e, listOf(e)) }
        FindOpen.takeDoc(id)?.let { openPaperless(it) }
    }

    // ---- dialogs
    if (dialog == "mkdir") NameDialog("New folder", "", "Create", { dialog = "" }) { name ->
        val f = loc as? Loc.Folder ?: return@NameDialog
        dialog = ""
        r.run { Repo.filesOp(id, "mkdir", JSONObject().put("root", f.root).put("path", joinPath(f.path, name))); tick++ }
    }
    if (dialog == "rename") selected.singleOrNull()?.let { e ->
        NameDialog("Rename", e.name, "Rename", { dialog = "" }) { name ->
            dialog = ""
            val to = joinPath(e.path.substringBeforeLast('/', ""), name)
            r.run {
                Repo.filesOp(id, "rename", JSONObject().put("root", e.root).put("path", e.path).put("name", name).put("to_root", e.root).put("to", to))
                selected.clear(); tick++
            }
        }
    }
    if (dialog == "move" || dialog == "copy") {
        val op = dialog
        FolderPicker(id, localRoots, if (op == "move") "Move ${selected.size} here" else "Copy ${selected.size} here", { dialog = "" }) { toRoot, toPath ->
            dialog = ""
            val list = selected.toList()
            selected.clear()
            FileTasks.run((if (op == "move") "Moving" else "Copying") + " ${list.size} item(s)…") { say ->
                list.forEachIndexed { i, e ->
                    say("${if (op == "move") "Moving" else "Copying"} ${e.name} (${i + 1} of ${list.size})")
                    Repo.filesOp(id, op, JSONObject().put("root", e.root).put("path", e.path).put("to_root", toRoot).put("to", joinPath(toPath, e.name)))
                }
                tick++
                "${if (op == "move") "Moved" else "Copied"} ${list.size} item(s) to ${rootName(toRoot)}/${toPath}"
            }
        }
    }
    if (dialog == "apk") apk?.let { f ->
        AlertDialog(onDismissRequest = { dialog = "" }, title = { Text("Install ${f.name}?") },
            text = { Text("Android shows its own install screen next. Only install apps you trust.") },
            confirmButton = {
                TextButton(onClick = {
                    dialog = ""
                    if (!Updater.mayInstall(ctx)) ctx.startActivity(Updater.allowIntent(ctx))
                    else openLocal(ctx, f, "application/vnd.android.package-archive")?.let { FileTasks.status.value = it }
                }) { Text("Install") }
            },
            dismissButton = { TextButton(onClick = { dialog = "" }) { Text("Cancel") } })
    }
    details?.let { e ->
        DetailsDialog(e, detailsInfo, onClose = { details = null; detailsInfo = null }) {
            details = null
            detailsInfo = null
            if (e.dir) go(Loc.Folder(e.root, e.path))
        }
    }

    viewer?.let { (list, at) ->
        ImageViewer(id, list, at, onClose = { viewer = null }, onConvert = { e -> viewer = null
            nav.navigate("convert/${Uri.encode(id)}?root=${Uri.encode(e.root)}&path=${Uri.encode(e.path)}") }) { e -> selected.clear(); selected.add(e); pickTree.launch(null) }
        return
    }

    ModalNavigationDrawer(drawerState = drawer, gesturesEnabled = drawer.isOpen, modifier = modifier, drawerContent = {
        ModalDrawerSheet(drawerContainerColor = P.surf, modifier = Modifier.width(290.dp)) {
            Column(Modifier.verticalScroll(rememberScrollState()).padding(16.dp), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                Lbl("Files")
                fun pick(l: Loc?) { scope.launch { drawer.close() }; stack.clear(); if (l != null) go(l) }
                DrawerRow(Ico.BASE, "Home") { pick(null) }
                DrawerRow(Ico.CLOCK, "Recent") { pick(Loc.Recent) }
                DrawerRow(Ico.PHOTO, "Images") { pick(Loc.Kind("image")) }
                DrawerRow(Ico.MOVIES, "Videos") { pick(Loc.Kind("video")) }
                DrawerRow(Ico.MUSIC, "Audio") { pick(Loc.Kind("audio")) }
                DrawerRow(Ico.NOTES, "Documents") { pick(Loc.Kind("document")) }
                DrawerRow(Ico.BOOKS, "Manga") { pick(Loc.Manga) }
                // 2026-12-08 (owner: "the Downloads tab doesn't show anything"): the server's own Downloads first - a sleeping
                // gaming PC's "Downloads" folder matched the name test and came up empty
                (roots.orEmpty().firstOrNull { it.kind == "downloads" && !isGamingRoot(it.id) }
                    ?: roots.orEmpty().firstOrNull { !isGamingRoot(it.id) && (it.id.contains("download", true) || it.name.contains("download", true)) })?.let { d ->
                    DrawerRow(Ico.DOWNLOAD, "Downloads") { pick(Loc.Folder(d.id, "")) }
                }
                if (gamingRoots.isNotEmpty()) {
                    HorizontalDivider(Modifier.padding(vertical = 8.dp), color = P.line)
                    Lbl("Other computers")
                    gamingRoots.forEach { rt -> DrawerRow(Ico.CHIP, rt.name) { pick(Loc.Folder(rt.id, "")) } }
                }
                if (Features.has(id, "dupes")) DrawerRow(Ico.APPS, "Duplicates") { scope.launch { drawer.close() }; nav.navigate("dupes/" + Uri.encode(id)) }
                val trashRoot = (stack.lastOrNull() as? Loc.Folder)?.root?.takeUnless(::isGamingRoot) ?: localRoots.firstOrNull()?.id
                if (trashRoot != null) DrawerRow(Ico.BOX, "Trash") { pick(Loc.Trash(trashRoot)) }
                if (Features.has(id, "torrents")) DrawerRow(Ico.SYNC, "Torrents") { scope.launch { drawer.close() }; nav.navigate("downloads/" + Uri.encode(id)) }
                HorizontalDivider(Modifier.padding(vertical = 8.dp), color = P.line)
                Lbl("Storage")
                roots.orEmpty().forEach { rt ->
                    Column(Modifier.fillMaxWidth().clickable { pick(Loc.Folder(rt.id, "")) }.padding(vertical = 8.dp)) {
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            LineIcon(Ico.CHIP, P.acc, 18.dp)
                            Text("  " + rt.name, fontSize = 14.sp, modifier = Modifier.weight(1f), maxLines = 1, overflow = TextOverflow.Ellipsis)
                        }
                        if (isGamingRoot(rt.id)) Lbl("Read only · Gaming PC", mono = true)
                        if (rt.total > 0) {
                            HlProgress((rt.total - rt.free).toFloat() / rt.total)   // 2026-12-08: how full the drive is (was folder / drive)
                            Lbl("${bytesLabel(rt.free)} free of ${bytesLabel(rt.total)}", mono = true)
                        }
                    }
                }
            }
        }
    }) {
        Column(Modifier.fillMaxSize()) {
            // ---- top row: menu, breadcrumb, search, view, more  (or the selection bar)
            val gpcSelected = selected.any { isGamingRoot(it.root) }
            val onGamingFolder = (loc as? Loc.Folder)?.root?.let(::isGamingRoot) == true
            if (selected.isNotEmpty()) {
                Row(Modifier.fillMaxWidth().padding(horizontal = 10.dp, vertical = 4.dp), verticalAlignment = Alignment.CenterVertically) {
                    IconBox(Icons.Default.Close, "Clear") { selected.clear() }
                    Text("  ${selected.size} selected", fontSize = 15.sp, modifier = Modifier.weight(1f))
                    HlButton("All", small = true) {
                        val all = if (loc is Loc.Search) hits else entries
                        all.forEach { e -> if (selected.none { it.key == e.key }) selected.add(e) }
                    }
                }
                Row(Modifier.fillMaxWidth().sideScroll().padding(horizontal = 10.dp, vertical = 4.dp),
                    horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    HlButton("Download", fill = true, small = true, enabled = !busy) { pickTree.launch(null) }
                    if (!gpcSelected) {
                        HlButton("Move", small = true, enabled = !busy) { dialog = "move" }
                        HlButton("Copy", small = true, enabled = !busy) { dialog = "copy" }
                        if (selected.size == 1) HlButton("Rename", small = true) { dialog = "rename" }
                    }
                    if (selected.size == 1) HlButton("Details", small = true) { openDetails(selected.first()); selected.clear() }
                    // 3.91 (owner's pick 13): sign or fill in a PDF; the server saves a copy beside it
                    if (selected.size == 1 && !gpcSelected && selected.first().name.endsWith(".pdf", true)) HlButton("Sign or fill", small = true) {
                        val e = selected.first(); selected.clear()
                        nav.navigate("pdfsign/${Uri.encode(id)}?root=${Uri.encode(e.root)}&path=${Uri.encode(e.path)}")
                    }
                    // Status is server health (meters, alerts, drives) — the owner wanted it as one menu option.
                    HlButton("Status", small = true) { nav.navigate("srv/${Uri.encode(id)}/status") }
                    if (selected.none { it.dir } && !gpcSelected) HlButton("Convert…", small = true) {
                        val picked = selected.filter { !it.dir && !isGamingRoot(it.root) }
                        if (picked.size == 1) {
                            val e = picked.first()
                            nav.navigate("convert/${Uri.encode(id)}?root=${Uri.encode(e.root)}&path=${Uri.encode(e.path)}")
                        } else {
                            // Mass conversion: every selected file becomes a source in one converter job.
                            ConvertShare.serverSources = picked.map { JSONObject().put("root", it.root).put("path", it.path) }
                            nav.navigate("convert/${Uri.encode(id)}")
                        }
                    }
                    if (!gpcSelected) HlButton("Delete", small = true, color = Bad) {
                        val list = selected.toList()
                        confirm.ask("Move ${list.size} item(s) to the server's trash?" + if (list.any { it.dir }) " Folders go with everything in them." else "") {
                            selected.clear()
                            r.run { list.forEach { Repo.filesOp(id, "delete", JSONObject().put("root", it.root).put("path", it.path)) }; tick++ }
                        }
                    }
                    // Owner request 2026-11-28: an explicit "delete now" option, not the default Delete button.
                    if (!gpcSelected) HlButton("Delete forever", small = true, color = Bad, enabled = !busy && selected.isNotEmpty()) {
                        val list = selected.toList()
                        confirm.ask(permanentDeleteQuestion(list.size, list.any { it.dir })) {
                            confirm.ask("Last chance: delete ${list.size} item(s) now? No trash, no undo.") {
                                selected.clear()
                                r.run { list.forEach { Repo.filesOp(id, "delete-permanent", JSONObject().put("root", it.root).put("path", it.path)) }; tick++ }
                            }
                        }
                    }
                }
            } else {
                Row(Modifier.fillMaxWidth().padding(start = 10.dp, end = 10.dp, top = 2.dp, bottom = 4.dp),
                    verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    IconBox(Icons.Default.Menu, "Places") { scope.launch { drawer.open() } }
                    Breadcrumb(loc, ::rootName, Modifier.weight(1f)) { target ->
                        if (target == null) stack.clear()
                        else {
                            while (stack.isNotEmpty() && stack.last() != target && (stack.last() as? Loc.Folder)?.let { it.root == target.root && it.path.length > target.path.length } == true)
                                stack.removeAt(stack.size - 1)
                            if (stack.lastOrNull() != target) go(target)
                        }
                    }
                    IconBox(Icons.Default.Search, "Search") { if (loc !is Loc.Search) go(Loc.Search) }
                    Box(Modifier.size(34.dp).clip(RoundedCornerShape(if (P.round) 50.dp else 0.dp)).border(1.dp, P.line, RoundedCornerShape(if (P.round) 50.dp else 0.dp))
                        .clickable { grid = !grid; FilesPrefs.grid = grid }, contentAlignment = Alignment.Center) {
                        LineIcon(if (grid) Ico.LIST else Ico.APPS, P.mute, 17.dp)
                    }
                    Box {
                        IconBox(Icons.Default.MoreVert, "More") { menu = true }
                        DropdownMenu(menu, { menu = false }) {
                            listOf("name" to "Name", "size" to "Size", "mtime" to "Date").forEach { (k, label) ->
                                DropdownMenuItem(text = { Text((if (sort == k) "● " else "   ") + "Sort by $label") },
                                    onClick = { menu = false; sort = k; FilesPrefs.sort = k })
                            }
                            DropdownMenuItem(text = { Text((if (desc) "● " else "   ") + "Reverse order") }, onClick = { menu = false; desc = !desc; FilesPrefs.desc = desc })
                            HorizontalDivider()
                            if (loc is Loc.Folder && !onGamingFolder) {
                                DropdownMenuItem(text = { Text("New folder") }, onClick = { menu = false; dialog = "mkdir" })
                                DropdownMenuItem(text = { Text("Upload from phone") }, onClick = { menu = false; pickUpload.launch(arrayOf("*/*")) })
                            }
                            if (loc is Loc.Folder && !onGamingFolder) DropdownMenuItem(text = { Text("Trash of ${rootName(loc.root)}") }, onClick = { menu = false; go(Loc.Trash(loc.root)) })
                            if (loc is Loc.Folder) DropdownMenuItem(text = { Text(if (selMode) "Done selecting" else "Select mode") }, onClick = { menu = false; selMode = !selMode })
                            DropdownMenuItem(text = { Text("Refresh") }, onClick = { menu = false; tick++ })
                        }
                    }
                }
            }
            task?.let { t ->
                Row(Modifier.fillMaxWidth().padding(horizontal = 14.dp, vertical = 2.dp), verticalAlignment = Alignment.CenterVertically) {
                    Text(t, fontSize = 12.sp, color = if (t.startsWith("Stopped")) Bad else P.acc, modifier = Modifier.weight(1f))
                    if (!busy) Text("✕", color = P.mute, modifier = Modifier.clickable { FileTasks.status.value = null }.padding(6.dp))
                }
            }
            r.error?.let { Text(friendlyErrorText(it), color = Bad, fontSize = 12.sp, modifier = Modifier.padding(horizontal = 16.dp)) }

            when {
                missing -> Column(Modifier.padding(16.dp)) {
                    Panel {
                        PanelHead("Files needs a server update", null)
                        Text("This server doesn't have the file manager yet. Update the Homelab server and it shows up here.", fontSize = 13.sp)
                    }
                }
                loc == null -> Column(Modifier.fillMaxSize()) {
                    PathJump(id) { root, rel -> go(Loc.Folder(root, rel)) }   // 2026-12-08: go to any path / find a name anywhere
                    Box(Modifier.weight(1f)) {
                        FilesHome(id, roots, gaming, stats, recent, onKind = { go(Loc.Kind(it)) }, onRecent = { go(Loc.Recent) },
                            onRoot = { go(Loc.Folder(it.id, "")) }, onOpen = { open(it, recent) }, onTorrents = { nav.navigate("downloads/" + Uri.encode(id)) })
                    }
                }
                loc is Loc.Trash -> TrashView(id, loc.root, roots.orEmpty(), onRoot = { stack[stack.size - 1] = Loc.Trash(it) }) { tick++ }
                loc is Loc.Manga -> MangaFilesView(id, nav) { path -> go(Loc.Folder("books", path)) }
                loc is Loc.Search -> Column(Modifier.fillMaxSize()) {
                    SearchField(q, { q = it }, singleLine = true, placeholder = { Text("Search file names") },
                        modifier = Modifier.fillMaxWidth().padding(horizontal = 16.dp))
                    Row(Modifier.padding(horizontal = 16.dp)) {
                        ChipRow {
                            HlChip("All", qKind == null) { qKind = null }
                            KINDS.forEach { (k, label) -> HlChip(label, qKind == k) { qKind = if (qKind == k) null else k } }
                        }
                    }
                    Row(Modifier.padding(horizontal = 16.dp)) {
                        ChipRow {
                            HlChip("Everywhere", qScope == "all") { qScope = "all" }
                            HlChip("This server", qScope == "local") { qScope = "local" }
                            if (gamingRoots.isNotEmpty()) HlChip("Gaming PC", qScope == "gaming") { qScope = "gaming" }
                        }
                    }
                    Column(Modifier.padding(horizontal = 16.dp)) {
                        SwitchRow("Search inside documents", "Text in PDFs, scans and office files (Paperless)", inside) { inside = it }
                    }
                    searchNote?.let { Lbl(it, modifier = Modifier.padding(horizontal = 16.dp)) }
                    EntryList(id, hits, grid = false, selected, showPath = true, ::rootName, Modifier.weight(1f),
                        header = {
                            if (docHits.isNotEmpty()) {
                                item(key = "dochead") { GroupLbl("Inside documents (${docHits.size})") }
                                itemsSafe(docHits, key = { "doc" + it.toString().hashCode() }) { d -> DocHit(d, open = { e -> open(e, emptyList()) }) { openPaperless(d) } }
                                item(key = "namehead") { GroupLbl("File names (${hits.size})") }
                            }
                        },
                        onOpen = { open(it, hits) }, onLong = { e -> if (selMode) toggle(e) else openActions(e) }, selecting = selMode)
                    if (q.isBlank() && qKind == null) Hint("Type a name, or pick a kind. Results show as you type.")
                }
                else -> {
                    if (loc is Loc.Smart) Row(Modifier.padding(horizontal = 16.dp)) {
                        ChipRow { SMART_FOLDERS.forEach { (k, label) -> HlChip(label, loc.kind == k) { stack[stack.size - 1] = if (k == "recent") Loc.Recent else Loc.Smart(k) } } }
                    }
                    if (loc is Loc.Kind || loc is Loc.Recent) Row(Modifier.padding(horizontal = 16.dp)) {
                        ChipRow {
                            HlChip("Recent", loc is Loc.Recent) { stack[stack.size - 1] = Loc.Recent }
                            KINDS.take(4).forEach { (k, label) -> HlChip(label, (loc as? Loc.Kind)?.kind == k) { stack[stack.size - 1] = Loc.Kind(k) } }
                        }
                    }
                    if (loading && entries.isEmpty()) SkeletonRows(8, Modifier.padding(16.dp))
                    else if (entries.isEmpty() && r.error == null) EmptyArt(EmptyKind.FOLDER, "This folder is empty")
                    EntryList(id, entries, grid, selected, showPath = loc !is Loc.Folder, ::rootName, Modifier.weight(1f),
                        onOpen = { open(it, entries) }, onLong = { e -> if (selMode) toggle(e) else openActions(e) }, selecting = selMode)
                }
            }
        }
    }
}

@Composable
private fun friendlyErrorText(msg: String) = if (msg == TunnelRule.MESSAGE || msg == TunnelRule.VIDEO_MESSAGE)
    "Available on home Wi-Fi (or Tailscale): this kind of file doesn't use the free tunnel." else msg

private fun sortLocal(list: List<FEntry>, sort: String, desc: Boolean): List<FEntry> {
    val s = when (sort) { "size" -> list.sortedBy { it.size }; "mtime" -> list.sortedBy { it.mtime }; else -> list.sortedBy { it.name.lowercase() } }
    return if (desc) s.reversed() else s
}

@Composable
private fun DrawerRow(icon: String, label: String, onClick: () -> Unit) {
    Row(Modifier.fillMaxWidth().clip(RoundedCornerShape(if (P.round) 10.dp else 0.dp)).clickable(onClick = onClick).padding(vertical = 10.dp, horizontal = 4.dp),
        verticalAlignment = Alignment.CenterVertically) {
        LineIcon(icon, P.acc, 19.dp)
        Text("   $label", fontSize = 14.5.sp)
    }
}

@Composable
private fun Breadcrumb(loc: Loc?, rootName: (String) -> String, modifier: Modifier, go: (Loc.Folder?) -> Unit) {
    val scroll = rememberScrollState()
    LaunchedEffect(loc) { scroll.scrollTo(scroll.maxValue) }
    Row(modifier.sideScroll(scroll), verticalAlignment = Alignment.CenterVertically) {
        @Composable fun crumb(t: String, last: Boolean, onClick: () -> Unit) {
            Text(caps(t), fontSize = 12.5.sp, color = if (last) P.text else P.mute, maxLines = 1, overflow = TextOverflow.Ellipsis,
                modifier = Modifier.clickable(onClick = onClick).padding(horizontal = 3.dp, vertical = 6.dp))
            if (!last) Text("›", color = P.mute, fontSize = 13.sp)
        }
        crumb("Files", loc == null) { go(null) }
        when (loc) {
            is Loc.Folder -> {
                crumb(rootName(loc.root), loc.path.isBlank()) { go(Loc.Folder(loc.root, "")) }
                val parts = loc.path.split('/').filter { it.isNotBlank() }
                parts.forEachIndexed { i, p -> crumb(p, i == parts.size - 1) { go(Loc.Folder(loc.root, parts.take(i + 1).joinToString("/"))) } }
            }
            is Loc.Kind -> crumb(KINDS.firstOrNull { it.first == loc.kind }?.second ?: loc.kind, true) {}
            Loc.Recent -> crumb("Recent", true) {}
            is Loc.Smart -> crumb(SMART_FOLDERS.firstOrNull { it.first == loc.kind }?.second ?: loc.kind, true) {}
            Loc.Manga -> crumb("Manga", true) {}
            Loc.Search -> crumb("Search", true) {}
            is Loc.Trash -> crumb("Trash · " + rootName(loc.root), true) {}
            null -> {}
        }
    }
}

/** The start page: kind chips with counts, recent files, storage with used/free bars. */
@Composable
private fun FilesHome(id: String, roots: List<FRoot>?, gaming: JSONObject?, stats: JSONObject?, recent: List<FEntry>, onKind: (String) -> Unit, onRecent: () -> Unit,
                      onRoot: (FRoot) -> Unit, onOpen: (FEntry) -> Unit, onTorrents: () -> Unit) {
    Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(horizontal = 16.dp).padding(bottom = 16.dp),
        verticalArrangement = Arrangement.spacedBy(8.dp)) {
        fun stat(k: String) = stats?.optJSONObject(k) ?: stats?.optJSONObject("kinds")?.optJSONObject(k) ?: stats?.optJSONObject("by_kind")?.optJSONObject(k)
        Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
            KINDS.take(4).chunked(2).forEach { row ->
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    row.forEach { (k, label) ->
                        Panel(Modifier.weight(1f), onClick = { onKind(k) }) {
                            Row(verticalAlignment = Alignment.CenterVertically) {
                                LineIcon(kindIcon(k), P.acc, 24.dp)
                                Column(Modifier.padding(start = 10.dp)) {
                                    Text(caps(label), fontSize = 14.sp)
                                    stat(k)?.let { s -> Lbl("${s.optInt("count")} · ${bytesLabel(s.optLong("bytes"))}", mono = true) }
                                }
                            }
                        }
                    }
                }
            }
        }
        val pcRoots = roots.orEmpty().filter { isGamingRoot(it.id) || it.kind == "gamingpc" }
        if (pcRoots.isNotEmpty()) {
            GroupLbl("Other computers")
            val online = gaming?.optBoolean("online") == true
            val pcName = gaming?.optString("name").orEmpty().ifBlank { "Gaming PC" }
            Panel(onClick = { onRoot(pcRoots.first()) }) {
                PanelHead(pcName, if (online) "Online · read only" else "Asleep or offline", P.acc)
                Lbl("Browse ${pcRoots.size} shared folder(s) from this phone", mono = true)
            }
        }
        if (recent.isNotEmpty()) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Box(Modifier.weight(1f)) { GroupLbl("Recent") }
                HlButton("See all", small = true, onClick = onRecent)
            }
            LazyRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                itemsSafe(recent.take(20), key = { it.key }) { e ->
                    Column(Modifier.width(96.dp).clickable { onOpen(e) }) {
                        FileThumb(id, e, Modifier.fillMaxWidth().height(72.dp).clip(panelShape()), 26)
                        Text(e.name, fontSize = 11.sp, maxLines = 2, overflow = TextOverflow.Ellipsis)
                    }
                }
            }
        }
        GroupLbl("Storage")
        if (roots == null) Skeleton()
        roots.orEmpty().forEach { rt ->
            Panel(onClick = { onRoot(rt) }) {
                // 2026-12-08 (owner: "the size shown on the folders is wrong"): the badge said how much of the DRIVE this folder
                // takes ("1% used" on a drive that is 85% full). Now: how full the drive is, and the folder's own real size.
                val drivePct = if (rt.total > 0) ((rt.total - rt.free) * 100 / rt.total).toInt() else -1
                PanelHead(rt.name, if (drivePct >= 0) "drive $drivePct% full" else null, if (drivePct >= 90) Warn else P.acc)
                if (rt.hint.isNotBlank()) Lbl(rt.hint, mono = true)
                if (isGamingRoot(rt.id)) Lbl("Read only · Gaming PC", mono = true)
                if (rt.total > 0) {
                    HlProgress((rt.total - rt.free).toFloat() / rt.total)
                    Spacer(Modifier.height(4.dp))
                    Lbl((if (rt.kind == "system") "" else "This folder ${bytesLabel(rt.used)} · ") + "drive: ${bytesLabel(rt.free)} free of ${bytesLabel(rt.total)}", mono = true)
                }
            }
        }
        if (Features.has(id, "torrents")) ListRow("Torrent downloads", "Send magnet links here, pause, resume, seeding", onClick = onTorrents)
    }
}

/** Folder contents or results: two-column tiles or a list; long-press picks. */
@Composable
private fun EntryList(id: String, list: List<FEntry>, grid: Boolean, selected: List<FEntry>, showPath: Boolean, rootName: (String) -> String,
                      modifier: Modifier, header: androidx.compose.foundation.lazy.LazyListScope.() -> Unit = {},
                      onOpen: (FEntry) -> Unit, onLong: (FEntry) -> Unit, selecting: Boolean) {
    val keys = selected.map { it.key }.toSet()
    fun click(e: FEntry) = if (selecting) onLong(e) else onOpen(e)
    if (grid) {
        LazyVerticalGrid(GridCells.Fixed(2), modifier, contentPadding = PaddingValues(14.dp, 4.dp, 14.dp, 16.dp),
            horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            itemsSafe(list, key = { it.key }) { e ->
                val on = e.key in keys
                val shape = panelShape()
                Column(Modifier.clip(shape).background(P.surf.copy(alpha = .62f)).border(if (on) 2.dp else 1.dp, if (on) P.acc else P.line, shape)
                    .combinedClickable(onClick = { click(e) }, onLongClick = { onLong(e) })) {
                    Box {
                        FileThumb(id, e, Modifier.fillMaxWidth().height(if (e.dir) 70.dp else 104.dp))
                        if (on) Text("✓", color = P.bg, modifier = Modifier.align(Alignment.TopEnd).padding(6.dp).clip(RoundedCornerShape(50)).background(P.acc).padding(horizontal = 6.dp))
                    }
                    Column(Modifier.padding(horizontal = 9.dp, vertical = 7.dp)) {
                        Text(e.name, fontSize = 13.sp, maxLines = 2, overflow = TextOverflow.Ellipsis)
                        Lbl(if (e.dir) dateLabel(e.mtime) else listOf(bytesLabel(e.size), dateLabel(e.mtime)).filter { it.isNotBlank() }.joinToString(" · "), mono = true)
                    }
                }
            }
        }
    } else {
        LazyColumn(modifier, contentPadding = PaddingValues(14.dp, 4.dp, 14.dp, 16.dp)) {
            header()
            itemsSafe(list, key = { it.key }) { e ->
                val on = e.key in keys
                Row(Modifier.fillMaxWidth().clip(panelShape()).background(if (on) P.acc.copy(alpha = 0.16f) else Color.Transparent)
                    .combinedClickable(onClick = { click(e) }, onLongClick = { onLong(e) }).padding(vertical = 6.dp, horizontal = 4.dp),
                    verticalAlignment = Alignment.CenterVertically) {
                    FileThumb(id, e, Modifier.size(44.dp).clip(panelShape()), 22)
                    Column(Modifier.weight(1f).padding(start = 10.dp)) {
                        Text(e.name, fontSize = 14.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
                        val where = if (showPath) rootName(e.root) + "/" + e.path.substringBeforeLast('/', "") else null
                        Lbl(listOfNotNull(if (e.dir) null else bytesLabel(e.size), dateLabel(e.mtime).ifBlank { null }, where).joinToString(" · "), mono = true)
                    }
                    if (on) IconText("✓", color = P.acc, fontSize = 16.sp)
                }
            }
        }
    }
}

/** One "inside documents" hit (Paperless): title, a bit of the text, and the file when the server knows it. */
@Composable
private fun DocHit(d: JSONObject, open: (FEntry) -> Unit, download: () -> Unit) {
    val ctx = LocalContext.current
    val title = d.optString("title").ifBlank { d.optString("name").ifBlank { d.optString("path").substringAfterLast('/') } }
    val snippet = d.optString("snippet").ifBlank { d.optString("highlights").ifBlank { d.optString("content").take(200) } }
        .replace(Regex("<[^>]+>"), "")
    Column(Modifier.fillMaxWidth().clickable {
        when {
            d.optString("path").isNotBlank() && d.optString("root").isNotBlank() -> open(FEntry.hit(d))
            d.optJSONObject("file")?.optString("path").orEmpty().isNotBlank() -> open(FEntry.hit(d.getJSONObject("file")))
            d.optString("download").isNotBlank() -> download()
            d.optString("url").isNotBlank() -> openUrl(ctx, d.optString("url"))
        }
    }.padding(vertical = 8.dp)) {
        Text((if (d.optString("source") == "memo") "🎙 Voice memo · " else "") + title, fontSize = 14.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
        if (snippet.isNotBlank()) Text(snippet, fontSize = 11.5.sp, color = P.mute, maxLines = 3, overflow = TextOverflow.Ellipsis)
    }
}

@Composable
private fun NameDialog(title: String, start: String, ok: String, dismiss: () -> Unit, done: (String) -> Unit) {
    var name by remember { mutableStateOf(start) }
    AlertDialog(onDismissRequest = dismiss, title = { Text(title) },
        text = { OutlinedTextField(name, { name = it }, singleLine = true, modifier = Modifier.fillMaxWidth()) },
        confirmButton = { TextButton(enabled = name.isNotBlank() && '/' !in name, onClick = { done(name.trim()) }) { Text(ok) } },
        dismissButton = { TextButton(onClick = dismiss) { Text("Cancel") } })
}

/** Long-press "what is this?": one item's kind, path, size (a folder: recursive, with its contents) and the
 * date of the last change made to anything inside it. */
@Composable
private fun DetailsDialog(e: FEntry?, info: JSONObject?, onClose: () -> Unit, onOpen: () -> Unit) {
    if (e != null) {
        AlertDialog(onDismissRequest = onClose, title = { Text(e.name) },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    Lbl("Kind: ${e.kind}", mono = true)
                    Lbl("Path: ${e.root}/${e.path}", mono = true)
                    if (e.dir) {
                        Lbl("Size: ${bytesLabel(info?.optLong("size") ?: 0)} · ${info?.optInt("files") ?: 0} file(s) · ${info?.optInt("dirs") ?: 0} folder(s)", mono = true)
                        Lbl("Last changed: ${dateLabel(info?.optLong("mtime") ?: e.mtime)}", mono = true)
                    } else {
                        Lbl("Size: ${bytesLabel(e.size)}", mono = true)
                        Lbl("Last changed: ${dateLabel(e.mtime)}", mono = true)
                    }
                }
            },
            confirmButton = { TextButton(onClick = onOpen) { Text("Open") } },
            dismissButton = { TextButton(onClick = onClose) { Text("Close") } })
    }
}

/** The file manager's Manga page: the series the computer follows, with real cover art, one tap to their CBZ folder. */
@Composable
private fun MangaFilesView(id: String, nav: NavHostController, onFolder: (String) -> Unit) {
    var lib by remember { mutableStateOf<JSONObject?>(null) }
    var err by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(id) {
        // The library endpoint reads the computer's disk, so every downloaded series shows here - even ones
        // that are no longer followed. The old "following"-only list missed books the owner had stopped following.
        runCatching { Repo.mangaLibrary(id) }.onSuccess { lib = it }.onFailure { err = it.message }
    }
    Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Text("Every downloaded manga is a CBZ folder in Books/Manga, one tile per series. Open one to browse its " +
            "chapters, or follow more on the Manga tab.", fontSize = 12.sp, color = P.mute)
        HlButton("Open Manga tab", small = true) { nav.navigate("manga/" + Uri.encode(id)) }
        err?.let { Text(it, fontSize = 12.sp, color = Bad) }
        val series = lib?.optJSONArray("series").objects()
        if (lib != null && series.isEmpty()) EmptyArt(EmptyKind.BOOK, "No manga downloaded yet", "Follow a series on the Manga tab.")
        series.forEach { m ->
            val title = m.optString("title")
            Panel(onClick = { onFolder("Manga/$title") }) {
                Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                    MangaCover(id, m.optString("id"), title, Modifier.width(52.dp))
                    Spacer(Modifier.width(8.dp))
                    Column(Modifier.weight(1f)) {
                        PanelHead(title, "${m.optInt("chapters")} chapter(s)" +
                            if (m.optBoolean("following")) "" else " · not followed", P.acc)
                        Lbl("Books/Manga/$title", mono = true)
                    }
                }
            }
        }
    }
}

/** Pick a destination folder on the server (for Move / Copy). */
@Composable
internal fun FolderPicker(id: String, roots: List<FRoot>, action: String, dismiss: () -> Unit, pick: (String, String) -> Unit) {
    var at by remember { mutableStateOf<Pair<String, String>?>(null) }   // root to path; null = the list of disks
    var dirs by remember { mutableStateOf<List<FEntry>>(emptyList()) }
    var err by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(at) {
        val (root, path) = at ?: return@LaunchedEffect
        dirs = emptyList()
        attempt { dirs = Repo.filesList(id, root, path, "name", false)?.let { d -> d.optJSONArray("entries").objects().map { FEntry.child(root, path, it) } }.orEmpty().filter { it.dir } }
            .onFailure { err = friendlyError(it) }
    }
    AlertDialog(onDismissRequest = dismiss,
        title = { Text(at?.let { (rt, p) -> (roots.firstOrNull { it.id == rt }?.name ?: rt) + "/" + p } ?: "Pick a place", fontSize = 16.sp, maxLines = 2) },
        text = {
            LazyColumn(Modifier.height(340.dp)) {
                if (at == null) itemsSafe(roots, key = { it.id }) { rt -> ListRow(rt.name, "${bytesLabel(rt.free)} free", onClick = { at = rt.id to "" }) }
                else {
                    item { ListRow("‹ Up", null, onClick = { val (rt, p) = at!!; at = if (p.isBlank()) null else rt to p.substringBeforeLast('/', "") }) }
                    itemsSafe(dirs, key = { it.key }) { d -> ListRow("▸ " + d.name, null, onClick = { at = d.root to d.path }) }
                }
                err?.let { item { Text(it, color = Bad, fontSize = 12.sp) } }
            }
        },
        confirmButton = { TextButton(enabled = at != null, onClick = { at?.let { pick(it.first, it.second) } }) { Text(action) } },
        dismissButton = { TextButton(onClick = dismiss) { Text("Cancel") } })
}

// ---------------------------------------------------------------------------- image viewer

@Composable
private fun ImageViewer(id: String, list: List<FEntry>, start: Int, onClose: () -> Unit, onConvert: (FEntry) -> Unit = {}, onDownload: (FEntry) -> Unit) {
    val ctx = LocalContext.current
    val pager = rememberPagerState(start) { list.size }
    val scope = rememberCoroutineScope()
    val cur = list.getOrNull(pager.currentPage)
    Column(Modifier.fillMaxSize().background(Color.Black)) {
        Row(Modifier.fillMaxWidth().padding(8.dp), verticalAlignment = Alignment.CenterVertically) {
            IconBox(Icons.Default.Close, "Close", onClose)
            Text("  " + (cur?.name ?: ""), color = Color.White, fontSize = 14.sp, maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f))
            cur?.let { e ->
                HlButton("Full size", small = true) {
                    FileTasks.run("Getting ${e.name}…") { say -> withContext(Dispatchers.Main) { openLocal(ctx, toCache(ctx, id, e, say), mimeOf(e.name)) } ?: "Opened ${e.name}" }
                }
                Spacer(Modifier.width(6.dp))
                HlButton("Convert…", small = true) { onConvert(e) }
                Spacer(Modifier.width(6.dp))
                HlButton("Save", small = true, fill = true) { onDownload(e) }
            }
        }
        val task by FileTasks.status.collectAsState()
        task?.let { Text(it, color = Color.White, fontSize = 11.sp, modifier = Modifier.padding(horizontal = 12.dp)) }
        HorizontalPager(pager, Modifier.weight(1f).fillMaxWidth()) { i ->
            val e = list[i]
            var bmp by remember(e.key) { mutableStateOf<Bitmap?>(null) }
            var failed by remember(e.key) { mutableStateOf(false) }
            LaunchedEffect(e.key) { bmp = FThumbs.get(id, e, 1600) ?: FThumbs.get(id, e, 320); failed = bmp == null }
            Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                bmp?.let { Image(it.asImageBitmap(), e.name, Modifier.fillMaxSize(), contentScale = ContentScale.Fit) }
                    ?: Text(if (failed) "No preview. Tap Full size." else "Loading…", color = Color.Gray)
            }
        }
        LazyRow(Modifier.fillMaxWidth().height(64.dp).padding(4.dp), horizontalArrangement = Arrangement.spacedBy(4.dp)) {
            itemsIndexed(list, key = { _, e -> e.key }) { i, e ->
                FileThumb(id, e, Modifier.size(56.dp).clip(RoundedCornerShape(6.dp))
                    .border(if (i == pager.currentPage) 2.dp else 0.dp, if (i == pager.currentPage) P.acc else Color.Transparent, RoundedCornerShape(6.dp))
                    .clickable { scope.launch { pager.animateScrollToPage(i) } }, 18)
            }
        }
    }
}

// ---------------------------------------------------------------------------- audio / video

/** ExoPlayer source for a file manager file: read in pieces through the encrypted channel (seeking works). */
@OptIn(UnstableApi::class)
class FileSource(private val serverId: String, private val root: String, private val path: String, private val total: Long) : BaseDataSource(true) {
    private var pos = 0L
    private var end = 0L
    private var buf = ByteArray(0)
    private var bufStart = 0L
    private var uri: Uri? = null
    private var open = false

    override fun open(dataSpec: DataSpec): Long {
        uri = dataSpec.uri
        transferInitializing(dataSpec)
        pos = dataSpec.position
        end = if (dataSpec.length == C.LENGTH_UNSET.toLong()) total else minOf(total, pos + dataSpec.length)
        open = true
        transferStarted(dataSpec)
        return end - pos
    }

    override fun read(target: ByteArray, offset: Int, length: Int): Int {
        if (length == 0) return 0
        if (pos >= end) return C.RESULT_END_OF_INPUT
        if (pos < bufStart || pos >= bufStart + buf.size) {
            val want = minOf(LibrarySource.PIECE.toLong(), end - pos).toInt()
            buf = runBlocking { Repo.filesRead(serverId, root, path, pos, want) }
            bufStart = pos
            if (buf.isEmpty()) return C.RESULT_END_OF_INPUT
        }
        val n = minOf(length, (bufStart + buf.size - pos).toInt())
        System.arraycopy(buf, (pos - bufStart).toInt(), target, offset, n)
        pos += n
        bytesTransferred(n)
        return n
    }

    override fun getUri(): Uri? = uri
    override fun close() { if (open) { open = false; transferEnded() }; buf = ByteArray(0) }
}

@OptIn(UnstableApi::class)
@Composable
fun FilePlayerScreen(id: String, root: String, path: String, size: Long, kind: String, nav: NavHostController) {
    val ctx = LocalContext.current
    var error by remember { mutableStateOf<String?>(null) }
    val name = path.substringAfterLast('/')
    DisposableEffect(id, root, path) {
        val p = Playback.get(ctx)
        Playback.kind = "files"; Playback.queue = emptyList(); Playback.index = -1
        val listener = object : Player.Listener {
            override fun onPlayerError(e: PlaybackException) {
                var c: Throwable? = e
                while (c != null && c !is Api.HttpError) c = c.cause
                error = friendlyError(c ?: e)
            }
        }
        p.addListener(listener)
        p.setMediaSource(ProgressiveMediaSource.Factory(DataSource.Factory { FileSource(id, root, path, size) })
            .createMediaSource(MediaItem.fromUri("homelab://files/" + Uri.encode("$root/$path"))))
        p.prepare()
        p.playWhenReady = true
        onDispose { p.removeListener(listener); if (kind == "video") p.stop() }
    }
    Column(Modifier.fillMaxSize()) {
        HlBackHeader(name, { nav.popBackStack() }, kicker = "Files // " + if (kind == "video") "Video" else "Audio")
        error?.let { Text(it, color = Bad, fontSize = 13.sp, modifier = Modifier.padding(16.dp)) }
        AndroidView(modifier = Modifier.weight(1f).fillMaxWidth(), factory = { c ->
            PlayerView(c).apply { player = Playback.get(c); useController = true; setShowBuffering(PlayerView.SHOW_BUFFERING_WHEN_PLAYING) }
        })
        if (kind == "audio") Lbl("Keeps playing when you leave this screen. Stop it here.", modifier = Modifier.padding(16.dp))
        if (kind == "audio") Row(Modifier.padding(horizontal = 14.dp, vertical = 8.dp)) { HlButton("Stop", fill = true) { Playback.stop(ctx); nav.popBackStack() } }
    }
}

// ---------------------------------------------------------------------------- Paperless downloads, trash (2.61)

/** A server download in 4 MB pieces into the "open" cache. An older server that ignores offset/length sends the whole
 *  file at once (a reply bigger than a piece, or the same bytes again): that reply is taken as the file. */
suspend fun fetchToCache(ctx: Context, key: String, name: String, read: suspend (Long, Int) -> ByteArray): File {
    val dir = File(ctx.cacheDir, "open").apply { mkdirs() }
    val f = File(dir, name)
    val part = File(dir, "$name.part")
    val piece = 4 shl 20
    part.outputStream().use { out ->
        var off = 0L
        var first: ByteArray? = null
        while (true) {
            val b = read(off, piece)
            if (b.isEmpty()) break
            if (off == 0L) first = b
            else if (first != null && b.size == first.size && b.contentEquals(first)) break   // ranges ignored: same file again
            out.write(b)
            off += b.size
            if (b.size != piece) break
        }
    }
    if (part.length() == 0L) { part.delete(); throw java.io.IOException("$name came back empty ($key)") }
    f.delete(); part.renameTo(f)
    return f
}

/** One disk's trash: what was deleted, when, how big; restore some or all, or empty it for good. */
@Composable
private fun TrashView(id: String, root: String, roots: List<FRoot>, onRoot: (String) -> Unit, changed: () -> Unit) {
    val r = rememberRunner()
    val confirm = rememberConfirm()
    var data by remember(root) { mutableStateOf<JSONObject?>(null) }
    var tick by remember { mutableIntStateOf(0) }
    val picked = remember(root) { mutableStateListOf<String>() }
    LaunchedEffect(root, tick) { r.run { data = Repo.filesTrash(id, root) } }
    val items = data?.optJSONArray("items").objects()
    fun restore(tokens: List<String>) = FileTasks.run("Restoring ${tokens.size} item(s)…") { say ->
        val back = tokens.mapNotNull { t -> runCatching { Repo.filesRestore(id, root, t)?.optString("path") }.getOrElse { say(friendlyError(it)); null } }
        picked.clear(); tick++; changed()
        if (back.size == 1) "Restored to ${back[0].ifBlank { "its folder" }}" else "Restored ${back.size} of ${tokens.size} item(s) to where they were"
    }
    Column(Modifier.fillMaxSize()) {
        if (roots.size > 1) Row(Modifier.padding(horizontal = 16.dp)) { ChipRow { roots.forEach { rt -> HlChip(rt.name, rt.id == root) { onRoot(rt.id) } } } }
        Row(Modifier.fillMaxWidth().padding(horizontal = 14.dp, vertical = 4.dp), verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            Lbl("${items.size} item(s) · ${bytesLabel(data?.optLong("bytes") ?: 0)}", mono = true, modifier = Modifier.weight(1f))
            if (picked.isNotEmpty()) HlButton("Restore ${picked.size}", small = true, fill = true) { restore(picked.toList()) }
            else if (items.isNotEmpty()) HlButton("Select all", small = true) { picked.addAll(items.map { it.optString("token") }) }
            if (items.isNotEmpty()) HlButton("Empty", small = true, color = Bad) {
                confirm.ask("Delete everything in the trash of ${roots.firstOrNull { it.id == root }?.name ?: root} for good? " +
                    "${items.size} item(s), ${bytesLabel(data?.optLong("bytes") ?: 0)}. This can't be undone.") {
                    r.run {
                        val freed = Repo.filesTrashEmpty(id, root)?.optLong("freed") ?: 0
                        FileTasks.status.value = "Trash emptied" + if (freed > 0) ": ${bytesLabel(freed)} freed" else ""
                        tick++
                    }
                }
            }
        }
        r.error?.let { Text(friendlyError(Exception(it)), color = Bad, fontSize = 12.sp, modifier = Modifier.padding(horizontal = 16.dp)) }
        if (data != null && items.isEmpty()) Lbl("The trash is empty", modifier = Modifier.padding(16.dp))
        LazyColumn(Modifier.weight(1f), contentPadding = PaddingValues(14.dp, 4.dp, 14.dp, 16.dp)) {
            itemsSafe(items, key = { it.optString("token") }) { t ->
                val token = t.optString("token")
                val on = token in picked
                val path = t.optString("path")
                val whenMs = t.optDouble("when", 0.0).toLong()
                Row(Modifier.fillMaxWidth().clip(panelShape()).background(if (on) P.acc.copy(alpha = 0.16f) else Color.Transparent)
                    .combinedClickable(onClick = { if (on) picked.remove(token) else picked.add(token) }, onLongClick = { if (!on) picked.add(token) })
                    .padding(vertical = 8.dp, horizontal = 4.dp), verticalAlignment = Alignment.CenterVertically) {
                    LineIcon(kindIcon(kindOf(path)), P.mute, 22.dp)
                    Column(Modifier.weight(1f).padding(start = 10.dp)) {
                        Text(path.substringAfterLast('/'), fontSize = 14.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
                        Lbl(listOf(bytesLabel(t.optLong("size")), if (whenMs > 0) "deleted " + dateLabel(whenMs) else "",
                            path.substringBeforeLast('/', "").ifBlank { "(top)" }).filter { it.isNotBlank() }.joinToString(" · "), mono = true)
                    }
                    if (on) IconText("✓", color = P.acc, fontSize = 16.sp)
                    else HlButton("Restore", small = true) { restore(listOf(token)) }
                }
            }
        }
    }
}

/** A Files thumbnail for other screens (Duplicates). */
@Composable
fun FileThumbPublic(id: String, e: FEntry, modifier: Modifier) = FileThumb(id, e, modifier, 20)


/**
 * 2026-12-08 (owner: "able to see the whole SSD and HDD file system, and search for file locations like
 * ~/Splats/a5a793496f1b"): type a path (~/..., /hdd/..., /fast/...) to open it, or part of a name to find it anywhere on
 * the server's drives - not only in the indexed libraries (GET /v1/files/locate, /v1/files/where; managers).
 */
@Composable
fun PathJump(id: String, onGo: (String, String) -> Unit) {
    val r = rememberRunner()
    var q by rememberSaveable { mutableStateOf("") }
    var hits by remember { mutableStateOf<List<JSONObject>?>(null) }
    fun goTo(root: String, rel: String, dir: Boolean) = onGo(root, if (dir) rel else rel.substringBeforeLast('/', ""))
    Column(Modifier.padding(horizontal = 16.dp, vertical = 4.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
        OutlinedTextField(q, { q = it; hits = null }, singleLine = true, modifier = Modifier.fillMaxWidth(),
            placeholder = { Text("Go to a path or find a name (~/Splats, a5a79…)") },
            trailingIcon = { if (q.isNotBlank()) TextButton(enabled = !r.busy, onClick = {
                r.run {
                    val t = q.trim()
                    if (t.startsWith("~") || t.startsWith("/")) {
                        val o = Repo.callAny(id, "GET", "/v1/files/locate?path=" + Uri.encode(t)) as? JSONObject ?: error("No answer")
                        goTo(o.optString("root"), o.optString("rel"), o.optBoolean("dir")); q = ""
                    } else hits = (Repo.callAny(id, "GET", "/v1/files/where?name=" + Uri.encode(t)) as? JSONObject)?.optJSONArray("results").objects()
                }
            }) { Text(if (r.busy) "…" else "Go") } })
        r.error?.let { Lbl(it, color = Bad) }
        hits?.let { list ->
            if (list.isEmpty()) Lbl("Nothing with “${q.trim()}” in its name on the server's drives.")
            list.take(30).forEach { h ->
                Row(Modifier.fillMaxWidth().clip(RoundedCornerShape(10.dp)).clickable { goTo(h.optString("root"), h.optString("rel"), h.optBoolean("dir")); hits = null }
                    .padding(horizontal = 8.dp, vertical = 6.dp), verticalAlignment = Alignment.CenterVertically) {
                    LineIcon(if (h.optBoolean("dir")) Ico.FOLDER else Ico.NOTES, ThemeState.palette.acc, 18.dp, 22f)
                    Spacer(Modifier.width(8.dp))
                    Text(h.optString("path"), fontSize = 13.sp, maxLines = 2, overflow = TextOverflow.Ellipsis)
                }
            }
        }
    }
}
