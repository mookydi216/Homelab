package dev.homelab.phone

import android.content.Context
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.util.Base64
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.joinAll
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Semaphore
import kotlinx.coroutines.sync.withPermit
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.io.ByteArrayInputStream
import java.io.IOException
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.HttpURLConnection
import java.util.concurrent.TimeUnit
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import java.net.Inet4Address
import java.net.InetAddress
import java.net.SocketTimeoutException
import java.net.URL
import java.util.concurrent.ConcurrentHashMap

class Prefs(ctx: Context) {
    private val sp = ctx.getSharedPreferences("prefs", Context.MODE_PRIVATE)

    /** Paired servers, tokens included: kept sealed by [SecureStore] (I5). */
    var servers: List<Server>
        get() {
            val stored = sp.getString("servers", null) ?: return emptyList()
            val plain = runCatching { SecureStore.open(stored) }.getOrElse {
                android.util.Log.w("Prefs", "can't open the saved servers (Keystore key gone?) - pair again", it)
                return emptyList()
            }
            val list = JSONArray(plain).objects().map(Server::fromJson)
            if (!SecureStore.isSealed(stored)) servers = list  // saved by an older version in the clear: seal it now
            return list
        }
        set(v) = sp.edit().putString("servers", SecureStore.seal(JSONArray(v.map { it.toJson() }).toString())).apply()

    /** 0 = off, 1 = every 15 min, 2 = instant (own connection), 3 = push (UnifiedPush, F1). */
    var alerts: Int
        get() = sp.getInt("alerts", 1)
        set(v) = sp.edit().putInt("alerts", v).apply()
    // PHONE-11: traffic bytes are incremented on every sealed request; keep the running total in memory and
    // write SharedPreferences at most once per flush window (or when the app goes to the background).
    private val trafficLock = Any()
    private var trafficMem: Long? = null
    private var lastTrafficFlush = 0L
    var trafficBytes: Long
        get() = synchronized(trafficLock) { trafficMem ?: sp.getLong("traffic", 0).also { trafficMem = it } }
        set(v) = synchronized(trafficLock) {
            trafficMem = v
            sp.edit().putLong("traffic", v).apply()
            lastTrafficFlush = System.currentTimeMillis()
        }

    fun addTraffic(bytes: Long) = synchronized(trafficLock) {
        val total = (trafficMem ?: sp.getLong("traffic", 0)) + bytes
        trafficMem = total
        val now = System.currentTimeMillis()
        if (trafficFlushDue(now, lastTrafficFlush)) {
            sp.edit().putLong("traffic", total).apply()
            lastTrafficFlush = now
        }
    }

    fun flushTraffic() = synchronized(trafficLock) {
        trafficMem?.let {
            sp.edit().putLong("traffic", it).apply()
            lastTrafficFlush = System.currentTimeMillis()
        }
    }

    /** Install updates the server offers by itself (checked every few hours on Wi-Fi). */
    var autoUpdate: Boolean
        get() = sp.getBoolean("autoUpdate", true)
        set(v) = sp.edit().putBoolean("autoUpdate", v).apply()

    /** 2026-12-17 (owner: "the main app doesn't detect and download new updates by itself"): automatic updates used to
     *  wait for Wi-Fi, so a phone on mobile data through the tunnel never updated. Off by default now; a switch brings it back. */
    var updateWifiOnly: Boolean
        get() = sp.getBoolean("updateWifiOnly", false)
        set(v) = sp.edit().putBoolean("updateWifiOnly", v).apply()

    /** Owner 2026-11-29: default download quality (DownloadQuality.*), one for films and one for series/anime. */
    fun dlQuality(film: Boolean): String? = sp.getString(if (film) "dlQualityFilm" else "dlQualitySeries", null)
    fun setDlQuality(film: Boolean, q: String) = sp.edit().putString(if (film) "dlQualityFilm" else "dlQualitySeries", q).apply()

    /** Owner 2026-11-26: opt-in, device-local Tailscale auto turn-on (never auto-disconnect). */
    var autoTailscale: Boolean
        get() = sp.getBoolean("autoTailscale", false)
        set(v) = sp.edit().putBoolean("autoTailscale", v).apply()
    fun lastAutoTailscale(sid: String): Long = sp.getLong("autoTsAt:$sid", 0L)
    fun noteAutoTailscale(sid: String, at: Long = System.currentTimeMillis()) =
        sp.edit().putLong("autoTsAt:$sid", at).apply()

    var lastUpdateCheck: Long
        get() = sp.getLong("lastUpdateCheck", 0)
        set(v) = sp.edit().putLong("lastUpdateCheck", v).apply()

    /** Stable id for THIS phone, generated once. Sent inside the encrypted envelope so the server can
     *  recognise the device (manager role, lockdown). */
    @Volatile private var cachedDeviceId: String? = null
    val deviceId: String
        get() = cachedDeviceId ?: (sp.getString("deviceId", null) ?: java.util.UUID.randomUUID().toString()
            .also { sp.edit().putString("deviceId", it).apply() }).also { cachedDeviceId = it }

    /** 2026-11-23 (owner: "join all the apps into one device"): a mini app takes the full app's device id. */
    fun adoptDeviceId(id: String) {
        if (id.isBlank()) return
        cachedDeviceId = id
        if (sp.getString("deviceId", null) != id) sp.edit().putString("deviceId", id).apply()
    }
}

/** Same DNS/pool as the base client, only the read timeout differs. */
internal fun okHttpClientFor(base: okhttp3.OkHttpClient, readTimeoutMs: Int): okhttp3.OkHttpClient =
    base.newBuilder().readTimeout(readTimeoutMs.toLong(), TimeUnit.MILLISECONDS).build()

/** PHONE-11: a running counter is flushed at most every 10 s; the Settings page still sees the exact total. */
private const val TRAFFIC_FLUSH_MS = 10_000L
internal fun trafficFlushDue(now: Long, lastFlush: Long): Boolean = now - lastFlush >= TRAFFIC_FLUSH_MS

object Net {
    /**
     * The real Wi-Fi / Ethernet network, looked for among ALL networks and never the Protection VPN: while that VPN is on
     * it is the "active" network (address 10.111.0.2), so asking the active one made other apps scan the wrong subnet
     * and decide they were not on Wi-Fi - and pairing then found nothing.
     */
    private fun lan(cm: ConnectivityManager): android.net.Network? {
        return cm.allNetworks.firstOrNull { n ->
            cm.getNetworkCapabilities(n)?.let { c ->
                !c.hasTransport(NetworkCapabilities.TRANSPORT_VPN) &&
                    (c.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) || c.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET))
            } == true
        }
    }

    fun onWifi(ctx: Context): Boolean {
        val cm = ctx.getSystemService(ConnectivityManager::class.java) ?: return false
        return lan(cm) != null || hotspotIpv4() != null
    }

    fun ownIpv4(ctx: Context): Inet4Address? {
        val cm = ctx.getSystemService(ConnectivityManager::class.java) ?: return null
        val n = lan(cm)
        if (n == null) hotspotIpv4()?.let { return it }   // the phone IS the Wi-Fi (hotspot): scan its own subnet
        return cm.getLinkProperties(n ?: cm.activeNetwork)?.linkAddresses?.map { it.address }
            ?.filterIsInstance<Inet4Address>()?.firstOrNull()
    }

    /** WorkManager network rule for transfers from the server: unmetered Wi-Fi normally; while this phone shares a
     *  hotspot (the server on it), no rule - the transfer uses the hotspot link, not mobile data ([localOk] checks). */
    fun localWork(ctx: Context): androidx.work.NetworkType =
        if (hotspotIpv4() != null && ctx.getSystemService(ConnectivityManager::class.java)?.let { lan(it) } == null)
            androidx.work.NetworkType.NOT_REQUIRED else androidx.work.NetworkType.UNMETERED

    /** May a big transfer from [server] run now? On a hotspot only when the server answers on the local network. */
    suspend fun localOk(ctx: Context, server: String): Boolean {
        val cm = ctx.getSystemService(ConnectivityManager::class.java) ?: return false
        if (lan(cm) != null) return true
        val s = Repo.server(server) ?: return false
        if (hotspotIpv4() == null) return false
        if (Repo.api.probeLan(s)) { Repo.api.preferLan(s); return true }
        val fresh = runCatching { Lan.refresh(ctx, s) }.getOrNull() ?: return false
        if (fresh != s) Repo.saveServer(fresh)
        Repo.api.preferLan(fresh)
        return true
    }

    private val HOTSPOT_IFACE = Regex("^(ap|swlan|softap|wlan[1-9]|wigig|rndis|usb)")

    /**
     * 2026-12-07 (owner: "make sure the server can work offline only through a local Wi-Fi connection"). When this phone
     * shares its own hotspot and the server joined it, Android lists no Wi-Fi network for the phone, so the app never
     * looked for the server nearby and needed the internet tunnel. The hotspot's own interface (ap0, swlan0, wlan1,
     * softap...) with a private address counts as the local network now.
     */
    fun hotspotIpv4(): Inet4Address? = runCatching {
        java.net.NetworkInterface.getNetworkInterfaces().toList()
            .filter { HOTSPOT_IFACE.containsMatchIn(it.name) && it.isUp && !it.isLoopback }
            .flatMap { it.inetAddresses.toList() }
            .filterIsInstance<Inet4Address>()
            .firstOrNull { it.isSiteLocalAddress }
    }.getOrNull()
}

/** Mirror of the server's tunnel_guard.py: what may NOT go through the Cloudflare tunnel (checked here too so nothing is sent).
 *  The server decides per KIND (books, photos, videos, ...) what may use the free tunnel; this phone keeps a copy ([allowed]),
 *  refreshed from the server, and waits for Wi-Fi/Tailscale instead of sending anything the server would refuse. */
object TunnelRule {
    const val CODE = 403
    const val MESSAGE = "Waiting for home Wi-Fi or Tailscale: this kind of file doesn't use the free tunnel (see Auto-sync > Tunnel rules)"
    const val VIDEO_MESSAGE = "Videos don't use the free tunnel: waiting for home Wi-Fi or Tailscale"
    const val OK = 0
    const val HEAVY = 1
    const val VIDEO = 2
    private const val BODY_MAX = 1024 * 1024
    /** id to label, in the order of the settings list (same ids as the server's tunnel_guard.CATEGORIES). */
    val KINDS = listOf("books" to "Books (PDF, EPUB, comics, text)", "documents" to "Documents (Office files, notes, small files)",
        "photos" to "Photos and pictures", "audio" to "Music and audio files", "videos" to "Videos and video streams",
        "archives" to "Zip and other archives", "apps" to "Apps and installers (APK, EXE)", "disks" to "Disk images (ISO, IMG)",
        "sync" to "Photo/camera sync traffic", "big" to "Any other big request or answer")
    val DEFAULT = setOf("books", "documents")
    private val pathKind = listOf("/v1/sync/chunk" to "sync", "/v1/camera/download" to "sync", "/v1/cloud/zip" to "archives",
        "/v1/webfiles/zip" to "archives", "/v1/media/video" to "videos", "/ui/m/" to "videos", "/v1/library/video/" to "videos",
        "/v1/app/download" to "apps", "/v1/app/desktop/file" to "apps", "/v1/manager/apps/upload" to "apps",
        "/v1/ai/chat/attachment" to "big", "/v1/jellyfin/play/" to "videos",
        "/v1/jellyfin/download/" to "videos")  // 1 GB chat files obey the owner's Tunnel rules, like other big uploads
    private val uploads = listOf("/v1/upload", "/v1/webfiles/upload")
    /** Paths that should ask for Tailscale when the owner opted in, even when their kind may use the tunnel.
     *  Movies/episodes, anime/series screens, manga chapters and audiobooks all get the same automatic route. */
    private val autoPrefixes = listOf("/v1/jellyfin/play/", "/v1/jellyfin/download/", "/ui/m/", "/v1/media/video/",
        "/v1/manga/", "/v1/anime", "/v1/arr/", "/v1/books/", "/v1/audio/", "/v1/audiobook/", "/v1/audiobooks/")
    private val autoRead = Regex("^/v1/library/[^/]+/[^/]+/(read|page|audio_read|cover)([?]|$)")
    private val libraryUpload = Regex("^/v1/library/[^/]+/upload")
    private val nameParams = setOf("path", "name", "rel")
    private val light = Regex("^/v1/(media/thumb|webfiles/thumb|files/thumb|immich/|camera/thumb/|photos/|albums/[^/]+/thumb)")
    private val extKind: Map<String, String> = buildMap {
        mapOf("books" to "pdf epub mobi azw azw3 cbz cbr djvu fb2 lit",
            "documents" to "txt md rtf doc docx odt xls xlsx ods ppt pptx odp csv json xml html htm",
            "photos" to "jpg jpeg png gif webp heic heif avif bmp tif tiff raw dng cr2 cr3 nef arw orf rw2",
            "audio" to "mp3 flac wav m4a m4b aac ogg opus wma",
            "videos" to "mp4 m4v mov mkv avi webm wmv flv mpg mpeg ts m2ts 3gp ogv",
            "archives" to "zip 7z rar tar gz tgz bz2 xz", "apps" to "apk exe msi dmg", "disks" to "iso img vhd vhdx vmdk")
            .forEach { (k, v) -> v.split(" ").forEach { put(it, k) } }
    }

    @Volatile var allowed: Set<String> = DEFAULT
    /** True when anything beyond books/documents may use the tunnel (the old single switch). */
    val force: Boolean get() = allowed.any { it !in DEFAULT }
    private const val KEY = "tunnel_allowed"
    private const val OLD_KEY = "force_tunnel"

    fun load(ctx: Context) {
        val p = ctx.getSharedPreferences("prefs", Context.MODE_PRIVATE)
        allowed = when {
            p.contains(KEY) -> p.getString(KEY, "").orEmpty().split(',').filter { k -> KINDS.any { it.first == k } }.toSet()
            p.getBoolean(OLD_KEY, false) -> KINDS.map { it.first }.toSet() - "videos"   // the old "allow big files" switch
            else -> DEFAULT
        }
    }
    fun setAllowed(ctx: Context, kinds: Set<String>) {
        allowed = kinds.filter { k -> KINDS.any { it.first == k } }.toSet()
        ctx.getSharedPreferences("prefs", Context.MODE_PRIVATE).edit().putString(KEY, allowed.joinToString(",")).apply()
    }
    /** The old one-switch call: on = every kind except videos, off = books and documents only. */
    fun set(ctx: Context, on: Boolean) = setAllowed(ctx, if (on) KINDS.map { it.first }.toSet() - "videos" else DEFAULT)

    private fun ext(name: String): String = name.substringAfterLast('/').let { n -> if ('.' in n) n.substringAfterLast('.').lowercase() else "" }

    /** OK, HEAVY (a kind that isn't allowed) or VIDEO (videos that aren't allowed). */
    fun kind(pathAndQuery: String, bodySize: Int): Int {
        val path = pathAndQuery.substringBefore('?')
        if (light.containsMatchIn(path)) return OK
        if (bodySize > BODY_MAX && "big" !in allowed) return HEAVY
        val files = pathAndQuery.substringAfter('?', "").split('&').filter { it.substringBefore('=') in nameParams }
            .map { java.net.URLDecoder.decode(it.substringAfter('=', ""), "UTF-8") }
        val kinds = HashSet<String>()
        pathKind.forEach { (pre, k) -> if (path.startsWith(pre)) kinds += k }
        files.forEach { f -> extKind[ext(f)]?.let { kinds += it } }
        if ("videos" in kinds && "videos" !in allowed) return VIDEO
        if (kinds.any { it !in allowed }) return HEAVY
        if (kinds.isEmpty() && "big" !in allowed &&
            (uploads.any { path.startsWith(it) } || libraryUpload.containsMatchIn(path))) return HEAVY
        return OK
    }

    /** True for anything that should trigger opt-in Tailscale away from home, whether or not the tunnel allows it. */
    fun autoTarget(pathAndQuery: String, bodySize: Int): Boolean {
        val path = pathAndQuery.substringBefore('?')
        return kind(pathAndQuery, bodySize) != OK || autoRead.containsMatchIn(path) || autoPrefixes.any { path.startsWith(it) }
    }
}

/** How long a good/bad Wi-Fi answer is trusted, and how often a bad one is re-probed (owner report 2026-11-22:
 * the pill said "via tunnel" while the phone was on the home Wi-Fi, even after the PC came back). */
private const val LAN_GOOD_MS = 120_000L
private const val LAN_BAD_MS = 120_000L
private const val LAN_RETRY_MS = 30_000L

/** Encrypted calls to a server's agent: at home over Wi-Fi, otherwise via its tunnel. */
class Api(private val ctx: Context, private val prefs: Prefs) {
    open class HttpError(val code: Int, message: String) : IOException(message)

    /** The tunnel itself answered (502 / 530): the server behind it did not, so for the phone's copies this is "no answer". */
    class NoServer(code: Int, message: String) : HttpError(code, message)

    /** A change that reached the server but got no answer in time. It may have been carried out, so nobody sends it again. */
    class Unanswered(e: SocketTimeoutException) : SocketTimeoutException(e.message)

    init { TunnelRule.load(ctx) }

    // these maps are touched by every request thread
    private val lanGood = ConcurrentHashMap<String, Long>()
    private val lanBad = ConcurrentHashMap<String, Long>()
    /** Last time the short Wi-Fi probe actually ran; a bad answer is retried every [LAN_RETRY_MS]. */
    private val lanTried = ConcurrentHashMap<String, Long>()
    private val tsBad = ConcurrentHashMap<String, Long>()
    private val tsWasUp = ConcurrentHashMap<String, Boolean>()
    private val tsVpnWasUp = ConcurrentHashMap<String, Boolean>()
    val routes = MutableStateFlow<Map<String, String>>(emptyMap())
    /** PHONE-11: one client per distinct read timeout (they share FallbackDns' pool and dispatcher). */
    private val clients = ConcurrentHashMap<Int, OkHttpClient>()
    /** Tailscale reachability probe: short enough that a phone with Tailscale off never hangs a heavy request. */
    private val tsProbeClient: OkHttpClient by lazy {
        FallbackDns.client.newBuilder()
            .connectTimeout(2_500, TimeUnit.MILLISECONDS)
            .readTimeout(2_500, TimeUnit.MILLISECONDS)
            .callTimeout(4_000, TimeUnit.MILLISECONDS)
            .build()
    }

    internal fun clientFor(readTimeoutMs: Int) = clients.getOrPut(readTimeoutMs) { okHttpClientFor(FallbackDns.client, readTimeoutMs) }

    /** This phone is on the server's home network: its Wi-Fi IPv4 shares the /24 of the server's home address. */
    internal fun onHomeSubnet(s: Server): Boolean = runCatching {
        if (s.lanUrl.isBlank() || !Net.onWifi(ctx)) return false
        val mine = Net.ownIpv4(ctx)?.address ?: return false
        val host = java.net.URI(s.lanUrl).host ?: return false
        val theirs = (java.net.InetAddress.getByName(host) as? java.net.Inet4Address)?.address ?: return false
        sameSubnet24(mine, theirs)
    }.getOrDefault(false)

    private fun lanReachable(s: Server, force: Boolean = false): Boolean {
        if (s.lanUrl.isBlank() || !Net.onWifi(ctx)) return false
        val now = System.currentTimeMillis()
        if (!force) {
            if (now < (lanGood[s.id] ?: 0)) return true
            val bad = lanBad[s.id] ?: 0
            if (now < bad && now - (lanTried[s.id] ?: 0) < LAN_RETRY_MS) return false
        }
        // Short probe: the home address always wins as soon as it answers, so never let a cached
        // "bad" verdict hide it for longer than LAN_RETRY_MS.
        lanTried[s.id] = now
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
        if (ok) {
            lanGood[s.id] = now + LAN_GOOD_MS
            lanBad.remove(s.id)
        } else {
            lanGood.remove(s.id)
            lanBad[s.id] = now + LAN_BAD_MS
        }
        return ok
    }

    /** A short, device-authenticated probe of the server's Tailscale address. Tailscale on Android does not always
     *  expose a VPN interface to other apps, so the address itself is the source of truth. Failure is cheap and cached. */
    private fun probeTailscale(s: Server): Boolean = runCatching {
        sealed(s, s.tsUrl, "GET", "/v1/health", ByteArray(0), 2_500, null, tsProbeClient)
        true
    }.getOrDefault(false)

    /** Ask the home address directly (used by the periodic "back on Wi-Fi" check in [Repo]). */
    suspend fun probeLan(s: Server): Boolean = withContext(Dispatchers.IO) { lanReachable(s, force = true) }

    /** The home address just answered: use it for the next call, not a remembered tunnel route. */
    fun preferLan(s: Server) {
        lanGood[s.id] = System.currentTimeMillis() + LAN_GOOD_MS
        lanBad.remove(s.id)
        lanTried.remove(s.id)
        synchronized(this) { socks.remove(s.id)?.close(); sockOff.remove(s.id) }
        route(s, "Wi-Fi")
    }

    suspend fun call(s: Server, method: String, path: String, body: JSONObject? = null,
                     readTimeoutMs: Int = 30_000, session: String? = null): JSONObject? {
        // 2026-12-06 (owner): "This phone" (no server) and MangaDex chapters read on the phone are answered locally.
        if (PhoneOnly.isPhone(s.id) || PhoneOnly.always(path)) return PhoneOnly.call(method, path, body, readTimeoutMs)
        val data = body?.toString()?.toByteArray() ?: ByteArray(0)
        return routed(s, readTimeoutMs, TunnelRule.kind(path, data.size), repeatable(method), TunnelRule.autoTarget(path, data.size)) { base, t ->
            send(s, base, method, path, data, t, session)
        }
    }

    /** Only these may be sent a second time when the first answer never came. */
    private fun repeatable(method: String) = method.equals("GET", true) || method.equals("HEAD", true)

    /** Raw request body, JSON response (e.g. cloud upload). Never replayed: an upload must not be sent twice. */
    suspend fun callRaw(s: Server, method: String, path: String, body: ByteArray,
                        readTimeoutMs: Int = 120_000, session: String? = null): JSONObject? =
        if (PhoneOnly.isPhone(s.id)) throw IOException("This needs your Homelab server")
        else routed(s, readTimeoutMs, TunnelRule.kind(path, body.size), false,
            TunnelRule.autoTarget(path, body.size)) { base, t -> send(s, base, method, path, body, t, session) }

    /** Raw request body, raw response bytes (e.g. cloud download / zip). */
    suspend fun callBytes(s: Server, method: String, path: String, body: ByteArray = ByteArray(0),
                          readTimeoutMs: Int = 120_000, session: String? = null): ByteArray =
        if (PhoneOnly.isPhone(s.id) || PhoneOnly.always(path)) PhoneOnly.bytes(path)
        else routed(s, readTimeoutMs, TunnelRule.kind(path, body.size), repeatable(method),
            TunnelRule.autoTarget(path, body.size)) { base, t -> sendBytes(s, base, method, path, body, t, session) }

    private suspend fun <T> routed(s: Server, timeout: Int, heavy: Int = TunnelRule.OK, retryLan: Boolean = true,
                                   auto: Boolean = false, block: (String, Int) -> T): T =
        withContext(Dispatchers.IO) {
            if (lanReachable(s)) {
                try {
                    return@withContext block(s.lanUrl, timeout).also {
                        route(s, "Wi-Fi")
                        if (onHomeSubnet(s)) Tailscale.autoOffAtHome(ctx)   // P8: opt-in, at most every 30 min
                    }
                } catch (e: HttpError) {
                    throw e  // the server answered: the home route is fine, this is a real HTTP error
                } catch (e: IOException) {
                    lanGood.remove(s.id)
                    lanBad[s.id] = System.currentTimeMillis() + LAN_BAD_MS
                    // One more short probe before giving up on Wi-Fi; if it answers, retry an idempotent
                    // call once instead of silently switching to Tailscale/tunnel. A change is not sent again: the
                    // server is there and only slow, and it would run twice (or three times).
                    if (lanReachable(s, force = true)) {
                        if (!retryLan && e is SocketTimeoutException) throw Unanswered(e)
                        if (retryLan) try {
                            return@withContext block(s.lanUrl, timeout).also { route(s, "Wi-Fi") }
                        } catch (e2: HttpError) {
                            throw e2
                        } catch (e2: IOException) {
                            lanGood.remove(s.id)
                            lanBad[s.id] = System.currentTimeMillis() + LAN_BAD_MS
                        }
                    }
                }
            }
            // Tailscale (private WireGuard) before the public tunnel. Android's VPN flags are unreliable on some
            // phones, so probe the real Tailscale address with a short timeout instead of trusting a VPN badge.
            val tsConfigured = s.tsUrl.isNotBlank()
            val tsUp = tsConfigured && Tailscale.up(ctx)
            val anyVpn = Tailscale.anyVpn(ctx)
            if ((tsUp || anyVpn) && (tsWasUp[s.id] != true || tsVpnWasUp[s.id] != true)) {
                // Tailscale may have been turned on manually while the app was closed: stop trusting the old bad mark.
                tsBad.remove(s.id)
            }
            tsWasUp[s.id] = tsUp
            tsVpnWasUp[s.id] = anyVpn
            if (tsConfigured && System.currentTimeMillis() >= (tsBad[s.id] ?: 0)) {
                if (!tsUp && !probeTailscale(s)) {
                    tsBad[s.id] = System.currentTimeMillis() + 60_000
                } else {
                    try {
                        return@withContext block(s.tsUrl, timeout).also { route(s, "Tailscale") }
                    } catch (e: HttpError) {
                        throw e
                    } catch (e: IOException) {
                        if (!retryLan && e is SocketTimeoutException && probeTailscale(s)) throw Unanswered(e)
                        tsBad[s.id] = System.currentTimeMillis() + 60_000
                    }
                }
            }
            // Owner 2026-11-28/29: movies, anime, series, manga and other media may ask this phone's Tailscale to
            // connect (opt-in, once per server per 10 min), then retry this same request over Tailscale.
            // Owner 2026-11-29: the app turned Tailscale on at home after one slow LAN answer. On the home Wi-Fi
            // (this phone's address in the server's home subnet) Tailscale is never started; the LAN is retried.
            if ((auto || heavy != TunnelRule.OK) && onHomeSubnet(s)) {
                if (lanReachable(s, force = true)) return@withContext block(s.lanUrl, timeout).also { route(s, "Wi-Fi") }
            } else if (auto || heavy != TunnelRule.OK) {
                val wouldUse = if (s.url.isBlank()) null else BigRoute.TUNNEL
                if (autoStartTailscaleForHeavy(ctx, prefs, s, TunnelRule.HEAVY, wouldUse)) {
                    tsBad.remove(s.id)
                    if (probeTailscale(s)) {
                        try {
                            return@withContext block(s.tsUrl, timeout).also { route(s, "Tailscale") }
                        } catch (e: HttpError) {
                            throw e
                        } catch (e: IOException) {
                            tsBad[s.id] = System.currentTimeMillis() + 60_000
                        }
                    }
                }
            }
            // Only the kinds the owner allowed (Tunnel rules) use the free Cloudflare tunnel: otherwise wait for Wi-Fi or Tailscale.
            if (heavy == TunnelRule.VIDEO) throw HttpError(TunnelRule.CODE, TunnelRule.VIDEO_MESSAGE)
            if (heavy == TunnelRule.HEAVY) throw HttpError(TunnelRule.CODE, TunnelRule.MESSAGE)
            if (s.url.isBlank()) throw IOException("Not on home Wi-Fi or Tailscale, and ${s.name} has no tunnel")
            block(s.url, timeout).also { route(s, "Tunnel") }
        }

    /** Forget the cached Wi-Fi/tunnel decision so the next call re-checks from scratch. */
    fun resetRoute(id: String) {
        lanGood.remove(id)
        lanBad.remove(id)
        lanTried.remove(id)
        tsBad.remove(id)
        tsWasUp.remove(id)
        tsVpnWasUp.remove(id)
        synchronized(this) { socks.remove(id)?.close(); sockOff.remove(id) }
        routes.update { it - id }
    }

    private fun route(s: Server, r: String) {
        if (routes.value[s.id] != r) routes.update { it + (s.id to r) }
    }

    private fun header(method: String, path: String, session: String?): String =
        JSONObject().put("m", method).put("p", path).put("t", System.currentTimeMillis())
            .put("d", prefs.deviceId).put("n", android.os.Build.MODEL ?: "").put("k", "phone").also { if (session != null) it.put("ps", session) }.toString()

    private val socks = HashMap<String, LanSock>()
    private val sockOff = HashMap<String, Long>()

    /** The Wi-Fi fast-sync socket for this server, opened with a one-time ticket from the normal API; null when the
     *  server has it off (asked again in 10 minutes) or it cannot be reached. */
    @Synchronized
    private fun lanSock(s: Server): LanSock? {
        socks[s.id]?.let { if (it.alive) return it else socks.remove(s.id) }
        if (System.currentTimeMillis() < (sockOff[s.id] ?: 0)) return null
        return runCatching {
            val t = JSONObject(String(sealed(s, s.lanUrl, "GET", "/v1/lansock", ByteArray(0), 3_000, null)))
            LanSock(URL(s.lanUrl).host, t.getInt("port"), t.getString("ticket")).also { socks[s.id] = it }
        }.getOrElse {
            sockOff[s.id] = System.currentTimeMillis() + 600_000
            null
        }
    }

    /** One sealed exchange. Returns the decrypted response body bytes (empty for 204); throws on error.
     *  Small JSON calls on the home Wi-Fi go over the fast-sync socket when the server offers one. */
    private fun exchange(s: Server, base: String, method: String, path: String, body: ByteArray,
                         readTimeoutMs: Int, session: String?, small: Boolean = false): ByteArray {
        if (small && base == s.lanUrl && body.size <= 65_536 && !path.contains("wait=") && readTimeoutMs <= 60_000) {
            val sock = lanSock(s)
            if (sock != null) {
                val key = Crypto.key(s.token)
                val (nonce, envelope) = Crypto.sealRequest(key, header(method, path, session), body)
                val got = try {
                    sock.request(envelope, readTimeoutMs)
                } catch (e: SocketTimeoutException) {
                    if (repeatable(method)) null else throw e   // [routed] decides; sending it again here could run it twice
                } catch (e: IOException) {
                    null
                }
                if (got != null) {
                    prefs.addTraffic(envelope.size.toLong() + got.second.size + 8L)
                    return opened(s, key, nonce, got.first, got.second)
                }
            }
        }
        return sealed(s, base, method, path, body, readTimeoutMs, session)
    }

    private fun sealed(s: Server, base: String, method: String, path: String, body: ByteArray,
                       readTimeoutMs: Int, session: String?, client: OkHttpClient = clientFor(readTimeoutMs)): ByteArray {
        val key = Crypto.key(s.token)
        val (nonce, envelope) = Crypto.sealRequest(key, header(method, path, session), body)
        // OkHttp (not HttpURLConnection) so a tunnel name the phone's DNS can't see yet still
        // resolves via the DNS-over-HTTPS fallback — see FallbackDns.
        val req = Request.Builder()
            .url(base.trimEnd('/') + "/x")
            .post(envelope.toRequestBody("application/octet-stream".toMediaType()))
            .build()
        client.newCall(req).execute().use { resp ->
            val raw = resp.body?.bytes() ?: ByteArray(0)
            prefs.addTraffic(envelope.size.toLong() + raw.size + 350L)
            return opened(s, key, nonce, resp.code, raw)
        }
    }

    private fun opened(s: Server, key: ByteArray, nonce: ByteArray, code: Int, raw: ByteArray): ByteArray {
        if (code == 401) throw HttpError(401, "${s.name} rejected this phone: pair it again")
        if (code == 502 || code == 530) throw NoServer(code, "${s.name}: offline or new tunnel address")
        if (code != 200) throw HttpError(code, "HTTP $code")
        val (head, data) = Crypto.openResponse(key, nonce, raw)
        val status = JSONObject(head).optInt("s", 500)
        if (status >= 400) {
            val detail = runCatching { JSONObject(String(data)).optString("detail") }.getOrNull()
            throw HttpError(status, if (detail.isNullOrBlank()) "Error $status" else detail)
        }
        return if (status == 204) ByteArray(0) else data
    }

    fun send(s: Server, base: String, method: String, path: String, body: ByteArray,
             readTimeoutMs: Int, session: String? = null): JSONObject? {
        val data = exchange(s, base, method, path, body, readTimeoutMs, session, small = true)
        // Status polls keep their own, bounded probe logic; every other answered request proves the
        // device-authenticated server is reachable (owner: screen share works while the pill said offline).
        if (isLiveProofPath(path)) Repo.noteLiveSuccess(s.id)
        return if (data.isEmpty()) null else JSONObject(String(data))
    }

    fun sendBytes(s: Server, base: String, method: String, path: String, body: ByteArray,
                  readTimeoutMs: Int, session: String? = null): ByteArray =
        exchange(s, base, method, path, body, readTimeoutMs, session)
            .also { if (isLiveProofPath(path)) Repo.noteLiveSuccess(s.id) }
}

/** Finding agents on the home network, pairing, new tunnel addresses, Wake-on-LAN. */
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

    suspend fun pair(found0: Found, words: String): Server = withContext(Dispatchers.IO) {
        // Ask again right now: new pairing words get a new salt, so the one seen during the Wi-Fi scan may be stale
        // (that made correct words fail with "didn't match" when ./pair.sh was run after the scan).
        val found = hello(found0.base, 3_000)?.let { Found(found0.base, it) } ?: found0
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
            c.readTimeout = 30_000   // a busy server can take a while; a timed-out try still uses up the words
            c.setRequestProperty("Content-Type", "application/json")
            // Ask for this phone's OWN key (bound to its device id) instead of the shared token.
            val device = JSONObject().put("d", Repo.prefs.deviceId).put("n", android.os.Build.MODEL ?: "").put("k", "phone")
            c.outputStream.use { it.write(JSONObject().put("proof", proof).put("device", device).toString().toByteArray()) }
            val reply = try {
                if (c.responseCode != 200) null else JSONObject(c.inputStream.use { String(it.readBytes()) })
            } finally {
                c.disconnect()
            } ?: throw IOException("Those words didn't match")
            val box = Base64.decode(reply.getString("box"), Base64.DEFAULT)
            val secret = JSONObject(String(Crypto.decrypt(key, box.copyOfRange(0, 12), box.copyOfRange(12, box.size), "pair".toByteArray())))
            val token = secret.getString("token")
            // id = the PC's fingerprint (what /lan/hello shows), not the key's, so Wi-Fi recognition works.
            Server(secret.optString("fp").ifBlank { Crypto.fingerprint(token) }, secret.optString("name", found.name), token,
                secret.optString("url").ifBlank { if (found.base.startsWith("https")) found.base else "" },
                if (found.base.startsWith("https")) "" else found.base, secret.optString("mac"), secret.optString("bc"), tsUrl = secret.optString("ts"))
        } finally {
            status.value = null
        }
    }

    suspend fun refresh(ctx: Context, s: Server): Server? {
        val found = runCatching { scan(ctx, s.id, s.lanUrl).firstOrNull() }.getOrNull() ?: return null
        val withLan = s.copy(lanUrl = found.base)
        val reply = runCatching { withContext(Dispatchers.IO) { Repo.api.send(withLan, found.base, "GET", "/v1/tunnel", ByteArray(0), 10_000) } }.getOrNull()
        // blank = the server's tunnel is only just starting: keep the address we have
        return withLan.copy(url = reply?.optString("url").orEmpty().ifBlank { s.url }, tsUrl = reply?.optString("ts") ?: s.tsUrl)
    }

    /** Wake-on-LAN magic packet, broadcast on the home network. */
    suspend fun wake(ctx: Context, s: Server): String = withContext(Dispatchers.IO) {
        val mac = s.mac.split(':', '-').mapNotNull { it.toIntOrNull(16)?.toByte() }
        if (mac.size != 6) return@withContext "Unknown network address for ${s.name}"
        if (!Net.onWifi(ctx)) return@withContext "Wake needs the home Wi-Fi"
        val packet = ByteArray(6) { 0xFF.toByte() } + (0 until 16).flatMap { mac }.toByteArray()
        DatagramSocket().use { socket ->
            socket.broadcast = true
            val targets = listOfNotNull(s.broadcast.takeIf { it.isNotBlank() }, "255.255.255.255")
            repeat(3) { for (t in targets) for (port in listOf(9, 7)) socket.send(DatagramPacket(packet, packet.size, InetAddress.getByName(t), port)) }
        }
        "Wake-up sent to ${s.name}"
    }
}

/** Pure /24 check for [Api.onHomeSubnet] (JVM-testable). */
internal fun sameSubnet24(a: ByteArray, b: ByteArray): Boolean = a.size == 4 && b.size == 4 && (0..2).all { a[it] == b[it] }
