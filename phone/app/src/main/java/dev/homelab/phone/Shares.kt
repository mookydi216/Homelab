package dev.homelab.phone

import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Checkbox
import androidx.compose.material3.FilterChip
import androidx.compose.material3.ListItem
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.TextButton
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
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import androidx.navigation.NavHostController
import org.json.JSONObject

/**
 * Share links (F3): a link to one cloud file or folder for someone without an account - for a few
 * days, optionally with a password, a download limit, and (folders) "they can add files". The link
 * opens a small page served by this server through its tunnel; nothing else is reachable from it.
 */
@Composable
fun ShareDialog(id: String, path: String, isDir: Boolean, onDismiss: () -> Unit) {
    val ctx = LocalContext.current
    val r = rememberRunner()
    var days by remember { mutableIntStateOf(7) }
    var password by remember { mutableStateOf("") }
    var limit by remember { mutableStateOf("") }
    var upload by remember { mutableStateOf(false) }
    var made by remember { mutableStateOf<JSONObject?>(null) }
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(if (made == null) "Share link" else "Link ready") },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                val link = made
                if (link == null) {
                    Text("/$path", style = MaterialTheme.typography.labelSmall, maxLines = 2)
                    Text("Works for", style = MaterialTheme.typography.bodySmall)
                    Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        listOf(1, 7, 30).forEach { d ->
                            FilterChip(days == d, { days = d }, label = { Text(if (d == 1) "1 day" else "$d days") })
                        }
                    }
                    OutlinedTextField(password, { password = it }, singleLine = true, label = { Text("Password (optional)") },
                        visualTransformation = PasswordVisualTransformation())
                    OutlinedTextField(limit, { limit = it.filter(Char::isDigit).take(5) }, singleLine = true,
                        label = { Text("Download limit (optional)") }, keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number))
                    if (isDir) Row(verticalAlignment = Alignment.CenterVertically) {
                        Checkbox(upload, { upload = it })
                        Text("They can add files to this folder", style = MaterialTheme.typography.bodySmall)
                    }
                } else {
                    val url = link.optString("url")
                    if (url.isNotBlank()) Text(url, style = MaterialTheme.typography.bodySmall)
                    link.optString("warning").takeIf { it.isNotBlank() }?.let { Text(it, color = Bad, style = MaterialTheme.typography.bodySmall) }
                    Hint("Anyone with the link can open it until ${java.text.DateFormat.getDateInstance().format(java.util.Date(link.optLong("expires") * 1000))}." +
                        if (link.optBoolean("password")) " Send the password separately." else "")
                }
                r.error?.let { ErrorFix(it) }
            }
        },
        confirmButton = {
            val link = made
            if (link == null) {
                TextButton(enabled = !r.busy, onClick = {
                    r.run { made = Repo.shareCreate(id, path, days, password, limit.toIntOrNull() ?: 0, upload && isDir) }
                }) { Text("Make link") }
            } else if (link.optString("url").isNotBlank()) {
                TextButton(onClick = { shareText(ctx, link.optString("url")); onDismiss() }) { Text("Send…") }
            }
        },
        dismissButton = {
            val link = made
            if (link != null && link.optString("url").isNotBlank()) {
                TextButton(onClick = { copyText(ctx, link.optString("url")) }) { Text("Copy") }
            } else {
                TextButton(onClick = onDismiss) { Text(if (link == null) "Cancel" else "Close") }
            }
        },
    )
}

/**
 * Receive link (R6): the reverse of a share link - other people send files into one folder of this account.
 * Simple types (documents, text, pictures) arrive after the virus scan; anything else waits for a manager's OK.
 */
@Composable
fun ReceiveDialog(id: String, onDismiss: () -> Unit) {
    val ctx = LocalContext.current
    val r = rememberRunner()
    var folder by remember { mutableStateOf("Received") }
    var days by remember { mutableIntStateOf(0) }       // 0 = never expires
    var password by remember { mutableStateOf("") }
    var limited by remember { mutableStateOf(false) }
    var maxFiles by remember { mutableStateOf("") }
    var maxSize by remember { mutableStateOf("") }
    var gb by remember { mutableStateOf(false) }
    var made by remember { mutableStateOf<JSONObject?>(null) }
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(if (made == null) "Receive link" else "Link ready") },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                val link = made
                if (link == null) {
                    Hint("People with the link can only send you files. Each file is virus-scanned; documents, text and pictures arrive at once, anything else waits for a manager to approve it.")
                    OutlinedTextField(folder, { folder = it }, singleLine = true, label = { Text("Folder in your cloud") })
                    Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        listOf(0, 1, 7, 30).forEach { d -> FilterChip(days == d, { days = d }, label = { Text(if (d == 0) "Never expires" else if (d == 1) "1 day" else "$d days") }) }
                    }
                    SwitchRow("Pause it after a limit", if (limited) "It pauses, and a manager has to unlock it" else "Off: unlimited files, unlimited size", on = limited, onChange = { limited = it })
                    if (limited) {
                        OutlinedTextField(maxFiles, { maxFiles = it.filter(Char::isDigit) }, singleLine = true, label = { Text("After this many files (empty = no limit)") })
                        Row(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
                            OutlinedTextField(maxSize, { maxSize = it.filter { c -> c.isDigit() || c == '.' } }, singleLine = true, label = { Text("After this much (empty = no limit)") }, modifier = Modifier.weight(1f))
                            FilterChip(!gb, { gb = false }, label = { Text("MB") })
                            FilterChip(gb, { gb = true }, label = { Text("GB") })
                        }
                    }
                    OutlinedTextField(password, { password = it }, singleLine = true, label = { Text("Password (optional)") },
                        visualTransformation = PasswordVisualTransformation())
                } else {
                    Text(link.optString("url").ifBlank { "no address yet" }, style = MaterialTheme.typography.bodySmall)
                    link.optString("warning").takeIf { it.isNotBlank() }?.let { Text(it, color = Bad, style = MaterialTheme.typography.bodySmall) }
                }
                r.error?.let { ErrorFix(it) }
            }
        },
        confirmButton = {
            val link = made
            if (link == null) TextButton(enabled = !r.busy, onClick = {
                r.run {
                    val mb = if (limited) (maxSize.toDoubleOrNull() ?: 0.0) * (if (gb) 1024 else 1) else 0.0
                    made = Repo.receiveCreate(id, folder, days, password, if (limited) maxFiles.toIntOrNull() ?: 0 else 0, mb)
                }
            }) { Text("Make link") }
            else if (link.optString("url").isNotBlank()) TextButton(onClick = { shareText(ctx, link.optString("url")); onDismiss() }) { Text("Send…") }
        },
        dismissButton = { TextButton(onClick = onDismiss) { Text(if (made == null) "Cancel" else "Close") } },
    )
}

/** One "Share links" tile: this account's links, with manager-only "All accounts" / "All servers" switches. */
@Composable
fun SharesScreen(id: String, nav: NavHostController, all: Boolean) {
    val ctx = LocalContext.current
    val r = rememberRunner()
    val confirm = rememberConfirm()
    val servers by Repo.servers.collectAsState()
    var active by remember(id) { mutableStateOf(id) }
    var allServers by remember(id) { mutableStateOf(false) }
    var allAccounts by remember(id, all) { mutableStateOf(all) }
    var isManager by remember(id) { mutableStateOf(ManagerCache.get(id)) }
    var rows by remember { mutableStateOf<List<Pair<String, JSONObject>>>(emptyList()) }
    var tick by remember { mutableIntStateOf(0) }
    LaunchedEffect(active) { runCatching { isManager = Repo.managerState(active)?.optBoolean("is_manager") == true } }
    LaunchedEffect(active, all, allAccounts, allServers, tick, servers.size) {
        r.run {
            rows = when {
                allServers && servers.size > 1 -> servers.flatMap { srv ->
                    runCatching { Repo.managerShares(srv.id).list("shares") }.getOrDefault(emptyList()).map { srv.id to it }
                }
                all || allAccounts -> Repo.managerShares(active).list("shares").map { active to it }
                else -> Repo.shares(active).list("shares").map { active to it }
            }
        }
    }
    val allView = all || allAccounts || allServers
    var receiving by remember { mutableStateOf(false) }
    if (receiving) ReceiveDialog(active) { receiving = false; tick++ }
    AdminScaffold(if (allServers) "Share links · all servers" else if (allView) "All share links" else "My share links", nav) {
        if (isManager || servers.size > 1) {
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
                if (isManager) HlChip("All accounts", allView) { allAccounts = !allAccounts; tick++ }
                if (isManager && servers.size > 1) HlChip("All servers", allServers) { allServers = !allServers; tick++ }
                if (!allServers && servers.size > 1) servers.forEach { srv ->
                    HlChip(srv.name, active == srv.id) { active = srv.id; tick++ }
                }
            }
        }
        if (!allView) TextButton(onClick = { receiving = true }) { Text("+ New receive link (people send you files)") }
        Hint(if (allServers) "Every paired server's links. Removing one stops it at once." else if (allView)
            "Every account's links. Removing one stops it at once." else
            "Links you made from Files or the gallery. Removing one stops it at once.")
        if (rows.isEmpty() && !r.busy) Text("No links.")
        rows.forEach { (sid, s) ->
            val bits = buildList {
                if (allView) add(s.optString("owner"))
                if (allServers) add(Repo.server(sid)?.name ?: sid)
                val drop = s.optString("kind") == "drop"
                if (s.optBoolean("blocked")) add("⏸ PAUSED - needs a manager's unlock")
                else add(if (s.optBoolean("forever")) "never expires" else if (s.optBoolean("live")) "until " + java.text.DateFormat.getDateInstance().format(java.util.Date(s.optLong("expires") * 1000)) else "expired")
                add("${s.optInt("downloads")}" + (if (s.optInt("max") > 0) "/${s.optInt("max")}" else "") + (if (drop) " files" else " downloads"))
                if (drop) add(humanBytes(s.optLong("bytes")) + (if (s.optLong("max_bytes") > 0) " of " + humanBytes(s.optLong("max_bytes")) else ""))
                if (s.optBoolean("password")) add("password")
                if (s.optBoolean("upload")) add("uploads on")
            }
            GlassListItem(
                headlineContent = { Text((if (s.optString("kind") == "drop") "📥 /" else if (s.optBoolean("dir")) "📁 /" else "📄 /") + s.optString("path"), maxLines = 1, overflow = TextOverflow.Ellipsis) },
                supportingContent = { Text(bits.joinToString(" · ")) },
                trailingContent = {
                    Row {
                        if (allView && s.optBoolean("blocked")) TextButton(onClick = { r.run { Repo.managerShareUnlock(sid, s.optString("token")); tick++ } }) { Text("Unlock") }
                        if (!allView && s.optString("url").isNotBlank()) TextButton(onClick = { copyText(ctx, s.optString("url")) }) { Text("Copy") }
                        TextButton(onClick = {
                            confirm.ask("Remove the link to /${s.optString("path")}? It stops working at once.") {
                                r.run {
                                    if (allView) Repo.managerShareRevoke(sid, s.optString("token")) else Repo.shareRevoke(sid, s.optString("token"))
                                    tick++
                                }
                            }
                        }) { Text("Remove", color = Bad) }
                    }
                },
            )
        }
        r.error?.let { ErrorFix(it) }
    }
}

private fun humanBytes(n: Long): String = when {
    n >= 1L shl 30 -> "%.1f GB".format(n / (1L shl 30).toDouble())
    n >= 1L shl 20 -> "%.1f MB".format(n / (1L shl 20).toDouble())
    n >= 1L shl 10 -> "%.0f KB".format(n / 1024.0)
    else -> "$n B"
}

private fun copyText(ctx: Context, text: String) {
    (ctx.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager).setPrimaryClip(ClipData.newPlainText("Share link", text))
}

private fun shareText(ctx: Context, text: String) {
    val send = Intent(Intent.ACTION_SEND).setType("text/plain").putExtra(Intent.EXTRA_TEXT, text)
    ctx.startActivity(Intent.createChooser(send, "Send link").addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
}
