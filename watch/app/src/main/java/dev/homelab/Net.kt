package dev.homelab

import android.content.Context
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import android.net.NetworkRequest
import android.util.Base64
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.joinAll
import kotlinx.coroutines.launch
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.sync.Semaphore
import kotlinx.coroutines.sync.withPermit
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import org.json.JSONArray
import org.json.JSONObject
import java.io.ByteArrayInputStream
import java.io.IOException
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.HttpURLConnection
import java.net.Inet4Address
import java.net.InetAddress
import java.net.URL
import java.util.concurrent.TimeUnit
import kotlin.coroutines.resume
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody

/** Settings in plain SharedPreferences. */
class Prefs(ctx: Context) {
    private val sp = ctx.getSharedPreferences("prefs", Context.MODE_PRIVATE)

    var servers: List<Server>
        get() = sp.getString("servers", null)?.let { JSONArray(it).objects().map(Server::fromJson) } ?: emptyList()
        set(v) = sp.edit().putString("servers", JSONArray(v.map { it.toJson() }).toString()).apply()

    /** 0 = off, 1 = check every 15 min, 2 = instant. */
    var alerts: Int
        get() = sp.getInt("alerts", 1)
        set(v) = sp.edit().putInt("alerts", v).apply()
    var alertsOnLte: Boolean
        get() = sp.getBoolean("alertsLte", false)
        set(v) = sp.edit().putBoolean("alertsLte", v).apply()
    /** 2026-12-02 (H10): opt-in sleep tracking - a short motion check every 15 minutes at night, sent to the server in the morning. */
    var sleepTrack: Boolean
        get() = sp.getBoolean("sleepTrack", false)
        set(v) = sp.edit().putBoolean("sleepTrack", v).apply()
    /** Night samples waiting to be uploaded: JSON array of {t (seconds), motion (0-1)}. */
    var sleepSamples: String
        get() = sp.getString("sleepSamples", "[]") ?: "[]"
        set(v) = sp.edit().putString("sleepSamples", v).apply()
    var zoom: Float
        get() = sp.getFloat("zoom", 1f)
        set(v) = sp.edit().putFloat("zoom", v).apply()
    var crownZoom: Boolean
        get() = sp.getBoolean("crownZoom", false)
        set(v) = sp.edit().putBoolean("crownZoom", v).apply()
    /** The newest "who looked at my position" entry this watch has already shown (server sequence number). */
    var lastCheckSeq: Int
        get() = sp.getInt("lastCheckSeq", 0)
        set(v) = sp.edit().putInt("lastCheckSeq", v).apply()
    /** Local copy of the check history, newest first: [{seq, name, ts}] (at most 100). */
    var checkHistory: JSONArray
        get() = runCatching { JSONArray(sp.getString("checkHistory", "[]")) }.getOrDefault(JSONArray())
        set(v) = sp.edit().putString("checkHistory", v.toString()).apply()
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

    /** A stable id for THIS watch, generated once. Sent (inside the encrypted envelope) so the
     *  server can recognise the device for the manager role and lockdown. */
    val deviceId: String
        get() = sp.getString("deviceId", null) ?: java.util.UUID.randomUUID().toString()
            .also { sp.edit().putString("deviceId", it).apply() }

    // --- Find-my-watch (the locator feature) ---------------------------------------------------
    /** Which server this watch shares its position with (empty = the first paired server). */
    var locatorServerId: String
        get() = sp.getString("locServer", "") ?: ""
        set(v) = sp.edit().putString("locServer", v).apply()
    /** Master switch for sharing the position at all. Off by default — nothing leaves the watch. */
    var sharing: Boolean
        get() = sp.getBoolean("locSharing", false)
        set(v) = sp.edit().putBoolean("locSharing", v).apply()
}

object Net {
    fun caps(ctx: Context): NetworkCapabilities? {
        val cm = ctx.getSystemService(ConnectivityManager::class.java) ?: return null
        return cm.getNetworkCapabilities(cm.activeNetwork)
    }

    fun onWifi(ctx: Context) = caps(ctx)?.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) == true

    fun onCellular(ctx: Context) = caps(ctx)?.let {
        it.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR) && !it.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) &&
            !it.hasTransport(NetworkCapabilities.TRANSPORT_BLUETOOTH)
    } == true

    /** Wear OS often keeps Wi-Fi off while the phone is near; ask for it explicitly. */
    suspend fun <T> withWifi(ctx: Context, block: suspend (Network) -> T): T? {
        val cm = ctx.getSystemService(ConnectivityManager::class.java)
        var callback: ConnectivityManager.NetworkCallback? = null
        try {
            val network = withTimeoutOrNull(20_000) {
                suspendCancellableCoroutine<Network> { cont ->
                    val cb = object : ConnectivityManager.NetworkCallback() {
                        override fun onAvailable(network: Network) {
                            if (cont.isActive) cont.resume(network)
                        }
                    }
                    callback = cb
                    cm.requestNetwork(NetworkRequest.Builder().addTransportType(NetworkCapabilities.TRANSPORT_WIFI).build(), cb)
                }
            } ?: return null
            return block(network)
        } finally {
            callback?.let { runCatching { cm.unregisterNetworkCallback(it) } }
        }
    }
}

/** Encrypted calls to one server's agent: at home straight over Wi-Fi, otherwise via its tunnel. */
class Api(private val ctx: Context, private val prefs: Prefs) {
    class HttpError(val code: Int, message: String) : IOException(message)

    // several calls run at once on the IO threads
    private val lanGood = java.util.concurrent.ConcurrentHashMap<String, Long>()
    private val lanBad = java.util.concurrent.ConcurrentHashMap<String, Long>()

    /** "wifi" or "tunnel" per server id, for the UI. */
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

    suspend fun call(
        s: Server, method: String, path: String, body: JSONObject? = null, readTimeoutMs: Int = 30_000,
    ): JSONObject? = withContext(Dispatchers.IO) {
        val bytes = body?.toString()?.toByteArray() ?: ByteArray(0)
        if (lanReachable(s)) {
            try {
                return@withContext send(s, s.lanUrl, null, method, path, bytes, readTimeoutMs).also { route(s, "wifi") }
            } catch (e: HttpError) {
                throw e
            } catch (e: IOException) {
                lanGood.remove(s.id)
                lanBad[s.id] = System.currentTimeMillis() + 120_000
            }
        }
        if (s.url.isBlank()) throw IOException("Not on home Wi-Fi, and ${s.name} has no tunnel")
        send(s, s.url, null, method, path, bytes, readTimeoutMs).also { route(s, "tunnel") }
    }

    /** Forget the cached Wi-Fi/tunnel decision so the next call checks again from scratch. */
    fun resetRoute(id: String) {
        lanGood.remove(id)
        lanBad.remove(id)
        routes.value = routes.value - id
    }

    private fun route(s: Server, r: String) {
        if (routes.value[s.id] != r) routes.value = routes.value + (s.id to r)
    }

    /** Raw envelope exchange; returns the decoded JSON body (null for 204 / empty). */
    fun send(
        s: Server, base: String, network: Network?, method: String, path: String, body: ByteArray, readTimeoutMs: Int,
    ): JSONObject? = sendRaw(s, base, network, method, path, body, readTimeoutMs).let { if (it.isEmpty()) null else JSONObject(String(it)) }

    /** The same exchange with the answer's bytes as they are - a piece of a file (audiobooks). */
    fun sendRaw(
        s: Server, base: String, network: Network?, method: String, path: String, body: ByteArray, readTimeoutMs: Int,
    ): ByteArray {
        val key = Crypto.key(s.token)
        val header = JSONObject().put("m", method).put("p", path).put("t", System.currentTimeMillis())
            .put("d", prefs.deviceId).put("n", android.os.Build.MODEL ?: "").put("k", "watch").toString()
        val (nonce, envelope) = Crypto.sealRequest(key, header, body)
        if (network == null) return sendTunnel(s, base, key, nonce, envelope, readTimeoutMs)
        val url = URL(base.trimEnd('/') + "/x")
        val c = (network.openConnection(url) as HttpURLConnection).apply {
            requestMethod = "POST"
            connectTimeout = 10_000
            readTimeout = readTimeoutMs
            doOutput = true
            setRequestProperty("Content-Type", "application/octet-stream")
            setFixedLengthStreamingMode(envelope.size)
        }
        try {
            c.outputStream.use { it.write(envelope) }
            val code = c.responseCode
            val raw = ((if (code >= 400) c.errorStream else c.inputStream) ?: ByteArrayInputStream(ByteArray(0)))
                .use { it.readBytes() }
            prefs.trafficBytes += envelope.size + raw.size + 350L
            return open(s, key, nonce, code, raw)
        } finally {
            c.disconnect()
        }
    }

    /** Through the tunnel: OkHttp, so a new tunnel name the carrier DNS can't see yet still resolves
     *  via the DNS-over-HTTPS fallback (see [FallbackDns]). */
    private fun sendTunnel(s: Server, base: String, key: ByteArray, nonce: ByteArray, envelope: ByteArray,
                           readTimeoutMs: Int): ByteArray {
        val client = FallbackDns.client.newBuilder().readTimeout(readTimeoutMs.toLong(), TimeUnit.MILLISECONDS).build()
        val req = Request.Builder().url(base.trimEnd('/') + "/x")
            .post(envelope.toRequestBody("application/octet-stream".toMediaType())).build()
        client.newCall(req).execute().use { resp ->
            val raw = resp.body?.bytes() ?: ByteArray(0)
            prefs.trafficBytes += envelope.size + raw.size + 350L
            return open(s, key, nonce, resp.code, raw)
        }
    }

    private fun open(s: Server, key: ByteArray, nonce: ByteArray, code: Int, raw: ByteArray): ByteArray {
        if (code == 401) throw HttpError(401, "${s.name} rejected this watch: pair it again")
        if (code != 200) throw HttpError(code, if (code == 502 || code == 530) "${s.name}: offline or new tunnel address" else "HTTP $code")
        val (head, data) = Crypto.openResponse(key, nonce, raw)
        val status = JSONObject(head).optInt("s", 500)
        if (status >= 400) {
            val detail = runCatching { JSONObject(String(data)).optString("detail") }.getOrNull()
            throw HttpError(status, if (detail.isNullOrBlank()) "Error $status" else detail)
        }
        return if (status == 204) ByteArray(0) else data
    }

    /** Does this server answer at its home address on this exact network? Asked once per download,
     *  so no cache: a download holds its own Wi-Fi request (the watch's default link is often the
     *  phone's Bluetooth, far too slow for an audiobook). */
    fun lanOn(s: Server, network: Network): Boolean {
        if (s.lanUrl.isBlank()) return false
        return runCatching {
            val c = network.openConnection(URL("${s.lanUrl}/lan/hello")) as HttpURLConnection
            c.connectTimeout = 2_500
            c.readTimeout = 2_500
            try {
                JSONObject(c.inputStream.use { String(it.readBytes()) }).optString("fp") == s.id
            } finally {
                c.disconnect()
            }
        }.getOrDefault(false)
    }
}

/** Finding agents on the Wi-Fi, pairing, refreshing a tunnel address, Wake-on-LAN. */
object Lan {
    const val PORT = 8791
    val status = MutableStateFlow<String?>(null)

    class Found(val base: String, val hello: JSONObject) {
        val name: String get() = hello.optString("name").ifBlank { base.substringAfter("//").substringBefore(':') }
        val fingerprint: String get() = hello.optString("fp")
        val pairable: Boolean get() = hello.optString("salt").isNotBlank()
    }

    private suspend fun hello(net: Network?, base: String, timeoutMs: Int): JSONObject? = withContext(Dispatchers.IO) {
        runCatching {
            val c = (net?.openConnection(URL("$base/lan/hello")) ?: URL("$base/lan/hello").openConnection()) as HttpURLConnection
            c.connectTimeout = timeoutMs
            c.readTimeout = timeoutMs + 1_000
            try {
                JSONObject(c.inputStream.use { String(it.readBytes()) }).takeIf { it.optString("app") == "homelab-watch" }
            } finally {
                c.disconnect()
            }
        }.getOrNull()
    }

    /** Every agent on the watch's /24 (or the first one matching [fingerprint]). */
    suspend fun scan(ctx: Context, net: Network, fingerprint: String? = null, hint: String = ""): List<Found> {
        if (hint.isNotBlank()) {
            hello(net, hint, 1_500)?.takeIf { fingerprint == null || it.optString("fp") == fingerprint }?.let {
                if (fingerprint != null) return listOf(Found(hint, it))
            }
        }
        val cm = ctx.getSystemService(ConnectivityManager::class.java)
        val own = cm.getLinkProperties(net)?.linkAddresses?.map { it.address }?.filterIsInstance<Inet4Address>()
            ?.firstOrNull() ?: return emptyList()
        val b = own.address.map { it.toInt() and 0xff }
        val found = java.util.concurrent.ConcurrentLinkedQueue<Found>()
        val first = CompletableDeferred<Unit>()
        val gate = Semaphore(40)
        coroutineScope {
            (1..254).filter { it != b[3] }.map { host ->
                launch {
                    gate.withPermit {
                        if (fingerprint != null && first.isCompleted) return@withPermit
                        val base = "http://${b[0]}.${b[1]}.${b[2]}.$host:$PORT"
                        hello(net, base, 700)?.let {
                            if (fingerprint == null || it.optString("fp") == fingerprint) {
                                found.add(Found(base, it))
                                first.complete(Unit)
                            }
                        }
                    }
                }
            }.joinAll()
        }
        return found.sortedBy { it.name }
    }

    suspend fun discover(ctx: Context): List<Found>? {
        status.value = "Turning on Wi-Fi…"
        try {
            return Net.withWifi(ctx) { net ->
                status.value = "Looking for servers…"
                scan(ctx, net)
            }
        } finally {
            status.value = null
        }
    }

    /** Look at a server by its address (its tunnel, or http://ip:8791) so it can be paired with the five
     *  words - at home or away. A tunnel (https) address needs no Wi-Fi, so it works over Bluetooth too. */
    suspend fun lookup(ctx: Context, address: String): Found {
        var base = address.trim().trimEnd('/')
        if (base.isBlank()) throw IOException("Enter the address first")
        if (!base.startsWith("http")) base = if (Regex("^[0-9.]+(:[0-9]+)?$").matches(base)) "http://$base" else "https://$base"
        if (Regex("^http://[0-9.]+$").matches(base)) base += ":8791"
        val h = if (base.startsWith("https")) hello(null, base, 8_000)
        else Net.withWifi(ctx) { net -> hello(net, base, 5_000) }
        return Found(base, h ?: throw IOException("No homelab answers at $base"))
    }

    /** Pairs with [found] using the five words its install printed. Returns the new server. */
    suspend fun pair(ctx: Context, found: Found, words: String): Server =
        if (found.base.startsWith("https")) pairOn(null, found, words)
        else Net.withWifi(ctx) { net -> pairOn(net, found, words) } ?: throw IOException("Couldn't turn on Wi-Fi")

    private suspend fun pairOn(net: Network?, found: Found, words: String): Server {
        val salt = found.hello.optString("salt")
        if (salt.isBlank()) throw IOException("Pairing isn't open: run ./pair.sh on ${found.name}")
        status.value = "Checking the words…"
        try {
            val normalized = words.lowercase().split(Regex("[^a-z]+")).filter { it.isNotBlank() }.joinToString("-")
            val key = withContext(Dispatchers.Default) {
                Crypto.pbkdf2(normalized, Base64.decode(salt, Base64.DEFAULT), found.hello.optInt("it", 200_000))
            }
            val proof = Crypto.hex(Crypto.hmac(key, "pair-request".toByteArray()))
            val reply = withContext(Dispatchers.IO) {
                val c = (net?.openConnection(URL("${found.base}/lan/pair")) ?: URL("${found.base}/lan/pair").openConnection()) as HttpURLConnection
                c.requestMethod = "POST"
                c.doOutput = true
                c.connectTimeout = 5_000
                c.readTimeout = 10_000
                c.setRequestProperty("Content-Type", "application/json")
                // Ask for this watch's OWN key (bound to its device id) instead of the shared token.
                val device = JSONObject().put("d", Repo.prefs.deviceId).put("n", android.os.Build.MODEL ?: "").put("k", "watch")
                c.outputStream.use { it.write(JSONObject().put("proof", proof).put("device", device).toString().toByteArray()) }
                try {
                    if (c.responseCode != 200) null else JSONObject(c.inputStream.use { String(it.readBytes()) })
                } finally {
                    c.disconnect()
                }
            } ?: throw IOException("Those words didn't match (\"$words\")")
            val box = Base64.decode(reply.getString("box"), Base64.DEFAULT)
            val secret = JSONObject(String(Crypto.decrypt(key, box.copyOfRange(0, 12), box.copyOfRange(12, box.size), "pair".toByteArray())))
            val token = secret.getString("token")
            return Server(
                // id = the PC's fingerprint (what /lan/hello shows), not the key's, so Wi-Fi recognition works.
                id = secret.optString("fp").ifBlank { Crypto.fingerprint(token) }, name = secret.optString("name", found.name), token = token,
                url = secret.optString("url").ifBlank { if (found.base.startsWith("https")) found.base else "" },
                lanUrl = if (found.base.startsWith("https")) "" else found.base, mac = secret.optString("mac"), broadcast = secret.optString("bc"),
            )
        } finally {
            status.value = null
        }
    }

    /** New tunnel address (and Wi-Fi address) for a paired server. Null if not found. */
    suspend fun refresh(ctx: Context, s: Server): Server? = Net.withWifi(ctx) { net ->
        val found = scan(ctx, net, s.id, s.lanUrl).firstOrNull() ?: return@withWifi null
        val withLan = s.copy(lanUrl = found.base)
        // empty while the tunnel is restarting: keep the saved address then, like the phone app
        val url = runCatching {
            withContext(Dispatchers.IO) {
                Repo.api.send(withLan, found.base, net, "GET", "/v1/tunnel", ByteArray(0), 10_000)?.optString("url")
            }
        }.getOrNull()
        withLan.copy(url = url.orEmpty().ifBlank { s.url })
    }

    /**
     * Wake-on-LAN: the magic packet (6×FF + 16× MAC) as a UDP broadcast on the Wi-Fi.
     * Only works at home; the server's network card and BIOS must have Wake-on-LAN on.
     */
    suspend fun wake(ctx: Context, s: Server): String {
        val mac = s.mac.split(':', '-').mapNotNull { it.toIntOrNull(16)?.toByte() }
        if (mac.size != 6) return "Unknown network address for ${s.name}"
        val packet = ByteArray(6) { 0xFF.toByte() } + (0 until 16).flatMap { mac }.toByteArray()
        return Net.withWifi(ctx) { net ->
            var sent = false
            withContext(Dispatchers.IO) {
                // One unreachable address must not stop the other, nor crash the button that asked for this.
                runCatching {
                    DatagramSocket().use { socket ->
                        net.bindSocket(socket)
                        socket.broadcast = true
                        val targets = listOfNotNull(s.broadcast.takeIf { it.isNotBlank() }, "255.255.255.255")
                        repeat(3) {
                            for (t in targets) for (port in listOf(9, 7)) {
                                runCatching { socket.send(DatagramPacket(packet, packet.size, InetAddress.getByName(t), port)) }
                                    .onSuccess { sent = true }
                            }
                        }
                    }
                }
            }
            if (sent) "Wake-up sent to ${s.name}" else "Couldn't send the wake-up"
        } ?: "Wake needs the home Wi-Fi"
    }
}
