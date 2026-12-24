package dev.homelab.phone

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import org.json.JSONObject

/**
 * The AI control page (2.97, owner: "add a page to the AI part to control this session's commands"): drive the Claude
 * session that runs on this server - the one that looks after the homelab - straight from the app, over the home Wi-Fi
 * or through the Cloudflare tunnel. Send a command to it, watch it think, allow or deny the tool it is asking for, stop
 * it. Everything goes through the server's own AI/Claude routes, so it works the same over Wi-Fi and through the tunnel.
 * Server: /v1/claude*, /v1/claude/sessions (agent/ask_claude.py, agent/routes_status.py, agent/routes_claude_sessions.py).
 */
@Composable
fun ClaudeControlScreen(id: String, nav: NavHostController) {
    val p = ThemeState.palette
    val scope = rememberCoroutineScope()
    var st by keptState<JSONObject?>("ClaudeControl.ClaudeControlScreen.st:$id", null)
    var err by remember { mutableStateOf<String?>(null) }
    var input by remember { mutableStateOf("") }
    var busy by remember { mutableStateOf(false) }
    var tick by remember { mutableStateOf(0) }
    val list = rememberLazyListState()
    LaunchedEffect(id, tick) {
        while (true) {
            runCatching { st = Repo.claude(id) }.onFailure { if (it !is CancellationException) err = friendlyError(it) }
            delay(if (st?.optString("st") == "run" || st?.optString("st") == "perm") 3_000 else 20_000)
        }
    }
    val entries = st?.optJSONArray("m")?.objects() ?: emptyList()
    LaunchedEffect(entries.size) { if (entries.isNotEmpty()) list.animateScrollToItem(entries.size - 1) }
    val status = st?.optString("st") ?: "idle"
    val perm = st?.optJSONObject("pm")
    Column(Modifier.fillMaxSize().imePadding()) {
        HlBackHeader("Claude control", { nav.popBackStack() }, kicker = "Server // AI")
        // status card
        Column(
            Modifier.fillMaxWidth().padding(horizontal = 16.dp).clip(RoundedCornerShape(if (p.round) p.radius.dp else 0.dp))
                .background(if (p.tints.isNotEmpty()) ThemeState.tint(1).first else p.surf).padding(16.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Box(Modifier.size(10.dp).clip(RoundedCornerShape(5.dp)).background(if (status == "run") p.good else p.mute))
                Spacer(Modifier.size(10.dp))
                Text(if (status == "run") "Working" else if (status == "perm") "Permission" else "Idle",
                    fontSize = 17.sp, fontWeight = FontWeight.SemiBold, color = p.text, modifier = Modifier.weight(1f))
                Text(if (status == "run") "working…" else if (status == "perm") "needs your OK" else "idle",
                    fontSize = 12.sp, color = p.mute)
            }
            Text(if (status == "run") "Claude is working through its tools on this server."
                else if (status == "perm") "Claude is waiting for your OK before it goes on."
                else "No Claude session is running right now.", fontSize = 12.sp, color = p.mute)
            perm?.let { pm ->
                Column(Modifier.fillMaxWidth().clip(RoundedCornerShape(12.dp)).background(p.fill).padding(12.dp),
                    verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text("Claude wants to use", fontSize = 12.sp, color = p.warn)
                    Text(pm.optString("x") ?: "", fontSize = 14.sp, fontWeight = FontWeight.SemiBold, color = p.text)
                    Text(pm.optString("d") ?: "", fontSize = 10.sp, fontFamily = FontFamily.Monospace, color = p.mute)
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.fillMaxWidth()) {
                        HlButton("Allow", Modifier.weight(1f), fill = true, enabled = status != "idle") {
                            scope.launch { runCatching { Repo.claudeAnswer(id, JSONObject().put("a", "allow")) }.onFailure { err = friendlyError(it) }; tick++ }
                        }
                        HlButton("Deny", Modifier.weight(1f), fill = true, color = Bad) {
                            scope.launch { runCatching { Repo.claudeAnswer(id, JSONObject().put("a", "deny")) }.onFailure { err = friendlyError(it) }; tick++ }
                        }
                    }
                }
            }
            if (status == "run" || status == "perm") {
                HlButton("Stop session", Modifier.fillMaxWidth(), fill = true, color = Bad) {
                    scope.launch { runCatching { Repo.claudeStop(id) }.onFailure { err = friendlyError(it) }; tick++ }
                }
            }
        }
        err?.let { Text(it, color = Bad, fontSize = 12.sp, modifier = Modifier.padding(horizontal = 16.dp)) }
        // the conversation: what Claude answered, the tools it used, the errors
        LazyColumn(Modifier.weight(1f), state = list, contentPadding = androidx.compose.foundation.layout.PaddingValues(16.dp, 12.dp, 16.dp, 12.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp)) {
            if (entries.isEmpty()) item { Lbl("No conversation yet. Send the first command - Claude runs on this server: the gaming PC when it is on, else this server.") }
            itemsSafe(entries.takeLast(20), key = { it.optInt("i") }) { e ->
                when (e.optString("r")) {
                    "u" -> Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.End) {
                        Text(e.optString("x"), fontSize = 15.sp, color = p.text, modifier = Modifier.widthIn(max = 300.dp)
                            .clip(RoundedCornerShape(20.dp)).background(p.fill).padding(horizontal = 14.dp, vertical = 9.dp))
                    }
                    "a" -> Text(e.optString("x"), fontSize = 15.sp, lineHeight = 22.sp, color = p.text)
                    "t" -> Text("› " + e.optString("x"), fontSize = 12.sp, color = p.mute)
                    else -> Text(e.optString("x"), fontSize = 12.sp, color = Bad)
                }
            }
        }
        // the command box
        Row(Modifier.fillMaxWidth().navigationBarsPadding().padding(12.dp).clip(RoundedCornerShape(26.dp)).background(p.surf.copy(alpha = .62f))
            .padding(start = 18.dp, end = 6.dp, top = 6.dp, bottom = 6.dp), verticalAlignment = Alignment.CenterVertically) {
            Box(Modifier.weight(1f).padding(vertical = 8.dp)) {
                if (input.isEmpty()) Text("Tell Claude what to do…", color = p.mute, fontSize = 16.sp)
                BasicTextField(input, { input = it }, Modifier.fillMaxWidth(), textStyle = TextStyle(color = p.text, fontSize = 16.sp),
                    cursorBrush = SolidColor(p.acc), maxLines = 5)
            }
            Box(Modifier.size(44.dp).clip(RoundedCornerShape(22.dp)).background(if (input.isBlank() || busy) p.fill else p.acc)
                .clickable(enabled = input.isNotBlank() && !busy) {
                    val t = input.trim(); input = ""; busy = true
                    scope.launch { runCatching { Repo.ask(id, t, entries.isEmpty()) }.onFailure { err = friendlyError(it) }; busy = false; tick++ }
                }, contentAlignment = Alignment.Center) {
                Text(if (busy) "…" else "↑", color = if (input.isBlank() || busy) p.mute else p.bg, fontSize = 20.sp, fontWeight = FontWeight.Bold)
            }
        }
    }
}
