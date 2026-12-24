package dev.homelab.phone

import android.graphics.BitmapFactory
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.foundation.Image
import androidx.compose.foundation.gestures.detectDragGestures
import androidx.compose.foundation.gestures.detectTransformGestures
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.runtime.DisposableEffect
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.clipToBounds
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.TransformOrigin
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.unit.IntOffset
import androidx.compose.ui.layout.onSizeChanged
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
import androidx.compose.material3.OutlinedTextField
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONObject

/** Two pointer moves with the button in the same state: only the last one matters. */
internal fun sameMove(a: JSONObject, b: JSONObject): Boolean =
    a.optString("type") == "move" && b.optString("type") == "move" && a.optBoolean("down") == b.optBoolean("down")

/**
 * Native screens (2.92, owner: "the Screens page is still a web page"): the server's own desktop, the Linux test
 * machine and the remote browser, drawn by the app itself. The server reads the screen over VNC and sends a picture
 * about twice a second; taps, long-press (right click), drags, the scroll buttons, the key row and the text box go back.
 * Server: agent/vnc_native.py + routes_screen.py.
 */
@Composable
fun ScreenViewerScreen(id: String, nav: NavHostController) {
    val r = rememberRunner()
    val scope = rememberCoroutineScope()
    val ctx = LocalContext.current
    var list by keptState<JSONObject?>("ScreenViewer.ScreenViewerScreen.list:$id", null)
    var target by remember { mutableStateOf("pc") }
    var frame by remember { mutableStateOf<ImageBitmap?>(null) }
    var err by remember { mutableStateOf<String?>(null) }
    var text by remember { mutableStateOf("") }
    var tick by remember { mutableStateOf(0) }
    // 2026-12-18 (AnyDesk-style): quality, pinch zoom + pan, trackpad mode, full-screen landscape, clipboard both ways
    var quality by remember { mutableStateOf(ctx.getSharedPreferences("screen", 0).getString("quality", "balanced") ?: "balanced") }
    var zoom by remember { mutableStateOf(1f) }
    var pan by remember { mutableStateOf(Offset.Zero) }
    var zoomMode by remember { mutableStateOf(false) }
    var trackpad by remember { mutableStateOf(false) }
    var cursor by remember { mutableStateOf(Offset(0.5f, 0.5f)) }
    var full by remember { mutableStateOf(false) }
    var showKeys by remember { mutableStateOf(false) }
    var boxSize by remember { mutableStateOf(androidx.compose.ui.unit.IntSize.Zero) }
    // 2026-11-30: Tor screen links are saved on the server, outside every media library.
    var link by remember { mutableStateOf("") }
    var torMsg by remember { mutableStateOf<String?>(null) }
    var torItems by keptState<JSONObject?>("ScreenViewer.ScreenViewerScreen.torItems:$id", null)
    var torTick by remember { mutableStateOf(0) }
    LaunchedEffect(id, target, torTick) {
        if (target == "tor") {
            while (isActive) {
                runCatching { Repo.torLinks(id) }.onSuccess { torItems = it }
                delay(3_000)
            }
        }
    }
    LaunchedEffect(id, tick) { list = runCatching { Repo.screens(id) }.getOrNull() }
    val up = list?.optJSONObject(target)?.optBoolean("up") == true
    LaunchedEffect(id, target, up) {
        frame = null; err = null
        if (!up) return@LaunchedEffect
        while (isActive) {
            val (fw, fq) = when (quality) { "fast" -> 960 to 45; "sharp" -> 1920 to 80; else -> 1280 to 60 }
            runCatching { Repo.screenFrame(id, target, fw, fq) }.onSuccess { b ->
                if (b.isNotEmpty()) withContext(Dispatchers.Default) { BitmapFactory.decodeByteArray(b, 0, b.size) }?.let { frame = it.asImageBitmap(); err = null }
            }.onFailure { err = it.message }
            delay(if (quality == "fast") 300 else 450)
        }
    }
    // One at a time and in order: a click must not overtake the move before it, nor Ctrl+V the clipboard it pastes.
    val events = remember(id, target) { Channel<JSONObject>(Channel.UNLIMITED) }
    LaunchedEffect(events) {
        var held: JSONObject? = null
        while (true) {
            var ev = held ?: events.receive()
            held = null
            while (ev.optString("type") == "move") {   // on a slow line only the newest place of the finger matters
                val next = events.tryReceive().getOrNull() ?: break
                if (sameMove(ev, next)) ev = next else { held = next; break }
            }
            attempt { Repo.screenInput(id, target, ev) }.onFailure { err = it.message }
        }
    }
    fun send(ev: JSONObject) { events.trySend(ev) }
    fun key(k: String, vararg mods: String) = send(JSONObject().put("type", "key").put("key", k).put("mods", org.json.JSONArray(mods.toList())))
    val activity = ctx as? android.app.Activity
    DisposableEffect(full) {
        val before = activity?.requestedOrientation
        if (full) activity?.requestedOrientation = android.content.pm.ActivityInfo.SCREEN_ORIENTATION_SENSOR_LANDSCAPE
        onDispose { if (full) activity?.requestedOrientation = before ?: android.content.pm.ActivityInfo.SCREEN_ORIENTATION_UNSPECIFIED }
    }
    // the picture as drawn: a point on the box -> 0..1 on the remote screen (undoing zoom and pan)
    fun toScreen(o: Offset, w: Int, h: Int): Offset =
        Offset(((o.x - pan.x) / zoom / w).coerceIn(0f, 1f), ((o.y - pan.y) / zoom / h).coerceIn(0f, 1f))
    fun click(type: String, at: Offset, double: Boolean = false) =
        send(JSONObject().put("type", type).put("x", at.x).put("y", at.y).apply { if (double) put("double", true) })
    val screenBox: @Composable (Modifier) -> Unit = { mod ->
        val img = frame
        if (img != null) {
            Box(mod.aspectRatio(img.width.toFloat() / img.height).clipToBounds()
                .onSizeChanged { boxSize = it }
                .pointerInput(target, trackpad, zoomMode) {
                    detectTapGestures(
                        onTap = { o -> click("tap", if (trackpad) cursor else toScreen(o, size.width, size.height)) },
                        onDoubleTap = { o -> click("tap", if (trackpad) cursor else toScreen(o, size.width, size.height), true) },
                        onLongPress = { o -> click("right", if (trackpad) cursor else toScreen(o, size.width, size.height)) },
                    )
                }
                .pointerInput("move$target", trackpad, zoomMode) {
                    if (zoomMode) detectTransformGestures { centroid, p, z, _ ->
                        val nz = (zoom * z).coerceIn(1f, 5f)
                        // keep the point under the fingers still while zooming, then follow the pan
                        pan = ((pan - centroid) * (nz / zoom) + centroid + p).let {
                            Offset(it.x.coerceIn(size.width * (1 - nz), 0f), it.y.coerceIn(size.height * (1 - nz), 0f)) }
                        zoom = nz
                    } else if (trackpad) detectDragGestures { c, d ->
                        c.consume()   // a laptop touchpad: the finger moves the pointer, it doesn't press
                        cursor = Offset((cursor.x + d.x / size.width / zoom * 1.6f).coerceIn(0f, 1f),
                            (cursor.y + d.y / size.height / zoom * 1.6f).coerceIn(0f, 1f))
                        send(JSONObject().put("type", "move").put("x", cursor.x).put("y", cursor.y))
                    } else {
                        var at = Offset(0.5f, 0.5f)   // the button is let go where the finger was, that is where things are dropped
                        fun drag(o: Offset, down: Boolean) {
                            at = o
                            send(JSONObject().put("type", "move").put("down", down).put("x", o.x).put("y", o.y))
                        }
                        detectDragGestures(
                            onDragStart = { o -> drag(toScreen(o, size.width, size.height), true) },
                            onDrag = { c, _ -> drag(toScreen(c.position, size.width, size.height), true) },
                            onDragEnd = { drag(at, false) },
                            onDragCancel = { drag(at, false) },
                        )
                    }
                }) {
                Image(img, "Screen", Modifier.fillMaxSize().graphicsLayer(scaleX = zoom, scaleY = zoom, translationX = pan.x,
                    translationY = pan.y, transformOrigin = TransformOrigin(0f, 0f)), contentScale = ContentScale.FillBounds)
                if (trackpad) Box(Modifier.offset { IntOffset((cursor.x * boxSize.width * zoom + pan.x).toInt() - 8.dp.roundToPx(),
                    (cursor.y * boxSize.height * zoom + pan.y).toInt() - 8.dp.roundToPx()) }.size(16.dp).clip(CircleShape).background(Color(0xCCFF5533)))
            }
        } else if (list?.optJSONObject(target)?.optBoolean("up") == true) Lbl("Connecting to the screen…", modifier = Modifier.padding(12.dp))
    }
    fun pastePhoneClipboard() {
        val cm = ctx.getSystemService(android.content.ClipboardManager::class.java)
        val t = cm?.primaryClip?.takeIf { it.itemCount > 0 }?.getItemAt(0)?.coerceToText(ctx)?.toString().orEmpty()
        if (t.isBlank()) { err = "The phone's clipboard is empty"; return }
        send(JSONObject().put("type", "clipboard").put("text", t)); key("v", "ctrl")
    }
    fun copyLaptopClipboard() = scope.launch {
        runCatching { Repo.screenClipboard(id, target) }.onSuccess { c ->
            val t = c?.optString("text").orEmpty()
            if (t.isBlank()) err = "Copy something on the laptop first (Ctrl+C), then press this"
            else { ctx.getSystemService(android.content.ClipboardManager::class.java)
                ?.setPrimaryClip(android.content.ClipData.newPlainText("Laptop", t)); err = null }
        }.onFailure { err = it.message }
    }
    if (full) {   // full screen: only the picture and a thin control strip
        Box(Modifier.fillMaxSize().background(Color.Black)) {
            screenBox(Modifier.align(Alignment.Center).fillMaxSize())
            Row(Modifier.align(Alignment.TopEnd).padding(6.dp), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                HlChip(if (trackpad) "Touchpad ✓" else "Touchpad", trackpad) { trackpad = !trackpad }
                HlChip(if (zoomMode) "Zoom ✓" else "Zoom", zoomMode) { zoomMode = !zoomMode; if (!zoomMode) { zoom = 1f; pan = Offset.Zero } }
                HlChip("Keys", showKeys) { showKeys = !showKeys }
                HlChip("Exit", false) { full = false }
            }
            if (showKeys) Column(Modifier.align(Alignment.BottomCenter).background(Color(0xCC000000)).padding(6.dp)) {
                ChipRow {
                    HlChip("Win", false) { key("win") }; HlChip("Esc", false) { key("esc") }; HlChip("Enter", false) { key("enter") }
                    HlChip("⌫", false) { key("backspace") }; HlChip("Alt+Tab", false) { key("tab", "alt") }
                    (1..12).forEach { n -> HlChip("F$n", false) { key("f$n") } }
                }
            }
        }
        return
    }
    Column(Modifier.fillMaxSize()) {
        HlBackHeader("Screens", { nav.popBackStack() }, kicker = "Server // Machines")
        Column(Modifier.padding(horizontal = 12.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            ChipRow {
                listOf("pc" to "Laptop (Windows)", "vm" to "Linux machine", "browser" to "Remote browser", "tor" to "Tor browser", "gaming" to "Gaming PC").filter { list?.has(it.first) != false }
                    // 2026-11-30 (owner): Tor is a real phone browser now, not a screen share.
                    .forEach { (k, l) -> HlChip(l, target == k) { if (k == "tor") nav.navigate("torbrowser/" + android.net.Uri.encode(id)) else target = k } }
            }
            if (!up && list != null) {
                Panel {
                    Text(when (target) {
                        "pc" -> "The server's desktop isn't running."
                        "gaming" -> "The gaming PC's desktop screen isn't running. Moonlight streams games now; install the PC screen server for desktop control."
                        "tor" -> (list?.optJSONObject("tor")?.optString("setup").orEmpty().ifBlank { "The Tor container is switched off." })
                        else -> "It is switched off."
                    }, fontSize = 14.sp)
                    if (target == "vm" || target == "browser" || target == "tor") HlButton(if (r.busy) "Starting…" else "Start", fill = true, enabled = !r.busy) {
                        r.run { Repo.screenControl(id, target, "start"); delay(4_000); tick++ }
                    }
                    if (target == "gaming") HlButton("Wake & play (Moonlight)", fill = true, enabled = !r.busy) {
                        r.run {
                            Repo.gpcPlay(id)
                            for (i in 1..20) {
                                val step = Repo.gpc(id)?.optJSONObject("play")?.optString("step").orEmpty()
                                if (step == "ready" || step == "done") break
                                delay(1_000)
                            }
                            openMoonlight(ctx)
                        }
                    }
                }
            }
            (err ?: r.error)?.let { Text(it, color = Bad, fontSize = 12.sp) }
        }
        screenBox(Modifier.fillMaxWidth().padding(horizontal = 4.dp))
        if (up) Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            ChipRow {
                HlChip("Full screen", false) { full = true }
                HlChip(if (trackpad) "Touchpad ✓" else "Touchpad", trackpad) { trackpad = !trackpad }
                HlChip(if (zoomMode) "Pinch zoom ✓" else "Pinch zoom", zoomMode) { zoomMode = !zoomMode; if (!zoomMode) { zoom = 1f; pan = Offset.Zero } }
                listOf("fast" to "Fast", "balanced" to "Balanced", "sharp" to "Sharp").forEach { (k, l) ->
                    HlChip(l, quality == k) { quality = k; ctx.getSharedPreferences("screen", 0).edit().putString("quality", k).apply() }
                }
            }
            ChipRow {
                HlChip("Paste phone clipboard", false) { pastePhoneClipboard() }
                HlChip("Copy laptop clipboard", false) { copyLaptopClipboard() }
                HlChip("Win", false) { key("win") }; HlChip("Ctrl+Alt+Del", false) { key("delete", "ctrl", "alt") }
                HlChip("Win+D", false) { key("d", "win") }; HlChip("Del", false) { key("delete") }
                HlChip("Home", false) { key("home") }; HlChip("End", false) { key("end") }
            }
            ChipRow { (1..12).forEach { n -> HlChip("F$n", false) { key("f$n") } } }
            ChipRow {
                HlChip("Esc", false) { key("esc") }; HlChip("Tab", false) { key("tab") }; HlChip("Enter", false) { key("enter") }
                HlChip("⌫", false) { key("backspace") }; HlChip("←", false) { key("left") }; HlChip("↑", false) { key("up") }
                HlChip("↓", false) { key("down") }; HlChip("→", false) { key("right") }
                HlChip("Scroll ↑", false) { send(JSONObject().put("type", "scroll").put("dy", -3).put("x", 0.5).put("y", 0.5)) }
                HlChip("Scroll ↓", false) { send(JSONObject().put("type", "scroll").put("dy", 3).put("x", 0.5).put("y", 0.5)) }
                HlChip("Ctrl+C", false) { key("c", "ctrl") }; HlChip("Ctrl+V", false) { key("v", "ctrl") }; HlChip("Alt+Tab", false) { key("tab", "alt") }
            }
            if (target == "gaming") HlButton("Moonlight game stream", small = true) {
                r.run { Repo.gpcPlay(id); openMoonlight(ctx) }
            }
            if (target == "tor") {
                Panel {
                    Text("Send a link to the Tor browser", fontSize = 14.sp, fontWeight = androidx.compose.ui.text.font.FontWeight.SemiBold)
                    OutlinedTextField(link, { link = it }, Modifier.fillMaxWidth(), singleLine = true,
                        placeholder = { Text("Paste a web or .onion link…") })
                    Row(Modifier.sideScroll(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        HlButton("Save page", small = true, enabled = link.isNotBlank() && !r.busy) {
                            val u = link.trim(); r.run {
                                runCatching { Repo.torSavePage(id, u) }.fold({ torMsg = "Page saved on the server." },
                                    { torMsg = friendlyError(it) })
                                link = ""; torTick++
                            }
                        }
                        HlButton("Bookmark", small = true, enabled = link.isNotBlank() && !r.busy) {
                            val u = link.trim(); r.run {
                                runCatching { Repo.torBookmark(id, u) }.fold({ torMsg = "Bookmark saved on the server." },
                                    { torMsg = friendlyError(it) })
                                torTick++
                            }
                        }
                        HlButton("Download file", small = true, enabled = link.isNotBlank() && !r.busy) {
                            val u = link.trim(); r.run {
                                runCatching { Repo.torDownload(id, u) }.fold({ torMsg = "Download started on the server." },
                                    { torMsg = friendlyError(it) })
                                link = ""; torTick++
                            }
                        }
                        HlButton("Stop Tor", small = true, enabled = !r.busy) {
                            r.run { Repo.screenControl(id, "tor", "stop"); delay(2_000); tick++ }
                        }
                    }
                    torMsg?.let { Text(it, fontSize = 12.sp, color = ThemeState.palette.acc) }
                    val pages = torItems?.optJSONArray("pages")?.objects().orEmpty()
                    val marks = torItems?.optJSONArray("bookmarks")?.objects().orEmpty()
                    val dl = torItems?.optJSONArray("downloads")?.objects().orEmpty()
                    Text("Saved on the server: Downloads/Tor Browser — pages, files and bookmarks. Nothing goes to a media library.",
                        fontSize = 11.sp, color = ThemeState.palette.mute)
                    if (pages.isNotEmpty() || marks.isNotEmpty() || dl.isNotEmpty()) {
                        Text("Saved: ${pages.size} pages · ${marks.size} bookmarks · ${dl.size} downloads", fontSize = 12.sp)
                        (dl + pages + marks).take(4).forEach { row ->
                            Text(listOfNotNull(row.optString("title"), row.optString("url")).filter { it.isNotBlank() }
                                .joinToString(" · ").take(90), fontSize = 11.sp, color = ThemeState.palette.mute, maxLines = 1, overflow = TextOverflow.Ellipsis)
                        }
                    }
                }
            }
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                OutlinedTextField(text, { text = it }, Modifier.weight(1f), singleLine = true, placeholder = { Text("Type on the screen…") })
                HlButton("Send", fill = true) { send(JSONObject().put("type", "text").put("text", text)); text = "" }
            }
            Hint(if (trackpad) "Touchpad: slide to move the pointer · tap = click · double-tap = double-click · hold = right-click."
                 else "Tap = click · double-tap = double-click · hold = right-click · drag = drag with the button down." +
                      (if (zoomMode) " Pinch zoom on: two fingers zoom and move the picture." else ""))
        }
    }
}
