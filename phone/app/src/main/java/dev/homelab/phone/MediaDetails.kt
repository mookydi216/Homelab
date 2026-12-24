package dev.homelab.phone

import android.net.Uri
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Checkbox
import androidx.compose.material3.Scaffold
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import kotlinx.coroutines.launch
import org.json.JSONObject

private val P get() = ThemeState.palette

/** Sonarr says an episode exists; Jellyfin gives it a play id and the exact saved second (2026-11-27). */
internal fun animePlayId(e: JSONObject): String =
    e.optString("play_id").takeIf { it.isNotBlank() && e.optBoolean("has_file") }.orEmpty()

internal fun animePlayStart(e: JSONObject): Long =
    if (animePlayId(e).isEmpty()) 0L else e.optDouble("resume_s", 0.0).toLong().coerceAtLeast(0L)

/** Sonarr's episode text and Jellyfin's small still, when the server could attach one (owner 2026-11-28). */
internal fun episodeOverview(e: JSONObject): String =
    e.optString("overview").takeIf { it.isNotBlank() && it != "null" }.orEmpty()

internal fun episodePreview(e: JSONObject): String =
    e.optString("preview").takeIf { it.isNotBlank() && it != "null" }.orEmpty()

internal fun playTimeLabel(seconds: Long): String {
    val t = seconds.coerceAtLeast(0L)
    return if (t >= 3600) "%d:%02d:%02d".format(t / 3600, t % 3600 / 60, t % 60)
    else "%d:%02d".format(t / 60, t % 60)
}

/** The episode to offer first: the one a phone/watch actually stopped in, not just the newest one. */
internal fun animeContinueEpisode(episodes: List<JSONObject>): JSONObject? =
    episodes.filter { animePlayId(it).isNotBlank() && animePlayStart(it) > 0L }.maxByOrNull { animePlayStart(it) }

/** Next playable episode of the same series, in season/episode order (owner: Next on series and anime). */
internal fun animeNextEpisode(episodes: List<JSONObject>, current: JSONObject): JSONObject? {
    val playable = episodes.filter { animePlayId(it).isNotBlank() }
        .sortedWith(compareBy<JSONObject> { it.optInt("season_number") }.thenBy { it.optInt("episode_number") })
    val at = playable.indexOfFirst { e ->
        (current.optString("id").isNotBlank() && e.optString("id") == current.optString("id")) ||
            (e.optInt("season_number") == current.optInt("season_number") &&
                e.optInt("episode_number") == current.optInt("episode_number"))
    }
    return if (at < 0) null else playable.getOrNull(at + 1)
}

/** Where the watcher's Next button goes and the saved second to open it at. Pure, so it is JVM-testable. */
internal fun episodePlayExtras(episodes: List<JSONObject>, current: JSONObject): Pair<String, Long>? =
    animeNextEpisode(episodes, current)?.let { animePlayId(it) to animePlayStart(it) }
        ?.takeIf { it.first.isNotBlank() }

/** A jfplay route that also tells the watcher where Next should go, including that episode's own saved second. */
internal fun episodePlayRoute(id: String, episode: JSONObject, episodes: List<JSONObject>): String {
    val extra = episodePlayExtras(episodes, episode)?.let { (next, start) ->
        "&next=${Uri.encode(next)}&nextStart=$start"
    }.orEmpty()
    return "jfplay/${Uri.encode(id)}/${Uri.encode(animePlayId(episode))}?start=${animePlayStart(episode)}$extra"
}

/** Poster for a search hit. Sonarr/Radarr hits already carry one; Prowlarr rows resolve it once by title. */
@Composable
internal fun SearchPoster(id: String, app: String, title: String, initial: String, modifier: Modifier) {
    var url by remember(title, initial) { mutableStateOf(initial) }
    LaunchedEffect(id, app, title, initial) {
        if (url.isBlank() && title.length >= 2) {
            url = runCatching { Repo.arrDetails(id, app, title)?.optString("poster").orEmpty() }.getOrDefault("")
        }
    }
    ArrWebPoster(url, title, modifier)
}

/**
 * One details page for online film/series/anime search hits, in the same shape as MangaDetailsScreen:
 * poster and title at the top, genres, About, Sonarr's seasons/episodes, and the Get/Watch action at the end.
 * Jellyfin films keep their own JfDetailScreen.
 */
@Composable
fun MediaDetailsScreen(id: String, app: String, key: String, anime: Boolean = false, nav: NavHostController) {
    val scope = rememberCoroutineScope()
    val cacheKey = "$id:$app:$key:$anime"
    // 2026-11-29: Back from an episode keeps the series details in its NavBackStackEntry ViewModel.
    var d by rememberNavCached<JSONObject?>("details:$cacheKey", null)
    RememberOpened(d?.optString("title"), "mediadata/${android.net.Uri.encode(id)}/$app/${android.net.Uri.encode(key)}?anime=${if (anime) 1 else 0}")
    var loaded by rememberNavCached("loaded:$cacheKey", false)
    var err by remember { mutableStateOf<String?>(null) }
    var note by remember { mutableStateOf<String?>(null) }
    var adding by remember { mutableStateOf(false) }
    var quality by remember { mutableStateOf(DownloadQuality.default(film = app == "radarr" && !anime)) }
    var askDelete by remember { mutableStateOf(false) }
    // 2026-11-30 (owner): pick dub/sub and subtitles here, then use the same choice in the player.
    val ctx = LocalContext.current
    var langChoice by remember { mutableStateOf(PlayLanguage.load(ctx)) }
    var showLang by remember { mutableStateOf(false) }
    // One tap finds and downloads the best English dub. "Choose myself…" stays as a small fallback.
    var showDub by remember { mutableStateOf(false) }
    var dubBusy by remember { mutableStateOf(false) }
    var dubResults by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var dubToken by remember { mutableStateOf("") }
    var dubMsg by remember { mutableStateOf<String?>(null) }
    if (showLang) PlayLanguageDialog(langChoice,
        onSave = { c -> langChoice = c; PlayLanguage.save(ctx, c); showLang = false
            note = "Saved: " + PlayLanguage.summary(c) },
        onClose = { showLang = false })
    if (showDub) androidx.compose.material3.AlertDialog(onDismissRequest = { showDub = false },
        title = { Text("English dub releases") },
        text = {
            Column(Modifier.fillMaxWidth().heightIn(max = 340.dp).verticalScroll(rememberScrollState())) {
                Text(dubMsg ?: "Pick a release — it downloads on the server and keeps going.",
                    fontSize = 12.sp, color = P.acc)
                dubResults.forEachIndexed { i, r ->
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Text(listOfNotNull(r.optString("title"), r.optString("indexer").takeIf { it.isNotBlank() })
                            .joinToString(" · ").take(90), fontSize = 12.sp, modifier = Modifier.weight(1f))
                        HlButton("Get", small = true, enabled = !dubBusy && dubToken.isNotBlank()) {
                            dubBusy = true
                            scope.launch {
                                note = runCatching { Repo.animeGrab(id, dubToken, r.optInt("n", i)) }
                                    .fold({ "Downloading that English dub in qBittorrent (anime)." },
                                        { friendlyError(it) })
                                dubBusy = false
                                showDub = false
                            }
                        }
                    }
                }
            }
        },
        confirmButton = { androidx.compose.material3.TextButton(onClick = { showDub = false }) { Text("Close") } })
    fun findDub(title: String) {
        dubBusy = true; note = "Looking for an English dub of “${title.take(60)}”…"
        dubResults = emptyList(); dubToken = ""; showDub = false
        scope.launch {
            val r = runCatching { Repo.animeSearch(id, "$title English Dub", dub = true) }.getOrNull()
            val found = r?.optJSONArray("items").objects().take(8)
            val token = r?.optString("token").orEmpty()
            dubResults = found; dubToken = token; dubBusy = false
            if (found.isEmpty() || token.isBlank()) {
                note = "No English dub found right now. Try again later."
            } else {
                val best = found.first()
                note = runCatching { Repo.animeGrab(id, token, best.optInt("n", 0)) }
                    .fold({ "Found and downloading the English dub: ${best.optString("title").take(70)}." },
                        { "Could not start that dub: ${friendlyError(it)}. Use “Choose myself…” below." })
            }
        }
    }
    if (askDelete) d?.let { m ->
        androidx.compose.material3.AlertDialog(onDismissRequest = { askDelete = false }, title = { Text("Delete “${m.optString("title").take(60)}”?") },
            text = { Text("Its episodes go to the TV folder's trash on the server (they can be put back from the PC), downloads still running " +
                "for it are cancelled, and Sonarr stops getting it.") },
            confirmButton = { androidx.compose.material3.TextButton(onClick = {
                askDelete = false
                scope.launch { note = runCatching { Repo.animeRemove(id, m.optInt("id")); nav.popBackStack(); "Deleted" }.getOrElse { friendlyError(it) } }
            }) { Text("Delete", color = Bad) } },
            dismissButton = { androidx.compose.material3.TextButton(onClick = { askDelete = false }) { Text("Cancel") } })
    }
    LaunchedEffect(id, app, key) {
        if (loaded) return@LaunchedEffect   // Back from an episode: keep the details and any note exactly as they were
        err = null; note = null
        runCatching { d = Repo.arrDetails(id, app, key) }.onFailure { err = it.message ?: "Could not load the details" }
        loaded = d != null   // a failed or interrupted load is tried again, not remembered as an empty page
    }
    Scaffold(topBar = { HlBackHeader("Details", { nav.popBackStack() }, "MEDIA // DETAILS") }) { pad ->
        Column(Modifier.padding(pad).fillMaxSize().verticalScroll(rememberScrollState()).padding(16.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp)) {
            err?.let { Text(it, color = Bad, fontSize = 13.sp) }
            note?.let { Text(it, color = P.acc, fontSize = 13.sp) }
            d?.let { m ->
                Row(verticalAlignment = androidx.compose.ui.Alignment.Top) {
                    ArrWebPoster(m.optString("poster"), m.optString("title"), Modifier.width(104.dp).aspectRatio(2f / 3f))
                    Spacer(Modifier.width(12.dp))
                    Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(5.dp)) {
                        Text(m.optString("title"), fontSize = 19.sp, fontWeight = FontWeight.Bold, maxLines = 3,
                            overflow = TextOverflow.Ellipsis)
                        Lbl(listOfNotNull(m.optInt("year").takeIf { it > 0 }?.toString(),
                            m.optString("status").takeIf { it.isNotBlank() }?.replace("_", " "),
                            if (m.optBoolean("in_library")) "On your server" else null).joinToString(" · "), color = P.acc)
                        if (m.optInt("key") > 0) Lbl(if (app == "sonarr") "TVDb ${m.optInt("key")}" else "TMDb ${m.optInt("key")}", mono = true)
                    }
                }
                val genres = m.optJSONArray("genres").strings()
                if (genres.isNotEmpty()) Lbl(genres.joinToString(" · "))
                if (m.optString("overview").isNotBlank()) {
                    GroupLbl("About")
                    Text(m.optString("overview"), fontSize = 13.sp, color = P.text)
                }
                val seasons = m.optJSONArray("seasons").objects()
                val episodes = m.optJSONArray("episodes").objects()
                // 2026-11-27 (owner): Continue opens the episode where listening/watching stopped, not E1 at 0.
                animeContinueEpisode(episodes)?.let { c ->
                    GroupLbl("Continue watching")
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Lbl("E${c.optInt("episode_number")} · ${c.optString("title").ifBlank { "Episode ${c.optInt("episode_number")}" }}",
                            color = P.acc, modifier = Modifier.weight(1f))
                        HlButton("Continue ${playTimeLabel(animePlayStart(c))}", small = true) {
                            nav.navigate(episodePlayRoute(id, c, episodes))
                        }
                        animeNextEpisode(episodes, c)?.takeIf { animePlayId(it).isNotBlank() }?.let { nx ->
                            Spacer(Modifier.width(6.dp))
                            HlButton("Next ›", small = true) { nav.navigate(episodePlayRoute(id, nx, episodes)) }
                        }
                    }
                }
                if (seasons.isNotEmpty() || episodes.isNotEmpty()) {
                    GroupLbl("Seasons and episodes")
                    // 2026-12-08 (owner: "add a download series to anime, with also a download per episode")
                    val onServer = episodes.filter { animePlayId(it).isNotBlank() }
                    if (onServer.isNotEmpty()) Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        fun keepAll(list: List<JSONObject>, what: String) {
                            var n = 0; var err: String? = null
                            list.sortedWith(compareBy<JSONObject> { it.optInt("season_number") }.thenBy { it.optInt("episode_number") }).forEach { e ->
                                if (err == null) { err = keepEpisodeOnPhone(ctx, id, m.optString("title"), e, if (anime) "anime" else "series"); if (err == null) n++ }
                            }
                            note = err?.let { "$n queued; then: $it" } ?: "$n episode(s) of $what are coming to this phone - progress in Transfers."
                        }
                        HlButton("⤓ Whole series to phone (${onServer.size})", small = true) { keepAll(onServer, "the series") }
                        val unwatched = onServer.filter { !it.optBoolean("played") }
                        if (unwatched.isNotEmpty() && unwatched.size < onServer.size) HlButton("⤓ Unwatched (${unwatched.size})", small = true) { keepAll(unwatched, "what you have not seen") }
                    }
                    val numbers = (seasons.map { it.optInt("season_number") } + episodes.map { it.optInt("season_number") })
                        .distinct().sorted()
                    numbers.forEach { season ->
                        val count = seasons.firstOrNull { it.optInt("season_number") == season }?.optInt("episode_count", -1) ?: -1
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            Lbl("Season $season" + if (count > 0) " · $count episodes" else "", color = P.acc, modifier = Modifier.weight(1f))
                            // 2026-12-08 (owner: "per season downloads for anime"): this season's episodes on the server, to the phone
                            val seasonOnServer = onServer.filter { it.optInt("season_number") == season }
                            if (seasonOnServer.isNotEmpty()) HlButton("⤓ To phone (${seasonOnServer.size})", small = true) {
                                var n = 0; var err: String? = null
                                seasonOnServer.sortedBy { it.optInt("episode_number") }.forEach { e ->
                                    if (err == null) { err = keepEpisodeOnPhone(ctx, id, m.optString("title"), e, if (anime) "anime" else "series"); if (err == null) n++ }
                                }
                                note = err?.let { "$n queued; then: $it" } ?: "Season $season: $n episode(s) coming to this phone - progress in Transfers."
                            }
                            // 2026-11-23 (owner): download just this season
                            if (app == "sonarr" && season > 0 && m.optInt("key") > 0) HlButton("Get only this season", small = true, enabled = !adding) {
                                adding = true; note = null
                                scope.launch {
                                    note = runCatching {
                                        val r = Repo.arrSeason(id, m.optInt("key"), season, anime, quality = quality,
                                            dub = langChoice.audio == PlayLanguage.AUDIO_ENGLISH)
                                        "Season $season${DownloadQuality.suffix(quality)}: Sonarr is looking for ${r?.optInt("episodes")?.takeIf { it > 0 }?.let { "$it episodes" } ?: "it"}" +
                                            if (r?.optBoolean("added") == true) " (only this season is followed)" else ""
                                    }.getOrElse { friendlyError(it) }
                                    adding = false
                                }
                            }
                        }
                        val inSeason = episodes.filter { it.optInt("season_number") == season }
                        if (inSeason.isEmpty()) Lbl("Sonarr will list the episodes once this series is on your server.")
                        // 2026-12-02 (J6, owner pick): the episodes of a season as a horizontal film strip
                        if (inSeason.isNotEmpty()) androidx.compose.foundation.lazy.LazyRow(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                            itemsSafe(inSeason, key = { "ep" + it.optString("id") + it.optInt("season_number") + "-" + it.optInt("episode_number") }) { e ->
                                EpisodeStripCard(id, e, episodes, nav, m.optString("title"), if (anime) "anime" else "series")
                            }
                        }
                    }
                }
                // 2026-11-30 (owner): like / dislike for the taste profile
                RateButtons(id, if (anime) "anime" else if (app == "sonarr") "series" else "movie",
                    m.optInt("key").takeIf { it > 0 }?.toString() ?: m.optString("title"), m.optString("title"))
                SimilarRow(id, if (anime) "anime" else if (app == "sonarr") "tv" else "movies", m.optString("title"), nav)
                Spacer(Modifier.heightIn(min = 4.dp))
                QualityPicker(quality, { quality = it })
                Row(Modifier.sideScroll(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    HlButton("Dub / Subtitles", small = true) { showLang = true }
                    // 2026-11-30 (owner: "add downloading dub"): one tap follows the whole series in English. The server
                    // puts it on Sonarr's "English dub" profile (dub releases win, subbed ones are replaced when a dub
                    // appears) and searches now. Works for an anime already on the server and for a new one.
                    if (anime && m.optInt("key") > 0) HlButton(if (m.optBoolean("in_library")) "Get English dub" else "Add in English dub",
                        small = true, fill = true, enabled = !dubBusy) {
                        dubBusy = true; note = "Setting “${m.optString("title").take(50)}” to English dub…"
                        scope.launch {
                            note = runCatching { Repo.animeAdd(id, m.optInt("key"), dub = true) }.fold(
                                { "English dub on: every episode is searched now, and subbed ones are swapped when a dub appears." },
                                { "Could not switch to the dub: ${friendlyError(it)}" })
                            dubBusy = false
                        }
                    }
                    if (anime && !m.optBoolean("in_library")) {
                        HlButton("One dub release…", small = true, enabled = !dubBusy) { findDub(m.optString("title")) }
                        if (dubResults.isNotEmpty() && dubToken.isNotBlank()) HlButton("Choose myself…", small = true,
                            enabled = !dubBusy) {
                            dubMsg = "Pick one — it downloads on the server and keeps going."
                            showDub = true
                        }
                    }
                }
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    HlButton(if (adding) "Adding…" else if (m.optBoolean("in_library")) "On your server"
                        else if (anime) "Watch anime" else if (app == "sonarr") "Watch series" else "Get this movie",
                        small = true, fill = true, enabled = !adding && !m.optBoolean("in_library") && m.optInt("key") > 0) {
                        adding = true; note = null
                        scope.launch {
                            note = runCatching {
                                val k = m.optInt("key")
                                if (anime) Repo.animeAdd(id, k, quality = quality,
                                    dub = langChoice.audio == PlayLanguage.AUDIO_ENGLISH)
                                else Repo.arrAddTo(id, app, k, quality = quality)
                                "Added${DownloadQuality.suffix(quality)} — ${if (app == "sonarr") "Sonarr" else "Radarr"} is looking for a download." +
                                    if (anime && langChoice.audio == PlayLanguage.AUDIO_ENGLISH) " English dub preferred." else ""
                            }.getOrElse { friendlyError(it) }
                            adding = false
                        }
                    }
                    // 2026-11-23 (owner): delete an anime from its page too (episodes to the TV trash, Sonarr forgets it)
                    if (anime && m.optBoolean("in_library") && m.optInt("id") > 0) HlButton("Delete…", small = true, color = Bad) { askDelete = true }
                }
            }
        }
    }
}
