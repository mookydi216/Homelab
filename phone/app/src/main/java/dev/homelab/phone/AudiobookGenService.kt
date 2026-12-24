package dev.homelab.phone

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Intent
import android.content.pm.ServiceInfo
import android.net.Uri
import android.os.Build
import android.os.IBinder
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.launch

/** "Generate audio book" (owner request, 2026-11-10: "or by clicking generate audio book"): renders
 * the whole book to one real audio file in the background, so closing the Reader screen (or the
 * whole app) doesn't lose a job that can run many minutes for a long book - the same reasoning
 * `ReadAloudService` already applies to live reading, just for a one-shot render instead of an
 * ongoing playback session. */
object AudiobookGen {
    data class Progress(val done: Int, val total: Int, val title: String)
    val progress = MutableStateFlow<Progress?>(null)
    val error = MutableStateFlow<String?>(null)
    var pending: GenRequest? = null

    fun start(ctx: android.content.Context, server: String, iid: String, title: String, folder: String, blocks: List<SpokenBlock>, prefs: VoicePrefs) {
        error.value = null
        pending = GenRequest(server, iid, title, folder, blocks, prefs)
        val i = Intent(ctx, AudiobookGenService::class.java)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) ctx.startForegroundService(i) else ctx.startService(i)
    }

    fun cancel(ctx: android.content.Context) = ctx.startService(Intent(ctx, AudiobookGenService::class.java).setAction(AudiobookGenService.ACTION_CANCEL))
}

data class GenRequest(val server: String, val iid: String, val title: String, val folder: String, val blocks: List<SpokenBlock>, val prefs: VoicePrefs)

class AudiobookGenService : Service() {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
    private var job: Job? = null

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == ACTION_CANCEL) { finish(null); return START_NOT_STICKY }
        val req = AudiobookGen.pending
        if (req == null) {   // restarted by Android after the app was closed: the request is gone
            if (job == null) stopSelf()
            return START_NOT_STICKY
        }
        AudiobookGen.pending = null
        startForegroundNow(req.title, 0, req.blocks.size)
        val previous = job?.also { it.cancel() }
        job = scope.launch {
            previous?.join()   // both write the same file
            val tts = BookTts(applicationContext)
            try {
                if (!tts.init()) { finish("Couldn't start the text-to-speech engine"); return@launch }
                val result = runCatching {
                    AudiobookGenerator.generate(applicationContext, tts, req.blocks, req.prefs) { done, total ->
                        AudiobookGen.progress.value = AudiobookGen.Progress(done, total, req.title)
                        startForegroundNow(req.title, done, total)
                    }
                }.getOrNull()
                ensureActive()   // cancelled (or replaced by another book): that is not an error to show
                if (result == null) { finish("Couldn't generate any audio for this book"); return@launch }
                val ext = result.file.name.substringAfterLast('.', "wav")
                val name = "${req.title}.$ext"
                runCatching {
                    Repo.libraryUpload(applicationContext, req.server, "books", Uri.fromFile(result.file), name, result.file.length(), req.folder) { }
                }.onFailure { ensureActive(); finish(it.message ?: "Could not upload the generated audio"); return@launch }
                AudiobookCues.save(applicationContext, req.server, req.iid, result.cues)
                finish(null)
            } finally {
                tts.shutdown()
                AudiobookGenerator.outFile(applicationContext).delete()
            }
        }
        return START_STICKY
    }

    private fun finish(err: String?) {
        AudiobookGen.progress.value = null
        AudiobookGen.error.value = err
        job?.cancel(); job = null
        stopForeground(STOP_FOREGROUND_REMOVE)
        stopSelf()
    }

    override fun onDestroy() {
        job?.cancel()
        super.onDestroy()
    }

    private fun startForegroundNow(title: String, done: Int, total: Int) {
        getSystemService(NotificationManager::class.java)
            .createNotificationChannel(NotificationChannel(CHANNEL, "Generating audiobooks", NotificationManager.IMPORTANCE_LOW))
        val cancel = PendingIntent.getService(this, 1, Intent(this, AudiobookGenService::class.java).setAction(ACTION_CANCEL), PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        val n = Notification.Builder(this, CHANNEL).setSmallIcon(R.drawable.ic_stat_homelab)
            .setContentTitle("Generating audiobook: $title")
            .setContentText(if (total > 0) "$done / $total" else "Starting…")
            .setProgress(total.coerceAtLeast(1), done, total <= 0)
            .addAction(0, "Cancel", cancel)
            .setOngoing(true).build()
        if (Build.VERSION.SDK_INT >= 34) startForeground(NOTIF_ID, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC)
        else startForeground(NOTIF_ID, n)
    }

    companion object {
        const val ACTION_CANCEL = "dev.homelab.phone.AUDIOBOOKGEN_CANCEL"
        private const val CHANNEL = "audiobook_gen"
        private const val NOTIF_ID = 4202
    }
}
