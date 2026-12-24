package dev.homelab.phone.torrent

import java.io.DataInputStream
import java.io.DataOutputStream
import java.io.File
import java.io.IOException
import java.io.RandomAccessFile
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.InetAddress
import java.net.InetSocketAddress
import java.net.ServerSocket
import java.net.Socket
import java.net.URL
import java.net.URLEncoder
import java.nio.ByteBuffer
import java.security.MessageDigest
import java.util.BitSet
import java.util.Collections
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.ConcurrentLinkedQueue
import java.util.concurrent.atomic.AtomicLong
import java.util.concurrent.locks.ReentrantLock
import kotlin.concurrent.thread
import kotlin.concurrent.withLock
import kotlin.random.Random

/*
 * 2026-12-09 (owner: "add a torrent manager and downloader locally in the app, like uTorrent, for downloading torrents
 * manually and searching for the manga etc. in phone-server mode; make sure it works").
 *
 * A small BitTorrent client in plain Kotlin/JVM (no Android classes, so it is tested on the JVM by TorrentEngineTest,
 * which downloads a multi-file torrent from a second engine on the loopback):
 *   - .torrent files and magnet links (hex or base32 hash); a magnet's info is fetched from peers (BEP 9 + BEP 10);
 *   - HTTP and UDP trackers (BEP 3, BEP 15), compact peer lists;
 *   - peer wire protocol: handshake, bitfield/have, interested/choke, 16 KiB block requests pipelined, SHA-1 check of
 *     every piece, multi-file storage, resume from what is already on disk;
 *   - uploads: other peers are unchoked and served (seeding), incoming connections are accepted on a listen port.
 * Not included (yet): DHT and peer exchange - a magnet needs at least one tracker (the app adds public ones).
 */

// ------------------------------------------------------------------------------------------------ bencode
object Bencode {
    class Dec(private val b: ByteArray) {
        var pos = 0
        var infoStart = -1
        var infoEnd = -1
        private var depth = 0
        /** Nesting is limited: a peer could otherwise overflow the stack, which ends the whole app. */
        fun any(): Any {
            if (++depth > 100) throw IOException("bencode nested too deep")
            return value().also { depth-- }
        }
        private fun value(): Any = when (val c = b[pos].toInt().toChar()) {
            'i' -> { pos++; val e = indexOf('e'); val v = String(b, pos, e - pos).toLong(); pos = e + 1; v }
            'l' -> { pos++; val l = ArrayList<Any>(); while (b[pos].toInt().toChar() != 'e') l += any(); pos++; l }
            'd' -> {
                pos++
                val m = LinkedHashMap<String, Any>()
                while (b[pos].toInt().toChar() != 'e') {
                    val k = String(bytes(), Charsets.UTF_8)
                    val start = pos
                    val v = any()
                    if (k == "info" && infoStart < 0) { infoStart = start; infoEnd = pos }
                    m[k] = v
                }
                pos++; m
            }
            in '0'..'9' -> bytes()
            else -> throw IOException("bad bencode at $pos ('$c')")
        }
        private fun indexOf(ch: Char): Int { var i = pos; while (b[i].toInt().toChar() != ch) i++; return i }
        private fun bytes(): ByteArray {
            val colon = indexOf(':')
            val n = String(b, pos, colon - pos).toInt()
            val out = b.copyOfRange(colon + 1, colon + 1 + n)
            pos = colon + 1 + n
            return out
        }
    }

    fun decode(b: ByteArray): Any = Dec(b).any()

    fun encode(v: Any?): ByteArray {
        val o = java.io.ByteArrayOutputStream()
        fun w(x: Any?) {
            when (x) {
                is Int, is Long -> o.write("i${x}e".toByteArray())
                is ByteArray -> { o.write("${x.size}:".toByteArray()); o.write(x) }
                is String -> w(x.toByteArray(Charsets.UTF_8))
                is List<*> -> { o.write('l'.code); x.forEach { w(it) }; o.write('e'.code) }
                is Map<*, *> -> {
                    o.write('d'.code)
                    x.entries.sortedBy { it.key.toString() }.forEach { (k, v) -> w(k.toString()); w(v) }
                    o.write('e'.code)
                }
                else -> throw IllegalArgumentException("cannot bencode $x")
            }
        }
        w(v)
        return o.toByteArray()
    }
}

private fun Any?.str(): String = when (this) { is ByteArray -> String(this, Charsets.UTF_8); null -> ""; else -> toString() }
private fun Any?.num(): Long = (this as? Long) ?: 0L
@Suppress("UNCHECKED_CAST") private fun Any?.dict(): Map<String, Any> = (this as? Map<String, Any>) ?: emptyMap()
@Suppress("UNCHECKED_CAST") private fun Any?.list(): List<Any> = (this as? List<Any>) ?: emptyList()

fun sha1(b: ByteArray, off: Int = 0, len: Int = b.size): ByteArray =
    MessageDigest.getInstance("SHA-1").apply { update(b, off, len) }.digest()
fun ByteArray.hex(): String = joinToString("") { "%02x".format(it) }
fun hexBytes(s: String): ByteArray = ByteArray(s.length / 2) { s.substring(it * 2, it * 2 + 2).toInt(16).toByte() }

// ------------------------------------------------------------------------------------------------ metadata
data class TFile(val path: List<String>, val length: Long, val offset: Long)

class Meta(val infoHash: ByteArray, val infoBytes: ByteArray, val name: String, val pieceLen: Int,
           val hashes: List<ByteArray>, val files: List<TFile>, val trackers: List<String>) {
    val total: Long = files.sumOf { it.length }
    val pieces: Int get() = hashes.size
    fun pieceSize(i: Int): Int = if (i < pieces - 1) pieceLen else (total - pieceLen.toLong() * (pieces - 1)).toInt()

    companion object {
        fun fromTorrent(bytes: ByteArray): Meta {
            val d = Bencode.Dec(bytes)
            val root = d.any().dict()
            if (d.infoStart < 0) throw IOException("not a .torrent file (no info)")
            val info = bytes.copyOfRange(d.infoStart, d.infoEnd)
            val trackers = LinkedHashSet<String>()
            root["announce"]?.str()?.takeIf { it.isNotBlank() }?.let { trackers += it }
            root["announce-list"].list().forEach { tier -> tier.list().forEach { trackers += it.str() } }
            return fromInfo(info, trackers.toList())
        }

        fun fromInfo(info: ByteArray, trackers: List<String>): Meta {
            val d = Bencode.decode(info).dict()
            val name = d["name"].str()
            val pieceLen = d["piece length"].num().toInt()
            val raw = d["pieces"] as? ByteArray ?: throw IOException("no piece hashes")
            val hashes = (0 until raw.size / 20).map { raw.copyOfRange(it * 20, it * 20 + 20) }
            val files = ArrayList<TFile>()
            var off = 0L
            val list = d["files"].list()
            if (list.isEmpty()) files += TFile(listOf(name), d["length"].num(), 0)
            else list.forEach { f ->
                val m = f.dict()
                val len = m["length"].num()
                files += TFile(listOf(name) + m["path"].list().map { it.str() }, len, off)
                off += len
            }
            return Meta(sha1(info), info, name, pieceLen, hashes, files, trackers)
        }

        /** A .torrent file for [files] under [root] (tests, and "share from this phone"). */
        fun create(root: File, pieceLen: Int = 32 * 1024, trackers: List<String> = emptyList()): ByteArray {
            val all = if (root.isFile) listOf(root) else root.walkTopDown().filter { it.isFile }.sortedBy { it.path }.toList()
            val digest = java.io.ByteArrayOutputStream()
            val buf = ByteArray(pieceLen)
            var fill = 0
            fun flush() { if (fill > 0) { digest.write(sha1(buf, 0, fill)); fill = 0 } }
            all.forEach { f -> f.inputStream().use { inp ->
                while (true) { val n = inp.read(buf, fill, pieceLen - fill); if (n < 0) break; fill += n; if (fill == pieceLen) flush() }
            } }
            flush()
            val info = LinkedHashMap<String, Any>()
            info["name"] = root.name
            info["piece length"] = pieceLen.toLong()
            info["pieces"] = digest.toByteArray()
            if (root.isFile) info["length"] = root.length()
            else info["files"] = all.map { f -> mapOf("length" to f.length(), "path" to f.relativeTo(root).path.split(File.separatorChar)) }
            val t = LinkedHashMap<String, Any>()
            trackers.firstOrNull()?.let { t["announce"] = it }
            t["info"] = info
            return Bencode.encode(t)
        }
    }
}

class Magnet(val hash: ByteArray, val name: String, val trackers: List<String>) {
    companion object {
        fun parse(uri: String): Magnet {
            require(uri.startsWith("magnet:?", ignoreCase = true)) { "Not a magnet link" }
            val params = uri.substringAfter('?').split('&').map {
                java.net.URLDecoder.decode(it.substringBefore('='), "UTF-8") to java.net.URLDecoder.decode(it.substringAfter('=', ""), "UTF-8")
            }
            val xt = params.firstOrNull { it.first == "xt" && it.second.startsWith("urn:btih:", true) }?.second?.substring(9)
                ?: throw IllegalArgumentException("The magnet link has no BitTorrent hash")
            val hash = when (xt.length) {
                40 -> hexBytes(xt.lowercase())
                32 -> base32(xt.uppercase())
                else -> throw IllegalArgumentException("Unknown hash in the magnet link")
            }
            return Magnet(hash, params.firstOrNull { it.first == "dn" }?.second.orEmpty(),
                params.filter { it.first == "tr" }.map { it.second })
        }
        private fun base32(s: String): ByteArray {
            val alpha = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"
            var bits = 0; var value = 0
            val out = java.io.ByteArrayOutputStream()
            for (ch in s) { value = (value shl 5) or alpha.indexOf(ch); bits += 5; if (bits >= 8) { out.write((value shr (bits - 8)) and 0xff); bits -= 8 } }
            return out.toByteArray()
        }
    }
}

// ------------------------------------------------------------------------------------------------ trackers
object Tracker {
    class Reply(val peers: List<InetSocketAddress>, val interval: Int)

    fun announce(url: String, hash: ByteArray, peerId: ByteArray, port: Int, left: Long, down: Long, up: Long,
                 event: String = ""): Reply = when {
        url.startsWith("udp://") -> udp(url, hash, peerId, port, left, down, up, event)
        url.startsWith("http://") || url.startsWith("https://") -> http(url, hash, peerId, port, left, down, up, event)
        else -> throw IOException("unsupported tracker $url")
    }

    private fun enc(b: ByteArray) = b.joinToString("") { x ->
        val c = x.toInt() and 0xff
        if (c.toChar().isLetterOrDigit() && c < 128 || c.toChar() in "-._~") c.toChar().toString() else "%%%02X".format(c)
    }

    private fun http(url: String, hash: ByteArray, peerId: ByteArray, port: Int, left: Long, down: Long, up: Long, event: String): Reply {
        val q = "info_hash=${enc(hash)}&peer_id=${enc(peerId)}&port=$port&uploaded=$up&downloaded=$down&left=$left&compact=1&numwant=80" +
            (if (event.isNotBlank()) "&event=$event" else "")
        val c = URL(url + (if ('?' in url) "&" else "?") + q).openConnection() as java.net.HttpURLConnection
        c.connectTimeout = 10_000; c.readTimeout = 15_000
        c.setRequestProperty("User-Agent", "HomelabTorrent/1.0")
        val body = c.inputStream.use { it.readBytes() }
        val d = Bencode.decode(body).dict()
        d["failure reason"]?.let { throw IOException("tracker: ${it.str()}") }
        val peers = ArrayList<InetSocketAddress>()
        when (val p = d["peers"]) {
            is ByteArray -> for (i in 0 until p.size / 6) {
                val ip = InetAddress.getByAddress(p.copyOfRange(i * 6, i * 6 + 4))
                peers += InetSocketAddress(ip, ((p[i * 6 + 4].toInt() and 0xff) shl 8) or (p[i * 6 + 5].toInt() and 0xff))
            }
            is List<*> -> p.forEach { x -> val m = x.dict(); peers += InetSocketAddress(m["ip"].str(), m["port"].num().toInt()) }
        }
        return Reply(peers, d["interval"].num().toInt().coerceIn(60, 3600))
    }

    private fun udp(url: String, hash: ByteArray, peerId: ByteArray, port: Int, left: Long, down: Long, up: Long, event: String): Reply {
        val u = java.net.URI(url)
        val addr = InetSocketAddress(u.host, if (u.port > 0) u.port else 80)
        DatagramSocket().use { s ->
            s.soTimeout = 8_000
            fun ask(req: ByteArray, min: Int): ByteBuffer {
                s.send(DatagramPacket(req, req.size, addr))
                val buf = ByteArray(4096)
                val pk = DatagramPacket(buf, buf.size)
                s.receive(pk)
                if (pk.length < min) throw IOException("short tracker reply")
                return ByteBuffer.wrap(buf, 0, pk.length)
            }
            val tx1 = Random.nextInt()
            val c = ask(ByteBuffer.allocate(16).putLong(0x41727101980L).putInt(0).putInt(tx1).array(), 16)
            if (c.getInt() != 0 || c.getInt() != tx1) throw IOException("tracker refused to connect")
            val conn = c.getLong()
            val tx2 = Random.nextInt()
            val ev = when (event) { "completed" -> 1; "started" -> 2; "stopped" -> 3; else -> 0 }
            val req = ByteBuffer.allocate(98).putLong(conn).putInt(1).putInt(tx2).put(hash).put(peerId)
                .putLong(down).putLong(left).putLong(up).putInt(ev).putInt(0).putInt(Random.nextInt()).putInt(80)
                .putShort(port.toShort()).array()
            val r = ask(req, 20)
            if (r.getInt() != 1 || r.getInt() != tx2) throw IOException("bad tracker reply")
            val interval = r.getInt(); r.getInt(); r.getInt()
            val peers = ArrayList<InetSocketAddress>()
            while (r.remaining() >= 6) {
                val ip = ByteArray(4).also { r.get(it) }
                peers += InetSocketAddress(InetAddress.getByAddress(ip), r.getShort().toInt() and 0xffff)
            }
            return Reply(peers, interval.coerceIn(60, 3600))
        }
    }
}

// ------------------------------------------------------------------------------------------------ storage
class Storage(val dir: File, val meta: Meta) {
    private val open = HashMap<Int, RandomAccessFile>()
    private var closed = false
    init {   // empty files in a torrent get no data, so they are created up front
        meta.files.forEachIndexed { i, f -> if (f.length == 0L) runCatching { fileOf(i).apply { parentFile?.mkdirs(); if (!exists()) createNewFile() } } }
    }
    private fun raf(i: Int): RandomAccessFile = open.getOrPut(i) {
        if (closed) throw IOException("this torrent was removed")   // a late piece must not bring deleted files back
        val f = fileOf(i); f.parentFile?.mkdirs()
        RandomAccessFile(f, "rw").also { if (it.length() != meta.files[i].length) it.setLength(meta.files[i].length) }
    }
    private fun safe(p: String) = p.replace("/", "_").replace("..", "_")
    fun fileOf(i: Int): File = meta.files[i].path.fold(dir) { d, p -> File(d, safe(p)) }

    /** Delete what this torrent put on the phone, and nothing outside its own folder whatever the torrent is called. */
    fun deleteFiles() {
        close()
        meta.files.indices.forEach { fileOf(it).delete() }
        val top = File(dir, safe(meta.name))
        if (top.canonicalFile != dir.canonicalFile) top.deleteRecursively()
    }

    @Synchronized private fun io(piece: Int, begin: Int, len: Int, out: ByteArray?, write: Boolean) {
        var pos = piece.toLong() * meta.pieceLen + begin
        var done = 0
        for ((i, f) in meta.files.withIndex()) {
            if (done >= len) break
            if (pos >= f.offset + f.length || f.length == 0L) continue
            if (pos < f.offset) break
            val inFile = pos - f.offset
            val n = minOf((f.length - inFile).toInt().coerceAtLeast(0), len - done)
            val r = raf(i)
            r.seek(inFile)
            if (write) r.write(out!!, done, n) else r.readFully(out!!, done, n)
            done += n; pos += n
        }
    }

    fun write(piece: Int, data: ByteArray) = io(piece, 0, data.size, data, true)
    fun read(piece: Int, begin: Int, len: Int): ByteArray = ByteArray(len).also { io(piece, begin, len, it, false) }
    fun verify(piece: Int): Boolean = runCatching {
        sha1(read(piece, 0, meta.pieceSize(piece))).contentEquals(meta.hashes[piece])
    }.getOrDefault(false)

    /** Which pieces are already complete on disk (resume after a restart). */
    fun scan(): BitSet {
        val have = BitSet(meta.pieces)
        if (meta.files.indices.none { fileOf(it).exists() }) return have
        for (p in 0 until meta.pieces) if (verify(p)) have.set(p)
        return have
    }

    @Synchronized fun close() { closed = true; open.values.forEach { runCatching { it.close() } }; open.clear() }
}

// ------------------------------------------------------------------------------------------------ one torrent
class TorrentJob(val hash: ByteArray, var name: String, val saveRoot: File, trackers: List<String>,
                 private val engine: Engine) {
    /** Read by the announce threads while a new list is added. */
    val trackers: MutableList<String> = java.util.concurrent.CopyOnWriteArrayList(trackers)
    @Volatile var meta: Meta? = null
    @Volatile var storage: Storage? = null
    @Volatile var have = BitSet()
    @Volatile var paused = false
    @Volatile var error = ""
    @Volatile var status = "starting"
    val downloaded = AtomicLong()
    val uploaded = AtomicLong()
    val peers: MutableSet<PeerConn> = Collections.newSetFromMap(ConcurrentHashMap())
    private val known = Collections.newSetFromMap(ConcurrentHashMap<InetSocketAddress, Boolean>())
    private val inProgress = ConcurrentHashMap<Int, PeerConn>()
    private val metaPieces = ConcurrentHashMap<Int, ByteArray>()
    @Volatile var metaSize = 0
    private var lastDown = 0L; private var lastUp = 0L; private var lastAt = System.currentTimeMillis()
    @Volatile var rateDown = 0L
    @Volatile var rateUp = 0L

    val hex get() = hash.hex()
    val done: Boolean get() = meta?.let { have.cardinality() == it.pieces } ?: false
    val progress: Float get() = meta?.let { if (it.pieces == 0) 0f else have.cardinality() / it.pieces.toFloat() } ?: 0f
    val haveBytes: Long get() = meta?.let { m ->
        val last = m.pieces - 1   // the only piece that may be shorter
        have.cardinality() * m.pieceLen.toLong() - (if (last >= 0 && have[last]) m.pieceLen - m.pieceSize(last) else 0)
    } ?: 0L
    val left: Long get() = meta?.let { it.total - haveBytes } ?: Long.MAX_VALUE / 2

    /** The files on disk are being checked (minutes for a big torrent): no peers until it is known what is here. */
    @Volatile var checking = false

    fun installMeta(m: Meta) {
        synchronized(this) {
            if (meta != null) return
            name = m.name
            trackers.addAll(m.trackers.filter { it !in trackers })
            val st = Storage(saveRoot, m)
            storage = st
            have = st.scan()
            meta = m   // last: once it is set, peers start fetching whatever `have` says is missing
            status = if (done) "seeding" else "downloading"
        }
        engine.onMeta(this)
    }

    fun addPeers(list: List<InetSocketAddress>) { list.forEach { known += it } }

    /** Called about once a second by the engine: rates, new connections. */
    fun tick() {
        val now = System.currentTimeMillis()
        val dt = (now - lastAt).coerceAtLeast(1)
        rateDown = (downloaded.get() - lastDown) * 1000 / dt; rateUp = (uploaded.get() - lastUp) * 1000 / dt
        lastDown = downloaded.get(); lastUp = uploaded.get(); lastAt = now
        if (paused) { status = "paused"; peers.forEach { it.close() }; return }
        if (checking) return
        status = when { meta == null -> "getting info"; done -> "seeding"; peers.isEmpty() -> "looking for peers"; else -> "downloading" }
        val want = if (done) 8 else 30
        if (peers.size < want) known.filter { a -> peers.none { it.addr == a } }.shuffled().take(want - peers.size).forEach { a ->
            known.remove(a)
            engine.connect(this, a)
        }
    }

    // ---- pieces
    fun pickPiece(peer: PeerConn): Int? {
        val m = meta ?: return null
        val cands = (0 until m.pieces).filter { !have[it] && peer.bits[it] && it !in inProgress.keys }
        val p = cands.randomOrNull() ?: run {
            // endgame: the last pieces may be fetched from two peers at once
            val left = (0 until m.pieces).filter { !have[it] && peer.bits[it] }
            if (left.size <= 4) left.randomOrNull() else null
        } ?: return null
        inProgress[p] = peer
        return p
    }
    fun release(piece: Int, peer: PeerConn) { inProgress.remove(piece, peer) }

    fun pieceDone(piece: Int, data: ByteArray, from: PeerConn): Boolean {
        val m = meta ?: return false
        inProgress.remove(piece)
        if (have[piece]) return true
        if (!sha1(data).contentEquals(m.hashes[piece])) return false
        storage!!.write(piece, data)
        synchronized(this) { have.set(piece) }
        downloaded.addAndGet(data.size.toLong())
        peers.forEach { it.sendHave(piece) }
        if (done) { status = "seeding"; engine.onComplete(this) }
        return true
    }

    // ---- magnet info (BEP 9)
    @Synchronized fun metaPiece(i: Int, data: ByteArray, total: Int) {
        if (meta != null || total !in 1..MAX_META) return
        val count = (total + 16383) / 16384
        if (i !in 0 until count) return
        if (total != metaSize) metaPieces.clear()   // another peer gave another size: the pieces don't fit together
        metaSize = total
        metaPieces[i] = data
        if (metaPieces.size == count) {
            val all = java.io.ByteArrayOutputStream()
            (0 until count).forEach { all.write(metaPieces[it]!!) }
            val info = all.toByteArray()
            if (sha1(info).contentEquals(hash)) installMeta(Meta.fromInfo(info, trackers.toList()))
            else metaPieces.clear()
        }
    }
    fun nextMetaPiece(): Int? {
        if (meta != null || metaSize <= 0) return null
        return (0 until (metaSize + 16383) / 16384).firstOrNull { it !in metaPieces.keys }
    }

    companion object { const val MAX_META = 64 * 1024 * 1024 }   // no real torrent's info comes near this
}

// ------------------------------------------------------------------------------------------------ one peer
class PeerConn(val job: TorrentJob, val addr: InetSocketAddress, private val sock: Socket, private val engine: Engine) {
    private val inp = DataInputStream(sock.getInputStream().buffered(64 * 1024))
    private val out = DataOutputStream(sock.getOutputStream().buffered(64 * 1024))
    @Volatile var bits = BitSet()
    @Volatile private var chokedUs = true
    @Volatile private var interestedInUs = false
    @Volatile private var weChoke = true
    @Volatile private var closed = false
    private var utMeta = 0           // the peer's id for ut_metadata (0 = none)
    private var piece = -1
    private var pieceBuf: ByteArray? = null
    private var received = 0
    private var requested = 0
    private var metaAsked = -1

    companion object {
        const val BLOCK = 16 * 1024; const val PIPELINE = 12
        private const val MAX_PIECES = 1 shl 22   // while the info is unknown: a made-up piece number must not eat the memory
    }

    /** Held while this peer's state or socket is used. Never take another peer's while holding it (see [sendHave]). */
    private val gate = ReentrantLock()
    private fun send(id: Int, payload: ByteArray = ByteArray(0)) = gate.withLock {
        out.writeInt(payload.size + 1); out.writeByte(id); out.write(payload); out.flush()
    }
    private fun ints(vararg v: Int) = ByteBuffer.allocate(4 * v.size).apply { v.forEach { putInt(it) } }.array()

    /** Only queued here, sent by [pump]: it is called by other peers, and two peers telling each other about a finished
     *  piece at the same moment waited for each other forever. */
    fun sendHave(p: Int) { if (!closed) newPieces += p }
    private val newPieces = ConcurrentLinkedQueue<Int>()
    private fun keepAlive() = gate.withLock { out.writeInt(0); out.flush() }
    fun close() { closed = true; runCatching { sock.close() } }

    /** Handshake already exchanged; runs until the connection ends. */
    fun run() {
        try {
            // extension handshake (ut_metadata) and our pieces
            val ext = LinkedHashMap<String, Any>()
            ext["m"] = mapOf("ut_metadata" to 1L)
            job.meta?.let { ext["metadata_size"] = it.infoBytes.size.toLong() }
            send(20, byteArrayOf(0) + Bencode.encode(ext))
            job.meta?.let { m -> if (job.have.cardinality() > 0) send(5, bitfield(job.have, m.pieces)) }
            sock.soTimeout = 120_000
            var lastKeep = System.currentTimeMillis()
            while (!closed && !job.paused) {
                val len = inp.readInt()
                if (len == 0) continue                       // their keep-alive
                if (len < 0 || len > 4 * 1024 * 1024) throw IOException("bad message length $len")
                val id = inp.readUnsignedByte()
                val body = ByteArray(len - 1).also { inp.readFully(it) }
                if (id == 7) RateGate.take(len)               // 2026-12-17: the owner's speed limit (piece data only)
                handle(id, body)
                pump()
                if (System.currentTimeMillis() - lastKeep > 60_000) { keepAlive(); lastKeep = System.currentTimeMillis() }
            }
        } catch (_: Exception) {
        } finally {
            closed = true
            if (piece >= 0) job.release(piece, this)
            job.peers.remove(this)
            runCatching { sock.close() }
        }
    }

    private fun bitfield(have: BitSet, n: Int): ByteArray {
        val b = ByteArray((n + 7) / 8)
        for (i in 0 until n) if (have[i]) b[i / 8] = (b[i / 8].toInt() or (0x80 ushr (i % 8))).toByte()
        return b
    }

    private fun handle(id: Int, b: ByteArray) {
        gate.lock()
        try { handleLocked(id, b) } finally { gate.unlock() }
    }

    private fun handleLocked(id: Int, b: ByteArray) {
        when (id) {
            0 -> {                      // choked: what we asked for will not come - give the piece back
                chokedUs = true
                if (piece >= 0) { job.release(piece, this); piece = -1; pieceBuf = null; received = 0; requested = 0 }
            }
            1 -> chokedUs = false
            2 -> { interestedInUs = true; if (weChoke && engine.mayUnchoke(job)) { weChoke = false; send(1) } }
            3 -> interestedInUs = false
            4 -> { val p = ByteBuffer.wrap(b).int; if (p in 0 until (job.meta?.pieces ?: MAX_PIECES)) bits.set(p) }
            5 -> { val bs = BitSet(); for (i in 0 until b.size * 8) if ((b[i / 8].toInt() and (0x80 ushr (i % 8))) != 0) bs.set(i); bits = bs }
            6 -> if (!weChoke) {       // request: serve it (seeding)
                val bb = ByteBuffer.wrap(b); val p = bb.int; val begin = bb.int; val l = bb.int
                val st = job.storage
                if (st != null && job.have[p] && l in 1..(128 * 1024)) {
                    val data = st.read(p, begin, l)
                    send(7, ints(p, begin) + data)
                    job.uploaded.addAndGet(l.toLong())
                }
            }
            7 -> {                      // a block of our current piece
                val bb = ByteBuffer.wrap(b); val p = bb.int; val begin = bb.int
                val buf = pieceBuf
                if (p == piece && buf != null && begin + b.size - 8 <= buf.size) {
                    System.arraycopy(b, 8, buf, begin, b.size - 8)
                    received += b.size - 8
                    requested--
                    if (received >= buf.size) {
                        val ok = job.pieceDone(p, buf, this)
                        piece = -1; pieceBuf = null; received = 0; requested = 0
                        if (!ok) throw IOException("bad piece $p from $addr")
                    }
                }
            }
            20 -> extended(b)
        }
    }

    private fun extended(b: ByteArray) {
        val ext = b[0].toInt()
        val dec = Bencode.Dec(b.copyOfRange(1, b.size))
        val d = dec.any().dict()
        if (ext == 0) {                 // their handshake
            utMeta = d["m"].dict()["ut_metadata"].num().toInt()
            val size = d["metadata_size"].num().toInt()
            if (job.meta == null && job.metaSize == 0 && size in 1..TorrentJob.MAX_META) job.metaSize = size
        } else if (ext == 1) {          // ut_metadata to us (our id is 1)
            val type = d["msg_type"].num().toInt(); val p = d["piece"].num().toInt()
            when (type) {
                0 -> job.meta?.let { m ->   // they ask us for the info
                    val start = p * 16384
                    if (start < m.infoBytes.size && utMeta > 0) {
                        val chunk = m.infoBytes.copyOfRange(start, minOf(m.infoBytes.size, start + 16384))
                        send(20, byteArrayOf(utMeta.toByte()) + Bencode.encode(mapOf("msg_type" to 1L, "piece" to p.toLong(),
                            "total_size" to m.infoBytes.size.toLong())) + chunk)
                    }
                }
                1 -> { job.metaPiece(p, b.copyOfRange(1 + dec.pos, b.size), d["total_size"].num().toInt()); metaAsked = -1 }
                2 -> metaAsked = -1
            }
        }
    }

    /** Ask for what we need: the magnet's info first, then blocks of one piece at a time. */
    private fun pump() {
        gate.lock()
        try { pumpLocked() } finally { gate.unlock() }
    }

    private fun pumpLocked() {
        while (true) send(4, ints(newPieces.poll() ?: break))
        if (job.meta == null) {
            if (utMeta > 0 && metaAsked < 0) job.nextMetaPiece()?.let { i ->
                metaAsked = i
                send(20, byteArrayOf(utMeta.toByte()) + Bencode.encode(mapOf("msg_type" to 0L, "piece" to i.toLong())))
            }
            return
        }
        val m = job.meta!!
        if (job.done) return
        val wants = (0 until m.pieces).any { !job.have[it] && bits[it] }
        if (wants && !sentInterested) { send(2); sentInterested = true }
        if (chokedUs || !wants) return
        if (piece < 0) {
            val p = job.pickPiece(this) ?: return
            piece = p; pieceBuf = ByteArray(m.pieceSize(p)); received = 0; requested = 0; nextBlock = 0
        }
        val size = pieceBuf!!.size
        while (requested < PIPELINE && nextBlock < size) {
            val l = minOf(BLOCK, size - nextBlock)
            send(6, ints(piece, nextBlock, l))
            nextBlock += l; requested++
        }
    }
    private var sentInterested = false
    private var nextBlock = 0

    /** From the engine's one-second tick, which serves every torrent: skip a peer that is busy (its socket may be stuck). */
    fun kick() { if (!closed && gate.tryLock()) try { runCatching { pump() } } finally { gate.unlock() } }
}

// ------------------------------------------------------------------------------------------------ the engine
/**
 * Owns the listen socket, the torrents and their peers. Callers: [add] (.torrent bytes or a magnet), [pause], [remove].
 * [listener] hears about info found / completion (the app saves its list and notifies).
 */
class Engine(val port: Int = 0, private val bindLocalOnly: Boolean = false) {
    interface Listener { fun changed(job: TorrentJob) {} }
    var listener: Listener? = null
    val peerId: ByteArray = "-HL0100-".toByteArray() + ByteArray(12).also { Random.nextBytes(it) }
    val jobs = ConcurrentHashMap<String, TorrentJob>()
    @Volatile private var running = true
    private val server: ServerSocket = ServerSocket().apply {
        reuseAddress = true
        bind(if (bindLocalOnly) InetSocketAddress(InetAddress.getLoopbackAddress(), port) else InetSocketAddress(port))
    }
    val listenPort: Int get() = server.localPort
    /** Total bytes moved, for the app's data counter. */
    val totalDown = AtomicLong(); val totalUp = AtomicLong()

    init {
        thread(name = "torrent-listen", isDaemon = true) {
            while (running) {
                val s = runCatching { server.accept() }.getOrNull() ?: continue
                thread(name = "torrent-in", isDaemon = true) { incoming(s) }
            }
        }
        thread(name = "torrent-tick", isDaemon = true) {
            var n = 0
            while (running) {
                Thread.sleep(1000); n++
                jobs.values.forEach { j ->
                    runCatching { j.tick() }
                    j.peers.forEach { it.kick() }
                    if (!j.paused && (n % 1800 == 1 || (j.peers.isEmpty() && n % 60 == 1))) announceAll(j)
                }
            }
        }
    }

    /** [checkLater]: come back at once and check the files on disk in the background (restoring a list at app start). */
    fun add(torrent: ByteArray, saveRoot: File, checkLater: Boolean = false): TorrentJob {
        val m = Meta.fromTorrent(torrent)
        jobs[m.infoHash.hex()]?.let { return it }
        val j = TorrentJob(m.infoHash, m.name, saveRoot, m.trackers, this)
        if (!checkLater) {
            jobs[j.hex] = j
            j.installMeta(m)
            announceAll(j)
            return j
        }
        j.checking = true
        jobs[j.hex] = j
        thread(name = "torrent-check", isDaemon = true) {
            try { j.installMeta(m) } finally { j.checking = false }
            if (jobs[j.hex] !== j) { j.storage?.close(); return@thread }   // removed meanwhile
            if (!j.paused) announceAll(j)
        }
        return j
    }

    fun addMagnet(uri: String, saveRoot: File, extraTrackers: List<String> = emptyList()): TorrentJob {
        val mg = Magnet.parse(uri)
        jobs[mg.hash.hex()]?.let { return it }
        val j = TorrentJob(mg.hash, mg.name.ifBlank { mg.hash.hex() }, saveRoot, (mg.trackers + extraTrackers).distinct(), this)
        jobs[j.hex] = j
        announceAll(j)
        return j
    }

    fun pause(hex: String, on: Boolean) { jobs[hex]?.let { it.paused = on; if (!on) announceAll(it) } }
    fun remove(hex: String) { jobs.remove(hex)?.let { j -> j.paused = true; j.peers.forEach { it.close() }; j.storage?.close() } }
    fun close() { running = false; runCatching { server.close() }; jobs.values.forEach { j -> j.peers.forEach { it.close() }; j.storage?.close() } }

    /** Add a peer by address (LAN peers, tests). */
    fun addPeer(hex: String, addr: InetSocketAddress) { jobs[hex]?.addPeers(listOf(addr)) }

    internal fun mayUnchoke(job: TorrentJob) = true
    internal fun onMeta(job: TorrentJob) { listener?.changed(job) }
    internal fun onComplete(job: TorrentJob) {
        listener?.changed(job)
        thread(isDaemon = true) { job.trackers.forEach { t -> runCatching { Tracker.announce(t, job.hash, peerId, listenPort, 0, job.downloaded.get(), job.uploaded.get(), "completed") } } }
    }

    private fun announceAll(j: TorrentJob) {
        j.trackers.toList().forEach { t ->
            thread(name = "torrent-announce", isDaemon = true) {
                runCatching { Tracker.announce(t, j.hash, peerId, listenPort, j.left, j.downloaded.get(), j.uploaded.get(), "started") }
                    .onSuccess { j.addPeers(it.peers) }
                    .onFailure { if (j.peers.isEmpty()) j.error = "tracker: ${it.message}" }
            }
        }
    }

    private fun handshake(hash: ByteArray): ByteArray = ByteBuffer.allocate(68).put(19).put("BitTorrent protocol".toByteArray())
        .put(byteArrayOf(0, 0, 0, 0, 0, 0x10, 0, 0)).put(hash).put(peerId).array()

    internal fun connect(job: TorrentJob, addr: InetSocketAddress) {
        thread(name = "torrent-out", isDaemon = true) {
            val s = Socket()
            try {
                s.connect(addr, 8_000)
                s.soTimeout = 15_000
                val o = s.getOutputStream(); o.write(handshake(job.hash)); o.flush()
                val hs = ByteArray(68); DataInputStream(s.getInputStream()).readFully(hs)
                if (hs[0].toInt() != 19 || !hs.copyOfRange(28, 48).contentEquals(job.hash)) throw IOException("wrong torrent")
                if (hs.copyOfRange(48, 68).contentEquals(peerId)) throw IOException("that is us")
                val p = PeerConn(job, addr, s, this)
                job.peers += p
                p.run()
            } catch (_: Exception) { runCatching { s.close() } }
        }
    }

    private fun incoming(s: Socket) {
        try {
            s.soTimeout = 15_000
            val hs = ByteArray(68); DataInputStream(s.getInputStream()).readFully(hs)
            if (hs[0].toInt() != 19) throw IOException("not BitTorrent")
            val job = jobs[hs.copyOfRange(28, 48).hex()]?.takeIf { !it.checking } ?: throw IOException("unknown torrent")
            val o = s.getOutputStream(); o.write(handshake(job.hash)); o.flush()
            val p = PeerConn(job, InetSocketAddress(s.inetAddress, s.port), s, this)
            job.peers += p
            p.run()
        } catch (_: Exception) { runCatching { s.close() } }
    }
}


/** 2026-12-17 (phone-only pick 1): one download speed limit for every torrent on the phone; 0 = no limit. */
object RateGate {
    @Volatile var limit = 0L   // bytes per second
    private var second = 0L
    private var used = 0L
    fun take(n: Int) {
        val lim = limit
        if (lim <= 0) return
        while (true) {
            val wait: Long
            synchronized(this) {
                val now = System.currentTimeMillis() / 1000
                if (now != second) { second = now; used = 0 }
                if (used + n <= lim || used == 0L) { used += n; return }
                wait = 1000 - System.currentTimeMillis() % 1000
            }
            Thread.sleep(wait.coerceAtLeast(10))
        }
    }
}
