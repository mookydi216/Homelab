package dev.homelab.phone

import android.content.ContentValues
import android.content.Context
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import android.provider.MediaStore
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.net.InetSocketAddress

/**
 * The Nikon D5500 over its own Wi-Fi. PTP/IP (TCP 15740) is plain Kotlin in [PtpIp], but live view and capture need
 * camera-specific state that has never been checked on the owner's camera. This page therefore shows an honest
 * placeholder instead of pretending a black box is a live picture, and explains what to do in plain English.
 */
@Composable
fun CameraScreen(id: String, nav: NavHostController) {
    val ctx = LocalContext.current
    val P = ThemeState.palette
    val scope = rememberCoroutineScope()
    val prefs = remember { ctx.getSharedPreferences("camera", Context.MODE_PRIVATE) }
    var ipInput by remember { mutableStateOf(prefs.getString("ip", "192.168.1.1") ?: "192.168.1.1") }
    val ip = remember(ipInput) { cameraHost(ipInput) }
    var cam by remember { mutableStateOf<NikonCamera?>(null) }
    var status by remember { mutableStateOf("Not connected") }
    var tab by remember { mutableStateOf("live") }
    var frame by remember { mutableStateOf<Bitmap?>(null) }
    var live by remember { mutableStateOf(false) }
    var photos by remember { mutableStateOf<List<NikonCamera.Photo>>(emptyList()) }
    var lastShot by remember { mutableStateOf<NikonCamera.Photo?>(null) }
    val picked = remember { mutableStateListOf<Int>() }
    var mode by remember { mutableStateOf("mean") }
    var busy by remember { mutableStateOf(false) }
    var shots by remember { mutableStateOf("12") }
    var gapSec by remember { mutableStateOf("30") }
    var firstDelay by remember { mutableStateOf("5") }
    var intervalRunning by remember { mutableStateOf(false) }
    var shotsDone by remember { mutableStateOf(0) }
    var showWhy by remember { mutableStateOf(false) }

    fun refreshPhotos() {
        scope.launch {
            runCatching {
                val list = withContext(Dispatchers.IO) { cam?.photos().orEmpty() }
                photos = list
                lastShot = list.firstOrNull()
            }.onFailure { status = it.message ?: "Could not read the camera" }
        }
    }

    fun connect() {
        scope.launch {
            status = "Connecting to the camera…"
            runCatching {
                withContext(Dispatchers.IO) {
                    cam?.close()
                    val net = cameraWifi(ctx, ip)
                        ?: error("Join the camera's Wi-Fi first (camera menu → Wi-Fi), then try again.")
                    val c = NikonCamera(PtpIp {
                        net.socketFactory.createSocket().apply {
                            connect(InetSocketAddress(ip, 15740), 6000)
                            soTimeout = 20000
                        }
                    })
                    val name = runCatching { c.start() }.onFailure { c.close() }.getOrThrow()
                    cam = c
                    prefs.edit().putString("ip", ip).apply()
                    name
                }
            }.onSuccess { status = "Connected: $it" }
                .onFailure {
                    status = it.message ?: "Could not connect"
                    cam = null
                    live = false
                    frame = null
                }
        }
    }

    /** One tap: try the camera's shutter, then show the newest picture if the camera saved one. */
    fun shoot() {
        val c = cam ?: run { status = "Connect the camera first"; return }
        if (busy) return
        scope.launch {
            busy = true
            status = "Taking the picture…"
            val ok = withContext(Dispatchers.IO) { runCatching { c.shutter() }.getOrDefault(false) }
            status = if (ok) "Picture taken" else "The camera did not take the picture. Tap Why? for what to check."
            if (ok) refreshPhotos()
            busy = false
        }
    }

    DisposableEffect(Unit) {
        onDispose {
            intervalRunning = false
            val c = cam
            // not in `scope`: it is cancelled together with the page, and the camera would stay connected
            if (c != null) kotlin.concurrent.thread(name = "camera-close") { c.liveViewStop(); c.close() }
        }
    }

    // Intervalometer: a time-lapse / star trail sequence using the camera's existing shutter operation. Nothing is
    // guessed about exposure settings - set the exposure on the camera body and let this press the button on time.
    LaunchedEffect(intervalRunning) {
        if (!intervalRunning) return@LaunchedEffect
        val c = cam ?: run { intervalRunning = false; status = "Connect the camera first"; return@LaunchedEffect }
        val s = sequenceSettings(shots, gapSec, firstDelay)
        shotsDone = 0
        withContext(Dispatchers.IO) {
            runCatching {
                delay(s.firstSec * 1000)
                while (isActive && intervalRunning && shotsDone < s.shots) {
                    if (c.shutter()) shotsDone++ else status = "The camera refused shot ${shotsDone + 1}; stopping"
                    if (shotsDone >= s.shots || !intervalRunning) break
                    status = "Shot $shotsDone / ${s.shots} - next in ${s.gapSec}s"
                    delay(s.gapSec * 1000)
                }
            }.onFailure { if (isActive) status = it.message ?: "Intervalometer stopped" }
        }
        if (shotsDone >= s.shots) status = "Finished ${s.shots} shots"
        intervalRunning = false
    }

    LaunchedEffect(live, cam) {
        val c = cam ?: return@LaunchedEffect
        if (!live) return@LaunchedEffect
        withContext(Dispatchers.IO) {
            runCatching { c.liveViewStart() }
            try {
                var misses = 0
                while (isActive && live) {
                    val jpg = runCatching { c.liveFrame() }.getOrNull()
                    if (jpg != null) {
                        misses = 0
                        frame = BitmapFactory.decodeByteArray(jpg, 0, jpg.size)
                    } else {
                        misses++
                        delay(250)
                        if (misses > 40) {
                            live = false
                            frame = null
                            status = "No live picture. Is the camera awake and in photo mode?"
                        }
                    }
                    delay(40)
                }
            } finally { c.liveViewStop() }   // also when "Stop live view" cancels the loop
        }
    }

    suspend fun fetchSelected(): List<Pair<String, ByteArray>> = withContext(Dispatchers.IO) {
        val c = cam ?: return@withContext emptyList()
        photos.filter { it.handle in picked }.mapNotNull { p -> c.download(p.handle)?.let { p.name to it } }
    }

    Scaffold(topBar = { HlBackHeader("Camera", { nav.popBackStack() }, kicker = "Camera // Nikon") }) { pad ->
        Column(Modifier.padding(pad).fillMaxSize().padding(horizontal = 12.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                OutlinedTextField(ipInput, { ipInput = it }, singleLine = true, label = { Text("Camera address") }, modifier = Modifier.weight(1f))
                HlButton(if (cam == null) "Connect" else "Reconnect", fill = true) { connect() }
            }
            Text(cameraEndpoint(ip), style = MaterialTheme.typography.bodySmall, color = P.mute)
            CameraWifiRow(id)
            Text(status, style = MaterialTheme.typography.bodySmall, color = if (status.startsWith("No ") || status.startsWith("Join") || status.contains("did not")) P.bad else P.mute)
            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                HlChip("Live view", tab == "live") { tab = "live" }
                HlChip("Pictures", tab == "photos") { tab = "photos"; if (photos.isEmpty()) refreshPhotos() }
            }

            if (tab == "live") {
                Column(Modifier.weight(1f).verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                    val stage = cameraStage(cam != null, live, frame != null)
                    Box(
                        Modifier.fillMaxWidth().aspectRatio(3f / 2f).clip(RoundedCornerShape(18.dp)).background(Color(0xFF0B0D12)),
                        contentAlignment = Alignment.Center,
                    ) {
                        frame?.let { Image(it.asImageBitmap(), null, Modifier.fillMaxSize(), contentScale = ContentScale.Fit) }
                        if (frame == null) {
                            Column(Modifier.padding(18.dp), horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.spacedBy(6.dp)) {
                                Text(cameraPlaceholder(stage), color = Color(0xFFE1E6EE), fontSize = 14.sp, textAlign = TextAlign.Center)
                                Text("Live view needs a checked camera setup. Your pictures stay on the camera.", color = Color(0xFF9AA3B2), fontSize = 11.sp, textAlign = TextAlign.Center)
                            }
                        }
                        Box(Modifier.align(Alignment.BottomEnd).padding(8.dp)) {
                            LastShotThumb(cam, lastShot) { tab = "photos" }
                        }
                    }

                    // Big round shutter: one tap starts the shot and pulls the newest picture for the thumbnail.
                    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.Center) {
                        Box(
                            Modifier.size(84.dp).clip(CircleShape).background(if (busy) P.mute else P.acc)
                                .clickable(enabled = !busy && cam != null) { shoot() },
                            contentAlignment = Alignment.Center,
                        ) { IconText("📷", fontSize = 36.sp, lineHeight = 44.sp, color = P.bg) }
                    }
                    Text(if (lastShot == null) "No last shot yet" else "Last shot: ${lastShotLabel(lastShot)}",
                        fontSize = 12.sp, color = P.mute, textAlign = TextAlign.Center, modifier = Modifier.fillMaxWidth())

                    Row(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalAlignment = Alignment.CenterVertically) {
                        HlButton(if (live) "Stop live view" else "Start live view", fill = !live) {
                            if (cam == null) status = "Connect the camera first" else live = !live
                        }
                        OutlinedButton(onClick = { showWhy = !showWhy }) { Text(if (showWhy) "Hide help" else "Why?") }
                    }

                    GroupLbl("Settings")
                    Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        HlChip("ISO · on camera", false) { showWhy = true }
                        HlChip("Shutter · on camera", false) { showWhy = true }
                        HlChip("Aperture · on camera", false) { showWhy = true }
                    }
                    if (showWhy) {
                        Panel {
                            Text("Live view and the shutter use Nikon's PTP/IP over the camera's Wi-Fi. The commands are in the app, but live view and capture need camera settings we have not been able to test on this D5500. Nothing is guessed: exposure stays on the camera.", fontSize = 12.sp, color = P.text)
                            Text("If a command is refused, the reply can mean “${cameraReply(0x2005)}” or “${cameraReply(0xA00B)}”. Set the camera to photo mode, wake it, and keep the camera's Wi-Fi connected (it has no internet, so the phone may drop it).", fontSize = 12.sp, color = P.mute, modifier = Modifier.padding(top = 6.dp))
                            Text("For a tested live view and shutter, use the camera's own screen or the Nikon Wireless Mobile Utility / SnapBridge app. Settings chips stay grey because these speeds are not read from the camera.", fontSize = 12.sp, color = P.mute, modifier = Modifier.padding(top = 6.dp))
                        }
                    }

                    GroupLbl("Intervalometer (astro)")
                    Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        OutlinedTextField(shots, { shots = it }, singleLine = true, label = { Text("Shots") }, modifier = Modifier.weight(1f))
                        OutlinedTextField(gapSec, { gapSec = it }, singleLine = true, label = { Text("Gap (s)") }, modifier = Modifier.weight(1f))
                        OutlinedTextField(firstDelay, { firstDelay = it }, singleLine = true, label = { Text("Start (s)") }, modifier = Modifier.weight(1f))
                    }
                    Row(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalAlignment = Alignment.CenterVertically) {
                        HlButton("Start sequence", fill = true, enabled = !intervalRunning) { intervalRunning = true }
                        OutlinedButton(enabled = intervalRunning, onClick = { intervalRunning = false }) { Text("Stop") }
                        Text(if (intervalRunning) "$shotsDone taken" else "set exposure on the camera", style = MaterialTheme.typography.bodySmall, color = P.mute)
                    }
                    Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        listOf("«" to (true to 8), "‹" to (true to 2), "›" to (false to 2), "»" to (false to 8)).forEach { (label, d) ->
                            OutlinedButton(onClick = { scope.launch(Dispatchers.IO) { runCatching { cam?.focus(d.first, d.second) } } }) { Text(label) }
                        }
                        Text("manual focus", Modifier.padding(start = 6.dp), style = MaterialTheme.typography.bodySmall, color = P.mute)
                    }
                }
            } else {
                Row(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalAlignment = Alignment.CenterVertically) {
                    OutlinedButton(onClick = { picked.clear(); picked.addAll(photos.map { it.handle }) }) { Text("All") }
                    Text("${picked.size} selected", Modifier.weight(1f), style = MaterialTheme.typography.bodySmall, color = P.mute)
                }
                Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    Button(enabled = picked.isNotEmpty() && !busy, onClick = { scope.launch {
                        busy = true; status = "Saving to the phone…"
                        runCatching {
                            val files = fetchSelected()
                            withContext(Dispatchers.IO) { files.forEach { (n, b) -> saveToPhone(ctx, n, b) } }
                            status = "Saved ${files.size} to Pictures/Nikon"
                        }.onFailure { status = it.message ?: "Could not save to the phone" }
                        busy = false } }) { Text("Save to phone") }
                    OutlinedButton(enabled = picked.isNotEmpty() && !busy, onClick = { scope.launch {
                        busy = true; status = "Sending to the server…"
                        runCatching {
                            val files = fetchSelected()
                            Repo.cloudMkdir(id, "Camera")
                            files.forEach { (n, b) -> Repo.cloudWrite(id, "Camera/$n", b) }
                            status = "Sent ${files.size} to Camera/ in your cloud"
                        }.onFailure { status = it.message ?: "Could not reach the server (join your normal Wi-Fi or use mobile data)" }
                        busy = false } }) { Text("To server") }
                }
                Row(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalAlignment = Alignment.CenterVertically) {
                    listOf("mean" to "Average", "median" to "Median", "lighten" to "Lighten").forEach { (m, l) -> HlChip(l, mode == m) { mode = m } }
                    OutlinedButton(enabled = picked.size >= 2 && !busy, onClick = { scope.launch {
                        busy = true; status = "Sending the pictures to stack…"
                        runCatching {
                            val files = fetchSelected().filter { it.first.lowercase().endsWith(".jpg") }
                            if (files.size < 2) error("Pick at least 2 JPEG pictures")
                            Repo.cloudMkdir(id, "Camera")
                            files.forEach { (n, b) -> Repo.cloudWrite(id, "Camera/$n", b) }
                            val r = Repo.mediaStack(id, files.map { "Camera/${it.first}" }, mode, true)
                            status = "Stacked into ${r?.optString("dst")}"
                        }.onFailure { status = it.message ?: "Stacking failed" }
                        busy = false } }) { Text("Stack on server") }
                }
                LazyVerticalGrid(GridCells.Adaptive(96.dp), Modifier.weight(1f), horizontalArrangement = Arrangement.spacedBy(3.dp), verticalArrangement = Arrangement.spacedBy(3.dp)) {
                    itemsSafe(photos, key = { it.handle }) { p ->
                        val thumb by produceState<Bitmap?>(null, p.handle) { value = withContext(Dispatchers.IO) { runCatching { cam?.thumbnail(p.handle)?.let { BitmapFactory.decodeByteArray(it, 0, it.size) } }.getOrNull() } }
                        val on = p.handle in picked
                        Box(Modifier.aspectRatio(1f).background(Color(0xFF222222)).then(if (on) Modifier.border(3.dp, P.acc) else Modifier)
                            .clickable { if (on) picked.remove(p.handle) else picked.add(p.handle) }, contentAlignment = Alignment.BottomStart) {
                            thumb?.let { Image(it.asImageBitmap(), null, Modifier.fillMaxSize(), contentScale = ContentScale.Crop) }
                            Text(p.name.takeLast(12), color = Color.White, style = MaterialTheme.typography.labelSmall, modifier = Modifier.background(Color(0x99000000)).padding(2.dp))
                        }
                    }
                }
            }
        }
    }
}

/** The newest saved picture, shown as a thumbnail next to the shutter. */
@Composable
private fun LastShotThumb(camera: NikonCamera?, photo: NikonCamera.Photo?, onClick: () -> Unit) {
    val thumb by produceState<Bitmap?>(null, photo?.handle, camera) {
        value = withContext(Dispatchers.IO) {
            val p = photo ?: return@withContext null
            runCatching { camera?.thumbnail(p.handle)?.let { BitmapFactory.decodeByteArray(it, 0, it.size) } }.getOrNull()
        }
    }
    Box(
        Modifier.size(64.dp).clip(RoundedCornerShape(10.dp)).background(Color(0xDD11151B)).clickable(onClick = onClick),
        contentAlignment = Alignment.Center,
    ) {
        if (thumb != null) Image(thumb!!.asImageBitmap(), null, Modifier.fillMaxSize(), contentScale = ContentScale.Crop)
        else Text("No shot\nyet", color = Color(0xFFB9C0CC), fontSize = 10.sp, textAlign = TextAlign.Center)
    }
}

private fun saveToPhone(ctx: Context, name: String, data: ByteArray) {
    val v = ContentValues().apply {
        put(MediaStore.Images.Media.DISPLAY_NAME, name)
        put(MediaStore.Images.Media.MIME_TYPE, when (name.substringAfterLast('.').lowercase()) {
            "nef" -> "image/x-nikon-nef"   // the pictures collection refuses anything that is not image/*
            "jpg" -> "image/jpeg"
            else -> "application/octet-stream"
        })
        put(MediaStore.Images.Media.RELATIVE_PATH, "Pictures/Nikon")
    }
    val uri = ctx.contentResolver.insert(MediaStore.Images.Media.EXTERNAL_CONTENT_URI, v) ?: return
    ctx.contentResolver.openOutputStream(uri)?.use { it.write(data) }
}

// ---------------------------------------------------------------------------- pure camera state (unit tested)

internal const val CAMERA_DEFAULT_HOST = "192.168.1.1"
internal const val CAMERA_PORT = 15740

/** Accept a pasted URL, host:port or plain IP and keep only what the PTP/IP socket needs. */
internal fun cameraHost(input: String?): String {
    var s = input?.trim().orEmpty()
    if (s.isBlank()) return CAMERA_DEFAULT_HOST
    s = s.removePrefix("ptpip://").removePrefix("http://").removePrefix("https://")
    val end = s.indexOfFirst { it == '/' || it == '?' || it == '#' }
    if (end >= 0) s = s.substring(0, end)
    if (s.startsWith("[")) {
        val close = s.indexOf(']')
        return if (close > 0) s.substring(0, close + 1) else CAMERA_DEFAULT_HOST
    }
    val colon = s.lastIndexOf(':')
    if (colon > 0 && s.substring(colon + 1).all { it.isDigit() }) s = s.substring(0, colon)
    return s.ifBlank { CAMERA_DEFAULT_HOST }
}

/** Shown under the address field so the owner can see what the app will dial. */
internal fun cameraEndpoint(host: String): String = "ptpip://${cameraHost(host)}:$CAMERA_PORT"

/** True when a Wi-Fi route points at the camera's own /24 (192.168.1.x). */
internal fun sameCameraSubnet(host: String, gatewayHost: String?): Boolean {
    val a = cameraHost(host).split('.')
    val b = gatewayHost?.trim().orEmpty().split('.')
    if (a.size != 4 || b.size != 4) return false
    return (0..2).all { a[it] == b[it] && a[it].toIntOrNull() != null }
}

/** Pick the camera's Wi-Fi, not the home Wi-Fi, when the phone is connected to both. */
private fun cameraWifi(ctx: Context, host: String): Network? {
    val cm = ctx.getSystemService(ConnectivityManager::class.java) ?: return null
    val wifi = cm.allNetworks.filter {
        cm.getNetworkCapabilities(it)?.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) == true
    }
    return wifi.firstOrNull { net ->
        cm.getLinkProperties(net)?.routes?.any { route -> sameCameraSubnet(host, route.gateway?.hostAddress) } == true
    } ?: wifi.firstOrNull()
}

internal enum class CameraStage { JOIN, READY, WAITING, LIVE }

/** What the preview box should say when there is no frame yet. */
internal fun cameraStage(connected: Boolean, live: Boolean, hasFrame: Boolean): CameraStage = when {
    !connected -> CameraStage.JOIN
    !live -> CameraStage.READY
    hasFrame -> CameraStage.LIVE
    else -> CameraStage.WAITING
}

internal fun cameraPlaceholder(stage: CameraStage): String = when (stage) {
    CameraStage.JOIN -> "Join the camera's Wi-Fi, then tap Connect."
    CameraStage.READY -> "Live view is off. Tap Start live view."
    CameraStage.WAITING -> "Waiting for a picture from the camera…"
    CameraStage.LIVE -> ""
}

internal fun lastShotLabel(photo: NikonCamera.Photo?): String = photo?.name?.ifBlank { "picture" } ?: "No shot yet"

/** Plain English for the PTP reply codes we can recognise. */
internal fun cameraReply(code: Int): String = when (code) {
    0x2001 -> "OK"
    0x2005 -> "the camera does not support this command"
    0x201D -> "the camera is busy"
    0x201E -> "already connected"
    0x201F -> "there is no picture to send"
    0xA00B -> "the camera is not ready for live view"
    else -> "the camera replied with code 0x${Integer.toHexString(code)}"
}

internal data class SequenceSettings(val shots: Int, val gapSec: Long, val firstSec: Long)

/** Bounds for the intervalometer: no accidental 0-second gaps or endless runs. */
internal fun sequenceSettings(shots: String, gap: String, first: String): SequenceSettings = SequenceSettings(
    (shots.trim().toIntOrNull() ?: 12).coerceIn(1, 999),
    (gap.trim().toLongOrNull() ?: 30L).coerceIn(1L, 86_400L),
    (first.trim().toLongOrNull() ?: 5L).coerceIn(0L, 3_600L),
)


/** 2026-12-07 : move the server onto the camera's own Wi-Fi for a while. It comes
 *  back to the home Wi-Fi / hotspot by itself after 30 minutes, or with Done. Join it on this phone too. */
@Composable
private fun CameraWifiRow(id: String) {
    val r = rememberRunner()
    var st by remember { mutableStateOf<org.json.JSONObject?>(null) }
    LaunchedEffect(id) { st = runCatching { Repo.callAny(id, "GET", "/v1/camera/wifi") as? org.json.JSONObject }.getOrNull() }
    val s = st ?: return
    val on = s.optBoolean("on_camera")
    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        Text(if (on) "Server is on ${s.optString("camera_ssid")} · back in ${s.optInt("back_in_s") / 60} min"
             else "Server is on ${s.optString("ssid").ifBlank { "no Wi-Fi" }}", style = MaterialTheme.typography.bodySmall, modifier = Modifier.weight(1f))
        HlButton(if (r.busy) "…" else if (on) "Done" else "Server → camera Wi-Fi", small = true, enabled = !r.busy) {
            r.run { st = (Repo.callAny(id, "POST", "/v1/camera/wifi", org.json.JSONObject().put("on", !on).put("minutes", 30), timeout = 60_000) as? org.json.JSONObject)
                ?.let { o -> org.json.JSONObject(s.toString()).put("on_camera", o.optBoolean("on_camera")).put("back_in_s", o.optInt("back_in_s")).put("ssid", o.optString("ssid")) } }
        }
    }
    if (!on) Text("While it's on the camera's Wi-Fi, join it on this phone too to keep using Homelab.", style = MaterialTheme.typography.bodySmall, color = ThemeState.palette.mute)
    r.error?.let { Text(it, style = MaterialTheme.typography.bodySmall, color = Bad) }
}
