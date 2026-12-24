package dev.homelab.phone

import android.content.Context
import android.os.SystemClock
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import javax.crypto.AEADBadTagException
import javax.crypto.spec.SecretKeySpec

/**
 * 2026-12-19: one open vault for the Passwords tab, the 2FA tab and the autofill service (each used to open and save its
 * own copy). It locks itself after [LOCK_AFTER_MS] without use.
 *
 * Saving: the edit is always applied to the newest copy. Before this, a save the server refused because another device
 * had changed the vault was kept as if the server were away, refused again every time, and hidden behind the server's
 * copy. Now the two copies are joined entry by entry (mergeVault).
 */
internal object VaultSession {
    const val LOCK_AFTER_MS = 5 * 60_000L
    class Open(val server: String, val key: SecretKeySpec, val salt: ByteArray, val entries: List<VaultEntry>, val onServer: Boolean)

    var open by mutableStateOf<Open?>(null)
        private set
    private val mutex = Mutex()
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main)
    private var locker: Job? = null
    @Volatile private var usedAt = 0L

    fun get(server: String): Open? = open?.takeIf { it.server == server }
    fun touch() {
        usedAt = SystemClock.elapsedRealtime()
        if (locker?.isActive == true) return
        locker = scope.launch {
            while (open != null) {
                val left = usedAt + LOCK_AFTER_MS - SystemClock.elapsedRealtime()
                if (left <= 0) { lock(); break }
                delay(left)
            }
        }
    }
    fun lock() { open = null }

    private fun plain(o: JSONObject, key: SecretKeySpec): List<VaultEntry> =
        jsonArrayToEntries(JSONArray(String(decrypt(key, o.getString("iv").unb64(), o.getString("ciphertext").unb64()))))
    private fun opened(o: JSONObject?, key: SecretKeySpec): List<VaultEntry>? = o?.let { runCatching { plain(it, key) }.getOrNull() }

    /** Opens the copy on this phone (fetches it first when there is none). Throws a readable message on a wrong passphrase. */
    suspend fun unlock(ctx: Context, server: String, passphrase: String) {
        val blob = VaultStore.pending(ctx, server) ?: VaultStore.cached(ctx, server) ?: VaultStore.load(ctx, server)
        if (blob?.has("salt") != true) throw IllegalStateException("There is no vault yet.")
        fun key(o: JSONObject) = deriveKey(passphrase.toCharArray(), o.getString("salt").unb64())
        val (k, list, from) = withContext(Dispatchers.Default) {
            val k = key(blob)
            try { Triple(k, plain(blob, k), blob) } catch (e: AEADBadTagException) {
                // the vault may have been given a new passphrase on another device: try the server's copy before saying no
                val fresh = if (VaultStore.pending(ctx, server) == null) VaultStore.fresh(server) else null
                if (fresh == null || !fresh.has("salt") || fresh.optString("salt") == blob.optString("salt")) throw IllegalStateException("Wrong passphrase.")
                val k2 = key(fresh)
                try { Triple(k2, plain(fresh, k2), fresh).also { VaultStore.keep(ctx, server, fresh) } } catch (e2: AEADBadTagException) { throw IllegalStateException("Wrong passphrase.") }
            }
        }
        set(ctx, Open(server, k, from.getString("salt").unb64(), list, false))
    }

    /** The recovery code from the printed sheet opens the vault without the passphrase. */
    suspend fun unlockWithCode(ctx: Context, server: String, code: String) {
        val blob = VaultStore.load(ctx, server) ?: throw IllegalStateException("There is no vault yet.")
        val rec = blob.optJSONObject("recovery") ?: throw IllegalStateException("No recovery sheet was made for this vault.")
        val (k, list) = withContext(Dispatchers.Default) {
            val wrap = deriveKey(cleanCode(code).toCharArray(), rec.getString("salt").unb64())
            val raw = try { decrypt(wrap, rec.getString("iv").unb64(), rec.getString("ciphertext").unb64()) } catch (e: AEADBadTagException) {
                throw IllegalStateException("That recovery code doesn't open this vault.") }
            val k = SecretKeySpec(raw, "AES")
            k to (opened(blob, k) ?: throw IllegalStateException("This sheet belongs to an older passphrase of the vault."))
        }
        set(ctx, Open(server, k, blob.getString("salt").unb64(), list, true))
    }

    suspend fun create(ctx: Context, server: String, passphrase: String) {
        val salt = randomBytes(16)
        val k = withContext(Dispatchers.Default) { deriveKey(passphrase.toCharArray(), salt) }
        set(ctx, Open(server, k, salt, emptyList(), false))
        change(ctx, server) { it }
    }

    private fun set(ctx: Context, o: Open) { open = o; touch(); AutofillIndex.write(ctx, o.server, o.entries) }

    /** Picks up what other devices changed, and sends what waited on this phone. Quiet when the server is away. */
    suspend fun sync(ctx: Context, server: String) {
        if (VaultStore.pending(ctx, server) != null) { change(ctx, server) { it }; return }
        val s = get(server) ?: return
        val fresh = VaultStore.fresh(server)?.takeIf { it.has("salt") } ?: return
        val list = withContext(Dispatchers.Default) { opened(fresh, s.key) } ?: return
        mutex.withLock {
            if (VaultStore.pending(ctx, server) != null || open !== s) return
            VaultStore.keep(ctx, server, fresh)
            open = Open(server, s.key, s.salt, list, true); AutofillIndex.write(ctx, server, list)
        }
    }

    /** What [change] saved. Not when the vault was locked (or another one opened) while the server was answering. */
    private fun show(ctx: Context, o: Open) {
        if (get(o.server) != null) open = o
        AutofillIndex.write(ctx, o.server, o.entries)
    }

    /** Applies [edit] to the newest copy and saves it. True = on the server, false = waiting on this phone. */
    suspend fun change(ctx: Context, server: String, recovery: JSONObject? = null, edit: (List<VaultEntry>) -> List<VaultEntry>): Boolean = mutex.withLock {
        val s = get(server) ?: throw IllegalStateException("The vault is locked.")
        touch()
        repeat(5) {
            val fresh = VaultStore.fresh(server)
            val waiting = VaultStore.pending(ctx, server)
            val cached = VaultStore.cached(ctx, server)
            val theirs = if (fresh?.has("salt") == true) withContext(Dispatchers.Default) { opened(fresh, s.key) }
                ?: throw IllegalStateException("The vault on the server has another passphrase now. Lock it and open it again.") else null
            val mine = opened(waiting, s.key)
            val now = when {
                theirs != null && mine != null -> mergeVault(opened(cached, s.key).orEmpty(), mine, theirs)
                theirs != null -> theirs
                else -> mine ?: s.entries
            }
            val next = edit(now)
            val (iv, ct) = withContext(Dispatchers.Default) { encrypt(s.key, entriesToJsonArray(next).toString().toByteArray()) }
            val body = JSONObject().put("salt", s.salt.b64()).put("iv", iv.b64()).put("ciphertext", ct.b64())
            (recovery ?: (fresh ?: waiting ?: cached)?.optJSONObject("recovery"))?.let { body.put("recovery", it) }
            if (fresh != null) {
                if (fresh.has("updated_at")) body.put("prev_updated_at", fresh.getDouble("updated_at"))
                try {
                    val r = Repo.vaultSave(server, body)
                    if (r != null) {
                        VaultStore.keep(ctx, server, JSONObject(body.toString()).put("updated_at", r.optDouble("updated_at"))); VaultStore.dropPending(ctx, server)
                        show(ctx, Open(server, s.key, s.salt, next, true))
                        return@withLock true
                    }
                } catch (e: Api.HttpError) {
                    if (e.code == 409) return@repeat          // another device was faster: join with its copy and try again
                } catch (_: java.io.IOException) { }
            }
            VaultStore.wait(ctx, server, body)
            show(ctx, Open(server, s.key, s.salt, next, false))
            return@withLock false
        }
        throw IllegalStateException("Another device keeps changing the vault. Try again in a moment.")
    }

    // ------------------------------------------------------------------ recovery sheet
    /** 24 letters and digits without look-alikes (about 120 bits). */
    fun newCode(): String { val r = java.security.SecureRandom(); return (1..24).map { CODE[r.nextInt(CODE.length)] }.joinToString("").chunked(4).joinToString("-") }
    private const val CODE = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
    internal fun cleanCode(s: String) = s.uppercase().filter { it in CODE }

    /** Lets [code] open the vault too: the vault key, sealed with a key made from the code. Replaces an older sheet. */
    suspend fun makeRecovery(ctx: Context, server: String, code: String): Boolean {
        val s = get(server) ?: throw IllegalStateException("The vault is locked.")
        val rec = withContext(Dispatchers.Default) {
            val salt = randomBytes(16); val (iv, ct) = encrypt(deriveKey(cleanCode(code).toCharArray(), salt), s.key.encoded)
            JSONObject().put("salt", salt.b64()).put("iv", iv.b64()).put("ciphertext", ct.b64()).put("made", System.currentTimeMillis() / 1000)
        }
        return change(ctx, server, recovery = rec) { it }
    }
}

/**
 * 2026-12-07: the vault (still only ciphertext) is also kept on this phone, so passwords and 2FA codes work while the
 * server is away. "cached" = the last copy the server had; "pending" = a change made here that the server doesn't have yet.
 */
internal object VaultStore {
    private fun file(ctx: Context, id: String) = File(ctx.filesDir, "vault-" + id.hashCode() + ".json")
    private fun pendingFile(ctx: Context, id: String) = File(ctx.filesDir, "vault-" + id.hashCode() + ".pending.json")
    private fun read(f: File): JSONObject? = if (f.exists()) runCatching { JSONObject(f.readText()) }.getOrNull()?.takeIf { it.has("salt") } else null
    private fun write(f: File, o: JSONObject) {      // never a half-written vault
        val tmp = File(f.path + ".tmp"); tmp.writeText(o.toString())
        if (!tmp.renameTo(f)) { f.writeText(o.toString()); tmp.delete() }
    }

    fun cached(ctx: Context, id: String) = read(file(ctx, id))
    fun pending(ctx: Context, id: String) = read(pendingFile(ctx, id))
    fun keep(ctx: Context, id: String, o: JSONObject) = write(file(ctx, id), o)
    fun wait(ctx: Context, id: String, o: JSONObject) = write(pendingFile(ctx, id), o)
    fun dropPending(ctx: Context, id: String) { pendingFile(ctx, id).delete() }

    /** The server's copy: {} when it has none, null when it doesn't answer. */
    suspend fun fresh(id: String): JSONObject? = runCatching { Repo.vaultState(id) }.getOrNull()

    /** What to open on this phone: a waiting change first (VaultSession joins it with the server's copy), else the newest. */
    suspend fun load(ctx: Context, id: String): JSONObject? {
        pending(ctx, id)?.let { return it.put("offline", true) }
        val f = fresh(id)
        if (f != null && f.has("salt")) { runCatching { keep(ctx, id, f) }; return f }
        return cached(ctx, id)?.put("offline", true) ?: f
    }
}

/** What the suggestion shows before the fingerprint: site, name and account - never a password. Sealed with a key of this phone. */
internal object AutofillIndex {
    class Row(val id: String, val title: String, val username: String, val domain: String, val apps: List<String>, val password: Boolean, val code: Boolean)
    private fun sp(ctx: Context) = ctx.getSharedPreferences("vault_fill", Context.MODE_PRIVATE)
    fun server(ctx: Context): String? = sp(ctx).getString("server", null)

    fun write(ctx: Context, server: String, entries: List<VaultEntry>) {
        runCatching {
            val a = JSONArray()
            entries.filter { it.kind == "login" }.forEach {
                a.put(JSONObject().put("id", it.id).put("t", it.title).put("u", it.username).put("d", it.domain).put("a", JSONArray(it.apps))
                    .put("p", it.password.isNotEmpty()).put("c", it.totpSecret.isNotEmpty()).put("l", it.lastUsed))
            }
            sp(ctx).edit().putString("server", server).putString("rows", SecureStore.seal(a.toString())).apply()
        }
    }

    fun rows(ctx: Context): List<Row> = runCatching {
        val a = JSONArray(SecureStore.open(sp(ctx).getString("rows", null) ?: return emptyList()))
        (0 until a.length()).map { a.getJSONObject(it) }.sortedByDescending { it.optLong("l") }.map { o ->
            val apps = o.optJSONArray("a") ?: JSONArray()
            Row(o.getString("id"), o.optString("t"), o.optString("u"), o.optString("d"), (0 until apps.length()).map { apps.getString(it) }, o.optBoolean("p"), o.optBoolean("c"))
        }
    }.getOrDefault(emptyList())

    fun matches(rows: List<Row>, domain: String, app: String): List<Row> =
        rows.map { it to matchScore(it.domain, it.apps, domain, app) }.filter { it.second > 0 }.sortedByDescending { it.second }.map { it.first }
}
