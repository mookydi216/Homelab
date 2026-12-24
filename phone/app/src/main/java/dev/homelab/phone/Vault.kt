package dev.homelab.phone

import org.json.JSONArray
import org.json.JSONObject
import java.nio.ByteBuffer
import java.security.SecureRandom
import javax.crypto.Cipher
import javax.crypto.Mac
import javax.crypto.SecretKeyFactory
import javax.crypto.spec.GCMParameterSpec
import javax.crypto.spec.PBEKeySpec
import javax.crypto.spec.SecretKeySpec

/**
 * Password vault tab: encrypted entirely client-side (AES-256-GCM, key from PBKDF2-SHA256 over
 * the user's own passphrase), then synced through the existing Homelab session as one opaque
 * blob (agent/routes_vault.py) -- the agent stores ciphertext bytes, never a passphrase or a
 * plaintext password. Same design as the sandboxed `homelab-password-vault/` Python prototype
 * this is ported from (vault.py / autofill.py), now with real cross-device sync instead of a
 * local file, and reusing this app's OWN existing encrypted channel instead of a second one.
 */

// ---------------------------------------------------------------------------- crypto primitives

private const val PBKDF2_ITERATIONS = 600_000
private const val KEY_LEN_BITS = 256
private const val GCM_TAG_BITS = 128

internal fun deriveKey(passphrase: CharArray, salt: ByteArray): SecretKeySpec {
    val spec = PBEKeySpec(passphrase, salt, PBKDF2_ITERATIONS, KEY_LEN_BITS)
    val factory = SecretKeyFactory.getInstance("PBKDF2WithHmacSHA256")
    return SecretKeySpec(factory.generateSecret(spec).encoded, "AES")
}

internal fun randomBytes(n: Int) = ByteArray(n).also { SecureRandom().nextBytes(it) }

internal fun encrypt(key: SecretKeySpec, plaintext: ByteArray): Pair<ByteArray, ByteArray> {
    val iv = randomBytes(12)
    val cipher = Cipher.getInstance("AES/GCM/NoPadding")
    cipher.init(Cipher.ENCRYPT_MODE, key, GCMParameterSpec(GCM_TAG_BITS, iv))
    return iv to cipher.doFinal(plaintext)
}

/** Throws AEADBadTagException on a wrong passphrase -- the ONLY check, same "no separate
 * verifier hash" design the Python vault.py documents: a wrong passphrase and a corrupted blob
 * look identical, with nothing else to disagree with itself. */
internal fun decrypt(key: SecretKeySpec, iv: ByteArray, ciphertext: ByteArray): ByteArray {
    val cipher = Cipher.getInstance("AES/GCM/NoPadding")
    cipher.init(Cipher.DECRYPT_MODE, key, GCMParameterSpec(GCM_TAG_BITS, iv))
    return cipher.doFinal(ciphertext)
}

internal fun ByteArray.b64(): String = android.util.Base64.encodeToString(this, android.util.Base64.NO_WRAP)
internal fun String.unb64(): ByteArray = android.util.Base64.decode(this, android.util.Base64.NO_WRAP)

// ---------------------------------------------------------------------------- TOTP (RFC 6238 / RFC 4226)

private const val B32_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"

internal fun base32Decode(s: String): ByteArray {
    val clean = s.uppercase().trimEnd('=').filter { it in B32_ALPHABET }
    val bits = StringBuilder()
    for (c in clean) bits.append(B32_ALPHABET.indexOf(c).toString(2).padStart(5, '0'))
    val out = ArrayList<Byte>()
    var i = 0
    while (i + 8 <= bits.length) { out.add(bits.substring(i, i + 8).toInt(2).toByte()); i += 8 }
    return out.toByteArray()
}

internal fun base32Encode(bytes: ByteArray): String {
    val bits = StringBuilder()
    for (b in bytes) bits.append((b.toInt() and 0xFF).toString(2).padStart(8, '0'))
    val out = StringBuilder()
    var i = 0
    while (i < bits.length) {
        val chunk = bits.substring(i, minOf(i + 5, bits.length)).padEnd(5, '0')
        out.append(B32_ALPHABET[chunk.toInt(2)])
        i += 5
    }
    return out.toString()
}

private fun hotp(secret: ByteArray, counter: Long, digits: Int = 6, algo: String = "SHA1"): String {
    val buf = ByteBuffer.allocate(8).putLong(counter).array()
    val name = "Hmac" + algo.uppercase().replace("-", "").ifBlank { "SHA1" }   // HmacSHA1 / HmacSHA256 / HmacSHA512
    val mac = Mac.getInstance(name)
    mac.init(SecretKeySpec(secret, name))
    val h = mac.doFinal(buf)
    val offset = (h[h.size - 1].toInt() and 0x0F)
    val codeInt = ((h[offset].toInt() and 0x7F) shl 24) or ((h[offset + 1].toInt() and 0xFF) shl 16) or
            ((h[offset + 2].toInt() and 0xFF) shl 8) or (h[offset + 3].toInt() and 0xFF)
    val mod = Math.pow(10.0, digits.toDouble()).toLong()
    return (codeInt.toLong() % mod).toString().padStart(digits, '0')
}

fun totpCode(secretB32: String, forTimeSec: Long = System.currentTimeMillis() / 1000, step: Int = 30,
             digits: Int = 6, algo: String = "SHA1"): String =
    hotp(base32Decode(secretB32.replace(" ", "").uppercase()), forTimeSec / step.coerceAtLeast(1), digits.coerceIn(6, 8), algo)

/** The entry's current code with its own digits / period / algorithm (from the site's otpauth:// link). */
fun VaultEntry.code(nowSec: Long = System.currentTimeMillis() / 1000): String =
    totpCode(totpSecret, nowSec, totpPeriod, totpDigits, totpAlgo)

/**
 * 2026-12-07 (owner: "make homelab work as a 2FA authenticator app"). A site's setup QR holds
 * otpauth://totp/Issuer:account?secret=BASE32&issuer=Issuer&digits=6&period=30&algorithm=SHA1 - this turns it into an entry.
 * Returns null for anything else (hotp counters are not supported: almost no site uses them).
 */
fun parseOtpAuth(uri: String): VaultEntry? {
    val u = runCatching { java.net.URI(uri.trim().replace(" ", "%20")) }.getOrNull() ?: return null
    if (!u.scheme.equals("otpauth", true) || !u.host.equals("totp", true)) return null
    val q = (u.rawQuery ?: "").split("&").mapNotNull { kv ->
        val i = kv.indexOf('='); if (i <= 0) null else kv.substring(0, i).lowercase() to java.net.URLDecoder.decode(kv.substring(i + 1), "UTF-8")
    }.toMap()
    val secret = q["secret"]?.replace(" ", "")?.uppercase()?.takeIf { it.isNotBlank() } ?: return null
    if (runCatching { base32Decode(secret) }.getOrNull()?.isNotEmpty() != true) return null
    val label = java.net.URLDecoder.decode((u.rawPath ?: "").trimStart('/'), "UTF-8")
    val issuer = q["issuer"]?.takeIf { it.isNotBlank() } ?: label.substringBefore(':', "").trim()
    val account = label.substringAfter(':', label).trim()
    val now = System.currentTimeMillis() / 1000
    return VaultEntry(newId(), issuer.ifBlank { account.ifBlank { "2FA" } }, account, "", guessDomain(issuer), secret,
        now, now, 0, totpDigits = q["digits"]?.toIntOrNull() ?: 6, totpPeriod = q["period"]?.toIntOrNull()?.takeIf { it > 0 } ?: 30,
        totpAlgo = q["algorithm"]?.uppercase() ?: "SHA1")
}

fun generateTotpSecret(): String = base32Encode(randomBytes(20))

// ---------------------------------------------------------------------------- password generator + strength

private const val AMBIGUOUS = "Il1O0"
private const val LOWER = "abcdefghijklmnopqrstuvwxyz"
private const val UPPER = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
private const val DIGITS = "0123456789"
private const val SYMBOLS = "!@#\$%^&*()-_=+[]{};:,.?"

fun generatePassword(length: Int = 20): String {
    val classes = listOf(LOWER, UPPER, DIGITS, SYMBOLS).map { cls -> cls.filter { it !in AMBIGUOUS } }
    val rnd = SecureRandom()
    val required = classes.map { it[rnd.nextInt(it.length)] }.toMutableList()
    val pool = classes.joinToString("")
    val chars = required + (required.size until length).map { pool[rnd.nextInt(pool.length)] }
    val arr = chars.toMutableList()
    for (i in arr.size - 1 downTo 1) { val j = rnd.nextInt(i + 1); val t = arr[i]; arr[i] = arr[j]; arr[j] = t }
    return arr.joinToString("")
}

fun passwordStrength(pw: String): String {
    val classes = listOf(Regex("[a-z]"), Regex("[A-Z]"), Regex("[0-9]"), Regex("[^a-zA-Z0-9]")).count { it.containsMatchIn(pw) }
    return when {
        pw.length < 8 || classes <= 1 -> "weak"
        pw.length < 12 || classes <= 2 -> "medium"
        else -> "strong"
    }
}

data class VaultAudit(val reused: Set<String>, val weak: Set<String>, val stale: Set<String>)

fun passwordAgeDays(passwordChangedSec: Long, nowSec: Long = System.currentTimeMillis() / 1000): Double =
    (nowSec - passwordChangedSec) / 86400.0

fun securityAudit(all: List<VaultEntry>, staleAfterDays: Double = 180.0): VaultAudit {
    val entries = all.filter { it.password.isNotEmpty() }   // 2FA-only entries have no password to check
    val byPassword = entries.groupBy { it.password }
    val reused = byPassword.values.filter { it.size > 1 }.flatten().map { it.id }.toSet()
    val weak = entries.filter { passwordStrength(it.password) == "weak" }.map { it.id }.toSet()
    val stale = entries.filter { passwordAgeDays(it.passwordChanged) >= staleAfterDays }.map { it.id }.toSet()
    return VaultAudit(reused, weak, stale)
}

// ---------------------------------------------------------------------------- entries + (de)serialization

data class VaultEntry(
    val id: String, val title: String, val username: String, val password: String,
    val domain: String = "", val totpSecret: String = "",
    val created: Long = 0, val passwordChanged: Long = 0, val lastUsed: Long = 0,
    val totpDigits: Int = 6, val totpPeriod: Int = 30, val totpAlgo: String = "SHA1",
    /** 2026-12-19: apps this login is for ("package" or "package|signing key"), a private note, and what it is: login | card | note */
    val apps: List<String> = emptyList(), val note: String = "", val kind: String = "login",
    val cardNumber: String = "", val cardExpiry: String = "", val cardCode: String = "",
)

private fun VaultEntry.toJson() = JSONObject().put("id", id).put("title", title).put("username", username)
    .put("password", password).put("domain", domain).put("totpSecret", totpSecret)
    .put("created", created).put("passwordChanged", passwordChanged).put("lastUsed", lastUsed)
    .put("totpDigits", totpDigits).put("totpPeriod", totpPeriod).put("totpAlgo", totpAlgo)
    .put("apps", JSONArray(apps)).put("note", note).put("kind", kind).put("cardNumber", cardNumber).put("cardExpiry", cardExpiry).put("cardCode", cardCode)

private fun entryFromJson(o: JSONObject) = VaultEntry(
    o.optString("id"), o.optString("title"), o.optString("username"), o.optString("password"),
    o.optString("domain", ""), o.optString("totpSecret", ""),
    o.optLong("created", 0), o.optLong("passwordChanged", 0), o.optLong("lastUsed", 0),
    o.optInt("totpDigits", 6), o.optInt("totpPeriod", 30).takeIf { it > 0 } ?: 30, o.optString("totpAlgo", "SHA1"),
    o.optJSONArray("apps")?.let { a -> (0 until a.length()).map { a.getString(it) } }.orEmpty(), o.optString("note", ""), o.optString("kind", "login").ifBlank { "login" },
    o.optString("cardNumber", ""), o.optString("cardExpiry", ""), o.optString("cardCode", ""),
)

internal fun entriesToJsonArray(entries: List<VaultEntry>): JSONArray {
    val a = JSONArray(); entries.forEach { a.put(it.toJson()) }; return a
}

internal fun jsonArrayToEntries(a: JSONArray): List<VaultEntry> = (0 until a.length()).map { entryFromJson(a.getJSONObject(it)) }

internal fun newId() = randomBytes(8).joinToString("") { "%02x".format(it) }
