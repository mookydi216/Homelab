package dev.homelab.phone

import android.annotation.SuppressLint
import android.content.ComponentName
import android.content.ContentValues
import android.content.Context
import android.content.Intent
import android.content.ServiceConnection
import android.os.Build
import android.os.IBinder
import android.provider.MediaStore
import android.webkit.CookieManager
import android.webkit.PermissionRequest
import android.webkit.URLUtil
import android.webkit.WebChromeClient
import android.webkit.WebResourceRequest
import android.webkit.WebStorage
import android.webkit.WebView
import android.webkit.WebViewClient
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.navigation.NavHostController
import androidx.webkit.ProxyConfig
import androidx.webkit.ProxyController
import androidx.webkit.WebViewCompat
import androidx.webkit.WebViewFeature
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONObject
import org.torproject.jni.TorService
import java.net.InetSocketAddress
import java.net.Proxy
import java.net.Socket
import java.net.URL
import java.net.URLEncoder

/*
 * 2026-11-30 (owner: "Make the tor browser be a full phone version, not a screen share"; Tor engine = Both).
 * A real browser on the phone (tabs, address bar, downloads) whose traffic goes through Tor:
 *  1. the server's small Tor proxy (tools/services/tor-proxy, port 9050) at the address the app already uses for the
 *     server - home Wi-Fi first, then Tailscale;
 *  2. otherwise Tor running inside the app (Guardian Project tor-android).
 * Every request of the WebView goes through that SOCKS5 proxy (ProxyController override, no direct fallback); the
 * browser refuses to open pages when the override is not available or the Tor check fails. WebRTC is removed from
 * pages (its UDP would bypass the proxy), other apps' links are not opened, and cookies, cache and history are wiped
 * when the screen closes. Not as hardened as the official Tor Browser (no letterboxing / font fingerprint guards).
 */

internal object TorUi {
    const val UA = "Mozilla/5.0 (Windows NT 10.0; rv:128.0) Gecko/20100101 Firefox/128.0"
    const val SEARCH = "https://duckduckgogg42xjoc72x3sjasowoarfbgcmvfimaftt6twagswzczad.onion/"

    /** What was typed -> an address: a URL as is, a bare host gets a scheme (http for .onion), words are a search. */
    fun normalize(input: String): String {
        val t = input.trim()
        if (t.isEmpty()) return ""
        if (Regex("^(https?)://", RegexOption.IGNORE_CASE).containsMatchIn(t)) return t
        val host = t.substringBefore('/').substringBefore(':')
        if (t.contains(' ') || !host.contains('.')) return SEARCH + "?q=" + URLEncoder.encode(t, "UTF-8")
        return (if (host.lowercase().endsWith(".onion")) "http://" else "https://") + t
    }

    fun hostOf(url: String): String? =
        url.substringAfter("//", "").substringBefore('/').substringBefore(':').takeIf { it.isNotBlank() }

    /** The server's addresses the phone may use for its Tor proxy: home Wi-Fi first, then Tailscale. */
    fun candidates(lanUrl: String, tsUrl: String): List<String> = listOfNotNull(hostOf(lanUrl), hostOf(tsUrl)).distinct()

    fun bootstrapPct(info: String?): Int =
        Regex("PROGRESS=(\\d+)").find(info.orEmpty())?.groupValues?.get(1)?.toIntOrNull() ?: 0

    /** Only web pages open inside the Tor browser; intent:, market:, tel: ... never leave it. */
    fun allowed(url: String): Boolean = url.startsWith("http://", true) || url.startsWith("https://", true) || url == "about:blank"
}

internal object TorEngine {
    data class Route(val host: String, val port: Int, val onPhone: Boolean)

    @Volatile private var svc: TorService? = null
    private var conn: ServiceConnection? = null

    private fun tcpOpen(host: String, port: Int, ms: Int): Boolean =
        runCatching { Socket().use { it.connect(InetSocketAddress(host, port), ms) }; true }.getOrDefault(false)

    suspend fun viaServer(id: String): Route? = withContext(Dispatchers.IO) {
        val s = Repo.server(id) ?: return@withContext null
        val port = runCatching { (Repo.callAny(id, "POST", "/v1/tor/start", JSONObject(), timeout = 60_000) as? JSONObject)?.optInt("socks_port") }
            .getOrNull()?.takeIf { it > 0 } ?: 9050
        TorUi.candidates(s.lanUrl, s.tsUrl).firstOrNull { tcpOpen(it, port, 1_500) }?.let { Route(it, port, false) }
    }

    suspend fun onPhone(ctx: Context, status: (String) -> Unit): Route? {
        val app = ctx.applicationContext
        if (conn == null) {
            val c = object : ServiceConnection {
                override fun onServiceConnected(name: ComponentName?, binder: IBinder?) { svc = (binder as? TorService.LocalBinder)?.service }
                override fun onServiceDisconnected(name: ComponentName?) { svc = null }
            }
            conn = c
            withContext(Dispatchers.Main) { app.bindService(Intent(app, TorService::class.java), c, Context.BIND_AUTO_CREATE) }
        }
        repeat(360) {
            val s = svc
            if (s != null) {
                val port = runCatching { s.socksPort }.getOrDefault(0)
                val pct = TorUi.bootstrapPct(runCatching { s.getInfo("status/bootstrap-phase") }.getOrNull())
                status("Starting Tor on this phone… $pct%")
                if (port > 0 && pct >= 100) return Route("127.0.0.1", port, true)
            }
            delay(500)
        }
        return null
    }

    fun stopPhone(ctx: Context) {
        conn?.let { runCatching { ctx.applicationContext.unbindService(it) } }
        conn = null
        svc = null
    }

    /** New circuits for new connections (only for Tor on the phone; the server's Tor isolates per client already). */
    fun newIdentity(): Boolean = runCatching {
        val c = svc?.torControlConnection ?: return false
        c.signal("NEWNYM")
        true
    }.getOrDefault(false)

    fun proxy(r: Route) = Proxy(Proxy.Type.SOCKS, InetSocketAddress.createUnresolved(r.host, r.port))

    /** Asks check.torproject.org through the route: the exit address, or null when the traffic is NOT Tor. */
    suspend fun check(r: Route): String? = withContext(Dispatchers.IO) {
        runCatching {
            val c = URL("https://check.torproject.org/api/ip").openConnection(proxy(r))
            c.connectTimeout = 60_000; c.readTimeout = 60_000
            c.setRequestProperty("User-Agent", TorUi.UA)
            val j = JSONObject(c.getInputStream().bufferedReader().use { it.readText() })
            if (j.optBoolean("IsTor")) j.optString("IP") else null
        }.getOrNull()
    }

    fun applyProxy(r: Route, ready: () -> Unit): Boolean {
        if (!WebViewFeature.isFeatureSupported(WebViewFeature.PROXY_OVERRIDE)) return false
        val cfg = ProxyConfig.Builder().addProxyRule("socks5://${r.host}:${r.port}").build()   // no direct fallback
        ProxyController.getInstance().setProxyOverride(cfg, { it.run() }) { ready() }
        return true
    }

    fun clearProxy() {
        if (WebViewFeature.isFeatureSupported(WebViewFeature.PROXY_OVERRIDE))
            runCatching { ProxyController.getInstance().clearProxyOverride({ it.run() }) {} }
    }

    /** Download one file through Tor into the phone's Downloads/Tor folder. Returns a short message. */
    suspend fun downloadToPhone(ctx: Context, r: Route, url: String, name: String, mime: String?): String = withContext(Dispatchers.IO) {
        runCatching {
            val c = URL(url).openConnection(proxy(r))
            c.connectTimeout = 60_000; c.readTimeout = 120_000
            c.setRequestProperty("User-Agent", TorUi.UA)
            val type = mime?.takeIf { it.isNotBlank() } ?: c.contentType ?: "application/octet-stream"
            if (Build.VERSION.SDK_INT >= 29) {
                val values = ContentValues().apply {
                    put(MediaStore.Downloads.DISPLAY_NAME, name)
                    put(MediaStore.Downloads.MIME_TYPE, type)
                    put(MediaStore.Downloads.RELATIVE_PATH, "Download/Tor")
                }
                val uri = ctx.contentResolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values) ?: error("no Downloads folder")
                try {
                    ctx.contentResolver.openOutputStream(uri)!!.use { out -> c.getInputStream().use { it.copyTo(out) } }
                } catch (e: java.io.IOException) {
                    runCatching { ctx.contentResolver.delete(uri, null, null) }   // or half a file stays in Downloads
                    throw e
                }
                "Saved in Downloads/Tor: $name"
            } else {
                val dir = java.io.File(ctx.cacheDir, "open").apply { mkdirs() }
                val f = java.io.File(dir, name)
                f.outputStream().use { out -> c.getInputStream().use { it.copyTo(out) } }
                openLocal(ctx, f, type) ?: "Opened $name"
            }
        }.getOrElse { "Download failed: ${it.message}" }
    }
}

private class TorTab(val key: Int, val web: WebView) {
    var title by mutableStateOf("New tab")
    var url by mutableStateOf("")
}

private const val NO_WEBRTC = "try{delete window.RTCPeerConnection;delete window.webkitRTCPeerConnection;" +
    "window.RTCPeerConnection=undefined;window.webkitRTCPeerConnection=undefined;" +
    "if(navigator.mediaDevices){navigator.mediaDevices.getUserMedia=undefined}}catch(e){}"

@SuppressLint("SetJavaScriptEnabled")
@Composable
fun TorBrowserScreen(id: String, nav: NavHostController) {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    var route by remember { mutableStateOf<TorEngine.Route?>(null) }
    var status by remember { mutableStateOf("Finding Tor…") }
    var exitIp by remember { mutableStateOf("") }
    var ready by remember { mutableStateOf(false) }
    var failed by remember { mutableStateOf<String?>(null) }
    var safest by remember { mutableStateOf(false) }
    var address by remember { mutableStateOf("") }
    var msg by remember { mutableStateOf<String?>(null) }
    var otherBrowsers by remember { mutableStateOf(false) }
    var pendingDownload by remember { mutableStateOf<Triple<String, String, String?>?>(null) }
    val tabs = remember { mutableStateListOf<TorTab>() }
    var current by remember { mutableIntStateOf(0) }
    var nextKey by remember { mutableIntStateOf(1) }

    fun newWebView(): WebView = WebView(ctx).apply {
        settings.javaScriptEnabled = !safest
        settings.domStorageEnabled = true
        settings.userAgentString = TorUi.UA
        settings.setGeolocationEnabled(false)
        settings.allowFileAccess = false
        settings.allowContentAccess = false
        settings.mixedContentMode = android.webkit.WebSettings.MIXED_CONTENT_NEVER_ALLOW
        CookieManager.getInstance().setAcceptThirdPartyCookies(this, false)
        if (WebViewFeature.isFeatureSupported(WebViewFeature.DOCUMENT_START_SCRIPT))
            WebViewCompat.addDocumentStartJavaScript(this, NO_WEBRTC, setOf("*"))
        webChromeClient = object : WebChromeClient() {
            override fun onPermissionRequest(request: PermissionRequest) = request.deny()   // camera / mic: never
            override fun onReceivedTitle(view: WebView, title: String?) { tabs.firstOrNull { it.web === view }?.title = title ?: "" }
        }
        webViewClient = object : WebViewClient() {
            override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean {
                val u = request.url.toString()
                if (TorUi.allowed(u)) return false
                msg = "Blocked a link that would leave the Tor browser ($u)"
                return true
            }
            override fun onPageStarted(view: WebView, url: String?, favicon: android.graphics.Bitmap?) {
                tabs.firstOrNull { it.web === view }?.url = url.orEmpty()
                if (tabs.getOrNull(current)?.web === view) address = url.orEmpty()
            }
        }
        setDownloadListener { url, _, disposition, mime, _ ->
            pendingDownload = Triple(url, URLUtil.guessFileName(url, disposition, mime), mime)
        }
    }

    fun open(url: String, inNew: Boolean = false) {
        if (!ready || url.isBlank()) return
        if (inNew || tabs.isEmpty()) {
            tabs.add(TorTab(nextKey++, newWebView()))
            current = tabs.lastIndex
        }
        tabs[current].web.loadUrl(url)
        address = url
    }

    LaunchedEffect(Unit) {
        status = "Looking for the server's Tor…"
        var r = TorEngine.viaServer(id)
        if (r == null) r = TorEngine.onPhone(ctx) { status = it }
        if (r == null) { failed = "Tor didn't start (no server Tor reachable and Tor on the phone didn't connect)."; return@LaunchedEffect }
        route = r
        status = "Checking the connection goes through Tor…"
        val ip = TorEngine.check(r)
        if (ip == null) { failed = "The Tor check failed, so no pages are opened. Try again in a moment."; return@LaunchedEffect }
        exitIp = ip
        val applied = TorEngine.applyProxy(r) { ready = true; open(TorUi.SEARCH) }
        if (!applied) failed = "This phone's WebView can't route pages through a proxy (update Android System WebView)."
    }
    DisposableEffect(Unit) {
        onDispose {
            tabs.forEach { runCatching { it.web.stopLoading(); it.web.destroy() } }
            CookieManager.getInstance().removeAllCookies(null)
            WebStorage.getInstance().deleteAllData()
            runCatching { WebView(ctx).apply { clearCache(true); clearHistory(); destroy() } }
            TorEngine.clearProxy()
            if (route?.onPhone == true) TorEngine.stopPhone(ctx)
        }
    }
    BackHandler {
        val w = tabs.getOrNull(current)?.web
        if (w != null && w.canGoBack()) w.goBack() else nav.popBackStack()
    }

    pendingDownload?.let { (url, name, mime) ->
        AlertDialog(onDismissRequest = { pendingDownload = null },
            title = { Text("Download $name") },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text("Through Tor. Where should it go?")
                    // 2026-12-06 (owner): a locked place for Tor downloads - encrypted on the server, password + this phone only.
                    HlButton("🔒 Locked files (encrypted, password)", fill = true) {
                        pendingDownload = null
                        scope.launch { msg = runCatching { Repo.torDownload(id, url, locked = true)
                            "The server is downloading $name into Locked files. If Locked files is locked, open it and tap Import." }
                            .getOrElse { "The server couldn't take it: ${it.message}" } }
                    }
                    HlButton("On the server (Downloads/Tor Browser)", fill = true) {
                        pendingDownload = null
                        scope.launch { msg = runCatching { Repo.torDownload(id, url); "The server is downloading $name (Downloads/Tor Browser)." }.getOrElse { "The server couldn't take it: ${it.message}" } }
                    }
                    HlButton("On this phone (Downloads/Tor)", fill = true) {
                        pendingDownload = null
                        val r = route ?: return@HlButton
                        msg = "Downloading $name…"
                        scope.launch { msg = TorEngine.downloadToPhone(ctx, r, url, name, mime) }
                    }
                }
            },
            confirmButton = { TextButton(onClick = { pendingDownload = null }) { Text("Cancel") } })
    }
    if (otherBrowsers) {
        val s = Repo.server(id)
        val hosts = listOfNotNull(TorUi.hostOf(s?.lanUrl.orEmpty()), TorUi.hostOf(s?.tsUrl.orEmpty())).distinct()
        val port = s?.lanUrl?.substringAfterLast(':', "8791")?.substringBefore('/')?.takeIf { it.all(Char::isDigit) } ?: "8791"
        AlertDialog(onDismissRequest = { otherBrowsers = false },
            title = { Text("Tor in your other browsers") },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.verticalScroll(rememberScrollState())) {
                    Text("Any browser on this phone (Firefox, Chrome, Brave) can go through the server's Tor. Works at home and over Tailscale.", fontSize = 13.sp)
                    Text("Everything through Tor — Wi-Fi › this network › Proxy › Auto-config, address:", fontSize = 13.sp)
                    hosts.forEach { h -> CopyLine("http://$h:$port/tor.pac") }
                    Text("Only .onion sites through Tor (the rest stays normal):", fontSize = 13.sp)
                    hosts.forEach { h -> CopyLine("http://$h:$port/tor-onion.pac") }
                    Text("Or set a manual proxy in the browser: host and port", fontSize = 13.sp)
                    hosts.forEach { h -> CopyLine("$h:8118") }
                    Text("This is not the Tor Browser: sites can still recognise the browser. For the strongest privacy use this " +
                        "Homelab Tor browser or the official Tor Browser app.", fontSize = 12.sp, color = ThemeState.palette.mute)
                }
            },
            confirmButton = { TextButton(onClick = { otherBrowsers = false }) { Text("Close") } })
    }

    Column(Modifier.fillMaxSize()) {
        HlBackHeader("Tor browser", { nav.popBackStack() }, kicker = "Internet // Tor")
        Column(Modifier.padding(horizontal = 12.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            val r = route
            Lbl(when {
                failed != null -> failed!!
                !ready -> status
                r?.onPhone == true -> "🧅 Tor on this phone · exit $exitIp"
                else -> "🧅 Tor via the server (${r?.host}) · exit $exitIp"
            }, color = if (failed != null) Bad else ThemeState.palette.mute)
            if (ready) {
                SearchField(address, { address = it }, singleLine = true, modifier = Modifier.fillMaxWidth(),
                    label = { Text("Address or search") },
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri, imeAction = ImeAction.Go),
                    keyboardActions = KeyboardActions(onGo = { open(TorUi.normalize(address)) }))
                ChipRow {
                    HlChip("◀", false) { tabs.getOrNull(current)?.web?.let { if (it.canGoBack()) it.goBack() } }
                    HlChip("▶", false) { tabs.getOrNull(current)?.web?.let { if (it.canGoForward()) it.goForward() } }
                    HlChip("⟳", false) { tabs.getOrNull(current)?.web?.reload() }
                    HlChip("＋ Tab", false) { open(TorUi.SEARCH, inNew = true) }
                    HlChip("★ Bookmark", false) {
                        val t = tabs.getOrNull(current) ?: return@HlChip
                        scope.launch { msg = runCatching { Repo.torBookmark(id, t.url, t.title); "Bookmark saved on the server." }.getOrElse { it.message } }
                    }
                    HlChip("💾 Save page", false) {
                        val t = tabs.getOrNull(current) ?: return@HlChip
                        scope.launch { msg = runCatching { Repo.torSavePage(id, t.url); "The server saved this page." }.getOrElse { it.message } }
                    }
                    HlChip("Other browsers", false) { otherBrowsers = true }
                    HlChip("🔒 Locked files", false) { nav.navigate("locked/${android.net.Uri.encode(id)}") }
                    HlChip("Safest", safest) {
                        safest = !safest
                        tabs.forEach { it.web.settings.javaScriptEnabled = !safest; it.web.reload() }
                    }
                    HlChip("New identity", false) {
                        tabs.forEach { runCatching { it.web.destroy() } }
                        tabs.clear()
                        CookieManager.getInstance().removeAllCookies(null)
                        WebStorage.getInstance().deleteAllData()
                        val fresh = TorEngine.newIdentity()
                        msg = if (fresh) "New identity: data cleared and new Tor circuits." else "Data cleared; new pages use new circuits."
                        open(TorUi.SEARCH, inNew = true)
                    }
                }
                if (tabs.size > 1) ChipRow {
                    tabs.forEachIndexed { i, t ->
                        HlChip((t.title.ifBlank { "Tab" }).take(18) + "  ✕", i == current) {
                            if (i == current) {
                                runCatching { t.web.destroy() }
                                tabs.removeAt(i)
                                current = current.coerceAtMost(tabs.lastIndex).coerceAtLeast(0)
                                address = tabs.getOrNull(current)?.url.orEmpty()
                            } else { current = i; address = t.url }
                        }
                    }
                }
                msg?.let { Text(it, fontSize = 12.sp, color = ThemeState.palette.mute) }
            }
        }
        val active = tabs.getOrNull(current)
        if (ready && active != null) {
            androidx.compose.runtime.key(active.key) {
                AndroidView(factory = { (active.web.parent as? android.view.ViewGroup)?.removeView(active.web); active.web },
                    modifier = Modifier.fillMaxSize().padding(top = 4.dp))
            }
        }
    }
}


/** One address with a Copy button (Tor proxy settings for other browsers). */
@Composable
private fun CopyLine(text: String) {
    val ctx = LocalContext.current
    Row(verticalAlignment = androidx.compose.ui.Alignment.CenterVertically) {
        Text(text, fontSize = 13.sp, modifier = Modifier.weight(1f))
        TextButton(onClick = {
            val cm = ctx.getSystemService(android.content.ClipboardManager::class.java)
            cm?.setPrimaryClip(android.content.ClipData.newPlainText("Tor", text))
        }) { Text("Copy") }
    }
}
