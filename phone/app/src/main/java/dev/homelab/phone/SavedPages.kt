package dev.homelab.phone

import android.annotation.SuppressLint
import android.net.Uri
import android.webkit.WebView
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.navigation.NavHostController
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.withContext
import org.json.JSONObject

/** youtube.com/youtu.be in any of their usual forms (watch, shorts, youtu.be short links, the
 *  music/mobile subdomains) - matched against what another app's share sheet hands us, same spot
 *  `linkOf()` in MainActivity.kt already pulls a bare URL out of the shared text. */
val YOUTUBE_URL = Regex("""^https?://(www\.|m\.|music\.)?(youtube\.com/(watch|shorts)|youtu\.be/)""")

/**
 * Opened from the Samsung / Android share menu ("Homelab"): the link goes to the server, which downloads the page
 * itself and keeps a copy; you read it later under Library > Saved pages, even if the site changes or goes away.
 */
@Composable
fun SavePageScreen(url: String, nav: NavHostController) {
    val servers by Repo.servers.collectAsState()
    val links by Repo.links.collectAsState()
    val s = Focus.resolve(servers, links)
    val r = rememberRunner()
    var saved by remember { mutableStateOf<JSONObject?>(null) }
    var tick by remember { mutableIntStateOf(0) }
    LaunchedEffect(s?.id, url, tick) {
        val id = s?.id ?: return@LaunchedEffect
        if (url.isNotBlank()) r.run { saved = Repo.pageSave(id, url) }
    }
    Column(Modifier.fillMaxSize()) {
        HlBackHeader("Save page", { nav.popBackStack() }, kicker = "Homelab // Library")
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
            if (s == null) { NoServerYet { nav.navigate("add") }; return@Column }
            Text(url, fontSize = 12.sp)
            val got = saved
            when {
                got != null -> {
                    Text("Saved: " + got.optString("title"), fontWeight = androidx.compose.ui.text.font.FontWeight.SemiBold)
                    HlButton("Open it", fill = true) { nav.navigate("page/${Uri.encode(s.id)}/${Uri.encode(got.optString("id"))}") { popUpTo("savepage?url={url}") { inclusive = true } } }
                    HlButton("All saved pages") { nav.navigate("pages/${Uri.encode(s.id)}") { popUpTo("savepage?url={url}") { inclusive = true } } }
                }
                r.busy -> Text("The server is downloading the page…")
                r.error != null -> {
                    Text(r.error ?: "", color = Bad)
                    HlButton("Try again") { tick++ }
                }
                url.isBlank() -> Text("Share a link from your browser (Share > Homelab) and the server saves the page for you.")
            }
        }
    }
}

/**
 * Opened from the Android share menu, same as SavePageScreen, but for a YouTube link specifically
 * (MainActivity routes here instead, by URL shape - see YOUTUBE_URL): share a video from the
 * YouTube app or a browser and choose Homelab, and the server starts downloading it right away,
 * no extra tap needed - matches the owner's ask to work "like the site download".
 */
@Composable
fun YoutubeShareScreen(url: String, nav: NavHostController) {
    val servers by Repo.servers.collectAsState()
    val links by Repo.links.collectAsState()
    val s = Focus.resolve(servers, links)
    var status by remember { mutableStateOf<JSONObject?>(null) }
    var error by remember { mutableStateOf<String?>(null) }
    var tick by remember { mutableIntStateOf(0) }
    LaunchedEffect(s?.id, url, tick) {
        val id = s?.id ?: return@LaunchedEffect
        error = null; status = null
        val reply = runCatching { Repo.youtubeStart(id, url) }.getOrNull()
        val jobId = reply?.optString("job")
        if (jobId.isNullOrEmpty()) { error = "Could not start the download - is the server reachable?"; return@LaunchedEffect }
        while (true) {
            val st = runCatching { Repo.youtubeStatus(id, jobId) }.getOrNull()
            if (st != null) {
                status = st
                if (st.optString("status") in setOf("done", "error")) break
            }
            delay(2_000)
        }
    }
    Column(Modifier.fillMaxSize()) {
        HlBackHeader("Download from YouTube", { nav.popBackStack() }, kicker = "Homelab // YouTube")
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
            if (s == null) { NoServerYet { nav.navigate("add") }; return@Column }
            Text(url, fontSize = 12.sp)
            val st = status
            when {
                error != null -> { Text(error ?: "", color = Bad); HlButton("Try again") { tick++ } }
                st == null -> Text("Starting the download…")
                st.optString("status") == "done" -> {
                    Text("Downloaded: " + st.optString("title"), fontWeight = androidx.compose.ui.text.font.FontWeight.SemiBold)
                    HlButton("Open YouTube", fill = true) { nav.navigate("videowatcher/${Uri.encode(s.id)}") { popUpTo("ytshare?url={url}") { inclusive = true } } }
                }
                st.optString("status") == "error" -> {
                    Text("Download failed: " + st.optString("error"), color = Bad)
                    HlButton("Try again") { tick++ }
                }
                else -> {
                    val pct = st.optDouble("pct", 0.0).toInt()
                    val title = st.optString("title")
                    Text((if (title.isNotBlank()) "Downloading \"$title\"…" else "Downloading…") + " $pct%")
                }
            }
        }
    }
}

/** Saved pages: search, open, delete. */
@Composable
fun SavedPagesScreen(id: String, nav: NavHostController) {
    val ctxSP = androidx.compose.ui.platform.LocalContext.current
    val r = rememberRunner()
    val confirm = rememberConfirm()
    var list by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var q by remember { mutableStateOf("") }
    var tick by remember { mutableIntStateOf(0) }
    var offline by remember { mutableStateOf(false) }
    var keepMsg by remember { mutableStateOf("") }
    LaunchedEffect(id, q, tick) {
        if (q.isNotBlank()) delay(250)
        // the server's list; with no server, the pages kept on this phone (2026-12-09, idea 26)
        val got = attempt { Repo.pagesList(id, q) }
        list = got.getOrNull() ?: withContext(Dispatchers.IO) { PageCache.list(ctxSP, id) }
            .filter { q.isBlank() || it.optString("title").contains(q, true) || it.optString("url").contains(q, true) }
        offline = got.isFailure
    }
    Column(Modifier.fillMaxSize()) {
        HlBackHeader("Saved pages", { nav.popBackStack() }, kicker = "Library // Saved")
        Column(Modifier.padding(horizontal = 16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            SearchField(q, { q = it }, singleLine = true, placeholder = { Text("Search saved pages") }, modifier = Modifier.fillMaxWidth())
            Lbl("In your browser tap Share and choose Homelab: the server downloads the page and keeps it here.")
            if (offline) Lbl("No server - showing the pages kept on this phone.", color = ThemeState.palette.acc)
            else if (list.isNotEmpty()) Row(verticalAlignment = androidx.compose.ui.Alignment.CenterVertically) {
                HlButton("Keep all on this phone", small = true) {
                    r.run {
                        val missing = list.filter { !PageCache.has(ctxSP, id, it.optString("id")) }
                        var n = 0
                        var failure: Throwable? = null
                        missing.forEach { p ->
                            attempt { PageCache.keep(ctxSP, id, p, String(Repo.pageGet(id, p.optString("id")), Charsets.UTF_8)) }
                                .onSuccess { n++ }.onFailure { failure = it }
                        }
                        if (n == 0) failure?.let { throw it }
                        keepMsg = if (n == 0) "Every page is already on this phone." else "$n page(s) kept on this phone."
                    }
                }
                if (keepMsg.isNotBlank()) Text("  $keepMsg", fontSize = 12.sp, color = ThemeState.palette.acc)
            }
            r.error?.let { ErrorFix(it) }
            if (list.isEmpty() && !r.busy) Text("Nothing saved yet.")
            LazyColumn(Modifier.weight(1f)) {
                itemsSafe(list, key = { it.optString("id") }) { p ->
                    Column(Modifier.fillMaxWidth().clickable { nav.navigate("page/${Uri.encode(id)}/${Uri.encode(p.optString("id"))}") }.padding(vertical = 8.dp)) {
                        Text(p.optString("title"), maxLines = 2, fontWeight = androidx.compose.ui.text.font.FontWeight.SemiBold)
                        Text((if (PageCache.has(ctxSP, id, p.optString("id"))) "On this phone · " else "") + p.optString("url"),
                            fontSize = 11.sp, maxLines = 1, overflow = TextOverflow.Ellipsis, color = ThemeState.palette.mute)
                        Row {
                            Text(java.text.DateFormat.getDateInstance().format(java.util.Date(p.optLong("saved") * 1000)) + " · " + (p.optLong("size") / 1024) + " KB",
                                fontSize = 11.sp, color = ThemeState.palette.mute, modifier = Modifier.weight(1f))
                            TextButton(onClick = { r.run { Repo.pageToBooks(id, p.optString("id")); android.widget.Toast.makeText(ctxSP, "Added to Books", android.widget.Toast.LENGTH_SHORT).show() } }) { Text("To Books") }
                            TextButton(onClick = { confirm.ask("Delete “${p.optString("title").take(40)}”?") { r.run { Repo.pageDelete(id, p.optString("id")); PageCache.remove(ctxSP, id, p.optString("id")); tick++ } } }) { Text("Delete", color = Bad) }
                        }
                    }
                    Spacer(Modifier.height(2.dp))
                }
            }
        }
    }
}

/** Reads one saved page. Scripts are off: it is only the stored copy. */
@SuppressLint("SetJavaScriptEnabled")
@Composable
fun PageViewerScreen(id: String, pid: String, nav: NavHostController) {
    val r = rememberRunner()
    val ctx = androidx.compose.ui.platform.LocalContext.current
    var html by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(id, pid) {
        // the phone's copy first (works with no server); the server's copy is fetched and kept for next time
        withContext(Dispatchers.IO) { PageCache.html(ctx, id, pid) }?.let { html = it }
        r.run {
            val fresh = String(Repo.pageGet(id, pid), Charsets.UTF_8)
            html = fresh
            val meta = runCatching { Repo.pagesList(id, "") }.getOrNull()?.firstOrNull { it.optString("id") == pid }
                ?: JSONObject().put("id", pid).put("title", Regex("(?is)<title>(.*?)</title>").find(fresh)?.groupValues?.get(1)?.trim().orEmpty()).put("saved", System.currentTimeMillis() / 1000)
            runCatching { PageCache.keep(ctx, id, meta, fresh) }
        }
    }
    val voice = remember { PageVoice(ctx) }
    var speaking by remember { mutableStateOf(false) }
    androidx.compose.runtime.DisposableEffect(Unit) { onDispose { voice.close() } }
    Column(Modifier.fillMaxSize()) {
        HlBackHeader("Saved page", { nav.popBackStack() }, kicker = "Library // Saved") {
            TextButton(onClick = {
                if (speaking) { voice.stop(); speaking = false }
                else html?.let { speaking = voice.speak(it) }
            }, enabled = html != null) { Text(if (speaking) "Stop reading" else "Read aloud") }
        }
        val h = html
        when {
            h != null -> AndroidView(modifier = Modifier.weight(1f).fillMaxSize(), factory = { c ->
                WebView(c).apply {
                    settings.javaScriptEnabled = false
                    settings.allowFileAccess = false
                    settings.allowContentAccess = false
                    settings.builtInZoomControls = true
                    settings.displayZoomControls = false
                    settings.loadWithOverviewMode = true
                    settings.useWideViewPort = true
                    loadDataWithBaseURL("https://saved.invalid/", h, "text/html", "utf-8", null)
                }
            }, onRelease = { it.destroy() })
            r.error != null && html == null -> Text(r.error ?: "", color = Bad, modifier = Modifier.padding(16.dp))
            else -> Text("Opening…", modifier = Modifier.padding(16.dp))
        }
    }
}

/** 2026-12-09 (owner pick 26, "read later": offline in the app and read aloud). Every saved page opened (or "Keep all
 *  on this phone") is kept here, so the list and the pages work with no server. */
object PageCache {
    private fun dir(ctx: android.content.Context, server: String) =
        java.io.File(ctx.filesDir, "pages/" + server.hashCode().toUInt().toString(16)).apply { mkdirs() }
    private fun safe(pid: String) = pid.replace(Regex("[^A-Za-z0-9_-]"), "_").take(80)
    /** Keeps one page. Throws when the phone cannot store it (full), so nobody is told it was kept. */
    suspend fun keep(ctx: android.content.Context, server: String, meta: JSONObject, html: String) = withContext(Dispatchers.IO) {
        val d = dir(ctx, server); val n = safe(meta.optString("id"))
        put(java.io.File(d, "$n.html"), html); put(java.io.File(d, "$n.json"), meta.toString())
    }
    /** Written beside the old copy and swapped in, so a half-written page never replaces a good one. */
    private fun put(f: java.io.File, text: String) {
        val tmp = java.io.File(f.path + ".part")
        tmp.writeText(text)
        if (!tmp.renameTo(f)) throw java.io.IOException("Could not store ${f.name}")
    }
    fun html(ctx: android.content.Context, server: String, pid: String): String? =
        java.io.File(dir(ctx, server), safe(pid) + ".html").takeIf { it.isFile }?.readText()
    fun has(ctx: android.content.Context, server: String, pid: String) = java.io.File(dir(ctx, server), safe(pid) + ".html").isFile
    fun list(ctx: android.content.Context, server: String): List<JSONObject> =
        dir(ctx, server).listFiles { f -> f.name.endsWith(".json") }.orEmpty()
            .mapNotNull { runCatching { JSONObject(it.readText()) }.getOrNull() }.sortedByDescending { it.optLong("saved") }
    fun remove(ctx: android.content.Context, server: String, pid: String) {
        java.io.File(dir(ctx, server), safe(pid) + ".html").delete(); java.io.File(dir(ctx, server), safe(pid) + ".json").delete()
    }
}

/** Reads a page's text aloud with the phone's own voice (Android TextToSpeech: nothing to download). */
class PageVoice(ctx: android.content.Context) {
    private var ready = false
    private val tts = android.speech.tts.TextToSpeech(ctx.applicationContext) { st -> ready = st == android.speech.tts.TextToSpeech.SUCCESS }
    fun speak(html: String): Boolean {
        if (!ready) return false
        val text = android.text.Html.fromHtml(html.replace(Regex("(?is)<(script|style)[^>]*>.*?</\\1>"), ""),
            android.text.Html.FROM_HTML_MODE_COMPACT).toString().replace(Regex("\\s+"), " ").trim()
        tts.stop()
        // TextToSpeech takes at most ~4000 characters per call: queue the text in sentence-sized pieces
        val max = (android.speech.tts.TextToSpeech.getMaxSpeechInputLength() - 100).coerceAtLeast(500)
        var i = 0; var n = 0
        while (i < text.length) {
            var end = minOf(text.length, i + max)
            if (end < text.length) text.lastIndexOf(". ", end).takeIf { it > i + max / 2 }?.let { end = it + 1 }
            tts.speak(text.substring(i, end), android.speech.tts.TextToSpeech.QUEUE_ADD, null, "p${n++}")
            i = end
        }
        return true
    }
    fun stop() = tts.stop()
    fun close() { tts.stop(); tts.shutdown() }
}
