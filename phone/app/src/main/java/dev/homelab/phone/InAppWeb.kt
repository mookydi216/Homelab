package dev.homelab.phone

import android.annotation.SuppressLint
import android.webkit.WebView
import android.webkit.WebViewClient
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.navigation.NavHostController

/**
 * 2026-12-08 (owner: "make Offline Vault a native page and not take me to a web page"): the server's own small web apps
 * (Kiwix offline library on 8288, and every other "url:<port>" entry) open here, inside the app, on the server's home /
 * hotspot address. The phone's back gesture goes back through the pages first, then leaves.
 */
@SuppressLint("SetJavaScriptEnabled")
@Composable
fun InAppWebScreen(id: String, port: String, title: String, nav: NavHostController) {
    val host = Repo.server(id)?.let { hostOf(it) }
    var web by remember { mutableStateOf<WebView?>(null) }
    var canBack by remember { mutableStateOf(false) }
    var pageTitle by remember { mutableStateOf("") }
    BackHandler(enabled = canBack) { web?.goBack() }
    Column(Modifier.fillMaxSize()) {
        HlBackHeader(pageTitle.ifBlank { title }, { if (canBack) web?.goBack() else nav.popBackStack() }, kicker = title)
        if (host == null) { Text("This opens on the server's own network (home Wi-Fi or the hotspot the server is on).", Modifier.padding(16.dp)); return@Column }
        AndroidView(factory = { c ->
            WebView(c).apply {
                settings.javaScriptEnabled = true
                settings.domStorageEnabled = true
                settings.builtInZoomControls = true
                settings.displayZoomControls = false
                webViewClient = object : WebViewClient() {
                    override fun doUpdateVisitedHistory(v: WebView, url: String?, isReload: Boolean) { canBack = v.canGoBack(); pageTitle = v.title.orEmpty() }
                    override fun onPageFinished(v: WebView, url: String?) { canBack = v.canGoBack(); pageTitle = v.title.orEmpty() }
                }
                loadUrl("http://$host:$port/")
                web = this
            }
        }, modifier = Modifier.fillMaxSize(), onRelease = { it.destroy() })
    }
}
