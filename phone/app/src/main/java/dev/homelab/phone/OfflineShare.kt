package dev.homelab.phone

import android.content.ContentProvider
import android.content.ContentValues
import android.content.Context
import android.database.Cursor
import android.database.MatrixCursor
import android.net.Uri
import android.os.ParcelFileDescriptor
import org.json.JSONArray
import org.json.JSONObject
import java.io.File

/*
 * Shared offline downloads (owner request 2026-11-23): "download to offline in one app and see it in the other".
 *
 * Each Homelab app (the full app and every mini app) keeps its downloads in its own private storage, as before, and
 * offers the FINISHED ones to the other Homelab apps through OfflineShareProvider. Android only lets apps signed with
 * the same key in (permission dev.homelab.permission.OFFLINE, protectionLevel signature), and only for reading.
 * Nothing is copied: the other app opens the file read-only and reads it in place through the open file descriptor
 * (/proc/self/fd/N), so a 2 GB film is stored once. Removing a download is still done in the app that downloaded it.
 */

/** What this app offers: its own finished downloads, never what it sees from the others (no loops, no duplicates). */
class OfflineShareProvider : ContentProvider() {
    override fun onCreate() = true

    override fun query(uri: Uri, projection: Array<out String>?, selection: String?, args: Array<out String>?, sort: String?): Cursor {
        val ctx = context ?: return MatrixCursor(arrayOf("json"))
        if (uri.path == "/identity") {   // only the full app hands out its identity (OneDevice)
            if (ctx.packageName != OneDevice.MAIN) return MatrixCursor(arrayOf("json"))
            if (!Repo.ready()) Repo.init(ctx)
            val j = JSONObject().put("device", Repo.prefs.deviceId).put("servers", JSONArray(Repo.prefs.servers.map { it.toJson() }))
            return MatrixCursor(arrayOf("json")).apply { addRow(arrayOf(j.toString())) }
        }
        val media = JSONArray()
        OfflineMedia.all(ctx).filter { it.state == "done" && it.kind != "books" && OfflineMedia.ownFile(ctx, it.server, it.kind, it.id) != null }
            .forEach { media.put(it.json().put("key", it.key)) }
        val books = JSONArray()
        OfflineBooks.exportAll(ctx).forEach { books.put(it) }
        return MatrixCursor(arrayOf("json")).apply { addRow(arrayOf(JSONObject().put("media", media).put("books", books).toString())) }
    }

    override fun openFile(uri: Uri, mode: String): ParcelFileDescriptor? {
        if (mode != "r") throw SecurityException("read only")
        val ctx = context ?: return null
        val seg = uri.pathSegments
        val f: File? = when (seg.getOrNull(0)) {
            "media" -> seg.getOrNull(1)?.split("|")?.takeIf { it.size >= 3 }?.let { (s, k, i) -> OfflineMedia.ownFile(ctx, s, k, i) }
            "book" -> if (seg.size >= 3 && OfflineBooks.has(ctx, seg[1], seg[2])) OfflineBooks.file(ctx, seg[1], seg[2]) else null
            else -> null
        }
        return f?.takeIf { it.isFile }?.let { ParcelFileDescriptor.open(it, ParcelFileDescriptor.MODE_READ_ONLY) }
    }

    override fun getType(uri: Uri): String? = null
    override fun insert(uri: Uri, values: ContentValues?): Uri? = null
    override fun delete(uri: Uri, selection: String?, args: Array<out String>?) = 0
    override fun update(uri: Uri, values: ContentValues?, selection: String?, args: Array<out String>?) = 0
}

/** Reading the other Homelab apps' downloads. */
object OfflineShare {
    private val APPS = linkedMapOf("dev.homelab.phone" to "Homelab", "dev.homelab.books" to "Homelab Books",
        "dev.homelab.video" to "Homelab Video", "dev.homelab.music" to "Homelab Music", "dev.homelab.gallery" to "Homelab Gallery",
        "dev.homelab.notes" to "Homelab Notes", "dev.homelab.claude" to "Homelab Claude", "dev.homelab.localai" to "Homelab Local AI")

    private class Remote(val pkg: String, val media: List<OfflineEntry>, val books: List<JSONObject>) {
        // asked once per row of a long list
        val mediaKeys = media.map { it.key }.toHashSet()
        val bookKeys = books.map { it.optString("server") + "|" + it.optString("id") }.toHashSet()
        fun holds(server: String, iid: String) = "${server.take(8)}|$iid" in bookKeys
    }

    private var cache: Pair<Long, List<Remote>> = 0L to emptyList()
    private val open = HashMap<String, ParcelFileDescriptor>()   // kept open while the app runs: the path stays valid

    fun appName(pkg: String) = APPS[pkg] ?: pkg

    /** The other installed Homelab apps' finished downloads (asked at most every 20 s). */
    private fun remotes(ctx: Context): List<Remote> = synchronized(this) {
        if (System.currentTimeMillis() - cache.first < 20_000) return cache.second
        val out = APPS.keys.filter { it != ctx.packageName }.mapNotNull { pkg ->
            runCatching {
                ctx.contentResolver.query(Uri.parse("content://$pkg.offline/index"), null, null, null, null)?.use { c ->
                    if (!c.moveToFirst()) return@use null
                    val j = JSONObject(c.getString(0))
                    val media = j.optJSONArray("media").objects().map { OfflineEntry.of(it.optString("key"), it) }
                    Remote(pkg, media, j.optJSONArray("books").objects())
                }
            }.getOrNull()   // not installed, too old, or not signed with the same key
        }
        cache = System.currentTimeMillis() to out
        out
    }

    fun forget() = synchronized(this) { cache = 0L to emptyList() }

    private fun openPath(ctx: Context, uri: Uri): File? = synchronized(open) {
        val k = uri.toString()
        open[k]?.let { return File("/proc/self/fd/${it.fd}") }
        val pfd = runCatching { ctx.contentResolver.openFileDescriptor(uri, "r") }.getOrNull() ?: return null
        open[k] = pfd
        File("/proc/self/fd/${pfd.fd}")
    }

    /** A film / song / audiobook another Homelab app keeps, read in place - or null. */
    fun mediaFile(ctx: Context, server: String, kind: String, id: String): File? {
        val key = OfflineMedia.keyOf(server, kind, id)
        val r = remotes(ctx).firstOrNull { key in it.mediaKeys } ?: return null
        return openPath(ctx, Uri.parse("content://${r.pkg}.offline/media/${Uri.encode(key)}"))
    }

    /** A book another Homelab app keeps - or null. */
    fun bookFile(ctx: Context, server: String, iid: String): File? {
        val r = remotes(ctx).firstOrNull { it.holds(server, iid) } ?: return null
        return openPath(ctx, Uri.parse("content://${r.pkg}.offline/book/${Uri.encode(server)}/${Uri.encode(iid)}"))
    }

    /** The other apps' finished media downloads, for "kept on this phone" lists (each says which app holds it). */
    fun mediaEntries(ctx: Context): List<Pair<OfflineEntry, String>> =
        remotes(ctx).flatMap { r -> r.media.map { it to appName(r.pkg) } }

    /** The other apps' books for this server, as shelf items. */
    fun bookItems(ctx: Context, server: String): List<LibItem> =
        remotes(ctx).flatMap { r -> r.books.filter { it.optString("server") == server.take(8) && it.optString("kind") != "manga" }.map(LibItem::of) }
            .filterNot { (it.ext.equals("cbz", true) || it.ext.equals("cbr", true)) && OfflineBooks.CHAPTER_NAME.containsMatchIn(it.title.trim()) }
            .distinctBy { it.id }
}


/**
 * One device (owner request 2026-11-23): the full app and every mini app on this phone are ONE device for the server -
 * the mini apps use the full app's device id and its paired servers (keys included), read through the same
 * signature-protected provider. So on the manager phone every mini app is the manager too, and the server's device
 * list shows the phone once. Without the full app installed (or not paired yet) a mini app keeps its own pairing.
 */
object OneDevice {
    const val MAIN = "dev.homelab.phone"

    /** In a mini app: take the full app's identity (on a background thread; servers update when it answers). */
    fun adopt(ctx: Context) {
        if (ctx.packageName == MAIN) return
        Thread({
            runCatching {
                ctx.contentResolver.query(Uri.parse("content://$MAIN.offline/identity"), null, null, null, null)?.use { c ->
                    if (!c.moveToFirst()) return@use
                    val j = JSONObject(c.getString(0))
                    val main = j.optJSONArray("servers").objects().map(Server::fromJson)
                    if (main.isEmpty()) return@use   // the full app isn't paired: keep this app's own pairing
                    Repo.prefs.adoptDeviceId(j.optString("device"))
                    val mine = Repo.prefs.servers.filter { m -> main.none { it.id == m.id } }
                    val merged = main + mine
                    Repo.prefs.servers = merged
                    Repo.servers.value = merged
                    merged.forEach { Repo.kick(it.id) }
                }
            }
        }, "one-device").start()
    }
}
