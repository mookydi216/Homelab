package dev.homelab.phone

import org.json.JSONArray
import org.json.JSONObject
import java.net.URLDecoder
import java.security.MessageDigest
import javax.crypto.Cipher
import javax.crypto.SecretKeyFactory
import javax.crypto.spec.IvParameterSpec
import javax.crypto.spec.PBEKeySpec
import javax.crypto.spec.SecretKeySpec

/*
 * 2026-12-19 (owner: "store passwords, suggest them like Samsung or Google"): the parts of the password manager that need
 * no Android - which login belongs to a site, what a form field is for, joining two changed copies, imports, the leak
 * check. Tested in VaultCoreTest.
 */

/** "https://www.GitHub.com/login" -> "github.com" */
internal fun cleanDomain(s: String): String = s.trim().lowercase()
    .substringAfter("://").substringBefore('/').substringBefore('?').substringAfterLast('@').substringBefore(':').removePrefix("www.").trim('.')

/** The part a company owns ("accounts.google.com" -> "google.com", "a.github.io" stays itself); null for IPs and plain names. */
internal fun ownDomain(host: String): String? =
    runCatching { okhttp3.HttpUrl.Builder().scheme("https").host(cleanDomain(host)).build().topPrivateDomain() }.getOrNull()

/** Which app asked, as Android reports it: the package and the SHA-256 of the key it is signed with ("" when unknown). */
internal fun appKey(pkg: String, cert: String) = if (cert.isBlank()) pkg else "$pkg|$cert"

/** 3 = this exact site / this app, 2 = the saved site's own subdomain, 1 = another address of the same owner, 0 = not for here. */
internal fun matchScore(savedDomain: String, savedApps: List<String>, domain: String, app: String): Int {
    if (domain.isNotBlank()) {
        val d = cleanDomain(domain); val s = cleanDomain(savedDomain)
        if (s.isBlank() || d.isBlank()) return 0
        if (s == d) return 3
        if ('.' in s && d.endsWith(".$s") && ownDomain(s) != null) return 2
        val own = ownDomain(d)
        return if (own != null && own == ownDomain(s)) 1 else 0
    }
    if (app.isBlank()) return 0
    // a link made while the signature was known only counts for an app signed with the same key
    return if (savedApps.any { it == app || ('|' !in it && it == app.substringBefore('|')) }) 3 else 0
}

internal enum class FieldKind { USER, PASSWORD, NEW_PASSWORD, CODE, OTHER }

private val RE_CODE = Regex("one.?time|\\botp\\b|otp$|^otp|totp|2fa|two.?factor|verification.?code|security.?code|auth.?code|app_otp", RegexOption.IGNORE_CASE)
private val RE_USER = Regex("user.?name|user.?id|\\blogin\\b|e-?mail|account.?name|utilizador|usuario|benutzer|identifiant", RegexOption.IGNORE_CASE)
private val RE_NEW = Regex("new.?pass|confirm|repeat|retype|again|password.?2|pass.?conf", RegexOption.IGNORE_CASE)
private val RE_SKIP = Regex("search|query|url_bar|captcha|coupon|address_bar|location_bar", RegexOption.IGNORE_CASE)

/** What a field is for. [hints] = Android autofill hints and the web page's autocomplete words; [type] = the web input type
 *  ("" in apps); [secret] = the app marked it as a password; [email] = as an e-mail address; [words] = its id, name, label. */
internal fun fieldKind(hints: List<String>, type: String, secret: Boolean, email: Boolean, words: String): FieldKind {
    val h = hints.flatMap { it.lowercase().split(' ') }.map { it.replace("-", "").replace("_", "") }
    return when {
        h.any { it == "onetimecode" || it == "smsotpcode" || it == "2faappotpcode" || it == "emailotpcode" } -> FieldKind.CODE
        h.any { it == "newpassword" } -> FieldKind.NEW_PASSWORD
        h.any { it == "password" || it == "currentpassword" } -> FieldKind.PASSWORD
        h.any { it == "username" || it == "email" || it == "emailaddress" || it == "newusername" } -> FieldKind.USER
        RE_SKIP.containsMatchIn(words) || type in setOf("search", "hidden", "submit", "button", "checkbox", "radio", "file") -> FieldKind.OTHER
        type == "password" || secret -> when {
            RE_CODE.containsMatchIn(words) -> FieldKind.CODE
            RE_NEW.containsMatchIn(words) -> FieldKind.NEW_PASSWORD
            else -> FieldKind.PASSWORD
        }
        RE_CODE.containsMatchIn(words) -> FieldKind.CODE
        type == "email" || email || RE_USER.containsMatchIn(words) -> FieldKind.USER
        else -> FieldKind.OTHER
    }
}

// ---------------------------------------------------------------------------- two copies of the vault

/** Three-way join by entry: [base] = what both copies started from. A change on one side wins; when both sides changed the
 *  same login, mine stays and the other one is kept next to it as a copy, so a password is never lost. */
internal fun mergeVault(base: List<VaultEntry>, mine: List<VaultEntry>, theirs: List<VaultEntry>): List<VaultEntry> {
    val b = base.associateBy { it.id }; val t = theirs.associateBy { it.id }; val m = mine.associateBy { it.id }
    fun same(x: VaultEntry?, y: VaultEntry?) = x?.copy(lastUsed = 0) == y?.copy(lastUsed = 0)
    val ids = (m.keys + t.keys).toHashSet()
    fun copyId(id: String): String { var n = 2; while (!ids.add("$id-$n")) n++; return "$id-$n" }   // "-2" may exist from an earlier clash
    val out = ArrayList<VaultEntry>()
    for (e in mine) {
        val o = t[e.id]
        when {
            o == null -> if (b[e.id] == null || !same(e, b[e.id])) out += e           // new or edited here; else deleted there
            same(e, o) -> out += if (e.lastUsed >= o.lastUsed) e else o
            same(e, b[e.id]) -> out += o                                                // only changed there
            same(o, b[e.id]) -> out += e                                                // only changed here
            else -> { out += e; out += o.copy(id = copyId(e.id), title = o.title + " (other device)") }
        }
    }
    for (o in theirs) if (m[o.id] == null && (b[o.id] == null || !same(o, b[o.id])) && out.none { it.id == o.id }) out += o
    return out
}

// ---------------------------------------------------------------------------- imports

internal fun parseCsv(text: String): List<List<String>> {
    val rows = ArrayList<List<String>>(); var row = ArrayList<String>(); val cell = StringBuilder(); var quoted = false; var i = 0
    val s = text.removePrefix("\uFEFF")
    fun endCell() { row.add(cell.toString()); cell.setLength(0) }
    fun endRow() { endCell(); if (row.any { it.isNotEmpty() }) rows.add(row); row = ArrayList() }
    while (i < s.length) {
        val c = s[i]
        if (quoted) { if (c == '"') { if (i + 1 < s.length && s[i + 1] == '"') { cell.append('"'); i++ } else quoted = false } else cell.append(c) }
        else when (c) { '"' -> quoted = true; ',' -> endCell(); '\n' -> endRow(); '\r' -> {}; else -> cell.append(c) }
        i++
    }
    if (cell.isNotEmpty() || row.isNotEmpty()) endRow()
    return rows
}

private val COLUMNS = mapOf(
    "title" to listOf("name", "title", "account"), "url" to listOf("url", "login_uri", "website", "origin_url", "web site"),
    "user" to listOf("username", "login_username", "username_value", "login name", "user"),
    "password" to listOf("password", "login_password", "password_value"),
    "otp" to listOf("login_totp", "otpauth", "otp", "totp"), "note" to listOf("note", "notes", "credential_memo", "comments"))

/** Logins from a CSV export: Google / Chrome, Bitwarden, 1Password, Firefox, KeePass. Other rows (cards, folders) are left out. */
internal fun importCsv(text: String, nowSec: Long): List<VaultEntry> = importRows(parseCsv(text), nowSec)

private fun importRows(rows: List<List<String>>, nowSec: Long): List<VaultEntry> {
    val head = rows.firstOrNull()?.map { it.trim().lowercase() } ?: return emptyList()
    val at = COLUMNS.mapValues { (_, names) -> names.firstNotNullOfOrNull { n -> head.indexOf(n).takeIf { it >= 0 } } ?: -1 }
    if (at["password"] == -1) return emptyList()
    return rows.drop(1).mapNotNull { r ->
        fun v(k: String) = r.getOrNull(at.getValue(k)).orEmpty().trim()
        val pw = r.getOrNull(at.getValue("password")).orEmpty()
        val otp = v("otp"); val link = parseOtpAuth(otp)
        val secret = link?.totpSecret ?: otp.replace(" ", "").uppercase().takeIf { it.length >= 16 && it.all { c -> c in 'A'..'Z' || c in '2'..'7' || c == '=' } }.orEmpty()
        if (pw.isEmpty() && secret.isEmpty()) return@mapNotNull null
        val url = v("url").substringBefore(',')
        val apps = if (url.startsWith("android://")) listOf(url.substringAfterLast('@').trim('/')) else emptyList()   // Chrome's app logins
        val domain = if (apps.isEmpty()) cleanDomain(url) else ""
        VaultEntry(newId(), v("title").ifBlank { domain.ifBlank { apps.firstOrNull() ?: "Login" } }, v("user"), pw, domain, secret, nowSec, nowSec, 0,
            link?.totpDigits ?: 6, link?.totpPeriod ?: 30, link?.totpAlgo ?: "SHA1", apps = apps, note = v("note"))
    }
}

/** Samsung Pass export (.spass): encrypted with the password chosen at export. Format as documented by the open-source
 *  converters: base64(20 bytes salt, 16 bytes IV, AES-256-CBC), key = PBKDF2-SHA256 70 000 rounds; then tables of base64 cells. */
internal fun importSamsung(file: String, password: CharArray, nowSec: Long): List<VaultEntry> {
    val raw = java.util.Base64.getMimeDecoder().decode(file.trim())
    require(raw.size > 52) { "This is not a Samsung Pass export." }
    val key = SecretKeyFactory.getInstance("PBKDF2WithHmacSHA256").generateSecret(PBEKeySpec(password, raw.copyOfRange(0, 20), 70_000, 256)).encoded
    val c = Cipher.getInstance("AES/CBC/PKCS5Padding").apply { init(Cipher.DECRYPT_MODE, SecretKeySpec(key, "AES"), IvParameterSpec(raw.copyOfRange(20, 36))) }
    val text = try { String(c.doFinal(raw, 36, raw.size - 36)) } catch (e: java.security.GeneralSecurityException) {
        throw IllegalStateException("Wrong export password, or the file is damaged.") }
    fun cell(s: String) = runCatching { String(java.util.Base64.getDecoder().decode(s)) }.getOrDefault("").let { if (it == "&&&NULL&&&") "" else it }
    return text.split("next_table").flatMap { table ->
        val lines = table.trim().lines().filter { it.isNotBlank() }
        val head = lines.indexOfFirst { "password_value" in it }
        if (head < 0) emptyList() else importRows(listOf(lines[head].split(';')) + lines.drop(head + 1).map { l -> l.split(';').map(::cell) }, nowSec)
    }
}

/** Logins of [new] that are not in [old] yet (same site, user and password = the same login). */
internal fun onlyNew(old: List<VaultEntry>, new: List<VaultEntry>): List<VaultEntry> {
    fun k(e: VaultEntry) = listOf(e.domain.ifBlank { e.apps.firstOrNull().orEmpty() }, e.username.lowercase(), e.password, e.totpSecret)
    val have = old.map(::k).toHashSet()
    return new.filter { have.add(k(it)) }
}

/** Google Authenticator's "Transfer accounts" QR: otpauth-migration://offline?data=<base64 protobuf>. Counter codes are left out. */
internal fun parseOtpMigration(uri: String, nowSec: Long): List<VaultEntry> {
    if (!uri.startsWith("otpauth-migration://", true)) return emptyList()
    val data = Regex("[?&]data=([^&]+)").find(uri)?.groupValues?.get(1) ?: return emptyList()
    return runCatching {
        val bytes = java.util.Base64.getDecoder().decode(URLDecoder.decode(data.replace("+", "%2B"), "UTF-8"))
        protoFields(bytes).filter { it.first == 1 && it.second is ByteArray }.mapNotNull { (_, v) ->
            val f = protoFields(v as ByteArray).toMap()
            fun str(n: Int) = (f[n] as? ByteArray)?.let { String(it) }.orEmpty()
            val secret = f[1] as? ByteArray ?: return@mapNotNull null
            if (f[6] as? Long == 1L) return@mapNotNull null
            val name = str(2); val issuer = str(3).ifBlank { name.substringBefore(':', "") }
            val algo = when (f[4] as? Long) { 2L -> "SHA256"; 3L -> "SHA512"; else -> "SHA1" }
            VaultEntry(newId(), issuer.ifBlank { name }.trim(), name.substringAfter(':').trim(), "", guessDomain(issuer), base32Encode(secret),
                nowSec, nowSec, 0, if (f[5] as? Long == 2L) 8 else 6, 30, algo)
        }
    }.getOrDefault(emptyList())
}

private fun protoFields(b: ByteArray): List<Pair<Int, Any>> {
    var i = 0; val out = ArrayList<Pair<Int, Any>>()
    fun varint(): Long { var r = 0L; var s = 0; while (true) { val x = b[i++].toInt(); r = r or ((x and 0x7f).toLong() shl s); if (x and 0x80 == 0) return r; s += 7 } }
    while (i < b.size) {
        val tag = varint().toInt()
        when (tag and 7) {
            0 -> out += (tag shr 3) to varint()
            2 -> { val n = varint().toInt(); require(n >= 0 && i + n <= b.size); out += (tag shr 3) to b.copyOfRange(i, i + n); i += n }
            else -> throw IllegalArgumentException("field type")
        }
    }
    return out
}

/** A 2FA link names the company, not its address: "GitHub" -> github.com, so the code is offered on the right page. */
internal fun guessDomain(issuer: String): String {
    val s = issuer.trim().lowercase()
    if ('.' in s && ' ' !in s) return cleanDomain(s)
    return mapOf("github" to "github.com", "google" to "google.com", "microsoft" to "live.com", "discord" to "discord.com", "amazon" to "amazon.com",
        "facebook" to "facebook.com", "instagram" to "instagram.com", "reddit" to "reddit.com", "dropbox" to "dropbox.com", "gitlab" to "gitlab.com",
        "gitlab.com" to "gitlab.com", "twitch" to "twitch.tv", "paypal" to "paypal.com", "epic games" to "epicgames.com", "cloudflare" to "cloudflare.com",
        "docker" to "docker.com", "npm" to "npmjs.com", "linkedin" to "linkedin.com", "x" to "x.com", "twitter" to "x.com", "ubisoft" to "ubisoft.com",
        "ea" to "ea.com", "nintendo" to "nintendo.com", "proton" to "proton.me", "bitwarden" to "bitwarden.com")[s].orEmpty()
}

// ---------------------------------------------------------------------------- leaks

/** The first 5 characters of the password's SHA-1 (all that is ever sent) and the rest (compared on the phone). */
internal fun leakKey(password: String): Pair<String, String> {
    val h = MessageDigest.getInstance("SHA-1").digest(password.toByteArray()).joinToString("") { "%02X".format(it) }
    return h.take(5) to h.drop(5)
}

/** How often the password appears in known leaks, from the "SUFFIX:COUNT" lines the service answers for a prefix. */
internal fun leakCount(answer: String, rest: String): Int =
    answer.lineSequence().firstOrNull { it.substringBefore(':').trim().equals(rest, true) }?.substringAfter(':')?.trim()?.toIntOrNull() ?: 0

// ---------------------------------------------------------------------------- an e-mail alias per site

/** "me@gmail.com" + github.com -> "me+github-x7k2@gmail.com"; "@my.net" -> "github-x7k2@my.net". Null when something is missing. */
internal fun makeAlias(base: String, site: String, code: String = (1..4).map { "abcdefghjkmnpqrstuvwxyz23456789"[java.security.SecureRandom().nextInt(31)] }.joinToString("")): String? {
    val b = base.trim().lowercase(); val at = b.lastIndexOf('@'); val host = cleanDomain(site)
    if (at < 0 || '.' !in b.substring(at) || ' ' in b || host.isBlank()) return null
    val name = (ownDomain(host) ?: host).substringBefore('.').filter { it.isLetterOrDigit() }.take(20).ifBlank { return null }
    val user = b.substring(0, at).substringBefore('+')
    return (if (user.isEmpty()) "" else "$user+") + "$name-$code" + b.substring(at)
}
