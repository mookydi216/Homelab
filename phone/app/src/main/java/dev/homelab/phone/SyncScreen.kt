@file:OptIn(ExperimentalMaterial3Api::class)

package dev.homelab.phone

import android.Manifest
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.provider.DocumentsContract
import android.provider.MediaStore
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.IntentSenderRequest
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.ListItem
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Switch
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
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
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.height
import androidx.navigation.NavHostController
import java.text.DateFormat
import java.util.Date

@Composable
private fun Note(text: String) =
    Text(text, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)

@Composable
private fun Toggle(title: String, sub: String?, on: Boolean, change: (Boolean) -> Unit) = GlassListItem(
    headlineContent = { Text(title) },
    supportingContent = sub?.let { { Text(it) } },
    trailingContent = { Switch(on, change) },
)

/** Auto-sync: back up the camera (and picked folders) to this profile's cloud, in the background. */
@Composable
fun SyncScreen(id: String, nav: NavHostController, hub: Boolean = false) {
    val ctx = LocalContext.current
    val r = rememberRunner()
    val confirm = rememberConfirm()
    var tick by remember { mutableIntStateOf(0) }
    val sessions by Repo.sessionFlow.collectAsState()
    val statuses by SyncStore.status.collectAsState()
    val key = remember(tick) { SyncStore.key(ctx, id) }
    val profile = remember(tick) { SyncStore.profile(ctx, id) }
    var s by remember { mutableStateOf(SyncStore.settings(ctx, id)) }
    var hasMedia by remember { mutableStateOf(SyncSources.hasMediaPermission(ctx)) }

    fun save(n: SyncSettings) {
        s = n; SyncStore.save(ctx, id, n); SyncWorker.schedule(ctx)
    }

    val mediaPerm = rememberLauncherForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) {
        hasMedia = SyncSources.hasMediaPermission(ctx)
    }
    fun askMedia() = mediaPerm.launch(buildList {
        if (Build.VERSION.SDK_INT >= 33) { add(Manifest.permission.READ_MEDIA_IMAGES); add(Manifest.permission.READ_MEDIA_VIDEO) }
        else add(Manifest.permission.READ_EXTERNAL_STORAGE)
        add(Manifest.permission.ACCESS_MEDIA_LOCATION)   // keep the photo's GPS tag in the backup
        if (Build.VERSION.SDK_INT >= 33) add(Manifest.permission.POST_NOTIFICATIONS)
    }.toTypedArray())

    val pickFolder = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocumentTree()) { uri ->
        uri ?: return@rememberLauncherForActivityResult
        ctx.contentResolver.takePersistableUriPermission(uri,
            Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_GRANT_WRITE_URI_PERMISSION)
        val name = DocumentsContract.getTreeDocumentId(uri).substringAfterLast(':').substringAfterLast('/').ifBlank { "Folder" }
        if (s.folders.none { it.uri == uri.toString() }) save(s.copy(folders = s.folders + SyncFolder(uri.toString(), name)))
    }

    val pickCard = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocumentTree()) { uri ->
        uri ?: return@rememberLauncherForActivityResult
        runCatching { ctx.contentResolver.takePersistableUriPermission(uri, Intent.FLAG_GRANT_READ_URI_PERMISSION) }
        SyncWorker.ingest(ctx, id, uri)
    }

    // Camera items can only be deleted with Android's own one-tap confirmation.
    var pendingDelete by remember { mutableStateOf<List<Uri>>(emptyList()) }
    val deleteReq = rememberLauncherForActivityResult(ActivityResultContracts.StartIntentSenderForResult()) { res ->
        if (res.resultCode == android.app.Activity.RESULT_OK) SyncEngine.forget(ctx, id, pendingDelete)
        pendingDelete = emptyList(); tick++
    }

    val servers by Repo.servers.collectAsState()
    val server = servers.firstOrNull { it.id == id }
    val st = statuses[id]
    Column(Modifier.fillMaxSize()) {
        if (hub) HlHeader("Cloud // Supply line", if (key == null) "Cloud" else "Auto-sync")
        else HlBackHeader("Auto-sync", { nav.popBackStack() }, kicker = "Cloud // Supply line")
        if (hub) ServerPicker(servers, server)
        Column(Modifier.weight(1f).verticalScroll(rememberScrollState()).padding(horizontal = 16.dp).padding(bottom = 16.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp)) {

            // ---- your files, whatever the sync state
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                QuickTile(Ico.FOLDER, "Files", Modifier.weight(1f)) { nav.navigate("cloud/" + Uri.encode(id)) }
                QuickTile(Ico.PHOTO, "Gallery", Modifier.weight(1f)) { nav.navigate("gallery/" + Uri.encode(id)) }
                QuickTile(Ico.SYNC, if (sessions[id] == null) "Sign in" else "Profile", Modifier.weight(1f)) { nav.navigate("profile/" + Uri.encode(id)) }
            }
            var isManager by remember(id) { mutableStateOf(ManagerCache.get(id)) }
            androidx.compose.runtime.LaunchedEffect(id) { runCatching { isManager = Repo.managerState(id)?.optBoolean("is_manager") == true } }
            var storing by remember { mutableStateOf(false) }
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                QuickTile(Ico.PHOTO, "Photo tools", Modifier.weight(1f)) { nav.navigate("gallery/" + Uri.encode(id) + "?select=1") }
                if (isManager) QuickTile(Ico.COMMAND, "Accounts", Modifier.weight(1f)) { nav.navigate("accounts/" + Uri.encode(id)) }
                else Spacer(Modifier.weight(1f))
                if (isManager && profile != null) QuickTile(Ico.FOLDER, "Where files go", Modifier.weight(1f)) { storing = true }
                else Spacer(Modifier.weight(1f))
            }
            if (storing && profile != null) StorageDialog(id, profile, onDismiss = { storing = false; tick++ }, onDone = {})

            // ---- step 1: bind this phone to a profile
            if (key == null) {
                Panel {
                    PanelHead("Auto-sync", "Off", ThemeState.palette.mute, small = true)
                    Text("Back up this phone's photos and folders to your profile's cloud, automatically.", fontSize = 13.sp)
                    Spacer(Modifier.height(4.dp))
                    Note("This phone gets its own sync key, so it can upload in the background without your password. " +
                        "You can revoke it here or from any device.")
                    Spacer(Modifier.height(10.dp))
                    if (sessions[id] == null) {
                        HlButton("Sign in to a profile first", fill = true) { nav.navigate("profile/" + Uri.encode(id)) }
                    } else {
                        HlButton(if (r.busy) "Setting up…" else "Set up sync for ${Repo.profileName[id]}", fill = true, enabled = !r.busy) {
                            r.run { Repo.syncBind(id); tick++ }
                        }
                    }
                }
                r.error?.let { ErrorFix(it) }
                return@Column
            }

            // ---- status: → ☁ PROFILE   [UPLOADING]
            Panel {
                PanelHead("→ ☁ ${profile ?: "profile"}",
                    when { st?.running == true -> "Uploading"; !s.enabled -> "Paused"; else -> "Idle" },
                    when { st?.running == true -> ThemeState.palette.acc2; !s.enabled -> Warn; else -> Good }, small = true)
                if (st?.running == true) {
                    Mono("${st.done + 1} / ${st.total} · ${st.current}", 12.sp)
                    HlProgress(if (st.total > 0) st.done.toFloat() / st.total else 0f)
                } else {
                    val last = SyncStore.lastRun(ctx, id)
                    Mono(if (last == 0L) "Never run yet" else
                        "Last run " + DateFormat.getDateTimeInstance(DateFormat.SHORT, DateFormat.SHORT).format(Date(last)), 12.sp)
                    SyncStore.lastResult(ctx, id).takeIf { it.isNotBlank() }?.let { Note(it) }
                }
                Spacer(Modifier.height(10.dp))
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    HlButton("Sync now", Modifier.weight(1f), fill = true, enabled = st?.running != true) { SyncWorker.now(ctx, id, manual = true) }
                    HlButton(if (s.enabled) "Pause" else "Resume", Modifier.weight(1f)) { save(s.copy(enabled = !s.enabled)) }
                }
                Spacer(Modifier.height(8.dp))
                HlButton("Import from camera card…", Modifier.fillMaxWidth(), enabled = st?.running != true) { pickCard.launch(null) }
                Note("Plug in a card reader (or pick the phone's SD card) and choose its folder. Only photos and videos that are new go to Imports/<card name>/ (same folders as on the card); what's already on the server is skipped. Nothing on the card is ever deleted or changed.")
            }

            // ---- sources
            GroupLbl("Sources")
            if (!hasMedia && (s.camera || s.screenshots)) {
                AlertStrip("⚠ Permission", "Photo access is needed to back up the camera.", Warn, action = "Allow") { askMedia() }
            }
            Column {
                SwitchRow("Camera", "DCIM/Camera · internal + SD", s.camera) { save(s.copy(camera = it)) }
                SwitchRow("Screenshots", null, s.screenshots) { save(s.copy(screenshots = it)) }
                s.folders.forEach { f ->
                    ListRow("📁 ${f.name}", "Folders/${f.name}") {
                        HlButton("Remove", small = true) {
                            runCatching { ctx.contentResolver.releasePersistableUriPermission(Uri.parse(f.uri),
                                Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_GRANT_WRITE_URI_PERMISSION) }
                            save(s.copy(folders = s.folders - f))
                        }
                    }
                }
                ListRow("Add a folder…", null, onClick = { pickFolder.launch(null) }) { Mono("+", 16.sp, ThemeState.palette.acc) }
            }

            // ---- conditions
            GroupLbl("Conditions")
            Column {
                SwitchRow("Wi-Fi only", "\"Sync now\" always runs", s.wifiOnly) { save(s.copy(wifiOnly = it)) }
                SwitchRow("Only while charging", null, s.chargingOnly) { save(s.copy(chargingOnly = it)) }
                var kinds by remember { mutableStateOf(TunnelRule.allowed) }
                var rulesOpen by remember { mutableStateOf(false) }
                LaunchedEffect(id) { r.run { Repo.refreshTunnelRules(id); kinds = TunnelRule.allowed } }
                SwitchRow("Tunnel rules: what may use the free tunnel", "Away from home. Pick books, photos, music, videos, apps...", rulesOpen) { rulesOpen = it }
                if (rulesOpen) {
                    TunnelRule.KINDS.forEach { (kid, label) ->
                        SwitchRow(label, if (kid == "videos") "The free tunnel's terms don't cover streaming video" else null, kid in kinds) { on ->
                            kinds = if (on) kinds + kid else kinds - kid
                            r.run { Repo.setTunnelKinds(id, kinds) }
                        }
                    }
                }
            }
            ChipRow {
                listOf(15 to "15m", 60 to "1h", 360 to "6h", 1440 to "Daily").forEach { (m, label) ->
                    HlChip(label, s.everyMinutes == m) { save(s.copy(everyMinutes = m)) }
                }
            }

            // ---- after syncing
            GroupLbl("After syncing")
            ChipRow {
                listOf(-1 to "Keep on phone", 30 to "Free after 30 d", 90 to "Free after 90 d").forEach { (d, label) ->
                    HlChip(label, s.deleteAfterDays == d) { save(s.copy(deleteAfterDays = d)) }
                }
            }
            if (s.deleteAfterDays >= 0) {
                Note("Files in added folders are removed automatically once they're safely on the PC. " +
                    "Camera photos need your OK each time:")
                val ready = remember(tick, s) { SyncEngine.deletable(ctx, id, s).filterNot { DocumentsContract.isDocumentUri(ctx, it.first) } }
                val mb = ready.sumOf { it.second } / 1_000_000
                HlButton(if (ready.isEmpty()) "Nothing to free yet" else "Free up space · ${ready.size} items · $mb MB",
                    enabled = ready.isNotEmpty() && Build.VERSION.SDK_INT >= 30) {
                    if (Build.VERSION.SDK_INT >= 30) {
                        pendingDelete = ready.map { it.first }
                        val pi = MediaStore.createDeleteRequest(ctx.contentResolver, pendingDelete)
                        deleteReq.launch(IntentSenderRequest.Builder(pi.intentSender).build())
                    }
                }
            }

            // ---- stop
            GroupLbl("This phone")
            HlButton("Stop sync & revoke key", color = Bad) {
                confirm.ask("Stop syncing and revoke this phone's sync key? Files already on the PC stay there.") {
                    r.run { save(s.copy(enabled = false)); Repo.syncUnbind(id); tick++ }
                }
            }
            r.error?.let { ErrorFix(it) }
        }
    }
}
