package dev.homelab.phone

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.content.Context
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.NetworkType
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONArray
import org.json.JSONObject
import java.util.concurrent.TimeUnit

/**
 * 2026-12-13 (owner: "make sure the standalone phone mode works completely or almost completely like the server"): what the
 * server's followers do (manga.check_new, Sonarr), done by the phone while "This phone" mode is on. Every 6 h on Wi-Fi:
 *  - manga: each followed MangaDex series - new English chapters since the last look are saved on the phone (max 10 per
 *    series per run) with one notification;
 *  - anime (switch, off by default): AniList says how many episodes have aired; each new one is searched on the phone's
 *    torrent search and the best-seeded matching release starts on the phone's own engine (PhoneTorrents).
 * The first look at a series only records where it is - it never pulls a whole back catalogue by surprise.
 * Left to the server on purpose: other manga catalogues (they need the server's scrapers), films/series wanted lists,
 * transcoding, AI, photos, Docker/VMs and everything else that only makes sense on a computer.
 */
object PhoneWatch {
    private fun prefs(ctx: Context) = ctx.getSharedPreferences("phonewatch", Context.MODE_PRIVATE)
    fun mangaOn(ctx: Context) = prefs(ctx).getBoolean("manga_on", true)
    fun setMangaOn(ctx: Context, on: Boolean) = prefs(ctx).edit().putBoolean("manga_on", on).apply()
    fun animeOn(ctx: Context) = prefs(ctx).getBoolean("anime_on", false)
    fun setAnimeOn(ctx: Context, on: Boolean) = prefs(ctx).edit().putBoolean("anime_on", on).apply()
    fun lastRun(ctx: Context) = prefs(ctx).getLong("last_run", 0L)

    // one each: the episodes used to replace the chapters (and a finished upload, 4713, replaced both)
    private const val NOTE_MANGA = 4715
    private const val NOTE_ANIME = 4716

    private fun num(s: String) = s.toDoubleOrNull() ?: -1.0

    suspend fun run(ctx: Context): String = withContext(Dispatchers.IO) {
        val p = prefs(ctx)
        val lines = ArrayList<String>()
        val m = checkManga(ctx, save = mangaOn(ctx))
        if (m.optInt("new") > 0) {
            lines += m.optString("summary")
            if (mangaOn(ctx)) notify(ctx, NOTE_MANGA, "New manga chapters on your phone", m.optString("summary"))
        }
        if (animeOn(ctx)) {
            val started = ArrayList<String>()
            for ((title, row) in PhoneOnly.animeList()) {
                val aired = runCatching { aired(title) }.getOrNull() ?: continue
                val seen = p.getInt("ep_$title", -1)
                if (seen < 0) { p.edit().putInt("ep_$title", maxOf(aired, row.optInt("episodes"))).apply(); continue }
                for (ep in (seen + 1..aired).take(3)) {
                    val number = Regex("""(?<![0-9])0?$ep(?![0-9])""")
                    val hit = runCatching { PhoneTorrents.search("$title ${"%02d".format(ep)}", "anime") }.getOrNull().orEmpty()
                        .filter { number.containsMatchIn(it.name.replace(title, "", ignoreCase = true)) }
                        .sortedWith(compareByDescending<PhoneTorrents.Hit> { it.name.contains("1080") }.thenByDescending { it.seeders })
                        .firstOrNull { it.seeders > 0 } ?: break
                    if (runCatching { PhoneTorrents.addMagnet(ctx, hit.magnet, "anime") }.isFailure) break
                    started += "$title episode $ep"
                    p.edit().putInt("ep_$title", ep).apply()
                }
            }
            if (started.isNotEmpty()) { notify(ctx, NOTE_ANIME, "New episodes downloading on your phone", started.joinToString("\n")); lines += started }
        }
        p.edit().putLong("last_run", System.currentTimeMillis()).apply()
        if (lines.isEmpty()) "Nothing new." else lines.joinToString("; ")
    }

    // ---------------------------------------------------------------------------------- manga (2026-12-13)
    // Owner: "add a check for new chapters for downloaded mangas" + "the check for new chapters and unread from the server
    // isn't working through the phone". Every series with chapters ON THIS PHONE (from any server) plus the phone's own
    // follows. MangaDex is the phone's catalogue: a series keeps its own MangaDex id when it has one, else the phone finds it
    // by title (exact or containing match only - never a guess) and remembers it. New chapters go to the New tab
    // (PhoneOnly "recent") and, with [save], onto the phone into the same series tile (max 10 per series per check).

    // letters of every script: a Japanese title used to become "", and "" matched whatever the search found first
    private val NOT_WORD = Regex("[^\\p{L}\\p{N}]+")
    internal fun norm(t: String) = t.lowercase().replace(NOT_WORD, " ").trim()
    private val MANGADEX_ID = Regex("^[0-9a-f]{8}-[0-9a-f]{4}-")
    private val CH = Regex("""Ch\.? ?([0-9]+(?:\.[0-9]+)?)""", RegexOption.IGNORE_CASE)

    private suspend fun mangadexId(ctx: Context, title: String, knownId: String): String? {
        if (MANGADEX_ID.containsMatchIn(knownId)) return knownId
        val p = prefs(ctx)
        val key = "mdx_" + norm(title)
        p.getString(key, null)?.let { cached ->
            val at = p.getLong(key + "_at", 0L)
            if (cached.isNotBlank() || System.currentTimeMillis() - at < 7 * 86_400_000L) return cached.ifBlank { null }
        }
        val want = norm(title)
        val hit = runCatching { PhoneManga.search(title, 8) }.getOrDefault(emptyList()).firstOrNull { r ->
            val t = norm(r.optString("title")); t.isNotBlank() && (t == want || t.contains(want) || want.contains(t))
        }?.optString("id").orEmpty()
        p.edit().putString(key, hit).putLong(key + "_at", System.currentTimeMillis()).apply()
        return hit.ifBlank { null }
    }

    /** The last look is stored as a Float: 10.2 comes back as 10.19999, and chapter 10.2 was "new" at every check. */
    internal fun isNewer(chapter: Double, have: Double) = chapter > have + 0.001

    /** {checked, new, summary, unmatched}. [only] = one series title (the series page's Check). */
    suspend fun checkManga(ctx: Context, save: Boolean, only: String = "", progress: (String) -> Unit = {}): JSONObject = withContext(Dispatchers.IO) {
        val p = prefs(ctx)
        // series on the phone: folder (title) -> highest chapter kept
        val kept = HashMap<String, Double>()
        OfflineBooks.list(ctx, PhoneOnly.ID, localToo = false)
            .filter { it.ext.equals("cbz", true) || it.ext.equals("cbr", true) || it.ext.equals("pdf", true) }
            .forEach { b ->
                val n = CH.find(b.title)?.groupValues?.get(1)?.toDoubleOrNull() ?: return@forEach
                if (b.folder.isNotBlank()) kept[b.folder] = maxOf(kept[b.folder] ?: -1.0, n)
            }
        val follows = PhoneOnly.followRows()
        val byTitle = follows.associateBy { norm(it.optString("title")) }
        // follows with no chapter on the phone: from the last look (first look only records)
        val targets = LinkedHashMap<String, Pair<String, Double?>>()   // title -> (known id, highest we have)
        kept.forEach { (t, n) -> targets[t] = (byTitle[norm(t)]?.optString("id").orEmpty()) to n }
        val onPhone = targets.keys.mapTo(HashSet()) { norm(it) }
        follows.filter { f -> f.optString("status") != "read" && norm(f.optString("title")) !in onPhone }
            .forEach { f -> targets[f.optString("title")] = f.optString("id") to null }
        var checked = 0; var fresh = 0; val unmatched = ArrayList<String>(); val lines = ArrayList<String>()
        for ((title, pair) in targets) {
            if (only.isNotBlank() && norm(only) != norm(title)) continue
            progress("Checking $title…")
            val mid = mangadexId(ctx, title, pair.first) ?: run { unmatched += title; null } ?: continue
            val rows = runCatching { PhoneManga.chapterRows(mid) }.getOrNull() ?: continue
            checked++
            val max = rows.maxOfOrNull { num(it.optString("chapter")) } ?: continue
            val have = pair.second ?: p.getFloat("seen_$mid", -2f).toDouble().takeIf { it > -1.5 }
            if (have == null) { p.edit().putFloat("seen_$mid", max.toFloat()).apply(); continue }   // first look: remember only
            val newer = rows.filter { isNewer(num(it.optString("chapter")), have) }.sortedBy { num(it.optString("chapter")) }
            if (newer.isEmpty()) continue
            fresh += newer.size
            lines += "${newer.size} new: $title (" + newer.joinToString(", ") { it.optString("chapter") } + ")"
            PhoneOnly.addRecent(newer.map { c ->
                JSONObject().put("title", title).put("chapter", c.optString("chapter")).put("name", "Ch ${c.optString("chapter")}")
                    .put("iid", c.optString("iid")).put("mid", title).put("chapter_id", c.optString("id"))
                    .put("at", System.currentTimeMillis() / 1000).put("published", c.optString("date"))
            })
            if (save) for (c in newer.takeLast(10)) runCatching {
                PhoneOnly.keepChapter(ctx, PhoneOnly.ID, c.optString("iid"), "Ch ${c.optString("chapter")}", title)
            }
            p.edit().putFloat("seen_$mid", max.toFloat()).apply()
        }
        JSONObject().put("checked", checked).put("new", fresh).put("unmatched", JSONArray(unmatched))
            .put("summary", if (lines.isEmpty()) "No new chapters ($checked series checked on MangaDex)." else lines.joinToString("\n"))
    }

    /** Episodes aired so far (AniList; public API, only the title goes out). */
    private fun aired(title: String): Int? {
        val gql = """query(${'$'}q: String) { Media(search: ${'$'}q, type: ANIME) { episodes status nextAiringEpisode { episode } } }"""
        val body = JSONObject().put("query", gql).put("variables", JSONObject().put("q", title)).toString().toRequestBody("application/json".toMediaType())
        val req = Request.Builder().url("https://graphql.anilist.co").post(body).header("Accept", "application/json").build()
        Repo.api.clientFor(20_000).newCall(req).execute().use { r ->
            if (!r.isSuccessful) return null
            val m = JSONObject(r.body?.string().orEmpty()).optJSONObject("data")?.optJSONObject("Media") ?: return null
            m.optJSONObject("nextAiringEpisode")?.let { return it.optInt("episode") - 1 }
            return m.optInt("episodes").takeIf { it > 0 }
        }
    }

    private fun notify(ctx: Context, note: Int, title: String, text: String) = runCatching {
        val nm = ctx.getSystemService(NotificationManager::class.java)
        nm.createNotificationChannel(NotificationChannel("phonewatch", "New chapters and episodes", NotificationManager.IMPORTANCE_DEFAULT))
        nm.notify(note, Notification.Builder(ctx, "phonewatch").setSmallIcon(android.R.drawable.stat_notify_more)
            .setContentTitle(title).setContentText(text.lineSequence().first()).setStyle(Notification.BigTextStyle().bigText(text)).build())
    }

    /** Every 6 h on unmetered Wi-Fi while no-server mode is on; cancelled when it is switched off. */
    fun schedule(ctx: Context, on: Boolean) {
        val wm = WorkManager.getInstance(ctx)
        if (!on) { wm.cancelUniqueWork("phonewatch"); return }
        val req = PeriodicWorkRequestBuilder<PhoneWatchWorker>(6, TimeUnit.HOURS)
            .setConstraints(Constraints.Builder().setRequiredNetworkType(NetworkType.UNMETERED).setRequiresStorageNotLow(true).build()).build()
        wm.enqueueUniquePeriodicWork("phonewatch", ExistingPeriodicWorkPolicy.KEEP, req)
    }
}

class PhoneWatchWorker(ctx: Context, params: WorkerParameters) : CoroutineWorker(ctx, params) {
    override suspend fun doWork(): Result {
        if (!PhoneOnly.noServer) return Result.success()
        runCatching { PhoneWatch.run(applicationContext) }
        return Result.success()
    }
}
