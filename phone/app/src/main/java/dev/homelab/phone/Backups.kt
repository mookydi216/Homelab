package dev.homelab.phone

import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.Checkbox
import androidx.compose.material3.FilterChip
import androidx.compose.material3.LinearProgressIndicator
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
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import androidx.navigation.NavHostController
import org.json.JSONArray
import org.json.JSONObject

/**
 * Manager → Backups (F2): plans (what, where, how many versions, when), Run now, and each plan's
 * snapshots, browsable, with "Restore into an account's cloud". The server keeps every password and
 * storage key; the phone only ever sends new ones.
 */
@Composable
fun BackupsScreen(id: String, nav: NavHostController) {
    val r = rememberRunner()
    val confirm = rememberConfirm()
    var data by keptState<JSONObject?>("Backups.BackupsScreen.data:$id", null)
    var tick by remember { mutableIntStateOf(0) }
    var editing by remember { mutableStateOf<JSONObject?>(null) }
    LaunchedEffect(id, tick) {
        while (true) {  // follow a running backup's progress
            runCatching { data = Repo.backups(id) }.onFailure { r.error = it.message }
            if (data?.optJSONObject("running")?.length() ?: 0 == 0) break
            kotlinx.coroutines.delay(2000)
        }
    }
    AdminScaffold("Backups", nav) {
        val d = data
        if (d == null) { Hint(r.error ?: "Loading…"); return@AdminScaffold }
        if (!d.optBoolean("available")) Hint("restic isn't installed on the PC yet. Re-run the installer and say yes to Backups.")
        Hint("Each plan keeps its newest versions (encrypted, only changes are stored). A file or folder comes back into an account's cloud.")
        Button(onClick = { editing = JSONObject() }) { Text("+ New plan") }
        ListRow("Backup report", "Is every plan recent, and does a test restore work?", onClick = { nav.navigate("panel/${android.net.Uri.encode(id)}/backupreport") })
        val running = d.optJSONObject("running") ?: JSONObject()
        d.list("plans").forEach { p ->
            val pid = p.optString("id")
            val last = p.optJSONObject("last")
            Card(Modifier.fillMaxWidth()) {
                Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    Text(p.optString("name"), fontWeight = FontWeight.SemiBold)
                    Hint(p.optJSONArray("sources").strings().joinToString(" · ") { if (it == "cloud") "the whole cloud" else it } +
                        "  →  " + p.optString("repo"))
                    Hint("Keeps ${p.optInt("keep")} · " + when (p.optString("schedule")) {
                        "daily" -> "every day at ${p.optInt("hour")}:00"
                        "weekly" -> "weekly at ${p.optInt("hour")}:00"
                        "hours" -> "every ${p.optInt("hours")} hours"
                        else -> "only when you press Run"
                    })
                    running.optJSONObject(pid)?.let { run ->
                        LinearProgressIndicator(progress = { run.optDouble("progress").toFloat() }, modifier = Modifier.fillMaxWidth())
                        Hint("Backing up… ${(run.optDouble("progress") * 100).toInt()}%")
                    } ?: last?.takeIf { it.length() > 0 }?.let { l ->
                        if (l.optBoolean("ok")) IconText("✓ Last backup ${ago(l.optLong("t"))} · ${size(l.optLong("added"))} new · " +
                            "${l.optLong("files")} files" + l.optString("warning").takeIf { it.isNotBlank() }?.let { " · $it" }.orEmpty(),
                            color = Good, style = MaterialTheme.typography.bodySmall)
                        else IconText("✗ Failed ${ago(l.optLong("t"))}: ${l.optString("error")}", color = Bad, style = MaterialTheme.typography.bodySmall)
                    } ?: Hint("Not run yet.")
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        Button(enabled = d.optBoolean("available") && !running.has(pid), onClick = {
                            r.run { Repo.backupRun(id, pid); tick++ }
                        }) { Text("Run now") }
                        OutlinedButton(onClick = { nav.navigate("backupsnaps/${android.net.Uri.encode(id)}/$pid") }) { Text("Snapshots") }
                        if (!p.optBoolean("fixed")) TextButton(onClick = { editing = p }) { Text("Edit") }
                    }
                    if (p.optBoolean("fixed")) Hint("Set in config.toml on the PC.")
                }
            }
        }
        r.error?.let { ErrorFix(it) }
    }
    editing?.let { p ->
        PlanDialog(p, onDismiss = { editing = null }, onDelete = {
            confirm.ask("Forget the plan “${p.optString("name")}”? The backups already made stay at the destination.") {
                r.run { Repo.backupRemove(id, p.optString("id")); editing = null; tick++ }
            }
        }) { plan -> r.run { Repo.backupSave(id, plan); editing = null; tick++ } }
    }
}

private val DESTS = listOf("folder" to "USB / folder", "sftp" to "SFTP", "s3" to "S3", "b2" to "Backblaze B2")

@Composable
private fun PlanDialog(p: JSONObject, onDismiss: () -> Unit, onDelete: () -> Unit, onSave: (JSONObject) -> Unit) {
    val isNew = !p.has("id")
    val srcs = p.optJSONArray("sources").strings()
    var name by remember { mutableStateOf(p.optString("name")) }
    var wholeCloud by remember { mutableStateOf("cloud" in srcs) }
    var folders by remember { mutableStateOf(srcs.filter { it != "cloud" }.joinToString("\n")) }
    val repo0 = p.optString("repo")
    var dest by remember {
        mutableStateOf(when { repo0.startsWith("sftp:") -> "sftp"; repo0.startsWith("s3:") -> "s3"; repo0.startsWith("b2:") -> "b2"; else -> "folder" })
    }
    var where by remember { mutableStateOf(repo0.substringAfter(':', repo0).takeIf { dest != "folder" } ?: repo0) }
    val env0 = p.optJSONObject("env") ?: JSONObject()
    var keyId by remember { mutableStateOf(env0.optString(if (dest == "b2") "B2_ACCOUNT_ID" else "AWS_ACCESS_KEY_ID")) }
    var secret by remember { mutableStateOf("") }
    var password by remember { mutableStateOf("") }
    var keep by remember { mutableStateOf(p.optInt("keep", 7).toString()) }
    var schedule by remember { mutableStateOf(p.optString("schedule", "daily")) }
    var hour by remember { mutableStateOf(p.optInt("hour", 3).toString()) }
    var hours by remember { mutableStateOf(p.optInt("hours", 6).toString()) }
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(if (isNew) "New backup plan" else "Change “${p.optString("name")}”") },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                OutlinedTextField(name, { name = it }, label = { Text("Name") }, singleLine = true)
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Checkbox(wholeCloud, { wholeCloud = it }); Text("Every account's cloud")
                }
                OutlinedTextField(folders, { folders = it }, label = { Text("Folders on the PC (one per line, full path)") }, minLines = 2)
                SectionTitle("Where to")
                ChipRow { DESTS.forEach { (k, label) -> FilterChip(dest == k, { dest = k }, { Text(label) }) } }
                OutlinedTextField(where, { where = it }, singleLine = true, label = {
                    Text(when (dest) {
                        "sftp" -> "user@host:/path"
                        "s3" -> "https://s3.example.com/bucket/path"
                        "b2" -> "bucket:path"
                        else -> "Folder, e.g. E:\\Backups or /media/usb/backups"
                    })
                })
                if (dest == "s3" || dest == "b2") {
                    OutlinedTextField(keyId, { keyId = it }, singleLine = true, label = { Text(if (dest == "b2") "Account / key ID" else "Access key ID") })
                    OutlinedTextField(secret, { secret = it }, singleLine = true, visualTransformation = PasswordVisualTransformation(),
                        label = { Text(if (isNew) "Secret key" else "Secret key (blank = keep)") })
                }
                if (dest == "sftp") Hint("The PC logs in with its own SSH key (set it up once on the PC).")
                OutlinedTextField(password, { password = it }, singleLine = true, visualTransformation = PasswordVisualTransformation(),
                    label = { Text(if (isNew) "Backup password (keep it safe: it unlocks the backups)" else "Backup password (blank = keep)") })
                OutlinedTextField(keep, { keep = it.filter(Char::isDigit).take(4) }, singleLine = true, label = { Text("Versions to keep") },
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number))
                SectionTitle("When")
                ChipRow {
                    listOf("daily" to "Daily", "weekly" to "Weekly", "hours" to "Every N hours", "manual" to "Only by hand")
                        .forEach { (k, label) -> FilterChip(schedule == k, { schedule = k }, { Text(label) }) }
                }
                if (schedule == "daily" || schedule == "weekly")
                    OutlinedTextField(hour, { hour = it.filter(Char::isDigit).take(2) }, singleLine = true, label = { Text("At hour (0–23)") },
                        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number))
                if (schedule == "hours")
                    OutlinedTextField(hours, { hours = it.filter(Char::isDigit).take(3) }, singleLine = true, label = { Text("Every how many hours") },
                        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number))
                if (!isNew && !p.optBoolean("fixed")) TextButton(onClick = onDelete) { Text("Forget this plan", color = Bad) }
            }
        },
        confirmButton = {
            TextButton(enabled = name.isNotBlank() && where.isNotBlank() && (wholeCloud || folders.isNotBlank()) &&
                (!isNew || password.isNotBlank()), onClick = {
                val sources = JSONArray()
                if (wholeCloud) sources.put("cloud")
                folders.lines().map { it.trim() }.filter { it.isNotBlank() }.forEach { sources.put(it) }
                val env = JSONObject()
                when (dest) {
                    "s3" -> { env.put("AWS_ACCESS_KEY_ID", keyId); if (secret.isNotBlank()) env.put("AWS_SECRET_ACCESS_KEY", secret) }
                    "b2" -> { env.put("B2_ACCOUNT_ID", keyId); if (secret.isNotBlank()) env.put("B2_ACCOUNT_KEY", secret) }
                }
                val plan = JSONObject().put("name", name.trim()).put("sources", sources)
                    .put("repo", if (dest == "folder") where.trim() else "$dest:${where.trim()}").put("env", env)
                    .put("keep", keep.toIntOrNull() ?: 7).put("schedule", schedule)
                    .put("hour", hour.toIntOrNull() ?: 3).put("hours", hours.toIntOrNull() ?: 6)
                if (!isNew) plan.put("id", p.optString("id"))
                if (password.isNotBlank()) plan.put("password", password)
                onSave(plan)
            }) { Text("Save") }
        },
        dismissButton = { TextButton(onClick = onDismiss) { Text("Cancel") } },
    )
}

/** A plan's snapshots; tap one to browse it; a file or folder can be restored into an account's cloud. */
@Composable
fun BackupSnapshotsScreen(id: String, pid: String, nav: NavHostController) {
    val r = rememberRunner()
    var snaps by remember { mutableStateOf<List<JSONObject>?>(null) }
    var snap by remember { mutableStateOf<String?>(null) }
    var path by remember { mutableStateOf("") }
    val trail = remember { ArrayList<String>() }
    var entries by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var restoring by remember { mutableStateOf<JSONObject?>(null) }
    var accounts by remember { mutableStateOf<List<String>>(emptyList()) }
    var note by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(pid) { r.run { snaps = Repo.backupSnapshots(id, pid).list("snapshots") } }
    LaunchedEffect(snap, path) {
        val s = snap ?: return@LaunchedEffect
        r.run { entries = Repo.backupLs(id, pid, s, path).list("entries") }
    }
    AdminScaffold(if (snap == null) "Snapshots" else "Snapshot $snap", nav) {
        note?.let { Text(it, color = Good, style = MaterialTheme.typography.bodySmall) }
        val s = snap
        if (s == null) {
            val list = snaps
            when {
                list == null -> Hint(r.error ?: "Loading…")
                list.isEmpty() -> EmptyArt(EmptyKind.LOCK, "No backups yet", "Run now makes the first one.")
            }
            list?.forEach { sn ->
                GlassListItem(headlineContent = { Text(sn.optString("time").take(16).replace('T', ' ')) },
                    supportingContent = { Text(sn.optJSONArray("paths").strings().joinToString(" · "), maxLines = 2) },
                    trailingContent = { Text(sn.optString("id"), style = MaterialTheme.typography.labelSmall) },
                    modifier = Modifier.clickable { snap = sn.optString("id"); path = ""; trail.clear() })
            }
        } else {
            Row(verticalAlignment = Alignment.CenterVertically) {
                TextButton(onClick = {
                    if (trail.isEmpty()) snap = null else path = trail.removeAt(trail.size - 1)
                }) { Text("⬆ Up") }
                Text(path.ifBlank { "/" }, style = MaterialTheme.typography.labelMedium, maxLines = 1, overflow = TextOverflow.Ellipsis)
            }
            if (entries.isEmpty()) Hint(if (r.busy) "Loading…" else "Empty")
            entries.forEach { e ->
                GlassListItem(
                    leadingContent = { Text(if (e.optBoolean("dir")) "📁" else "📄") },
                    headlineContent = { Text(e.optString("name"), maxLines = 1, overflow = TextOverflow.Ellipsis) },
                    supportingContent = { if (!e.optBoolean("dir")) Text(size(e.optLong("size"))) },
                    trailingContent = {
                        TextButton(onClick = {
                            restoring = e
                            r.run { accounts = Repo.managerProfiles(id)?.optJSONArray("profiles").objects().map { it.optString("name") } }
                        }) { Text("Restore") }
                    },
                    modifier = Modifier.clickable(enabled = e.optBoolean("dir")) { trail.add(path); path = e.optString("path") },
                )
            }
        }
        r.error?.let { ErrorFix(it) }
    }
    restoring?.let { e ->
        AlertDialog(
            onDismissRequest = { restoring = null },
            title = { Text("Restore “${e.optString("name")}”") },
            text = {
                Column(Modifier.heightIn(max = 420.dp).verticalScroll(rememberScrollState()),
                    verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    Hint("It comes back into an account's cloud, in a folder “Restored <today>”. Nothing is overwritten.")
                    if (accounts.isEmpty()) Hint("No accounts yet — make one in Accounts first.")
                    accounts.forEach { a ->
                        TextButton(onClick = {
                            restoring = null
                            r.run {
                                val job = Repo.backupRestore(id, pid, snap!!, e.optString("path"), a)?.optString("job").orEmpty()
                                note = "Restoring into $a…"
                                while (true) {
                                    kotlinx.coroutines.delay(1500)
                                    val j = Repo.backupJob(id, job) ?: break
                                    when (j.optString("state")) {
                                        "done" -> { note = "Restored into $a's cloud: ${j.optString("dst")}"; break }
                                        "failed" -> { note = null; r.error = j.optString("error"); break }
                                    }
                                }
                            }
                        }) { Text("Into $a's cloud") }
                    }
                }
            },
            confirmButton = { TextButton(onClick = { restoring = null }) { Text("Cancel") } },
        )
    }
}
