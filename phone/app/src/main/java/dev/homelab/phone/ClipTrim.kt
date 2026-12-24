package dev.homelab.phone

import android.content.ContentValues
import android.content.Context
import android.media.MediaCodec
import android.media.MediaExtractor
import android.media.MediaFormat
import android.media.MediaMetadataRetriever
import android.media.MediaMuxer
import android.os.Build
import android.provider.MediaStore
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.RangeSlider
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.media3.common.MediaItem
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.ui.PlayerView
import androidx.navigation.NavHostController
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.io.File

/*
 * 2026-12-19 (owner's picks: gameplay clips on the phone, cut them there). The cut copies picture and sound as they are, so
 * nothing gets worse and it takes seconds; a cut can only start on a full picture, so it may begin a moment earlier.
 */
object ClipTrim {
    /** Copies [fromUs]..[toUs] of [src] into [dst] (mp4). Returns where it really starts. */
    fun cut(src: String, dst: File, fromUs: Long, toUs: Long): Long {
        val ex = MediaExtractor()
        var mux: MediaMuxer? = null
        try {
            ex.setDataSource(src)
            val m = MediaMuxer(dst.path, MediaMuxer.OutputFormat.MUXER_OUTPUT_MPEG_4).also { mux = it }
            val tracks = HashMap<Int, Int>(); var biggest = 1 shl 20; var video = -1
            for (i in 0 until ex.trackCount) {
                val f = ex.getTrackFormat(i); val mime = f.getString(MediaFormat.KEY_MIME).orEmpty()
                if (!mime.startsWith("video/") && !mime.startsWith("audio/")) continue
                tracks[i] = m.addTrack(f); ex.selectTrack(i)
                if (mime.startsWith("video/") && video < 0) video = i
                if (f.containsKey(MediaFormat.KEY_MAX_INPUT_SIZE)) biggest = maxOf(biggest, f.getInteger(MediaFormat.KEY_MAX_INPUT_SIZE))
            }
            check(video >= 0) { "There is no video in this file." }
            MediaMetadataRetriever().let { r -> runCatching { r.setDataSource(src); r.extractMetadata(MediaMetadataRetriever.METADATA_KEY_VIDEO_ROTATION)?.toIntOrNull()?.let(m::setOrientationHint) }; r.release() }
            m.start()
            ex.seekTo(fromUs, MediaExtractor.SEEK_TO_PREVIOUS_SYNC)
            val start = ex.sampleTime.coerceAtLeast(0)
            val buf = java.nio.ByteBuffer.allocate(maxOf(biggest, 4 shl 20)); val info = MediaCodec.BufferInfo()
            while (ex.sampleTime >= 0) {
                val t = ex.sampleTime; val track = tracks[ex.sampleTrackIndex]
                if (t > toUs + 500_000) break                       // sound and picture are not exactly in step in the file
                if (track != null && t in start..toUs) {
                    val n = ex.readSampleData(buf, 0)
                    if (n < 0) break
                    info.set(0, n, t - start, if (ex.sampleFlags and MediaExtractor.SAMPLE_FLAG_SYNC != 0) MediaCodec.BUFFER_FLAG_KEY_FRAME else 0)
                    m.writeSampleData(track, buf, info)
                }
                if (!ex.advance()) break
            }
            m.stop()
            return start
        } finally { ex.release(); runCatching { mux?.release() } }
    }

    /** Into the phone's gallery: Movies/Homelab. */
    fun keep(ctx: Context, f: File, name: String) {
        val v = ContentValues().apply { put(MediaStore.Video.Media.DISPLAY_NAME, name); put(MediaStore.Video.Media.MIME_TYPE, "video/mp4")
            if (Build.VERSION.SDK_INT >= 29) { put(MediaStore.Video.Media.RELATIVE_PATH, "Movies/Homelab"); put(MediaStore.Video.Media.IS_PENDING, 1) } }
        val cr = ctx.contentResolver
        val uri = cr.insert(MediaStore.Video.Media.EXTERNAL_CONTENT_URI, v) ?: error("The phone's gallery did not take the video.")
        try {
            cr.openOutputStream(uri)!!.use { out -> f.inputStream().use { it.copyTo(out) } }
            if (Build.VERSION.SDK_INT >= 29) cr.update(uri, ContentValues().apply { put(MediaStore.Video.Media.IS_PENDING, 0) }, null, null)
        } catch (e: Throwable) { runCatching { cr.delete(uri, null, null) }; throw e }
    }

    suspend fun fetch(ctx: Context, id: String, root: String, path: String, size: Long, say: (Float) -> Unit): File = withContext(Dispatchers.IO) {
        val dir = File(ctx.cacheDir, "clips").apply { mkdirs() }
        dir.listFiles()?.filter { System.currentTimeMillis() - it.lastModified() > 86_400_000L }?.forEach { it.delete() }
        val f = File(dir, Integer.toHexString("$root/$path".hashCode()) + "-" + size + "." + path.substringAfterLast('.', "mp4"))
        if (size > 0 && f.length() == size) return@withContext f
        check(dir.usableSpace > size * 2 + (200L shl 20)) { "Not enough free space on the phone for this clip." }
        val part = File(dir, f.name + ".part")
        part.outputStream().use { out ->
            var off = 0L
            while (off < size) { val b = Repo.filesRead(id, root, path, off, 4 shl 20); if (b.isEmpty()) break; out.write(b); off += b.size; say(off.toFloat() / size) }
        }
        check(part.length() == size) { "The clip did not arrive complete. Try again." }
        part.renameTo(f); f
    }
}

@androidx.annotation.OptIn(androidx.media3.common.util.UnstableApi::class)
@Composable
fun ClipTrimScreen(id: String, root: String, path: String, size: Long, nav: NavHostController) {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    val name = path.substringAfterLast('/')
    var file by remember { mutableStateOf<File?>(null) }
    var got by remember { mutableFloatStateOf(0f) }
    var note by remember { mutableStateOf<String?>(null) }
    var busy by remember { mutableStateOf(false) }
    var dur by remember { mutableFloatStateOf(0f) }
    var range by remember { mutableStateOf(0f..0f) }
    val player = remember { ExoPlayer.Builder(ctx).build() }
    DisposableEffect(Unit) { onDispose { player.release() } }
    LaunchedEffect(path) {
        runCatching { ClipTrim.fetch(ctx, id, root, path, size) { got = it } }.onSuccess { f ->
            file = f; player.setMediaItem(MediaItem.fromUri(android.net.Uri.fromFile(f))); player.prepare()
            dur = withContext(Dispatchers.IO) { MediaMetadataRetriever().let { r -> val d = runCatching { r.setDataSource(f.path); r.extractMetadata(MediaMetadataRetriever.METADATA_KEY_DURATION)?.toFloat() }.getOrNull(); r.release(); (d ?: 0f) / 1000f } }
            range = 0f..dur
        }.onFailure { note = it.message ?: "Could not get the clip." }
    }
    // the player stays inside the chosen part
    LaunchedEffect(range) { while (true) { kotlinx.coroutines.delay(200); if (player.isPlaying && player.currentPosition > range.endInclusive * 1000) { player.pause(); player.seekTo((range.start * 1000).toLong()) } } }
    fun save(whole: Boolean) {
        val f = file ?: return
        busy = true; note = if (whole) "Saving…" else "Cutting…"
        scope.launch {
            note = runCatching { withContext(Dispatchers.IO) {
                if (whole) { ClipTrim.keep(ctx, f, name.substringBeforeLast('.') + ".mp4"); "Saved in Movies/Homelab on this phone." }
                else {
                    val out = File(ctx.cacheDir, "clips/cut.mp4")
                    val at = ClipTrim.cut(f.path, out, (range.start * 1e6).toLong(), (range.endInclusive * 1e6).toLong())
                    ClipTrim.keep(ctx, out, name.substringBeforeLast('.') + " cut ${range.start.toInt()}-${range.endInclusive.toInt()}.mp4"); out.delete()
                    "Saved in Movies/Homelab on this phone. It starts at ${"%.1f".format(at / 1e6)} s."
                } } }.getOrElse { it.message ?: "That did not work." }
            busy = false
        }
    }
    Column(Modifier.fillMaxSize()) {
        HlBackHeader(name, { nav.popBackStack() }, kicker = "Game clips")
        AndroidView(modifier = Modifier.weight(1f).fillMaxWidth(), factory = { c -> PlayerView(c).apply { this.player = player } })
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            if (file == null && note == null) Text("Getting the clip… ${(got * 100).toInt()}%")
            if (dur > 0f) {
                Text("From ${"%.1f".format(range.start)} s to ${"%.1f".format(range.endInclusive)} s", fontSize = 14.sp)
                RangeSlider(range, { r -> val moved = if (r.start != range.start) r.start else r.endInclusive; range = r; player.pause(); player.seekTo((moved * 1000).toLong()) }, valueRange = 0f..dur)
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    HlButton("Save this part", fill = true, enabled = !busy && range.endInclusive - range.start > 0.5f) { save(false) }
                    HlButton("Save all of it", enabled = !busy) { save(true) }
                }
            }
            note?.let { Text(it, color = ThemeState.palette.acc) }
        }
    }
}
