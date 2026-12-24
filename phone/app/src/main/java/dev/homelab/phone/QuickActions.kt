package dev.homelab.phone

import android.content.Context
import android.net.Uri
import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.ui.platform.LocalContext
import androidx.navigation.NavHostController
import kotlinx.coroutines.launch

/** One thing a Home tile can do. The old Quick actions screen is gone; these now live in "Yours". */
internal class QuickDef(val key: String, val label: String, val icon: String, val go: () -> Unit)

internal val DEFAULT_QUICK_KEYS = listOf("wake", "notes", "books", "movies", "claude", "files", "locate", "cloud")

/**
 * The old per-server Quick actions choice. Kept only so [TilePins] can move each saved action into Home once;
 * the old preferences are never deleted.
 */
internal object QuickPrefs {
    private fun sp(ctx: Context) = ctx.getSharedPreferences("quick", Context.MODE_PRIVATE)
    fun get(ctx: Context, server: String): List<String> =
        sp(ctx).getString("k:$server", null)?.split('|')?.filter { it.isNotBlank() } ?: DEFAULT_QUICK_KEYS
}

/** Turns an old quick-action key into a permanent Home pin token, and back into the matching tile. */
internal object QuickPins {
    fun fromKey(key: String, server: String): String = when {
        key.startsWith("f:") -> key                       // a feature keeps its exact search name
        key.startsWith("act:") -> action(server, key.removePrefix("act:"))
        else -> "q:$key"                                   // a built-in keeps its old behaviour
    }

    fun of(def: QuickDef, server: String): String = fromKey(def.key, server)

    fun action(server: String, id: String): String =
        "act:${Uri.encode(server)}:${Uri.encode(id)}"

    fun parseAction(token: String): Pair<String, String>? {
        val rest = token.removePrefix("act:")
        val cut = rest.indexOf(':')
        if (cut < 0) return null
        return Uri.decode(rest.substring(0, cut)) to Uri.decode(rest.substring(cut + 1))
    }
}

/** Every tile Home can show: built-in actions, this server's own actions, and every app feature. */
@Composable
internal fun rememberQuickDefs(s: Server, actions: List<Action>, nav: NavHostController, toast: (String) -> Unit): List<QuickDef> {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    val confirm = rememberConfirm()
    val id = Uri.encode(s.id)
    fun hub(h: Hub) { Focus.id = s.id; nav.toHub(h) }
    val builtin = listOf(
        QuickDef("wake", "Wake", Ico.WAKE) { scope.launch { toast(if (s.game) { Repo.wakeAndPrepare(s.id); "Waking ${s.name}…" } else Lan.wake(ctx, s)) } },
        QuickDef("claude", "Claude", Ico.CLAUDE) { Focus.id = s.id; nav.navigate("server/$id?tab=10") },
        QuickDef("cloud", "Media", Ico.BOOKS) { hub(Hub.WATCH) },
        QuickDef("locate", "Locate", Ico.LOCATE) { nav.navigate("locate") },
        QuickDef("notes", "Notes", Ico.NOTES) { nav.navigate("notes/$id") },
        QuickDef("books", "Books", Ico.BOOKS) { nav.navigate("library/$id/books") },
        QuickDef("movies", "Movies", Ico.MOVIES) { nav.navigate("library/$id/movies") },
        QuickDef("music", "Music", Ico.MUSIC) { nav.navigate("library/$id/music") },
        QuickDef("gallery", "Gallery", Ico.PHOTO) { nav.navigate("gallery/$id") },
        QuickDef("files", "Files", Ico.FOLDER) { nav.navigate("cloud/$id") },
        QuickDef("pages", "Saved pages", Ico.DOWNLOAD) { nav.navigate("pages/$id") },
        QuickDef("camera", "Camera", Ico.CAMERA) { nav.navigate("camera/$id") },
        QuickDef("screens", "Screens", Ico.SCREEN) { nav.navigate("screens/$id") },
        QuickDef("protect", "Protection", Ico.PROTECT) { nav.navigate("protect/$id") },
        QuickDef("terminal", "Terminal", Ico.TERMINAL) { nav.navigate("terminal/$id") },
        QuickDef("apps", "Get apps", Ico.DOWNLOAD) { nav.navigate("getapps/$id") },
    )
    val mine = actions.map { a ->
        QuickDef("act:${a.id}", a.name, Ico.BOLT) {
            val run = { scope.launch { runCatching { nav.navigate("job/$id/${Uri.encode(Repo.runAction(s.id, a.id))}") }.onFailure { toast(it.message ?: "Failed") } }; Unit }
            if (a.confirm) confirm.ask("Run “${a.name}”?") { run() } else run()
        }
    }
    // Every feature can still be a tile, exactly as it could from the old Quick actions picker.
    val plain = remember { FEATURES.filter { f -> builtin.none { it.label.equals(f.name.substringBefore(" ("), true) } } }
    val features = plain
        .map { f -> QuickDef("f:" + f.name, f.name.substringBefore(" (").substringBefore(" /"), f.icon) { nav.openFeature(ctx, s, f) } }
    return builtin + features + mine
}

// key -> label for the built-in quick tiles in rememberQuickDefs' `builtin` list. Several keys differ from the
// label ("cloud" shows as "Media", "pages" as "Saved pages", "protect" as "Protection", "apps" as "Get apps"), so a
// tile long-pressed from a feature grid - which knows only its label - must be mapped back to its real q:<key> pin,
// or it can never be recognised as pinned or taken off Home. 2026-12-22 (owner: "I can't take off media from the
// home page"). Keep this in sync with that builtin list.
internal val BUILTIN_QUICK_LABEL = mapOf(
    "wake" to "Wake", "claude" to "Claude", "cloud" to "Media", "locate" to "Locate", "notes" to "Notes",
    "books" to "Books", "movies" to "Movies", "music" to "Music", "gallery" to "Gallery", "files" to "Files",
    "pages" to "Saved pages", "camera" to "Camera", "screens" to "Screens", "protect" to "Protection",
    "terminal" to "Terminal", "apps" to "Get apps",
)

/** The pin token to add for a Home tile known only by its [label]: a built-in quick tile keeps its q:<key> token
 *  (so it still resolves and renders in "Yours"), everything else is pinned by its label as before. */
internal fun preferredPinToken(label: String): String =
    BUILTIN_QUICK_LABEL.entries.firstOrNull { it.value == label }?.let { "q:${it.key}" } ?: label

/** True if a tile with this [label] already sits in "Yours", whatever token form it was pinned as (q:<key> too). */
internal fun isHomePinned(label: String): Boolean =
    TilePins.pins.any { it == label || it == "f:$label" ||
        (it.startsWith("q:") && (it.removePrefix("q:") == label.lowercase() || BUILTIN_QUICK_LABEL[it.removePrefix("q:")] == label)) }
