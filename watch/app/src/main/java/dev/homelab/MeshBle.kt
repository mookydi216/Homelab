package dev.homelab

import android.Manifest
import android.annotation.SuppressLint
import android.bluetooth.BluetoothDevice
import android.bluetooth.BluetoothGatt
import android.bluetooth.BluetoothGattCallback
import android.bluetooth.BluetoothGattCharacteristic
import android.bluetooth.BluetoothGattDescriptor
import android.bluetooth.BluetoothManager
import android.bluetooth.BluetoothProfile
import android.bluetooth.le.ScanCallback
import android.bluetooth.le.ScanResult
import android.bluetooth.le.ScanSettings
import android.content.Context
import android.content.pm.PackageManager
import android.os.Build
import android.util.Log
import com.google.protobuf.ByteString
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withTimeoutOrNull
import org.json.JSONArray
import org.json.JSONObject
import org.meshtastic.proto.MeshProtos
import org.meshtastic.proto.Portnums.PortNum
import org.meshtastic.proto.TelemetryProtos
import java.io.File
import java.util.UUID
import kotlin.random.Random

/**
 * Talking to the T1000-E card directly over Bluetooth LE (owner, 2026-11-13: "connect to the T1000-E when
 * needed") - for when neither the phone nor the server is in reach (hiking, no signal). Normally the Mesh
 * screens read the server's mesh hub; this is the on-demand fallback.
 *
 * Same Meshtastic BLE protocol the T1000 Companion app uses (its `ble/BleLink.kt` is copied below almost
 * as is; UUIDs checked against the meshtastic firmware's `src/BluetoothCommon.h`):
 * write ToRadio protobufs to TORADIO, read FROMRADIO until it returns empty, FROMNUM notifies when there is
 * more. On connect: `want_config_id` -> MyNodeInfo, NodeInfo x N, channels/config ..., config_complete_id.
 *
 * The card takes ONE Bluetooth client at a time: while the phone's T1000 Companion holds it, the card
 * doesn't advertise and a connect times out - the screens say so. The link drops after 2 minutes without use
 * (both batteries). What the watch hears is kept in `mesh-ble.json` and uploaded to the hub
 * (`/v1/mesh/messages|nodes|positions`, the phone app's own JSON shapes) when a server is back in reach.
 */
object MeshBle : BleLink.Listener {
    enum class St { IDLE, SCANNING, CONNECTING, LOADING, CONNECTED, FAILED }

    private const val TAG = "MeshBle"
    const val IDLE_MS = 2 * 60_000L
    private const val BROADCAST = 0xFFFFFFFFL

    val state = MutableStateFlow(St.IDLE)
    val detail = MutableStateFlow("")
    /** NodeEntry-shaped JSON (T1000 Companion `Models.kt`), by node key `m:<num>`. */
    val nodes = MutableStateFlow<Map<String, JSONObject>>(emptyMap())
    /** ChatMessage-shaped JSON, oldest first. */
    val messages = MutableStateFlow<List<JSONObject>>(emptyList())
    val found = MutableStateFlow<List<Pair<String, String>>>(emptyList()) // address to name, from a scan
    @Volatile var myNum = 0L
        private set

    private lateinit var app: Context
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
    private var link: BleLink? = null
    private var configId = 0
    private var lastUse = 0L
    private var idleJob: Job? = null
    private var configJob: Job? = null
    private val dirtyNodes = HashSet<String>()
    private val pendingPositions = ArrayList<JSONObject>()
    private var uploadedMsg = 0L
    private var nextLocal = 1L

    fun init(ctx: Context) {
        app = ctx.applicationContext
        load()
    }

    private val sp get() = app.getSharedPreferences("mesh_ble", Context.MODE_PRIVATE)
    val savedAddress: String? get() = if (::app.isInitialized) sp.getString("addr", null) else null
    val savedName: String get() = sp.getString("name", null) ?: "T1000-E"
    val connected get() = state.value == St.CONNECTED

    fun forget() {
        disconnect("Forgotten")
        sp.edit().remove("addr").remove("name").apply()
    }

    /** Keeps the link up for another [IDLE_MS]. Screens call it on open and on every tap. */
    fun touch() { lastUse = System.currentTimeMillis() }

    fun permissions(): Array<String> = if (Build.VERSION.SDK_INT >= 31)
        arrayOf(Manifest.permission.BLUETOOTH_SCAN, Manifest.permission.BLUETOOTH_CONNECT)
    else arrayOf(Manifest.permission.ACCESS_FINE_LOCATION)

    fun hasPermissions(ctx: Context) = permissions().all { ctx.checkSelfPermission(it) == PackageManager.PERMISSION_GRANTED }

    // ------------------------------------------------------------------ scan / connect

    private var scanCb: ScanCallback? = null
    private var scanTimeout: Job? = null

    @SuppressLint("MissingPermission")
    fun scan(ctx: Context) {
        if (!hasPermissions(ctx)) { fail("Allow Bluetooth for Homelab first"); return }
        val adapter = ctx.getSystemService(BluetoothManager::class.java)?.adapter
        if (adapter == null || !adapter.isEnabled) { fail("Bluetooth is off"); return }
        val sc = adapter.bluetoothLeScanner ?: return
        stopScan(ctx)
        found.value = emptyList()
        state.value = St.SCANNING
        detail.value = "Looking for the T1000-E…"
        val cb = object : ScanCallback() {
            override fun onScanResult(callbackType: Int, r: ScanResult) {
                val mesh = r.scanRecord?.serviceUuids?.any { it.uuid == BleLink.SERVICE } == true
                val n = r.scanRecord?.deviceName ?: runCatching { r.device.name }.getOrNull() ?: ""
                if (!mesh && !n.contains("T1000", true) && !n.contains("Meshtastic", true)) return
                val label = n.ifBlank { r.device.address }
                if (found.value.none { it.first == r.device.address }) found.value = found.value + (r.device.address to label)
            }
        }
        scanCb = cb
        // No filter: some radios put the service UUID in the scan response, which filtered scans drop.
        runCatching { sc.startScan(null, ScanSettings.Builder().setScanMode(ScanSettings.SCAN_MODE_LOW_LATENCY).build(), cb) }
        // Each scan owns its deadline: a restart cancels the old timer, and the callback identity
        // check keeps a stale timer from ending a newer scan.
        scanTimeout = scope.launch {
            delay(12_000)
            if (state.value == St.SCANNING && scanCb === cb) {
                stopScan(ctx)
                state.value = St.IDLE
                detail.value = if (found.value.isEmpty()) busyHint("No T1000-E found nearby.") else "Tap your card"
            }
        }
    }

    @SuppressLint("MissingPermission")
    fun stopScan(ctx: Context) {
        scanTimeout?.cancel()
        scanTimeout = null
        val cb = scanCb ?: return
        scanCb = null
        if (state.value == St.SCANNING) { state.value = St.IDLE; detail.value = "" }   // stopped by hand: the button must scan again
        runCatching { ctx.getSystemService(BluetoothManager::class.java)?.adapter?.bluetoothLeScanner?.stopScan(cb) }
    }

    private fun busyHint(first: String) =
        "$first If the phone's T1000 Companion is connected to it, disconnect it there: the card takes one Bluetooth connection at a time."

    fun connect(ctx: Context, address: String? = savedAddress, name: String? = null) {
        val a = address ?: run { fail("Pick your T1000-E first"); return }
        if (!hasPermissions(ctx)) { fail("Allow Bluetooth for Homelab first"); return }
        if (state.value == St.CONNECTING || state.value == St.LOADING || state.value == St.CONNECTED) return
        stopScan(ctx)
        sp.edit().putString("addr", a).apply { if (!name.isNullOrBlank()) putString("name", name) }.apply()
        touch()
        state.value = St.CONNECTING
        detail.value = "Connecting to $savedName…"
        link?.close()
        link = BleLink(app, scope, this).also { it.connect(a) }
        configJob?.cancel()
        configJob = scope.launch {
            delay(30_000)
            if (state.value == St.CONNECTING || state.value == St.LOADING) {
                link?.close()
                fail(busyHint("The card didn't answer."))
            }
        }
    }

    fun disconnect(why: String = "Disconnected") {
        configJob?.cancel(); idleJob?.cancel()
        link?.close(); link = null
        state.value = St.IDLE
        detail.value = why
        save()
    }

    private fun fail(why: String) {
        configJob?.cancel(); idleJob?.cancel()
        link?.close(); link = null
        state.value = St.FAILED
        detail.value = why
    }

    override fun onLinkUp() {
        scope.launch {
            state.value = St.LOADING
            detail.value = "Loading nodes…"
            configId = Random.nextInt(1, Int.MAX_VALUE)
            link?.write(MeshProtos.ToRadio.newBuilder().setWantConfigId(configId).build().toByteArray())
            delay(300)
            link?.kick()
        }
    }

    override fun onLinkDown(reason: String) {
        if (state.value == St.IDLE) return
        val was = state.value
        link = null
        configJob?.cancel(); idleJob?.cancel()
        state.value = St.FAILED
        detail.value = if (was == St.CONNECTED) "Card disconnected ($reason)" else busyHint("Could not connect.")
        save()
    }

    override fun onFromRadio(bytes: ByteArray) {
        val fr = runCatching { MeshProtos.FromRadio.parseFrom(bytes) }.getOrNull() ?: return
        when (fr.payloadVariantCase) {
            MeshProtos.FromRadio.PayloadVariantCase.MY_INFO -> myNum = fr.myInfo.myNodeNum.toLong() and 0xFFFFFFFFL
            MeshProtos.FromRadio.PayloadVariantCase.NODE_INFO -> onNodeInfo(fr.nodeInfo)
            MeshProtos.FromRadio.PayloadVariantCase.CONFIG_COMPLETE_ID -> if (fr.configCompleteId == configId) onReady()
            MeshProtos.FromRadio.PayloadVariantCase.PACKET -> onPacket(fr.packet)
            else -> {}
        }
    }

    private fun onReady() {
        configJob?.cancel()
        state.value = St.CONNECTED
        detail.value = "Connected to ${node(myNum)?.optString("l")?.ifBlank { null } ?: savedName}"
        node(myNum)?.optString("l")?.takeIf { it.isNotBlank() }?.let { sp.edit().putString("name", it).apply() }
        touch()
        save()
        idleJob?.cancel()
        idleJob = scope.launch {
            var beat = 0
            while (isActive) {
                delay(10_000)
                if (System.currentTimeMillis() - lastUse > IDLE_MS) {
                    disconnect("Disconnected after 2 min idle (saves battery). Tap Connect to use it again.")
                    break
                }
                // keep the link alive between taps, like the app does every few minutes
                if (++beat % 6 == 0) link?.write(MeshProtos.ToRadio.newBuilder()
                    .setHeartbeat(MeshProtos.Heartbeat.newBuilder().setNonce(1)).build().toByteArray())
            }
        }
    }

    // ------------------------------------------------------------------ incoming

    private fun node(num: Long) = nodes.value["m:$num"]

    private fun patch(num: Long, f: (JSONObject) -> Unit) {
        if (num == 0L) return
        val key = "m:$num"
        val n = JSONObject((nodes.value[key] ?: JSONObject().put("k", key).put("n", num).put("net", "MESHTASTIC")
            .put("s", "").put("l", "")).toString())
        f(n)
        n.put("me", num == myNum)
        nodes.value = nodes.value + (key to n)
        synchronized(dirtyNodes) { dirtyNodes.add(key) }
    }

    private fun onNodeInfo(ni: MeshProtos.NodeInfo) {
        val num = ni.num.toLong() and 0xFFFFFFFFL
        patch(num) { n ->
            if (ni.hasUser()) {
                n.put("s", ni.user.shortName).put("l", ni.user.longName)
                    .put("hw", ni.user.hwModel.name.replace('_', ' ')).put("role", ni.user.role.name.lowercase().replace('_', ' '))
            }
            if (ni.hasPosition() && (ni.position.latitudeI != 0 || ni.position.longitudeI != 0)) {
                n.put("la", ni.position.latitudeI / 1e7).put("lo", ni.position.longitudeI / 1e7)
                    .put("al", ni.position.altitude).put("pt", ni.position.time * 1000L)
            }
            if (ni.lastHeard != 0) n.put("lh", (ni.lastHeard.toLong() and 0xFFFFFFFFL) * 1000)
            if (ni.hasDeviceMetrics()) metrics(n, ni.deviceMetrics)
            if (ni.snr != 0f) n.put("sn", ni.snr.toDouble())
            if (ni.hasHopsAway()) n.put("h", ni.hopsAway)
            n.put("mq", ni.viaMqtt)
        }
    }

    private fun metrics(n: JSONObject, m: TelemetryProtos.DeviceMetrics) {
        if (m.hasBatteryLevel()) n.put("b", m.batteryLevel)
        if (m.hasVoltage()) n.put("v", m.voltage.toDouble())
        if (m.hasChannelUtilization()) n.put("cu", m.channelUtilization.toDouble())
        if (m.hasAirUtilTx()) n.put("au", m.airUtilTx.toDouble())
    }

    private fun onPacket(p: MeshProtos.MeshPacket) {
        if (p.payloadVariantCase != MeshProtos.MeshPacket.PayloadVariantCase.DECODED) return
        val d = p.decoded
        val from = p.from.toLong() and 0xFFFFFFFFL
        val to = p.to.toLong() and 0xFFFFFFFFL
        val now = System.currentTimeMillis()
        if (from != 0L && from != myNum) patch(from) { n ->
            n.put("lh", now)
            if (p.rxSnr != 0f) n.put("sn", p.rxSnr.toDouble())
            if (p.hopStart > 0) n.put("h", p.hopStart - p.hopLimit)
        }
        when (d.portnum) {
            PortNum.TEXT_MESSAGE_APP -> {
                if (d.emoji != 0) return
                val conv = if (to == myNum) "m:dm:$from" else "m:ch:${p.channel}"
                val text = d.payload.toStringUtf8()
                addMessage(JSONObject().put("c", conv).put("f", from).put("t", text).put("ts", now).put("m", false)
                    .put("s", "RECEIVED").put("p", p.id.toLong() and 0xFFFFFFFFL).put("r", p.rxRssi).put("n", p.rxSnr.toDouble())
                    .put("u", text.startsWith("SOS")))
                touch() // a conversation is going on: don't drop the link under it
            }
            PortNum.POSITION_APP -> {
                val pos = runCatching { MeshProtos.Position.parseFrom(d.payload) }.getOrNull() ?: return
                if (pos.latitudeI == 0 && pos.longitudeI == 0) return
                val t = if (pos.time != 0) pos.time * 1000L else now
                val who = if (from == 0L) myNum else from
                patch(who) { it.put("la", pos.latitudeI / 1e7).put("lo", pos.longitudeI / 1e7).put("al", pos.altitude).put("pt", t) }
                synchronized(pendingPositions) {
                    pendingPositions.add(JSONObject().put("src", "m:$who").put("t", t).put("lat", pos.latitudeI / 1e7)
                        .put("lon", pos.longitudeI / 1e7).put("alt", pos.altitude))
                }
            }
            PortNum.NODEINFO_APP -> {
                val u = runCatching { MeshProtos.User.parseFrom(d.payload) }.getOrNull() ?: return
                patch(from) { it.put("s", u.shortName).put("l", u.longName).put("hw", u.hwModel.name.replace('_', ' ')) }
            }
            PortNum.TELEMETRY_APP -> {
                val t = runCatching { TelemetryProtos.Telemetry.parseFrom(d.payload) }.getOrNull() ?: return
                if (t.hasDeviceMetrics()) patch(if (from == 0L) myNum else from) { metrics(it, t.deviceMetrics) }
            }
            PortNum.ROUTING_APP -> {
                val r = runCatching { MeshProtos.Routing.parseFrom(d.payload) }.getOrNull() ?: return
                val req = d.requestId.toLong() and 0xFFFFFFFFL
                if (req == 0L) return
                val ok = r.errorReason == MeshProtos.Routing.Error.NONE
                messages.value = messages.value.map { m ->
                    if (!m.optBoolean("m") || m.optLong("p") != req) m
                    else JSONObject(m.toString()).put("s", if (!ok) "FAILED" else if (from == myNum) "SENT" else "DELIVERED")
                }
            }
            else -> {}
        }
    }

    private fun addMessage(m: JSONObject) {
        m.put("id", nextLocal++)
        messages.value = (messages.value + m).takeLast(300)
        save()
    }

    // ------------------------------------------------------------------ sending

    /** Sends a text to `m:ch:N` or `m:dm:NUM` through the card. */
    suspend fun send(conv: String, text: String): Boolean {
        touch()
        val l = link ?: return false
        if (!connected) return false
        val t = text.trim()
        if (t.isEmpty() || t.toByteArray().size > 200) return false
        val (to, ch) = when {
            conv.startsWith("m:ch:") -> BROADCAST to (conv.removePrefix("m:ch:").toIntOrNull() ?: return false)
            conv.startsWith("m:dm:") -> (conv.removePrefix("m:dm:").toLongOrNull() ?: return false) to 0
            else -> return false
        }
        val id = Random.nextInt(1, Int.MAX_VALUE)
        val pkt = MeshProtos.MeshPacket.newBuilder().setTo(to.toInt()).setChannel(ch).setId(id).setWantAck(true)
            .setDecoded(MeshProtos.Data.newBuilder().setPortnum(PortNum.TEXT_MESSAGE_APP).setPayload(ByteString.copyFromUtf8(t)))
        val ok = l.write(MeshProtos.ToRadio.newBuilder().setPacket(pkt).build().toByteArray())
        addMessage(JSONObject().put("c", conv).put("f", myNum).put("t", t).put("ts", System.currentTimeMillis()).put("m", true)
            .put("s", if (ok) "SENT" else "FAILED").put("p", id.toLong() and 0xFFFFFFFFL))
        return ok
    }

    // ------------------------------------------------------------------ hub upload + local store

    /** Uploads what the watch heard over Bluetooth to a server's mesh hub (dedupe is the hub's job). */
    suspend fun flush(id: String) {
        if (!::app.isInitialized) return
        val msgs = messages.value.filter { it.optLong("id") > uploadedMsg }
        val keys = synchronized(dirtyNodes) { dirtyNodes.toList() }
        val pos = synchronized(pendingPositions) { pendingPositions.toList() }
        if (msgs.isEmpty() && keys.isEmpty() && pos.isEmpty()) return
        runCatching {
            if (msgs.isNotEmpty()) {
                Repo.meshPut(id, "/v1/mesh/messages", JSONObject().put("messages", JSONArray(msgs.map { m ->
                    JSONObject(m.toString()).put("title", convTitle(m.optString("c")))
                })))
                uploadedMsg = msgs.maxOf { it.optLong("id") }
            }
            if (keys.isNotEmpty()) {
                Repo.meshPut(id, "/v1/mesh/nodes", JSONObject().put("nodes", JSONArray(keys.mapNotNull { nodes.value[it] })))
                synchronized(dirtyNodes) { dirtyNodes.removeAll(keys.toSet()) }
            }
            if (pos.isNotEmpty()) {
                Repo.meshPut(id, "/v1/mesh/positions", JSONObject().put("points", JSONArray(pos)))
                synchronized(pendingPositions) { pendingPositions.removeAll(pos.toSet()) }
            }
            save()
        }.onFailure { Log.w(TAG, "hub upload failed: ${it.message}") }
    }

    val pendingUploads: Int get() = messages.value.count { it.optLong("id") > uploadedMsg } + dirtyNodes.size + pendingPositions.size

    fun convTitle(conv: String): String = when {
        conv == "m:ch:0" -> "Primary channel"
        conv.startsWith("m:ch:") -> "Channel ${conv.removePrefix("m:ch:")}"
        conv.startsWith("m:dm:") -> conv.removePrefix("m:dm:").toLongOrNull()?.let { node(it) }?.let { n ->
            n.optString("l").ifBlank { n.optString("s") } }?.ifBlank { null } ?: conv.removePrefix("m:dm:")
        else -> conv
    }

    private val file get() = File(app.filesDir, "mesh-ble.json")

    @Synchronized
    private fun save() = runCatching {
        if (!::app.isInitialized) return@runCatching
        val o = JSONObject().put("my", myNum).put("up", uploadedMsg).put("next", nextLocal)
            .put("nodes", JSONArray(nodes.value.values.toList())).put("msgs", JSONArray(messages.value))
            .put("dirty", JSONArray(synchronized(dirtyNodes) { dirtyNodes.toList() }))
            .put("pos", JSONArray(synchronized(pendingPositions) { pendingPositions.toList() }))
        // whole file or the old one: a half-written one would lose every message on the next start
        val tmp = File(app.filesDir, "mesh-ble.json.tmp")
        tmp.writeText(o.toString())
        tmp.renameTo(file)
    }

    private fun load() = runCatching {
        val o = JSONObject(file.readText())
        myNum = o.optLong("my"); uploadedMsg = o.optLong("up"); nextLocal = o.optLong("next", 1)
        nodes.value = o.optJSONArray("nodes").objects().associateBy { it.optString("k") }
        messages.value = o.optJSONArray("msgs").objects()
        o.optJSONArray("dirty").strings().forEach { dirtyNodes.add(it) }
        pendingPositions.addAll(o.optJSONArray("pos").objects())
    }
}

/**
 * Meshtastic BLE transport, from the T1000 Companion app (`ble/BleLink.kt`): one GATT connection, every
 * operation serialized (Android allows one at a time).
 */
@SuppressLint("MissingPermission") // callers check the Bluetooth permissions first
class BleLink(private val context: Context, private val scope: CoroutineScope, private val listener: Listener) {
    interface Listener {
        fun onLinkUp()
        fun onLinkDown(reason: String)
        fun onFromRadio(bytes: ByteArray)
    }

    companion object {
        val SERVICE: UUID = UUID.fromString("6ba1b218-15a8-461f-9fa8-5dcae273eafd")
        val TORADIO: UUID = UUID.fromString("f75c76d2-129e-4dad-a1dd-7866124401e7")
        val FROMRADIO: UUID = UUID.fromString("2c55e69e-4993-11ed-b878-0242ac120002")
        val FROMNUM: UUID = UUID.fromString("ed9da18c-a800-4f66-a670-aa7547e34453")
        val CCCD: UUID = UUID.fromString("00002902-0000-1000-8000-00805f9b34fb")
        private const val OP_TIMEOUT_MS = 10_000L
    }

    private var gatt: BluetoothGatt? = null
    private var toRadio: BluetoothGattCharacteristic? = null
    private var fromRadio: BluetoothGattCharacteristic? = null
    private val opLock = Mutex()
    private var pending: CompletableDeferred<Pair<Int, ByteArray?>>? = null
    private val drainKick = Channel<Unit>(Channel.CONFLATED)
    @Volatile private var up = false
    @Volatile private var closing = false

    fun connect(address: String) {
        closing = false
        val adapter = context.getSystemService(BluetoothManager::class.java)?.adapter ?: run { listener.onLinkDown("no Bluetooth"); return }
        val dev: BluetoothDevice = try { adapter.getRemoteDevice(address) } catch (e: IllegalArgumentException) {
            listener.onLinkDown("bad address"); return
        }
        gatt = dev.connectGatt(context, false, callback, BluetoothDevice.TRANSPORT_LE)
    }

    fun close() {
        closing = true
        up = false
        kick()   // lets the drain loop see that it is over (it would wait for ever)
        pending?.complete(-1 to null)
        gatt?.let {
            runCatching { it.disconnect() }
            runCatching { it.close() }
        }
        gatt = null
    }

    fun kick() { drainKick.trySend(Unit) }

    suspend fun write(bytes: ByteArray): Boolean {
        val g = gatt ?: return false
        val c = toRadio ?: return false
        val r = op {
            if (Build.VERSION.SDK_INT >= 33) {
                g.writeCharacteristic(c, bytes, BluetoothGattCharacteristic.WRITE_TYPE_DEFAULT) == BluetoothGatt.GATT_SUCCESS
            } else {
                @Suppress("DEPRECATION")
                c.value = bytes
                c.writeType = BluetoothGattCharacteristic.WRITE_TYPE_DEFAULT
                @Suppress("DEPRECATION")
                g.writeCharacteristic(c)
            }
        }
        if (r?.first == BluetoothGatt.GATT_SUCCESS) { kick(); return true }
        return false
    }

    private suspend fun readFromRadio(): ByteArray? {
        val g = gatt ?: return null
        val c = fromRadio ?: return null
        val r = op { g.readCharacteristic(c) } ?: return null
        return if (r.first == BluetoothGatt.GATT_SUCCESS) (r.second ?: ByteArray(0)) else null
    }

    private suspend fun op(start: () -> Boolean): Pair<Int, ByteArray?>? = opLock.withLock {
        val d = CompletableDeferred<Pair<Int, ByteArray?>>()
        pending = d
        val started = try { start() } catch (e: SecurityException) { false }
        if (!started) { pending = null; return@withLock null }
        val r = withTimeoutOrNull(OP_TIMEOUT_MS) { d.await() }
        pending = null
        r
    }

    private fun startDrainLoop() = scope.launch {
        while (up) {
            drainKick.receive()
            var guard = 0
            while (up && guard++ < 500) {
                val b = readFromRadio() ?: break
                if (b.isEmpty()) break
                listener.onFromRadio(b)
            }
        }
    }

    private suspend fun setup(g: BluetoothGatt) {
        val svc = g.getService(SERVICE) ?: run { fail("not a Meshtastic device"); return }
        toRadio = svc.getCharacteristic(TORADIO)
        fromRadio = svc.getCharacteristic(FROMRADIO)
        val fromNum = svc.getCharacteristic(FROMNUM)
        if (toRadio == null || fromRadio == null || fromNum == null) { fail("Meshtastic characteristics missing"); return }
        // The first protected access starts Bluetooth pairing (the T1000-E's default PIN is 123456).
        g.setCharacteristicNotification(fromNum, true)
        fromNum.getDescriptor(CCCD)?.let { cccd ->
            op {
                if (Build.VERSION.SDK_INT >= 33) {
                    g.writeDescriptor(cccd, BluetoothGattDescriptor.ENABLE_NOTIFICATION_VALUE) == BluetoothGatt.GATT_SUCCESS
                } else {
                    @Suppress("DEPRECATION")
                    cccd.value = BluetoothGattDescriptor.ENABLE_NOTIFICATION_VALUE
                    @Suppress("DEPRECATION")
                    g.writeDescriptor(cccd)
                }
            }
        }
        up = true
        startDrainLoop()
        listener.onLinkUp()
    }

    private fun fail(reason: String) {
        val wasClosing = closing
        close()
        if (!wasClosing) listener.onLinkDown(reason)
    }

    private val callback = object : BluetoothGattCallback() {
        override fun onConnectionStateChange(g: BluetoothGatt, status: Int, newState: Int) {
            if (newState == BluetoothProfile.STATE_CONNECTED) {
                scope.launch {
                    op { g.requestMtu(512) }
                    op { g.discoverServices() }
                    setup(g)
                }
            } else if (newState == BluetoothProfile.STATE_DISCONNECTED) {
                val wasUp = up
                up = false
                kick()
                pending?.complete(status to null)
                runCatching { g.close() }
                if (gatt === g) gatt = null
                if (!closing) listener.onLinkDown(if (wasUp) "disconnected" else "could not connect (status $status)")
            }
        }

        override fun onMtuChanged(g: BluetoothGatt, mtu: Int, status: Int) { pending?.complete(status to null) }
        override fun onServicesDiscovered(g: BluetoothGatt, status: Int) { pending?.complete(status to null) }

        @Deprecated("Deprecated in Java")
        override fun onCharacteristicRead(g: BluetoothGatt, c: BluetoothGattCharacteristic, status: Int) {
            @Suppress("DEPRECATION")
            pending?.complete(status to c.value)
        }

        override fun onCharacteristicRead(g: BluetoothGatt, c: BluetoothGattCharacteristic, value: ByteArray, status: Int) {
            pending?.complete(status to value)
        }

        override fun onCharacteristicWrite(g: BluetoothGatt, c: BluetoothGattCharacteristic, status: Int) { pending?.complete(status to null) }
        override fun onDescriptorWrite(g: BluetoothGatt, d: BluetoothGattDescriptor, status: Int) { pending?.complete(status to null) }

        @Deprecated("Deprecated in Java")
        override fun onCharacteristicChanged(g: BluetoothGatt, c: BluetoothGattCharacteristic) { if (c.uuid == FROMNUM) kick() }
        override fun onCharacteristicChanged(g: BluetoothGatt, c: BluetoothGattCharacteristic, value: ByteArray) { if (c.uuid == FROMNUM) kick() }
    }
}
