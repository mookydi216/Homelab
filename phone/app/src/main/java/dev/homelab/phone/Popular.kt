package dev.homelab.phone

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Checkbox
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.launch
import org.json.JSONObject

private val P get() = ThemeState.palette

/** One hit from `/v1/arr/popular`. [key] is a TMDb id; the server resolves it for Sonarr when adding a show. */
internal data class PopularItem(val key: Int, val title: String, val year: Int, val overview: String,
                                val poster: String, val genres: List<String>, val kind: String) {
    companion object {
        fun from(o: JSONObject, kind: String) = PopularItem(
            o.optInt("key"), o.optString("title"), o.optInt("year"), o.optString("overview"),
            o.optString("poster"), o.optJSONArray("genres").strings(), kind)
    }
}

/** "Popular now" at the top of Movies and Series, before the owner types anything. */
@Composable
internal fun PopularRow(id: String, kind: String, onOpen: (PopularItem) -> Unit) {
    var items by remember(id, kind) { mutableStateOf<List<PopularItem>>(emptyList()) }
    LaunchedEffect(id, kind) {
        items = runCatching { Repo.arrPopular(id, kind)?.optJSONArray("items").objects() }
            .getOrDefault(emptyList()).map { PopularItem.from(it, kind) }.take(20)
    }
    if (items.isEmpty()) return
    GroupLbl("Popular now")
    LazyRow(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
        itemsSafe(items, key = { "${it.kind}:${it.key}" }) { p ->
            Column(Modifier.width(112.dp).clickable { onOpen(p) }) {
                ArrWebPoster(p.poster, p.title, Modifier.fillMaxWidth().aspectRatio(2f / 3f))
                Text(p.title, fontSize = 11.5.sp, maxLines = 2, overflow = TextOverflow.Ellipsis)
                if (p.year > 0) Lbl(p.year.toString())
            }
        }
    }
}

/** Tap a poster: the details and the same Get action the Radarr dialog uses, without leaving the current page. */
@Composable
internal fun PopularDialog(id: String, item: PopularItem, onClose: () -> Unit) {
    val scope = rememberCoroutineScope()
    var adding by remember(item) { mutableStateOf(false) }
    var quality by remember(item) { mutableStateOf(DownloadQuality.default(film = item.kind == "movies")) }
    var note by remember(item) { mutableStateOf<String?>(null) }
    val show = item.kind != "movies"   // "tv" and "anime" both go to Sonarr
    AlertDialog(onDismissRequest = onClose, title = { Text(item.title) }, text = {
        Column(Modifier.fillMaxWidth().heightIn(max = 520.dp).verticalScroll(rememberScrollState()),
            verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                ArrWebPoster(item.poster, item.title, Modifier.width(88.dp).aspectRatio(2f / 3f))
                Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    if (item.year > 0) Text(item.year.toString(), fontSize = 13.sp)
                    if (item.genres.isNotEmpty()) Lbl(item.genres.joinToString(" · "))
                    if (item.overview.isNotBlank()) Text(item.overview, fontSize = 12.sp, color = P.mute, maxLines = 8)
                }
            }
            note?.let { Text(it, fontSize = 12.sp, color = P.acc) }
            QualityPicker(quality, { quality = it })
        }
    }, confirmButton = {
        TextButton(enabled = !adding, onClick = {
            adding = true; note = null
            scope.launch {
                note = runCatching { Repo.arrPopularAdd(id, item.kind, item.key, quality = quality) }.fold({
                    if (it?.optBoolean("already") == true) "Already in ${if (show) "Sonarr" else "Radarr"}"
                    else "Added to ${if (show) "Sonarr" else "Radarr"}${DownloadQuality.suffix(quality)} — it will look for a download"
                }, { friendlyError(it) })
                adding = false
            }
        }) { Text(if (adding) "Adding…" else if (show) "Get this show" else "Get this movie") }
    }, dismissButton = { TextButton(onClick = onClose) { Text("Close") } })
}
