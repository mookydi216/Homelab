package dev.homelab.phone

import android.Manifest
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaRecorder
import android.os.Build
import android.os.IBinder
import androidx.core.content.ContextCompat
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import org.json.JSONObject
import java.io.File
import java.util.UUID

/** Lessons on this phone that the server does not have completely yet: cache/class/<id>/ with the pieces and lesson.json. */
internal object ClassLessons {
    /** Held while pieces travel: two senders at once would send the same piece and delete it under each other. */
    val lock = Mutex()
    val active: MutableSet<String> = java.util.concurrent.ConcurrentHashMap.newKeySet()

    private fun root(ctx: Context) = File(ctx.cacheDir, "class")
    private fun pieces(dir: File) = dir.listFiles { f -> f.name.endsWith(".pcm") }?.sortedBy { it.name }.orEmpty()

    fun begin(ctx: Context, cid: String, server: String, title: String, subject: String): File {
        active += cid
        return File(root(ctx), cid).apply {
            mkdirs()
            File(this, "lesson.json").writeText(JSONObject().put("server", server).put("title", title).put("subject", subject).toString())
        }
    }

    /** Renamed when complete, so a sender never picks up half a piece. */
    fun write(dir: File, n: Int, b: ByteArray) {
        val name = "%05d".format(java.util.Locale.US, n)
        File(dir, "$name.tmp").apply { writeBytes(b) }.renameTo(File(dir, "$name.pcm"))
    }

    /** True when nothing is left to send. Call with [lock] held. */
    suspend fun send(dir: File, server: String, sent: () -> Unit = {}): Boolean {
        for (f in pieces(dir)) {
            val n = f.name.substringBefore('.').toIntOrNull() ?: continue
            if (runCatching { Repo.classChunk(server, dir.name, n, f.readBytes()) }.isFailure) return false
            f.delete(); sent()
        }
        return true
    }

    /** Sends what is left and asks for the note. Not finished while a piece is missing: the server joins only once. */
    suspend fun finish(dir: File, tries: Int = 1, sent: () -> Unit = {}): Boolean = lock.withLock {
        val o = runCatching { JSONObject(File(dir, "lesson.json").readText()) }.getOrNull() ?: return@withLock false
        val server = o.optString("server")
        for (i in 1..tries) {
            if (send(dir, server, sent)) {
                val done = runCatching { Repo.classFinish(server, dir.name, o.optString("title"), o.optString("subject")) }
                // 400: the pieces were joined already and only the answer got lost.
                if (done.isSuccess || (done.exceptionOrNull() as? Api.HttpError)?.code == 400) { dir.deleteRecursively(); return@withLock true }
            }
            if (i < tries) delay(5_000L * i)
        }
        false
    }

    /** Lessons left from a time without the server. */
    suspend fun finishLeft(ctx: Context) {
        root(ctx).listFiles()?.filter { it.isDirectory && it.name !in active }?.forEach { finish(it) }
    }
}

/**
 * H6 class recorder: a foreground service (microphone) that keeps recording with the screen off. Every 60 s of audio
 * (16 kHz mono PCM) is written to the cache and sent to the server as one piece; on Stop the pieces left are sent and the
 * server joins them, transcribes (gaming PC GPU or server CPU) and writes a note under Classes/ in the notes box.
 * Pieces that fail to upload stay on the phone; they are retried at Stop and whenever the recorder panel opens.
 */
class ClassRecorderService : Service() {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == ACTION_STOP) { stopAndFinish(); return START_NOT_STICKY }
        if (state.recording) return START_NOT_STICKY
        if (ContextCompat.checkSelfPermission(this, Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) { stopSelf(); return START_NOT_STICKY }
        val nm = getSystemService(NotificationManager::class.java)
        nm.createNotificationChannel(NotificationChannel(CH, "Class recorder", NotificationManager.IMPORTANCE_LOW))
        val stop = android.app.PendingIntent.getService(this, 7, Intent(this, ClassRecorderService::class.java).setAction(ACTION_STOP), android.app.PendingIntent.FLAG_IMMUTABLE)
        val n = Notification.Builder(this, CH).setSmallIcon(R.drawable.ic_stat_homelab).setContentTitle("Recording the class")
            .setContentText("Tap Stop when it ends").setOngoing(true).addAction(Notification.Action.Builder(null, "Stop", stop).build()).build()
        if (Build.VERSION.SDK_INT >= 29) startForeground(31, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE) else startForeground(31, n)
        state.server = intent?.getStringExtra("server").orEmpty()
        state.title = intent?.getStringExtra("title").orEmpty(); state.subject = intent?.getStringExtra("subject").orEmpty()
        val cid = UUID.randomUUID().toString().replace("-", "").take(16)
        state.cid = cid
        state.startedAt = System.currentTimeMillis(); state.pieces = 0; state.sent = 0; state.recording = true; state.note = null
        val dir = ClassLessons.begin(this, cid, state.server, state.title, state.subject)
        scope.launch {
            try { capture(cid, dir) } finally {
                ClassLessons.active -= cid
                if (!state.recording) { stopForeground(STOP_FOREGROUND_REMOVE); stopSelf() }      // unless the next lesson already started
            }
        }
        return START_NOT_STICKY
    }

    private suspend fun capture(cid: String, dir: File) {
        val rate = 16_000
        var pieces = 0
        fun sent() { if (state.cid == cid) state.sent++ }
        fun write(b: ByteArray) {
            ClassLessons.write(dir, pieces++, b)
            if (state.cid == cid) state.pieces = pieces
        }
        val heard = runCatching {
            val min = AudioRecord.getMinBufferSize(rate, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT)
            val r = AudioRecord(MediaRecorder.AudioSource.MIC, rate, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT, maxOf(min, 65_536))
            try {
                r.startRecording()
                val buf = ByteArray(32_768)
                val piece = java.io.ByteArrayOutputStream()
                val pieceBytes = rate * 2 * 60
                try {
                    while (state.recording && state.cid == cid) {
                        val n = r.read(buf, 0, buf.size)
                        if (n < 0) error("the microphone stopped ($n)")
                        piece.write(buf, 0, n)
                        if (piece.size() >= pieceBytes) {
                            write(piece.toByteArray()); piece.reset()
                            // Sent beside the recording: the microphone buffer holds 2 s, an upload can take longer.
                            scope.launch { if (ClassLessons.lock.tryLock()) try { ClassLessons.send(dir, state.server, ::sent) } finally { ClassLessons.lock.unlock() } }
                        }
                    }
                } finally { if (piece.size() > 0) write(piece.toByteArray()) }
                runCatching { r.stop() }
            } finally { r.release() }
        }
        if (state.cid == cid) state.recording = false
        val ok = pieces > 0 && ClassLessons.finish(dir, tries = 4, sent = ::sent)
        if (pieces == 0) dir.deleteRecursively()
        if (state.cid == cid) state.note = when {
            ok -> "Sent. The note will appear in Notes > Classes when it is transcribed."
            pieces == 0 && heard.isFailure -> "Could not use the microphone."
            else -> "Saved on the phone; could not reach the server to finish."
        }
    }

    private fun stopAndFinish() { state.recording = false }      // capture() ends, uploads what is left and finishes

    override fun onDestroy() { state.recording = false; super.onDestroy() }

    object state {
        @Volatile var recording = false
        @Volatile var server = ""; @Volatile var cid = ""; @Volatile var title = ""; @Volatile var subject = ""
        @Volatile var startedAt = 0L; @Volatile var pieces = 0; @Volatile var sent = 0
        @Volatile var note: String? = null
    }

    companion object {
        private const val CH = "classrec"
        const val ACTION_STOP = "dev.homelab.phone.CLASS_STOP"
        fun start(ctx: Context, server: String, title: String, subject: String) =
            ContextCompat.startForegroundService(ctx, Intent(ctx, ClassRecorderService::class.java).putExtra("server", server).putExtra("title", title).putExtra("subject", subject))
        fun stop(ctx: Context) = ctx.startService(Intent(ctx, ClassRecorderService::class.java).setAction(ACTION_STOP))
    }
}
