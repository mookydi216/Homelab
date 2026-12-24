package dev.homelab.phone

import android.net.Uri
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Scaffold
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController

private val P get() = ThemeState.palette

/** A tiny built-in program: no server service, just a list of files to play through the existing stream player. */
private data class ProgramDef(val kind: String, val name: String, val blurb: String, val tag: String)

private val PROGRAMS = listOf(
    ProgramDef("golden", "Voyager Golden Record",
        "Listen to the 31 tracks on the golden disc torrent you downloaded. Plays through this phone.", "AUDIO"),
    ProgramDef("nasa", "Voyager 1 · NASA audio",
        "The 8-minute greetings and the launch commentary from the Voyager1 torrent.", "AUDIO"),
)

/** Small programs live on the Machines page (Server › Machines › Custom programs). Since 2026-11-22 the list comes
 *  from the server (programs.py): each program downloads its own files on request and draws its screen as a panel. */
@Composable
fun CustomProgramsScreen(id: String, nav: NavHostController) {
    val r = rememberRunner()
    var items by remember { mutableStateOf<List<org.json.JSONObject>?>(null) }
    var tick by remember { mutableStateOf(0) }
    LaunchedEffect(id, tick) {
        r.run { items = Repo.programs(id)?.optJSONArray("items").objects() }
        // while something downloads, refresh every 3 s
        if (items.orEmpty().any { it.optJSONObject("job")?.optBoolean("running") == true }) { kotlinx.coroutines.delay(3000); tick++ }
    }
    Scaffold(topBar = { HlBackHeader("Custom programs", { nav.popBackStack() }, kicker = "Server · Machines") }) { pad ->
        Column(Modifier.padding(pad).fillMaxSize().verticalScroll(rememberScrollState()).padding(16.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp)) {
            Lbl("Small programs that run on your server. Download the ones you want; open one to use it.")
            r.error?.let { ErrorFix(it, 13.sp) }
            if (items == null && r.error == null) Skeleton()
            items.orEmpty().forEach { p ->
                val pid = p.optString("id")
                val job = p.optJSONObject("job")
                val running = job?.optBoolean("running") == true
                val needsFiles = p.optInt("mb") > 0
                Panel(onClick = { nav.navigate("panel/${Uri.encode(id)}/prog-$pid") }) {
                    PanelHead(p.optString("title"), when {
                        running -> "DOWNLOADING"
                        p.optBoolean("installed") -> "READY"
                        needsFiles -> "${p.optInt("mb")} MB"
                        else -> "LIVE"
                    }, if (p.optBoolean("installed") || !needsFiles) Good else P.mute)
                    Text(p.optString("sub"), fontSize = 13.sp, color = P.text)
                    if (running) {
                        val total = job!!.optLong("total_bytes")
                        val done = job.optLong("done_bytes")
                        if (total > 0) HlProgress((done.toFloat() / total).coerceIn(0f, 1f))
                        Lbl(job.optString("file").ifBlank { "Starting…" } + if (total > 0) " · ${done * 100 / total}%" else "", mono = true)
                    }
                    job?.optString("error")?.takeIf { it.isNotBlank() }?.let { Text("Download failed: $it", color = Bad, fontSize = 12.sp) }
                    if (needsFiles && !p.optBoolean("installed") && !running)
                        HlButton("Download", small = true, fill = true) { r.run { Repo.programInstall(id, pid); tick++ } }
                }
            }
        }
    }
}

/** One curated listening program. Reads the real torrent folder from the server's Downloads root. */
@Composable
fun CustomProgramScreen(id: String, kind: String, nav: NavHostController) {
    val r = rememberRunner()
    var root by remember { mutableStateOf("") }
    var tracks by remember { mutableStateOf<List<FEntry>>(emptyList()) }
    var empty by remember { mutableStateOf(false) }
    val folder = if (kind == "nasa") "torrents/Voyager1" else "torrents/voyager-golden-record-cd-ozma"
    val title = if (kind == "nasa") "Voyager 1 · NASA audio" else "Voyager Golden Record"

    LaunchedEffect(id, kind) {
        r.run {
            val downloads = Repo.filesRoots(id).orEmpty().firstOrNull { d ->
                d.optString("kind") == "downloads" || d.optString("id").contains("download", true) ||
                    d.optString("name").contains("download", true)
            } ?: throw IllegalStateException("No Downloads folder is shared by the server")
            root = downloads.optString("id")
            val rows = rowsIn(Repo.filesList(id, root, folder, "name", false), "files", "items", "entries", "results")
            tracks = rows.map { FEntry.child(root, folder, it) }
                .filter { !it.dir && it.name.endsWith(".mp3", true) }
                .sortedBy { it.name }
            empty = tracks.isEmpty()
        }
    }

    Scaffold(topBar = { HlBackHeader(title, { nav.popBackStack() }, kicker = "Custom program") }) { pad ->
        Column(Modifier.padding(pad).fillMaxSize().padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Lbl("From Downloads/$folder · ${tracks.size} track(s)", mono = true)
            r.error?.let { ErrorFix(it, 13.sp) }
            if (empty) Lbl("No mp3 files there yet — finish the torrent or check the folder name.")
            LazyColumn(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                itemsSafe(tracks, key = { it.key }) { e ->
                    Panel(onClick = {
                        nav.navigate("fplay/${Uri.encode(id)}?root=${Uri.encode(e.root)}&path=${Uri.encode(e.path)}" +
                            "&size=${e.size}&kind=audio")
                    }) {
                        PanelHead(e.name.removeSuffix(".mp3").removeSuffix(".MP3"), "PLAY", small = true)
                        Lbl(e.path, mono = true)
                    }
                }
            }
        }
    }
}
