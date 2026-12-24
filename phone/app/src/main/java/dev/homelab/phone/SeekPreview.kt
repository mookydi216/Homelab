package dev.homelab.phone

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.unit.IntOffset
import androidx.compose.ui.unit.IntSize
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.withContext
import org.json.JSONObject

/* 2026-12-19 (owner's pick 13): the picture of the spot you are dragging to. The server makes one sheet of small pictures per
 * film the first time it is played (seek_previews.py); until it is ready, dragging works as before. */
class SeekSheet(val image: ImageBitmap, val step: Double, val count: Int, val cols: Int, val w: Int, val h: Int) {
    /** Left and top of the picture for second [s]. */
    fun at(s: Double): IntOffset = cell(s, step, count, cols).let { (c, r) -> IntOffset(c * w, r * h) }
    companion object { fun cell(s: Double, step: Double, count: Int, cols: Int): Pair<Int, Int> { val i = (s / step).toInt().coerceIn(0, count - 1); return i % cols to i / cols } }
}

@Composable
fun rememberSeekSheet(id: String, iid: String, off: Boolean): SeekSheet? {
    var sheet by remember(id, iid) { mutableStateOf<SeekSheet?>(null) }
    LaunchedEffect(id, iid, off) {
        if (off || sheet != null) return@LaunchedEffect
        val p = "/v1/jellyfin/previews/" + android.net.Uri.encode(iid)
        delay(4_000)                                             // the film itself goes first
        repeat(20) {
            val j = runCatching { Repo.panelCall(id, "GET", p) as? JSONObject }.getOrNull() ?: return@LaunchedEffect
            when (j.optString("state")) {
                "ready" -> {
                    runCatching {
                        val b = Repo.bytesAt(id, "$p/sheet")
                        withContext(Dispatchers.Default) { android.graphics.BitmapFactory.decodeByteArray(b, 0, b.size, android.graphics.BitmapFactory.Options().apply { inPreferredConfig = android.graphics.Bitmap.Config.RGB_565 }) }
                    }.getOrNull()?.let { sheet = SeekSheet(it.asImageBitmap(), j.optDouble("step", 10.0), j.optInt("count", 1), j.optInt("cols", 10), j.optInt("w"), j.optInt("h")) }
                    return@LaunchedEffect
                }
                "making" -> delay(15_000)
                else -> return@LaunchedEffect
            }
        }
    }
    return sheet
}

@Composable
fun SeekPicture(sheet: SeekSheet, s: Double, modifier: Modifier = Modifier) {
    Column(modifier, horizontalAlignment = Alignment.CenterHorizontally) {
        val o = sheet.at(s)
        Canvas(Modifier.size(sheet.w.dp, sheet.h.dp).clip(androidx.compose.foundation.shape.RoundedCornerShape(10.dp))) {
            drawImage(sheet.image, o, IntSize(sheet.w, sheet.h), dstSize = IntSize(size.width.toInt(), size.height.toInt())) }
        Text(timeLabel(s), color = androidx.compose.ui.graphics.Color.White, modifier = Modifier.padding(top = 4.dp))
    }
}
