package dev.homelab.phone

import android.annotation.SuppressLint
import android.net.Uri
import android.view.View
import android.webkit.ConsoleMessage
import android.webkit.PermissionRequest
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceRequest
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.Scaffold
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.navigation.NavHostController
import org.json.JSONObject

/** The server's web tools that the phone shows inside the app: label to the page under /ui/. */
val WEB_TOOLS = listOf("Books" to "reader", "Media" to "media", "Claude chat" to "chat", "Screens" to "screen",
    "Camera" to "camera", "Notes and files" to "app")  // File tools is native now (ConvertUi.kt)

/**
 * The web tools (book reader, movies and music, Claude chat, screens, camera, notes) in an in-app browser,
 * already signed in: the app asks the server for a web session with its own pairing, so there is no second
 * password. Needs the tunnel address - the web UI is HTTPS only.
 */
@SuppressLint("SetJavaScriptEnabled")
@Composable
fun WebToolScreen(id: String, page: String, asManager: Boolean, nav: NavHostController) {
    val servers by Repo.servers.collectAsState()
    val s = servers.firstOrNull { it.id == id }
    var session by remember { mutableStateOf<JSONObject?>(null) }
    var error by remember { mutableStateOf<String?>(null) }
    var view by remember { mutableStateOf<WebView?>(null) }
    var chooser by remember { mutableStateOf<ValueCallback<Array<Uri>>?>(null) }
    val pick = rememberLauncherForActivityResult(ActivityResultContracts.GetMultipleContents()) { uris ->
        chooser?.onReceiveValue(uris.toTypedArray()); chooser = null
    }
    LaunchedEffect(id) {
        error = when {
            s == null -> "Unknown server"
            s.url.isBlank() -> "These tools need ${s.name}'s tunnel address (the web UI only works over HTTPS)."
            else -> runCatching { session = Repo.webSession(id, asManager) }.exceptionOrNull()?.message
        }
    }
    BackHandler(enabled = view?.canGoBack() == true) { view?.goBack() }
    Scaffold(topBar = { HlBackHeader(WEB_TOOLS.firstOrNull { it.second == page }?.first ?: "Tools", { nav.popBackStack() }, kicker = "Server // Web tools") }) { pad ->
        Box(Modifier.padding(pad).fillMaxSize()) {
            val sess = session
            if (s == null || sess == null) {
                Text(error ?: "Opening…", modifier = Modifier.padding(16.dp))
            } else {
                val base = s.url.trimEnd('/')
                val host = Uri.parse(base).host
                AndroidView(modifier = Modifier.fillMaxSize(), factory = { ctx ->
                    WebView(ctx).apply {
                        settings.javaScriptEnabled = true
                        settings.domStorageEnabled = true
                        settings.mediaPlaybackRequiresUserGesture = false
                        settings.allowFileAccess = false
                        settings.allowContentAccess = false
                        settings.mixedContentMode = WebSettings.MIXED_CONTENT_NEVER_ALLOW
                        var booted = false
                        webViewClient = object : WebViewClient() {
                            override fun shouldOverrideUrlLoading(v: WebView, r: WebResourceRequest) = r.url.host != host
                            override fun onPageFinished(v: WebView, url: String) {
                                if (booted) return
                                booted = true
                                // hand the page its session (what its own sign-in would have stored), then open the tool
                                val tok = JSONObject.quote(sess.optString("session"))
                                val acct = JSONObject.quote(sess.optString("account"))
                                val target = JSONObject.quote(if (page.contains('#')) "/ui/" + page else "/ui/$page")
                                v.evaluateJavascript("try{sessionStorage.setItem('hl_s',$tok);sessionStorage.setItem('hl_a',$acct)}catch(e){};location.replace($target)", null)
                            }
                        }
                        webChromeClient = object : WebChromeClient() {
                            private var custom: View? = null
                            override fun onConsoleMessage(m: ConsoleMessage) = true
                            override fun onPermissionRequest(r: PermissionRequest) = r.deny()
                            override fun onShowFileChooser(w: WebView, cb: ValueCallback<Array<Uri>>, p: FileChooserParams): Boolean {
                                chooser?.onReceiveValue(null)
                                chooser = cb
                                pick.launch(p.acceptTypes.firstOrNull()?.takeIf { it.isNotBlank() } ?: "*/*")
                                return true
                            }
                            override fun onShowCustomView(v: View, cb: CustomViewCallback) {
                                custom = v; (w(this@apply)).addView(v)
                            }
                            override fun onHideCustomView() {
                                custom?.let { (w(this@apply)).removeView(it) }; custom = null
                            }
                        }
                        loadUrl("$base/")
                        view = this
                    }
                }, onRelease = { it.destroy() })
            }
        }
    }
}

private fun w(v: WebView) = v.parent as android.view.ViewGroup
