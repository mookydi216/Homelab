package dev.homelab.phone

import android.content.Context
import android.graphics.Bitmap
import android.graphics.ImageDecoder
import android.net.Uri
import android.provider.OpenableColumns
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.PickVisualMediaRequest
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.detectTransformGestures
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.clipToBounds
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.IntOffset
import androidx.compose.ui.unit.IntSize
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import kotlin.math.max
import kotlin.math.roundToInt

private val P get() = ThemeState.palette

/** The part of a picture that fills a 4:3 screen. [zoom] 1 = as much as fits; [x] and [y] are the middle, 0..1 of the picture. */
internal data class StartupCrop(val zoom: Float = 1f, val x: Float = 0.5f, val y: Float = 0.5f) {
    /** left, top, width, height in picture pixels */
    fun box(w: Int, h: Int): IntArray {
        val bw = minOf(w.toFloat(), h * SHAPE) / zoom
        val bh = bw / SHAPE
        val l = (x * w - bw / 2).coerceIn(0f, w - bw)
        val t = (y * h - bh / 2).coerceIn(0f, h - bh)
        return intArrayOf(l.toInt(), t.toInt(), bw.toInt().coerceIn(1, w), bh.toInt().coerceIn(1, h))
    }

    /** Fingers moved by [dx], [dy] parts of the frame and spread by [by]. */
    fun moved(dx: Float, dy: Float, by: Float, w: Int, h: Int): StartupCrop {
        val z = (zoom * by).coerceIn(1f, 6f)
        val bw = minOf(w.toFloat(), h * SHAPE) / z
        val bh = bw / SHAPE
        val halfX = bw / 2 / w
        val halfY = bh / 2 / h
        return StartupCrop(z, (x - dx * bw / w).coerceIn(halfX, max(halfX, 1 - halfX)), (y - dy * bh / h).coerceIn(halfY, max(halfY, 1 - halfY)))
    }

    companion object { const val SHAPE = 4f / 3f }
}

private class Picked(val name: String, val bitmap: Bitmap)

private fun open(ctx: Context, uri: Uri): Picked {
    val name = ctx.contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)
        ?.use { if (it.moveToFirst()) it.getString(0) else null }
    val bitmap = ImageDecoder.decodeBitmap(ImageDecoder.createSource(ctx.contentResolver, uri)) { d, info, _ ->
        d.allocator = ImageDecoder.ALLOCATOR_SOFTWARE
        val k = max(info.size.width, info.size.height) / 2560f
        if (k > 1) d.setTargetSize((info.size.width / k).toInt().coerceAtLeast(1), (info.size.height / k).toInt().coerceAtLeast(1))
    }
    return Picked(name?.substringBeforeLast('.') ?: "Picture", bitmap)
}

private fun cut(p: Picked, crop: StartupCrop): ByteArray {
    val (l, t, w, h) = crop.box(p.bitmap.width, p.bitmap.height)
    val part = Bitmap.createBitmap(p.bitmap, l, t, w, h)
    val pic = if (w > 1280) Bitmap.createScaledBitmap(part, 1280, 960, true) else part
    return ByteArrayOutputStream().also { pic.compress(Bitmap.CompressFormat.JPEG, 92, it) }.toByteArray()
}

/** Pictures a handheld can show while it starts. Added here; which one, or a random one, is chosen on the handheld. */
@Composable
internal fun StartupPictures(id: String) {
    val ctx = LocalContext.current
    val r = rememberRunner()
    var pics by keptState<List<JSONObject>?>("RetroStartup.StartupPictures.pics:$id", null)
    var waiting by remember { mutableStateOf<List<Uri>>(emptyList()) }
    var now by remember { mutableStateOf<Picked?>(null) }
    var remove by remember { mutableStateOf<JSONObject?>(null) }
    suspend fun load() { pics = Repo.retroStartup(id)?.optJSONArray("pictures").objects() }
    LaunchedEffect(id) { runCatching { load() } }
    val pick = rememberLauncherForActivityResult(ActivityResultContracts.PickMultipleVisualMedia(20)) { waiting = it }
    LaunchedEffect(waiting) {
        val uri = waiting.firstOrNull() ?: return@LaunchedEffect
        now = runCatching { withContext(Dispatchers.IO) { open(ctx, uri) } }
            .onFailure { r.error = "One of the pictures could not be opened"; waiting = waiting.drop(1) }.getOrNull()
    }
    val list = pics ?: return      // an older server has no startup pictures
    Panel {
        PanelHead("Startup pictures", if (list.isEmpty()) null else "${list.size}", P.acc, small = true)
        Lbl("Shown while a dArkOS handheld starts. Choose one, or a random one each time, on the handheld: Homelab Retro › Device › Startup picture.")
        if (list.isNotEmpty()) LazyRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            items(list, key = { it.optString("id") }) { p ->
                Column(Modifier.width(132.dp).clickable { remove = p }) {
                    PanelImage(id, "/v1/retro/startup/picture?id=${p.optString("id")}", Modifier.width(132.dp).height(99.dp), crop = true)
                    Text(p.optString("name"), fontSize = 11.sp, maxLines = 1, overflow = TextOverflow.Ellipsis, color = P.mute)
                }
            }
        }
        HlButton(if (r.busy) "Sending…" else "Add pictures", small = true, enabled = !r.busy) {
            pick.launch(PickVisualMediaRequest(ActivityResultContracts.PickVisualMedia.ImageOnly))
        }
        r.error?.let { ErrorFix(it) }
    }
    now?.let { p ->
        var crop by remember(p) { mutableStateOf(StartupCrop()) }
        val img = remember(p) { p.bitmap.asImageBitmap() }
        fun next() { now = null; waiting = waiting.drop(1) }
        AlertDialog(onDismissRequest = {}, title = { Text(if (waiting.size > 1) "Crop · ${waiting.size} left" else "Crop") },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Canvas(Modifier.fillMaxWidth().aspectRatio(StartupCrop.SHAPE).clip(RoundedCornerShape(10.dp)).background(Color.Black).clipToBounds()   // ink: the console's own black screen
                        .pointerInput(p) {
                            detectTransformGestures { _, pan: Offset, zoom, _ ->
                                crop = crop.moved(pan.x / size.width, pan.y / size.height, zoom, p.bitmap.width, p.bitmap.height)
                            }
                        }) {
                        val (l, t, w, h) = crop.box(p.bitmap.width, p.bitmap.height)
                        drawImage(img, IntOffset(l, t), IntSize(w, h), dstSize = IntSize(size.width.roundToInt(), size.height.roundToInt()))
                    }
                    Lbl("Drag to move, two fingers to zoom. This is what the handheld shows.")
                }
            },
            confirmButton = { TextButton(enabled = !r.busy, onClick = {
                r.run {
                    val data = withContext(Dispatchers.Default) { cut(p, crop) }
                    Repo.retroStartupAdd(id, p.name, data)
                    next()
                    load()
                }
            }) { Text("Add") } },
            dismissButton = { TextButton(enabled = !r.busy, onClick = ::next) { Text("Skip") } })
    }
    remove?.let { p ->
        AlertDialog(onDismissRequest = { remove = null }, title = { Text("Remove this picture?") },
            text = { Text("${p.optString("name")} goes from the list and from the handhelds. One that shows it now keeps it until you choose another.") },
            confirmButton = { TextButton(onClick = { remove = null; r.run { Repo.retroStartupRemove(id, p.optString("id")); load() } }) { Text("Remove") } },
            dismissButton = { TextButton(onClick = { remove = null }) { Text("Cancel") } })
    }
}
