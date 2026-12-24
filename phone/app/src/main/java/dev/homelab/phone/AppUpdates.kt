package dev.homelab.phone

import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import org.json.JSONObject
import java.io.File

private val APP_NAMES = linkedMapOf("phone" to "Homelab (phone)", "watch" to "Homelab (watch)", "finder" to "Watch Finder", "books" to "Homelab Books", "gallery" to "Homelab Gallery", "claude" to "Homelab Claude", "notes" to "Homelab Notes", "localai" to "Homelab Local AI", "music" to "Homelab Music", "video" to "Homelab Video")

/**
 * Pass an app update on to everyone: send a newer APK from this phone to the server, which checks it
 * (a Homelab app, newer, signed with the same key) and offers it to every paired phone and watch —
 * they show "Update available" at once and install it from the server like any other update.
 */
@Composable
fun AppUpdatesScreen(id: String, nav: NavHostController) {
    val ctx = LocalContext.current
    val r = rememberRunner()
    var offered by remember { mutableStateOf<Map<String, JSONObject>>(emptyMap()) }
    var tick by remember { mutableIntStateOf(0) }
    var progress by remember { mutableStateOf<String?>(null) }
    var note by remember { mutableStateOf<String?>(null) }
    val mineCode = remember { Updater.installedCode(ctx) }
    val mineName = remember { runCatching { ctx.packageManager.getPackageInfo(ctx.packageName, 0).versionName }.getOrNull() ?: "?" }

    var server by keptState<JSONObject?>("AppUpdates.AppUpdatesScreen.server:$id", null)
    var github by keptState<JSONObject?>("AppUpdates.AppUpdatesScreen.github:$id", null)
    var askRepo by remember { mutableStateOf<String?>(null) }
    var waitingFor by remember { mutableStateOf<String?>(null) }  // the version a sent update should bring
    LaunchedEffect(id, tick) {
        r.run { offered = APP_NAMES.keys.associateWith { Repo.appLatest(id, it) ?: JSONObject() } }
        runCatching { server = Repo.serverUpdateState(id) }
        runCatching { github = Repo.serverGithub(id) }     // an older server has no such page: the row stays away
    }
    // While a server update runs, the server restarts: keep asking until it answers with the new version
    // (or says it rolled back). The connection drops for a moment; failures in between are expected.
    LaunchedEffect(waitingFor) {
        val want = waitingFor ?: return@LaunchedEffect
        repeat(60) {
            kotlinx.coroutines.delay(5_000)
            val st = runCatching { Repo.serverUpdateState(id) }.getOrNull() ?: return@repeat
            server = st
            val state = st.optJSONObject("status")?.optString("state") ?: ""
            if (st.optString("version") == want && state == "done") {
                note = "The server now runs $want."; waitingFor = null; tick++; return@LaunchedEffect
            }
            if (state == "rolled back" || state == "failed") {
                r.error = "The update didn't work, so the server kept its old version: " +
                    st.optJSONObject("status")?.optString("detail")
                waitingFor = null; return@LaunchedEffect
            }
        }
        if (waitingFor != null) { r.error = "The server hasn't come back with $want yet — check it on the PC."; waitingFor = null }
    }
    val pickZip = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { uri ->
        if (uri != null) r.run {
            note = null
            progress = "Reading the release…"
            val data = ctx.contentResolver.openInputStream(uri)?.use { it.readBytes() } ?: throw java.io.IOException("can't read that file")
            val res = try {
                Repo.updateServer(id, data) { pct -> progress = "Sending the release… $pct %" }
            } finally {
                progress = null
            }
            waitingFor = res.optString("to")
            note = "Updating the server ${res.optString("from")} → ${res.optString("to")}. It restarts by itself; " +
                "this takes a minute or two. Your settings, accounts and files stay as they are."
        }
    }

    fun send(label: String, bytes: () -> ByteArray) = r.run {
        note = null
        progress = "Reading $label…"
        val data = bytes()
        val res = try {
            Repo.publishApp(id, data) { pct -> progress = "Sending $label… $pct %" }
        } finally {
            progress = null
        }
        note = "${APP_NAMES[res.optString("app")] ?: res.optString("app")} ${res.optString("version_name")} is now offered " +
            "to every device. Phones and watches that are connected see “Update available” right away."
        tick++
    }

    val pick = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { uri ->
        if (uri != null) send("the APK") {
            ctx.contentResolver.openInputStream(uri)?.use { it.readBytes() } ?: throw java.io.IOException("can't read that file")
        }
    }

    askRepo?.let { text ->
        AlertDialog(onDismissRequest = { askRepo = null }, title = { Text("GitHub project") },
            text = { OutlinedTextField(text, { askRepo = it }, singleLine = true, label = { Text("name/project") }) },
            confirmButton = { TextButton(enabled = !r.busy, onClick = { r.run { github = Repo.serverGithubSet(id, text); askRepo = null } }) { Text("Save") } },
            dismissButton = { TextButton(onClick = { askRepo = null }) { Text("Cancel") } })
    }

    Column(Modifier.fillMaxSize()) {
        HlBackHeader("App updates", { nav.popBackStack() }, kicker = "Server // Manager")
        Column(Modifier.weight(1f).verticalScroll(rememberScrollState()).padding(horizontal = 16.dp).padding(bottom = 16.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Lbl("Send a newer app to the server and it is offered to everyone's phones and watches. Each device " +
                "shows “Update available” (and installs it by itself if automatic updates are on).")

            GroupLbl("Server (the program on your PC)")
            val st = server?.optJSONObject("status")
            ListRow("Running now", server?.optString("version")?.let { "Version $it" } ?: "…")
            if (st != null && st.optString("state").isNotBlank()) ListRow("Last update", when (st.optString("state")) {
                "done" -> "Done: ${st.optString("detail")}"
                "rolled back" -> "Rolled back: ${st.optString("detail")}"
                "failed" -> "Failed: ${st.optString("detail")}"
                else -> "In progress: ${st.optString("detail")}"
            })
            github?.let { g ->
                val repo = g.optString("repo")
                ListRow("GitHub", when {
                    repo.isBlank() -> "Not set. Tap to choose the project updates come from"
                    g.optString("error").isNotBlank() -> "$repo: ${g.optString("error")}"
                    g.optBoolean("newer") -> "$repo: version ${g.optString("latest")} is there"
                    else -> "$repo: nothing newer"
                }, onClick = { askRepo = repo })
                if (g.optBoolean("newer")) HlButton(if (r.busy) "Fetching…" else "Update to ${g.optString("latest")} from GitHub", Modifier.fillMaxWidth(),
                    fill = true, enabled = !r.busy && waitingFor == null) {
                    r.run {
                        note = "The server downloads the release and checks it. This can take a few minutes."
                        val res = Repo.serverGithubUpdate(id) ?: JSONObject()
                        waitingFor = res.optString("to")
                        note = "Updating the server ${res.optString("from")} → ${res.optString("to")}. The phone, watch and handheld apps in this release follow by themselves."
                    }
                }
            }
            Lbl("Send a release zip (homelab-<version>.zip from GitHub) and the server updates itself: no " +
                "questions, nothing lost. If the new version doesn't start, the old one comes back by itself.")
            HlButton(if (waitingFor != null) "Updating to $waitingFor…" else "Choose the release zip…", Modifier.fillMaxWidth(),
                enabled = !r.busy && waitingFor == null) {
                pickZip.launch(arrayOf("application/zip", "application/x-zip-compressed", "application/octet-stream"))
            }

            GroupLbl("Offered by the server now")
            APP_NAMES.forEach { (app, label) ->
                val o = offered[app]
                ListRow(label, when {
                    o == null -> "…"
                    o.optBoolean("has_apk") -> "Version ${o.optString("version_name")} (code ${o.optLong("version_code")})"
                    else -> "None yet"
                })
            }

            GroupLbl("This phone")
            val serverPhone = offered["phone"]?.takeIf { it.optBoolean("has_apk") }?.optLong("version_code") ?: 0L
            val newer = mineCode > serverPhone
            ListRow("Installed here", "Homelab $mineName (code $mineCode)" +
                if (offered.isNotEmpty()) (if (newer) " — newer than the server's" else " — the server has this or newer") else "")
            HlButton("Send this phone's app to everyone", Modifier.fillMaxWidth(), fill = true, enabled = newer && !r.busy) {
                val info = ctx.applicationInfo
                if (!info.splitSourceDirs.isNullOrEmpty()) {
                    r.error = "This copy of the app was installed in several parts (e.g. from a store); send the APK file instead."
                } else send("this app") { File(info.sourceDir).readBytes() }
            }

            GroupLbl("Any Homelab app (phone, watch or Watch Finder)")
            Lbl("For example the watch or Finder APK from a GitHub release, saved on this phone.")
            HlButton("Choose an APK file…", Modifier.fillMaxWidth(), enabled = !r.busy) {
                pick.launch(arrayOf("application/vnd.android.package-archive", "application/octet-stream"))
            }

            progress?.let { Text(it, fontSize = 13.sp) }
            note?.let { Text(it, color = Good, fontSize = 13.sp) }
            r.error?.let { ErrorFix(it, 13.sp) }
            Lbl("The server only accepts a Homelab app that is newer than the one it offers and signed with the " +
                "same key — otherwise the devices couldn't install it anyway.")
        }
    }
}
