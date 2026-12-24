package dev.homelab

import android.content.Context
import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioTrack
import java.util.Collections
import java.util.concurrent.ConcurrentHashMap
import kotlin.math.PI
import kotlin.math.sin
import kotlin.random.Random

/**
 * Tiny synthesizer for the watch's games and simulations. Everything is generated in memory, so no
 * sound files, network or extra permissions are needed. The play-stage chip cycles sound through
 * off / low / full, persists that choice, and never plays over an audiobook.
 */
object WatchSound {
    private const val RATE = 16000
    private const val AMP = 0.15f
    private const val PREFS = "play"
    private const val KEY_LEVEL = "sim_sound_level"
    const val OFF = 0
    const val LOW = 1
    const val FULL = 2

    /** 0 = off, 1 = low, 2 = full. Read by the play-stage chip; every tone checks it. */
    @Volatile
    var level: Int = FULL
        private set

    val enabled: Boolean get() = level > OFF

    /** "off", "low", "full" for the chip label. */
    val levelLabel: String get() = when (level) {
        OFF -> "♪ off"
        LOW -> "♪ low"
        else -> "♪ full"
    }

    @Volatile
    private var musicRunning = false
    private var musicThread: Thread? = null
    @Volatile
    private var lastClickMs = 0L
    private val activeTracks = Collections.newSetFromMap(ConcurrentHashMap<AudioTrack, Boolean>())
    private val trackLock = Any()
    private val scale = floatArrayOf(261.63f, 293.66f, 329.63f, 392f, 440f, 523.25f, 659.25f, 783.99f)

    init { load() }

    private fun prefs() = runCatching { Shelf.app.getSharedPreferences(PREFS, Context.MODE_PRIVATE) }.getOrNull()

    /** Use the saved choice even if this object was constructed before [Shelf.app] was ready. */
    fun load() {
        val p = prefs()
        level = when {
            p == null -> FULL
            p.contains(KEY_LEVEL) -> p.getInt(KEY_LEVEL, FULL).coerceIn(OFF, FULL)
            p.getBoolean("sim_sound", true) -> FULL
            else -> OFF
        }
    }

    fun setLevel(value: Int) {
        level = value.coerceIn(OFF, FULL)
        prefs()?.edit()?.putInt(KEY_LEVEL, level)?.apply()
        if (level == OFF) stopMusic()
    }

    /** Tap the play-stage sound chip once: full -> low -> off -> full. */
    fun cycle(): Int {
        setLevel(if (level <= OFF) FULL else level - 1)
        return level
    }

    @Deprecated("Use setLevel/cycle so sound can be reduced as well as muted.", ReplaceWith("setLevel(if (value) FULL else OFF)"))
    fun setEnabled(value: Boolean) = setLevel(if (value) FULL else OFF)

    /** Never steal audio focus from the audiobook player. */
    private fun busy(): Boolean = runCatching { Player.starting || Player.now.value?.playing == true }.getOrDefault(false)

    /** wave: 0 sine, 1 square, 2 saw. Runs off the UI thread. */
    // Review WATCH-06: notes play on three reused threads (was a new thread per note) and each note's
    // waveform is computed once and kept (the ambient bed repeats the same few notes all the time).
    private val notePool = java.util.concurrent.Executors.newFixedThreadPool(3) { r -> Thread(r, "watch-sound").apply { isDaemon = true } }
    private val pcmCache = object : LinkedHashMap<String, ShortArray>(32, 0.75f, true) {
        override fun removeEldestEntry(eldest: MutableMap.MutableEntry<String, ShortArray>?) = size > 48
    }

    private fun pcmFor(freq: Float, ms: Long, wave: Int, vol: Float): ShortArray {
        val key = "${freq.toInt()}:$ms:$wave:${(vol * 1000).toInt()}"
        synchronized(pcmCache) { pcmCache[key]?.let { return it } }
        val n = (RATE * ms / 1000L).toInt().coerceIn(64, RATE * 3)
        val pcm = ShortArray(n)
        val f = freq.coerceIn(30f, 4000f)
        val twoPi = 2f * PI.toFloat()
        for (i in 0 until n) {
            val ph = (i.toFloat() / RATE * f * twoPi) % twoPi
            val v = when (wave) {
                1 -> if (sin(ph) >= 0f) 1f else -1f
                2 -> ph / PI.toFloat() - 1f
                else -> sin(ph)
            }
            // short attack / release so notes never click
            val env = (i.toFloat() / n * 12f).coerceAtMost(1f) * ((n - i).toFloat() / n * 12f).coerceAtMost(1f)
            pcm[i] = (v * env * vol * 32767f).toInt().toShort()
        }
        synchronized(pcmCache) { pcmCache[key] = pcm }
        return pcm
    }

    fun tone(freq: Float, ms: Long, wave: Int = 0, volume: Float = AMP) {
        if (!enabled || busy() || freq <= 0f) return
        runCatching { notePool.execute {
            runCatching {
                val current = level
                if (current == OFF || busy()) return@runCatching
                val vol = volume * if (current == LOW) 0.35f else 1f
                val pcm = pcmFor(freq, ms, wave, vol)
                var track: AudioTrack? = null
                try {
                    track = AudioTrack.Builder()
                        .setAudioAttributes(
                            AudioAttributes.Builder()
                                .setUsage(AudioAttributes.USAGE_MEDIA)
                                .setContentType(AudioAttributes.CONTENT_TYPE_MUSIC)
                                .build()
                        )
                        .setAudioFormat(
                            AudioFormat.Builder()
                                .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                                .setSampleRate(RATE)
                                .setChannelMask(AudioFormat.CHANNEL_OUT_MONO)
                                .build()
                        )
                        .setBufferSizeInBytes(pcm.size * 2)
                        .setTransferMode(AudioTrack.MODE_STATIC)
                        .build()
                    // Re-check while holding the same lock stopMusic() uses: an audiobook may have
                    // started while this note was being prepared, or the user may have turned sound off.
                    var played = false
                    synchronized(trackLock) {
                        if (enabled && !busy()) {
                            track.write(pcm, 0, pcm.size)
                            activeTracks.add(track)
                            track.play()
                            played = true
                        }
                    }
                    if (played) Thread.sleep(ms + 60)
                } finally {
                    track?.let {
                        activeTracks.remove(it)
                        runCatching { it.release() }
                    }
                }
            }
        } }
    }

    fun click() {
        val now = System.currentTimeMillis()
        if (now - lastClickMs < 70L) return
        lastClickMs = now
        tone(920f, 45L, 0, 0.10f)
    }
    fun back() = tone(420f, 70L, 0, 0.10f)
    fun reset() {
        tone(330f, 90L, 1, 0.08f)
        tone(660f, 120L, 0, 0.07f)
    }

    fun chime() {
        Thread {
            intArrayOf(0, 2, 4, 7).forEach { i ->
                tone(scale[i], 220L, 0, 0.10f)
                runCatching { Thread.sleep(110) }
            }
        }.apply { isDaemon = true }.start()
    }

    /** Slow pentatonic ambient bed, one note about every 1.4 seconds. */
    fun startMusic() {
        if (!enabled || busy() || musicRunning) return
        musicRunning = true
        musicThread = Thread {
            var i = 0
            while (musicRunning) {
                try {
                    if (enabled && !busy()) {
                        val f = scale[(i + Random.nextInt(3)) % scale.size]
                        tone(f, 900L, 0, 0.035f)
                        if (i % 4 == 0) tone(f / 2f, 1400L, 0, 0.025f)
                        i++
                    }
                    Thread.sleep(1400)
                } catch (_: InterruptedException) {
                    break
                }
            }
        }.apply { isDaemon = true }.also { it.start() }
    }

    fun stopMusic() {
        musicRunning = false
        musicThread?.interrupt()
        musicThread = null
        synchronized(trackLock) {
            activeTracks.forEach { t -> runCatching { t.pause(); t.release() } }
            activeTracks.clear()
        }
    }
}
