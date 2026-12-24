package dev.homelab

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.ServiceInfo
import android.graphics.drawable.Icon
import android.media.AudioAttributes
import android.media.AudioDeviceInfo
import android.media.AudioFocusRequest
import android.media.AudioManager
import android.media.MediaMetadata
import android.media.MediaPlayer
import android.media.session.MediaSession
import android.media.session.PlaybackState
import android.os.Build
import android.os.IBinder
import android.os.PowerManager
import android.os.StatFs
import android.util.Log
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.withTimeoutOrNull
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.io.IOException
import java.io.RandomAccessFile

/**
 * Audiobooks kept on the watch itself (owner request, 2026-11-11: "make sure i can dowload some
 * audiobooks to the watch"). Three parts, all in this file:
 *
 *  - [Shelf]: what is on the watch (the files, each book's place), kept in the app's own storage.
 *  - [DownloadService]: fetches one file from the server's books folders in pieces, over Wi-Fi it
 *    asks for itself, and picks up where it stopped if the link drops or the watch restarts.
 *  - [Player] + [PlayerService]: plays a downloaded file with nothing else in reach - the phone and
 *    the server can both be off. Sound goes to Bluetooth headphones, or the watch's own speaker.
 *
 * Deliberately the platform's own MediaPlayer/MediaSession, not a media library: it plays mp3, m4a,
 * m4b, ogg, flac and wav, and adds nothing to the size of the app.
 */
data class LocalBook(
    val key: String, val sid: String, val aid: String, val title: String, val ext: String,
    val size: Long, val done: Boolean = false, val posMs: Long = 0, val durMs: Long = 0,
    val at: Long = 0,   // when posMs was set (epoch ms): the newer of the watch's and the server's place wins
) {
    fun toJson(): JSONObject = JSONObject().put("key", key).put("sid", sid).put("aid", aid).put("title", title)
        .put("ext", ext).put("size", size).put("done", done).put("pos", posMs).put("dur", durMs).put("at", at)

    companion object {
        fun fromJson(o: JSONObject) = LocalBook(
            o.optString("key"), o.optString("sid"), o.optString("aid"), o.optString("title"), o.optString("ext"),
            o.optLong("size"), o.optBoolean("done"), o.optLong("pos"), o.optLong("dur"), o.optLong("at"),
        )
    }
}

/** Null means the index could not be read — never treat that as "the user deleted every book". */
internal fun parseBookIndex(raw: String?): List<LocalBook>? =
    runCatching { JSONArray(raw ?: "[]").objects().map(LocalBook::fromJson) }.getOrNull()

/** File names cleanup may touch: saved books plus any download still queued or running. */
internal fun protectedBookFiles(books: List<LocalBook>, activeKeys: Collection<String>): Set<String> {
    val names = books.filter { it.key.isNotBlank() }.flatMap { b ->
        listOf("${b.key}.${b.ext.filter { it.isLetterOrDigit() }.ifBlank { "bin" }}", "${b.key}.part")
    }.toMutableSet()
    activeKeys.forEach { key -> if (key.isNotBlank()) names += "$key.part" }
    return names
}

object Shelf {
    /** A download under way: how much of which book has arrived. */
    data class Fetch(val key: String, val got: Long, val total: Long)

    val books = MutableStateFlow<List<LocalBook>>(emptyList())
    val fetch = MutableStateFlow<Fetch?>(null)
    val waiting = MutableStateFlow<List<String>>(emptyList())
    val error = MutableStateFlow<String?>(null)

    /** Kept free on the watch whatever is downloaded, so the watch itself keeps working. */
    const val RESERVE = 150L * 1024 * 1024

    lateinit var app: Context
        private set

    private val sp get() = app.getSharedPreferences("audiobooks", Context.MODE_PRIVATE)
    val dir: File get() = File(app.filesDir, "audiobooks").apply { mkdirs() }

    fun init(ctx: Context) {
        app = ctx.applicationContext
        // An unreadable index must not read as "empty" — that would make the cleanup below delete every file.
        val saved = parseBookIndex(sp.getString("list", "[]"))
        if (saved == null) {
            error.value = "The audiobook list is unreadable; no downloaded book was touched."
            return
        }
        // a finished book whose file is gone (storage cleared by hand) is not on the watch any more
        books.value = saved.filter { it.key.isNotBlank() && (!it.done || file(it).isFile) }
        // Files for a download that was queued/running when the app restarted are still in use.
        val wanted = protectedBookFiles(books.value, DownloadService.activeKeys())
        runCatching { dir.listFiles()?.filter { it.name !in wanted }?.forEach { it.delete() } }
    }

    fun key(sid: String, aid: String) = sid.filter { it.isLetterOrDigit() }.take(8) + "_" + aid.filter { it.isLetterOrDigit() }
    fun file(b: LocalBook) = File(dir, "${b.key}.${b.ext.filter { it.isLetterOrDigit() }.ifBlank { "bin" }}")
    fun part(b: LocalBook) = File(dir, "${b.key}.part")
    fun got(b: LocalBook): Long = if (b.done) b.size else part(b).length()
    fun find(key: String) = books.value.firstOrNull { it.key == key }
    fun free(): Long = runCatching { StatFs(dir.path).availableBytes }.getOrDefault(0L)

    fun put(b: LocalBook) {
        books.value = books.value.filterNot { it.key == b.key } + b
        save()
    }

    fun setPlace(key: String, posMs: Long, durMs: Long, force: Boolean = false) {
        val b = find(key) ?: return
        if (b.posMs == posMs && b.durMs == durMs && !force) return
        val nb = b.copy(posMs = posMs, durMs = if (durMs > 0) durMs else b.durMs, at = System.currentTimeMillis())
        put(nb)
        PlaceSync.push(nb, force = force || Player.now.value?.playing != true)
    }

    fun remove(key: String) {
        val b = find(key) ?: return
        if (Player.now.value?.key == key) Player.stop(save = false)
        DownloadService.cancel(key)
        books.value = books.value.filterNot { it.key == key }
        save()
        runCatching { file(b).delete() }
        runCatching { part(b).delete() }
    }

    private fun save() {
        sp.edit().putString("list", JSONArray(books.value.map { it.toJson() }).toString()).apply()
    }
}

fun clockLabel(ms: Long): String {
    val s = (ms / 1000).coerceAtLeast(0)
    return if (s >= 3600) "%d:%02d:%02d".format(s / 3600, s % 3600 / 60, s % 60) else "%d:%02d".format(s / 60, s % 60)
}

// ------------------------------------------------------------------------------------ download

class DownloadService : Service() {
    companion object {
        private const val PIECE = 4L * 1024 * 1024   // the server's own maximum (2.15, review D3: was 2 MB = twice the requests)
        private const val NOTE = 8

        @Volatile private var running: Pair<String, Job>? = null
        private val queue = ArrayDeque<String>()

        /** Keys whose .part files must survive a shelf cleanup. */
        fun activeKeys(): Set<String> = synchronized(queue) { queue.toSet() + running?.first.orEmpty() }

        /** Start (or carry on) fetching this book; more than one waits its turn. */
        fun start(ctx: Context, b: LocalBook) {
            if (Shelf.find(b.key) == null) Shelf.put(b)
            Shelf.error.value = null
            runCatching {
                ctx.startForegroundService(Intent(ctx, DownloadService::class.java).putExtra("key", b.key))
            }.onFailure { Shelf.error.value = "Open the app to start a download" }
        }

        /** Stop fetching this book (what has arrived stays, for later). */
        fun cancel(key: String) {
            synchronized(queue) { queue.remove(key) }
            Shelf.waiting.value = synchronized(queue) { queue.toList() }
            running?.takeIf { it.first == key }?.second?.cancel()
        }
    }

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main)
    private var worker: Job? = null

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        getSystemService(NotificationManager::class.java)
            .createNotificationChannel(NotificationChannel("download", "Audiobook downloads", NotificationManager.IMPORTANCE_LOW))
        val n = note("Audiobook", "Starting…", 0)
        if (Build.VERSION.SDK_INT >= 34) startForeground(NOTE, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC) else startForeground(NOTE, n)
        intent?.getStringExtra("key")?.let { key ->
            synchronized(queue) { if (key !in queue && running?.first != key) queue.addLast(key) }
            Shelf.waiting.value = synchronized(queue) { queue.toList() }
        }
        if (worker?.isActive != true) worker = scope.launch { drain() }
        return START_NOT_STICKY
    }

    override fun onDestroy() {
        scope.cancel()
        running = null
        Shelf.fetch.value = null
        super.onDestroy()
    }

    private suspend fun drain() {
        while (true) {
            val key = synchronized(queue) { queue.removeFirstOrNull() } ?: break
            Shelf.waiting.value = synchronized(queue) { queue.toList() }
            val b = Shelf.find(key) ?: continue
            if (b.done) continue
            val job = scope.launch {
                try {
                    fetch(b)
                } catch (e: CancellationException) {
                    throw e
                } catch (e: Exception) {
                    Shelf.error.value = "${b.title}: ${e.message ?: "download failed"}"
                }
            }
            running = key to job
            job.join()
            running = null
            Shelf.fetch.value = null
        }
        stopForeground(STOP_FOREGROUND_REMOVE)
        stopSelf()
    }

    private suspend fun fetch(b: LocalBook) {
        val s = Repo.server(b.sid) ?: throw IOException("its server is not paired with this watch any more")
        val part = Shelf.part(b)
        var got = part.length().coerceAtMost(b.size)
        val need = b.size - got
        if (Shelf.free() - need < Shelf.RESERVE) {
            throw IOException("not enough room - it needs ${sizeLabel(need)}, the watch has ${sizeLabel(Shelf.free())} free")
        }
        Shelf.fetch.value = Shelf.Fetch(b.key, got, b.size)
        notify(b, got)
        val wake = getSystemService(PowerManager::class.java).newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "homelab:audiobook")
        wake.acquire(4 * 3600_000L)
        try {
            // The watch's usual link is the phone's Bluetooth: far too slow here. Ask for Wi-Fi and keep it.
            Net.withWifi(this) { net ->
                withContext(Dispatchers.IO) {
                    val home = Repo.api.lanOn(s, net)
                    if (!home && s.url.isBlank()) throw IOException("this Wi-Fi is not the server's, and ${s.name} has no tunnel")
                    val base = if (home) s.lanUrl else s.url
                    RandomAccessFile(part, "rw").use { f ->
                        f.seek(got)
                        var fails = 0
                        var shown = got
                        while (got < b.size) {
                            coroutineContext.ensureActive()
                            val want = minOf(PIECE, b.size - got)
                            val piece = try {
                                Repo.api.sendRaw(s, base, net, "GET", "/v1/audiobooks/${b.aid}/read?offset=$got&length=$want", ByteArray(0), 60_000)
                            } catch (e: Api.HttpError) {
                                throw e      // the server said no (gone, or the tunnel rule for audio): trying again changes nothing
                            } catch (e: IOException) {
                                if (++fails > 5) throw IOException("the connection kept dropping - tap it to carry on")
                                delay(2_000L * fails)
                                continue
                            }
                            // A short/long piece used to be written contiguously, making a full-length file
                            // with missing bytes: the exact failure the watch reported as "damaged".
                            if (!AudioFileCheck.chunkOk(got, want, b.size, piece.size)) {
                                if (++fails > 5) throw IOException("the server sent a short piece - tap it to carry on")
                                delay(2_000L * fails)
                                continue
                            }
                            fails = 0
                            f.write(piece)
                            got += piece.size
                            Shelf.fetch.value = Shelf.Fetch(b.key, got, b.size)
                            if (got - shown >= b.size / 20) {
                                shown = got
                                notify(b, got)
                            }
                        }
                    }
                }
            } ?: throw IOException("Wi-Fi did not come up - an audiobook needs Wi-Fi")
            val file = Shelf.file(b)
            AudioFileCheck.verify(part, b.ext, b.size)?.let { problem ->
                part.delete()                 // never keep a full-looking but unplayable copy
                file.delete()
                throw IOException("the download didn't check out ($problem) - tap it to get it again")
            }
            file.delete()
            if (!part.renameTo(file)) throw IOException("could not finish saving the file")
            Shelf.put((Shelf.find(b.key) ?: b).copy(done = true))
        } finally {
            if (wake.isHeld) wake.release()
        }
    }

    private fun notify(b: LocalBook, got: Long) {
        val percent = if (b.size > 0) (got * 100 / b.size).toInt() else 0
        getSystemService(NotificationManager::class.java).notify(NOTE, note(b.title, "$percent% of ${sizeLabel(b.size)}", percent))
    }

    private fun note(title: String, text: String, percent: Int): Notification =
        Notification.Builder(this, "download")
            .setSmallIcon(R.drawable.ic_stat_homelab)
            .setContentTitle("⬇ $title")
            .setContentText(text)
            .setProgress(100, percent, false)
            .setOnlyAlertOnce(true)
            .setOngoing(true)
            .setContentIntent(PendingIntent.getActivity(this, 3, Intent(this, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE))
            .build()
}

// ------------------------------------------------------------------------------------ playback

/** The one audiobook playing on the watch. Everything here runs on the main thread. */
object Player {
    data class Now(val key: String, val title: String, val playing: Boolean, val posMs: Long, val durMs: Long, val ready: Boolean)

    val now = MutableStateFlow<Now?>(null)

    /** True in the gap between MediaPlayer.start() and the playing state being published, so the
     * watch's game sounds cannot sneak in just as an audiobook begins. */
    @Volatile
    var starting = false
        private set

    /** Speed and sleep timer (owner pick 2, watch 2.10). Speed is kept between books. */
    val speed = MutableStateFlow(1f)
    val sleepAt = MutableStateFlow(0L)
    private var sleepJob: Job? = null
    private fun applySpeed() {
        val p = mp ?: return
        if (now.value?.playing == true) runCatching { p.playbackParams = p.playbackParams.setSpeed(speed.value) }
    }
    fun setSpeed(v: Float) {
        speed.value = v.coerceIn(0.5f, 3f)
        runCatching { Shelf.app.getSharedPreferences("audiobooks", Context.MODE_PRIVATE).edit().putFloat("speed", speed.value).apply() }
        applySpeed()
    }
    fun setSleep(minutes: Int) {
        sleepJob?.cancel()
        if (minutes <= 0) { sleepAt.value = 0L; return }
        sleepAt.value = System.currentTimeMillis() + minutes * 60_000L
        sleepJob = scope.launch { delay(minutes * 60_000L); sleepAt.value = 0L; pause() }
    }

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main)
    private var mp: MediaPlayer? = null
    private var session: MediaSession? = null
    private var focus: AudioFocusRequest? = null
    private var ticker: Job? = null
    private var opening: Job? = null
    private var resumeOnGain = false
    private var noisyOn = false

    private val app get() = Shelf.app
    private val am get() = app.getSystemService(AudioManager::class.java)

    private val focusListener = AudioManager.OnAudioFocusChangeListener { change ->
        when (change) {
            AudioManager.AUDIOFOCUS_LOSS -> {
                resumeOnGain = false
                pause()
            }
            AudioManager.AUDIOFOCUS_LOSS_TRANSIENT, AudioManager.AUDIOFOCUS_LOSS_TRANSIENT_CAN_DUCK ->
                if (now.value?.playing == true) {      // a call, a notification read aloud: wait, then carry on
                    pause()
                    resumeOnGain = true
                }
            AudioManager.AUDIOFOCUS_GAIN -> if (resumeOnGain) {
                resumeOnGain = false
                resume()
            }
        }
    }

    /** Headphones pulled out or switched off: never carry on out loud from the watch's speaker. */
    private val noisy = object : BroadcastReceiver() {
        override fun onReceive(context: Context?, intent: Intent?) {
            pause()
        }
    }

    fun play(ctx: Context, b: LocalBook, fromStart: Boolean = false) {
        if (now.value?.key == b.key && !fromStart) {
            if (now.value?.playing != true) resume()
            return
        }
        // the phone (or another watch) may have listened further: take the server's place when it is newer (3 s at most)
        opening?.cancel()   // another book tapped meanwhile: only the last one plays
        opening = scope.launch {
            val srv = if (fromStart) null else withTimeoutOrNull(3_000) { runCatching { PlaceSync.fetch(b) }.getOrNull() }
            ensureActive()
            val use = if (srv != null && srv.second > b.at && srv.first > 0) b.copy(posMs = srv.first, at = srv.second).also { Shelf.put(it) } else b
            playNow(ctx, use, fromStart)
        }
    }

    private fun playNow(ctx: Context, b: LocalBook, fromStart: Boolean) {
        stop()
        val f = Shelf.file(b)
        if (!b.done || !f.isFile) {
            Shelf.error.value = "${b.title} is not fully on the watch yet"
            return
        }
        // A stale index entry (or an old copy from before the length check) must not reach MediaPlayer.
        AudioFileCheck.verify(f, b.ext, b.size)?.let { problem ->
            Log.w("Audiobooks", "Local copy rejected for ${b.key}: $problem")
            f.delete()
            Shelf.part(b).delete()
            Shelf.put(b.copy(done = false, posMs = 0, durMs = 0))
            Shelf.error.value = "${BookName.clean(b.title).take(40)}: $problem. Tap it to download it again."
            return
        }
        Shelf.error.value = null
        val p = MediaPlayer()
        mp = p
        try {
            p.setAudioAttributes(AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_MEDIA).setContentType(AudioAttributes.CONTENT_TYPE_SPEECH).build())
            p.setWakeMode(app, PowerManager.PARTIAL_WAKE_LOCK)
            p.setDataSource(f.path)
            p.setOnPreparedListener { ready ->
                if (mp !== ready) return@setOnPreparedListener
                val dur = ready.duration.toLong().coerceAtLeast(0)
                // a few seconds back, so the sentence you stopped in makes sense again
                val start = if (fromStart || dur <= 0) 0L else (b.posMs - 4_000).coerceIn(0, (dur - 5_000).coerceAtLeast(0))
                if (start > 0) ready.seekTo(start.toInt())
                now.value = Now(b.key, BookName.clean(b.title), false, start, dur, true)
                session?.setMetadata(MediaMetadata.Builder().putString(MediaMetadata.METADATA_KEY_TITLE, BookName.clean(b.title))
                    .putLong(MediaMetadata.METADATA_KEY_DURATION, dur).build())
                resume()
            }
            p.setOnCompletionListener { done ->
                if (mp !== done) return@setOnCompletionListener
                Shelf.setPlace(b.key, 0, now.value?.durMs ?: 0, force = true)      // finished: next time from the start
                stop(save = false)
            }
            p.setOnErrorListener { _, what, extra ->
                // Short and clear - the long title used to push the reason off the round screen.
                // Keep the raw MediaPlayer codes in logcat: "damaged" used to hide unsupported codecs too.
                Log.w("Audiobooks", "MediaPlayer error for ${b.key}: what=$what extra=$extra")
                Shelf.error.value = "Can't play ${BookName.clean(b.title).take(40)}: " +
                    (if (what == 1 && extra in listOf(-1004, -1007, Int.MIN_VALUE)) "the file is damaged or incomplete. Tap it to download it again."
                     else if (what == 1 && extra == -1010) "this format isn't supported on the watch."
                     else "playback failed ($what/$extra).")
                if (what == 1 && extra in listOf(-1004, -1007, Int.MIN_VALUE)) {
                    f.delete()
                    Shelf.part(b).delete()
                    Shelf.put(b.copy(done = false, posMs = 0, durMs = 0))
                }
                stop(save = false)
                true
            }
            now.value = Now(b.key, BookName.clean(b.title), false, b.posMs, b.durMs, false)
            session = MediaSession(app, "homelab-audiobook").apply {
                setCallback(object : MediaSession.Callback() {
                    override fun onPlay() = resume()
                    override fun onPause() = pause()
                    override fun onStop() = stop()
                    override fun onSeekTo(pos: Long) = seekTo(pos)
                    override fun onFastForward() = seekBy(30_000)
                    override fun onRewind() = seekBy(-30_000)
                    override fun onSkipToNext() = seekBy(30_000)         // the earbuds' next / previous buttons
                    override fun onSkipToPrevious() = seekBy(-30_000)
                })
                isActive = true
            }
            publish()
            p.prepareAsync()
        } catch (e: Exception) {
            Shelf.error.value = "This watch can't open ${b.title}: ${e.message ?: e.javaClass.simpleName}"
            stop(save = false)
            return
        }
        runCatching { ctx.startForegroundService(Intent(ctx, PlayerService::class.java)) }
            .onFailure {
                Shelf.error.value = "Open the app to start playing"
                stop(save = false)
            }
    }

    fun toggle() {
        if (now.value?.playing == true) pause() else resume()
    }

    fun resume() {
        val p = mp ?: return
        val n = now.value ?: return
        if (!n.ready || n.playing) return
        val request = focus ?: AudioFocusRequest.Builder(AudioManager.AUDIOFOCUS_GAIN)
            .setAudioAttributes(AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_MEDIA).setContentType(AudioAttributes.CONTENT_TYPE_SPEECH).build())
            .setOnAudioFocusChangeListener(focusListener)
            .build().also { focus = it }
        if (am.requestAudioFocus(request) != AudioManager.AUDIOFOCUS_REQUEST_GRANTED) {
            Shelf.error.value = "Something else is using the sound right now"
            return
        }
        starting = true
        if (runCatching { p.start() }.isFailure) {
            starting = false
            return
        }
        // Publish "playing" immediately, before any other setup can delay the state change.
        now.value = n.copy(playing = true)
        starting = false
        if (speed.value == 1f) speed.value = runCatching { Shelf.app.getSharedPreferences("audiobooks", Context.MODE_PRIVATE).getFloat("speed", 1f) }.getOrDefault(1f)
        if (speed.value != 1f) runCatching { p.playbackParams = p.playbackParams.setSpeed(speed.value) }
        resumeOnGain = false
        if (!noisyOn) {
            val filter = IntentFilter(AudioManager.ACTION_AUDIO_BECOMING_NOISY)
            if (Build.VERSION.SDK_INT >= 33) app.registerReceiver(noisy, filter, Context.RECEIVER_NOT_EXPORTED) else app.registerReceiver(noisy, filter)
            noisyOn = true
        }
        publish()
        ticker?.cancel()
        ticker = scope.launch {
            var ticks = 0
            while (true) {
                delay(1_000)
                val cur = now.value ?: break
                val pos = runCatching { p.currentPosition.toLong() }.getOrNull() ?: break
                now.value = cur.copy(posMs = pos)
                if (++ticks % 15 == 0) { Shelf.setPlace(cur.key, pos, cur.durMs); publish() }   // survives a flat battery mid-chapter, and tells the system where we are
            }
        }
    }

    fun pause() {
        val p = mp ?: return
        val n = now.value ?: return
        resumeOnGain = false
        if (!n.playing) return
        ticker?.cancel()
        runCatching { p.pause() }
        val pos = runCatching { p.currentPosition.toLong() }.getOrDefault(n.posMs)
        now.value = n.copy(playing = false, posMs = pos)
        Shelf.setPlace(n.key, pos, n.durMs)
        publish()
    }

    fun seekBy(deltaMs: Long) {
        val n = now.value ?: return
        seekTo(n.posMs + deltaMs)
    }

    fun seekTo(posMs: Long) {
        val p = mp ?: return
        val n = now.value ?: return
        if (!n.ready) return
        val to = posMs.coerceIn(0, (n.durMs - 1_000).coerceAtLeast(0))
        runCatching { p.seekTo(to.toInt()) }
        now.value = n.copy(posMs = to)
        Shelf.setPlace(n.key, to, n.durMs)
        publish()
    }

    fun stop(save: Boolean = true) {
        starting = false
        ticker?.cancel()
        ticker = null
        val n = now.value
        val p = mp
        mp = null
        if (p != null) {
            if (save && n != null && n.ready) {
                val pos = runCatching { p.currentPosition.toLong() }.getOrDefault(n.posMs)
                Shelf.setPlace(n.key, pos, n.durMs)
            }
            runCatching { p.release() }
        }
        if (noisyOn) {
            runCatching { app.unregisterReceiver(noisy) }
            noisyOn = false
        }
        focus?.let { runCatching { am.abandonAudioFocusRequest(it) } }
        focus = null
        resumeOnGain = false
        session?.let {
            runCatching {
                it.isActive = false
                it.release()
            }
        }
        session = null
        now.value = null
    }

    fun sessionToken(): MediaSession.Token? = session?.sessionToken

    /** Tell the system (watch media controls, headphone buttons) where playback stands. */
    private fun publish() {
        val n = now.value ?: return
        session?.setPlaybackState(
            PlaybackState.Builder()
                .setActions(
                    PlaybackState.ACTION_PLAY or PlaybackState.ACTION_PAUSE or PlaybackState.ACTION_PLAY_PAUSE or
                        PlaybackState.ACTION_STOP or PlaybackState.ACTION_SEEK_TO or PlaybackState.ACTION_FAST_FORWARD or
                        PlaybackState.ACTION_REWIND or PlaybackState.ACTION_SKIP_TO_NEXT or PlaybackState.ACTION_SKIP_TO_PREVIOUS,
                )
                .setState(if (n.playing) PlaybackState.STATE_PLAYING else PlaybackState.STATE_PAUSED, n.posMs, if (n.playing) 1f else 0f)
                .build(),
        )
    }

    /** "headphones", "speaker" or "none": where the sound would come out right now. */
    fun output(): String {
        val types = runCatching { am.getDevices(AudioManager.GET_DEVICES_OUTPUTS).map { it.type } }.getOrDefault(emptyList())
        val ears = setOf(
            AudioDeviceInfo.TYPE_BLUETOOTH_A2DP, AudioDeviceInfo.TYPE_BLE_HEADSET, AudioDeviceInfo.TYPE_BLE_SPEAKER,
            AudioDeviceInfo.TYPE_HEARING_AID, AudioDeviceInfo.TYPE_WIRED_HEADPHONES, AudioDeviceInfo.TYPE_WIRED_HEADSET,
            AudioDeviceInfo.TYPE_USB_HEADSET,
        )
        return when {
            types.any { it in ears } -> "headphones"
            AudioDeviceInfo.TYPE_BUILTIN_SPEAKER in types -> "speaker"
            else -> "none"
        }
    }

    /** Media volume, 0..100, after moving it one step up (+1), down (-1) or not at all (0). */
    fun volume(step: Int = 0): Int {
        if (step != 0) {
            runCatching { am.adjustStreamVolume(AudioManager.STREAM_MUSIC, if (step > 0) AudioManager.ADJUST_RAISE else AudioManager.ADJUST_LOWER, 0) }
        }
        val max = am.getStreamMaxVolume(AudioManager.STREAM_MUSIC).coerceAtLeast(1)
        return am.getStreamVolume(AudioManager.STREAM_MUSIC) * 100 / max
    }
}

/** Keeps the watch from putting the app to sleep while a book plays, and shows the media controls. */
class PlayerService : Service() {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main)
    private var watching = false

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        getSystemService(NotificationManager::class.java)
            .createNotificationChannel(NotificationChannel("playing", "Audiobook playing", NotificationManager.IMPORTANCE_LOW))
        if (Build.VERSION.SDK_INT >= 34) startForeground(NOTE, note(), ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PLAYBACK)
        else startForeground(NOTE, note())
        when (intent?.action) {
            "toggle" -> Player.toggle()
            "back" -> Player.seekBy(-30_000)
            "forward" -> Player.seekBy(30_000)
            "stop" -> Player.stop()
        }
        if (Player.now.value == null) {
            stopForeground(STOP_FOREGROUND_REMOVE)
            stopSelf()
            return START_NOT_STICKY
        }
        if (!watching) {
            watching = true
            scope.launch {
                // Position-only changes used to be filtered out: refresh the notification roughly
                // with the 15 s MediaSession publish cadence so its progress stays useful.
                Player.now.map { n -> n?.let { Triple(it.key, it.playing, it.ready) to it.posMs / 15_000L } }.distinctUntilChanged().collect { state ->
                    if (state == null) {
                        stopForeground(STOP_FOREGROUND_REMOVE)
                        stopSelf()
                    } else {
                        getSystemService(NotificationManager::class.java).notify(NOTE, note())
                    }
                }
            }
        }
        return START_NOT_STICKY
    }

    override fun onDestroy() {
        scope.cancel()
        super.onDestroy()
    }

    /** The app swiped away while paused: let go. While playing, carry on - that is the whole point. */
    override fun onTaskRemoved(rootIntent: Intent?) {
        if (Player.now.value?.playing != true) Player.stop()
        super.onTaskRemoved(rootIntent)
    }

    private fun action(icon: Int, label: String, name: String, code: Int): Notification.Action =
        Notification.Action.Builder(
            Icon.createWithResource(this, icon), label,
            PendingIntent.getService(this, code, Intent(this, PlayerService::class.java).setAction(name), PendingIntent.FLAG_IMMUTABLE),
        ).build()

    private fun note(): Notification {
        val n = Player.now.value
        val style = Notification.MediaStyle().setShowActionsInCompactView(0, 1, 2)
        Player.sessionToken()?.let { style.setMediaSession(it) }
        return Notification.Builder(this, "playing")
            .setSmallIcon(R.drawable.ic_stat_homelab)
            .setContentTitle(n?.title ?: "Audiobook")
            .setContentText(if (n?.playing == true) "Playing" else "Paused")
            .setOngoing(n?.playing == true)
            .setOnlyAlertOnce(true)
            .setVisibility(Notification.VISIBILITY_PUBLIC)
            .setContentIntent(PendingIntent.getActivity(this, 4, Intent(this, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE))
            .addAction(action(android.R.drawable.ic_media_rew, "Back 30 s", "back", 11))
            .addAction(
                if (n?.playing == true) action(android.R.drawable.ic_media_pause, "Pause", "toggle", 12)
                else action(android.R.drawable.ic_media_play, "Play", "toggle", 12),
            )
            .addAction(action(android.R.drawable.ic_media_ff, "Forward 30 s", "forward", 13))
            .setStyle(style)
            .build()
    }

    private companion object {
        const val NOTE = 9
    }
}

/** The listening place on the server (owner, 2026-11-16: "resume e-books I was listening to that were stored on the
 * watch"): the same place the phone's player uses, so either device picks up where the other stopped. */
/** A completion (force) pushes immediately even if the last place was sent a second ago. */
internal fun shouldPushPlace(now: Long, last: Long?, force: Boolean): Boolean =
    force || now - (last ?: 0L) >= 30_000L

object PlaceSync {
    private val io = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val lastPush = java.util.concurrent.ConcurrentHashMap<String, Long>()   // main thread and IO

    /** Places only travel over Wi-Fi (owner request, 2026-11-20). Mobile data is left alone. */
    fun canPush(): Boolean = runCatching { Net.onWifi(Repo.app) }.getOrDefault(false)

    /** (ms, at) from the server, or null. */
    suspend fun fetch(b: LocalBook): Pair<Long, Long>? {
        val r = Repo.audioPlace(b.sid, b.aid) ?: return null
        return if (r.has("ms")) r.optLong("ms") to r.optLong("at") else null
    }

    /** Send the place - at most every 30 s while playing; at once on pause, stop or the end. Off Wi-Fi: skipped. */
    fun push(b: LocalBook, force: Boolean = false) {
        if (!canPush()) return
        val now = System.currentTimeMillis()
        if (!shouldPushPlace(now, lastPush[b.key], force)) return
        lastPush[b.key] = now
        io.launch { runCatching { Repo.audioPlaceSave(b.sid, b.aid, b.posMs, b.durMs, b.at) } }
    }

    /**
     * Catch up every audiobook stored on the watch in one small request per server. A book that was finished
     * while the watch was offline still shares its last place; older reports never wind a book back on the server.
     * Returns how many places were sent, for the "Sync places" chip.
     */
    suspend fun pushAll(): Int = withContext(Dispatchers.IO) {
        if (!canPush()) return@withContext 0
        val groups = HashMap<String, JSONArray>()
        val books = HashMap<String, MutableList<LocalBook>>()
        Shelf.books.value.filter { it.posMs > 0 && it.aid.isNotBlank() && it.sid.isNotBlank() }.forEach { b ->
            val row = JSONObject().put("aid", b.aid).put("ms", b.posMs).put("dur", b.durMs)
                .put("at", if (b.at > 0) b.at else System.currentTimeMillis())
            groups.getOrPut(b.sid) { JSONArray() }.put(row)
            books.getOrPut(b.sid) { mutableListOf() } += b
        }
        var sent = 0
        groups.forEach { (sid, items) ->
            runCatching { Repo.audioPlacesSave(sid, items) }.onSuccess {
                sent += items.length()
                books[sid]?.forEach { b -> lastPush[b.key] = System.currentTimeMillis() }
            }
        }
        sent
    }
}
