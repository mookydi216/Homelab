package dev.homelab.phone

import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyListState
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import org.json.JSONObject

/*
 * 2026-11-22, owner: "make the movies and series page more Netflix like, but with the colours of the current app".
 * The top level of Movies / Series is now a feed: one big featured title, then horizontal rows (Continue watching,
 * Recently added, Top rated, one row per common genre, Not watched yet). The poster grid is still one tap away
 * ("Browse all"), and search / folders (a series' seasons) keep using the grid. Colours come from the app theme.
 */

private val P get() = ThemeState.palette

/** One featured title + rows. [items] is the library sorted newest first; [resume] is Jellyfin's Continue watching. */
@Composable
fun StreamFeed(
    id: String, items: List<JSONObject>, resume: List<JSONObject>, header: @Composable () -> Unit,
    onOpen: (JSONObject) -> Unit, onPlay: (JSONObject) -> Unit, onBrowseAll: () -> Unit,
    onLong: (JSONObject) -> Unit = {},   // 2026-11-23: hold a poster for Watched / Delete
    selection: SelectionState<JSONObject>? = null,  // 2026-11-26: poster rows only; hero/wide rows stay click-only
    listState: LazyListState? = null,  // 2026-11-29: caller restores the feed scroll after opening a title
) {
    val hero = remember(items) { items.firstOrNull { it.optString("backdrop").let { b -> b.isNotBlank() && b != "null" } } ?: items.firstOrNull() }
    val rows = remember(items, resume) { feedRows(items, resume) }
    val scrollState = listState ?: rememberLazyListState()
    LazyColumn(Modifier.fillMaxSize(), state = scrollState,
        contentPadding = PaddingValues(bottom = 24.dp), verticalArrangement = Arrangement.spacedBy(18.dp)) {
        item(key = "head") { Box(Modifier.padding(horizontal = 16.dp)) { header() } }
        hero?.let { h -> item(key = "hero") { if (LookPrefs.cinematic) CinematicHero(id, h, scrollState, onOpen, onPlay) else Hero(id, h, onOpen, onPlay) } }
        rows.forEach { (title, list, wide) ->
            item(key = "row:$title") { FeedRow(id, title, list, wide, onOpen, onLong, selection) }
        }
        item(key = "all") {
            Row(Modifier.fillMaxWidth().padding(horizontal = 16.dp), horizontalArrangement = Arrangement.Center) {
                HlButton("Browse all ${items.size} titles", onClick = onBrowseAll)
            }
        }
        if (items.isEmpty()) item(key = "empty") { EmptyArt(EmptyKind.FILM, "Nothing here yet") }
    }
}

private data class FeedRowSpec(val title: String, val items: List<JSONObject>, val wide: Boolean)

private fun feedRows(items: List<JSONObject>, resume: List<JSONObject>): List<FeedRowSpec> {
    val out = mutableListOf<FeedRowSpec>()
    if (resume.isNotEmpty()) out += FeedRowSpec("Continue watching", resume, true)
    if (items.size > 1) out += FeedRowSpec("Recently added", items.take(20), false)
    val rated = items.filter { it.optDouble("community_rating", 0.0) >= 6.5 }.sortedByDescending { it.optDouble("community_rating", 0.0) }
    if (rated.size >= 3) out += FeedRowSpec("Top rated", rated.take(20), false)
    val genres = items.flatMap { it.optJSONArray("genres").strings() }.groupingBy { it }.eachCount()
        .filter { it.value >= 2 }.entries.sortedByDescending { it.value }.take(5).map { it.key }
    genres.forEach { g -> out += FeedRowSpec(g, items.filter { g in it.optJSONArray("genres").strings() }.take(20), false) }
    val fresh = items.filter { !it.optBoolean("played") && it.optDouble("played_pct", 0.0) <= 0.0 }
    if (fresh.size >= 3 && fresh.size < items.size) out += FeedRowSpec("Not watched yet", fresh.shuffled(java.util.Random(items.size.toLong())).take(20), false)
    return out
}

@Composable
private fun Hero(id: String, h: JSONObject, onOpen: (JSONObject) -> Unit, onPlay: (JSONObject) -> Unit) {
    val img = JSONObject(h.toString()).put("image", h.optString("backdrop").takeIf { it.isNotBlank() && it != "null" } ?: h.optString("image"))
    Box(Modifier.fillMaxWidth().padding(horizontal = 16.dp).clip(RoundedCornerShape(22.dp)).clickable { onOpen(h) }) {
        Poster(id, img, Modifier.fillMaxWidth().aspectRatio(4f / 3.4f), 900)
        // fade the picture into the theme background so the title stays readable on any image
        Box(Modifier.matchParentSize().background(Brush.verticalGradient(
            0.35f to Color.Transparent, 1f to P.bg.copy(alpha = 0.96f))))
        Column(Modifier.align(Alignment.BottomStart).padding(16.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            Text(h.optString("name"), fontSize = 26.sp, lineHeight = 32.sp, fontWeight = FontWeight.Bold, color = P.text, maxLines = 2, overflow = TextOverflow.Ellipsis)
            val meta = listOfNotNull(h.optInt("year").takeIf { it > 0 }?.toString(),
                h.optJSONArray("genres").strings().take(3).joinToString(" • ").takeIf { it.isNotBlank() },
                h.optDouble("community_rating", 0.0).takeIf { it > 0 }?.let { "★ %.1f".format(it) }).joinToString("   ")
            if (meta.isNotBlank()) Text(meta, fontSize = 12.sp, color = P.mute)
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                val folder = h.optBoolean("is_folder")
                HlButton(if (folder) "▶  Episodes" else if (h.optDouble("resume_s", 0.0) > 30) "▶  Resume" else "▶  Play", fill = true) {
                    if (folder) onOpen(h) else onPlay(h)
                }
                HlButton("ⓘ  Info") { onOpen(h) }
            }
        }
    }
}

/** 2026-12-07 (pick 54): the top title fills most of the screen with its poster, edge to edge, and the picture slides
 *  slower than the page as you scroll (parallax). */
@Composable
private fun CinematicHero(id: String, h: JSONObject, list: LazyListState, onOpen: (JSONObject) -> Unit, onPlay: (JSONObject) -> Unit) {
    val screenH = androidx.compose.ui.platform.LocalConfiguration.current.screenHeightDp
    val img = JSONObject(h.toString()).put("image", h.optString("image").takeIf { it.isNotBlank() && it != "null" } ?: h.optString("backdrop"))
    Box(Modifier.fillMaxWidth().height((screenH * .68f).dp).clip(RoundedCornerShape(bottomStart = 28.dp, bottomEnd = 28.dp)).clickable { onOpen(h) }) {
        Poster(id, img, Modifier.fillMaxSize().graphicsLayer {
            val off = if (list.firstVisibleItemIndex == 1) list.firstVisibleItemScrollOffset.toFloat() else 0f
            translationY = off * .45f
            scaleX = 1.06f; scaleY = 1.06f
        }, 1000)
        Box(Modifier.matchParentSize().background(Brush.verticalGradient(0f to P.bg.copy(alpha = .35f), .3f to Color.Transparent, .62f to Color.Transparent, 1f to P.bg)))
        Column(Modifier.align(Alignment.BottomStart).padding(20.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text(h.optString("name"), fontSize = 32.sp, lineHeight = 39.sp, fontWeight = FontWeight.Bold, color = P.text, maxLines = 2, overflow = TextOverflow.Ellipsis)
            val meta = listOfNotNull(h.optInt("year").takeIf { it > 0 }?.toString(),
                h.optJSONArray("genres").strings().take(3).joinToString(" • ").takeIf { it.isNotBlank() },
                h.optDouble("community_rating", 0.0).takeIf { it > 0 }?.let { "★ %.1f".format(it) }).joinToString("   ")
            if (meta.isNotBlank()) Text(meta, fontSize = 13.sp, color = P.mute)
            h.optString("overview").takeIf { it.isNotBlank() && it != "null" }?.let { Text(it, fontSize = 13.sp, color = P.text.copy(alpha = .85f), maxLines = 3, overflow = TextOverflow.Ellipsis) }
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                val folder = h.optBoolean("is_folder")
                HlButton(if (folder) "▶  Episodes" else if (h.optDouble("resume_s", 0.0) > 30) "▶  Resume" else "▶  Play", fill = true) {
                    if (folder) onOpen(h) else onPlay(h)
                }
                HlButton("ⓘ  Info") { onOpen(h) }
            }
        }
    }
}

@Composable
private fun FeedRow(id: String, title: String, list: List<JSONObject>, wide: Boolean, onOpen: (JSONObject) -> Unit,
                    onLong: (JSONObject) -> Unit, selection: SelectionState<JSONObject>? = null) {
    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Text(title, fontSize = 17.sp, fontWeight = FontWeight.SemiBold, color = P.text, modifier = Modifier.padding(horizontal = 16.dp))
        LazyRow(contentPadding = PaddingValues(horizontal = 14.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            itemsSafe(list, key = { title + it.optString("id") }) { it2 ->
                if (wide) WideCard(id, it2, onOpen) else PosterCard(id, it2, onOpen, onLong, selection)
            }
        }
    }
}

@Composable
@OptIn(androidx.compose.foundation.ExperimentalFoundationApi::class)
private fun PosterCard(id: String, it2: JSONObject, onOpen: (JSONObject) -> Unit, onLong: (JSONObject) -> Unit = {},
                       selection: SelectionState<JSONObject>? = null) {
    val cardModifier = if (selection != null)
        Modifier.width(112.dp).selectionClickable(selection, it2, onClick = { onOpen(it2) }, onLongClick = { onLong(it2) })
    else Modifier.width(112.dp).combinedClickable(onClick = { onOpen(it2) }, onLongClick = { onLong(it2) })
    Column(cardModifier) {
        Box {
            Poster(id, it2, Modifier.fillMaxWidth().aspectRatio(2f / 3f))
            if (selection != null && selection.active) SelectionBadge(selection.isSelected(it2),
                Modifier.align(Alignment.TopStart).padding(5.dp))
            if (it2.optBoolean("played")) Text("✓", color = P.bg, fontSize = 11.sp,
                modifier = Modifier.align(Alignment.TopEnd).padding(5.dp).clip(RoundedCornerShape(8.dp)).background(Good).padding(horizontal = 5.dp))
        }
        val pct = it2.optDouble("played_pct", 0.0)
        if (pct > 0 && !it2.optBoolean("played")) { Spacer(Modifier.height(3.dp)); HlProgress((pct / 100).toFloat()) }
    }
}

@Composable
private fun WideCard(id: String, it2: JSONObject, onOpen: (JSONObject) -> Unit) {
    Column(Modifier.width(210.dp).clickable { onOpen(it2) }, verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Box {
            Poster(id, JSONObject(it2.toString()).put("image", it2.optString("backdrop").ifBlank { it2.optString("image") }),
                Modifier.fillMaxWidth().aspectRatio(16f / 9f), 500)
            Text("▶", fontSize = 18.sp, color = Color.White, modifier = Modifier.align(Alignment.Center)
                .clip(RoundedCornerShape(50)).background(Color.Black.copy(alpha = 0.45f)).padding(horizontal = 14.dp, vertical = 8.dp))
        }
        HlProgress((it2.optDouble("played_pct", 0.0) / 100).toFloat())
        Text(listOfNotNull(it2.optString("series").takeIf { s -> s.isNotBlank() && s != "null" }, it2.optString("name")).joinToString(" · "),
            fontSize = 12.sp, color = P.text, maxLines = 1, overflow = TextOverflow.Ellipsis)
    }
}
