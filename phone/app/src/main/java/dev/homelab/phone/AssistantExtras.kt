package dev.homelab.phone

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Row
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.clickable
import androidx.compose.foundation.background
import androidx.compose.ui.draw.clip
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.padding
import org.json.JSONObject

private val P get() = ThemeState.palette

/**
 * 2026-12-02: Assistant page sections for the server routes added today: presence ("heavy work only when I'm not using
 * it"), plain-word to-dos, what could be freed, crashes with a likely cause, and the log age setting. Mesh row for Home.
 */
@Composable
internal fun AssistantPresencePanel(id: String, r: Runner, settings: JSONObject?) {
    var tick by remember { mutableIntStateOf(0) }
    var presence by remember { mutableStateOf<JSONObject?>(null) }
    LaunchedEffect(id, tick) { presence = runCatching { Repo.callAny(id, "GET", "/v1/assistant/presence") as? JSONObject }.getOrNull() }
    Panel {
        val state = presence?.optString("state").orEmpty()
        PanelHead("Heavy work", state.replace('_', ' ').ifBlank { "…" }, if (state == "using") P.acc else P.good, small = true)
        presence?.optString("why")?.takeIf { it.isNotBlank() }?.let { Lbl(it) }
        SwitchRow("Only when I'm not using it", "Encodes and sweeps wait while something is playing. Downloads never wait.",
            settings?.optBoolean("heavy_only_idle", true) != false) { on ->
            r.run { Repo.callAny(id, "POST", "/v1/assistant/settings", JSONObject().put("heavy_only_idle", on)); tick++ }
        }
        HlButton("Run heavy work now (1 hour)", small = true) {
            r.run { Repo.callAny(id, "POST", "/v1/assistant/presence/override", JSONObject().put("minutes", 60)); tick++ }
        }
    }
}

@Composable
internal fun TodosPanel(id: String, r: Runner) {
    var tick by remember { mutableIntStateOf(0) }
    var items by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var text by remember { mutableStateOf("") }
    LaunchedEffect(id, tick) {
        items = runCatching { (Repo.callAny(id, "GET", "/v1/assistant/todos") as? JSONObject)?.optJSONArray("items").objects() }.getOrDefault(emptyList())
    }
    Panel {
        PanelHead("To-do", if (items.isEmpty()) "none" else "${items.size} open", P.mute, small = true)
        items.forEach { t ->
            val sub = listOfNotNull(t.optString("place").takeIf { it.isNotBlank() }?.let { "when I'm $it" },
                t.optString("due").takeIf { it.isNotBlank() }, t.optString("time").takeIf { it.isNotBlank() }).joinToString(" · ")
            ListRow((if (t.optBoolean("due_now")) "● " else "") + t.optString("task"), sub.ifBlank { null }, trailing = {
                HlButton("Done", small = true) { r.run { Repo.callAny(id, "POST", "/v1/assistant/todos/${t.optString("id")}/done"); tick++ } }
            })
        }
        OutlinedTextField(text, { text = it.take(200) }, singleLine = true, modifier = Modifier.fillMaxWidth(),
            label = { Text("e.g. buy flux when I'm out · bring the laptop tomorrow 8am") })
        HlButton("Add", small = true, enabled = text.isNotBlank() && !r.busy) {
            val t = text
            r.run { Repo.callAny(id, "POST", "/v1/assistant/todos", JSONObject().put("text", t)); text = ""; tick++ }
        }
    }
}

/** A3: the weekly restore test - one backup plan is really restored and checked. Nothing live is touched. */
@Composable
internal fun RestoreDrillPanel(id: String, r: Runner) {
    var tick by remember { mutableIntStateOf(0) }
    var st by remember { mutableStateOf<JSONObject?>(null) }
    LaunchedEffect(id, tick) { st = runCatching { Repo.callAny(id, "GET", "/v1/backups/drill") as? JSONObject }.getOrNull() }
    val s = st ?: return
    val last = s.optJSONObject("results")?.optJSONObject(s.optString("last"))
    val next = s.optDouble("next_after", 0.0)
    val days = ((next - System.currentTimeMillis() / 1000.0) / 86400).coerceAtLeast(0.0)
    Panel {
        PanelHead("Restore test", last?.let { if (it.optBoolean("ok")) "passed" else "FAILED" } ?: "not run yet",
            if (last?.optBoolean("ok") == false) P.bad else P.good, small = true)
        last?.let {
            Lbl("Last: ${it.optString("plan")} · ${it.optInt("files")} files checked" +
                (if (it.optBoolean("ok")) "" else " · ${it.optString("error")}"))
        }
        if (next > 0) Lbl(if (days < 1) "Next test in under a day" else "Next test in ${days.toInt()} days")
        HlButton(if (r.busy) "Testing…" else "Run a restore test now", small = true, enabled = !r.busy) {
            r.run { Repo.callAny(id, "POST", "/v1/backups/drill/run", JSONObject()); tick++ }
        }
        Hint("It restores a few small files from one backup plan into a scratch folder and checks them. Live data is never touched.")
    }
}

/** A4: the SSD fast lane (opt-in). Manga being read and the current audiobook get a copy on /fast; the HDD keeps all. */
@Composable
internal fun FastLanePanel(id: String, r: Runner, settings: JSONObject?) {
    var tick by remember { mutableIntStateOf(0) }
    var st by remember { mutableStateOf<JSONObject?>(null) }
    LaunchedEffect(id, tick) { st = runCatching { Repo.callAny(id, "GET", "/v1/hot-cache") as? JSONObject }.getOrNull() }
    var mine by remember(settings) { mutableStateOf<Boolean?>(null) }
    val on = mine ?: (settings?.optBoolean("fast_lane") == true)
    Panel {
        PanelHead("SSD fast lane", if (on) "on" else "off", if (on) P.good else P.mute, small = true)
        st?.let { Lbl("${it.optInt("files")} files · ${it.optLong("bytes") / 1024 / 1024 / 1024} GB on the fast drive") }
        SwitchRow("Keep this week's reads on the fast drive",
            "Manga being read and the current audiobook get a copy. The hard drive always keeps everything.", on) { v ->
            mine = v
            r.run { (Repo.callAny(id, "POST", "/v1/assistant/settings", JSONObject().put("fast_lane", v)) as? JSONObject)?.let { mine = it.optBoolean("fast_lane") }; tick++ }
        }
        Hint("Off until you turn it on. It never fills the drive above 80%.")
    }
}

@Composable
internal fun SpacePlanPanel(id: String, r: Runner) {
    var plan by remember { mutableStateOf<JSONObject?>(null) }
    Panel {
        PanelHead("Free up space", null, small = true)
        plan?.let { p ->
            Text(p.optString("text"), fontSize = 13.sp)
            p.optJSONArray("items").objects().forEach { Lbl(it.optString("label")) }
        }
        HlButton(if (r.busy) "Looking…" else "What can be freed?", small = true, enabled = !r.busy) {
            r.run { plan = Repo.callAny(id, "GET", "/v1/assistant/space-plan", timeout = 90_000) as? JSONObject }
        }
        Hint("It only lists things. Nothing is removed without your tap.")
    }
}

@Composable
internal fun IncidentsPanel(id: String) {
    var items by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    LaunchedEffect(id) { items = runCatching { (Repo.callAny(id, "GET", "/v1/assistant/incidents") as? JSONObject)?.optJSONArray("items").objects() }.getOrDefault(emptyList()) }
    if (items.isEmpty()) return
    Panel {
        PanelHead("Crashes and likely causes", "${items.size}", P.mute, small = true)
        items.take(5).forEach { i ->
            ListRow(i.optString("source") + " · " + i.optString("kind").replace('_', ' '),
                i.optString("summary").ifBlank { i.optString("cause") + " " + i.optString("fix") })
        }
    }
}

@Composable
internal fun LogSettingsPanel(id: String, r: Runner) {
    var tick by remember { mutableIntStateOf(0) }
    var cfg by remember { mutableStateOf<JSONObject?>(null) }
    LaunchedEffect(id, tick) { cfg = runCatching { Repo.callAny(id, "GET", "/v1/logs/settings") as? JSONObject }.getOrNull() }
    val c = cfg ?: return
    Panel {
        PanelHead("Logs", if (c.optBoolean("keep_forever")) "kept forever" else "compact after ${c.optInt("compact_after_days")} days", P.mute, small = true)
        Lbl("Old logs move to the big drive. Nothing is deleted; old months are bundled into one small file.")
        ChipRow { listOf(90, 365, 730).forEach { d ->
            HlChip("$d days", !c.optBoolean("keep_forever") && c.optInt("compact_after_days") == d) {
                r.run { Repo.callAny(id, "POST", "/v1/logs/settings", JSONObject().put("compact_after_days", d).put("keep_forever", false)); tick++ }
            }
        } }
        SwitchRow("Never compact", null, c.optBoolean("keep_forever")) { on ->
            r.run { Repo.callAny(id, "POST", "/v1/logs/settings", JSONObject().put("keep_forever", on)); tick++ }
        }
    }
}

/** Home row for the owner's mesh devices (hidden when the server has none). */
@Composable
fun MeshHomeRow(id: String) {
    var row by remember { mutableStateOf<JSONObject?>(null) }
    LaunchedEffect(id) { row = runCatching { (Repo.callAny(id, "GET", "/v1/mesh/status") as? JSONObject)?.optJSONObject("row") }.getOrNull() }
    val t = row?.optString("text")?.takeIf { it.isNotBlank() } ?: return
    Panel { Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) { Text(t, fontSize = 13.sp) } }
}


/** B3: small row on the Anime page - shows waiting-for-dub series (hidden when none). Tap to expand the list. */
@Composable
fun DubWaitingRow(id: String) {
    var waiting by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var open by remember { mutableStateOf(false) }
    LaunchedEffect(id) {
        waiting = runCatching { (Repo.callAny(id, "GET", "/v1/anime/dub-waiting", timeout = 60_000) as? JSONObject)?.optJSONArray("waiting").objects() }
            .getOrDefault(emptyList())
    }
    if (waiting.isEmpty()) return
    Panel(onClick = { open = !open }) {
        Text("Waiting for an English dub · ${waiting.size} series", fontSize = 13.sp)
        if (open) waiting.forEach { Lbl(it.optString("text")) }
    }
}

/** Text for the next search box that opens (one use). */
object SearchPrefill {
    var text: String = ""
    fun take(): String = text.also { text = "" }
}

/** B5: "This season for you" on the Anime page - AniList's current season ranked by the genres of what you already follow.
 *  2026-12-17 (owner): posters like "Your anime"; tap one for its card with Follow & download / Find a torrent / AniList. */
@Composable
fun SeasonPlannerRow(id: String, nav: androidx.navigation.NavHostController) {
    var items by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var peek by remember { mutableStateOf<JSONObject?>(null) }
    val followed = remember { androidx.compose.runtime.mutableStateMapOf<Int, String>() }
    val scope = rememberCoroutineScope()
    val ctx = androidx.compose.ui.platform.LocalContext.current
    LaunchedEffect(id) {
        items = runCatching { (Repo.callAny(id, "GET", "/v1/anime/season-planner", timeout = 60_000) as? JSONObject)?.optJSONArray("items").objects() }
            .getOrDefault(emptyList())
    }
    if (items.isEmpty()) return
    fun follow(a: JSONObject) {
        val key = a.optInt("id")
        followed[key] = "Adding…"
        scope.launch {
            val hit = runCatching { Repo.animeLookup(id, a.optString("title"))?.optJSONArray("items").objects().firstOrNull { it.optInt("tvdbId") > 0 } }.getOrNull()
            val ok = hit != null && runCatching { Repo.animeAdd(id, hit.optInt("tvdbId"), dub = true) }.isSuccess
            followed[key] = if (ok) "✓ Following" else if (hit == null) "Not in Sonarr yet" else "Couldn't add"
            android.widget.Toast.makeText(ctx, if (ok) "Following ${a.optString("title")} - episodes download in English dub"
                else if (hit == null) "Sonarr doesn't list ${a.optString("title")} yet - try Find a torrent" else "Couldn't add ${a.optString("title")}",
                android.widget.Toast.LENGTH_LONG).show()
        }
    }
    androidx.compose.foundation.layout.Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        androidx.compose.foundation.layout.Row(Modifier.fillMaxWidth().padding(horizontal = 16.dp), verticalAlignment = androidx.compose.ui.Alignment.CenterVertically) {
            Text("This season for you", fontSize = 17.sp, fontWeight = androidx.compose.ui.text.font.FontWeight.SemiBold, color = P.text,
                modifier = Modifier.weight(1f))
            Text("${items.size} picks", fontSize = 12.sp, color = P.mute)
        }
        androidx.compose.foundation.lazy.LazyRow(contentPadding = androidx.compose.foundation.layout.PaddingValues(horizontal = 14.dp),
            horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            items(items.size, key = { "season" + items[it].optInt("id") }) { i ->
                val a = items[i]
                androidx.compose.foundation.layout.Column(Modifier.width(112.dp).clickable { peek = a }) {
                    androidx.compose.foundation.layout.Box {
                        ArrWebPoster(a.optString("poster"), a.optString("title"),
                            Modifier.width(112.dp).aspectRatio(2f / 3f).clip(androidx.compose.foundation.shape.RoundedCornerShape(10.dp)))
                        if (a.optInt("score") > 0) Text("★ ${a.optInt("score")}%", fontSize = 11.sp, color = androidx.compose.ui.graphics.Color.White,
                            modifier = Modifier.align(androidx.compose.ui.Alignment.TopStart).padding(5.dp)
                                .clip(androidx.compose.foundation.shape.RoundedCornerShape(8.dp))
                                .background(androidx.compose.ui.graphics.Color.Black.copy(alpha = .6f)).padding(horizontal = 6.dp, vertical = 2.dp))
                        followed[a.optInt("id")]?.let { st -> Text(st, fontSize = 11.sp, color = androidx.compose.ui.graphics.Color.White,
                            modifier = Modifier.align(androidx.compose.ui.Alignment.BottomStart).padding(5.dp)
                                .clip(androidx.compose.foundation.shape.RoundedCornerShape(8.dp)).background(P.acc.copy(alpha = .85f))
                                .padding(horizontal = 6.dp, vertical = 2.dp)) }
                    }
                    Text(a.optString("title"), fontSize = 13.sp, color = P.text, maxLines = 2,
                        overflow = androidx.compose.ui.text.style.TextOverflow.Ellipsis, modifier = Modifier.padding(top = 4.dp))
                    Text(a.optString("because").removePrefix("Because you like "), fontSize = 11.sp, color = P.mute, maxLines = 1,
                        overflow = androidx.compose.ui.text.style.TextOverflow.Ellipsis)
                }
            }
        }
    }
    peek?.let { a ->
        val genres = a.optJSONArray("genres").strings().take(3).joinToString(" · ")
        PeekCard(a.optString("title"),
            listOfNotNull(a.optInt("score").takeIf { it > 0 }?.let { "★ $it%" }, genres.ifBlank { null },
                a.optJSONArray("studios").strings().firstOrNull()).joinToString(" · "),
            android.text.Html.fromHtml(a.optString("overview"), android.text.Html.FROM_HTML_MODE_COMPACT).toString().trim(),
            cover = { m -> ArrWebPoster(a.optString("poster"), a.optString("title"), m.aspectRatio(2f / 3f).clip(androidx.compose.foundation.shape.RoundedCornerShape(12.dp))) },
            primary = (followed[a.optInt("id")] ?: "Follow & download").let { label -> label to { if (label == "Follow & download" || label.startsWith("Couldn")) follow(a) } },
            openLabel = "More on AniList",
            open = { runCatching { ctx.startActivity(android.content.Intent(android.content.Intent.ACTION_VIEW,
                android.net.Uri.parse("https://anilist.co/anime/${a.optInt("id")}"))) } },
            extra = listOf("Find a torrent" to { SearchPrefill.text = a.optString("title"); nav.navigate("search/${android.net.Uri.encode(id)}/anime") }),
            note = a.optString("because"),
            onDismiss = { peek = null })
    }
}

/** H16: internet-down mode - when the server says the outside internet is down (but the home network works), say what still works. Checked every minute while Home is open. */
@Composable
fun InternetDownBanner(id: String) {
    var down by remember { mutableStateOf(false) }
    LaunchedEffect(id) {
        while (true) {
            down = runCatching { (Repo.callAny(id, "GET", "/v1/net/internet", timeout = 15_000) as? JSONObject)?.optBoolean("down", false) ?: false }.getOrDefault(false)
            kotlinx.coroutines.delay(60_000)
        }
    }
    if (!down) return
    Panel {
        PanelHead("Internet is down", "home network works", P.bad, small = true)
        Text("Your server, books, music, films on the server, the local AI and everything downloaded on this phone still work. Downloads and search wait until it is back.", fontSize = 13.sp)
    }
}

/** B4: "Finished <series> S2" on Home with the next step: similar shows (listed here), or hide it. Hidden per season in prefs. */
@Composable
fun SeasonFinishedCard(id: String) {
    val ctx = androidx.compose.ui.platform.LocalContext.current
    val sp = remember { ctx.getSharedPreferences("season_finished", android.content.Context.MODE_PRIVATE) }
    var cards by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var similar by remember { mutableStateOf<Map<String, List<String>>>(emptyMap()) }
    var note by remember { mutableStateOf<Map<String, String>>(emptyMap()) }
    var askFree by remember { mutableStateOf<JSONObject?>(null) }
    val scope = rememberCoroutineScope()
    LaunchedEffect(id) {
        cards = runCatching { (Repo.callAny(id, "GET", "/v1/assistant/season-finished", timeout = 60_000) as? JSONObject)?.optJSONArray("items").objects() }
            .getOrDefault(emptyList()).filterNot { sp.getBoolean(it.optString("key"), false) }.take(2)
    }
    cards.forEach { c ->
        val key = c.optString("key")
        Panel {
            PanelHead(c.optString("text"), "just finished", P.good, small = true)
            similar[key]?.let { list -> list.take(6).forEach { Lbl(it) } }
            note[key]?.let { Lbl(it) }
            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                if (similar[key] == null) HlChip("Similar shows", false) {
                    scope.launch {
                        val titles = runCatching {
                            Repo.similar(id, "tv", c.optString("series"))?.optJSONArray("items").objects().map { it.optString("title") }.filter { it.isNotBlank() }
                        }.getOrDefault(emptyList())
                        similar = similar + (key to titles.ifEmpty { listOf("Nothing to suggest yet - try again later") })
                    }
                }
                HlChip("Next season", false) {
                    scope.launch {
                        val d = runCatching {
                            Repo.callAny(id, "POST", "/v1/assistant/season-finished/next",
                                JSONObject().put("series_id", c.optString("series_id")).put("season", c.optInt("season"))) as? JSONObject
                        }.getOrNull()
                        note = note + (key to (d?.optString("text").takeIf { !it.isNullOrBlank() } ?: "Could not start the next season"))
                    }
                }
                HlChip("Free the space", false) {
                    scope.launch {
                        val d = runCatching {
                            Repo.callAny(id, "POST", "/v1/assistant/season-finished/free",
                                JSONObject().put("series_id", c.optString("series_id")).put("season", c.optInt("season"))) as? JSONObject
                        }.getOrNull()
                        if (d != null) askFree = d else note = note + (key to "Could not check the files")
                    }
                }
                HlChip("Hide", false) { sp.edit().putBoolean(key, true).apply(); cards = cards.filter { it.optString("key") != key } }
            }
        }
    }
    askFree?.let { d ->
        val gb = d.optLong("bytes") / 1_073_741_824.0
        AlertDialog(
            onDismissRequest = { askFree = null },
            title = { Text("Free the space?") },
            text = { Text("${d.optString("series")} S${d.optInt("season")}: ${d.optInt("files")} files, ${"%.1f".format(java.util.Locale.US, gb)} GB. They move to the TV library's .trash folder - not deleted - and can be brought back from the server.") },
            confirmButton = {
                TextButton(onClick = {
                    val card = askFree
                    askFree = null
                    if (card != null) scope.launch {
                        val r2 = runCatching {
                            Repo.callAny(id, "POST", "/v1/assistant/season-finished/free",
                                JSONObject().put("series_id", card.optString("series_id")).put("season", card.optInt("season")).put("confirm", true)) as? JSONObject
                        }.getOrNull()
                        val k = "season_done:${card.optString("series")}:${card.optInt("season")}"
                        note = note + (k to (r2?.optString("trash")?.takeIf { it.isNotBlank() }?.let { "Moved ${r2.optInt("files")} files to .trash" } ?: "Could not free it"))
                    }
                }) { Text("Free it") }
            },
            dismissButton = { TextButton(onClick = { askFree = null }) { Text("Cancel") } })
    }
}

/** E1: "Where was I?" on Home. Shown once when the app is opened after more than 6 hours away (and only if there is something to say). */
@Composable
fun WhereWasICard(id: String) {
    val ctx = androidx.compose.ui.platform.LocalContext.current
    var lines by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var hidden by remember { mutableStateOf(false) }
    LaunchedEffect(id) {
        val sp = ctx.getSharedPreferences("where_was_i", android.content.Context.MODE_PRIVATE)
        val last = sp.getLong("last_open", 0L)
        val now = System.currentTimeMillis()
        sp.edit().putLong("last_open", now).apply()
        if (last == 0L || now - last < 6 * 3_600_000L) return@LaunchedEffect
        lines = runCatching { (Repo.callAny(id, "GET", "/v1/assistant/where-was-i", timeout = 45_000) as? JSONObject)?.optJSONArray("lines").objects() }
            .getOrDefault(emptyList())
    }
    if (hidden || lines.isEmpty()) return
    Panel(onClick = { hidden = true }) {
        PanelHead("Where was I?", "tap to hide", P.mute, small = true)
        lines.take(6).forEach { Text(it.optString("text"), fontSize = 13.sp) }
    }
}

/** H13: the automatic private diary (one line per night, written 23:30). Shows the newest 7; tap to see more. */
@Composable
internal fun DiaryPanel(id: String) {
    var items by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var more by remember { mutableStateOf(false) }
    LaunchedEffect(id) { items = runCatching { (Repo.callAny(id, "GET", "/v1/diary", timeout = 30_000) as? JSONObject)?.optJSONArray("items").objects() }.getOrDefault(emptyList()) }
    if (items.isEmpty()) return
    Panel(onClick = { more = !more }) {
        PanelHead("Diary", if (more) "tap for less" else "tap for more", P.mute, small = true)
        items.take(if (more) 30 else 3).forEach { Text(it.optString("text").ifBlank { it.optString("entry") }, fontSize = 13.sp) }
    }
}

/** E2: the weekly "what you liked" note, on the Assistant page. */
@Composable
internal fun DigestPanel(id: String) {
    var text by remember { mutableStateOf("") }
    LaunchedEffect(id) { text = runCatching { (Repo.callAny(id, "GET", "/v1/assistant/digest/weekly", timeout = 45_000) as? JSONObject)?.optString("text").orEmpty() }.getOrDefault("") }
    if (text.isBlank()) return
    Panel {
        PanelHead("This week", null, small = true)
        Text(text, fontSize = 13.sp)
    }
}

/** G2: "Going away" - packs the next manga chapters for a trip, sized to the phone's free space minus 5 GB, on any network the owner is on. */
@Composable
internal fun TravelPackPanel(id: String, r: Runner) {
    val ctx = androidx.compose.ui.platform.LocalContext.current
    var days by remember { mutableIntStateOf(3) }
    var note by remember { mutableStateOf<String?>(null) }
    val server = Repo.servers.value.firstOrNull { it.id == id }
    Panel {
        PanelHead("Going away", null, small = true)
        Text("Downloads the next chapters of what you read (and lists the audiobook to keep) for the days you are away.", fontSize = 13.sp)
        ChipRow { listOf(1, 3, 7).forEach { d -> HlChip("$d day${if (d > 1) "s" else ""}", days == d) { days = d } } }
        HlButton(if (r.busy) "Packing…" else "Pack for $days day${if (days > 1) "s" else ""}", small = true, enabled = !r.busy && server != null) {
            r.run {
                val freeGb = (OfflineBooks.dirFree(ctx) / 1_073_741_824.0).coerceAtLeast(0.0)
                val d = Repo.callAny(id, "GET", "/v1/assistant/travel-pack?days=$days&free_gb=${"%.1f".format(java.util.Locale.US, freeGb)}", timeout = 60_000) as? JSONObject
                val items = d?.optJSONArray("items").objects()
                var added = 0
                items.filter { it.optString("kind") == "manga" }.forEach { it0 ->
                    val iid = it0.optString("iid")
                    if (iid.isNotBlank() && !OfflineBooks.has(ctx, id, iid)) {
                        val li = LibItem(iid, it0.optString("title"), it0.optString("title").substringBefore(" Ch "), "cbz", it0.optLong("bytes"), 0L)
                        if (runCatching { OfflineBooks.download(ctx, id, li, kind = "manga", trip = true) }.isSuccess) added++
                    }
                }
                val audio = items.filter { it.optString("kind") == "audiobook" }.joinToString(", ") { it.optString("title") }
                note = "Packed $added chapter(s)" + (if (audio.isNotBlank()) " · keep the audiobook: $audio" else "") + " · ${d?.optInt("skipped") ?: 0} did not fit"
            }
        }
        note?.let { Lbl(it) }
    }
}

/** I5: idea inbox - type (or dictate with the keyboard mic) an idea; the server titles and tags it. */
@Composable
internal fun IdeaInboxPanel(id: String, r: Runner) {
    var tick by remember { mutableIntStateOf(0) }
    var items by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var text by remember { mutableStateOf("") }
    LaunchedEffect(id, tick) { items = runCatching { (Repo.callAny(id, "GET", "/v1/ideas") as? JSONObject)?.optJSONArray("items").objects() }.getOrDefault(emptyList()) }
    Panel {
        PanelHead("Idea inbox", "${items.size}", P.mute, small = true)
        OutlinedTextField(text, { text = it.take(500) }, modifier = Modifier.fillMaxWidth(), label = { Text("An idea…") })
        HlButton("Save idea", small = true, enabled = text.isNotBlank() && !r.busy) {
            val t = text
            r.run { Repo.callAny(id, "POST", "/v1/ideas", JSONObject().put("text", t)); text = ""; tick++ }
        }
        items.take(5).forEach { i -> ListRow(i.optString("title"), i.optJSONArray("tags")?.let { a -> (0 until a.length()).joinToString(" · ") { a.optString(it) } }) }
    }
}

/** I7: real-life "save game" - one tap remembers where you are, what you were watching/doing and your open to-dos; shows the last few. */
@Composable
internal fun SaveGamePanel(id: String, r: Runner) {
    var tick by remember { mutableIntStateOf(0) }
    var items by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var label by remember { mutableStateOf("") }
    var open by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(id, tick) { items = runCatching { (Repo.callAny(id, "GET", "/v1/savegame") as? JSONObject)?.optJSONArray("items").objects() }.getOrDefault(emptyList()) }
    Panel {
        PanelHead("Save game", "${items.size} saved", P.mute, small = true)
        Text("One tap remembers where you are, what you were watching and your open to-dos, so you can pick up later.", fontSize = 13.sp)
        OutlinedTextField(label, { label = it.take(60) }, modifier = Modifier.fillMaxWidth(), label = { Text("Name (optional)") })
        HlButton(if (r.busy) "Saving…" else "Save now", small = true, enabled = !r.busy) {
            val l = label
            r.run { Repo.callAny(id, "POST", "/v1/savegame", JSONObject().put("label", l), timeout = 60_000); label = ""; tick++ }
        }
        items.take(5).forEach { sv ->
            val key = sv.optString("id")
            fun list(k: String) = sv.optJSONArray(k)?.let { a -> (0 until a.length()).map { a.optString(it) }.filter { it.isNotBlank() } }.orEmpty()
            val watching = list("was_watching"); val todos = list("open_todos"); val screens = list("screens")
            ListRow(sv.optString("label").ifBlank { "Saved point" },
                listOf(sv.optString("place"), watching.firstOrNull()?.let { "watching $it" }, if (todos.isNotEmpty()) "${todos.size} to-dos" else null).filterNotNull().filter { it.isNotBlank() }.joinToString(" · "),
                onClick = { open = if (open == key) null else key })
            if (open == key) {
                if (watching.isNotEmpty()) Lbl("Watching: " + watching.joinToString(", "))
                if (todos.isNotEmpty()) Lbl("To-dos: " + todos.joinToString("; "))
                if (screens.isNotEmpty()) Lbl("Screens: " + screens.joinToString("; "))
            }
        }
    }
}

/** H2: parts drawer - search what is in which drawer, and add a part in one line. */
@Composable
internal fun PartsPanel(id: String, r: Runner) {
    var tick by remember { mutableIntStateOf(0) }
    var items by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var q by remember { mutableStateOf("") }
    var name by remember { mutableStateOf("") }
    var where by remember { mutableStateOf("") }
    LaunchedEffect(id, tick, q) {
        kotlinx.coroutines.delay(250)
        items = runCatching { (Repo.callAny(id, "GET", "/v1/parts?q=" + java.net.URLEncoder.encode(q, "UTF-8")) as? JSONObject)?.optJSONArray("items").objects() }.getOrDefault(emptyList())
    }
    Panel {
        PanelHead("Parts drawer", "${items.size}", P.mute, small = true)
        SearchField(q, { q = it.take(60) }, modifier = Modifier.fillMaxWidth(), label = { Text("Find a part (10k, ESP32, 0603…)") })
        items.take(8).forEach { pt -> ListRow("${pt.optString("name")} x${pt.optInt("qty", 1)}", listOf(pt.optString("value"), pt.optString("package"), pt.optString("location")).filter { it.isNotBlank() }.joinToString(" · ")) }
        // photo of a drawer / component box: the server's local vision model describes it and the text fills the name field
        val ctx = androidx.compose.ui.platform.LocalContext.current
        var photoNote by remember { mutableStateOf<String?>(null) }
        val pick = androidx.activity.compose.rememberLauncherForActivityResult(androidx.activity.result.contract.ActivityResultContracts.GetContent()) { uri ->
            if (uri != null) r.run {
                photoNote = "Looking at the photo…"
                val b64 = withContext(kotlinx.coroutines.Dispatchers.IO) {
                    val src = decodePhoto(ctx, uri, 800) ?: return@withContext ""
                    val scale = 800f / maxOf(src.width, src.height).coerceAtLeast(1)
                    val bmp = if (scale < 1f) android.graphics.Bitmap.createScaledBitmap(src, (src.width * scale).toInt().coerceAtLeast(1), (src.height * scale).toInt().coerceAtLeast(1), true) else src
                    val out = java.io.ByteArrayOutputStream()
                    bmp.compress(android.graphics.Bitmap.CompressFormat.JPEG, 80, out)
                    android.util.Base64.encodeToString(out.toByteArray(), android.util.Base64.NO_WRAP)
                }
                val cap = (Repo.callAny(id, "POST", "/v1/parts/photo", JSONObject().put("image", b64), timeout = 180_000) as? JSONObject)?.optString("caption").orEmpty()
                if (cap.isNotBlank()) name = cap.take(80)
                photoNote = if (cap.isBlank()) "Could not read that photo" else "Seen: $cap"
            }
        }
        HlButton("Photo of a drawer", small = true, enabled = !r.busy) { pick.launch("image/*") }
        photoNote?.let { Lbl(it) }
        OutlinedTextField(name, { name = it.take(80) }, modifier = Modifier.fillMaxWidth(), label = { Text("New part (e.g. 10k resistor 0603)") })
        OutlinedTextField(where, { where = it.take(60) }, modifier = Modifier.fillMaxWidth(), label = { Text("Drawer / box") })
        HlButton("Add part", small = true, enabled = name.isNotBlank() && !r.busy) {
            val n = name; val w = where
            r.run { Repo.callAny(id, "POST", "/v1/parts", JSONObject().put("name", n).put("location", w)); name = ""; tick++ }
        }
    }
}

/** I6: soundscapes - rain, brown noise, ocean, cafe, fire; made on the server, looped here. Stops when you leave the page. */
@Composable
internal fun SoundscapePanel(id: String, r: Runner) {
    val ctx = androidx.compose.ui.platform.LocalContext.current
    var playing by remember { mutableStateOf<String?>(null) }
    var note by remember { mutableStateOf<String?>(null) }
    val player = remember { arrayOfNulls<android.media.MediaPlayer>(1) }
    androidx.compose.runtime.DisposableEffect(Unit) { onDispose { runCatching { player[0]?.release() }; player[0] = null } }
    fun stop() { runCatching { player[0]?.stop(); player[0]?.release() }; player[0] = null; playing = null }
    Panel {
        PanelHead("Sounds", playing ?: "off", P.mute, small = true)
        ChipRow {
            listOf("rain", "brown", "ocean", "cafe", "fire").forEach { k ->
                HlChip(k.replaceFirstChar { it.uppercase() }, playing == k) {
                    if (playing == k) stop() else r.run {
                        stop(); note = "Making $k…"
                        val f = java.io.File(ctx.cacheDir, "soundscape-$k.wav")
                        try {
                            val bytes = Repo.bytesAt(id, "/v1/soundscape/$k?seconds=60")
                            withContext(kotlinx.coroutines.Dispatchers.IO) { f.writeBytes(bytes) }
                        } finally { note = null }
                        stop()          // a second tap may have started another sound meanwhile
                        player[0] = android.media.MediaPlayer().apply { setDataSource(f.absolutePath); isLooping = true; prepare(); start() }
                        playing = k
                    }
                }
            }
        }
        note?.let { Lbl(it) }
    }
}

/** M2 #6: the long-term memory notebook - things the assistant should remember (never passwords: the server strips them). Search or add. */
@Composable
internal fun MemoryNotebookPanel(id: String, r: Runner) {
    var tick by remember { mutableIntStateOf(0) }
    var items by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var q by remember { mutableStateOf("") }
    var text by remember { mutableStateOf("") }
    LaunchedEffect(id, tick, q) {
        kotlinx.coroutines.delay(250)
        items = runCatching { (Repo.callAny(id, "GET", "/v1/memory?q=" + java.net.URLEncoder.encode(q, "UTF-8")) as? JSONObject)?.optJSONArray("items").objects() }.getOrDefault(emptyList())
    }
    Panel {
        PanelHead("Memory notebook", "${items.size}", P.mute, small = true)
        SearchField(q, { q = it.take(60) }, modifier = Modifier.fillMaxWidth(), label = { Text("Search what I remember") })
        items.take(6).forEach { m -> ListRow(m.optString("text"), m.optString("tags").takeIf { it.isNotBlank() }) }
        // M2 #7: write a short research note (Wikipedia summary) about what is typed in the search field; it lands in Notes > Research
        var research by remember { mutableStateOf<String?>(null) }
        HlButton("Research “" + q.take(20) + "”", small = true, enabled = q.length >= 2 && !r.busy) {
            val topic = q
            r.run {
                val d = runCatching { Repo.callAny(id, "POST", "/v1/research", JSONObject().put("topic", topic), timeout = 60_000) as? JSONObject }.getOrNull()
                research = if (d == null) "Nothing found for that topic." else "Saved in Notes > ${d.optString("note")}: ${d.optString("summary")}"
            }
        }
        research?.let { Lbl(it) }
        OutlinedTextField(text, { text = it.take(500) }, modifier = Modifier.fillMaxWidth(), label = { Text("Remember this… (no passwords)") })
        HlButton("Remember", small = true, enabled = text.length >= 3 && !r.busy) {
            val t = text
            r.run { Repo.callAny(id, "POST", "/v1/memory", JSONObject().put("text", t)); text = ""; tick++ }
        }
    }
}

/** M2 #4/#5/#18: this week's plan, the habits found (suggestions only) and a button that queues the weekly checks for a quiet moment. */
@Composable
internal fun WeekPlanPanel(id: String, r: Runner) {
    var tick by remember { mutableIntStateOf(0) }
    var lines by remember { mutableStateOf<List<String>>(emptyList()) }
    var routines by remember { mutableStateOf<List<String>>(emptyList()) }
    var queued by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    LaunchedEffect(id, tick) {
        lines = runCatching { (Repo.callAny(id, "GET", "/v1/assistant/week-plan", timeout = 45_000) as? JSONObject)?.optJSONArray("lines")?.let { a -> (0 until a.length()).map { a.optString(it) } } }.getOrNull().orEmpty()
        routines = runCatching { (Repo.callAny(id, "GET", "/v1/assistant/routines", timeout = 45_000) as? JSONObject)?.optJSONArray("items").objects().map { it.optString("text") } }.getOrDefault(emptyList())
        queued = runCatching { (Repo.callAny(id, "GET", "/v1/assistant/queue") as? JSONObject)?.optJSONArray("items").objects() }.getOrDefault(emptyList())
    }
    Panel {
        PanelHead("My week", null, small = true)
        if (lines.isEmpty()) Text("Nothing planned in the next 7 days.", fontSize = 13.sp) else lines.take(8).forEach { Text(it, fontSize = 13.sp) }
        if (routines.isNotEmpty()) { Lbl("Habits I noticed"); routines.take(3).forEach { Text(it, fontSize = 13.sp) } }
        val waiting = queued.filter { !it.optBoolean("done") }
        Lbl(if (waiting.isEmpty()) "Quiet-time queue: empty" else "Waiting for a quiet moment: " + waiting.joinToString(", ") { it.optString("task") })
        ChipRow {
            listOf("restore_drill", "dub_radar", "season_refresh", "scan_notes").forEach { t ->
                HlChip(t.replace('_', ' '), false) { r.run { Repo.callAny(id, "POST", "/v1/assistant/queue", JSONObject().put("task", t)); tick++ } }
            }
        }
    }
}

/** I2: typing and coding trainer - a 4-line exercise from your own code or notes; type it, tap Check for speed and accuracy. */
@Composable
internal fun TrainerPanel(id: String, r: Runner) {
    var tick by remember { mutableIntStateOf(0) }
    var target by remember { mutableStateOf("") }
    var file by remember { mutableStateOf("") }
    var typed by remember { mutableStateOf("") }
    var startedAt by remember { mutableStateOf(0L) }
    var result by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(id, tick) {
        val d = runCatching { Repo.callAny(id, "GET", "/v1/trainer/next", timeout = 30_000) as? JSONObject }.getOrNull()
        target = d?.optString("text").orEmpty(); file = d?.optString("file").orEmpty(); typed = ""; startedAt = 0L; result = null
    }
    if (target.isBlank()) return
    Panel {
        PanelHead("Typing trainer", file.ifBlank { "example" }, P.mute, small = true)
        Text(target, fontSize = 12.sp, fontFamily = androidx.compose.ui.text.font.FontFamily.Monospace)
        OutlinedTextField(typed, { if (startedAt == 0L && it.isNotEmpty()) startedAt = System.currentTimeMillis(); typed = it }, modifier = Modifier.fillMaxWidth(), label = { Text("Type it here") })
        Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            HlButton("Check", small = true, enabled = typed.isNotBlank() && !r.busy) {
                val secs = ((System.currentTimeMillis() - startedAt) / 1000.0).coerceAtLeast(1.0)
                val exp = target; val tp = typed
                r.run {
                    val d = Repo.callAny(id, "POST", "/v1/trainer/score", JSONObject().put("expected", exp).put("typed", tp).put("seconds", secs)) as? JSONObject
                    result = d?.let { "${it.optDouble("wpm")} wpm · ${it.optDouble("accuracy")} % right · ${it.optInt("errors")} mistakes · best ${it.optDouble("best_wpm")} wpm" }
                }
            }
            HlButton("Another", small = true) { tick++ }
        }
        result?.let { Lbl(it) }
    }
}

/** M2 #20: skills - named automations built only from the safe quiet-time tasks. Run one, or save a new one from the chips. */
@Composable
internal fun SkillsPanel(id: String, r: Runner) {
    var tick by remember { mutableIntStateOf(0) }
    var items by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var allowed by remember { mutableStateOf<List<String>>(emptyList()) }
    var name by remember { mutableStateOf("") }
    var steps by remember { mutableStateOf<List<String>>(emptyList()) }
    var note by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(id, tick) {
        val d = runCatching { Repo.callAny(id, "GET", "/v1/skills") as? JSONObject }.getOrNull()
        items = d?.optJSONArray("items").objects()
        allowed = d?.optJSONArray("allowed")?.let { a -> (0 until a.length()).map { a.optString(it) } }.orEmpty()
    }
    Panel {
        PanelHead("Skills", "${items.size}", P.mute, small = true)
        items.forEach { sk ->
            ListRow(sk.optString("name"), sk.optJSONArray("steps")?.let { a -> (0 until a.length()).joinToString(" → ") { a.optString(it).replace('_', ' ') } },
                onClick = { r.run { val d = Repo.callAny(id, "POST", "/v1/skills/" + java.net.URLEncoder.encode(sk.optString("name"), "UTF-8") + "/run", JSONObject(), timeout = 300_000) as? JSONObject
                    note = d?.optJSONArray("results").objects().joinToString("; ") { (if (it.optBoolean("ok")) "ok " else "failed ") + it.optString("step").replace('_', ' ') } } })
        }
        note?.let { Lbl(it) }
        OutlinedTextField(name, { name = it.take(40) }, modifier = Modifier.fillMaxWidth(), label = { Text("New skill name") })
        ChipRow { allowed.forEach { t -> HlChip(t.replace('_', ' '), t in steps) { steps = if (t in steps) steps - t else steps + t } } }
        HlButton("Save skill", small = true, enabled = name.length >= 2 && steps.isNotEmpty() && !r.busy) {
            val n = name; val st = steps
            r.run { Repo.callAny(id, "POST", "/v1/skills", JSONObject().put("name", n).put("steps", org.json.JSONArray(st))); name = ""; steps = emptyList(); tick++ }
        }
        Hint("Tap a skill to run it. Skills can only use the safe quiet-time tasks.")
    }
}

/** H6: class recorder - records a lesson (works with the screen off), sends it in pieces, and the server writes a transcript note under Classes/. */
@Composable
internal fun ClassRecorderPanel(id: String, r: Runner) {
    val ctx = androidx.compose.ui.platform.LocalContext.current
    var subject by remember { mutableStateOf("") }
    var title by remember { mutableStateOf("") }
    var tick by remember { mutableIntStateOf(0) }
    var items by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    val st = ClassRecorderService.state
    LaunchedEffect(id, tick) { items = runCatching { (Repo.callAny(id, "GET", "/v1/classes") as? JSONObject)?.optJSONArray("items").objects() }.getOrDefault(emptyList()) }
    LaunchedEffect(Unit) { withContext(kotlinx.coroutines.Dispatchers.IO) { ClassLessons.finishLeft(ctx) } }
    var clock by remember { mutableIntStateOf(0) }                 // the recorder's counters are plain fields: look again every 2 s
    LaunchedEffect(Unit) { while (true) { kotlinx.coroutines.delay(2_000); clock++; if (clock % 5 == 0) tick++ } }
    val perm = androidx.activity.compose.rememberLauncherForActivityResult(androidx.activity.result.contract.ActivityResultContracts.RequestPermission()) { ok ->
        if (ok) ClassRecorderService.start(ctx, id, title, subject)
    }
    Panel {
        clock
        PanelHead("Class recorder", if (st.recording) "recording" else "${items.size} lessons", if (st.recording) P.bad else P.mute, small = true)
        if (!st.recording) {
            OutlinedTextField(subject, { subject = it.take(40) }, modifier = Modifier.fillMaxWidth(), label = { Text("Subject") })
            OutlinedTextField(title, { title = it.take(60) }, modifier = Modifier.fillMaxWidth(), label = { Text("Lesson (optional)") })
            HlButton("Start recording", small = true) {
                if (androidx.core.content.ContextCompat.checkSelfPermission(ctx, android.Manifest.permission.RECORD_AUDIO) == android.content.pm.PackageManager.PERMISSION_GRANTED)
                    ClassRecorderService.start(ctx, id, title, subject)
                else perm.launch(android.Manifest.permission.RECORD_AUDIO)
            }
        } else {
            val mins = ((System.currentTimeMillis() - st.startedAt) / 60_000).toInt()
            Text("Recording for $mins min · ${st.sent} of ${st.pieces} pieces sent", fontSize = 13.sp)
            HlButton("Stop and send", small = true) { ClassRecorderService.stop(ctx) }
        }
        st.note?.let { Lbl(it) }
        items.take(4).forEach { c -> ListRow(c.optString("title").ifBlank { c.optString("subject") }.ifBlank { "Lesson" }, c.optString("day") + " · " + c.optString("state") + (c.optString("note").takeIf { it.isNotBlank() }?.let { " · $it" } ?: "")) }
    }
}

/** Round 4 #19: the audit log - everything the assistant did by itself, newest first; risky kinds (delete, move, send, failed) are tagged. */
@Composable
internal fun AuditPanel(id: String) {
    var items by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var risky by remember { mutableStateOf(false) }
    var open by remember { mutableStateOf(false) }
    LaunchedEffect(id, risky) {
        items = runCatching { (Repo.callAny(id, "GET", "/v1/assistant/audit?days=14" + if (risky) "&only=blocked" else "", timeout = 45_000) as? JSONObject)?.optJSONArray("items").objects() }.getOrDefault(emptyList())
    }
    Panel(onClick = { open = !open }) {
        PanelHead("Audit log", "${items.size} in 14 days", P.mute, small = true)
        if (open) {
            ChipRow { HlChip("All", !risky) { risky = false }; HlChip("Risky only", risky) { risky = true } }
            val fmt = java.text.SimpleDateFormat("d MMM HH:mm", java.util.Locale.getDefault())
            items.take(12).forEach { a ->
                ListRow((if (a.optBoolean("high_trust")) "⚠ " else "") + a.optString("text"),
                    fmt.format(java.util.Date(a.optLong("at") * 1000)) + " · " + a.optString("why") + (if (a.optBoolean("undone")) " · undone" else "") + (if (!a.optBoolean("ok")) " · failed" else ""))
            }
        }
    }
}

/** Round 4 #11: themed shelves from your library (short films, comfort, series to finish). Tap to open. */
@Composable
internal fun ShelvesPanel(id: String) {
    var shelves by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var open by remember { mutableStateOf(false) }
    LaunchedEffect(id) { shelves = runCatching { (Repo.callAny(id, "GET", "/v1/assistant/shelves", timeout = 60_000) as? JSONObject)?.optJSONArray("shelves").objects() }.getOrDefault(emptyList()) }
    if (shelves.isEmpty()) return
    Panel(onClick = { open = !open }) {
        PanelHead("Picked for you", if (open) "tap to close" else "${shelves.size} shelves", P.mute, small = true)
        if (open) shelves.forEach { sh ->
            Lbl(sh.optString("name"))
            sh.optJSONArray("items").objects().take(6).forEach { Text("${it.optString("title")} - ${it.optString("note")}", fontSize = 13.sp) }
        }
    }
}

/** Round 4 #6: errands - pick one, read the plan, then Approve (nothing runs before that) or Cancel. */
@Composable
internal fun ErrandsPanel(id: String, r: Runner) {
    var templates by remember { mutableStateOf<List<Pair<String, String>>>(emptyList()) }
    var plan by remember { mutableStateOf<JSONObject?>(null) }
    LaunchedEffect(id) {
        val d = runCatching { Repo.callAny(id, "GET", "/v1/errands") as? JSONObject }.getOrNull()
        val t = d?.optJSONObject("templates")
        templates = t?.keys()?.asSequence()?.map { it to t.optJSONObject(it)?.optString("title").orEmpty() }?.toList().orEmpty()
    }
    Panel {
        PanelHead("Errands", plan?.optString("state") ?: "${templates.size} ready", P.mute, small = true)
        val cur = plan
        if (cur == null) {
            Text("Pick one. I show the plan first and do nothing until you approve.", fontSize = 13.sp)
            ChipRow { templates.forEach { (k, title) -> HlChip(title, false) { r.run { plan = Repo.callAny(id, "POST", "/v1/errands/plan", JSONObject().put("name", k)) as? JSONObject } } } }
        } else {
            Text(cur.optString("title"), fontSize = 14.sp)
            cur.optJSONArray("steps").objects().forEach { st ->
                Lbl((when (st.optString("state")) { "done" -> "✓ "; "failed" -> "✗ "; else -> "• " }) + st.optString("label") + (st.optString("result").takeIf { it.isNotBlank() }?.let { " — $it" } ?: ""))
            }
            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                if (cur.optString("state") == "planned") {
                    HlButton("Approve", small = true, enabled = !r.busy) { val eid = cur.optString("id"); r.run { plan = Repo.callAny(id, "POST", "/v1/errands/$eid/approve", JSONObject(), timeout = 120_000) as? JSONObject } }
                    HlButton("Cancel", small = true) { val eid = cur.optString("id"); r.run { Repo.callAny(id, "POST", "/v1/errands/$eid/cancel", JSONObject()); plan = null } }
                } else HlButton("Done", small = true) { plan = null }
            }
        }
    }
}

/** H7/H8/H9: free games right now (Epic + Steam, with the store link) and a Steam price watch (name + target in euros; the server reads the price every 6 h). */
@Composable
internal fun GamesPanel(id: String, r: Runner) {
    val ctx = androidx.compose.ui.platform.LocalContext.current
    var tick by remember { mutableIntStateOf(0) }
    var free by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var watches by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var name by remember { mutableStateOf("") }
    var target by remember { mutableStateOf("") }
    LaunchedEffect(id, tick) {
        free = runCatching { (Repo.callAny(id, "GET", "/v1/games/free", timeout = 45_000) as? JSONObject)?.optJSONArray("items").objects() }.getOrDefault(emptyList())
        watches = runCatching { (Repo.callAny(id, "GET", "/v1/prices") as? JSONObject)?.optJSONArray("items").objects() }.getOrDefault(emptyList())
    }
    Panel {
        PanelHead("Games", "${free.count { it.optString("kind", "free_now") != "upcoming" }} free now", P.mute, small = true)
        free.take(8).forEach { g ->
            val url = g.optString("url")
            ListRow(g.optString("title") + "  ·  " + g.optString("store", "epic"), if (g.optString("kind") == "upcoming") "free soon" else "free now",
                onClick = if (url.isNotBlank()) ({ runCatching { ctx.startActivity(android.content.Intent(android.content.Intent.ACTION_VIEW, android.net.Uri.parse(url)).addFlags(android.content.Intent.FLAG_ACTIVITY_NEW_TASK)) } }) else null)
        }
        Lbl("Price watch (Steam, in euros)")
        watches.take(8).forEach { w ->
            val h = w.optJSONArray("history")
            val last = h?.let { if (it.length() > 0) it.optDouble(it.length() - 1) else null }
            ListRow(w.optString("name") + (last?.let { "  ·  €" + "%.2f".format(java.util.Locale.US, it) } ?: "  ·  waiting for the first price"),
                w.optString("alert").takeIf { it.isNotBlank() && it != "null" } ?: w.optDouble("target").takeIf { !it.isNaN() }?.let { "target €$it" })
        }
        OutlinedTextField(name, { name = it.take(60) }, modifier = Modifier.fillMaxWidth(), label = { Text("Game to watch") })
        OutlinedTextField(target, { target = it.take(8) }, modifier = Modifier.fillMaxWidth(), label = { Text("Tell me under € (optional)") })
        HlButton("Watch", small = true, enabled = name.length >= 2 && !r.busy) {
            val n = name; val t = target.replace(',', '.').toDoubleOrNull()
            r.run {
                val b = JSONObject().put("name", n); if (t != null) b.put("target", t)
                Repo.callAny(id, "POST", "/v1/prices/watch", b); Repo.callAny(id, "POST", "/v1/prices/sample-steam", JSONObject(), timeout = 90_000); name = ""; target = ""; tick++
            }
        }
    }
}

/** H3 (read-only half): boards plugged into the server and what they are. Flashing stays a separate, approved step. */
@Composable
internal fun FirmwarePanel(id: String, r: Runner) {
    var items by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var note by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(id) { items = runCatching { (Repo.callAny(id, "GET", "/v1/firmware/devices", timeout = 30_000) as? JSONObject)?.optJSONArray("items").objects() }.getOrDefault(emptyList()) }
    if (items.isEmpty()) return
    Panel {
        PanelHead("Boards on the server", "${items.size}", P.mute, small = true)
        items.forEach { d ->
            ListRow(d.optString("description").ifBlank { d.optString("vendor") } + "  ·  " + d.optString("device"), d.optString("vendor") + " · " + d.optString("next"),
                onClick = if (d.optBoolean("busy") || !d.optString("family").startsWith("esp")) null else ({
                    r.run { val o = Repo.callAny(id, "POST", "/v1/firmware/identify", JSONObject().put("port", d.optString("device")), timeout = 60_000) as? JSONObject
                        note = o?.let { if (it.optBoolean("ok")) "Chip: ${it.optString("chip")}" else "Could not read it: ${it.optString("output").takeLast(120)}" } } }))
        }
        note?.let { Lbl(it) }
        Hint("Tap an ESP board to read its chip type. Building and flashing firmware is not done from here yet.")
    }
}

/** Round 4 #18: mini-app ideas. Describe one; it only becomes a proposal. Approve sends it to the coding agent's list; Discard drops it. Nothing is built here. */
@Composable
internal fun MiniAppIdeasPanel(id: String, r: Runner) {
    var tick by remember { mutableIntStateOf(0) }
    var items by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var idea by remember { mutableStateOf("") }
    LaunchedEffect(id, tick) { items = runCatching { (Repo.callAny(id, "GET", "/v1/assistant/mini-apps") as? JSONObject)?.optJSONArray("items").objects() }.getOrDefault(emptyList()) }
    Panel {
        PanelHead("Mini-app ideas", "${items.count { it.optString("state") == "proposed" }} waiting", P.mute, small = true)
        OutlinedTextField(idea, { idea = it.take(300) }, modifier = Modifier.fillMaxWidth(), label = { Text("A small app or automation you would like…") })
        HlButton("Propose", small = true, enabled = idea.length >= 8 && !r.busy) { val t = idea; r.run { Repo.callAny(id, "POST", "/v1/assistant/mini-apps", JSONObject().put("idea", t)); idea = ""; tick++ } }
        items.filter { it.optString("state") == "proposed" }.take(4).forEach { p ->
            ListRow(p.optString("idea"), "waiting for you")
            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                HlButton("Approve", small = true, enabled = !r.busy) { val pid = p.optString("id"); r.run { Repo.callAny(id, "POST", "/v1/assistant/mini-apps/$pid/approve", JSONObject()); tick++ } }
                HlButton("Discard", small = true, enabled = !r.busy) { val pid = p.optString("id"); r.run { Repo.callAny(id, "POST", "/v1/assistant/mini-apps/$pid/discard", JSONObject()); tick++ } }
            }
        }
    }
}

/** H4: flashcards due today (spaced repetition). Tap to flip, then say how well you knew it. */
@Composable
internal fun FlashcardsPanel(id: String, r: Runner) {
    var tick by remember { mutableIntStateOf(0) }
    var cards by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var flipped by remember { mutableStateOf(false) }
    LaunchedEffect(id, tick) { cards = runCatching { (Repo.callAny(id, "GET", "/v1/flashcards/due") as? JSONObject)?.optJSONArray("items").objects() }.getOrDefault(emptyList()) }
    val c = cards.firstOrNull() ?: return
    Panel(onClick = { flipped = true }) {
        PanelHead("Flashcard", "${cards.size} due", P.mute, small = true)
        Text(c.optString("front"), fontSize = 15.sp)
        if (flipped) {
            Text(c.optString("back"), fontSize = 14.sp, color = P.acc)
            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                listOf("Forgot" to 1, "Hard" to 3, "Good" to 4, "Easy" to 5).forEach { (label, q) ->
                    HlButton(label, small = true) {
                        r.run { Repo.callAny(id, "POST", "/v1/flashcards/${c.optString("id")}/review", JSONObject().put("quality", q)); flipped = false; tick++ }
                    }
                }
            }
        } else Lbl("Tap to show the answer")
    }
}

/** H10: last night's sleep from the watch (hidden until the watch has sent a night). */
@Composable
internal fun SleepPanel(id: String) {
    var last by keptState<JSONObject?>("AssistantExtras.SleepPanel.last:$id", null)
    LaunchedEffect(id) { last = runCatching { (Repo.callAny(id, "GET", "/v1/sleep/last") as? JSONObject)?.optJSONObject("last") }.getOrNull() }
    val l = last ?: return
    Panel { PanelHead("Sleep", "${l.optDouble("hours")} h", P.mute, small = true); Lbl("${l.optString("day")} · ${l.optInt("restless_min")} restless minutes") }
}

/** M3 #20: "How my assistant behaves" - limits, rules and memory in plain lines, collapsed by default. */
@Composable
internal fun BehaviourPanel(id: String) {
    var sections by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var open by remember { mutableStateOf(false) }
    LaunchedEffect(id) { sections = runCatching { (Repo.callAny(id, "GET", "/v1/assistant/behaviour") as? JSONObject)?.optJSONArray("sections").objects() }.getOrDefault(emptyList()) }
    if (sections.isEmpty()) return
    Panel(onClick = { open = !open }) {
        PanelHead("How my assistant behaves", if (open) "tap to close" else "tap to read", P.mute, small = true)
        if (open) sections.forEach { sec ->
            GroupLbl(sec.optString("title"))
            val lines = sec.optJSONArray("lines")
            for (i in 0 until (lines?.length() ?: 0)) Text("• " + lines!!.optString(i), fontSize = 13.sp)
        }
    }
}
