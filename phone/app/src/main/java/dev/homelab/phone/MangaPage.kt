package dev.homelab.phone

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.MoreVert
import androidx.compose.material.icons.filled.Search
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import org.json.JSONObject

/*
 * 2026-12-23 (owner: "join both of the manga info pages from the search and just clicking on it from the manga page, and make
 * them look more like the Atsu setup"; preview approved): the pieces of the ONE manga page. Every way in goes through
 * MangaDetailsScreen: a series you have shows MangaScreen(only = it), another one shows the same page with Follow in the bar.
 */

private val P get() = ThemeState.palette

/** The facts on the page, worked out apart from the screen so they can be tested. */
internal object MangaFacts {
    private fun text(o: JSONObject?, k: String) = o?.opt(k)?.takeIf { it != JSONObject.NULL }?.toString()?.trim().orEmpty().let { if (it == "null" || it == "0") "" else it }

    /** How many chapters: what is listed here, or the site's own count when that is higher. */
    fun chapters(info: JSONObject?, listed: Int): Int =
        maxOf(listed, listOf("chapters", "total_chapters").mapNotNull { text(info, it).toDoubleOrNull()?.toInt() }.maxOrNull() ?: 0)

    /** Minutes for the whole series: the site's own number, else about 2.4 minutes a chapter (what Atsu's readers take). */
    fun readMinutes(info: JSONObject?, chapters: Int): Int = (info?.optInt("read_min") ?: 0).takeIf { it > 0 } ?: Math.round(chapters * 2.4f)

    fun duration(min: Int): String = if (min >= 60) "~${min / 60}h" + (if (min % 60 > 0) " ${min % 60}m" else "") else "~${min}m"

    /** (icon, strong part, rest) for the line under the tags. */
    fun stats(info: JSONObject?, listed: Int): List<Triple<String, String, String>> {
        val n = chapters(info, listed)
        val rating = info?.optDouble("rating", 0.0)?.takeIf { !it.isNaN() && it > 0 }
        val follows = info?.optInt("follows") ?: 0
        return listOfNotNull(
            rating?.let { Triple(STAR, String.format(java.util.Locale.US, "%.2f", it).trimEnd('0').trimEnd('.'), "/10") },
            if (follows > 0) Triple(HEART, MangaInfo.compact(follows), " follows") else null,
            if (n > 0) Triple(PAGES, "$n", if (n == 1) " chapter" else " chapters") else null,
            if (n > 0) Triple(CLOCK, duration(readMinutes(info, n)), " read time") else null,
        )
    }

    /** TYPE / STATUS / YEAR / AUTHORS, only the ones that are known. */
    fun columns(info: JSONObject?): List<Pair<String, String>> = listOf(
        "TYPE" to text(info, "type"),
        "STATUS" to text(info, "status").replace('_', ' ').replaceFirstChar { it.uppercase() },
        "YEAR" to text(info, "year"),
        "AUTHORS" to text(info, "author"),
    ).filter { it.second.isNotBlank() }

    /** Genres (bright) and the other tags (dim). An older server sends one list: then all of it counts as genres. */
    fun tags(info: JSONObject?): Pair<List<String>, List<String>> {
        val g = info?.optJSONArray("genres").strings()
        val all = info?.optJSONArray("tags").strings()
        val rest = info?.optJSONArray("themes").strings()
        return if (g.isEmpty() && rest.isEmpty()) all to emptyList() else g to rest.filter { it !in g }
    }

    /** Every other name, without the ones already in the title. */
    fun otherNames(info: JSONObject?, vararg shown: String): List<String> {
        val have = shown.map { it.trim().lowercase() }.toSet()
        return (info?.optJSONArray("names").strings() + info?.optJSONArray("alt").strings() + text(info, "title"))
            .map { it.trim() }.filter { it.isNotBlank() && it.lowercase() !in have }.distinctBy { it.lowercase() }
    }

    /** (big name, smaller name under it): the Japanese name on top, the English one under it, like the search. */
    fun titles(info: JSONObject?, title: String, english: String): Pair<String, String> {
        val top = text(info, "title_top").ifBlank { title.ifBlank { english } }.ifBlank { text(info, "title") }
        val sub = text(info, "title_sub").ifBlank { english }
        return top to (if (sub.equals(top, true)) "" else sub)
    }

    /** The series of yours that this page is about: the same id, else exactly the same name. */
    fun mine(rows: List<JSONObject>, mid: String, info: JSONObject?): JSONObject? {
        rows.firstOrNull { it.optString("mid") == mid || it.optString("id") == mid || it.optString("mdx") == mid }?.let { return it }
        val want = listOf(text(info, "title"), text(info, "title_top")).map(MangaOpen::norm).filter { it.isNotBlank() }.toSet()
        return rows.firstOrNull { s -> listOf(s.optString("title"), s.optString("title_en")).map(MangaOpen::norm).any { it in want } }
    }

    const val STAR = "M12 3.5l2.6 5.4 5.9.8-4.3 4.1 1 5.9L12 16.900l-5.200 2.800 1-5.900L3.500 9.700l5.900-.8z"
    const val HEART = "M12 20s-7-4.500-7-10a4 4 0 0 1 7-2.500A4 4 0 0 1 19 10c0 5.500-7 10-7 10z"
    const val PAGES = "M6 3.500h12v17H6zM9 8h6M9 12h6"
    const val CLOCK = "M3.500 12a8.500 8.500 0 1 0 17 0a8.500 8.500 0 1 0 -17 0M12 7v5l3 2"
    const val MARK = "M7 4h10v16l-5-4-5 4z"
    const val LIST = "M5 7h14M5 12h14M5 17h14"
    const val BOOK = "M12 6.500C10 5 7 4.500 3.500 4.500v13.500c3.500 0 6.500.5 8.500 2 2-1.500 5-2 8.500-2V4.500C17 4.500 14 5 12 6.500zM12 6.500V20"
}

/** Back, the name once the big one has scrolled away, search in the chapters, and the menu. */
@Composable
internal fun MangaTop(title: String, onBack: () -> Unit, onFind: (() -> Unit)?, menu: @Composable ColumnScope.(close: () -> Unit) -> Unit) {
    var open by remember { mutableStateOf(false) }
    Row(Modifier.fillMaxWidth().statusBarsPadding().padding(vertical = 8.dp), verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(10.dp)) {
        IconBox(Icons.AutoMirrored.Filled.ArrowBack, "Back", onBack)
        Text(title, Modifier.weight(1f), fontSize = 17.sp, fontWeight = FontWeight.Bold, color = P.text, maxLines = 1, overflow = TextOverflow.Ellipsis)
        onFind?.let { IconBox(Icons.Filled.Search, "Search in chapters", it) }
        Box {
            IconBox(Icons.Filled.MoreVert, "More") { open = true }
            DropdownMenu(open, { open = false }) { menu { open = false } }
        }
    }
}

@Composable
internal fun MangaMenuItem(text: String, go: () -> Unit) = DropdownMenuItem(text = { Text(text) }, onClick = go)

/** Cover and names, tags, numbers, facts, other names and the story - in the order Atsu has them. [extra] shows when the story is open. */
@OptIn(ExperimentalLayoutApi::class)
@Composable
internal fun MangaHead(id: String, mid: String, title: String, english: String, info: JSONObject?, listed: Int, extra: @Composable () -> Unit = {}) {
    val (top, sub) = MangaFacts.titles(info, title, english)
    val (genres, themes) = remember(info) { MangaFacts.tags(info) }
    var allTags by remember(mid) { mutableStateOf(false) }
    var allNames by remember(mid) { mutableStateOf(false) }
    var allText by remember(mid) { mutableStateOf(false) }
    Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(14.dp)) {
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(15.dp), verticalAlignment = Alignment.Bottom) {
            MangaCover(id, mid, top, Modifier.width(122.dp).then(if (P.glass) Modifier.posterGlow(P.acc) else Modifier))
            Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                Text(top, fontSize = if (top.length > 60) 19.sp else if (top.length > 34) 22.sp else 26.sp, lineHeight = if (top.length > 60) 23.sp else if (top.length > 34) 26.sp else 30.sp,
                    fontWeight = FontWeight.Bold, color = P.text, maxLines = 5, overflow = TextOverflow.Ellipsis)
                if (sub.isNotBlank()) Text(sub, fontSize = 15.sp, lineHeight = 19.sp, fontWeight = FontWeight.Light, color = P.text.copy(alpha = .8f), maxLines = 3, overflow = TextOverflow.Ellipsis)
            }
        }
        if (genres.isNotEmpty() || themes.isNotEmpty()) {
            val few = (8 - genres.size).coerceAtLeast(2)
            FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                genres.forEach { TagChip(it, true) }
                (if (allTags) themes else themes.take(few)).forEach { TagChip(it, false) }
                if (themes.size > few) TagChip(if (allTags) "Fewer tags" else "All tags ›", true) { allTags = !allTags }
            }
        }
        val stats = MangaFacts.stats(info, listed)
        if (stats.isNotEmpty()) FlowRow(horizontalArrangement = Arrangement.spacedBy(14.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            stats.forEach { (icon, strong, rest) ->
                Row(verticalAlignment = Alignment.CenterVertically) {
                    LineIcon(icon, P.mute, 17.dp, 24f)
                    Spacer(Modifier.width(5.dp))
                    Text(strong, fontSize = 14.5.sp, fontWeight = FontWeight.SemiBold, color = P.text)
                    Text(rest, fontSize = 14.5.sp, color = P.mute)
                }
            }
        }
        val facts = MangaFacts.columns(info)
        if (facts.isNotEmpty()) Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(20.dp)) {
            facts.forEach { (k, v) ->
                Column(if (k == "AUTHORS") Modifier.weight(1f) else Modifier) { FactName(k); Text(v, fontSize = 14.5.sp, color = P.text, maxLines = 2, overflow = TextOverflow.Ellipsis) }
            }
        }
        val names = remember(info, top, sub) { MangaFacts.otherNames(info, top, sub) }
        if (names.isNotEmpty()) Row(Modifier.fillMaxWidth().clickable { allNames = !allNames }, verticalAlignment = Alignment.Bottom) {
            Column(Modifier.weight(1f)) {
                FactName("OTHER NAMES")
                Text(names.joinToString(if (allNames) "\n" else ", "), fontSize = 14.5.sp, color = P.text, maxLines = if (allNames) 40 else 1, overflow = TextOverflow.Ellipsis)
            }
            Text(if (allNames) "⌃" else "›", fontSize = 18.sp, color = P.mute, modifier = Modifier.padding(start = 10.dp))
        }
        val story = info?.optString("synopsis").orEmpty().ifBlank { info?.optString("description").orEmpty() }.trim()
        if (story.isNotBlank()) Column(Modifier.fillMaxWidth().clickable { allText = !allText }, horizontalAlignment = Alignment.CenterHorizontally) {
            val long = story.length > 190
            val ink = P.text.copy(alpha = .9f)
            // the last lines fade out by the text's own colour, so any background shows through
            Text(story, Modifier.fillMaxWidth(), fontSize = 14.sp, lineHeight = 21.sp, maxLines = if (allText || !long) 200 else 5,
                style = if (allText || !long) TextStyle(color = ink) else TextStyle(brush = Brush.verticalGradient(.4f to ink, 1f to Color.Transparent)))
            if (long) Text(if (allText) "Read less ⌃" else "Read more ⌄", fontSize = 14.sp, fontWeight = FontWeight.SemiBold, color = P.text, modifier = Modifier.padding(top = 2.dp))
        }
        if (allText || story.length <= 190) extra()
    }
}

@Composable
private fun FactName(text: String) = Text(text, fontSize = 11.5.sp, letterSpacing = .4.sp, fontWeight = FontWeight.Bold, color = P.mute)

@Composable
private fun TagChip(text: String, bright: Boolean, onClick: (() -> Unit)? = null) =
    Text(text, fontSize = 13.sp, fontWeight = if (bright) FontWeight.Medium else FontWeight.Normal, color = if (bright) P.text else P.mute, maxLines = 1, overflow = TextOverflow.Ellipsis,
        modifier = Modifier.clip(RoundedCornerShape(9.dp)).background(P.text.copy(alpha = if (bright) .16f else .07f))
            .then(if (onClick != null) Modifier.clickable(onClick = onClick) else Modifier).padding(horizontal = 10.dp, vertical = 5.dp))

/** The bar that stays at the bottom: what this series is to you, jump to the chapters, and read. */
@Composable
internal fun MangaBar(left: String, onLeft: (() -> Unit)?, onList: () -> Unit, main: String, mainOn: Boolean = true, onMain: () -> Unit) {
    val shape = RoundedCornerShape(14.dp)
    @Composable fun side(m: Modifier, go: () -> Unit, c: @Composable () -> Unit) = Row(m.height(50.dp).clip(shape).background(P.surf.copy(alpha = .9f))
        .clickable { Haptics.tap(); go() }, verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.Center) { c() }
    Row(Modifier.fillMaxWidth().padding(vertical = 10.dp), horizontalArrangement = Arrangement.spacedBy(9.dp)) {
        if (left.isNotBlank() && onLeft != null) side(Modifier.weight(.72f), onLeft) {
            LineIcon(MangaFacts.MARK, P.text, 20.dp, 24f); Spacer(Modifier.width(7.dp))
            Text(left, fontSize = 15.sp, fontWeight = FontWeight.Medium, color = P.text, maxLines = 1, overflow = TextOverflow.Ellipsis)
        }
        side(Modifier.width(52.dp), onList) { LineIcon(MangaFacts.LIST, P.text, 20.dp, 24f) }
        Row(Modifier.weight(1f).height(50.dp).alpha(if (mainOn) 1f else .45f).clip(shape).background(P.acc).clickable(enabled = mainOn) { Haptics.tap(); onMain() },
            verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.Center) {
            LineIcon(MangaFacts.BOOK, P.bg, 20.dp, 24f); Spacer(Modifier.width(8.dp))
            Text(main, fontSize = 15.5.sp, fontWeight = FontWeight.Bold, color = P.bg, maxLines = 1, overflow = TextOverflow.Ellipsis)
        }
    }
}

/** Like / Want to read: kept on the computer's list, nothing is downloaded. Returns (key, status, message); the same tap again takes it off. */
internal suspend fun mangaSaveToggle(id: String, mid: String, m: JSONObject, status: String, key: String, now: String, state: BookState): Triple<String, String, String> {
    if (key.isNotBlank() && now == status) {
        Repo.mangaLikeRemove(id, key)
        return Triple("", "", "Removed from your saved list.")
    }
    val r = Repo.mangaLikeAdd(id, mid, m.optString("title").ifBlank { mid }, m.optString("cover"), m.optString("url"), status)
    // The phone's own like too, so For you still learns from it.
    runCatching { state.load() }
    val box = state.prefs.optJSONObject("liked") ?: JSONObject().also { state.prefs.put("liked", it) }
    box.put(mid, true)
    runCatching { state.save() }
    return Triple(r?.optString("key").orEmpty().ifBlank { if (mid.contains(":")) mid else "mangadex:$mid" }, status,
        if (status == "want") "Saved to Want to read — nothing was downloaded." else "Saved to Liked — nothing was downloaded.")
}
