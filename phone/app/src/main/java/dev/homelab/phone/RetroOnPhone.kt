package dev.homelab.phone

import android.content.ContentValues
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.os.Environment
import android.provider.MediaStore
import androidx.core.content.FileProvider
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.io.File

/**
 * Retro games kept on this phone (2026-12-17, owner: "download retro games I have to my phone for offline playing").
 *
 * The app has no emulator of its own: the game goes to Downloads/Homelab Retro/<system>/<rom>, the folder emulator
 * apps (RetroArch, Lemuroid, ...) can scan, and "Open in emulator" hands it to whichever one the owner picks.
 * Downloads only work on the home Wi-Fi / Tailscale (the server refuses ROMs through the tunnel), in 2 MB pieces.
 */
object RetroOnPhone {
    private const val FOLDER = "Homelab Retro"
    private const val CHUNK = 2 * 1024 * 1024

    private fun relDir(system: String) = "${Environment.DIRECTORY_DOWNLOADS}/$FOLDER/$system/"

    /** Android 10+: the shared Downloads folder through MediaStore. Older: the app's own external folder. */
    fun find(ctx: Context, system: String, name: String): Uri? {
        if (Build.VERSION.SDK_INT >= 29) {
            ctx.contentResolver.query(MediaStore.Downloads.EXTERNAL_CONTENT_URI, arrayOf(MediaStore.Downloads._ID),
                "${MediaStore.Downloads.RELATIVE_PATH}=? AND ${MediaStore.Downloads.DISPLAY_NAME}=? AND ${MediaStore.Downloads.IS_PENDING}=0",
                arrayOf(relDir(system), name), null)?.use { c ->
                if (c.moveToFirst()) return Uri.withAppendedPath(MediaStore.Downloads.EXTERNAL_CONTENT_URI, c.getLong(0).toString())
            }
            return null
        }
        val f = legacyFile(ctx, system, name)
        return if (f.isFile) Uri.fromFile(f) else null
    }

    private fun legacyFile(ctx: Context, system: String, name: String) =
        File(ctx.getExternalFilesDir(Environment.DIRECTORY_DOWNLOADS), "$FOLDER/$system/$name")

    suspend fun download(ctx: Context, id: String, system: String, rom: String, size: Long, onProgress: (Float) -> Unit): Uri =
        withContext(Dispatchers.IO) {
            val name = rom.substringAfterLast('/')
            val resolver = ctx.contentResolver
            val uri: Uri
            val out = if (Build.VERSION.SDK_INT >= 29) {
                val values = ContentValues().apply {
                    put(MediaStore.Downloads.DISPLAY_NAME, name)
                    put(MediaStore.Downloads.RELATIVE_PATH, relDir(system))
                    put(MediaStore.Downloads.MIME_TYPE, "application/octet-stream")
                    put(MediaStore.Downloads.IS_PENDING, 1)
                }
                uri = resolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values) ?: error("Couldn't create the file")
                resolver.openOutputStream(uri) ?: error("Couldn't write the file")
            } else {
                val f = legacyFile(ctx, system, name).also { it.parentFile?.mkdirs() }
                uri = Uri.fromFile(f)
                f.outputStream()
            }
            var offset = 0L
            try {
                out.use { o ->
                    while (true) {
                        val piece = Repo.retroRomChunk(id, system, rom, offset, CHUNK) ?: error("The server didn't answer")
                        if (piece.isEmpty()) break
                        o.write(piece)
                        offset += piece.size
                        if (size > 0) withContext(Dispatchers.Main) { onProgress((offset.toFloat() / size).coerceAtMost(1f)) }
                        if (piece.size < CHUNK) break
                    }
                }
            } catch (e: Exception) {
                runCatching { if (Build.VERSION.SDK_INT >= 29) resolver.delete(uri, null, null) else File(uri.path!!).delete() }
                throw e
            }
            if (Build.VERSION.SDK_INT >= 29) resolver.update(uri, ContentValues().apply { put(MediaStore.Downloads.IS_PENDING, 0) }, null, null)
            uri
        }

    fun open(ctx: Context, uri: Uri) {
        val shared = if (uri.scheme == "file") {
            // older Android: copy into the cache folder the FileProvider shares ("open/"), like other opened files
            val src = File(uri.path!!)
            val dst = File(ctx.cacheDir, "open/${src.name}").also { it.parentFile?.mkdirs(); src.copyTo(it, overwrite = true) }
            FileProvider.getUriForFile(ctx, ctx.packageName + ".files", dst)
        } else uri
        val view = Intent(Intent.ACTION_VIEW).setDataAndType(shared, "application/octet-stream")
            .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_ACTIVITY_NEW_TASK)
        runCatching { ctx.startActivity(Intent.createChooser(view, "Open with").addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) }
            .onFailure { android.widget.Toast.makeText(ctx, "Install an emulator app (RetroArch or Lemuroid) first", android.widget.Toast.LENGTH_LONG).show() }
    }

    fun remove(ctx: Context, uri: Uri) {
        runCatching { if (uri.scheme == "file") File(uri.path!!).delete() else ctx.contentResolver.delete(uri, null, null) }
    }
}
