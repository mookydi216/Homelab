package dev.homelab.phone

import android.net.Uri
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import org.json.JSONObject

/**
 * Search all indexers (Prowlarr) - owner request: one search over every site, then send the one you pick to
 * qBittorrent. The category decides where it lands (movies / tv / music / books) and the download sorter files it.
 * The download links never reach the phone: it asks for "result N of this search".
 */
@Composable
fun ProwlarrScreen(id: String, nav: NavHostController) {
    val p = ThemeState.palette
    val r = rememberRunner()
    var q by rememberSaveable { mutableStateOf("") }
    var kind by rememberSaveable { mutableStateOf("") }
    var token by remember { mutableStateOf("") }
    var items by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var note by remember { mutableStateOf<String?>(null) }
    val asked = remember { intArrayOf(0) }
    val kinds = listOf("" to "Everything", "movies" to "Films", "tv" to "Series", "anime" to "Anime", "music" to "Music", "books" to "Books", "audiobooks" to "Audiobooks")
    val detailApp = if (kind == "tv" || kind == "anime") "sonarr" else "radarr"
    val anime = kind == "anime"
    fun search() {
        if (q.trim().length < 2) return
        note = "Searching every indexer… (up to 2 minutes)"; items = emptyList()
        val term = q.trim(); val forKind = kind
        val mine = ++asked[0]   // a slow older search must not replace a newer one: its numbers belong to another token
        r.run {
            val res = attempt { Repo.prowlarrSearch(id, term, forKind) }
            if (mine != asked[0]) return@run
            note = null
            val got = res.getOrThrow()
            token = got?.optString("token").orEmpty()
            items = got?.optJSONArray("items").objects()
            if (items.isEmpty()) note = "Nothing found for “$term”."
        }
    }
    Column(Modifier.fillMaxSize()) {
        HlBackHeader("Search all indexers", { nav.popBackStack() }, kicker = "Media // Downloads")
        Column(Modifier.padding(horizontal = 16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            HlSearchBar(q, { q = it }, "A film, series, album or book…") { search() }
            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                kinds.take(3).forEach { (k, l) -> HlButton(if (kind == k) "● $l" else l, Modifier.weight(1f)) { kind = k; if (q.isNotBlank()) search() } }
            }
            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                kinds.drop(3).forEach { (k, l) -> HlButton(if (kind == k) "● $l" else l, Modifier.weight(1f)) { kind = k; if (q.isNotBlank()) search() } }
            }
            r.error?.let { Text(friendlyError(Exception(it)), color = Bad, fontSize = 12.sp) }
            note?.let { Lbl(it) }
        }
        LazyColumn(Modifier.weight(1f).padding(horizontal = 16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            itemsSafe(items, key = { it.optInt("n") }) { it2 ->
                Panel {
                    Row(verticalAlignment = androidx.compose.ui.Alignment.CenterVertically) {
                        SearchPoster(id, detailApp, it2.optString("title"), "", Modifier.width(40.dp).aspectRatio(2f / 3f))
                        Spacer(Modifier.width(8.dp))
                        Text(it2.optString("title"), color = p.text, fontSize = 13.5.sp, maxLines = 3,
                            overflow = TextOverflow.Ellipsis, modifier = Modifier.clickable {
                                nav.navigate("mediadata/${Uri.encode(id)}/$detailApp/${Uri.encode(it2.optString("title"))}?anime=${if (anime) 1 else 0}")
                            })
                    }
                    Spacer(Modifier.height(4.dp))
                    Lbl(listOfNotNull(bytesLabel(it2.optLong("size")), "▲ ${it2.optInt("seeders")}", it2.optString("indexer"),
                        it2.optInt("age_days", -1).takeIf { a -> a >= 0 }?.let { a -> "${a} d" }).joinToString(" · "), mono = true)
                    Spacer(Modifier.height(6.dp))
                    HlButton("Download", Modifier.fillMaxWidth(), fill = true) {
                        r.run {
                            val g = Repo.prowlarrGrab(id, token, it2.optInt("n"), kind)
                            note = "Sent to qBittorrent: ${g?.optString("title")} (category ${g?.optString("category")})"
                        }
                    }
                }
            }
        }
    }
}
