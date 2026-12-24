package dev.homelab.phone

import android.content.Context
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import org.json.JSONArray
import org.json.JSONObject
import java.util.concurrent.ConcurrentHashMap

data class Link(val online: Boolean, val error: String? = null, val seen: Long = 0,
                val recovering: Boolean = false, val failedAt: Long = 0L,
                /** Last successful *authenticated, non-status* request (screen frame, session, ticket, ...). */
                val liveAt: Long = 0L)

/** Status polls and probes are the only requests that must not prove reachability by themselves:
 *  a quiet long-poll can fail while the agent keeps answering real work (owner report: screen share works). */
internal fun isStatusPollingPath(path: String): Boolean =
    listOf("/v1/sync", "/v1/contact", "/v1/health").any { path == it || path.startsWith("$it?") }

/** Only an agent route behind device auth counts as live proof. /v1/tunnel is answered by the tunnel
 *  before the agent/device check, so it can never make the pill green on its own. */
internal fun isLiveProofPath(path: String): Boolean = !isStatusPollingPath(path) &&
    path != "/v1/tunnel" && !path.startsWith("/v1/tunnel?")

/** A real request keeps the pill green for a short window even if a long-poll failed a moment earlier. */
internal const val LIVE_OK_TTL_MS = 20_000L
/** Owner 2026-11-28: the single server route behind every "Start OpenCode session" button. */
internal const val OPENCODE_START_PATH = "/v1/opencode/start"
/** Frames can arrive many times a second: only refresh the stored timestamp this often. */
private const val LIVE_NOTE_GAP_MS = 10_000L

private fun liveFresh(link: Link, now: Long): Boolean =
    link.liveAt > 0L && now - link.liveAt < LIVE_OK_TTL_MS

/** One source of truth for "reachable right now". Cached overview metrics are not a status signal. */
fun Map<String, Link>.isOnline(id: String, now: Long = System.currentTimeMillis()): Boolean {
    val link = this[id] ?: return false
    return link.online || liveFresh(link, now)
}

/** PHONE status fix: a live authenticated request wins over a failed sync or probe, without extending
 *  the old bounded grace forever. Returning the same map avoids a flow emission on every video frame. */
internal fun Map<String, Link>.withLiveSuccess(id: String, now: Long): Map<String, Link> {
    val before = this[id]
    if (before != null && liveFresh(before, now) && now - before.liveAt < LIVE_NOTE_GAP_MS) return this
    // Keep the poll's `online` flag: live work overrides it only while liveAt is fresh, so a stale
    // link goes red again instead of glowing forever after the screen share stops.
    val live = before?.copy(error = null, recovering = false, failedAt = 0L,
        seen = maxOf(before.seen, now), liveAt = now) ?: Link(false, null, now, liveAt = now)
    return this + (id to live)
}

/** PHONE-06: a successful poll does not need a new map every 20 s when the pill already says online;
 *  keep "last seen" fresh enough for the label (at most 5 s stale) without recomposing every collector. */
internal fun Map<String, Link>.withSyncSuccess(id: String, now: Long, minGapMs: Long = 5_000L): Map<String, Link> {
    val before = this[id]
    if (before != null && before.online && before.error == null && !before.recovering && before.failedAt == 0L &&
        now - before.seen < minGapMs) return this
    val seen = if (before?.online == true) maxOf(before.seen, now) else now
    val after = before?.copy(online = true, error = null, recovering = false, failedAt = 0L, seen = seen)
        ?: Link(true, null, seen)
    return this + (id to after)   // keep liveAt: status polling must not erase real-work evidence
}

/** An explicit reconnect (pull-to-refresh with a server id) must not forget a healthy link. It clears the
 *  cached route, so the first new probe can be briefly slow; deleting the old link makes the pill fall straight
 *  to "not reachable" even while ordinary requests are still working (owner report 2026-11-28). Keep that
 *  last-known-good state and only a fresh failed contact/health answer may declare the server offline. */
internal fun Map<String, Link>.withReconnectStart(id: String, now: Long): Map<String, Link> {
    val before = this[id] ?: return this
    if (!before.online && !liveFresh(before, now)) return this  // an already-down server stays honestly down
    return this + (id to before.copy(online = true, error = null, recovering = true, failedAt = now))
}

/** A failed sync gets one short "reconnecting…" window while the cheap contact probe decides. The link
 *  stays online until that probe actually fails: a slow sync/overview is not a lost connection. */
fun Map<String, Link>.isRecovering(id: String, now: Long = System.currentTimeMillis()): Boolean {
    val l = this[id] ?: return false
    if (liveFresh(l, now)) return false   // a live screen/session proves contact; don't show "reconnecting…"
    return l.recovering && now - l.failedAt < ConnectionProbe.RECOVER_MS
}

/** Paint the pill amber, not red, on a failed sync. Online state is left alone: only [probeLink]'s
 *  contact/health result is allowed to declare the server unreachable. Already-offline links are left
 *  to the probe so repeated slow polls cannot keep an actually dead server amber forever. */
internal fun Map<String, Link>.withSyncRecovery(id: String, now: Long): Map<String, Link> {
    val before = this[id] ?: return this
    if (!before.online && !liveFresh(before, now)) return this
    if (before.recovering && now - before.failedAt < ConnectionProbe.RECOVER_MS) return this
    return this + (id to before.copy(error = null, recovering = true, failedAt = now))
}

/** A sealed agent answer to the dedicated contact route (or, on an older agent, the health route) means
 *  the agent is up. The tunnel endpoint alone does NOT: it is answered before device auth. */
internal object ConnectionProbe {
    const val CONTACT_PATH = "/v1/contact"
    const val HEALTH_PATH = "/v1/health"
    const val RECOVER_MS = 12_000L

    fun online(syncOk: Boolean, healthOk: Boolean): Boolean = syncOk || healthOk

    fun reason(syncError: String?, healthError: String?, healthOk: Boolean, route: String?,
               contactError: String? = null): String {
        if (healthOk) return ""
        val errors = listOf(syncError, healthError, contactError).filter { !it.isNullOrBlank() }.map { it!!.trim() }
        // Keep the agent's own, specific refusal (pair again / lockdown / device key) ahead of a route
        // guess and ahead of a generic timeout from another probe, whichever route reported it.
        val refusal = errors.firstOrNull {
            it.contains("pair", true) || it.contains("reject", true) || it.contains("lockdown", true) ||
                it.contains("device-key", true)
        }
        if (refusal != null) return refusal
        val err = errors.firstOrNull().orEmpty()
        return when (route) {
            "Tunnel" -> "The tunnel answers, but the agent health check failed. Open the app on home Wi-Fi to check it."
            "Tailscale" -> "Tailscale answers, but the agent health check failed. Try the home Wi-Fi route."
            else -> err.ifBlank { "Not reachable" }
        }
    }
}

/** Chart data from the agent: one hour, averaged into buckets. */
data class History(val t: List<Long>, val cpu: List<Int>, val mem: List<Int>, val rx: List<Long>, val tx: List<Long>, val temp: List<Int>) {
    companion object {
        fun parse(o: JSONObject): History {
            fun ints(k: String) = o.optJSONArray(k)?.let { a -> (0 until a.length()).map { a.getInt(it) } } ?: emptyList()
            fun longs(k: String) = o.optJSONArray(k)?.let { a -> (0 until a.length()).map { a.getLong(it) } } ?: emptyList()
            return History(longs("t"), ints("cpu"), ints("mem"), longs("rx"), longs("tx"), ints("temp"))
        }
    }
}

object Repo {
    lateinit var app: Context
    lateinit var prefs: Prefs
    fun ready() = ::prefs.isInitialized
    lateinit var api: Api

    val servers = MutableStateFlow<List<Server>>(emptyList())
    val overviews = MutableStateFlow<Map<String, Overview>>(emptyMap())
    /** PHONE-06 / WKUI-03: timestamp of the in-memory overview, published with it; prefs are cold-start only. */
    private val overviewTimes = ConcurrentHashMap<String, Long>()
    fun overviewAge(id: String): Long = overviewTimes[id]
        ?: runCatching { app.getSharedPreferences("lastov", Context.MODE_PRIVATE).getLong("t:$id", 0L) }.getOrDefault(0L)
    private val lastOverviewRaw = ConcurrentHashMap<String, String>()
    val links = MutableStateFlow<Map<String, Link>>(emptyMap())

    @Volatile var openServer: String? = null
    /** BG-01: the instant-alert service waits on this instead of polling every few seconds in the foreground. */
    val foregroundFlow = MutableStateFlow(false)
    @Volatile var foreground: Boolean = false
        set(value) { field = value; foregroundFlow.value = value }
    private val cursors = ConcurrentHashMap<String, Pair<String, Long>>()
    private val kicks = ConcurrentHashMap<String, Channel<Unit>>()

    /** Alert ids already looked at, per server; null = never looked. Also on disk: the 15-minute check mostly runs in a
     *  freshly started process, and there every alert was "the first look", so none was ever shown. */
    private val seenAlerts = ConcurrentHashMap<String, Set<String>>()
    private fun alertPrefs() = app.getSharedPreferences("alerts_seen", Context.MODE_PRIVATE)
    private fun alertsSeen(id: String): Set<String>? = seenAlerts[id] ?: alertPrefs().getStringSet(id, null)?.toSet()?.also { seenAlerts[id] = it }
    private fun setAlertsSeen(id: String, ids: Set<String>) {
        if (seenAlerts.put(id, ids) != ids) alertPrefs().edit().putStringSet(id, ids).apply()
    }

    fun init(ctx: Context) {
        app = ctx.applicationContext
        prefs = Prefs(app)
        api = Api(app, prefs)
        servers.value = prefs.servers
        Away.start(scope)   // 2026-12-08: sync what the phone did while a server was away, when it is back
        // 2026-12-13: no-server mode's new chapter / episode checks (also for phones that turned it on before 3.76)
        runCatching { PhoneWatch.schedule(app, PhoneOnly.noServer) }
        // last known state of each server (2.89): Home draws it as soon as parsing finishes; the first sync replaces it.
        // PHONE-10: JSON parsing is nonessential cold-start work, so keep it off Main.
        scope.launch(Dispatchers.Default) {
            runCatching {
                val sp = app.getSharedPreferences("lastov", Context.MODE_PRIVATE)
                val saved = servers.value.mapNotNull { sv -> sp.getString(sv.id, null)?.let { t -> runCatching { sv.id to Overview.parse(JSONObject(t)) }.getOrNull() } }.toMap()
                servers.value.forEach { sv -> overviewTimes[sv.id] = sp.getLong("t:" + sv.id, 0L) }
                overviews.value = saved
            }
        }
        // Tunnel rules are one server-wide setting (owner report, 2026-11-10: toggling "apps" on in
        // the main Homelab app didn't unblock an update in the separate Books app) - previously only
        // refreshed from the server when the Sync screen happened to be opened, which the lite
        // flavors (Books/Notes/Claude - separate Android packages, so no shared local storage with
        // the main app either) have no path to at all, leaving them stuck on the hardcoded default
        // forever. Every flavor now pulls the current value itself on launch.
        // 3.24 (review D7): a mini app (Books, Notes, ...) asks for its one server, a moment after it has drawn
        val lite = app.packageName != "dev.homelab.phone"
        scope.launch {
            if (lite) delay(3_000L)
            (if (lite) servers.value.take(1) else servers.value).forEach { runCatching { refreshTunnelRules(it.id) } }
        }
        // Wi-Fi <-> mobile data: the old route and the open connections are dead now; start over.
        runCatching {
            app.getSystemService(android.net.ConnectivityManager::class.java)
                .registerDefaultNetworkCallback(object : android.net.ConnectivityManager.NetworkCallback() {
                    // 3.24 (review C22): the same network again (the first call right after registering, a flap)
                    // keeps its working route and connections; a burst of changes becomes one reconnect after 1 s
                    override fun onAvailable(network: android.net.Network) {
                        val handle = network.networkHandle
                        // Wi-Fi can come back on the *same* handle after onLost. Treating that as "no change"
                        // left the app on a dead tunnel route until the next manual reconnect.
                        if (handle == lastNetwork && !lastNetworkLost) return
                        val first = lastNetwork == 0L
                        lastNetwork = handle
                        lastNetworkLost = false
                        if (first) return
                        netJob?.cancel()
                        netJob = scope.launch { delay(1_000L); reconnectAll() }
                    }

                    override fun onLost(network: android.net.Network) {
                        if (network.networkHandle == lastNetwork) lastNetworkLost = true
                    }
                })
        }
        // Owner report 2026-11-22: the pill kept saying "via tunnel" on the home Wi-Fi even after the PC came
        // back. A sync call re-probes the LAN every 30 s, but a quiet server may not make one; check here too
        // and switch the badge (and the next call) back the moment the home address answers.
        scope.launch(Dispatchers.Default) {
            while (true) {
                delay(30_000L)
                recheckHomeRoute()
            }
        }
    }

    private val lastOvSaved = ConcurrentHashMap<String, Long>()
    @Volatile private var lastNetwork = 0L
    @Volatile private var lastNetworkLost = false
    private var netJob: kotlinx.coroutines.Job? = null

    /** Cheap reachability truth for the status pill. A dedicated agent route answers before any library work;
     *  older agents fall back to health. The tunnel endpoint alone never counts: it answers before device auth. */
    private suspend fun probeLink(id: String, route: String?, syncError: String? = null): Link {
        val s = server(id) ?: return Link(false, syncError ?: "Unknown server", links.value[id]?.seen ?: 0)
        val before = links.value[id]
        val now = System.currentTimeMillis()
        var contactError: String? = null
        val contactOk = runCatching {
            api.call(s, "GET", ConnectionProbe.CONTACT_PATH, readTimeoutMs = 6_000) != null
        }.onFailure { contactError = it.message }.getOrDefault(false)
        var healthError: String? = null
        val healthy = if (contactOk) true else runCatching {
            api.call(s, "GET", ConnectionProbe.HEALTH_PATH, readTimeoutMs = 8_000) != null
        }.onFailure { healthError = it.message }.getOrDefault(false)
        // Preserve liveAt: a status probe must never erase proof from a real screen/session request.
        if (ConnectionProbe.online(syncOk = false, healthOk = healthy))
            return before?.copy(online = true, error = null, recovering = false, failedAt = 0L,
                seen = maxOf(before.seen, now)) ?: Link(true, null, now)
        // Keep the first short grace window; repeated failed probes turn it red instead of glowing forever.
        val failedAt = before?.failedAt?.takeIf { it > 0L } ?: now
        val why = ConnectionProbe.reason(syncError, healthError, false, route, contactError)
        val recovering = (before?.online != false || (before?.recovering == true && now - failedAt < ConnectionProbe.RECOVER_MS)) &&
            !why.contains("pair", true) && !why.contains("reject", true)
        return before?.copy(online = false, error = why, recovering = recovering, failedAt = failedAt)
            ?: Link(false, why, 0L, recovering = recovering, failedAt = failedAt)
    }

    /** Called by Api after a sealed, device-authenticated request answered. Status probes are excluded by
     *  [isStatusPollingPath], so screen frames / tickets / sessions tell the pill the server really is up. */
    fun noteLiveSuccess(id: String) {
        if (!ready()) return
        val now = System.currentTimeMillis()
        links.update { it.withLiveSuccess(id, now) }
    }

    /** Paint the pill amber immediately on a failed sync while the cheap contact probe is still running. */
    private fun markRecovering(id: String) {
        val now = System.currentTimeMillis()
        links.update { it.withSyncRecovery(id, now) }
    }

    /** Ask the home address of every server currently on a tunnel/Tailscale route; use it if it answers. */
    private suspend fun recheckHomeRoute() {
        if (!Net.onWifi(app)) return
        servers.value.forEach { s ->
            val via = api.routes.value[s.id]
            if (via == null || via == BigRoute.LAN) return@forEach
            if (s.lanUrl.isNotBlank() && api.probeLan(s)) { api.preferLan(s); return@forEach }
            // 2026-12-07 (owner: "the server must work offline, only through local Wi-Fi"): the saved home address is
            // stale once the server joins another Wi-Fi (e.g. this phone's hotspot). Look for it on this network - at most
            // every 3 minutes - instead of sending everything through the tunnel and the mobile data.
            val now = System.currentTimeMillis()
            if (now - (lastLanSearch[s.id] ?: 0L) < 180_000L) return@forEach
            lastLanSearch[s.id] = now
            Lan.refresh(app, s)?.let { fresh -> if (fresh != s) saveServer(fresh); api.preferLan(fresh) }
        }
    }
    private val lastLanSearch = ConcurrentHashMap<String, Long>()

    fun server(id: String) = servers.value.firstOrNull { it.id == id }
    private fun paired(id: String) = server(id) ?: throw IllegalStateException("Unknown server")

    /** The list as it is now, one writer at a time: an older copy must not land on top of a newer one. */
    private fun storeServers() = synchronized(servers) { prefs.servers = servers.value }

    fun saveServer(s: Server) {
        servers.update { list -> if (list.any { it.id == s.id }) list.map { if (it.id == s.id) s else it } else list + s }
        storeServers()
        kick(s.id)
    }

    fun removeServer(id: String) {
        servers.update { list -> list.filterNot { it.id == id } }
        storeServers()
        overviews.update { it - id }
    }

    fun kick(id: String) {
        kicks[id]?.trySend(Unit)
    }

    private fun kickChannel(id: String) = kicks.getOrPut(id) { Channel(Channel.CONFLATED) }

    /** Server ids whose sync loop should start over (fresh route, no back-off). */
    private val restarts = kotlinx.coroutines.flow.MutableSharedFlow<String>(extraBufferCapacity = 32)

    suspend fun syncAll(): Nothing = coroutineScope {
        val running = HashMap<String, kotlinx.coroutines.Job>()
        launch {
            restarts.collect { id ->
                running.remove(id)?.cancel()
                if (server(id) != null) running[id] = launch { syncLoop(id) }
            }
        }
        servers.collect { list ->
            list.filter { it.id !in running }.forEach { s -> running[s.id] = launch { syncLoop(s.id) } }
            (running.keys - list.map { it.id }.toSet()).forEach { running.remove(it)?.cancel() }
        }
    }

    private suspend fun syncLoop(id: String) {
        var backoff = 3_000L
        var lastRecover = 0L
        while (true) {
            val s = server(id) ?: return
            try {
                val open = openServer == id
                syncOnce(s, quiet = !open, waitSeconds = if (open) 20 else 55)
                backoff = 3_000
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                // A long-poll can fail for route/auth reasons while the agent itself is healthy and the
                // WebUI works. Show a short reconnecting state, then ask the cheap contact route before
                // painting the pill red. No global reconnect: this server's loop backs off on its own.
                markRecovering(id)
                val link = probeLink(id, api.routes.value[id], e.message)
                links.update { it + (id to link) }
                runCatching { Widgets.push(app) }
                if (Net.onWifi(app) && System.currentTimeMillis() - lastRecover > 60_000) {
                    lastRecover = System.currentTimeMillis()
                    val fresh = Lan.refresh(app, s)
                    if (fresh != null) {
                        if (fresh != s) saveServer(fresh)
                        continue
                    }
                }
                if (withTimeoutOrNull(backoff) { kickChannel(id).receive() } != null) backoff = 3_000
                else backoff = (backoff * 2).coerceAtMost(60_000)
            }
        }
    }

    /**
     * Forget every cached route and idle connection and start each server's sync over. Reserved for a real
     * phone network change (all routes really are dead) and explicit reconnect-all; ordinary refresh and
     * app resume must use the per-server path above so a slow load elsewhere is never cut off.
     * `abortCalls` also cuts requests that are still hanging — never use it from a page refresh.
     */
    fun reconnectAll(abortCalls: Boolean = false) {
        servers.value.forEach { api.resetRoute(it.id) }
        scope.launch(Dispatchers.IO) {
            FallbackDns.client.connectionPool.evictAll()
            if (abortCalls) FallbackDns.client.dispatcher.cancelAll()
            // A network change must not wait for the next call to notice the home Wi-Fi is back.
            if (Net.onWifi(app)) servers.value.forEach { s ->
                if (s.lanUrl.isNotBlank() && api.probeLan(s)) api.preferLan(s)
            }
        }
        servers.value.forEach { restarts.tryEmit(it.id) }
    }

    /** The "Reconnect" button: start over for ONE server only (2026-11-26). Pull-to-refresh and per-server
     *  buttons use this too; resetting every route or cancelling every call here cut off long books/films/manga
     *  that were still loading on another server. `refreshConnection(id)` already resets just this route. */
    suspend fun reconnect(id: String): String {
        val now = System.currentTimeMillis()
        links.update { it.withReconnectStart(id, now) }  // keep the last good answer: only a fresh failure turns red
        val msg = refreshConnection(id)
        restarts.tryEmit(id)
        repeat(20) {
            if (links.value[id]?.online == true) return "Connected · $msg"
            kotlinx.coroutines.delay(500)
        }
        return msg
    }

    /** Stop just the Homelab agent (not the PC). The app will show offline until it is started again. */
    suspend fun stopAgent(id: String): String {
        val r = call(id, "POST", "/v1/agent/stop", JSONObject())
        kotlinx.coroutines.delay(2_000)
        links.update { it - id }
        return r?.optString("message").orEmpty().ifBlank { "Homelab agent is stopping; the PC stays on." }
    }

    /** Restart just the agent on the PC (not the PC), then wait until it answers again. */
    suspend fun restartAgent(id: String): String {
        val r = call(id, "POST", "/v1/agent/restart", JSONObject())
        val quick = r?.optBoolean("tunnel_changes") == true
        kotlinx.coroutines.delay(4_000)
        links.update { it - id }
        // Same recovery path as reconnect(): reset the route and start one fresh sync loop before
        // waiting, instead of re-arming per pass (which cancelled this very loop before it could ever
        // see the agent come back).
        api.resetRoute(id)
        restarts.tryEmit(id)
        val started = System.currentTimeMillis()
        var refreshed = false
        while (System.currentTimeMillis() - started < 150_000) {
            kotlinx.coroutines.delay(3_000)
            if (links.value[id]?.online == true) return "Agent restarted ✓"
            if (!refreshed && System.currentTimeMillis() - started > 20_000) {
                refreshed = true
                runCatching { refreshConnection(id) }
            }
        }
        return "Restart sent, but it isn't answering yet." +
            if (quick && !Net.onWifi(app)) " Away from home the free tunnel gets a new address: reconnect on home Wi-Fi." else ""
    }

    /**
     * Offline fallback: restart the agent with a direct SSH connection over home Wi-Fi. This does not
     * use the agent API (which is the thing that is down), only the phone's saved SSH key and LAN host.
     */
    suspend fun restartAgentSsh(id: String): String {
        val s = server(id) ?: throw IllegalStateException("Server is not paired")
        val msg = AgentWake.restart(app, s)
        links.update { it - id }
        api.resetRoute(id)
        restarts.tryEmit(id)
        return "$msg Reconnecting…"
    }

    /**
     * "Refresh connection": drop the cached route, re-find the PC on the home Wi-Fi (new LAN address +
     * current tunnel), or — away from home — ask the saved tunnel for its newest address.
     * Returns a short human summary.
     */
    suspend fun refreshConnection(id: String): String {
        val s = server(id) ?: return "Unknown server"
        api.resetRoute(id)
        if (Net.onWifi(app)) {
            val fresh = Lan.refresh(app, s)
            if (fresh != null) {
                if (fresh != s) saveServer(fresh)
                kick(id)
                return "Found ${s.name} on Wi-Fi (${fresh.lanUrl.substringAfter("//")})" +
                    if (fresh.url != s.url) " · tunnel updated" else ""
            }
        }
        if (s.url.isBlank()) return "Not found on this Wi-Fi, and no tunnel address is saved"
        val reply = runCatching {
            withContext(Dispatchers.IO) { api.send(s, s.url, "GET", "/v1/tunnel", ByteArray(0), 15_000) }
        }.getOrNull()
        val url = reply?.optString("url")
        val ts = reply?.optString("ts").orEmpty()
        if (reply != null && ts != s.tsUrl) saveServer(s.copy(tsUrl = ts))   // the PC's Tailscale address (empty = not set up)
        // /v1/tunnel is answered before device auth, so it only proves the tunnel address exists — NOT that the
        // agent is up. Say exactly that and let the health/sync probe decide the pill; never claim "Tunnel OK".
        return when {
            url.isNullOrBlank() && reply != null ->
                "The tunnel answers but has no public address yet. Connect on home Wi-Fi."
            url.isNullOrBlank() ->
                "The saved tunnel isn't answering. Connect to the home Wi-Fi, or use “Edit tunnel address”."
            else -> {
                if (url != s.url) saveServer(s.copy(url = url, tsUrl = ts))
                kick(id)
                if (url != s.url) "Tunnel address changed to ${url.substringAfter("//")} — checking the agent"
                else "Tunnel address unchanged — checking the agent"
            }
        }
    }

    /** Manually set the tunnel address (e.g. the new one the PC shows after a restart). */
    fun setTunnel(id: String, url: String) {
        val s = server(id) ?: return
        var u = url.trim().trimEnd('/')
        if (u.isNotBlank() && !u.startsWith("http")) u = "https://$u"
        saveServer(s.copy(url = u))
        api.resetRoute(id)
        kick(id)
    }

    /** Manually set the server's Tailscale address when auto-detection did not find one. Blank / “off” clears it.
     *  Saved on this phone only; it never changes the server's Tailscale service. */
    fun setTailscale(id: String, value: String) {
        val s = server(id) ?: return
        val u = BigRoute.normalize(value)?.takeIf { it.isNotBlank() }.orEmpty()
        if (u == s.tsUrl) return
        saveServer(s.copy(tsUrl = u))
        api.resetRoute(id)
        kick(id)
    }

    suspend fun syncOnce(s0: Server, quiet: Boolean, waitSeconds: Int) {
        val s = ownKey(s0)
        val mode = if (quiet) 1 else 0
        val (epoch, seq) = cursors[s.id + mode] ?: ("" to 0L)
        // 2026-12-06 (P8): the phone's Wi-Fi address lets the server say "this phone is at home" (`home`)
        val lan = if (Net.onWifi(app)) runCatching { Net.ownIpv4(app)?.hostAddress }.getOrNull().orEmpty() else ""
        val r = api.call(s, "GET", "/v1/sync?e=$epoch&s=$seq&q=$mode&wait=$waitSeconds" + (if (lan.isNotBlank()) "&lan=$lan" else ""),
            readTimeoutMs = (waitSeconds + 20) * 1000)
        val nowMs = System.currentTimeMillis()
        links.update { it.withSyncSuccess(s.id, nowMs) }
        Updater.maybeCheck(app, s)
        if (r == null || server(s.id) == null) return   // removed on the phone during the long poll
        cursors[s.id + mode] = r.optString("e") to r.optLong("s")
        r.optJSONObject("ring")?.let { Ringer.consume(it) }  // the watch is looking for us (F6, F60)
        if (r.optBoolean("home")) Tailscale.autoOffAtHome(app)   // P8: the server sees this phone at home (opt-in)
        // lost mode: show the message and send a fresh position now (the server keeps asking every few seconds)
        if (r.optJSONObject("lost")?.optBoolean("on") == true && PhoneLocation.sharing(app, s.id)) runCatching { PhoneLocation.report(app, s) }
        // Review PHONE-02: serialising + parsing a large overview runs off the main thread.
        val (raw, ov) = withContext(Dispatchers.Default) { r.toString() to Overview.parse(r) }
        // 2.89 (owner pick 3): keep the last overview, so Home shows it at once next time (and while offline)
        // 3.24 (review C20): the copy Home draws from at the next start, saved at most every 5 minutes (it was
        // re-serialised and written after every sync, every few seconds while the app is open)
        if (nowMs - (lastOvSaved[s.id] ?: 0L) > 300_000L) {
            lastOvSaved[s.id] = nowMs
            runCatching { if (raw.length < 400_000) app.getSharedPreferences("lastov", Context.MODE_PRIVATE).edit().putString(s.id, raw).putLong("t:" + s.id, nowMs).apply() }
        }
        overviewTimes[s.id] = nowMs   // WKUI-03: fresh even when the 5-minute prefs write is skipped
        Updater.onServerVersions(app, s, r.optJSONObject("upd"))
        // PHONE-06: identical quiet responses must not republish every collector or re-push widgets.
        if (lastOverviewRaw.put(s.id, raw) != raw) {
            overviews.update { it + (s.id to ov) }
            AlertHides.prune(s.id, ov.alerts)
            withContext(Dispatchers.Default) { runCatching { Widgets.push(app) } }   // widgets follow every sync, off the main thread
        }
        // `s` is from before the long poll: a new address or key saved meanwhile must not be put back
        val cur = server(s.id) ?: return
        val updated = cur.copy(name = if (cur.name == "server" && ov.name.isNotBlank()) ov.name else cur.name, game = ov.gaming != null,  // Sunshine: only while the server reports it (a migrated server kept the old flag)
            tsUrl = BigRoute.tsFromOverview(r) ?: cur.tsUrl)  // 2.66: the server's Tailscale address rides in the overview (`tailscale`), when it has one
        if (updated != cur) saveServer(updated)
        // Pen access requests are time-sensitive, so they buzz like alerts (and even when
        // the app is in the foreground, so you notice to approve).
        val notifiable = ov.alerts + ov.pendingAccess.map { Alert("access:${it.aid}", it.text) }
        val seen = alertsSeen(s.id)
        val fresh = notifiable.filter { it.id !in seen.orEmpty() }
        val curIds = notifiable.map { it.id }.toSet()
        // A pen request that is gone (approved elsewhere or timed out) should not linger.
        seen.orEmpty().filter { it.startsWith("access:") && it !in curIds }
            .forEach { Alerts.cancel(app, s.id, it) }
        setAlertsSeen(s.id, curIds)
        val penFresh = fresh.any { it.id.startsWith("access:") }
        if ((!foreground || penFresh) && seen != null && fresh.isNotEmpty()) Alerts.notify(app, s, fresh)
    }

    private val keyTried = ConcurrentHashMap.newKeySet<String>()

    /** Paired with the shared token (older pairing)? Swap it once for this phone's own key, so the PC
     *  knows exactly which device is talking and can cut just this one off. Old agents answer 404. */
    private suspend fun ownKey(s: Server): Server {
        if (Crypto.fingerprint(s.token) != s.id || !keyTried.add(s.id)) return s
        val token = runCatching { api.call(s, "POST", "/v1/device/key", JSONObject()) }.getOrNull()
            ?.optString("token")?.takeIf { it.isNotBlank() } ?: return s
        return (server(s.id) ?: s).copy(token = token).also(::saveServer)
    }

    private suspend fun call(id: String, method: String, path: String, body: JSONObject? = null, timeout: Int = 30_000): JSONObject? {
        val s = paired(id)
        // 2026-12-08 (owner: "show the offline stuff by itself, without refreshing and waiting"): a server that already
        // failed its contact check answers its small list calls from the phone's copy at once (Away.kt)
        if (Away.mirrors(method, path) && Away.knownDown(id)) Away.saved(id, path)?.let { return it }
        return try {
            api.call(s, method, path, body, timeout).also { r ->
                if (method != "GET") kick(id)
                if (r != null && Away.mirrors(method, path)) Away.save(id, path, r)
            }
        } catch (e: java.io.IOException) {
            // The server refused (a real HTTP error), or got the change and is only slow: neither is "no answer".
            if (e is Api.HttpError && e !is Api.NoServer || e is Api.Unanswered) throw e
            // no answer at all: changes are queued for later, list calls get the phone's copy (Away.kt)
            if (Away.queues(method, path)) return Away.enqueue(id, method, path, body)
            if (Away.mirrors(method, path)) Away.saved(id, path)?.let { return it }
            // 2026-12-06 (owner: "work when the server is off for a time"): read-only manga/anime calls are answered by
            // the phone (MangaDex / AniList) when the server gives no answer at all.
            if (!PhoneOnly.fallback(method, path) && !PhoneOnly.fallbackDetail(method, path)) throw e
            PhoneOnly.call(method, path, body) ?: throw e
        }
    }

    /** A plain call with no phone copies or queue (Away.replay sends the queued changes with it). */
    internal suspend fun rawCall(id: String, method: String, path: String, body: JSONObject?): JSONObject? {
        val s = paired(id)
        return api.call(s, method, path, body, 60_000)
    }

    private fun enc(s: String) = android.net.Uri.encode(s)

    // The server's movie, music and book libraries (read in pieces over the encrypted channel)
    suspend fun libraryState(id: String) = call(id, "GET", "/v1/library")
    /** 3.24 (review B2): one short-lived copy per server + library, shared by every screen (the manga reader, Home,
     *  the media hub, audiobooks, search...) - they used to download the whole list each to find one item.
     *  Concurrent asks wait for the same download; `refresh = true` always fetches anew and replaces the copy. */
    private val libCache = ConcurrentHashMap<String, Pair<Long, List<JSONObject>>>()
    private val libLocks = ConcurrentHashMap<String, Mutex>()
    private const val LIB_TTL_MS = 45_000L
    /** Same list as [libraryList], but `null` means the server did not answer rather than an empty library.
     *  The shelf needs that difference: with no connection it must show the phone's kept books, not "Nothing here yet". */
    suspend fun libraryListOrNull(id: String, kind: String, refresh: Boolean = false): List<JSONObject>? {
        val key = "$id|$kind"
        if (!refresh) libCache[key]?.let { (at, rows) -> if (System.currentTimeMillis() - at < LIB_TTL_MS) return rows }
        if (Away.knownDown(id)) return null   // 2026-12-08: server known away - the shelf shows the phone's copies at once
        val lock = libLocks.getOrPut(key) { Mutex() }
        return lock.withLock {
            if (!refresh) libCache[key]?.let { (at, rows) -> if (System.currentTimeMillis() - at < LIB_TTL_MS) return@withLock rows }
            val res = call(id, "GET", "/v1/library/$kind${if (refresh) "?refresh=1" else ""}", timeout = 60_000)
                ?: return@withLock null               // no answer: nothing cached, the next screen asks again
            val rows = res.optJSONArray("items").objects()
            libCache[key] = System.currentTimeMillis() to rows
            rows
        }
    }

    suspend fun libraryList(id: String, kind: String, refresh: Boolean = false): List<JSONObject> =
        libraryListOrNull(id, kind, refresh) ?: emptyList()
    /** Something changed this library (upload, delete, rename): the next list is fetched anew. */
    fun forgetLibrary(id: String, kind: String? = null) {
        libCache.keys.removeIf { it.startsWith("$id|") && (kind == null || it == "$id|$kind") }
    }
    /** 2026-12-17 (pick 19): several small chapters in one reply - one JSON line of {id, size}, then the files. */
    suspend fun libraryBundle(id: String, kind: String, ids: List<String>): ByteArray {
        val s = paired(id)
        return api.callBytes(s, "GET", "/v1/library/$kind/bundle?ids=${enc(ids.joinToString(","))}", readTimeoutMs = 600_000)
    }
    suspend fun libraryRead(id: String, kind: String, iid: String, offset: Long, length: Int, convert: Boolean = false): ByteArray {
        val s = paired(id)
        return api.callBytes(s, "GET", "/v1/library/$kind/${enc(iid)}/read?offset=$offset&length=$length${if (convert) "&convert=1" else ""}", readTimeoutMs = 600_000)
    }
    /** Page by page reading of a .cbz chapter (3.23): {count, size}, or null/throws when the server can't (older server,
     *  .cbr/.pdf) - the reader then downloads the whole file as before. */
    suspend fun libraryPages(id: String, kind: String, iid: String) = call(id, "GET", "/v1/library/$kind/${enc(iid)}/pages", timeout = 15_000)
    /** One page image of a .cbz chapter, exactly as stored. */
    suspend fun libraryPage(id: String, kind: String, iid: String, n: Int): ByteArray {
        val s = paired(id)
        return api.callBytes(s, "GET", "/v1/library/$kind/${enc(iid)}/page/$n", readTimeoutMs = 60_000)
    }
    /** A book's own audiobook file (sibling, same stem) - same chunked shape as [libraryRead]. */
    suspend fun libraryAudioRead(id: String, iid: String, offset: Long, length: Int): ByteArray {
        val s = paired(id)
        val v = ReadAloud.audioVariant.takeIf { it.isNotBlank() }?.let { "&variant=" + enc(it) } ?: ""
        return api.callBytes(s, "GET", "/v1/library/books/${enc(iid)}/audio_read?offset=$offset&length=$length$v", readTimeoutMs = 600_000)
    }
    /** Send one picked file into the server's library in 3 MB pieces; the server keeps what it has, so a retry resumes. */
    suspend fun libraryUpload(ctx: android.content.Context, id: String, kind: String, uri: android.net.Uri, name: String, size: Long,
                              folder: String = "", startAt: Long = 0L, progress: (Long) -> Unit) {
        val s = paired(id)
        val chunk = 3 * 1024 * 1024
        var offset = 0L
        var input = ctx.contentResolver.openInputStream(uri) ?: throw java.io.IOException("can't read $name")
        // 2026-12-07 (UploadQueue): carry on from where the last try stopped; the server answers with what it really
        // holds when that is less, and the loop below rewinds to it
        try {
            if (startAt in 1 until size) { skipFully(input, startAt); offset = startAt }
            val buf = ByteArray(chunk)
            while (offset < size) {
                val n = readFull(input, buf)
                if (n <= 0) throw java.io.IOException("$name got shorter while uploading")
                val q = "/v1/library/$kind/upload?name=${enc(name)}&offset=$offset&total=$size" +
                    (if (folder.isNotBlank()) "&folder=${enc(folder)}" else "")
                val have = api.callRaw(s, "POST", q, if (n == chunk) buf else buf.copyOf(n))?.optLong("have", -1) ?: -1
                if (have == offset + n) offset = have
                else if (have in 0 until offset + n) {
                    input.close()
                    input = ctx.contentResolver.openInputStream(uri) ?: throw java.io.IOException("can't read $name")
                    skipFully(input, have)
                    offset = have
                } else throw java.io.IOException("unexpected reply while uploading $name")
                progress(offset)
            }
        } finally { input.close(); forgetLibrary(id, kind) }
    }
    suspend fun libraryRename(id: String, kind: String, iid: String, name: String) =
        call(id, "POST", "/v1/library/$kind/${enc(iid)}/rename", JSONObject().put("name", name)).also { forgetLibrary(id, kind) }
    suspend fun libraryDelete(id: String, kind: String, iid: String) =
        call(id, "DELETE", "/v1/library/$kind/${enc(iid)}").also { forgetLibrary(id, kind) }
    /** Every audiobook on the server, each with the book it plays through (2026-11-23 Audiobooks page). */
    suspend fun audiobooks(id: String, refresh: Boolean = false) = call(id, "GET", "/v1/audiobooks?refresh=${if (refresh) 1 else 0}")
    suspend fun audiobookDelete(id: String, aid: String) = call(id, "DELETE", "/v1/audiobooks/${enc(aid)}")
    // Long storage for books, films and series (2026-11-23): hidden, not moved (SSD files go to the hard drive)
    suspend fun longstore(id: String) = call(id, "GET", "/v1/longstore")
    /** Get one episode now (2026-12-14): Sonarr monitors and searches for just that episode. */
    suspend fun arrEpisode(id: String, episodeId: Int) = call(id, "POST", "/v1/arr/episode", JSONObject().put("episode_id", episodeId), 60_000)
    /** Get just one season of a series / anime (2026-11-23). */
    suspend fun arrSeason(id: String, tvdb: Int, season: Int, anime: Boolean, high: Boolean = false,
                          quality: String? = null, dub: Boolean = false) =
        call(id, "POST", "/v1/arr/season", JSONObject().put("tvdb", tvdb).put("season", season)
            .put("anime", anime).put("high", high || quality == DownloadQuality.ORIGINAL)
            .putOpt("quality", quality).put("dub", dub), 90_000)
    // Search screen suggestions (2026-11-23): from what you have, and what is popular
    suspend fun similar(id: String, kind: String, title: String) =
        call(id, "GET", "/v1/similar?kind=${enc(kind)}&title=${enc(title)}", timeout = 70_000)
    /** Delete an anime: folder to ~/TV/.trash, its downloads cancelled, Sonarr forgets it (2026-11-23). */
    suspend fun animeRemove(id: String, sonarrId: Int) = call(id, "POST", "/v1/anime/remove", JSONObject().put("id", sonarrId), 90_000)
    /** 2026-12-13 relay (owner: server downloads, phone keeps, server deletes its copy): the series that have it on. */
    suspend fun animeRelay(id: String) = call(id, "GET", "/v1/anime/relay", timeout = 20_000)
    suspend fun animeRelaySet(id: String, sonarrId: Int, title: String, on: Boolean) =
        call(id, "POST", "/v1/anime/relay", JSONObject().put("id", sonarrId).put("title", title).put("on", on), 30_000)
    /** 2026-12-13 phone as storage: the manga relay (server follows + downloads, phone keeps, server deletes its CBZ). */
    suspend fun mangaRelay(id: String) = call(id, "GET", "/v1/manga/relay", timeout = 20_000)
    suspend fun mangaRelaySet(id: String, mid: String, on: Boolean) =
        call(id, "POST", "/v1/manga/relay", JSONObject().put("mid", mid).put("on", on), 30_000)
    suspend fun mangaRelayDone(id: String, mid: String, iid: String, size: Long) =
        call(id, "POST", "/v1/manga/relay/done", JSONObject().put("mid", mid).put("iid", iid).put("size", size), 60_000)
    /** 2026-12-13: "use the phone as storage" for EVERY anime / manga ({anime, manga}); per-series relay still exists. */
    suspend fun phoneRelay(id: String) = call(id, "GET", "/v1/phone/relay", timeout = 15_000)
    suspend fun phoneRelaySet(id: String, kind: String, on: Boolean) = call(id, "POST", "/v1/phone/relay", JSONObject().put(kind, on), 20_000)
    /** What this phone keeps for [id] (the server shows the phone as a storage unit). */
    suspend fun phoneStorage(id: String) = call(id, "GET", "/v1/phone/storage", timeout = 20_000)
    suspend fun phoneInventory(id: String, body: JSONObject) = call(id, "POST", "/v1/phone/inventory", body, 60_000)
    /** The phone holds a complete copy: the server deletes its own if every relay check passes (409 = it kept it). */
    suspend fun animeRelayDone(id: String, jfId: String, size: Long) =
        call(id, "POST", "/v1/anime/relay/done", JSONObject().put("jf_id", jfId).put("size", size), 60_000)
    /** Anime page "New episodes": yours (newest aired episode each) and other anime that aired this week. */
    suspend fun animeNew(id: String) = call(id, "GET", "/v1/anime/new", timeout = 40_000)
    suspend fun forYou(id: String, kind: String) = call(id, "GET", "/v1/foryou?kind=${enc(kind)}", timeout = 70_000)
    suspend fun popularBooks(id: String) = call(id, "GET", "/v1/popular/books", timeout = 30_000)
    suspend fun popularManga(id: String) = call(id, "GET", "/v1/popular/manga", timeout = 30_000)
    suspend fun longstoreHide(id: String, kind: String, key: String, title: String, hide: Boolean) =
        modCall(id, "POST", "/v1/longstore/hide", JSONObject().put("kind", kind).put("key", key).put("title", title).put("hide", hide))
    suspend fun longstoreAuto(id: String, kind: String, on: Boolean) =
        modCall(id, "POST", "/v1/longstore/auto", JSONObject().put("kind", kind).put("on", on))
    suspend fun longstoreDelete(id: String, kind: String, key: String) =
        modCall(id, "POST", "/v1/longstore/delete", JSONObject().put("kind", kind).put("key", key))
    /** Moves a file into a subfolder ("collection") of its library root; an empty [folder] moves it back to the root. */
    suspend fun libraryMove(id: String, kind: String, iid: String, folder: String) =
        call(id, "POST", "/v1/library/$kind/${enc(iid)}/move", JSONObject().put("folder", folder)).also { forgetLibrary(id, kind) }
    /** A book's small cover JPEG, or null when it has none. */
    suspend fun libraryBookMeta(id: String, iid: String) =
        call(id, "GET", "/v1/library/books/${enc(iid)}/metadata", timeout = 60_000)
    /** Public details (cover, description, author, rating, pages) for a book found online. */
    suspend fun booksDetails(id: String, q: String) = call(id, "GET", "/v1/books/details?q=${enc(q)}", timeout = 60_000)
    /** Suggestions based on the owner's shelf and reading history. */
    suspend fun booksRecommend(id: String, limit: Int = 12) = call(id, "GET", "/v1/books/recommend?limit=$limit", timeout = 60_000)
    /** Cover art for a searched book; the server fetches it so the phone never calls an outside site. */
    suspend fun booksCover(id: String, q: String): ByteArray? {
        val s = server(id) ?: return null
        return runCatching { api.callBytes(s, "GET", "/v1/books/cover?q=${enc(q)}", readTimeoutMs = 30_000) }
            .getOrNull()?.takeIf { it.isNotEmpty() }
    }
    /** Small cached cover for any library kind: books by default, YouTube thumbnails use kind = "youtube". */
    suspend fun libraryCover(id: String, iid: String, kind: String = "books"): ByteArray? {
        val s = server(id) ?: return null
        return runCatching { api.callBytes(s, "GET", "/v1/library/$kind/${enc(iid)}/cover", readTimeoutMs = 30_000) }.getOrNull()?.takeIf { it.isNotEmpty() }
    }
    /** Free books (Project Gutenberg, Standard Ebooks) to add to the library. */
    suspend fun booksOpenSearch(id: String, q: String) = call(id, "GET", "/v1/books/open/search?q=${enc(q)}", timeout = 60_000)?.optJSONArray("results").objects()
    suspend fun bookSites(id: String) = call(id, "GET", "/v1/books/sites")?.optJSONArray("sites").objects()
    suspend fun bookSiteSave(id: String, site: JSONObject) = call(id, "POST", "/v1/books/sites", site)
    suspend fun bookSiteDelete(id: String, siteId: String) = call(id, "DELETE", "/v1/books/sites/${enc(siteId)}")
    suspend fun booksOpenGet(id: String, book: JSONObject) = call(id, "POST", "/v1/books/open/get", book, timeout = 180_000)
    /** Annas Archive result cards from the owner's own mirror (off unless [annas] is enabled on the server). */
    suspend fun booksFind(id: String, q: String) = call(id, "GET", "/v1/books/find?q=${enc(q)}", timeout = 60_000)
    /** Grab one result by its position in the last search; only the server sees the mirror's file link. */
    suspend fun booksFindGrab(id: String, q: String, index: Int) =
        call(id, "POST", "/v1/books/find/grab", JSONObject().put("q", q).put("index", index), timeout = 180_000)
    /** Owner-only Annas mirror setting: {enabled, mirror, flaresolverr, preview}. Never sent for an account session. */
    suspend fun annasSettings(id: String) = call(id, "GET", "/v1/books/annas")
    suspend fun annasSettingsSave(id: String, enabled: Boolean, mirror: String, flaresolverr: String = "") =
        call(id, "POST", "/v1/books/annas", JSONObject().put("enabled", enabled).put("mirror", mirror)
            .put("flaresolverr", flaresolverr))
    /** Try a mirror before saving it: {count, cards}. FlareSolverr solves the mirror's browser check. */
    suspend fun annasCheck(id: String, mirror: String, flaresolverr: String = "", q: String = "test") =
        call(id, "POST", "/v1/books/annas/check", JSONObject().put("mirror", mirror)
            .put("flaresolverr", flaresolverr).put("q", q))

    // Books: one-tap audiobook / full-series jobs. The server picks the releases; the phone only follows progress.
    suspend fun booksAudioAuto(id: String, bookIds: List<String>) = call(id, "POST", "/v1/library/books/audio-auto",
        JSONObject().put("book_ids", org.json.JSONArray(bookIds)), timeout = 60_000)
    suspend fun booksAudioAutoStatus(id: String, jid: String) =
        call(id, "GET", "/v1/library/books/audio-auto/${enc(jid)}", timeout = 60_000)
    suspend fun booksSeriesAuto(id: String, name: String, author: String) = call(id, "POST", "/v1/library/books/series-auto",
        JSONObject().put("name", name).put("author", author), timeout = 60_000)
    suspend fun booksSeriesAutoStatus(id: String, jid: String) =
        call(id, "GET", "/v1/library/books/series-auto/${enc(jid)}", timeout = 60_000)

    // Manga (inside Media): the server finds series, saves chapters as CBZ into the Manga library and checks for
    // new chapters. Owner request: arrivals are listed under New and never raise a phone warning.
    suspend fun mangaState(id: String) = call(id, "GET", "/v1/manga", timeout = 60_000)
    /** One tile per downloaded series, with its saved chapters - read straight from the computer's disk. */
    suspend fun mangaLibrary(id: String, iid: String = "") =
        call(id, "GET", "/v1/manga/library" + (if (iid.isNotBlank()) "?iid=${enc(iid)}" else ""), timeout = 60_000)
    /** 2026-12-06 (owner: "make the search go through the phone"): MangaDex is asked by the phone itself; the server only
     *  adds its other catalogs (Weeb Central, MangaKatana, ...). Same {"results": [...]} reply as before. */
    suspend fun mangaSearch(id: String, q: String): JSONObject = JSONObject().put("results", org.json.JSONArray(
        phoneFirstMangaSearch(id, q) { call(id, "GET", "/v1/manga/search?q=${enc(q)}&mangadex=0", timeout = 30_000)?.optJSONArray("results").objects() }))
    /** Only the server's other catalogs (the search screen shows MangaDex first, these when they arrive). */
    suspend fun mangaSources(id: String, title: String) = call(id, "GET", "/v1/manga/sources?title=${enc(title)}", timeout = 60_000)
    suspend fun mangaSearchExtras(id: String, q: String) =
        if (PhoneOnly.isPhone(id)) emptyList() else call(id, "GET", "/v1/manga/search?q=${enc(q)}&mangadex=0", timeout = 30_000)?.optJSONArray("results").objects()
    /** Detail card for a searched or followed series: chapters, description, rating, tags, cover. */
    suspend fun mangaDetails(id: String, mid: String) = call(id, "GET", "/v1/manga/${enc(mid)}/details", timeout = 60_000)
    /** New series picked from what's followed and read; `titles` are the phone's own read/liked series. */
    suspend fun mangaRecommend(id: String, titles: List<String> = emptyList(), limit: Int = 12) =
        call(id, "GET", "/v1/manga/recommend?limit=$limit" + titles.joinToString("") { "&titles=${enc(it)}" }, timeout = 60_000)
    suspend fun mangaChapters(id: String, mid: String) = call(id, "GET", "/v1/manga/${enc(mid)}/chapters", timeout = 60_000)
    suspend fun mangaFollow(id: String, mid: String, title: String, cover: String) =
        call(id, "POST", "/v1/manga/follow", JSONObject().put("id", mid).put("title", title).put("cover", cover), timeout = 600_000)
    /** Saved liked / want-to-read series. One tap saves the series only - no follow, no chapters, no download. */
    suspend fun mangaLikes(id: String) = call(id, "GET", "/v1/manga/likes", timeout = 60_000)
    suspend fun mangaLikeAdd(id: String, mid: String, title: String, cover: String, url: String,
                             status: String = "liked") = call(id, "POST", "/v1/manga/likes",
        JSONObject().put("id", mid).put("title", title).put("cover", cover).put("url", url).put("status", status))
    suspend fun mangaLikeStatus(id: String, key: String, status: String) =
        call(id, "POST", "/v1/manga/likes/status", JSONObject().put("key", key).put("status", status))
    suspend fun mangaLikeRemove(id: String, key: String) =
        call(id, "POST", "/v1/manga/likes/remove", JSONObject().put("key", key))
    /** Reading or To read: both download quietly; only the Manga page's New shelf lists arrivals. */
    suspend fun mangaStatus(id: String, mid: String, status: String) =
        call(id, "POST", "/v1/manga/status", JSONObject().put("id", mid).put("status", status))
    /** One-shot migration of old follows: {mid: status}. One request and one server file write, not 46. */
    suspend fun mangaStatusMigrate(id: String, updates: JSONObject) =
        call(id, "POST", "/v1/manga/status/migrate", updates)
    suspend fun mangaUnfollow(id: String, mid: String) =
        call(id, "POST", "/v1/manga/unfollow", JSONObject().put("id", mid))
    /** Remove a series and its saved chapters/cover from Books/Manga. */
    suspend fun mangaRemove(id: String, mid: String, deleteFiles: Boolean = true) =
        call(id, "POST", "/v1/manga/remove", JSONObject().put("id", mid).put("delete_files", deleteFiles), timeout = 120_000)
    /** The saved cover art (server-side), so the phone never calls MangaDex itself. */
    suspend fun mangaCover(id: String, mid: String): ByteArray? {
        val s = server(id) ?: return null
        return runCatching { api.callBytes(s, "GET", "/v1/manga/${enc(mid)}/cover", readTimeoutMs = 30_000) }
            .getOrNull()?.takeIf { it.isNotEmpty() }
    }
    suspend fun mangaDownload(id: String, mid: String, chapter: JSONObject) =
        call(id, "POST", "/v1/manga/${enc(mid)}/download", chapter, timeout = 600_000)
    /** Backfill every chapter of one series (manual button; periodic checks stay bounded). */
    suspend fun mangaDownloadAll(id: String, mid: String) =
        call(id, "POST", "/v1/manga/${enc(mid)}/download-all", JSONObject(), timeout = 60_000)
    /** Check all followed series; the old empty path segment (/v1/manga//check) was a 404. */
    suspend fun mangaBackfill(id: String) = call(id, "POST", "/v1/manga/backfill", JSONObject())
    suspend fun mangaBackfillStatus(id: String) = call(id, "GET", "/v1/manga/backfill")
    /** Checks run as background jobs on the agent: a 55-series check used to hold one HTTP request open
     *  for minutes and made the phone/agent look dead. Start it, then poll the small status response. */
    suspend fun mangaCheck(id: String, mid: String = ""): JSONObject? {
        val started = if (mid.isBlank())
            call(id, "POST", "/v1/manga/check", timeout = 30_000)
        else call(id, "POST", "/v1/manga/${enc(mid)}/check", timeout = 30_000)
        val job = started?.optString("job").orEmpty()
        if (job.isBlank()) return started          // old agent: synchronous result
        val deadline = System.currentTimeMillis() + 10 * 60 * 1000L
        while (true) {
            val status = call(id, "GET", "/v1/manga/check/${enc(job)}", timeout = 15_000) ?: return null
            if (status.optBoolean("done", false) || !status.optBoolean("running", false)) return status
            if (System.currentTimeMillis() > deadline) throw IllegalStateException("the check is still running on the computer")
            delay(1_500)
        }
    }
    suspend fun mangaSettingsSave(id: String, body: JSONObject) = call(id, "POST", "/v1/manga/settings", body)
    /** Import a pasted list of MangaDex titles, links or UUIDs; poll the returned job until done. */
    suspend fun mangaImport(id: String, text: String) =
        call(id, "POST", "/v1/manga/import", JSONObject().put("text", text), timeout = 60_000)
    suspend fun mangaImportStatus(id: String, job: String) = call(id, "GET", "/v1/manga/import/${enc(job)}", timeout = 60_000)
    // YouTube downloader (Library > Movies > Download from YouTube): a server-side background job.
    suspend fun youtubeStart(id: String, url: String) = call(id, "POST", "/v1/library/youtube", JSONObject().put("url", url))
    suspend fun youtubeStatus(id: String, jobId: String) = call(id, "GET", "/v1/library/youtube/${enc(jobId)}")
    suspend fun youtubeRecent(id: String) = call(id, "GET", "/v1/library/youtube")
    suspend fun searchFix(id: String, q: String, kind: String) = call(id, "GET", "/v1/search/fix?q=${enc(q)}&kind=${enc(kind)}", timeout = 20_000)
    suspend fun spotifyImport(id: String, url: String) = call(id, "POST", "/v1/music/spotify", JSONObject().put("url", url), timeout = 60_000)
    suspend fun spotifyJob(id: String, job: String) = call(id, "GET", "/v1/music/spotify/${enc(job)}")

    suspend fun booksState(id: String) = call(id, "GET", "/v1/books/state")
    suspend fun booksSave(id: String, state: JSONObject) = call(id, "PUT", "/v1/books/state", state)

    /** Audiobook places use the watch's merge-on-write endpoint: a late phone save cannot wind a
     *  book back, and it does not PUT a whole stale books-state root from the text reader. */
    suspend fun audioPlace(id: String, aid: String) = call(id, "GET", "/v1/audiobooks/${enc(aid)}/place", timeout = 5_000)
    suspend fun audioPlaceSave(id: String, aid: String, ms: Long, dur: Long, at: Long) =
        call(id, "POST", "/v1/audiobooks/${enc(aid)}/place",
            JSONObject().put("ms", ms).put("dur", dur).put("at", at), 15_000)

    // AI-assisted reading plan for the TTS reader (BookTts.kt): a local LLM on the server tags which
    // paragraphs to skip and which are male/female dialogue, once per book, better than the on-device
    // heuristic alone. Null plan/"none" status just means "use the on-device heuristic instead."
    suspend fun readingPlan(id: String, iid: String) = call(id, "GET", "/v1/books/${enc(iid)}/reading_plan")
    suspend fun readingPlanStart(id: String, iid: String) = call(id, "POST", "/v1/books/${enc(iid)}/reading_plan")

    // Watch control for ReadAloudService (2026-11-10): reports what's playing and picks up any
    // pending pause/resume/stop from a watch in the same call - see agent/listen_control.py.
    suspend fun listenReport(id: String, playing: Boolean, title: String, paused: Boolean) =
        call(id, "POST", "/v1/books/listen/report", JSONObject().put("playing", playing).put("title", title).put("paused", paused))

    // Server-driven screens (panels.py): the list, one layout, then whatever route a block points at
    suspend fun panels(id: String) = call(id, "GET", "/v1/panels")?.optJSONArray("panels").objects()
    suspend fun panel(id: String, pid: String) = call(id, "GET", "/v1/panel/${enc(pid)}")
    suspend fun programs(id: String) = call(id, "GET", "/v1/programs")
    suspend fun profileRequest(id: String, body: JSONObject) = call(id, "POST", "/v1/profile/request", body)
    suspend fun profileRequests(id: String) = call(id, "GET", "/v1/manager/profile-requests")
    suspend fun profileRequestDecide(id: String, name: String, body: JSONObject) = call(id, "POST", "/v1/manager/profile-requests/${enc(name)}", body)
    suspend fun mangaLanguage(id: String, mid: String, lang: String) = call(id, "POST", "/v1/manga/${enc(mid)}/language", JSONObject().put("lang", lang), 60_000)
    suspend fun programInstall(id: String, pid: String) = call(id, "POST", "/v1/programs/${enc(pid)}/install", JSONObject())
    suspend fun panelCall(id: String, method: String, path: String, body: JSONObject? = null) =
        call(id, method, path, if (method == "GET") null else (body ?: JSONObject()), timeout = 60_000)

    // Other machines that lend their power (gaming PC with the GPU), managers only
    suspend fun computeAll(id: String) = call(id, "GET", "/v1/compute", timeout = 40_000)
    suspend fun computeSave(id: String, node: JSONObject) = call(id, "POST", "/v1/compute/nodes", node)
    suspend fun computeDelete(id: String, nid: String) = call(id, "DELETE", "/v1/compute/nodes/${enc(nid)}")
    suspend fun computeWake(id: String, nid: String) = call(id, "POST", "/v1/compute/nodes/${enc(nid)}/wake", JSONObject())
    suspend fun computeAsk(id: String, nid: String, prompt: String) =
        call(id, "POST", "/v1/compute/nodes/${enc(nid)}/ask", JSONObject().put("prompt", prompt), timeout = 200_000)?.optString("reply")
    suspend fun computeAutoWake(id: String, on: Boolean) = call(id, "POST", "/v1/compute/auto-wake", JSONObject().put("on", on))
    // Quick actions added / changed from the phone (managers)
    /** The old one-switch version of the tunnel rules: on = every kind except videos, off = books and documents only. */
    suspend fun setTunnelHeavy(id: String, on: Boolean) = setTunnelKinds(id, if (on) TunnelRule.KINDS.map { it.first }.toSet() - "videos" else TunnelRule.DEFAULT)

    /** Which kinds may use the free tunnel: this phone's copy + the server's list (manager phones only; others just keep their copy). */
    suspend fun setTunnelKinds(id: String, kinds: Set<String>) {
        TunnelRule.setAllowed(app, kinds)
        runCatching { call(id, "POST", "/v1/manager/tunnel-rules", JSONObject().put("allowed", JSONArray(kinds.toList()))) }
    }

    /** Pull the server's tunnel rules into this phone (every phone may read them). */
    suspend fun refreshTunnelRules(id: String) {
        runCatching {
            call(id, "GET", "/v1/tunnel-rules")?.optJSONArray("allowed")?.let { a ->
                TunnelRule.setAllowed(app, (0 until a.length()).map { a.getString(it) }.toSet())
            }
        }
    }

    suspend fun actionsAll(id: String) = call(id, "GET", "/v1/manager/actions")?.optJSONArray("actions").objects()
    suspend fun actionSave(id: String, spec: JSONObject) = call(id, "POST", "/v1/manager/actions", spec)
    suspend fun actionDelete(id: String, aid: String) = call(id, "DELETE", "/v1/manager/actions/${enc(aid)}")

    /** One DNS question for the blocker (raw packet in, raw answer out). */
    suspend fun dnsQuery(id: String, packet: ByteArray): ByteArray {
        val s = paired(id)
        return api.callBytes(s, "POST", "/v1/dns", packet, 3_000)
    }
    suspend fun dnsState(id: String) = call(id, "GET", "/v1/manager/dns")
    suspend fun dnsChange(id: String, body: JSONObject) = call(id, "POST", "/v1/manager/dns", body)

    /** Tool requests of other people's Claude chats that wait for a manager's OK. */
    suspend fun chatWaiting(id: String) = call(id, "GET", "/v1/manager/chat")?.optJSONArray("waiting").objects()
    suspend fun chatDecide(id: String, who: String, allow: Boolean) =
        call(id, "POST", "/v1/manager/chat/perm", JSONObject().put("who", who).put("a", if (allow) "allow" else "deny"))

    /** A web-UI session for the in-app browser (books, screens, camera...): as the manager, or as the account signed in on this phone. */
    suspend fun webSession(id: String, asManager: Boolean): JSONObject? {
        val s = paired(id)
        if (!asManager) ensureSession(id)
        return api.call(s, "POST", "/v1/websession", JSONObject(), session = if (asManager) null else profileSession[id])
    }

    suspend fun history(id: String) = call(id, "GET", "/v1/history?points=90")?.let(History::parse)
    suspend fun docker(id: String, name: String, verb: String) = call(id, "POST", "/v1/docker/${enc(name)}/$verb", JSONObject(), 120_000)
    suspend fun container(id: String, name: String, lines: Int) = call(id, "GET", "/v1/docker/${enc(name)}?lines=$lines")
    suspend fun runAction(id: String, actionId: String) = call(id, "POST", "/v1/actions/$actionId", JSONObject())!!.getString("id")
    suspend fun job(id: String, jobId: String) = call(id, "GET", "/v1/jobs/$jobId")?.let(Overview::parseJob)
    suspend fun processes(id: String) = call(id, "GET", "/v1/processes")?.optJSONArray("p").objects()
    suspend fun kill(id: String, pid: Int) = call(id, "POST", "/v1/processes/$pid/kill", JSONObject())
    suspend fun power(id: String, verb: String) = call(id, "POST", "/v1/power/$verb", JSONObject())
    suspend fun claude(id: String) = call(id, "GET", "/v1/claude?after=-1")
    suspend fun ask(id: String, text: String, new: Boolean) = call(id, "POST", "/v1/claude", JSONObject().put("x", text).put("new", new), 60_000)
    suspend fun claudeAnswer(id: String, body: JSONObject): JSONObject? {
        val r = call(id, "POST", "/v1/claude/perm", body)
        dropRequest(id) { it.copy(claudePending = false, alerts = it.alerts.filterNot { a -> a.id == "claude:perm" }) }
        return r
    }
    suspend fun claudeStop(id: String) = call(id, "POST", "/v1/claude/stop", JSONObject())
    /** Approve or deny; the request disappears from the screen and the notification at once. */
    suspend fun approveAccess(id: String, aid: String, ok: Boolean): JSONObject? {
        val r = call(id, "POST", "/v1/access/approve", JSONObject().put("aid", aid).put("ok", ok))
        dropRequest(id) { it.copy(pendingAccess = it.pendingAccess.filterNot { p -> p.aid == aid }, alerts = it.alerts.filterNot { a -> a.id == "access:$aid" }) }
        runCatching { Alerts.cancel(app, id, "access:$aid") }
        return r
    }

    private fun dropRequest(id: String, change: (Overview) -> Overview) =
        overviews.update { m -> m[id]?.let { m + (id to change(it)) } ?: m }
    suspend fun disks(id: String) = call(id, "GET", "/v1/disks", timeout = 120_000)?.optJSONArray("d").objects()
    suspend fun schedules(id: String) = call(id, "GET", "/v1/schedules")
    suspend fun saveSchedule(id: String, body: JSONObject) = call(id, "POST", "/v1/schedules", body)
    suspend fun deleteSchedule(id: String, sid: String) = call(id, "DELETE", "/v1/schedules/$sid")
    suspend fun service(id: String, unit: String, verb: String) = call(id, "POST", "/v1/services/${enc(unit)}/$verb", JSONObject(), 90_000)
    suspend fun serviceLogs(id: String, unit: String, lines: Int) = call(id, "GET", "/v1/services/${enc(unit)}/logs?lines=$lines")?.optString("logs").orEmpty()
    suspend fun serviceLogsFollow(id: String, unit: String, lines: Int, after: String, errors: Boolean) =
        call(id, "GET", "/v1/services/${enc(unit)}/logs?lines=$lines&after=${enc(after)}&errors=${if (errors) 1 else 0}")
    suspend fun containerLogsFollow(id: String, name: String, lines: Int, after: String, errors: Boolean) =
        call(id, "GET", "/v1/docker/${enc(name)}/logs?lines=$lines&after=${enc(after)}&errors=${if (errors) 1 else 0}")
    suspend fun network(id: String, rescan: Boolean) = call(id, "GET", "/v1/network?rescan=${if (rescan) 1 else 0}", timeout = 120_000)
    // 2026-12-07: server Wi-Fi, download hold, naming devices (agent/routes_net.py)
    suspend fun wifiStatus(id: String) = call(id, "GET", "/v1/manager/wifi", timeout = 30_000)
    suspend fun wifiScan(id: String) = call(id, "GET", "/v1/manager/wifi/scan", timeout = 60_000)
    suspend fun wifiAdd(id: String, ssid: String, password: String) =
        call(id, "POST", "/v1/manager/wifi", JSONObject().put("ssid", ssid).put("password", password), timeout = 160_000)
    suspend fun wifiForget(id: String, ssid: String) = call(id, "DELETE", "/v1/manager/wifi/${enc(ssid)}", timeout = 160_000)
    suspend fun netHold(id: String) = call(id, "GET", "/v1/manager/net/hold")
    /** Lift the hold; apps = also start the stopped VPN + qBittorrent + *arr + Stacks, newest downloads first. */
    suspend fun netResume(id: String, apps: Boolean) = call(id, "POST", "/v1/manager/net/resume", JSONObject().put("apps", apps), 60_000)
    suspend fun netHoldSet(id: String, on: Boolean) = call(id, "POST", "/v1/manager/net/hold", JSONObject().put("on", on))
    /** 2026-12-07 (pick 36): a hold that lifts itself after `minutes`; a longer hold already on is left alone. */
    suspend fun netHoldFor(id: String, minutes: Int) = call(id, "POST", "/v1/manager/net/hold",
        JSONObject().put("on", true).put("minutes", minutes).put("note", "two-finger hush from the app"))
    // 2026-12-07 (Orbit picks II / III): routes_orbit.py, the briefing weather and photo memories
    suspend fun briefingWeather(id: String) = call(id, "GET", "/v1/briefing/weather", timeout = 20_000)
    suspend fun upcoming(id: String, days: Int = 7) = call(id, "GET", "/v1/upcoming?days=$days", timeout = 30_000)
    suspend fun filesSmart(id: String, kind: String) = call(id, "GET", "/v1/files/smart?kind=${enc(kind)}", timeout = 30_000)
    suspend fun devicesStrip(id: String) = call(id, "GET", "/v1/devices/strip", timeout = 15_000)
    suspend fun memories(id: String) = call(id, "GET", "/v1/memories", timeout = 60_000)
    suspend fun networkName(id: String, mac: String, name: String) =
        call(id, "POST", "/v1/network/${enc(mac)}/name", JSONObject().put("name", name))
    suspend fun speedtest(id: String) = call(id, "POST", "/v1/network/speedtest", JSONObject(), 120_000)
    suspend fun steamGames(id: String) = call(id, "GET", "/v1/steam/games")?.optJSONArray("g").objects()
    suspend fun steamLaunch(id: String, appId: String) = call(id, "POST", "/v1/steam/launch/$appId", JSONObject())
    /** 2026-12-18: is a game on this PC / the gaming PC, and ask that PC's Steam to install it. */
    suspend fun steamInstallStatus(id: String, appId: String) = call(id, "GET", "/v1/steam/install/$appId", timeout = 30_000)
    suspend fun steamInstall(id: String, appId: String, where: String) =
        call(id, "POST", "/v1/steam/install/$appId", JSONObject().put("where", where), timeout = 240_000)
    suspend fun steamFriends(id: String) = call(id, "GET", "/v1/steam/friends")?.optJSONArray("f").objects()
    suspend fun gaming(id: String, verb: String) = call(id, "POST", "/v1/gaming/$verb", JSONObject(), 60_000)

    // ------------------------------------------------------------------ manager / profiles / cloud / modules
    // read by many request threads at once, changed by a sign-in on any of them
    val profileSession = ConcurrentHashMap<String, String>()   // serverId -> ephemeral session token (in memory only)
    val profileName = ConcurrentHashMap<String, String>()
    val profilePerms = ConcurrentHashMap<String, List<String>>()
    /** Observable "who is signed in" so screens refresh when a profile logs in/out. */
    val sessionFlow = MutableStateFlow<Map<String, String>>(emptyMap())

    suspend fun managerState(id: String) = call(id, "GET", "/v1/manager/state")
        ?.also { st -> if (st.has("is_manager")) ManagerCache.put(id, st.optBoolean("is_manager")) }   // remembered for instant tabs
    suspend fun managerProfiles(id: String) = call(id, "GET", "/v1/manager/profiles")
    suspend fun managerCloudList(id: String, profile: String, path: String) =
        call(id, "GET", "/v1/manager/cloud/list?profile=${enc(profile)}&path=${enc(path)}")
    suspend fun managerCloudRead(id: String, profile: String, path: String): ByteArray {
        val s = paired(id)
        return api.callBytes(s, "GET", "/v1/manager/cloud/read?profile=${enc(profile)}&path=${enc(path)}")
    }
    // Accounts (profiles): each gets its own private cloud + photo library. Manager devices only.
    suspend fun profileCreate(id: String, name: String, password: String, perms: List<String>, quota: Long) =
        call(id, "POST", "/v1/manager/profiles", JSONObject().put("name", name).put("password", password)
            .put("perms", org.json.JSONArray(perms)).put("quota", quota))
    suspend fun profilePerms(id: String, name: String, perms: List<String>) =
        call(id, "POST", "/v1/manager/profiles/${enc(name)}/perms", JSONObject().put("perms", org.json.JSONArray(perms)))
    /** Per-account media rules: {off: [movies|series|anime|music], music_folders: [...]} (2026-11-22). */
    suspend fun profileMedia(id: String, name: String, body: JSONObject) = call(id, "POST", "/v1/manager/profiles/${enc(name)}/media", body)
    suspend fun profileQuota(id: String, name: String, quota: Long) =
        call(id, "POST", "/v1/manager/profiles/${enc(name)}/quota", JSONObject().put("quota", quota))
    suspend fun profilePassword(id: String, name: String, password: String) =
        call(id, "POST", "/v1/manager/profiles/${enc(name)}/password", JSONObject().put("password", password))
    suspend fun profileTrashEmpty(id: String, name: String) =
        call(id, "POST", "/v1/manager/profiles/${enc(name)}/trash/empty", JSONObject())
    suspend fun profileRemove(id: String, name: String, files: Boolean) =
        call(id, "DELETE", "/v1/manager/profiles/${enc(name)}?files=${if (files) 1 else 0}")
    // Where an account's files and auto-synced photos live on the PC (which drive + folder). Manager devices only.
    suspend fun syncDest(id: String, profile: String) = call(id, "GET", "/v1/manager/sync-dest?profile=${enc(profile)}")
    suspend fun storageVolumes(id: String) = call(id, "GET", "/v1/manager/storage/volumes")
    suspend fun storageBrowse(id: String, path: String) = call(id, "GET", "/v1/manager/storage/browse?path=${enc(path)}")
    suspend fun storageMkdir(id: String, parent: String, name: String) =
        call(id, "POST", "/v1/manager/storage/mkdir", JSONObject().put("parent", parent).put("name", name))
    suspend fun syncDestCheck(id: String, profile: String, path: String, existing: String) =
        call(id, "POST", "/v1/manager/sync-dest/check", JSONObject().put("profile", profile).put("path", path).put("existing", existing))
    suspend fun syncDestApply(id: String, profile: String, path: String?, layout: String?, existing: String) =
        call(id, "POST", "/v1/manager/sync-dest", JSONObject().put("profile", profile).put("existing", existing)
            .also { if (path != null) it.put("path", path); if (layout != null) it.put("layout", layout) }, 60_000)
    suspend fun syncDestReset(id: String, profile: String, existing: String) =
        call(id, "DELETE", "/v1/manager/sync-dest?profile=${enc(profile)}&existing=$existing", null, 60_000)
    suspend fun syncDestJob(id: String, job: String) = call(id, "GET", "/v1/manager/sync-dest/jobs/${enc(job)}")
    suspend fun syncDestCancel(id: String, job: String) = call(id, "POST", "/v1/manager/sync-dest/jobs/${enc(job)}/cancel", JSONObject())
    // The PC's own passwords (web UI, pen home password). Only "set or not" ever comes back.
    suspend fun passwordsState(id: String) = call(id, "GET", "/v1/manager/passwords")
    // Password vault: an opaque encrypted blob (see Vault.kt + agent/routes_vault.py) -- this repo
    // never sees a passphrase or plaintext, only ciphertext bytes to store/retrieve.
    suspend fun vaultState(id: String) = call(id, "GET", "/v1/vault/state")
    suspend fun vaultSave(id: String, blob: JSONObject) = call(id, "POST", "/v1/vault/state", blob)
    suspend fun setServerPassword(id: String, which: String, password: String, user: String = "") =
        call(id, "POST", "/v1/manager/passwords/${enc(which)}", JSONObject().put("password", password).also { if (user.isNotBlank()) it.put("user", user.trim()) })
    // Fresh pairing words to add another device (they only travel inside the encrypted channel).
    /** digits = 8: an 8-digit code for a handheld's D-pad number pad (Homelab Retro) instead of five words. */
    suspend fun pairingWords(id: String, digits: Int = 0) =
        call(id, "POST", "/v1/manager/pairing/words", JSONObject().apply { if (digits > 0) put("digits", digits) })
    suspend fun pairingCancel(id: String) = call(id, "DELETE", "/v1/manager/pairing/words")
    // A device blocked after too many wrong passwords may sign in again.
    suspend fun unblock(id: String, did: String) = call(id, "POST", "/v1/manager/devices/${enc(did)}/unblock", JSONObject())
    /** The agent's log and the security log, secrets already masked by the server. */
    suspend fun managerLogs(id: String, lines: Int = 200) = call(id, "GET", "/v1/manager/logs?lines=$lines")
    // Push alerts (F1): the agent's own push address, and this phone's UnifiedPush endpoint.
    suspend fun pushState(id: String) = call(id, "GET", "/v1/push")
    suspend fun pushRegister(id: String, endpoint: String) = call(id, "POST", "/v1/push/register", JSONObject().put("endpoint", endpoint))
    suspend fun pushUnregister(id: String) = call(id, "DELETE", "/v1/push/register")
    // Alert rules (F8), managers only: limits, containers, quiet hours, email / Telegram.
    suspend fun alertRules(id: String) = call(id, "GET", "/v1/manager/alerts")
    suspend fun alertRulesSave(id: String, rules: JSONObject) = call(id, "PUT", "/v1/manager/alerts", rules)
    suspend fun alertTest(id: String, channel: String) = call(id, "POST", "/v1/manager/alerts/test/${enc(channel)}", JSONObject(), 60_000)
    // Backups (F2), managers only. The server never sends back a password or storage key.
    suspend fun backups(id: String) = call(id, "GET", "/v1/manager/backups")
    suspend fun backupSave(id: String, plan: JSONObject) = call(id, "POST", "/v1/manager/backups", plan)
    suspend fun backupRemove(id: String, pid: String) = call(id, "DELETE", "/v1/manager/backups/${enc(pid)}")
    suspend fun backupRun(id: String, pid: String) = call(id, "POST", "/v1/manager/backups/${enc(pid)}/run", JSONObject())
    suspend fun backupSnapshots(id: String, pid: String) = call(id, "GET", "/v1/manager/backups/${enc(pid)}/snapshots", timeout = 300_000)
    suspend fun backupLs(id: String, pid: String, snap: String, path: String) =
        call(id, "GET", "/v1/manager/backups/${enc(pid)}/snapshots/${enc(snap)}?path=${enc(path)}", timeout = 300_000)
    suspend fun backupRestore(id: String, pid: String, snap: String, path: String, account: String) =
        call(id, "POST", "/v1/manager/backups/${enc(pid)}/restore",
            JSONObject().put("snapshot", snap).put("path", path).put("account", account))
    suspend fun backupJob(id: String, job: String) = call(id, "GET", "/v1/manager/backups/jobs/${enc(job)}")
    suspend fun lockdownEnter(id: String) = call(id, "POST", "/v1/manager/lockdown/enter", JSONObject())
    suspend fun lockdownLift(id: String, code: String) = call(id, "POST", "/v1/manager/lockdown/lift", JSONObject().put("code", code))
    suspend fun setManager(id: String, did: String, on: Boolean, name: String = "") =
        call(id, "POST", "/v1/manager/devices/${enc(did)}/manager", JSONObject().put("on", on).put("name", name))
    /** The manager's own name for a device (shown in this list, in the watch's "who looked" history and in the finder). "" removes it. */
    suspend fun setDeviceName(id: String, did: String, name: String) =
        call(id, "POST", "/v1/manager/devices/${enc(did)}/name", JSONObject().put("name", name))
    suspend fun forgetSeen(id: String, did: String) = call(id, "DELETE", "/v1/manager/seen/${enc(did)}")
    suspend fun revokeKey(id: String, did: String) = call(id, "DELETE", "/v1/manager/devices/${enc(did)}/key")
    suspend fun killConnection(id: String, cid: String) = call(id, "POST", "/v1/manager/connections/${enc(cid)}/kill", JSONObject())
    // Modules (plugin tiles) and long storage: sent with the signed-in profile (if any) - a mini app is its own
    // device, so the server checks the account (2026-11-23: Books mini app said "manager device required").
    private suspend fun modCall(id: String, method: String, path: String, body: JSONObject? = null): JSONObject? {
        val s = paired(id)
        ensureSession(id)  // shared modules show for the remembered account too
        return api.call(s, method, path, body, session = profileSession[id])
    }
    suspend fun modulesVisible(id: String) = modCall(id, "GET", "/v1/modules")
    suspend fun moduleTile(id: String, mid: String) = modCall(id, "GET", "/v1/modules/${enc(mid)}")
    suspend fun moduleAction(id: String, mid: String, n: Int) = modCall(id, "POST", "/v1/modules/${enc(mid)}/action/$n", JSONObject())
    suspend fun moduleSnapshot(id: String, mid: String): ByteArray {
        val s = paired(id)
        return api.callBytes(s, "GET", "/v1/modules/${enc(mid)}/snapshot", session = profileSession[id])
    }
    suspend fun managerModules(id: String) = call(id, "GET", "/v1/manager/modules")
    suspend fun moduleAdd(id: String, body: JSONObject) = call(id, "POST", "/v1/manager/modules", body)
    suspend fun moduleEnable(id: String, mid: String, on: Boolean) =
        call(id, "POST", "/v1/manager/modules/${enc(mid)}/enable", JSONObject().put("enabled", on))
    suspend fun moduleRemove(id: String, mid: String) = call(id, "DELETE", "/v1/manager/modules/${enc(mid)}")
    suspend fun moduleConfig(id: String, mid: String, config: JSONObject) =
        call(id, "POST", "/v1/manager/modules/${enc(mid)}/config", JSONObject().put("config", config))
    // Home Assistant tiles (F5): the PC holds the token; phones switch only the entities on the tile.
    suspend fun haEntities(id: String, mid: String) = call(id, "GET", "/v1/manager/modules/${enc(mid)}/ha/entities")
    suspend fun haAct(id: String, mid: String, entity: String, op: String) =
        modCall(id, "POST", "/v1/modules/${enc(mid)}/ha", JSONObject().put("entity", entity).put("op", op))

    // dual-disk mirror + drive guard (Pillar 5) and multiple SSH access — manager only
    suspend fun storage(id: String) = call(id, "GET", "/v1/manager/storage")
    suspend fun storageSet(id: String, body: JSONObject) = call(id, "POST", "/v1/manager/storage", body)
    suspend fun mirrorRun(id: String, verify: Boolean) =
        call(id, "POST", "/v1/manager/storage/mirror/run", JSONObject().put("verify", verify), 600_000)
    suspend fun thaw(id: String, dev: String?) = call(id, "POST", "/v1/manager/storage/thaw", JSONObject().put("dev", dev ?: ""))
    suspend fun ssh(id: String) = call(id, "GET", "/v1/manager/ssh")
    suspend fun sshAdd(id: String, name: String, key: String) =
        call(id, "POST", "/v1/manager/ssh/keys", JSONObject().put("name", name).put("key", key))
    suspend fun sshKeyEnable(id: String, kid: String, on: Boolean) =
        call(id, "POST", "/v1/manager/ssh/keys/${enc(kid)}/enable", JSONObject().put("enabled", on))
    suspend fun sshKeyRemove(id: String, kid: String) = call(id, "DELETE", "/v1/manager/ssh/keys/${enc(kid)}")
    suspend fun sshServerEnable(id: String) = call(id, "POST", "/v1/manager/ssh/enable", JSONObject(), 200_000)

    // App updates passed on to everyone: a manager phone uploads an APK, the server checks and offers it.
    suspend fun appLatest(id: String, app: String) = call(id, "GET", "/v1/app/latest?app=$app")

    /** Upload a file in pieces (the encrypted channel carries a few MB per call). Returns (uid, sha256). */
    private suspend fun uploadPieces(id: String, data: ByteArray, progress: (Int) -> Unit): Pair<String, String> {
        val s = paired(id)
        val uid = java.util.UUID.randomUUID().toString().replace("-", "")
        val piece = 2 * 1024 * 1024
        var off = 0
        val t = LiveTransfers.begin("App upload", data.size.toLong(), up = true)
        try {
            while (off < data.size) {
                val end = minOf(data.size, off + piece)
                api.callRaw(s, "POST", "/v1/manager/apps/upload?uid=$uid&offset=$off&total=${data.size}",
                    data.copyOfRange(off, end), 120_000)
                off = end
                LiveTransfers.progress(t, off.toLong())
                progress(off * 100 / data.size)
            }
        } finally { LiveTransfers.end(t) }
        return uid to withContext(Dispatchers.Default) { Crypto.hex(java.security.MessageDigest.getInstance("SHA-256").digest(data)) }
    }

    /** Upload an APK, then offer it to every device. */
    suspend fun publishApp(id: String, apk: ByteArray, progress: (Int) -> Unit): JSONObject {
        val (uid, sha) = uploadPieces(id, apk, progress)
        return call(id, "POST", "/v1/manager/apps/publish", JSONObject().put("uid", uid).put("sha256", sha), 120_000)
            ?: throw java.io.IOException("no answer from the server")
    }

    // Server updates: the release zip goes up like an APK; the server checks it, swaps its program files
    // and restarts (rolling back by itself if the new version doesn't start).
    /** Updates from GitHub: {repo, current, latest, newer, notes, error}. */
    suspend fun serverGithub(id: String, fresh: Boolean = false) = call(id, "GET", "/v1/manager/server/github?fresh=$fresh", timeout = 60_000)
    suspend fun serverGithubSet(id: String, repo: String) =
        call(id, "POST", "/v1/manager/server/github", JSONObject().put("repo", repo), timeout = 60_000)
    suspend fun serverGithubUpdate(id: String) = call(id, "POST", "/v1/manager/server/github/update", JSONObject(), timeout = 900_000)
    suspend fun serverUpdateState(id: String) = call(id, "GET", "/v1/manager/server/update")
    suspend fun updateServer(id: String, zip: ByteArray, progress: (Int) -> Unit): JSONObject {
        val (uid, sha) = uploadPieces(id, zip, progress)
        return call(id, "POST", "/v1/manager/server/update", JSONObject().put("uid", uid).put("sha256", sha), 180_000)
            ?: throw java.io.IOException("no answer from the server")
    }

    // In-app SSH terminal: the SSH client's bytes ride the encrypted channel to the PC's own sshd.
    private suspend fun term(id: String, method: String, path: String, body: JSONObject? = null, timeout: Int = 30_000): JSONObject? {
        val s = paired(id)
        return api.call(s, method, path, body, timeout)
    }
    suspend fun terminalOpen(id: String): String = term(id, "POST", "/v1/terminal/open", JSONObject())!!.getString("sid")
    /** Rings a retro handheld that waits for "Control from the phone": the session and the user name to sign in with. */
    suspend fun consoleOpen(id: String, device: String, key: String): Pair<String, String> =
        term(id, "POST", "/v1/retro/shell/open", JSONObject().put("device", device).put("key", key))!!.let { it.getString("sid") to it.getString("user") }
    suspend fun terminalSend(id: String, sid: String, data: ByteArray) = term(id, "POST", "/v1/terminal/$sid/send",
        JSONObject().put("d", android.util.Base64.encodeToString(data, android.util.Base64.NO_WRAP)))
    suspend fun terminalRecv(id: String, sid: String, wait: Int): Pair<ByteArray, Boolean> {
        val r = term(id, "GET", "/v1/terminal/$sid/recv?wait=$wait", timeout = (wait + 25) * 1000) ?: JSONObject()
        return android.util.Base64.decode(r.optString("d"), android.util.Base64.DEFAULT) to r.optBoolean("eof")
    }
    suspend fun terminalClose(id: String, sid: String) = term(id, "DELETE", "/v1/terminal/$sid")

    private fun hexToBytes(h: String) = ByteArray(h.length / 2) {
        ((Character.digit(h[it * 2], 16) shl 4) + Character.digit(h[it * 2 + 1], 16)).toByte()
    }

    // The cloud login is remembered per server (name + password sealed in the Android Keystore), so the
    // app signs back in by itself after a restart or when the 1-hour session runs out.
    private fun loginPrefs() = app.getSharedPreferences("cloud-login", Context.MODE_PRIVATE)

    fun savedLoginName(id: String): String? = loginPrefs().getString("n:$id", null)

    private fun savedLogin(id: String): Pair<String, String>? {
        val n = loginPrefs().getString("n:$id", null) ?: return null
        val pw = loginPrefs().getString("p:$id", null)?.let { runCatching { SecureStore.open(it) }.getOrNull() } ?: return null
        return n to pw
    }

    private fun saveLogin(id: String, name: String, password: String) =
        loginPrefs().edit().putString("n:$id", name).putString("p:$id", SecureStore.seal(password)).apply()

    fun forgetLogin(id: String) = loginPrefs().edit().remove("n:$id").remove("p:$id").apply()

    // 2026-11-23 (owner): the manager phone acts as the account picked under Manager > Accounts > Manager account -
    // its photos, cloud, notes and reading places - with no password. Only a manager device can get this session.
    // Its permissions are NOT copied, so the manager phone keeps seeing everything.
    private val mgrAccountMiss = ConcurrentHashMap<String, Long>()
    private suspend fun managerAccountSession(id: String): Boolean {
        if (System.currentTimeMillis() - (mgrAccountMiss[id] ?: 0L) < 5 * 60_000) return false
        val s = server(id) ?: return false
        return try {
            val r = api.call(s, "POST", "/v1/manager/account/session", JSONObject()) ?: return false
            profileSession[id] = r.getString("session")
            profileName[id] = r.optString("name")
            sessionFlow.value = HashMap(profileSession)
            true
        } catch (_: Exception) {   // not a manager, no account set, or offline: try again in 5 minutes
            mgrAccountMiss[id] = System.currentTimeMillis(); false
        }
    }
    suspend fun managerAccount(id: String) = call(id, "GET", "/v1/manager/account")
    suspend fun setManagerAccount(id: String, name: String): JSONObject? {
        mgrAccountMiss.remove(id)
        if (savedLogin(id) == null) { profileSession.remove(id); profileName.remove(id); sessionFlow.value = HashMap(profileSession) }
        return call(id, "POST", "/v1/manager/account", JSONObject().put("name", name))
    }

    /** Sign in with the remembered login, if there is one. False = nothing remembered or it was refused. */
    suspend fun ensureSession(id: String, force: Boolean = false): Boolean =
        (!force && profileSession[id] != null) || renew(id, profileSession[id])

    private val signInLocks = ConcurrentHashMap<String, Mutex>()

    /** The server does not know session [used] (any more): sign in again. A page asks for many things at once and all of
     *  them are refused together, so the first one signs in and the others take its session. */
    private suspend fun renew(id: String, used: String?): Boolean = signInLocks.getOrPut(id) { Mutex() }.withLock {
        val now = profileSession[id]
        (now != null && now != used) || signIn(id)
    }

    private suspend fun signIn(id: String): Boolean {
        val (name, pw) = savedLogin(id) ?: return managerAccountSession(id)
        return try {
            profileLogin(id, name, pw, remember = false)
            true
        } catch (e: Api.HttpError) {
            // the account or its password changed: stop retrying with the old one
            if (e.code in 400..403) forgetLogin(id)
            false
        } catch (_: java.io.IOException) {
            false  // offline: keep the login and try again later
        }
    }

    /** Log in to a profile with challenge-response: the password never leaves the phone. Returns perms. */
    suspend fun profileLogin(id: String, name: String, password: String, remember: Boolean = true): List<String> {
        val s = paired(id)
        val ch = api.call(s, "POST", "/v1/profile/challenge", JSONObject().put("name", name))
            ?: throw java.io.IOException("no challenge from server")
        val key = withContext(Dispatchers.Default) { Crypto.pbkdf2(password, hexToBytes(ch.getString("salt")), ch.getInt("iterations")) }
        val proof = Crypto.hex(Crypto.hmac(key, "login".toByteArray() + hexToBytes(ch.getString("challenge"))))
        val r = api.call(s, "POST", "/v1/profile/login",
            JSONObject().put("cid", ch.getString("cid")).put("name", name).put("proof", proof))
            ?: throw java.io.IOException("login failed")
        profileSession[id] = r.getString("session")
        profileName[id] = name
        val perms = r.optJSONArray("perms")?.let { a -> (0 until a.length()).map { a.getString(it) } } ?: emptyList()
        profilePerms[id] = perms
        sessionFlow.value = HashMap(profileSession)
        if (remember) saveLogin(id, name, password)
        return perms
    }

    /** Signing out on purpose also forgets the remembered login. */
    fun profileLogout(id: String) {
        profileSession.remove(id); profileName.remove(id); profilePerms.remove(id)
        forgetLogin(id)
        sessionFlow.value = HashMap(profileSession)
    }

    /** Run a call with the profile session; sign in again by itself if it has run out. */
    private suspend fun <T> signedIn(id: String, block: suspend (String) -> T): T {
        val sess = profileSession[id] ?: (if (ensureSession(id)) profileSession[id] else null)
            ?: throw java.io.IOException("Sign in to an account first (Cloud → Sign in)")
        return try {
            block(sess)
        } catch (e: Api.HttpError) {
            if (e.code == 401 && renew(id, sess)) block(profileSession.getValue(id)) else throw e
        }
    }

    private suspend fun cloud(id: String, method: String, path: String, body: JSONObject? = null): JSONObject? {
        val s = paired(id)
        return signedIn(id) { sess -> api.call(s, method, path, body, session = sess) }.also { if (method != "GET") kick(id) }
    }

    suspend fun cloudList(id: String, path: String) = cloud(id, "GET", "/v1/cloud/list?path=${enc(path)}")
    suspend fun cloudMkdir(id: String, path: String) = cloud(id, "POST", "/v1/cloud/mkdir", JSONObject().put("path", path))
    suspend fun cloudDelete(id: String, path: String) = cloud(id, "DELETE", "/v1/cloud?path=${enc(path)}")
    /** Folders shared between accounts (2.84): what I share, what is shared with me, and the other accounts. */
    suspend fun cloudGrants(id: String) = cloud(id, "GET", "/v1/cloud/grants")
    suspend fun cloudGrant(id: String, path: String, to: String, mode: String) =
        cloud(id, "POST", "/v1/cloud/grants", JSONObject().put("path", path).put("to", to).put("mode", mode))
    suspend fun cloudUngrant(id: String, gid: String) = cloud(id, "DELETE", "/v1/cloud/grants/${enc(gid)}")
    suspend fun cloudTrash(id: String) = cloud(id, "GET", "/v1/cloud/trash")
    /** Delete this account's trash for good; the reply says how many bytes were freed. */
    suspend fun cloudTrashEmpty(id: String) = cloud(id, "POST", "/v1/cloud/trash/empty", JSONObject())
    suspend fun cloudRestore(id: String, token: String) = cloud(id, "POST", "/v1/cloud/restore", JSONObject().put("token", token))

    suspend fun cloudRead(id: String, path: String): ByteArray {
        val s = paired(id)
        return signedIn(id) { sess -> api.callBytes(s, "GET", "/v1/cloud/read?path=${enc(path)}", session = sess) }
    }

    suspend fun cloudWrite(id: String, path: String, data: ByteArray): JSONObject? {
        val s = paired(id)
        return signedIn(id) { sess -> api.callRaw(s, "POST", "/v1/cloud/write?path=${enc(path)}", data, session = sess) }.also { kick(id) }
    }

    // ------------------------------------------------------------------ auto-sync (Pillar 3)
    /** A call authorised by an explicit session — the profile login, or the phone's long-lived sync key. */
    suspend fun cloudCall(id: String, session: String, method: String, path: String, body: JSONObject? = null): JSONObject? {
        val s = paired(id)
        return api.call(s, method, path, body, 60_000, session = session)
    }

    suspend fun cloudRaw(id: String, session: String, path: String, data: ByteArray): JSONObject? {
        val s = paired(id)
        return api.callRaw(s, "POST", path, data, session = session)
    }

    /** Swap the signed-in profile session for a sync key this phone keeps (needs the password login). */
    suspend fun syncBind(id: String): String {
        val r = cloud(id, "POST", "/v1/sync/bind", JSONObject().put("device", android.os.Build.MODEL ?: "Phone"))
            ?: throw java.io.IOException("no reply from server")
        SyncStore.setKey(app, id, r.getString("key"), r.optString("profile"))
        return r.optString("profile")
    }

    // ------------------------------------------------------------------ gallery (Pillar 4)
    /** The profile login if signed in, else this phone's sync key (both act as that profile). */
    fun mediaSession(id: String): String? = profileSession[id] ?: SyncStore.key(app, id)

    // 2026-11-23 (owner: Gallery said "sign in" while signed in): after an app restart only the saved login is left -
    // sign in with it first (as signedIn() does) instead of reporting "not signed in".
    private suspend fun needMedia(id: String): String =
        (mediaSession(id) ?: if (ensureSession(id)) mediaSession(id) else null) ?: throw java.io.IOException("Sign in to an account first (Cloud → Sign in), or set up Auto-sync")

    /** A gallery/album call with the media session. When the server answers 401 (it restarted and forgot the login,
     * 2.87 fix for "log in to this profile" in Photos) sign in again with the saved login - or, without one, drop the
     * stale login so this phone's Auto-sync key is used - and try once more. */
    private suspend fun <T> withMedia(id: String, block: suspend (String) -> T): T {
        val used = needMedia(id)
        return try {
            block(used)
        } catch (e: Api.HttpError) {
            if (e.code != 401 || profileSession[id] == null) throw e
            if (!renew(id, used)) { profileSession.remove(id); sessionFlow.value = HashMap(profileSession) }
            block(needMedia(id))
        }
    }

    private suspend fun mediaCall(id: String, method: String, path: String, body: JSONObject? = null): JSONObject? =
        withMedia(id) { ms -> cloudCall(id, ms, method, path, body) }

    /** `cat` = "" | photo | video | screenshot (see GalleryFilter); an older server answers the `kind` part of the same request. */
    suspend fun mediaLibrary(id: String, offset: Int, cat: String) =
        mediaCall(id, "GET", "/v1/media/library?" + GalleryFilter.query(offset, cat))

    suspend fun mediaThumb(id: String, path: String, size: Int): ByteArray {
        val s = paired(id)
        return withMedia(id) { ms -> api.callBytes(s, "GET", "/v1/media/thumb?path=${enc(path)}&size=$size", session = ms) }
    }

    suspend fun mediaOriginal(id: String, path: String): ByteArray {
        val s = paired(id)
        return withMedia(id) { ms -> api.callBytes(s, "GET", "/v1/cloud/read?path=${enc(path)}", session = ms) }
    }

    /**
     * A video (or any big file) to a file in the phone's cache, piece by piece (4 MB each), so it can be
     * played without holding it in memory (I13). An earlier complete download is reused.
     */
    suspend fun mediaToCache(id: String, path: String, size: Long, mtime: Long, progress: (Float) -> Unit): java.io.File = withContext(Dispatchers.IO) {
        val s = paired(id)
        val dir = java.io.File(app.cacheDir, "videos").apply { mkdirs() }
        val name = java.security.MessageDigest.getInstance("SHA-256").digest("$id|$path|$mtime|$size".toByteArray())
            .joinToString("") { "%02x".format(it) }.take(24) + "." + path.substringAfterLast('/').substringAfterLast('.', "mp4")
        val out = java.io.File(dir, name)
        if (out.length() == size) return@withContext out
        // keep the cache small: the oldest videos go first, beyond 1 GB
        dir.listFiles()?.sortedBy { it.lastModified() }?.let { files ->
            var total = files.sumOf { it.length() } + size
            for (f in files) {
                if (total <= 1L shl 30) break
                total -= f.length()
                f.delete()
            }
        }
        val part = java.io.File(dir, "$name.part")
        part.outputStream().use { o ->
            var off = 0L
            while (off < size) {
                val piece = api.callBytes(s, "GET", "/v1/cloud/read?path=${enc(path)}&offset=$off&length=${4 shl 20}",
                    session = needMedia(id))
                if (piece.isEmpty()) break
                o.write(piece)
                off += piece.size
                progress(off.toFloat() / size)
            }
        }
        if (part.length() != size) { part.delete(); throw java.io.IOException("the download was cut short") }
        part.renameTo(out)
        out
    }

    /** Convert a video to H.264 MP4 no taller than maxHeight, as a NEW file next to it (a job to follow). */
    suspend fun mediaVideoConvert(id: String, path: String, maxHeight: Int) =
        mediaCall(id, "POST", "/v1/media/video/convert", JSONObject().put("path", path).put("max_height", maxHeight))
    suspend fun mediaVideoJob(id: String, job: String) = mediaCall(id, "GET", "/v1/media/video/jobs/${enc(job)}")

    /** Edits always write a NEW file next to the original (the server never touches the source). */
    suspend fun mediaEdit(id: String, path: String, ops: JSONObject) =
        mediaCall(id, "POST", "/v1/media/edit", JSONObject().put("path", path).put("ops", ops))

    // Shared albums (F4): a folder one account shares with others, read-only or "can add".
    suspend fun albums(id: String) = mediaCall(id, "GET", "/v1/albums")
    suspend fun albumCreate(id: String, path: String, name: String) =
        mediaCall(id, "POST", "/v1/albums", JSONObject().put("path", path).put("name", name))
    suspend fun albumDelete(id: String, aid: String) = mediaCall(id, "DELETE", "/v1/albums/${enc(aid)}")
    /** Gallery photos (cloud paths) into an album on the server, no upload from the phone (2026-11-29). */
    suspend fun albumAddFromCloud(id: String, aid: String, paths: List<String>) =
        mediaCall(id, "POST", "/v1/albums/${enc(aid)}/add-from-cloud", JSONObject().put("paths", org.json.JSONArray(paths)))
    suspend fun albumMember(id: String, aid: String, name: String, role: String) =
        mediaCall(id, "PUT", "/v1/albums/${enc(aid)}/members", JSONObject().put("name", name).put("role", role))
    suspend fun albumMemberRemove(id: String, aid: String, name: String) =
        mediaCall(id, "DELETE", "/v1/albums/${enc(aid)}/members/${enc(name)}")
    suspend fun albumMedia(id: String, aid: String, offset: Int) =
        mediaCall(id, "GET", "/v1/albums/${enc(aid)}/media?offset=$offset&limit=300")
    suspend fun albumThumb(id: String, aid: String, path: String, size: Int): ByteArray {
        val s = paired(id)
        return withMedia(id) { ms -> api.callBytes(s, "GET", "/v1/albums/${enc(aid)}/thumb?path=${enc(path)}&size=$size", session = ms) }
    }
    suspend fun albumRead(id: String, aid: String, path: String): ByteArray {
        val s = paired(id)
        return withMedia(id) { ms -> api.callBytes(s, "GET", "/v1/albums/${enc(aid)}/read?path=${enc(path)}", session = ms) }
    }
    suspend fun albumAdd(id: String, aid: String, name: String, data: ByteArray): JSONObject? {
        val s = paired(id)
        return withMedia(id) { ms -> api.callRaw(s, "POST", "/v1/albums/${enc(aid)}/add?name=${enc(name)}", data, session = ms) }
    }

    // Share links (F3): a link to one file or folder for people without an account.
    suspend fun shareCreate(id: String, path: String, days: Int, password: String, maxDownloads: Int, upload: Boolean) =
        mediaCall(id, "POST", "/v1/cloud/share", JSONObject().put("path", path).put("days", days)
            .put("password", password).put("max_downloads", maxDownloads).put("upload", upload))
    /** days = 0 means the link never expires; maxFiles / maxMb = 0 means no limit (at a limit the link pauses until a manager unlocks it). */
    suspend fun receiveCreate(id: String, folder: String, days: Int, password: String, maxFiles: Int = 0, maxMb: Double = 0.0) =
        mediaCall(id, "POST", "/v1/cloud/receive", JSONObject().put("folder", folder).put("days", days).put("password", password)
            .put("max_files", maxFiles).put("max_mb", maxMb))
    suspend fun managerShareUnlock(id: String, token: String) = call(id, "POST", "/v1/manager/shares/${enc(token)}/unlock", JSONObject())
    suspend fun shares(id: String) = mediaCall(id, "GET", "/v1/cloud/shares")
    suspend fun shareRevoke(id: String, token: String) = mediaCall(id, "DELETE", "/v1/cloud/shares/${enc(token)}")
    suspend fun managerShares(id: String) = call(id, "GET", "/v1/manager/shares")
    suspend fun managerShareRevoke(id: String, token: String) = call(id, "DELETE", "/v1/manager/shares/${enc(token)}")

    suspend fun mediaDelete(id: String, path: String) = mediaCall(id, "DELETE", "/v1/cloud?path=${enc(path)}")

    /** The same edits (format, size, quality, colour…) for several photos; each a NEW file beside its original. */
    suspend fun mediaBatch(id: String, paths: List<String>, ops: JSONObject) =
        mediaCall(id, "POST", "/v1/media/convert",
            JSONObject().put("paths", org.json.JSONArray(paths)).put("ops", ops))

    /** Size, format and EXIF of one picture. */
    suspend fun mediaInfo(id: String, path: String) = mediaCall(id, "GET", "/v1/media/info?path=${enc(path)}")

    /** A small JPEG of the picture with `ops` applied — the editor's live preview (nothing is saved). */
    suspend fun mediaPreview(id: String, path: String, ops: JSONObject, size: Int = 1024): ByteArray {
        val s = paired(id)
        val body = JSONObject().put("path", path).put("ops", ops).put("size", size).toString().toByteArray()
        return withMedia(id) { ms -> api.callBytes(s, "POST", "/v1/media/preview", body, 60_000, session = ms) }
    }

    /** 2–32 photos of one scene -> ONE new stacked picture (mean / median / lighten / darken). */
    suspend fun mediaStack(id: String, paths: List<String>, mode: String, align: Boolean) =
        mediaCall(id, "POST", "/v1/media/stack",
            JSONObject().put("paths", org.json.JSONArray(paths)).put("mode", mode).put("align", align).put("format", "jpeg"))

    /** Forget this phone's sync key, on the server too when we still can. */
    suspend fun syncUnbind(id: String) {
        val key = SyncStore.key(app, id)
        if (key != null) runCatching {
            // the server names a key by the first 16 hex chars of its SHA-256
            val kid = Crypto.hex(java.security.MessageDigest.getInstance("SHA-256").digest(key.toByteArray())).take(16)
            cloudCall(id, key, "DELETE", "/v1/sync/keys/$kid")
        }
        SyncStore.setKey(app, id, null, null)
    }

    // ------------------------------------------------------------------ find-my-watch (Pillar 9)
    /** Reading registers this phone as a viewer (so the watch can warn its wearer). */
    suspend fun locatorView(id: String) = call(id, "GET", "/v1/locator?name=${enc(android.os.Build.MODEL ?: "Phone")}")
    suspend fun locatorSettings(id: String, body: JSONObject) = call(id, "POST", "/v1/locator/settings", body)
    suspend fun locatorBoost(id: String, seconds: Int) = call(id, "POST", "/v1/locator/boost", JSONObject().put("seconds", seconds))
    /** One fresh high-accuracy fix right now (the watch is woken through its long-poll). */
    suspend fun locatorLocate(id: String) = call(id, "POST", "/v1/locator/locate", JSONObject())
    // find my phone: other phones that share their location (managers, watches and the `phones` switch only)
    suspend fun phoneLocate(id: String, device: String) = call(id, "POST", "/v1/locator/phones/${enc(device)}/locate", JSONObject())
    suspend fun phoneLost(id: String, device: String, on: Boolean, message: String = "", ring: Boolean = false) =
        call(id, "POST", "/v1/locator/phones/${enc(device)}/lost", JSONObject().put("on", on).put("message", message).put("ring", ring))

    // ------------------------------------------------------------------ wake & get ready (game PCs)

    private val scope = kotlinx.coroutines.CoroutineScope(kotlinx.coroutines.SupervisorJob() + Dispatchers.Main)
    val gameStatus = MutableStateFlow<Map<String, String>>(emptyMap())
    private val gameJobs = HashMap<String, kotlinx.coroutines.Job>()

    fun wakeAndPrepare(id: String) {
        gameJobs[id]?.cancel()
        gameJobs[id] = scope.launch { prepare(id) }
    }

    /** Wake-on-LAN, wait for the PC and its agent, start Sunshine if needed, notify when Moonlight can connect. */
    private suspend fun prepare(id: String) {
        fun say(text: String) = gameStatus.update { it + (id to text) }
        val s = server(id) ?: return
        val started = System.currentTimeMillis()
        val wasOnline = links.value[id]?.online == true
        var lastWake = 0L
        var sunshineStarted = false
        while (System.currentTimeMillis() - started < 240_000) {
            val link = links.value[id]
            val online = link?.online == true && (wasOnline || link.seen > started)
            val g = overviews.value[id]?.gaming
            val now = System.currentTimeMillis()
            when {
                online && g?.state == "ready" -> {
                    say("Ready for Moonlight ✓")
                    Alerts.notify(app, s, listOf(Alert("game:ready", "Ready for Moonlight")))
                    return
                }
                online && g?.state == "streaming" -> {
                    say("Streaming now")
                    return
                }
                online && g != null && g.service != "running" && !sunshineStarted -> {
                    sunshineStarted = true
                    say("Starting Sunshine…")
                    runCatching { gaming(id, "start") }.onFailure { say("Couldn't start Sunshine: ${it.message}") }
                }
                online && g != null -> say("Waiting for Sunshine…")
                online -> say("PC is up, checking Sunshine…")
                now - lastWake > 45_000 -> {
                    lastWake = now
                    say(if (now - started < 1_000) "Sending wake-up…" else "Still waiting, waking again…")
                    Lan.wake(app, s).let { if (!it.startsWith("Wake-up sent")) say(it) }
                }
                else -> say("Waiting for ${s.name} to start… ${(now - started) / 1000}s")
            }
            kick(id)
            kotlinx.coroutines.delay(3_000)
        }
        say("No answer after 4 min. Check Wake-on-LAN in the BIOS and that the PC is on Ethernet.")
    }

    // Notes: sent with the signed-in account's session when there is one, otherwise as this paired device (the owner's notes)
    private suspend fun noteSession(id: String): String? { ensureSession(id); return profileSession[id] }

    /** Runs a call with the profile session; if the server forgot it (it restarted, or the session ran out) sign in again and retry once. */
    private suspend fun <T> withSession(id: String, block: suspend (String?) -> T): T {
        val used = noteSession(id)
        return try {
            block(used)
        } catch (e: Api.HttpError) {
            if (e.code == 401 && (used != null || savedLogin(id) != null) && renew(id, used)) block(profileSession[id]) else throw e
        }
    }
    suspend fun notesList(id: String): List<JSONObject> {
        val s = paired(id)
        return withSession(id) { sess -> api.call(s, "GET", "/v1/notes", session = sess) }?.optJSONArray("notes").objects()
    }
    suspend fun noteGet(id: String, nid: String): JSONObject? {
        val s = paired(id)
        return withSession(id) { sess -> api.call(s, "GET", "/v1/notes/${enc(nid)}", session = sess) }
    }
    suspend fun noteSave(id: String, nid: String, body: String, pin: Boolean, color: Int) {
        val s = paired(id)
        withSession(id) { sess -> api.call(s, "POST", "/v1/notes", JSONObject().put("id", nid).put("body", body).put("pin", pin).put("color", color), session = sess) }
    }
    suspend fun noteDelete(id: String, nid: String) {
        val s = paired(id)
        withSession(id) { sess -> api.call(s, "DELETE", "/v1/notes/${enc(nid)}", session = sess) }
    }
    suspend fun noteImageAdd(id: String, bytes: ByteArray): String {
        val s = paired(id)
        return withSession(id) { sess -> api.callRaw(s, "POST", "/v1/notes/image", bytes, session = sess) }?.getString("name") ?: throw java.io.IOException("no answer")
    }

    // Local AI conversations: one server copy shared by the full app and the Local AI mini app.
    // Owner chats use the paired device; an account's chats use that account's session, like notes.
    suspend fun aichatList(id: String, full: Boolean = false): List<JSONObject> {
        val s = paired(id)
        return withSession(id) { sess -> api.call(s, "GET", "/v1/aichats" + (if (full) "?full=1" else ""), session = sess) }
            ?.optJSONArray("items").objects()
    }
    suspend fun aichatSave(id: String, chat: JSONObject) {
        val s = paired(id)
        withSession(id) { sess -> api.call(s, "POST", "/v1/aichats", chat, session = sess) }
    }
    suspend fun aichatDelete(id: String, cid: String) {
        val s = paired(id)
        withSession(id) { sess -> api.call(s, "DELETE", "/v1/aichats/${enc(cid)}", session = sess) }
    }
    /** The account whose notes/chats these are, for separate on-phone caches ("" = the owner's). */
    fun noteScope(id: String): String = if (savedLogin(id) != null) (savedLoginName(id) ?: profileName[id] ?: "account") else "_owner"
    suspend fun noteImage(id: String, name: String): ByteArray {
        val s = paired(id)
        return withSession(id) { sess -> api.callBytes(s, "GET", "/v1/notes/image/${enc(name)}", session = sess) }
    }

    // Saved pages: the server downloads a link and keeps a copy to read later
    suspend fun pageSave(id: String, url: String): JSONObject? {
        val s = paired(id)
        return withSession(id) { sess -> api.call(s, "POST", "/v1/pages", JSONObject().put("url", url), readTimeoutMs = 90_000, session = sess) }
    }
    suspend fun pagesList(id: String, q: String = ""): List<JSONObject> {
        val s = paired(id)
        return withSession(id) { sess -> api.call(s, "GET", "/v1/pages?q=${enc(q)}", session = sess) }?.optJSONArray("pages").objects()
    }
    suspend fun pageGet(id: String, pid: String): ByteArray {
        val s = paired(id)
        return withSession(id) { sess -> api.callBytes(s, "GET", "/v1/pages/${enc(pid)}", session = sess) }
    }
    suspend fun pageToBooks(id: String, pid: String) = call(id, "POST", "/v1/pages/${enc(pid)}/to-books")
    suspend fun pageDelete(id: String, pid: String) {
        val s = paired(id)
        withSession(id) { sess -> api.call(s, "DELETE", "/v1/pages/${enc(pid)}", session = sess) }
    }

    // ------------------------------------------------------------------ 2.60: files, torrents, Immich, AdGuard, services
    /** Any JSON reply: a [JSONObject], a [JSONArray], or null (empty / 204). */
    suspend fun callAny(id: String, method: String, path: String, body: JSONObject? = null, timeout: Int = 30_000): Any? {
        val s = paired(id)
        val bytes = api.callBytes(s, method, path, body?.toString()?.toByteArray() ?: ByteArray(0), timeout)
        if (method != "GET") kick(id)
        val t = String(bytes).trim()
        return when { t.isEmpty() -> null; t.startsWith("[") -> org.json.JSONArray(t); else -> JSONObject(t) }
    }

    private fun q(vararg kv: Pair<String, Any?>) = kv.filter { it.second != null }.joinToString("&") { "${it.first}=${enc(it.second.toString())}" }

    suspend fun filesRoots(id: String) = call(id, "GET", "/v1/files/roots")?.optJSONArray("roots").objects()
    /** Paired gaming PC: {paired, online, host, name, roots:[{id, name, kind, writable,...}]}. Read only. */
    suspend fun filesGamingPc(id: String) = call(id, "GET", "/v1/files/gamingpc")
    suspend fun filesList(id: String, root: String, path: String, sort: String, desc: Boolean) =
        call(id, "GET", "/v1/files/list?" + q("root" to root, "path" to path, "sort" to sort, "desc" to if (desc) 1 else 0), timeout = 60_000)
    suspend fun filesSearch(id: String, query: String, root: String?, kind: String?, limit: Int = 200, offset: Int = 0) =
        call(id, "GET", "/v1/files/search?" + q("q" to query, "root" to root, "kind" to kind, "limit" to limit, "offset" to offset), timeout = 60_000)
    suspend fun filesRecent(id: String, limit: Int = 60) = callAny(id, "GET", "/v1/files/recent?limit=$limit")
    suspend fun filesStats(id: String) = call(id, "GET", "/v1/files/stats", timeout = 60_000)
    /** One folder's aggregate (size, file / folder counts, the date of the last change inside it). */
    suspend fun filesFolder(id: String, root: String, path: String) =
        call(id, "GET", "/v1/files/folder?" + q("root" to root, "path" to path), timeout = 60_000)
    suspend fun filesRead(id: String, root: String, path: String, offset: Long, length: Int): ByteArray {
        val s = paired(id)
        return api.callBytes(s, "GET", "/v1/files/read?" + q("root" to root, "path" to path, "offset" to offset, "length" to length), readTimeoutMs = 600_000)
    }
    suspend fun filesThumb(id: String, root: String, path: String, size: Int): ByteArray {
        val s = paired(id)
        return api.callBytes(s, "GET", "/v1/files/thumb?" + q("root" to root, "path" to path, "size" to size), readTimeoutMs = 60_000)
    }
    /** One piece of an upload, raw bytes (the server's query form). The path is in the query, so the phone's own
     *  tunnel rule sees what kind of file it is. Offset 0 starts the file; each next piece starts where it ends. */
    suspend fun filesWrite(id: String, root: String, path: String, offset: Long, data: ByteArray, total: Long, last: Boolean): JSONObject? {
        val s = paired(id)
        // total + final tell the server when the file is complete, so the virus scan runs once on the whole file
        return api.callRaw(s, "POST", "/v1/files/write?" + q("root" to root, "path" to path, "offset" to offset,
            "total" to total.takeIf { it > 0 }, "final" to if (last) 1 else 0), data, 600_000).also { kick(id) }
    }
    /** mkdir | rename | move | copy | delete | delete-permanent (no trash), all `{root, path, ..., to_root, to}`. */
    suspend fun filesOp(id: String, op: String, body: JSONObject) = call(id, "POST", "/v1/files/$op", body, 180_000)
    suspend fun filesTrash(id: String, root: String) = call(id, "GET", "/v1/files/trash?root=${enc(root)}")
    suspend fun filesRestore(id: String, root: String, token: String) = call(id, "POST", "/v1/files/restore", JSONObject().put("root", root).put("token", token))
    suspend fun filesTrashEmpty(id: String, root: String) = call(id, "POST", "/v1/files/trash/empty", JSONObject().put("root", root), 180_000)
    /** H6 class recorder: one raw PCM piece of a lesson (never replayed by the client; the server stores it by number). */
    suspend fun classChunk(id: String, cid: String, n: Int, pcm: ByteArray) {
        val s = paired(id)
        api.callRaw(s, "POST", "/v1/classes/$cid/chunk?n=$n", pcm, readTimeoutMs = 180_000)
    }
    suspend fun classFinish(id: String, cid: String, title: String, subject: String) =
        call(id, "POST", "/v1/classes/$cid/finish", JSONObject().put("title", title).put("subject", subject), 120_000)
    /** Raw bytes of a server path the server handed us (e.g. a Paperless hit's `download`). */
    suspend fun bytesAt(id: String, path: String): ByteArray {
        val s = paired(id)
        return api.callBytes(s, "GET", path, readTimeoutMs = 600_000)
    }
    /** A document into Paperless (it OCRs and files it); raw bytes. */
    suspend fun paperlessUpload(id: String, name: String, title: String, data: ByteArray): JSONObject? {
        val s = paired(id)
        return api.callRaw(s, "POST", "/v1/paperless/upload?" + q("name" to name, "title" to title), data, 600_000).also { kick(id) }
    }
    suspend fun filesContentSearch(id: String, query: String) =
        callAny(id, "POST", "/v1/files/content-search?q=${enc(query)}", JSONObject().put("q", query), 60_000)

    suspend fun torrents(id: String) = callAny(id, "GET", "/v1/torrents")
    suspend fun torrentAdd(id: String, body: JSONObject) = call(id, "POST", "/v1/torrents/add", body, 60_000)
    suspend fun torrentVerb(id: String, hash: String, verb: String) = call(id, "POST", "/v1/torrents/${enc(hash)}/$verb", JSONObject())
    suspend fun torrentDelete(id: String, hash: String, files: Boolean) = call(id, "DELETE", "/v1/torrents/${enc(hash)}?files=${if (files) 1 else 0}")
    suspend fun torrentSettings(id: String) = call(id, "GET", "/v1/torrents/settings")
    suspend fun torrentSettingsSet(id: String, body: JSONObject) = call(id, "POST", "/v1/torrents/settings", body)

    suspend fun immichPeople(id: String) = callAny(id, "GET", "/v1/immich/people", timeout = 60_000)
    suspend fun immichThumb(id: String, pid: String): ByteArray {
        val s = paired(id)
        return api.callBytes(s, "GET", "/v1/immich/people/${enc(pid)}/thumb", readTimeoutMs = 60_000)
    }
    suspend fun immichAssetThumb(id: String, aid: String): ByteArray {
        val s = paired(id)
        return api.callBytes(s, "GET", "/v1/immich/assets/${enc(aid)}/thumb", readTimeoutMs = 60_000)
    }
    suspend fun immichRename(id: String, pid: String, name: String) = callAny(id, "PUT", "/v1/immich/people/${enc(pid)}", JSONObject().put("name", name))
    suspend fun immichAssets(id: String, pid: String) = callAny(id, "GET", "/v1/immich/people/${enc(pid)}/assets", timeout = 60_000)

    suspend fun adguard(id: String, what: String) = callAny(id, "GET", "/v1/adguard/$what", timeout = 30_000)
    suspend fun adguardSet(id: String, what: String, body: JSONObject) = callAny(id, "POST", "/v1/adguard/$what", body, 60_000)
    suspend fun dnsStats(id: String) = callAny(id, "GET", "/v1/dns/stats")

    suspend fun servicesList(id: String) = callAny(id, "GET", "/v1/services")

    // ------------------------------------------------------------------ 2.64 (server 2.4.44)
    suspend fun downloads(id: String) = call(id, "GET", "/v1/downloads")
    suspend fun downloadsSettings(id: String, enabled: Boolean) = call(id, "POST", "/v1/downloads/settings", JSONObject().put("enabled", enabled))
    suspend fun downloadsRun(id: String) = call(id, "POST", "/v1/downloads/run", JSONObject(), 120_000)
    suspend fun downloadSort(id: String, hash: String, kind: String) = call(id, "POST", "/v1/downloads/${enc(hash)}/sort", JSONObject().put("kind", kind), 120_000)
    suspend fun downloadIgnore(id: String, hash: String) = call(id, "POST", "/v1/downloads/${enc(hash)}/ignore", JSONObject())

    suspend fun duplicates(id: String, kind: String) = call(id, "GET", "/v1/duplicates?kind=$kind&limit=200", timeout = 60_000)
    suspend fun duplicatesScan(id: String, photos: Boolean) = call(id, "POST", "/v1/duplicates/scan", JSONObject().put("photos", photos))
    suspend fun duplicatesStop(id: String) = call(id, "POST", "/v1/duplicates/stop", JSONObject())
    suspend fun duplicatesTrash(id: String, files: org.json.JSONArray) = call(id, "POST", "/v1/duplicates/trash", JSONObject().put("files", files), 120_000)

    suspend fun memosSearch(id: String, query: String) = call(id, "GET", "/v1/memos/search?q=${enc(query)}")
    suspend fun whisper(id: String) = call(id, "GET", "/v1/whisper")
    suspend fun alignment(id: String, iid: String) = call(id, "GET", "/v1/books/${enc(iid)}/alignment", timeout = 60_000)
    suspend fun alignmentStatus(id: String, iid: String) = call(id, "GET", "/v1/books/${enc(iid)}/alignment/status")
    suspend fun alignmentStart(id: String, iid: String, start: Boolean) = call(id, "POST", "/v1/books/${enc(iid)}/alignment/${if (start) "start" else "stop"}", JSONObject())

    suspend fun briefing(id: String) = call(id, "GET", "/v1/briefing", timeout = 60_000)
    suspend fun briefingLast(id: String) = call(id, "GET", "/v1/briefing/last")
    suspend fun briefingSettings(id: String) = call(id, "GET", "/v1/briefing/settings")
    suspend fun briefingSave(id: String, body: JSONObject) = call(id, "POST", "/v1/briefing/settings", body)
    suspend fun briefingSend(id: String) = call(id, "POST", "/v1/briefing/send", JSONObject(), 120_000)

    suspend fun home(id: String) = call(id, "GET", "/v1/home")
    suspend fun homeEntities(id: String, domains: String) = call(id, "GET", "/v1/home/entities?domain=${enc(domains)}")
    suspend fun homeCall(id: String, body: JSONObject) = call(id, "POST", "/v1/home/call", body)
    suspend fun homeSet(id: String, did: String, body: JSONObject) = call(id, "POST", "/v1/home/${enc(did)}/set", body)
    suspend fun homeScene(id: String, name: String) = call(id, "POST", "/v1/home/scene/${enc(name)}", JSONObject())
    suspend fun homeHa(id: String, eid: String, op: String) = call(id, "POST", "/v1/home/ha/${enc(eid)}/$op", JSONObject())

    suspend fun jfLibraries(id: String) = call(id, "GET", "/v1/jellyfin/libraries")
    suspend fun jfItems(id: String, parent: String, query: String, type: String, start: Int, sort: String, limit: Int = 60) =
        call(id, "GET", "/v1/jellyfin/items?" + q("parent" to parent.ifBlank { null }, "q" to query.ifBlank { null }, "type" to type.ifBlank { null },
            "start" to start, "limit" to limit, "sort" to sort, "desc" to if (sort == "SortName") 0 else 1), timeout = 60_000)
    suspend fun jfResume(id: String) = call(id, "GET", "/v1/jellyfin/resume?limit=20")
    /** {next: row | null}: the episode after [iid] in Jellyfin's order, for the player's Next (2026-11-29). */
    suspend fun jfNext(id: String, iid: String) = call(id, "GET", "/v1/jellyfin/next/${enc(iid)}")
    /** Prowlarr: every indexer at once (kind: movies, tv, music, books, audiobooks or ""); the server keeps the links. */
    suspend fun prowlarrSearch(id: String, query: String, kind: String) =
        call(id, "GET", "/v1/arr/prowlarr/search?" + q("q" to query, "kind" to kind), timeout = 200_000)
    /** `bookId`/`bookTitle` come from the book whose menu started an audiobook search: the agent remembers
     *  them so the finished download is bundled to that e-book (2026-11-26). */
    suspend fun prowlarrGrab(id: String, token: String, n: Int, kind: String, bookId: String = "", bookTitle: String = "") =
        call(id, "POST", "/v1/arr/prowlarr/grab", JSONObject().put("token", token).put("n", n).put("kind", kind)
            .put("book", bookId).put("bookTitle", bookTitle))
    suspend fun jfItem(id: String, iid: String) = call(id, "GET", "/v1/jellyfin/item/${enc(iid)}")
    /** One 4 MB piece of a Jellyfin file, for the phone's offline copy (kind "jf" in OfflineMedia). */
    suspend fun jellyfinRead(id: String, iid: String, offset: Long, length: Int): ByteArray {
        val s = paired(id)
        return api.callBytes(s, "GET", "/v1/jellyfin/download/${enc(iid)}?offset=$offset&length=$length", readTimeoutMs = 600_000)
    }
    /** 2026-12-09 (idea 12): a poster from the server's saved artwork (404 = not there). */
    suspend fun artBytes(id: String, url: String): ByteArray {
        val s = paired(id)
        return api.callBytes(s, "GET", "/v1/art?u=${enc(url)}&w=360", readTimeoutMs = 20_000)
    }
    suspend fun jfImage(id: String, path: String, w: Int): ByteArray {
        val s = paired(id)
        return api.callBytes(s, "GET", path + (if ('?' in path) "&" else "?") + "w=$w", readTimeoutMs = 60_000)
    }
    /** [caps]: what this phone can play (video_codecs, audio_codecs, max_bitrate, transcode) so the server direct-plays whenever it can. */
    suspend fun jfPlay(id: String, iid: String, startS: Double, audio: Int? = null, subtitle: Int? = null, caps: JSONObject? = null) = call(id, "POST", "/v1/jellyfin/play/${enc(iid)}",
        JSONObject().put("start_s", startS).also { b -> audio?.let { b.put("audio", it) }; subtitle?.let { b.put("subtitle", it) }
            caps?.keys()?.forEach { k -> b.put(k, caps.get(k)) } }, 60_000)
    suspend fun jfProgress(id: String, body: JSONObject) = call(id, "POST", "/v1/jellyfin/progress", body)
    /** Cross-device resume for library films, Jellyfin films and episodes (newest report wins on the server). */
    suspend fun mediaProgress(id: String) = call(id, "GET", "/v1/media/progress", timeout = 15_000)
    suspend fun mediaProgressSave(id: String, body: JSONObject) = call(id, "POST", "/v1/media/progress", body, 15_000)
    suspend fun jfPlayed(id: String, iid: String, played: Boolean) = call(id, "POST", "/v1/jellyfin/item/${enc(iid)}/played", JSONObject().put("played", played))

    // TV / HDMI control (2026-11-20): one page drives game streaming, the desktop and Jellyfin on a TV/console.
    suspend fun tvState(id: String) = call(id, "GET", "/v1/tv", timeout = 60_000)
    suspend fun tvDevices(id: String) = call(id, "GET", "/v1/tv/devices", timeout = 60_000)
    suspend fun tvSettingsSave(id: String, body: JSONObject) = call(id, "POST", "/v1/tv/settings", body)
    suspend fun tvShow(id: String, body: JSONObject) = call(id, "POST", "/v1/tv/show", body, timeout = 600_000)
    suspend fun tvControl(id: String, body: JSONObject) = call(id, "POST", "/v1/tv/control", body)
    suspend fun tvOff(id: String) = call(id, "POST", "/v1/tv/off")
    // TV box (Orange Pi, 2026-12-19): find it on the home network, pair it with its 6-digit code, see what it plays
    suspend fun tvStick(id: String) = call(id, "GET", "/v1/tv/stick", timeout = 20_000)
    suspend fun tvStickFind(id: String) = call(id, "POST", "/v1/tv/stick/find", JSONObject(), 40_000)
    suspend fun tvBoxScan(id: String) = call(id, "GET", "/v1/tv/box/scan", timeout = 40_000)
    suspend fun tvBoxPair(id: String, url: String, code: String) =
        call(id, "POST", "/v1/tv/box/pair", JSONObject().put("url", url).put("code", code), 60_000)
    // Physical link: the server is wired straight to the TV - HDMI + DisplayPort outputs, HDMI-CEC, DDC/CI.
    suspend fun tvLink(id: String) = call(id, "GET", "/v1/tv/link", timeout = 60_000)
    suspend fun tvLinkScan(id: String) = call(id, "POST", "/v1/tv/link/scan")
    suspend fun tvLinkSelect(id: String, output: String, cec: Boolean? = null) =
        call(id, "POST", "/v1/tv/link/select", JSONObject().put("output", output).apply { cec?.let { put("cec", it) } })
    suspend fun tvCec(id: String, command: String, text: String = "") =
        call(id, "POST", "/v1/tv/cec", JSONObject().put("command", command).put("text", text))

    // Own surround sound (2026-11-21): 3-D speaker room, phone-mic calibration, multi-device music.
    suspend fun surroundState(id: String) = call(id, "GET", "/v1/surround", timeout = 60_000)
    suspend fun surroundSettings(id: String, body: JSONObject) = call(id, "POST", "/v1/surround/settings", body)
    suspend fun surroundLayout(id: String, layout: String) = call(id, "POST", "/v1/surround/layout", JSONObject().put("layout", layout))
    suspend fun surroundSpeaker(id: String, body: JSONObject) = call(id, "POST", "/v1/surround/speaker", body)
    suspend fun surroundRoom(id: String, body: JSONObject) = call(id, "POST", "/v1/surround/room", body)
    suspend fun surroundObject(id: String, body: JSONObject) = call(id, "POST", "/v1/surround/object", body)
    suspend fun surroundCalibrate(id: String, body: JSONObject) = call(id, "POST", "/v1/surround/calibrate", body)
    suspend fun surroundCalibrateClear(id: String) = call(id, "POST", "/v1/surround/calibrate/clear")
    suspend fun surroundPlan(id: String) = call(id, "GET", "/v1/surround/plan")
    suspend fun surroundDevices(id: String) = call(id, "GET", "/v1/surround/devices", timeout = 60_000)
    suspend fun surroundPlay(id: String, body: JSONObject) = call(id, "POST", "/v1/surround/play", body, timeout = 600_000)
    suspend fun surroundControl(id: String, body: JSONObject) = call(id, "POST", "/v1/surround/control", body)
    suspend fun surroundOff(id: String) = call(id, "POST", "/v1/surround/off")

    // 2.67: Radarr (movie downloads) through /v1/arr - manager devices
    // File tools / converter (2.70, ConvertUi.kt)
    suspend fun convertTargets(id: String, exts: List<String>) = call(id, "GET", "/v1/convert/targets?ext=" + enc(exts.joinToString(",")))
    suspend fun convertStart(id: String, body: JSONObject) = call(id, "POST", "/v1/convert", body, 120_000)
    suspend fun convertJobs(id: String) = call(id, "GET", "/v1/convert/jobs?limit=20")
    suspend fun convertLink(id: String, days: Int) = call(id, "POST", "/v1/convert/link", JSONObject().put("days", days))
    suspend fun convertResult(id: String, jid: String, offset: Long, length: Int): ByteArray {
        val s = paired(id)
        return api.callBytes(s, "GET", "/v1/convert/jobs/${enc(jid)}/result?offset=$offset&length=$length", readTimeoutMs = 600_000)
    }
    /** A phone file to the converter in 4 MB pieces; returns the upload id. */
    suspend fun convertUpload(ctx: android.content.Context, id: String, uri: android.net.Uri, name: String, size: Long, progress: (Long) -> Unit): String {
        val s = paired(id)
        val chunk = 4 * 1024 * 1024
        var uid = ""
        var offset = 0L
        val t = LiveTransfers.begin(name, size, up = true, what = "To the converter")
        try { ctx.contentResolver.openInputStream(uri)!!.use { input ->
            val buf = ByteArray(chunk)
            while (true) {
                val n = readFull(input, buf)
                val last = n < chunk || (size > 0 && offset + n >= size)
                val r = api.callRaw(s, "POST", "/v1/convert/upload?" + q("name" to name, "id" to uid, "offset" to offset,
                    "total" to (if (size > 0) size else 0), "final" to (if (last) 1 else 0)), if (n == chunk) buf else buf.copyOf(n), 600_000)
                uid = r?.optString("id").orEmpty()
                offset += n
                LiveTransfers.progress(t, offset)
                progress(offset)
                if (last) break
            }
        } } finally { LiveTransfers.end(t) }
        if (uid.isBlank()) throw java.io.IOException("upload failed")
        return uid
    }

    // Retro games catalogue (2.70, RetroGames.kt)
    suspend fun retroSystems(id: String) = call(id, "GET", "/v1/retro/systems", timeout = 60_000)
    suspend fun retroGames(id: String, system: String, query: String, sort: String, offset: Int, limit: Int) =
        call(id, "GET", "/v1/retro/games?" + q("system" to system, "q" to query.ifBlank { null }, "sort" to sort, "offset" to offset, "limit" to limit), timeout = 60_000)
    suspend fun retroGame(id: String, system: String, rom: String) = call(id, "GET", "/v1/retro/game?" + q("system" to system, "rom" to rom))
    /** Box art JPEG; empty = the server has none (404), null = still being fetched (202) or failed. */
    suspend fun retroArt(id: String, system: String, rom: String, wait: Double): ByteArray? {
        val s = server(id) ?: return null
        return try { api.callBytes(s, "GET", "/v1/retro/art?" + q("system" to system, "rom" to rom, "wait" to wait), readTimeoutMs = 30_000) }
        catch (e: Api.HttpError) { if (e.code == 404) ByteArray(0) else null }
    }
    suspend fun retroMove(id: String, system: String, rom: String, toSystem: String, toRom: String) =
        call(id, "POST", "/v1/retro/game/move", JSONObject().put("system", system).put("rom", rom).put("to_system", toSystem).put("to_rom", toRom))
    suspend fun retroDelete(id: String, system: String, rom: String) =
        call(id, "POST", "/v1/retro/game/delete", JSONObject().put("system", system).put("rom", rom))
    suspend fun retroBios(id: String) = call(id, "GET", "/v1/retro/bios/status", timeout = 60_000)
    suspend fun retroSaves(id: String, query: String) = call(id, "GET", "/v1/retro/saves/list?" + q("q" to query))
    /** 2026-12-18: saves grouped per game with a picture (the Saves tab). */
    suspend fun retroSavesGames(id: String, query: String) = call(id, "GET", "/v1/retro/saves/games?" + q("q" to query), timeout = 30_000)
    suspend fun retroSaveVersions(id: String, slot: String) = call(id, "GET", "/v1/retro/saves/versions?" + q("slot" to slot))
    suspend fun retroRestore(id: String, slot: String, version: Int) =
        call(id, "POST", "/v1/retro/saves/restore", JSONObject().put("slot", slot).put("version", version))
    suspend fun retroDevices(id: String) = call(id, "GET", "/v1/retro/devices")
    // 2026-12-17 (owner pick: phone remote, game notes, recents)
    suspend fun retroRemote(id: String, device: String, action: String, arg: String = "") =
        call(id, "POST", "/v1/retro/remote/send", JSONObject().put("device", device).put("action", action).put("arg", arg))
    // 2026-12-23: startup pictures, one list for all handhelds; each of them chooses from it itself
    suspend fun retroStartup(id: String) = call(id, "GET", "/v1/retro/startup")
    suspend fun retroStartupAdd(id: String, name: String, jpeg: ByteArray) {
        val s = paired(id)
        api.callBytes(s, "POST", "/v1/retro/startup/add?" + q("name" to name), jpeg)
    }
    suspend fun retroStartupRemove(id: String, picture: String) =
        call(id, "POST", "/v1/retro/startup/remove", JSONObject().put("id", picture))
    suspend fun retroNotes(id: String) = call(id, "GET", "/v1/retro/notes")
    suspend fun retroNoteSet(id: String, game: String, text: String) =
        call(id, "POST", "/v1/retro/notes", JSONObject().put("game", game).put("text", text))
    suspend fun retroPlayed(id: String) = call(id, "GET", "/v1/retro/played?limit=20")
    suspend fun retroPcPorts(id: String) = call(id, "GET", "/v1/retro/pc-ports", timeout = 90_000)
    suspend fun retroPcPortStage(id: String, game: String) = call(id, "POST", "/v1/retro/pc-ports/stage", JSONObject().put("game", game), timeout = 30_000)
    // 2026-12-22: browse PortMaster's whole catalogue and download a ready-to-run port straight to the server.
    suspend fun retroPmCatalog(id: String, query: String, readyOnly: Boolean) =
        call(id, "GET", "/v1/retro/portmaster/catalog?" + q("q" to query.ifBlank { null }, "ready_only" to if (readyOnly) "1" else null, "limit" to 200), timeout = 60_000)
    suspend fun retroPmGet(id: String, port: String) = call(id, "POST", "/v1/retro/portmaster/get", JSONObject().put("port", port), timeout = 30_000)
    suspend fun retroManifest(id: String) = call(id, "GET", "/v1/retro/saves/manifest", timeout = 30_000)
    suspend fun retroSaveBytes(id: String, slot: String): ByteArray? {
        val s = server(id) ?: return null
        return runCatching { api.callBytes(s, "GET", "/v1/retro/saves/get?" + q("slot" to slot), readTimeoutMs = 30_000) }.getOrNull()
    }
    suspend fun retroActivity(id: String) = call(id, "GET", "/v1/retro/activity?days=40")

    // Games (RomM + Prowlarr search + modern PC games / Questarr-style section)
    suspend fun gamesStatus(id: String) = call(id, "GET", "/v1/games/status")
    suspend fun rommStatus(id: String) = call(id, "GET", "/v1/games/romm/status")
    suspend fun rommPlatforms(id: String) = call(id, "GET", "/v1/games/romm/platforms")
    suspend fun rommRoms(id: String, platformId: String = "", q: String = "", limit: Int = 60, offset: Int = 0) =
        call(id, "GET", "/v1/games/romm/roms?" + q("platform_id" to platformId.ifBlank { null }, "q" to q.ifBlank { null }, "limit" to limit, "offset" to offset))
    suspend fun retroGameSearch(id: String, query: String, limit: Int = 30) =
        call(id, "GET", "/v1/games/retro/search?" + q("q" to query, "limit" to limit), timeout = 60_000)
    suspend fun pcGameSearch(id: String, query: String, limit: Int = 30) =
        call(id, "GET", "/v1/games/pc/search?" + q("q" to query, "limit" to limit), timeout = 60_000)
    suspend fun pcGames(id: String) = call(id, "GET", "/v1/games/pc")
    suspend fun pcGameSave(id: String, body: JSONObject) = call(id, "POST", "/v1/games/pc", body)
    suspend fun pcGameSetStatus(id: String, gameId: String, body: JSONObject) = call(id, "POST", "/v1/games/pc/${enc(gameId)}/status", body)
    suspend fun pcGameDelete(id: String, gameId: String) = call(id, "DELETE", "/v1/games/pc/${enc(gameId)}")
    suspend fun pcGameDownloadToPc(id: String, gameId: String, body: JSONObject = JSONObject()) = call(id, "POST", "/v1/games/pc/${enc(gameId)}/download-to-pc", body)
    suspend fun gameDownloads(id: String, kind: String = "retro") = call(id, "GET", "/v1/games/downloads?" + q("kind" to kind))
    // 2026-12-17: PC game saves (pc_game_saves.py) - read-only on the PC; "Copy to PC" only on the owner's tap
    suspend fun pcGameSaves(id: String) = call(id, "GET", "/v1/pcsaves")
    // 2026-12-16 game mode (game_mode.py): heavy containers pause while a PC game runs
    suspend fun gameMode(id: String) = call(id, "GET", "/v1/gamemode")
    suspend fun gameModeSet(id: String, mode: String) = call(id, "POST", "/v1/gamemode", JSONObject().put("mode", mode), 120_000)
    suspend fun pcGameSavesScan(id: String) = call(id, "POST", "/v1/pcsaves/scan", JSONObject(), 120_000)
    suspend fun pcGameSavesToPc(id: String, game: String) = call(id, "POST", "/v1/pcsaves/restore", JSONObject().put("game", game), 120_000)
    suspend fun retroQueueAdd(id: String, device: String, system: String, rom: String) =
        call(id, "POST", "/v1/retro/queue/add", JSONObject().put("device", device).put("system", system).put("rom", rom))
    /** One piece of a ROM (home Wi-Fi / Tailscale only: the server refuses ROMs through the tunnel). */
    suspend fun retroRomChunk(id: String, system: String, rom: String, offset: Long, length: Int): ByteArray? {
        val s = server(id) ?: return null
        return api.callBytes(s, "GET", "/v1/retro/roms/download?" + q("system" to system, "name" to rom, "offset" to offset, "length" to length),
            readTimeoutMs = 120_000)
    }
    // 2026-12-06: link the assistant's WhatsApp from the app (agent/routes_whatsapp.py)
    suspend fun whatsappStatus(id: String) = call(id, "GET", "/v1/whatsapp/status", timeout = 20_000)
    suspend fun whatsappPair(id: String, phone: String, qr: Boolean, restart: Boolean = false) =
        call(id, "POST", "/v1/whatsapp/pair", JSONObject().put("phone", phone).put("qr", qr).put("restart", restart), timeout = 90_000)
    suspend fun metricsPower(id: String) = call(id, "GET", "/v1/metrics/power?days=7", timeout = 30_000)   // 2026-12-06 (P7)
    // 2026-12-06: photos/video -> Gaussian splat on the gaming PC (agent/routes_splat.py)
    suspend fun splatStatus(id: String) = call(id, "GET", "/v1/splat/status", timeout = 15_000)
    suspend fun splatJobs(id: String) = call(id, "GET", "/v1/splat/jobs")
    suspend fun splatNew(id: String, name: String, quality: String) = call(id, "POST", "/v1/splat/jobs", JSONObject().put("name", name).put("quality", quality))
    suspend fun splatUploadPart(id: String, job: String, name: String, part: Int, last: Boolean, bytes: ByteArray): JSONObject? {
        val s = paired(id)
        return api.callRaw(s, "POST", "/v1/splat/jobs/${enc(job)}/upload?name=${enc(name)}&part=$part&last=${if (last) 1 else 0}", bytes, 300_000)
    }
    suspend fun splatStart(id: String, job: String) = call(id, "POST", "/v1/splat/jobs/${enc(job)}/start", JSONObject(), timeout = 60_000)
    suspend fun splatCancel(id: String, job: String) = call(id, "POST", "/v1/splat/jobs/${enc(job)}/cancel", JSONObject())
    suspend fun splatDelete(id: String, job: String) = call(id, "POST", "/v1/splat/jobs/${enc(job)}/delete", JSONObject())
    suspend fun splatView(id: String, job: String) = call(id, "GET", "/v1/splat/jobs/${enc(job)}/view")
    // 2026-12-06: games pages like the movie pages (Steam covers/popular, find downloads), RomM web play + save sync
    suspend fun pcGameDiscover(id: String, q: String) = call(id, "GET", "/v1/games/pc/discover?q=${enc(q)}", timeout = 30_000)
    suspend fun pcGamePopular(id: String) = call(id, "GET", "/v1/games/pc/popular", timeout = 30_000)
    suspend fun pcGameReleases(id: String, gid: String) = call(id, "GET", "/v1/games/pc/${enc(gid)}/releases", timeout = 90_000)
    suspend fun gameSendToPc(id: String, body: JSONObject) = call(id, "POST", "/v1/games/send-to-pc", body, timeout = 240_000)
    suspend fun gameSendJobs(id: String) = call(id, "GET", "/v1/games/send-to-pc")
    suspend fun gameFinished(id: String, kind: String) = call(id, "GET", "/v1/games/finished?kind=$kind", timeout = 30_000)
    suspend fun rommPlay(id: String, romId: String) = call(id, "GET", "/v1/games/romm/play/${enc(romId)}")
    suspend fun rommSyncStatus(id: String) = call(id, "GET", "/v1/games/romm/sync")
    suspend fun rommSyncNow(id: String) = call(id, "POST", "/v1/games/romm/sync", JSONObject(), timeout = 300_000)
    suspend fun rommImport(id: String, body: JSONObject) = call(id, "POST", "/v1/games/romm/import", body, timeout = 180_000)


    suspend fun arr(id: String) = call(id, "GET", "/v1/arr", timeout = 60_000)
    /** Owner request 2026-11-22: Radarr's own Discover list for films, TMDb's public list for series (cached on the server). */
    suspend fun arrPopular(id: String, kind: String) = call(id, "GET", "/v1/arr/popular?" + q("kind" to kind), timeout = 30_000)
    suspend fun arrPopularAdd(id: String, kind: String, key: Int, high: Boolean = false, quality: String? = null) =
        call(id, "POST", "/v1/arr/popular-add", JSONObject().put("kind", kind).put("key", key)
            .put("high", high || quality == DownloadQuality.ORIGINAL).putOpt("quality", quality), 60_000)
    suspend fun arrQueue(id: String) = call(id, "GET", "/v1/arr/${ArrApp.app}/queue", timeout = 60_000)
    // Space saver (2026-11-29): library re-encode progress and imported-torrent-copy cleanup. Manager only.
    suspend fun mediaNormalizeStatus(id: String) = call(id, "GET", "/v1/media-normalize/status?peek=3", timeout = 60_000)
    suspend fun mediaReclaimStatus(id: String) = call(id, "GET", "/v1/media-normalize/reclaim", timeout = 30_000)
    suspend fun audiobookSize(id: String) = call(id, "GET", "/v1/media-normalize/audiobook-size", timeout = 30_000)
    suspend fun audiobookSizeRun(id: String) = call(id, "POST", "/v1/media-normalize/audiobook-size", JSONObject())
    suspend fun mediaReclaim(id: String, dry: Boolean) =
        call(id, "POST", "/v1/media-normalize/reclaim", JSONObject().put("dry", dry), 620_000)
    suspend fun arrRecent(id: String, n: Int = 20) = call(id, "GET", "/v1/arr/${ArrApp.app}/recent?n=$n", timeout = 60_000)
    suspend fun arrHistory(id: String, n: Int = 20) = call(id, "GET", "/v1/arr/${ArrApp.app}/history?n=$n", timeout = 60_000)
    suspend fun arrLookupIn(id: String, app: String, query: String) = call(id, "GET", "/v1/arr/$app/lookup?q=${enc(query)}", timeout = 30_000)
    suspend fun arrLookup(id: String, query: String) = call(id, "GET", "/v1/arr/${ArrApp.app}/lookup?q=${enc(query)}", timeout = 90_000)
    /** Details for a search hit: numeric ids go as `key`, titles as `q` (the server looks either up in Radarr/Sonarr). */
    suspend fun arrDetails(id: String, app: String, key: String) =
        call(id, "GET", "/v1/arr/details?" + q("app" to app, if (key.toIntOrNull() != null) "key" to key else "q" to key), timeout = 45_000)
    /** `quality` = DownloadQuality.COMPACT / UHD / ORIGINAL; `high` stays for older agents (= ORIGINAL). */
    suspend fun arrAddTo(id: String, app: String, key: Int, high: Boolean = false, quality: String? = null) =
        call(id, "POST", "/v1/arr/$app/add", JSONObject().put("id", key).put("search", true)
            .put("high", high || quality == DownloadQuality.ORIGINAL).putOpt("quality", quality), 90_000)
    suspend fun arrAdd(id: String, tmdbId: Int, search: Boolean = true, high: Boolean = false, quality: String? = null) =
        call(id, "POST", "/v1/arr/${ArrApp.app}/add", (if (ArrApp.app == "lidarr") JSONObject().put("q", ArrApp.names[tmdbId] ?: "")
            else JSONObject().put("id", tmdbId)).put("search", search)
            .put("high", high || quality == DownloadQuality.ORIGINAL).putOpt("quality", quality), 90_000)
    suspend fun arrItemSearch(id: String, itemId: Int) = call(id, "POST", "/v1/arr/${ArrApp.app}/item/$itemId/search", JSONObject(), 60_000)
    suspend fun arrItemRemove(id: String, itemId: Int, files: Boolean) =
        call(id, "DELETE", "/v1/arr/${ArrApp.app}/item/$itemId?files=${if (files) 1 else 0}", timeout = 60_000)

    // Anime watcher + downloader (owner request 2026-11-21): Sonarr watch list, Prowlarr anime search,
    // qBittorrent anime category. Explicit paths so opening Anime never changes the global Radarr app choice.
    suspend fun animeHome(id: String) = call(id, "GET", "/v1/anime", timeout = 90_000)
    /** Normalised Sonarr title sets from the `anime` tag; an empty answer fails open on the client. */
    suspend fun mediaSplit(id: String) = call(id, "GET", "/v1/media/split", timeout = 45_000)
    suspend fun animeLookup(id: String, q: String) =
        call(id, "GET", "/v1/arr/sonarr/lookup?q=${enc(q)}", timeout = 90_000)
    suspend fun animeAdd(id: String, tvdbId: Int, high: Boolean = false, quality: String? = null, dub: Boolean = true) =
        call(id, "POST", "/v1/arr/sonarr/add", JSONObject().put("id", tvdbId).put("search", true)
            .put("tags", JSONArray().put("anime")).put("high", high || quality == DownloadQuality.ORIGINAL)
            .putOpt("quality", quality).put("dub", dub), 90_000)
    /** `dub = true` filters to English-dub releases on the server, so no torrent link is exposed to the phone. */
    suspend fun animeSearch(id: String, q: String, dub: Boolean = false) =
        call(id, "GET", "/v1/arr/prowlarr/search?q=${enc(q)}&kind=anime&dub=${if (dub) 1 else 0}", timeout = 180_000)
    suspend fun animeGrab(id: String, token: String, n: Int) =
        call(id, "POST", "/v1/arr/prowlarr/grab",
            JSONObject().put("token", token).put("n", n).put("kind", "anime"), timeout = 90_000)

    suspend fun ask(id: String, question: String) = call(id, "POST", "/v1/ask", JSONObject().put("q", question).put("wait", 20), 90_000)
    suspend fun askJob(id: String, jid: String) = call(id, "GET", "/v1/ask/${enc(jid)}")
    suspend fun askIndex(id: String) = call(id, "GET", "/v1/ask/index")

    suspend fun subtitles(id: String, missing: Boolean) = call(id, "GET", "/v1/subtitles?missing=${if (missing) 1 else 0}", timeout = 60_000)
    suspend fun subtitlesFetch(id: String, iid: String) = call(id, "POST", "/v1/subtitles/${enc(iid)}/fetch", JSONObject())
    suspend fun subtitlesSettings(id: String) = call(id, "GET", "/v1/subtitles/settings")
    suspend fun subtitlesSet(id: String, enabled: Boolean) = call(id, "POST", "/v1/subtitles/settings", JSONObject().put("enabled", enabled))

    // 2.68: the gaming PC (power, Sunshine, AI on its GPU) and AI subtitles - /v1/gamingpc, /v1/autosubs, manager devices
    // ---- AI workshop (2.95, agent/ai_workshop.py)
    suspend fun workshop(id: String) = call(id, "GET", "/v1/workshop", timeout = 30_000)
    suspend fun workshopStart(id: String) = call(id, "POST", "/v1/workshop/start", JSONObject())
    suspend fun workshopStop(id: String) = call(id, "POST", "/v1/workshop/stop", JSONObject())
    suspend fun workshopChat(id: String, text: String) = call(id, "POST", "/v1/workshop/chat", JSONObject().put("text", text), timeout = 330_000)
    suspend fun workshopCommit(id: String, hash: String) = call(id, "GET", "/v1/workshop/commit/${enc(hash)}", timeout = 30_000)
    // ---- local AI chat (2.92)
    // Books: one search bar looks on the device first, then online (ebooks + audiobooks).
    suspend fun libraryFind(id: String, kind: String, query: String, limit: Int = 50) =
        call(id, "GET", "/v1/library/find?kind=$kind&q=${java.net.URLEncoder.encode(query, "UTF-8")}&limit=$limit", timeout = 60_000)
    suspend fun aiModels(id: String) = call(id, "GET", "/v1/ai/models", timeout = 15_000)
    /** Keep `content` as-is: it can be a plain string or a multimodal array of text + image_url parts. */
    private fun aiChatBody(msgs: List<JSONObject>, model: String, showThinking: Boolean = false) = JSONObject()
        .put("messages", org.json.JSONArray(msgs.map { JSONObject().put("role", it.optString("role")).put("content", it.opt("content") ?: "") }))
        .put("model", model).put("max_tokens", 1500).put("show_thinking", showThinking)
    suspend fun aiChat(id: String, msgs: List<JSONObject>, model: String) = call(id, "POST", "/v1/ai/chat",
        aiChatBody(msgs, model), timeout = 330_000)
    /** Token streaming over the buffered encrypted channel: start a job, then poll it (the old chat route stays as fallback).
     *  agent = OpenCode with every tool (shell, files, web search, subagents) instead of a plain model reply. */
    suspend fun aiChatStreamStart(id: String, msgs: List<JSONObject>, model: String, showThinking: Boolean = false, agent: Boolean = false) =
        call(id, "POST", "/v1/ai/chat/stream", aiChatBody(msgs, model, showThinking).put("agent", agent), timeout = 30_000)
    suspend fun aiChatStreamPoll(id: String, job: String) = call(id, "GET", "/v1/ai/chat/stream/${enc(job)}", timeout = 30_000)
    suspend fun aiChatStreamStop(id: String, job: String) = call(id, "POST", "/v1/ai/chat/stream/${enc(job)}/stop", JSONObject(), timeout = 15_000)

    /** Reserve a bounded, device-scoped slot for a chat file up to 1 GB. The server chooses the id. */
    suspend fun chatAttachmentStart(id: String, name: String, size: Long, mime: String) =
        call(id, "POST", "/v1/ai/chat/attachment", JSONObject()
            .put("name", name).put("size", size).put("mime", mime), timeout = 60_000)

    /** One <=900 KiB piece. callRaw is never replayed, so an upload cannot be sent twice. */
    suspend fun chatAttachmentChunk(id: String, aid: String, offset: Long, data: ByteArray,
                                    total: Long, final: Boolean, sha256: String = ""): JSONObject? {
        val s = paired(id)
        val parts = mutableListOf("offset=$offset", "total=$total", "final=${if (final) 1 else 0}")
        if (final) parts += "sha256=${enc(sha256)}"
        return api.callRaw(s, "POST",
            "/v1/ai/chat/attachment/${enc(aid)}/chunk?${parts.joinToString("&")}",
            data, 600_000).also { kick(id) }
    }

    // ---- 3.26: prompt-driven media list import. The model only sees server-held opaque refs;
    // the server owns the actual search, add, download and setup calls.
    suspend fun mediaImportEngines(id: String) = call(id, "GET", "/v1/media-import/engines", timeout = 20_000)
    suspend fun mediaImportPlan(id: String, text: String, prompt: String, engine: String) =
        call(id, "POST", "/v1/media-import/plan", JSONObject()
            .put("text", text).put("prompt", prompt).put("engine", engine), timeout = 120_000)
    suspend fun mediaImportRun(id: String, planId: String) =
        call(id, "POST", "/v1/media-import/run", JSONObject().put("plan_id", planId), timeout = 60_000)
    suspend fun mediaImportStatus(id: String, job: String) =
        call(id, "GET", "/v1/media-import/job/${enc(job)}", timeout = 30_000)

    // ---- 2.98 batch: model manager, book metadata, music analysis, playlists, stream quality, OpenCode bridge
    private fun qv(s: String) = java.net.URLEncoder.encode(s, "UTF-8")
    /** Ollama models with size/modified/details (plus a job-based pull/delete manager on the server). */
    suspend fun aiModelsFull(id: String) = call(id, "GET", "/v1/ai/models/full", timeout = 60_000)
    suspend fun aiModelPull(id: String, name: String, where: String) = call(id, "POST", "/v1/ai/models/pull",
        JSONObject().put("name", name).put("where", where), timeout = 30_000)
    suspend fun aiModelPullPoll(id: String, job: String) = call(id, "GET", "/v1/ai/models/pull/${enc(job)}", timeout = 30_000)
    suspend fun aiModelPullStop(id: String, job: String) = call(id, "POST", "/v1/ai/models/pull/${enc(job)}/stop", JSONObject(), timeout = 15_000)
    suspend fun aiModelDelete(id: String, name: String, where: String) =
        call(id, "DELETE", "/v1/ai/models?name=${qv(name)}&where=${qv(where)}", timeout = 30_000)

    /** Book metadata is a sidecar store: saving never renames the file, so the book id stays stable. */
    suspend fun booksMetaAll(id: String) = call(id, "GET", "/v1/library/books/metadata", timeout = 60_000)
    suspend fun booksMeta(id: String, iid: String) = call(id, "GET", "/v1/library/books/${enc(iid)}/metadata", timeout = 30_000)
    suspend fun booksMetaSave(id: String, iid: String, body: JSONObject) =
        call(id, "POST", "/v1/library/books/${enc(iid)}/metadata", body, timeout = 30_000)
    /** sha256 + size for offline trip-pack verification (streamed on the server, may take a moment). */
    suspend fun libraryHash(id: String, kind: String, iid: String) =
        call(id, "GET", "/v1/library/$kind/${enc(iid)}/hash", timeout = 180_000)

    /** Local ffmpeg tempo/mood analysis + named playlists. */
    suspend fun musicAnalyze(id: String, ids: org.json.JSONArray) =
        call(id, "POST", "/v1/library/music/analyze", JSONObject().put("ids", ids), timeout = 30_000)
    suspend fun musicAnalyzePoll(id: String, job: String) = call(id, "GET", "/v1/library/music/analyze/${enc(job)}", timeout = 60_000)
    suspend fun musicAnalysis(id: String) = call(id, "GET", "/v1/library/music/analysis", timeout = 60_000)
    suspend fun playlistSave(id: String, name: String, ids: org.json.JSONArray) =
        call(id, "POST", "/v1/playlists", JSONObject().put("name", name).put("ids", ids), timeout = 30_000)
    suspend fun playlists(id: String) = call(id, "GET", "/v1/playlists", timeout = 30_000)
    suspend fun playlist(id: String, name: String) = call(id, "GET", "/v1/playlists/${enc(name)}", timeout = 30_000)
    /** Server-backed music resume: the saved playlist order, current song, position and shuffle (per account). */
    suspend fun musicSession(id: String) = call(id, "GET", "/v1/music/session", timeout = 15_000)
    suspend fun musicSessionSave(id: String, body: JSONObject) = call(id, "POST", "/v1/music/session", body, 15_000)

    /** Sunshine stream quality: real log counters only when the host actually exposes them. */
    suspend fun gamingQuality(id: String) = call(id, "GET", "/v1/gaming/quality", timeout = 30_000)

    /** OpenCode V2 bridge: workspace-scoped file editing + free-model sessions. */
    suspend fun ocStatus(id: String) = call(id, "GET", "/v1/opencode/status", timeout = 20_000)
    /** Starts/enables the server-side OpenCode bridge so it stays up after the phone app is closed. */
    suspend fun ocKeepAlive(id: String) = call(id, "POST", "/v1/opencode/keep-alive", JSONObject(), timeout = 45_000)
    /** Owner button: enable + start the fixed systemd unit (`opencode serve --hostname 0.0.0.0`) and open a session. */
    suspend fun ocStart(id: String) = call(id, "POST", OPENCODE_START_PATH, JSONObject(), timeout = 60_000)
    suspend fun ocModels(id: String) = call(id, "GET", "/v1/opencode/models", timeout = 30_000)
    suspend fun ocFiles(id: String, path: String = "") = call(id, "GET", "/v1/opencode/files?path=${qv(path)}", timeout = 30_000)
    suspend fun ocFileRead(id: String, path: String) = call(id, "GET", "/v1/opencode/file?path=${qv(path)}", timeout = 30_000)
    suspend fun ocFileWrite(id: String, path: String, content: String) = call(id, "POST", "/v1/opencode/file",
        JSONObject().put("path", path).put("content", content), timeout = 30_000)
    suspend fun ocJobStart(id: String, prompt: String, model: String, path: String = "") = call(id, "POST", "/v1/opencode/job",
        JSONObject().put("prompt", prompt).put("model", model).put("path", path), timeout = 30_000)
    suspend fun ocJobPoll(id: String, job: String) = call(id, "GET", "/v1/opencode/job/${enc(job)}", timeout = 60_000)
    suspend fun ocJobInterrupt(id: String, job: String) = call(id, "POST", "/v1/opencode/job/${enc(job)}/interrupt", JSONObject(), timeout = 20_000)

    // Conversations you have had in OpenCode can be brought into the local AI chat list.
    suspend fun ocConversations(id: String) = call(id, "GET", "/v1/opencode/conversations", timeout = 45_000)
    suspend fun ocConversationImport(id: String, body: JSONObject) =
        call(id, "POST", "/v1/opencode/conversations/import", body, timeout = 120_000)
    suspend fun ocConversationsImported(id: String) = call(id, "GET", "/v1/opencode/conversations/imported", timeout = 45_000)

    // ---- native screens (2.92, agent/vnc_native.py)
    suspend fun screens(id: String) = call(id, "GET", "/v1/screen")
    suspend fun screenControl(id: String, target: String, action: String) = call(id, "POST", "/v1/screen/$target/$action", JSONObject(), timeout = 60_000)
    suspend fun screenFrame(id: String, target: String, w: Int, q: Int = 60): ByteArray {
        val s = paired(id)
        return api.callBytes(s, "GET", "/v1/screen/$target/frame?w=$w&q=$q", readTimeoutMs = 20_000)
    }
    suspend fun screenClipboard(id: String, target: String) = call(id, "GET", "/v1/screen/$target/clipboard")
    suspend fun retroSaveShot(id: String, slot: String, version: Int): ByteArray? = runCatching {
        val s = server(id) ?: return null
        api.callBytes(s, "GET", "/v1/retro/saves/shot?slot=${enc(slot)}&version=$version", readTimeoutMs = 20_000)
    }.getOrNull()
    suspend fun screenInput(id: String, target: String, ev: JSONObject) = call(id, "POST", "/v1/screen/$target/input", ev, timeout = 10_000)
    // 2026-11-30: Tor screen links. The server keeps files, pages and bookmarks outside every media library.
    suspend fun torSavePage(id: String, url: String) =
        call(id, "POST", "/v1/screen/tor/page", JSONObject().put("url", url), timeout = 120_000)
    suspend fun torBookmark(id: String, url: String, title: String = "") =
        call(id, "POST", "/v1/screen/tor/bookmark", JSONObject().put("url", url).put("title", title), timeout = 60_000)
    suspend fun torDownload(id: String, url: String, locked: Boolean = false) =
        call(id, "POST", "/v1/screen/tor/download", JSONObject().put("url", url).put("locked", locked), timeout = 60_000)
    // 2026-12-06: the locked place (agent/routes_locked.py) - encrypted on the server, password + manager phone only
    suspend fun lockedStatus(id: String) = call(id, "GET", "/v1/locked/status", timeout = 20_000)
    suspend fun lockedSetup(id: String, password: String) = call(id, "POST", "/v1/locked/setup", JSONObject().put("password", password), timeout = 60_000)
    suspend fun lockedUnlock(id: String, password: String) = call(id, "POST", "/v1/locked/unlock", JSONObject().put("password", password), timeout = 60_000)
    suspend fun lockedLock(id: String) = call(id, "POST", "/v1/locked/lock", JSONObject())
    suspend fun lockedFiles(id: String) = call(id, "GET", "/v1/locked/files", timeout = 30_000)
    suspend fun lockedImportable(id: String) = call(id, "GET", "/v1/locked/importable", timeout = 30_000)
    suspend fun lockedImport(id: String, path: String) = call(id, "POST", "/v1/locked/import", JSONObject().put("path", path), timeout = 600_000)
    suspend fun lockedDelete(id: String, fid: String) = call(id, "POST", "/v1/locked/delete", JSONObject().put("id", fid))
    suspend fun lockedRename(id: String, fid: String, name: String) = call(id, "POST", "/v1/locked/rename", JSONObject().put("id", fid).put("name", name))
    suspend fun lockedBytes(id: String, fid: String, offset: Long, length: Int): ByteArray {
        val s = paired(id)
        return api.callBytes(s, "GET", "/v1/locked/file/${enc(fid)}?offset=$offset&length=$length", readTimeoutMs = 120_000)
    }
    suspend fun lockedUploadPart(id: String, name: String, up: String, part: Int, last: Boolean, bytes: ByteArray): JSONObject? {
        val s = paired(id)
        return api.callRaw(s, "POST", "/v1/locked/upload?name=${enc(name)}&up=${enc(up)}&part=$part&last=${if (last) 1 else 0}", bytes, 300_000)
    }
    suspend fun torLinks(id: String) = call(id, "GET", "/v1/screen/tor/links", timeout = 30_000)
    suspend fun claudeSessions(id: String) = call(id, "GET", "/v1/claude/sessions", timeout = 20_000)   // 2.90
    suspend fun inbox(id: String) = call(id, "GET", "/v1/inbox", timeout = 30_000)   // 2.89 downloads inbox
    // ---- AI page (2.88, agent/routes_ai.py)
    suspend fun aiOverview(id: String) = call(id, "GET", "/v1/ai/overview", timeout = 30_000)
    suspend fun aiStartAll(id: String) = call(id, "POST", "/v1/ai/start-all", JSONObject().put("wake", true), timeout = 120_000)
    suspend fun aiFeature(id: String, name: String, on: Boolean?, where: String?) =
        call(id, "POST", "/v1/ai/features/${enc(name)}", JSONObject().apply { on?.let { put("on", it) }; where?.let { put("where", it) } })
    suspend fun aiProjects(id: String) = call(id, "GET", "/v1/ai/projects", timeout = 60_000)
    suspend fun aiProjectsRun(id: String, force: Boolean, name: String? = null) =
        call(id, "POST", "/v1/ai/projects/run", JSONObject().put("force", force).apply { name?.let { put("names", org.json.JSONArray().put(it)) } })
    suspend fun aiProjectsSettings(id: String, body: JSONObject) = call(id, "POST", "/v1/ai/projects/settings", body)
    suspend fun aiProjectReview(id: String, name: String) = call(id, "POST", "/v1/ai/projects/${enc(name)}/review", JSONObject())
    suspend fun gpc(id: String, fresh: Boolean = false) = call(id, "GET", "/v1/gamingpc?fresh=${if (fresh) 1 else 0}", timeout = 30_000)
    suspend fun gpcSettings(id: String, body: JSONObject) = call(id, "POST", "/v1/gamingpc/settings", body)
    suspend fun gpcFind(id: String) = call(id, "POST", "/v1/gamingpc/find", JSONObject(), 90_000)
    suspend fun gpcPair(id: String, code: String, host: String) = call(id, "POST", "/v1/gamingpc/pair", JSONObject().put("code", code).put("host", host), 60_000)
    suspend fun gpcUnpair(id: String) = call(id, "POST", "/v1/gamingpc/unpair", JSONObject())
    suspend fun gpcWake(id: String) = call(id, "POST", "/v1/gamingpc/wake", JSONObject())
    suspend fun gpcSleep(id: String) = call(id, "POST", "/v1/gamingpc/sleep", JSONObject())
    suspend fun gpcPlay(id: String) = call(id, "POST", "/v1/gamingpc/play", JSONObject())
    suspend fun gpcImmich(id: String, on: Boolean) = call(id, "POST", "/v1/gamingpc/immich-ml", JSONObject().put("on", on), 60_000)
    suspend fun autosubs(id: String) = call(id, "GET", "/v1/autosubs", timeout = 60_000)
    suspend fun autosubsSet(id: String, body: JSONObject) = call(id, "POST", "/v1/autosubs/settings", body)
    suspend fun autosubsMake(id: String, iid: String) = call(id, "POST", "/v1/autosubs/${enc(iid)}/make", JSONObject())
    suspend fun autosubsDrop(id: String, iid: String) = call(id, "DELETE", "/v1/autosubs/${enc(iid)}")
    suspend fun libraryPlay(id: String, kind: String, iid: String) = call(id, "POST", "/v1/library/$kind/${enc(iid)}/play", JSONObject())

    /** An alert's own button: run the call it names. */
    suspend fun alertAction(id: String, method: String, path: String, body: JSONObject?) =
        callAny(id, method.uppercase().ifBlank { "POST" }, path, if (method.equals("GET", true)) null else (body ?: JSONObject()), 120_000)

    /** The plain-HTTP base for a media ticket ("/ui/m/…"): home Wi-Fi or Tailscale only, never the free tunnel. */
    fun mediaBase(id: String): String? {
        val s = server(id) ?: return null
        return when (api.routes.value[id]) {
            "Wi-Fi" -> s.lanUrl
            "Tailscale" -> s.tsUrl
            else -> null
        }?.trimEnd('/')?.takeIf { it.isNotBlank() }
    }
}

/** Returns the same map when a feature's availability did not change, so flows do not emit on every probe. */
internal fun Map<String, Set<String>>.withFeature(id: String, f: String, present: Boolean): Map<String, Set<String>> {
    val current = this[id] ?: emptySet()
    val next = if (present) current - f else current + f
    if (next == current) return this
    val updated = toMutableMap()
    if (next.isEmpty()) updated.remove(id) else updated[id] = next
    return updated
}

/** Which of the 2.60 server features this server has: an older server answers 404, and the feature hides. */
object Features {
    val missing = MutableStateFlow<Map<String, Set<String>>>(emptyMap())
    fun has(id: String, f: String) = f !in (missing.value[id] ?: emptySet())
    fun gone(id: String, f: String) = missing.update { it.withFeature(id, f, false) }
    fun back(id: String, f: String) = missing.update { it.withFeature(id, f, true) }
    /** Runs [block]; a 404 marks [f] missing on this server, anything else is thrown. */
    suspend fun <T> probe(id: String, f: String, block: suspend () -> T): T? = try {
        block().also { back(id, f) }
    } catch (e: Api.HttpError) {
        if (e.code == 404 || e.code == 405) { gone(id, f); null } else throw e
    }
}

/** The 403 the tunnel rules give, in words: "on home Wi-Fi". */
fun friendlyError(e: Throwable): String {
    val m = e.message.orEmpty()
    return if (e is Api.HttpError && e.code == 403 && (m == TunnelRule.MESSAGE || m == TunnelRule.VIDEO_MESSAGE || m.contains("tunnel", true)))
        "Available on home Wi-Fi (or Tailscale): this kind of file doesn't use the free tunnel. Server › Security › Tunnel rules can allow it."
    else m.ifBlank { e.javaClass.simpleName }
}

/** Rows from a reply that is a list, or an object holding the list under one of [keys]. */
fun rowsIn(any: Any?, vararg keys: String): List<JSONObject> = when (any) {
    is org.json.JSONArray -> any.objects()
    is JSONObject -> keys.firstNotNullOfOrNull { any.optJSONArray(it) }.objects()
    else -> emptyList()
}
