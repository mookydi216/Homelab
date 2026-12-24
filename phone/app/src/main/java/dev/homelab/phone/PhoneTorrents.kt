package dev.homelab.phone

import android.app.NotificationChannel
import android.app.NotificationManager
import android.content.Context
import android.content.pm.ServiceInfo
import android.os.Build
import androidx.work.CoroutineWorker
import androidx.work.ExistingWorkPolicy
import androidx.work.ForegroundInfo
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import dev.homelab.phone.torrent.Engine
import dev.homelab.phone.torrent.Meta
import dev.homelab.phone.torrent.RateGate
import dev.homelab.phone.torrent.TorrentJob
import dev.homelab.phone.torrent.hex
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import okhttp3.Request
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.util.concurrent.ConcurrentHashMap

/**
 * 2026-12-09 (owner: "a torrent manager and downloader locally in the app, like uTorrent, for downloading torrents
 * manually and searching for manga etc. in phone-server mode"). The engine is torrent/Engine.kt; this keeps the list
 * across restarts (filesDir/torrents/list.json + each torrent's info), runs a foreground job with a progress
 * notification while something downloads, and searches public indexes (Nyaa for anime/manga, TPB's API for the rest).
 * Files land in the app's own "Torrents" folder (Files › This phone shows it).
 */
object PhoneTorrents {
    val changes = MutableStateFlow(0)
    @Volatile private var engine: Engine? = null
    private val lock = Any()
    /** Public trackers added to magnets (most magnets carry their own; there is no DHT yet). */
    val TRACKERS = listOf(
        "udp://tracker.opentrackr.org:1337/announce", "udp://open.demonii.com:1337/announce",
        "udp://tracker.torrent.eu.org:451/announce", "udp://exodus.desync.com:6969/announce",
        "udp://tracker.openbittorrent.com:6969/announce", "http://nyaa.tracker.wf:7777/announce",
        "udp://open.stealth.si:80/announce", "udp://tracker.tiny-vps.com:6969/announce")

    fun dir(ctx: Context): File = File(ctx.getExternalFilesDir(null) ?: ctx.filesDir, "Torrents").apply { mkdirs() }
    private fun meta(ctx: Context) = File(ctx.filesDir, "torrents").apply { mkdirs() }
    private fun listFile(ctx: Context) = File(meta(ctx), "list.json")
    /** Through a second file, so the list is never half written when Android stops the app. */
    private fun write(f: File, text: String) = runCatching {
        val tmp = File(f.path + ".tmp"); tmp.writeText(text)
        if (!tmp.renameTo(f)) throw java.io.IOException("could not write ${f.name}")
    }

    fun engine(ctx: Context): Engine = engine ?: synchronized(lock) {
        engine ?: run {
            val e = (6881..6889).firstNotNullOfOrNull { p -> runCatching { Engine(p) }.getOrNull() } ?: Engine(0)
            val app = ctx.applicationContext
            // called from the engine's threads: save() waits for `lock`, so it never writes a half restored list
            e.listener = object : Engine.Listener { override fun changed(job: TorrentJob) { save(app); changes.value++; if (job.done) shelve(app, job) } }
            engine = e
            restore(app, e)
            applyRules(app)
            e
        }
    }

    fun jobs(ctx: Context): List<TorrentJob> = engine(ctx).jobs.values.sortedByDescending { added[it.hex] ?: 0L }
    private val added = ConcurrentHashMap<String, Long>()
    private val magnets = ConcurrentHashMap<String, String>()

    fun addMagnet(ctx: Context, uri: String, kind: String = ""): TorrentJob {
        val j = engine(ctx).addMagnet(uri.trim(), dir(ctx), TRACKERS)
        if (kind.isNotBlank()) kinds(ctx).edit().putString(j.hex, kind).apply()
        added.putIfAbsent(j.hex, System.currentTimeMillis()); magnets[j.hex] = uri.trim()
        save(ctx); changes.value++; TorrentWorker.start(ctx)
        return j
    }

    fun addTorrent(ctx: Context, bytes: ByteArray): TorrentJob {
        val j = engine(ctx).add(bytes, dir(ctx))
        added.putIfAbsent(j.hex, System.currentTimeMillis())
        save(ctx); changes.value++; TorrentWorker.start(ctx)
        return j
    }

    fun pause(ctx: Context, hex: String, on: Boolean) { engine(ctx).pause(hex, on); save(ctx); changes.value++; if (!on) TorrentWorker.start(ctx) }

    // ---- 2026-12-13 (owner: "make the standalone phone mode work like the server"): finished torrents land in the app's
    // own libraries. Videos stay where they are (they may still be seeding) and are listed in Watch's "On phone" views as
    // kind "pt"; e-books and comics are COPIED onto the book shelf of "This phone". Recorded once per torrent in
    // filesDir/torrents/library.json, so the libraries never have to start the engine just to list them.
    private val VIDEO = setOf("mkv", "mp4", "m4v", "avi", "webm", "mov", "ts")
    private val BOOK = setOf("epub", "pdf", "mobi", "azw3", "fb2", "cbz", "cbr")
    private val shelfScope = kotlinx.coroutines.CoroutineScope(kotlinx.coroutines.SupervisorJob() + Dispatchers.IO)
    private fun kinds(ctx: Context) = ctx.getSharedPreferences("phonetorrent_kinds", Context.MODE_PRIVATE)
    private fun libFile(ctx: Context) = File(meta(ctx), "library.json")
    @Volatile private var libraryRows: List<JSONObject>? = null   // asked for every row on a shelf: read from disk once
    private fun library(ctx: Context): List<JSONObject> = libraryRows ?: synchronized(lock) {
        libraryRows ?: runCatching { JSONArray(libFile(ctx).readText()).objects() }.getOrDefault(emptyList()).also { libraryRows = it }
    }
    private fun saveLibrary(ctx: Context, rows: List<JSONObject>) = synchronized(lock) { libraryRows = rows; write(libFile(ctx), JSONArray(rows).toString()) }

    private val EPISODE_NAME = Regex("""S\d{1,2}E\d{1,3}|Season \d|S\d{2}\b""", RegexOption.IGNORE_CASE)

    /** "Anime" / "Series" / "Film": the search tab it came from, else the release name. */
    private fun labelFor(ctx: Context, hex: String, name: String): String = when (kinds(ctx).getString(hex, "")) {
        "anime" -> "Anime"; "series" -> "Series"; "films" -> "Film"
        else -> when {
            name.trimStart().startsWith("[") -> "Anime"
            EPISODE_NAME.containsMatchIn(name) -> "Series"
            else -> "Film"
        }
    }

    private fun shelve(ctx: Context, job: TorrentJob) {
        val m = job.meta ?: return
        val st = job.storage ?: return
        val clean = m.name.replace('.', ' ').replace('_', ' ').trim()
        val label = labelFor(ctx, job.hex, m.name)
        val videos = m.files.indices.filter { i -> st.fileOf(i).extension.lowercase() in VIDEO && m.files[i].length > 20_000_000 }
        val rows = videos.map { i ->
            val f = st.fileOf(i)
            JSONObject().put("hex", job.hex).put("id", "pt:${job.hex}:$i").put("path", f.path).put("size", f.length())
                .put("ext", f.extension.lowercase()).put("kind", label)
                .put("title", if (videos.size == 1 && label == "Film") clean else "$clean · ${f.nameWithoutExtension.replace('.', ' ')}")
        }.ifEmpty { listOf(JSONObject().put("hex", job.hex).put("id", "").put("title", clean)) }   // remembered: nothing to list
        synchronized(lock) {
            val known = library(ctx)
            if (known.any { it.optString("hex") == job.hex }) return
            saveLibrary(ctx, known + rows)
        }
        OfflineMedia.changes.value++
        m.files.indices.filter { st.fileOf(it).extension.lowercase() in BOOK }.forEach { i ->
            val f = st.fileOf(i)
            shelfScope.launch {
                runCatching {
                    val tmp = File(ctx.cacheDir, "pt-${job.hex}-$i.${f.extension}"); f.copyTo(tmp, overwrite = true)
                    OfflineBooks.download(ctx, PhoneOnly.ID, LibItem("pt-${job.hex}-$i", f.nameWithoutExtension, clean, f.extension.lowercase(),
                        tmp.length(), System.currentTimeMillis() / 1000), from = tmp,
                        kind = if (f.extension.lowercase() in setOf("cbz", "cbr")) "manga" else "books")
                }
            }
        }
    }

    /** Finished torrent videos, as kept copies of "This phone" (kind "pt"; [phoneKind] reads their label). */
    fun videoEntries(ctx: Context): List<OfflineEntry> =
        library(ctx).filter { it.optString("id").isNotBlank() && File(it.optString("path")).isFile }
            .map { o -> OfflineEntry("${PhoneOnly.ID}|pt|${o.optString("id")}", PhoneOnly.ID, "pt", o.optString("id"), o.optString("title"),
                o.optString("ext"), o.optLong("size"), "done", o.optLong("size"), "") }
    private fun row(ctx: Context, id: String) = library(ctx).firstOrNull { it.optString("id") == id }
    fun videoLabel(ctx: Context, id: String): String = row(ctx, id)?.optString("kind").orEmpty().ifBlank { "Film" }
    fun videoFile(ctx: Context, id: String): File? = row(ctx, id)?.optString("path")?.let(::File)?.takeIf { it.isFile }
    /** Remove one finished video from the phone: its torrent stops first (it must never seed a missing file). */
    fun removeVideo(ctx: Context, id: String) {
        val hex = id.removePrefix("pt:").substringBefore(':')
        val f = videoFile(ctx, id)
        remove(ctx, hex, false)   // off the list too, or the next start would fetch the missing file again
        f?.delete()
        synchronized(lock) { saveLibrary(ctx, library(ctx).filter { it.optString("id") != id }) }
        OfflineMedia.changes.value++
    }

    fun remove(ctx: Context, hex: String, deleteFiles: Boolean) {
        val j = engine(ctx).jobs[hex]
        engine(ctx).remove(hex)
        if (deleteFiles) j?.storage?.deleteFiles()
        File(meta(ctx), "$hex.info").delete()
        added.remove(hex); magnets.remove(hex); held.remove(hex)
        save(ctx); changes.value++
    }

    fun active(ctx: Context) = engine?.jobs?.values?.any { (!it.paused || it.hex in held) && !it.done } == true

    // ---- 2026-12-17 (phone-only pick 1): when torrents may run - each its own switch
    private fun rules(ctx: Context) = ctx.getSharedPreferences("phonetorrent_rules", Context.MODE_PRIVATE)
    fun wifiOnly(ctx: Context) = rules(ctx).getBoolean("wifi_only", true)          // on by default (owner)
    fun setWifiOnly(ctx: Context, on: Boolean) { rules(ctx).edit().putBoolean("wifi_only", on).apply(); applyRules(ctx) }
    fun chargingOnly(ctx: Context) = rules(ctx).getBoolean("charging_only", false)
    fun setChargingOnly(ctx: Context, on: Boolean) { rules(ctx).edit().putBoolean("charging_only", on).apply(); applyRules(ctx) }
    fun limitKb(ctx: Context) = rules(ctx).getInt("limit_kb", 0)                    // 0 = no limit
    fun setLimitKb(ctx: Context, kb: Int) { rules(ctx).edit().putInt("limit_kb", kb).apply(); applyRules(ctx) }
    /** Jobs paused by these rules (not by hand): they start again by themselves. */
    val held: MutableSet<String> = ConcurrentHashMap.newKeySet()

    /** Why torrents wait right now, or null when they may run. */
    fun waitReason(ctx: Context): String? {
        if (wifiOnly(ctx) && !Net.onWifi(ctx)) return "Waiting for Wi-Fi"
        if (chargingOnly(ctx)) {
            val bm = ctx.getSystemService(android.os.BatteryManager::class.java)
            if (bm?.isCharging != true) return "Waiting for the charger"
        }
        return null
    }

    fun applyRules(ctx: Context) {
        RateGate.limit = limitKb(ctx) * 1024L
        val e = engine ?: return
        if (waitReason(ctx) != null) {
            e.jobs.values.filter { !it.paused && !it.done }.forEach { held += it.hex; e.pause(it.hex, true) }
        } else if (held.isNotEmpty()) {
            held.toList().forEach { e.pause(it, false) }
            held.clear()
        }
        changes.value++
    }

    private fun save(ctx: Context): Unit = synchronized(lock) {
        val e = engine ?: return@synchronized
        val arr = JSONArray()
        e.jobs.values.forEach { j ->
            j.meta?.let { m -> File(meta(ctx), "${j.hex}.info").takeIf { !it.exists() }?.writeBytes(m.infoBytes) }
            arr.put(JSONObject().put("hex", j.hex).put("name", j.name).put("paused", j.paused && j.hex !in held)   // held = waiting for Wi-Fi or the charger, not paused by hand
                .put("added", added[j.hex] ?: System.currentTimeMillis()).put("magnet", magnets[j.hex].orEmpty())
                .put("trackers", JSONArray(j.trackers.distinct())))
        }
        write(listFile(ctx), arr.toString())
    }

    private fun restore(ctx: Context, e: Engine) {
        val arr = runCatching { JSONArray(listFile(ctx).readText()) }.getOrNull() ?: return
        for (i in 0 until arr.length()) {
            val o = arr.getJSONObject(i)
            val hex = o.optString("hex")
            runCatching {
                val info = File(meta(ctx), "$hex.info")
                val trackers = o.optJSONArray("trackers").strings()
                val j = if (info.isFile) {
                    val m = Meta.fromInfo(info.readBytes(), trackers)
                    e.add(torrentFrom(m), dir(ctx), checkLater = true)   // this runs on the screen thread
                } else e.addMagnet(o.optString("magnet").ifBlank { "magnet:?xt=urn:btih:$hex" }, dir(ctx), trackers + TRACKERS)
                j.trackers.addAll(trackers.filter { it !in j.trackers })
                added[j.hex] = o.optLong("added"); o.optString("magnet").takeIf { it.isNotBlank() }?.let { magnets[j.hex] = it }
                if (o.optBoolean("paused")) e.pause(j.hex, true)
            }
        }
    }

    /** A .torrent wrapper around saved info bytes (keeps the exact info dict, so the hash stays the same). */
    private fun torrentFrom(m: Meta): ByteArray {
        val head = "d8:announce${m.trackers.firstOrNull()?.let { "${it.toByteArray().size}:$it" } ?: "0:"}4:info".toByteArray()
        return head + m.infoBytes + "e".toByteArray()
    }

    // ------------------------------------------------------------------------------------------- search
    data class Hit(val name: String, val magnet: String, val size: Long, val seeders: Int, val leechers: Int, val source: String)

    /** [kind]: all | anime | manga | films | series. Anime and manga come from Nyaa, the rest from The Pirate Bay's API. */
    suspend fun search(q: String, kind: String): List<Hit> = withContext(Dispatchers.IO) {
        when (kind) {
            "anime" -> nyaa(q, "1_2")
            "manga" -> nyaa(q, "3_1")
            else -> apibay(q, when (kind) { "films" -> "201"; "series" -> "205"; else -> "0" })
        }.sortedByDescending { it.seeders }
    }

    private fun get(url: String): String = FallbackDns.client.newCall(Request.Builder().url(url)
        .header("User-Agent", "Mozilla/5.0 (Linux; Android) HomelabPhone").build()).execute().use { r ->
        if (!r.isSuccessful) throw java.io.IOException("${r.code} from ${url.substringAfter("//").substringBefore('/')}")
        r.body?.string().orEmpty()
    }

    private fun magnetOf(hash: String, name: String) = "magnet:?xt=urn:btih:$hash&dn=" + android.net.Uri.encode(name) +
        TRACKERS.joinToString("") { "&tr=" + android.net.Uri.encode(it) }

    private fun apibay(q: String, cat: String): List<Hit> {
        val arr = JSONArray(get("https://apibay.org/q.php?q=" + android.net.Uri.encode(q) + "&cat=$cat"))
        return (0 until arr.length()).map { arr.getJSONObject(it) }.filter { it.optString("id") != "0" && it.optString("info_hash").length == 40 }
            .map { Hit(it.optString("name"), magnetOf(it.optString("info_hash"), it.optString("name")), it.optString("size").toLongOrNull() ?: 0L,
                it.optString("seeders").toIntOrNull() ?: 0, it.optString("leechers").toIntOrNull() ?: 0, "TPB") }
    }

    private fun nyaa(q: String, cat: String): List<Hit> {
        val xml = get("https://nyaa.si/?page=rss&q=" + android.net.Uri.encode(q) + "&c=$cat&f=0")
        fun tag(item: String, t: String) = Regex("<$t>(.*?)</$t>", RegexOption.DOT_MATCHES_ALL).find(item)?.groupValues?.get(1)?.trim().orEmpty()
        return Regex("<item>(.*?)</item>", RegexOption.DOT_MATCHES_ALL).findAll(xml).map { it.groupValues[1] }.mapNotNull { item ->
            val name = android.text.Html.fromHtml(tag(item, "title").removePrefix("<![CDATA[").removeSuffix("]]>"), 0).toString()
            val hash = tag(item, "nyaa:infoHash").takeIf { it.length == 40 } ?: return@mapNotNull null
            Hit(name, magnetOf(hash, name), parseSize(tag(item, "nyaa:size")), tag(item, "nyaa:seeders").toIntOrNull() ?: 0,
                tag(item, "nyaa:leechers").toIntOrNull() ?: 0, "Nyaa")
        }.toList()
    }

    internal fun parseSize(s: String): Long {
        val m = Regex("([0-9.]+)\\s*([KMGT]?i?B)", RegexOption.IGNORE_CASE).find(s) ?: return 0L
        val n = m.groupValues[1].toDoubleOrNull() ?: return 0L
        val mult = when (m.groupValues[2].uppercase().first()) { 'K' -> 1024.0; 'M' -> 1024.0 * 1024; 'G' -> 1024.0 * 1024 * 1024; 'T' -> 1024.0 * 1024 * 1024 * 1024; else -> 1.0 }
        return (n * mult).toLong()
    }
}

/** Keeps the process (and the engine's threads) alive with a notification while a torrent is downloading. */
class TorrentWorker(ctx: Context, params: WorkerParameters) : CoroutineWorker(ctx, params) {
    override suspend fun doWork(): Result {
        val ctx = applicationContext
        PhoneTorrents.engine(ctx)
        runCatching { setForeground(info("Torrents", 0)) }
        while (PhoneTorrents.active(ctx)) {
            PhoneTorrents.applyRules(ctx)
            val why = PhoneTorrents.waitReason(ctx)
            if (why != null) {
                runCatching { ctx.getSystemService(NotificationManager::class.java).notify(NOTE, note(ctx, "Torrents: ${why.lowercase()}", 0)) }
                delay(10_000); continue
            }
            val jobs = PhoneTorrents.jobs(ctx).filter { !it.paused && !it.done }
            val pct = if (jobs.isEmpty()) 100 else (jobs.map { it.progress }.average() * 100).toInt()
            val down = jobs.sumOf { it.rateDown }
            runCatching {
                ctx.getSystemService(NotificationManager::class.java)
                    .notify(NOTE, note(ctx, "${jobs.size} torrent(s) · ${bytesLabel(down)}/s", pct))
            }
            PhoneTorrents.changes.value++
            delay(2_000)
        }
        runCatching { ctx.getSystemService(NotificationManager::class.java).cancel(NOTE) }
        return Result.success()
    }

    override suspend fun getForegroundInfo(): ForegroundInfo = info("Torrents", 0)

    private fun info(t: String, pct: Int): ForegroundInfo {
        val n = note(applicationContext, t, pct)
        return if (Build.VERSION.SDK_INT >= 29) ForegroundInfo(NOTE, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC) else ForegroundInfo(NOTE, n)
    }

    companion object {
        private const val NOTE = 7713
        fun note(ctx: Context, title: String, pct: Int): android.app.Notification {
            val nm = ctx.getSystemService(NotificationManager::class.java)
            nm.createNotificationChannel(NotificationChannel("torrents", "Torrents on this phone", NotificationManager.IMPORTANCE_LOW))
            return android.app.Notification.Builder(ctx, "torrents").setSmallIcon(android.R.drawable.stat_sys_download)
                .setContentTitle(title).setProgress(100, pct, false).setOngoing(true).build()
        }
        fun start(ctx: Context) {
            val req = OneTimeWorkRequestBuilder<TorrentWorker>()
                .setExpedited(androidx.work.OutOfQuotaPolicy.RUN_AS_NON_EXPEDITED_WORK_REQUEST).build()
            WorkManager.getInstance(ctx).enqueueUniqueWork("phone-torrents", ExistingWorkPolicy.KEEP, req)
        }
    }
}
