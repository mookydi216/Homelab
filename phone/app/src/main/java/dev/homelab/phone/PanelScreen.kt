package dev.homelab.phone

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.verticalScroll
import androidx.compose.runtime.collectAsState
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.rememberScrollState
import androidx.compose.material3.Button
import androidx.compose.material3.Checkbox
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.gestures.detectTransformGestures
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.platform.LocalClipboardManager
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import androidx.navigation.NavHostController
import org.json.JSONArray
import org.json.JSONObject

/*
 * Server-driven screens (server: panels.py). The server sends a title and blocks (text, kv, list, chart, form,
 * button); each block points at an API route that already exists, so one renderer covers lights, integrations, AI
 * switches, history, dependencies, file health, clipboard, memos, photo search, security events and sandboxes.
 */

private val PLACEHOLDER = Regex("\\{([\\w.]+)\\}")

/** "{a.b}" filled from a row; lists are joined with ", ". */
private fun fill(t: String?, row: JSONObject): String =
    PLACEHOLDER.replace(t.orEmpty()) { m ->
        var v: Any? = row
        for (k in m.groupValues[1].split('.')) v = (v as? JSONObject)?.opt(k)
        when (v) {
            null, JSONObject.NULL -> ""
            is JSONArray -> (0 until v.length()).joinToString(", ") { v.opt(it).toString() }
            is Boolean -> if (v) "yes" else "no"
            else -> v.toString()
        }
    }.trim()

/** A JSON list of rows, or an object turned into one row per key (`_key`; plain values become `_item`). */
private fun rowsOf(d: Any?): List<JSONObject> = when (d) {
    is JSONArray -> (0 until d.length()).map { d.opt(it).let { x -> x as? JSONObject ?: JSONObject().put("_item", x) } }
    is JSONObject -> d.keys().asSequence().toList().map { k ->
        d.opt(k).let { v -> if (v is JSONObject) JSONObject(v.toString()).put("_key", k) else JSONObject().put("_key", k).put("_item", v) }
    }
    else -> emptyList()
}

private fun dig(root: JSONObject?, path: String?): Any? {
    var v: Any? = root
    if (!path.isNullOrBlank()) for (k in path.split('.')) v = (v as? JSONObject)?.opt(k)
    return v
}

/** Where a server panel lives in the app (2.60). The server says so in "place"; an older server doesn't, so the known
 *  ones are placed here, and anything else stays in the small Tools list. */
private val PANEL_PLACE = mapOf(
    "retro" to "library", "memos" to "library", "photos" to "library",
    "clipboard" to "settings", "devices" to "settings", "tunnel" to "settings", "ai" to "settings", "setup" to "settings",
    "security" to "settings", "integrations" to "settings",
    "history" to "server", "deps" to "server", "sentinel" to "server", "digest" to "server", "sandbox" to "server",
)

fun placeOf(p: JSONObject): String = p.optString("place").ifBlank { PANEL_PLACE[p.optString("id")] ?: "tools" }

/** The server's panel list, fetched once per server and shared by the hubs and Settings. */
object PanelList {
    val byServer = kotlinx.coroutines.flow.MutableStateFlow<Map<String, List<JSONObject>>>(emptyMap())
    suspend fun load(id: String) {
        runCatching { Repo.panels(id) }.getOrNull()?.let { l -> byServer.value = byServer.value + (id to l) }
    }
}

@Composable
fun rememberPanels(id: String): List<JSONObject>? {
    val all by PanelList.byServer.collectAsState()
    LaunchedEffect(id) { PanelList.load(id) }
    return all[id]
}

private fun NavHostController.openPanel(id: String, pid: String) =
    navigate("panel/" + android.net.Uri.encode(id) + "/" + android.net.Uri.encode(pid))

/** One row per panel that belongs in [place] (minus [skip]). */
@Composable
fun PanelLinks(id: String, nav: NavHostController, place: String, skip: Set<String> = emptySet()) {
    rememberPanels(id).orEmpty().filter { placeOf(it) == place && it.optString("id") !in skip }.forEach { p ->
        ListRow(p.optString("title"), p.optString("sub"), onClick = { nav.openPanel(id, p.optString("id")) })
    }
}

/** True when this server offers the panel (so a tab built on it can show). */
@Composable
fun hasPanel(id: String, pid: String): Boolean = rememberPanels(id).orEmpty().any { it.optString("id") == pid }

@Composable
fun ToolsScreen(id: String, nav: NavHostController) {
    val items = rememberPanels(id)
    AdminScaffold("Tools", nav) {
        Hint("Pages a newer server offers that have no place in the menu yet.")
        val left = items.orEmpty().filter { it.optString("id") !in Menu.placed && it.optString("id") !in Menu.NAMED_PANELS }
        if (items != null && left.isEmpty()) Text("Nothing else here.")
        left.forEach { p ->
            Panel(onClick = { nav.openPanel(id, p.optString("id")) }) {
                Text(p.optString("title"), style = MaterialTheme.typography.titleSmall)
                Text(p.optString("sub"), style = MaterialTheme.typography.bodySmall)
            }
        }
    }
}

/** The screen's navigator and its "what just happened" line, for blocks deep inside (2026-11-22, custom programs). */
private val LocalPanelNav = androidx.compose.runtime.staticCompositionLocalOf<NavHostController?> { null }
private val LocalPanelMsg = androidx.compose.runtime.staticCompositionLocalOf<androidx.compose.runtime.MutableState<String?>?> { null }

@Composable
fun PanelScreen(id: String, pid: String, nav: NavHostController) {
    val r = rememberRunner()
    var spec by remember { mutableStateOf<JSONObject?>(null) }
    var tick by remember { mutableIntStateOf(0) }
    val msg = remember { mutableStateOf<String?>(null) }
    // reload the layout too after an action: a program's "Download" button disappears once it is installed
    LaunchedEffect(id, pid, tick) { r.run { spec = Repo.panel(id, pid) } }
    val blocks = spec?.optJSONArray("blocks").objects()
    androidx.compose.runtime.CompositionLocalProvider(LocalPanelNav provides nav, LocalPanelMsg provides msg) {
        AdminScaffold(spec?.optString("title").orEmpty().ifBlank { "Tools" }, nav) {
            msg.value?.let { Text(it, color = ThemeState.palette.acc, style = MaterialTheme.typography.bodyMedium) }
            blocks.forEachIndexed { i, b -> BlockView(id, b, tick, "$pid-$i") { tick++ } }
            r.error?.let { ErrorFix(it) }
        }
    }
}

/** A panel's blocks inline (Library > Retro, Gallery > Search), scrolling on their own. */
@Composable
fun PanelBody(id: String, pid: String, modifier: Modifier = Modifier, extra: @Composable () -> Unit = {}) {
    val r = rememberRunner()
    var spec by remember(id, pid) { mutableStateOf<JSONObject?>(null) }
    var tick by remember { mutableIntStateOf(0) }
    LaunchedEffect(id, pid) { r.run { spec = Repo.panel(id, pid) } }
    androidx.compose.foundation.layout.Column(modifier.verticalScroll(rememberScrollState()).padding(horizontal = 16.dp).padding(bottom = 16.dp),
        verticalArrangement = Arrangement.spacedBy(8.dp)) {
        extra()
        if (spec == null && r.error == null) Skeleton()
        spec?.optJSONArray("blocks").objects().forEachIndexed { i, b -> BlockView(id, b, tick, "$pid-$i") { tick++ } }
        r.error?.let { ErrorFix(it) }
    }
}

@Composable
private fun BlockView(id: String, b: JSONObject, tick: Int, key: String, changed: () -> Unit) {
    val r = rememberRunner()
    val confirm = rememberConfirm()
    val clip = LocalClipboardManager.current
    val ctx = androidx.compose.ui.platform.LocalContext.current
    var data by remember(key) { mutableStateOf<Any?>(null) }
    var shown by remember(key) { mutableStateOf<List<JSONObject>?>(null) }
    val type = b.optString("t")
    var asking by remember { mutableStateOf<Triple<JSONObject, JSONObject, String>?>(null) }

    val nav = LocalPanelNav.current
    val msg = LocalPanelMsg.current
    // 3.91: "save" writes a server answer's text to a file the owner picks; "phonebackup" / "contacts" ask for their permission first
    var saving by remember { mutableStateOf<String?>(null) }
    val saveTo = androidx.activity.compose.rememberLauncherForActivityResult(androidx.activity.result.contract.ActivityResultContracts.CreateDocument("*/*")) { uri ->
        val text = saving; saving = null
        if (uri != null && text != null) r.run {
            kotlinx.coroutines.withContext(kotlinx.coroutines.Dispatchers.IO) { ctx.contentResolver.openOutputStream(uri)?.use { it.write(text.toByteArray()) } }
            msg?.value = "Saved"
        }
    }
    var permitted by remember { mutableStateOf<(() -> Unit)?>(null) }
    val askPerm = androidx.activity.compose.rememberLauncherForActivityResult(androidx.activity.result.contract.ActivityResultContracts.RequestMultiplePermissions()) { got ->
        val then = permitted; permitted = null
        if (got.values.all { it }) then?.invoke() else msg?.value = "Without that permission the phone cannot read them."
    }
    fun withPerm(perms: Array<String>, then: () -> Unit) {
        if (perms.all { androidx.core.content.ContextCompat.checkSelfPermission(ctx, it) == android.content.pm.PackageManager.PERMISSION_GRANTED }) then()
        else { permitted = then; askPerm.launch(perms) }
    }
    LaunchedEffect(tick, key) {
        if (type == "kv" || type == "list" || type == "chart" || type == "gallery")
            r.run { data = dig(Repo.panelCall(id, "GET", b.optString("src")), b.optString("path")) }
    }

    /** Runs one action: phone-only ones here, the rest as a call to the route it names. */
    fun act(a: JSONObject, row: JSONObject, extra: JSONObject? = null,
            after: (JSONObject?) -> Unit = { res -> res?.optString("message")?.takeIf { it.isNotBlank() }?.let { msg?.value = it }; changed() }) {
        val go = {
            when (a.optString("native")) {
                "copy" -> clip.setText(AnnotatedString(fill(a.optString("text"), row)))
                "open" -> runCatching { ctx.startActivity(android.content.Intent(android.content.Intent.ACTION_VIEW, android.net.Uri.parse(fill(a.optString("url"), row)).also { require(it.scheme == "https" || it.scheme == "http") })) }
                    .onFailure { msg?.value = "No app opens this." }
                "trim" -> nav?.navigate("trim/${android.net.Uri.encode(id)}?root=${android.net.Uri.encode(row.optString("root"))}&path=${android.net.Uri.encode(row.optString("path"))}&size=${row.optLong("size")}")
                "save" -> r.run {
                    val res = Repo.callAny(id, "GET", fill(a.optString("path"), row), timeout = 120_000) as? JSONObject
                    saving = res?.optString("text").orEmpty()
                    saveTo.launch(a.optString("name").ifBlank { res?.optString("name").orEmpty().ifBlank { "homelab.txt" } })
                }
                "web" -> nav?.navigate("inweb/${android.net.Uri.encode(id)}/${fill(a.optString("port"), row)}?title=${android.net.Uri.encode(fill(a.optString("title"), row))}")
                "phonebackup" -> withPerm(PhoneCopy.TEXTS) { msg?.value = "Copying…"; r.run { msg?.value = PhoneCopy.texts(ctx, id); changed() } }
                "contacts" -> withPerm(PhoneCopy.PEOPLE) { msg?.value = "Copying…"; r.run { msg?.value = PhoneCopy.people(ctx, id); changed() } }
                "vcard" -> r.run { PhoneCopy.addCards(ctx, id, fill(a.optString("path"), row))?.let { msg?.value = it } }
                "send_clipboard" -> {
                    val text = clip.getText()?.text.orEmpty()
                    if (text.isBlank()) r.error = "The phone's clipboard is empty"
                    else r.run { Repo.panelCall(id, "POST", a.optString("path"), JSONObject().put("text", text).put("from", "phone")); changed() }
                }
                else -> r.run {
                    if (a.optString("method") != "GET") msg?.value = "Working…"
                    val body = JSONObject(a.optJSONObject("body")?.toString() ?: "{}")
                    extra?.keys()?.forEach { body.put(it, extra.get(it)) }
                    after(Repo.panelCall(id, a.optString("method", "POST"), fill(a.optString("path"), row), body))
                }
            }
        }
        // 2026-12-08 (owner: "just click on a name and change it"): an action with "ask": {k, label, value} first asks
        // for that one line of text, then sends it as body[k]
        val ask = a.optJSONObject("ask")
        if (ask != null && extra == null) { asking = Triple(a, row, fill(ask.optString("value"), row)); return }
        val q = a.optString("confirm")
        if (q.isNotBlank()) confirm.ask(q) { go() } else go()
    }
    asking?.let { (a, row, start) ->
        var text by remember(a, row) { mutableStateOf(start) }
        val ask = a.optJSONObject("ask") ?: JSONObject()
        androidx.compose.material3.AlertDialog(onDismissRequest = { asking = null },
            title = { Text(a.optString("label")) },
            text = { androidx.compose.material3.OutlinedTextField(text, { text = it.take(80) }, singleLine = true, label = { Text(ask.optString("label")) }) },
            confirmButton = { TextButton(onClick = { asking = null; act(a, row, JSONObject().put(ask.optString("k", "value"), text.trim())) }) { Text("Save") } },
            dismissButton = { TextButton(onClick = { asking = null }) { Text("Cancel") } })
    }

    when (type) {
        "text" -> Hint(b.optString("text"))
        "button" -> Button(onClick = { act(b.getJSONObject("action"), JSONObject()) }, enabled = !r.busy) { Text(b.optString("label")) }
        "kv" -> (data as? JSONObject)?.let { d ->
            val rows = b.optJSONArray("rows")
            Panel {
                for (i in 0 until (rows?.length() ?: 0)) {
                    val p = rows!!.getJSONArray(i)
                    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                        Text(p.getString(0), style = MaterialTheme.typography.bodyMedium)
                        Text(fill(p.getString(1), d), style = MaterialTheme.typography.bodyMedium)
                    }
                }
            }
        }
        "chart" -> {
            val arr = (data as? JSONObject)?.optJSONArray(b.optString("y"))
            val v = arr?.let { a -> (0 until a.length()).map { a.optDouble(it) } }.orEmpty()
            Panel {
                Text(b.optString("label"), style = MaterialTheme.typography.bodySmall)
                if (v.size < 2) Text("Not enough history yet", style = MaterialTheme.typography.bodySmall) else {
                    val lo = v.min()
                    val sp = (v.max() - lo).takeIf { it > 0 } ?: 1.0
                    val color = MaterialTheme.colorScheme.primary
                    Canvas(Modifier.fillMaxWidth().height(80.dp)) {
                        val path = Path()
                        v.forEachIndexed { i, y ->
                            val p = Offset(size.width * i / (v.size - 1), (size.height - 6f) * (1f - ((y - lo) / sp).toFloat()) + 3f)
                            if (i == 0) path.moveTo(p.x, p.y) else path.lineTo(p.x, p.y)
                        }
                        drawPath(path, color, style = Stroke(width = 3f))
                    }
                    Text("low ${"%.1f".format(lo)} · high ${"%.1f".format(v.max())} · now ${"%.1f".format(v.last())}", style = MaterialTheme.typography.bodySmall)
                }
            }
        }
        "list" -> {
            val rows = remember(data) { rowsOf(data) }
            if (data != null && rows.isEmpty() && b.optString("empty", "Nothing here").isNotBlank())
                Text(b.optString("empty", "Nothing here"), style = MaterialTheme.typography.bodySmall)
            rows.forEach { row ->
                RowCard(b, row, onPlay = if (b.has("play") && nav != null && row.optString("path").isNotBlank()) ({
                    nav.navigate("fplay/${android.net.Uri.encode(id)}?root=${android.net.Uri.encode(row.optString("root", "downloads"))}" +
                        "&path=${android.net.Uri.encode(row.optString("path"))}&size=${row.optLong("size")}&kind=${if (b.optString("play") == "video") "video" else "audio"}")
                }) else if (b.optString("open").isNotBlank() && nav != null) ({ nav.openPanel(id, fill(b.optString("open"), row)) }) else null,
                    playing = b.has("play")) { a -> act(a, row) }
            }
        }
        "image" -> PanelImage(id, b.optString("src"), Modifier.fillMaxWidth())
        "gallery" -> {
            val rows = remember(data) { rowsOf(data) }
            var open by remember(key) { mutableStateOf<JSONObject?>(null) }
            if (data != null && rows.isEmpty()) Text("No pictures yet.", style = MaterialTheme.typography.bodySmall)
            rows.chunked(2).forEach { pair ->
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    pair.forEach { row ->
                        androidx.compose.foundation.layout.Column(Modifier.weight(1f).clickable { open = row }) {
                            PanelImage(id, fill(b.optString("image"), row) + "?w=500", Modifier.fillMaxWidth().height(140.dp), crop = true)
                            Text(fill(b.optString("title"), row), style = MaterialTheme.typography.bodySmall, maxLines = 2)
                        }
                    }
                    if (pair.size == 1) Spacer(Modifier.weight(1f))
                }
            }
            open?.let { row ->
                androidx.compose.material3.AlertDialog(onDismissRequest = { open = null }, confirmButton = { TextButton(onClick = { open = null }) { Text("Close") } },
                    title = { Text(fill(b.optString("title"), row), maxLines = 2) },
                    text = {
                        androidx.compose.foundation.layout.Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                            if (b.optBoolean("zoom")) ZoomImage(id, fill(b.optString("image"), row) + "?w=3200", Modifier.fillMaxWidth().height(460.dp))
                            else PanelImage(id, fill(b.optString("image"), row) + "?w=1600", Modifier.fillMaxWidth())
                            fill(b.optString("caption"), row).takeIf { it.isNotBlank() }?.let { Text(it, style = MaterialTheme.typography.bodySmall) }
                            b.optJSONArray("actions").objects().forEach { a -> TextButton(onClick = { open = null; act(a, row) }) { Text(a.optString("label")) } }
                        }
                    })
            }
        }
        "form" -> {
            val fields = b.optJSONArray("fields").objects()
            val vals = remember(key) { mutableStateMapOf<String, String>().also { m -> fields.forEach { m[it.optString("k")] = it.optString("value") } } }
            val submit = b.getJSONObject("submit")
            Panel {
                if (b.optString("title").isNotBlank()) Text(b.optString("title"), style = MaterialTheme.typography.titleSmall)
                fields.forEach { f ->
                    val k = f.optString("k")
                    if (f.optString("kind") == "bool") Row(verticalAlignment = Alignment.CenterVertically) {
                        Checkbox(vals[k] == "true", { vals[k] = it.toString() }); Text(f.optString("label"))
                    } else OutlinedTextField(
                        value = vals[k].orEmpty(), onValueChange = { vals[k] = it }, label = { Text(f.optString("label")) }, singleLine = true,
                        modifier = Modifier.fillMaxWidth(),
                        visualTransformation = if (f.optString("kind") == "password") PasswordVisualTransformation() else androidx.compose.ui.text.input.VisualTransformation.None,
                    )
                }
                // not tied to r.busy: the other blocks of the screen loading must not grey out a search (2.70 fix)
                Button(onClick = {
                    val body = JSONObject()
                    fields.forEach { f ->
                        val k = f.optString("k")
                        val v = vals[k].orEmpty().trim()
                        when (f.optString("kind")) {
                            "bool" -> body.put(k, v == "true")
                            "number" -> if (v.isNotEmpty()) body.put(k, v.toIntOrNull() ?: v)
                            else -> if (v.isNotEmpty()) body.put(k, v)
                        }
                    }
                    if (submit.optString("method") == "GET") {
                        val qs = body.keys().asSequence().joinToString("&") { it + "=" + android.net.Uri.encode(body.get(it).toString()) }
                        val path = submit.optString("path") + "?" + qs
                        r.run { shown = rowsOf(dig(Repo.panelCall(id, "GET", path), submit.optJSONObject("show")?.optString("path"))) }
                    } else act(submit, JSONObject(), body)
                }) { Text(submit.optString("label")) }
                val show = submit.optJSONObject("show")
                shown?.let { rows ->
                    if (rows.isEmpty()) Text("Nothing found", style = MaterialTheme.typography.bodySmall)
                    // 2026-11-29 (owner: photo search shows thumbnails and opens the photo)
                    var big by remember { mutableStateOf<String?>(null) }
                    big?.let { url ->
                        androidx.compose.ui.window.Dialog(onDismissRequest = { big = null }) {
                            Box(Modifier.fillMaxWidth().clickable { big = null }) {
                                PanelImage(id, url, Modifier.fillMaxWidth())
                            }
                        }
                    }
                    rows.forEach { row ->
                        val img = show?.optString("image").orEmpty().takeIf { it.isNotBlank() }?.let { fill(it, row) }
                        // 3.91: a result can open a page ("open") or a manga chapter at its page ("manga" + "page")
                        val opens = show?.optString("open").orEmpty().takeIf { it.isNotBlank() && nav != null }?.let { fill(it, row) }
                        val manga = show?.optString("manga").orEmpty().takeIf { it.isNotBlank() && nav != null }?.let { fill(it, row) }?.takeIf { it.isNotBlank() }
                        Row(Modifier.fillMaxWidth().then(when {
                            manga != null -> Modifier.clickable { MangaNav.openAt = manga to (fill(show?.optString("page"), row).toIntOrNull() ?: 1) - 1; nav?.navigate("read/${android.net.Uri.encode(id)}/manga/${android.net.Uri.encode(manga)}") }
                            opens != null -> Modifier.clickable { nav?.openPanel(id, opens) }
                            img != null -> Modifier.clickable { big = sized(img, "size=1600") }
                            else -> Modifier }),
                            verticalAlignment = Alignment.CenterVertically) {
                            if (img != null) {
                                PanelImage(id, sized(img, "size=240"), Modifier.size(64.dp).clip(RoundedCornerShape(8.dp)), crop = true)
                                Spacer(Modifier.width(10.dp))
                            }
                            Column(Modifier.weight(1f)) {
                                Text(fill(show?.optString("title"), row))
                                Text(fill(show?.optString("sub"), row), style = MaterialTheme.typography.bodySmall)
                            }
                        }
                        HorizontalDivider()
                    }
                }
            }
        }
    }
    if (type == "kv" || type == "list" || type == "chart" || type == "gallery") r.error?.let { ErrorFix(it) }
}

@Composable
private fun RowCard(b: JSONObject, row: JSONObject, onPlay: (() -> Unit)? = null, playing: Boolean = true, onAct: (JSONObject) -> Unit) {
    // "row_tap": the index of the row action a tap on the card runs (the devices list: rename)
    val tap = b.optInt("row_tap", -1).takeIf { it >= 0 }?.let { b.optJSONArray("row_actions")?.optJSONObject(it) }
    Panel(onClick = onPlay ?: tap?.let { { onAct(it) } }) {
        Text(fill(b.optString("title"), row) + if (tap != null && onPlay == null) "  ✎" else "", style = MaterialTheme.typography.bodyLarge)
        fill(b.optString("sub"), row).takeIf { it.isNotBlank() }?.let { Text(it, style = MaterialTheme.typography.bodySmall) }
        val acts = b.optJSONArray("row_actions").objects()
        if (onPlay != null && playing) TextButton(onClick = onPlay) { Text("▶ Play") }
        if (acts.isNotEmpty()) Row(Modifier.fillMaxWidth().sideScroll()) {
            acts.forEach { a ->
                val danger = a.optString("method") == "DELETE"
                TextButton(onClick = { onAct(a) }) { Text(a.optString("label"), color = if (danger) Bad else MaterialTheme.colorScheme.primary) }
            }
        }
    }
}


/** [path] with one more query setting ("?a" or "&a"). */
internal fun sized(path: String, q: String) = path + (if ('?' in path) "&" else "?") + q

/** 3.91: a big picture (a schematic) that can be pinched and moved; a double tap goes back to the whole picture. */
@Composable
internal fun ZoomImage(id: String, path: String, modifier: Modifier) {
    var scale by remember(path) { androidx.compose.runtime.mutableFloatStateOf(1f) }
    var off by remember(path) { mutableStateOf(Offset.Zero) }
    Box(modifier.clip(RoundedCornerShape(10.dp)).pointerInput(path) {
        detectTransformGestures { _, pan, zoom, _ -> scale = (scale * zoom).coerceIn(1f, 8f); off = if (scale == 1f) Offset.Zero else off + pan }
    }.pointerInput(path) { detectTapGestures(onDoubleTap = { scale = 1f; off = Offset.Zero }) }) {
        Box(Modifier.fillMaxWidth().graphicsLayer { scaleX = scale; scaleY = scale; translationX = off.x; translationY = off.y }) {
            PanelImage(id, path, Modifier.fillMaxWidth())
        }
    }
}

/** A picture from a server path (custom programs' galleries, the sky chart), cached in memory for the session. */
internal object PanelImages { val cache = object : android.util.LruCache<String, android.graphics.Bitmap>(16 * 1024 * 1024) {
    override fun sizeOf(key: String, value: android.graphics.Bitmap) = value.byteCount } }

@Composable
internal fun PanelImage(id: String, path: String, modifier: Modifier, crop: Boolean = false) {
    val key = "$id|$path"   // two servers can have the same path
    var bmp by remember(key) { mutableStateOf(PanelImages.cache.get(key)) }
    var failed by remember(key) { mutableStateOf(false) }
    LaunchedEffect(key) {
        if (bmp != null) return@LaunchedEffect
        attempt {
            val bytes = Repo.bytesAt(id, path)
            kotlinx.coroutines.withContext(kotlinx.coroutines.Dispatchers.Default) { android.graphics.BitmapFactory.decodeByteArray(bytes, 0, bytes.size) }
        }.onSuccess { b -> if (b != null) { PanelImages.cache.put(key, b); bmp = b } else failed = true }.onFailure { failed = true }
    }
    val b = bmp
    if (b != null) androidx.compose.foundation.Image(b.asImageBitmap(), null, modifier.clip(RoundedCornerShape(10.dp)),
        contentScale = if (crop) androidx.compose.ui.layout.ContentScale.Crop else androidx.compose.ui.layout.ContentScale.FillWidth)
    else Box(modifier.height(if (crop) 140.dp else 220.dp).clip(RoundedCornerShape(10.dp)).background(ThemeState.palette.fill),
        contentAlignment = Alignment.Center) { Text(if (failed) "Picture unavailable" else "…", style = MaterialTheme.typography.bodySmall) }
}
