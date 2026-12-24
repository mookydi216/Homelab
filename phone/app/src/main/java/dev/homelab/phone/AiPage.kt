package dev.homelab.phone

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.OutlinedTextField
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import org.json.JSONObject

/**
 * The AI page (2.88, owner 2026-11-16): everything the local AI does - on the gaming PC when it is on, else this
 * server - in one place, a "Start everything" button, and project summaries the local AI writes and Claude checks
 * when asked. Server: agent/routes_ai.py.
 */
@Composable
fun AiScreen(id: String, nav: NavHostController) {
    val r = rememberRunner()
    var tab by remember { mutableStateOf("pc") }   // pc | projects
    var ov by keptState<JSONObject?>("AiPage.AiScreen.ov:$id", null)
    var pj by keptState<JSONObject?>("AiPage.AiScreen.pj:$id", null)
    var steps by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var tick by remember { mutableIntStateOf(0) }
    var ocStartNote by remember { mutableStateOf<String?>(null) }   // owner 2026-11-28: persistent OpenCode session
    var ocStartOk by remember { mutableStateOf<Boolean?>(null) }
    var ocStartBusy by remember { mutableStateOf(false) }
    val startScope = rememberCoroutineScope()
    LaunchedEffect(id, tab, tick) {
        while (true) {
            runCatching { if (tab == "pc") ov = Repo.aiOverview(id) else pj = Repo.aiProjects(id) }.onFailure { if (it !is CancellationException) r.error = it.message }
            val running = (if (tab == "pc") ov?.optJSONObject("projects_job") else pj?.optJSONObject("job"))?.optBoolean("running") == true
            delay(if (running) 4_000 else 20_000)
        }
    }
    Column(Modifier.fillMaxSize()) {
        HlBackHeader("AI", { nav.popBackStack() }, kicker = "Server // AI") {
            HlButton("Chat") { nav.navigate("aichats/" + android.net.Uri.encode(id)) }
            HlButton("Control Claude") { nav.navigate("claudectl/" + android.net.Uri.encode(id)) }
        }
        Column(Modifier.weight(1f).verticalScroll(rememberScrollState()).padding(horizontal = 16.dp).padding(bottom = 16.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp)) {
            ChipRow {
                HlChip("Gaming PC & features", tab == "pc") { tab = "pc" }
                HlChip("My projects", tab == "projects") { tab = "projects" }
            }
            // Owner 2026-11-28: one button for a permanent OpenCode server and a session inside it.
            Panel {
                PanelHead("OpenCode session", when (ocStartOk) {
                    true -> "Running in background"; false -> "Could not start"; else -> "On this server"
                }, if (ocStartOk == false) Bad else if (ocStartOk == true) Good else ThemeState.palette.mute, small = true)
                HlButton(if (ocStartBusy) "Starting OpenCode…" else "Start OpenCode session",
                    small = true, enabled = !ocStartBusy) {
                    ocStartBusy = true
                    startScope.launch {
                        runCatching { Repo.ocStart(id) }
                            .onSuccess { reply ->
                                ocStartOk = reply?.optBoolean("ok") == true
                                ocStartNote = reply?.optString("message").orEmpty().ifBlank {
                                    "OpenCode is running in the background."
                                }
                            }
                            .onFailure {
                                ocStartOk = false
                                ocStartNote = it.message ?: "Could not start OpenCode"
                            }
                        ocStartBusy = false
                    }
                }
                Lbl("Runs opencode serve --hostname 0.0.0.0 as a permanent service; it survives the app and closed windows.", mono = true)
                ocStartNote?.let { Text(it, color = if (ocStartOk == true) Good else Bad, fontSize = 12.sp) }
            }
            r.error?.let { ErrorFix(it) }
            if (tab == "pc") AiPcTab(id, ov, steps, r, onSteps = { steps = it; tick++ }, refresh = { tick++ })
            else AiProjectsTab(id, pj, r, refresh = { tick++ })
        }
    }
}

@Composable
private fun AiPcTab(id: String, ov: JSONObject?, steps: List<JSONObject>, r: Runner, onSteps: (List<JSONObject>) -> Unit, refresh: () -> Unit) {
    if (ov == null) { Skeleton(); return }
    val pc = ov.optJSONObject("pc") ?: JSONObject()
    val nodes = ov.optJSONArray("nodes").objects()
    val pcUp = nodes.any { it.optBoolean("online") || it.optBoolean("up") || it.optBoolean("ok") }
    Panel {
        PanelHead("Gaming PC", if (pcUp) "● AI answering" else "○ off / asleep", if (pcUp) Good else Warn)
        Lbl(listOfNotNull(pc.optString("name").takeIf { it.isNotBlank() }, pc.optString("state").takeIf { it.isNotBlank() },
            nodes.firstOrNull()?.optJSONArray("models")?.length()?.let { "$it models" }).joinToString(" · "), mono = true)
        Spacer(Modifier.height(8.dp))
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            HlButton(if (r.busy) "Working…" else "Start everything", Modifier.weight(1f), fill = true, enabled = !r.busy) {
                r.run { onSteps(Repo.aiStartAll(id)?.optJSONArray("steps").objects()) }
            }
            HlButton("Wake PC") { r.run { Repo.gpcWake(id); refresh() } }
        }
        Hint("Start everything: wakes the PC, switches on photo tags, document summaries, Ask your documents and project " +
            "summaries (each runs on the PC when it is on, else on this server), sends Immich faces and smart search to the PC, " +
            "and rebuilds the documents index.")
        steps.forEach { s -> Lbl((if (s.optBoolean("ok")) "✓ " else "✗ ") + s.optString("what") + s.optString("note").let { if (it.isBlank()) "" else " - $it" },
            color = if (s.optBoolean("ok")) Good else Bad) }
    }
    val photos = ov.optJSONObject("photos") ?: JSONObject()
    val docs = ov.optJSONObject("docs") ?: JSONObject()
    Panel {
        PanelHead("Progress", null)
        if (photos.length() > 0) Lbl("Photo tags: ${photos.optInt("tagged")} of ${photos.optInt("photos", photos.optInt("n"))} photos", mono = true)
        if (docs.length() > 0) Lbl("Documents indexed: " + docs.keys().asSequence().filter { it != "state" }.joinToString(", ") { "$it ${docs.opt(it)}" }, mono = true)
        ov.optJSONObject("projects_job")?.takeIf { it.optBoolean("running") }?.let { j ->
            Lbl("Projects: ${j.optInt("done")}/${j.optInt("total")} · ${j.optString("current")}", mono = true)
        }
    }
    GroupLbl("Features")
    val feats = ov.optJSONObject("features") ?: JSONObject()
    val labels = ov.optJSONObject("labels") ?: JSONObject()
    feats.keys().asSequence().toList().sorted().forEach { k ->
        val f = feats.optJSONObject(k) ?: return@forEach
        Panel {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f)) {
                    Text(labels.optString(k, k), fontSize = 14.sp)
                    Lbl("runs on: " + f.optString("where") + f.optString("model").let { if (it.isBlank()) "" else " · $it" }, mono = true)
                }
                HlSwitch(f.optBoolean("on")) { on -> r.run { Repo.aiFeature(id, k, on, null); refresh() } }
            }
            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                listOf("auto" to "PC first", "pc" to "PC only", "server" to "Server").forEach { (w, l) ->
                    HlChip(l, f.optString("where") == w) { r.run { Repo.aiFeature(id, k, null, w); refresh() } }
                }
            }
        }
    }
    GroupLbl("What the gaming PC can do for you")
    Hint("• Photo tags: describes every photo so search finds \"beach\", \"dog\", \"receipt\".\n" +
        "• Immich faces + smart search on the PC's GPU (much faster than this server).\n" +
        "• Document summaries + Ask your documents (Paperless, notes).\n" +
        "• AI subtitles for films (Watch › More › Subtitles), translated to Portuguese/English.\n" +
        "• Project summaries (My projects tab), checked by Claude when you ask.\n" +
        "• Manga translator, Kokoro voices for audiobooks, game streaming (Server > Machines > Gaming PC).")
}

@Composable
private fun AiProjectsTab(id: String, pj: JSONObject?, r: Runner, refresh: () -> Unit) {
    if (pj == null) { Skeleton(); return }
    val job = pj.optJSONObject("job") ?: JSONObject()
    val st = pj.optJSONObject("settings") ?: JSONObject()
    var edit by remember { mutableStateOf(false) }
    var open by remember { mutableStateOf<String?>(null) }
    Panel {
        PanelHead("Project summaries", if (job.optBoolean("running")) "working" else null, Warn)
        Hint("The local AI (gaming PC first) reads each project - README, handoff notes, recent commits, files - and writes a " +
            "short card: what it is, where it stands, what is next. Tap \"Check with Claude\" on a card when you want Claude to " +
            "correct it; Claude only runs when you ask.")
        if (job.optBoolean("running")) Lbl((if (job.optString("kind") == "claude") "Claude is checking " else "Local AI: ${job.optInt("done")}/${job.optInt("total")} · ") +
            job.optString("current"), mono = true)
        job.optString("error").takeIf { it.isNotBlank() }?.let { Lbl(it, color = Bad) }
        Spacer(Modifier.height(6.dp))
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            HlButton("Update changed", Modifier.weight(1f), fill = true, enabled = !job.optBoolean("running")) { r.run { Repo.aiProjectsRun(id, false); refresh() } }
            HlButton("Redo all", enabled = !job.optBoolean("running")) { r.run { Repo.aiProjectsRun(id, true); refresh() } }
            HlButton(if (edit) "Close" else "Prompts") { edit = !edit }
        }
    }
    if (edit) {
        var p by remember { mutableStateOf(st.optString("prompt")) }
        var rv by remember { mutableStateOf(st.optString("review_prompt")) }
        Panel {
            PanelHead("Prompt for the local AI", null)
            OutlinedTextField(p, { p = it }, Modifier.fillMaxWidth(), minLines = 5)
            PanelHead("Prompt for Claude's check", null)
            OutlinedTextField(rv, { rv = it }, Modifier.fillMaxWidth(), minLines = 5)
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                HlButton("Save", fill = true) { r.run { Repo.aiProjectsSettings(id, JSONObject().put("prompt", p).put("review_prompt", rv)); edit = false; refresh() } }
                HlButton("Defaults") { r.run { Repo.aiProjectsSettings(id, JSONObject().put("prompt", "").put("review_prompt", "")); edit = false; refresh() } }
            }
            Lbl("Folders read: " + (st.optJSONArray("roots")?.let { a -> (0 until a.length()).joinToString(", ") { a.optString(it) } } ?: ""), mono = true)
        }
    }
    pj.optJSONArray("projects").objects().forEach { p ->
        val name = p.optString("name")
        val rev = p.optJSONObject("review")
        Panel(onClick = { open = if (open == name) null else name }) {
            PanelHead(name, when { rev != null -> "✓ Claude checked"; p.optString("summary").isBlank() -> "no card yet"; else -> p.optString("where") },
                if (rev != null) Good else ThemeState.palette.mute, small = true)
            val sum = p.optString("summary")
            if (open == name) {
                if (sum.isNotBlank()) Text(sum, fontSize = 13.sp) else Lbl("No card yet: tap Update changed.")
                rev?.let { Spacer(Modifier.height(8.dp)); GroupLbl("Claude's check"); Text(it.optString("text"), fontSize = 13.sp) }
                p.optString("error").takeIf { it.isNotBlank() }?.let { Lbl(it, color = Bad) }
                Spacer(Modifier.height(6.dp))
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    HlButton("Check with Claude", enabled = !job.optBoolean("running")) { r.run { Repo.aiProjectReview(id, name); refresh() } }
                    HlButton("Redo card", enabled = !job.optBoolean("running")) { r.run { Repo.aiProjectsRun(id, true, name); refresh() } }
                }
            } else if (sum.isNotBlank()) Text(sum.lineSequence().firstOrNull { it.isNotBlank() }.orEmpty(), fontSize = 12.sp, maxLines = 2)
        }
    }
}
