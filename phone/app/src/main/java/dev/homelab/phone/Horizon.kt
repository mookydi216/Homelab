package dev.homelab.phone

import android.net.Uri
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.draw.drawWithContent
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.BlendMode
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.CompositingStrategy
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.layout.layout
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import org.json.JSONObject

/*
 * 2026-12-08 (owner pick B1 "Horizon", Orbit Previews IV): detail pages in the star and space style. The backdrop
 * dissolves into the sky instead of into a flat colour, the poster sits half over it with a glow in its own colour
 * (DetailTint already gives the page the poster's accent), and a series shows its episodes as a strip of stills with a
 * keep-on-phone mark on each. In looks without a sky the backdrop still fades into the ground colour as before.
 */

/** The backdrop fades out from the middle down, so the live sky (or the ground colour) shows through. */
fun Modifier.horizonFade(): Modifier = graphicsLayer { compositingStrategy = CompositingStrategy.Offscreen }.drawWithContent {
    drawContent()
    drawRect(Brush.verticalGradient(0f to Color.Black.copy(alpha = .75f), .18f to Color.Black, .5f to Color.Black, 1f to Color.Transparent),
        blendMode = BlendMode.DstIn)
}

/** Draws the content [by] higher than its slot and gives that much height back, so it overlaps what is above it. */
fun Modifier.pullUp(by: Dp): Modifier = layout { m, c ->
    val p = m.measure(c)
    val d = by.roundToPx()
    layout(p.width, (p.height - d).coerceAtLeast(0)) { p.place(0, -d) }
}

/** A soft glow in [c] behind a cover. */
fun Modifier.posterGlow(c: Color): Modifier = drawBehind {
    val pad = 14.dp.toPx()
    drawRoundRect(Brush.radialGradient(listOf(c.copy(alpha = .55f), Color.Transparent), center = Offset(size.width / 2, size.height * .55f),
        radius = size.maxDimension * .8f), topLeft = Offset(-pad, -pad), size = Size(size.width + pad * 2, size.height + pad * 2),
        cornerRadius = CornerRadius(pad * 2))
}

/** B1 header row: poster over the backdrop's lower edge, title and one line of facts beside it. */
@Composable
fun HorizonTitle(poster: @Composable (Modifier) -> Unit, title: String, facts: String) {
    val p = ThemeState.palette
    Row(Modifier.fillMaxWidth().padding(horizontal = 16.dp).pullUp(64.dp), verticalAlignment = Alignment.Bottom,
        horizontalArrangement = Arrangement.spacedBy(14.dp)) {
        poster(Modifier.width(104.dp).aspectRatio(2f / 3f).posterGlow(p.acc).clip(RoundedCornerShape(12.dp)))
        Column(Modifier.weight(1f).padding(bottom = 4.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
            Text(title, fontSize = 24.sp, lineHeight = 29.sp, color = p.text, fontWeight = FontWeight.Bold, maxLines = 3, overflow = TextOverflow.Ellipsis)
            if (facts.isNotBlank()) Text(facts, fontSize = 13.sp, color = p.mute, maxLines = 2)
        }
    }
}

/**
 * B1: a series' episodes as a strip of stills, one season at a time (seasons are small moons to tap). Each still shows
 * E#, and top right ✓ watched / NN% part watched / ⤓ keep on the phone. Opens on the season of the next unwatched one.
 */
@Composable
fun EpisodeStrip(id: String, seriesId: String, seriesName: String, nav: NavHostController, onMsg: (String) -> Unit) {
    val ctx = LocalContext.current
    val p = ThemeState.palette
    var eps by remember(seriesId) { mutableStateOf<List<JSONObject>?>(null) }
    var season by remember(seriesId) { mutableStateOf(-1) }
    var keptTick by remember { mutableStateOf(0) }
    LaunchedEffect(seriesId) {
        val all = runCatching { Repo.jfItems(id, seriesId, "", "Episode", 0, "SortName", limit = 500)?.optJSONArray("items").objects() }.getOrDefault(emptyList())
            .sortedWith(compareBy({ it.optInt("season") }, { it.optInt("episode") }))
        eps = all
        season = (all.firstOrNull { !it.optBoolean("played") } ?: all.firstOrNull())?.optInt("season") ?: -1
    }
    val list = eps ?: return
    if (list.isEmpty()) return
    val seasons = list.map { it.optInt("season") }.distinct()
    val shown = list.filter { it.optInt("season") == season }
    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Text(if (season > 0) "Season $season" else "Episodes", fontSize = 17.sp, color = p.text, fontWeight = FontWeight.SemiBold)
            if (seasons.size > 1) LazyRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                items(seasons) { s ->
                    val on = s == season
                    Box(Modifier.padding(2.dp).width(28.dp).aspectRatio(1f).clip(RoundedCornerShape(50))
                        .background(if (on) p.acc else p.surf.copy(alpha = .55f)).clickable { season = s }, contentAlignment = Alignment.Center) {
                        Text("$s", fontSize = 12.sp, color = if (on) p.bg else p.mute)
                    }
                }
            }
        }
        // 2026-12-08 (owner: "per season and per episode download options for anime and series"): the whole season or
        // just its unwatched episodes, in one go (each episode still has its own ⤓ below)
        Row(Modifier.sideScroll(), horizontalArrangement = Arrangement.spacedBy(6.dp), verticalAlignment = Alignment.CenterVertically) {
            fun keepAll(eps: List<JSONObject>, what: String) {
                OfflineBulk.run(ctx, "Adding ${eps.size} episode(s)", { keptTick++; onMsg(it) }) {
                    val (n, err) = OfflineMedia.keepMany(ctx, id, eps.map { e ->
                        Triple("jf", LibItem(e.optString("id"), "$seriesName · ${e.optString("name")}", "series", "mkv", e.optLong("size")), e.optLong("size")) })
                    err?.let { "$n queued; then: $it" } ?: if (n == 0) "All of $what is already on the phone or on its way." else "$n episode(s) of $what coming to the phone (Read › More › Kept on this phone)."
                }
            }
            val label = if (season > 0) "season $season" else "these episodes"
            HlButton("⤓ Keep $label", small = true) { keepAll(shown, label) }
            if (shown.any { !it.optBoolean("played") } && shown.any { it.optBoolean("played") })
                HlButton("⤓ Unwatched only", small = true) { keepAll(shown.filter { !it.optBoolean("played") }, "the unwatched in $label") }
            if (seasons.size > 1) HlButton("⤓ Every season", small = true) { keepAll(list, seriesName) }
            // improvement 2: this series keeps watched episodes on the phone (off = they leave 2 days after watching)
            var keepW by remember(seriesName) { mutableStateOf(Away.keepsWatched(ctx, seriesName)) }
            HlChip(if (keepW) "Keeps watched" else "Watched leave", keepW) { keepW = !keepW; Away.setKeepsWatched(ctx, seriesName, keepW) }
        }
        val first = shown.indexOfFirst { !it.optBoolean("played") }.coerceAtLeast(0)
        LazyRow(state = rememberLazyListState(first), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            items(shown, key = { "ep" + it.optString("id") }) { e ->
                val eid = e.optString("id")
                val run = e.optDouble("runtime_s", 0.0); val at = e.optDouble("resume_s", 0.0)
                val kept = remember(keptTick, eid) { OfflineMedia.entry(ctx, id, "jf", eid) }
                Column(Modifier.width(156.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    Box(Modifier.fillMaxWidth().aspectRatio(16f / 9f).clip(RoundedCornerShape(10.dp)).background(p.surf.copy(alpha = .6f))
                        .clickable { nav.navigate("jfplay/${Uri.encode(id)}/${Uri.encode(eid)}?start=${at.toLong()}") }) {
                        Poster(id, remember(e) { JSONObject(e.toString()).put("type", "still") }, Modifier.fillMaxSize(), 400)   // the strip draws its own badge
                        Text("E${e.optInt("episode")}", fontSize = 10.sp, color = Color.White,
                            modifier = Modifier.align(Alignment.TopStart).padding(5.dp).clip(RoundedCornerShape(5.dp)).background(Color.Black.copy(alpha = .55f)).padding(horizontal = 5.dp, vertical = 1.dp))
                        val badge = when {
                            e.optBoolean("played") -> "✓"
                            run > 0 && at > 30 -> "${(at * 100 / run).toInt()}%"
                            kept?.state == "done" -> "✓ phone"
                            kept != null -> "…"
                            else -> "⤓"
                        }
                        Box(Modifier.align(Alignment.TopEnd).padding(5.dp).clip(RoundedCornerShape(5.dp)).background(Color.Black.copy(alpha = .55f))
                            .clickable(enabled = badge == "⤓") {
                                onMsg(OfflineMedia.keep(ctx, id, "jf", LibItem(eid, "$seriesName · ${e.optString("name")}", "series", "mkv", e.optLong("size")), e.optLong("size"))
                                    ?: "Keeping E${e.optInt("episode")} on the phone (Read › More › Kept on this phone).")
                                keptTick++
                            }.padding(horizontal = 6.dp, vertical = 2.dp)) {
                            IconText(badge, color = Color.White, fontSize = 10.sp, iconSize = 11.dp)
                        }
                        if (run > 0 && at > 30 && !e.optBoolean("played")) Box(Modifier.align(Alignment.BottomStart).fillMaxWidth(((at / run).toFloat()).coerceIn(0f, 1f)).height(3.dp).background(p.acc))
                    }
                    Text(e.optString("name"), fontSize = 12.sp, color = p.text, maxLines = 1, overflow = TextOverflow.Ellipsis)
                }
            }
        }
    }
}
