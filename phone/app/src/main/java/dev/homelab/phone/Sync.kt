package dev.homelab.phone

import android.Manifest
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.content.ContentUris
import android.content.Context
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.net.Uri
import android.os.Build
import android.provider.DocumentsContract
import android.provider.MediaStore
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.ExistingWorkPolicy
import androidx.work.ForegroundInfo
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.OutOfQuotaPolicy
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import androidx.work.workDataOf
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.Semaphore
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.sync.withPermit
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.io.IOException
import java.io.InputStream
import java.util.concurrent.TimeUnit

// ---------------------------------------------------------------------------- settings

/** A folder picked with the system folder picker (kept across reboots via a persisted grant). */
data class SyncFolder(val uri: String, val name: String)

/** Per-server auto-sync settings. Camera on by default; files are KEPT on the phone unless asked. */
data class SyncSettings(
    val enabled: Boolean = false,
    val camera: Boolean = true,
    val screenshots: Boolean = false,
    val folders: List<SyncFolder> = emptyList(),
    val wifiOnly: Boolean = true,
    val chargingOnly: Boolean = false,
    val everyMinutes: Int = 60,
    /** -1 = keep everything on the phone; N = offer to free up space for files synced N+ days ago. */
    val deleteAfterDays: Int = -1,
) {
    fun toJson(): JSONObject = JSONObject().put("on", enabled).put("cam", camera).put("shot", screenshots)
        .put("folders", JSONArray(folders.map { JSONObject().put("u", it.uri).put("n", it.name) }))
        .put("wifi", wifiOnly).put("chg", chargingOnly).put("every", everyMinutes).put("del", deleteAfterDays)

    companion object {
        fun fromJson(o: JSONObject?): SyncSettings = if (o == null) SyncSettings() else SyncSettings(
            enabled = o.optBoolean("on"), camera = o.optBoolean("cam", true), screenshots = o.optBoolean("shot"),
            folders = o.optJSONArray("folders").objects().map { SyncFolder(it.optString("u"), it.optString("n")) },
            wifiOnly = o.optBoolean("wifi", true), chargingOnly = o.optBoolean("chg"),
            everyMinutes = o.optInt("every", 60), deleteAfterDays = o.optInt("del", -1),
        )
    }
}

/** What the last run did, for the settings screen. */
data class SyncStatus(val running: Boolean = false, val done: Int = 0, val total: Int = 0,
                      val lastRun: Long = 0, val lastResult: String = "", val current: String = "")

object SyncStore {
    private fun sp(ctx: Context) = ctx.getSharedPreferences("sync", Context.MODE_PRIVATE)

    fun settings(ctx: Context, id: String) = SyncSettings.fromJson(sp(ctx).getString("s:$id", null)?.let(::JSONObject))
    fun save(ctx: Context, id: String, s: SyncSettings) = sp(ctx).edit().putString("s:$id", s.toJson().toString()).apply()

    /** The long-lived key that lets background sync act as this phone's profile (bound once). Kept
     *  sealed by [SecureStore]; one an older version saved in the clear is sealed when first read. */
    fun key(ctx: Context, id: String): String? {
        val stored = sp(ctx).getString("k:$id", null) ?: return null
        val key = runCatching { SecureStore.open(stored) }.getOrNull() ?: return null
        if (!SecureStore.isSealed(stored)) sp(ctx).edit().putString("k:$id", SecureStore.seal(key)).apply()
        return key
    }
    fun profile(ctx: Context, id: String): String? = sp(ctx).getString("p:$id", null)
    fun setKey(ctx: Context, id: String, key: String?, profile: String?) =
        sp(ctx).edit().putString("k:$id", key?.let(SecureStore::seal)).putString("p:$id", profile).apply()

    fun lastRun(ctx: Context, id: String) = sp(ctx).getLong("t:$id", 0)
    fun lastFullCheck(ctx: Context, id: String) = sp(ctx).getLong("full:$id", 0)
    fun setLastFullCheck(ctx: Context, id: String) = sp(ctx).edit().putLong("full:$id", System.currentTimeMillis()).apply()
    fun lastResult(ctx: Context, id: String) = sp(ctx).getString("r:$id", "") ?: ""
    fun setResult(ctx: Context, id: String, text: String) =
        sp(ctx).edit().putLong("t:$id", System.currentTimeMillis()).putString("r:$id", text).apply()

    /** Files known to be safely on the server: content uri -> "size|syncedAtMillis|serverPath". */
    private fun syncedFile(ctx: Context, id: String) = File(ctx.filesDir, "synced-${id.take(12)}.tsv")

    fun synced(ctx: Context, id: String): MutableMap<String, Triple<Long, Long, String>> {
        val f = syncedFile(ctx, id)
        val out = LinkedHashMap<String, Triple<Long, Long, String>>()
        if (f.exists()) f.forEachLine { line ->
            val p = line.split('\t')
            if (p.size >= 4) out[p[0]] = Triple(p[1].toLongOrNull() ?: 0, p[2].toLongOrNull() ?: 0, p[3])
        }
        return out
    }

    fun saveSynced(ctx: Context, id: String, m: Map<String, Triple<Long, Long, String>>) {
        val tmp = File(ctx.filesDir, "synced-${id.take(12)}.tmp")   // its own: two servers can sync at the same time
        tmp.bufferedWriter().use { w -> m.forEach { (k, v) -> w.write("$k\t${v.first}\t${v.second}\t${v.third}\n") } }
        tmp.renameTo(syncedFile(ctx, id))
    }

    val status = MutableStateFlow<Map<String, SyncStatus>>(emptyMap())
    fun setStatus(id: String, s: SyncStatus) { status.update { it + (id to s) } }
}

// ---------------------------------------------------------------------------- what to upload

/** One phone file: where to read it, how big, and where it goes in the profile's cloud. */
data class LocalFile(val uri: Uri, val size: Long, val modified: Long, val remote: String, val mediaStore: Boolean)

object SyncSources {
    private val model get() = (Build.MODEL ?: "Phone").replace(Regex("[^A-Za-z0-9 _.-]"), "_")

    fun hasMediaPermission(ctx: Context): Boolean {
        val perms = if (Build.VERSION.SDK_INT >= 33)
            listOf(Manifest.permission.READ_MEDIA_IMAGES, Manifest.permission.READ_MEDIA_VIDEO)
        else listOf(Manifest.permission.READ_EXTERNAL_STORAGE)
        val partial = Build.VERSION.SDK_INT >= 34 &&
            ctx.checkSelfPermission(Manifest.permission.READ_MEDIA_VISUAL_USER_SELECTED) == PackageManager.PERMISSION_GRANTED
        return partial || perms.all { ctx.checkSelfPermission(it) == PackageManager.PERMISSION_GRANTED }
    }

    /** Camera / screenshots from MediaStore, on every storage volume (internal + SD card). */
    fun media(ctx: Context, s: SyncSettings, layout: String = "device"): List<LocalFile> {
        // RELATIVE_PATH / per-volume queries are Android 10+; older phones can still sync picked folders.
        if (Build.VERSION.SDK_INT < 29 || !hasMediaPermission(ctx) || !(s.camera || s.screenshots)) return emptyList()
        val wantPrefixes = buildList {
            if (s.camera) add("DCIM/Camera/")
            if (s.screenshots) { add("DCIM/Screenshots/"); add("Pictures/Screenshots/") }
        }
        // Original bytes (with the photo's GPS location) need ACCESS_MEDIA_LOCATION + setRequireOriginal;
        // without them Android hands over a copy with the location stripped.
        val original = ctx.checkSelfPermission(Manifest.permission.ACCESS_MEDIA_LOCATION) == PackageManager.PERMISSION_GRANTED
        val out = ArrayList<LocalFile>()
        val volumes = MediaStore.getExternalVolumeNames(ctx)
        for (vol in volumes) for (isVideo in listOf(false, true)) {
            val base = if (isVideo) MediaStore.Video.Media.getContentUri(vol) else MediaStore.Images.Media.getContentUri(vol)
            val cols = arrayOf(MediaStore.MediaColumns._ID, MediaStore.MediaColumns.DISPLAY_NAME, MediaStore.MediaColumns.SIZE,
                MediaStore.MediaColumns.DATE_MODIFIED, MediaStore.MediaColumns.RELATIVE_PATH)
            runCatching {
                ctx.contentResolver.query(base, cols, null, null, null)?.use { c ->
                    while (c.moveToNext()) {
                        val rel = c.getString(4) ?: continue
                        if (wantPrefixes.none { rel.startsWith(it, ignoreCase = true) }) continue
                        val size = c.getLong(2)
                        if (size <= 0) continue
                        var uri = ContentUris.withAppendedId(base, c.getLong(0))
                        if (original && !isVideo) uri = MediaStore.setRequireOriginal(uri)
                        val name = c.getString(1) ?: continue
                        val where = if (vol == MediaStore.VOLUME_EXTERNAL_PRIMARY) "" else "SD card/"
                        out += LocalFile(uri, size, c.getLong(3) * 1000, photoRemotePath(layout, model, where, rel, name, c.getLong(3) * 1000), true)
                    }
                }
            }
        }
        return out
    }

    /** Every file under a picked folder (recursively), e.g. Documents, Notes, a card reader. */
    fun tree(ctx: Context, treeUri: Uri, remoteBase: String, mediaOnly: Boolean = false): List<LocalFile> {
        val out = ArrayList<LocalFile>()
        val rootId = DocumentsContract.getTreeDocumentId(treeUri)
        fun walk(docId: String, path: String, depth: Int) {
            if (depth > 12) return
            val children = DocumentsContract.buildChildDocumentsUriUsingTree(treeUri, docId)
            val cols = arrayOf(DocumentsContract.Document.COLUMN_DOCUMENT_ID, DocumentsContract.Document.COLUMN_DISPLAY_NAME,
                DocumentsContract.Document.COLUMN_MIME_TYPE, DocumentsContract.Document.COLUMN_SIZE,
                DocumentsContract.Document.COLUMN_LAST_MODIFIED)
            ctx.contentResolver.query(children, cols, null, null, null)?.use { c ->
                while (c.moveToNext()) {
                    val id = c.getString(0)
                    val name = c.getString(1) ?: continue
                    if (name.startsWith(".")) continue
                    if (c.getString(2) == DocumentsContract.Document.MIME_TYPE_DIR) {
                        walk(id, "$path$name/", depth + 1)
                    } else {
                        if (mediaOnly && !isMedia(name)) continue
                        val size = c.getLong(3)
                        if (size <= 0) continue   // empty, or the size is unknown: nothing was sent, yet it counted as safely on the PC
                        out += LocalFile(DocumentsContract.buildDocumentUriUsingTree(treeUri, id), size,
                            c.getLong(4), "$remoteBase/$path$name", false)
                    }
                }
            }
        }
        runCatching { walk(rootId, "", 0) }
        return out
    }

    fun folders(ctx: Context, s: SyncSettings): List<LocalFile> =
        s.folders.flatMap { f -> tree(ctx, Uri.parse(f.uri), "Phone/$model/Folders/${f.name}") }

    private val MEDIA_EXT = setOf("jpg", "jpeg", "png", "heic", "heif", "webp", "gif", "dng", "raw", "arw", "cr2", "cr3", "nef", "orf", "rw2",
        "raf", "mp4", "mov", "m4v", "3gp", "mts", "avi", "mkv")

    fun isMedia(name: String): Boolean = name.substringAfterLast('.', "").lowercase() in MEDIA_EXT
}

/**
 * Where on the PC one camera photo goes, for the filing layout the manager chose (the server's `sync_dest.LAYOUTS`):
 * `device` = Phone/<phone>/<folder as on the phone>/<file> (the original), `device-year` = Phone/<phone>/<year>/<file>,
 * `device-year-month` = Phone/<phone>/<year>/<month>/<file> (a screenshot gets a `Screenshots/` folder before the year).
 * The phone's name stays in every layout, so two phones with the same IMG_0001.jpg never overwrite each other.
 * `where` is "" or "SD card/".
 */
fun photoRemotePath(layout: String, device: String, where: String, rel: String, name: String, modifiedMs: Long): String {
    if (layout != "device-year" && layout != "device-year-month") return "Phone/$device/$where$rel$name"
    val c = java.util.Calendar.getInstance().also { it.timeInMillis = modifiedMs }
    val y = String.format(java.util.Locale.US, "%04d", c.get(java.util.Calendar.YEAR))
    // the year layouts drop the phone's folder, so a screenshot keeps a Screenshots folder (the gallery's Screenshots filter finds it by path)
    val shot = if (rel.contains("screenshot", ignoreCase = true)) "Screenshots/" else ""
    if (layout == "device-year") return "Phone/$device/$where$shot$y/$name"
    val m = String.format(java.util.Locale.US, "%02d", c.get(java.util.Calendar.MONTH) + 1)
    return "Phone/$device/$where$shot$y/$m/$name"
}

/** Fills [buf] unless the stream ends first (a plain read may hand over only a few bytes). Returns how many bytes it got. */
internal fun readFull(input: InputStream, buf: ByteArray): Int {
    var n = 0
    while (n < buf.size) {
        val r = input.read(buf, n, buf.size - n)
        if (r < 0) break
        n += r
    }
    return n
}

/** Moves [input] forward by exactly [count] bytes (a plain skip may stop early, and the wrong bytes would be sent). */
internal fun skipFully(input: InputStream, count: Long) {
    var left = count
    while (left > 0) {
        val s = input.skip(left)
        if (s > 0) left -= s
        else if (input.read() < 0) throw IOException("the file got shorter")
        else left--
    }
}

/** May a file that was sent as [size] bytes at [sentAt] be removed from the phone? Not when it was changed since then. */
internal fun sentAsItIsNow(size: Long, sentAt: Long, sizeNow: Long, modifiedNow: Long): Boolean = size == sizeNow && modifiedNow <= sentAt

// ---------------------------------------------------------------------------- the engine

object SyncEngine {
    private const val CHUNK = 3 * 1024 * 1024 - 4096  // the server takes at most 3 MB a piece
    private const val PARALLEL = 3

    /** Ask which files the server lacks (same path + size = already there), in batches. */
    suspend fun missing(id: String, session: String, files: List<LocalFile>): Set<String> {
        val out = HashSet<String>()
        files.chunked(400).forEach { batch ->
            val items = JSONArray(batch.map { JSONObject().put("p", it.remote).put("size", it.size) })
            val r = Repo.cloudCall(id, session, "POST", "/v1/sync/check", JSONObject().put("items", items))
            r?.optJSONArray("missing")?.let { a -> for (i in 0 until a.length()) out += a.getString(i) }
        }
        return out
    }

    /** Upload one file in pieces; resumes from whatever the server already holds. */
    suspend fun upload(ctx: Context, id: String, session: String, f: LocalFile, progress: (Long) -> Unit = {}) {
        var offset = 0L
        var input: InputStream = ctx.contentResolver.openInputStream(f.uri) ?: throw IOException("can't read ${f.remote}")
        try {
            val buf = ByteArray(CHUNK)
            while (offset < f.size) {
                val n = readFull(input, buf)
                if (n <= 0) throw IOException("${f.remote} got shorter while uploading")
                val q = "/v1/sync/chunk?path=${Uri.encode(f.remote)}&offset=$offset&total=${f.size}&mtime=${f.modified / 1000}"
                val r = Repo.cloudRaw(id, session, q, if (n == CHUNK) buf else buf.copyOf(n))
                val have = r?.optLong("have", -1) ?: -1
                if (have == offset + n) {
                    offset = have
                } else if (have in 0 until offset + n) {
                    // the server holds less than we sent (a gap after a dropped connection): reopen + resume
                    input.close()
                    input = ctx.contentResolver.openInputStream(f.uri) ?: throw IOException("can't read ${f.remote}")
                    skipFully(input, have)
                    offset = have
                } else throw IOException("unexpected reply while uploading ${f.remote}")
                progress(offset)
            }
        } finally {
            input.close()
        }
    }

    /** "Sync now" can start while the periodic run is busy: both would send the same files and overwrite each other's list. */
    private val onePass = Mutex()

    /** One full pass for a server. Returns a one-line summary. */
    suspend fun run(ctx: Context, id: String, report: suspend (SyncStatus) -> Unit): String = onePass.withLock { pass(ctx, id, report) }

    private suspend fun pass(ctx: Context, id: String, report: suspend (SyncStatus) -> Unit): String {
        val s = SyncStore.settings(ctx, id)
        val key = SyncStore.key(ctx, id) ?: return "Not set up — sign in to your profile in Auto-sync"
        // How the manager wants new photos filed on the PC (older servers have no such setting: the original layout)
        val layout = runCatching { Repo.cloudCall(id, key, "GET", "/v1/sync/dest")?.optString("layout") }.getOrNull().orEmpty().ifBlank { "device" }
        val files = SyncSources.media(ctx, s, layout) + SyncSources.folders(ctx, s)
        if (files.isEmpty()) return if (!SyncSources.hasMediaPermission(ctx) && (s.camera || s.screenshots))
            "Allow photo access to sync the camera" else "Nothing to sync"
        val synced = SyncStore.synced(ctx, id)
        // A photo already uploaded under another layout is NOT sent again just because its path changed (an edited one is).
        val relayout = files.filter { f -> synced[f.uri.toString()]?.let { it.third != f.remote && it.first == f.size } == true }.map { it.remote }.toSet()
        // owner 2026-11-29: differential. Files this phone already sent (same size, same place on the PC) are not
        // asked about again; only new or changed ones are. Once a week everything is re-checked, so a photo
        // deleted on the PC is sent again.
        val full = System.currentTimeMillis() - SyncStore.lastFullCheck(ctx, id) > 7L * 86_400_000
        val ask = if (full) files else files.filter { f ->
            synced[f.uri.toString()]?.let { it.first == f.size && it.third == f.remote } != true
        }
        val need = (if (ask.isEmpty()) emptySet() else missing(id, key, ask)) - relayout
        if (full) SyncStore.setLastFullCheck(ctx, id)
        val todo = files.filter { it.remote in need }.sortedByDescending { it.modified }  // newest first
        val now = System.currentTimeMillis()
        files.filter { it.remote !in need }.forEach { f ->
            val k = f.uri.toString()
            if (synced[k]?.first != f.size) synced[k] = Triple(f.size, now, f.remote)
        }
        // The PC does not have these (any more, or not this version). Take them off the list now: if the upload fails, they
        // must be asked about again next time and must not be freed from the phone.
        val offList = todo.count { synced.remove(it.uri.toString()) != null }
        if (offList > 0) SyncStore.saveSynced(ctx, id, synced)
        var done = 0
        var failed = 0
        var lastError = ""
        var stop = false
        var skippedVideos = 0
        val lock = Mutex()
        // Several files at once: each photo costs the server a little fixed time (create, move into place), and one
        // connection waits on that between pieces; a few in parallel keep the Wi-Fi busy.
        val gate = Semaphore(PARALLEL)
        coroutineScope {
            for (f in todo) launch {
                gate.withPermit {
                    if (stop) return@withPermit
                    report(SyncStatus(true, done, todo.size, current = f.remote.substringAfterLast('/')))
                    try {
                        upload(ctx, id, key, f)
                        lock.withLock {
                            synced[f.uri.toString()] = Triple(f.size, System.currentTimeMillis(), f.remote)
                            done++
                            if (done % 20 == 0) SyncStore.saveSynced(ctx, id, synced)
                        }
                    } catch (e: Api.HttpError) {
                        if (e.message == TunnelRule.VIDEO_MESSAGE) {  // a video away from home: leave it for Wi-Fi, carry on with the photos
                            lock.withLock { skippedVideos++ }
                            return@withPermit
                        }
                        lock.withLock {
                            lastError = e.message ?: ""
                            if (e.code == 507 || e.code == 413 || e.code == 423 || e.code == 401 || e.message == TunnelRule.MESSAGE) stop = true else failed++
                        }
                    } catch (e: IOException) {
                        lock.withLock {
                            failed++; lastError = e.message ?: ""
                            if (failed >= 5) stop = true  // the connection is gone: try again next run
                        }
                    }
                }
            }
        }
        SyncStore.saveSynced(ctx, id, synced)
        if (s.deleteAfterDays >= 0) freeFolders(ctx, id, s, files)
        return buildString {
            append(if (todo.isEmpty()) "Up to date · ${files.size} files" else "Synced $done of ${todo.size}")
            if (failed > 0) append(" · $failed failed")
            if (skippedVideos > 0) append(" · $skippedVideos video(s) wait for Wi-Fi")
            if (lastError.isNotBlank()) append(" · $lastError")
        }
    }

    /** One-off import of a camera card / card reader: every photo+video under the picked folder goes to
     *  Imports/<date>/ (same-size files already there are skipped, so re-running is safe). */
    suspend fun ingest(ctx: Context, id: String, treeUri: Uri, report: suspend (SyncStatus) -> Unit): String {
        val key = SyncStore.key(ctx, id) ?: return "Not set up — sign in to your profile in Auto-sync"
        // Differential (2.71): one folder per card, keeping the card's own folders (Imports/NIKON D5500/DCIM/100D5500/...),
        // so importing the same card again only sends what is new. Nothing on the card is ever changed or deleted.
        val card = runCatching {
            val doc = android.provider.DocumentsContract.buildDocumentUriUsingTree(treeUri, android.provider.DocumentsContract.getTreeDocumentId(treeUri))
            ctx.contentResolver.query(doc, arrayOf(android.provider.DocumentsContract.Document.COLUMN_DISPLAY_NAME), null, null, null)
                ?.use { c -> if (c.moveToFirst()) c.getString(0) else null }
        }.getOrNull().orEmpty().replace('/', '_').ifBlank { "Camera card" }
        val files = SyncSources.tree(ctx, treeUri, "Imports/$card", mediaOnly = true)
        if (files.isEmpty()) return "No photos or videos found on the card"
        val need = missing(id, key, files)
        val todo = files.filter { it.remote in need }
        var done = 0; var failed = 0; var lastError = ""
        for (f in todo) {
            report(SyncStatus(true, done, todo.size, current = f.remote.substringAfterLast('/')))
            try { upload(ctx, id, key, f); done++ } catch (e: IOException) {
                failed++; lastError = e.message ?: ""
                if (e is Api.HttpError && (e.code in setOf(401, 413, 423, 507) || e.message == TunnelRule.MESSAGE)) break
                if (failed >= 5) break
            }
        }
        return buildString {
            append("Card import: $done new of ${files.size} uploaded")
            if (files.size > todo.size) append(" · ${files.size - todo.size} already on the server")
            append(" · nothing on the card was changed")
            if (failed > 0) append(" · $failed failed · $lastError")
        }
    }

    /** Files that are safely on the server and older than the keep period. */
    fun deletable(ctx: Context, id: String, s: SyncSettings): List<Pair<Uri, Long>> {
        if (s.deleteAfterDays < 0) return emptyList()
        val cutoff = System.currentTimeMillis() - s.deleteAfterDays * 86_400_000L
        return SyncStore.synced(ctx, id).filter { it.value.second <= cutoff }.map { Uri.parse(it.key) to it.value.first }
    }

    /** Picked folders (document-tree files) can be deleted directly; camera photos need Android's
     *  one-tap confirmation (see the "Free up space" button), which a background worker can't show. */
    private fun freeFolders(ctx: Context, id: String, s: SyncSettings, listed: List<LocalFile>) {
        val synced = SyncStore.synced(ctx, id)
        val now = listed.filterNot { it.mediaStore }.associateBy { it.uri.toString() }
        val gone = deletable(ctx, id, s).map { it.first }.filter { u ->
            val f = now[u.toString()] ?: return@filter false
            val sent = synced[u.toString()] ?: return@filter false
            sentAsItIsNow(sent.first, sent.second, f.size, f.modified)
        }
        gone.forEach { u -> if (runCatching { DocumentsContract.deleteDocument(ctx.contentResolver, u) }.getOrDefault(false)) synced.remove(u.toString()) }
        if (gone.isNotEmpty()) SyncStore.saveSynced(ctx, id, synced)
    }

    /** After the user confirmed deletion of camera items: forget them locally. */
    fun forget(ctx: Context, id: String, uris: Collection<Uri>) {
        val synced = SyncStore.synced(ctx, id)
        uris.forEach { synced.remove(it.toString()) }
        SyncStore.saveSynced(ctx, id, synced)
    }
}

// ---------------------------------------------------------------------------- background worker

/** Is the phone on mobile data right now (cellular or a metered network)? */
internal object SyncNet {
    fun onMobileData(ctx: Context): Boolean {
        val cm = ctx.getSystemService(android.net.ConnectivityManager::class.java) ?: return false
        val caps = cm.getNetworkCapabilities(cm.activeNetwork) ?: return true   // no network: don't run
        return mobile(caps.hasTransport(android.net.NetworkCapabilities.TRANSPORT_CELLULAR),
            !caps.hasCapability(android.net.NetworkCapabilities.NET_CAPABILITY_NOT_METERED))
    }

    /** Pure rule, tested: cellular, or any metered network (a phone hotspot), counts as mobile data. */
    fun mobile(cellular: Boolean, metered: Boolean): Boolean = cellular || metered
}

class SyncWorker(ctx: Context, params: WorkerParameters) : CoroutineWorker(ctx, params) {
    override suspend fun doWork(): Result {
        val only = inputData.getString("server")
        val card = inputData.getString("ingest")
        if (only != null && card != null) {
            runCatching { setForeground(foreground("Importing card…")) }
            val result = try {
                SyncEngine.ingest(applicationContext, only, Uri.parse(card)) { st ->
                    SyncStore.setStatus(only, st)
                    if (st.total > 0) runCatching { setForeground(foreground("Card ${st.done + 1} of ${st.total} · ${st.current}", st.done, st.total)) }
                }
            } catch (e: CancellationException) {
                stopped(only)
                throw e
            } catch (e: Exception) { "Card import failed: ${e.message ?: e.javaClass.simpleName}" }
            SyncStore.setResult(applicationContext, only, result)
            SyncStore.setStatus(only, SyncStatus(false, lastRun = System.currentTimeMillis(), lastResult = result))
            return Result.success()
        }
        // 2026-12-01 (owner): photo sync never runs over mobile data unless he started it himself ("Sync now").
        if (!inputData.getBoolean("manual", false) && SyncNet.onMobileData(applicationContext)) return Result.retry()
        val ids = Repo.servers.value.map { it.id }.filter { (only == null || it == only) && SyncStore.settings(applicationContext, it).enabled || it == only }
        for (id in ids) {
            runCatching { setForeground(foreground("Starting sync…")) }
            val result = try {
                SyncEngine.run(applicationContext, id) { st ->
                    SyncStore.setStatus(id, st)
                    if (st.total > 0) runCatching { setForeground(foreground("Syncing ${st.done + 1} of ${st.total} · ${st.current}", st.done, st.total)) }
                }
            } catch (e: CancellationException) {   // Android stopped the job (Wi-Fi lost, ...) and will start it again itself
                stopped(id)
                throw e
            } catch (e: Exception) {
                "Failed: ${e.message ?: e.javaClass.simpleName}"
            }
            SyncStore.setResult(applicationContext, id, result)
            SyncStore.setStatus(id, SyncStatus(false, lastRun = System.currentTimeMillis(), lastResult = result))
        }
        return Result.success()
    }

    private fun stopped(id: String) =
        SyncStore.setStatus(id, SyncStatus(false, lastRun = SyncStore.lastRun(applicationContext, id), lastResult = SyncStore.lastResult(applicationContext, id)))

    override suspend fun getForegroundInfo(): ForegroundInfo = foreground("Syncing…")

    private fun foreground(text: String, done: Int = 0, total: Int = 0): ForegroundInfo {
        val nm = applicationContext.getSystemService(NotificationManager::class.java)
        nm.createNotificationChannel(NotificationChannel(CHANNEL, "Photo sync", NotificationManager.IMPORTANCE_LOW))
        val n = Notification.Builder(applicationContext, CHANNEL)
            .setSmallIcon(android.R.drawable.stat_sys_upload)
            .setContentTitle("Homelab sync")
            .setContentText(text)
            .setOngoing(true)
            .apply { if (total > 0) setProgress(total, done, false) }
            .build()
        return if (Build.VERSION.SDK_INT >= 29) ForegroundInfo(NOTE_ID, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC)
        else ForegroundInfo(NOTE_ID, n)
    }

    companion object {
        private const val CHANNEL = "sync"
        private const val NOTE_ID = 4242
        private const val PERIODIC = "auto-sync"

        /** (Re)schedule the periodic run from the settings of every enabled server. */
        fun schedule(ctx: Context) {
            val wm = WorkManager.getInstance(ctx)
            val enabled = Repo.servers.value.map { SyncStore.settings(ctx, it.id) }.filter { it.enabled }
            if (enabled.isEmpty()) { wm.cancelUniqueWork(PERIODIC); return }
            val charging = enabled.all { it.chargingOnly }
            val every = enabled.minOf { it.everyMinutes }.coerceAtLeast(15).toLong()
            val req = PeriodicWorkRequestBuilder<SyncWorker>(every, TimeUnit.MINUTES)
                .setConstraints(Constraints.Builder()
                    .setRequiredNetworkType(NetworkType.UNMETERED)   // automatic runs: never on mobile data
                    .setRequiresCharging(charging)
                    .build())
                .build()
            wm.enqueueUniquePeriodicWork(PERIODIC, ExistingPeriodicWorkPolicy.UPDATE, req)
        }

        /** Import a camera card / card reader folder once, in the background. */
        fun ingest(ctx: Context, id: String, tree: Uri) {
            val req = OneTimeWorkRequestBuilder<SyncWorker>()
                .setInputData(workDataOf("server" to id, "ingest" to tree.toString()))
                .setExpedited(OutOfQuotaPolicy.RUN_AS_NON_EXPEDITED_WORK_REQUEST)
                .setConstraints(Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build())
                .build()
            WorkManager.getInstance(ctx).enqueueUniqueWork("ingest-$id", ExistingWorkPolicy.REPLACE, req)
        }

        /** "Sync now". [manual] = the owner tapped it: any network, mobile data included. Anything else (the server
         *  asking, a schedule) waits for Wi-Fi / an unmetered network (owner 2026-12-01). */
        fun now(ctx: Context, id: String, manual: Boolean = false) {
            val req = OneTimeWorkRequestBuilder<SyncWorker>()
                .setInputData(workDataOf("server" to id, "manual" to manual))
                .setExpedited(OutOfQuotaPolicy.RUN_AS_NON_EXPEDITED_WORK_REQUEST)
                .setConstraints(Constraints.Builder()
                    .setRequiredNetworkType(if (manual) NetworkType.CONNECTED else NetworkType.UNMETERED).build())
                .build()
            WorkManager.getInstance(ctx).enqueueUniqueWork("sync-now-$id", ExistingWorkPolicy.KEEP, req)
        }
    }
}
