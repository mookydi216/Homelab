package dev.homelab.phone

import android.content.Context
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.ui.unit.dp
import androidx.compose.runtime.getValue
import androidx.compose.runtime.setValue
import kotlinx.coroutines.launch
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.security.SecureRandom
import javax.crypto.Cipher
import javax.crypto.SecretKeyFactory
import javax.crypto.spec.GCMParameterSpec
import javax.crypto.spec.PBEKeySpec
import javax.crypto.spec.SecretKeySpec

/**
 * 2026-12-09 (owner pick 27, "new-phone restore"): one file holds this app's settings, paired servers (with their
 * tokens), the downloads list and reading/watching places kept on the phone, so a new phone is set up in a minute.
 *
 * Values sealed with this phone's Keystore key ([SecureStore]) cannot be opened on another phone, so they are opened
 * here and the whole file is encrypted with a passphrase instead (PBKDF2-SHA256, 210 000 rounds -> AES-256-GCM). On the
 * new phone they are sealed again with its own key. The downloads list comes along: the files themselves do not, and
 * the storage check-up (OfflineMedia.checkUp) queues them again by itself.
 *
 * File: "HLMOVE1" | salt(16) | iv(12) | ciphertext+tag of JSON {v, made, prefs: {file: {key: {t, v, sealed?}}}, files: {name: text}}
 */
object PhoneMove {
    private val MAGIC = "HLMOVE1".toByteArray()
    private const val ROUNDS = 210_000
    /** The fingerprint lock is tied to the old phone's hardware: carried over, it could never be opened. */
    private const val NOT_MOVED = "bio_lock"

    private fun key(pass: CharArray, salt: ByteArray): SecretKeySpec {
        val f = SecretKeyFactory.getInstance("PBKDF2WithHmacSHA256")
        return SecretKeySpec(f.generateSecret(PBEKeySpec(pass, salt, ROUNDS, 256)).encoded, "AES")
    }

    internal fun encrypt(plain: ByteArray, pass: CharArray): ByteArray {
        val salt = ByteArray(16).also { SecureRandom().nextBytes(it) }
        val iv = ByteArray(12).also { SecureRandom().nextBytes(it) }
        val c = Cipher.getInstance("AES/GCM/NoPadding").apply { init(Cipher.ENCRYPT_MODE, key(pass, salt), GCMParameterSpec(128, iv)) }
        return MAGIC + salt + iv + c.doFinal(plain)
    }

    internal fun decrypt(blob: ByteArray, pass: CharArray): ByteArray {
        require(blob.size > MAGIC.size + 28 && blob.copyOfRange(0, MAGIC.size).contentEquals(MAGIC)) { "This is not a Homelab move file." }
        val salt = blob.copyOfRange(MAGIC.size, MAGIC.size + 16)
        val iv = blob.copyOfRange(MAGIC.size + 16, MAGIC.size + 28)
        val c = Cipher.getInstance("AES/GCM/NoPadding").apply { init(Cipher.DECRYPT_MODE, key(pass, salt), GCMParameterSpec(128, iv)) }
        return try { c.doFinal(blob.copyOfRange(MAGIC.size + 28, blob.size)) }
        catch (e: javax.crypto.AEADBadTagException) { throw IllegalArgumentException("Wrong passphrase (or the file is damaged).") }
    }

    private fun prefNames(ctx: Context): List<String> =
        File(ctx.applicationInfo.dataDir, "shared_prefs").listFiles { f -> f.name.endsWith(".xml") }.orEmpty()
            .map { it.name.removeSuffix(".xml") }
            .filter { !it.startsWith("androidx.work") && !it.startsWith("WebView") && !it.contains("firebase", true) && it != NOT_MOVED }

    /** Everything to carry, as JSON (sealed values opened). */
    fun collect(ctx: Context): JSONObject {
        val prefs = JSONObject()
        for (name in prefNames(ctx)) {
            val o = JSONObject()
            for ((k, v) in ctx.getSharedPreferences(name, Context.MODE_PRIVATE).all) {
                val e = when (v) {
                    is String -> if (SecureStore.isSealed(v)) {
                        val open = runCatching { SecureStore.open(v) }.getOrNull() ?: continue
                        JSONObject().put("t", "s").put("v", open).put("sealed", true)
                    } else JSONObject().put("t", "s").put("v", v)
                    is Int -> JSONObject().put("t", "i").put("v", v)
                    is Long -> JSONObject().put("t", "l").put("v", v)
                    is Float -> JSONObject().put("t", "f").put("v", v.toDouble())
                    is Boolean -> JSONObject().put("t", "b").put("v", v)
                    is Set<*> -> JSONObject().put("t", "ss").put("v", JSONArray(v.map { it.toString() }))
                    else -> continue
                }
                o.put(k, e)
            }
            prefs.put(name, o)
        }
        val files = JSONObject()
        val idx = File(OfflineMedia.dir(ctx), "index.json")
        if (idx.isFile) files.put("offline/index.json", idx.readText())
        return JSONObject().put("v", 1).put("made", System.currentTimeMillis()).put("model", android.os.Build.MODEL)
            .put("prefs", prefs).put("files", files)
    }

    fun export(ctx: Context, out: android.net.Uri, pass: CharArray): String {
        OfflineMedia.flush(ctx)
        val j = collect(ctx)
        val blob = encrypt(j.toString().toByteArray(), pass)
        ctx.contentResolver.openOutputStream(out)?.use { it.write(blob) } ?: error("Could not write the file.")
        val n = j.optJSONObject("prefs")?.length() ?: 0
        val servers = Prefs(ctx).servers.size
        return "Saved: $servers server(s), $n settings groups" + (if (j.optJSONObject("files")?.has("offline/index.json") == true) " and the downloads list." else ".") +
            " Keep the file and the passphrase safe: together they open your servers."
    }

    /** Write everything back. The caller restarts the app afterwards. */
    fun restore(ctx: Context, input: android.net.Uri, pass: CharArray): String {
        val blob = ctx.contentResolver.openInputStream(input)?.use { it.readBytes() } ?: error("Could not read the file.")
        val j = JSONObject(String(decrypt(blob, pass)))
        val prefs = j.optJSONObject("prefs") ?: JSONObject()
        for (name in prefs.keys()) {
            if (name == NOT_MOVED) continue   // files made by older versions have it
            val o = prefs.getJSONObject(name)
            val ed = ctx.getSharedPreferences(name, Context.MODE_PRIVATE).edit().clear()
            for (k in o.keys()) {
                val e = o.getJSONObject(k)
                when (e.optString("t")) {
                    "s" -> ed.putString(k, if (e.optBoolean("sealed")) SecureStore.seal(e.optString("v")) else e.optString("v"))
                    "i" -> ed.putInt(k, e.optInt("v"))
                    "l" -> ed.putLong(k, e.optLong("v"))
                    "f" -> ed.putFloat(k, e.optDouble("v").toFloat())
                    "b" -> ed.putBoolean(k, e.optBoolean("v"))
                    "ss" -> ed.putStringSet(k, e.optJSONArray("v").strings().toSet())
                }
            }
            ed.commit()
        }
        val files = j.optJSONObject("files") ?: JSONObject()
        files.optString("offline/index.json").takeIf { it.isNotBlank() }?.let { File(OfflineMedia.dir(ctx), "index.json").writeText(it) }
        val made = java.text.DateFormat.getDateTimeInstance().format(java.util.Date(j.optLong("made")))
        return "Restored from ${j.optString("model").ifBlank { "the other phone" }} ($made). The app restarts now; downloads come back by themselves."
    }

    /** Start the app again so every part reads the restored settings. */
    fun restart(ctx: Context) {
        val i = ctx.packageManager.getLaunchIntentForPackage(ctx.packageName) ?: return
        ctx.startActivity(android.content.Intent.makeRestartActivityTask(i.component))
        Runtime.getRuntime().exit(0)
    }
}

/** Settings › Move to a new phone (2026-12-09, idea 27). */
@androidx.compose.runtime.Composable
fun PhoneMoveSection() {
    val ctx = androidx.compose.ui.platform.LocalContext.current
    var pass by androidx.compose.runtime.remember { androidx.compose.runtime.mutableStateOf("") }
    var msg by androidx.compose.runtime.remember { androidx.compose.runtime.mutableStateOf<String?>(null) }
    var busy by androidx.compose.runtime.remember { androidx.compose.runtime.mutableStateOf(false) }
    var restartAsk by androidx.compose.runtime.remember { androidx.compose.runtime.mutableStateOf(false) }
    val scope = androidx.compose.runtime.rememberCoroutineScope()
    fun run(block: () -> String) {
        busy = true; msg = "Working…"
        scope.launch {
            msg = kotlinx.coroutines.withContext(kotlinx.coroutines.Dispatchers.IO) { runCatching(block).getOrElse { it.message ?: "Something went wrong." } }
            busy = false
        }
    }
    val saveTo = androidx.activity.compose.rememberLauncherForActivityResult(
        androidx.activity.result.contract.ActivityResultContracts.CreateDocument("application/octet-stream")) { uri ->
        if (uri != null) run { PhoneMove.export(ctx, uri, pass.toCharArray()) }
    }
    val openFrom = androidx.activity.compose.rememberLauncherForActivityResult(
        androidx.activity.result.contract.ActivityResultContracts.OpenDocument()) { uri ->
        if (uri != null) run { PhoneMove.restore(ctx, uri, pass.toCharArray()).also { restartAsk = true } }
    }
    SectionTitle("Move to a new phone")
    androidx.compose.material3.Text("One file with your servers, settings, downloads list and places, locked with a passphrase. " +
        "On the new phone: install Homelab, open Settings, type the same passphrase and tap Restore. Use the file on one phone only.",
        style = androidx.compose.material3.MaterialTheme.typography.bodySmall, color = ThemeState.palette.mute)
    androidx.compose.material3.OutlinedTextField(pass, { pass = it }, singleLine = true, label = { androidx.compose.material3.Text("Passphrase (8+ characters)") },
        visualTransformation = androidx.compose.ui.text.input.PasswordVisualTransformation(),
        modifier = androidx.compose.ui.Modifier.fillMaxWidth())
    androidx.compose.foundation.layout.Row(horizontalArrangement = androidx.compose.foundation.layout.Arrangement.spacedBy(8.dp)) {
        HlButton("Save to a file", small = true, enabled = pass.length >= 8 && !busy) {
            saveTo.launch("homelab-" + java.text.SimpleDateFormat("yyyy-MM-dd", java.util.Locale.ROOT).format(java.util.Date()) + ".hlmove")
        }
        HlButton("Restore from a file", small = true, enabled = pass.length >= 8 && !busy) { openFrom.launch(arrayOf("*/*")) }
    }
    msg?.let { androidx.compose.material3.Text(it, style = androidx.compose.material3.MaterialTheme.typography.bodySmall, color = ThemeState.palette.acc) }
    if (restartAsk && !busy && msg?.startsWith("Restored") == true) {
        androidx.compose.runtime.LaunchedEffect(Unit) { kotlinx.coroutines.delay(2500); PhoneMove.restart(ctx) }
    }
}
