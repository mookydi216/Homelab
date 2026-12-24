@file:OptIn(ExperimentalMaterial3Api::class)

package dev.homelab.finder

import android.annotation.SuppressLint
import android.webkit.WebView
import android.webkit.WebViewClient
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilterChip
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import org.json.JSONObject

/** Last position of the watch as the finder last read it. */
private data class WatchLoc(
    val name: String, val lat: Double?, val lon: Double?, val acc: Double,
    val batt: Int, val charging: Boolean, val age: Int, val stale: Boolean, val silenced: Boolean,
)

private fun parseWatch(o: JSONObject?): WatchLoc? {
    val w = o?.optJSONObject("watch") ?: return null
    val silenced = o.optJSONObject("settings")?.optBoolean("silenced") ?: false
    return WatchLoc(
        name = w.optString("name", "Watch"),
        lat = if (w.has("lat")) w.optDouble("lat") else null,
        lon = if (w.has("lon")) w.optDouble("lon") else null,
        acc = w.optDouble("acc", 0.0),
        batt = w.optInt("batt", -1),
        charging = w.optBoolean("chg", false),
        age = w.optInt("age", 0),
        stale = w.optBoolean("stale", false),
        silenced = silenced,
    )
}

private fun agoLabel(seconds: Int): String = when {
    seconds < 60 -> "${seconds}s ago"
    seconds < 3600 -> "${seconds / 60} min ago"
    else -> "${seconds / 3600} h ago"
}

@Composable
fun LocatorScreen(id: String, nav: androidx.navigation.NavHostController) {
    val servers by Repo.servers.collectAsState()
    val s = servers.firstOrNull { it.id == id } ?: return
    var data by remember { mutableStateOf<WatchLoc?>(null) }
    var intervalS by remember { mutableStateOf(300) }
    var boostUntil by remember { mutableLongStateOf(0L) }
    var askedAt by remember { mutableLongStateOf(0L) }       // when "Locate now" was tapped
    var locatePending by remember { mutableStateOf(false) }   // the watch hasn't answered yet
    var error by remember { mutableStateOf<String?>(null) }
    var web by remember { mutableStateOf<WebView?>(null) }
    var mapReady by remember { mutableStateOf(false) }
    var editTunnel by remember { mutableStateOf(false) }
    if (editTunnel) {
        val clip = androidx.compose.ui.platform.LocalClipboardManager.current
        var url by remember { mutableStateOf(s.url) }
        androidx.compose.material3.AlertDialog(
            onDismissRequest = { editTunnel = false },
            title = { Text("Tunnel address") },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text("The PC's quick tunnel changes when it restarts. At home it's picked up automatically; " +
                        "away from home, paste the new address here.", style = MaterialTheme.typography.bodySmall)
                    androidx.compose.material3.OutlinedTextField(url, { url = it }, singleLine = true,
                        label = { Text("https://…trycloudflare.com") }, modifier = Modifier.fillMaxWidth())
                    androidx.compose.material3.TextButton(onClick = { clip.getText()?.text?.trim()?.let { url = it } }) { Text("Paste") }
                }
            },
            confirmButton = {
                androidx.compose.material3.TextButton(enabled = url.isNotBlank(), onClick = {
                    Repo.setTunnel(id, url); editTunnel = false
                }) { Text("Save") }
            },
            dismissButton = { androidx.compose.material3.TextButton(onClick = { editTunnel = false }) { Text("Cancel") } },
        )
    }

    // Poll the relay. Fast while boosted, otherwise a gentle cadence — the position itself only
    // changes when the watch decides to send a new fix, so there's no point hammering it.
    LaunchedEffect(id) {
        while (true) {
            val boosted = boostUntil > System.currentTimeMillis() ||
                (locatePending && System.currentTimeMillis() - askedAt < 90_000)
            try {
                val r = Repo.locatorView(id)
                data = parseWatch(r)
                r?.optJSONObject("settings")?.let { intervalS = it.optInt("interval_s", intervalS) }
                val b = r?.optInt("boost", 0) ?: 0
                if (b > 0) boostUntil = System.currentTimeMillis() + b * 1000L
                locatePending = r?.optBoolean("locate_pending", false) == true
                error = null
            } catch (e: kotlinx.coroutines.CancellationException) {
                throw e
            } catch (e: Exception) {
                error = e.message ?: "Can't reach ${s.name}"
                runCatching { Repo.recover(id) }  // tunnel may have changed; pick up the new address at home
            }
            delay(if (boosted) 5_000 else 15_000)
            // Behind another app nobody looks at the map, and every read tells the wearer "someone is viewing".
            while (!Repo.foreground) delay(1_000)
        }
    }

    // Push the latest point onto the map once both the map and a fix exist.
    LaunchedEffect(data, mapReady) {
        val w = web ?: return@LaunchedEffect
        val d = data
        if (mapReady && d?.lat != null && d.lon != null) {
            val label = "${d.name} · ${if (d.batt >= 0) "${d.batt}%" else "battery ?"}"
            w.evaluateJavascript("setWatch(${d.lat}, ${d.lon}, ${d.acc}, ${JSONObject.quote(label)}, ${if (d.stale) 1 else 0});", null)
        }
    }

    Scaffold(topBar = {
        androidx.compose.material3.TopAppBar(
            title = { Text("Find my watch", maxLines = 1) },
            navigationIcon = {
                IconButton(onClick = { nav.popBackStack() }) {
                    Icon(Icons.AutoMirrored.Filled.ArrowBack, "Back")
                }
            },
            actions = {
                val ctx = androidx.compose.ui.platform.LocalContext.current
                val scope = androidx.compose.runtime.rememberCoroutineScope()
                var menu by remember { mutableStateOf(false) }
                // The menu must sit in a Box with its button: that anchors it under the ⋮ instead of
                // letting it float over the buttons at the bottom of the screen.
                androidx.compose.foundation.layout.Box {
                IconButton(onClick = { menu = true }) { Text("⋮", style = MaterialTheme.typography.titleLarge) }
                androidx.compose.material3.DropdownMenu(menu, { menu = false }) {
                    androidx.compose.material3.DropdownMenuItem(text = { Text("Refresh connection") }, onClick = {
                        menu = false
                        scope.launch {
                            val msg = Repo.refreshConnection(id)
                            android.widget.Toast.makeText(ctx, msg, android.widget.Toast.LENGTH_LONG).show()
                        }
                    })
                    androidx.compose.material3.DropdownMenuItem(text = { Text("Edit tunnel address") }, onClick = {
                        menu = false; editTunnel = true
                    })
                }
                }
            },
        )
    }) { pad ->
        Column(Modifier.padding(pad).fillMaxSize()) {
            Box(Modifier.fillMaxWidth().weight(1f)) {
                AndroidView(
                    modifier = Modifier.fillMaxSize(),
                    factory = { ctx ->
                        @SuppressLint("SetJavaScriptEnabled")
                        WebView(ctx).apply {
                            // MATCH_PARENT matters: AndroidView defaults to WRAP_CONTENT, and a wrap-content
                            // WebView sizes the page's viewport to its content height — 0 for a full-screen
                            // map — so the map div collapsed to 0 px and only the grey background showed.
                            layoutParams = android.view.ViewGroup.LayoutParams(
                                android.view.ViewGroup.LayoutParams.MATCH_PARENT,
                                android.view.ViewGroup.LayoutParams.MATCH_PARENT,
                            )
                            settings.javaScriptEnabled = true
                            settings.domStorageEnabled = true
                            settings.allowFileAccess = true
                            settings.mixedContentMode = android.webkit.WebSettings.MIXED_CONTENT_COMPATIBILITY_MODE
                            setBackgroundColor(android.graphics.Color.DKGRAY)
                            WebView.setWebContentsDebuggingEnabled(context.applicationInfo.flags and android.content.pm.ApplicationInfo.FLAG_DEBUGGABLE != 0)
                            // Serve the bundled map.html + leaflet over an https virtual host. This removes
                            // every file:// origin restriction AND makes the OSM tiles same-scheme (no mixed
                            // content) — the dependable way to load a bundled Leaflet map in a WebView.
                            val loader = androidx.webkit.WebViewAssetLoader.Builder()
                                .addPathHandler("/assets/", androidx.webkit.WebViewAssetLoader.AssetsPathHandler(ctx))
                                .build()
                            webViewClient = object : WebViewClient() {
                                override fun shouldInterceptRequest(view: WebView, req: android.webkit.WebResourceRequest): android.webkit.WebResourceResponse? =
                                    loader.shouldInterceptRequest(req.url)
                                override fun onPageFinished(view: WebView?, url: String?) {
                                    mapReady = true
                                    view?.evaluateJavascript("if(window.map){map.invalidateSize();}", null)
                                }
                                override fun onReceivedError(view: WebView?, req: android.webkit.WebResourceRequest?, err: android.webkit.WebResourceError?) {
                                    android.util.Log.e("MAPWV", "load error ${req?.url}: ${err?.errorCode} ${err?.description}")
                                }
                            }
                            webChromeClient = object : android.webkit.WebChromeClient() {
                                override fun onConsoleMessage(m: android.webkit.ConsoleMessage): Boolean {
                                    android.util.Log.e("MAPWV", "console ${m.sourceId()}:${m.lineNumber()} ${m.message()}")
                                    return true
                                }
                            }
                            loadUrl("https://appassets.androidplatform.net/assets/map.html")
                            web = this
                        }
                    },
                    onRelease = { it.destroy() },   // else every visit leaves a running map page behind
                )
                if (data?.lat == null) {
                    Card(Modifier.align(androidx.compose.ui.Alignment.Center)) {
                        Text(
                            when {
                                error != null -> error!!
                                data?.silenced == true -> "Sharing is paused on the watch"
                                else -> "Waiting for the watch's first fix…"
                            },
                            Modifier.padding(16.dp),
                        )
                    }
                }
            }

            // ---- status + controls ----
            Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                val d = data
                Card(
                    Modifier.fillMaxWidth(),
                    colors = if (d?.stale == true) CardDefaults.cardColors(containerColor = Color(0x33FFB300)) else CardDefaults.cardColors(),
                ) {
                    Row(Modifier.fillMaxWidth().padding(14.dp), horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                        Column(Modifier.weight(1f)) {
                            Text(d?.name ?: s.name, fontWeight = FontWeight.SemiBold)
                            Text(
                                when {
                                    d == null -> "Connecting…"
                                    d.silenced -> "Sharing paused"
                                    d.lat == null -> "No fix yet"
                                    else -> "±${d.acc.toInt()} m · ${agoLabel(d.age)}" + if (d.stale) " · may be old" else ""
                                },
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                        if (d != null && d.batt >= 0) {
                            Column(horizontalAlignment = androidx.compose.ui.Alignment.End) {
                                Text("${d.batt}%", fontWeight = FontWeight.Bold, color = levelBattery(d.batt))
                                Text(if (d.charging) "charging" else "battery", style = MaterialTheme.typography.labelSmall,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant)
                            }
                        }
                    }
                }

                // Exact coordinates: copy them, or hand them straight to Google Maps.
                if (d?.lat != null && d.lon != null) {
                    val ctx = androidx.compose.ui.platform.LocalContext.current
                    val clip = androidx.compose.ui.platform.LocalClipboardManager.current
                    val coords = "%.6f, %.6f".format(java.util.Locale.US, d.lat, d.lon)
                    Row(Modifier.fillMaxWidth(), verticalAlignment = androidx.compose.ui.Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        Text(coords, fontFamily = androidx.compose.ui.text.font.FontFamily.Monospace,
                            style = MaterialTheme.typography.bodyMedium, modifier = Modifier.weight(1f))
                        OutlinedButton(onClick = {
                            clip.setText(androidx.compose.ui.text.AnnotatedString(coords))
                            android.widget.Toast.makeText(ctx, "Copied $coords", android.widget.Toast.LENGTH_SHORT).show()
                        }) { Text("Copy") }
                        OutlinedButton(onClick = {
                            val uri = android.net.Uri.parse("https://www.google.com/maps/search/?api=1&query=" +
                                android.net.Uri.encode("${d.lat},${d.lon}"))
                            runCatching {
                                ctx.startActivity(android.content.Intent(android.content.Intent.ACTION_VIEW, uri)
                                    .addFlags(android.content.Intent.FLAG_ACTIVITY_NEW_TASK))
                            }
                        }) { Text("Maps") }
                    }
                }

                val boosting = boostUntil > System.currentTimeMillis()
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    val r = rememberRunner()
                    val asking = locatePending && System.currentTimeMillis() - askedAt < 90_000
                    Button(
                        onClick = { r.run { Repo.locatorLocate(id); askedAt = System.currentTimeMillis(); locatePending = true } },
                        modifier = Modifier.weight(1f),
                        enabled = !asking,
                    ) { Text(if (asking) "Asking the watch…" else "📍 Locate now") }
                    OutlinedButton(
                        onClick = { r.run { Repo.locatorBoost(id, 120); boostUntil = System.currentTimeMillis() + 120_000 } },
                        modifier = Modifier.weight(1f),
                        enabled = !boosting,
                    ) { Text(if (boosting) "Following…" else "⚡ Follow 2 min") }
                }
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    val r = rememberRunner()
                    val paused = data?.silenced == true
                    OutlinedButton(
                        onClick = { r.run { Repo.locatorSettings(id, JSONObject().put("silenced", !paused)) } },
                        modifier = Modifier.weight(1f),
                    ) { Text(if (paused) "▶ Resume" else "⏸ Silence") }
                }

                Text("Update rate", style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.primary)
                LazyRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    items(RATES) { (label, secs) ->
                        val r = rememberRunner()
                        FilterChip(
                            selected = intervalS == secs,
                            onClick = { intervalS = secs; r.run { Repo.locatorSettings(id, JSONObject().put("interval_s", secs)) } },
                            label = { Text(label) },
                        )
                    }
                }
            }
        }
    }
}

private fun levelBattery(p: Int) = when {
    p <= 15 -> Bad
    p <= 35 -> Warn
    else -> Good
}

private val RATES = listOf("Battery saver" to 600, "Normal" to 300, "Active" to 60)
