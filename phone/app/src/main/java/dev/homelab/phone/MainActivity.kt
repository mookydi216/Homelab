package dev.homelab.phone

import android.Manifest
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.mutableStateOf
import androidx.lifecycle.DefaultLifecycleObserver
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleOwner
import androidx.lifecycle.lifecycleScope
import androidx.lifecycle.repeatOnLifecycle
import androidx.navigation.NavBackStackEntry
import androidx.navigation.NavGraphBuilder
import androidx.navigation.NavHostController
import androidx.navigation.NamedNavArgument
import androidx.navigation.compose.NavHost
import androidx.navigation.compose.composable
import androidx.navigation.compose.rememberNavController
import androidx.navigation.compose.currentBackStackEntryAsState
import androidx.navigation.navArgument
import androidx.navigation.NavType
import androidx.compose.foundation.layout.Box
import androidx.compose.ui.input.nestedscroll.nestedScroll
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.unit.dp
import androidx.compose.foundation.gestures.detectHorizontalDragGestures
import androidx.compose.runtime.collectAsState
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.offset
import androidx.compose.runtime.getValue
import androidx.compose.ui.Modifier
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/** AddRefresh lives in SharedNavigation.kt so the phone and every mini app use the same pull-to-refresh policy. */

class MainActivity : ComponentActivity() {
    private val openServer = mutableStateOf<String?>(null)
    private val sharedTorrent = mutableStateOf(0)            // bumps when a magnet / .torrent arrives (TorrentShare holds it)
    private val sendTo = mutableStateOf(0)                   // bumps when files / text arrive for "Send to Homelab"
    private val widgetGo = mutableStateOf<String?>(null)     // a home screen widget asked for a screen

    override fun onResume() {
        super.onResume()
        Alerts.clearDigest(this)   // the digest's lines were seen
        TransferKick.now(this)     // 2026-12-07: queued transfers carry on
        // 3.91: the clock app's next alarm, for the lamps' sunrise (sent only when it changed)
        kotlinx.coroutines.CoroutineScope(kotlinx.coroutines.Dispatchers.IO).launch { runCatching { PhoneCopy.sendAlarm(applicationContext) } }
        if (PhoneOnly.noServer && Focus.id != PhoneOnly.ID) runCatching { if (Repo.ready()) PhoneOnly.enable() }   // no-server mode survives restarts
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        enableEdgeToEdge()
        super.onCreate(savedInstanceState)
        // turning the phone builds this screen again with the same intent: it opened the share page (or ran the tag) twice
        if (intent?.getBooleanExtra("handled", false) != true) {
            openServer.value = intent?.getStringExtra(Alerts.EXTRA_SERVER)
            route(intent)
            intent?.putExtra("handled", true)
        }
        if (Build.VERSION.SDK_INT >= 33 &&
            checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
        ) registerForActivityResult(ActivityResultContracts.RequestPermission()) {}.launch(Manifest.permission.POST_NOTIFICATIONS)
        if (intent?.getBooleanExtra("demo", false) == true) Demo.start(this, intent.getStringExtra("look"))
        if (!Demo.on) {
            // Owner 2026-11-29: Back from a reader/watcher felt slow because every resume re-ran a full sync.
            // Keep the foreground flag accurate on every start/stop, but only do the expensive first sync once;
            // real network changes are handled by Repo's own callback and a cancelled/failed sync retries later.
            lifecycle.addObserver(object : DefaultLifecycleObserver {
                override fun onStart(owner: LifecycleOwner) { Repo.foreground = true }
                override fun onStop(owner: LifecycleOwner) {
                    Repo.foreground = false
                    Repo.prefs.flushTraffic()   // PHONE-11: don't lose the last counter window on background
                }
            })
            var synced = false
            lifecycleScope.launch {
                repeatOnLifecycle(Lifecycle.State.STARTED) {
                    if (synced) return@repeatOnLifecycle
                    AlertService.sync(this@MainActivity)
                    launch { Repo.servers.value.forEach { runCatching { Repo.ensureSession(it.id) } } }  // remembered cloud logins
                    try {
                        Repo.syncAll()
                        synced = true
                    } finally {
                        Repo.prefs.flushTraffic()
                    }
                }
            }
        }
        setContent {
            HomelabTheme { ComfortProvider {
                val nav = rememberNavController()
                DisposableEffect(nav) {
                    AppNavigator.nav = nav
                    onDispose { if (AppNavigator.nav === nav) AppNavigator.nav = null }
                }
                LaunchedEffect(openServer.value) {
                    openServer.value?.let { Focus.id = it; nav.toHub(Hub.SERVER); nav.navigate("srv/" + Uri.encode(it) + "/status"); openServer.value = null }
                }
                LaunchedEffect(sharedTorrent.value) { if (sharedTorrent.value > 0) nav.navigate("torrentadd") }
                LaunchedEffect(sendTo.value) { if (sendTo.value > 0) nav.navigate("sendto") }
                LaunchedEffect(widgetGo.value) {
                    val go = widgetGo.value ?: return@LaunchedEffect
                    widgetGo.value = null
                    if (go == "wakepc") { WakePc.run(this@MainActivity); return@LaunchedEffect }   // 2026-12-22 (QoL 8)
                    if (go == "focus") { FocusMode.on = true; return@LaunchedEffect }   // 2026-12-08: Focus tile
                    val sid = Focus.resolve(Repo.servers.value, Repo.links.value)?.id ?: return@LaunchedEffect
                    Widgets.route(go, sid)?.let { r -> if (Hub.entries.any { it.route == r }) nav.toHub(Hub.entries.first { it.route == r }) else nav.navigate(r) }
                }
                NfcRunner(nav)
                val accServers by Repo.servers.collectAsState()
                val accLinks by Repo.links.collectAsState()
                val accId = Focus.resolve(accServers, accLinks)?.id
                LaunchedEffect(accId) { ServerAccent.show(accId) }   // 2026-12-22 (QoL 5)
                val entry by nav.currentBackStackEntryAsState()
                val route = entry?.destination?.route
                Column(Modifier.fillMaxSize().navigationBarsPadding().offset(y = reachOffset())) {  // nothing hides under the phone's own buttons; offset = one-handed reach (nav pick 5)
                // 2026-11-22 owner: no offline banner - the server pill already turns red "not reachable"
                // review 2 #19: gentle page motion; none when the phone's "Remove animations" is on
                val still = androidx.compose.runtime.remember { android.provider.Settings.Global.getFloat(contentResolver, android.provider.Settings.Global.ANIMATOR_DURATION_SCALE, 1f) == 0f }
                LaunchedEffect(route) { TitleTuck.reset(); Reach.reset() }   // leaving a page springs one-handed reach back
                // 2026-12-22 (owner nav picks 1/4/6): one edge-and-swipe gesture over the whole page area.
                //  - left-edge drag right: short = Back, long (past ~55% width) = jump Home.
                //  - a clear horizontal swipe on a main tab: move to the tab beside it.
                // Horizontally scrolling children (carousels, the zoomed reader) consume first, so they never clash;
                // full-screen readers/players opt out entirely.
                Box(Modifier.weight(1f).nestedScroll(TitleTuck.connection)
                    .pointerInput(route) {
                        val isHub = Hub.entries.any { it.route == route }
                        val immersive = route?.let { it.startsWith("read/") || it.startsWith("play/") || it.startsWith("tv/") || it.startsWith("surround/") } == true
                        if (immersive) return@pointerInput
                        var startX = 0f; var dx = 0f
                        detectHorizontalDragGestures(
                            onDragStart = { startX = it.x; dx = 0f },
                            onHorizontalDrag = { _, d -> dx += d },
                            onDragEnd = {
                                val w = size.width.toFloat(); val edge = 24.dp.toPx()
                                when {
                                    startX <= edge && dx > w * 0.55f -> { Haptics.tap(); nav.toHub(Hub.entries.first()) }
                                    startX <= edge && dx > w * 0.22f -> { if (nav.previousBackStackEntry != null) { Haptics.tap(); nav.popBackStack() } }
                                    isHub && kotlin.math.abs(dx) > w * 0.30f -> {
                                        val i = Hub.entries.indexOfFirst { it.route == route }
                                        if (i >= 0) Hub.entries.getOrNull(if (dx < 0) i + 1 else i - 1)?.let { Haptics.tap(); nav.toHub(it) }
                                    }
                                }
                            })
                    }) {
                NavHost(nav, startDestination = "servers", modifier = Modifier.fillMaxSize(),
                    enterTransition = { if (still) androidx.compose.animation.EnterTransition.None else
                        androidx.compose.animation.fadeIn(androidx.compose.animation.core.tween(220)) +
                        androidx.compose.animation.slideInHorizontally(androidx.compose.animation.core.tween(260)) { it / 12 } },
                    exitTransition = { if (still) androidx.compose.animation.ExitTransition.None else androidx.compose.animation.fadeOut(androidx.compose.animation.core.tween(160)) },
                    popEnterTransition = { if (still) androidx.compose.animation.EnterTransition.None else androidx.compose.animation.fadeIn(androidx.compose.animation.core.tween(200)) },
                    popExitTransition = { if (still) androidx.compose.animation.ExitTransition.None else
                        androidx.compose.animation.fadeOut(androidx.compose.animation.core.tween(180)) +
                        androidx.compose.animation.slideOutHorizontally(androidx.compose.animation.core.tween(220)) { it / 12 } }) {
                    AddRefresh(this, "servers") { ServersScreen(nav) }
                    AddRefresh(this, "locate") { LocateHub(nav) }
                    AddRefresh(this, "libraryhub") { MediaHub(nav) }
                    // 2026-11-22 places (review picks)
                    AddRefresh(this, "watchhub") { WatchHub(nav) }
                    AddRefresh(this, "readhub") { ReadHub(nav) }
                    AddRefresh(this, "downloadshub/{id}") { DownloadsHubScreen(it.arg("id"), nav) }
                    AddRefresh(this, "photoshub/{id}") { PhotosHubScreen(it.arg("id"), nav) }
                    // 3.91 (2026-12-20): calendar, photo clean-up, sign and fill a PDF
                    AddRefresh(this, "calendar/{id}") { CalendarScreen(it.arg("id"), nav) }
                    AddRefresh(this, "photoclean/{id}") { PhotoCleanupScreen(it.arg("id"), nav) }
                    composable("pdfsign/{id}?root={root}&path={path}") { PdfSignScreen(it.arg("id"), it.arguments?.getString("root").orEmpty(), it.arguments?.getString("path").orEmpty(), nav) }
                    AddRefresh(this, "machines/{id}") { MachinesScreen(it.arg("id"), nav) }
                    AddRefresh(this, "health/{id}") { HealthScreen(it.arg("id"), nav) }
                    AddRefresh(this, "serversettings/{id}") { ServerSettingsScreen(it.arg("id"), nav) }
                    AddRefresh(this, "managerhub/{id}") { ManagerHubScreen(it.arg("id"), nav) }
                    AddRefresh(this, "aihub/{id}") { AiHubScreen(it.arg("id"), nav) }
                    AddRefresh(this, "scandoc/{id}") { ScanDocScreen(it.arg("id"), nav) }
                    AddRefresh(this, "alertsinbox/{id}") { AlertsInboxScreen(it.arg("id"), nav) }
                    AddRefresh(this, "jfdetail/{id}/{iid}") { JfDetailScreen(it.arg("id"), it.arg("iid"), nav) }
                    AddRefresh(this, "mediadata/{id}/{app}/{key}?anime={anime}", arguments = listOf(navArgument("anime") { type = NavType.IntType; defaultValue = 0 })) {
                        MediaDetailsScreen(it.arg("id"), it.arg("app"), it.arg("key"), it.arguments?.getInt("anime") == 1, nav)
                    }
                    AddRefresh(this, "askaccount/{id}") { AskAccountScreen(it.arg("id"), nav) }
                    AddRefresh(this, "welcome/{id}") { WelcomeScreen(it.arg("id"), nav) }
                    AddRefresh(this, "mangahub") { MangaHub(nav) }
                    AddRefresh(this, "fileshub") { FilesHub(nav) }
                    AddRefresh(this, "sgroup/{id}/{g}") { GroupScreen(it.arg("id"), it.arg("g").let { g -> if (g == "control") "machines" else g }, nav) }
                    AddRefresh(this, "group/{id}/{g}") { GroupScreen(it.arg("id"), it.arg("g"), nav) }   // 2026-12-20: Menu.kt
                    AddRefresh(this, "prowlarr/{id}") { ProwlarrScreen(it.arg("id"), nav) }
                    AddRefresh(this, "anime/{id}") { AnimeScreen(it.arg("id"), nav, downloadsOnly = false) }
                    AddRefresh(this, "animedownloads/{id}") { AnimeScreen(it.arg("id"), nav, downloadsOnly = true) }
                    AddRefresh(this, "videowatcher/{id}") { VideoWatcherScreen(it.arg("id"), nav) }
                    AddRefresh(this, "audiobooks/{id}") { AudiobooksScreen(it.arg("id"), nav) }
                    AddRefresh(this, "search/{id}/{kind}") { SearchScreen(it.arg("id"), it.arg("kind"), nav) }
                    AddRefresh(this, "foryou/{id}/{kind}") { ForYouScreen(it.arg("id"), it.arg("kind"), nav) }
                    AddRefresh(this, "command") { CommandScreen(nav) }
                    AddRefresh(this, "serverhub") { ServerHubScreen(nav) }
                    AddRefresh(this, "add") { AddServerScreen(nav) }
                    AddRefresh(this, "settings") { SettingsScreen(nav) }
                    AddRefresh(this, "settings/{part}") { SettingsScreen(nav, it.arg("part")) }
                    AddRefresh(this, "server/{id}?tab={tab}", arguments = listOf(navArgument("tab") { type = NavType.IntType; defaultValue = 0 })) {
                        ServerScreen(it.arg("id"), nav, it.arguments?.getInt("tab") ?: 0)
                    }
                    AddRefresh(this, "web/{id}/{page}?mgr={mgr}", arguments = listOf(navArgument("mgr") { type = NavType.IntType; defaultValue = 1 })) {
                        WebToolScreen(it.arg("id"), it.arg("page"), it.arguments?.getInt("mgr") != 0, nav)
                    }
                    AddRefresh(this, "protect/{id}") { ProtectScreen(it.arg("id"), nav) }
                    AddRefresh(this, "dongle/{id}") { DongleScreen(it.arg("id"), nav) }   // 2026-12-07 native screen
                    AddRefresh(this, "mail/{id}") { MailScreen(it.arg("id"), nav) }   // 2026-12-07 email manager
                    AddRefresh(this, "today/{id}") { TodayScreen(it.arg("id"), nav) }   // 2026-12-07 pick 34
                    AddRefresh(this, "authenticator/{id}") { VaultHubScreen(it.arg("id"), nav, "codes") }   // 2026-12-07 2FA
                    AddRefresh(this, "rommweb/{id}/{rom}") { RommWebScreen(it.arg("id"), it.arg("rom"), nav) }   // 2026-12-07
                    composable("extras/{id}") { ExtrasStoreScreen(it.arg("id"), nav) }   // 2026-12-08 Extras store
                    composable("inweb/{id}/{port}?title={title}") { InAppWebScreen(it.arg("id"), it.arg("port"), it.arguments?.getString("title").orEmpty(), nav) }   // 2026-12-08
                    AddRefresh(this, "actionsedit/{id}") { ActionsEditScreen(it.arg("id"), nav) }
                    AddRefresh(this, "compute/{id}") { ComputeScreen(it.arg("id"), nav) }
                    AddRefresh(this, "tools/{id}") { ToolsScreen(it.arg("id"), nav) }
                    AddRefresh(this, "nfc/{id}") { NfcScreen(it.arg("id"), nav) }
                    composable("trim/{id}?root={root}&path={path}&size={size}", arguments = listOf(androidx.navigation.navArgument("size") { type = androidx.navigation.NavType.LongType; defaultValue = 0L })) {
                        ClipTrimScreen(it.arg("id"), it.arguments?.getString("root").orEmpty(), it.arguments?.getString("path").orEmpty(), it.arguments?.getLong("size") ?: 0L, nav) }
                    AddRefresh(this, "panel/{id}/documents") { DocumentsScreen(it.arg("id"), nav) }
                    AddRefresh(this, "panel/{id}/{pid}") { PanelScreen(it.arg("id"), it.arg("pid"), nav) }
                    AddRefresh(this, "library/{id}/{kind}") { LibraryScreen(it.arg("id"), it.arg("kind"), nav) }
                    AddRefresh(this, "manga/{id}") { MangaScreen(it.arg("id"), nav) }
                    AddRefresh(this, "mangadetail/{id}/{mid}") { MangaDetailsScreen(it.arg("id"), it.arg("mid"), nav) }
                    AddRefresh(this, "bookdetail/{id}/{mode}/{key}") { BookDetailsScreen(it.arg("id"), it.arg("mode"), it.arg("key"), nav) }
                    AddRefresh(this, "bookseries/{id}/{name}") { BookSeriesScreen(it.arg("id"), it.arg("name"), nav) }
                    AddRefresh(this, "recommend/{id}/{kind}") { RecommendScreen(it.arg("id"), it.arg("kind"), nav) }
                    AddRefresh(this, "tv/{id}") { TvScreen(it.arg("id"), nav) }
                    AddRefresh(this, "surround/{id}") { SurroundScreen(it.arg("id"), nav) }
                    AddRefresh(this, "play/{id}/{kind}/{iid}") { PlayerScreen(it.arg("id"), it.arg("kind"), it.arg("iid"), nav) }
                    AddRefresh(this, "read/{id}/{kind}/{iid}?dialog={dialog}&series={series}",
                        arguments = listOf(navArgument("dialog") { type = NavType.StringType; defaultValue = "" },
                            navArgument("series") { type = NavType.StringType; defaultValue = "" })) {
                        // Manga has its own one-page-at-a-time reader; books keep the scrolling/text reader.
                        if (it.arg("kind") == "manga") MangaReaderScreen(it.arg("id"), it.arg("iid"), nav, it.arg("series"))
                        else ReaderScreen(it.arg("id"), it.arg("iid"), nav, it.arg("kind"), it.arg("dialog"))
                    }
                    AddRefresh(this, "savepage?url={url}", arguments = listOf(navArgument("url") { type = NavType.StringType; defaultValue = "" })) {
                        SavePageScreen(it.arguments?.getString("url").orEmpty().let(Uri::decode), nav)
                    }
                    AddRefresh(this, "ytshare?url={url}", arguments = listOf(navArgument("url") { type = NavType.StringType; defaultValue = "" })) {
                        YoutubeShareScreen(it.arguments?.getString("url").orEmpty().let(Uri::decode), nav)
                    }
                    AddRefresh(this, "pages/{id}") { SavedPagesScreen(it.arg("id"), nav) }
                    AddRefresh(this, "page/{id}/{pid}") { PageViewerScreen(it.arg("id"), it.arg("pid"), nav) }
                    AddRefresh(this, "guides") { GuidesScreen(nav) }
                    AddRefresh(this, "getapps/{id}") { GetAppsScreen(it.arg("id"), nav) }
                    AddRefresh(this, "notes/{id}") { NotesScreen(it.arg("id"), nav) }
                    AddRefresh(this, "note/{id}/{nid}") { NoteEditorScreen(it.arg("id"), it.arg("nid"), nav) }
                    AddRefresh(this, "camera/{id}") { CameraScreen(it.arg("id"), nav) }
                    AddRefresh(this, "astro/{id}") { AstroScreen(it.arg("id"), nav) }
                    AddRefresh(this, "cloud/{id}") { CloudScreen(it.arg("id"), nav) }
                    AddRefresh(this, "profile/{id}") { ProfileLoginScreen(it.arg("id"), nav) }
                    AddRefresh(this, "manager/{id}") { ManagerScreen(it.arg("id"), nav) }
                    AddRefresh(this, "locator/{id}") { LocatorScreen(it.arg("id"), nav) }
                    AddRefresh(this, "storage/{id}") { StorageScreen(it.arg("id"), nav) }
                    AddRefresh(this, "phonestorage/{id}") { StorageUnitsScreen(it.arg("id"), nav) }
                    AddRefresh(this, "gallery/{id}?select={select}", arguments = listOf(navArgument("select") { type = NavType.IntType; defaultValue = 0 })) {
                        // 2026-11-29: Photos and Gallery are one page; only "Photo tools" opens the bare grid
                        if ((it.arguments?.getInt("select") ?: 0) == 1) GalleryScreen(it.arg("id"), nav, tools = true)
                        else PhotosHubScreen(it.arg("id"), nav)
                    }
                    AddRefresh(this, "sync/{id}") { SyncScreen(it.arg("id"), nav) }
                    AddRefresh(this, "ssh/{id}") { SshScreen(it.arg("id"), nav) }
                    AddRefresh(this, "allclouds/{id}") { AllCloudsScreen(it.arg("id"), nav) }
                    AddRefresh(this, "accounts/{id}") { AccountsScreen(it.arg("id"), nav) }
                    AddRefresh(this, "terminal/{id}?run={run}", arguments = listOf(navArgument("run") { type = NavType.StringType; defaultValue = "" })) {
                        TerminalScreen(it.arg("id"), nav, it.arguments?.getString("run").orEmpty())
                    }
                    AddRefresh(this, "console/{id}/{dev}?name={name}", arguments = listOf(navArgument("name") { type = NavType.StringType; defaultValue = "" })) {
                        ConsoleTerminalScreen(it.arg("id"), it.arg("dev"), it.arguments?.getString("name").orEmpty().ifEmpty { "Handheld" }, nav)
                    }
                    AddRefresh(this, "files/{id}") { FilesScreen(it.arg("id"), nav) }
                    AddRefresh(this, "programs/{id}") { CustomProgramsScreen(it.arg("id"), nav) }
                    AddRefresh(this, "program/{id}/{kind}") { CustomProgramScreen(it.arg("id"), it.arg("kind"), nav) }
                    AddRefresh(this, "fplay/{id}?root={root}&path={path}&size={size}&kind={kind}", arguments = listOf(
                        navArgument("root") { type = NavType.StringType; defaultValue = "" },
                        navArgument("path") { type = NavType.StringType; defaultValue = "" },
                        navArgument("size") { type = NavType.LongType; defaultValue = 0L },
                        navArgument("kind") { type = NavType.StringType; defaultValue = "video" })) {
                        FilePlayerScreen(it.arg("id"), it.arguments?.getString("root").orEmpty(), it.arguments?.getString("path").orEmpty(),
                            it.arguments?.getLong("size") ?: 0L, it.arguments?.getString("kind") ?: "video", nav)
                    }
                    AddRefresh(this, "downloads/{id}") { DownloadsScreen(it.arg("id"), nav) }
                    AddRefresh(this, "phonetorrents") { PhoneTorrentsScreen(nav) }   // 2026-12-09: the phone's own torrent client
                    AddRefresh(this, "torrentadd") { TorrentAddScreen(nav) }
                    AddRefresh(this, "sendto") { SendToScreen(nav) }
                    AddRefresh(this, "downloaded") { DownloadedScreen(nav) }
                    AddRefresh(this, "offlinevideo/{id}") { OfflineVideoShelf(it.arg("id"), nav) }
                    AddRefresh(this, "dupes/{id}") { DuplicatesScreen(it.arg("id"), nav) }
                    AddRefresh(this, "briefing/{id}") { BriefingScreen(it.arg("id"), nav) }
                    AddRefresh(this, "assistant/{id}") { AssistantScreen(it.arg("id"), nav) }   // 2026-11-30 habit assistant
                    AddRefresh(this, "recall/{id}") { RecallScreen(it.arg("id"), nav) }   // 2026-11-30 screen recall
                    AddRefresh(this, "torbrowser/{id}") { TorBrowserScreen(it.arg("id"), nav) }   // 2026-11-30 phone Tor browser
                    AddRefresh(this, "locked/{id}") { VaultHubScreen(it.arg("id"), nav, "locked") }   // 2026-12-06 locked place (encrypted)
                    AddRefresh(this, "splats/{id}") { SplatsScreen(it.arg("id"), nav) }   // 2026-12-06 photos/video -> 3D Gaussian splat
                    AddRefresh(this, "whatsapp/{id}") { WhatsAppPairScreen(it.arg("id"), nav) }   // 2026-12-06 link WhatsApp
                    AddRefresh(this, "ask/{id}") { AskScreen(it.arg("id"), nav) }
                    AddRefresh(this, "memos/{id}") { MemosScreen(it.arg("id"), nav) }
                    AddRefresh(this, "subtitles/{id}") { SubtitlesScreen(it.arg("id"), nav) }
                    AddRefresh(this, "gamingpc/{id}") { GamingPcScreen(it.arg("id"), nav) }
                    AddRefresh(this, "gamesgrid/{id}") { GamesGridScreen(it.arg("id"), nav) }
                    AddRefresh(this, "ai/{id}") { AiScreen(it.arg("id"), nav) }   // 2.88 AI page
                    AddRefresh(this, "inbox/{id}") { InboxScreen(it.arg("id"), nav) }   // 2.89 downloads inbox
                    AddRefresh(this, "screens/{id}") { ScreenViewerScreen(it.arg("id"), nav) }   // 2.92 native screens
                    AddRefresh(this, "aichats/{id}") { AiChatListScreen(it.arg("id"), nav) }   // 2.92 local AI chat
                    AddRefresh(this, "workshop/{id}") { WorkshopScreen(it.arg("id"), nav) }   // 2.95 AI workshop
                    AddRefresh(this, "aichat/{id}/{cid}") { AiChatScreen(it.arg("id"), it.arg("cid"), nav) }
                    AddRefresh(this, "aimodels/{id}") { ModelManagerScreen(it.arg("id"), nav) }
                    AddRefresh(this, "mediaimport/{id}") { MediaImportScreen(it.arg("id"), nav) }   // 3.26 AI media-list import
                    AddRefresh(this, "opencode/{id}") { OpenCodeScreen(it.arg("id"), nav) }
                    AddRefresh(this, "queue/{id}") { QueueEditorScreen(it.arg("id"), nav) }
                    AddRefresh(this, "claudectl/{id}") { ClaudeControlScreen(it.arg("id"), nav) }   // 2.97 AI control: drive this Claude session
                    AddRefresh(this, "autosubs/{id}") { AutoSubsScreen(it.arg("id"), nav) }
                    AddRefresh(this, "homelights/{id}") { HomeLightsScreen(it.arg("id"), nav) }
                    AddRefresh(this, "homeaway/{id}") { HomeAwayScreen(it.arg("id"), nav) }
                    AddRefresh(this, "security/{id}") { SecurityCenterScreen(it.arg("id"), nav) }
                    // A "View" on an unknown-device alert lands here with the MAC already picked, so the
                    // Mark-as-known dialog is waiting instead of the Overview tab.
                    AddRefresh(this, "security/{id}/{mac}") { SecurityCenterScreen(it.arg("id"), nav, it.arg("mac")) }
                    AddRefresh(this, "movies/{id}") { MoviesScreen(it.arg("id"), nav) }
                    AddRefresh(this, "series/{id}") { SeriesScreen(it.arg("id"), nav) }
                    AddRefresh(this, "radarr/{id}") { RadarrScreen(it.arg("id"), nav) }
                    AddRefresh(this, "radarrsearch/{id}") { RadarrSearchScreen(it.arg("id"), nav) }
                    AddRefresh(this, "arr/{id}/{app}") { RadarrScreen(it.arg("id"), nav, it.arg("app")) }
                    AddRefresh(this, "arrsearch/{id}/{app}") { RadarrSearchScreen(it.arg("id"), nav, it.arg("app")) }
                    AddRefresh(this, "find/{id}?q={q}", arguments = listOf(navArgument("q") { type = NavType.StringType; defaultValue = "" })) {
                        FindScreen(it.arg("id"), nav, it.arg("q"))
                    }   // 2.69 Find anything (Base)
                    AddRefresh(this, "getmovie?q={q}", arguments = listOf(navArgument("q") { type = NavType.StringType; defaultValue = "" })) {
                        GetMovieScreen(it.arguments?.getString("q").orEmpty().let(Uri::decode), nav)   // 2.69 share -> Radarr
                    }
                    AddRefresh(this, "jfplay/{id}/{iid}?start={start}&next={next}&nextStart={nextStart}", arguments = listOf(
                        navArgument("start") { type = NavType.LongType; defaultValue = 0L },
                        navArgument("next") { type = NavType.StringType; defaultValue = "" },
                        navArgument("nextStart") { type = NavType.LongType; defaultValue = 0L })) {
                        JellyfinPlayerScreen(it.arg("id"), it.arg("iid"), it.arguments?.getLong("start") ?: 0L, nav,
                            it.arg("next"), it.arguments?.getLong("nextStart") ?: 0L)
                    }
                    AddRefresh(this, "procs/{id}") { ProcessesScreen(it.arg("id"), nav) }
                    AddRefresh(this, "convert/{id}?root={root}&path={path}", arguments = listOf(
                        navArgument("root") { defaultValue = "" }, navArgument("path") { defaultValue = "" })) {
                        ConvertScreen(it.arg("id"), nav, it.arg("root"), it.arg("path"))
                    }
                    AddRefresh(this, "retro/{id}") { RetroHome(it.arg("id"), nav) }
                    AddRefresh(this, "retrosys/{id}/{sys}") { RetroSystemScreen(it.arg("id"), it.arg("sys"), nav) }
                    AddRefresh(this, "retrogame/{id}/{sys}/{rom}") { RetroGameScreen(it.arg("id"), it.arg("sys"), it.arg("rom"), nav) }
                    AddRefresh(this, "srv/{id}/{page}") { ServerPage(it.arg("id"), it.arg("page"), nav) }
                    AddRefresh(this, "people/{id}") { PeopleScreen(it.arg("id"), nav) }
                    AddRefresh(this, "appupdates/{id}") { AppUpdatesScreen(it.arg("id"), nav) }
                    AddRefresh(this, "passwords/{id}") { PasswordsScreen(it.arg("id"), nav) }
                    AddRefresh(this, "vault/{id}") { VaultHubScreen(it.arg("id"), nav) }
                    AddRefresh(this, "pairwords/{id}") { PairWordsScreen(it.arg("id"), nav) }
                    AddRefresh(this, "logs/{id}") { LogsScreen(it.arg("id"), nav) }
                    AddRefresh(this, "backups/{id}") { BackupsScreen(it.arg("id"), nav) }
                    AddRefresh(this, "alertrules/{id}") { AlertRulesScreen(it.arg("id"), nav) }
                    AddRefresh(this, "albums/{id}") { AlbumsScreen(it.arg("id"), nav) }
                    AddRefresh(this, "album/{id}/{aid}") { AlbumScreen(it.arg("id"), it.arg("aid"), nav) }
                    AddRefresh(this, "shares/{id}") { SharesScreen(it.arg("id"), nav, all = false) }
                    AddRefresh(this, "allshares/{id}") { SharesScreen(it.arg("id"), nav, all = true) }
                    AddRefresh(this, "backupsnaps/{id}/{pid}") { BackupSnapshotsScreen(it.arg("id"), it.arg("pid"), nav) }
                    AddRefresh(this, "modules/{id}") { ModulesScreen(it.arg("id"), nav) }
                    AddRefresh(this, "container/{id}/{name}") { ContainerScreen(it.arg("id"), it.arg("name"), nav) }
                    AddRefresh(this, "job/{id}/{job}") { JobScreen(it.arg("id"), it.arg("job"), nav) }
                }
                // 2026-12-06 (idea 9, owner pick): pull down from the top edge of a main page = search everything
                // 2026-12-07 (pick 37): focus mode hides everything floating; a small pill at the top leaves it
                if (Hub.entries.any { it.route == route } && !FocusMode.on) { PullDownSearch(nav); StatusIsland(nav) }   // ideas 9/16, status island, ideas 20 + 10
                if (Hub.entries.any { it.route == route } && !FocusMode.on) DropEdgeTab()   // 2026-12-08: drop anything, orange tab on the side
                FocusExitPill()
                }
                NowPlayingBar(nav, route)   // 2.89: what is reading aloud, on every screen
                AlertUndoBar()
                // The Base / Library / Locate / Command / Server bar on the five main screens.
                if (Hub.entries.any { it.route == route } && !FocusMode.on) HubBar(route, onRoute = { r -> nav.navigate(r) }) { h -> if (h.route == route) HubReselect.bump(h.route) else nav.toHub(h) }   // nav pick 2: re-tap the live tab = scroll to top
                }
            } }   // ComfortProvider (text size), HomelabTheme
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        openServer.value = intent.getStringExtra(Alerts.EXTRA_SERVER)
        route(intent)
    }

    /** What another app sent: a torrent, files or text / a link ("Send to Homelab"). */
    private fun route(i: Intent?) {
        i?.getStringExtra("go")?.let { widgetGo.value = it; i.removeExtra("go"); return }
        if (i == null) return
        NfcTags.token(i)?.let { NfcTags.tapped(it); return }     // 2026-12-19: a Homelab tag was held to the phone
        val text = i.getStringExtra(Intent.EXTRA_TEXT).orEmpty() + " " + (i.dataString ?: "")
        // 2026-12-07: a 2FA setup QR scanned with the phone's camera (or a shared otpauth link) opens the Authenticator
        Regex("otpauth(-migration)?://\\S+").find(text)?.let { OtpIntake.pending = it.value; widgetGo.value = "authenticator"; return }
        TorrentShare.MAGNET.find(text)?.let { TorrentShare.magnet = it.value; TorrentShare.file = null; sharedTorrent.value++; return }
        @Suppress("DEPRECATION")
        val uri: Uri? = if (i.action == Intent.ACTION_SEND) i.getParcelableExtra(Intent.EXTRA_STREAM) else i.data
        if (uri != null && uri.scheme != "magnet") {
            // PHONE-10 / PHONE-BUG-04: a content:// .torrent can be large; never read it on the UI thread.
            lifecycleScope.launch(Dispatchers.IO) {
                val file = TorrentShare.readTorrent(applicationContext, uri, i.type)
                withContext(Dispatchers.Main) {
                    if (file != null) {
                        TorrentShare.file = file
                        TorrentShare.magnet = null
                        sharedTorrent.value++
                    } else routeShare(i)
                }
            }
            return
        }
        routeShare(i)
    }

    /** Files or text from another app (the non-torrent part of [route]). */
    private fun routeShare(i: Intent) {
        if (i.action == Intent.ACTION_SEND || i.action == Intent.ACTION_SEND_MULTIPLE) {
            @Suppress("DEPRECATION")
            val uris: List<Uri> = if (i.action == Intent.ACTION_SEND_MULTIPLE) i.getParcelableArrayListExtra<Uri>(Intent.EXTRA_STREAM).orEmpty()
                else listOfNotNull(i.getParcelableExtra(Intent.EXTRA_STREAM))
            val text = i.getStringExtra(Intent.EXTRA_TEXT)
            if (uris.isEmpty() && text.isNullOrBlank()) return
            SendShare.uris = uris
            SendShare.text = if (uris.isEmpty()) text else null
            sendTo.value++
        }
    }
}

private fun NavBackStackEntry.arg(name: String) = Uri.decode(arguments?.getString(name) ?: "")
