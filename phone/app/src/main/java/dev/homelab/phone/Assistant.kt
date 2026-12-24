package dev.homelab.phone

import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.foundation.gestures.detectTransformGestures
import androidx.compose.ui.input.pointer.pointerInput
import android.net.Uri
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.OutlinedTextField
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
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONObject

/*
 * 2.64 screens on the server's new helpers (server 2.4.44): morning briefing, ask your documents, voice memo search
 * and subtitles. Each hides behind a "needs a server update" note when the server answers 404.
 */

private val P get() = ThemeState.palette

@Composable
private fun NeedsUpdate(what: String) = Column(Modifier.padding(16.dp)) {
    Panel { PanelHead("Needs a server update", null); Text("This server doesn't have $what yet.", fontSize = 13.sp) }
}

// ---------------------------------------------------------------------------- morning briefing

/** Today's briefing on Base (only when one was sent today). */
@Composable
fun BriefingCard(id: String, nav: NavHostController) {
    var last by remember(id) { mutableStateOf<JSONObject?>(null) }
    LaunchedEffect(id) { last = runCatching { Features.probe(id, "briefing") { Repo.briefingLast(id) } }.getOrNull() }
    val b = last ?: return
    val today = java.text.SimpleDateFormat("yyyy-MM-dd", java.util.Locale.US).format(java.util.Date())
    if (b.optString("day") != today || b.optString("text").isBlank()) return
    val x = b.optJSONObject("briefing")
    Panel(onClick = { nav.navigate("briefing/" + Uri.encode(id)) }) {
        val hour = java.util.Calendar.getInstance().get(java.util.Calendar.HOUR_OF_DAY)
        val greet = when (hour) { in 5..11 -> "Good morning"; in 12..18 -> "Good afternoon"; else -> "Good evening" }
        PanelHead(greet, java.text.SimpleDateFormat("EEE d MMM", java.util.Locale.getDefault()).format(java.util.Date()), P.acc, small = true)
        if (x == null) {   // older server: plain text only
            Text(b.optString("text"), fontSize = 13.sp, maxLines = 6, overflow = TextOverflow.Ellipsis)
            return@Panel
        }
        BriefWeather(x.optJSONObject("weather"))
        Spacer(Modifier.height(10.dp))
        BriefChips(x)
        x.optJSONArray("downloads")?.strings()?.takeIf { it.isNotEmpty() }?.let { d ->
            Spacer(Modifier.height(8.dp))
            Lbl("⬇ New: " + d.take(3).joinToString(" · ") + if (d.size > 3) "  +${d.size - 3}" else "")
        }
    }
}

/** 2026-11-22: the "Good morning" alert on Home, drawn as a card again instead of one long wall of text.
 *  Weather, three status chips, the open problems as short separate lines, new downloads; ✕ hides it like a swipe. */
@Composable
fun MorningCard(id: String, alert: Alert, nav: NavHostController) {
    var last by remember(id, alert.id) { mutableStateOf<JSONObject?>(null) }
    LaunchedEffect(id, alert.id) { last = runCatching { Repo.briefingLast(id) }.getOrNull() }
    val x = last?.optJSONObject("briefing")
    val hour = java.util.Calendar.getInstance().get(java.util.Calendar.HOUR_OF_DAY)
    val greet = when (hour) { in 5..11 -> "Good morning"; in 12..18 -> "Good afternoon"; else -> "Good evening" }
    Panel(onClick = { nav.navigate("briefing/" + Uri.encode(id)) }) {
        Row(verticalAlignment = androidx.compose.ui.Alignment.CenterVertically) {
            Column(Modifier.weight(1f)) {
                Text(greet, fontSize = 20.sp, fontWeight = androidx.compose.ui.text.font.FontWeight.SemiBold, color = P.text)
                Lbl(java.text.SimpleDateFormat("EEEE d MMMM", java.util.Locale.getDefault()).format(java.util.Date()))
            }
            Text("✕", fontSize = 16.sp, color = P.mute, modifier = Modifier
                .clip(androidx.compose.foundation.shape.CircleShape)
                .clickable { AlertHides.dismiss(id, alert) }.padding(10.dp))
        }
        Spacer(Modifier.height(10.dp))
        if (x == null) {   // still loading, or an older server: the alert text, one fact per line
            alert.text.removePrefix("Good morning - ").split(" · ").take(6).forEach {
                Text(it, fontSize = 13.sp, color = P.text, maxLines = 2, overflow = TextOverflow.Ellipsis)
            }
            return@Panel
        }
        BriefWeather(x.optJSONObject("weather"))
        Spacer(Modifier.height(12.dp))
        BriefChips(x)
        // Problems: "Weekly security check: 4 problems - a; b; c" becomes a heading and one short line each.
        val problems = x.optJSONArray("alerts").strings().flatMap { a ->
            val head = a.substringBefore(" - ", a)
            val rest = a.substringAfter(" - ", "").split("; ").map { it.trim().removeSuffix("…").trim() }.filter { it.isNotBlank() }
            if (rest.isEmpty()) listOf(head) else rest
        }
        if (problems.isNotEmpty()) {
            Spacer(Modifier.height(12.dp))
            Text("Needs a look", fontSize = 12.sp, color = P.mute)
            problems.take(4).forEach { t ->
                Row(Modifier.padding(top = 4.dp)) {
                    Text("•  ", fontSize = 13.sp, color = Warn)
                    Text(t.replace(Regex(", first seen .*$"), ""), fontSize = 13.sp, color = P.text, maxLines = 2,
                        overflow = TextOverflow.Ellipsis)
                }
            }
            if (problems.size > 4) Lbl("+${problems.size - 4} more")
        }
        x.optJSONArray("downloads")?.strings()?.takeIf { it.isNotEmpty() }?.let { d ->
            Spacer(Modifier.height(10.dp))
            Lbl("⬇ Filed overnight: " + d.take(3).joinToString(" · ") + if (d.size > 3) "  +${d.size - 3}" else "")
        }
    }
}

private fun skyIcon(sky: String) = when {
    "thunder" in sky -> "⛈"; "snow" in sky -> "❄"; "rain" in sky || "shower" in sky -> "🌧"; "drizzle" in sky -> "🌦"
    "fog" in sky -> "🌫"; "overcast" in sky -> "☁"; "cloud" in sky || "partly" in sky -> "⛅"; else -> "☀"
}

/** Big "now" temperature with sky icon, then min/max and rain chance. */
@Composable
private fun BriefWeather(w: JSONObject?) {
    if (w == null || w.isNull("min_c")) { Lbl("Weather not available"); return }
    val sky = w.optString("sky")
    Row(verticalAlignment = androidx.compose.ui.Alignment.CenterVertically) {
        Text(skyIcon(sky), fontSize = 34.sp, lineHeight = 41.sp)
        Spacer(Modifier.padding(start = 10.dp))
        Column(Modifier.weight(1f)) {
            Text(if (w.isNull("now_c")) "–" else "${w.optDouble("now_c").toInt()}°", fontSize = 30.sp, lineHeight = 37.sp, color = P.text)
            Lbl(sky.replaceFirstChar { it.uppercase() })
        }
        Column(horizontalAlignment = androidx.compose.ui.Alignment.End) {
            Text("↑ ${w.optDouble("max_c").toInt()}°   ↓ ${w.optDouble("min_c").toInt()}°", fontSize = 14.sp, color = P.text)
            val rain = w.optInt("rain_pct")
            IconText("💧 $rain%", fontSize = 13.sp, color = if (rain >= 50) P.acc2 else P.mute)
        }
    }
}

/** Server / backups / alerts as three coloured status chips. */
@Composable
private fun BriefChips(x: JSONObject) {
    val h = x.optJSONObject("health") ?: JSONObject()
    val root = h.optJSONArray("disks").objects().firstOrNull { it.optString("m") == "/" }
    val temp = if (h.isNull("temp")) null else h.optDouble("temp").toInt()
    val drivesOk = h.optBoolean("smart_ok", true)
    val serverBad = !drivesOk || (root?.optDouble("p") ?: 0.0) > 90 || (temp ?: 0) > 80
    val serverWarn = (root?.optDouble("p") ?: 0.0) > 80 || (temp ?: 0) > 70
    val bks = x.optJSONArray("backups").objects()
    val bkBad = bks.any { !it.optBoolean("ok") || (it.has("restore_ok") && !it.isNull("restore_ok") && !it.optBoolean("restore_ok")) }
    val newest = bks.mapNotNull { if (it.isNull("age_h")) null else it.optDouble("age_h") }.minOrNull()
    val alerts = x.optJSONArray("alerts")?.length() ?: 0
    Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
        KvBox("Server", buildString {
            append(if (!drivesOk) "Drive!" else root?.let { "${it.optDouble("p").toInt()}% disk" } ?: "OK")
            temp?.let { append(" · $it°") }
        }, Modifier.weight(1f), color = if (serverBad) Bad else if (serverWarn) Warn else Good)
        KvBox("Backup", if (bks.isEmpty()) "none" else if (bkBad) "Check" else newest?.let { "OK · ${it.toInt()} h" } ?: "OK",
            Modifier.weight(1f), color = if (bks.isEmpty()) Warn else if (bkBad) Bad else Good)
        KvBox("Alerts", if (alerts == 0) "None" else "$alerts open", Modifier.weight(1f), color = if (alerts == 0) Good else Warn)
    }
}

@Composable
fun BriefingScreen(id: String, nav: NavHostController) {
    val r = rememberRunner()
    var b by remember { mutableStateOf<JSONObject?>(null) }
    var st by keptState<JSONObject?>("Assistant.BriefingScreen.st:$id", null)
    var missing by remember { mutableStateOf(false) }
    var time by remember { mutableStateOf("") }
    LaunchedEffect(id) {
        r.run {
            val got = Features.probe(id, "briefing") { Repo.briefingSettings(id) }
            if (got == null) { missing = true; return@run }
            st = got; time = got.optString("time", "08:00")
            b = Repo.briefing(id)
        }
    }
    Column(Modifier.fillMaxSize()) {
        HlBackHeader("Morning briefing", { nav.popBackStack() }, kicker = "Server // Briefing")
        if (missing) { NeedsUpdate("the morning briefing"); return@Column }
        Column(Modifier.verticalScroll(rememberScrollState()).padding(horizontal = 16.dp).padding(bottom = 16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            st?.let { s ->
                SwitchRow("Send every morning", "As an alert: push, and email / Telegram when those are on", s.optBoolean("enabled")) { on ->
                    r.run { st = Repo.briefingSave(id, JSONObject().put("enabled", on)) }
                }
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    OutlinedTextField(time, { time = it.take(5) }, singleLine = true, label = { Text("Time (HH:MM)") }, modifier = Modifier.weight(1f))
                    HlButton("Save", small = true, enabled = Regex("^\\d{1,2}:\\d{2}$").matches(time)) { r.run { st = Repo.briefingSave(id, JSONObject().put("time", time)) } }
                }
                Lbl("Time zone ${s.optString("tz")} · weather for " + if (s.isNull("lat")) "the phone's last position" else "%.2f, %.2f".format(s.optDouble("lat"), s.optDouble("lon")), mono = true)
            }
            r.error?.let { ErrorFix(it) }
            HlButton(if (r.busy) "Working…" else "Send it now", fill = true, enabled = !r.busy) { r.run { b = Repo.briefingSend(id) } }
            ListRow("Assistant", "Suggestions, what it did, what it learned", onClick = { nav.navigate("assistant/" + Uri.encode(id)) })
            b?.let { x ->
                GroupLbl("Today")
                x.optJSONObject("weather")?.let { w ->
                    Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        KvBox("Now", "${w.optDouble("now_c").toInt()}°", Modifier.weight(1f))
                        KvBox("Min / max", "${w.optDouble("min_c").toInt()}° / ${w.optDouble("max_c").toInt()}°", Modifier.weight(1f))
                        KvBox("Rain", "${w.optInt("rain_pct")}%", Modifier.weight(1f))
                    }
                }
                Panel { Text(x.optString("text"), fontSize = 13.sp) }
                x.optJSONArray("backups").objects().forEach { bk ->
                    ListRow("Backup ${bk.optString("name")}", (if (bk.optBoolean("ok")) "OK" else "LATE") + " · ${bk.optDouble("age_h").toInt()} h ago" +
                        if (bk.has("restore_ok") && !bk.isNull("restore_ok")) " · restore test " + (if (bk.optBoolean("restore_ok")) "passed" else "FAILED") else "")
                }
                x.optJSONArray("downloads")?.strings()?.takeIf { it.isNotEmpty() }?.let { d -> ListRow("Filed downloads", d.joinToString(", ")) }
            }
        }
    }
}

// ---------------------------------------------------------------------------- ask your documents

@Composable
fun AskScreen(id: String, nav: NavHostController) {
    val ctx = LocalContext.current
    val r = rememberRunner()
    var q by remember { mutableStateOf("") }
    var job by remember { mutableStateOf<JSONObject?>(null) }
    var index by keptState<JSONObject?>("Assistant.AskScreen.index:$id", null)
    var missing by remember { mutableStateOf(false) }
    var opening by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(id) { runCatching { Features.probe(id, "ask") { Repo.askIndex(id) } }.onSuccess { if (it == null) missing = true else index = it } }
    LaunchedEffect(job?.optString("id"), job?.optString("state")) {
        val j = job ?: return@LaunchedEffect
        while (job?.optString("state") in setOf("queued", "running")) { delay(2_000); runCatching { job = Repo.askJob(id, j.optString("id")) } }
    }
    Column(Modifier.fillMaxSize()) {
        HlBackHeader("Ask your documents", { nav.popBackStack() }, kicker = "Library // Ask")
        if (missing) { NeedsUpdate("Ask your documents"); return@Column }
        Column(Modifier.verticalScroll(rememberScrollState()).padding(horizontal = 16.dp).padding(bottom = 16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            index?.let { ix ->
                val on = ix.optJSONObject("feature")?.optBoolean("on") == true
                val docs = ix.optJSONObject("documents")
                Lbl("${docs?.optInt("paperless") ?: 0} documents · ${docs?.optInt("note") ?: 0} notes in the index", mono = true)
                if (!on) AlertStrip("◆ Switched off", "Ask your documents runs on the server's own AI. Switch it on in Server › AI › AI features (\"Ask your documents\").",
                    P.acc2, action = "AI features") { nav.navigate("panel/" + Uri.encode(id) + "/ai") }
            }
            OutlinedTextField(q, { q = it }, label = { Text("e.g. When does the car insurance end?") }, modifier = Modifier.fillMaxWidth(), maxLines = 4)
            HlButton(if (r.busy || job?.optString("state") in setOf("queued", "running")) "Thinking…" else "Ask", fill = true,
                enabled = q.isNotBlank() && !r.busy) { r.run { job = Repo.ask(id, q.trim()) } }
            r.error?.let { ErrorFix(it) }
            job?.let { j ->
                when (j.optString("state")) {
                    "failed" -> Text(j.optString("error").ifBlank { "It didn't work" }, color = Bad, fontSize = 13.sp)
                    "done" -> Panel { Text(j.optString("answer"), fontSize = 14.sp) }
                    else -> Lbl("Reading your documents… (the local model can take a minute)")
                }
                val sources = j.optJSONArray("sources").objects()
                if (sources.isNotEmpty()) GroupLbl("Sources")
                opening?.let { Text(it, fontSize = 12.sp, color = P.acc) }
                sources.forEach { s ->
                    Column(Modifier.fillMaxWidth().clickable {
                        when {
                            s.optString("kind") == "note" && s.optString("path").isNotBlank() ->
                                FileTasks.run("Opening ${s.optString("title")}…") { say ->
                                    val e = FEntry(s.optString("root", "notes"), s.optString("path"), s.optString("path").substringAfterLast('/'), false, 0, 0, "document")
                                    val f = fetchToCache(ctx, e.path, e.name) { off, piece -> Repo.filesRead(id, e.root, e.path, off, piece) }
                                    withContext(Dispatchers.Main) { openLocal(ctx, f, mimeOf(f.name)) } ?: "Opened"
                                }
                            s.optString("download").isNotBlank() -> FileTasks.run("Opening ${s.optString("title")}…") { say ->
                                val path = s.optString("download")
                                val name = s.optString("title").ifBlank { "document" }.replace(Regex("[\\\\/:*?\"<>|]"), "_") + ".pdf"
                                val f = fetchToCache(ctx, path, name) { off, piece -> Repo.bytesAt(id, path + (if ('?' in path) "&" else "?") + "offset=$off&length=$piece") }
                                withContext(Dispatchers.Main) { openLocal(ctx, f, "application/pdf") } ?: "Opened"
                            }
                        }
                    }.padding(vertical = 6.dp)) {
                        Text("[${s.optInt("n")}] " + s.optString("title"), fontSize = 13.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
                        Text(s.optString("snippet"), fontSize = 11.5.sp, color = P.mute, maxLines = 3, overflow = TextOverflow.Ellipsis)
                    }
                }
            }
            val task by FileTasks.status.collectAsState()
            task?.let { Text(it, fontSize = 12.sp, color = P.mute) }
        }
    }
}

// ---------------------------------------------------------------------------- voice memos

@Composable
fun MemosScreen(id: String, nav: NavHostController) {
    var q by remember { mutableStateOf("") }
    var memos by keptState<List<JSONObject>?>("Assistant.MemosScreen.memos:$id", null)
    var queue by keptState<JSONObject?>("Assistant.MemosScreen.queue:$id", null)
    var missing by remember { mutableStateOf(false) }
    var err by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(id) { queue = runCatching { Repo.whisper(id) }.getOrNull() }
    LaunchedEffect(id, q) {
        delay(300)
        runCatching { Features.probe(id, "memosearch") { Repo.memosSearch(id, q.trim()) } }
            .onSuccess { if (it == null) missing = true else { memos = it.optJSONArray("memos").objects(); err = null } }
            .onFailure { if (it !is CancellationException) err = friendlyError(it) }     // the next letter cancels this search
    }
    Column(Modifier.fillMaxSize()) {
        HlBackHeader("Voice memos", { nav.popBackStack() }, kicker = "Library // Memos")
        if (missing) { NeedsUpdate("memo search"); return@Column }
        Column(Modifier.padding(horizontal = 16.dp)) {
            SearchField(q, { q = it }, singleLine = true, placeholder = { Text("Search what you said") }, modifier = Modifier.fillMaxWidth())
            queue?.let { w ->
                val n = w.optJSONArray("queued")?.length() ?: 0
                Lbl(if (w.optBoolean("available")) (if (n > 0 || w.optBoolean("running")) "Writing out: $n waiting" else "All memos written out") else "Speech to text is not installed on the server", mono = true)
            }
            err?.let { Text(it, color = Bad, fontSize = 12.sp) }
        }
        LazyColumn(Modifier.weight(1f), contentPadding = PaddingValues(14.dp, 6.dp, 14.dp, 16.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            if (memos?.isEmpty() == true) item { Hint(if (q.isBlank()) "No memos yet." else "Nothing said like that.") }
            itemsSafe(memos.orEmpty(), key = { it.optString("id") }) { m ->
                Panel {
                    Lbl(listOf(fileDateMs(m.optLong("t")), m.optInt("secs").takeIf { it > 0 }?.let { "${it / 60}:${"%02d".format(it % 60)}" } ?: "",
                        m.optString("state").takeIf { it.isNotBlank() && it != "done" } ?: "").filter { it.isNotBlank() }.joinToString(" · "), mono = true)
                    Text(m.optString("text").ifBlank { m.optString("note").ifBlank { "(not written out yet)" } }, fontSize = 13.sp)
                }
            }
        }
    }
}

private fun fileDateMs(t: Long): String {
    if (t <= 0) return ""
    val ms = if (t < 100_000_000_000L) t * 1000 else t
    return java.text.SimpleDateFormat("d MMM yyyy HH:mm", java.util.Locale.getDefault()).format(java.util.Date(ms))
}

// ---------------------------------------------------------------------------- subtitles

@Composable
fun SubtitlesScreen(id: String, nav: NavHostController) {
    val r = rememberRunner()
    var data by keptState<JSONObject?>("Assistant.SubtitlesScreen.data:$id", null)
    var settings by keptState<JSONObject?>("Assistant.SubtitlesScreen.settings:$id", null)
    var missing by remember { mutableStateOf(false) }
    var onlyMissing by remember { mutableStateOf(true) }
    var tick by remember { mutableIntStateOf(0) }
    LaunchedEffect(id, onlyMissing, tick) {
        val asked = onlyMissing
        r.run {
            val got = Features.probe(id, "subtitles") { Repo.subtitles(id, asked) }
            if (got == null) { missing = true; return@run }
            if (asked != onlyMissing) return@run          // the other list was chosen meanwhile
            data = got; settings = Repo.subtitlesSettings(id)
        }
    }
    Column(Modifier.fillMaxSize()) {
        HlBackHeader("Subtitles", { nav.popBackStack() }, kicker = "Library // Movies")
        if (missing) { NeedsUpdate("subtitle fetching"); return@Column }
        Column(Modifier.padding(horizontal = 16.dp)) {
            settings?.let { s ->
                SwitchRow("Fetch subtitles by themselves", "Portuguese, else Brazilian Portuguese, and English; one film every few minutes", s.optBoolean("enabled")) { on ->
                    r.run { settings = Repo.subtitlesSet(id, on) ?: settings }
                }
            }
            ListRow("AI subtitles (gaming PC)", "When none can be downloaded: made by whisper, translated", onClick = { nav.navigate("autosubs/$id") })
            ChipRow { HlChip("Missing", onlyMissing) { onlyMissing = true }; HlChip("All films", !onlyMissing) { onlyMissing = false } }
            r.error?.let { ErrorFix(it) }
        }
        LazyColumn(Modifier.weight(1f), contentPadding = PaddingValues(14.dp, 6.dp, 14.dp, 16.dp)) {
            val films = data?.optJSONArray("films").objects()
            if (data != null && films.isEmpty()) item { Hint("Every film has its subtitles.") }
            itemsSafe(films, key = { it.optString("id") }) { f ->
                ListRow(f.optString("title"), listOf(
                    f.optJSONArray("has")?.strings()?.takeIf { it.isNotEmpty() }?.let { "has " + it.joinToString(", ") },
                    f.optJSONArray("missing")?.strings()?.takeIf { it.isNotEmpty() }?.let { "missing " + it.joinToString(", ") },
                    if (f.optBoolean("running")) "fetching…" else null,
                    f.optString("error").takeIf { it.isNotBlank() && it != "null" }).filterNotNull().joinToString(" · ")) {
                    HlButton("Fetch", small = true, enabled = !f.optBoolean("running")) { r.run { Repo.subtitlesFetch(id, f.optString("id")); delay(1500); tick++ } }
                }
            }
        }
    }
}

// ---------------------------------------------------------------------------- the habit assistant (2026-11-30)
// Owner: "Is the assistant built and running?" - the server learned and suggested, but nothing on the phone showed
// it. Home gets a small "For now" card; the Assistant screen holds suggestions, "What I did" with Undo and 👍/👎,
// what it learned, the nightly notes and the autonomy dial. Everything goes through /v1/assistant/*.

internal object AssistantUi {
    /** Set by the "Ask Homelab" launcher shortcut: the Assistant screen starts listening when it opens. */
    @Volatile var listenOnOpen = false

    /** "Today" / "Yesterday" / "Mon 4 Dec" for the timeline (seconds since 1970). */
    fun dayLabel(ts: Double): String {
        val d = java.time.Instant.ofEpochSecond(ts.toLong()).atZone(java.time.ZoneId.systemDefault()).toLocalDate()
        val today = java.time.LocalDate.now()
        return when (d) { today -> "Today"; today.minusDays(1) -> "Yesterday"
            else -> d.format(java.time.format.DateTimeFormatter.ofPattern("EEE d MMM")) }
    }

    val AREAS = listOf("media" to "Films & series", "downloads" to "Downloads", "reading" to "Books & manga",
        "music" to "Music", "home" to "Home & lights", "power" to "Gaming PC power", "server" to "Server care",
        "security" to "Security")
    val LEVELS = listOf("off" to "Off", "suggest" to "Ask me", "auto" to "Safe auto", "full" to "Full")

    fun pct(conf: Double): String = "${(conf.coerceIn(0.0, 1.0) * 100).toInt()}%"

    /** Home shows at most three, most confident first (the server already sorts; this keeps the card short). */
    fun homeRows(items: List<JSONObject>): List<JSONObject> = items.take(3)

    fun level(settings: JSONObject?, area: String): String =
        settings?.optJSONObject("autonomy")?.optString(area)?.takeIf { it.isNotBlank() } ?: "suggest"

    /** SQLite sends flags as 0/1, newer rows may send true/false. */
    fun flag(o: JSONObject, k: String): Boolean = o.optBoolean(k) || o.optInt(k) == 1

    fun ago(ts: Double, nowMs: Long = System.currentTimeMillis()): String {
        val m = ((nowMs / 1000.0 - ts) / 60).toLong().coerceAtLeast(0)
        return when { m < 1 -> "just now"; m < 60 -> "$m min ago"; m < 1440 -> "${m / 60} h ago"; else -> "${m / 1440} d ago" }
    }
}

@Composable
private fun SuggestionRow(id: String, s: JSONObject, r: Runner, nav: NavHostController? = null, done: () -> Unit) {
    // 2026-12-07 (owner: "the continue reading doesn't work"): accepting only told the server, which can't open a book
    // on the phone. Reading suggestions now also open the title here (Find anything, the series is the first hit).
    val doIt: () -> Unit = {
        r.run { Repo.callAny(id, "POST", "/v1/assistant/suggestions/${s.optInt("id")}/accept"); done() }
        val title = s.optJSONObject("args")?.optString("title").orEmpty()
            .ifBlank { s.optString("text").substringAfter("Continue reading ", "") }
        if (nav != null && (s.optString("action") == "continue_read" || s.optString("text").startsWith("Continue reading")) && title.isNotBlank())
            r.run {
                // a manga opens on its chapter list; a book (or anything not on the manga shelf) still goes through Find
                val want = MangaOpen.norm(title)
                val isManga = want.isNotBlank() && Repo.mangaLibrary(id)?.optJSONArray("series").objects().any { m ->
                    listOf(m.optString("title"), m.optString("title_en")).any { t -> MangaOpen.norm(t).let { it.isNotBlank() && (it == want || it.contains(want) || want.contains(it)) } } }
                if (isManga) { MangaOpen.pendingTitle = title; nav.navigate("manga/${Uri.encode(id)}") }
                else nav.navigate("find/${Uri.encode(id)}?q=${Uri.encode(title)}")
            }
    }
    // 2026-12-06 (owner pick): swipe right = Do it, left = Not now
    SwipeRow(right = "Do it" to doIt,
        left = "Not now" to { r.run { Repo.callAny(id, "POST", "/v1/assistant/suggestions/${s.optInt("id")}/dismiss"); done() } }) {
    Column(Modifier.fillMaxWidth().padding(vertical = 4.dp)) {   // 2026-12-07: no solid block inside the glass card
        Text(s.optString("text"), fontSize = 14.sp, color = P.text)
        Lbl(s.optString("why").ifBlank { "Learned from your habits" } + " · " + AssistantUi.pct(s.optDouble("confidence")))
        Spacer(Modifier.height(4.dp))
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            HlButton("Do it", small = true, fill = true, enabled = !r.busy) { doIt() }
            HlButton("Not now", small = true, enabled = !r.busy) {
                r.run { Repo.callAny(id, "POST", "/v1/assistant/suggestions/${s.optInt("id")}/dismiss"); done() }
            }
        }
    }
    }
}

/** Home: "For now" - only when the assistant has something to suggest. */
@Composable
fun AssistantForNowCard(id: String, nav: NavHostController) {
    val r = rememberRunner()
    var tick by remember(id) { mutableIntStateOf(0) }
    var items by remember(id) { mutableStateOf<List<JSONObject>>(emptyList()) }
    LaunchedEffect(id, tick) {
        items = runCatching {
            (Repo.callAny(id, "GET", "/v1/assistant/suggestions") as? JSONObject)?.optJSONArray("items").objects()
        }.getOrDefault(emptyList())
    }
    val rows = AssistantUi.homeRows(items)
    if (rows.isEmpty()) return
    Panel(onClick = { nav.navigate("assistant/" + Uri.encode(id)) }) {
        PanelHead("For now", "Assistant", P.acc, small = true)
        rows.forEach { SuggestionRow(id, it, r, nav) { tick++ } }
        r.error?.let { ErrorFix(it) }
    }
}

/** Talk to the assistant (plan phase 5): 🎤 uses the phone's speech recognition like the AI chat; the answer is
 *  shown and read aloud. "Send me the dentist invoice", "remember that…", "what did you do today?", "pause". */
@Composable
internal fun AssistantAskBox(id: String, nav: NavHostController, onDone: () -> Unit) {
    val ctx = LocalContext.current
    val scope = androidx.compose.runtime.rememberCoroutineScope()
    val tts = remember { BookTts(ctx.applicationContext) }
    LaunchedEffect(Unit) { tts.init() }
    androidx.compose.runtime.DisposableEffect(Unit) { onDispose { tts.shutdown() } }
    var text by remember { mutableStateOf("") }
    var reply by remember { mutableStateOf<JSONObject?>(null) }
    var busy by remember { mutableStateOf(false) }
    var speak by remember { mutableStateOf(false) }
    fun ask(t: String) {
        if (t.isBlank() || busy) return
        busy = true
        scope.launch {
            val out = runCatching { Repo.callAny(id, "POST", "/v1/assistant/ask", JSONObject().put("text", t), timeout = 120_000) as? JSONObject }
                .getOrElse { JSONObject().put("reply", "I couldn't reach the server: ${it.message}") }
            reply = out
            busy = false
            text = ""
            onDone()
            val say = out?.optString("reply").orEmpty()
            if (speak && say.isNotBlank()) runCatching { tts.speakAndWait(say, null, 1f) }
        }
    }
    val voice = androidx.activity.compose.rememberLauncherForActivityResult(
        androidx.activity.result.contract.ActivityResultContracts.StartActivityForResult()) { res ->
        if (res.resultCode != android.app.Activity.RESULT_OK) return@rememberLauncherForActivityResult
        val heard = res.data?.getStringArrayListExtra(android.speech.RecognizerIntent.EXTRA_RESULTS)?.firstOrNull().orEmpty()
        if (heard.isNotBlank()) { speak = true; ask(heard) }
    }
    fun listen() {
        val intent = android.content.Intent(android.speech.RecognizerIntent.ACTION_RECOGNIZE_SPEECH)
            .putExtra(android.speech.RecognizerIntent.EXTRA_LANGUAGE_MODEL, android.speech.RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
            .putExtra(android.speech.RecognizerIntent.EXTRA_PROMPT, "Ask the assistant")
        runCatching { voice.launch(intent) }.onFailure { reply = JSONObject().put("reply", "Speech input isn't available on this phone.") }
    }
    LaunchedEffect(Unit) { if (AssistantUi.listenOnOpen) { AssistantUi.listenOnOpen = false; listen() } }
    Panel {
        Row(verticalAlignment = androidx.compose.ui.Alignment.CenterVertically) {
            OutlinedTextField(text, { text = it.take(500) }, singleLine = true, modifier = Modifier.weight(1f),
                label = { Text("Ask or tell it something") })
            HlButton("🎤", Modifier.padding(start = 6.dp), small = true) { listen() }
        }
        Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            HlButton(if (busy) "Thinking…" else "Ask", small = true, fill = true, enabled = !busy && text.isNotBlank()) { speak = false; ask(text) }
        }
        reply?.let { o ->
            Spacer(Modifier.height(6.dp))
            Text(o.optString("reply"), fontSize = 14.sp, color = P.text)
            o.optJSONArray("films").objects().forEach { f ->   // movie night picks open the film's page
                ListRow(f.optString("name") + (f.optInt("year").takeIf { it > 0 }?.let { " ($it)" } ?: ""),
                    f.optJSONArray("genres")?.strings()?.take(3)?.joinToString(" · "),
                    onClick = { nav.navigate("jfdetail/${Uri.encode(id)}/${Uri.encode(f.optString("id"))}") })
            }
            o.optJSONArray("choices").objects().forEach { c ->
                ListRow(c.optString("title"), c.optString("snippet"), onClick = {
                    scope.launch {
                        runCatching { Repo.callAny(id, "POST", "/v1/find/fetch", JSONObject().put("path", c.optString("path"))) }
                        reply = JSONObject().put("reply", "Sent ${c.optString("title")} - it's in Files from the AI.")
                    }
                })
            }
        }
    }
}

@Composable
fun AssistantScreen(id: String, nav: NavHostController) {
    val r = rememberRunner()
    var tick by remember { mutableIntStateOf(0) }
    var status by keptState<JSONObject?>("Assistant.AssistantScreen.status:$id", null)
    var sugg by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var acts by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var habits by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var notes by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var likes by remember { mutableIntStateOf(0) }
    var kept by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var missing by remember { mutableStateOf(false) }
    LaunchedEffect(id, tick) {
        r.run {
            val st = Features.probe(id, "assistant") { Repo.callAny(id, "GET", "/v1/assistant") as? JSONObject }
            if (st == null) { missing = true; return@run }
            status = st
            sugg = (Repo.callAny(id, "GET", "/v1/assistant/suggestions") as? JSONObject)?.optJSONArray("items").objects()
            acts = (Repo.callAny(id, "GET", "/v1/assistant/actions?hours=72") as? JSONObject)?.optJSONArray("items").objects()
            habits = (Repo.callAny(id, "GET", "/v1/assistant/predict") as? JSONObject)?.optJSONArray("habits").objects()
            notes = (Repo.callAny(id, "GET", "/v1/assistant/notes?limit=3") as? JSONObject)?.optJSONArray("items").objects()
            likes = (Repo.callAny(id, "GET", "/v1/assistant/ratings") as? JSONObject)?.optJSONArray("items").objects()
                .count { it.optInt("rating") > 0 }
            kept = runCatching { (Repo.callAny(id, "GET", "/v1/assistant/kept") as? JSONObject)?.optJSONArray("items").objects() }
                .getOrDefault(emptyList())
        }
    }
    var tab by androidx.compose.runtime.saveable.rememberSaveable { mutableStateOf("today") }
    Column(Modifier.fillMaxSize()) {
        HlBackHeader("Assistant", { nav.popBackStack() }, kicker = "Home // Assistant")
        if (missing) { NeedsUpdate("the assistant"); return@Column }
        Column(Modifier.verticalScroll(rememberScrollState()).padding(horizontal = 16.dp).padding(bottom = 16.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp)) {
            r.error?.let { ErrorFix(it) }
            AssistantAskBox(id, nav) { tick++ }
            val st = status
            val settings = st?.optJSONObject("settings")
            if (st != null) {
                SwitchRow("Learning and helping", "Off pauses everything (guests, holidays)", settings?.optBoolean("paused") != true) { on ->
                    r.run { Repo.callAny(id, "POST", "/v1/assistant/settings", JSONObject().put("paused", !on)); tick++ }
                }
                Lbl("${st.optInt("events_24h")} things noticed today · ${st.optInt("actions_24h")} done by itself · $likes liked", mono = true)
            }
            // 2026-12-07 (owner: "the assistant page is way too crowded and disorganized"): one long page of ~35 panels
            // became six tabs; each panel lives where it makes sense.
            ChipRow {
                listOf("today" to "Today", "learned" to "Learned", "out" to "Out & home", "care" to "Server care",
                    "tools" to "Tools", "rules" to "Rules").forEach { (k, label) -> HlChip(label, tab == k) { tab = k } }
            }
            if (tab == "today") {
                CaptureBox(id)
                // 2026-12-06 (idea 8, owner pick): one timeline - what needs you, bright, then what it did, dimmed, by day
                GroupLbl("Needs you")
                if (sugg.isEmpty()) EmptyArt(EmptyKind.NAP, "Nothing to suggest", "It suggests once it has seen a habit repeat on a few days.")
                else Column(Modifier.fillMaxWidth().clip(RoundedCornerShape(P.radius.dp)).background(P.acc.copy(alpha = .10f))) {
                    Panel { sugg.forEach { SuggestionRow(id, it, r, nav) { tick++ } } }
                }

                if (acts.isEmpty()) { GroupLbl("What I did"); EmptyArt(EmptyKind.CHECK, "Nothing done by itself", "In the last 3 days.") }
                var lastDay = ""
                acts.forEach { a ->
                    val day = AssistantUi.dayLabel(a.optDouble("ts"))
                    if (day != lastDay) { lastDay = day; GroupLbl(day) }
                    Panel(Modifier.alpha(if (AssistantUi.flag(a, "undone")) .5f else .82f)) {
                        Text(a.optString("text"), fontSize = 14.sp, color = if (AssistantUi.flag(a, "undone")) P.mute else P.text)
                        Lbl(AssistantUi.ago(a.optDouble("ts")) + " · " + a.optString("why") +
                            (if (!AssistantUi.flag(a, "ok")) " · failed" else "") + (if (AssistantUi.flag(a, "undone")) " · undone" else ""))
                        Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                            if (a.optBoolean("can_undo")) HlButton("Undo", small = true, color = Bad) {
                                r.run { Repo.callAny(id, "POST", "/v1/assistant/actions/${a.optInt("id")}/undo"); tick++ }
                            }
                            HlButton(if (a.optInt("feedback") > 0) "👍 Good" else "👍", small = true) {
                                r.run { Repo.callAny(id, "POST", "/v1/assistant/actions/${a.optInt("id")}/good"); tick++ }
                            }
                            HlButton(if (a.optInt("feedback") < 0) "👎 Don't" else "👎", small = true) {
                                r.run { Repo.callAny(id, "POST", "/v1/assistant/actions/${a.optInt("id")}/bad"); tick++ }
                            }
                        }
                    }
                }
            }
            if (tab == "learned") {
                GroupLbl("What it learned")
                if (habits.isEmpty()) Hint("No habits yet - it needs a few days of normal use.")
                habits.forEach { h -> ListRow(h.optString("subject").ifBlank { h.optString("kind") },
                    h.optString("kind").replace('_', ' ') + (h.optString("when").takeIf { it.isNotBlank() }?.let { " · $it" } ?: "")) }

                GroupLbl("Nightly notes")
                notes.forEach { n -> Panel { PanelHead(n.optString("day"), null, small = true); Text(n.optString("text"), fontSize = 13.sp) } }
                HlButton(if (r.busy) "Working…" else "Write today's note now", enabled = !r.busy) {
                    r.run { Repo.callAny(id, "POST", "/v1/assistant/nightly", timeout = 90_000); tick++ }
                }

                if (kept.isNotEmpty()) {
                    GroupLbl("Freed, kept on your list")
                    kept.take(30).forEach { k ->
                        ListRow(k.optString("title"), k.optString("kind") + " · freed " + AssistantUi.ago(k.optDouble("ts")), trailing = {
                            HlButton("Get it again", small = true) {
                                r.run { Repo.callAny(id, "POST", "/v1/assistant/kept/${k.optInt("id")}/restore"); tick++ }
                            }
                        })
                    }
                }
                BehaviourPanel(id)
                MemoryNotebookPanel(id, r) // 2026-12-02 (M2 #6)
                SkillsPanel(id, r)         // 2026-12-03 (M2 #20)
            }
            if (tab == "out") {
                GroupLbl("Out and about")
                AssistantSensorsPanel(id, r)
                TripReadingPanel(id, r)
                TravelPackPanel(id, r)
                ErrandsPanel(id, r)        // 2026-12-03 (round 4 #6)
                GroupLbl("At home")
                AssistantPresencePanel(id, r, settings)
                TodosPanel(id, r)
                WeekPlanPanel(id, r)       // 2026-12-03 (M2 #4/#5/#18)
                DiaryPanel(id)   // 2026-12-02 (H13)
                SleepPanel(id)
            }
            if (tab == "care") {
                GroupLbl("Looking after the server")
                SpacePlanPanel(id, r)
                FastLanePanel(id, r, settings)   // A4
                RestoreDrillPanel(id, r)         // A3
                IncidentsPanel(id)
                LogSettingsPanel(id, r)
                AuditPanel(id)             // 2026-12-03 (round 4 #19)
                FirmwarePanel(id, r)       // 2026-12-03 (H3, read-only)
                DigestPanel(id)
                ListRow("Screen recall", "Pictures of the server's, gaming PC's and this phone's screens, searchable", onClick = { nav.navigate("recall/" + Uri.encode(id)) })
            }
            if (tab == "tools") {
                GroupLbl("Learning")
                FlashcardsPanel(id, r)
                ClassRecorderPanel(id, r)  // 2026-12-03 (H6)
                TrainerPanel(id, r)        // 2026-12-03 (I2)
                GroupLbl("Ideas and making")
                IdeaInboxPanel(id, r)
                MiniAppIdeasPanel(id, r)   // 2026-12-03 (round 4 #18)
                PartsPanel(id, r)      // 2026-12-02 (H2)
                GroupLbl("Fun")
                GamesPanel(id, r)          // 2026-12-03 (H7/H8/H9)
                SaveGamePanel(id, r)   // 2026-12-02 (I7)
                SoundscapePanel(id, r) // 2026-12-02 (I6)
                ShelvesPanel(id)           // 2026-12-03 (round 4 #11)
            }
            if (tab == "rules") {
                GroupLbl("What it may do by itself")
                Hint("Ask me = a card here and on Home. Safe auto = harmless things it can undo. Full = also bigger things like freeing space.")
                AssistantUi.AREAS.forEach { (area, label) ->
                    Lbl(label)
                    ChipRow {
                        AssistantUi.LEVELS.forEach { (lv, name) ->
                            HlChip(name, AssistantUi.level(settings, area) == lv) {
                                r.run {
                                    Repo.callAny(id, "POST", "/v1/assistant/settings",
                                        JSONObject().put("autonomy", JSONObject().put(area, lv)))
                                    tick++
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}

// ---------------------------------------------------------------------------- screen recall (plan 9.1, 2026-11-30)
// The server's and the gaming PC's screens as a day timeline you can scroll and search (captions by the local
// vision model). Pause, forget the last hour. Pictures stay on the server (/v1/recall/*).

internal object RecallUi {
    fun days(nowMs: Long = System.currentTimeMillis(), n: Int = 7): List<Pair<String, String>> {
        val fmt = java.text.SimpleDateFormat("yyyy-MM-dd", java.util.Locale.US)
        val label = java.text.SimpleDateFormat("EEE d", java.util.Locale.getDefault())
        return (0 until n).map { i ->
            val d = java.util.Date(nowMs - i * 86_400_000L)
            fmt.format(d) to when (i) { 0 -> "Today"; 1 -> "Yesterday"; else -> label.format(d) }
        }
    }

    fun clock(ts: Double): String = java.text.SimpleDateFormat("HH:mm", java.util.Locale.getDefault()).format(java.util.Date((ts * 1000).toLong()))

    fun size(bytes: Long): String = when {
        bytes >= 1L shl 30 -> "%.1f GB".format(bytes / (1L shl 30).toDouble())
        bytes >= 1L shl 20 -> "${bytes shr 20} MB"
        else -> "${bytes shr 10} KB"
    }

    fun screenName(t: String) = when (t) { "gaming" -> "Gaming PC"; "phone" -> "Phone"; else -> "Server" }
}

// 2026-12-07: was 30 full screenshots (~10 MB each) by count; now ~40 MB by size
private object RecallImages { val cache = object : android.util.LruCache<String, android.graphics.Bitmap>(40 * 1024 * 1024) {
    override fun sizeOf(key: String, value: android.graphics.Bitmap) = value.byteCount } }

@Composable
private fun RecallImage(id: String, sid: Int, modifier: Modifier) {
    val path = "/v1/recall/shot/$sid"
    var bmp by remember(path) { mutableStateOf(RecallImages.cache.get(path)) }
    LaunchedEffect(path) {
        if (bmp != null) return@LaunchedEffect
        runCatching {
            val bytes = Repo.bytesAt(id, path)
            withContext(Dispatchers.Default) { android.graphics.BitmapFactory.decodeByteArray(bytes, 0, bytes.size) }
        }.getOrNull()?.let { RecallImages.cache.put(path, it); bmp = it }
    }
    val b = bmp
    if (b != null) androidx.compose.foundation.Image(b.asImageBitmap(), null,
        modifier.clip(androidx.compose.foundation.shape.RoundedCornerShape(8.dp)),
        contentScale = androidx.compose.ui.layout.ContentScale.FillWidth)
    else Lbl("…")
}

/** 2026-12-01: this phone's part of Screen recall (PhoneRecall.kt). */
@Composable
private fun PhoneRecallPanel(onChange: () -> Unit) {
    val ctx = LocalContext.current
    val scope = androidx.compose.runtime.rememberCoroutineScope()
    var tick by remember { mutableIntStateOf(0) }
    var picking by remember { mutableStateOf(false) }
    var msg by remember { mutableStateOf<String?>(null) }
    val on = remember(tick) { PhoneRecall.serviceOn(ctx) }
    androidx.lifecycle.compose.LifecycleResumeEffect(Unit) { tick++; onPauseOrDispose { } }   // back from Settings
    Panel {
        PanelHead("This phone", if (on) "recording" else "off", if (on) P.good else P.mute, small = true)
        if (android.os.Build.VERSION.SDK_INT < 30) { Text("Needs Android 11 or newer.", fontSize = 13.sp); return@Panel }
        if (!on) {
            Text("Switch on \"Homelab screen recall\" in Accessibility. It takes a picture when the screen changes (at most every 10 s, only unlocked) and notes the app. Banking and password screens stay black.", fontSize = 13.sp)
            Spacer(Modifier.height(6.dp))
            HlButton("Open Accessibility settings", small = true, fill = true) { PhoneRecall.openSettings(ctx) }
        } else {
            SwitchRow("Record this phone", null, PhoneRecall.enabled(ctx)) { PhoneRecall.setEnabled(ctx, it); tick++ }
            SwitchRow("Only while charging", null, PhoneRecall.chargingOnly(ctx)) { PhoneRecall.setChargingOnly(ctx, it); tick++ }
            val pending = remember(tick) { PhoneRecall.pending(ctx) }
            Lbl("$pending waiting to upload (home Wi-Fi or Tailscale only) · ${PhoneRecall.skip(ctx).size} apps skipped")
            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                HlButton("Apps to skip", small = true) { picking = true }
                if (pending > 0) HlButton("Send now", small = true) {
                    scope.launch {
                        val n = withContext(Dispatchers.IO) { runCatching { PhoneRecall.upload(ctx, 200) }.getOrDefault(0) }
                        msg = if (n > 0) "Sent $n." else "Could not send: " + PhoneRecall.lastError.ifBlank { "the server did not answer" }
                        tick++; onChange()
                    }
                }
            }
        }
        msg?.let { Lbl(it) }
    }
    if (picking) {
        val apps = remember {
            val pm = ctx.packageManager
            pm.queryIntentActivities(android.content.Intent(android.content.Intent.ACTION_MAIN).addCategory(android.content.Intent.CATEGORY_LAUNCHER), 0)
                .map { it.activityInfo.packageName to it.loadLabel(pm).toString() }.distinctBy { it.first }.sortedBy { it.second.lowercase() }
        }
        var chosen by remember { mutableStateOf(PhoneRecall.skip(ctx)) }
        androidx.compose.material3.AlertDialog(onDismissRequest = { picking = false },
            confirmButton = { androidx.compose.material3.TextButton(onClick = { PhoneRecall.setSkip(ctx, chosen); picking = false; tick++ }) { Text("Save") } },
            dismissButton = { androidx.compose.material3.TextButton(onClick = { picking = false }) { Text("Cancel") } },
            title = { Text("Never record these apps") },
            text = {
                LazyColumn(Modifier.height(420.dp)) {
                    items(apps, key = { it.first }) { (pkg, name) ->
                        Row(Modifier.fillMaxWidth().clickable { chosen = if (pkg in chosen) chosen - pkg else chosen + pkg }.padding(vertical = 6.dp),
                            verticalAlignment = androidx.compose.ui.Alignment.CenterVertically) {
                            androidx.compose.material3.Checkbox(pkg in chosen, { chosen = if (pkg in chosen) chosen - pkg else chosen + pkg })
                            Text(name, fontSize = 14.sp)
                        }
                    }
                }
            })
    }
}

@Composable
fun RecallScreen(id: String, nav: NavHostController) {
    val ctx = LocalContext.current
    val r = rememberRunner()
    var tick by remember { mutableIntStateOf(0) }
    var status by keptState<JSONObject?>("Assistant.RecallScreen.status:$id", null)
    var day by remember { mutableStateOf(RecallUi.days().first().first) }
    var q by remember { mutableStateOf("") }
    var rows by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var open by remember { mutableStateOf<JSONObject?>(null) }
    var missing by remember { mutableStateOf(false) }
    LaunchedEffect(id, tick, day, q) {
        val wantDay = day; val want = q
        if (want.isNotBlank()) delay(300)
        r.run {
            val st = Features.probe(id, "recall") { Repo.callAny(id, "GET", "/v1/recall/status") as? JSONObject }
            if (st == null) { missing = true; return@run }
            status = st
            val got = if (want.isBlank())
                (Repo.callAny(id, "GET", "/v1/recall/timeline?day=$wantDay") as? JSONObject)?.optJSONArray("items").objects().reversed()
            else (Repo.callAny(id, "GET", "/v1/recall/search?q=" + Uri.encode(want.trim())) as? JSONObject)?.optJSONArray("items").objects()
            if (wantDay == day && want == q) rows = got       // a slow answer to an earlier search must not replace this one
        }
    }
    open?.let { o ->
        androidx.compose.material3.AlertDialog(onDismissRequest = { open = null },
            confirmButton = { androidx.compose.material3.TextButton(onClick = { open = null }) { Text("Close") } },
            title = { Text(RecallUi.screenName(o.optString("target")) + " · " + RecallUi.clock(o.optDouble("ts"))) },
            text = {
                var zoom by remember { mutableStateOf(1f) }
                var pan by remember { mutableStateOf(androidx.compose.ui.geometry.Offset.Zero) }
                Column {
                    RecallImage(id, o.optInt("id"), Modifier.fillMaxWidth()
                        .pointerInput(Unit) {
                            detectTransformGestures { _, p, z, _ -> zoom = (zoom * z).coerceIn(1f, 5f); pan = if (zoom == 1f) androidx.compose.ui.geometry.Offset.Zero else pan + p }
                        }
                        .graphicsLayer(scaleX = zoom, scaleY = zoom, translationX = pan.x, translationY = pan.y))
                    Spacer(Modifier.height(6.dp)); Text("Pinch to zoom · " + o.optString("caption"), fontSize = 13.sp)
                }
            },
            properties = androidx.compose.ui.window.DialogProperties(usePlatformDefaultWidth = false),
            modifier = Modifier.fillMaxWidth().padding(8.dp))
    }
    Column(Modifier.fillMaxSize()) {
        HlBackHeader("Screen recall", { nav.popBackStack() }, kicker = "Assistant // Recall")
        if (missing) { NeedsUpdate("screen recall"); return@Column }
        // 2026-12-07 (owner: "scroll more down to see the images better"): the settings used to stay fixed above a thin
        // strip of pictures. Now they are the first item of the list and scroll away; pictures use the whole screen.
        LazyColumn(Modifier.fillMaxSize(), contentPadding = PaddingValues(16.dp, 0.dp, 16.dp, 16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
        item(key = "controls") {
        Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
            status?.let { st ->
                val paused = st.optBoolean("paused")
                Lbl("${st.optInt("shots")} pictures · ${RecallUi.size(st.optLong("bytes"))}" + if (paused) " · paused" else " · recording", mono = true)
                Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    HlButton(if (paused) "Resume" else "Pause 1 h", small = true) {
                        PhoneRecall.pause(ctx, if (paused) 0 else 60)   // the phone pauses with the computers
                        r.run { Repo.callAny(id, "POST", "/v1/recall/pause", JSONObject().put("minutes", if (paused) 0 else 60)); tick++ }
                    }
                    HlButton("Forget last hour", small = true, color = Bad) {
                        val cut = System.currentTimeMillis() - 3_600_000L   // also the phone's not-yet-sent pictures
                        PhoneRecall.queueDir(ctx).listFiles()?.forEach { f -> if ((f.name.substringBefore('.').toLongOrNull() ?: 0L) >= cut) f.delete() }
                        r.run { Repo.callAny(id, "POST", "/v1/recall/forget", JSONObject().put("hours", 1)); tick++ }
                    }
                }
            }
            // 2026-12-02 (owner): the server and gaming PC screens are only photographed while they are being used
            status?.optJSONObject("settings")?.let { cfg ->
                SwitchRow("Only when the PC / server is in use", "Idle desktops and a ticking clock are not recorded",
                    cfg.optBoolean("only_when_used", true)) { on ->
                    r.run { Repo.callAny(id, "POST", "/v1/recall/settings", JSONObject().put("only_when_used", on)); tick++ }
                }
            }
            PhoneRecallPanel { tick++ }
            SearchField(q, { q = it.take(80) }, singleLine = true, label = { Text("Search what was on screen") }, modifier = Modifier.fillMaxWidth())
            if (q.isBlank()) ChipRow { RecallUi.days().forEach { (d, label) -> HlChip(label, d == day) { day = d } } }
            r.error?.let { ErrorFix(it) }
        }
        }
            if (rows.isEmpty()) item { Hint(if (q.isBlank()) "No pictures this day." else "Nothing on screen matched that. Captions are made slowly while the server is idle.") }
            itemsSafe(rows, key = { it.optInt("id") }) { o ->
                Panel(onClick = { if (o.optBoolean("has_image")) open = o }) {
                    Lbl(RecallUi.screenName(o.optString("target")) + (o.optString("app").takeIf { it.isNotBlank() }?.let { " · $it" } ?: "") +
                        " · " + RecallUi.clock(o.optDouble("ts")) +
                        if (q.isNotBlank()) " · " + java.text.SimpleDateFormat("d MMM", java.util.Locale.getDefault()).format(java.util.Date((o.optDouble("ts") * 1000).toLong())) else "")
                    if (o.optBoolean("has_image")) RecallImage(id, o.optInt("id"), Modifier.fillMaxWidth())
                    o.optString("caption").takeIf { it.isNotBlank() && it != "-" }?.let { Text(it, fontSize = 13.sp, maxLines = 2, overflow = TextOverflow.Ellipsis) }
                }
            }
        }
    }
}


/** 2026-12-07 (owner: "let me send a bunch of different stuff... and the assistant sorts and stores them"): paste or type
 *  anything - links, notes, ideas, to-dos, a diary line, several links at once - and the server files it (agent/capture.py).
 *  The same inbox takes WhatsApp self-chat messages and the share sheet's "Let the assistant file it". */
@Composable
private fun CaptureBox(id: String) {
    val r = rememberRunner()
    var text by remember { mutableStateOf("") }
    var log by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var tick by remember { mutableIntStateOf(0) }
    LaunchedEffect(id, tick) { log = runCatching { (Repo.callAny(id, "GET", "/v1/capture") as? JSONObject)?.optJSONArray("items").objects() }.getOrDefault(emptyList()) }
    Panel {
        PanelHead("Drop anything here", null, small = true)
        androidx.compose.material3.OutlinedTextField(text, { text = it }, label = { Text("A link, note, idea, to-do, how your day went…") },
            modifier = Modifier.fillMaxWidth())
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
            HlButton(if (r.busy) "Filing…" else "File it", small = true, enabled = text.isNotBlank() && !r.busy) {
                val t = text
                r.run { Repo.callAny(id, "POST", "/v1/capture", JSONObject().put("text", t).put("from", "app"), timeout = 60_000); text = ""; tick++ }
            }
            Lbl("It picks: Notes, Diary, Ideas, Reminders, Saved pages or Watch later")
        }
        log.take(4).forEach { row -> Lbl("→ ${row.optString("label")} · ${row.optString("text").take(60)}") }
        r.error?.let { ErrorFix(it) }
    }
}
