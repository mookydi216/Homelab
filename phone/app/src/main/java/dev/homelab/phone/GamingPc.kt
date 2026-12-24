package dev.homelab.phone

import android.widget.Toast
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.OutlinedTextField
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import kotlinx.coroutines.delay
import org.json.JSONObject

/*
 * The gaming PC (server 2.4.x routes_gamingpc.py, manager devices). Server > Gaming PC:
 *   status line (asleep / on · idle 12 min / on · game: …), Play (wake -> Sunshine -> Moonlight), Sleep, Wake,
 *   "Sleep when idle" + minutes, energy saved, the PC's AI services, pairing with the Windows helper (6-digit code).
 * AI subtitles (autosubs.py) has its own page, reached from Library > Subtitles and from here.
 */

private val P get() = ThemeState.palette

private fun JSONObject.gs(k: String) = optString(k).takeIf { it.isNotBlank() && it != "null" }

@Composable
fun GamingPcScreen(id: String, nav: NavHostController) {
    val ctx = LocalContext.current
    val r = rememberRunner()
    val confirm = rememberConfirm()
    var st by keptState<JSONObject?>("GamingPc.GamingPcScreen.st:$id", null)
    var missing by remember { mutableStateOf(false) }
    var tick by remember { mutableIntStateOf(0) }
    var playing by remember { mutableStateOf(false) }
    var code by remember { mutableStateOf("") }
    var host by remember { mutableStateOf("") }
    var mac by remember { mutableStateOf("") }
    var found by keptState<List<JSONObject>?>("GamingPc.GamingPcScreen.found:$id", null)
    LaunchedEffect(id, tick) {
        r.run {
            val got = Features.probe(id, "gamingpc") { Repo.gpc(id, fresh = tick > 0) }
            if (got == null) { missing = true; return@run }
            st = got
            if (host.isBlank()) host = got.optString("host")
            if (mac.isBlank()) mac = got.optString("mac")
        }
    }
    LaunchedEffect(id, playing) {  // wake -> Sunshine -> Moonlight: follow the server's steps
        if (!playing) return@LaunchedEffect
        val end = System.currentTimeMillis() + 200_000
        while (playing && System.currentTimeMillis() < end) {
            delay(2500)
            val s = runCatching { Repo.gpc(id) }.getOrNull() ?: continue
            st = s
            when (s.optJSONObject("play")?.optString("step")) {
                "ready" -> { playing = false; openMoonlight(ctx) }
                "failed" -> playing = false
            }
        }
        playing = false
    }
    LaunchedEffect(id) { while (true) { delay(30_000); if (!playing) runCatching { Repo.gpc(id) }.getOrNull()?.let { st = it } } }
    Column(Modifier.fillMaxSize()) {
        HlBackHeader("Gaming PC", { nav.popBackStack() }, kicker = "Server // Power")
        if (missing) {
            Column(Modifier.padding(16.dp)) { Panel { PanelHead("Needs a server update", null); Text("This server doesn't manage the gaming PC yet.", fontSize = 13.sp) } }
            return@Column
        }
        val s = st
        Column(Modifier.weight(1f).verticalScroll(rememberScrollState()).padding(horizontal = 16.dp).padding(bottom = 16.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp)) {
            if (s == null) { Lbl(if (r.busy) "Loading…" else (r.error ?: "")); return@Column }
            val online = s.optBoolean("online")
            val paired = s.optBoolean("paired")
            // no attached, answering PC: drop the gaming-PC controls, the server runs the AI itself
            val attachable = paired && online
            val play = s.optJSONObject("play")
            Panel {
                PanelHead(s.gs("pc_name") ?: s.optString("name", "Gaming PC"), if (online) "● On" else "○ Asleep", if (online) Good else P.mute)
                StatusLine(if (online) (if ((s.optJSONArray("busy")?.length() ?: 0) > 0) Warn else Good) else P.mute, s.optString("line"))
                play?.let { p -> if (playing || p.optString("step") == "failed") p.gs("msg")?.let { Lbl(it, color = if (p.optString("step") == "failed") Bad else P.acc) } }
                s.optJSONObject("helper")?.optJSONObject("gpu")?.let { g ->
                    Lbl("${g.optString("name")} · GPU ${g.optInt("util")} %" + (if (g.has("mem_used")) " · ${g.optInt("mem_used")}/${g.optInt("mem_total")} MB" else ""), mono = true)
                }
                if (!attachable) Lbl("No PC attached right now - gaming controls are hidden and the server does the AI itself.", color = P.mute)
                Spacer(Modifier.height(8.dp))
                Row(Modifier.sideScroll(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    if (attachable) HlButton(if (playing) "Getting ready…" else "Play", fill = true, enabled = !playing && s.gs("host") != null) {
                        r.run { Repo.gpcPlay(id); playing = true }
                    }
                    if (attachable) HlButton("Sleep") { confirm.ask("Put the PC to sleep now?") { r.run { Repo.gpcSleep(id); delay(1500); tick++ } } }
                    if (paired && !online) HlButton("Wake only", enabled = s.gs("mac") != null) { r.run { Repo.gpcWake(id); Toast.makeText(ctx, "Wake-up sent", Toast.LENGTH_SHORT).show() } }
                    // 2026-12-02 (D2): background GPU jobs (film encodes, whisper, AI) pause beside a heavy game; this stops them by hand
                    if (paired) {
                        val stopped = s.optBoolean("gpu_manual_stop")
                        HlButton(if (stopped) "Allow GPU jobs" else "Stop GPU jobs", color = if (stopped) null else Bad) {
                            r.run { Repo.callAny(id, "POST", "/v1/gamingpc/gpu-stop", JSONObject().put("on", !stopped)); tick++ }
                        }
                    }
                    HlButton("Moonlight") { openMoonlight(ctx) }
                    HlButton("Refresh") { tick++ }
                }
                r.error?.let { ErrorFix(it) }
            }

            if (paired) {
                if (attachable) {
                    GroupLbl("Sleep when idle")
                    SwitchRow("Sleep when nobody uses it", "No keyboard/mouse, no game, no Moonlight, no GPU work for ${s.optInt("idle_minutes", 45)} minutes",
                        s.optBoolean("auto_sleep")) { on -> r.run { st = Repo.gpcSettings(id, JSONObject().put("auto_sleep", on)) } }
                    ChipRow {
                        listOf(20, 30, 45, 60, 90, 120).forEach { m ->
                            HlChip("$m min", s.optInt("idle_minutes") == m) { r.run { st = Repo.gpcSettings(id, JSONObject().put("idle_minutes", m)) } }
                        }
                    }
                    s.optJSONObject("energy")?.let { e ->
                        Lbl("Saved so far ≈ ${"%.1f".format(e.optDouble("kwh"))} kWh ≈ €${"%.2f".format(e.optDouble("eur"))} · ${e.optInt("sleeps")} auto-sleeps " +
                            "(estimate: ${s.optInt("idle_watts")} W idle vs ${s.optInt("sleep_watts")} W asleep)")
                    }
                }

                GroupLbl("Heavy AI on the PC's graphics card")
                val sv = s.optJSONObject("services") ?: JSONObject()
                val caps = s.optJSONObject("capabilities")
                Lbl("Detected: ${caps?.optString("source", "server")} · ${caps?.optString("gpu")?.takeIf { it.isNotBlank() } ?: "no graphics card"}" +
                    " · ${if (caps?.optBoolean("is_heavy") == true) "can run heavy AI" else "not heavy enough - the server does the AI work"}", mono = true)
                Lbl("Running AI on: ${s.optString("active_compute", "local-server")}", mono = true)
                SwitchRow("Use this PC for heavy AI", "When it is off (or the PC is asleep), the server runs the AI itself", s.optBoolean("route_ai", true)) { on ->
                    r.run { st = Repo.gpcSettings(id, JSONObject().put("route_ai", on)); tick++ }
                }
                Lbl(if (!online) "PC asleep: the server does the AI work itself (slower) or waits."
                    else listOf("ollama" to "AI models", "whisper" to "speech to text", "immich_ml" to "Immich faces & search")
                        .joinToString(" · ") { (k, label) -> (if (sv.has(k)) "● " else "○ ") + label })
                if (attachable) {
                    SwitchRow("Photos (Immich) use the PC first", "Immich falls back to the server when the PC is off", s.optBoolean("immich_ml", true)) { on ->
                        r.run { Repo.gpcImmich(id, on); tick++ }
                    }
                    ListRow("AI subtitles for films", "Made on the PC's GPU, translated to Portuguese / English", onClick = { nav.navigate("autosubs/$id") })
                }
            }

            GroupLbl(if (paired) "Set-up" else "Set up the PC")
            if (!paired) {
                Hint("1. On the gaming PC run \"Install Homelab PC helper.bat\" (USB pen, folder gaming-pc-helper).\n" +
                    "2. It shows a 6-digit code. Type it here and tap Pair.")
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    HlButton(if (found == null && r.busy) "Looking…" else "Find the PC") {
                        r.run { found = Repo.gpcFind(id)?.optJSONArray("found").objects(); found?.firstOrNull()?.optString("host")?.let { host = it } }
                    }
                }
                found?.let { f ->
                    Lbl(if (f.isEmpty()) "No helper found: is the PC on and the installer finished?" else f.joinToString(" · ") { "${it.optString("name")} at ${it.optString("host")}" })
                }
                OutlinedTextField(code, { code = it.filter(Char::isDigit).take(6) }, label = { Text("Pairing code") }, singleLine = true,
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number), modifier = Modifier.fillMaxWidth())
            }
            OutlinedTextField(host, { host = it.trim() }, label = { Text("PC address (e.g. 192.168.1.60)") }, singleLine = true, modifier = Modifier.fillMaxWidth())
            OutlinedTextField(mac, { mac = it.trim() }, label = { Text("Network card (MAC, for waking)") }, singleLine = true, modifier = Modifier.fillMaxWidth())
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                if (!paired) HlButton("Pair", fill = true, enabled = code.length == 6) {
                    r.run { st = Repo.gpcPair(id, code, host); code = ""; Toast.makeText(ctx, "Paired with the PC", Toast.LENGTH_SHORT).show() }
                }
                HlButton("Save address") { r.run { st = Repo.gpcSettings(id, JSONObject().put("host", host).put("mac", mac)) } }
                if (paired) HlButton("Forget", color = Bad) { confirm.ask("Forget the PC helper? (pair again with a new code)") { r.run { st = Repo.gpcUnpair(id) } } }
            }
            s.optJSONArray("events").objects().takeLast(5).reversed().takeIf { it.isNotEmpty() }?.let { ev ->
                GroupLbl("Recent")
                ev.forEach { e -> Lbl(gpcDate(e.optLong("t")) + "  " + e.optString("kind") + (e.gs("msg")?.let { " · $it" } ?: ""), mono = true) }
            }
        }
    }
}

private fun gpcDate(t: Long): String =
    if (t <= 0) "" else java.text.SimpleDateFormat("d MMM HH:mm", java.util.Locale.getDefault()).format(java.util.Date(t * 1000))

/** AI subtitles: queue, what was made, and "Make" for one film. */
@Composable
fun AutoSubsScreen(id: String, nav: NavHostController) {
    val r = rememberRunner()
    var st by keptState<JSONObject?>("GamingPc.AutoSubsScreen.st:$id", null)
    var films by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var missing by remember { mutableStateOf(false) }
    var tick by remember { mutableIntStateOf(0) }
    LaunchedEffect(id, tick) {
        r.run {
            val got = Features.probe(id, "autosubs") { Repo.autosubs(id) }
            if (got == null) { missing = true; return@run }
            st = got
            films = Repo.subtitles(id, true)?.optJSONArray("films").objects()
        }
    }
    LaunchedEffect(id) { while (true) { delay(10_000); runCatching { Repo.autosubs(id) }.getOrNull()?.let { st = it } } }
    Column(Modifier.fillMaxSize()) {
        HlBackHeader("AI subtitles", { nav.popBackStack() }, kicker = "Library // Movies")
        if (missing) {
            Column(Modifier.padding(16.dp)) { Panel { PanelHead("Needs a server update", null); Text("This server can't make subtitles yet.", fontSize = 13.sp) } }
            return@Column
        }
        Column(Modifier.weight(1f).verticalScroll(rememberScrollState()).padding(horizontal = 16.dp).padding(bottom = 16.dp),
            verticalArrangement = Arrangement.spacedBy(6.dp)) {
            val s = st ?: run { Lbl(if (r.busy) "Loading…" else (r.error ?: "")); return@Column }
            Panel {
                PanelHead("Gaming PC", if (s.optBoolean("pc_on")) "● On" else "○ Asleep", if (s.optBoolean("pc_on")) Good else P.mute, small = true)
                val run = s.optJSONObject("running")
                Text(when {
                    run != null -> "Now: ${run.optString("title")} - " + when (run.optString("step")) {
                        "sound" -> "taking out the sound"; "listening" -> "listening (whisper)"
                        "translating" -> "translating to ${run.optString("lang")}"; "jellyfin" -> "telling Jellyfin"; else -> run.optString("step")
                    }
                    s.optBoolean("pc_on") -> "Ready. Films wait here until it's their turn."
                    else -> "The PC is asleep: queued films wait for it" + (if (s.optBoolean("wake_pc")) " (it gets woken)." else ".")
                }, fontSize = 13.sp)
                r.error?.let { ErrorFix(it) }
            }
            SwitchRow("Make subtitles by themselves", "For films where no subtitles could be downloaded", s.optBoolean("enabled")) { on ->
                r.run { Repo.autosubsSet(id, JSONObject().put("enabled", on)); tick++ }
            }
            SwitchRow("Wake the PC for it", "Otherwise films wait until the PC is on", s.optBoolean("wake_pc")) { on ->
                r.run { Repo.autosubsSet(id, JSONObject().put("wake_pc", on)); tick++ }
            }
            SwitchRow("Use the server when the PC is off", "Small model, slow and rough, no translation", s.optBoolean("cpu_fallback")) { on ->
                r.run { Repo.autosubsSet(id, JSONObject().put("cpu_fallback", on)); tick++ }
            }
            val queue = s.optJSONArray("queue").objects()
            if (queue.isNotEmpty()) {
                GroupLbl("Waiting")
                queue.forEach { q ->
                    ListRow(q.optString("title")) { HlButton("Remove", small = true) { r.run { Repo.autosubsDrop(id, q.optString("id")); tick++ } } }
                }
            }
            val recent = s.optJSONArray("recent").objects()
            if (recent.isNotEmpty()) {
                GroupLbl("Done lately")
                recent.forEach { d ->
                    ListRow(d.optString("title"), listOfNotNull(
                        d.optJSONArray("made").strings().takeIf { it.isNotEmpty() }?.let { "made " + it.joinToString(", ") },
                        d.gs("language")?.let { "spoken: $it" },
                        d.gs("error"), if (d.optString("where") == "cpu") "on the server" else null).joinToString(" · "))
                }
            }
            GroupLbl("Films without Portuguese or English")
            if (films.isEmpty()) Hint("Every film has its subtitles.")
            val queued = queue.map { it.optString("id") }.toSet()
            films.forEach { f ->
                val fid = f.optString("id")
                ListRow(f.optString("title"), f.optJSONArray("missing").strings().takeIf { it.isNotEmpty() }?.let { "missing " + it.joinToString(", ") }) {
                    HlButton(if (fid in queued) "Queued" else "Make", small = true, enabled = fid !in queued) { r.run { Repo.autosubsMake(id, fid); delay(800); tick++ } }
                }
            }
        }
    }
}
