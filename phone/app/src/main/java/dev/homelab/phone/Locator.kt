@file:OptIn(ExperimentalMaterial3Api::class)

package dev.homelab.phone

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
import androidx.compose.material.icons.filled.MoreVert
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
import androidx.compose.ui.unit.sp
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.ui.draw.clip
import androidx.compose.ui.viewinterop.AndroidView
import kotlinx.coroutines.delay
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
fun LocatorScreen(id: String, nav: androidx.navigation.NavHostController, hub: Boolean = false) {
    val servers by Repo.servers.collectAsState()
    val s = servers.firstOrNull { it.id == id } ?: return
    var data by remember { mutableStateOf<WatchLoc?>(null) }
    var intervalS by remember { mutableStateOf(300) }
    var boostUntil by remember { mutableLongStateOf(0L) }
    var askedAt by remember { mutableLongStateOf(0L) }       // when "Locate now" was tapped
    var locatePending by remember { mutableStateOf(false) }   // the watch hasn't answered yet
    var error by remember { mutableStateOf<String?>(null) }
    var web by remember { mutableStateOf<WebView?>(null) }
    var phones by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var mapReady by remember { mutableStateOf(false) }

    // Poll the relay. Fast while boosted, otherwise a gentle cadence — the position itself only
    // changes when the watch decides to send a new fix, so there's no point hammering it.
    LaunchedEffect(id) {
        while (true) {
            val boosted = boostUntil > System.currentTimeMillis() ||
                (locatePending && System.currentTimeMillis() - askedAt < 90_000)
            try {
                val r = if (Demo.on) Demo.watch() else Repo.locatorView(id)
                data = parseWatch(r)
                phones = r?.optJSONArray("phones").objects()
                r?.optJSONObject("settings")?.let { intervalS = it.optInt("interval_s", intervalS) }
                val b = r?.optInt("boost", 0) ?: 0
                if (b > 0) boostUntil = System.currentTimeMillis() + b * 1000L
                locatePending = r?.optBoolean("locate_pending", false) == true
                error = null
            } catch (e: Exception) {
                error = e.message ?: "Can't reach ${s.name}"
            }
            delay(if (boosted) 5_000 else 15_000)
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

    val ctx = androidx.compose.ui.platform.LocalContext.current
    val clip = androidx.compose.ui.platform.LocalClipboardManager.current
    val r = rememberRunner()
    var menu by remember { mutableStateOf(false) }
    val d = data
    Column(Modifier.fillMaxSize()) {
        val more: @Composable androidx.compose.foundation.layout.RowScope.() -> Unit = {
            Box {
                IconBox(androidx.compose.material.icons.Icons.Filled.MoreVert, "More") { menu = true }
                androidx.compose.material3.DropdownMenu(expanded = menu, onDismissRequest = { menu = false }) {
                    if (d?.lat != null && d.lon != null) {
                        val coords = "%.6f, %.6f".format(java.util.Locale.US, d.lat, d.lon)
                        androidx.compose.material3.DropdownMenuItem(text = { Text("Copy $coords") }, onClick = {
                            menu = false
                            clip.setText(androidx.compose.ui.text.AnnotatedString(coords))
                            android.widget.Toast.makeText(ctx, "Copied $coords", android.widget.Toast.LENGTH_SHORT).show()
                        })
                        androidx.compose.material3.DropdownMenuItem(text = { Text("Open in Google Maps") }, onClick = {
                            menu = false
                            openUrl(ctx, "https://www.google.com/maps/search/?api=1&query=" + android.net.Uri.encode("${d.lat},${d.lon}"))
                        })
                        androidx.compose.material3.HorizontalDivider()
                    }
                    RATES.forEach { (label, secs) ->
                        androidx.compose.material3.DropdownMenuItem(
                            text = { Text((if (intervalS == secs) "● " else "   ") + "Update rate: $label") },
                            onClick = { menu = false; intervalS = secs; r.run { Repo.locatorSettings(id, JSONObject().put("interval_s", secs)) } })
                    }
                }
            }
        }
        if (hub) HlHeader("Find // Track", "Find Watch", actions = more)
        else HlBackHeader("Find Watch", { nav.popBackStack() }, kicker = "Find // Track", actions = more)
        if (hub) ServerPicker(servers, s)
        HomeAwayStrip(id) { nav.navigate("homeaway/" + android.net.Uri.encode(id)) }

        // ---- the map, with the fix read-out over its corner
        val shape = panelShape()
        Box(Modifier.fillMaxWidth().weight(1f).padding(horizontal = 16.dp).clip(shape)
            .border(1.dp, ThemeState.palette.line, shape)) {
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
                            loadUrl("https://appassets.androidplatform.net/assets/map.html?t=" + ThemeState.mapTheme)
                            web = this
                        }
                    },
                    onRelease = { web = null; it.destroy() },
                )
                Column(Modifier.align(androidx.compose.ui.Alignment.TopStart).padding(8.dp).clip(panelShape())
                    .background(ThemeState.palette.surf).border(1.dp, ThemeState.palette.line, panelShape()).padding(horizontal = 8.dp, vertical = 6.dp)) {   // solid: lies on the map
                    Mono(caps(when {
                        d == null -> "Connecting"
                        d.silenced -> "Sharing paused"
                        d.lat == null -> "No fix yet"
                        else -> "Fix ● GPS ±${d.acc.toInt()} m"
                    }), 10.sp)
                    if (d?.lat != null) Mono(caps(agoLabel(d.age)) + if (d.stale) caps(" · may be old") else "", 10.sp,
                        if (d.stale) Warn else ThemeState.palette.mute)
                }
                if (d?.lat == null) {
                    Text(
                        when {
                            error != null -> error!!
                            d?.silenced == true -> "Sharing is paused on the watch"
                            else -> "Waiting for the watch's first fix…"
                        },
                        fontSize = 13.sp,
                        modifier = Modifier.align(androidx.compose.ui.Alignment.Center).clip(panelShape())
                            .background(ThemeState.palette.surf).padding(16.dp),   // solid: lies on the map
                    )
                }
            }

            // ---- LAT / LON / BATT
            Row(Modifier.fillMaxWidth().padding(horizontal = 14.dp, vertical = 10.dp), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                KvBox("Lat", d?.lat?.let { "%.4f".format(java.util.Locale.US, it) } ?: "—", Modifier.weight(1f))
                KvBox("Lon", d?.lon?.let { "%.4f".format(java.util.Locale.US, it) } ?: "—", Modifier.weight(1f))
                KvBox("Batt", if (d != null && d.batt >= 0) "${d.batt}%" + if (d.charging) "⚡" else "" else "—", Modifier.weight(1f),
                    if (d != null && d.batt >= 0) levelBattery(d.batt) else ThemeState.palette.mute)
            }

            // ---- LOCATE NOW / BOOST / SILENCE
            val boosting = boostUntil > System.currentTimeMillis()
            val asking = locatePending && System.currentTimeMillis() - askedAt < 90_000
            val paused = d?.silenced == true
            Row(Modifier.fillMaxWidth().padding(start = 14.dp, end = 14.dp, bottom = 12.dp), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                HlButton(if (asking) "Asking…" else "Locate now", Modifier.weight(1f), fill = true, enabled = !asking) {
                    r.run { Repo.locatorLocate(id); askedAt = System.currentTimeMillis(); locatePending = true }
                }
                HlButton(if (boosting) "Following" else "Boost", Modifier.weight(1f), enabled = !boosting) {
                    r.run { Repo.locatorBoost(id, 120); boostUntil = System.currentTimeMillis() + 120_000 }
                }
                HlButton(if (paused) "Resume" else "Silence", Modifier.weight(1f)) {
                    r.run { Repo.locatorSettings(id, JSONObject().put("silenced", !paused)) }
                }
            }
            r.error?.let { Text(it, color = Bad, fontSize = 12.sp, modifier = Modifier.padding(horizontal = 16.dp)) }
            PhonesPanel(s, phones, r)
    }
}

/** Find my phone: this phone's own sharing switch, and the other phones this device may find. */
@Composable
private fun PhonesPanel(s: Server, phones: List<JSONObject>, r: Runner) {
    val ctx = androidx.compose.ui.platform.LocalContext.current
    var sharing by remember(s.id) { mutableStateOf(PhoneLocation.sharing(ctx, s.id)) }
    var lostFor by remember { mutableStateOf<JSONObject?>(null) }
    val askBackground = androidx.activity.compose.rememberLauncherForActivityResult(
        androidx.activity.result.contract.ActivityResultContracts.RequestPermission()) { }
    val askLocation = androidx.activity.compose.rememberLauncherForActivityResult(
        androidx.activity.result.contract.ActivityResultContracts.RequestMultiplePermissions()) { got ->
        if (got.values.any { it }) {
            sharing = true
            r.run { PhoneLocation.set(ctx, s, true) }
            if (android.os.Build.VERSION.SDK_INT >= 29) askBackground.launch(android.Manifest.permission.ACCESS_BACKGROUND_LOCATION)
        }
    }
    Column(Modifier.fillMaxWidth().padding(start = 14.dp, end = 14.dp, bottom = 12.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
        Row(verticalAlignment = androidx.compose.ui.Alignment.CenterVertically) {
            Column(Modifier.weight(1f)) {
                Text("Share this phone's location", fontWeight = FontWeight.SemiBold, fontSize = 14.sp)
                Text(if (sharing && !PhoneLocation.backgroundAllowed(ctx)) "Allow location \"all the time\" so ${s.name} can find it when the app is closed"
                     else "Lets ${s.name}'s managers and watches find it, and turn on lost mode", fontSize = 12.sp, color = ThemeState.palette.mute)
            }
            androidx.compose.material3.Switch(checked = sharing, onCheckedChange = { on ->
                if (on && !PhoneLocation.allowed(ctx)) askLocation.launch(arrayOf(android.Manifest.permission.ACCESS_FINE_LOCATION, android.Manifest.permission.ACCESS_COARSE_LOCATION))
                else { sharing = on; r.run { PhoneLocation.set(ctx, s, on) } }
            })
        }
        phones.forEach { p ->
            val lost = p.optJSONObject("lost")?.optBoolean("on") == true
            Card(Modifier.fillMaxWidth()) {
                Column(Modifier.padding(10.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    Text(p.optString("name", "Phone") + if (lost) "  · LOST" else "", fontWeight = FontWeight.SemiBold, color = if (lost) Bad else androidx.compose.ui.graphics.Color.Unspecified)
                    val batt = p.optInt("batt", -1)
                    Text((if (p.has("lat")) "%.5f, %.5f ±%d m".format(java.util.Locale.US, p.optDouble("lat"), p.optDouble("lon"), p.optDouble("acc", 0.0).toInt()) else "No position yet") +
                        " · " + agoLabel(p.optInt("age")) + (if (batt >= 0) " · $batt%" else ""), fontSize = 12.sp, color = ThemeState.palette.mute)
                    Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        HlButton("Locate", Modifier.weight(1f)) { r.run { Repo.phoneLocate(s.id, p.optString("id")) } }
                        HlButton(if (lost) "Found it" else "Lost mode", Modifier.weight(1f)) {
                            if (lost) r.run { Repo.phoneLost(s.id, p.optString("id"), false) } else lostFor = p
                        }
                        if (p.has("lat")) HlButton("Map", Modifier.weight(1f)) {
                            openUrl(ctx, "https://www.google.com/maps/search/?api=1&query=" + android.net.Uri.encode("${p.optDouble("lat")},${p.optDouble("lon")}"))
                        }
                    }
                }
            }
        }
    }
    lostFor?.let { p ->
        var msg by remember { mutableStateOf("") }
        var ring by remember { mutableStateOf(true) }
        androidx.compose.material3.AlertDialog(onDismissRequest = { lostFor = null },
            title = { Text("Lost mode: ${p.optString("name", "Phone")}") },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text("The phone shows this message, reports where it is every few seconds, and can ring.", fontSize = 13.sp)
                    androidx.compose.material3.OutlinedTextField(msg, { msg = it.take(200) }, label = { Text("Message (e.g. a number to call)") })
                    Row(verticalAlignment = androidx.compose.ui.Alignment.CenterVertically) {
                        androidx.compose.material3.Checkbox(ring, { ring = it }); Text("Ring it now")
                    }
                }
            },
            confirmButton = { androidx.compose.material3.TextButton(onClick = {
                val target = p.optString("id"); lostFor = null
                r.run { Repo.phoneLost(s.id, target, true, msg, ring) }
            }) { Text("Turn on") } },
            dismissButton = { androidx.compose.material3.TextButton(onClick = { lostFor = null }) { Text("Cancel") } })
    }
}

private fun levelBattery(p: Int) = when {
    p <= 15 -> Bad
    p <= 35 -> Warn
    else -> Good
}

private val RATES = listOf("Battery saver" to 600, "Normal" to 300, "Active" to 60)
