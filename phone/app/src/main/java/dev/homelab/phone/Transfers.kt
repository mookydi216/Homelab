package dev.homelab.phone

import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.net.Uri
import android.os.Build
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Row
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.ExistingWorkPolicy
import androidx.work.ForegroundInfo
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import kotlinx.coroutines.launch
import kotlinx.coroutines.flow.MutableStateFlow
import org.json.JSONObject

/*
 * Transfers (2026-12-07, owner: "there is no place to see all the downloads progress to the server and to the phone
 * from the server or to the server from the phone"). Three directions, one page (the old Downloads inbox, extended):
 *
 *   To this phone   - OfflineMedia's queue (Offline.kt): several at once or one at a time, pause, resume, move to top.
 *   From this phone - [UploadQueue]: files added to a server library go through a queue that survives the app closing
 *                     and the connection dropping (WorkManager, resumes at the byte the server holds), plus
 *                     [LiveTransfers] for the short uploads that only live while their page is open (converter, app publish).
 *   On the server   - GET /v1/inbox: torrents, the *arr queues and manga chapters the server is fetching.
 */

/** Short uploads/downloads that run inside a page (not queued): shown on Transfers while they run. */
object LiveTransfers {
    data class Live(val title: String, val what: String, val total: Long, val done: Long, val up: Boolean, val started: Long)
    val items = mutableStateMapOf<String, Live>()
    fun begin(title: String, total: Long, up: Boolean, what: String = if (up) "Upload" else "Download"): String {
        val id = java.util.UUID.randomUUID().toString()
        runCatching { items[id] = Live(title, what, total, 0, up, System.currentTimeMillis()) }
        return id
    }
    fun progress(id: String, done: Long) { runCatching { items[id]?.let { items[id] = it.copy(done = done) } } }
    fun end(id: String) { runCatching { items.remove(id) } }
}

data class UploadEntry(val key: String, val server: String, val kind: String, val uri: String, val name: String, val size: Long,
                       val folder: String, val state: String, val done: Long, val error: String, val order: Long) {
    companion object {
        fun of(k: String, o: JSONObject) = UploadEntry(k, o.optString("server"), o.optString("kind"), o.optString("uri"), o.optString("name"),
            o.optLong("size"), o.optString("folder"), o.optString("state", "queued"), o.optLong("done"), o.optString("error"), o.optLong("order"))
    }
}

/** Files going from this phone into a server library, kept in a small JSON file so they survive app restarts. */
object UploadQueue {
    val changes = MutableStateFlow(0)
    private val lock = Any()
    private fun file(ctx: Context) = java.io.File(ctx.filesDir, "uploads.json")
    private fun read(ctx: Context): JSONObject = synchronized(lock) { runCatching { JSONObject(file(ctx).readText()) }.getOrDefault(JSONObject()) }
    private fun write(ctx: Context, j: JSONObject) {
        synchronized(lock) { val t = java.io.File(ctx.filesDir, "uploads.json.tmp"); t.writeText(j.toString()); t.renameTo(file(ctx)) }
        changes.value++
    }
    private fun change(ctx: Context, key: String, f: (JSONObject) -> Unit) = synchronized(lock) { val j = read(ctx); j.optJSONObject(key)?.let { f(it); write(ctx, j) } }

    fun all(ctx: Context): List<UploadEntry> = read(ctx).let { j -> j.keys().asSequence().map { UploadEntry.of(it, j.getJSONObject(it)) }.sortedBy { it.order }.toList() }

    /** Queue one picked file. The phone keeps read access to it across restarts (persistable permission). */
    fun add(ctx: Context, server: String, kind: String, uri: Uri, name: String, size: Long, folder: String = "") {
        runCatching { ctx.contentResolver.takePersistableUriPermission(uri, Intent.FLAG_GRANT_READ_URI_PERMISSION) }
        val key = "$server|$kind|$folder|$name|$size"
        synchronized(lock) {
            val j = read(ctx)
            if (!j.has(key)) j.put(key, JSONObject().put("server", server).put("kind", kind).put("uri", uri.toString()).put("name", name)
                .put("size", size).put("folder", folder).put("state", "queued").put("done", 0).put("order", System.currentTimeMillis()))
            else j.getJSONObject(key).put("state", "queued").put("error", "")
            write(ctx, j)
        }
        UploadWorker.start(ctx)
    }
    fun mark(ctx: Context, key: String, state: String, done: Long = -1, error: String = "") =
        change(ctx, key) { o ->
            // Pause can be pressed while a piece is under way or the connection is dropping: it stays paused
            if (o.optString("state") != "paused" || state == "done" || state == "error") o.put("state", state)
            o.put("error", error); if (done >= 0) o.put("done", done)
        }
    fun pause(ctx: Context, key: String) = change(ctx, key) { it.put("state", "paused") }
    fun resume(ctx: Context, key: String) { change(ctx, key) { it.put("state", "queued").put("error", "") }; UploadWorker.start(ctx) }
    fun moveToTop(ctx: Context, key: String) { val min = all(ctx).minOfOrNull { it.order } ?: 0L; change(ctx, key) { it.put("order", min - 1) } }
    fun remove(ctx: Context, key: String) {
        synchronized(lock) { val j = read(ctx); j.optJSONObject(key)?.optString("uri")?.let { u -> runCatching { ctx.contentResolver.releasePersistableUriPermission(Uri.parse(u), Intent.FLAG_GRANT_READ_URI_PERMISSION) } }; j.remove(key); write(ctx, j) }
    }
    fun clearDone(ctx: Context) = synchronized(lock) { val j = read(ctx); all(ctx).filter { it.state == "done" }.forEach { j.remove(it.key) }; write(ctx, j) }
    fun queue(ctx: Context) = all(ctx).filter { it.state == "queued" || it.state == "uploading" }
    fun isStopped(ctx: Context, key: String) = read(ctx).optJSONObject(key)?.optString("state").let { it == null || it == "paused" }
}

/** Sends [UploadQueue] (same "at once" setting as downloads). Survives app closes; a dropped connection retries in ~30 s. */
class UploadWorker(ctx: Context, params: WorkerParameters) : CoroutineWorker(ctx, params) {
    override suspend fun doWork(): Result = kotlinx.coroutines.coroutineScope {
        val ctx = applicationContext
        running = true
        var failed = false
        val active = java.util.Collections.synchronizedSet(mutableSetOf<String>())
        runCatching { setForeground(info("Sending to the server")) }
        try {
            while (true) {
                val waiting = UploadQueue.queue(ctx).filter { it.key !in active }
                if (active.isEmpty() && (waiting.isEmpty() || failed)) break
                if (failed || waiting.isEmpty() || active.size >= OfflineMedia.parallel(ctx)) { kotlinx.coroutines.delay(500); continue }
                val e = waiting.first()
                if (!Net.localOk(ctx, e.server)) { failed = true; continue }
                active += e.key
                launch { try { if (!one(ctx, e)) failed = true } finally { active -= e.key } }
            }
        } finally { running = false }
        if (!failed && UploadQueue.queue(ctx).isNotEmpty()) start(ctx)
        if (failed) Result.retry() else Result.success()
    }

    private suspend fun one(ctx: Context, e: UploadEntry): Boolean {
        UploadQueue.mark(ctx, e.key, "uploading")
        var last = 0L
        val r = runCatching {
            Repo.libraryUpload(ctx, e.server, e.kind, Uri.parse(e.uri), e.name, e.size, e.folder, startAt = e.done) { got ->
                if (UploadQueue.isStopped(ctx, e.key)) throw OfflineMedia.Stopped()
                if (got - last > 3_000_000 || got >= e.size) { last = got; UploadQueue.mark(ctx, e.key, "uploading", got) }
            }
        }
        if (r.isSuccess) { UploadQueue.mark(ctx, e.key, "done", e.size); return true }
        val ex = r.exceptionOrNull()!!
        if (ex is OfflineMedia.Stopped) return true
        if (ex is kotlinx.coroutines.CancellationException) throw ex
        val msg = friendlyError(ex)
        // a SecurityException / missing file: the phone lost access to it - asking again will not help
        return if (ex is Api.HttpError || ex is SecurityException || ex is java.io.FileNotFoundException) { UploadQueue.mark(ctx, e.key, "error", error = msg); true }
        else { UploadQueue.mark(ctx, e.key, "queued", error = msg); false }
    }

    override suspend fun getForegroundInfo(): ForegroundInfo = info("Sending to the server")
    private fun info(t: String): ForegroundInfo {
        val ctx = applicationContext
        val nm = ctx.getSystemService(android.app.NotificationManager::class.java)
        nm.createNotificationChannel(android.app.NotificationChannel("offline", "Offline downloads", android.app.NotificationManager.IMPORTANCE_LOW))
        val n = android.app.Notification.Builder(ctx, "offline").setSmallIcon(android.R.drawable.stat_sys_upload).setContentTitle(t).setOngoing(true).build()
        return if (Build.VERSION.SDK_INT >= 29) ForegroundInfo(4712, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC) else ForegroundInfo(4712, n)
    }

    companion object {
        @Volatile var running = false
        fun start(ctx: Context) {
            if (running) { UploadQueue.changes.value++; return }
            val req = OneTimeWorkRequestBuilder<UploadWorker>()
                // 2026-12-08 (owner: "the downloads aren't working, an hour and still nothing"): no network rule here. A Wi-Fi
                // without internet (the server's own) leaves mobile data as Android's default, so "unmetered" never came.
                // The worker itself checks the server answers on the local network (Net.localOk) and retries in 30 s.
                .setConstraints(Constraints.Builder().setRequiredNetworkType(androidx.work.NetworkType.NOT_REQUIRED).build())
                .setBackoffCriteria(androidx.work.BackoffPolicy.LINEAR, 30, java.util.concurrent.TimeUnit.SECONDS)
                .setExpedited(androidx.work.OutOfQuotaPolicy.RUN_AS_NON_EXPEDITED_WORK_REQUEST).build()
            WorkManager.getInstance(ctx).enqueueUniqueWork("uploads", ExistingWorkPolicy.REPLACE, req)
        }
    }
}

/** Kick both queues: on app open, and whenever a network comes back (so nothing waits for WorkManager's next retry). */
object TransferKick {
    @Volatile private var registered = false
    fun now(ctx: Context) {
        val app = ctx.applicationContext
        Away.bg.launch {   // 2026-12-19: off the screen thread, a long list made opening the app stutter
            runCatching { OfflineMedia.checkUp(app) }   // 2026-12-09: stuck "downloading" items, missing files, leftovers
            runCatching { if (OfflineMedia.pending(app)) OfflineWorker.start(app) }
            runCatching { if (UploadQueue.queue(app).isNotEmpty()) UploadWorker.start(app) }
        }
        if (registered) return
        registered = true
        runCatching {
            app.getSystemService(android.net.ConnectivityManager::class.java)?.registerDefaultNetworkCallback(object : android.net.ConnectivityManager.NetworkCallback() {
                override fun onAvailable(network: android.net.Network) {
                    runCatching { OfflineMedia.checkUp(app) }
                    runCatching { if (OfflineMedia.pending(app)) OfflineWorker.start(app) }
                    runCatching { if (UploadQueue.queue(app).isNotEmpty()) UploadWorker.start(app) }
                }
            })
        }
    }
}

private fun pctOf(done: Long, size: Long) = if (size > 0) (done.toFloat() / size).coerceIn(0f, 1f) else 0f

/** Transfers › To this phone: what is coming down, with the "at once" choice. 2026-12-08 (owner: "let me choose what to
 *  download"): Choose mode ticks items to start first, pause or remove; long lists show 50 at a time. */
@Composable
fun ToPhoneSection(onDownloaded: () -> Unit) {
    val ctx = LocalContext.current
    val tick by OfflineMedia.changes.collectAsState()
    val all = remember(tick) {
        OfflineMedia.all(ctx).filter { it.state != "done" }.sortedWith(compareBy({ if (it.state == "downloading") 0 else 1 }, { OfflineMedia.order(ctx, it.key) }))
    }
    // 2026-12-08 (owner: "add the series and anime transfers to the transfer page used for manga"): every download to the
    // phone says what it is, and a filter shows one kind. Episodes are told apart by how they were queued (anime page /
    // series page) and, for older ones, by the server's anime/series title split.
    val titles = rememberMediaTitles(remember(all) { all.filter { it.kind == "jf" }.map { it.server }.distinct() })
    val groupOf = remember(all, titles) { all.associate { e -> e.key to phoneKind(ctx, e, titles) } }
    var only by androidx.compose.runtime.saveable.rememberSaveable { androidx.compose.runtime.mutableStateOf("") }
    val list = remember(all, groupOf, only) { if (only.isBlank()) all else all.filter { groupOf[it.key] == only } }
    val live = LiveTransfers.items.values.filter { !it.up }
    // 2026-12-09 (owner: "why is this stuck and not downloading"): while this page is open, a stopped job is restarted
    var checkNote by androidx.compose.runtime.remember { androidx.compose.runtime.mutableStateOf("") }
    LaunchedEffect(Unit) {
        while (true) {
            val r = kotlinx.coroutines.withContext(kotlinx.coroutines.Dispatchers.IO) { runCatching { OfflineMedia.checkUp(ctx) }.getOrDefault("") }
            if (r.isNotBlank()) checkNote = r
            kotlinx.coroutines.delay(60_000)
        }
    }
    var choosing by androidx.compose.runtime.saveable.rememberSaveable { androidx.compose.runtime.mutableStateOf(false) }
    val picked = remember { androidx.compose.runtime.mutableStateListOf<String>() }
    var shown by androidx.compose.runtime.saveable.rememberSaveable { androidx.compose.runtime.mutableIntStateOf(50) }
    val confirm = rememberConfirm()
    GroupLbl(if (all.isEmpty() && live.isEmpty()) "To this phone · nothing waiting" else "To this phone · ${all.size + live.size}")
    Panel {
        Lbl("At the same time")
        val par = remember(tick) { OfflineMedia.parallel(ctx) }
        ChipRow { listOf(1 to "One at a time", 2 to "2 at once", 3 to "3 at once", 4 to "4 at once", 6 to "6 at once").forEach { (n, l) -> HlChip(l, par == n) { OfflineMedia.setParallel(ctx, n) } } }
        Lbl("Downloads keep going with the app closed. If the connection drops they wait and carry on from where they stopped.")
        OfflineBulkNote()
        if (checkNote.isNotBlank()) Text(checkNote, fontSize = 12.sp, color = ThemeState.palette.acc)
        // 2026-12-08 (improvement 15 "which road each transfer uses"): the way to the server and the speed, measured here
        val busyOne = all.firstOrNull { it.state == "downloading" }
        if (busyOne != null) {
            val routes by Repo.api.routes.collectAsState()
            var speed by remember { androidx.compose.runtime.mutableLongStateOf(-1L) }
            LaunchedEffect(busyOne.server) {
                var last = OfflineMedia.all(ctx).filter { it.state == "downloading" }.sumOf { it.done }
                while (true) {
                    kotlinx.coroutines.delay(2_000)
                    val now = OfflineMedia.all(ctx).filter { it.state == "downloading" }.sumOf { it.done }
                    speed = ((now - last).coerceAtLeast(0L)) / 2; last = now
                }
            }
            val road = when (routes[busyOne.server]) {
                BigRoute.LAN -> "the local network (home Wi-Fi or the phone's hotspot) - no mobile data"
                BigRoute.TS -> "Tailscale"
                BigRoute.TUNNEL -> "the internet tunnel - slow, and it uses mobile data"
                else -> "finding the way…"
            }
            Text("Coming over $road" + (if (speed >= 0) " · ${bytesLabel(speed)}/s" else ""), fontSize = 12.sp,
                color = if (routes[busyOne.server] == BigRoute.TUNNEL) ThemeState.palette.warn else ThemeState.palette.acc)
        }
        val counts = all.groupingBy { groupOf[it.key] ?: "" }.eachCount()
        if (counts.size > 1 || only.isNotBlank()) ChipRow {
            HlChip("All ${all.size}", only.isBlank()) { only = ""; picked.clear() }
            listOf("Manga", "Anime", "Series", "Episode", "Book", "Audiobook", "Film").plus(counts.keys).distinct()
                .filter { (counts[it] ?: 0) > 0 }.forEach { g -> HlChip("$g ${counts[g]}", only == g) { only = g; picked.clear() } }
        }
        ChipRow {
            if (list.isNotEmpty()) HlChip(if (choosing) "Done choosing" else "Choose", choosing) { choosing = !choosing; picked.clear() }
            if (list.any { it.state == "queued" || it.state == "downloading" }) HlChip(if (only.isBlank()) "Pause all" else "Pause all $only", false) { val k = list.filter { it.state == "queued" || it.state == "downloading" }.map { it.key }; OfflineBulk.run(ctx, "Pausing ${k.size}") { OfflineMedia.pauseMany(ctx, k); "" } }
            // 2026-12-08 (owner: "add a retry all failed button"): the same as Library › Downloaded's "Retry failed", here
            // where the failures are seen; with a filter on, only that kind
            val failedHere = list.filter { it.state == "error" }
            if (failedHere.isNotEmpty()) HlChip("Retry all failed (${failedHere.size})", true) { OfflineBulk.run(ctx, "Retrying ${failedHere.size}") { OfflineMedia.resumeMany(ctx, failedHere.map { it.key }); "" } }
            if (list.any { it.state == "paused" }) HlChip(if (only.isBlank()) "Resume all" else "Resume all $only", false) { val k = list.filter { it.state == "paused" }.map { it.key }; OfflineBulk.run(ctx, "Resuming ${k.size}") { OfflineMedia.resumeMany(ctx, k); "" } }
            if (list.any { it.state != "downloading" }) HlChip("Remove all waiting", false) {
                confirm.ask("Remove all ${list.count { it.state != "downloading" }} waiting downloads? Nothing already on the phone is touched.") {
                    OfflineBulk.remove(ctx, list.filter { it.state != "downloading" }.map { it.key }, waitingOnly = true)
                }
            }
            HlChip("Kept on phone ›", false) { onDownloaded() }
        }
        if (choosing) {
            Lbl("${picked.size} chosen", mono = true)
            ChipRow {
                HlChip("All", false) { picked.clear(); picked.addAll(list.map { it.key }) }
                HlChip("None", false) { picked.clear() }
                if (picked.isNotEmpty()) {
                    HlChip("Download these first", true) { val k = picked.toList(); OfflineBulk.run(ctx, "Moving ${k.size} to the top") { OfflineMedia.topMany(ctx, k); "" }; picked.clear(); choosing = false }
                    HlChip("Only these", false) {
                        val k = picked.toSet(); val others = list.filter { it.key !in k && it.state != "downloading" }.map { it.key }
                        OfflineBulk.run(ctx, "Pausing the others") { OfflineMedia.pauseMany(ctx, others); OfflineMedia.resumeMany(ctx, k); "" }
                        picked.clear(); choosing = false
                    }
                    HlChip("Pause these", false) { val k = picked.toList(); OfflineBulk.run(ctx, "Pausing ${k.size}") { OfflineMedia.pauseMany(ctx, k); "" }; picked.clear() }
                    HlChip("Remove these", false) { val n = picked.size; confirm.ask("Remove $n downloads from the list?") { OfflineBulk.remove(ctx, picked.toList()); picked.clear() } }
                }
            }
        }
    }
    live.forEach { l -> Panel { Text(l.title, fontSize = 14.sp, maxLines = 2); Lbl(l.what + " · " + bytesLabel(l.done) + (if (l.total > 0) " of " + bytesLabel(l.total) else "") + rateText("live:" + l.title, l.done, l.total), mono = true); HlProgress(pctOf(l.done, l.total)) } }
    list.take(shown).forEach { e ->
        val sel = e.key in picked
        Panel(onClick = if (choosing) ({ if (sel) picked.remove(e.key) else picked.add(e.key) }) else null) {
            Row(verticalAlignment = androidx.compose.ui.Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                if (choosing) androidx.compose.material3.Checkbox(sel, { v -> if (v) picked.add(e.key) else picked.remove(e.key) })
                androidx.compose.foundation.layout.Column(androidx.compose.ui.Modifier.weight(1f)) {
                    Text(e.title, fontSize = 14.sp, maxLines = 2)
                    val st = when (e.state) {
                        "downloading" -> "downloading"
                        "paused" -> "paused"
                        "error" -> "failed: " + e.error
                        else -> "waiting" + if (e.error.isNotBlank()) " (${e.error})" else ""
                    }
                    Lbl(listOf(groupOf[e.key] ?: e.kind, st, bytesLabel(e.done) + if (e.size > 0) " of " + bytesLabel(e.size) else "").joinToString(" · ") +
                        (if (e.state == "downloading") rateText("dl:" + e.key, e.done, e.size) else ""), mono = true)
                }
            }
            if (e.state != "error") HlProgress(pctOf(e.done, e.size))
            if (!choosing) Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                when (e.state) {
                    "paused" -> HlButton("Resume", small = true) { OfflineMedia.resume(ctx, e.key) }
                    "error" -> HlButton("Retry", small = true) { OfflineMedia.retry(ctx, e.key) }
                    else -> HlButton("Pause", small = true) { OfflineMedia.pause(ctx, e.key) }
                }
                if (e.state != "downloading") HlButton("Move to top", small = true) { OfflineMedia.moveToTop(ctx, e.key) }
                HlButton("Cancel", small = true, color = Bad) { OfflineMedia.remove(ctx, e.key) }
            }
        }
    }
    if (list.size > shown) HlButton("Show ${minOf(50, list.size - shown)} more (${list.size - shown} left)", small = true) { shown += 50 }
}

/** Transfers › From this phone: library uploads (queued, resumable) and the page-bound ones. */
@Composable
fun FromPhoneSection() {
    val ctx = LocalContext.current
    val tick by UploadQueue.changes.collectAsState()
    val list = remember(tick) { UploadQueue.all(ctx) }
    val live = LiveTransfers.items.values.filter { it.up }
    val open = list.filter { it.state != "done" }
    GroupLbl(if (open.isEmpty() && live.isEmpty()) "From this phone · nothing sending" else "From this phone · ${open.size + live.size}")
    live.forEach { l -> Panel { Text(l.title, fontSize = 14.sp, maxLines = 2); Lbl(l.what + " · " + bytesLabel(l.done) + (if (l.total > 0) " of " + bytesLabel(l.total) else "") + rateText("live:" + l.title, l.done, l.total), mono = true); HlProgress(pctOf(l.done, l.total)) } }
    list.forEach { e ->
        Panel {
            Text(e.name, fontSize = 14.sp, maxLines = 2)
            val st = when (e.state) { "uploading" -> "sending"; "paused" -> "paused"; "done" -> "sent"; "error" -> "failed: " + e.error
                else -> "waiting" + if (e.error.isNotBlank()) " (${e.error})" else "" }
            Lbl(listOf("to " + e.kind, st, bytesLabel(e.done) + " of " + bytesLabel(e.size)).joinToString(" · ") +
                (if (e.state == "uploading") rateText("up:" + e.key, e.done, e.size) else ""), mono = true)
            if (e.state != "done" && e.state != "error") HlProgress(pctOf(e.done, e.size))
            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                when (e.state) {
                    "paused" -> HlButton("Resume", small = true) { UploadQueue.resume(ctx, e.key) }
                    "error" -> HlButton("Retry", small = true) { UploadQueue.resume(ctx, e.key) }
                    "done" -> {}
                    else -> HlButton("Pause", small = true) { UploadQueue.pause(ctx, e.key) }
                }
                if (e.state == "queued" || e.state == "paused") HlButton("Move to top", small = true) { UploadQueue.moveToTop(ctx, e.key) }
                HlButton(if (e.state == "done") "Clear" else "Cancel", small = true, color = if (e.state == "done") null else Bad) { UploadQueue.remove(ctx, e.key) }
            }
        }
    }
    if (list.count { it.state == "done" } > 1) HlButton("Clear sent", small = true) { UploadQueue.clearDone(ctx) }
}


/** 2026-12-18 (owner pick Q8): " · 2.1 MB/s · ~4 min left" for a running transfer, measured from how its byte count moves. */
@Composable
internal fun rateText(key: String, done: Long, total: Long): String {
    val mark = remember(key) { mutableStateOf(System.currentTimeMillis() to done) }
    var rate by remember(key) { androidx.compose.runtime.mutableLongStateOf(-1L) }
    LaunchedEffect(key, done) {
        val (t0, d0) = mark.value
        val now = System.currentTimeMillis()
        if (now - t0 >= 1_500) {
            val r = ((done - d0).coerceAtLeast(0L) * 1000L) / (now - t0)
            rate = if (rate < 0) r else (rate * 2 + r) / 3      // smoothed
            mark.value = now to done
        }
    }
    if (rate < 0) return ""
    val left = if (total > done && rate > 0) (total - done) / rate else -1L
    val eta = when {
        left < 0 -> ""
        left < 60 -> " · <1 min left"
        left < 3600 -> " · ~${left / 60} min left"
        else -> " · ~${left / 3600} h ${(left % 3600) / 60} min left"
    }
    return " · ${bytesLabel(rate)}/s$eta"
}
