package dev.homelab.phone

import android.net.Uri
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.navigation.NavHostController
import kotlinx.coroutines.launch

/** Which PC the small apps talk to (they use the first paired one until you pick another in their Settings). */
object ActiveServer {
    private fun sp() = Repo.app.getSharedPreferences("ui", android.content.Context.MODE_PRIVATE)
    fun get(list: List<Server>): Server? = list.firstOrNull { it.id == sp().getString("active", null) } ?: list.firstOrNull()
    fun set(id: String) { sp().edit().putString("active", id).apply() }
}

/** Settings of the small apps: which PC, the look, the account and updates. */
@Composable
fun MiniSettingsScreen(nav: NavHostController) {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    val servers by Repo.servers.collectAsState()
    val routes by Repo.api.routes.collectAsState()
    var active by remember { mutableStateOf(ActiveServer.get(servers)?.id) }
    var confirmRemove by remember { mutableStateOf<Server?>(null) }
    var checking by remember { mutableStateOf<String?>(null) }
    var showAnnas by remember { mutableStateOf(false) }   // owner-only book mirror config, now in Books settings
    var showTs by remember { mutableStateOf(false) }      // 2026-11-29: lite flavors need their own Tailscale setup
    val current = servers.firstOrNull { it.id == active }
    if (showAnnas && current != null) AnnasMirrorDialog(current.id) { showAnnas = false }
    if (showTs && current != null) TailscaleDialog(current) { showTs = false }
    Scaffold(topBar = { HlBackHeader("Settings", { nav.popBackStack() }, kicker = "Homelab // Settings") }) { pad ->
        Column(Modifier.padding(pad).verticalScroll(rememberScrollState()).padding(16.dp)) {
            SectionTitle("PC")
            servers.forEach { s ->
                Row(Modifier.fillMaxWidth().clickable { ActiveServer.set(s.id); active = s.id }.padding(vertical = 4.dp), verticalAlignment = Alignment.CenterVertically) {
                    RadioButton(selected = s.id == active, onClick = null)
                    Text(s.name, Modifier.padding(start = 4.dp).weight(1f))
                    TextButton(onClick = { confirmRemove = s }) { Text("Remove") }
                }
            }
            if (servers.isEmpty()) Text("No PC paired yet.", color = ThemeState.palette.mute)
            Spacer(Modifier.height(6.dp))
            HlButton("Pair another PC") { nav.navigate("add") }
            Text("The app opens on the PC marked above. Go back to the start screen to see the change.", style = MaterialTheme.typography.bodySmall, color = ThemeState.palette.mute)

            SectionTitle("Language")
            ChipRow { (listOf("" to "Follow the phone", "en" to "English") + remember { Lang.available(ctx) }).forEach { (k, l) -> HlChip(l, Lang.choice == k) { Lang.set(ctx, k) } } }
            SectionTitle("Look")
            AppTheme.entries.forEach { th ->
                Row(Modifier.fillMaxWidth().clickable { ThemeState.set(ctx, th) }.padding(vertical = 2.dp), verticalAlignment = Alignment.CenterVertically) {
                    RadioButton(selected = ThemeState.theme == th, onClick = null)
                    Column(Modifier.padding(start = 4.dp)) {
                        Text(th.label)
                        Text(th.blurb, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    }
                }
            }
            SectionTitle("Light or dark")
            ChipRow { ThemeMode.entries.forEach { m -> HlChip(m.label, ThemeState.mode == m) { ThemeState.setMode(ctx, m) } } }

            // 2026-11-29 (owner): the lite flavors have their own applicationId, so the full app's opt-in does not
            // carry over. They all compile the routed Repo; only the toggle/address UI was missing. The Claude web
            // flavor is deliberately excluded: its WebView needs the HTTPS tunnel, not a tailnet HTTP address.
            SectionTitle("Connection")
            if (ctx.packageName == "dev.homelab.claude") {
                Text("Claude's web app uses the HTTPS tunnel only.", style = MaterialTheme.typography.bodySmall,
                    color = ThemeState.palette.mute)
            } else {
                var autoTs by remember { mutableStateOf(runCatching { Repo.prefs.autoTailscale }.getOrDefault(false)) }
                SwitchRow("Automatic Tailscale", if (autoTs)
                    "Turn the phone's Tailscale on once when a big file would otherwise use the tunnel; never turns it off"
                    else "Off by default; the manual “Turn on Tailscale” button stays on big transfers", autoTs) { on ->
                    autoTs = on
                    Repo.prefs.autoTailscale = on
                }
                if (current != null) ListRow("Tailscale tunnel",
                    current.tsUrl.ifBlank { "not set up" } + " · via " + BigRoute.label(routes[current.id]),
                    onClick = { showTs = true })
                Text("The address is learned from the PC on sync; paste one here only if it is missing. " +
                    "Automatic turn-on is limited to media, books, manga, gallery and chat attachments, once per PC per 10 minutes.",
                    style = MaterialTheme.typography.bodySmall, color = ThemeState.palette.mute)
            }

            if (current != null) {
                SectionTitle("Account")
                val name = Repo.savedLoginName(current.id)
                Text(if (name != null) "Signed in as $name" else "Using this phone as the manager (or not signed in)", color = ThemeState.palette.mute)
                if (name != null) {
                    Spacer(Modifier.height(6.dp))
                    HlButton("Use another account") { Repo.profileLogout(current.id); nav.navigate("profile/" + Uri.encode(current.id)) }
                }
            }

            if (ctx.packageName == "dev.homelab.books") {
                SectionTitle("Books on this phone")
                BookCacheSetting()
                // Owner request 2026-11-21: Annas Archive mirror setup lives with Books, not Downloads.
                if (current != null) ListRow("Annas Archive mirror", "Owner-only HTTPS mirror + FlareSolverr, used by Find books",
                    onClick = { showAnnas = true })
            }

            SectionTitle("Updates")
            var auto by remember { mutableStateOf(Repo.prefs.autoUpdate) }
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text("Install updates by itself", Modifier.weight(1f))
                Switch(auto, { auto = it; Repo.prefs.autoUpdate = it })
            }
            var wifiOnly by remember { mutableStateOf(Repo.prefs.updateWifiOnly) }
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text("Only on Wi-Fi", Modifier.weight(1f))
                Switch(wifiOnly, { wifiOnly = it; Repo.prefs.updateWifiOnly = it })
            }
            Text("Version " + runCatching { ctx.packageManager.getPackageInfo(ctx.packageName, 0).versionName }.getOrNull(), color = ThemeState.palette.mute)
            if (current != null) {
                Spacer(Modifier.height(6.dp))
                HlButton("Check for updates") {
                    scope.launch { checking = "Checking…"; checking = runCatching { Updater.check(ctx, current, install = false) }.getOrElse { "Could not reach the PC" }.ifBlank { "Up to date" } }
                }
                checking?.let { Text(it, color = ThemeState.palette.mute) }
            }
        }
    }
    confirmRemove?.let { s ->
        AlertDialog(onDismissRequest = { confirmRemove = null }, title = { Text("Remove ${s.name}?") },
            text = { Text("This app forgets the pairing with this PC. Your notes and books stay on the PC.") },
            confirmButton = { TextButton(onClick = { Repo.removeServer(s.id); active = ActiveServer.get(Repo.servers.value)?.id; confirmRemove = null }) { Text("Remove") } },
            dismissButton = { TextButton(onClick = { confirmRemove = null }) { Text("Cancel") } })
    }
}
