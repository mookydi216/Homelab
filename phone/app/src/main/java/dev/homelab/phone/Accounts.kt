@file:OptIn(ExperimentalMaterial3Api::class)

package dev.homelab.phone

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Checkbox
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import kotlinx.coroutines.launch
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import org.json.JSONObject

/** One account (profile) as the server lists it. */
private data class Account(val name: String, val perms: List<String>, val quota: Long, val used: Long, val trash: Long = 0,
                           val mediaOff: List<String> = emptyList(), val musicFolders: List<String> = emptyList()) {
    companion object {
        fun parse(o: JSONObject) = Account(o.optString("name"), o.optJSONArray("perms").strings(),
            o.optLong("quota"), o.optLong("used"), o.optLong("trash"),
            o.optJSONObject("media")?.optJSONArray("off").strings(), o.optJSONObject("media")?.optJSONArray("music_folders").strings())
    }
}

// What each permission does (the server sends its own wording too; this is the fallback).
private val PERM_INFO = linkedMapOf(
    "view" to "See the module tiles shared with this account",
    "cloud" to "Private cloud: files, upload, trash, auto-sync from the phone",
    "media" to "Gallery: photos and videos, editor, convert, stack",
    "actions" to "Press the buttons on shared module tiles",
)
private val PRESETS = linkedMapOf(
    "Cloud + photos" to listOf("view", "cloud", "media"),
    "Family" to listOf("view", "cloud", "media", "actions"),
    "Viewer" to listOf("view"),
)
private const val GB = 1L shl 30
private val LIMITS = listOf(0L to "Unlimited", 5 * GB to "5 GB", 20 * GB to "20 GB", 50 * GB to "50 GB",
    100 * GB to "100 GB", 500 * GB to "500 GB")

/** "1.5 GB", "20 GB", "340 MB" (in the phone's own number format; whole gigabytes without ",0"). */
internal fun size(b: Long): String = when {
    b <= 0 -> "0 MB"
    b >= GB && b % GB == 0L -> "${b / GB} GB"
    b >= GB -> String.format(java.util.Locale.getDefault(), "%.1f GB", b / GB.toDouble())
    else -> "${b shr 20} MB"
}

private fun limitLabel(q: Long) = if (q <= 0) "unlimited" else size(q)

/**
 * Accounts: create, change and delete the accounts on the server — each has a password, what it may
 * use (cloud, photos…), and how much space its private cloud may take. Manager devices only.
 */
@Composable
fun AccountsScreen(id: String, nav: NavHostController) {
    val r = rememberRunner()
    val confirm = rememberConfirm()
    var accounts by remember { mutableStateOf<List<Account>?>(null) }
    var info by remember { mutableStateOf<Map<String, String>>(PERM_INFO) }
    var tick by remember { mutableIntStateOf(0) }
    var creating by remember { mutableStateOf(false) }
    var editing by remember { mutableStateOf<Account?>(null) }
    var note by remember { mutableStateOf<String?>(null) }
    var storing by remember { mutableStateOf<Account?>(null) }
    LaunchedEffect(id, tick) {
        r.run {
            val d = Repo.managerProfiles(id)
            accounts = d?.optJSONArray("profiles").objects().map(Account::parse)
            d?.optJSONObject("permission_info")?.let { o -> info = PERM_INFO + o.keys().asSequence().associateWith { o.optString(it) } }
        }
    }

    Scaffold(topBar = { HlBackHeader("Accounts", { nav.popBackStack() }, kicker = "Server // Manager") }) { pad ->
        Column(Modifier.padding(pad).fillMaxSize().verticalScroll(rememberScrollState()).padding(horizontal = 16.dp)
            .padding(bottom = 16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Lbl("Each account has its own password, private cloud and photo library. Sign in to one in Cloud → Sign in.")
            HlButton("+ New account", Modifier.fillMaxWidth(), fill = true) { creating = true }
            note?.let { Text(it, color = Good, fontSize = 13.sp) }
            AccountRequests(id) { tick++ }   // review 2 #16
            ManagerAccountPicker(id, accounts?.map { it.name }.orEmpty())
            r.error?.let { ErrorFix(it, 13.sp) }
            val list = accounts
            when {
                list == null -> if (r.busy) SkeletonRows(4) else Lbl("")
                list.isEmpty() -> Lbl("No accounts yet — make the first one above.")
            }
            list?.forEach { a ->
                Panel(onClick = { editing = a }) {
                    PanelHead(a.name, if (Repo.profileName[id] == a.name) "signed in here" else null, Good, small = true)
                    Lbl(a.perms.joinToString(" · ").ifBlank { "no permissions" }, mono = true)
                    val pct = if (a.quota > 0) (a.used * 100 / a.quota).toInt() else 0
                    Lbl("${size(a.used)} used of ${limitLabel(a.quota)}" + if (a.trash > 0) " · ${size(a.trash)} in the trash" else "")
                    if (a.quota > 0) HlProgress(pct / 100f)
                    // 2026-11-22: what this account may watch and hear. Off = the tab is hidden for them and the server refuses it.
                    if ("stream" in a.perms) {
                        Lbl("Watch & listen (tap to switch)")
                        Row(Modifier.sideScroll(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                            listOf("movies" to "Films", "series" to "Series", "anime" to "Anime", "music" to "Music", "youtube" to "YouTube").forEach { (k, label) ->
                                HlChip((if (k in a.mediaOff) "✕ " else "✓ ") + label, k !in a.mediaOff) {
                                    r.run {
                                        val off = if (k in a.mediaOff) a.mediaOff - k else a.mediaOff + k
                                        Repo.profileMedia(id, a.name, JSONObject().put("off", org.json.JSONArray(off)))
                                        tick++
                                    }
                                }
                            }
                        }
                        var folders by remember(a.name, a.musicFolders) { mutableStateOf(a.musicFolders.joinToString(", ")) }
                        androidx.compose.material3.OutlinedTextField(folders, { folders = it }, singleLine = true,
                            label = { Text("Music folders (empty = all music)") }, modifier = Modifier.fillMaxWidth())
                        if (folders != a.musicFolders.joinToString(", ")) HlButton("Save music folders", small = true) {
                            r.run {
                                Repo.profileMedia(id, a.name, JSONObject().put("music_folders",
                                    org.json.JSONArray(folders.split(",").map { it.trim() }.filter { it.isNotEmpty() })))
                                note = "Saved ${a.name}'s music folders"; tick++
                            }
                        }
                    } else Lbl("No films, series or music (the Stream switch is off)")
                    HlButton("Where files are kept") { storing = a }
                    if (a.trash > 0) HlButton("Empty trash") {
                        confirm.ask("Delete everything in ${a.name}'s trash for good? It frees ${size(a.trash)}.") {
                            r.run {
                                val freed = Repo.profileTrashEmpty(id, a.name)?.optLong("freed") ?: 0
                                note = "Freed ${size(freed)} in ${a.name}'s cloud"; tick++
                            }
                        }
                    }
                }
            }
        }
    }

    storing?.let { a -> StorageDialog(id, a.name, onDismiss = { storing = null; tick++ }, onDone = { note = it }) }
    if (creating) AccountDialog(null, info, onDismiss = { creating = false }) { name, pw, perms, quota ->
        r.run {
            Repo.profileCreate(id, name, pw, perms, quota)
            creating = false
            tick++
            confirm.ask("Account “$name” is ready. Sign in to it on this phone now?") {
                r.run { Repo.profileLogin(id, name, pw); note = "Signed in as $name — open Cloud to use it."; tick++ }
            }
        }
    }
    editing?.let { a ->
        AccountDialog(a, info, onDismiss = { editing = null }, onDelete = { files ->
            confirm.ask(if (files) "Delete “${a.name}” AND all its cloud files? This can't be undone."
                        else "Delete the account “${a.name}”? Its files stay on the PC.") {
                r.run {
                    Repo.profileRemove(id, a.name, files)
                    if (Repo.profileName[id] == a.name) Repo.profileLogout(id)
                    editing = null; note = "Deleted ${a.name}"; tick++
                }
            }
        }) { _, pw, perms, quota ->
            r.run {
                if (perms != a.perms) Repo.profilePerms(id, a.name, perms)
                if (quota != a.quota) Repo.profileQuota(id, a.name, quota)
                if (pw.isNotEmpty()) Repo.profilePassword(id, a.name, pw)
                editing = null; note = "Saved ${a.name}"; tick++
            }
        }
    }
}

/** New account (`existing` == null) or change one: name, password, what it may use, storage limit. */
@Composable
private fun AccountDialog(
    existing: Account?,
    info: Map<String, String>,
    onDismiss: () -> Unit,
    onDelete: ((files: Boolean) -> Unit)? = null,
    onSave: (name: String, password: String, perms: List<String>, quota: Long) -> Unit,
) {
    var name by remember { mutableStateOf(existing?.name ?: "") }
    var pw by remember { mutableStateOf("") }
    var pw2 by remember { mutableStateOf("") }
    var perms by remember { mutableStateOf(existing?.perms ?: PRESETS.getValue("Cloud + photos")) }
    var quota by remember { mutableStateOf(existing?.quota ?: 0L) }
    var customGb by remember { mutableStateOf(if (LIMITS.none { it.first == quota }) "${quota / GB}" else "") }
    var deleteFiles by remember { mutableStateOf(false) }
    val nameOk = Regex("^[A-Za-z0-9][A-Za-z0-9 ._-]{0,31}$").matches(name.trim())
    val pwOk = if (existing == null) pw.isNotEmpty() && pw == pw2 else pw == pw2
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(existing?.let { "Account “${it.name}”" } ?: "New account") },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                if (existing == null) {
                    OutlinedTextField(name, { name = it }, label = { Text("Name") }, singleLine = true,
                        isError = name.isNotBlank() && !nameOk, modifier = Modifier.fillMaxWidth())
                    if (name.isNotBlank() && !nameOk) Lbl("Letters, digits, spaces, . - _ (up to 32)", Bad)
                }
                OutlinedTextField(pw, { pw = it }, label = { Text(if (existing == null) "Password" else "New password (optional)") },
                    singleLine = true, visualTransformation = PasswordVisualTransformation(),
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password), modifier = Modifier.fillMaxWidth())
                if (pw.isNotEmpty()) OutlinedTextField(pw2, { pw2 = it }, label = { Text("Repeat password") }, singleLine = true,
                    isError = pw2.isNotEmpty() && pw != pw2, visualTransformation = PasswordVisualTransformation(),
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password), modifier = Modifier.fillMaxWidth())

                GroupLbl("May use")
                ChipRow {
                    PRESETS.forEach { (label, set) -> HlChip(label, perms.toSet() == set.toSet()) { perms = set } }
                }
                (info.keys + perms).distinct().forEach { p ->
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Checkbox(p in perms, { on -> perms = if (on) (perms + p).distinct() else perms - p })
                        Column {
                            Text(p, fontSize = 14.sp)
                            info[p]?.let { Lbl(it) }
                        }
                    }
                }

                GroupLbl("Cloud storage limit")
                ChipRow {
                    LIMITS.forEach { (b, label) -> HlChip(label, quota == b && customGb.isBlank()) { quota = b; customGb = "" } }
                }
                OutlinedTextField(customGb, { t ->
                    customGb = t.filter { it.isDigit() }.take(6)
                    customGb.toLongOrNull()?.let { quota = it * GB }
                }, label = { Text("Other limit (GB)") }, singleLine = true,
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number), modifier = Modifier.fillMaxWidth())
                existing?.let { Lbl("Using ${size(it.used)} now.") }

                if (onDelete != null) {
                    GroupLbl("Delete")
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Checkbox(deleteFiles, { deleteFiles = it })
                        Text("Also delete its cloud files", fontSize = 13.sp)
                    }
                    HlButton("Delete account", color = Bad) { onDelete(deleteFiles) }
                }
            }
        },
        confirmButton = {
            TextButton(enabled = (existing != null || nameOk) && pwOk, onClick = { onSave(name.trim(), pw, perms, quota) }) {
                Text(if (existing == null) "Create" else "Save")
            }
        },
        dismissButton = { TextButton(onClick = onDismiss) { Text("Cancel") } },
    )
}


/** Manager account (owner request 2026-11-23): the account this manager phone acts as - its photos, cloud, notes and
 *  reading places - with no sign-in. The phone keeps its manager rights. */
@Composable
private fun ManagerAccountPicker(id: String, names: List<String>) {
    if (names.isEmpty()) return
    val scope = androidx.compose.runtime.rememberCoroutineScope()
    var current by remember { mutableStateOf<String?>(null) }
    var msg by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(id) { current = runCatching { Repo.managerAccount(id)?.optString("name") }.getOrNull().orEmpty() }
    Panel {
        PanelHead("Manager account", current?.ifBlank { "none" } ?: "…", Good, small = true)
        Lbl("The manager phone (and the mini apps on it) use this account's photos, cloud files, notes and reading places, " +
            "with no password. The phone stays the manager.")
        Row(Modifier.sideScroll(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            (listOf("") + names).forEach { n ->
                HlChip(n.ifBlank { "None" }, (current ?: "") == n) {
                    scope.launch {
                        msg = runCatching { Repo.setManagerAccount(id, n); current = n
                            if (n.isBlank()) "The manager phone uses its own data again" else "This phone now uses $n's data" }
                            .getOrElse { friendlyError(it) }
                    }
                }
            }
        }
        msg?.let { Text(it, color = Good, fontSize = 12.sp) }
    }
}
