package dev.homelab.phone

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.coroutineScope
import org.json.JSONObject

private class GetApp(val key: String, val pkg: String, val name: String, val what: String, val icon: String)

private val GET_APPS = listOf(
    GetApp("notes", "dev.homelab.notes", "Homelab Notes", "Notes with checklists, pictures and handwriting, synced with your server.", Ico.NOTES),
    GetApp("books", "dev.homelab.books", "Homelab Books", "Read epub, mobi, azw3, pdf and comics from your server's library.", Ico.BOOKS),
    GetApp("gallery", "dev.homelab.gallery", "Homelab Gallery", "Your photos and videos: month grid, editor, albums, faces, search, upload.", Ico.PHOTO),
    GetApp("claude", "dev.homelab.claude", "Homelab Claude", "Chat with Claude on your server.", Ico.CLAUDE),
    GetApp("music", "dev.homelab.music", "Homelab Music", "Your music library and playlists, with the same player as the full app.", Ico.MUSIC),
    GetApp("video", "dev.homelab.video", "Homelab Video", "Films, series, anime and YouTube videos from your server, in one small app.", Ico.MOVIES),
    GetApp("localai", "dev.homelab.localai", "Homelab Local AI", "Private chat with the AI on your gaming PC or server. Same chat as the full app, in its own install.", Ico.CLAUDE),
    GetApp("t1000", "dev.t1000e.companion", "T1000 Companion", "Your T1000-E cards: messages, map, personal mesh, find.", Ico.LOCATE),
    GetApp("phone", "dev.homelab.phone", "Homelab (this app)", "The full app: servers, media, cloud, locate, command.", Ico.BASE),
)

/**
 * "Get apps": every Homelab app the server offers, with what is installed on this phone. Tap to download it from the
 * server (over the encrypted channel, checked with SHA-256) and install it. Works for any paired phone.
 */
@Composable
fun GetAppsScreen(id: String, nav: NavHostController) {
    val ctx = LocalContext.current
    val r = rememberRunner()
    val status by Updater.status.collectAsState()
    var offered by remember { mutableStateOf<Map<String, JSONObject>>(emptyMap()) }
    var tick by remember { mutableIntStateOf(0) }
    LaunchedEffect(id, tick) {
        r.run { offered = coroutineScope { GET_APPS.map { a -> async { a.key to (Repo.appLatest(id, a.key) ?: JSONObject()) } }.awaitAll().toMap() } }
    }
    Column(Modifier.fillMaxSize()) {
        HlBackHeader("Get apps", { nav.popBackStack() }, kicker = "Server // Apps")
        Column(Modifier.weight(1f).verticalScroll(rememberScrollState()).padding(horizontal = 16.dp).padding(bottom = 16.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp)) {
            Lbl("Small separate apps from your own server. No store, no account: they pair with the same server.")
            GET_APPS.forEach { a ->
                val o = offered[a.key]
                val have = o?.optBoolean("has_apk") == true
                val code = o?.optLong("version_code") ?: 0L
                val mine = Updater.installedApp(ctx, a.pkg)
                Panel {
                    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                        LineIcon(a.icon, ThemeState.palette.acc, 30.dp)
                        Column(Modifier.weight(1f)) {
                            Text(a.name, fontWeight = androidx.compose.ui.text.font.FontWeight.SemiBold)
                            Text(a.what, fontSize = 12.sp, color = ThemeState.palette.mute)
                            Text(when {
                                o == null -> "…"
                                !have -> "Not on the server yet"
                                mine == null -> "Version ${o.optString("version_name")} · not installed"
                                mine.first >= code -> "Installed ${mine.second} · up to date"
                                else -> "Installed ${mine.second} · ${o.optString("version_name")} available"
                            }, fontSize = 11.sp, color = ThemeState.palette.mute)
                        }
                    }
                    if (have && (mine == null || mine.first < code)) {
                        Spacer(Modifier.height(8.dp))
                        HlButton(if (mine == null) "Download and install" else "Update", fill = true, enabled = !r.busy) {
                            if (!Updater.mayInstall(ctx)) { ctx.startActivity(Updater.allowIntent(ctx)); return@HlButton }
                            val s = Repo.server(id) ?: return@HlButton
                            r.run { Updater.status.value = Updater.getApp(ctx, s, a.key, a.pkg); tick++ }
                        }
                    }
                }
            }
            status?.let { Text(it, fontSize = 13.sp, color = Good) }
            r.error?.let { ErrorFix(it, 13.sp) }
            Lbl("First time: Android asks you to allow installs from Homelab, then to confirm each install. " +
                "An app you installed before from another source may need to be uninstalled once if it was signed with a different key.")
        }
    }
}
