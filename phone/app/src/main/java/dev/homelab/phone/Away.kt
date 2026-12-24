package dev.homelab.phone

import android.content.Context
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.io.File

/**
 * 2026-12-08 (owner): "make the app automatically show only the offline stuff when it goes offline so I don't have to
 * manually refresh and wait" + "save all the followed mangas to the phone so I can continue reading and downloading
 * without the server online. Same for animes and books. And when I get back, update the server with all the new info".
 *
 * Three parts, all inside [Repo.call] so every screen gets them without changes of its own:
 *  1. **Copies**: the last answer to a few small list calls (followed manga, liked shelf, anime, the *arr overview) is
 *     kept on the phone. When the server can't be reached it is answered from that copy at once, marked `_away: true`,
 *     instead of every screen waiting for its own timeout first. Calls whose answer would list files that live only on
 *     the server (the manga library walk, the book list) are NOT copied: offline, screens show the phone's own files.
 *  2. **Queue**: follow / unfollow / status / liked-shelf changes made while the server is away are written to a queue
 *     on the phone and answered `{"ok": true, "queued": true}`; they are sent, in order, when it answers again.
 *  3. **Back home**: when a server comes back, the queue is sent, the reading state is merged (newest wins - see
 *     [BookState.load]) and pushed, and followed series are topped up on the phone ([topUp]).
 * Nothing here talks to the internet; it only remembers and replays what the phone said to its own server.
 */
object Away {
    private val MIRROR = setOf("/v1/manga", "/v1/manga/likes", "/v1/anime", "/v1/arr", "/v1/media/split")
    private val QUEUE = setOf("/v1/manga/follow", "/v1/manga/unfollow", "/v1/manga/status", "/v1/manga/likes",
        "/v1/manga/likes/status", "/v1/manga/likes/remove",
        // 2026-12-08: what was watched / listened to away from the server (only the newest place per item is kept)
        "/v1/jellyfin/progress", "/v1/media/progress", "/v1/jellyfin/item")
    /** Calls where only the newest one per item matters: the queue keeps one entry per (path, item). */
    private fun dedupeKey(path: String, body: JSONObject?): String? = when {
        bare(path) == "/v1/jellyfin/progress" -> "jfp|" + body?.optString("id")
        bare(path) == "/v1/media/progress" -> "mp|" + body?.optString("key")
        bare(path).startsWith("/v1/jellyfin/item/") -> "jfi|" + bare(path)
        else -> null
    }

    private fun dir(server: String) = File(Repo.app.filesDir, "away/" + server.filter { it.isLetterOrDigit() }.take(24)).apply { mkdirs() }
    private fun bare(path: String) = path.substringBefore('?')
    private fun file(server: String, path: String) = File(dir(server), bare(path).trim('/').replace('/', '_') + ".json")

    fun mirrors(method: String, path: String) = method.equals("GET", true) && bare(path) in MIRROR
    fun queues(method: String, path: String) = method.equals("POST", true) &&
        (bare(path) in QUEUE || (bare(path).startsWith("/v1/jellyfin/item/") && bare(path).endsWith("/played")))

    /** The server failed its last contact check and is not proven live since: don't make the screen wait for a timeout. */
    fun knownDown(server: String): Boolean {
        if (PhoneOnly.isPhone(server)) return false
        val links = Repo.links.value
        val l = links[server] ?: return false
        return !links.isOnline(server) && !l.recovering && l.seen > 0
    }

    fun save(server: String, path: String, reply: JSONObject) {
        // a "not connected" / error answer (Sonarr stopped, ...) must not replace the last good copy
        if (!reply.optBoolean("connected", true) || reply.optString("error").let { it.isNotBlank() && it != "null" }) return
        runCatching {
            val f = file(server, path)
            val tmp = File(f.path + ".tmp")
            tmp.writeText(reply.toString()); tmp.renameTo(f)
        }
    }

    fun saved(server: String, path: String): JSONObject? = runCatching {
        val f = file(server, path)
        if (!f.exists()) null else JSONObject(f.readText()).put("_away", true).put("_saved_at", f.lastModified())
    }.getOrNull()

    // ------------------------------------------------------------------------------------------------ the queue

    private val qLock = Any()
    private fun qFile(server: String) = File(dir(server), "queue.json")
    private fun readQ(server: String): JSONArray = runCatching { JSONArray(qFile(server).readText()) }.getOrDefault(JSONArray())

    /** Through a second file: a queue cut off half way (phone full, battery empty) could not be read, and all of it was lost. */
    private fun writeQ(server: String, q: JSONArray) {
        val f = qFile(server); val tmp = File(f.path + ".tmp")
        tmp.writeText(q.toString())
        if (!tmp.renameTo(f)) throw java.io.IOException("can't save the change on this phone")
        pending.update { it + (server to q.length()) }
    }

    fun enqueue(server: String, method: String, path: String, body: JSONObject?): JSONObject {
        synchronized(qLock) {
            val q = readQ(server)
            val dk = dedupeKey(path, body)
            val keep = JSONArray()
            for (i in 0 until q.length()) { val o = q.getJSONObject(i); if (dk == null || o.optString("k") != dk) keep.put(o) }
            keep.put(JSONObject().put("m", method).put("p", path).put("b", body ?: JSONObject()).put("at", System.currentTimeMillis())
                .apply { if (dk != null) put("k", dk) })
            writeQ(server, keep)
        }
        return JSONObject().put("ok", true).put("queued", true)
            .put("note", "Saved on this phone - it goes to the server when it is back.")
    }

    /** Changes waiting for each server (Home / Settings show "3 changes waiting for the server"). */
    val pending = kotlinx.coroutines.flow.MutableStateFlow<Map<String, Int>>(emptyMap())

    /** "Send everything back" can be tapped while the automatic one runs: together they would send each change twice. */
    private val replaying = Mutex()

    /** Send the queue in order. Stops at the first "no answer" (still away); a refused change (HTTP error) is dropped.
     *  Each one leaves the queue as soon as it is through, so a stop half way neither loses nor repeats any. */
    suspend fun replay(server: String, send: suspend (String, String, JSONObject) -> Unit): Int = withContext(Dispatchers.IO) {
        replaying.withLock {
            val q = synchronized(qLock) { readQ(server) }
            var sent = 0
            for (i in 0 until q.length()) {
                val o = q.getJSONObject(i)
                val e = attempt { send(o.getString("m"), o.getString("p"), o.optJSONObject("b") ?: JSONObject()) }.exceptionOrNull()
                if (e is java.io.IOException && (e !is Api.HttpError || e is Api.NoServer)) break
                synchronized(qLock) { writeQ(server, without(readQ(server), o)) }
                sent++
            }
            sent
        }
    }

    /** [q] without the change that was just sent. Looked up by its text, not its place: a newer watch position can have
     *  replaced an older one in the queue while this one was on its way. */
    internal fun without(q: JSONArray, sent: JSONObject): JSONArray {
        val text = sent.toString()
        val rest = JSONArray()
        var found = false
        for (i in 0 until q.length()) {
            if (!found && q.getJSONObject(i).toString() == text) found = true else rest.put(q.get(i))
        }
        return rest
    }

    // ------------------------------------------------------------------------------------------------ back home

    /** Watches every server's link; on "away -> back" it syncs everything the phone did meanwhile. */
    fun start(scope: CoroutineScope) {
        val was = HashMap<String, Boolean>()
        scope.launch(Dispatchers.Default) {
            Repo.servers.value.forEach { s -> pending.update { it + (s.id to readQ(s.id).length()) } }
            Repo.links.collect { links ->
                links.keys.forEach { id ->
                    val on = links.isOnline(id)
                    val before = was.put(id, on)
                    if (on && before != true && !PhoneOnly.isPhone(id)) scope.launch(Dispatchers.IO) { backHome(id) }
                }
            }
        }
    }

    private val busy = java.util.concurrent.ConcurrentHashMap.newKeySet<String>()
    /** Work started from Settings keeps going when the page is left (the Settings scope would cancel it). */
    val bg = CoroutineScope(kotlinx.coroutines.SupervisorJob() + Dispatchers.IO)

    suspend fun backHome(server: String) {
        if (!busy.add(server)) return
        try {
            val n = replay(server) { m, p, b -> Repo.rawCall(server, m, p, b) }
            runCatching { BookState(server).load() }          // merges this phone's reading with the server's and pushes it
            if (n > 0) withContext(Dispatchers.Main) {
                runCatching { android.widget.Toast.makeText(Repo.app, "Sent $n change(s) made while the server was away.", android.widget.Toast.LENGTH_SHORT).show() }
            }
            runCatching { sweepWatched(Repo.app, server) }
            runCatching { topUp(Repo.app, server) }
        } finally { busy.remove(server) }
    }

    // ------------------------------------------------------------------------------------------------ watched leave
    // 2026-12-08 (improvement 2 "watched episodes leave by themselves"): an episode kept on the phone that Jellyfin calls
    // watched is removed 2 days after it was first seen watched - unless its series is set to keep them.
    fun leaveWatched(ctx: Context) = prefs(ctx).getBoolean("leave_watched", true)
    /** When this kept episode was first seen watched (0 = not yet). */
    fun watchedAt(ctx: Context, key: String) = prefs(ctx).getLong("watched_$key", 0L)
    fun setLeaveWatched(ctx: Context, on: Boolean) = prefs(ctx).edit().putBoolean("leave_watched", on).apply()
    fun keepsWatched(ctx: Context, series: String) = prefs(ctx).getStringSet("keep_watched", emptySet())!!.contains(series)
    fun setKeepsWatched(ctx: Context, series: String, keep: Boolean) {
        val now = prefs(ctx).getStringSet("keep_watched", emptySet())!!.toMutableSet()
        if (keep) now += series else now -= series
        prefs(ctx).edit().putStringSet("keep_watched", now).apply()
    }

    suspend fun sweepWatched(ctx: Context, server: String): Int = withContext(Dispatchers.IO) {
        if (!leaveWatched(ctx)) return@withContext 0
        val now = System.currentTimeMillis()
        var removed = 0
        OfflineMedia.all(ctx).filter { it.server == server && it.kind == "jf" && it.state == "done" }.forEach { e ->
            val series = e.title.substringBefore(" · ")
            if (e.title.contains(" · ") && keepsWatched(ctx, series)) return@forEach
            if (PhoneStorage.isRelayed(ctx, e.id)) return@forEach   // 2026-12-13: the server let go of it - this is the only copy
            val seenKey = "watched_" + e.key
            val first = prefs(ctx).getLong(seenKey, 0L)
            if (first == 0L) {
                val played = runCatching { Repo.jfItem(server, e.id)?.optBoolean("played") }.getOrNull() == true
                if (played) prefs(ctx).edit().putLong(seenKey, now).apply()
            } else if (now - first > 2 * 86_400_000L) {
                PhoneSpace.rememberLeft(ctx, e)   // 2026-12-17 (pick 4): "Bring back" for 7 days (Storage page)
                OfflineMedia.remove(ctx, e.key); prefs(ctx).edit().remove(seenKey).apply(); removed++
            }
        }
        removed
    }

    // ------------------------------------------------------------------------------------------------ keep on phone

    private fun prefs(ctx: Context) = ctx.getSharedPreferences("away", Context.MODE_PRIVATE)
    /** Settings > Offline: keep what you follow on this phone (on by default). */
    fun keepOn(ctx: Context) = prefs(ctx).getBoolean("keep_followed", false)   // 2026-12-08: off by default (it queued ~2900 items by itself)
    fun setKeep(ctx: Context, on: Boolean) = prefs(ctx).edit().putBoolean("keep_followed", on).apply()
    /** How many unwatched episodes per followed anime (episodes are big; manga chapters and books are all kept). */
    fun animeAhead(ctx: Context) = prefs(ctx).getInt("anime_ahead", 3)
    fun setAnimeAhead(ctx: Context, n: Int) = prefs(ctx).edit().putInt("anime_ahead", n).apply()
    fun lastTopUp(ctx: Context, server: String) = prefs(ctx).getLong("topup_$server", 0L)

    /**
     * Copy what the owner follows to the phone, through the normal download queue (Library > Downloaded, resumable,
     * notification): every unread saved chapter of every followed manga that is not archived (or, with [allManga], of
     * every series in the library), the next [animeAhead] unwatched episodes of each anime in the anime list and of each
     * series in Jellyfin's Continue watching, every film part-way watched, and every book that is started but not
     * finished. Queued in one batch (OfflineMedia.keepMany). At most every 6 h unless [force]. Phone <-> server traffic
     * only (home Wi-Fi, the phone's hotspot or Tailscale), never the internet.
     */
    // 2026-12-19 (owner: "the app started the download of a bunch of stuff for no reason"): with only "use this phone as
    // storage for all anime" on, this pass also queued every unread chapter of every followed manga, the books and the films.
    // [wide] = everything followed (the "Keep what you follow" switch, or its buttons in Settings); without it only the kinds
    // on relay are copied.
    suspend fun topUp(ctx: Context, server: String, force: Boolean = false, allManga: Boolean = false, wide: Boolean = force || keepOn(ctx),
                      progress: (String) -> Unit = {}): String = withContext(Dispatchers.IO) {
        PhoneStorage.refresh(ctx, server)
        if (!keepOn(ctx) && !force && !PhoneStorage.anyOn(ctx, server)) return@withContext "Keeping followed things on the phone is off."
        if (!force && System.currentTimeMillis() - lastTopUp(ctx, server) < 6 * 3_600_000L) return@withContext "Checked less than 6 hours ago."
        if (knownDown(server)) return@withContext "The server can't be reached right now - try again on its Wi-Fi or hotspot."
        // 2026-12-17 (pick 1): nearly full - stop moving new things here by itself (hand-picked downloads still work)
        if (PhoneSpace.low(ctx)) return@withContext PhoneSpace.lowText(ctx) + runCatching { PhoneStorage.report(ctx, server) }.getOrDefault("")
        val places = BookState(server).also { runCatching { it.loadLocal() } }
        val want = ArrayList<Triple<String, LibItem, Long>>()
        val seen = HashSet<String>()
        fun add(kind: String, item: LibItem, size: Long) {
            if (!seen.add("$kind|${item.id}")) return
            if (kind != "jf" && OfflineBooks.has(ctx, server, item.id)) return
            if (OfflineMedia.entry(ctx, server, kind, item.id) != null) return
            want += Triple(kind, item, size)
        }
        // manga
        progress("Looking at your manga…")
        var mangaSeries = 0
        // 2026-12-13 phone as storage: relay series (one by one, or "all manga") keep EVERY chapter here, read ones too
        val relayMids = runCatching { Repo.mangaRelay(server)?.optJSONArray("series").objects().map { it.optString("mid") }.toSet() }.getOrNull().orEmpty()
        val lookAtManga = allManga || wide || relayMids.isNotEmpty()
        val st = if (lookAtManga) runCatching { Repo.mangaState(server) }.getOrNull() else null
        val lib = if (lookAtManga) runCatching { Repo.mangaLibrary(server) }.getOrNull() else null
        if (lib != null && (allManga || relayMids.isNotEmpty() || (st != null && st.optBoolean("_away") != true))) {
            val followed = st?.optJSONArray("following").objects().filter { it.optString("status") != "read" }.map { it.optString("id") }.toSet()
            lib.optJSONArray("series").objects().filter { s -> val sm = s.optString("mid").ifBlank { s.optString("id") }
                mangaWanted(sm, allManga, wide, followed, relayMids) }.forEach { s ->
                val relaySeries = s.optString("mid").ifBlank { s.optString("id") } in relayMids
                val before = want.size
                // oldest unread first, so reading can start while the rest comes down
                s.optJSONArray("items").objects().sortedBy { it.optString("chapter").toDoubleOrNull() ?: Double.MAX_VALUE }.forEach { c ->
                    val iid = c.optString("iid")
                    if (iid.isNotBlank() && (relaySeries || !places.isRead(iid)))
                        add("manga", LibItem(iid, "Ch ${c.optString("chapter")}", s.optString("title"), "cbz", c.optLong("size"), c.optLong("mtime")), c.optLong("size"))
                }
                if (want.size > before) mangaSeries++
            }
        }
        // anime list + Jellyfin's Continue watching (series -> next episodes, films -> the film)
        progress("Looking at your anime and series…")
        var relayed = 0
        val seriesIds = LinkedHashMap<String, String>()   // jellyfin series id -> name
        val animeIds = HashSet<String>()                  // the ones from the anime list ("all anime" is about these only)
        val anime = runCatching { Repo.animeHome(server) }.getOrNull()
        // 2026-12-13 relay (owner: "the server downloads them, sends them to phone then deletes them from itself"): series
        // switched to "Relay to phone" get EVERY unwatched episode, and each finished copy is reported so the server can
        // delete its own (it checks the size and refuses otherwise).
        val relayIds = runCatching { Repo.animeRelay(server)?.optJSONArray("series").objects().filter { it.optBoolean("on") }.map { it.optInt("id") }.toSet() }
            .getOrNull().orEmpty()
        val relayNames = HashSet<String>()
        val allAnime = PhoneStorage.on(ctx, server, "anime")   // 2026-12-13: "use this phone as storage for all anime"
        if (anime != null && anime.optBoolean("_away") != true) {
            val rows = (anime.optJSONArray("series") ?: anime.optJSONArray("items")).objects()
            rows.filter { it.optInt("id") in relayIds }.forEach { relayNames += it.optString("title").ifBlank { it.optString("name") }.lowercase() }
            val names = rows.map { it.optString("title").ifBlank { it.optString("name") } }.filter { it.isNotBlank() }
            for (name in names) {
                if (!wide && !allAnime && name.lowercase() !in relayNames) continue
                runCatching { Repo.jfItems(server, "", name, "Series", 0, "SortName", limit = 3)?.optJSONArray("items").objects() }.getOrNull()
                    ?.firstOrNull { it.optString("name").equals(name, true) }?.let { seriesIds[it.optString("id")] = name; animeIds += it.optString("id") }
            }
        }
        if (wide) runCatching { Repo.jfResume(server)?.optJSONArray("items").objects() }.getOrNull().orEmpty().forEach { r ->
            val sid = r.optString("series_id").ifBlank { r.optString("parent_id") }
            when {
                r.optString("type") == "Movie" -> add("jf", LibItem(r.optString("id"), r.optString("name"), "", "mkv", r.optLong("size")), r.optLong("size"))
                sid.isNotBlank() -> seriesIds.putIfAbsent(sid, r.optString("series").ifBlank { r.optString("name") })
            }
        }
        for ((sid, name) in seriesIds) {
            val relay = name.lowercase() in relayNames || (allAnime && sid in animeIds)
            val all = runCatching { Repo.jfItems(server, sid, "", "Episode", 0, "SortName", limit = 500)?.optJSONArray("items").objects() }.getOrNull().orEmpty()
            val keep = all.filter { !it.optBoolean("played") }.sortedWith(compareBy({ it.optInt("season") }, { it.optInt("episode") }))
                .let { if (relay) it else it.take(animeAhead(ctx)) }
            keep.forEach { e -> add("jf", LibItem(e.optString("id"), "$name · ${e.optString("name")}", "", "mkv", e.optLong("size")), e.optLong("size")) }
            if (relay) all.forEach { e ->
                val f = OfflineMedia.ownFile(ctx, server, "jf", e.optString("id"))
                if (f != null && f.length() > 0 && f.length() == e.optLong("size"))
                    runCatching { Repo.animeRelayDone(server, e.optString("id"), f.length()) }
                        .onSuccess { r -> if (r?.optBoolean("ok") == true) { relayed++; PhoneStorage.markRelayed(ctx, e.optString("id")) } }
            }
        }
        // books: started and not finished
        progress("Looking at your books…")
        if (wide) runCatching { Repo.libraryListOrNull(server, "books") }.getOrNull()?.forEach { b ->
            val bid = b.optString("id")
            val f = places.pos(bid)?.optDouble("f", 0.0) ?: 0.0
            if (bid.isNotBlank() && f > 0.0 && f < .97)
                add("books", LibItem(bid, b.optString("title"), b.optString("folder"), b.optString("ext"), b.optLong("size"), b.optLong("mtime")), b.optLong("size"))
        }
        // manga first (small, quick to finish), then books, then episodes
        want.sortBy { when (it.first) { "manga" -> 0; "books" -> 1; else -> 2 } }
        val (queued, err) = OfflineMedia.keepMany(ctx, server, want)
        prefs(ctx).edit().putLong("topup_$server", System.currentTimeMillis()).apply()
        val mangaN = want.take(queued).count { it.first == "manga" }
        val what = listOfNotNull(if (mangaN > 0) "$mangaN chapter(s) from $mangaSeries series" else null,
            want.take(queued).count { it.first == "jf" }.takeIf { it > 0 }?.let { "$it episode(s)/film(s)" },
            want.take(queued).count { it.first == "books" }.takeIf { it > 0 }?.let { "$it book(s)" }).joinToString(", ")
        when {
            queued == 0 && err == null -> "Everything is already on this phone."
            err != null -> "$queued queued ($what); then: $err"
            else -> "Saving $what on this phone - it carries on with the app closed (Read › More › Kept on this phone)."
        } + (if (relayed > 0) " $relayed relayed episode(s) were removed from the server." else "") +
            // 2026-12-13: tell the server what this phone keeps (phone as a storage unit) + manga relay
            runCatching { PhoneStorage.report(ctx, server) }.getOrDefault("")
    }

    /** Which manga series the pass copies (pure, tested). */
    internal fun mangaWanted(mid: String, allManga: Boolean, wide: Boolean, followed: Set<String>, relay: Set<String>) =
        allManga || mid in relay || (wide && mid in followed)

    /** "Send everything back to the server" (Settings): the queued changes, reading places, then what to keep. */
    suspend fun sendBack(server: String): String {
        if (PhoneOnly.isPhone(server)) return "\"This phone\" has no server to send to."
        if (knownDown(server) || !Repo.links.value.isOnline(server)) return "The server can't be reached yet. Changes stay saved on this phone and go by themselves when it is back."
        val before = readQ(server).length()
        val sent = replay(server) { m, p, b -> Repo.rawCall(server, m, p, b) }
        val left = readQ(server).length()
        val reading = runCatching { BookState(server).load(); true }.getOrDefault(false)
        runCatching { sweepWatched(Repo.app, server) }
        return buildString {
            append(if (before == 0) "No changes were waiting." else "Sent $sent of $before change(s).")
            if (left > 0) append(" $left could not go yet and will retry.")
            append(if (reading) " Reading places merged with the server (the newest wins)." else " Reading places will sync next time.")
        }
    }

}
