package dev.homelab.phone

import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.pm.PackageInstaller
import android.net.Uri
import android.os.Build
import android.provider.Settings
import android.util.Base64
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import java.io.File
import java.security.MessageDigest

/**
 * App updates from your own server (no store): the agent keeps the newest APK in its apps/ folder,
 * this checks its version, downloads it in chunks over the encrypted channel, checks the SHA-256 and
 * hands it to Android's package installer. Android 12+ installs later updates without asking once
 * this app has installed one itself; before that (or on older Android) you tap Install once.
 */
object Updater {
    /** Cached installed version code: `getPackageInfo` is a main-thread system call, and the update path
     *  used to repeat it on every sync (UPD-01). */
    @Volatile private var installedCodeCache: Long? = null

    /** Which app the server should send: the phone app, or one of the small separate installs. */
    private val APP: String get() = when (Repo.app.packageName) {
        "dev.homelab.books" -> "books"
        "dev.homelab.claude" -> "claude"
        "dev.homelab.notes" -> "notes"
        "dev.homelab.gallery" -> "gallery"
        "dev.homelab.localai" -> "localai"
        "dev.homelab.music" -> "music"
        "dev.homelab.video" -> "video"
        else -> "phone"
    }
    private const val CHUNK = 512 * 1024
    private const val EVERY_MS = 60 * 60 * 1000L
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val lock = Mutex()

    /** A one-line status for Settings ("Up to date", "Downloading 40 %", …). */
    val status = MutableStateFlow<String?>(null)

    /** A newer version the server offers — (versionCode, versionName, serverId) — or null. Drives the
     *  "Update available" banner; a notification goes out once per new version. */
    val available = MutableStateFlow<Triple<Long, String, String>?>(null)

    /** Every sync carries the versions the server offers ("upd"), so a newly published update shows
     *  up at once. Installs it straight away when automatic updates are on and we're on Wi-Fi. */
    fun onServerVersions(ctx: Context, s: Server, upd: org.json.JSONObject?) {
        if (upd?.optJSONArray(APP) == null) return
        // Off the caller's thread (main during sync): reading the installed code is a system call, and the
        // offered/found decision does prefs + notification work that does not belong on the polling thread.
        scope.launch {
            val offeredNow = offered(upd, APP, installedCode(ctx))
            if (offeredNow == null) { available.value = null; return@launch }
            found(ctx, s, offeredNow.first, offeredNow.second)
        }
    }

    /** The (versionCode, versionName) the server offers for [app] when it is newer than [installed]. */
    fun offered(upd: org.json.JSONObject?, app: String, installed: Long): Pair<Long, String>? {
        val v = upd?.optJSONArray(app) ?: return null
        val code = v.optLong(0)
        return if (code > installed) code to v.optString(1) else null
    }

    /** Just look (no download): used when an app opens, so the banner is right even without a sync. */
    fun peek(ctx: Context, s: Server) {
        scope.launch { runCatching { check(ctx, s, install = false) } }
    }

    /** May an automatic update download now? Any network, unless the owner chose Wi-Fi only. */
    fun netOk(ctx: Context) = !Repo.prefs.updateWifiOnly || Net.onWifi(ctx)

    /** The version an automatic install was last started for in this run (so every sync doesn't start another). */
    @Volatile private var autoTried = 0L

    private fun found(ctx: Context, s: Server, code: Long, name: String, installing: Boolean = false) {
        available.value = Triple(code, name, s.id)
        if (installing) return
        // 2026-12-17: the install no longer waits for the one sync that first saw the version - an update first seen
        // off Wi-Fi (or while the install failed) used to sit until the 6-hourly check.
        if (Repo.prefs.autoUpdate && netOk(ctx) && autoTried != code) {
            autoTried = code
            scope.launch { runCatching { check(ctx, s, install = true) }.onFailure { autoTried = 0L } }
            return
        }
        val sp = ctx.getSharedPreferences("updater", Context.MODE_PRIVATE)
        if (sp.getLong("announced", 0) >= code) return
        sp.edit().putLong("announced", code).apply()
        notifyAvailable(ctx, name)
    }

    private fun notifyAvailable(ctx: Context, name: String) {
        val nm = ctx.getSystemService(NotificationManager::class.java)
        nm.createNotificationChannel(NotificationChannel("updates", "App updates", NotificationManager.IMPORTANCE_DEFAULT))
        val open = ctx.packageManager.getLaunchIntentForPackage(ctx.packageName) ?: return
        val pi = PendingIntent.getActivity(ctx, 8, open, PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
        nm.notify(7002, android.app.Notification.Builder(ctx, "updates").setSmallIcon(android.R.drawable.stat_sys_download)
            .setContentTitle("Update available: version $name").setContentText("Open the app and tap Update")
            .setContentIntent(pi).setAutoCancel(true).build())
    }

    fun installedCode(ctx: Context): Long {
        installedCodeCache?.let { return it }
        val info = ctx.packageManager.getPackageInfo(ctx.packageName, 0)
        val code = if (Build.VERSION.SDK_INT >= 28) info.longVersionCode else @Suppress("DEPRECATION") info.versionCode.toLong()
        installedCodeCache = code
        return code
    }

    fun mayInstall(ctx: Context) = Build.VERSION.SDK_INT < 26 || ctx.packageManager.canRequestPackageInstalls()

    fun allowIntent(ctx: Context) = Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, Uri.parse("package:${ctx.packageName}"))
        .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)

    /** From the background sync: at most once an hour, if automatic updates are on. */
    fun maybeCheck(ctx: Context, s: Server) {
        // UPD-01: called from syncOnce on Main; Wi-Fi / prefs / package checks all belong off Main.
        scope.launch {
            val prefs = Repo.prefs
            if (!prefs.autoUpdate || !netOk(ctx)) return@launch
            if (System.currentTimeMillis() - prefs.lastUpdateCheck < EVERY_MS) return@launch
            prefs.lastUpdateCheck = System.currentTimeMillis()
            runCatching { check(ctx, s, install = true) }
        }
    }

    /** "Update" tapped: runs in the app-wide scope, so leaving the screen (or the banner
     *  scrolling away) no longer cancels the download ("coroutine scope left the composition"). */
    fun installNow(ctx: Context, s: Server) {
        val app = ctx.applicationContext
        status.value = "Downloading…"
        scope.launch {
            status.value = runCatching { check(app, s, install = true) }.getOrElse { it.message ?: "Failed" }
        }
    }

    /** Returns a human summary. With [install], downloads and installs a newer version. */
    suspend fun check(ctx: Context, s: Server, install: Boolean): String = lock.withLock {
        val latest = Repo.api.call(s, "GET", "/v1/app/latest?app=$APP")
            ?: return "No answer from ${s.name}".also { status.value = it }
        val code = latest.optLong("version_code")
        // 2026-11-22: never try to install another app's update (an old Gallery build asked for "phone" and got
        // INSTALL_FAILED_INVALID_APK "package dev.homelab.gallery inconsistent with dev.homelab.phone")
        val pkg = latest.optString("package")
        if (pkg.isNotBlank() && pkg != ctx.packageName) {
            available.value = null
            return "The server offered $pkg instead of this app - update it from the main Homelab app › Get apps".also { status.value = it }
        }
        if (!latest.optBoolean("has_apk") || code <= installedCode(ctx)) {
            return "Up to date".also { status.value = it }
        }
        val name = latest.optString("version_name")
        found(ctx, s, code, name, installing = install)
        if (!install) return "Version $name is available".also { status.value = it }
        val file = download(s, APP, latest, "update-$code.apk", name) ?: return "Download damaged — try again".also { status.value = it }
        install(ctx, file)
        "Installing $name…".also { status.value = it }
    }

    /** Downloads the APK the server offers for [app] in chunks, checks its SHA-256; null = damaged. */
    private suspend fun download(s: Server, app: String, latest: org.json.JSONObject, fileName: String, name: String): File? {
        val size = latest.optLong("size")
        val file = File(Repo.app.cacheDir, fileName)
        if (file.exists() && file.length() == size) return file
        file.delete()
        val part = File(Repo.app.cacheDir, "update.part").apply { delete() }
        var off = 0L
        part.outputStream().use { out ->
            while (off < size) {
                status.value = "Downloading $name… ${off * 100 / size.coerceAtLeast(1)} %"
                val r = Repo.api.call(s, "GET", "/v1/app/download?app=$app&offset=$off&length=$CHUNK&fmt=b64", readTimeoutMs = 120_000)
                val bytes = Base64.decode(r?.optString("data").orEmpty(), Base64.DEFAULT)
                if (bytes.isEmpty()) throw java.io.IOException("download stopped at $off bytes")
                out.write(bytes); off += bytes.size
            }
        }
        val sha = MessageDigest.getInstance("SHA-256").digest(part.readBytes()).joinToString("") { "%02x".format(it) }
        if (sha != latest.optString("sha256")) { part.delete(); return null }
        part.renameTo(file)
        return file
    }

    /** The version of another Homelab app on this phone (versionCode, versionName), or null when it isn't installed. */
    fun installedApp(ctx: Context, pkg: String): Pair<Long, String>? = runCatching {
        val i = ctx.packageManager.getPackageInfo(pkg, 0)
        (if (Build.VERSION.SDK_INT >= 28) i.longVersionCode else @Suppress("DEPRECATION") i.versionCode.toLong()) to (i.versionName ?: "")
    }.getOrNull()

    /** "Get apps": download another Homelab app (books, claude, notes, phone) from the server and install it. */
    suspend fun getApp(ctx: Context, s: Server, app: String, pkg: String): String = lock.withLock {
        val latest = Repo.api.call(s, "GET", "/v1/app/latest?app=$app") ?: return "No answer from ${s.name}".also { status.value = it }
        if (!latest.optBoolean("has_apk")) return "The server has no $app app yet".also { status.value = it }
        val name = latest.optString("version_name")
        val file = download(s, app, latest, "get-$app-${latest.optLong("version_code")}.apk", name)
            ?: return "Download damaged — try again".also { status.value = it }
        install(ctx, file, pkg)
        "Installing $name…".also { status.value = it }
    }

    private fun install(ctx: Context, apk: File, pkg: String = ctx.packageName) {
        val installer = ctx.packageManager.packageInstaller
        val params = PackageInstaller.SessionParams(PackageInstaller.SessionParams.MODE_FULL_INSTALL).apply {
            setAppPackageName(pkg)
            if (Build.VERSION.SDK_INT >= 31) setRequireUserAction(PackageInstaller.SessionParams.USER_ACTION_NOT_REQUIRED)
        }
        val id = installer.createSession(params)
        installer.openSession(id).use { session ->
            session.openWrite("app.apk", 0, apk.length()).use { out ->
                apk.inputStream().use { it.copyTo(out) }
                session.fsync(out)
            }
            val flags = PendingIntent.FLAG_UPDATE_CURRENT or (if (Build.VERSION.SDK_INT >= 31) PendingIntent.FLAG_MUTABLE else 0)
            val done = PendingIntent.getBroadcast(ctx, id, Intent(ctx, UpdateReceiver::class.java), flags)
            session.commit(done.intentSender)
        }
    }

    internal fun notifyConfirm(ctx: Context, confirm: Intent) {
        val nm = ctx.getSystemService(NotificationManager::class.java)
        nm.createNotificationChannel(NotificationChannel("updates", "App updates", NotificationManager.IMPORTANCE_DEFAULT))
        val pi = PendingIntent.getActivity(ctx, 7, confirm.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
        nm.notify(7001, android.app.Notification.Builder(ctx, "updates").setSmallIcon(android.R.drawable.stat_sys_download_done)
            .setContentTitle("Homelab update ready").setContentText("Tap to install the new version")
            .setContentIntent(pi).setAutoCancel(true).build())
    }
}

/** The package installer's answer: asks you to confirm when Android requires it, else reports. */
class UpdateReceiver : BroadcastReceiver() {
    override fun onReceive(ctx: Context, intent: Intent) {
        when (intent.getIntExtra(PackageInstaller.EXTRA_STATUS, PackageInstaller.STATUS_FAILURE)) {
            PackageInstaller.STATUS_PENDING_USER_ACTION -> {
                @Suppress("DEPRECATION") val confirm = intent.getParcelableExtra<Intent>(Intent.EXTRA_INTENT) ?: return
                if (Repo.foreground) runCatching { ctx.startActivity(confirm.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) }
                    .onFailure { Updater.notifyConfirm(ctx, confirm) }
                else Updater.notifyConfirm(ctx, confirm)
                Updater.status.value = "Waiting for you to confirm the install"
            }
            PackageInstaller.STATUS_SUCCESS -> Updater.status.value = "Updated"
            else -> Updater.status.value = "Install failed: " +
                (intent.getStringExtra(PackageInstaller.EXTRA_STATUS_MESSAGE) ?: "unknown reason")
        }
    }
}
