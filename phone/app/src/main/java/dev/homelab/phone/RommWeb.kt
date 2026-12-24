package dev.homelab.phone

import android.annotation.SuppressLint
import android.net.Uri
import android.webkit.WebView
import android.webkit.WebViewClient
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.navigation.NavHostController
import org.json.JSONObject

/**
 * 2026-12-07 (owner, RomM login page in the browser: "How to login? And make it work inside the app. No need to get
 * external access."). RomM opens here, in the app, on the server's home/hotspot address, and signs in by itself with
 * the owner's RomM login (GET /v1/games/romm/web, managers only). [rom] = a game id opens its player; "" = RomM home.
 */
@SuppressLint("SetJavaScriptEnabled")
@Composable
fun RommWebScreen(id: String, rom: String, nav: NavHostController) {
    var cfg by remember { mutableStateOf<JSONObject?>(null) }
    var err by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(id) { cfg = runCatching { Repo.callAny(id, "GET", "/v1/games/romm/web") as? JSONObject }.onFailure { err = it.message }.getOrNull() }
    Column(Modifier.fillMaxSize()) {
        HlBackHeader("Retro games", { nav.popBackStack() }, kicker = "Games // RomM")
        val c = cfg
        val host = Repo.server(id)?.lanUrl?.let { runCatching { Uri.parse(it).host }.getOrNull() }.orEmpty()
        when {
            err != null -> Text("RomM isn't reachable: $err", Modifier.padding(16.dp))
            c == null -> Text("Opening RomM…", Modifier.padding(16.dp))
            host.isBlank() -> Text("RomM only opens on the server's own network (home Wi-Fi or the phone hotspot the server is on).", Modifier.padding(16.dp))
            else -> {
                val base = "${c.optString("scheme", "http")}://$host:${c.optInt("port", 8998)}"
                val target = if (rom.isBlank() || rom == "home") "$base/" else "$base/rom/${Uri.encode(rom)}/ej"
                val basic = android.util.Base64.encodeToString("${c.optString("user")}:${c.optString("password")}".toByteArray(), android.util.Base64.NO_WRAP)
                AndroidView(factory = { ctx ->
                    WebView(ctx).apply {
                        settings.javaScriptEnabled = true
                        settings.domStorageEnabled = true
                        settings.mediaPlaybackRequiresUserGesture = false
                        var signedIn = false
                        webViewClient = object : WebViewClient() {
                            override fun onPageFinished(v: WebView, url: String) {
                                if (signedIn || !url.startsWith(base)) return
                                signedIn = true
                                // RomM signs in with HTTP Basic on POST /api/login and keeps a session cookie
                                v.evaluateJavascript("fetch('/api/login',{method:'POST',credentials:'include',headers:{'Authorization':'Basic $basic'}})" +
                                    ".finally(function(){location.replace(${JSONObject.quote(target)})})", null)
                            }
                        }
                        loadUrl("$base/login")
                    }
                }, modifier = Modifier.fillMaxSize(), onRelease = { it.destroy() })   // or the game plays on after leaving
            }
        }
    }
}
