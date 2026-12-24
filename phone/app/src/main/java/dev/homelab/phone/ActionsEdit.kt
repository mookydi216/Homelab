package dev.homelab.phone

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.Checkbox
import androidx.compose.material3.ListItem
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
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
 * Quick actions (managers): add your own, change the ones made here, remove them. An action is one PowerShell
 * (Windows) or bash (Linux) command run on the server. Ones listed in the server's config.toml are shown but
 * are changed there.
 */
@Composable
fun ActionsEditScreen(id: String, nav: NavHostController) {
    val r = rememberRunner()
    val confirm = rememberConfirm()
    var list by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var tick by remember { mutableIntStateOf(0) }
    var editing by remember { mutableStateOf<JSONObject?>(null) }
    LaunchedEffect(id, tick) { r.run { list = Repo.actionsAll(id) ?: emptyList() } }
    AdminScaffold("Quick actions", nav) {
        Hint("A quick action runs one command on the server when you tap it (Windows: PowerShell, Linux: bash). Only manager phones can add or change them.")
        Button(onClick = { editing = JSONObject() }) { Text("+ New action") }
        if (list.isEmpty() && !r.busy) Text("No actions yet.")
        list.forEach { a ->
            val fixed = a.optBoolean("fixed")
            GlassListItem(
                headlineContent = { Text(a.optString("name")) },
                supportingContent = { Text(a.optString("run").take(90) + if (fixed) "  ·  from config.toml" else "") },
                trailingContent = {
                    if (!fixed) Row {
                        TextButton(onClick = { editing = a }) { Text("Change") }
                        TextButton(onClick = {
                            confirm.ask("Remove “${a.optString("name")}”?") { r.run { Repo.actionDelete(id, a.optString("id")); tick++ } }
                        }) { Text("Remove", color = Bad) }
                    }
                },
            )
        }
        r.error?.let { ErrorFix(it) }
    }
    editing?.let { a ->
        val isNew = a.optString("id").isBlank()
        var name by remember(a) { mutableStateOf(a.optString("name")) }
        var run by remember(a) { mutableStateOf(a.optString("run")) }
        var cwd by remember(a) { mutableStateOf(a.optString("cwd")) }
        var ask by remember(a) { mutableStateOf(a.optBoolean("confirm")) }
        var bg by remember(a) { mutableStateOf(a.optBoolean("background")) }
        AlertDialog(
            onDismissRequest = { editing = null },
            title = { Text(if (isNew) "New quick action" else "Change action") },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    OutlinedTextField(name, { name = it.take(40) }, singleLine = true, label = { Text("Name") })
                    OutlinedTextField(run, { run = it }, label = { Text("Command") }, minLines = 3,
                        keyboardOptions = KeyboardOptions.Default)
                    OutlinedTextField(cwd, { cwd = it }, singleLine = true, label = { Text("Start in folder (optional)") })
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Checkbox(ask, { ask = it }); Text("Ask “Are you sure?” first", style = MaterialTheme.typography.bodySmall)
                    }
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Checkbox(bg, { bg = it }); Text("Keeps running (a program or game server)", style = MaterialTheme.typography.bodySmall)
                    }
                }
            },
            confirmButton = {
                TextButton(enabled = name.isNotBlank() && run.isNotBlank(), onClick = {
                    val spec = JSONObject().put("name", name.trim()).put("run", run.trim()).put("cwd", cwd.trim())
                        .put("confirm", ask).put("background", bg)
                    if (!isNew) spec.put("id", a.optString("id"))
                    editing = null
                    r.run { Repo.actionSave(id, spec); tick++ }
                }) { Text("Save") }
            },
            dismissButton = { TextButton(onClick = { editing = null }) { Text("Cancel") } },
        )
    }
}
