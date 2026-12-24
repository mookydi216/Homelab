package dev.homelab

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
    private const val APP = "watch"
    private const val CHUNK = 512 * 1024
    private const val EVERY_MS = 6 * 60 * 60 * 1000L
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
        val (code, name) = offered(upd, APP, installedCode(ctx)) ?: run { available.value = null; return }
        found(ctx, s, code, name)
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

    private fun found(ctx: Context, s: Server, code: Long, name: String, installing: Boolean = false) {
        available.value = Triple(code, name, s.id)
        val sp = ctx.getSharedPreferences("updater", Context.MODE_PRIVATE)
        if (sp.getLong("announced", 0) >= code) return
        sp.edit().putLong("announced", code).apply()
        if (installing) return
        if (Repo.prefs.autoUpdate && Net.onWifi(ctx)) scope.launch { runCatching { check(ctx, s, install = true) } }
        else notifyAvailable(ctx, name)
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
        val info = ctx.packageManager.getPackageInfo(ctx.packageName, 0)
        return if (Build.VERSION.SDK_INT >= 28) info.longVersionCode else @Suppress("DEPRECATION") info.versionCode.toLong()
    }

    fun mayInstall(ctx: Context) = Build.VERSION.SDK_INT < 26 || ctx.packageManager.canRequestPackageInstalls()

    fun allowIntent(ctx: Context) = Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, Uri.parse("package:${ctx.packageName}"))
        .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)

    /** From the background sync: at most every few hours, on Wi-Fi, if automatic updates are on. */
    fun maybeCheck(ctx: Context, s: Server) {
        val prefs = Repo.prefs
        if (!prefs.autoUpdate || !Net.onWifi(ctx)) return
        if (System.currentTimeMillis() - prefs.lastUpdateCheck < EVERY_MS) return
        prefs.lastUpdateCheck = System.currentTimeMillis()
        scope.launch { runCatching { check(ctx, s, install = true) } }
    }

    /** Returns a human summary. With [install], downloads and installs a newer version. */
    suspend fun check(ctx: Context, s: Server, install: Boolean): String = lock.withLock {
        val latest = Repo.api.call(s, "GET", "/v1/app/latest?app=$APP")
            ?: return "No answer from ${s.name}".also { status.value = it }
        val code = latest.optLong("version_code")
        if (!latest.optBoolean("has_apk") || code <= installedCode(ctx)) {
            return "Up to date".also { status.value = it }
        }
        val name = latest.optString("version_name")
        found(ctx, s, code, name, installing = install)
        if (!install) return "Version $name is available".also { status.value = it }
        val file = File(ctx.cacheDir, "update-$code.apk")
        if (!download(ctx, s, APP, latest, file)) return "Download damaged — try again".also { status.value = it }
        install(ctx, file)
        "Installing $name…".also { status.value = it }
    }

    /** Download another Homelab-family app the server offers (e.g. "clawatch") and install it. */
    suspend fun getApp(ctx: Context, s: Server, app: String, pkg: String): String = lock.withLock {
        val latest = Repo.api.call(s, "GET", "/v1/app/latest?app=$app") ?: return "No answer from ${s.name}".also { status.value = it }
        if (!latest.optBoolean("has_apk")) return "The server has no $app app yet".also { status.value = it }
        val name = latest.optString("version_name")
        val file = File(ctx.cacheDir, "get-$app-${latest.optLong("version_code")}.apk")
        if (!download(ctx, s, app, latest, file)) return "Download damaged — try again".also { status.value = it }
        install(ctx, file, pkg)
        "Installing $name…".also { status.value = it }
    }

    /** Fetches one offered APK in chunks into [file], unless it is there already. False = the SHA-256 did not match. */
    private suspend fun download(ctx: Context, s: Server, app: String, latest: org.json.JSONObject, file: File): Boolean {
        val size = latest.optLong("size")
        if (file.exists() && file.length() == size) return true
        // older versions are never used again; they only filled the cache
        val family = file.name.substringBeforeLast('-') + "-"
        ctx.cacheDir.listFiles()?.filter { it.name.startsWith(family) && it.name.endsWith(".apk") }?.forEach { it.delete() }
        val part = File(ctx.cacheDir, "update.part").apply { delete() }
        val sha = MessageDigest.getInstance("SHA-256")
        var off = 0L
        part.outputStream().use { out ->
            while (off < size) {
                status.value = "Downloading ${latest.optString("version_name")}… ${off * 100 / size.coerceAtLeast(1)} %"
                val r = Repo.api.call(s, "GET", "/v1/app/download?app=$app&offset=$off&length=$CHUNK&fmt=b64", readTimeoutMs = 120_000)
                val bytes = Base64.decode(r?.optString("data").orEmpty(), Base64.DEFAULT)
                if (bytes.isEmpty()) throw java.io.IOException("download stopped at $off bytes")
                out.write(bytes); sha.update(bytes); off += bytes.size
            }
        }
        if (sha.digest().joinToString("") { "%02x".format(it) } != latest.optString("sha256")) { part.delete(); return false }
        return part.renameTo(file)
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
