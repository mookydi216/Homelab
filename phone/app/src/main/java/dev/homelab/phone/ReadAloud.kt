package dev.homelab.phone

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.media.AudioAttributes
import android.media.AudioFocusRequest
import android.media.AudioManager
import android.media.MediaMetadata
import android.media.session.MediaSession
import android.media.session.PlaybackState
import android.os.Build
import android.os.IBinder
import androidx.annotation.OptIn
import androidx.media3.common.MediaItem
import androidx.media3.common.Player
import androidx.media3.common.util.UnstableApi
import androidx.media3.datasource.DataSource
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.source.ProgressiveMediaSource
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull

/**
 * Keeps reading a book aloud after the Reader screen is backgrounded or closed (owner request,
 * 2026-11-09: "make the book reading work on background") - a foreground service, the pattern any
 * audiobook/podcast player uses, instead of the TTS loop living in `Reader.kt`'s Composable scope
 * where it was cancelled the moment that screen went away.
 *
 * Runs in this same app process (no AIDL/Messenger needed), so this plain in-memory state is enough
 * for the Reader screen to reflect what's playing, or recognise a book already playing when the
 * screen reopens instead of starting a second copy.
 */
object ReadAloud {
    val listening = MutableStateFlow(false)
    val paused = MutableStateFlow(false)
    val currentBlock = MutableStateFlow(-1)
    val bookKey = MutableStateFlow<String?>(null) // "<server>|<iid>" of the book currently playing, or null
    /** True while [bookKey] is a real audiobook file (`beginAudioPlayback`), not live TTS - Reader.kt
     * uses this to tell the two apart (no `currentBlock` to follow for an audio file). */
    val isAudioFile = MutableStateFlow(false)
    /** 2.93 player panel: where an audiobook file is (ms) and how long it is; TTS: the block and the total. */
    val posMs = MutableStateFlow(0L)
    val durMs = MutableStateFlow(0L)
    val totalBlocks = MutableStateFlow(0)
    fun seekBy(ctx: Context, deltaMs: Long) {
        ctx.startService(Intent(ctx, ReadAloudService::class.java).setAction(ReadAloudService.ACTION_SEEK_BY).putExtra("ms", deltaMs))
    }
    /** The playing book's title, for the now-playing bar on every screen (2.89, owner pick 1). */
    val title = MutableStateFlow("")

    /** 2.89 (owner pick 2): playback speed for an audiobook file (the automatic voice has its own rate in Reading voices). */
    val speed = MutableStateFlow(Repo.app.getSharedPreferences("readaloud", Context.MODE_PRIVATE).getFloat("speed", 1f))
    fun setSpeed(v: Float) { speed.value = v; Repo.app.getSharedPreferences("readaloud", Context.MODE_PRIVATE).edit().putFloat("speed", v).apply() }

    /** Sleep timer (owner pick 2): pauses whatever is reading (file or voice) at [sleepAt] (epoch ms, 0 = off). */
    val sleepAt = MutableStateFlow(0L)
    private var sleepJob: kotlinx.coroutines.Job? = null
    /** Sleep at the next chapter boundary instead of at a clock time - the service checks the
     *  playing block against the chapter starts handed to it in [PlaybackRequest]. */
    val sleepAtChapterEnd = MutableStateFlow(false)
    /** 2026-12-07 (pick 30): the whole timer length, so the ring can show how much is left. */
    val sleepTotal = MutableStateFlow(0L)
    /** Shake to add 10 minutes: restarts the timer at what was left plus `minutes`. */
    fun addSleep(ctx: Context, minutes: Int) {
        val left = ((sleepAt.value - System.currentTimeMillis()) / 60_000L).toInt().coerceAtLeast(0)
        if (sleepAt.value > 0) setSleep(ctx, left + minutes)
    }
    fun setSleep(ctx: Context, minutes: Int) {
        sleepJob?.cancel()
        sleepAtChapterEnd.value = false
        if (minutes <= 0) { sleepAt.value = 0L; return }
        sleepAt.value = System.currentTimeMillis() + minutes * 60_000L
        sleepTotal.value = minutes * 60_000L
        val app = ctx.applicationContext
        sleepJob = kotlinx.coroutines.CoroutineScope(kotlinx.coroutines.Dispatchers.Main).launch {
            kotlinx.coroutines.delay(minutes * 60_000L)
            sleepAt.value = 0L
            if (listening.value && !paused.value) togglePause(app)
        }
    }
    fun setSleepAtChapterEnd() { sleepJob?.cancel(); sleepAt.value = 0L; sleepAtChapterEnd.value = true }
    fun cancelSleep() { sleepJob?.cancel(); sleepAt.value = 0L; sleepAtChapterEnd.value = false }

    /** Whether to resume after a short, transient interruption (phone call, notification) once
     *  audio focus comes back. Default true, opt out in Sleep timer and speed. A permanent focus
     *  loss always stays paused, regardless of this setting. */
    val resumeAfterFocus = MutableStateFlow(
        Repo.app.getSharedPreferences("readaloud", Context.MODE_PRIVATE).getBoolean("resumeAfterFocus", true))
    fun setResumeAfterFocus(v: Boolean) {
        resumeAfterFocus.value = v
        Repo.app.getSharedPreferences("readaloud", Context.MODE_PRIVATE).edit().putBoolean("resumeAfterFocus", v).apply()
    }

    // The Reader screen already has the book open, the voices chosen and the AI plan fetched (if
    // any) by the time it starts playback - handed to the service once here rather than redone there.
    var pending: PlaybackRequest? = null
    var pendingAudio: AudioPlaybackRequest? = null

    fun start(ctx: Context, server: String, iid: String, title: String, blocks: List<SpokenBlock>, prefs: VoicePrefs, totalBlocks: Int, chapterStarts: List<Int> = emptyList()) {
        pending = PlaybackRequest(server, iid, title, blocks, prefs, totalBlocks, chapterStarts); this.totalBlocks.value = totalBlocks
        val i = Intent(ctx, ReadAloudService::class.java)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) ctx.startForegroundService(i) else ctx.startService(i)
    }
    /** Plays a book's own sibling audiobook file (owner request, 2026-11-10: "audio book can be
     * added by putting a audio file inside the book folder ... same name") instead of live TTS. */
    /** Which of the book's audiobooks plays ("" = the same-name file; "AI narration" etc.). Read by Repo.libraryAudioRead. */
    @Volatile var audioVariant: String = ""

    fun startAudio(ctx: Context, server: String, iid: String, title: String, audioSize: Long, variant: String = "", chapterStarts: List<Int> = emptyList()) {
        audioVariant = variant
        pendingAudio = AudioPlaybackRequest(server, iid, title, audioSize, chapterStarts)
        val i = Intent(ctx, ReadAloudService::class.java)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) ctx.startForegroundService(i) else ctx.startService(i)
    }
    fun stop(ctx: Context) { ctx.startService(Intent(ctx, ReadAloudService::class.java).setAction(ReadAloudService.ACTION_STOP)) }
    /** Audiobook page-follow (2.64): play the audiobook from this paragraph (needs a cue / server alignment for it). */
    fun seekBlock(ctx: Context, block: Int, total: Int = 0) =
        ctx.startService(Intent(ctx, ReadAloudService::class.java).setAction(ReadAloudService.ACTION_SEEK_BLOCK).putExtra("block", block).putExtra("total", total))
    fun togglePause(ctx: Context) { ctx.startService(Intent(ctx, ReadAloudService::class.java).setAction(ReadAloudService.ACTION_TOGGLE_PAUSE)) }
}

data class PlaybackRequest(
    val server: String, val iid: String, val title: String,
    val blocks: List<SpokenBlock>, val prefs: VoicePrefs, val totalBlocks: Int,
    val chapterStarts: List<Int> = emptyList(), // block indexes, for "sleep at end of chapter"
)

data class AudioPlaybackRequest(
    val server: String, val iid: String, val title: String, val audioSize: Long,
    val chapterStarts: List<Int> = emptyList(),
)

class ReadAloudService : Service() {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
    // ExoPlayer (and MediaSession) must only be read or changed on the main looper. Several service calls come
    // from coroutine workers (the periodic save, the coroutine's finally block), which used to crash with
    // "Player is accessed on the wrong thread" on Android 16. Everything touching the player goes through here.
    private val mainHandler = android.os.Handler(android.os.Looper.getMainLooper())
    private fun runOnMain(block: () -> Unit) {
        if (android.os.Looper.myLooper() == android.os.Looper.getMainLooper()) block()
        else mainHandler.post(block)
    }
    private var job: Job? = null
    @Volatile private var audioCues: List<AudiobookGenerator.Cue> = emptyList()   // for ACTION_SEEK_BLOCK
    @Volatile private var pendingSeek: Int? = null        // a "play from this page" that arrived before the player knew its duration
    @Volatile private var pendingSeekTotal: Int = 0
    private var bookTts: BookTts? = null
    private var exo: ExoPlayer? = null
    private var title = ""
    private var mediaSession: MediaSession? = null
    private var audioFocus: AudioFocusRequest? = null
    private var currentTtsRequest: PlaybackRequest? = null      // for controller seek while TTS is speaking
    private var chapterStarts: List<Int> = emptyList()          // for "sleep at end of chapter"
    private var ttsDurationMs = 0L                             // synthetic timeline advertised to controllers
    @Volatile private var currentAudioRequest: AudioPlaybackRequest? = null
    @Volatile private var currentAudioState: BookState? = null   // local ms place, even when the server PUT fails
    @Volatile private var audioPosMs = 0L
    @Volatile private var audioDurMs = 0L

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        when (intent?.action) {
            ACTION_STOP -> { stopReading(); return START_NOT_STICKY }
            ACTION_TOGGLE_PAUSE -> { togglePause(); return START_STICKY }
            ACTION_SEEK_BY -> {
                val d = intent.getLongExtra("ms", 0L)
                if (ReadAloud.isAudioFile.value) {
                    exo?.let { p -> val dur = p.duration.coerceAtLeast(0); p.seekTo((p.currentPosition + d).coerceIn(0L, if (dur > 0) dur - 1_000 else Long.MAX_VALUE)); ReadAloud.posMs.value = p.currentPosition }
                    saveAudioNow()   // a jump is a new place: save it now, not at the next 4 s tick
                } else if (d != 0L) {
                    // TTS has no ms seek: 30s is roughly three short paragraphs on the synthetic
                    // timeline advertised to the session, so move by that many blocks.
                    val delta = (d / TTS_MS_PER_BLOCK).toInt()
                    currentTtsRequest?.let { seekTts(it, ReadAloud.currentBlock.value + delta) }
                }
                return START_STICKY
            }
            ACTION_SEEK_BLOCK -> {
                if (!ReadAloud.isAudioFile.value) {
                    currentTtsRequest?.let { seekTts(it, intent.getIntExtra("block", -1)) }
                    return START_STICKY
                }
                val b = intent.getIntExtra("block", -1)
                val cue = audioCues.firstOrNull { it.blockIndex >= b }
                if (cue != null) { exo?.seekTo(cue.startMs); ReadAloud.currentBlock.value = cue.blockIndex; saveAudioNow() }
                else {
                    // 2.88: no Follow-along match made yet - jump by how far into the book the page is (close, not exact;
                    // "Follow along" in the book's menu makes it exact)
                    val total = intent.getIntExtra("total", 0)
                    val dur = exo?.duration ?: 0L
                    if (b >= 0 && total > 0 && dur > 0) { exo?.seekTo((dur * b / total).coerceIn(0L, dur - 1_000)); ReadAloud.currentBlock.value = b; saveAudioNow() }
                    else { pendingSeek = b; pendingSeekTotal = total }   // the player does not know its duration yet: wait for it
                }
                return START_STICKY
            }
        }
        val audioReq = ReadAloud.pendingAudio
        if (audioReq != null) {
            ReadAloud.pendingAudio = null
            title = audioReq.title
            setUpMediaSession()
            requestAudioFocus()
            updatePlaybackState(playing = true)
            startForegroundNow(playing = true)
            beginAudioPlayback(audioReq)
            return START_STICKY
        }
        val req = ReadAloud.pending ?: return START_NOT_STICKY
        ReadAloud.pending = null
        title = req.title
        setUpMediaSession()
        requestAudioFocus()
        updatePlaybackState(playing = true)
        startForegroundNow(playing = true)
        beginPlayback(req)
        return START_STICKY
    }

    /** Earbuds/Bluetooth, the lock screen and Android Auto all send play/pause/stop through this,
     *  not through the notification's own buttons - without it, hardware media buttons have nothing
     *  to reach (owner request, 2026-11-10: "Can the audiobook be controlled and paused trough the
     *  earbuds?"). Uses the plain platform `android.media.session` API - minSdk is already 26, so no
     *  AndroidX media library is needed just for this. */
    private fun setUpMediaSession() {
        if (mediaSession != null) return
        mediaSession = MediaSession(this, "ReadAloud").apply {
            setCallback(object : MediaSession.Callback() {
                override fun onPlay() { setPaused(false) }
                override fun onPause() { setPaused(true) }
                override fun onStop() { startService(Intent(this@ReadAloudService, ReadAloudService::class.java).setAction(ACTION_STOP)) }
                // Earbuds/car/wear controllers can seek too. Audio files seek exactly; TTS uses its
                // synthetic block timeline (restarting the speech from the requested block).
                override fun onSeekTo(pos: Long) = runOnMain {
                    if (ReadAloud.isAudioFile.value) {
                        val to = pos.coerceAtLeast(0)
                        exo?.seekTo(to); ReadAloud.posMs.value = to
                        updatePlaybackState(!ReadAloud.paused.value)
                    } else {
                        val total = ReadAloud.totalBlocks.value.coerceAtLeast(0)
                        val target = if (ttsDurationMs > 0 && total > 0) (pos.toFloat() * total / ttsDurationMs).toInt() else -1
                        currentTtsRequest?.let { seekTts(it, target) }
                    }
                }
                override fun onFastForward() { ReadAloud.seekBy(this@ReadAloudService, 30_000L) }
                override fun onRewind() { ReadAloud.seekBy(this@ReadAloudService, -30_000L) }
                override fun onSkipToNext() {
                    if (ReadAloud.isAudioFile.value) ReadAloud.seekBy(this@ReadAloudService, 30_000L)
                    else currentTtsRequest?.let { seekTts(it, ReadAloud.currentBlock.value + 1) }
                }
                override fun onSkipToPrevious() {
                    if (ReadAloud.isAudioFile.value) ReadAloud.seekBy(this@ReadAloudService, -30_000L)
                    else currentTtsRequest?.let { seekTts(it, ReadAloud.currentBlock.value - 1) }
                }
            })
            isActive = true
        }
    }

    /** A controller seek in live TTS: re-plan from the requested source block onward. Forward-only
     *  in the current utterance list, but it works in either direction because [seekTts] is handed
     *  an absolute block index from the synthetic position. */
    private fun seekTts(req: PlaybackRequest, block: Int) {
        if (block < 0) return
        val rest = req.blocks.filter { it.blockIndex >= block }
        if (rest.isEmpty()) return
        ReadAloud.currentBlock.value = block
        beginPlayback(req.copy(blocks = rest))
    }

    /** Advertise a real position instead of PLAYBACK_POSITION_UNKNOWN: exact ms for an audio file,
     *  and a clearly synthetic (block-based) timeline for live TTS so seek/skip controls have
     *  something meaningful to work with. */
    private fun updatePlaybackState(playing: Boolean) = runOnMain {
        val audio = ReadAloud.isAudioFile.value
        val pos = if (audio) (exo?.currentPosition ?: ReadAloud.posMs.value).coerceAtLeast(0)
        else {
            val total = ReadAloud.totalBlocks.value
            val frac = if (total > 1) ReadAloud.currentBlock.value.toFloat() / (total - 1) else 0f
            (frac * ttsDurationMs).toLong().coerceAtLeast(0)
        }
        val dur = if (audio) (exo?.duration ?: ReadAloud.durMs.value).coerceAtLeast(0) else ttsDurationMs
        mediaSession?.setMetadata(MediaMetadata.Builder()
            .putString(MediaMetadata.METADATA_KEY_TITLE, title)
            .putLong(MediaMetadata.METADATA_KEY_DURATION, dur).build())
        mediaSession?.setPlaybackState(
            PlaybackState.Builder()
                .setActions(PlaybackState.ACTION_PLAY or PlaybackState.ACTION_PAUSE or PlaybackState.ACTION_PLAY_PAUSE or
                    PlaybackState.ACTION_STOP or PlaybackState.ACTION_SEEK_TO or PlaybackState.ACTION_FAST_FORWARD or
                    PlaybackState.ACTION_REWIND or PlaybackState.ACTION_SKIP_TO_NEXT or PlaybackState.ACTION_SKIP_TO_PREVIOUS)
                .setState(if (playing) PlaybackState.STATE_PLAYING else PlaybackState.STATE_PAUSED, pos, 1f)
                .build(),
        )
    }

    /** Pauses when the playing block enters a chapter after the one it started in. [from] is the
     *  previous block (-1 before the first), [to] the new one. The flag is one-shot: after it fires
     *  the owner has to tap play again, the same as the clock-based sleep timer. */
    private fun checkChapterSleep(from: Int, to: Int) {
        if (!ReadAloud.sleepAtChapterEnd.value || from < 0 || to <= from) return
        if (chapterStarts.none { it > from && it <= to }) return
        ReadAloud.sleepAtChapterEnd.value = false
        ReadAloud.sleepAt.value = 0L
        setPaused(true)
    }

    // A one-tap voice/speech session, not music - requesting focus this way also means a navigation
    // prompt or a short notification sound ducks politely instead of talking over it. A permanent
    // loss (or a transient one) always pauses; only a *transient* loss followed by AUDIOFOCUS_GAIN
    // may resume, and only when the owner opted in via the sleep timer dialog.
    private fun requestAudioFocus() {
        val am = getSystemService(AudioManager::class.java)
        // give back the previous book's request first: its listener would hear "focus lost" and pause the new book
        audioFocus?.let { am.abandonAudioFocusRequest(it) }
        val attrs = AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_MEDIA).setContentType(AudioAttributes.CONTENT_TYPE_SPEECH).build()
        var transientLoss = false
        val listener = AudioManager.OnAudioFocusChangeListener { change ->
            when (change) {
                AudioManager.AUDIOFOCUS_LOSS -> { transientLoss = false; setPaused(true) }
                AudioManager.AUDIOFOCUS_LOSS_TRANSIENT, AudioManager.AUDIOFOCUS_LOSS_TRANSIENT_CAN_DUCK -> {
                    transientLoss = true; setPaused(true)
                }
                AudioManager.AUDIOFOCUS_GAIN -> {
                    if (transientLoss && ReadAloud.resumeAfterFocus.value) {
                        transientLoss = false
                        scope.launch { delay(600); if (isActive) setPaused(false) }
                    }
                }
            }
        }
        val req = AudioFocusRequest.Builder(AudioManager.AUDIOFOCUS_GAIN)
            .setAudioAttributes(attrs)
            .setOnAudioFocusChangeListener(listener)
            .build()
        audioFocus = req
        am.requestAudioFocus(req)
    }

    /** Ends whatever is playing (its place is saved) before something else starts, so two never sound at once. */
    private fun releasePlayers() {
        saveAudioNow()
        job?.cancel()
        exo?.release(); exo = null
        bookTts?.shutdown(); bookTts = null
    }

    /** Watch control (owner request, 2026-11-10: "control trough the watch app of the audiobook running on the phone"):
     *  the watch and the phone only talk to the server, so this reports the status and picks up a waiting command in the
     *  same round trip (agent/listen_control.py). "stop" goes through ACTION_STOP like the notification's Stop button:
     *  calling stopReading() here would cancel the job this runs in. */
    private suspend fun watchRelay(server: String, title: String) {
        while (true) {
            delay(4_000)
            runCatching {
                when (Repo.listenReport(server, true, title, ReadAloud.paused.value)?.optString("command")) {
                    "pause" -> setPaused(true)
                    "resume" -> setPaused(false)
                    "stop" -> startService(Intent(this@ReadAloudService, ReadAloudService::class.java).setAction(ACTION_STOP))
                }
            }
        }
    }

    private fun beginPlayback(req: PlaybackRequest) {
        releasePlayers()
        ReadAloud.paused.value = false
        ReadAloud.bookKey.value = "${req.server}|${req.iid}"; ReadAloud.title.value = req.title
        ReadAloud.isAudioFile.value = false
        ReadAloud.listening.value = true
        currentAudioRequest = null
        currentTtsRequest = req
        chapterStarts = req.chapterStarts
        ttsDurationMs = (req.totalBlocks * TTS_MS_PER_BLOCK).coerceAtLeast(60_000L)
        val tts = BookTts(applicationContext).also { bookTts = it }
        job = scope.launch {
            if (!tts.init()) { stopReading(); return@launch }
            val state = BookState(req.server)
            runCatching { state.load() }
            fun save() {
                val i = ReadAloud.currentBlock.value
                if (i < 0) return
                state.setPos(req.iid, i, if (req.totalBlocks > 1) i / (req.totalBlocks - 1f) else 0f)
                scope.launch { runCatching { state.save() } }
            }
            val saver = launch {
                var saved = false   // while paused, once is enough: saving again would make this place look newer than another device's
                while (isActive) {
                    delay(4_000)
                    val paused = ReadAloud.paused.value
                    if (!paused || !saved) save()
                    saved = paused
                    updatePlaybackState(!paused)
                }
            }
            val watchSync = launch { watchRelay(req.server, req.title) }
            var lastBlock = -1
            for ((idx, sb) in req.blocks.withIndex()) {
                while (ReadAloud.paused.value && isActive) delay(300)
                if (!isActive) break
                if (sb.blockIndex != lastBlock) {
                    checkChapterSleep(lastBlock, sb.blockIndex)
                    lastBlock = sb.blockIndex; ReadAloud.currentBlock.value = sb.blockIndex
                    updatePlaybackState(!ReadAloud.paused.value)
                    // An end-of-chapter sleep that just fired pauses *before* the new chapter's
                    // first block is spoken. Wait here (rather than skipping it) so pressing play
                    // later starts with that block, not the one after it.
                    while (ReadAloud.paused.value && isActive) delay(300)
                    if (!isActive) break
                }
                val voice = when (sb.role) {
                    VoiceRole.MALE -> tts.voiceFor(req.prefs.males, sb.character)
                    VoiceRole.FEMALE -> tts.voiceFor(req.prefs.females, sb.character)
                    VoiceRole.NARRATOR -> tts.voiceByName(req.prefs.narrator)
                }
                // Android's own TTS completion callback is known to occasionally just never fire
                // (owner report, 2026-11-10: "sometimes they just dont work") - without a bound,
                // speakAndWait() would then wait forever on that one sentence with no way out. A
                // generous, text-length-based timeout (speech this long should always be well
                // within it) guarantees forward progress either way.
                val timeoutMs = (4_000 + sb.text.length * 90L / req.prefs.rate.coerceAtLeast(0.5f)).toLong().coerceAtLeast(6_000)
                var ok: Boolean
                do {
                    while (ReadAloud.paused.value && isActive) delay(300)
                    ok = withTimeoutOrNull(timeoutMs) {
                        tts.speakAndWait(sb.text, voice, req.prefs.rate, tts.pitchFor(sb.character), sb.delivery)
                    } ?: true
                } while (ok && ReadAloud.paused.value && isActive)   // paused in the middle: play starts this piece again
                if (!ok) break
                // Natural break from the writer's punctuation. Counted in 100ms steps so a pause
                // tapped mid-gap doesn't eat the rest of it, and bounded (40-300ms) to keep the
                // overall reading time sane for a long book.
                if (idx < req.blocks.lastIndex) {
                    var remaining = pauseAfter(sb.text)
                    while (remaining > 0 && isActive) {
                        if (ReadAloud.paused.value) { delay(200); continue }
                        val step = minOf(100L, remaining)
                        delay(step); remaining -= step
                    }
                }
            }
            if (!isActive) return@launch   // replaced by a seek or another book: that one is playing now
            saver.cancel()
            watchSync.cancel()
            save()
            runCatching { Repo.listenReport(req.server, false, req.title, false) } // let a watch know promptly, instead of waiting for it to time out
            stopReading()
        }
    }

    /** Save the exact player position through the newest-wins place endpoint. The text reader's
     *  whole-state PUT is deliberately not used here: it could echo a stale root and lose this ms. */
    private fun saveAudioNow() {
        val req = currentAudioRequest ?: return   // capture before posting: stopReading clears it right away
        runOnMain {
            val p = exo
            val pos = if (p != null && ReadAloud.isAudioFile.value) {
                p.currentPosition.coerceAtLeast(0).also { audioPosMs = it }
            } else audioPosMs
            val dur = if (p != null && p.duration > 0) p.duration.also { audioDurMs = it } else audioDurMs
            if (pos <= 0 && dur <= 0) return@runOnMain
            // Write the phone copy first: a slow server must never make the next listen start at zero.
            currentAudioState?.saveAudioLocal(req.iid, pos, if (dur > 0) pos.toFloat() / dur else 0f)
            scope.launch { runCatching { Repo.audioPlaceSave(req.server, req.iid, pos, dur, System.currentTimeMillis()) } }
        }
    }

    /** Plays a book's own sibling audiobook file (owner request, 2026-11-10: "add the offline book
     * reading as audio file i can resume ... audio book can be added by putting a audio file inside
     * the book folder whit the same name"). Shares the service's MediaSession/notification/watch-
     * relay plumbing with [beginPlayback] above - only the engine underneath differs (ExoPlayer
     * streaming a real file, not Android TTS speaking blocks), so a watch or earbuds control either
     * one the same way, and the Reader screen's own "is this book playing" check doesn't need to care
     * which mode it is. */
    @OptIn(UnstableApi::class)
    private fun beginAudioPlayback(req: AudioPlaybackRequest) {
        releasePlayers()
        ReadAloud.paused.value = false
        ReadAloud.bookKey.value = "${req.server}|${req.iid}"; ReadAloud.title.value = req.title
        ReadAloud.isAudioFile.value = true
        ReadAloud.listening.value = true
        currentTtsRequest = null
        currentAudioRequest = req
        audioPosMs = 0L; audioDurMs = 0L
        chapterStarts = req.chapterStarts
        val state = BookState(req.server)
        currentAudioState = state
        // only non-empty for a book generated by this phone ("generate audio book") - lets the page
        // follow along the same way it does for live TTS, since those cues are exact (this phone
        // rendered every block itself); an audio file you added yourself has none, by design - see
        // AudioAligner.kt for that harder case.
        // 2026-12-03 (owner): a downloaded audiobook plays from this phone - no server position, alignment or
        // watch poll is needed. The local book state is the truth while the copy is here.
        val onPhone = OfflineMedia.localFile(applicationContext, req.server, "audiobook", req.iid) != null
        var cues = AudiobookCues.load(applicationContext, req.server, req.iid)
        audioCues = cues
        // 2.64: an audiobook file of your own gets its cues from the server's alignment (whisper transcript matched to
        // the book's paragraphs), when one has been made (book menu > Follow along). Skipped for a local copy.
        if (cues.isEmpty() && !onPhone) scope.launch {
            runCatching { Repo.alignment(req.server, req.iid) }.getOrNull()?.optJSONArray("points").objects()
                .map { AudiobookGenerator.Cue(it.optInt("p"), (it.optDouble("t") * 1000).toLong()) }.sortedBy { it.startMs }
                .takeIf { it.isNotEmpty() }?.let { cues = it; audioCues = it }
        }
        val player = ExoPlayer.Builder(applicationContext).build().also { exo = it }
        fun followCue() {
            if (cues.isEmpty()) return
            val block = cues.lastOrNull { it.startMs <= player.currentPosition }?.blockIndex ?: return
            checkChapterSleep(ReadAloud.currentBlock.value, block)
            ReadAloud.currentBlock.value = block
        }
        player.addListener(object : Player.Listener {
            // 2.92: say why an audiobook does not play (was silent: "it didn't play anything")
            override fun onPlayerError(error: androidx.media3.common.PlaybackException) {
                val why = (error.cause?.message ?: error.message ?: error.errorCodeName).take(160)
                android.os.Handler(android.os.Looper.getMainLooper()).post {
                    android.widget.Toast.makeText(applicationContext, "The audiobook could not play: $why", android.widget.Toast.LENGTH_LONG).show()
                }
                saveAudioNow()
                stopReading()
            }
            override fun onPlaybackStateChanged(playbackState: Int) {
                if (playbackState == Player.STATE_ENDED) { saveAudioNow(); stopReading() }
                // a "play from this page" that arrived while the player had no duration yet waits for it to know one
                if (pendingSeek != null && playbackState == Player.STATE_READY) {
                    val b = pendingSeek ?: -1
                    val tot = pendingSeekTotal
                    pendingSeek = null
                    val dur = exo?.duration ?: 0L
                    if (dur > 0) audioDurMs = dur
                    if (b >= 0 && tot > 0 && dur > 0) exo?.seekTo((dur * b / tot).coerceIn(0L, dur - 1_000))
                    ReadAloud.currentBlock.value = b
                    saveAudioNow()
                }
            }
        })
        val factory = DataSource.Factory { LibrarySource(req.server, "books", req.iid, req.audioSize, audio = true) }
        player.setMediaSource(ProgressiveMediaSource.Factory(factory).createMediaSource(MediaItem.fromUri("homelab://books-audio/${req.iid}")))
        player.prepare()
        job = scope.launch {
            state.loadLocal()
            if (!onPhone) runCatching { state.load() }
            val localMs = state.pos(req.iid)?.optLong("ms") ?: 0L
            val remoteMs = if (onPhone) 0L else runCatching { Repo.audioPlace(req.server, req.iid)?.optLong("ms") ?: 0L }.getOrDefault(0L)
            val savedMs = maxOf(localMs, remoteMs)
            withContext(Dispatchers.Main) {
                if (savedMs > 0) player.seekTo(savedMs)
                player.playWhenReady = true
                followCue()
            }
            val saver = launch { while (isActive) { delay(4_000); withContext(Dispatchers.Main) {
                // pausing saved the place already; sending it again and again would beat a newer place from another device
                if (!ReadAloud.paused.value) saveAudioNow()
                followCue()
            } } }
            val speeder = launch { ReadAloud.speed.collect { v -> withContext(Dispatchers.Main) { player.setPlaybackSpeed(v.coerceIn(0.5f, 3f)) } } }
            val ticker = launch { while (isActive) { withContext(Dispatchers.Main) {
                audioPosMs = player.currentPosition.coerceAtLeast(0)
                val d = player.duration.coerceAtLeast(0); if (d > 0) audioDurMs = d
                ReadAloud.posMs.value = audioPosMs; ReadAloud.durMs.value = d
                updatePlaybackState(!ReadAloud.paused.value)
            }; delay(1_000) } }
            // a copy on this phone uses no network, so no watch relay either
            val watchSync = if (onPhone) null else launch { watchRelay(req.server, req.title) }
            try {
                kotlinx.coroutines.awaitCancellation()
            } finally {
                saveAudioNow()
                saver.cancel(); watchSync?.cancel(); speeder.cancel(); ticker.cancel()
            }
        }
    }

    private fun setPaused(p: Boolean) {
        if (!ReadAloud.listening.value || ReadAloud.paused.value == p) return
        ReadAloud.paused.value = p
        // Audio focus gain, the watch relay and chapter-sleep can all call this from a worker thread.
        runOnMain {
            if (ReadAloud.isAudioFile.value) { saveAudioNow(); exo?.playWhenReady = !p } else if (p) bookTts?.stop()
            updatePlaybackState(playing = !p)
            startForegroundNow(playing = !p)
        }
    }
    private fun togglePause() = setPaused(!ReadAloud.paused.value)

    private fun stopReading() {
        saveAudioNow()   // captures the request before the cleanup below clears it
        runOnMain {
            job?.cancel(); job = null
            bookTts?.shutdown(); bookTts = null
            exo?.release(); exo = null
            ReadAloud.listening.value = false
            ReadAloud.paused.value = false
            ReadAloud.bookKey.value = null
            ReadAloud.currentBlock.value = -1
            ReadAloud.isAudioFile.value = false
            ReadAloud.sleepAtChapterEnd.value = false
            currentTtsRequest = null; currentAudioRequest = null; currentAudioState = null; audioPosMs = 0L; audioDurMs = 0L
            chapterStarts = emptyList(); ttsDurationMs = 0L
            mediaSession?.release(); mediaSession = null
            audioFocus?.let { getSystemService(AudioManager::class.java).abandonAudioFocusRequest(it) }; audioFocus = null
            stopForeground(STOP_FOREGROUND_REMOVE)
            stopSelf()
        }
    }

    override fun onDestroy() {
        saveAudioNow()
        runOnMain {
            job?.cancel()
            bookTts?.shutdown()
            exo?.release()
            mediaSession?.release()
            audioFocus?.let { getSystemService(AudioManager::class.java).abandonAudioFocusRequest(it) }
        }
        super.onDestroy()
    }

    private fun startForegroundNow(playing: Boolean) {
        getSystemService(NotificationManager::class.java)
            .createNotificationChannel(NotificationChannel(CHANNEL, "Reading aloud", NotificationManager.IMPORTANCE_LOW))
        val pause = PendingIntent.getService(this, 1, Intent(this, ReadAloudService::class.java).setAction(ACTION_TOGGLE_PAUSE), PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        val stop = PendingIntent.getService(this, 2, Intent(this, ReadAloudService::class.java).setAction(ACTION_STOP), PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        val n = Notification.Builder(this, CHANNEL).setSmallIcon(R.drawable.ic_stat_homelab)
            .setContentTitle(title)
            .setContentText(if (playing) "Reading aloud…" else "Paused")
            .setContentIntent(PendingIntent.getActivity(this, 3, Intent(this, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE))
            .addAction(0, if (playing) "Pause" else "Resume", pause)
            .addAction(0, "Stop", stop)
            .setStyle(Notification.MediaStyle().setMediaSession(mediaSession?.sessionToken).setShowActionsInCompactView(0, 1))
            .setOngoing(true).build()
        if (Build.VERSION.SDK_INT >= 34) startForeground(NOTIF_ID, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PLAYBACK)
        else startForeground(NOTIF_ID, n)
    }

    companion object {
        const val ACTION_STOP = "dev.homelab.phone.READALOUD_STOP"
        const val ACTION_TOGGLE_PAUSE = "dev.homelab.phone.READALOUD_TOGGLE_PAUSE"
        const val ACTION_SEEK_BLOCK = "dev.homelab.phone.READALOUD_SEEK_BLOCK"
        const val ACTION_SEEK_BY = "dev.homelab.phone.READALOUD_SEEK_BY"
        /** Rough length of one spoken block on the synthetic TTS timeline advertised to controllers. */
        private const val TTS_MS_PER_BLOCK = 8_000L
        private const val CHANNEL = "read_aloud"
        private const val NOTIF_ID = 4201
    }
}
