package dev.homelab.phone

import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.DataInputStream
import java.io.OutputStream
import java.net.ServerSocket
import java.net.Socket
import java.nio.ByteBuffer
import java.nio.ByteOrder

/** A pretend camera that speaks PTP/IP, to check the app's framing and the Nikon calls without the real D5500. */
private class FakeCamera : AutoCloseable {
    val server = ServerSocket(0)
    val ops = ArrayList<Int>()
    private val jpeg = byteArrayOf(0xFF.toByte(), 0xD8.toByte(), 1, 2, 3, 0xFF.toByte(), 0xD9.toByte())
    private val t = Thread {
        runCatching {
            val cmd = server.accept(); handshake(cmd, true)
            val evt = server.accept(); handshake(evt, false)
            serve(cmd)
        }
    }.apply { isDaemon = true; start() }
    val port get() = server.localPort

    private fun pkt(out: OutputStream, type: Int, body: ByteArray) {
        out.write(ByteBuffer.allocate(8 + body.size).order(ByteOrder.LITTLE_ENDIAN).putInt(8 + body.size).putInt(type).put(body).array()); out.flush()
    }
    private fun read(s: Socket): Pair<Int, ByteArray> {
        val d = DataInputStream(s.getInputStream()); val h = ByteArray(8); d.readFully(h)
        val b = ByteBuffer.wrap(h).order(ByteOrder.LITTLE_ENDIAN); val len = b.int; val type = b.int
        return type to ByteArray(len - 8).also { d.readFully(it) }
    }
    private fun handshake(s: Socket, command: Boolean) {
        val (type, _) = read(s)
        if (command) {
            assertEquals(PtpIp.T_INIT_CMD_REQ, type)
            val name = "D5500\u0000".toByteArray(Charsets.UTF_16LE)
            pkt(s.getOutputStream(), PtpIp.T_INIT_CMD_ACK, ByteBuffer.allocate(4 + 16 + name.size + 4).order(ByteOrder.LITTLE_ENDIAN).putInt(7).put(ByteArray(16)).put(name).putInt(0x10000).array())
        } else {
            assertEquals(PtpIp.T_INIT_EVT_REQ, type)
            pkt(s.getOutputStream(), PtpIp.T_INIT_EVT_ACK, ByteArray(0))
        }
    }
    private fun resp(out: OutputStream, tid: Int, code: Int) =
        pkt(out, PtpIp.T_OP_RESP, ByteBuffer.allocate(6).order(ByteOrder.LITTLE_ENDIAN).putShort(code.toShort()).putInt(tid).array())
    private fun data(out: OutputStream, tid: Int, payload: ByteArray) {
        pkt(out, PtpIp.T_START_DATA, ByteBuffer.allocate(12).order(ByteOrder.LITTLE_ENDIAN).putInt(tid).putLong(payload.size.toLong()).array())
        val half = payload.size / 2   // two data packets, to prove the client joins them
        pkt(out, PtpIp.T_DATA, ByteBuffer.allocate(4 + half).order(ByteOrder.LITTLE_ENDIAN).putInt(tid).put(payload, 0, half).array())
        pkt(out, PtpIp.T_END_DATA, ByteBuffer.allocate(4 + payload.size - half).order(ByteOrder.LITTLE_ENDIAN).putInt(tid).put(payload, half, payload.size - half).array())
    }
    private fun ptpString(s: String): ByteArray = (s + "\u0000").toByteArray(Charsets.UTF_16LE).let { byteArrayOf((s.length + 1).toByte()) + it }
    private fun serve(s: Socket) {
        val out = s.getOutputStream()
        while (true) {
            val (type, body) = read(s)
            if (type != PtpIp.T_OP_REQ) continue
            val b = ByteBuffer.wrap(body).order(ByteOrder.LITTLE_ENDIAN); b.int
            val op = b.short.toInt() and 0xFFFF; val tid = b.int
            ops += op
            when (op) {
                PtpIp.OP_GET_OBJECT_HANDLES -> { data(out, tid, ByteBuffer.allocate(12).order(ByteOrder.LITTLE_ENDIAN).putInt(2).putInt(0x101).putInt(0x102).array()); resp(out, tid, 0x2001) }
                PtpIp.OP_GET_OBJECT_INFO -> {
                    val h = b.int
                    val info = ByteBuffer.allocate(200).order(ByteOrder.LITTLE_ENDIAN)
                    info.putInt(0x10001).putShort(0x3801).putShort(0).putInt(1234).putShort(0x3808).putInt(10).putInt(160).putInt(120)
                        .putInt(6000).putInt(4000).putInt(24).putInt(0).putShort(0).putInt(0).putInt(h).put(ptpString("DSC_%04d.JPG".format(h)))
                    data(out, tid, info.array().copyOf(info.position())); resp(out, tid, 0x2001)
                }
                PtpIp.OP_GET_THUMB -> { data(out, tid, byteArrayOf(0xFF.toByte(), 0xD8.toByte()) + ByteArray(200)); resp(out, tid, 0x2001) }
                PtpIp.OP_NIKON_GET_LV -> { data(out, tid, ByteArray(64) + jpeg); resp(out, tid, 0x2001) }
                PtpIp.OP_INITIATE_CAPTURE -> resp(out, tid, 0x2001)
                else -> resp(out, tid, 0x2001)
            }
        }
    }
    override fun close() = server.close()
}

class PtpTest {
    private fun camera(f: FakeCamera) = NikonCamera(PtpIp { Socket("127.0.0.1", f.port) })

    @Test fun connectsAndOpensASession() {
        FakeCamera().use { f -> camera(f).use { c ->
            assertEquals("D5500", c.start())
            assertTrue(f.ops.contains(PtpIp.OP_OPEN_SESSION))
        } }
    }

    @Test fun listsPicturesNewestFirstWithNames() {
        FakeCamera().use { f -> camera(f).use { c ->
            c.start()
            val p = c.photos()
            assertEquals(2, p.size)
            assertEquals(0x102, p[0].handle)
            assertEquals("DSC_0258.JPG", p[0].name)
            assertEquals(1234L, p[0].size)
            assertTrue(p[0].isJpeg)
        } }
    }

    @Test fun joinsDataPacketsAndFindsTheLiveViewPicture() {
        FakeCamera().use { f -> camera(f).use { c ->
            c.start()
            val jpg = c.liveFrame()
            assertNotNull(jpg)
            assertArrayEquals(byteArrayOf(0xFF.toByte(), 0xD8.toByte(), 1, 2, 3, 0xFF.toByte(), 0xD9.toByte()), jpg)
            assertNotNull(c.thumbnail(0x101))
        } }
    }

    @Test fun shutterAndFocusUseTheRightOperations() {
        FakeCamera().use { f -> camera(f).use { c ->
            c.start()
            assertTrue(c.shutter()); assertTrue(c.autofocus()); assertTrue(c.focus(true, 4))
            assertTrue(f.ops.containsAll(listOf(PtpIp.OP_INITIATE_CAPTURE, PtpIp.OP_NIKON_AF_DRIVE, PtpIp.OP_NIKON_MF_DRIVE)))
        } }
    }
}
