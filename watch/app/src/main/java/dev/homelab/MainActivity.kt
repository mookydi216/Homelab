package dev.homelab

import android.Manifest
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.graphics.Color
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.lifecycleScope
import androidx.lifecycle.repeatOnLifecycle
import androidx.navigation.NavBackStackEntry
import androidx.wear.compose.material.Colors
import androidx.wear.compose.material.MaterialTheme
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.wear.compose.navigation.SwipeDismissableNavHost
import androidx.wear.compose.navigation.composable
import androidx.wear.compose.navigation.rememberSwipeDismissableNavController
import kotlinx.coroutines.launch

class MainActivity : ComponentActivity() {
    private val openServer = mutableStateOf<String?>(null)

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        openServer.value = intent?.getStringExtra(Alerts.EXTRA_SERVER)
        addFromIntent(intent)
        if (Build.VERSION.SDK_INT >= 33 &&
            checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
        ) registerForActivityResult(ActivityResultContracts.RequestPermission()) {}.launch(Manifest.permission.POST_NOTIFICATIONS)
        // Sync only while on screen (plus the optional alerts in the background).
        lifecycleScope.launch {
            repeatOnLifecycle(Lifecycle.State.STARTED) {
                Repo.foreground = true
                Repo.reconnectAll()  // back on screen: no stale route or dead connection
                AlertService.sync(this@MainActivity)
                try {
                    Repo.syncAll()
                } finally {
                    Repo.foreground = false
                }
            }
        }
        setContent {
            MaterialTheme(
                colors = Colors(
                    primary = Accent, primaryVariant = Accent, onPrimary = Field,
                    secondary = Teal, secondaryVariant = Teal, onSecondary = OnTeal,
                    background = Field, onBackground = OnField,
                    surface = FieldSurface, onSurface = OnField, onSurfaceVariant = Dim,
                    error = Red, onError = Field,
                ),
                typography = if (Look.p.mono) androidx.wear.compose.material.Typography(
                    defaultFontFamily = androidx.compose.ui.text.font.FontFamily.Monospace) else androidx.wear.compose.material.Typography(),
            ) {
                AppNav(openServer.value) { openServer.value = null }
            }
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        openServer.value = intent.getStringExtra(Alerts.EXTRA_SERVER)
        addFromIntent(intent)
    }

    /**
     * Setup without Wi-Fi pairing, e.g. over adb:
     * am start -n dev.homelab/.MainActivity --es add_url https://… --es add_token … [--es add_lan http://ip:8791]
     * Only while adb debugging is on: any app on the watch could send this, and add a server of its own.
     */
    private fun addFromIntent(intent: Intent?) {
        val url = intent?.getStringExtra("add_url") ?: return
        if (android.provider.Settings.Global.getInt(contentResolver, android.provider.Settings.Global.ADB_ENABLED, 0) != 1) return
        val token = intent.getStringExtra("add_token") ?: return
        val id = Crypto.fingerprint(token)
        val old = Repo.server(id)
        Repo.saveServer(
            Server(id, old?.name ?: intent.getStringExtra("add_name") ?: "server", token, url,
                intent.getStringExtra("add_lan") ?: old?.lanUrl ?: "", old?.mac ?: "", old?.broadcast ?: ""),
        )
    }
}

private fun NavBackStackEntry.arg(name: String) = Uri.decode(arguments?.getString(name) ?: "")

@Composable
fun AppNav(openServer: String?, consumed: () -> Unit) {
    val nav = rememberSwipeDismissableNavController()
    LaunchedEffect(openServer) {
        openServer?.let {
            nav.navigate("server/" + Uri.encode(it))
            consumed()
        }
    }
    // 2026-12-02 (K4, owner: "none of the games can be pressed, it tries to leave the screen"): the swipe-to-dismiss gesture grabbed
    // every drag and tap on a game. While a Play piece is open the swipe is off; the "← menu" chip and the back button leave it.
    val currentEntry by nav.currentBackStackEntryFlow.collectAsState(initial = null)
    val inPlayPiece = currentEntry?.destination?.route?.startsWith("play/") == true
    SwipeDismissableNavHost(navController = nav, startDestination = "home", userSwipeEnabled = !inPlayPiece) {
        composable("home") { HomeScreen(nav) }
        composable("server/{id}") { ServerScreen(it.arg("id"), nav) }
        composable("containers/{id}") { ContainersScreen(it.arg("id"), nav) }
        composable("container/{id}/{name}") { ContainerScreen(it.arg("id"), it.arg("name")) }
        composable("apps/{id}") { AppsScreen(it.arg("id"), nav) }
        composable("actions/{id}") { ActionsScreen(it.arg("id"), nav) }
        composable("job/{id}/{job}") { JobScreen(it.arg("id"), it.arg("job")) }
        composable("procs/{id}") { ProcessesScreen(it.arg("id")) }
        composable("claude/{id}") { ClaudeScreen(it.arg("id")) }
        composable("aichat/{id}") { AiChatScreen(it.arg("id")) }
        composable("localai/{id}") { LocalAiScreen(it.arg("id")) }
        composable("power/{id}") { PowerScreen(it.arg("id")) }
        composable("game/{id}") { GameScreen(it.arg("id"), nav) }
        composable("system/{id}") { SystemScreen(it.arg("id")) }
        composable("network/{id}") { NetworkScreen(it.arg("id")) }
        composable("schedules/{id}") { SchedulesScreen(it.arg("id")) }
        composable("games/{id}") { GamesScreen(it.arg("id")) }
        composable("play") { PlayScreen(nav) }                       // 2026-11-23 Play & calm
        composable("play/{key}") { PlayPiece(it.arg("key"), nav) }
        composable("options/{id}") { ServerOptionsScreen(it.arg("id"), nav) }
        composable("connection/{id}") { ConnectionScreen(it.arg("id"), nav) }
        composable("manager/{id}") { ManagerScreen(it.arg("id"), nav) }
        composable("pairwords/{id}") { PairWordsScreen(it.arg("id")) }
        composable("locator/{id}") { LocatorScreen(it.arg("id"), nav) }
        composable("findphone/{id}") { FindPhoneScreen(it.arg("id"), nav) }
        composable("listen/{id}") { ListenScreen(it.arg("id"), nav) }
        composable("mesh/{id}") { MeshScreen(it.arg("id"), nav) }
        composable("meshconvs/{id}") { MeshConvsScreen(it.arg("id"), nav) }
        composable("meshconv/{id}/{conv}") { MeshConvScreen(it.arg("id"), it.arg("conv")) }
        composable("meshnodes/{id}") { MeshNodesScreen(it.arg("id"), nav) }
        composable("meshnode/{id}/{key}") { MeshNodeScreen(it.arg("id"), it.arg("key"), nav) }
        composable("meshcard/{id}") { MeshCardScreen(it.arg("id"), nav) }
        composable("meshble/{id}") { MeshBleScreen(it.arg("id")) }
        composable("audiobooks/{id}") { AudiobooksScreen(it.arg("id")) }
        composable("looked/{id}") { LookedScreen(it.arg("id")) }
        composable("modules/{id}") { ModulesScreen(it.arg("id")) }
        composable("add") { AddServerScreen(nav) }
        composable("settings") { SettingsScreen() }
    }
}
