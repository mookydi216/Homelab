package dev.homelab.phone

import android.app.AlarmManager
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.provider.CallLog
import android.provider.ContactsContract
import android.provider.Telephony
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.io.File

/*
 * 3.91 (2026-12-20, owner's picks 14, 15 and 9): a searchable copy of texts and calls on the server, the server's own copy of the
 * contacts (the same people on every phone, no Google needed), and the phone's next alarm so the lamps' sunrise ends when it rings.
 */
object PhoneCopy {
    val TEXTS = arrayOf(android.Manifest.permission.READ_SMS, android.Manifest.permission.READ_CALL_LOG)
    val PEOPLE = arrayOf(android.Manifest.permission.READ_CONTACTS)

    /** Only what is newer than what the server has (it says where it got to), in pieces of 2000. */
    suspend fun texts(ctx: Context, id: String): String = withContext(Dispatchers.IO) {
        val marks = (Repo.callAny(id, "GET", "/v1/phone-backup") as? JSONObject)?.optJSONObject("marks") ?: JSONObject()
        val sms = send(ctx, id, "sms", Telephony.Sms.CONTENT_URI, arrayOf(Telephony.Sms.ADDRESS, Telephony.Sms.DATE, Telephony.Sms.TYPE, Telephony.Sms.BODY), marks.optLong("sms")) { c ->
            JSONObject().put("num", c.getString(0).orEmpty()).put("at", c.getLong(1)).put("out", c.getInt(2) == Telephony.Sms.MESSAGE_TYPE_SENT).put("body", c.getString(3).orEmpty())
        }
        val calls = send(ctx, id, "calls", CallLog.Calls.CONTENT_URI, arrayOf(CallLog.Calls.NUMBER, CallLog.Calls.DATE, CallLog.Calls.TYPE, CallLog.Calls.DURATION), marks.optLong("call")) { c ->
            JSONObject().put("num", c.getString(0).orEmpty()).put("at", c.getLong(1)).put("kind", c.getInt(2)).put("secs", c.getLong(3))
        }
        PhoneCopyPrefs.mark(ctx, "texts")
        if (sms + calls == 0) "Nothing new since the last copy." else "$sms messages and $calls calls copied."
    }

    /** Sends the rows after [since], oldest first, 2000 at a time (the server takes no more at once). Returns how many were new there.
     *  Not with "LIMIT" in the sort order: Android 11 and newer refuse that for the call list. */
    private suspend fun send(ctx: Context, id: String, what: String, from: android.net.Uri, columns: Array<String>, since: Long, row: (android.database.Cursor) -> JSONObject): Int {
        var new = 0
        suspend fun post(rows: JSONArray) {
            new += (Repo.callAny(id, "POST", "/v1/phone-backup", JSONObject().put(what, rows), 120_000) as? JSONObject)?.optInt(what) ?: 0
        }
        val date = columns[1]
        ctx.contentResolver.query(from, columns, "$date > ?", arrayOf("$since"), "$date ASC")?.use { c ->
            var rows = JSONArray()
            while (c.moveToNext()) {
                rows.put(row(c))
                if (rows.length() == 2000) { post(rows); rows = JSONArray() }
            }
            if (rows.length() > 0) post(rows)
        }
        return new
    }

    /** Every contact as a vCard, in one go: the server can then tell who was removed from this phone. */
    suspend fun people(ctx: Context, id: String): String = withContext(Dispatchers.IO) {
        val nums = HashMap<String, MutableList<String>>()
        ctx.contentResolver.query(ContactsContract.CommonDataKinds.Phone.CONTENT_URI, arrayOf(ContactsContract.CommonDataKinds.Phone.LOOKUP_KEY, ContactsContract.CommonDataKinds.Phone.NUMBER), null, null, null)?.use { c ->
            while (c.moveToNext()) nums.getOrPut(c.getString(0) ?: continue) { mutableListOf() }.add(c.getString(1).orEmpty())
        }
        val cards = JSONArray()
        var whole = true   // false when some were left out: the server would mark those as gone from this phone
        ctx.contentResolver.query(ContactsContract.Contacts.CONTENT_URI, arrayOf(ContactsContract.Contacts.LOOKUP_KEY, ContactsContract.Contacts.DISPLAY_NAME_PRIMARY), null, null, null)?.use { c ->
            while (c.moveToNext()) {
                if (cards.length() == 5000) { whole = false; break }
                val key = c.getString(0) ?: continue
                val card = runCatching {
                    ctx.contentResolver.openAssetFileDescriptor(android.net.Uri.withAppendedPath(ContactsContract.Contacts.CONTENT_VCARD_URI, android.net.Uri.encode(key)), "r")
                        ?.use { it.createInputStream().readBytes().toString(Charsets.UTF_8) }
                }.getOrNull().orEmpty()
                cards.put(JSONObject().put("uid", key).put("name", c.getString(1).orEmpty()).put("nums", JSONArray(nums[key].orEmpty().distinct())).put("card", card.take(200_000)))
            }
        }
        val r = Repo.callAny(id, "POST", "/v1/contacts", JSONObject().put("cards", cards).put("whole", whole), 180_000) as? JSONObject
        PhoneCopyPrefs.mark(ctx, "people")
        "${cards.length()} people copied" + (r?.optInt("new")?.takeIf { it > 0 }?.let { ", $it new" } ?: "") + (r?.optInt("gone")?.takeIf { it > 0 }?.let { ", $it no longer on this phone" } ?: "") + "."
    }

    /** vCards from the server into this phone's contacts app (it asks before adding anyone). */
    suspend fun addCards(ctx: Context, id: String, path: String): String? {
        val text = (Repo.callAny(id, "GET", path, timeout = 120_000) as? JSONObject)?.optString("text").orEmpty()
        if (text.isBlank()) return "This phone already has everybody."
        val f = withContext(Dispatchers.IO) { File(ctx.cacheDir, "open").apply { mkdirs() }.let { File(it, "contacts.vcf") }.apply { writeText(text) } }
        val uri = androidx.core.content.FileProvider.getUriForFile(ctx, ctx.packageName + ".files", f)
        return runCatching {
            ctx.startActivity(Intent(Intent.ACTION_VIEW).setDataAndType(uri, "text/x-vcard").addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_ACTIVITY_NEW_TASK)); null
        }.getOrElse { "No contacts app here opens .vcf files." }
    }

    /** The next alarm set in the clock app goes to every server this phone manages, when it changed. */
    suspend fun sendAlarm(ctx: Context) {
        val at = (ctx.getSystemService(Context.ALARM_SERVICE) as AlarmManager).nextAlarmClock?.triggerTime ?: 0L
        val sp = ctx.getSharedPreferences("phonecopy", Context.MODE_PRIVATE)
        for (s in Repo.servers.value) {
            if (sp.getLong("alarm:" + s.id, -1L) == at) continue
            runCatching { Repo.callAny(s.id, "POST", "/v1/sunrise/alarm", JSONObject().put("at", at)) }.onSuccess { sp.edit().putLong("alarm:" + s.id, at).apply() }
        }
    }
}

object PhoneCopyPrefs {
    fun mark(ctx: Context, what: String) = ctx.getSharedPreferences("phonecopy", Context.MODE_PRIVATE).edit().putLong(what, System.currentTimeMillis()).apply()
}

/** The clock app's alarm changed (Android lets this one message reach apps that are not running). */
class NextAlarmReceiver : BroadcastReceiver() {
    override fun onReceive(ctx: Context, intent: Intent) {
        if (intent.action != AlarmManager.ACTION_NEXT_ALARM_CLOCK_CHANGED) return
        val done = goAsync()
        kotlinx.coroutines.CoroutineScope(Dispatchers.IO).launch { runCatching { PhoneCopy.sendAlarm(ctx.applicationContext) }; done.finish() }
    }
}

