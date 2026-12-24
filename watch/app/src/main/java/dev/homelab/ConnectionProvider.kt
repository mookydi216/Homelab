package dev.homelab

import android.content.ContentProvider
import android.content.ContentValues
import android.content.pm.PackageManager
import android.database.Cursor
import android.database.MatrixCursor
import android.net.Uri
import android.os.Binder
import android.os.Process

/**
 * Lets the Claude Watch app run on THIS app's server connection (one pairing, one tunnel address, one place that
 * reconnects). Only an app signed with the same key as Homelab may ask; anyone else gets a SecurityException.
 */
class ConnectionProvider : ContentProvider() {
    override fun onCreate() = true

    override fun query(uri: Uri, projection: Array<out String>?, selection: String?, selectionArgs: Array<out String>?, sortOrder: String?): Cursor? {
        val ctx = context ?: return null
        if (ctx.packageManager.checkSignatures(Binder.getCallingUid(), Process.myUid()) != PackageManager.SIGNATURE_MATCH) {
            throw SecurityException("only apps signed with the Homelab key may use its connection")
        }
        val prefs = Prefs(ctx)
        val out = MatrixCursor(arrayOf("id", "name", "token", "url", "lan", "device"))
        prefs.servers.forEach { s -> out.addRow(arrayOf(s.id, s.name, s.token, s.url, s.lanUrl, prefs.deviceId)) }
        return out
    }

    override fun getType(uri: Uri): String? = null
    override fun insert(uri: Uri, values: ContentValues?): Uri? = null
    override fun delete(uri: Uri, selection: String?, selectionArgs: Array<out String>?) = 0
    override fun update(uri: Uri, values: ContentValues?, selection: String?, selectionArgs: Array<out String>?) = 0
}
