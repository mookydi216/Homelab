package dev.homelab.finder

import android.content.Context
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.util.Base64
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.joinAll
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Semaphore
import kotlinx.coroutines.sync.withPermit
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.io.IOException
import java.net.HttpURLConnection
import java.util.concurrent.TimeUnit
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import java.net.Inet4Address
import java.net.URL

class Prefs(ctx: Context) {
    private val sp = ctx.getSharedPreferences("prefs", Context.MODE_PRIVATE)

    var servers: List<Server>
        get() = sp.getString("servers", null)?.let { JSONArray(it).objects().map(Server::fromJson) } ?: emptyList()
        set(v) = sp.edit().putString("servers", JSONArray(v.map { it.toJson() }).toString()).apply()

    /** 0 = off, 1 = every 15 min, 2 = instant. */
    var alerts: Int
        get() = sp.getInt("alerts", 1)
        set(v) = sp.edit().putInt("alerts", v).apply()
    var trafficBytes: Long
        get() = sp.getLong("traffic", 0)
        set(v) = sp.edit().putLong("traffic", v).apply()

    /** Install updates the server offers by itself (checked every few hours on Wi-Fi). */
    var autoUpdate: Boolean
        get() = sp.getBoolean("autoUpdate", true)
        set(v) = sp.edit().putBoolean("autoUpdate", v).apply()
    var lastUpdateCheck: Long
        get() = sp.getLong("lastUpdateCheck", 0)
        set(v) = sp.edit().putLong("lastUpdateCheck", v).apply()

    /** Stable id for THIS phone, generated once. Sent inside the encrypted envelope so the server can
     *  recognise the device (manager role, lockdown). */
    val deviceId: String
        get() = sp.getString("deviceId", null) ?: java.util.UUID.randomUUID().toString()
            .also { sp.edit().putString("deviceId", it).apply() }
}

object Net {
    fun onWifi(ctx: Context): Boolean {
        val cm = ctx.getSystemService(ConnectivityManager::class.java) ?: return false
        return cm.getNetworkCapabilities(cm.activeNetwork)?.let {
            it.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) || it.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET)
        } == true
    }

    fun ownIpv4(ctx: Context): Inet4Address? {
        val cm = ctx.getSystemService(ConnectivityManager::class.java) ?: return null
        return cm.getLinkProperties(cm.activeNetwork)?.linkAddresses?.map { it.address }
            ?.filterIsInstance<Inet4Address>()?.firstOrNull()
    }
}

/** Encrypted calls to a server's agent: at home over Wi-Fi, otherwise via its tunnel. */
class Api(private val ctx: Context, private val prefs: Prefs) {
    class HttpError(val code: Int, message: String) : IOException(message)

    // several calls can run at once on the IO threads
    private val lanGood = java.util.concurrent.ConcurrentHashMap<String, Long>()
    private val lanBad = java.util.concurrent.ConcurrentHashMap<String, Long>()
    val routes = MutableStateFlow<Map<String, String>>(emptyMap())

    private fun lanReachable(s: Server): Boolean {
        if (s.lanUrl.isBlank() || !Net.onWifi(ctx)) return false
        val now = System.currentTimeMillis()
        if (now < (lanGood[s.id] ?: 0)) return true
        if (now < (lanBad[s.id] ?: 0)) return false
        val ok = runCatching {
            val c = URL("${s.lanUrl}/lan/hello").openConnection() as HttpURLConnection
            c.connectTimeout = 1_200
            c.readTimeout = 1_500
            try {
                JSONObject(c.inputStream.use { String(it.readBytes()) }).optString("fp") == s.id
            } finally {
                c.disconnect()
            }
        }.getOrDefault(false)
        if (ok) lanGood[s.id] = now + 120_000 else lanBad[s.id] = now + 120_000
        return ok
    }

    suspend fun call(s: Server, method: String, path: String, body: JSONObject? = null,
                     readTimeoutMs: Int = 30_000, session: String? = null): JSONObject? =
        routed(s, readTimeoutMs) { base, t -> send(s, base, method, path, body?.toString()?.toByteArray() ?: ByteArray(0), t, session) }

    private suspend fun <T> routed(s: Server, timeout: Int, block: (String, Int) -> T): T =
        withContext(Dispatchers.IO) {
            if (lanReachable(s)) {
                try {
                    return@withContext block(s.lanUrl, timeout).also { route(s, "Wi-Fi") }
                } catch (e: HttpError) {
                    throw e
                } catch (e: IOException) {
                    lanGood.remove(s.id)
                    lanBad[s.id] = System.currentTimeMillis() + 120_000
                }
            }
            if (s.url.isBlank()) throw IOException("Not on home Wi-Fi, and ${s.name} has no tunnel")
            block(s.url, timeout).also { route(s, "Tunnel") }
        }

    fun resetRoute(id: String) {
        lanGood.remove(id)
        lanBad.remove(id)
        routes.value = routes.value - id
    }

    private fun route(s: Server, r: String) {
        if (routes.value[s.id] != r) routes.value = routes.value + (s.id to r)
    }

    private fun header(method: String, path: String, session: String?): String =
        JSONObject().put("m", method).put("p", path).put("t", System.currentTimeMillis())
            .put("d", prefs.deviceId).put("n", android.os.Build.MODEL ?: "").put("k", "finder").also { if (session != null) it.put("ps", session) }.toString()

    /** One sealed exchange. Returns the decrypted response body bytes (empty for 204); throws on error. */
    private fun exchange(s: Server, base: String, method: String, path: String, body: ByteArray,
                         readTimeoutMs: Int, session: String?): ByteArray {
        val key = Crypto.key(s.token)
        val (nonce, envelope) = Crypto.sealRequest(key, header(method, path, session), body)
        // OkHttp (not HttpURLConnection) so a tunnel name the phone's DNS can't see yet still
        // resolves via the DNS-over-HTTPS fallback — see FallbackDns.
        val client = FallbackDns.client.newBuilder().readTimeout(readTimeoutMs.toLong(), TimeUnit.MILLISECONDS).build()
        val req = Request.Builder()
            .url(base.trimEnd('/') + "/x")
            .post(envelope.toRequestBody("application/octet-stream".toMediaType()))
            .build()
        client.newCall(req).execute().use { resp ->
            val code = resp.code
            val raw = resp.body?.bytes() ?: ByteArray(0)
            prefs.trafficBytes += envelope.size + raw.size + 350L
            if (code == 401) throw HttpError(401, "${s.name} rejected this phone: pair it again")
            if (code != 200) throw HttpError(code, if (code == 502 || code == 530) "${s.name}: offline or new tunnel address" else "HTTP $code")
            val (head, data) = Crypto.openResponse(key, nonce, raw)
            val status = JSONObject(head).optInt("s", 500)
            if (status >= 400) {
                val detail = runCatching { JSONObject(String(data)).optString("detail") }.getOrNull()
                throw HttpError(status, if (detail.isNullOrBlank()) "Error $status" else detail)
            }
            return if (status == 204) ByteArray(0) else data
        }
    }

    fun send(s: Server, base: String, method: String, path: String, body: ByteArray,
             readTimeoutMs: Int, session: String? = null): JSONObject? {
        val data = exchange(s, base, method, path, body, readTimeoutMs, session)
        return if (data.isEmpty()) null else JSONObject(String(data))
    }
}

/** Finding agents on the home network, pairing, new tunnel addresses. */
object Lan {
    const val PORT = 8791
    val status = MutableStateFlow<String?>(null)

    class Found(val base: String, val hello: JSONObject) {
        val name: String get() = hello.optString("name").ifBlank { base.substringAfter("//").substringBefore(':') }
        val fingerprint: String get() = hello.optString("fp")
        val pairable: Boolean get() = hello.optString("salt").isNotBlank()
    }

    private fun hello(base: String, timeoutMs: Int): JSONObject? = runCatching {
        val c = URL("$base/lan/hello").openConnection() as HttpURLConnection
        c.connectTimeout = timeoutMs
        c.readTimeout = timeoutMs + 1_000
        try {
            JSONObject(c.inputStream.use { String(it.readBytes()) }).takeIf { it.optString("app") == "homelab-watch" }
        } finally {
            c.disconnect()
        }
    }.getOrNull()

    /** Look at a server by its address (its tunnel, or http://ip:8791) so it can be paired with the five
     *  words - at home or away. Same pairing as the Wi-Fi scan; nothing but the words is trusted. */
    suspend fun lookup(address: String): Found = withContext(Dispatchers.IO) {
        var base = address.trim().trimEnd('/')
        if (base.isBlank()) throw IOException("Type the server's address first")
        if (!base.startsWith("http")) base = if (Regex("^[0-9.]+(:[0-9]+)?$").matches(base)) "http://$base" else "https://$base"
        // a domain typed with http:// (e.g. http://home.example.com) is the tunnel: it only answers over https
        if (Regex("^http://[A-Za-z0-9-]+(\\.[A-Za-z0-9-]+)+$").matches(base) && !Regex("^http://[0-9.]+$").matches(base) && !base.endsWith(".local"))
            base = "https://" + base.removePrefix("http://")
        if (Regex("^http://[0-9.]+$").matches(base)) base += ":$PORT"
        val h = hello(base, 8_000) ?: throw IOException("No homelab answers at $base")
        Found(base, h)
    }

    suspend fun scan(ctx: Context, fingerprint: String? = null, hint: String = ""): List<Found> = withContext(Dispatchers.IO) {
        if (!Net.onWifi(ctx)) throw IOException("Connect the phone to your home Wi-Fi first")
        if (fingerprint != null && hint.isNotBlank()) {
            hello(hint, 1_500)?.takeIf { it.optString("fp") == fingerprint }?.let { return@withContext listOf(Found(hint, it)) }
        }
        val own = Net.ownIpv4(ctx) ?: return@withContext emptyList()
        val b = own.address.map { it.toInt() and 0xff }
        val found = java.util.concurrent.ConcurrentLinkedQueue<Found>()
        val first = CompletableDeferred<Unit>()
        val gate = Semaphore(48)
        status.value = "Scanning ${b[0]}.${b[1]}.${b[2]}.0/24…"
        try {
            coroutineScope {
                (1..254).filter { it != b[3] }.map { host ->
                    launch {
                        gate.withPermit {
                            if (fingerprint != null && first.isCompleted) return@withPermit
                            val base = "http://${b[0]}.${b[1]}.${b[2]}.$host:$PORT"
                            hello(base, 700)?.let {
                                if (fingerprint == null || it.optString("fp") == fingerprint) {
                                    found.add(Found(base, it))
                                    first.complete(Unit)
                                }
                            }
                        }
                    }
                }.joinAll()
            }
        } finally {
            status.value = null
        }
        found.sortedBy { it.name }
    }

    suspend fun pair(found: Found, words: String): Server = withContext(Dispatchers.IO) {
        val salt = found.hello.optString("salt")
        if (salt.isBlank()) throw IOException("Pairing isn't open: run ./pair.sh on ${found.name}")
        status.value = "Checking the words…"
        try {
            val normalized = words.lowercase().split(Regex("[^a-z]+")).filter { it.isNotBlank() }.joinToString("-")
            val key = Crypto.pbkdf2(normalized, Base64.decode(salt, Base64.DEFAULT), found.hello.optInt("it", 200_000))
            val proof = Crypto.hex(Crypto.hmac(key, "pair-request".toByteArray()))
            val c = URL("${found.base}/lan/pair").openConnection() as HttpURLConnection
            c.requestMethod = "POST"
            c.doOutput = true
            c.connectTimeout = 5_000
            c.readTimeout = 10_000
            c.setRequestProperty("Content-Type", "application/json")
            // Ask for the location-only key: this app never holds the full-access one.
            c.outputStream.use { it.write(JSONObject().put("proof", proof).put("scope", "locator").toString().toByteArray()) }
            val reply = try {
                if (c.responseCode != 200) null else JSONObject(c.inputStream.use { String(it.readBytes()) })
            } finally {
                c.disconnect()
            } ?: throw IOException("Those words didn't match")
            val box = Base64.decode(reply.getString("box"), Base64.DEFAULT)
            val secret = JSONObject(String(Crypto.decrypt(key, box.copyOfRange(0, 12), box.copyOfRange(12, box.size), "pair".toByteArray())))
            val token = secret.getString("token")
            // id = the PC's main fingerprint (what /lan/hello shows), so Wi-Fi recognition still works
            Server(secret.optString("fp").ifBlank { Crypto.fingerprint(token) }, secret.optString("name", found.name), token,
                secret.optString("url").ifBlank { if (found.base.startsWith("https")) found.base else "" },
                if (found.base.startsWith("https")) "" else found.base, secret.optString("mac"), secret.optString("bc"))
        } finally {
            status.value = null
        }
    }

    suspend fun refresh(ctx: Context, s: Server): Server? {
        val found = runCatching { scan(ctx, s.id, s.lanUrl).firstOrNull() }.getOrNull() ?: return null
        val withLan = s.copy(lanUrl = found.base)
        // empty while the tunnel is restarting: keep the saved address then, like the phone app
        val url = runCatching { withContext(Dispatchers.IO) { Repo.api.send(withLan, found.base, "GET", "/v1/tunnel", ByteArray(0), 10_000)?.optString("url") } }.getOrNull()
        return withLan.copy(url = url.orEmpty().ifBlank { s.url })
    }
}
