package dev.homelab.phone

// Quality-of-life + navigation helpers (owner picks, 2026-12-22). One file so the stores and the little
// composables they need stay together; each is wired into the screens that use them.

import android.content.Context
import androidx.compose.animation.core.animateDpAsState
import androidx.compose.foundation.ScrollState
import androidx.compose.foundation.lazy.LazyListState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

// ------------------------------------------------- NAV pick 2: re-tap a tab to scroll it to the top
object HubReselect {
    val tick = mutableStateMapOf<String, Int>()
    fun bump(route: String) { tick[route] = (tick[route] ?: 0) + 1 }
}

/** A hub screen with a LazyColumn calls this with its list state; re-tapping the live tab glides it to the top. */
@Composable
fun HubScrollTop(route: String, lazy: LazyListState) {
    val t = HubReselect.tick[route] ?: 0
    val first = remember { t }   // coming back to the tab is not a re-tap: it must keep its place
    val scope = rememberCoroutineScope()
    LaunchedEffect(t) { if (t != first) scope.launch { lazy.animateScrollToItem(0) } }
}

/** Same, for a plain verticalScroll() hub. */
@Composable
fun HubScrollTop(route: String, scroll: ScrollState) {
    val t = HubReselect.tick[route] ?: 0
    val first = remember { t }
    val scope = rememberCoroutineScope()
    LaunchedEffect(t) { if (t != first) scope.launch { scroll.animateScrollTo(0) } }
}

/** Drop-in for `rememberScrollState()` in a hub's scrolling column: it also wires re-tap-to-top for that tab. */
@Composable
fun hubScroll(route: String): ScrollState {
    val s = androidx.compose.foundation.rememberScrollState()
    HubScrollTop(route, s)
    return s
}

// ------------------------------------------------- NAV pick 5: one-handed reach (pull the top down)
/** Double-tap the dock to slide the whole page down so the top bar's buttons come to thumb height; it
 *  springs back on the next tap in the freed strip, or when you leave the page. */
object Reach {
    var shift by mutableStateOf(false)
    fun toggle() { shift = !shift }
    fun reset() { shift = false }
}

@Composable
fun reachOffset(): androidx.compose.ui.unit.Dp {
    val d by animateDpAsState(if (Reach.shift) 300.dp else 0.dp, label = "reach")
    return d
}

// ------------------------------------------------- QoL pick 3: search remembers recent queries
/** Newest first; a longer query replaces the half-typed ones it grew from ("nar" goes when "naruto" is searched). Pure. */
internal fun mergeRecent(old: List<String>, q: String, max: Int = 8): List<String> {
    val t = q.trim().replace(Regex("\\s+"), " ")
    if (t.length < 2) return old
    return (listOf(t) + old.filterNot { t.startsWith(it, ignoreCase = true) }).take(max)
}

object SearchHistory {
    private fun sp() = Repo.app.getSharedPreferences("search_recent", Context.MODE_PRIVATE)
    fun recent(kind: String): List<String> = (sp().getString(kind, "") ?: "").split("\n").filter { it.isNotBlank() }
    fun add(kind: String, q: String) = sp().edit().putString(kind, mergeRecent(recent(kind), q).joinToString("\n")).apply()
    fun clear(kind: String) = sp().edit().remove(kind).apply()
    /** A recent search that was tapped: the open search box takes it. */
    var tapped by mutableStateOf<String?>(null)
}

/** The search box of a page takes a tapped recent search. */
@Composable
fun TakeRecentSearch(set: (String) -> Unit) {
    val t = SearchHistory.tapped
    LaunchedEffect(t) { if (t != null) { SearchHistory.tapped = null; set(t) } }
}

/** Remembers [typing] once it has stood still for a moment. */
@Composable
fun RememberSearch(kind: String, typing: String) {
    LaunchedEffect(kind, typing) { if (typing.trim().length >= 2) { delay(2_000); SearchHistory.add(kind, typing) } }
}

@Composable
fun RecentSearches(kind: String) {
    var list by remember(kind) { mutableStateOf(SearchHistory.recent(kind)) }
    if (list.isEmpty()) return
    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
        Box(Modifier.weight(1f)) { GroupLbl("Recent searches") }
        Text("Clear", fontSize = 12.sp, color = ThemeState.palette.acc,
            modifier = Modifier.clip(RoundedCornerShape(8.dp)).clickable { Haptics.tap(); SearchHistory.clear(kind); list = emptyList() }.padding(8.dp))
    }
    WordRow(list, { it }) { SearchHistory.tapped = it }
}

/** Small tappable words (recent searches, recently opened); a long one ends in … */
@Composable
private fun <T> WordRow(items: List<T>, label: (T) -> String, onTap: (T) -> Unit) {
    val p = ThemeState.palette
    Row(Modifier.fillMaxWidth().sideScroll(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        items.forEach { item ->
            Text(label(item), fontSize = 13.sp, color = p.text, maxLines = 1, overflow = TextOverflow.Ellipsis,
                modifier = Modifier.widthIn(max = 220.dp).clip(RoundedCornerShape(50)).background(p.fill)
                    .clickable { Haptics.tap(); onTap(item) }.padding(horizontal = 14.dp, vertical = 9.dp))
        }
    }
}

// ------------------------------------------------- QoL pick 2: recently opened, as a row on Home
data class RecentItem(val label: String, val route: String)

/** The newest first, one entry per page. Pure. */
internal fun mergeOpened(old: List<RecentItem>, label: String, route: String, max: Int = 12): List<RecentItem> {
    val l = label.trim().replace("\n", " ").replace("\t", " ")
    if (l.isEmpty() || route.isBlank()) return old
    return (listOf(RecentItem(l, route)) + old.filter { it.route != route }).take(max)
}

object RecentOpened {
    private fun sp() = Repo.app.getSharedPreferences("recent_open", Context.MODE_PRIVATE)
    var items by mutableStateOf<List<RecentItem>>(emptyList())
        private set
    private var loaded = false
    fun load() {
        if (loaded) return
        loaded = true
        items = (sp().getString("v", "") ?: "").split("\n").mapNotNull {
            val p = it.split("\t"); if (p.size == 2 && p[1].isNotBlank()) RecentItem(p[0], p[1]) else null
        }
    }
    fun push(label: String, route: String) {
        load()
        items = mergeOpened(items, label, route)
        sp().edit().putString("v", items.joinToString("\n") { "${it.label}\t${it.route}" }).apply()
    }
    fun forget() { load(); items = emptyList(); sp().edit().remove("v").apply() }
}

/** A details page calls this once its title is known. */
@Composable
fun RememberOpened(title: String?, route: String) {
    LaunchedEffect(title, route) { if (!title.isNullOrBlank()) RecentOpened.push(title, route) }
}

/** Home: the last things opened on this server, one tap away. */
@Composable
fun RecentOpenedRow(serverId: String, nav: NavHostController) {
    LaunchedEffect(Unit) { RecentOpened.load() }
    val enc = android.net.Uri.encode(serverId)
    val mine = RecentOpened.items.filter { "/$enc/" in it.route || it.route.endsWith("/$enc") }.take(8)
    if (mine.isEmpty()) return
    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            Box(Modifier.weight(1f)) { GroupLbl("Recently opened") }
            Text("Clear", fontSize = 12.sp, color = ThemeState.palette.acc,
                modifier = Modifier.clip(RoundedCornerShape(8.dp)).clickable { Haptics.tap(); RecentOpened.forget() }.padding(8.dp))
        }
        WordRow(mine, { it.label }) { nav.navigate(it.route) }
    }
}

// ------------------------------------------------- QoL pick 4: hold a media tile to peek at what you were in the middle of
/** Which Continue cards belong to a tile, by the page they open. Pure. */
internal fun peekMatches(label: String, route: String): Boolean = when (label) {
    "Movies", "Series", "Watch" -> route.startsWith("movies/")
    "Books", "Audiobooks" -> route.startsWith("read/") && "/books/" in route
    "Manga" -> route.startsWith("read/") && "/manga/" in route
    "Read" -> route.startsWith("read/")
    else -> false
}

@Composable
fun TilePeek(label: String, onDismiss: () -> Unit) {
    val nav = AppNavigator.nav ?: return
    val sid = Focus.resolve(Repo.servers.value, Repo.links.value)?.id ?: return
    val cards = remember(label, sid) { ContinueCache.get(sid).filter { peekMatches(label, it.route) }.take(3) }
    if (cards.isEmpty()) return
    val p = ThemeState.palette
    GroupLbl("Continue")
    cards.forEach { c ->
        Row(Modifier.fillMaxWidth().clip(RoundedCornerShape(12.dp)).clickable { Haptics.tap(); onDismiss(); nav.navigate(c.route) }
            .padding(vertical = 6.dp), verticalAlignment = Alignment.CenterVertically) {
            c.art(Modifier.size(40.dp, 60.dp).clip(RoundedCornerShape(8.dp)))
            Column(Modifier.weight(1f).padding(start = 12.dp)) {
                Text(c.title, fontSize = 15.sp, color = p.text, maxLines = 1, overflow = TextOverflow.Ellipsis)
                Text(c.line, fontSize = 12.sp, color = p.mute, maxLines = 1, overflow = TextOverflow.Ellipsis)
            }
        }
    }
}

// ------------------------------------------------- QoL pick 5: a per-server accent colour
/** Each colour has a shade for dark looks and one for light looks, so words in it stay readable on both. */
object ServerAccent {
    class Shade(val name: String, val dark: Color, val light: Color)
    val SHADES = listOf(
        Shade("Blue", Color(0xFF8DB4FF), Color(0xFF2456C8)), Shade("Teal", Color(0xFF5FD9C6), Color(0xFF0B6E60)),
        Shade("Green", Color(0xFF8FD67F), Color(0xFF2F6B22)), Shade("Amber", Color(0xFFFFC05C), Color(0xFF8A5300)),
        Shade("Red", Color(0xFFFF9A8C), Color(0xFFB3261E)), Shade("Pink", Color(0xFFFF9CCB), Color(0xFFA6246B)),
        Shade("Purple", Color(0xFFC4A8FF), Color(0xFF6236C4)))
    private fun sp() = Repo.app.getSharedPreferences("server_accent", Context.MODE_PRIVATE)
    /** The picked colour's name, "" = the look's own colour. */
    fun get(serverId: String): String = sp().getString(serverId, "") ?: ""
    fun shade(serverId: String): Shade? = get(serverId).let { n -> SHADES.firstOrNull { it.name == n } }
    fun set(serverId: String, name: String) {
        sp().edit().apply { if (name.isBlank()) remove(serverId) else putString(serverId, name) }.apply()
        if (shownFor == serverId) current = shade(serverId)
    }
    /** The shade of the server on screen; the palette reads it. */
    var current by mutableStateOf<Shade?>(null)
        private set
    private var shownFor = ""
    fun show(serverId: String?) { shownFor = serverId.orEmpty(); current = serverId?.let { shade(it) } }
}

@Composable
fun ServerAccentDialog(serverId: String, name: String, onDismiss: () -> Unit) {
    var now by remember { mutableStateOf(ServerAccent.get(serverId)) }
    val p = ThemeState.palette
    AlertDialog(onDismissRequest = onDismiss, title = { Text("Colour of $name") }, text = {
        Column {
            (listOf("" to p.mute) + ServerAccent.SHADES.map { it.name to if (p.dark) it.dark else it.light }).forEach { (n, c) ->
                Row(Modifier.fillMaxWidth().clip(RoundedCornerShape(12.dp)).clickable { Haptics.tap(); now = n; ServerAccent.set(serverId, n) }
                    .padding(vertical = 10.dp, horizontal = 4.dp), verticalAlignment = Alignment.CenterVertically) {
                    Box(Modifier.size(22.dp).clip(RoundedCornerShape(50)).background(c))
                    Text(n.ifBlank { "The look's own colour" }, fontSize = 15.sp, modifier = Modifier.weight(1f).padding(start = 12.dp))
                    if (n == now) Text("✓", fontSize = 16.sp)
                }
            }
        }
    }, confirmButton = { TextButton(onClick = onDismiss) { Text("Done") } })
}

// ------------------------------------------------- QoL pick 7: clear all alerts
@Composable
fun ClearAllAlerts(serverId: String, alerts: List<Alert>, onDone: () -> Unit = {}) {
    if (alerts.size < 2) return
    val confirm = rememberConfirm()
    Text("Clear all", fontSize = 13.sp, color = ThemeState.palette.acc, modifier = Modifier.clip(RoundedCornerShape(8.dp))
        .clickable { confirm.ask("Hide all ${alerts.size} alerts? \"Hidden warnings · show\" on Home brings them back.") { AlertHides.dismissAll(serverId, alerts); onDone() } }
        .padding(8.dp))
}
