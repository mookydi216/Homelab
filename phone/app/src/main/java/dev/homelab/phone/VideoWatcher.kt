package dev.homelab.phone

import android.graphics.Bitmap
import android.net.Uri
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalClipboardManager
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import org.json.JSONObject

/** The saved YouTube thumbnail, or a play badge while it loads / when the video has none.
 *  Uses the same once-only disk cache as book covers, with kind = "youtube". */
@Composable
private fun VideoThumb(server: String, video: LibItem, modifier: Modifier = Modifier) {
    val ctx = LocalContext.current
    val bmp by produceState<Bitmap?>(null, server, video.id) {
        value = CoverCache.get(ctx, server, video.id, "youtube")
    }
    Box(modifier.aspectRatio(16f / 9f).clip(RoundedCornerShape(10.dp)).background(ThemeState.palette.fill),
        contentAlignment = Alignment.Center) {
        val b = bmp
        if (b != null) Image(b.asImageBitmap(), null, Modifier.fillMaxSize(), contentScale = ContentScale.Crop)
        else Text("▶", color = ThemeState.palette.acc, fontSize = 20.sp)
    }
}

/**
 * YouTube (owner, 2026-11-22: "separate the YouTube video downloader and watcher from series and movies").
 * Its own place and its own library on the server (~/YouTube, the "youtube" library kind with its own account switch):
 * paste or share a link, follow the download, watch and delete what is there. Films and series never show here,
 * and YouTube downloads never show in Films. Route stays "videowatcher/{id}" so old pins keep working.
 */
@Composable
fun VideoWatcherScreen(id: String, nav: NavHostController) {
    val r = rememberRunner()
    val ctx = LocalContext.current
    val confirm = rememberConfirm()
    val scope = rememberCoroutineScope()
    val clip = LocalClipboardManager.current
    var url by remember { mutableStateOf("") }
    var tick by remember { mutableIntStateOf(0) }
    var videos by remember(id) { mutableStateOf<List<LibItem>?>(null) }
    var jobs by remember(id) { mutableStateOf<List<JSONObject>>(emptyList()) }
    LaunchedEffect(id, tick) {
        attempt { videos = (Repo.libraryList(id, "youtube", refresh = true) ?: emptyList()).map(LibItem::of).sortedByDescending { it.mtime } }
            .onFailure { r.error = friendlyError(it); videos = emptyList() }
        // follow downloads still running (also ones started from the share sheet)
        var followed = false
        while (true) {
            val got = attempt { Repo.youtubeRecent(id)?.optJSONArray("jobs").objects() }.getOrNull()
            if (got != null) jobs = got   // one lost answer is not the end of a download
            if (jobs.none { it.optString("status") !in setOf("done", "error") }) {
                if (followed) tick++   // it just finished: read the list again so the new video shows
                break
            }
            followed = true
            delay(2_000)
        }
    }
    fun start(link: String) = scope.launch {
        r.error = null
        runCatching { Repo.youtubeStart(id, link.trim()) }.onSuccess { url = ""; tick++ }.onFailure { r.error = friendlyError(it) }
    }
    Column(Modifier.fillMaxSize()) {
        if (!LocalInHub.current) HlBackHeader("YouTube", { nav.popBackStack() }, kicker = "Videos you downloaded")
        Refreshable({ tick++ }, Modifier.weight(1f)) {
            LazyColumn(Modifier.fillMaxSize().padding(horizontal = 16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                item {
                    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        OutlinedTextField(url, { url = it }, singleLine = true, modifier = Modifier.fillMaxWidth(),
                            placeholder = { Text("Paste a YouTube link (or share one to Homelab)") })
                        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            HlButton("Download", fill = true, enabled = url.startsWith("http")) { start(url) }
                            HlButton("Paste") { clip.getText()?.text?.let { url = it.trim() } }
                        }
                        r.error?.let { ErrorFix(it) }
                    }
                }
                val active = jobs.filter { it.optString("status") !in setOf("done", "error") }
                if (active.isNotEmpty()) item { GroupLbl("Downloading") }
                itemsSafe(active, key = { "j" + it.optString("id") }) { j ->
                    Panel {
                        Text(j.optString("title").ifBlank { j.optString("url") }, fontSize = 13.sp, maxLines = 2, overflow = TextOverflow.Ellipsis)
                        HlProgress((j.optDouble("pct", 0.0) / 100).toFloat().coerceIn(0f, 1f))
                    }
                }
                jobs.filter { it.optString("status") == "error" }.take(2).forEach { j ->
                    item(key = "e" + j.optString("id")) { Lbl("Failed: " + j.optString("error").take(120), color = Bad) }
                }
                val list = videos
                when {
                    list == null -> item { Skeleton(4) }
                    list.isEmpty() -> item { EmptyState("No videos yet", "Paste a link above, or share a video from the YouTube app to Homelab.") }
                    else -> {
                        item { GroupLbl("${list.size} video" + if (list.size == 1) "" else "s") }
                        itemsSafe(list, key = { it.id }) { v ->
                            Row(Modifier.fillMaxWidth().clip(RoundedCornerShape(14.dp)).background(ThemeState.palette.surf.copy(alpha = .62f))
                                .clickable { nav.navigate("play/${Uri.encode(id)}/youtube/${Uri.encode(v.id)}") }.padding(10.dp),
                                verticalAlignment = Alignment.CenterVertically) {
                                VideoThumb(id, v, Modifier.width(96.dp))
                                Spacer(Modifier.width(12.dp))
                                Column(Modifier.weight(1f)) {
                                    Text(v.title, fontSize = 14.sp, fontWeight = FontWeight.Medium, maxLines = 2, overflow = TextOverflow.Ellipsis)
                                    Lbl(size(v.size))
                                }
                                // 2026-12-07 (owner): keep a YouTube video on the phone for offline viewing (background queue)
                                val off = OfflineMedia.all(ctx).firstOrNull { it.kind == "youtube" && it.id == v.id }
                                TextButton(onClick = {
                                    if (off != null) OfflineMedia.remove(ctx, off.key)
                                    else OfflineMedia.keep(ctx, id, "youtube", v)?.let { r.run { throw IllegalStateException(it) } }
                                    tick++
                                }) { Text(when (off?.state) { null -> "⤓ Keep"; "done" -> "✓ On phone"; "error" -> "Retry"; else -> "…" }) }
                                TextButton(onClick = { confirm.ask("Delete “${v.title.take(40)}” from the server?") {
                                    r.run { Repo.libraryDelete(id, "youtube", v.id); tick++ } } }) { Text("Delete", color = Bad) }
                            }
                        }
                    }
                }
                item { Spacer(Modifier.padding(8.dp)) }
            }
        }
    }
}
