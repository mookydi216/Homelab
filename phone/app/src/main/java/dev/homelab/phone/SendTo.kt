package dev.homelab.phone

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.content.Context
import android.content.pm.ServiceInfo
import android.net.Uri
import android.os.Build
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import androidx.work.CoroutineWorker
import androidx.work.ForegroundInfo
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import androidx.work.workDataOf
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.io.File

/*
 * "Send to Homelab" (2.63): one share target for any files, several at once, text and links.
 *   photos / videos   -> the phone's photo-sync folder in the cloud (same upload as Auto-sync)
 *   documents         -> Documents (Paperless, POST /v1/paperless/upload) or Files (a folder you pick)
 *   anything else     -> Files
 *   links             -> Saved pages or YouTube download (magnets / .torrent go to Downloads, see TorrentShare)
 *   plain text        -> a note
 * The last choice per kind is remembered. Files are copied to the app's cache first (the share permission ends with
 * the screen), then a background job uploads them with a progress notification.
 */

object SendShare {
    @Volatile var uris: List<Uri> = emptyList()
    @Volatile var text: String? = null
}

private data class Shared(val uri: Uri, val name: String, val size: Long, val mime: String)

/** One share destination. No Android types here: the picker and the status lines are unit-tested. */
internal data class SendTarget(val id: String, val label: String, val short: String, val detail: String)

internal object SendTargets {
    fun options(kind: String, allowPaperless: Boolean): List<SendTarget> = buildList {
        when (kind) {
            "link" -> {
                add(SendTarget("page", "Saved pages", "Saved pages", "Keep a copy of the link to read later"))
                add(SendTarget("youtube", "Download the video", "Video", "Download with YouTube and other sites"))
                add(SendTarget("movie", "Get this movie", "Movie", "Radarr downloads it for you"))
                add(SendTarget("auto", "Let the assistant file it", "Auto", "It decides: Watch later, Saved pages, Notes, Ideas, Reminders…"))
            }
            "text" -> {
                add(SendTarget("note", "A new note", "Note", "Save the text as a note"))
                add(SendTarget("movie", "Get this movie", "Movie", "Radarr downloads it for you"))
                add(SendTarget("auto", "Let the assistant file it", "Auto", "It decides: Notes, Diary, Ideas, Reminders, links…"))
            }
            else -> {
                if (kind == "media") add(SendTarget("photos", "Phone photo sync", "Photos", "Same cloud folder as Auto-sync"))
                if (allowPaperless) add(SendTarget("paperless", "Documents (Paperless)", "Documents", "Searchable and OCR'd in Paperless"))
                if (kind == "audio") add(SendTarget("audiobook", "One audiobook", "Audiobooks", "A chapter per file, into Books"))
                add(SendTarget("files", "Files", "Files", "A folder on the server"))
                add(SendTarget("convert", "Convert", "Convert", "Change the file format with File tools"))
            }
        }
    }

    /** Saved choice wins when it is still offered; a film link always starts on "Get this movie". */
    fun pick(targets: List<SendTarget>, saved: String?, movieLink: Boolean): String = when {
        movieLink && targets.any { it.id == "movie" } -> "movie"
        saved != null && saved != "movie" && targets.any { it.id == saved } -> saved
        else -> targets.firstOrNull()?.id.orEmpty()
    }

    fun where(dest: String): String = when (dest) {
        "photos" -> "photo sync"
        "paperless" -> "Documents"
        "note" -> "notes"
        else -> "Files"
    }

    fun progress(dest: String, done: Int, total: Int, current: String = ""): String {
        val what = current.takeIf { it.isNotBlank() }?.let { " ($it)" }.orEmpty()
        return "Sending $done of $total$what to ${where(dest)}…"
    }

    fun result(dest: String, done: Int, total: Int, problem: String?): String = when {
        problem.isNullOrBlank() -> "Sent $done file(s) to ${where(dest)}"
        done > 0 -> "Sent $done of $total to ${where(dest)} — $problem"
        else -> "Couldn't send to ${where(dest)}: $problem"
    }
}

/** What the share screen shows while the background worker runs. */
internal data class SendState(val server: String, val dest: String, val done: Int, val total: Int,
                              val current: String = "", val problem: String? = null, val finished: Boolean = false)

internal object SendProgress {
    val state = MutableStateFlow<SendState?>(null)
    fun start(server: String, dest: String, total: Int) {
        state.value = SendState(server, dest, 0, total)
    }
    fun step(server: String, dest: String, done: Int, total: Int, current: String) {
        state.value = SendState(server, dest, done, total, current)
    }
    fun finish(server: String, dest: String, done: Int, total: Int, problem: String?) {
        state.value = SendState(server, dest, done, total, problem = problem, finished = true)
    }
}

// "Share to audiobooks": audio handed over from another app (or a long-press Share on several chapter files).
private val SHARE_AUDIO_EXT = setOf("m4a", "m4b", "mp3", "flac", "wav", "ogg", "oga", "aac", "opus", "wma", "aiff")
private fun isSharedAudio(f: Shared) = f.mime.startsWith("audio/") || SHARE_AUDIO_EXT.contains(f.name.substringAfterLast('.', "").lowercase())

/** Copies what was shared into a new folder in the cache. Files that can't be read are left out; two with the same name both arrive. */
private suspend fun copyIn(ctx: Context, files: List<Shared>, where: String): List<File> = withContext(Dispatchers.IO) {
    val dir = File(ctx.cacheDir, "$where/${System.currentTimeMillis()}").apply { mkdirs() }
    val names = HashSet<String>()
    files.mapNotNull { f ->
        val out = File(dir, freeName(f.name.replace('/', '_'), names))
        val copied = attempt { ctx.contentResolver.openInputStream(f.uri)?.use { i -> out.outputStream().use { o -> i.copyTo(o) } } }.getOrNull()
        if (copied == null) { out.delete(); null } else out
    }
}

/** [name], or "name (2).ext" and so on when it is in [taken]; adds what it returns to [taken]. */
internal fun freeName(name: String, taken: MutableSet<String>): String {
    if (taken.add(name)) return name
    val ext = name.substringAfterLast('.', "").let { if (it.isEmpty()) "" else ".$it" }
    val base = name.removeSuffix(ext)
    var n = 2
    while (!taken.add("$base ($n)$ext")) n++
    return "$base ($n)$ext"
}

private fun sendPrefs(ctx: Context) = ctx.getSharedPreferences("sendto", Context.MODE_PRIVATE)

@Composable
fun SendToScreen(nav: NavHostController) {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    val servers by Repo.servers.collectAsState()
    val links by Repo.links.collectAsState()
    var s by remember { mutableStateOf(Focus.resolve(servers, links)) }
    val uris = remember { SendShare.uris }
    val text = remember { SendShare.text }
    val files = remember(uris) {
        uris.map { u ->
            var name = u.lastPathSegment?.substringAfterLast('/') ?: "file"; var size = 0L
            runCatching {
                ctx.contentResolver.query(u, null, null, null, null)?.use { c ->
                    if (c.moveToFirst()) {
                        c.getColumnIndex(android.provider.OpenableColumns.DISPLAY_NAME).takeIf { it >= 0 }?.let { name = c.getString(it) ?: name }
                        c.getColumnIndex(android.provider.OpenableColumns.SIZE).takeIf { it >= 0 }?.let { size = c.getLong(it) }
                    }
                }
            }
            Shared(u, name, size, ctx.contentResolver.getType(u) ?: mimeOf(name))
        }
    }
    val link = text?.let { Regex("https?://\\S+").find(it)?.value?.trimEnd('.', ',', ')') }
    val media = files.isNotEmpty() && files.all { it.mime.startsWith("image/") || it.mime.startsWith("video/") }
    val audio = files.isNotEmpty() && files.all(::isSharedAudio)
    val docs = files.isNotEmpty() && files.all { kindOf(it.name) == "document" || it.mime == "application/pdf" || it.mime.startsWith("image/") }
    val kind = when { files.isEmpty() && link != null -> "link"; files.isEmpty() -> "text"; audio -> "audio"; media -> "media"; docs -> "doc"; else -> "other" }
    val targets = remember(kind, docs) { SendTargets.options(kind, docs) }
    // 2.69: an IMDb / TMDB / Letterboxd / Jellyfin link always starts on "Get this movie" (GetMovie.kt)
    var choice by remember(kind) {
        mutableStateOf(SendTargets.pick(targets, sendPrefs(ctx).getString(kind, null),
            files.isEmpty() && MovieShare.looksLikeMovie(text)))
    }
    val target = targets.firstOrNull { it.id == choice } ?: targets.firstOrNull()
    var started by remember { mutableStateOf(false) }
    val progress by SendProgress.state.collectAsState()
    var roots by remember { mutableStateOf<List<FRoot>>(emptyList()) }
    var folder by remember { mutableStateOf<Pair<String, String>?>(null) }
    var picking by remember { mutableStateOf(false) }
    var status by remember { mutableStateOf<String?>(null) }
    var busy by remember { mutableStateOf(false) }
    LaunchedEffect(s?.id, choice) {
        val sid = s?.id ?: return@LaunchedEffect
        if (choice == "files" && roots.isEmpty()) runCatching { roots = Repo.filesRoots(sid).map(FRoot::of) }.onFailure { status = friendlyError(it) }
        if (choice == "files" && folder == null) sendPrefs(ctx).getString("folder:$sid", null)?.split('|', limit = 2)?.takeIf { it.size == 2 }?.let { folder = it[0] to it[1] }
    }
    if (picking && s != null) FolderPicker(s!!.id, roots, "Send here", { picking = false }) { r, p -> folder = r to p; picking = false }

    Column(Modifier.fillMaxSize()) {
        HlBackHeader("Send to Homelab", { nav.popBackStack() }, kicker = "Share // Send")
        Column(Modifier.weight(1f).verticalScroll(rememberScrollState()).padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Panel {
                PanelHead(when (kind) { "link" -> "Link"; "text" -> "Text"; else -> "${files.size} file" + if (files.size == 1) "" else "s" },
                    if (files.isNotEmpty()) bytesLabel(files.sumOf { it.size }) else null, ThemeState.palette.acc)
                if (files.isNotEmpty()) files.take(6).forEach { Lbl(it.name, mono = true) }
                if (files.size > 6) Lbl("… and ${files.size - 6} more")
                if (files.isEmpty()) Text(text.orEmpty(), fontSize = 13.sp, maxLines = 4, overflow = TextOverflow.Ellipsis)
            }
            if (servers.size > 1) ChipRow { servers.forEach { x -> HlChip(x.name, x.id == s?.id) { s = x } } }
            GroupLbl("Send it to")
            ChipRow { targets.forEach { t -> HlChip(t.short, t.id == choice) { choice = t.id } } }
            Panel {
                PanelHead(target?.label.orEmpty(), "Selected", ThemeState.palette.acc, small = true)
                Lbl(target?.detail.orEmpty())
                if (choice == "files") {
                    val f = folder
                    ListRow("Folder", if (f == null) "Pick one" else (roots.firstOrNull { it.id == f.first }?.name ?: f.first) + "/" + f.second,
                        onClick = { picking = true })
                }
            }
            val live = progress?.takeIf { started && it.server == s?.id && it.dest == choice }
            val line = when {
                live != null && live.finished -> SendTargets.result(live.dest, live.done, live.total, live.problem)
                live != null -> SendTargets.progress(live.dest, live.done, live.total, live.current)
                else -> status
            }
            line?.let {
                val failed = live?.problem != null || it.startsWith("Couldn't")
                val doneLine = live?.finished == true && !failed || it.contains("done", ignoreCase = true)
                Text(it, fontSize = 13.sp, color = if (failed) Bad else if (doneLine) Good else ThemeState.palette.acc)
            }
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                HlButton(if (busy) "Preparing…" else "Send to ${target?.short.orEmpty()}", fill = true,
                    enabled = s != null && !busy && target != null && (choice != "files" || folder != null)) {
                    val sid = s!!.id
                    sendPrefs(ctx).edit().putString(kind, choice).apply()
                    folder?.let { sendPrefs(ctx).edit().putString("folder:$sid", it.first + "|" + it.second).apply() }
                    when (choice) {
                        "page" -> nav.navigate("savepage?url=" + Uri.encode(link)) { popUpTo("sendto") { inclusive = true } }
                        "youtube" -> nav.navigate("ytshare?url=" + Uri.encode(link)) { popUpTo("sendto") { inclusive = true } }
                        "movie" -> nav.navigate("getmovie?q=" + Uri.encode(text.orEmpty())) { popUpTo("sendto") { inclusive = true } }
                        "audiobook" -> scope.launch {
                            // copy out of the sharing app first (its permission ends with this screen); open File tools
                            // with the audiobook target and "into Books" already chosen, so one tap finishes the import.
                            val local = copyIn(ctx, files, "audiobook-in").map { Uri.fromFile(it) }
                            if (local.isEmpty()) { status = "Couldn't read the shared files"; return@launch }
                            ConvertShare.pending = local
                            ConvertShare.audiobook = true
                            ConvertShare.bookTitle = files.minByOrNull { it.name.length }?.name
                                ?.substringBeforeLast('.')?.replace(Regex("^\\d+\\s*[-_.]?\\s*"), "")?.trim().orEmpty()
                            nav.navigate("convert/${Uri.encode(sid)}") { popUpTo("sendto") { inclusive = true } }
                        }
                        "convert" -> scope.launch {
                            // copy out of the sharing app first (its permission ends with this screen), then open File tools
                            val local = copyIn(ctx, files, "convert-in").map { Uri.fromFile(it) }
                            ConvertShare.pending = local
                            nav.navigate("convert/${Uri.encode(sid)}") { popUpTo("sendto") { inclusive = true } }
                        }
                        "auto" -> scope.launch {   // 2026-12-07: the send-anything inbox (agent/capture.py)
                            busy = true
                            status = runCatching {
                                val o = Repo.callAny(sid, "POST", "/v1/capture", org.json.JSONObject().put("text", text.orEmpty()).put("from", "share"), timeout = 60_000) as? org.json.JSONObject
                                val rows = o?.optJSONArray("results").objects().ifEmpty { listOfNotNull(o) }
                                "Filed: " + rows.joinToString(", ") { it.optString("label") }
                            }.getOrElse { friendlyError(it) }
                            busy = false
                        }
                        "note" -> scope.launch {
                            busy = true
                            status = runCatching { Repo.noteSave(sid, "note-${System.currentTimeMillis()}", text.orEmpty(), false, 0); "Sending done: saved as a note" }
                                .getOrElse { friendlyError(it) }
                            busy = false
                        }
                        else -> scope.launch {
                            busy = true
                            started = true
                            // copy out of the sharing app now: its permission ends with this screen
                            val copies = copyIn(ctx, files, "outbox")
                            if (copies.isEmpty()) { status = "Couldn't read the shared files"; busy = false; return@launch }
                            SendWorker.start(ctx, sid, choice, folder?.first.orEmpty(), folder?.second.orEmpty(), copies.first().parentFile!!)
                            status = "Sending ${copies.size} file(s) in the background: see the notification."
                            busy = false
                            SendShare.uris = emptyList()
                        }
                    }
                }
                if (live != null && (live.finished || busy)) HlButton("Done") { nav.popBackStack() }
                else if (status?.startsWith("Sending") == true) HlButton("Done") { nav.popBackStack() }
            }
            if (choice == "photos") Hint("Goes into the same cloud folder as Auto-sync (\"Shared\" next to the camera). Needs Auto-sync or a sign-in on this phone.")
        }
    }
}

/** Uploads the copied files, one by one, with a progress notification; the copies are deleted afterwards. */
class SendWorker(ctx: Context, params: WorkerParameters) : CoroutineWorker(ctx, params) {
    override suspend fun doWork(): androidx.work.ListenableWorker.Result {
        val ctx = applicationContext
        val id = inputData.getString("server") ?: return androidx.work.ListenableWorker.Result.failure()
        val dest = inputData.getString("dest").orEmpty()
        val root = inputData.getString("root").orEmpty()
        val folder = inputData.getString("folder").orEmpty()
        // "paths": jobs queued by a version before 2026-12-23
        val paths = inputData.getString("dir")?.let { File(it).listFiles()?.sortedBy { f -> f.name }.orEmpty() }
            ?: inputData.getString("paths").orEmpty().split('\n').filter { it.isNotBlank() }.map(::File).filter { it.exists() }
        val where = SendTargets.where(dest)
        SendProgress.start(id, dest, paths.size)
        runCatching { setForeground(info("Sending ${paths.size} file(s) to $where", 0)) }
        var ok = 0
        val problems = ArrayList<String>()
        val key = if (dest == "photos") SyncStore.key(ctx, id) ?: Repo.mediaSession(id) else null
        val layout = if (dest == "photos" && key != null) runCatching { Repo.cloudCall(id, key, "GET", "/v1/sync/dest")?.optString("layout") }.getOrNull().orEmpty().ifBlank { "device" } else ""
        val device = (Build.MODEL ?: "Phone").replace(Regex("[^A-Za-z0-9 _.-]"), "_")
        paths.forEachIndexed { i, f ->
            SendProgress.step(id, dest, i, paths.size, f.name)
            note(ctx, "Sending ${f.name} (${i + 1} of ${paths.size}) to $where", i * 100 / paths.size.coerceAtLeast(1))
            // attempt: a job Android stops half way (connection lost) must keep the file, it runs again later
            val r = attempt {
                when (dest) {
                    "photos" -> {
                        key ?: throw java.io.IOException("set up Auto-sync (or sign in) on this phone first")
                        val remote = photoRemotePath(layout, device, "Shared/", "", f.name, f.lastModified())
                        SyncEngine.upload(ctx, id, key, LocalFile(Uri.fromFile(f), f.length(), f.lastModified(), remote, false))
                    }
                    "paperless" -> Repo.paperlessUpload(id, f.name, f.nameWithoutExtension, f.readBytes())
                    else -> {
                        val stopped = mutableListOf<String>()
                        uploadInto(ctx, id, root, folder, listOf(Uri.fromFile(f)), {}, stopped)
                        if (stopped.isNotEmpty()) throw java.io.IOException(stopped.joinToString(" "))
                    }
                }
            }
            if (r.isSuccess) ok++ else problems += "${f.name}: " + friendlyError(r.exceptionOrNull()!!)
            f.delete()
        }
        paths.firstOrNull()?.parentFile?.let { d -> if (d.listFiles().isNullOrEmpty()) d.delete() }
        val problem = problems.firstOrNull()
        SendProgress.finish(id, dest, ok, paths.size, problem)
        val nm = ctx.getSystemService(NotificationManager::class.java)
        nm.notify(DONE, Notification.Builder(ctx, "sendto").setSmallIcon(android.R.drawable.stat_sys_upload_done)
            .setContentTitle(SendTargets.result(dest, ok, paths.size, problem))
            .setStyle(Notification.BigTextStyle().bigText(problems.joinToString("\n").ifBlank { "Done" }))
            .setAutoCancel(true).build())
        return androidx.work.ListenableWorker.Result.success()
    }

    override suspend fun getForegroundInfo(): ForegroundInfo = info("Sending to Homelab", 0)

    private fun info(text: String, pct: Int): ForegroundInfo {
        val n = build(applicationContext, text, pct)
        return if (Build.VERSION.SDK_INT >= 29) ForegroundInfo(NOTE, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC) else ForegroundInfo(NOTE, n)
    }

    companion object {
        private const val NOTE = 4712
        private const val DONE = 4713
        private fun build(ctx: Context, text: String, pct: Int): Notification {
            ctx.getSystemService(NotificationManager::class.java)
                .createNotificationChannel(NotificationChannel("sendto", "Send to Homelab", NotificationManager.IMPORTANCE_LOW))
            return Notification.Builder(ctx, "sendto").setSmallIcon(android.R.drawable.stat_sys_upload)
                .setContentTitle(text).setProgress(100, pct, false).setOngoing(true).build()
        }
        private fun note(ctx: Context, text: String, pct: Int) =
            runCatching { ctx.getSystemService(NotificationManager::class.java).notify(NOTE, build(ctx, text, pct)) }

        fun start(ctx: Context, server: String, dest: String, root: String, folder: String, dir: File) {
            // the folder, not the list of files: WorkManager refuses more than 10 KB of input (a big photo selection)
            val req = OneTimeWorkRequestBuilder<SendWorker>()
                .setInputData(workDataOf("server" to server, "dest" to dest, "root" to root, "folder" to folder, "dir" to dir.path))
                .setConstraints(androidx.work.Constraints.Builder().setRequiredNetworkType(androidx.work.NetworkType.CONNECTED).build())
                .build()
            WorkManager.getInstance(ctx).enqueue(req)
        }
    }
}
