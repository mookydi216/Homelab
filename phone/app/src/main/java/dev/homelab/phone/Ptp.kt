package dev.homelab.phone

import java.io.ByteArrayOutputStream
import java.io.Closeable
import java.io.DataInputStream
import java.io.IOException
import java.io.OutputStream
import java.net.InetSocketAddress
import java.net.Socket
import java.nio.ByteBuffer
import java.nio.ByteOrder

/**
 * PTP/IP (the protocol cameras speak over Wi-Fi): a command connection for operations and a second one for events.
 * Used for the Nikon D5500 - its own Wi-Fi network, usually 192.168.1.1 port 15740. Pure Kotlin and testable on a
 * computer; the phone side only has to hand it connected sockets (bound to the camera's Wi-Fi).
 */
class PtpIp(private val open: () -> Socket) : Closeable {
    class Result(val code: Int, val params: IntArray, val data: ByteArray) {
        val ok get() = code == RC_OK
    }

    private lateinit var cmd: Socket
    private var evt: Socket? = null
    private var tid = 0
    var connection = 0
        private set
    var cameraName = ""
        private set

    @Synchronized
    fun connect(friendlyName: String = "Homelab") {
        cmd = open()
        val guid = ByteArray(16) { (it * 7 + 3).toByte() }
        val name = (friendlyName + "\u0000").toByteArray(Charsets.UTF_16LE)
        val req = ByteBuffer.allocate(16 + name.size + 4).order(ByteOrder.LITTLE_ENDIAN).put(guid).put(name).putInt(0x00010000)
        send(cmd.getOutputStream(), T_INIT_CMD_REQ, req.array())
        val (type, body) = readPacket(cmd)
        if (type != T_INIT_CMD_ACK) throw IOException("the camera refused the connection (packet $type)")
        val b = ByteBuffer.wrap(body).order(ByteOrder.LITTLE_ENDIAN)
        connection = b.int
        b.position(b.position() + 16)
        val sb = StringBuilder()
        while (b.remaining() >= 2) { val ch = b.short.toInt(); if (ch == 0) break; sb.append(ch.toChar()) }
        cameraName = sb.toString()
        // the event channel: same camera, second connection, tagged with the connection number
        val e = open()
        send(e.getOutputStream(), T_INIT_EVT_REQ, ByteBuffer.allocate(4).order(ByteOrder.LITTLE_ENDIAN).putInt(connection).array())
        val (et, _) = readPacket(e)
        if (et != T_INIT_EVT_ACK) { e.close(); throw IOException("the camera refused the event connection") }
        evt = e
    }

    /** One operation. `dataOut` is for operations that send data to the camera (rare). */
    @Synchronized
    fun op(code: Int, vararg params: Int, dataOut: ByteArray? = null): Result {
        val id = ++tid
        val out = cmd.getOutputStream()
        val req = ByteBuffer.allocate(4 + 2 + 4 + 4 * params.size).order(ByteOrder.LITTLE_ENDIAN)
            .putInt(if (dataOut != null) 2 else 1).putShort(code.toShort()).putInt(id).also { b -> params.forEach { b.putInt(it) } }
        send(out, T_OP_REQ, req.array())
        if (dataOut != null) {
            send(out, T_START_DATA, ByteBuffer.allocate(12).order(ByteOrder.LITTLE_ENDIAN).putInt(id).putLong(dataOut.size.toLong()).array())
            send(out, T_END_DATA, ByteBuffer.allocate(4 + dataOut.size).order(ByteOrder.LITTLE_ENDIAN).putInt(id).put(dataOut).array())
        }
        val data = ByteArrayOutputStream()
        while (true) {
            val (type, body) = readPacket(cmd)
            when (type) {
                T_START_DATA -> {}
                T_DATA, T_END_DATA -> data.write(body, 4, body.size - 4)
                T_OP_RESP -> {
                    val b = ByteBuffer.wrap(body).order(ByteOrder.LITTLE_ENDIAN)
                    val rc = b.short.toInt() and 0xFFFF
                    b.int
                    val ps = IntArray(b.remaining() / 4) { b.int }
                    return Result(rc, ps, data.toByteArray())
                }
                T_PING -> send(out, T_PONG, ByteArray(0))
                else -> {}
            }
        }
    }

    private fun send(out: OutputStream, type: Int, body: ByteArray) {
        val h = ByteBuffer.allocate(8 + body.size).order(ByteOrder.LITTLE_ENDIAN).putInt(8 + body.size).putInt(type).put(body)
        out.write(h.array())
        out.flush()
    }

    private fun readPacket(s: Socket): Pair<Int, ByteArray> {
        val din = DataInputStream(s.getInputStream())
        val head = ByteArray(8)
        din.readFully(head)
        val b = ByteBuffer.wrap(head).order(ByteOrder.LITTLE_ENDIAN)
        val len = b.int
        val type = b.int
        if (len < 8 || len > 64 * 1024 * 1024) throw IOException("bad packet from the camera")
        val body = ByteArray(len - 8)
        din.readFully(body)
        return type to body
    }

    override fun close() { runCatching { cmd.close() }; runCatching { evt?.close() } }

    companion object {
        const val T_INIT_CMD_REQ = 1; const val T_INIT_CMD_ACK = 2; const val T_INIT_EVT_REQ = 3; const val T_INIT_EVT_ACK = 4
        const val T_OP_REQ = 6; const val T_OP_RESP = 7; const val T_START_DATA = 9; const val T_DATA = 10; const val T_END_DATA = 12
        const val T_PING = 13; const val T_PONG = 14
        const val RC_OK = 0x2001
        // standard PTP operations
        const val OP_OPEN_SESSION = 0x1002; const val OP_GET_OBJECT_HANDLES = 0x1007; const val OP_GET_OBJECT_INFO = 0x1008
        const val OP_GET_OBJECT = 0x1009; const val OP_GET_THUMB = 0x100A; const val OP_INITIATE_CAPTURE = 0x100E
        // Nikon extensions
        const val OP_NIKON_AF_DRIVE = 0x90C1; const val OP_NIKON_START_LV = 0x9201; const val OP_NIKON_END_LV = 0x9202
        const val OP_NIKON_GET_LV = 0x9203; const val OP_NIKON_MF_DRIVE = 0x9204; const val OP_NIKON_CAPTURE_SDRAM = 0x90C0
    }
}

/** What the camera screen needs, on top of PtpIp. */
class NikonCamera(private val link: PtpIp) : Closeable {
    data class Photo(val handle: Int, val name: String, val size: Long, val isJpeg: Boolean)

    fun start(): String {
        link.connect()
        val r = link.op(PtpIp.OP_OPEN_SESSION, 1)
        if (!r.ok && r.code != 0x201E) throw IOException("the camera did not open a session (code 0x" + Integer.toHexString(r.code) + ")")
        return link.cameraName
    }

    fun photos(): List<Photo> {
        val h = link.op(PtpIp.OP_GET_OBJECT_HANDLES, -1, 0, 0)
        if (!h.ok) throw IOException("could not list the pictures (0x" + Integer.toHexString(h.code) + ")")
        val b = ByteBuffer.wrap(h.data).order(ByteOrder.LITTLE_ENDIAN)
        val n = if (b.remaining() >= 4) b.int else 0
        val handles = IntArray(minOf(n, b.remaining() / 4)) { b.int }
        return handles.toList().mapNotNull { handle ->
            val info = link.op(PtpIp.OP_GET_OBJECT_INFO, handle)
            if (!info.ok) null else parseInfo(handle, info.data)
        }.filter { it.size > 0 }.reversed()
    }

    fun thumbnail(handle: Int): ByteArray? = link.op(PtpIp.OP_GET_THUMB, handle).takeIf { it.ok && it.data.size > 100 }?.data
    fun download(handle: Int): ByteArray? = link.op(PtpIp.OP_GET_OBJECT, handle).takeIf { it.ok && it.data.isNotEmpty() }?.data

    fun shutter(): Boolean {
        if (link.op(PtpIp.OP_INITIATE_CAPTURE, 0, 0).ok) return true
        return link.op(PtpIp.OP_NIKON_CAPTURE_SDRAM, -1).ok     // some Nikons only take their own capture operation
    }

    fun liveViewStart(): Boolean = link.op(PtpIp.OP_NIKON_START_LV).let { it.ok || it.code == 0x2019 || it.code == 0xA00B }
    fun liveViewStop() { runCatching { link.op(PtpIp.OP_NIKON_END_LV) } }

    /** One live-view picture (JPEG), or null when the camera is not ready for one yet. */
    fun liveFrame(): ByteArray? {
        val r = link.op(PtpIp.OP_NIKON_GET_LV)
        if (!r.ok) return null
        return jpegIn(r.data)
    }

    fun autofocus(): Boolean = link.op(PtpIp.OP_NIKON_AF_DRIVE).ok
    /** Nudge manual focus: direction 1 = toward near, 2 = toward far; `steps` is the size of the nudge. */
    fun focus(near: Boolean, steps: Int): Boolean = link.op(PtpIp.OP_NIKON_MF_DRIVE, if (near) 1 else 2, steps.coerceIn(1, 32767)).ok

    override fun close() = link.close()

    companion object {
        /** The JPEG inside a live-view reply (it comes after a small header). */
        fun jpegIn(d: ByteArray): ByteArray? {
            for (i in 0 until minOf(d.size - 2, 512)) if (d[i] == 0xFF.toByte() && d[i + 1] == 0xD8.toByte()) return d.copyOfRange(i, d.size)
            return null
        }

        fun parseInfo(handle: Int, d: ByteArray): Photo? = runCatching {
            val b = ByteBuffer.wrap(d).order(ByteOrder.LITTLE_ENDIAN)
            b.int                                   // storage id
            val format = b.short.toInt() and 0xFFFF
            b.short                                 // protection
            val size = b.int.toLong() and 0xFFFFFFFFL
            b.position(b.position() + 2 + 4 + 4 + 4 + 4 + 4 + 4 + 4 + 2 + 4 + 4)   // thumb + image + parent + association + sequence
            val chars = b.get().toInt() and 0xFF
            val name = StringBuilder()
            for (i in 0 until chars) { val ch = b.short.toInt(); if (ch != 0) name.append(ch.toChar()) }
            val n = name.toString().ifBlank { "IMG_$handle" }
            if (format == 0x3001) null else Photo(handle, n, size, format == 0x3801 || n.lowercase().endsWith(".jpg"))
        }.getOrNull()
    }
}
