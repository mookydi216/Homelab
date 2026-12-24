package dev.homelab

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.wear.compose.foundation.lazy.ScalingLazyListState
import androidx.wear.compose.foundation.lazy.rememberScalingLazyListState
import androidx.wear.compose.material.Chip
import androidx.wear.compose.material.ChipDefaults
import androidx.wear.compose.material.CompactChip
import androidx.wear.compose.material.ListHeader
import androidx.wear.compose.material.Text
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import org.json.JSONObject

private fun aiMsg(role: String, content: String) = JSONObject().put("role", role).put("content", content)

/**
 * Watch 2.17: the phone app's Local AI chat, rebuilt for a round screen. Short voice/keyboard prompts,
 * the last eight turns, growing answer bubbles, and short stream polls so the watch stays responsive over
 * the tunnel. `model = ""` means the server picks its local model; nothing is sent to a cloud provider.
 */
@Composable
fun AiChatScreen(id: String) {
    val scope = rememberCoroutineScope()
    val state: ScalingLazyListState = rememberScalingLazyListState()
    var msgs by remember { mutableStateOf(listOf<JSONObject>()) }
    var draft by remember { mutableStateOf("") }
    var activeJob by remember { mutableStateOf<String?>(null) }
    var asking by remember { mutableIntStateOf(0) }   // counts questions and stops
    var busy by remember { mutableStateOf(false) }
    var err by remember { mutableStateOf<String?>(null) }

    // Poll only while a stream is alive. The server returns the full growing text, not a delta.
    LaunchedEffect(id, activeJob) {
        val jid = activeJob ?: return@LaunchedEffect
        var misses = 0
        while (activeJob == jid) {
            delay(900)
            val r = runCatching { Repo.aiChatStreamPoll(id, jid) }.getOrNull()
            if (r == null) {
                misses++
                if (misses >= 8) {
                    err = "Lost contact with the AI. Try again."
                    activeJob = null
                    busy = false
                }
                continue
            }
            misses = 0
            draft = r.optString("text").orEmpty()
            val problem = r.optString("error").orEmpty()
            if (problem.isNotBlank()) {
                err = problem
                activeJob = null
                busy = false
                break
            }
            if (r.optBoolean("done")) {
                if (draft.isNotBlank()) msgs = msgs + aiMsg("assistant", draft)
                draft = ""
                activeJob = null
                busy = false
                break
            }
        }
    }

    fun stop() {
        asking++   // an answer that has not even got its number yet is stopped when the number comes
        val jid = activeJob
        scope.launch { jid?.let { runCatching { Repo.aiChatStreamStop(id, it) } } }
        if (draft.isNotBlank()) msgs = msgs + aiMsg("assistant", "$draft …stopped")
        draft = ""
        activeJob = null
        busy = false
    }

    val ask = rememberTextInput("Ask the local AI") { text ->
        if (busy || activeJob != null) return@rememberTextInput
        val next = msgs + aiMsg("user", text)
        msgs = next
        busy = true
        draft = ""
        err = null
        val mine = ++asking
        scope.launch {
            val started = runCatching { Repo.aiChatStreamStart(id, next.takeLast(8)) }.getOrNull()
            val jid = started?.optString("job").orEmpty()
            if (mine != asking) {
                if (jid.isNotBlank()) runCatching { Repo.aiChatStreamStop(id, jid) }
            } else if (jid.isNotBlank()) {
                activeJob = jid
            } else {
                // Older servers have no stream endpoint; keep the chat usable with one short answer.
                runCatching { Repo.aiChat(id, next.takeLast(8)) }
                    .onSuccess { r ->
                        if (mine != asking) return@launch
                        val answer = r?.optString("text").orEmpty()
                        if (answer.isNotBlank()) msgs = msgs + aiMsg("assistant", answer.take(1200))
                    }
                    .onFailure { if (mine == asking) err = it.message ?: "The local AI is unavailable" }
                if (mine == asking) busy = false
            }
        }
    }

    LaunchedEffect(msgs.size, busy, draft) {
        state.scrollToItem(msgs.size + if (busy) 2 else 1)
    }

    Screen(state) {
        item { ListHeader { Text("Local AI chat") } }
        if (msgs.isEmpty()) item { Text("Ask anything. Answers stay on your machines.", fontSize = 11.sp, color = Dim) }
        msgs.takeLast(8).forEach { m ->
            item {
                val mine = m.optString("role") == "user"
                Text(
                    m.optString("content").take(600),
                    fontSize = 12.sp,
                    maxLines = 8,
                    textAlign = if (mine) TextAlign.End else TextAlign.Start,
                    color = if (mine) Color.Unspecified else OnField,
                    modifier = Modifier.fillMaxWidth()
                        .background(if (mine) InfoTint else FieldSurface, RoundedCornerShape(10.dp))
                        .padding(8.dp),
                )
            }
        }
        if (busy) item {
            Text(
                if (draft.isNotBlank()) draft.take(600) else "Thinking…",
                fontSize = 12.sp,
                maxLines = 8,
                color = if (draft.isNotBlank()) OnField else Dim,
                modifier = Modifier.fillMaxWidth()
                    .background(FieldSurface, RoundedCornerShape(10.dp))
                    .padding(8.dp),
            )
        }
        err?.let { item { Text(it, fontSize = 11.sp, color = Amber) } }
        item {
            Chip(
                onClick = ask,
                label = { Text(if (msgs.isEmpty()) "🎤 Ask" else "🎤 Reply") },
                secondaryLabel = { Text(if (busy) "Answering…" else "Voice or keyboard", fontSize = 10.sp) },
                colors = ChipDefaults.primaryChipColors(backgroundColor = Teal, contentColor = OnTeal),
                modifier = Modifier.fillMaxWidth(),
            )
        }
        if (busy) item { CompactChip(onClick = { stop() }, label = { Text("Stop") }, colors = ChipDefaults.secondaryChipColors()) }
        if (msgs.isNotEmpty() && !busy) item {
            CompactChip(onClick = { msgs = emptyList(); draft = ""; err = null }, label = { Text("New chat") }, colors = ChipDefaults.secondaryChipColors())
        }
    }
}
