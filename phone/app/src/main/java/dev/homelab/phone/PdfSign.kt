package dev.homelab.phone

import android.graphics.BitmapFactory
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.detectDragGestures
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.nativeCanvas
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject

/*
 * 3.91 (2026-12-20, owner's pick 13): sign and fill a PDF on the phone. Draw with a finger, tap to write text or put a tick. The server
 * puts it into a copy "<name> (signed).pdf" beside the original, as real lines and text; the original is never changed.
 * Every point is a part of the page (0..1 from the top left), so the phone's screen size does not matter.
 */
private val INK = Color(0xFF141E50)
private val P get() = ThemeState.palette
private val TEXT_SIZES = listOf("Small" to .012, "Normal" to .016, "Large" to .022)

@Composable
fun PdfSignScreen(id: String, root: String, path: String, nav: NavHostController) {
    val r = rememberRunner()
    val q = "root=${android.net.Uri.encode(root)}&path=${android.net.Uri.encode(path)}"
    var pages by remember { mutableStateOf<List<Pair<Double, Double>>>(emptyList()) }
    var n by remember { mutableIntStateOf(0) }
    val pics = remember { mutableStateMapOf<Int, android.graphics.Bitmap>() }
    val marks = remember { mutableStateListOf<JSONObject>() }
    var mode by remember { mutableStateOf("pen") }
    var writeSize by remember { mutableStateOf(.016) }
    var asking by remember { mutableStateOf<Offset?>(null) }
    var said by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(id, path) {
        r.run { pages = (Repo.callAny(id, "GET", "/v1/pdf/info?$q") as? JSONObject)?.optJSONArray("pages").objects().map { it.optDouble("w") to it.optDouble("h") } }
    }
    LaunchedEffect(n, pages.size) {
        if (pages.isEmpty() || pics[n] != null) return@LaunchedEffect
        val page = n   // the owner may have turned the page before this one arrives
        r.run {
            val b = Repo.bytesAt(id, "/v1/pdf/page?$q&n=$page&w=1400")
            withContext(Dispatchers.Default) { BitmapFactory.decodeByteArray(b, 0, b.size) }?.let { pics[page] = it }
            pics.keys.filter { it < n - 3 || it > n + 3 }.forEach { pics.remove(it) }   // about 11 MB a page
        }
    }
    Column(Modifier.fillMaxSize()) {
        HlBackHeader(path.substringAfterLast('/'), { nav.popBackStack() }, kicker = "Sign and fill")
        ChipRow {
            listOf("pen" to "Draw", "text" to "Write", "tick" to "Tick").forEach { (k, label) -> HlButton(label, small = true, fill = mode == k) { mode = k } }
            HlButton("Undo", small = true, enabled = marks.any { it.optInt("page") == n }) { marks.indexOfLast { it.optInt("page") == n }.takeIf { it >= 0 }?.let { marks.removeAt(it) } }
        }
        if (mode == "text") ChipRow { TEXT_SIZES.forEach { (label, v) -> HlButton(label, small = true, fill = writeSize == v) { writeSize = v } } }
        BoxWithConstraints(Modifier.weight(1f).fillMaxWidth().padding(8.dp), contentAlignment = Alignment.Center) {
            val (pw, ph) = pages.getOrNull(n) ?: (1.0 to 1.414)
            val fitW = minOf(maxWidth.value.toDouble(), maxHeight.value * pw / ph)
            Box(Modifier.size(fitW.dp, (fitW * ph / pw).dp).background(Color.White)) {
                pics[n]?.let { Image(it.asImageBitmap(), null, Modifier.fillMaxSize(), contentScale = ContentScale.FillBounds) } ?: Text("…", Modifier.align(Alignment.Center))
                var cur by remember(n) { mutableStateOf<List<Offset>>(emptyList()) }
                Canvas(Modifier.fillMaxSize().pointerInput(mode, n) {
                    fun norm(o: Offset) = Offset((o.x / size.width).coerceIn(0f, 1f), (o.y / size.height).coerceIn(0f, 1f))
                    if (mode == "pen") detectDragGestures(onDragStart = { cur = listOf(norm(it)) }, onDragEnd = {
                        if (cur.isNotEmpty()) marks.add(JSONObject().put("page", n).put("kind", "ink").put("width", .003)
                            .put("lines", JSONArray().put(JSONArray(cur.map { JSONArray().put(it.x.toDouble()).put(it.y.toDouble()) }))))
                        cur = emptyList()
                    }, onDragCancel = { cur = emptyList() }) { ch, _ -> cur = cur + norm(ch.position) }
                    else detectTapGestures { o ->
                        val p = norm(o)
                        if (mode == "tick") marks.add(JSONObject().put("page", n).put("kind", "tick").put("x", p.x.toDouble()).put("y", p.y.toDouble()).put("size", .02))
                        else asking = p
                    }
                }) {
                    val w = this.size.width; val h = this.size.height
                    fun line(pts: List<Offset>, width: Float) {
                        if (pts.isEmpty()) return
                        val path = Path().apply { moveTo(pts[0].x * w, pts[0].y * h); pts.drop(1).forEach { lineTo(it.x * w, it.y * h) }; if (pts.size == 1) lineTo(pts[0].x * w + 1f, pts[0].y * h) }
                        drawPath(path, INK, style = Stroke(width = width * w, cap = StrokeCap.Round, join = StrokeJoin.Round))
                    }
                    marks.filter { it.optInt("page") == n }.forEach { m ->
                        when (m.optString("kind")) {
                            "ink" -> m.optJSONArray("lines")?.let { ls -> for (i in 0 until ls.length()) ls.getJSONArray(i).let { a -> line((0 until a.length()).map { k -> a.getJSONArray(k).let { Offset(it.getDouble(0).toFloat(), it.getDouble(1).toFloat()) } }, m.optDouble("width").toFloat()) } }
                            "tick" -> { val s = m.optDouble("size").toFloat(); val x = m.optDouble("x").toFloat(); val y = m.optDouble("y").toFloat(); val sx = s * h / w
                                line(listOf(Offset(x, y + s * .55f), Offset(x + sx * .35f, y + s * .9f), Offset(x + sx, y)), .003f) }
                            "text" -> { val s = (m.optDouble("size") * h).toFloat()
                                val paint = android.graphics.Paint().apply { color = android.graphics.Color.rgb(20, 30, 80); textSize = s; isAntiAlias = true }
                                m.optString("text").split("\n").forEachIndexed { i, t -> drawContext.canvas.nativeCanvas.drawText(t, m.optDouble("x").toFloat() * w, m.optDouble("y").toFloat() * h + (i * 1.25f + .8f) * s, paint) } }
                        }
                    }
                    line(cur, .003f)
                }
            }
        }
        Row(Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 6.dp), horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
            HlButton("‹", small = true, enabled = n > 0) { n-- }
            Text("Page ${n + 1} of ${pages.size.coerceAtLeast(1)}", Modifier.weight(1f), fontSize = 13.sp)
            HlButton("›", small = true, enabled = n < pages.size - 1) { n++ }
            HlButton(if (r.busy) "Saving…" else "Save a copy", fill = true, enabled = marks.isNotEmpty() && !r.busy) {
                r.run {
                    val sent = marks.toList()
                    val res = Repo.callAny(id, "POST", "/v1/pdf/sign", JSONObject().put("root", root).put("path", path).put("marks", JSONArray(sent)), 180_000) as? JSONObject
                    said = res?.optString("message"); marks.removeAll(sent)   // what was drawn meanwhile stays
                }
            }
        }
        said?.let { Lbl(it, color = P.good, modifier = Modifier.padding(horizontal = 14.dp)) }
        r.error?.let { ErrorFix(it) }
    }
    asking?.let { at ->
        var text by remember { mutableStateOf("") }
        AlertDialog(onDismissRequest = { asking = null }, title = { Text("Write") },
            text = { OutlinedTextField(text, { text = it.take(2000) }, Modifier.fillMaxWidth(), minLines = 2, label = { Text("Text on the page") }) },
            confirmButton = { TextButton(onClick = {
                if (text.isNotBlank()) marks.add(JSONObject().put("page", n).put("kind", "text").put("x", at.x.toDouble()).put("y", at.y.toDouble()).put("size", writeSize).put("text", text.trim()))
                asking = null }) { Text("Put it there") } },
            dismissButton = { TextButton(onClick = { asking = null }) { Text("Cancel") } })
    }
}

/*
 * 3.91 (owner's pick 10): photos that are nearly the same, and blurry ones. The best of each group is kept unless the owner picks
 * otherwise; nothing goes without a tap, and what goes waits 30 days in Immich's bin.
 */
@Composable
fun PhotoCleanupScreen(id: String, nav: NavHostController) {
    val r = rememberRunner()
    var data by remember { mutableStateOf<JSONObject?>(null) }
    var tick by remember { mutableIntStateOf(0) }
    val picked = remember { mutableStateMapOf<String, Boolean>() }
    var said by remember { mutableStateOf<String?>(null) }
    val confirm = rememberConfirm()
    LaunchedEffect(tick) {
        r.run {
            val d = Repo.callAny(id, "GET", "/v1/photo-cleanup") as? JSONObject
            picked.clear()
            d?.optJSONArray("groups")?.let { g -> for (i in 0 until g.length()) g.optJSONArray(i).objects().forEach { picked[it.optString("id")] = !it.optBoolean("best") } }
            d?.optJSONArray("blurry").objects().forEach { picked[it.optString("id")] = false }
            data = d
        }
    }
    val groups = data?.optJSONArray("groups")?.let { g -> (0 until g.length()).map { g.optJSONArray(it).objects() } }.orEmpty()
    val blurry = data?.optJSONArray("blurry").objects()
    val chosen = picked.filterValues { it }.keys.toList()
    fun send(what: String, ids: List<String>) = r.run {
        said = (Repo.callAny(id, "POST", "/v1/photo-cleanup/$what", JSONObject().put("ids", JSONArray(ids)), 120_000) as? JSONObject)?.optString("message"); tick++
    }
    Column(Modifier.fillMaxSize()) {
        HlBackHeader("Photo clean-up", { nav.popBackStack() }, kicker = "Photos")
        Column(Modifier.weight(1f).verticalScroll(rememberScrollState()).padding(horizontal = 14.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
            data?.let { d -> Lbl("${d.optInt("photos")} photos looked at · ${d.optInt("group_count")} groups · ${d.optInt("blurry_count")} blurry · could free ${d.optString("could_free")} · ${d.optString("now")}") }
            Hint("Ticked photos go to Immich's bin, where they stay 30 days. The first of each group is the sharpest, biggest one: it stays unless you tick it.")
            groups.forEach { g ->
                Panel { PhotoPicks(id, g, picked) }
            }
            if (blurry.isNotEmpty()) { PanelHead("Blurry", "${blurry.size}", P.mute, small = true); Panel { PhotoPicks(id, blurry, picked) } }
            if (data != null && groups.isEmpty() && blurry.isEmpty()) Hint("Nothing to clean up. Photos are looked at once a day.")
            said?.let { Lbl(it, color = P.good) }
            r.error?.let { ErrorFix(it) }
        }
        Row(Modifier.fillMaxWidth().padding(12.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            HlButton("Look again", small = true, enabled = !r.busy) { r.run { said = (Repo.callAny(id, "POST", "/v1/photo-cleanup/scan", JSONObject()) as? JSONObject)?.optString("message") } }
            HlButton("Keep these", small = true, enabled = !r.busy && picked.isNotEmpty()) { send("keep", picked.keys.toList()) }
            HlButton("Remove ${chosen.size}", fill = true, enabled = !r.busy && chosen.isNotEmpty()) { confirm.ask("Move ${chosen.size} photos to Immich's bin?") { send("remove", chosen) } }
        }
    }
}

@Composable
private fun PhotoPicks(id: String, rows: List<JSONObject>, picked: MutableMap<String, Boolean>) {
    rows.chunked(3).forEach { three ->
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            three.forEach { x ->
                val k = x.optString("id"); val on = picked[k] == true
                Box(Modifier.weight(1f).clip(RoundedCornerShape(8.dp)).clickable { picked[k] = !on }) {
                    PanelImage(id, x.optString("thumb"), Modifier.fillMaxWidth().height(112.dp), crop = true)
                    Text(if (on) "✕" else if (x.optBoolean("best")) "★" else "", Modifier.align(Alignment.TopEnd).padding(4.dp)
                        .background(if (on) Bad else Color.Black.copy(alpha = .4f), RoundedCornerShape(10.dp)).padding(horizontal = 6.dp), color = Color.White, fontSize = 13.sp)
                }
            }
            repeat(3 - three.size) { androidx.compose.foundation.layout.Spacer(Modifier.weight(1f)) }
        }
    }
}
