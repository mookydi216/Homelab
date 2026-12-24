package dev.homelab.phone

import java.io.DataInputStream
import java.io.DataOutputStream
import java.io.IOException
import java.net.InetSocketAddress
import java.net.Socket
import java.util.concurrent.locks.ReentrantLock

/**
 * LAN fast-sync: the same sealed requests as `POST /x`, over one long-lived TCP connection to the server on the
 * home Wi-Fi (server: `lansock.py`, off unless `[lansock] enabled = true`). Frames both ways: 4-byte length +
 * payload. First frame sent = the one-time ticket; later frames = a sealed request, answered by 2 bytes of HTTP
 * status + the answer body. One request at a time: if the connection is busy the caller uses plain HTTP instead.
 */
class LanSock(host: String, port: Int, ticket: String) {
    private val sock = Socket()
    private val inp: DataInputStream
    private val out: DataOutputStream
    private val lock = ReentrantLock()

    init {
        try {
            sock.connect(InetSocketAddress(host, port), 1_500)
            sock.tcpNoDelay = true
            sock.soTimeout = 3_000
            inp = DataInputStream(sock.getInputStream().buffered())
            out = DataOutputStream(sock.getOutputStream().buffered())
            write(ticket.toByteArray())
            if (String(read()) != "ok") throw IOException("the server refused the Wi-Fi socket")
        } catch (e: IOException) {
            close()
            throw e
        }
    }

    val alive: Boolean get() = !sock.isClosed && sock.isConnected

    private fun write(data: ByteArray) {
        out.writeInt(data.size)
        out.write(data)
        out.flush()
    }

    private fun read(): ByteArray {
        val n = inp.readInt()
        if (n < 0 || n > MAX_FRAME) throw IOException("bad frame")
        return ByteArray(n).also { inp.readFully(it) }
    }

    /** (HTTP status, answer body), or null when another call is using the connection. */
    fun request(envelope: ByteArray, timeoutMs: Int): Pair<Int, ByteArray>? {
        if (!lock.tryLock()) return null
        try {
            sock.soTimeout = timeoutMs
            write(envelope)
            val f = read()
            if (f.size < 2) throw IOException("bad frame")
            return (((f[0].toInt() and 0xff) shl 8) or (f[1].toInt() and 0xff)) to f.copyOfRange(2, f.size)
        } catch (e: IOException) {
            close()
            throw e
        } finally {
            lock.unlock()
        }
    }

    fun close() {
        runCatching { sock.close() }
    }

    companion object {
        private const val MAX_FRAME = 96 * 1024 * 1024
    }
}
