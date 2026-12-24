package dev.homelab

import android.content.Context
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import org.json.JSONArray
import org.json.JSONObject
import java.io.File

/** Online state of a server as the watch last saw it. */
data class Link(val online: Boolean, val error: String? = null, val seen: Long = 0)

object Repo {
    lateinit var app: Context
    lateinit var prefs: Prefs
    lateinit var api: Api

    val servers = MutableStateFlow<List<Server>>(emptyList())
    val overviews = MutableStateFlow<Map<String, Overview>>(emptyMap())
    val links = MutableStateFlow<Map<String, Link>>(emptyMap())

    /** The server on screen: synced in full and fast; others only on significant changes. */
    @Volatile var openServer: String? = null
    @Volatile var foreground = false
    private val cursors = HashMap<String, Pair<String, Long>>() // id -> (epoch, seq) of the last q-mode used
    private val kicks = HashMap<String, Channel<Unit>>()
    private val seenAlerts = HashMap<String, Set<String>>()
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main)

    fun init(ctx: Context) {
        app = ctx.applicationContext
        prefs = Prefs(app)
        api = Api(app, prefs)
        // Wi-Fi <-> phone/LTE: the old route and open connections are dead now; start over.
        runCatching {
            app.getSystemService(android.net.ConnectivityManager::class.java)
                .registerDefaultNetworkCallback(object : android.net.ConnectivityManager.NetworkCallback() {
                    override fun onAvailable(network: android.net.Network) {
                        scope.launch {
                            reconnectAll()
                            // The books and their last places are local, so they can be caught up as soon as Wi-Fi is back.
                            kotlinx.coroutines.delay(2_000)
                            PlaceSync.pushAll()
                        }
                    }
                })
        }
        Zoom.scale = prefs.zoom
        servers.value = prefs.servers
        runCatching {
            val o = JSONObject(File(app.filesDir, "overviews.json").readText())
            overviews.value = o.keys().asSequence().associateWith { Overview.parse(o.getJSONObject(it)) }
            o.keys().forEach { seenAlerts[it] = overviews.value[it]?.alerts?.map { a -> a.id }?.toSet() ?: emptySet() }
        }
    }

    private val rawOverviews = HashMap<String, JSONObject>()

    private var saveJob: kotlinx.coroutines.Job? = null

    /** 2.15 (review D1): at most once every 30 s, built and written off the main thread (it stuttered on every sync),
     *  replaced atomically so a restart always finds a whole file. `now` = write at once (a server was removed). */
    private fun saveOverviews(now: Boolean = false) {
        if (!now && saveJob?.isActive == true) return
        saveJob?.cancel()
        saveJob = scope.launch {
            if (!now) kotlinx.coroutines.delay(30_000L)
            val snapshot = HashMap(rawOverviews)   // on the main thread, like every change to the map
            kotlinx.coroutines.withContext(Dispatchers.IO) {
                runCatching {
                    val f = File(app.filesDir, "overviews.json")
                    val tmp = File(app.filesDir, "overviews.json.tmp")
                    tmp.writeText(JSONObject(snapshot as Map<*, *>).toString())
                    tmp.renameTo(f)
                }
            }
        }
    }

    fun server(id: String) = servers.value.firstOrNull { it.id == id }

    fun saveServer(s: Server) {
        servers.update { list -> if (list.any { it.id == s.id }) list.map { if (it.id == s.id) s else it } else list + s }
        prefs.servers = servers.value
        kick(s.id)
    }

    fun removeServer(id: String) {
        servers.update { list -> list.filterNot { it.id == id } }
        prefs.servers = servers.value
        overviews.update { it - id }
        rawOverviews.remove(id)
        // paired again later: the first sync must bring everything, not wait for the next change
        for (mode in 0..1) cursors.remove(id + mode)
        seenAlerts.remove(id)
        networkDetail.remove(id)
        featureCache.remove(id)
        saveOverviews(now = true)
    }

    fun kick(id: String) {
        kicks[id]?.trySend(Unit)
    }

    private fun kickChannel(id: String) = kicks.getOrPut(id) { Channel(Channel.CONFLATED) }

    // ------------------------------------------------------------------ sync

    /** Server ids whose sync loop should start over (fresh route, no back-off). */
    private val restarts = kotlinx.coroutines.flow.MutableSharedFlow<String>(extraBufferCapacity = 32)

    /**
     * Forget cached routes and idle connections and start every sync over — what closing and reopening
     * the app used to be needed for. Runs when the app comes back on screen and on a network change.
     */
    fun reconnectAll() {
        servers.value.forEach { api.resetRoute(it.id) }
        scope.launch(Dispatchers.IO) { FallbackDns.client.connectionPool.evictAll() }
        servers.value.forEach { restarts.tryEmit(it.id) }
    }

    /** One long-poll per server while the app is visible. */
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
        var fails = 0
        while (true) {
            val s = server(id) ?: return
            try {
                val open = openServer == id
                syncOnce(s, quiet = !open, waitSeconds = if (open) 20 else 55)
                fails = 0
                backoff = 3_000
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                fails++
                // A single dropped long-poll is common; don't flap to "Offline" on one blip -
                // keep showing the server and retry fast. Only mark offline after 2+ in a row.
                if (fails >= 2) links.update { it + (id to Link(false, e.message, it[id]?.seen ?: 0)) }
                // Tunnel gone (server restarted) and we're home: fetch its new address.
                if (Net.onWifi(app) && System.currentTimeMillis() - lastRecover > 60_000) {
                    lastRecover = System.currentTimeMillis()
                    val fresh = Lan.refresh(app, s)
                    if (fresh != null) {
                        if (fresh != s) saveServer(fresh)
                        continue
                    }
                }
                val wait = if (fails < 2) 1_000L else backoff
                if (withTimeoutOrNull(wait) { kickChannel(id).receive() } != null) backoff = 3_000
                else if (fails >= 2) backoff = (backoff * 2).coerceAtMost(60_000)
            }
        }
    }

    /** Force an immediate refresh now (the Refresh button): a no-wait sync that updates stats at once. */
    suspend fun refreshNow(id: String) {
        var s = server(id) ?: return
        if (links.value[id]?.online != true) {
            // Offline: reconnect from scratch — fresh route, and on home Wi-Fi find the PC (and tunnel) again.
            api.resetRoute(id)
            withContext(Dispatchers.IO) { FallbackDns.client.connectionPool.evictAll() }
            if (Net.onWifi(app)) Lan.refresh(app, s)?.let { if (it != s) saveServer(it); s = it }
            restarts.tryEmit(id)
        }
        syncOnce(s, quiet = false, waitSeconds = 0)
        kick(id)
    }

    private val keyTried = HashSet<String>()

    /** Paired with the shared token (older pairing)? Swap it once for this watch's own key, so the PC
     *  knows exactly which device is talking and can cut just this one off. Old agents answer 404. */
    private suspend fun ownKey(s: Server): Server {
        if (Crypto.fingerprint(s.token) != s.id || !keyTried.add(s.id)) return s
        val token = runCatching { api.call(s, "POST", "/v1/device/key", JSONObject()) }.getOrNull()
            ?.optString("token")?.takeIf { it.isNotBlank() } ?: return s
        return (server(s.id) ?: s).copy(token = token).also(::saveServer)
    }

    suspend fun syncOnce(s0: Server, quiet: Boolean, waitSeconds: Int) {
        val s = ownKey(s0)
        val mode = if (quiet) 1 else 0
        val (epoch, seq) = cursors[s.id + mode] ?: ("" to 0L)
        val r = api.call(s, "GET", "/v1/sync?e=$epoch&s=$seq&q=$mode&wait=$waitSeconds", readTimeoutMs = (waitSeconds + 20) * 1000)
        links.update { it + (s.id to Link(true, null, System.currentTimeMillis())) }
        Updater.maybeCheck(app, s)
        if (r == null) return
        cursors[s.id + mode] = r.optString("e") to r.optLong("s")
        val ov = Overview.parse(r)
        Updater.onServerVersions(app, s, r.optJSONObject("upd"))
        overviews.update { it + (s.id to ov) }
        rawOverviews[s.id] = r
        saveOverviews()
        // New alerts become notifications when you're not looking at the app; pen access
        // requests buzz even in the foreground (so you notice to approve) and are cancelled
        // when they're gone (approved elsewhere or timed out).
        val notifiable = ov.alerts + ov.pendingAccess.map { Alert("access:${it.aid}", it.text) }
        val ids = notifiable.map { it.id }.toSet()
        val fresh = notifiable.filter { it.id !in (seenAlerts[s.id] ?: emptySet()) }
        (seenAlerts[s.id] ?: emptySet()).filter { it.startsWith("access:") && it !in ids }
            .forEach { Alerts.cancel(app, s.id, it) }
        seenAlerts[s.id] = ids
        val penFresh = fresh.any { it.id.startsWith("access:") }
        if ((!foreground || penFresh) && fresh.isNotEmpty()) Alerts.notify(app, s, fresh)
        Widgets.refresh(app)
        // Keep the saved record in step: name from the server, and remember game PCs so they
        // still show "Wake & get ready" while they're off.
        // From the saved record, not `s`: its address may have changed (or it was removed) during a long poll.
        val saved = server(s.id) ?: return
        val updated = saved.copy(name = ov.name.ifBlank { saved.name }, game = saved.game || ov.gaming != null)
        if (updated != saved) saveServer(updated)
    }

    // ------------------------------------------------------------------ actions

    // Review WATCH-02: only a change (POST/PUT/DELETE) wakes the status-sync loop by default; a GET poll
    // (job status, quality, mesh, modules…) no longer forces a fresh /v1/sync and widget refresh each time.
    private suspend fun call(id: String, method: String, path: String, body: JSONObject? = null, timeout: Int = 30_000,
                             kick: Boolean = !method.equals("GET", ignoreCase = true)): JSONObject? {
        val s = server(id) ?: throw IllegalStateException("Unknown server")
        return api.call(s, method, path, body, timeout).also { if (kick) kick(id) }
    }

    /** 2.25: the owner's calendar and the Week calendar timetable (WeekcalSync.kt). */
    suspend fun agenda(id: String, method: String, path: String, body: JSONObject? = null) = call(id, method, path, body, 30_000, kick = false)
    /** H10: one night of watch sleep samples -> the server works out hours asleep / restless minutes. */
    suspend fun sleepSamples(id: String, samples: org.json.JSONArray) =
        call(id, "POST", "/v1/sleep/samples", JSONObject().put("samples", samples), 30_000, kick = false)
    suspend fun docker(id: String, name: String, verb: String) = call(id, "POST", "/v1/docker/${enc(name)}/$verb", JSONObject(), 120_000)
    suspend fun container(id: String, name: String, lines: Int) = call(id, "GET", "/v1/docker/${enc(name)}?lines=$lines")
    suspend fun runAction(id: String, actionId: String) = call(id, "POST", "/v1/actions/$actionId", JSONObject())!!.getString("id")
    suspend fun job(id: String, jobId: String) = call(id, "GET", "/v1/jobs/$jobId", kick = false)?.let(Overview::parseJob)
    suspend fun processes(id: String) = call(id, "GET", "/v1/processes", kick = false)?.optJSONArray("p").objects()
    suspend fun kill(id: String, pid: Int) = call(id, "POST", "/v1/processes/$pid/kill", JSONObject())

    // Listen-to-book, controlled from the watch (2026-11-10): the phone reports what it's reading
    // to the server, this just reads that back and sends play/pause/stop - see
    // agent/listen_control.py and phone's ReadAloudService.
    suspend fun listenStatus(id: String) = call(id, "GET", "/v1/books/listen/status", kick = false)
    /** Where this audiobook was last listened to, on any device of this account: {ms, f, at} or {}. */
    suspend fun audioPlace(id: String, aid: String) = call(id, "GET", "/v1/audiobooks/${enc(aid)}/place", timeout = 3_000)
    suspend fun audioPlaceSave(id: String, aid: String, ms: Long, dur: Long, at: Long) =
        call(id, "POST", "/v1/audiobooks/${enc(aid)}/place", JSONObject().put("ms", ms).put("dur", dur).put("at", at), 15_000)
    /** One request for every place kept on the watch - used when Wi-Fi comes back after being offline. */
    suspend fun audioPlacesSave(id: String, items: JSONArray) =
        call(id, "POST", "/v1/audiobooks/places", JSONObject().put("items", items), 20_000)
    suspend fun listenControl(id: String, action: String) = call(id, "POST", "/v1/books/listen/control", JSONObject().put("action", action))
    suspend fun meshSummary(id: String) = call(id, "GET", "/v1/mesh/summary", kick = false)
    /** Every audio file in the server's books folders (to download onto this watch). */
    suspend fun audiobooks(id: String, refresh: Boolean = false) =
        call(id, "GET", "/v1/audiobooks" + if (refresh) "?refresh=1" else "")?.optJSONArray("items").objects()
    suspend fun meshMessages(id: String, conv: String = "", limit: Int = 20) =
        call(id, "GET", "/v1/mesh/messages?limit=$limit" + if (conv.isNotBlank()) "&conv=${enc(conv)}" else "")?.optJSONArray("messages").objects()
    suspend fun meshConvs(id: String) = call(id, "GET", "/v1/mesh/convs", kick = false)?.optJSONArray("convs").objects()
    suspend fun meshNodes(id: String) = call(id, "GET", "/v1/mesh/nodes", kick = false)?.optJSONArray("nodes").objects()
    /** {sent, via: "radio"} (the server's USB radio sent it) or {queued, via: "phone"} (the T1000 Companion app will). */
    suspend fun meshSend(id: String, conv: String, text: String) =
        call(id, "POST", "/v1/mesh/send", JSONObject().put("conv", conv).put("text", text))
    /** Uploads what the watch heard over Bluetooth (MeshBle) - the phone app's own ingest routes. */
    suspend fun meshPut(id: String, path: String, body: JSONObject) = call(id, "POST", path, body, 60_000)
    suspend fun power(id: String, verb: String) = call(id, "POST", "/v1/power/$verb", JSONObject())
    suspend fun claude(id: String, after: Int) = call(id, "GET", "/v1/claude?after=$after", kick = false)
    suspend fun ask(id: String, text: String, new: Boolean) = call(id, "POST", "/v1/claude", JSONObject().put("x", text).put("new", new), 60_000)
    suspend fun claudeAnswer(id: String, body: JSONObject): JSONObject? {
        val r = call(id, "POST", "/v1/claude/perm", body)
        dropRequest(id) { it.copy(claudePending = false, alerts = it.alerts.filterNot { a -> a.id == "claude:perm" }) }
        return r
    }
    suspend fun claudeStop(id: String) = call(id, "POST", "/v1/claude/stop", JSONObject())
    // watch 2.11: local AI + the AI workshop. 2.17 adds the phone-style streamed chat: short polls work
    // better than one long buffered request over the tunnel, and `model = ""` stays on local machines.
    private fun aiChatBody(msgs: List<JSONObject>, model: String = "") = JSONObject()
        .put("messages", JSONArray(msgs.map { m ->
            JSONObject().put("role", m.optString("role")).put("content", m.optString("content"))
        }))
        .put("model", model).put("max_tokens", 700)

    suspend fun aiChat(id: String, msgs: List<JSONObject>, model: String = "") = call(id, "POST", "/v1/ai/chat",
        aiChatBody(msgs, model), 330_000)
    suspend fun aiChatStreamStart(id: String, msgs: List<JSONObject>, model: String = "") =
        call(id, "POST", "/v1/ai/chat/stream", aiChatBody(msgs, model).put("agent", false), 30_000)
    suspend fun aiChatStreamPoll(id: String, job: String) =
        call(id, "GET", "/v1/ai/chat/stream/${enc(job)}", kick = false, timeout = 30_000)
    suspend fun aiChatStreamStop(id: String, job: String) =
        call(id, "POST", "/v1/ai/chat/stream/${enc(job)}/stop", JSONObject(), 15_000)

    suspend fun workshop(id: String) = call(id, "GET", "/v1/workshop")
    suspend fun workshopStart(id: String) = call(id, "POST", "/v1/workshop/start", JSONObject())
    suspend fun workshopStop(id: String) = call(id, "POST", "/v1/workshop/stop", JSONObject())
    suspend fun workshopChat(id: String, text: String) = call(id, "POST", "/v1/workshop/chat", JSONObject().put("text", text), 330_000)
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
    suspend fun schedules(id: String) = call(id, "GET", "/v1/schedules", kick = false)
    suspend fun saveSchedule(id: String, body: JSONObject) = call(id, "POST", "/v1/schedules", body)
    suspend fun deleteSchedule(id: String, sid: String) = call(id, "DELETE", "/v1/schedules/$sid")
    suspend fun service(id: String, unit: String, verb: String) = call(id, "POST", "/v1/services/${enc(unit)}/$verb", JSONObject(), 90_000)
    suspend fun serviceLogs(id: String, unit: String, lines: Int) = call(id, "GET", "/v1/services/${enc(unit)}/logs?lines=$lines")?.optString("logs").orEmpty()
    private val networkDetail = HashMap<String, Pair<Long, JSONObject>>() // id -> (fetched at, detail)
    /** LAN device list: overview already carries the summary, so this detail call is short-lived and cached. */
    suspend fun network(id: String, rescan: Boolean): JSONObject? {
        if (!rescan) {
            val cached = networkDetail[id]
            if (cached != null && System.currentTimeMillis() - cached.first < 30_000L) return cached.second
        }
        val r = call(id, "GET", "/v1/network?rescan=${if (rescan) 1 else 0}", kick = false, timeout = 12_000)
        if (r != null) networkDetail[id] = System.currentTimeMillis() to r
        return r
    }
    suspend fun speedtest(id: String) = call(id, "POST", "/v1/network/speedtest", JSONObject(), 120_000)
    suspend fun steamGames(id: String) = call(id, "GET", "/v1/steam/games")?.optJSONArray("g").objects()
    suspend fun steamLaunch(id: String, appId: String) = call(id, "POST", "/v1/steam/launch/$appId", JSONObject())
    suspend fun steamFriends(id: String) = call(id, "GET", "/v1/steam/friends")?.optJSONArray("f").objects()

    suspend fun gaming(id: String, verb: String) = call(id, "POST", "/v1/gaming/$verb", JSONObject(), 60_000)
    /** Live Sunshine stream counters (feature 87): available=false means the host exposes none. */
    suspend fun gamingQuality(id: String) = call(id, "GET", "/v1/gaming/quality", kick = false, timeout = 30_000)

    // ------------------------------------------------------------------ manager / security (Pillar 1)
    suspend fun managerState(id: String) = call(id, "GET", "/v1/manager/state", kick = false)
    // Find my phone (F6): the phones paired with a server, and ring one of them.
    suspend fun ringTargets(id: String) = call(id, "GET", "/v1/ring").phones()
    suspend fun ring(id: String, device: String) = call(id, "POST", "/v1/ring/${android.net.Uri.encode(device)}", JSONObject())
    /** F60: escalating ring, optional flash, duration (mode/flash/duration) in the request body. */
    suspend fun ringWith(id: String, device: String, body: JSONObject) =
        call(id, "POST", "/v1/ring/${android.net.Uri.encode(device)}", body)
    /** Only cancels a ring still waiting to be delivered; a phone already ringing needs its Stop button. */
    suspend fun ringCancel(id: String, device: String) = call(id, "DELETE", "/v1/ring/${android.net.Uri.encode(device)}")
    /** Phones from /v1/locator (name, last-known lat/lon/fix_ts) - watches are allowed to see these. */
    suspend fun phonePlaces(id: String): List<JSONObject> = locatorView(id)?.optJSONArray("phones").objects()
    suspend fun modulesVisible(id: String) = call(id, "GET", "/v1/modules", kick = false)?.optJSONArray("modules").objects()

    /** Entry-check presence of Modules/Mesh per server, cached briefly so back/forth navigation is cheap. */
    private val featureCache = HashMap<String, Pair<Long, Pair<Int, Boolean>>>()
    suspend fun serverFeatures(id: String): Pair<Int, Boolean> {
        val cached = featureCache[id]
        if (cached != null && System.currentTimeMillis() - cached.first < 45_000L) return cached.second
        val fresh = withTimeoutOrNull(6_000L) {
            val mods = runCatching { modulesVisible(id) }.getOrDefault(emptyList()).count { it.optBoolean("enabled", true) }
            val mesh = runCatching { meshSummary(id) }.getOrNull()?.optInt("node_count", 0)?.let { it > 0 } == true
            mods to mesh
        }
        // A timeout must not hide chips we already know about.
        if (fresh == null) return cached?.second ?: (0 to false)
        featureCache[id] = System.currentTimeMillis() to fresh
        return fresh
    }
    suspend fun moduleTile(id: String, mid: String) = call(id, "GET", "/v1/modules/${android.net.Uri.encode(mid)}")
    suspend fun haAct(id: String, mid: String, entity: String, op: String) =
        call(id, "POST", "/v1/modules/${android.net.Uri.encode(mid)}/ha", JSONObject().put("entity", entity).put("op", op))
    suspend fun moduleAction(id: String, mid: String, n: Int) =
        call(id, "POST", "/v1/modules/${android.net.Uri.encode(mid)}/action/$n", JSONObject())
    suspend fun managerEnroll(id: String, deviceId: String, name: String) =
        call(id, "POST", "/v1/manager/enroll", JSONObject().put("device_id", deviceId).put("name", name))
    // Fresh pairing words to add another device (they only travel inside the encrypted channel).
    suspend fun pairingWords(id: String) = call(id, "POST", "/v1/manager/pairing/words", JSONObject())
    suspend fun pairingCancel(id: String) = call(id, "DELETE", "/v1/manager/pairing/words")
    suspend fun lockdownEnter(id: String) = call(id, "POST", "/v1/manager/lockdown/enter", JSONObject())
    suspend fun lockdownLift(id: String, code: String) =
        call(id, "POST", "/v1/manager/lockdown/lift", JSONObject().put("code", code))
    suspend fun killConnection(id: String, cid: String) =
        call(id, "POST", "/v1/manager/connections/${enc(cid)}/kill", JSONObject())
    suspend fun setDeviceRole(id: String, deviceId: String, role: String) =
        call(id, "POST", "/v1/manager/devices/${enc(deviceId)}/role", JSONObject().put("role", role))
    /** Make a device a manager (or take it away); the server refuses to remove the last manager. */
    suspend fun setManager(id: String, deviceId: String, on: Boolean, name: String = "") =
        call(id, "POST", "/v1/manager/devices/${enc(deviceId)}/manager", JSONObject().put("on", on).put("name", name))
    suspend fun setDeviceDisabled(id: String, deviceId: String, disabled: Boolean) =
        call(id, "POST", "/v1/manager/devices/${enc(deviceId)}/disable", JSONObject().put("disabled", disabled))

    // ------------------------------------------------------------------ find-my-watch (Pillar 9)
    /** The watch reports its position/battery and gets back directives (interval, threshold, boost, watched). */
    suspend fun locatorReport(id: String, body: JSONObject): JSONObject? {
        val s = server(id) ?: throw IllegalStateException("Unknown server")
        locatorViaWifi = false
        if (s.url.isBlank() && s.lanUrl.isNotBlank() && !Net.onWifi(app)) {
            // No tunnel ("Wi-Fi only") and the watch is on the phone's Bluetooth: bring Wi-Fi up just
            // for this one report, so the phone's map still updates (I3). The loop sends once per interval.
            val sent = Net.withWifi(app) { net ->
                withContext(Dispatchers.IO) {
                    Pair(api.send(s, s.lanUrl, net, "POST", "/v1/locator/report", body.toString().toByteArray(), 30_000), true)
                }
            } ?: throw java.io.IOException("home Wi-Fi isn't in range")
            locatorViaWifi = true
            return sent.first
        }
        return call(id, "POST", "/v1/locator/report", body, 30_000)
    }

    /** The last report had to switch Wi-Fi on for itself (shown in the status line). */
    @Volatile var locatorViaWifi = false
    /** Long-poll (no kick: parking here must not wake the status sync every 90 s). */
    suspend fun locatorWait(id: String, seconds: Int): JSONObject? {
        val s = server(id) ?: throw IllegalStateException("Unknown server")
        return api.call(s, "GET", "/v1/locator/wait?timeout=$seconds", null, (seconds + 15) * 1000)
    }
    /** Who looked at this watch's position since entry [after] (newest first); only a watch or a manager phone may ask. */
    suspend fun locatorChecks(id: String, after: Int) = call(id, "GET", "/v1/locator/checks?after=$after&limit=50")
    suspend fun locatorChecksClear(id: String) = call(id, "DELETE", "/v1/locator/checks")
    suspend fun locatorView(id: String) = call(id, "GET", "/v1/locator")
    suspend fun locatorSettings(id: String, body: JSONObject) = call(id, "POST", "/v1/locator/settings", body)
    suspend fun locatorBoost(id: String, seconds: Int) = call(id, "POST", "/v1/locator/boost", JSONObject().put("seconds", seconds))

    // ------------------------------------------------------------------ wake & get ready (game PCs)

    /** What "Wake & get ready" is doing, per server id. */
    val gameStatus = MutableStateFlow<Map<String, String>>(emptyMap())
    private val gameJobs = HashMap<String, kotlinx.coroutines.Job>()

    fun wakeAndPrepare(id: String) {
        gameJobs[id]?.cancel()
        gameJobs[id] = scope.launch { prepare(id) }
    }

    /**
     * Wake-on-LAN, wait for Windows and the agent, start Sunshine if it isn't running,
     * and buzz when Moonlight can connect. Gives up after 4 minutes.
     */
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
                    // Re-send now and then: the first packet can be lost while the router wakes the port.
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

    private fun enc(s: String) = android.net.Uri.encode(s)

    /** The wait between two polls of a screen. Compose keeps a screen's loops running with the watch face on top
     *  or the display off; this holds them until the app is visible again. */
    suspend fun pause(ms: Long) {
        kotlinx.coroutines.delay(ms)
        while (!foreground) kotlinx.coroutines.delay(1_000)
    }

    fun launch(block: suspend () -> Unit) = scope.launch { runCatching { block() } }
}
