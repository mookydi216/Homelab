package dev.homelab.phone

import androidx.lifecycle.lifecycleScope
import android.net.Uri
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.material3.Text
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavBackStackEntry
import androidx.navigation.NavHostController
import androidx.navigation.NavType
import androidx.navigation.compose.NavHost
import androidx.navigation.compose.rememberNavController
import androidx.navigation.navArgument
import kotlinx.coroutines.launch

/**
 * The small separate install (R15): the same pairing and web session as the phone app, but only ONE tool - the book
 * reader, the Claude chat, the Notes or the Gallery (BuildConfig.TOOL). First start: pair with the server, sign in to your account, open the tool.
 */
class MainActivity : ComponentActivity() {
    // The install prompt of an update opens straight away only while the app is on screen (else it is just a notification)
    override fun onStart() { super.onStart(); Repo.foreground = true }
    override fun onStop() { Repo.foreground = false; super.onStop() }

    override fun onCreate(savedInstanceState: Bundle?) {
        enableEdgeToEdge()
        super.onCreate(savedInstanceState)
        // Review LITE-02: warm only what this one tool needs, once per start - the account session for the
        // account-backed tools and one no-wait status sync of the first server - not the full phone app's sync.
        lifecycleScope.launch {
            val s = Repo.servers.value.firstOrNull() ?: return@launch
            if (BuildConfig.TOOL in setOf("notes", "gallery", "reader", "music"))
                runCatching { Repo.ensureSession(s.id) }
            runCatching { Repo.syncOnce(s, quiet = true, waitSeconds = 0) }
        }
        setContent {
            HomelabTheme { ComfortProvider {
                val nav = rememberNavController()
                DisposableEffect(nav) {
                    AppNavigator.nav = nav
                    onDispose { if (AppNavigator.nav === nav) AppNavigator.nav = null }
                }
                // 2026-11-23 review: the default 700 ms fade made every page feel slow - quick fade + small slide instead
                NavHost(nav, startDestination = "home", modifier = Modifier.fillMaxSize().navigationBarsPadding(),  // clear of the phone's own buttons
                    enterTransition = { androidx.compose.animation.fadeIn(androidx.compose.animation.core.tween(200)) +
                        androidx.compose.animation.slideInHorizontally(androidx.compose.animation.core.tween(220)) { it / 12 } },
                    exitTransition = { androidx.compose.animation.fadeOut(androidx.compose.animation.core.tween(150)) },
                    popEnterTransition = { androidx.compose.animation.fadeIn(androidx.compose.animation.core.tween(200)) },
                    popExitTransition = { androidx.compose.animation.fadeOut(androidx.compose.animation.core.tween(150)) +
                        androidx.compose.animation.slideOutHorizontally(androidx.compose.animation.core.tween(200)) { it / 12 } }) {
                    LiteRefresh(this, "home") { LiteHome(nav) }
                    LiteRefresh(this, "add") { AddServerScreen(nav) }
                    LiteRefresh(this, "settings") { MiniSettingsScreen(nav) }
                    LiteRefresh(this, "profile/{id}") { ProfileLoginScreen(it.arg("id"), nav) }
                    LiteRefresh(this, "askaccount/{id}") { AskAccountScreen(it.arg("id"), nav) }
                    LiteRefresh(this, "welcome/{id}") { WelcomeScreen(it.arg("id"), nav) }
                    LiteRefresh(this, "library/{id}/{kind}") { LibraryScreen(it.arg("id"), it.arg("kind"), nav) }
                    // Books mini app: Manga is its own area alongside Books (chapters live in Books/Manga on the server).
                    LiteRefresh(this, "manga/{id}") { MangaScreen(it.arg("id"), nav) }
                    // Local AI mini app: the chat list, a conversation and the model picker are shared phone screens.
                    LiteRefresh(this, "aichats/{id}") { AiChatListScreen(it.arg("id"), nav) }
                    LiteRefresh(this, "aichat/{id}/{cid}") { AiChatScreen(it.arg("id"), it.arg("cid"), nav) }
                    LiteRefresh(this, "aimodels/{id}") { ModelManagerScreen(it.arg("id"), nav) }
                    LiteRefresh(this, "play/{id}/{kind}/{iid}") { PlayerScreen(it.arg("id"), it.arg("kind"), it.arg("iid"), nav) }
                    LiteRefresh(this, "read/{id}/{kind}/{iid}?series={series}",
                        arguments = listOf(navArgument("series") { type = NavType.StringType; defaultValue = "" })) {
                        // Manga needs its own page-by-page reader; the shared ReaderScreen would ask the server
                        // for /v1/library/books/<manga-id>/read and say the chapter is no longer on the server.
                        val kind = it.arg("kind")
                        if (kind == "manga") MangaReaderScreen(it.arg("id"), it.arg("iid"), nav, it.arg("series"))
                        else ReaderScreen(it.arg("id"), it.arg("iid"), nav, kind)
                    }
                    LiteRefresh(this, "notes/{id}") { NotesScreen(it.arg("id"), nav) }
                    LiteRefresh(this, "note/{id}/{nid}") { NoteEditorScreen(it.arg("id"), it.arg("nid"), nav) }
                    // Homelab Gallery: the phone app's own photo screens (month grid + editor, albums, faces, search, upload)
                    LiteRefresh(this, "gallery/{id}?select={select}", arguments = listOf(navArgument("select") { type = NavType.IntType; defaultValue = 0 })) {
                        GalleryScreen(it.arg("id"), nav, tools = (it.arguments?.getInt("select") ?: 0) == 1)
                    }
                    LiteRefresh(this, "albums/{id}") { AlbumsScreen(it.arg("id"), nav) }
                    LiteRefresh(this, "album/{id}/{aid}") { AlbumScreen(it.arg("id"), it.arg("aid"), nav) }
                    LiteRefresh(this, "people/{id}") { PeopleScreen(it.arg("id"), nav) }
                    LiteRefresh(this, "camera/{id}") { CameraScreen(it.arg("id"), nav) }
                    LiteRefresh(this, "sync/{id}") { SyncScreen(it.arg("id"), nav) }
                    LiteRefresh(this, "panel/{id}/{pid}") { PanelScreen(it.arg("id"), it.arg("pid"), nav) }
                    LiteRefresh(this, "convert/{id}?root={root}&path={path}", arguments = listOf(
                        navArgument("root") { type = NavType.StringType; defaultValue = "" },
                        navArgument("path") { type = NavType.StringType; defaultValue = "" })) {
                        ConvertScreen(it.arg("id"), nav, it.arg("root"), it.arg("path"))
                    }
                    // Music + Video mini apps (2026-11-23) - and every page their screens can open, so no button leads nowhere
                    LiteRefresh(this, "video/{id}") { LiteVideo(it.arg("id"), nav) }
                    LiteRefresh(this, "readhub/{id}") { LiteRead(it.arg("id"), nav) }
                    LiteRefresh(this, "audiobooks/{id}") { AudiobooksScreen(it.arg("id"), nav) }
                    LiteRefresh(this, "search/{id}/{kind}") { SearchScreen(it.arg("id"), it.arg("kind"), nav) }
                    LiteRefresh(this, "foryou/{id}/{kind}") { ForYouScreen(it.arg("id"), it.arg("kind"), nav) }
                    LiteRefresh(this, "mangadetail/{id}/{mid}") { MangaDetailsScreen(it.arg("id"), it.arg("mid"), nav) }
                    LiteRefresh(this, "recommend/{id}/{kind}") { RecommendScreen(it.arg("id"), it.arg("kind"), nav) }
                    LiteRefresh(this, "pages/{id}") { SavedPagesScreen(it.arg("id"), nav) }
                    LiteRefresh(this, "bookdetail/{id}/{mode}/{key}") { BookDetailsScreen(it.arg("id"), it.arg("mode"), it.arg("key"), nav) }
                    LiteRefresh(this, "bookseries/{id}/{name}") { BookSeriesScreen(it.arg("id"), it.arg("name"), nav) }
                    LiteRefresh(this, "queue/{id}") { QueueEditorScreen(it.arg("id"), nav) }
                    LiteRefresh(this, "surround/{id}") { SurroundScreen(it.arg("id"), nav) }
                    LiteRefresh(this, "arr/{id}/{app}") { RadarrScreen(it.arg("id"), nav, it.arg("app")) }
                    LiteRefresh(this, "radarr/{id}") { RadarrScreen(it.arg("id"), nav) }
                    LiteRefresh(this, "movies/{id}") { MoviesScreen(it.arg("id"), nav) }
                    LiteRefresh(this, "series/{id}") { SeriesScreen(it.arg("id"), nav) }
                    LiteRefresh(this, "anime/{id}") { AnimeScreen(it.arg("id"), nav, downloadsOnly = false) }
                    LiteRefresh(this, "animedownloads/{id}") { AnimeScreen(it.arg("id"), nav, downloadsOnly = true) }
                    LiteRefresh(this, "videowatcher/{id}") { VideoWatcherScreen(it.arg("id"), nav) }
                    LiteRefresh(this, "jfdetail/{id}/{iid}") { JfDetailScreen(it.arg("id"), it.arg("iid"), nav) }
                    LiteRefresh(this, "mediadata/{id}/{app}/{key}?anime={anime}", arguments = listOf(navArgument("anime") { type = NavType.IntType; defaultValue = 0 })) {
                        MediaDetailsScreen(it.arg("id"), it.arg("app"), it.arg("key"), it.arguments?.getInt("anime") == 1, nav)
                    }
                    LiteRefresh(this, "jfplay/{id}/{iid}?start={start}&next={next}&nextStart={nextStart}", arguments = listOf(
                        navArgument("start") { type = NavType.LongType; defaultValue = 0L },
                        navArgument("next") { type = NavType.StringType; defaultValue = "" },
                        navArgument("nextStart") { type = NavType.LongType; defaultValue = 0L })) {
                        JellyfinPlayerScreen(it.arg("id"), it.arg("iid"), it.arguments?.getLong("start") ?: 0L, nav,
                            it.arg("next"), it.arguments?.getLong("nextStart") ?: 0L)
                    }
                    LiteRefresh(this, "getmovie?q={q}", arguments = listOf(navArgument("q") { type = NavType.StringType; defaultValue = "" })) {
                        GetMovieScreen(it.arguments?.getString("q").orEmpty().let(Uri::decode), nav)
                    }
                    LiteRefresh(this, "web/{id}/{page}?mgr={mgr}", arguments = listOf(navArgument("mgr") { type = NavType.IntType; defaultValue = 0 })) {
                        WebToolScreen(it.arg("id"), it.arg("page"), it.arguments?.getInt("mgr") != 0, nav)
                    }
                    // App audit 2026-11-29: screens shared with the full app have buttons that lead to pages a mini
                    // app does not include; navigating there crashed the mini app. Each such page now opens a small
                    // "this is in the full Homelab app" screen instead.
                    FULL_APP_ONLY.forEach { pattern ->
                        val queryArgs = Regex("\\{(\\w+)\\}").findAll(pattern.substringAfter('?', "")).map { m -> m.groupValues[1] }.toList()
                        LiteRefresh(this, pattern, arguments = queryArgs.map { a -> navArgument(a) { type = NavType.StringType; nullable = true; defaultValue = null } }) {
                            FullAppOnlyScreen(pattern.substringBefore('/').substringBefore('?'), nav)
                        }
                    }
                }
            } }   // ComfortProvider, HomelabTheme
        }
    }
}

private fun NavBackStackEntry.arg(name: String) = Uri.decode(arguments?.getString(name) ?: "")

/** Full-app pages a mini app's shared screens can link to (generated from the phone NavHost, 2026-11-29). */
private val FULL_APP_ONLY = listOf(
    "servers",
    "locate",
    "libraryhub",
    "watchhub",
    "downloadshub/{id}",
    "photoshub/{id}",
    "machines/{id}",
    "health/{id}",
    "serversettings/{id}",
    "managerhub/{id}",
    "aihub/{id}",
    "scandoc/{id}",
    "alertsinbox/{id}",
    "mangahub",
    "fileshub",
    "sgroup/{id}/{g}",
    "prowlarr/{id}",
    "command",
    "serverhub",
    "server/{id}?tab={tab}",
    "protect/{id}",
    "actionsedit/{id}",
    "compute/{id}",
    "tools/{id}",
    "tv/{id}",
    "savepage?url={url}",
    "ytshare?url={url}",
    "page/{id}/{pid}",
    "guides",
    "getapps/{id}",
    "astro/{id}",
    "cloud/{id}",
    "manager/{id}",
    "locator/{id}",
    "storage/{id}",
    "ssh/{id}",
    "allclouds/{id}",
    "accounts/{id}",
    "terminal/{id}?run={run}",
    "files/{id}",
    "programs/{id}",
    "program/{id}/{kind}",
    "fplay/{id}?root={root}&path={path}&size={size}&kind={kind}",
    "downloads/{id}",
    "torrentadd",
    "sendto",
    "downloaded",
    "offlinevideo/{id}",
    "dupes/{id}",
    "briefing/{id}",
    "ask/{id}",
    "memos/{id}",
    "subtitles/{id}",
    "gamingpc/{id}",
    "gamesgrid/{id}",
    "ai/{id}",
    "inbox/{id}",
    "screens/{id}",
    "workshop/{id}",
    "mediaimport/{id}",
    "opencode/{id}",
    "claudectl/{id}",
    "autosubs/{id}",
    "homelights/{id}",
    "homeaway/{id}",
    "security/{id}",
    "security/{id}/{mac}",
    "radarrsearch/{id}",
    "arrsearch/{id}/{app}",
    "find/{id}?q={q}",
    "procs/{id}",
    "retro/{id}",
    "retrosys/{id}/{sys}",
    "retrogame/{id}/{sys}/{rom}",
    "srv/{id}/{page}",
    "appupdates/{id}",
    "passwords/{id}",
    "vault/{id}",
    "pairwords/{id}",
    "logs/{id}",
    "backups/{id}",
    "alertrules/{id}",
    "shares/{id}",
    "allshares/{id}",
    "backupsnaps/{id}/{pid}",
    "modules/{id}",
    "container/{id}/{name}",
    "job/{id}/{job}"
)

@Composable
private fun FullAppOnlyScreen(page: String, nav: NavHostController) {
    val ctx = androidx.compose.ui.platform.LocalContext.current
    val full = remember { ctx.packageManager.getLaunchIntentForPackage("dev.homelab.phone") }
    Column(Modifier.fillMaxSize().statusBarsPadding().padding(24.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
        Text("This page is in the full Homelab app", fontSize = 20.sp)
        Text(if (full != null) "“${page.replaceFirstChar { it.uppercase() }}” is not part of this mini app. Open Homelab to use it."
             else "“${page.replaceFirstChar { it.uppercase() }}” is not part of this mini app. Install the full Homelab app from your server to use it.",
            fontSize = 14.sp)
        if (full != null) HlButton("Open Homelab", fill = true) { runCatching { ctx.startActivity(full) } }
        HlButton("Back", fill = true) { nav.popBackStack() }
    }
}

private var autoOpened = false

/** The book reader is native; Claude chat is the server's web page, already signed in. */
private fun openTool(nav: NavHostController, id: String, isManager: Boolean) {
    if (BuildConfig.TOOL == "reader") nav.navigate("readhub/${Uri.encode(id)}")
    else if (BuildConfig.TOOL == "gallery") nav.navigate("gallery/${Uri.encode(id)}")
    else if (BuildConfig.TOOL == "notes") nav.navigate("notes/${Uri.encode(id)}")
    else if (BuildConfig.TOOL == "localai") nav.navigate("aichats/${Uri.encode(id)}")
    else if (BuildConfig.TOOL == "music") nav.navigate("library/${Uri.encode(id)}/music")
    else if (BuildConfig.TOOL == "video") nav.navigate("video/${Uri.encode(id)}")
    else nav.navigate("web/${Uri.encode(id)}/${BuildConfig.TOOL}?mgr=${if (isManager) 1 else 0}")
}

@Composable
private fun LiteHome(nav: NavHostController) {
    val servers by Repo.servers.collectAsState()
    val s = ActiveServer.get(servers)
    var isManager by remember(s?.id) { mutableStateOf(false) }
    var ocNote by remember(s?.id) { mutableStateOf<String?>(null) }   // Local AI mini app: permanent OpenCode session
    var ocBusy by remember(s?.id) { mutableStateOf(false) }
    val ocScope = rememberCoroutineScope()
    // a manager phone can enter as the manager; everyone else signs in to their account once (the app remembers it)
    var roleKnown by remember(s?.id) { mutableStateOf(false) }
    LaunchedEffect(s?.id) { s?.let { runCatching { isManager = Repo.managerState(it.id)?.optBoolean("is_manager") == true }; roleKnown = true } }
    // opening the app goes straight in (once per launch); back lands here, where "Use another account" lives
    LaunchedEffect(roleKnown) {
        if (s != null && roleKnown && !autoOpened && (isManager || Repo.savedLoginName(s.id) != null)) {
            autoOpened = true
            openTool(nav, s.id, isManager)
        }
    }
    val ctx = androidx.compose.ui.platform.LocalContext.current
    LaunchedEffect(s?.id) { s?.let { Updater.peek(ctx, it) } }  // is a newer version on the server?
    Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(20.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp)) {
        UpdateBanner()
        HlHeader("Homelab", BuildConfig.TOOL.let { when (it) { "reader" -> "Books"; "notes" -> "Notes"; "gallery" -> "Gallery"; "localai" -> "Local AI"; "music" -> "Music"; "video" -> "Video"; else -> "Claude" } })
        if (s == null) {
            Text("Pair this app with your server first. You need the pairing words from the server's owner.")
            HlButton("Pair with a server", fill = true) { nav.navigate("add") }
        } else {
            val signedIn = Repo.savedLoginName(s.id) != null
            Text(s.name + if (isManager) " · manager" else if (signedIn) " · signed in as ${Repo.savedLoginName(s.id)}" else "")
            if (!isManager && !signedIn) HlButton("Sign in to your account", fill = true) { nav.navigate("profile/" + Uri.encode(s.id)) }
            else HlButton("Open", fill = true) { openTool(nav, s.id, isManager) }
            if (BuildConfig.TOOL == "localai") {
                HlButton(if (ocBusy) "Starting OpenCode…" else "Start OpenCode session", fill = true, enabled = !ocBusy) {
                    ocBusy = true
                    ocScope.launch {
                        runCatching { Repo.ocStart(s.id) }
                            .onSuccess { r ->
                                ocNote = r?.optString("message").orEmpty().ifBlank {
                                    "OpenCode is running in the background."
                                }
                            }
                            .onFailure { ocNote = it.message ?: "Could not start OpenCode" }
                        ocBusy = false
                    }
                }
                ocNote?.let { Text(it, fontSize = 12.sp) }
                Text("Keeps running after this mini app or any window is closed.", fontSize = 12.sp)
            }
            if (BuildConfig.TOOL == "reader") HlButton("Audiobooks — every one, play or delete") {
                nav.navigate("audiobooks/" + Uri.encode(s.id))
            }
            if (!isManager && signedIn) HlButton("Use another account") { Repo.profileLogout(s.id); nav.navigate("profile/" + Uri.encode(s.id)) }
        }
        HlButton("Settings") { nav.navigate("settings") }
    }
}


/** Homelab Video: the full app's Watch place - Films, Series, Anime and YouTube tabs - as its own install. */
@Composable
private fun LiteVideo(id: String, nav: NavHostController) {
    var isManager by remember(id) { mutableStateOf(ManagerCache.get(id)) }
    LaunchedEffect(id) { runCatching { isManager = Repo.managerState(id)?.optBoolean("is_manager") == true } }
    val tabs = buildList {
        add("movies" to "Films"); add("series" to "Series")
        // 2026-11-23 (owner): accounts allowed anime see it too
        if (isManager || Access.account(id, "anime")) add("anime" to "Anime")
        add("youtube" to "YouTube")
    }
    var tab by androidx.compose.runtime.saveable.rememberSaveable { mutableStateOf("movies") }
    Column(Modifier.fillMaxSize().statusBarsPadding()) {
        Box(Modifier.padding(horizontal = 16.dp, vertical = 6.dp)) { ChipRow { tabs.forEach { (k, l) -> HlChip(l, tab == k) { tab = k } } } }
        androidx.compose.runtime.CompositionLocalProvider(LocalInHub provides true) {
            Box(Modifier.fillMaxSize()) {
                when (tab) {
                    "series" -> SeriesScreen(id, nav)
                    "anime" -> AnimeScreen(id, nav)
                    "youtube" -> VideoWatcherScreen(id, nav)
                    else -> MoviesScreen(id, nav)
                }
            }
        }
    }
}


/** Homelab Books (owner request 2026-11-23): Books and Manga side by side, like the full app's Read page. */
@Composable
private fun LiteRead(id: String, nav: NavHostController) {
    var tab by androidx.compose.runtime.saveable.rememberSaveable { mutableStateOf("books") }
    androidx.activity.compose.BackHandler(enabled = tab != "books") { tab = "books" }
    Column(Modifier.fillMaxSize().statusBarsPadding()) {
        Box(Modifier.padding(horizontal = 16.dp, vertical = 6.dp)) {
            ChipRow { listOf("books" to "Books", "manga" to "Manga").forEach { (k, l) -> HlChip(l, tab == k) { tab = k } } }
        }
        androidx.compose.runtime.CompositionLocalProvider(LocalInHub provides true) {
            Box(Modifier.fillMaxSize()) {
                if (tab == "manga") MangaScreen(id, nav, embedded = true) else LibraryScreen(id, "books", nav)
            }
        }
    }
}
