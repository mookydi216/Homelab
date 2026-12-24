package dev.homelab.phone

import android.net.Uri
import kotlinx.coroutines.launch
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.width
import androidx.compose.ui.draw.alpha
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import org.json.JSONObject

private val P get() = ThemeState.palette

/** 2026-12-02 (J1, owner pick): "Good evening · 2 new episodes · Math test Thu" - changes through the day. */
@Composable
fun LivingHeader(id: String) {
    var h by remember(id) { mutableStateOf<JSONObject?>(null) }
    LaunchedEffect(id) { h = runCatching { Repo.callAny(id, "GET", "/v1/assistant/home-line", timeout = 20_000) as? JSONObject }.getOrNull() }
    val head = h ?: return
    Column(Modifier.fillMaxWidth().padding(vertical = 4.dp), verticalArrangement = Arrangement.spacedBy(2.dp)) {
        Text(head.optString("greeting"), fontSize = 22.sp, lineHeight = 27.sp, fontWeight = FontWeight.Bold, color = P.text)
        Text(head.optString("line"), fontSize = 13.sp, color = P.mute, maxLines = 2, overflow = TextOverflow.Ellipsis)
    }
}

/** What the hero says under the title: "Episode 7 · 12 min left" (or "Film · 40 min left"). Pure, tested in HomeHeroTest. */
internal fun heroLine(season: Int?, episode: Int?, runtimeS: Long?, resumeS: Long?): String {
    val kind = if (episode != null && episode > 0) "Episode $episode" + (if (season != null && season > 1) " · Season $season" else "") else "Film"
    val left = if (runtimeS != null && runtimeS > 0 && resumeS != null) ((runtimeS - resumeS) / 60).coerceAtLeast(0) else null
    return kind + (left?.let { " · $it min left" } ?: "")
}

/** 2026-12-02 (J5, owner pick): full-width backdrop of the show in progress, progress bar, time left, dub chip, Play. */
@Composable
fun ContinueHero(s: Server, nav: NavHostController) {
    val ctx = LocalContext.current
    var item by remember(s.id) { mutableStateOf<JSONObject?>(null) }
    LaunchedEffect(s.id) {
        item = runCatching { Repo.jfResume(s.id)?.optJSONArray("items").objects().firstOrNull { it.optDouble("played_pct", 0.0) in 1.0..94.0 } }.getOrNull()
    }
    val j = item ?: return
    val series = j.optString("series").takeIf { it.isNotBlank() && it != "null" }
    val title = series ?: j.optString("name")
    val art = JSONObject().put("name", title).put("image", j.optString("backdrop").takeIf { it.isNotBlank() && it != "null" } ?: j.optString("image"))
    val enc = Uri.encode(s.id)
    val iid = Uri.encode(j.optString("id"))
    val resume = j.optLong("resume_s", 0L)
    val dub = PlayLanguage.load(ctx).audio == PlayLanguage.AUDIO_ENGLISH && (series != null)
    Box(Modifier.fillMaxWidth().height(170.dp).clip(RoundedCornerShape(18.dp)).clickable { nav.navigate("jfplay/$enc/$iid?start=$resume") }) {
        Poster(s.id, art, Modifier.fillMaxSize(), w = 900)
        Box(Modifier.fillMaxSize().background(Brush.verticalGradient(listOf(Color.Transparent, Color(0xCC000000)))))
        Column(Modifier.align(Alignment.BottomStart).padding(14.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
            Text(title, fontSize = 20.sp, fontWeight = FontWeight.Bold, color = Color.White, maxLines = 1, overflow = TextOverflow.Ellipsis)
            Text(heroLine(j.optInt("season").takeIf { it > 0 }, j.optInt("episode").takeIf { it > 0 },
                j.optLong("runtime_s").takeIf { it > 0 }, resume), fontSize = 13.sp, color = Color.White.copy(alpha = .85f))
            HlProgress((j.optDouble("played_pct", 0.0) / 100).toFloat().coerceIn(0f, 1f))
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
                HlButton("▶  Play", fill = true, small = true) { nav.navigate("jfplay/$enc/$iid?start=$resume") }
                if (dub) Text("English dub", fontSize = 11.sp, color = Color.White, modifier = Modifier.clip(RoundedCornerShape(99.dp))
                    .background(Color.White.copy(alpha = .22f)).padding(horizontal = 8.dp, vertical = 3.dp))
            }
        }
    }
}

/** Strip card state (pure, tested in EpisodeStripTest): dimmed when watched, badges for Skip intro / the preferred dub. */
internal fun episodeBadges(e: JSONObject, dubPreferred: Boolean): List<String> =
    listOfNotNull(if (e.optBoolean("skip_intro")) "Skip intro" else null, if (dubPreferred && e.optBoolean("has_file")) "Dub" else null)

@Composable
internal fun EpisodeStripCard(id: String, e: JSONObject, episodes: List<JSONObject>, nav: NavHostController, series: String = "", group: String = "") {
    val ctx = LocalContext.current
    val offTick by OfflineMedia.changes.collectAsState()
    val off = remember(offTick, e) { animePlayId(e).takeIf { it.isNotBlank() }?.let { OfflineMedia.entry(ctx, id, "jf", it) } }
    val dubPreferred = PlayLanguage.load(ctx).audio == PlayLanguage.AUDIO_ENGLISH
    val played = e.optBoolean("played")
    val label = "E${e.optInt("episode_number")}"
    val title = e.optString("title").ifBlank { "Episode ${e.optInt("episode_number")}" }
    val playable = animePlayId(e).isNotBlank()
    val start = animePlayStart(e)
    val progress = (start / 1440f / 60f).coerceIn(0f, 1f)           // against a ~24 min episode: only a hint for the bar
    // 2026-12-14 (owner: "make it work like normal, with the storage on the phone"): the phone's own copy of this episode,
    // found by show + SxxEyy, also when the server no longer has the file (relayed, or the PC lost its media)
    val sxe = "S%02dE%02d".format(e.optInt("season_number"), e.optInt("episode_number"))
    val phoneCopy = remember(offTick, series, sxe) { if (off == null && series.isNotBlank()) phoneEpisode(ctx, id, series, sxe) else null }
    val scope = androidx.compose.runtime.rememberCoroutineScope()
    var getMsg by remember(e) { androidx.compose.runtime.mutableStateOf<String?>(null) }
    Column(Modifier.width(150.dp).let { if (played) it.alpha(0.45f) else it }
        .clickable(enabled = playable || phoneCopy != null) {
            if (phoneCopy != null && !playable) nav.navigate("jfplay/${Uri.encode(id)}/${Uri.encode(phoneCopy.id)}?start=0")
            else nav.navigate(episodePlayRoute(id, e, episodes))
        }, verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Box(Modifier.fillMaxWidth().aspectRatio(16f / 9f).clip(RoundedCornerShape(10.dp)).background(P.fill)) {
            val preview = episodePreview(e)
            if (preview.isNotBlank()) Poster(id, JSONObject().put("image", preview).put("name", title), Modifier.fillMaxSize(), 400)
            Text(label, color = Color.White, fontSize = 12.sp, fontWeight = FontWeight.Bold,
                modifier = Modifier.align(Alignment.TopStart).padding(6.dp).clip(RoundedCornerShape(6.dp)).background(Color.Black.copy(alpha = .6f)).padding(horizontal = 6.dp, vertical = 2.dp))
            if (!e.optBoolean("has_file")) Text(if (phoneCopy != null) "📱 on phone" else episodeStatus(e), color = Color.White, fontSize = 10.sp,
                modifier = Modifier.align(Alignment.BottomEnd).padding(6.dp).background(
                    if (phoneCopy != null) P.good.copy(alpha = .85f) else Color.Black.copy(alpha = .6f)).padding(horizontal = 4.dp))
            // 2026-12-08 (owner: "a download per episode"): keep this one episode on the phone / see it coming / remove it
            if (playable) Text(when (off?.state) { null -> "⤓"; "done" -> "✓"; "error" -> "!"; "paused" -> "Ⅱ"
                    else -> if (off.size > 0) "${off.done * 100 / off.size}%" else "…" },
                color = Color.White, fontSize = 12.sp, fontWeight = FontWeight.Bold,
                modifier = Modifier.align(Alignment.TopEnd).padding(6.dp).clip(RoundedCornerShape(6.dp))
                    .background(if (off?.state == "done") P.good.copy(alpha = .85f) else Color.Black.copy(alpha = .6f))
                    .clickable {
                        if (off != null) OfflineMedia.remove(ctx, off.key)
                        else keepEpisodeOnPhone(ctx, id, series, e, group)?.let { android.widget.Toast.makeText(ctx, it, android.widget.Toast.LENGTH_LONG).show() }
                    }.padding(horizontal = 7.dp, vertical = 2.dp))
        }
        if (start > 0L && !played) HlProgress(progress)
        Text(title, fontSize = 12.sp, color = P.text, maxLines = 2, overflow = TextOverflow.Ellipsis)
        // 2026-12-14 (owner: "not yet downloaded episodes appear with a status and a button to download"): aired, on
        // neither the server nor this phone -> ⬇ Get (Sonarr searches for just this episode; with phone storage on it
        // comes to the phone and leaves the server). This phone as the server: its own torrent search.
        if (!e.optBoolean("has_file") && off == null && phoneCopy == null && episodeAired(e)) {
            HlButton("⬇ Get", small = true) {
                if (PhoneOnly.isPhone(id)) nav.navigate("phonetorrents")
                else if (e.optInt("episode_id") <= 0) getMsg = "Sonarr hasn't listed this episode yet."
                else scope.launch {
                    getMsg = runCatching { Repo.arrEpisode(id, e.optInt("episode_id")); "Sonarr is looking for $sxe." }.getOrElse { friendlyError(it) }
                }
            }
            getMsg?.let { Text(it, fontSize = 10.sp, color = P.acc, maxLines = 3) }
        }
        Row(horizontalArrangement = Arrangement.spacedBy(4.dp)) {
            episodeBadges(e, dubPreferred).forEach { b ->
                Text(b, fontSize = 10.sp, color = P.text, modifier = Modifier.clip(RoundedCornerShape(99.dp)).background(P.fill).padding(horizontal = 7.dp, vertical = 2.dp))
            }
            if (played) Text("Watched", fontSize = 10.sp, color = P.mute)
        }
    }
}


/** Queue one Sonarr/Jellyfin episode for the phone (kind "jf", the Jellyfin item). Returns an error to show, or null. */
internal fun keepEpisodeOnPhone(ctx: android.content.Context, server: String, series: String, e: JSONObject, group: String = ""): String? {
    val pid = animePlayId(e).ifBlank { return "That episode is not on the server yet." }
    val name = listOf(series.ifBlank { null }, "S%02dE%02d".format(e.optInt("season_number"), e.optInt("episode_number")),
        e.optString("title").takeIf { it.isNotBlank() && it != "null" }).filterNotNull().joinToString(" · ")
    val size = e.optLong("size").takeIf { it > 0 } ?: e.optLong("size_on_disk")
    return OfflineMedia.keep(ctx, server, "jf", LibItem(pid, name, group, "mkv", size), size)
}


/** The phone's copy of [series] episode [sxe] ("S02E05"), by the copy's "Show · S02E05 · Title" name (2026-12-14). */
internal fun phoneEpisode(ctx: android.content.Context, server: String, series: String, sxe: String): OfflineEntry? {
    val want = MangaOpen.norm(series)
    return offlineVideos(OfflineMedia.all(ctx), server).firstOrNull {
        MangaOpen.norm(it.title.substringBefore(" · ")) == want && it.title.contains(sxe, ignoreCase = true)
    }
}

/** Aired already (no air date counts as aired, so the button still shows). */
internal fun episodeAired(e: JSONObject): Boolean {
    val d = e.optString("air_date").take(10)
    return d.length < 10 || d <= java.time.LocalDate.now().toString()
}

/** "Airs 2026-12-20" for an episode still to come, otherwise "not downloaded". */
internal fun episodeStatus(e: JSONObject): String =
    if (episodeAired(e)) "not downloaded" else "airs ${e.optString("air_date").take(10)}"
