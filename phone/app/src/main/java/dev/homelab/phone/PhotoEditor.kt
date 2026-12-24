package dev.homelab.phone

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.gestures.detectDragGestures
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Checkbox
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Slider
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.withContext
import org.json.JSONObject
import kotlin.math.roundToInt

/** Every setting of the photo editor. Turned into the server's `ops` by [toOps]. */
data class Edit(
    val exposure: Float = 0f, val brightness: Float = 1f, val contrast: Float = 1f, val saturation: Float = 1f,
    val warmth: Float = 0f, val hue: Float = 0f, val sharpness: Float = 1f, val blur: Float = 0f,
    val filter: String = "none",
    val rotate: Int = 0, val flipH: Boolean = false, val flipV: Boolean = false,
    val aspect: String = "free", val cropZoom: Float = 1f, val cropX: Float = 0.5f, val cropY: Float = 0.5f,
    val width: Int = 0, val height: Int = 0, val scale: Int = 100,
    val format: String = "same", val quality: Int = 92, val stripMeta: Boolean = false,
    /** A crop box dragged on the picture: x, y, w, h as fractions of the (rotated) picture (I12). */
    val box: List<Float>? = null,
) {
    /** The crop as fractions of the (rotated) picture, or null for none. */
    fun crop(srcW: Int, srcH: Int): JSONObject? {
        box?.let { b ->
            val (x, y, w, h) = clampBox(b)
            if (w >= 0.999f && h >= 0.999f) return null
            return JSONObject().put("x", x.toDouble()).put("y", y.toDouble()).put("w", w.toDouble()).put("h", h.toDouble())
        }
        if (aspect == "free" && cropZoom >= 0.999f) return null
        val (w0, h0) = if (rotate % 180 == 0) srcW to srcH else srcH to srcW
        if (w0 <= 0 || h0 <= 0) return null
        val ratio = ASPECTS[aspect] ?: (w0.toFloat() / h0)
        // the biggest box of that shape that fits, then zoomed in
        var w = 1f; var h = (w0 / ratio) / h0
        if (h > 1f) { w = (h0 * ratio) / w0; h = 1f }
        w *= cropZoom; h *= cropZoom
        val x = ((1f - w) * cropX).coerceIn(0f, 1f - w)
        val y = ((1f - h) * cropY).coerceIn(0f, 1f - h)
        return JSONObject().put("x", x.toDouble()).put("y", y.toDouble()).put("w", w.toDouble()).put("h", h.toDouble())
    }

    fun toOps(srcW: Int = 0, srcH: Int = 0, withOutput: Boolean = true): JSONObject = JSONObject().apply {
        if (exposure != 0f) put("exposure", exposure.toDouble())
        if (brightness != 1f) put("brightness", brightness.toDouble())
        if (contrast != 1f) put("contrast", contrast.toDouble())
        if (saturation != 1f) put("saturation", saturation.toDouble())
        if (warmth != 0f) put("warmth", warmth.toDouble())
        if (hue != 0f) put("hue", hue.toDouble())
        if (sharpness != 1f) put("sharpness", sharpness.toDouble())
        if (blur != 0f) put("blur", blur.toDouble())
        if (filter != "none") put("filter", filter)
        if (rotate != 0) put("rotate", rotate)
        val flip = (if (flipH) "h" else "") + (if (flipV) "v" else "")
        if (flip.isNotEmpty()) put("flip", flip)
        crop(srcW, srcH)?.let { put("crop", it) }
        if (!withOutput) return@apply
        if (width > 0) put("width", width)
        if (height > 0) put("height", height)
        if (width > 0 && height > 0) put("fit", true)
        if (scale != 100) put("scale", scale)
        if (format != "same") put("format", format)
        put("quality", quality)
        if (stripMeta) put("strip_meta", true)
    }

    val changed get() = this != Edit()

    /** The box to show for dragging: the dragged one, else what the ratio / zoom give, else everything. */
    fun boxFor(srcW: Int, srcH: Int): List<Float> = box?.let(::clampBox)
        ?: crop(srcW, srcH)?.let { listOf(it.optDouble("x"), it.optDouble("y"), it.optDouble("w"), it.optDouble("h")).map(Double::toFloat) }
        ?: listOf(0f, 0f, 1f, 1f)

    /** A preset: the look and the output settings, never the crop, rotation or flips of one picture. */
    fun toPreset(): JSONObject = JSONObject().put("exposure", exposure.toDouble()).put("brightness", brightness.toDouble())
        .put("contrast", contrast.toDouble()).put("saturation", saturation.toDouble()).put("warmth", warmth.toDouble())
        .put("hue", hue.toDouble()).put("sharpness", sharpness.toDouble()).put("blur", blur.toDouble()).put("filter", filter)
        .put("width", width).put("height", height).put("scale", scale).put("format", format).put("quality", quality)
        .put("strip_meta", stripMeta)

    fun withPreset(o: JSONObject): Edit = copy(
        exposure = o.optDouble("exposure", 0.0).toFloat(), brightness = o.optDouble("brightness", 1.0).toFloat(),
        contrast = o.optDouble("contrast", 1.0).toFloat(), saturation = o.optDouble("saturation", 1.0).toFloat(),
        warmth = o.optDouble("warmth", 0.0).toFloat(), hue = o.optDouble("hue", 0.0).toFloat(),
        sharpness = o.optDouble("sharpness", 1.0).toFloat(), blur = o.optDouble("blur", 0.0).toFloat(),
        filter = o.optString("filter", "none"), width = o.optInt("width"), height = o.optInt("height"),
        scale = o.optInt("scale", 100), format = o.optString("format", "same"), quality = o.optInt("quality", 92),
        stripMeta = o.optBoolean("strip_meta"),
    )

    enum class Handle { MOVE, TOP_LEFT, TOP_RIGHT, BOTTOM_LEFT, BOTTOM_RIGHT }

    companion object {
        private const val MIN_BOX = 0.05f

        fun clampBox(b: List<Float>): List<Float> {
            val w = b[2].coerceIn(MIN_BOX, 1f); val h = b[3].coerceIn(MIN_BOX, 1f)
            return listOf(b[0].coerceIn(0f, 1f - w), b[1].coerceIn(0f, 1f - h), w, h)
        }

        /**
         * Move the box, or pull one corner (the opposite corner stays put), by dx / dy (fractions of the
         * picture). [lock] keeps the shape: h = w * lock (fractions), or null for any shape. The box
         * always stays inside the picture and at least 5 % wide and high.
         */
        fun dragBox(b: List<Float>, handle: Handle, dx: Float, dy: Float, lock: Float? = null): List<Float> {
            val (x, y, w, h) = b
            if (handle == Handle.MOVE) return clampBox(listOf(x + dx, y + dy, w, h))
            val left = handle == Handle.TOP_LEFT || handle == Handle.BOTTOM_LEFT
            val top = handle == Handle.TOP_LEFT || handle == Handle.TOP_RIGHT
            val ax = if (left) x + w else x          // the corner that stays
            val ay = if (top) y + h else y
            val roomW = if (left) ax else 1f - ax    // how far the box may grow from it
            val roomH = if (top) ay else 1f - ay
            var nw = (if (left) w - dx else w + dx).coerceIn(MIN_BOX, roomW)
            var nh = (if (top) h - dy else h + dy).coerceIn(MIN_BOX, roomH)
            if (lock != null) {
                nh = nw * lock
                if (nh > roomH) { nh = roomH; nw = nh / lock }
                if (nh < MIN_BOX) { nh = MIN_BOX; nw = nh / lock }
            }
            return listOf(if (left) ax - nw else ax, if (top) ay - nh else ay, nw, nh)
        }

        val ASPECTS = linkedMapOf("1:1" to 1f, "4:3" to 4f / 3, "3:2" to 1.5f, "16:9" to 16f / 9, "3:4" to 0.75f, "9:16" to 9f / 16)
        val FORMATS = listOf("same" to "Same", "jpeg" to "JPEG", "png" to "PNG", "webp" to "WebP", "tiff" to "TIFF",
            "bmp" to "BMP", "gif" to "GIF")
        val FILTERS = listOf("none" to "None", "auto" to "Auto fix", "vivid" to "Vivid", "bw" to "B&W",
            "sepia" to "Sepia", "invert" to "Invert")
        /** Long-side presets for "Size": 0 = keep. */
        val SIZES = listOf(0 to "Original", 3840 to "3840 (4K)", 2560 to "2560", 1920 to "1920 (HD)",
            1280 to "1280", 800 to "800", 400 to "400")
    }
}

private val TABS = listOf("Adjust", "Filters", "Crop & rotate", "Size & save")

@Composable
private fun Knob(label: String, value: Float, range: ClosedFloatingPointRange<Float>, neutral: Float,
                 shown: String, change: (Float) -> Unit) {
    Row(verticalAlignment = Alignment.CenterVertically) {
        Text(label, Modifier.width(84.dp), fontSize = 12.sp)
        Slider(value, change, valueRange = range, modifier = Modifier.weight(1f))
        Text(shown, Modifier.width(44.dp), fontSize = 11.sp, color = ThemeState.palette.mute)
        TextButton(onClick = { change(neutral) }, enabled = value != neutral) { Text("↺", fontSize = 14.sp) }
    }
}

private fun pct(v: Float) = "${((v - 1f) * 100).roundToInt().let { if (it > 0) "+$it" else "$it" }}%"

/**
 * The full photo editor: adjust, filters, crop & rotate, size & format. The picture shown is the
 * server's own preview of the edit (so it is exactly what you'll get); saving writes a NEW file next to
 * the original — the original is never changed.
 */
@Composable
fun PhotoEditor(id: String, path: String, onClose: () -> Unit, onSaved: (String) -> Unit) {
    val r = rememberRunner()
    var e by remember { mutableStateOf(Edit()) }
    var tab by remember { mutableStateOf(0) }
    var srcW by remember { mutableStateOf(0) }
    var srcH by remember { mutableStateOf(0) }
    var srcFormat by remember { mutableStateOf("") }
    var srcBytes by remember { mutableStateOf(0L) }
    var shown by remember { mutableStateOf<Bitmap?>(null) }
    var previewing by remember { mutableStateOf(false) }
    var widthText by remember { mutableStateOf("") }
    var heightText by remember { mutableStateOf("") }
    var original by remember { mutableStateOf<Bitmap?>(null) }   // for press-and-hold compare
    var comparing by remember { mutableStateOf(false) }
    // Undo / redo: a stack of edits. A burst of changes (a slider drag) becomes one step.
    var committed by remember { mutableStateOf(Edit()) }
    val undo = remember { ArrayDeque<Edit>() }
    val redo = remember { ArrayDeque<Edit>() }
    var stackTick by remember { mutableStateOf(0) }
    LaunchedEffect(e) {
        delay(500)
        if (e != committed) { undo.addLast(committed); redo.clear(); committed = e; stackTick++ }
    }
    fun undoStep() {
        if (e != committed) { e = committed; return }
        val prev = undo.removeLastOrNull() ?: return
        redo.addLast(committed); committed = prev; e = prev; stackTick++
    }
    fun redoStep() {
        val next = redo.removeLastOrNull() ?: return
        undo.addLast(committed); committed = next; e = next; stackTick++
    }
    val ctx = androidx.compose.ui.platform.LocalContext.current
    var presets by remember { mutableStateOf(EditPresets.load(ctx)) }
    var savingPreset by remember { mutableStateOf(false) }

    LaunchedEffect(path) {
        runCatching { Repo.mediaInfo(id, path) }.getOrNull()?.let {
            srcW = it.optInt("width"); srcH = it.optInt("height")
            srcFormat = it.optString("format"); srcBytes = it.optLong("bytes")
        }
    }
    // Live preview from the server, a moment after the last change (size/format don't change the look).
    // While cropping, the whole picture is shown with the box over it.
    val cropping = tab == 2
    val look = (if (cropping) e.copy(box = listOf(0f, 0f, 1f, 1f)) else e).toOps(srcW, srcH, withOutput = false).toString()
    LaunchedEffect(path) {
        runCatching {
            val b = Repo.mediaPreview(id, path, JSONObject(), 1024)
            withContext(Dispatchers.Default) { BitmapFactory.decodeByteArray(b, 0, b.size) }
        }.onSuccess { original = it }
    }
    LaunchedEffect(look, srcW) {
        delay(350)
        previewing = true
        runCatching {
            val b = Repo.mediaPreview(id, path, JSONObject(look), 1024)
            withContext(Dispatchers.Default) { BitmapFactory.decodeByteArray(b, 0, b.size) }
        }.onSuccess { shown = it }.onFailure { if (isActive) r.error = it.message }   // cancelled = a newer change follows
        previewing = false
    }

    // What the saved picture will measure.
    val (rw, rh) = if (e.rotate % 180 == 0) srcW to srcH else srcH to srcW
    val crop = e.crop(srcW, srcH)
    var outW = (rw * (crop?.optDouble("w") ?: 1.0)).toFloat()
    var outH = (rh * (crop?.optDouble("h") ?: 1.0)).toFloat()
    if (e.scale != 100) { outW *= e.scale / 100f; outH *= e.scale / 100f }
    if (e.width > 0 && e.height > 0) { val k = minOf(e.width / outW, e.height / outH); outW *= k; outH *= k }
    else if (e.width > 0) { outH *= e.width / outW; outW = e.width.toFloat() }
    else if (e.height > 0) { outW *= e.height / outH; outH = e.height.toFloat() }
    val outFmt = if (e.format == "same") (if (srcFormat in listOf("heif", "heic", "avif")) "jpeg" else srcFormat) else e.format

    Column(Modifier.fillMaxSize()) {
        HlBackHeader("Edit photo", onClose, kicker = "Cloud // Editor") {
            key(stackTick) {
                TextButton(enabled = undo.isNotEmpty() || e != committed, onClick = { undoStep() }) { Text("↶") }
                TextButton(enabled = redo.isNotEmpty(), onClick = { redoStep() }) { Text("↷") }
            }
            TextButton(enabled = !r.busy, onClick = {
                r.run {
                    val res = Repo.mediaEdit(id, path, e.toOps(srcW, srcH))
                    onSaved(res?.optString("dst")?.substringAfterLast('/') ?: "copy")
                }
            }) { Text(if (r.busy) "Saving…" else "Save copy") }
        }
        BoxWithConstraints(
            Modifier.weight(1f).fillMaxWidth().background(Color.Black)   // ink: photos are judged on black
                // press and hold: the original, to compare (not while dragging the crop box)
                .pointerInput(cropping) {
                    if (!cropping) detectTapGestures(onPress = { comparing = true; tryAwaitRelease(); comparing = false })
                },
            contentAlignment = Alignment.Center,
        ) {
            val pic = if (comparing) original ?: shown else shown
            pic?.let { Image(it.asImageBitmap(), "Preview", Modifier.fillMaxSize(), contentScale = ContentScale.Fit) }
                ?: Text("Loading…", color = Color.White)
            val bmp = shown
            if (cropping && bmp != null) {
                // where the picture sits inside this box (ContentScale.Fit)
                val density = androidx.compose.ui.platform.LocalDensity.current
                val boxW = with(density) { maxWidth.toPx() }; val boxH = with(density) { maxHeight.toPx() }
                val k = minOf(boxW / bmp.width, boxH / bmp.height)
                val picW = bmp.width * k; val picH = bmp.height * k
                CropOverlay(e.boxFor(srcW, srcH), picW, picH, (boxW - picW) / 2, (boxH - picH) / 2) { handle, dx, dy ->
                    val ratio = Edit.ASPECTS[e.aspect]
                    val lock = ratio?.let { picW / (it * picH) }   // h = w * lock, in fractions of this picture
                    e = e.copy(box = Edit.dragBox(e.boxFor(srcW, srcH), handle, dx, dy, lock))
                }
            }
            if (previewing) Text("updating…", color = Color.White, fontSize = 11.sp,
                modifier = Modifier.align(Alignment.TopEnd).padding(8.dp))
            if (comparing) Text("original", color = Color.White, fontSize = 11.sp,
                modifier = Modifier.align(Alignment.TopStart).padding(8.dp))
            else if (!cropping && original != null && e.changed) Text("hold to compare", color = Color.White.copy(alpha = 0.6f),
                fontSize = 11.sp, modifier = Modifier.align(Alignment.TopStart).padding(8.dp))
        }
        Column(Modifier.fillMaxWidth().padding(horizontal = 12.dp)) {
            if (srcW > 0) Lbl("Original ${srcW}×${srcH} ${srcFormat.uppercase()} · ${"%.1f".format(srcBytes / 1e6)} MB  →  " +
                "${outW.roundToInt()}×${outH.roundToInt()} ${outFmt.uppercase()}", mono = true)
            r.error?.let { ErrorFix(it) }
            ChipRow { TABS.forEachIndexed { i, t -> HlChip(t, tab == i) { tab = i } } }
        }
        Column(Modifier.fillMaxWidth().weight(0.9f).verticalScroll(rememberScrollState()).padding(horizontal = 12.dp)) {
            when (tab) {
                0 -> {
                    Knob("Exposure", e.exposure, -2f..2f, 0f, "%+.1f".format(e.exposure)) { e = e.copy(exposure = it) }
                    Knob("Brightness", e.brightness, 0.3f..2f, 1f, pct(e.brightness)) { e = e.copy(brightness = it) }
                    Knob("Contrast", e.contrast, 0.3f..2f, 1f, pct(e.contrast)) { e = e.copy(contrast = it) }
                    Knob("Saturation", e.saturation, 0f..2.5f, 1f, pct(e.saturation)) { e = e.copy(saturation = it) }
                    Knob("Warmth", e.warmth, -1f..1f, 0f, "%+d".format((e.warmth * 100).roundToInt())) { e = e.copy(warmth = it) }
                    Knob("Hue", e.hue, -180f..180f, 0f, "${e.hue.roundToInt()}°") { e = e.copy(hue = it) }
                    Knob("Sharpness", e.sharpness, 0f..3f, 1f, pct(e.sharpness)) { e = e.copy(sharpness = it) }
                    Knob("Blur", e.blur, 0f..20f, 0f, "${e.blur.roundToInt()} px") { e = e.copy(blur = it) }
                    TextButton(onClick = { e = e.copy(exposure = 0f, brightness = 1f, contrast = 1f, saturation = 1f,
                        warmth = 0f, hue = 0f, sharpness = 1f, blur = 0f) }) { Text("Reset all adjustments") }
                }
                1 -> ChipRow { Edit.FILTERS.forEach { (k, label) -> HlChip(label, e.filter == k) { e = e.copy(filter = k) } } }
                2 -> {
                    Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        HlButton("⟲ Left") { e = e.copy(rotate = (e.rotate + 270) % 360) }
                        HlButton("⟳ Right") { e = e.copy(rotate = (e.rotate + 90) % 360) }
                        HlButton("⇋ Flip", fill = e.flipH) { e = e.copy(flipH = !e.flipH) }
                        HlButton("⇵ Flip", fill = e.flipV) { e = e.copy(flipV = !e.flipV) }
                    }
                    GroupLbl("Crop")
                    Lbl("Drag the box to move it, or a corner to resize it.")
                    ChipRow {
                        // a ratio starts from the biggest centred box of that shape
                        HlChip("Free", e.aspect == "free") { e = e.copy(aspect = "free") }
                        Edit.ASPECTS.keys.forEach { a ->
                            HlChip(a, e.aspect == a) { e = e.copy(aspect = a, box = null, cropZoom = 1f, cropX = 0.5f, cropY = 0.5f).let { it.copy(box = it.boxFor(srcW, srcH)) } }
                        }
                    }
                    TextButton(enabled = e.box != null || e.aspect != "free", onClick = {
                        e = e.copy(aspect = "free", box = null, cropZoom = 1f, cropX = 0.5f, cropY = 0.5f)
                    }) { Text("No crop") }
                }
                3 -> {
                    GroupLbl("Presets (kept on this phone)")
                    ChipRow {
                        presets.forEach { (name, ops) -> HlChip(name, false) { e = e.withPreset(ops) } }
                        HlChip("+ Save these settings", false) { savingPreset = true }
                    }
                    GroupLbl("Size (longest side)")
                    ChipRow {
                        Edit.SIZES.forEach { (px, label) ->
                            HlChip(label, e.scale == 100 && e.height == 0 && if (px == 0) e.width == 0 else e.width == px) {
                                // a long-side preset: as width for landscape, height for portrait
                                val landscape = outW >= outH || px == 0
                                e = e.copy(width = if (landscape) px else 0, height = if (landscape) 0 else px, scale = 100)
                                widthText = ""; heightText = ""
                            }
                        }
                        listOf(75, 50, 25).forEach { p -> HlChip("$p%", e.scale == p) { e = e.copy(scale = p, width = 0, height = 0) } }
                    }
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
                        OutlinedTextField(widthText, { t -> widthText = t.filter(Char::isDigit).take(5)
                            e = e.copy(width = widthText.toIntOrNull()?.takeIf { it >= 16 } ?: 0, scale = 100) },
                            label = { Text("Width px") }, singleLine = true, modifier = Modifier.weight(1f),
                            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number))
                        OutlinedTextField(heightText, { t -> heightText = t.filter(Char::isDigit).take(5)
                            e = e.copy(height = heightText.toIntOrNull()?.takeIf { it >= 16 } ?: 0, scale = 100) },
                            label = { Text("Height px") }, singleLine = true, modifier = Modifier.weight(1f),
                            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number))
                    }
                    Lbl("Give one side to keep the proportions; both = fit inside that box.")
                    GroupLbl("File type")
                    ChipRow { Edit.FORMATS.forEach { (k, label) -> HlChip(label, e.format == k) { e = e.copy(format = k) } } }
                    if (outFmt in listOf("jpeg", "webp")) {
                        Knob("Quality", e.quality.toFloat(), 10f..100f, 92f, "${e.quality}") { e = e.copy(quality = it.roundToInt()) }
                        Lbl("Lower = smaller file. 85–92 looks the same as the original for most photos.")
                    }
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Checkbox(e.stripMeta, { e = e.copy(stripMeta = it) })
                        Text("Remove location, camera and date info", fontSize = 13.sp)
                    }
                }
            }
        }
    }

    if (savingPreset) {
        var name by remember { mutableStateOf("") }
        AlertDialog(
            onDismissRequest = { savingPreset = false },
            title = { Text("Presets") },
            text = {
                Column(Modifier.heightIn(max = 420.dp).verticalScroll(rememberScrollState()),
                    verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    Lbl("Saves the look and the size / file settings (not the crop or rotation).")
                    OutlinedTextField(name, { name = it.take(30) }, label = { Text("Name, e.g. Web 1920 / 85%") }, singleLine = true)
                    presets.forEach { (n, _) ->
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            Text(n, Modifier.weight(1f), fontSize = 13.sp)
                            TextButton(onClick = { presets = presets.filter { it.first != n }; EditPresets.save(ctx, presets) }) {
                                Text("Delete", color = Bad)
                            }
                        }
                    }
                }
            },
            confirmButton = {
                TextButton(enabled = name.isNotBlank(), onClick = {
                    presets = presets.filter { it.first != name.trim() } + (name.trim() to e.toPreset())
                    EditPresets.save(ctx, presets); savingPreset = false
                }) { Text("Save") }
            },
            dismissButton = { TextButton(onClick = { savingPreset = false }) { Text("Close") } },
        )
    }
}

/** The crop box over the picture: dim outside, a frame with corner handles; drags report fractions. */
@Composable
private fun CropOverlay(box: List<Float>, picW: Float, picH: Float, offX: Float, offY: Float,
                        onDrag: (Edit.Handle, Float, Float) -> Unit) {
    val current by androidx.compose.runtime.rememberUpdatedState(box)
    androidx.compose.foundation.Canvas(
        Modifier.fillMaxSize().pointerInput(picW, picH, offX, offY) {
            var handle: Edit.Handle? = null
            detectDragGestures(
                onDragStart = { p ->
                    val (x, y, w, h) = current
                    val l = offX + x * picW; val t = offY + y * picH; val rr = l + w * picW; val b = t + h * picH
                    val grab = 36.dp.toPx()
                    fun near(cx: Float, cy: Float) = kotlin.math.abs(p.x - cx) < grab && kotlin.math.abs(p.y - cy) < grab
                    handle = when {
                        near(l, t) -> Edit.Handle.TOP_LEFT
                        near(rr, t) -> Edit.Handle.TOP_RIGHT
                        near(l, b) -> Edit.Handle.BOTTOM_LEFT
                        near(rr, b) -> Edit.Handle.BOTTOM_RIGHT
                        p.x in l..rr && p.y in t..b -> Edit.Handle.MOVE
                        else -> null
                    }
                },
                onDragEnd = { handle = null },
                onDragCancel = { handle = null },
            ) { change, amount ->
                val h = handle ?: return@detectDragGestures
                change.consume()
                onDrag(h, amount.x / picW, amount.y / picH)
            }
        },
    ) {
        val (x, y, w, h) = box
        val l = offX + x * picW; val t = offY + y * picH; val bw = w * picW; val bh = h * picH
        val dim = Color.Black.copy(alpha = 0.55f)
        drawRect(dim, androidx.compose.ui.geometry.Offset(offX, offY), androidx.compose.ui.geometry.Size(picW, t - offY))
        drawRect(dim, androidx.compose.ui.geometry.Offset(offX, t + bh), androidx.compose.ui.geometry.Size(picW, offY + picH - t - bh))
        drawRect(dim, androidx.compose.ui.geometry.Offset(offX, t), androidx.compose.ui.geometry.Size(l - offX, bh))
        drawRect(dim, androidx.compose.ui.geometry.Offset(l + bw, t), androidx.compose.ui.geometry.Size(offX + picW - l - bw, bh))
        drawRect(Color.White, androidx.compose.ui.geometry.Offset(l, t), androidx.compose.ui.geometry.Size(bw, bh),
            style = androidx.compose.ui.graphics.drawscope.Stroke(width = 2.dp.toPx()))
        val c = 14.dp.toPx()
        listOf(l to t, l + bw to t, l to t + bh, l + bw to t + bh).forEach { (cx, cy) ->
            drawRect(Color.White, androidx.compose.ui.geometry.Offset(cx - c / 2, cy - c / 2), androidx.compose.ui.geometry.Size(c, c))
        }
    }
}

/** Editor presets, kept on this phone: a name and [Edit.toPreset] settings. */
object EditPresets {
    private const val KEY = "presets"
    private fun sp(ctx: android.content.Context) = ctx.getSharedPreferences("editor", android.content.Context.MODE_PRIVATE)
    /** Shown until the first preset is saved, as an example. */
    private val EXAMPLE = "Web 1920 / 85%" to Edit(width = 1920, format = "jpeg", quality = 85, stripMeta = true).toPreset()

    fun load(ctx: android.content.Context): List<Pair<String, JSONObject>> {
        val raw = sp(ctx).getString(KEY, null) ?: return listOf(EXAMPLE)
        val a = runCatching { org.json.JSONArray(raw) }.getOrNull() ?: return listOf(EXAMPLE)
        return (0 until a.length()).mapNotNull { a.optJSONObject(it) }.map { it.optString("name") to (it.optJSONObject("ops") ?: JSONObject()) }
    }

    fun save(ctx: android.content.Context, list: List<Pair<String, JSONObject>>) {
        val a = org.json.JSONArray()
        list.forEach { (n, ops) -> a.put(JSONObject().put("name", n).put("ops", ops)) }
        sp(ctx).edit().putString(KEY, a.toString()).apply()
    }
}

/** The same changes for many photos at once: file type, size, quality, a filter. */
@Composable
fun BatchEditDialog(count: Int, busy: Boolean, onDismiss: () -> Unit, onApply: (JSONObject) -> Unit) {
    var format by remember { mutableStateOf("same") }
    var longSide by remember { mutableStateOf(0) }
    var scale by remember { mutableStateOf(100) }
    var quality by remember { mutableStateOf(90) }
    var filter by remember { mutableStateOf("none") }
    var strip by remember { mutableStateOf(false) }
    val ops = JSONObject().apply {
        if (format != "same") put("format", format)
        if (longSide > 0) put("max_dim", longSide)
        if (scale != 100) put("scale", scale)
        if (filter != "none") put("filter", filter)
        if (strip) put("strip_meta", true)
        put("quality", quality)
    }
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("Change $count photo(s)") },
        text = {
            Column(Modifier.heightIn(max = 420.dp).verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(4.dp)) {
                Lbl("Each photo gets a new copy next to it; the originals are kept.")
                GroupLbl("File type")
                ChipRow { Edit.FORMATS.forEach { (k, label) -> HlChip(label, format == k) { format = k } } }
                GroupLbl("Size")
                ChipRow {
                    Edit.SIZES.forEach { (px, label) -> HlChip(label, longSide == px && scale == 100) { longSide = px; scale = 100 } }
                    listOf(50, 25).forEach { p -> HlChip("$p%", scale == p) { scale = p; longSide = 0 } }
                }
                GroupLbl("Quality (JPEG / WebP): $quality")
                Slider(quality.toFloat(), { quality = it.roundToInt() }, valueRange = 10f..100f)
                GroupLbl("Look")
                ChipRow { Edit.FILTERS.forEach { (k, label) -> HlChip(label, filter == k) { filter = k } } }
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Checkbox(strip, { strip = it }); Text("Remove location, camera and date info", fontSize = 13.sp)
                }
            }
        },
        confirmButton = {
            val nothing = format == "same" && longSide == 0 && scale == 100 && filter == "none" && !strip && quality == 90
            TextButton(enabled = !busy && !nothing, onClick = { onApply(ops) }) { Text(if (busy) "Working…" else "Apply") }
        },
        dismissButton = { TextButton(onClick = onDismiss) { Text("Cancel") } },
    )
}
