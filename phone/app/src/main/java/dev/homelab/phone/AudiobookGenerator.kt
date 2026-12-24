package dev.homelab.phone

import android.content.Context
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.withTimeoutOrNull
import java.io.File
import java.io.OutputStream
import java.io.RandomAccessFile
import java.nio.ByteBuffer
import java.nio.ByteOrder

/** PCM format a WAV file declares in its `fmt ` chunk. */
data class WavFormat(val sampleRate: Int, val channels: Int, val bitsPerSample: Int)

/**
 * Renders a book's reading plan to one real WAV file instead of speaking it live ("generate audio
 * book" - owner request, 2026-11-10). Each block is synthesized to its own temporary WAV
 * (`BookTts.synthesizeToFile`), then stitched into a single file with one correct header - a plain
 * concatenation of whole WAV files would leave every header after the first sitting in the middle of
 * the audio stream as noise, so this reads each segment's own `fmt`/`data` chunks and writes one
 * combined `data` chunk instead. The sound goes straight to that file: a whole book does not fit in memory.
 *
 * Since this app generates every segment itself, the exact byte offset (and therefore time) each
 * block starts at is known for free - no speech recognition is needed here, unlike a real narrator's
 * own audio file (see `AudioAligner.kt` for that case).
 */
object AudiobookGenerator {
    data class Cue(val blockIndex: Int, val startMs: Long)
    data class Result(val file: File, val cues: List<Cue>)

    internal fun outFile(ctx: Context) = File(ctx.cacheDir, "audiobook-gen-final.wav")

    /** [onProgress] gets (blocks done, total). Returns null if nothing could be synthesized at all. */
    suspend fun generate(
        ctx: Context, tts: BookTts, blocks: List<SpokenBlock>, prefs: VoicePrefs,
        onProgress: (Int, Int) -> Unit,
    ): Result? {
        val work = File(ctx.cacheDir, "audiobook-gen").apply { mkdirs(); listFiles()?.forEach { it.delete() } }
        val out = outFile(ctx)
        val cues = ArrayList<Cue>()
        var canonical: WavFormat? = null
        var bytesSoFar = 0L
        out.outputStream().buffered(256 * 1024).use { pcm ->
            pcm.write(ByteArray(WAV_HEADER))   // the real header needs the final size: written at the end
            var lastBlock = -1
            var previous = "" // last spoken text, for the same punctuation-based pause live reading uses
            for ((idx, sb) in blocks.withIndex()) {
                val voice = when (sb.role) {
                    VoiceRole.MALE -> tts.voiceFor(prefs.males, sb.character)
                    VoiceRole.FEMALE -> tts.voiceFor(prefs.females, sb.character)
                    VoiceRole.NARRATOR -> tts.voiceByName(prefs.narrator)
                }
                val seg = File(work, "seg_$idx.wav")
                // the engine's "done" callback sometimes never comes: give up on that piece, not on the book
                val ok = withTimeoutOrNull(60_000L + sb.text.length * 200L) {
                    runCatching { tts.synthesizeToFile(sb.text, voice, prefs.rate, tts.pitchFor(sb.character), seg, sb.delivery) }.getOrDefault(false)
                } ?: false
                currentCoroutineContext().ensureActive()
                val wav = if (ok && seg.length() > WAV_HEADER) runCatching { readWav(seg) }.getOrNull() else null
                if (wav != null) {
                    val (fmt, bytes) = wav
                    val book = canonical ?: fmt.also { canonical = it }
                    // Same natural break as live TTS (pauseAfter): a full stop gets a longer gap
                    // than a comma. Kept in the cue timeline so page-follow stays in step.
                    if (previous.isNotEmpty()) bytesSoFar += writeSilence(pcm, book, pauseAfter(previous))
                    if (sb.blockIndex != lastBlock) { lastBlock = sb.blockIndex; cues.add(Cue(sb.blockIndex, durationMs(book, bytesSoFar))) }
                    if (fmt == book) { pcm.write(bytes); bytesSoFar += bytes.size }
                    // A different engine voice reported a different native sample rate mid-book
                    // (possible when male/female/narrator pools mix voices) - this app has no
                    // resampler, and splicing mismatched-rate PCM under one header would play
                    // back pitch-shifted/garbled for that stretch. A silence gap of the same
                    // real duration is the safer failure: the words are missing, not mangled.
                    else bytesSoFar += writeSilence(pcm, book, durationMs(fmt, bytes.size.toLong()))
                    previous = sb.text
                }
                seg.delete()
                onProgress(idx + 1, blocks.size)
            }
        }
        val fmt = canonical
        if (fmt == null || bytesSoFar == 0L) { out.delete(); return null }
        RandomAccessFile(out, "rw").use { it.write(wavHeader(fmt, bytesSoFar)) }
        return Result(out, cues)
    }

    private const val WAV_HEADER = 44

    private fun durationMs(fmt: WavFormat, byteCount: Long): Long {
        val bytesPerSec = fmt.sampleRate.toLong() * fmt.channels * (fmt.bitsPerSample / 8)
        return if (bytesPerSec <= 0) 0 else byteCount * 1000L / bytesPerSec
    }

    /** 16-bit PCM silence is all zero bytes. Whole samples only, or everything after it would be noise. */
    private fun writeSilence(out: OutputStream, fmt: WavFormat, ms: Long): Int {
        val frame = fmt.channels * (fmt.bitsPerSample / 8)
        val n = (fmt.sampleRate * ms / 1000L).toInt().coerceAtLeast(0) * frame
        out.write(ByteArray(n))
        return n
    }

    /** Reads a standard PCM WAV's format and raw sample bytes (its `data` chunk), skipping any other chunk. */
    private fun readWav(f: File): Pair<WavFormat, ByteArray> {
        RandomAccessFile(f, "r").use { raf ->
            val header = ByteArray(12)
            raf.readFully(header)
            require(String(header, 0, 4, Charsets.US_ASCII) == "RIFF" && String(header, 8, 4, Charsets.US_ASCII) == "WAVE") { "not a WAV file" }
            var fmt: WavFormat? = null
            var data: ByteArray? = null
            while (raf.filePointer < raf.length() - 8) {
                val idBytes = ByteArray(4); raf.readFully(idBytes)
                val id = String(idBytes, Charsets.US_ASCII)
                val sizeBytes = ByteArray(4); raf.readFully(sizeBytes)
                val size = ByteBuffer.wrap(sizeBytes).order(ByteOrder.LITTLE_ENDIAN).int
                when (id) {
                    "fmt " -> {
                        val body = ByteArray(size); raf.readFully(body)
                        val bb = ByteBuffer.wrap(body).order(ByteOrder.LITTLE_ENDIAN)
                        bb.short // audio format tag (1 = PCM) - not checked, Android TTS always writes PCM
                        val channels = bb.short.toInt()
                        val rate = bb.int
                        bb.int; bb.short // byte rate, block align - derivable, not needed
                        val bits = bb.short.toInt()
                        fmt = WavFormat(rate, channels, bits)
                    }
                    "data" -> { data = ByteArray(size); raf.readFully(data) }
                    else -> raf.skipBytes(size)
                }
                if (size % 2 == 1 && raf.filePointer < raf.length()) raf.skipBytes(1) // chunks are word-aligned
            }
            return (fmt ?: error("no fmt chunk")) to (data ?: ByteArray(0))
        }
    }

    internal fun wavHeader(fmt: WavFormat, dataSize: Long): ByteArray {
        val frame = fmt.channels * (fmt.bitsPerSample / 8)
        fun ascii(s: String) = s.toByteArray(Charsets.US_ASCII)
        // sizes are unsigned 32-bit in the file, so toInt() is right up to 4 GB (about 24 hours of speech)
        return ByteBuffer.allocate(WAV_HEADER).order(ByteOrder.LITTLE_ENDIAN)
            .put(ascii("RIFF")).putInt((36 + dataSize).toInt()).put(ascii("WAVE"))
            .put(ascii("fmt ")).putInt(16).putShort(1).putShort(fmt.channels.toShort())
            .putInt(fmt.sampleRate).putInt(fmt.sampleRate * frame).putShort(frame.toShort()).putShort(fmt.bitsPerSample.toShort())
            .put(ascii("data")).putInt(dataSize.toInt()).array()
    }
}

/** Where a generated audiobook's block cues are kept - phone-local only (not uploaded with the audio
 * file itself), since they only make "the page follows the audio" possible on the same phone that
 * generated them; playing the file from a different device just means no auto-scroll, same as any
 * audio file you added yourself. */
object AudiobookCues {
    private fun prefs(ctx: Context) = ctx.getSharedPreferences("audiobook_cues", Context.MODE_PRIVATE)

    fun save(ctx: Context, server: String, iid: String, cues: List<AudiobookGenerator.Cue>) {
        val arr = org.json.JSONArray()
        cues.forEach { arr.put(org.json.JSONObject().put("b", it.blockIndex).put("ms", it.startMs)) }
        prefs(ctx).edit().putString("$server|$iid", arr.toString()).apply()
    }

    fun load(ctx: Context, server: String, iid: String): List<AudiobookGenerator.Cue> {
        val s = prefs(ctx).getString("$server|$iid", null) ?: return emptyList()
        return runCatching {
            val arr = org.json.JSONArray(s)
            (0 until arr.length()).map { val o = arr.getJSONObject(it); AudiobookGenerator.Cue(o.getInt("b"), o.getLong("ms")) }
        }.getOrDefault(emptyList())
    }
}
