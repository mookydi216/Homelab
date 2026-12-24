package dev.homelab.phone

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.Checkbox
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.unit.dp
import androidx.navigation.NavHostController
import org.json.JSONObject

/**
 * Other machines that lend their power to this server (managers): the gaming PC that runs the big AI model.
 * Any machine with an OpenAI-compatible server (Ollama, llama.cpp, LM Studio) works. The server can wake it with
 * Wake-on-LAN and falls back to its own hardware when it is off or switched off here.
 */
@Composable
fun ComputeScreen(id: String, nav: NavHostController) {
    val r = rememberRunner()
    val confirm = rememberConfirm()
    var data by keptState<JSONObject?>("ComputeScreen.ComputeScreen.data:$id", null)
    var tick by remember { mutableIntStateOf(0) }
    var editing by remember { mutableStateOf<JSONObject?>(null) }
    var asking by remember { mutableStateOf<JSONObject?>(null) }
    var reply by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(id, tick) { r.run { data = Repo.computeAll(id) } }
    val nodes = data?.optJSONArray("nodes")?.let { a -> (0 until a.length()).map { a.getJSONObject(it) } } ?: emptyList()
    AdminScaffold("Other machines", nav) {
        Hint("Add the gaming PC (or any machine) that runs an OpenAI-compatible AI server, e.g. Ollama at http://192.168.1.50:11434. Heavy AI jobs go there when it is on; with a MAC address the server can wake it. Switch it off here and the server uses its own hardware.")
        Button(onClick = { editing = JSONObject().put("role", "heavy").put("enabled", true) }) { Text("+ Add a machine") }
        if (nodes.isEmpty() && !r.busy) Text("No machines yet.")
        nodes.forEach { n ->
            val up = n.optBoolean("up")
            GlassListItem(
                headlineContent = { Text(n.optString("name") + if (!n.optBoolean("enabled")) "  (off)" else "") },
                supportingContent = {
                    Text((if (up) "On, ${n.optInt("ms")} ms" else "Not answering") + " · " + n.optString("url") +
                        n.optJSONArray("models")?.let { m -> if (m.length() > 0) " · " + (0 until minOf(3, m.length())).joinToString(", ") { m.getString(it) } else "" }.orEmpty())
                },
            )
            Row {
                TextButton(onClick = { editing = n }) { Text("Change") }
                if (n.optString("mac").isNotBlank()) TextButton(onClick = { r.run { Repo.computeWake(id, n.optString("id")); tick++ } }) { Text("Wake") }
                if (up) TextButton(onClick = { asking = n }) { Text("Try it") }
                TextButton(onClick = { confirm.ask("Remove “${n.optString("name")}”?") { r.run { Repo.computeDelete(id, n.optString("id")); tick++ } } }) { Text("Remove", color = Bad) }
            }
        }
        if (nodes.isNotEmpty()) Row(verticalAlignment = Alignment.CenterVertically) {
            val on = data?.optBoolean("auto_wake") ?: true
            Checkbox(on, { v -> r.run { Repo.computeAutoWake(id, v); tick++ } })
            Text("Wake a sleeping machine when a heavy job needs it", style = MaterialTheme.typography.bodySmall)
        }
        r.error?.let { ErrorFix(it) }
    }
    editing?.let { n ->
        val isNew = n.optString("id").isBlank()
        var name by remember(n) { mutableStateOf(n.optString("name")) }
        var url by remember(n) { mutableStateOf(n.optString("url")) }
        var model by remember(n) { mutableStateOf(n.optString("model")) }
        var mac by remember(n) { mutableStateOf(n.optString("mac")) }
        var key by remember(n) { mutableStateOf(n.optString("api_key")) }
        var enabled by remember(n) { mutableStateOf(n.optBoolean("enabled", true)) }
        AlertDialog(
            onDismissRequest = { editing = null },
            title = { Text(if (isNew) "Add a machine" else "Change machine") },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    OutlinedTextField(name, { name = it.take(40) }, singleLine = true, label = { Text("Name") })
                    OutlinedTextField(url, { url = it }, singleLine = true, label = { Text("Address (http://192.168.1.50:11434)") })
                    OutlinedTextField(model, { model = it }, singleLine = true, label = { Text("Model name (optional)") })
                    OutlinedTextField(mac, { mac = it }, singleLine = true, label = { Text("MAC address to wake it (optional)") })
                    OutlinedTextField(key, { key = it }, singleLine = true, label = { Text("API key (optional)") })
                    Row(verticalAlignment = Alignment.CenterVertically) { Checkbox(enabled, { enabled = it }); Text("Use this machine", style = MaterialTheme.typography.bodySmall) }
                }
            },
            confirmButton = {
                TextButton(enabled = name.isNotBlank() && url.isNotBlank(), onClick = {
                    val spec = JSONObject().put("name", name.trim()).put("url", url.trim()).put("model", model.trim()).put("mac", mac.trim())
                        .put("api_key", key).put("enabled", enabled).put("role", n.optString("role", "heavy"))
                    if (!isNew) spec.put("id", n.optString("id"))
                    editing = null
                    r.run { Repo.computeSave(id, spec); tick++ }
                }) { Text("Save") }
            },
            dismissButton = { TextButton(onClick = { editing = null }) { Text("Cancel") } },
        )
    }
    asking?.let { n ->
        var q by remember(n) { mutableStateOf("Say hello in five words.") }
        AlertDialog(
            onDismissRequest = { asking = null; reply = null },
            title = { Text("Try ${n.optString("name")}") },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    OutlinedTextField(q, { q = it }, label = { Text("Prompt") })
                    reply?.let { Text(it, style = MaterialTheme.typography.bodySmall) }
                }
            },
            confirmButton = { TextButton(onClick = {
                reply = "…"
                r.run {
                    val said = attempt { Repo.computeAsk(id, n.optString("id"), q) }.getOrElse { friendlyError(it) }
                    if (asking === n) reply = said
                }
            }) { Text("Send") } },
            dismissButton = { TextButton(onClick = { asking = null; reply = null }) { Text("Close") } },
        )
    }
}
