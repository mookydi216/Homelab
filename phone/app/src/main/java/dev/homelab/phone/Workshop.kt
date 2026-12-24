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
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.TextButton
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
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import org.json.JSONObject

/**
 * The AI workshop (owner, 2026-11-17): the local AI keeps improving a COPY of the project by itself - plan, edit, test,
 * commit or roll back - until you press Stop. This page is its chat: what it is doing, what it kept, what it rolled back,
 * and a box to give it directions (they steer the next rounds). Server: agent/ai_workshop.py, /v1/workshop*.
 */
@Composable
fun WorkshopScreen(id: String, nav: NavHostController) {
    val p = ThemeState.palette
    val scope = rememberCoroutineScope()
    var st by keptState<JSONObject?>("Workshop.WorkshopScreen.st:$id", null)
    var err by remember { mutableStateOf<String?>(null) }
    var input by remember { mutableStateOf("") }
    var busy by remember { mutableStateOf(false) }
    var tick by remember { mutableIntStateOf(0) }
    var diff by remember { mutableStateOf<String?>(null) }
    var showCommits by remember { mutableStateOf(false) }
    val list = rememberLazyListState()
    LaunchedEffect(id, tick) {
        while (true) {
            attempt { st = Repo.workshop(id); err = null }.onFailure { err = friendlyError(it) }
            delay(if (st?.optBoolean("running") == true) 5_000 else 20_000)
        }
    }
    val events = st?.optJSONArray("events").objects()
    LaunchedEffect(events.size) { if (events.isNotEmpty()) list.animateScrollToItem(events.size - 1) }
    val running = st?.optBoolean("running") == true
    Column(Modifier.fillMaxSize().imePadding()) {
        HlBackHeader("AI workshop", { nav.popBackStack() }, kicker = "Server // AI") {
            HlButton("Commits") { showCommits = true }
        }
        // status card
        Column(Modifier.padding(horizontal = 16.dp).fillMaxWidth().clip(RoundedCornerShape(if (p.round) p.radius.dp else 0.dp))
            .background(if (p.tints.isNotEmpty()) ThemeState.tint(1).first else p.surf).padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Box(Modifier.size(10.dp).clip(RoundedCornerShape(5.dp)).background(if (running) p.good else p.mute))
                Spacer(Modifier.size(10.dp))
                Text(if (running) "Working" else "Stopped", fontSize = 17.sp, fontWeight = FontWeight.SemiBold, color = p.text, modifier = Modifier.weight(1f))
                Text("round ${st?.optInt("round") ?: 0} · kept ${st?.optInt("done") ?: 0} · rolled back ${st?.optInt("failed") ?: 0}", fontSize = 12.sp, color = p.mute)
            }
            st?.optString("current")?.takeIf { it.isNotBlank() }?.let { Text("Now: $it", fontSize = 14.sp, color = p.text) }
            Text("Works only on a copy (${st?.optString("work") ?: "…"}, branch ${st?.optString("branch") ?: "ai-workshop"}). " +
                "A change is kept only if it compiles and its tests pass; your real project is never touched.", fontSize = 12.sp, color = p.mute)
            HlButton(if (running) "Stop" else "Start — keep improving until I stop it", Modifier.fillMaxWidth(), fill = !running, color = if (running) Bad else null) {
                scope.launch { runCatching { if (running) Repo.workshopStop(id) else Repo.workshopStart(id) }.onFailure { err = friendlyError(it) }; tick++ }
            }
        }
        err?.let { Text(it, color = Bad, fontSize = 12.sp, modifier = Modifier.padding(horizontal = 16.dp, vertical = 4.dp)) }
        // the conversation: its steps, your notes, its answers
        LazyColumn(Modifier.weight(1f), state = list, contentPadding = androidx.compose.foundation.layout.PaddingValues(16.dp, 12.dp, 16.dp, 12.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp)) {
            if (events.isEmpty()) item { Lbl("Press Start. Then write here what you want it to work on - it reads your notes before every round.") }
            items(events) { e ->
                when (e.optString("kind")) {
                    "owner" -> Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.End) {
                        Text(e.optString("text"), fontSize = 15.sp, color = p.text, modifier = Modifier.widthIn(max = 300.dp)
                            .clip(RoundedCornerShape(18.dp)).background(p.fill).padding(horizontal = 14.dp, vertical = 9.dp))
                    }
                    "ai" -> Text(e.optString("text"), fontSize = 15.sp, lineHeight = 22.sp, color = p.text)
                    else -> {
                        val c = when (e.optString("kind")) { "done" -> p.good; "fail" -> Bad; "plan" -> p.acc; else -> p.mute }
                        Column {
                            Text(e.optString("text"), fontSize = 13.sp, color = c)
                            Text(agoShort(e.optLong("at") * 1000) + " ago", fontSize = 11.sp, color = p.mute)
                        }
                    }
                }
            }
        }
        // input
        Row(Modifier.fillMaxWidth().navigationBarsPadding().padding(12.dp).clip(RoundedCornerShape(26.dp)).background(p.surf.copy(alpha = .62f))
            .padding(start = 18.dp, end = 6.dp, top = 6.dp, bottom = 6.dp), verticalAlignment = Alignment.CenterVertically) {
            Box(Modifier.weight(1f).padding(vertical = 8.dp)) {
                if (input.isEmpty()) Text("Tell it what to work on…", color = p.mute, fontSize = 16.sp)
                BasicTextField(input, { input = it }, Modifier.fillMaxWidth(), textStyle = TextStyle(color = p.text, fontSize = 16.sp),
                    cursorBrush = SolidColor(p.acc), maxLines = 5)
            }
            Box(Modifier.size(44.dp).clip(RoundedCornerShape(22.dp)).background(if (input.isBlank() || busy) p.fill else p.acc)
                .clickable(enabled = input.isNotBlank() && !busy) {
                    val t = input.trim(); input = ""; busy = true
                    scope.launch { runCatching { Repo.workshopChat(id, t) }.onFailure { err = friendlyError(it) }; busy = false; tick++ }
                }, contentAlignment = Alignment.Center) {
                Text(if (busy) "…" else "↑", color = if (input.isBlank() || busy) p.mute else p.bg, fontSize = 20.sp, fontWeight = FontWeight.Bold)
            }
        }
    }
    if (showCommits) AlertDialog(onDismissRequest = { showCommits = false }, title = { Text("What it kept") },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState())) {
                val cs = st?.optJSONArray("commits").objects()
                if (cs.isEmpty()) Text("Nothing yet.")
                cs.forEach { c ->
                    TextButton(onClick = { scope.launch { diff = runCatching { Repo.workshopCommit(id, c.optString("hash"))?.optString("diff") }.getOrNull() } }) {
                        Text("${c.optString("date")}  ${c.optString("title")}", fontSize = 13.sp)
                    }
                }
            }
        }, confirmButton = { TextButton(onClick = { showCommits = false }) { Text("Close") } })
    diff?.let { d ->
        AlertDialog(onDismissRequest = { diff = null }, title = { Text("Change") },
            text = { Text(d, fontFamily = FontFamily.Monospace, fontSize = 11.sp, modifier = Modifier.verticalScroll(rememberScrollState())) },
            confirmButton = { TextButton(onClick = { diff = null }) { Text("Close") } })
    }
}
