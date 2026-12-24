package dev.homelab.phone

import androidx.compose.runtime.Composable
import androidx.navigation.NavBackStackEntry
import androidx.navigation.NavGraphBuilder
import androidx.navigation.NavHostController
import androidx.navigation.NamedNavArgument
import androidx.navigation.compose.composable

/** Game night is hosted by ServerHub (no nav parameter of its own); this gives its cover-grid button a route. */
internal object AppNavigator { var nav: NavHostController? = null }

/** Pull-to-refresh policy shared by the full phone app and the mini apps (LiteActivity excludes MainActivity). */
internal object RefreshPolicy {
    private val noPull = setOf(
        // already wrapped in their own screen
        "servers", "libraryhub", "fileshub", "serverhub", "watchhub", "readhub",
        // already have a local Refreshable with their own reload action
        "movies", "series", "bookseries", "audiobooks", "library", "health", "videowatcher", "files",
        // immersive: pulling to remount would lose a page, cursor, chat or game
        "read", "play", "jfplay", "fplay", "note", "terminal", "console", "aichat", "aichats", "convert", "retrogame", "page",
        "camera", "scandoc", "queue", "actionsedit", "mediaimport", "opencode", "claudectl",
        // WebTool is the Claude mini app's chat page (and has its own reload) - don't hijack its gestures
        "web",
        // share/setup/search flows are not ordinary content pages
        "add", "settings", "guides", "command", "welcome", "askaccount", "savepage", "ytshare",
        "torrentadd", "sendto", "getmovie", "find", "radarrsearch", "arrsearch", "prowlarr", "pairwords",
    )

    private fun keyOf(route: String): String = route.substringBefore('?').substringBefore('/')

    fun applies(route: String): Boolean = keyOf(route) !in noPull

    /** Mini apps open these as their *main* page. The full phone app either has its own refresh inside the
     *  hub screen or never shows them as a root, so the shared exclusions must not apply to a lite tool root.
     *  Immersive children (read/play/note/aichat/web chat inside the full app) stay excluded below. */
    private val liteToolRoots = setOf("home", "readhub", "library", "aichats", "web")

    fun appliesLite(route: String): Boolean = keyOf(route) in liteToolRoots || applies(route)

    /** A refresh with a server id touches only that server; without one it rebuilds only the visible page.
     *  Neither case resets every route or cancels calls that belong to a long media load. */
    fun reconnectScope(serverId: String?): ReconnectScope =
        if (serverId.isNullOrBlank()) ReconnectScope.PAGE_ONLY else ReconnectScope.SERVER
}

internal enum class ReconnectScope { SERVER, PAGE_ONLY }

/**
 * 2026-11-29 owner: pull-to-refresh must not throw you back to Books, close an opened manga series or lose your
 * place in a list. PageRefresh still remounts the page so its own load effects run, but the state that belongs to
 * the *visit* (an opened series, the chosen library kind, list view choices) is hoisted into a fresh nav-entry
 * ViewModel before the remount, and rememberSaveable state (tabs, scroll) stays in a SaveableStateHolder outside
 * the key. These are pure helpers so the hoist can be unit tested without Compose.
 */
internal object RefreshState {
    const val PAGE_KEY = "page"

    /** Keys that describe where the owner was, not data that a refresh should refetch. */
    private val preservedPrefixes = listOf(
        "opened:",       // MangaScreen: the series whose chapter list is on screen
        "chapters:",     // keep that chapter list mounted while the shelf state reloads
        "note:",
        "similar:",      // the "similar series" panel opened from that series
        "lib-kind:",     // Books / Music kind chosen inside the library
        "lib-kinds:",
        "grid:",         // BooksUi view choices
        "byFolder:",
        "bySeries:",
        "sort:",
        "book-",         // reader preferences (never refreshed, but harmless if seen)
        "manga-detail-scroll:",
        "manga-detail-overlay:",
    )

    /** JellyfinBrowse keeps the folder path and feed position in its nav cache; the shelves are refetched. */
    private val jfVisitSuffixes = listOf(":lib", ":path", ":q", ":sort", ":open", ":browseAll", ":feedScroll")

    internal fun shouldPreserve(key: String): Boolean =
        preservedPrefixes.any { prefix -> key.startsWith(prefix) } ||
            (key.startsWith("jf:") && jfVisitSuffixes.any { suffix -> key.endsWith(suffix) })

    /** What survives a refresh: a new map, so the old nav cache is never mutated mid-composition. */
    internal fun preservedCache(current: Map<String, Any?>): MutableMap<String, Any?> =
        current.filterKeys { key -> shouldPreserve(key) }.toMutableMap()

    internal fun nextTick(tick: Int): Int = tick + 1
}

/** Drop-in replacement for `composable` that adds pull-to-refresh to ordinary pages. Shared by the phone app and
 *  the seven mini apps (LiteActivity excludes the phone's MainActivity). NavHost's builder lambda is deliberately
 *  not composable in Navigation 2.8, so this helper must stay a plain function too; only `content` is composable. */
fun AddRefresh(
    builder: NavGraphBuilder,
    route: String,
    arguments: List<NamedNavArgument> = emptyList(),
    lite: Boolean = false,
    content: @Composable (NavBackStackEntry) -> Unit,
) {
    builder.composable(route, arguments) { entry ->
        val serverId = entry.arguments?.getString("id")
        val wrapped = if (lite) RefreshPolicy.appliesLite(route) else RefreshPolicy.applies(route)
        if (wrapped) PageRefresh(serverId) { content(entry) } else content(entry)
    }
}

/** Every lite route goes through the mini-app policy: a tool's landing page always gets pull-to-refresh,
 *  while readers, players, note editor and an open chat are still left alone. */
fun LiteRefresh(
    builder: NavGraphBuilder,
    route: String,
    arguments: List<NamedNavArgument> = emptyList(),
    content: @Composable (NavBackStackEntry) -> Unit,
) = AddRefresh(builder, route, arguments, lite = true, content)
