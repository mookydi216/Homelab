@file:OptIn(ExperimentalMaterial3Api::class)

package dev.homelab.phone

import androidx.compose.ui.text.style.TextOverflow
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.lazy.items
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.MoreVert
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.ListItem
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import androidx.navigation.NavHostController
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONObject

private fun JSONObject?.arr(key: String): List<JSONObject> =
    this?.optJSONArray(key)?.let { a -> (0 until a.length()).map { a.getJSONObject(it) } } ?: emptyList()

// ---------------------------------------------------------------------------- profile login

@Composable
fun ProfileLoginScreen(id: String, nav: NavHostController) {
    val r = rememberRunner()
    var name by remember { mutableStateOf(Repo.profileName[id] ?: "") }
    var pw by remember { mutableStateOf("") }
    Scaffold(topBar = {
        HlBackHeader("Sign in", { nav.popBackStack() }, kicker = "Cloud // Profile")
    }) { pad ->
        Column(Modifier.padding(pad).padding(16.dp).fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(12.dp)) {
            Text("Your password never leaves this phone (challenge-response). The app remembers this login, sealed in the phone's secure store, until you sign out.", style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant)
            Text("Use an account that exists on the server: one a manager made for you, or the owner account (named like the web sign-in username). " +
                "If \u201cwrong profile or password\u201d keeps coming back, the account may not exist yet: a manager can add it under Server \u203a People and devices \u203a Accounts, or save the web password again under Server \u203a Passwords to create the owner account.",
                style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            OutlinedTextField(name, { name = it }, label = { Text("Account name") }, singleLine = true, modifier = Modifier.fillMaxWidth())
            OutlinedTextField(pw, { pw = it }, label = { Text("Password") }, singleLine = true,
                visualTransformation = PasswordVisualTransformation(), modifier = Modifier.fillMaxWidth())
            Button(onClick = {
                r.run {
                    Repo.profileLogin(id, name.trim(), pw)
                    nav.popBackStack()  // back to Cloud, which reacts to the new session
                    // review 2 #16: a new account's first sign-in shows the three-card welcome once
                    if (!Welcome.seen(id, name.trim())) nav.navigate("welcome/" + android.net.Uri.encode(id))
                }
            }, enabled = !r.busy && name.isNotBlank() && pw.isNotBlank(), modifier = Modifier.fillMaxWidth()) {
                Text(if (r.busy) "Signing in…" else "Sign in")
            }
            r.error?.let { ErrorFix(it) }
            androidx.compose.material3.TextButton(onClick = { nav.navigate("askaccount/" + android.net.Uri.encode(id)) }) {
                Text("No account yet? Ask for one")
            }
        }
    }
}

// ---------------------------------------------------------------------------- cloud file manager

@Composable
fun CloudScreen(id: String, nav: NavHostController) {
    // 2026-11-22: one "Cloud folders" tile. With more than one paired server the screen itself switches
    // between servers, so the old "All clouds" tile is no longer needed.
    val servers by Repo.servers.collectAsState()
    var active by remember(id) { mutableStateOf(id) }
    var allServers by remember(id) { mutableStateOf(false) }
    var isManager by remember(id) { mutableStateOf(ManagerCache.get(id)) }
    androidx.compose.runtime.LaunchedEffect(id) {
        runCatching { isManager = Repo.managerState(id)?.optBoolean("is_manager") == true }
    }
    Scaffold(topBar = {
        HlBackHeader("Files", { nav.popBackStack() }, kicker = "Cloud // Files")
    }) { pad ->
        Column(Modifier.padding(pad).fillMaxSize()) {
            if (servers.size > 1) {
                Row(Modifier.fillMaxWidth().sideScroll().padding(horizontal = 12.dp, vertical = 4.dp),
                    horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = androidx.compose.ui.Alignment.CenterVertically) {
                    HlChip("All servers", allServers) { allServers = !allServers }
                    if (!allServers) servers.forEach { srv -> HlChip(srv.name, active == srv.id) { active = srv.id } }
                }
            }
            if (allServers && servers.size > 1) {
                LazyColumn(Modifier.weight(1f).fillMaxWidth()) {
                    itemsSafe(servers, key = { it.id }) { srv ->
                        ListRow(srv.name, if (srv.id == active) "Selected server" else "Open this server's cloud",
                            onClick = { active = srv.id; allServers = false })
                    }
                    if (isManager) item {
                        ListRow("All accounts on ${Repo.server(active)?.name ?: "this server"}", "Manager's read-only view",
                            onClick = { nav.navigate("allclouds/" + android.net.Uri.encode(active)) })
                    }
                }
            } else CloudPanel(active, nav, Modifier.weight(1f))
        }
    }
}

/** The cloud file manager body — used both as the server's Cloud tab and the stand-alone screen. */
@Composable
fun CloudPanel(id: String, nav: NavHostController, modifier: Modifier = Modifier) {
    val ctx = LocalContext.current
    val r = rememberRunner()
    val confirm = rememberConfirm()
    var path by remember { mutableStateOf("") }
    var entries by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var used by remember { mutableStateOf(0L) }
    var quota by remember { mutableStateOf(0L) }
    var tick by remember { mutableIntStateOf(0) }
    var mkdirOpen by remember { mutableStateOf(false) }
    var trashOpen by remember { mutableStateOf(false) }
    var sharing by remember { mutableStateOf<Pair<String, Boolean>?>(null) } // path, is a folder
    var granting by remember { mutableStateOf<String?>(null) }   // folder being shared with another account (2.84)
    var makingAlbum by remember { mutableStateOf<String?>(null) }

    var isManager by remember { mutableStateOf(false) }

    val sessions by Repo.sessionFlow.collectAsState()
    val loggedIn = sessions[id] != null

    androidx.compose.runtime.LaunchedEffect(id) {
        Repo.ensureSession(id)  // remembered login: no sign-in screen after the app was closed
        runCatching { isManager = Repo.managerState(id)?.optBoolean("is_manager") == true }
    }
    androidx.compose.runtime.LaunchedEffect(id, path, tick, loggedIn) {
        r.run {
            val d = if (loggedIn) Repo.cloudList(id, path) else null
            if (d != null) { entries = d.arr("entries"); used = d.optLong("used"); quota = d.optLong("quota") }
        }
    }

    val upload = rememberLauncherForActivityResult(ActivityResultContracts.GetContent()) { uri ->
        uri ?: return@rememberLauncherForActivityResult
        r.run {
            val bytes = withContext(Dispatchers.IO) { ctx.contentResolver.openInputStream(uri)?.use { it.readBytes() } } ?: return@run
            Repo.cloudWrite(id, (if (path.isBlank()) "" else "$path/") + queryName(ctx, uri), bytes)
            tick++
        }
    }
    var downloadBytes by remember { mutableStateOf<ByteArray?>(null) }
    val download = rememberLauncherForActivityResult(ActivityResultContracts.CreateDocument("application/octet-stream")) { uri ->
        val data = downloadBytes; downloadBytes = null
        if (uri != null && data != null) r.run { withContext(Dispatchers.IO) { ctx.contentResolver.openOutputStream(uri)?.use { it.write(data) } } }
    }

    run {
        Column(modifier.fillMaxSize()) {
            // header: whose cloud, Up, Trash
            androidx.compose.material3.Surface(tonalElevation = 2.dp, modifier = Modifier.fillMaxWidth()) {
                Row(Modifier.padding(horizontal = 8.dp, vertical = 4.dp), verticalAlignment = androidx.compose.ui.Alignment.CenterVertically) {
                    if (path.isNotBlank()) IconButton(onClick = { path = path.substringBeforeLast('/', "") }) {
                        Icon(Icons.AutoMirrored.Filled.ArrowBack, "Up")
                    }
                    Column(Modifier.weight(1f).padding(start = 8.dp)) {
                        IconText("☁ " + (Repo.profileName[id] ?: "My cloud"), fontWeight = FontWeight.SemiBold, maxLines = 1, overflow = TextOverflow.Ellipsis)
                        if (loggedIn) Text("/$path", style = MaterialTheme.typography.labelSmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant, maxLines = 1, overflow = TextOverflow.Ellipsis)
                    }
                    if (loggedIn) TextButton(onClick = { trashOpen = true }) { Text("Trash") }
                }
            }
            if (!loggedIn) {
                Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                    Text("Sign in to an account to use its private cloud.")
                    Button(onClick = { nav.navigate("profile/" + android.net.Uri.encode(id)) }) { Text("Sign in") }
                    if (isManager) {
                        OutlinedButton(onClick = { nav.navigate("accounts/" + android.net.Uri.encode(id)) }) { Text("Create or manage accounts") }
                        Text("No account yet? Make one here (name, password, storage limit), then sign in. " +
                            "As the manager you can also browse everyone's cloud from Files › Cloud folders › All servers.",
                            style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    }
                    r.error?.let { ErrorFix(it) }
                }
                return@Column
            }
            Row(Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 4.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                androidx.compose.foundation.layout.Spacer(Modifier.weight(1f))
                Text((if (quota > 0) "${used / 1_000_000}/${quota / 1_000_000} MB" else "${used / 1_000_000} MB"),
                    style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
            Row(Modifier.fillMaxWidth().sideScroll().padding(horizontal = 12.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                OutlinedButton(onClick = { upload.launch("*/*") }, enabled = !r.busy) { Text("Upload") }
                OutlinedButton(onClick = { mkdirOpen = true }, enabled = !r.busy) { Text("New folder") }
                OutlinedButton(onClick = { nav.navigate("gallery/" + android.net.Uri.encode(id)) }) { Text("Gallery") }
                OutlinedButton(onClick = { nav.navigate("sync/" + android.net.Uri.encode(id)) }) { Text("Auto-sync") }
                OutlinedButton(onClick = { nav.navigate("shares/" + android.net.Uri.encode(id)) }) { Text("Links") }
            }
            r.error?.let { Text(it, color = Bad, style = MaterialTheme.typography.bodySmall, modifier = Modifier.padding(8.dp)) }
            LazyColumn(Modifier.fillMaxSize()) {
                itemsSafe(entries, key = { it.optString("name") }) { e ->
                    val isDir = e.optBoolean("dir")
                    val rel = (if (path.isBlank()) "" else "$path/") + e.optString("name")
                    var menu by remember { mutableStateOf(false) }
                    GlassListItem(
                        headlineContent = { Text(e.optString("name"), maxLines = 1, overflow = TextOverflow.Ellipsis) },
                        supportingContent = { Text(if (isDir) "folder" else "${e.optLong("size") / 1000} KB") },
                        leadingContent = { IconText(if (isDir) "📁" else "📄") },
                        trailingContent = {
                            IconButton(onClick = { menu = true }) { Icon(Icons.Filled.MoreVert, "More") }
                            DropdownMenu(menu, { menu = false }) {
                                if (!isDir) DropdownMenuItem(text = { Text("Download") }, onClick = {
                                    menu = false
                                    r.run {
                                        downloadBytes = Repo.cloudRead(id, rel)
                                        download.launch(e.optString("name"))
                                    }
                                })
                                DropdownMenuItem(text = { Text("Share link…") }, onClick = {
                                    menu = false; sharing = rel to isDir
                                })
                                if (isDir && !rel.startsWith("Shared with me")) DropdownMenuItem(text = { Text("Share with an account…") }, onClick = {
                                    menu = false; granting = rel
                                })
                                if (isDir) DropdownMenuItem(text = { Text("Make album…") }, onClick = {
                                    menu = false; makingAlbum = rel
                                })
                                DropdownMenuItem(text = { Text("Delete (keeps a copy)") }, onClick = {
                                    menu = false; r.run { Repo.cloudDelete(id, rel); tick++ }
                                })
                            }
                        },
                        modifier = Modifier.clickable { if (isDir) path = rel },
                    )
                }
            }
        }
    }

    sharing?.let { (p, dir) -> ShareDialog(id, p, dir) { sharing = null } }
    granting?.let { p -> AccountShareDialog(id, p) { granting = null } }
    makingAlbum?.let { p ->
        MakeAlbumDialog(id, p) { aid ->
            makingAlbum = null
            if (aid != null) nav.navigate("album/" + android.net.Uri.encode(id) + "/" + aid)
        }
    }
    if (mkdirOpen) {
        var folder by remember { mutableStateOf("") }
        AlertDialog(
            onDismissRequest = { mkdirOpen = false },
            title = { Text("New folder") },
            text = { OutlinedTextField(folder, { folder = it }, singleLine = true, label = { Text("Name") }) },
            confirmButton = { TextButton(onClick = {
                mkdirOpen = false
                r.run { Repo.cloudMkdir(id, (if (path.isBlank()) "" else "$path/") + folder.trim()); tick++ }
            }) { Text("Create") } },
            dismissButton = { TextButton(onClick = { mkdirOpen = false }) { Text("Cancel") } },
        )
    }
    if (trashOpen) {
        var items by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
        var held by remember { mutableStateOf(0L) }
        androidx.compose.runtime.LaunchedEffect(trashOpen) {
            if (trashOpen) r.run { val t = Repo.cloudTrash(id); items = t.arr("trash"); held = t?.optLong("bytes") ?: 0 }
        }
        AlertDialog(
            onDismissRequest = { trashOpen = false },
            title = { Text("Trash — restore a deleted item") },
            text = {
                Column(Modifier.heightIn(max = 420.dp).verticalScroll(rememberScrollState())) {
                    if (items.isEmpty()) Text("Nothing in the trash.")
                    items.forEach { t ->
                        TextButton(onClick = {
                            trashOpen = false; r.run { Repo.cloudRestore(id, t.optString("token")); tick++ }
                        }) { Text("Restore ${t.optString("token").substringAfter('_')}") }
                    }
                }
            },
            confirmButton = { TextButton(onClick = { trashOpen = false }) { Text("Close") } },
            dismissButton = {
                if (items.isNotEmpty()) TextButton(onClick = {
                    confirm.ask("Delete everything in the trash for good? It frees ${size(held)}.") {
                        trashOpen = false
                        r.run { Repo.cloudTrashEmpty(id); tick++ }
                    }
                }) { Text("Empty trash", color = Bad) }
            },
        )
    }
}

private fun queryName(ctx: android.content.Context, uri: android.net.Uri): String {
    var name = "upload.bin"
    runCatching {
        ctx.contentResolver.query(uri, null, null, null, null)?.use { cr ->
            val i = cr.getColumnIndex(android.provider.OpenableColumns.DISPLAY_NAME)
            if (i >= 0 && cr.moveToFirst()) name = cr.getString(i) ?: name
        }
    }
    return name
}

/** Share one of your folders with another account on this server (2.84): read-only or read & write.
 * They see it in their cloud under "Shared with me"; only you can change or stop it. */
@androidx.compose.runtime.Composable
private fun AccountShareDialog(id: String, path: String, done: () -> Unit) {
    val r = rememberRunner()
    var accounts by remember { mutableStateOf<List<String>>(emptyList()) }
    var to by remember { mutableStateOf("") }
    var result by remember { mutableStateOf<String?>(null) }
    androidx.compose.runtime.LaunchedEffect(Unit) {
        r.run {
            val g = Repo.cloudGrants(id)
            val a = g?.optJSONArray("accounts")
            accounts = (0 until (a?.length() ?: 0)).map { a!!.optString(it) }
            to = accounts.firstOrNull().orEmpty()
        }
    }
    fun go(mode: String) = r.run {
        Repo.cloudGrant(id, path, to, mode)
        result = "\"${path.substringAfterLast('/')}\" shared with $to (" + (if (mode == "rw") "read & write" else "read-only") + ")"
    }
    AlertDialog(
        onDismissRequest = done,
        title = { Text(if (result == null) "Share with an account" else "Shared") },
        text = {
            Column {
                when {
                    result != null -> Text(result!!)
                    accounts.isEmpty() && r.error == null -> Text(if (r.busy) "Loading accounts…" else "There are no other accounts on this server.")
                    else -> {
                        Text("“/$path” appears in their cloud under Shared with me.")
                        accounts.forEach { a ->
                            TextButton(onClick = { to = a }) { Text(if (to == a) "● $a" else a) }
                        }
                    }
                }
                r.error?.let { Text(it, color = Bad) }
            }
        },
        confirmButton = {
            if (result == null && accounts.isNotEmpty()) Row {
                TextButton(onClick = { go("r") }, enabled = !r.busy) { Text("Read-only") }
                TextButton(onClick = { go("rw") }, enabled = !r.busy) { Text("Read & write") }
            }
        },
        dismissButton = { TextButton(onClick = done) { Text(if (result == null) "Cancel" else "Close") } },
    )
}
