package dev.homelab

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.wear.compose.material.Chip
import androidx.wear.compose.material.ChipDefaults
import androidx.wear.compose.material.CompactChip
import androidx.wear.compose.material.ListHeader
import androidx.wear.compose.material.Text
import kotlinx.coroutines.launch
import org.json.JSONArray
import org.json.JSONObject

/**
 * Local AI on the watch (watch 2.11, owner 2026-11-17): ask your own AI by voice or keyboard (gaming PC first, then the
 * server - nothing leaves your machines), and the AI workshop: is it working, what it last did, Start / Stop, and a
 * voice note to steer it. Server: /v1/ai/chat and /v1/workshop*.
 */
@Composable
fun LocalAiScreen(id: String) {
    val scope = rememberCoroutineScope()
    var msgs by remember { mutableStateOf(listOf<JSONObject>()) }
    var busy by remember { mutableStateOf(false) }
    var err by remember { mutableStateOf<String?>(null) }
    var ws by remember { mutableStateOf<JSONObject?>(null) }
    var tick by remember { mutableIntStateOf(0) }
    LaunchedEffect(id, tick) {
        while (true) { ws = runCatching { Repo.workshop(id) }.getOrNull(); Repo.pause(if (ws?.optBoolean("running") == true) 10_000 else 30_000) }
    }
    val ask = rememberTextInput("Ask the local AI") { text ->
        msgs = msgs + JSONObject().put("role", "user").put("content", text)
        busy = true; err = null
        scope.launch {
            runCatching { Repo.aiChat(id, msgs.takeLast(10)) }
                .onSuccess { r -> msgs = msgs + JSONObject().put("role", "assistant").put("content", r?.optString("text").orEmpty()) }
                .onFailure { err = it.message }
            busy = false
        }
    }
    val note = rememberTextInput("Tell the workshop") { text ->
        busy = true
        scope.launch { runCatching { Repo.workshopChat(id, text) }.onFailure { err = it.message }; busy = false; tick++ }
    }
    Screen {
        item { ListHeader { Text("Local AI") } }
        msgs.takeLast(8).forEach { m ->
            item {
                Text(m.optString("content"), fontSize = 13.sp, textAlign = if (m.optString("role") == "user") TextAlign.End else TextAlign.Start,
                    color = if (m.optString("role") == "user") Dim else androidx.compose.ui.graphics.Color.Unspecified, modifier = Modifier.fillMaxWidth())
            }
        }
        if (busy) item { Text("Thinking…", fontSize = 12.sp, color = Dim) }
        err?.let { item { Text(it, fontSize = 11.sp, color = Amber) } }
        item {
            Chip(onClick = { ask() }, label = { Text("🎤 Ask") }, secondaryLabel = { Text("Voice or keyboard", fontSize = 10.sp) },
                colors = ChipDefaults.primaryChipColors(backgroundColor = Teal, contentColor = OnTeal), modifier = Modifier.fillMaxWidth())
        }
        if (msgs.isNotEmpty()) item { CompactChip(onClick = { msgs = emptyList() }, label = { Text("New chat") }, colors = ChipDefaults.secondaryChipColors()) }
        item { ListHeader { Text("AI workshop") } }
        val w = ws
        if (w == null) item { Text("Needs a manager watch and the server update", fontSize = 11.sp, color = Dim) }
        else {
            val running = w.optBoolean("running")
            item {
                Text((if (running) "● Working" else "○ Stopped") + " · kept ${w.optInt("done")}" +
                    (w.optString("current").takeIf { it.isNotBlank() }?.let { "\nNow: $it" } ?: ""), fontSize = 12.sp)
            }
            w.optJSONArray("events").let { a -> (0 until (a?.length() ?: 0)).map { a!!.getJSONObject(it) } }.takeLast(4).forEach { e ->
                item { Text(e.optString("text").take(120), fontSize = 11.sp, color = Dim) }
            }
            item {
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                    CompactChip(onClick = { scope.launch { runCatching { if (running) Repo.workshopStop(id) else Repo.workshopStart(id) }; tick++ } },
                        label = { Text(if (running) "Stop" else "Start") },
                        colors = if (running) ChipDefaults.secondaryChipColors() else ChipDefaults.primaryChipColors(backgroundColor = Teal, contentColor = OnTeal),
                        modifier = Modifier.weight(1f))
                    CompactChip(onClick = { note() }, label = { Text("🎤 Note") }, colors = ChipDefaults.secondaryChipColors(), modifier = Modifier.weight(1f))
                }
            }
        }
    }
}
