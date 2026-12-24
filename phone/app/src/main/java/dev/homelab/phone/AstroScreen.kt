package dev.homelab.phone

import android.Manifest
import android.content.Context
import android.os.Handler
import android.os.Looper
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.State
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.nativeCanvas
import androidx.compose.ui.draw.drawWithContent
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.onSizeChanged
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import androidx.navigation.NavHostController
import kotlin.math.min

private val P get() = ThemeState.palette

/**
 * Astro: the offline sky chart, session planner, a rough star-based position fix and the Nikon remote, in one page.
 * Everything here runs on the phone with the network off; only the optional "send to server" uses the agent.
 */
@Composable
fun AstroScreen(id: String, nav: NavHostController) {
    val ctx = LocalContext.current
    val prefs = remember { ctx.getSharedPreferences("astro", Context.MODE_PRIVATE) }
    var tab by remember { mutableStateOf(prefs.getString("tab", "ar") ?: "ar") }
    var night by remember { mutableStateOf(prefs.getBoolean("night", false)) }
    var locNote by remember { mutableStateOf<String?>(null) }
    var lat by remember { mutableStateOf(prefs.getString("lat", "51.5") ?: "51.5") }
    var lon by remember { mutableStateOf(prefs.getString("lon", "-0.1") ?: "-0.1") }
    var now by remember { mutableStateOf(System.currentTimeMillis()) }
    var selected by remember { mutableStateOf<SkyObject?>(null) }
    var target by remember { mutableStateOf(prefs.getString("target", "").orEmpty()) }
    val pose = rememberSkyPose(ctx)
    val main = remember { Handler(Looper.getMainLooper()) }

    val dLat = lat.toDoubleOrNull() ?: 51.5
    val dLon = lon.toDoubleOrNull() ?: -0.1
    fun saveLocation() { prefs.edit().putString("lat", lat).putString("lon", lon).apply() }

    // Phone location (2026-11-29): one coarse fix from what Android already knows - no tracking, no network call.
    val askLoc = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { ok ->
        if (ok) lastKnown(ctx)?.let { (a, b) -> lat = "%.4f".format(java.util.Locale.US, a); lon = "%.4f".format(java.util.Locale.US, b); saveLocation(); locNote = "Using the phone's location" }
            ?: run { locNote = "The phone has no recent location yet - open Maps once, or type it" }
        else locNote = "Location permission refused - type latitude and longitude instead"
    }
    fun usePhoneLocation() {
        if (androidx.core.content.ContextCompat.checkSelfPermission(ctx, Manifest.permission.ACCESS_COARSE_LOCATION) ==
            android.content.pm.PackageManager.PERMISSION_GRANTED) {
            lastKnown(ctx)?.let { (a, b) -> lat = "%.4f".format(java.util.Locale.US, a); lon = "%.4f".format(java.util.Locale.US, b); saveLocation(); locNote = "Using the phone's location" }
                ?: run { locNote = "The phone has no recent location yet - open Maps once, or type it" }
        } else askLoc.launch(Manifest.permission.ACCESS_COARSE_LOCATION)
    }

    // Night mode: the whole page in red so your eyes stay dark-adapted (2026-11-29).
    val redTint = if (night) Modifier.drawWithContent {
        drawContent()
        drawRect(Color(0xFFFF2A1A), blendMode = androidx.compose.ui.graphics.BlendMode.Multiply)
    } else Modifier
    Scaffold(modifier = redTint, topBar = { HlBackHeader("Astro", { nav.popBackStack() }, kicker = "Offline // Sky") }) { pad ->
        Column(Modifier.padding(pad).fillMaxSize().verticalScroll(rememberScrollState()).padding(horizontal = 12.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp)) {
            ChipRow {
                listOf("ar" to "AR sky", "map" to "Sky map", "plan" to "Plan", "tools" to "Tools", "fix" to "Star fix", "camera" to "Camera").forEach { (k, label) ->
                    HlChip(label, tab == k) { tab = k; prefs.edit().putString("tab", k).apply() }
                }
                HlChip("Night red", night) { night = !night; prefs.edit().putBoolean("night", night).apply() }
            }
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                OutlinedTextField(lat, { lat = it }, singleLine = true, label = { Text("Lat") },
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Decimal), modifier = Modifier.weight(1f))
                OutlinedTextField(lon, { lon = it }, singleLine = true, label = { Text("Lon") },
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Decimal), modifier = Modifier.weight(1f))
                HlButton("Save", small = true, onClick = { saveLocation() })
            }
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                HlButton("Use phone location", small = true, onClick = { usePhoneLocation() })
                locNote?.let { Text(it, style = MaterialTheme.typography.bodySmall, color = P.mute) }
            }
            when (tab) {
                "ar" -> ArSkyView(dLat, dLon, target, { t -> target = t; prefs.edit().putString("target", t).apply() }, night)
                "tools" -> ToolsTab(dLat, dLon, now)
                "map" -> SkyMapTab(dLat, dLon, now, { now = it }, selected) { selected = it }
                "plan" -> PlanTab(ctx, dLat, dLon, now, target) { t ->
                    target = t; prefs.edit().putString("target", t).apply()
                }
                "fix" -> FixTab(ctx, pose, selected, prefs, main)
                "camera" -> CameraExtrasTab(id, nav)
            }
        }
    }
}

private data class Plotted(val obj: SkyObject, val altDeg: Double, val p: Offset)

/** The newest coarse location Android already has (GPS or network), or null. */
@android.annotation.SuppressLint("MissingPermission")
private fun lastKnown(ctx: Context): Pair<Double, Double>? = runCatching {
    val lm = ctx.getSystemService(android.location.LocationManager::class.java) ?: return null
    lm.getProviders(true).mapNotNull { lm.getLastKnownLocation(it) }.maxByOrNull { it.time }?.let { it.latitude to it.longitude }
}.getOrNull()

/** Astrophotography helpers: twilight ladder, polar alignment, untrailed exposure limits. All offline. */
@Composable
private fun ToolsTab(lat: Double, lon: Double, now: Long) {
    val fmt = java.text.SimpleDateFormat("HH:mm", java.util.Locale.getDefault())
    fun t(ms: Long?) = ms?.let { fmt.format(java.util.Date(it)) } ?: "—"
    val tw = remember(lat, lon, now / 600_000L) { AstroMath.twilight(now, lat, lon) }
    PanelHead("Tonight", "twilight")
    Text("Sunset ${t(tw.sunsetMs)} · civil ${t(tw.civilMs)} · nautical ${t(tw.nauticalMs)} · astronomical ${t(tw.astroMs)}",
        style = MaterialTheme.typography.bodySmall)
    val darkH = if (tw.astroMs != null && tw.astroEndMs != null) (tw.astroEndMs - tw.astroMs) / 3_600_000.0 else 0.0
    Text(if (tw.astroMs == null) "No full darkness tonight (summer twilight at this latitude)"
         else "Truly dark ${t(tw.astroMs)} → ${t(tw.astroEndMs)} (${"%.1f".format(darkH)} h) · sunrise ${t(tw.sunriseMs)}",
        style = MaterialTheme.typography.bodySmall, color = P.acc)
    val jd = AstroMath.julianDate(now)
    val moonAa = AstroMath.altAz(AstroMath.moon(jd), lat, lon, jd)
    val moonRs = remember(lat, lon, now / 600_000L) { val m = AstroMath.moon(jd); AstroMath.riseSet("Moon", m.raH, m.decDeg, lat, lon, now) }
    Text("Moon ${AstroMath.moonIllumination(jd).toInt()}% lit, now ${moonAa.altDeg.toInt()}° · rises ${t(moonRs.riseMs)} · sets ${t(moonRs.setMs)}",
        style = MaterialTheme.typography.bodySmall, color = P.mute)

    GroupLbl("Polar alignment")
    val (clock, dist) = AstroMath.polarClock(lat, lon, jd)
    fun clockText(c: Double): String { val h = c.toInt().let { if (it == 0) 12 else it }; val m = ((c - c.toInt()) * 60).toInt(); return "%d:%02d".format(h, m) }
    val star = if (lat >= 0) "Polaris" else "Sigma Octantis"
    Text("$star sits ${"%.2f".format(dist)}° from the pole at ${clockText(clock)} o'clock (as seen by eye). " +
         "In an inverting polar scope put it at ${clockText((clock + 6.0) % 12.0)}.", style = MaterialTheme.typography.bodySmall)
    Canvas(Modifier.fillMaxWidth().aspectRatio(2.2f)) {
        val c = Offset(size.width / 2f, size.height / 2f); val rr = size.height * 0.42f
        drawCircle(P.line, rr, c, style = androidx.compose.ui.graphics.drawscope.Stroke(2f))
        for (h in 0 until 12) { val a = Math.toRadians(h * 30.0)
            drawLine(P.line, c + Offset((rr * 0.9f * kotlin.math.sin(a)).toFloat(), (-rr * 0.9f * kotlin.math.cos(a)).toFloat()),
                c + Offset((rr * kotlin.math.sin(a)).toFloat(), (-rr * kotlin.math.cos(a)).toFloat()), 2f) }
        drawCircle(P.acc, 4f, c)
        val a = Math.toRadians(clock * 30.0)
        drawCircle(Color(0xFFFFD54F), 9f, c + Offset((rr * 0.75f * kotlin.math.sin(a)).toFloat(), (-rr * 0.75f * kotlin.math.cos(a)).toFloat()))
    }

    GroupLbl("Longest exposure without star trails")
    val prefs = LocalContext.current.getSharedPreferences("astro", Context.MODE_PRIVATE)
    var focal by remember { mutableStateOf(prefs.getString("focal", "18") ?: "18") }
    var aperture by remember { mutableStateOf(prefs.getString("aperture", "3.5") ?: "3.5") }
    var crop by remember { mutableStateOf(prefs.getString("crop", "1.53") ?: "1.53") }
    var pitch by remember { mutableStateOf(prefs.getString("pitch", "3.9") ?: "3.9") }
    Text("Defaults are the Nikon D5500 (APS-C ×1.53, 3.9 µm pixels) with the 18-55 kit lens.", style = MaterialTheme.typography.bodySmall, color = P.mute)
    Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
        for ((label, v, set, key) in listOf(
            Quad("Focal mm", focal, { x: String -> focal = x }, "focal"), Quad("f/", aperture, { x: String -> aperture = x }, "aperture"),
            Quad("Crop", crop, { x: String -> crop = x }, "crop"), Quad("Pixel µm", pitch, { x: String -> pitch = x }, "pitch"))) {
            OutlinedTextField(v, { set(it); prefs.edit().putString(key, it).apply() }, singleLine = true, label = { Text(label) },
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Decimal), modifier = Modifier.weight(1f))
        }
    }
    val f = focal.toDoubleOrNull()?.takeIf { it > 0 }
    val n = aperture.toDoubleOrNull()?.takeIf { it > 0 }
    val cr = crop.toDoubleOrNull()?.takeIf { it > 0 } ?: 1.0
    val pp = pitch.toDoubleOrNull()?.takeIf { it > 0 }
    if (f != null) {
        Text("500 rule: ${"%.1f".format(AstroMath.rule500(f, cr))} s" +
             (if (n != null && pp != null) "  ·  NPF (sharp stars): ${"%.1f".format(AstroMath.npfRule(f, n, pp))} s on the equator, " +
                 "${"%.1f".format(AstroMath.npfRule(f, n, pp, 60.0))} s at 60° declination" else ""),
            style = MaterialTheme.typography.bodyMedium, color = P.acc)
        Text("Longer than this needs a tracking mount; stack many short frames instead (the camera page sends frames to the server).",
            style = MaterialTheme.typography.bodySmall, color = P.mute)
    }
}

private data class Quad(val a: String, val b: String, val c: (String) -> Unit, val d: String)

/** Zenith-centred all-sky projection: north at the top, east at the left, horizon at the rim. */
private fun plot(size: Size, lat: Double, lon: Double, jd: Double): List<Plotted> {
    if (size.width <= 0f || size.height <= 0f) return emptyList()
    val cx = size.width / 2f; val cy = size.height / 2f
    val r = min(size.width, size.height) * 0.46f
    val out = mutableListOf<Plotted>()
    for (o in AstroCatalog.ALL + AstroMath.solarSystem(jd)) {
        val aa = AstroMath.altAz(o, lat, lon, jd)
        if (aa.altDeg < -1.0) continue
        val rr = r * ((90.0 - aa.altDeg.coerceAtLeast(0.0)) / 90.0).toFloat()
        val a = Math.toRadians(aa.azDeg)
        out.add(Plotted(o, aa.altDeg, Offset(cx - rr * kotlin.math.sin(a).toFloat(), cy - rr * kotlin.math.cos(a).toFloat())))
    }
    return out
}

@Composable
private fun SkyMapTab(lat: Double, lon: Double, now: Long, onTime: (Long) -> Unit, selected: SkyObject?, onSelect: (SkyObject) -> Unit) {
    var canvas by remember { mutableStateOf(Size.Zero) }
    val jd = AstroMath.julianDate(now)
    val points = remember(canvas, lat, lon, now) { plot(canvas, lat, lon, jd) }
    val line = P.line; val acc = P.acc; val acc2 = P.acc2; val text = P.text; val mute = P.mute
    PanelHead("Sky map", "$lat°, $lon°")
    Text("Sky map: phone flat, north at the top, east on the left. Planets yellow, Moon white, lines are constellation figures. " +
         "Tap a star to select it for the star fix.",
        style = MaterialTheme.typography.bodySmall, color = mute)
    Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
        HlButton("Now", small = true, onClick = { onTime(System.currentTimeMillis()) })
        HlButton("-3 h", small = true, onClick = { onTime(now - 3 * 3_600_000L) })
        HlButton("+3 h", small = true, onClick = { onTime(now + 3 * 3_600_000L) })
    }
    Box(Modifier.fillMaxWidth().aspectRatio(1f).clip(RoundedCornerShape(8.dp))
        .background(Color(0xFF050A12)).border(1.dp, line, RoundedCornerShape(8.dp))
        .onSizeChanged { canvas = Size(it.width.toFloat(), it.height.toFloat()) }
        .pointerInput(points) {
            detectTapGestures { o -> points.minByOrNull { (it.p - o).getDistanceSquared() }?.let { hit ->
                if ((hit.p - o).getDistance() < 30f) onSelect(hit.obj)
            } }
        }) {
        Canvas(Modifier.fillMaxSize()) {
            val cx = size.width / 2f; val cy = size.height / 2f
            val r = min(size.width, size.height) * 0.46f
            drawCircle(line, radius = r, style = androidx.compose.ui.graphics.drawscope.Stroke(width = 1f))
            for (f in listOf(1f / 3f, 2f / 3f)) drawCircle(line.copy(alpha = 0.45f), radius = r * f,
                style = androidx.compose.ui.graphics.drawscope.Stroke(width = 1f))
            drawLine(line, Offset(cx - r, cy), Offset(cx + r, cy), 1f)
            drawLine(line, Offset(cx, cy - r), Offset(cx, cy + r), 1f)
            val at = points.associateBy { it.obj.name }
            for ((_, lines) in AstroCatalog.CONSTELLATIONS) for ((a, b) in lines) {
                val pa = at[a] ?: continue; val pb = at[b] ?: continue
                drawLine(acc.copy(alpha = 0.35f), pa.p, pb.p, 1.2f)
            }
            val paint = android.graphics.Paint().apply { color = android.graphics.Color.argb(200, 220, 230, 245); textSize = 26f; isAntiAlias = true }
            for (p in points) {
                val base = when (p.obj.kind) { "star" -> acc; "planet" -> Color(0xFFFFD54F); "moon" -> Color(0xFFECEFF1); "sun" -> Color(0xFFFFB300); else -> acc2 }
                val radius = when (p.obj.kind) { "moon" -> 9f; "sun" -> 10f; "planet" -> 5f
                    else -> (5.0 - p.obj.mag * 0.55).coerceIn(1.6, 6.0).toFloat() }
                drawCircle(base, radius, p.p, alpha = if (p.altDeg > 8) 1f else 0.35f)
                if (p.obj.kind != "star" && p.obj.kind != "galaxy" && p.obj.kind != "nebula" && p.obj.kind != "cluster" || p.obj.mag < 0.5)
                    drawContext.canvas.nativeCanvas.drawText(p.obj.name, p.p.x + 8f, p.p.y - 6f, paint)
                if (selected?.name == p.obj.name) drawCircle(text, radius + 4f, p.p,
                    style = androidx.compose.ui.graphics.drawscope.Stroke(width = 1.5f))
            }
        }
        Row(Modifier.padding(6.dp), verticalAlignment = Alignment.CenterVertically) {
            Text("N", color = text, style = MaterialTheme.typography.labelSmall)
            Text("   E ← · → W   ", color = mute, style = MaterialTheme.typography.labelSmall)
        }
    }
    Text("Selected: ${selected?.name ?: "none"}  ·  ${points.size} objects above the horizon",
        style = MaterialTheme.typography.bodySmall, color = if (selected != null) acc else mute)
    Text(java.text.SimpleDateFormat("yyyy-MM-dd HH:mm", java.util.Locale.getDefault()).format(java.util.Date(now)) +
         "  ·  JD ${"%.3f".format(jd)}", style = MaterialTheme.typography.bodySmall, color = mute)
}

@Composable
private fun PlanTab(ctx: Context, lat: Double, lon: Double, now: Long, target: String, onTarget: (String) -> Unit) {
    val jd = AstroMath.julianDate(now)
    val dark = remember(lat, lon, now) { AstroMath.nextDarkness(now, lat, lon) }
    val djd = AstroMath.julianDate(dark ?: now)
    val sun = AstroMath.sun(djd)
    val moon = AstroMath.moon(djd)
    val moonAlt = AstroMath.altAz(moon, lat, lon, djd).altDeg
    val illum = AstroMath.moonIllumination(djd)
    PanelHead("Tonight", if (dark != null) "astronomical dusk" else "no dusk")
    Text((dark?.let { java.text.SimpleDateFormat("EEE d MMM HH:mm", java.util.Locale.getDefault()).format(java.util.Date(it)) }
        ?: "No astronomical darkness within six days (high latitude / midnight sun)"), style = MaterialTheme.typography.bodyMedium)
    Text("Moon ${illum.toInt()}% lit, ${moonAlt.toInt()}° high at dusk  ·  Sun ${sun.decDeg.toInt()}° dec",
        style = MaterialTheme.typography.bodySmall, color = P.mute)
    GroupLbl("Targets (at darkness)")
    val ranked = remember(lat, lon, djd) { AstroCatalog.DSO.map { it to AstroMath.altAz(it, lat, lon, djd) }.sortedByDescending { it.second.altDeg } }
    for ((o, aa) in ranked) {
        val on = o.name == target
        ListRow(o.name, "${o.note}  ·  ${aa.altDeg.toInt()}° up  ·  mag ${o.mag}", onClick = { onTarget(o.name) }) {
            if (on) Tag("PLANNED", P.acc) else Tag("${aa.altDeg.toInt()}°", if (aa.altDeg > 30) P.good else P.mute)
        }
    }
    if (target.isNotBlank()) {
        val o = AstroCatalog.byName(target)
        if (o != null) {
            val aa = AstroMath.altAz(o, lat, lon, djd)
            GroupLbl("Session plan")
            Text("${o.name}: best around ${java.text.SimpleDateFormat("HH:mm", java.util.Locale.getDefault()).format(java.util.Date(dark ?: now))}, " +
                 "peak ${aa.altDeg.toInt()}°", style = MaterialTheme.typography.bodySmall)
            Text(AstroMath.exposureAdvice(illum, moonAlt, aa.altDeg), style = MaterialTheme.typography.bodySmall, color = P.acc)
            HlButton("Copy plan", small = true, onClick = {
                val text = "Astro plan ${java.text.SimpleDateFormat("d MMM", java.util.Locale.getDefault()).format(java.util.Date(now))}\n" +
                    "Dark: ${dark?.let { java.text.SimpleDateFormat("HH:mm", java.util.Locale.getDefault()).format(java.util.Date(it)) } ?: "none"}\n" +
                    "Moon ${illum.toInt()}% at ${moonAlt.toInt()}°\nTarget ${o.name}, peak ${aa.altDeg.toInt()}°\n" +
                    AstroMath.exposureAdvice(illum, moonAlt, aa.altDeg)
                ctx.getSystemService(android.content.ClipboardManager::class.java)?.let { cm ->
                    cm.setPrimaryClip(android.content.ClipData.newPlainText("Astro plan", text))
                }
            })
        }
    }
}

/** Two ways to identify stars: camera blobs or pointing the phone and naming the star. */
@Composable
private fun FixTab(ctx: Context, pose: State<SkyAttitude>, selected: SkyObject?, prefs: android.content.SharedPreferences, main: Handler) {
    var mode by remember { mutableStateOf("manual") }
    var fov by remember { mutableStateOf(prefs.getString("fov", "60") ?: "60") }
    var night by remember { mutableStateOf(true) }
    var cameraOn by remember { mutableStateOf(false) }
    var camStatus by remember { mutableStateOf("Camera off") }
    val cam = remember { StarCamera(ctx) }
    val obs = remember { mutableStateListOf<AstroMath.StarObs>() }
    var match by remember { mutableStateOf<StarMatch.Match?>(null) }
    val ask = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { ok ->
        if (ok) cameraOn = true else camStatus = "Camera permission denied - use Manual instead"
    }
    // The longitude depends on when the stars were seen, not on the time shown on the sky map (15 degrees an hour).
    var markedAt by remember { mutableStateOf(System.currentTimeMillis()) }
    val fix = remember(obs.toList(), markedAt) { AstroMath.solveFix(obs, AstroMath.julianDate(markedAt)) }

    DisposableEffect(Unit) { onDispose { cam.stop() } }
    // Only the on/off and night switches restart the camera. Sensor values are read from the State inside the frame
    // callback - using them as a key would tear down and reopen the camera on every compass update.
    // 2026-11-29 (owner: "show the camera view"): a live preview with the bright points it found marked on it.
    var texView by remember { mutableStateOf<android.view.TextureView?>(null) }
    var seen by remember { mutableStateOf<List<StarMatch.Blob>>(emptyList()) }
    LaunchedEffect(cameraOn, night, fov.toDoubleOrNull(), texView) {
        if (!cameraOn || texView?.surfaceTexture == null) return@LaunchedEffect
        cam.stop()
        camStatus = "Watching the sky… point at a star field and hold still"
        val ok = cam.start(night, texView) { y, w, h ->
            // Frames come in the sensor's landscape orientation: turn the points upright before using them.
            val blobs = StarMatch.findBlobs(y, w, h).map { StarMatch.toPortrait(it, cam.sensorOrientation) }
            val turned = cam.sensorOrientation % 180 != 0
            val aspect = if (turned) w.toDouble() / h else h.toDouble() / w
            val width = if (cam.fovShort > 0) cam.fovShort else (fov.toDoubleOrNull() ?: 60.0).coerceIn(20.0, 120.0)
            main.post { seen = blobs }
            if (blobs.size >= 2) {
                val rotation = pose.value.rotation
                val rays = blobs.map { StarMatch.blobToAltAz(it, width, rotation, aspect) }
                val m = StarMatch.identify(rays, AstroMath.julianDate(System.currentTimeMillis()))
                main.post { match = m; camStatus = m.note + if (m.ok) " - fix ready" else "" }
            } else main.post { camStatus = "${blobs.size} bright points found; need at least two" }
        }
        if (!ok) { camStatus = "No back camera available"; cameraOn = false }
    }
    fun stopCamera() { cameraOn = false; cam.stop(); seen = emptyList(); camStatus = "Camera off" }
    fun saveFix() {
        if (!fix.ok) return
        prefs.edit().putString("lat", "%.4f".format(java.util.Locale.US, fix.latDeg)).putString("lon", "%.4f".format(java.util.Locale.US, fix.lonDeg)).apply()
        camStatus = "Saved ${fix.latDeg}, ${fix.lonDeg} as this phone's rough location (use it in the map / planner)"
    }

    PanelHead("Star fix", if (fix.ok) "rough fix" else "needs stars")
    ChipRow {
        HlChip("Point + name", mode == "manual") { mode = "manual" }
        HlChip("Camera", mode == "camera") { mode = "camera" }
    }
    if (mode == "manual") {
        Text("Aim the back of the phone at each star, then mark it. Two or more stars give a rough lat/lon; " +
             "compass and level error means a few degrees, not a GPS fix.", style = MaterialTheme.typography.bodySmall, color = P.mute)
        val att = pose.value
        Text("Sensor: ${if (att.valid) "alt ${att.altDeg.toInt()}° / az ${att.azDeg.toInt()}°" else "waiting for compass…"}",
            style = MaterialTheme.typography.bodySmall, color = if (att.valid) P.good else P.mute)
        val star = selected ?: AstroCatalog.byName("Polaris")
        if (star != null) {
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                Text(star.name, Modifier.weight(1f), style = MaterialTheme.typography.bodyMedium)
                HlButton("Mark here", small = true, enabled = att.valid, onClick = {
                    val p = pose.value
                    markedAt = System.currentTimeMillis()
                    obs.add(AstroMath.StarObs(star.name, star.raH, star.decDeg, p.altDeg, p.azDeg))
                })
            }
        }
        Text("Tap a star on the sky map first to change which star you are marking.", style = MaterialTheme.typography.bodySmall, color = P.mute)
        if (obs.isNotEmpty()) {
            Text("Marked: ${obs.joinToString { it.name }}", style = MaterialTheme.typography.bodySmall)
            HlButton("Remove last", small = true, onClick = { obs.removeAt(obs.size - 1) })
        }
    } else {
        Text("Use the back camera at night. It looks for bright points, matches their separations to the offline star " +
             "catalogue, then solves the position. Hold the phone still; approximate horizontal field of view matters.",
            style = MaterialTheme.typography.bodySmall, color = P.mute)
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            OutlinedTextField(fov, { fov = it }, singleLine = true, label = { Text("Field of view °") },
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number), modifier = Modifier.weight(1f))
            HlSwitch(night, { night = it })
            Text("long exposure", style = MaterialTheme.typography.bodySmall)
        }
        Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            HlButton(if (cameraOn) "Stop camera" else "Start camera", small = true, onClick = {
                if (cameraOn) stopCamera()
                else if (androidx.core.content.ContextCompat.checkSelfPermission(ctx, Manifest.permission.CAMERA) ==
                    android.content.pm.PackageManager.PERMISSION_GRANTED) cameraOn = true
                else ask.launch(Manifest.permission.CAMERA)
            })
            match?.let { m -> if (m.stars.isNotEmpty()) Text("Matched: ${m.stars.joinToString { it.star.name }}",
                style = MaterialTheme.typography.bodySmall, color = P.acc, modifier = Modifier.weight(1f)) }
        }
        if (cameraOn) {
            Box(Modifier.fillMaxWidth().aspectRatio(3f / 4f).clip(RoundedCornerShape(8.dp)).background(Color.Black)) {
                androidx.compose.ui.viewinterop.AndroidView({ c -> android.view.TextureView(c).also { tv ->
                    tv.surfaceTextureListener = object : android.view.TextureView.SurfaceTextureListener {
                        override fun onSurfaceTextureAvailable(st: android.graphics.SurfaceTexture, w: Int, h: Int) { texView = tv }
                        override fun onSurfaceTextureSizeChanged(st: android.graphics.SurfaceTexture, w: Int, h: Int) = Unit
                        override fun onSurfaceTextureDestroyed(st: android.graphics.SurfaceTexture): Boolean { cam.stop(); texView = null; return true }
                        override fun onSurfaceTextureUpdated(st: android.graphics.SurfaceTexture) = Unit
                    }
                } }, Modifier.fillMaxSize())
                val names = match?.stars.orEmpty().associate { it.blob to it.star.name }
                val paint = remember { android.graphics.Paint().apply { color = android.graphics.Color.rgb(255, 213, 79); textSize = 30f; isAntiAlias = true } }
                Canvas(Modifier.fillMaxSize()) {
                    seen.forEachIndexed { i, b ->
                        val c = Offset((b.x * size.width).toFloat(), (b.y * size.height).toFloat())
                        drawCircle(Color(0xFFFFD54F), 16f, c, style = androidx.compose.ui.graphics.drawscope.Stroke(2.5f))
                        names[i]?.let { drawContext.canvas.nativeCanvas.drawText(it, c.x + 20f, c.y - 10f, paint) }
                    }
                }
            }
        }
        Text(camStatus, style = MaterialTheme.typography.bodySmall, color = P.mute)
    }
    if (fix.stars >= 2) {
        GroupLbl("Result")
        Text("${fix.latDeg}, ${fix.lonDeg}  ·  error ${fix.errorDeg.toInt()}°  ·  ${fix.stars} stars",
            style = MaterialTheme.typography.bodyMedium, color = if (fix.ok) P.good else P.bad)
        Text(fix.note + if (!fix.ok) " - add more stars or check what you marked" else "", style = MaterialTheme.typography.bodySmall)
        HlButton("Use as this phone's location", small = true, enabled = fix.ok, onClick = { saveFix() })
    }
}

@Composable
private fun CameraExtrasTab(id: String, nav: NavHostController) {
    PanelHead("Nikon D5500", "PTP / Wi-Fi")
    Text("The camera page already does live view, shutter, autofocus, manual focus nudges, image download, " +
         "a phone copy, sending frames to the server and stacking. The intervalometer below sits on that page.",
        style = MaterialTheme.typography.bodySmall, color = P.mute)
    HlButton("Open camera remote", onClick = { nav.navigate("camera/$id") })
    HlButton("Open tonight's sky chart on the server", onClick = { nav.navigate("program/$id/sky") })
    GroupLbl("Extra astro controls")
    Text("• Intervalometer: first delay, shot count and gap, cancel any time.\n" +
         "• Bulb / long exposure: the D5500 does not expose a reliable bulb shutter over PTP/IP from the phone; " +
         "set long exposure on the camera body and trigger with the intervalometer.\n" +
         "• Planner exposure advice and moon / twilight data are on the Plan tab (offline).",
        style = MaterialTheme.typography.bodySmall, color = P.mute)
}
