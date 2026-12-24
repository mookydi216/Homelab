package dev.homelab.phone

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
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
import kotlinx.coroutines.delay
import org.json.JSONObject

/** 2.89 (owner pick 4): one downloads inbox - torrents and the Radarr / Sonarr / Lidarr queues in one list,
 * and what just finished. Server: agent/routes_inbox.py (it also raises a "Ready" alert when a torrent finishes).
 * 2026-12-07 (owner: "there is no place to see all the downloads progress"): now "Transfers" - also what is coming down
 * to this phone and what this phone is sending (Transfers.kt), and the manga chapters the server is fetching. */
@Composable
fun InboxScreen(id: String, nav: NavHostController) {
    var tab by androidx.compose.runtime.saveable.rememberSaveable { mutableStateOf("all") }
    var data by keptState<JSONObject?>("Inbox.InboxScreen.data:$id", null)
    var err by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(id) {
        while (true) {
            attempt { data = Repo.inbox(id); err = null }.onFailure { err = it.message }
            val busy = data?.optJSONArray("items").objects().any { !it.optBoolean("done") }
            delay(if (busy) 5_000 else 30_000)
        }
    }
    Column(Modifier.fillMaxSize()) {
        HlBackHeader("Transfers", { nav.popBackStack() }, kicker = "Downloads and uploads")
        Column(Modifier.weight(1f).verticalScroll(rememberScrollState()).padding(horizontal = 16.dp).padding(bottom = 16.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp)) {
            ChipRow { listOf("all" to "All", "phone" to "To phone", "up" to "From phone", "server" to "On the server").forEach { (k, l) -> HlChip(l, tab == k) { tab = k } } }
            if (tab == "all" || tab == "phone") ToPhoneSection { nav.navigate("downloaded") }
            if (tab == "all" || tab == "up") FromPhoneSection()
            if (tab != "all" && tab != "server") return@Column
            GroupLbl("On the server")
            err?.let { Text(it, color = Bad, fontSize = 12.sp) }
            val d = data ?: run { Skeleton(); return@Column }
            val ready = d.optJSONArray("ready").objects()
            if (ready.isNotEmpty()) {
                GroupLbl("Just finished")
                ready.forEach { r -> Panel { Text("✓ " + r.optString("name"), fontSize = 14.sp); Lbl(agoShort((r.optDouble("at") * 1000).toLong()) + " ago", mono = true) } }
            }
            val items = d.optJSONArray("items").objects()
            val coming = items.filter { !it.optBoolean("done") }
            GroupLbl(if (coming.isEmpty()) "Nothing downloading" else "Downloading · ${coming.size}")
            coming.forEach { i -> InboxRow(i) }
            val done = items.filter { it.optBoolean("done") }
            if (done.isNotEmpty()) { GroupLbl("Finished (seeding or kept)"); done.take(30).forEach { i -> InboxRow(i) } }
            d.optJSONObject("errors")?.let { e -> e.keys().forEach { k -> Lbl("$k: ${e.optString(k)}", color = Warn) } }
            Spacer8()
            Row2(nav, id)
        }
    }
}

@Composable
private fun InboxRow(i: JSONObject) {
    val src = when (i.optString("src")) { "torrent" -> "Torrent"; "radarr" -> "Movie"; "sonarr" -> "Series"; "lidarr" -> "Music"; "lazylibrarian" -> "Books"; "manga" -> "Manga"; else -> i.optString("src") }
    Panel {
        Text(i.optString("title"), fontSize = 14.sp, maxLines = 2)
        Lbl(listOfNotNull(src, i.optString("detail").takeIf { it.isNotBlank() && it != i.optString("src") }, i.optString("state").takeIf { it.isNotBlank() },
            i.optLong("eta_s", -1).takeIf { it > 0 }?.let { s -> if (s >= 3600) "${s / 3600} h ${s % 3600 / 60} min left" else "${s / 60 + 1} min left" })
            .joinToString(" · "), mono = true)
        if (!i.optBoolean("done")) HlProgress((i.optDouble("pct", 0.0) / 100).toFloat())
    }
}

@Composable private fun Spacer8() = androidx.compose.foundation.layout.Spacer(Modifier.padding(4.dp))

@Composable
private fun Row2(nav: NavHostController, id: String) {
    val enc = android.net.Uri.encode(id)
    androidx.compose.foundation.layout.Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        HlButton("Torrents") { nav.navigate("downloads/$enc") }
        HlButton("Search all (Prowlarr)") { nav.navigate("prowlarr/$enc") }
    }
}
