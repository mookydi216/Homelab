package dev.homelab.phone

import android.content.Context
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.io.IOException
import java.util.concurrent.ConcurrentHashMap
import java.util.zip.ZipEntry
import java.util.zip.ZipOutputStream

/**
 * 2026-12-06 (owner): "Make the app still work as a manga and anime center even without the server, for people without
 * a server, or when the server is off for a time. Make the search go through the phone instead of the server."
 *
 * Two ways in:
 *  - **Phone only**: a pretend server called "This phone" ([ID]). Every call to it is answered here, on the phone:
 *    manga search, details, chapters and pages straight from MangaDex, the Liked / Want to read shelf and follows kept
 *    in the phone's storage, popular anime from AniList. Paths this file does not know answer `null` (= "no reply"),
 *    exactly like a server that is off, so every screen keeps its own offline state.
 *  - **Fallback**: with a real server, a read-only manga/anime call that gets no answer (server off, no route) is
 *    answered here instead ([fallback]). Chapters read this way use ids `mdx:<chapter>` and are fetched page by page
 *    from MangaDex, never from the server.
 * Nothing here ever sends the owner's files, tokens or library to anyone; only the search words and series ids go to
 * MangaDex / AniList.
 */
object PhoneOnly {
    const val ID = "phone-only"
    const val MDX = "mdx:"
    fun isPhone(id: String?) = id == ID
    val server get() = Server(ID, "This phone", "", "", "", "", "")

    /** Add "This phone" to the server list (the Home "No servers yet" card and Settings offer it). */
    fun enable() {
        if (Repo.server(ID) == null) Repo.saveServer(server)
        Focus.id = ID
    }

    private val prefs get() = Repo.app.getSharedPreferences("phoneonly", Context.MODE_PRIVATE)

    /** 2026-12-08 (owner: "a button in Settings to turn on no-server mode when I want"): the whole app uses "This phone"
     *  (MangaDex / AniList straight from the phone, the phone's own files) until it is switched off again. */
    val noServer get() = runCatching { prefs.getBoolean("no_server", false) }.getOrDefault(false)
    fun setNoServer(on: Boolean) {
        if (on) {
            Focus.id?.takeIf { it != ID }?.let { prefs.edit().putString("back_to", it).apply() }
            enable()
        } else {
            val back = prefs.getString("back_to", null)?.takeIf { Repo.server(it) != null } ?: Repo.servers.value.firstOrNull { it.id != ID }?.id
            Focus.id = back
        }
        prefs.edit().putBoolean("no_server", on).apply()
        runCatching { PhoneWatch.schedule(Repo.app, on) }   // 2026-12-13: new chapters / episodes while serverless
    }

    /** Paths a real server's caller may hand over to the phone when the server does not answer. */
    fun fallback(method: String, path: String): Boolean = method.equals("GET", true) && FALLBACK.any { path.startsWith(it) }
    private val FALLBACK = listOf("/v1/manga/search", "/v1/popular/manga", "/v1/foryou?kind=manga", "/v1/arr/popular?kind=anime")
    private val DETAIL_RE = Regex("^/v1/manga/([^/?]+)/(details|chapters|cover)")

    /** True for calls that always belong to the phone, whatever server is asked: pages of a MangaDex chapter. */
    fun always(path: String): Boolean = path.contains("/manga/mdx%3A") || path.contains("/manga/mdx:")

    fun fallbackDetail(method: String, path: String): Boolean = method.equals("GET", true) && DETAIL_RE.containsMatchIn(path)
        && !path.contains("%3A") && !path.contains(":")          // other catalogs' ids (source:id) need the server

    // ------------------------------------------------------------------------------------------- JSON calls

    suspend fun call(method: String, path: String, body: JSONObject?, waitMs: Int = 0): JSONObject? = withContext(Dispatchers.IO) {
        val p = path.substringBefore('?')
        val q = query(path)
        val get = method.equals("GET", true)
        when {
            p == "/v1/sync" -> {                       // the long poll: wait like a server would, then a small overview
                // 2026-12-09 (owner: "the phone-only server mode didn't work" - Home showed "This phone · Connecting ·
                // Looking for it…"): the FIRST call (no cursor yet) used to wait 20-55 s too, and the card shows
                // "Looking for it" until a first answer. Answer at once without a cursor, like the real server does.
                if (!q["e"].isNullOrBlank()) delay(((q["wait"]?.toIntOrNull() ?: 30) * 1000L).coerceIn(5_000L, 55_000L))
                overview().put("e", "phone").put("s", 1)
            }
            p == "/v1/health" || p == "/lan/hello" -> JSONObject().put("ok", true).put("phone_only", true)
            get && p == "/v1/manga/search" -> JSONObject().put("results", JSONArray(PhoneManga.search(q["q"].orEmpty(), 20)))
            get && (p == "/v1/popular/manga" || (p == "/v1/foryou" && q["kind"] == "manga") || p == "/v1/manga/recommend") ->
                JSONObject().put("items", JSONArray(PhoneManga.popular()))
            get && p == "/v1/arr/popular" && q["kind"] == "anime" -> JSONObject().put("items", JSONArray(PhoneAnime.trending()))
            get && p == "/v1/foryou" && (q["kind"] == "anime" || q["kind"] == "anime_new") -> JSONObject().put("items", JSONArray(PhoneAnime.trending()))
            get && p == "/v1/manga" -> mangaState()
            // 2026-12-08: the anime list copied from the server before going serverless (snapshotFrom)
            // 2026-12-13 (owner: "I can't turn on anime in the phone server - there is no manager"): the phone is its own
            // manager, and answers the anime / download calls a server answers (AniList catalogue, phone torrent engine).
            get && p == "/v1/manager/state" -> JSONObject().put("is_manager", true).put("phone_only", true)
            !get && p == "/v1/manga/check" -> startCheck("")
            !get && Regex("^/v1/manga/[^/]+/check$").matches(p) -> {
                val mid = android.net.Uri.decode(p.removePrefix("/v1/manga/").removeSuffix("/check"))
                startCheck(follows()[mid]?.optString("title") ?: mid)
            }
            get && p.startsWith("/v1/manga/check/") -> checkJobs[p.substringAfterLast('/')]?.let(::snapshot)
                ?: JSONObject().put("done", true).put("running", false).put("text", "That check is over.")
            get && p == "/v1/arr/sonarr/lookup" -> JSONObject().put("items", JSONArray(PhoneAnime.search(q["q"].orEmpty())))
            !get && p == "/v1/arr/sonarr/add" -> {
                val a = PhoneAnime.byId(body?.optInt("id") ?: 0) ?: throw IOException("AniList doesn't know that series")
                val m = readMap("anime")
                m[a.optString("title")] = a.put("tags", JSONArray().put("anime")).put("monitored", true).put("added_on_phone", true)
                writeMap("anime", m)
                JSONObject().put("ok", true).put("title", a.optString("title"))
            }
            !get && p == "/v1/anime/remove" -> {
                val id = body?.optInt("id") ?: 0
                val m = readMap("anime"); val gone = m.entries.firstOrNull { it.value.optInt("id") == id }?.key
                gone?.let { m.remove(it); writeMap("anime", m) }
                JSONObject().put("ok", gone != null).put("title", gone.orEmpty())
            }
            // 2026-12-17 (phone-only pick 3): episodes of your anime that aired in the last 14 days, from AniList
            get && p == "/v1/anime/new" -> JSONObject().put("mine", JSONArray(PhoneAnime.newEpisodes(readMap("anime").values.map { it.optInt("anilist", it.optInt("id")) })))
                .put("airing", JSONArray()).put("phone_only", true)
            get && p == "/v1/media/split" -> JSONObject().put("anime", JSONArray(readMap("anime").keys.toList())).put("series", JSONArray())
            get && p == "/v1/arr/prowlarr/search" -> {
                val kind = when (q["kind"]) { "anime" -> "anime"; "movies" -> "films"; "tv" -> "series"; "books", "audiobooks" -> "all"; else -> "all" }
                val hits = PhoneTorrents.search(q["q"].orEmpty(), kind)
                val token = java.util.UUID.randomUUID().toString()
                animeTorrentFound[token] = hits
                JSONObject().put("token", token).put("items", JSONArray(hits.take(40).mapIndexed { i, h ->
                    JSONObject().put("n", i).put("title", h.name).put("indexer", h.source).put("seeders", h.seeders)
                        .put("size", if (h.size > 0) bytesLabel(h.size) else "")
                }))
            }
            !get && p == "/v1/arr/prowlarr/grab" -> {
                val h = animeTorrentFound[body?.optString("token").orEmpty()]?.getOrNull(body?.optInt("n", -1) ?: -1)
                    ?: throw IOException("That search has expired - search again")
                val kind = when (body?.optString("kind")) { "anime" -> "anime"; "movies" -> "films"; "tv" -> "series"; else -> "" }
                PhoneTorrents.addMagnet(Repo.app, h.magnet, kind)
                JSONObject().put("ok", true).put("message", "Downloading on this phone: ${h.name}")
            }
            get && p == "/v1/anime" -> JSONObject().put("connected", true).put("items", JSONArray(readMap("anime").values.sortedBy { it.optString("title") }))
                .put("queue", JSONArray()).put("recent", JSONArray()).put("paused", true)
                .put("note", "Your anime list as it was on the server (${snapshotLabel()}). New episodes download when the server is back.")
            // 2026-12-09: the chapters kept on this phone (from any server) are the phone-only library
            get && p == "/v1/manga/library" -> offlineMangaLibrary(Repo.app, ID).put("phone_only", true)
            get && p == "/v1/manga/likes" -> JSONObject().put("items", JSONArray(likes().values.sortedByDescending { it.optLong("added") }))
            !get && p == "/v1/manga/likes" -> JSONObject().put("saved", likeAdd(body ?: JSONObject()))
            !get && p == "/v1/manga/likes/status" -> {
                val k = body?.optString("key").orEmpty()
                val all = likes(); all[k]?.put("status", body?.optString("status")); saveLikes(all)
                JSONObject().put("saved", all[k] ?: JSONObject())
            }
            !get && p == "/v1/manga/likes/remove" -> {
                val all = likes(); val gone = all.remove(body?.optString("key").orEmpty()) != null; saveLikes(all)
                JSONObject().put("ok", true).put("removed", gone)
            }
            !get && p == "/v1/manga/follow" -> {
                val mid = body?.optString("id").orEmpty()
                val f = follows(); f[mid] = JSONObject().put("id", mid).put("title", body?.optString("title")).put("cover", body?.optString("cover"))
                    .put("status", "to_read").put("added", System.currentTimeMillis() / 1000); saveFollows(f)
                JSONObject().put("ok", true).put("phone_only", true)
            }
            !get && p == "/v1/manga/status" -> {
                val f = follows(); f[body?.optString("id").orEmpty()]?.put("status", body?.optString("status")); saveFollows(f)
                JSONObject().put("ok", true)
            }
            !get && (p == "/v1/manga/unfollow" || p == "/v1/manga/remove") -> {
                val f = follows(); f.remove(body?.optString("id").orEmpty()); saveFollows(f); JSONObject().put("ok", true)
            }
            get && p == "/v1/manga/settings" -> JSONObject().put("mature", PhoneManga.mature).put("language", "en").put("enabled", PhoneWatch.mangaOn(Repo.app))
            !get && p == "/v1/manga/settings" -> {
                if (body?.has("mature") == true) PhoneManga.mature = body.optBoolean("mature")
                if (body?.has("enabled") == true) PhoneWatch.setMangaOn(Repo.app, body.optBoolean("enabled"))   // auto-save new chapters
                JSONObject().put("mature", PhoneManga.mature).put("enabled", PhoneWatch.mangaOn(Repo.app))
            }
            get && DETAIL_RE.containsMatchIn(p) -> {
                val m = DETAIL_RE.find(p)!!
                val mid = android.net.Uri.decode(m.groupValues[1])
                when (m.groupValues[2]) {
                    "details" -> PhoneManga.details(mid)
                    "chapters" -> JSONObject().put("chapters", JSONArray(PhoneManga.chapterRows(mid)))
                        .put("note", "").put("phone_only", true)
                    else -> null
                }
            }
            get && always(p) && p.endsWith("/pages") -> {
                val iid = android.net.Uri.decode(p.removePrefix("/v1/library/manga/").removeSuffix("/pages"))
                JSONObject().put("count", PhoneManga.pageUrls(iid).size)
            }
            else -> null
        }
    }

    /** Raw bytes: a cover, or one page of a MangaDex chapter. Throws like a server that has no such file. */
    suspend fun bytes(path: String): ByteArray = withContext(Dispatchers.IO) {
        val p = path.substringBefore('?')
        DETAIL_RE.find(p)?.takeIf { it.groupValues[2] == "cover" }?.let { m ->
            return@withContext PhoneManga.coverBytes(android.net.Uri.decode(m.groupValues[1])) ?: throw IOException("no cover")
        }
        Regex("^/v1/library/manga/([^/]+)/page/(\\d+)$").find(p)?.let { m ->
            val iid = android.net.Uri.decode(m.groupValues[1])
            return@withContext PhoneManga.page(iid, m.groupValues[2].toInt())
        }
        throw IOException("This needs your Homelab server")
    }

    private fun query(path: String): Map<String, String> =
        path.substringAfter('?', "").split('&').filter { it.contains('=') }.associate {
            android.net.Uri.decode(it.substringBefore('=')) to android.net.Uri.decode(it.substringAfter('='))
        }

    private fun overview() = JSONObject().put("n", "This phone").put("phone_only", true)
        .put("h", JSONObject().put("cpu", 0).put("mem", 0).put("disks", JSONArray()))

    // ------------------------------------------------------------------------------------------- phone's own shelf

    private fun readMap(key: String): MutableMap<String, JSONObject> {
        val o = runCatching { JSONObject(prefs.getString(key, "{}") ?: "{}") }.getOrDefault(JSONObject())
        return o.keys().asSequence().associateWith { o.getJSONObject(it) }.toMutableMap()
    }
    private fun writeMap(key: String, m: Map<String, JSONObject>) {
        val o = JSONObject(); m.forEach { (k, v) -> o.put(k, v) }
        prefs.edit().putString(key, o.toString()).apply()
    }
    fun likes() = readMap("likes")
    private fun saveLikes(m: Map<String, JSONObject>) = writeMap("likes", m)
    fun follows() = readMap("follows")
    /** The anime list copied from the server (snapshotFrom), title -> row; PhoneWatch looks for new episodes of these. */
    fun animeList(): Map<String, JSONObject> = readMap("anime")
    private fun saveFollows(m: Map<String, JSONObject>) = writeMap("follows", m)

    private fun likeAdd(b: JSONObject): JSONObject {
        val mid = b.optString("id")
        val key = if (mid.contains(':')) mid else "mangadex:$mid"
        val all = likes()
        val row = JSONObject().put("id", mid.substringAfter(':', mid)).put("source", key.substringBefore(':'))
            .put("title", b.optString("title")).put("cover", b.optString("cover")).put("url", b.optString("url"))
            .put("status", b.optString("status").ifBlank { "liked" }).put("note", "")
            .put("added", all[key]?.optLong("added") ?: (System.currentTimeMillis() / 1000)).put("key", key)
        all[key] = row; saveLikes(all)
        return row
    }

    // ------------------------------------------------------------------------------------------- snapshot from a server
    /**
     * 2026-12-17 (phone-only pick 5): the other way round - what was followed while on "This phone" goes to the server:
     * manga follows and likes, and each anime (looked up by title in the server's Sonarr). Already there = skipped.
     */
    suspend fun handTo(server: String, progress: (String) -> Unit = {}): String = withContext(Dispatchers.IO) {
        val st = Repo.mangaState(server) ?: error("The server did not answer - connect to it first")
        val have = st.optJSONArray("following").objects().map { it.optString("id") }.toSet()
        var manga = 0; var likesN = 0; var anime = 0; val failed = ArrayList<String>()
        follows().values.filter { it.optString("id") !in have }.forEach { f ->
            progress("Following ${f.optString("title")} on the server…")
            runCatching { Repo.mangaFollow(server, f.optString("id"), f.optString("title"), f.optString("cover")) }
                .onSuccess { manga++ }.onFailure { failed += f.optString("title") }
        }
        val liked = runCatching { Repo.mangaLikes(server)?.optJSONArray("items").objects().map { it.optString("id") }.toSet() }.getOrDefault(emptySet())
        likes().values.filter { it.optString("id") !in liked }.forEach { l ->
            runCatching { Repo.mangaLikeAdd(server, l.optString("id"), l.optString("title"), l.optString("cover"), l.optString("url"), l.optString("status", "liked")) }
                .onSuccess { likesN++ }
        }
        val owned = runCatching { Repo.animeHome(server)?.optJSONArray("items").objects().map { it.optString("title").lowercase() }.toSet() }.getOrDefault(emptySet())
        animeList().values.filter { it.optString("title").lowercase() !in owned }.forEach { a ->
            progress("Adding ${a.optString("title")} to the server's anime…")
            val hit = runCatching { Repo.animeLookup(server, a.optString("title"))?.optJSONArray("items").objects().firstOrNull() }.getOrNull()
            val tvdb = hit?.optInt("tvdbId") ?: 0
            if (tvdb > 0) runCatching { Repo.animeAdd(server, tvdb) }.onSuccess { anime++ }.onFailure { failed += a.optString("title") }
            else failed += a.optString("title")
        }
        buildString {
            append("Handed over: $manga manga, $likesN liked, $anime anime.")
            if (failed.isNotEmpty()) append(" Not found on the server: " + failed.take(5).joinToString(", ") + if (failed.size > 5) "…" else "")
        }
    }

    /**
     * 2026-12-08 (owner: "a button in Settings so when I turn on no-server mode, I can first copy all the manga and anime on
     * the server and my progress in them, so I can keep looking for new releases and read correctly, or download later
     * episodes again. No files, just progress and lists."). Copies into "This phone":
     *  - every followed manga (MangaDex ones keep working: new chapters, reading online) with its status and the last chapter
     *    read (`last_read`, from the server's chapters this phone or the server marked read);
     *  - the Liked / Want to read shelf;
     *  - the reading places (books state) so books and chapters open where you stopped;
     *  - the anime list with, per series, the next episode to watch (from Jellyfin) - shown on Anime while serverless.
     * Run again any time; it replaces the copy. Nothing goes to the internet.
     */
    suspend fun snapshotFrom(server: String, progress: (String) -> Unit = {}): String = withContext(Dispatchers.IO) {
        progress("Copying your manga…")
        val st = Repo.mangaState(server) ?: error("The server did not answer - connect to it first")
        val lib = runCatching { Repo.mangaLibrary(server) }.getOrNull()
        val places = BookState(server).also { runCatching { it.load() } }
        val lastRead = HashMap<String, Double>()
        lib?.optJSONArray("series").objects().forEach { s ->
            val mid = s.optString("mid").ifBlank { s.optString("id") }
            s.optJSONArray("items").objects().forEach { c ->
                val iid = c.optString("iid"); val n = c.optString("chapter").toDoubleOrNull() ?: return@forEach
                if (iid.isNotBlank() && places.isRead(iid) && n > (lastRead[mid] ?: -1.0)) lastRead[mid] = n
            }
        }
        val f = follows()
        val now = System.currentTimeMillis() / 1000
        st.optJSONArray("following").objects().forEach { m ->
            val mid = m.optString("id").ifBlank { return@forEach }
            f[mid] = JSONObject().put("id", mid).put("title", m.optString("title")).put("cover", m.optString("cover"))
                .put("status", m.optString("status").ifBlank { "to_read" }).put("added", f[mid]?.optLong("added") ?: now)
                .put("source", if (mid.contains(':')) mid.substringBefore(':') else "mangadex")
                .apply { lastRead[mid]?.let { put("last_read", it) } }
        }
        saveFollows(f)
        progress("Copying your liked shelf…")
        runCatching { Repo.mangaLikes(server)?.optJSONArray("items").objects() }.getOrNull()?.let { rows ->
            val all = likes(); rows.forEach { r -> val k = r.optString("key").ifBlank { return@forEach }; all[k] = r }; saveLikes(all) }
        progress("Copying your reading places…")
        runCatching {
            val sp = Repo.app.getSharedPreferences("books_state", android.content.Context.MODE_PRIVATE)
            sp.edit().putString(ID.take(8), places.root.toString()).apply()
        }
        progress("Copying your anime list…")
        var animeN = 0
        runCatching { Repo.animeHome(server) }.getOrNull()?.takeIf { it.optBoolean("_away") != true }?.optJSONArray("items").objects().let { items ->
            val out = HashMap<String, JSONObject>()
            items.forEach { a ->
                val title = a.optString("title").ifBlank { return@forEach }
                val row = JSONObject(a.toString()).put("snapshot", true)
                runCatching {
                    val sid = Repo.jfItems(server, "", title, "Series", 0, "SortName", limit = 3)?.optJSONArray("items").objects()
                        .firstOrNull { it.optString("name").equals(title, true) }?.optString("id")
                    if (sid != null) {
                        val eps = Repo.jfItems(server, sid, "", "Episode", 0, "SortName", limit = 500)?.optJSONArray("items").objects()
                            .sortedWith(compareBy({ it.optInt("season") }, { it.optInt("episode") }))
                        row.put("watched", eps.count { it.optBoolean("played") }).put("episodes", eps.size)
                        eps.firstOrNull { !it.optBoolean("played") }?.let { n -> row.put("next", "S${n.optInt("season")}E${n.optInt("episode")} · ${n.optString("name")}") }
                    }
                }
                out[title] = row; animeN++
            }
            if (out.isNotEmpty()) writeMap("anime", out)
        }
        prefs.edit().putLong("snapshot_at", System.currentTimeMillis()).putString("snapshot_from", Repo.server(server)?.name.orEmpty()).apply()
        "Copied ${st.optJSONArray("following")?.length() ?: 0} manga (with where you are in each), your liked shelf, reading places and $animeN anime to this phone."
    }

    fun snapshotLabel(): String {
        val at = prefs.getLong("snapshot_at", 0L)
        return if (at == 0L) "no copy yet" else "copied " + java.text.SimpleDateFormat("d MMM HH:mm", java.util.Locale.getDefault()).format(java.util.Date(at))
    }

    private fun mangaState(): JSONObject = JSONObject()
        .put("following", JSONArray(follows().values.sortedByDescending { it.optLong("added") }))
        .put("recent", JSONArray(recentRows())).put("directory", "this phone").put("phone_only", true)
        .put("settings", JSONObject().put("mature", PhoneManga.mature).put("enabled", PhoneWatch.mangaOn(Repo.app)))
        .put("last_check", PhoneWatch.lastRun(Repo.app) / 1000)

    // 2026-12-13 (owner: "the check for new chapters and unread from the server isn't working through the phone"): the New
    // tab of "This phone" = chapters PhoneWatch.checkManga found (30 days), keyed by series + chapter.
    fun followRows(): List<JSONObject> = follows().values.toList()
    fun recentRows(): List<JSONObject> {
        val cut = System.currentTimeMillis() / 1000 - 30 * 86_400L
        return readMap("recent").values.filter { it.optLong("at") > cut }.sortedByDescending { it.optLong("at") }
    }
    fun addRecent(rows: List<JSONObject>) {
        val m = readMap("recent")
        rows.forEach { r -> m.putIfAbsent(r.optString("mid") + "|" + r.optString("chapter"), r) }
        val cut = System.currentTimeMillis() / 1000 - 30 * 86_400L
        writeMap("recent", m.filterValues { it.optLong("at") > cut })
    }

    /** Manga "Check now" jobs (the server runs checks as jobs too; the screen polls /v1/manga/check/{job}). */
    private val checkJobs = ConcurrentHashMap<String, JSONObject>()
    private val jobScope = kotlinx.coroutines.CoroutineScope(kotlinx.coroutines.SupervisorJob() + Dispatchers.IO)
    private fun startCheck(only: String): JSONObject {
        val jid = java.util.UUID.randomUUID().toString().take(12)
        val job = JSONObject().put("job", jid).put("running", true).put("done", false).put("text", "Checking…")
        checkJobs[jid] = job
        jobScope.launch {
            val r = runCatching { PhoneWatch.checkManga(Repo.app, PhoneWatch.mangaOn(Repo.app), only) { t -> synchronized(job) { job.put("text", t) } } }
            synchronized(job) {
                r.onSuccess { o -> job.put("checked", o.optInt("checked")).put("new", o.optInt("new")).put("text", o.optString("summary")) }
                    .onFailure { job.put("error", it.message ?: "check failed") }
                job.put("running", false).put("done", true)
            }
        }
        return snapshot(job)
    }
    /** The check writes into its job while the screen asks for it. */
    private fun snapshot(job: JSONObject) = synchronized(job) { JSONObject(job.toString()) }

    /** Anime the phone follows (from the server copy, plus ones added here) - its own Sonarr. */
    private val animeTorrentFound = ConcurrentHashMap<String, List<PhoneTorrents.Hit>>()

    // ------------------------------------------------------------------------------------------- download to phone

    /** Save one MangaDex chapter on the phone as a .cbz, kept with the phone's other offline chapters. */
    suspend fun keepChapter(ctx: Context, server: String, iid: String, title: String, series: String,
                            progress: (Float) -> Unit = {}) = withContext(Dispatchers.IO) {
        val urls = PhoneManga.pageUrls(iid)
        if (urls.isEmpty()) throw IOException("This chapter has no pages on MangaDex")
        val tmp = File(ctx.cacheDir, "mdx-" + iid.hashCode().toUInt().toString(16) + ".cbz")
        ZipOutputStream(tmp.outputStream()).use { zip ->
            urls.forEachIndexed { i, _ ->
                val b = PhoneManga.page(iid, i)
                zip.putNextEntry(ZipEntry("%03d.jpg".format(i + 1))); zip.write(b); zip.closeEntry()
                progress((i + 1f) / urls.size)
            }
        }
        OfflineBooks.download(ctx, server, LibItem(iid, title, series, "cbz", tmp.length(), System.currentTimeMillis() / 1000),
            from = tmp, kind = "manga")
    }
}

/** MangaDex, asked straight from the phone (public API, no account). */
object PhoneManga {
    private const val API = "https://api.mangadex.org"
    private const val UA = "HomelabPhone/1.0"
    private val prefs get() = Repo.app.getSharedPreferences("phoneonly", Context.MODE_PRIVATE)

    /** 2026-12-06 (owner): show 18+ series and skip warning pages; can be turned off in Manga settings. */
    var mature: Boolean
        get() = runCatching { prefs.getBoolean("mature", true) }.getOrDefault(true)
        set(v) { prefs.edit().putBoolean("mature", v).apply() }
    var dataSaver: Boolean
        get() = runCatching { prefs.getBoolean("data_saver", true) }.getOrDefault(true)
        set(v) { prefs.edit().putBoolean("data_saver", v).apply() }

    private fun ratings() = if (mature) listOf("safe", "suggestive", "erotica") else listOf("safe", "suggestive")

    private fun get(path: String, params: List<Pair<String, String>> = emptyList(), timeoutMs: Int = 15_000): JSONObject {
        val url = API + path + if (params.isEmpty()) "" else "?" + params.joinToString("&") { (k, v) ->
            android.net.Uri.encode(k) + "=" + android.net.Uri.encode(v) }
        val req = Request.Builder().url(url).header("User-Agent", UA).header("Accept", "application/json").build()
        Repo.api.clientFor(timeoutMs).newCall(req).execute().use { r ->
            if (!r.isSuccessful) throw IOException("MangaDex answered ${r.code}")
            return JSONObject(r.body?.string().orEmpty())
        }
    }

    private fun bytesOf(url: String, referer: String = ""): ByteArray {
        val b = Request.Builder().url(url).header("User-Agent", UA)
        if (referer.isNotBlank()) b.header("Referer", referer)
        Repo.api.clientFor(30_000).newCall(b.build()).execute().use { r ->
            if (!r.isSuccessful) throw IOException("Image answered ${r.code}")
            return r.body?.bytes() ?: throw IOException("Empty image")
        }
    }

    /** MangaDex sends null for what it doesn't know, and optString makes the word "null" of it. */
    private fun JSONObject.text(key: String) = if (isNull(key)) "" else optString(key)

    private fun title(m: JSONObject): String {
        val a = m.optJSONObject("attributes") ?: return ""
        val t = a.optJSONObject("title")
        t?.optString("en")?.takeIf { it.isNotBlank() }?.let { return it }
        a.optJSONArray("altTitles").objects().firstNotNullOfOrNull { it.optString("en").takeIf { s -> s.isNotBlank() } }?.let { return it }
        return t?.keys()?.asSequence()?.map { t.optString(it) }?.firstOrNull { it.isNotBlank() }.orEmpty()
    }

    /** 2026-12-22 (owner: "the Japanese name at the top and the English name under it, like MangaDex"): the two names to
     *  show. Only for showing: `title` stays what follows, folders and matching use. */
    internal fun shownNames(m: JSONObject): Pair<String, String> {
        val a = m.optJSONObject("attributes") ?: return "" to ""
        val t = a.optJSONObject("title")
        val orig = a.optString("originalLanguage").ifBlank { "ja" }
        val alts = a.optJSONArray("altTitles").objects()
        fun alt(lang: String) = alts.map { it.optString(lang) }.filter { it.isNotBlank() }
        fun same(x: String, y: String) = x.lowercase().filter { it.isLetterOrDigit() } == y.lowercase().filter { it.isLetterOrDigit() }
        val main = listOf("$orig-ro", "en", orig).firstNotNullOfOrNull { t?.optString(it)?.takeIf { s -> s.isNotBlank() } }
            ?: t?.keys()?.asSequence()?.map { t.optString(it) }?.firstOrNull { it.isNotBlank() }.orEmpty()
        val english = alt("en")
        val romaji = alt("$orig-ro").firstOrNull { !same(it, main) }
        // MangaDex files the main name under "en" whether it is English or romaji; it is English when "en" repeats it
        val mainIsEnglish = t?.optString("$orig-ro").isNullOrBlank() && english.any { same(it, main) }
        return if (mainIsEnglish && romaji != null) romaji to main
        else main to english.firstOrNull { !same(it, main) }.orEmpty()
    }

    private fun cover(m: JSONObject): String {
        val mid = m.optString("id")
        val fn = m.optJSONArray("relationships").objects().firstOrNull { it.optString("type") == "cover_art" }
            ?.optJSONObject("attributes")?.optString("fileName").orEmpty()
        return if (fn.isBlank()) "" else "https://uploads.mangadex.org/covers/$mid/$fn.256.jpg"
    }

    private val covers = ConcurrentHashMap<String, String>()

    private fun row(m: JSONObject): JSONObject {
        val a = m.optJSONObject("attributes") ?: JSONObject()
        val c = cover(m)
        if (c.isNotBlank()) covers[m.optString("id")] = c
        return JSONObject().put("id", m.optString("id")).put("source", "mangadex").put("title", title(m)).put("cover", c)
            .put("title_top", shownNames(m).first).put("title_sub", shownNames(m).second)
            .put("year", a.opt("year")?.takeIf { it != JSONObject.NULL }?.toString().orEmpty())
            .put("status", a.text("status")).put("chapters", a.text("lastChapter"))
            .put("synopsis", a.optJSONObject("description")?.optString("en").orEmpty().take(400))
            // 2026-12-17 (owner: "it gives 2 results for the manga"): every other name of the series, so a site that
            // lists it under its Japanese name joins the same search result
            .put("names", JSONArray((a.optJSONObject("title")?.let { t -> t.keys().asSequence().map { t.optString(it) }.toList() }.orEmpty() +
                a.optJSONArray("altTitles").objects().flatMap { o -> o.keys().asSequence().map { o.optString(it) }.toList() })
                .filter { it.isNotBlank() }.distinct().take(20)))
    }

    private val searchCache = ConcurrentHashMap<String, Pair<Long, List<JSONObject>>>()

    suspend fun search(q: String, limit: Int = 20): List<JSONObject> = withContext(Dispatchers.IO) {
        val term = q.trim().replace(Regex("\\s+"), " ").take(100)
        if (term.length < 2) return@withContext emptyList()
        val key = "$term|$mature"
        searchCache[key]?.let { (at, rows) -> if (System.currentTimeMillis() - at < 15 * 60_000) return@withContext rows }
        val params = mutableListOf("title" to term, "limit" to limit.coerceIn(1, 30).toString(), "includes[]" to "cover_art",
            "order[relevance]" to "desc", "availableTranslatedLanguage[]" to "en")
        ratings().forEach { params += "contentRating[]" to it }
        val rows = get("/manga", params).optJSONArray("data").objects().map(::row).filter { it.optString("title").isNotBlank() }
        searchCache[key] = System.currentTimeMillis() to rows
        rows
    }

    suspend fun popular(): List<JSONObject> = withContext(Dispatchers.IO) {
        searchCache["#popular|$mature"]?.let { (at, rows) -> if (System.currentTimeMillis() - at < 60 * 60_000) return@withContext rows }
        val params = mutableListOf("limit" to "24", "includes[]" to "cover_art", "order[followedCount]" to "desc",
            "availableTranslatedLanguage[]" to "en", "hasAvailableChapters" to "true")
        ratings().forEach { params += "contentRating[]" to it }
        val rows = get("/manga", params).optJSONArray("data").objects().map(::row)
        searchCache["#popular|$mature"] = System.currentTimeMillis() to rows
        rows
    }

    private fun tagNames(a: JSONObject, genre: Boolean): List<String> = a.optJSONArray("tags").objects().mapNotNull { it.optJSONObject("attributes") }
        .filter { (it.optString("group") == "genre") == genre }.mapNotNull { it.optJSONObject("name")?.optString("en")?.takeIf { n -> n.isNotBlank() } }

    suspend fun details(mid: String): JSONObject = coroutineScope {
        val main = async(Dispatchers.IO) { get("/manga/$mid", listOf("includes[]" to "cover_art", "includes[]" to "author", "includes[]" to "artist")) }
        val stats = async(Dispatchers.IO) { runCatching { get("/statistics/manga/$mid").optJSONObject("statistics")?.optJSONObject(mid) }.getOrNull() }
        val m = main.await().optJSONObject("data") ?: throw IOException("MangaDex has no such series")
        val r = row(m)
        val a = m.optJSONObject("attributes") ?: JSONObject()
        val s = stats.await()
        r.put("cover", r.optString("cover").replace(".256.jpg", ".512.jpg"))
            .put("tags", JSONArray(a.optJSONArray("tags").objects().mapNotNull { it.optJSONObject("attributes")?.optJSONObject("name")?.optString("en") }.take(12)))
            .put("genres", JSONArray(tagNames(a, true))).put("themes", JSONArray(tagNames(a, false)))   // 2026-12-23: the Atsu-like page
            .put("type", mapOf("ja" to "Manga", "ko" to "Manhwa", "zh" to "Manhua", "zh-hk" to "Manhua")[a.optString("originalLanguage")] ?: "Comic")
            .put("author", m.optJSONArray("relationships").objects().filter { it.optString("type") in setOf("author", "artist") }
                .mapNotNull { it.optJSONObject("attributes")?.optString("name") }.distinct().joinToString(", ").take(160))
            .put("rating", s?.optJSONObject("rating")?.optDouble("average", 0.0)?.takeIf { !it.isNaN() } ?: 0.0)
            .put("follows", s?.optInt("follows") ?: 0)
            .put("alt", JSONArray(a.optJSONArray("altTitles").objects().flatMap { o -> o.keys().asSequence().map { o.optString(it) }.toList() }.take(6)))
            .put("phone_only", true)
    }

    /** English chapters, newest first, shaped like the server's rows; `iid` = mdx:<chapter> so the reader can open them. */
    suspend fun chapterRows(mid: String): List<JSONObject> = withContext(Dispatchers.IO) {
        val out = ArrayList<JSONObject>()
        var offset = 0
        while (offset < 2000) {
            val params = mutableListOf("translatedLanguage[]" to "en", "order[chapter]" to "desc", "limit" to "500",
                "offset" to "$offset", "includeExternalUrl" to "0")
            ratings().forEach { params += "contentRating[]" to it }
            val page = get("/manga/$mid/feed", params, 20_000)
            val data = page.optJSONArray("data").objects()
            val seen = out.map { it.optString("chapter") }.toHashSet()
            for (c in data) {
                val a = c.optJSONObject("attributes") ?: continue
                if (a.optInt("pages") <= 0) continue
                val num = a.text("chapter")
                if (num.isNotBlank() && !seen.add(num)) continue          // one scanlation per chapter number
                out += JSONObject().put("id", c.optString("id")).put("chapter", num).put("title", if (a.isNull("title")) "" else a.optString("title"))
                    .put("lang", "en").put("date", a.optString("publishAt").take(10)).put("pages", a.optInt("pages"))
                    .put("have", true).put("online", true).put("iid", PhoneOnly.MDX + c.optString("id")).put("mid", mid)
            }
            offset += 500
            if (offset >= page.optInt("total")) break
        }
        chapters[mid] = out
        out
    }
    /** The last chapter list fetched for a series (the reader uses it for next / previous). */
    val chapters = ConcurrentHashMap<String, List<JSONObject>>()
    fun seriesOf(iid: String): String? = chapters.entries.firstOrNull { (_, rows) -> rows.any { it.optString("iid") == iid } }?.key

    private val pageCache = ConcurrentHashMap<String, Pair<Long, List<String>>>()

    /** The at-home server's page addresses for a chapter (good for ~15 minutes). */
    fun pageUrls(iid: String): List<String> {
        val cid = iid.removePrefix(PhoneOnly.MDX)
        pageCache[cid]?.let { (at, urls) -> if (System.currentTimeMillis() - at < 10 * 60_000) return urls }
        val r = get("/at-home/server/$cid")
        val base = r.optString("baseUrl").trimEnd('/')
        val ch = r.optJSONObject("chapter") ?: throw IOException("MangaDex has no pages for this chapter")
        val small = dataSaver && ch.optJSONArray("dataSaver").strings().isNotEmpty()
        val files = if (small) ch.optJSONArray("dataSaver").strings() else ch.optJSONArray("data").strings()
        val urls = files.map { "$base/${if (small) "data-saver" else "data"}/${ch.optString("hash")}/$it" }
        pageCache[cid] = System.currentTimeMillis() to urls
        return urls
    }

    fun page(iid: String, n: Int): ByteArray {
        val urls = pageUrls(iid)
        if (n !in urls.indices) throw IOException("No page ${n + 1}")
        return runCatching { bytesOf(urls[n]) }.getOrElse {
            pageCache.remove(iid.removePrefix(PhoneOnly.MDX))                  // the at-home node changed: ask again once
            bytesOf(pageUrls(iid)[n])
        }
    }

    fun coverBytes(mid: String): ByteArray? = runCatching {
        val url = covers[mid] ?: cover(get("/manga/$mid", listOf("includes[]" to "cover_art")).optJSONObject("data") ?: JSONObject())
        if (url.isBlank()) null else bytesOf(url)
    }.getOrNull()
}

/** Anime facts from AniList (public GraphQL, no account): what is airing / trending now. */
object PhoneAnime {
    private val cache = ConcurrentHashMap<String, Pair<Long, List<JSONObject>>>()

    private const val FIELDS = "id title { romaji english } seasonYear episodes status description(asHtml: false) coverImage { large } bannerImage genres"
    private val HTML_TAG = Regex("<[^>]+>")
    private fun gql(query: String, vars: JSONObject): JSONObject {
        val body = JSONObject().put("query", query).put("variables", vars).toString().toRequestBody("application/json".toMediaType())
        val req = Request.Builder().url("https://graphql.anilist.co").post(body).header("Accept", "application/json").build()
        return Repo.api.clientFor(15_000).newCall(req).execute().use { r ->
            if (!r.isSuccessful) throw IOException("AniList answered ${r.code}")
            JSONObject(r.body?.string().orEmpty()).optJSONObject("data") ?: JSONObject()
        }
    }
    /** One AniList series in the shape the Anime screens use (Sonarr-like rows; tvdbId carries the AniList id). */
    private fun asRow(m: JSONObject): JSONObject {
        val t = m.optJSONObject("title")
        val title = t?.optString("english")?.takeIf { it.isNotBlank() && it != "null" } ?: t?.optString("romaji").orEmpty()
        return JSONObject().put("id", m.optInt("id")).put("tvdbId", m.optInt("id")).put("anilist", m.optInt("id")).put("title", title)
            .put("year", m.optInt("seasonYear")).put("overview", m.optString("description").replace(HTML_TAG, "").take(600))
            .put("poster", m.optJSONObject("coverImage")?.optString("large").orEmpty()).put("fanart", m.optString("bannerImage").takeIf { it != "null" }.orEmpty())
            .put("genres", m.optJSONArray("genres") ?: JSONArray()).put("status", m.optString("status").lowercase())
            .put("episodes_total", m.optInt("episodes")).put("in_library", false)
    }
    /** 2026-12-13: "This phone"'s Sonarr lookup - AniList search. */
    suspend fun search(q: String): List<JSONObject> = withContext(Dispatchers.IO) {
        if (q.trim().length < 2) return@withContext emptyList()
        gql("query(${'$'}q: String) { Page(perPage: 20) { media(search: ${'$'}q, type: ANIME, isAdult: false) { $FIELDS } } }",
            JSONObject().put("q", q.trim())).optJSONObject("Page")?.optJSONArray("media").objects().map(::asRow)
    }
    suspend fun byId(id: Int): JSONObject? = withContext(Dispatchers.IO) {
        if (id <= 0) return@withContext null
        gql("query(${'$'}id: Int) { Media(id: ${'$'}id, type: ANIME) { $FIELDS } }", JSONObject().put("id", id)).optJSONObject("Media")?.let(::asRow)
    }

    /** Your anime's episodes that aired in the last 14 days (newest per series), in the server's "mine" shape. */
    suspend fun newEpisodes(ids: List<Int>): List<JSONObject> = withContext(Dispatchers.IO) {
        val want = ids.filter { it > 0 }.distinct().take(50)
        if (want.isEmpty()) return@withContext emptyList()
        val now = System.currentTimeMillis() / 1000
        val rows = gql("""query(${'$'}ids: [Int], ${'$'}from: Int, ${'$'}to: Int) { Page(perPage: 50) {
            airingSchedules(mediaId_in: ${'$'}ids, airingAt_greater: ${'$'}from, airingAt_lesser: ${'$'}to, sort: TIME_DESC) {
            episode airingAt media { id title { romaji english } coverImage { large } } } } }""",
            JSONObject().put("ids", JSONArray(want)).put("from", now - 14 * 86_400).put("to", now))
            .optJSONObject("Page")?.optJSONArray("airingSchedules").objects()
        val seen = HashSet<Int>()
        rows.mapNotNull { a ->
            val m = a.optJSONObject("media") ?: return@mapNotNull null
            if (!seen.add(m.optInt("id"))) return@mapNotNull null
            val t = m.optJSONObject("title")
            JSONObject().put("title", t?.optString("english")?.takeIf { it.isNotBlank() && it != "null" } ?: t?.optString("romaji"))
                .put("tvdb", m.optInt("id")).put("poster", m.optJSONObject("coverImage")?.optString("large").orEmpty())
                .put("season", 1).put("episode", a.optInt("episode"))
                .put("aired", java.time.Instant.ofEpochSecond(a.optLong("airingAt")).toString())
                .put("has_file", true).put("aired_only", true)
        }
    }

    suspend fun trending(): List<JSONObject> = withContext(Dispatchers.IO) {
        cache["t"]?.let { (at, rows) -> if (System.currentTimeMillis() - at < 60 * 60_000) return@withContext rows }
        val rows = gql("""query { Page(perPage: 24) { media(type: ANIME, sort: TRENDING_DESC, isAdult: false) {
            id title { romaji english } seasonYear description(asHtml: false) coverImage { large } genres } } }""", JSONObject()).optJSONObject("Page")?.optJSONArray("media").objects().map { m ->
            val t = m.optJSONObject("title")
            JSONObject().put("key", m.optInt("id")).put("title", t?.optString("english")?.takeIf { it.isNotBlank() && it != "null" } ?: t?.optString("romaji"))
                .put("year", m.optInt("seasonYear")).put("overview", m.optString("description").replace(HTML_TAG, "").take(400))
                .put("poster", m.optJSONObject("coverImage")?.optString("large").orEmpty()).put("genres", m.optJSONArray("genres") ?: JSONArray())
        }
        cache["t"] = System.currentTimeMillis() to rows
        rows
    }
}

/** Search through the phone (2026-12-06): MangaDex straight from the phone, the server's other catalogs alongside.
 *  An exact title from another catalog still comes first (MangaDex lacks some licensed series' chapters). */
suspend fun phoneFirstMangaSearch(id: String, q: String, serverExtras: suspend () -> List<JSONObject>?): List<JSONObject> = coroutineScope {
    val mine = async { runCatching { PhoneManga.search(q) }.getOrNull() }
    val extra = async { if (PhoneOnly.isPhone(id)) emptyList() else runCatching { serverExtras() }.getOrNull() }
    val (m, e) = listOf(mine, extra).awaitAll()
    if (m == null && e == null) throw IOException("Neither MangaDex nor your server answered — check the connection.")
    val norm = PhoneWatch::norm
    val qn = norm(q)
    val ext = e.orEmpty().filter { it.optString("id").contains(':') }           // the server's MangaDex rows are already in `m`
    val exact = ext.filter { norm(it.optString("title")) == qn }
    // 2026-12-17: one row per series even when the sites name it differently (MangaDex's other names count too)
    val seen = HashSet<String>()
    (exact + m.orEmpty() + (ext - exact.toSet())).filter { r ->
        val names = (listOf(r.optString("title")) + r.optJSONArray("names").let { a -> if (a == null) emptyList() else (0 until a.length()).map { a.optString(it) } })
            .map(norm).filter { it.length >= 3 }.ifEmpty { listOf(r.optString("id")) }
        names.none { it in seen }.also { seen += names }
    }
}
