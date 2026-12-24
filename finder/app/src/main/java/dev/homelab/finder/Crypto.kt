package dev.homelab.finder

import java.io.ByteArrayOutputStream
import java.security.SecureRandom
import java.util.zip.GZIPInputStream
import java.util.zip.GZIPOutputStream
import javax.crypto.Cipher
import javax.crypto.Mac
import javax.crypto.spec.GCMParameterSpec
import javax.crypto.spec.SecretKeySpec

/**
 * End-to-end encryption with each server's agent (mirror of agent/secure.py).
 * AES-256-GCM, key = HKDF-SHA256(token). The token itself never leaves the watch.
 */
object Crypto {
    private const val VERSION: Byte = 1
    private val random = SecureRandom()

    fun hmac(key: ByteArray, data: ByteArray): ByteArray =
        Mac.getInstance("HmacSHA256").apply { init(SecretKeySpec(key, "HmacSHA256")) }.doFinal(data)

    private fun hkdf(ikm: ByteArray, salt: ByteArray, info: ByteArray): ByteArray =
        hmac(hmac(salt, ikm), info + byteArrayOf(1))

    private val keys = java.util.concurrent.ConcurrentHashMap<String, ByteArray>()

    /** One key per server token (same derivation as the agent's secure.py). */
    fun key(token: String): ByteArray = keys.getOrPut(token) {
        hkdf(token.toByteArray(), "claude-watch/v1".toByteArray(), "aes-256-gcm".toByteArray())
    }

    fun fingerprint(token: String): String = hex(hmac(key(token), "fingerprint".toByteArray())).take(12)

    fun hex(b: ByteArray) = b.joinToString("") { "%02x".format(it) }

    fun nonce(): ByteArray = ByteArray(12).also(random::nextBytes)

    fun encrypt(key: ByteArray, nonce: ByteArray, plain: ByteArray, aad: ByteArray): ByteArray =
        Cipher.getInstance("AES/GCM/NoPadding").run {
            init(Cipher.ENCRYPT_MODE, SecretKeySpec(key, "AES"), GCMParameterSpec(128, nonce))
            updateAAD(aad)
            doFinal(plain)
        }

    fun decrypt(key: ByteArray, nonce: ByteArray, sealed: ByteArray, aad: ByteArray): ByteArray =
        Cipher.getInstance("AES/GCM/NoPadding").run {
            init(Cipher.DECRYPT_MODE, SecretKeySpec(key, "AES"), GCMParameterSpec(128, nonce))
            updateAAD(aad)
            doFinal(sealed)
        }

    /** Request envelope: version | nonce | AES-GCM(flag | header JSON \n body). */
    fun sealRequest(key: ByteArray, header: String, body: ByteArray): Pair<ByteArray, ByteArray> {
        val data = header.toByteArray() + '\n'.code.toByte() + body
        val plain = if (data.size > 300) byteArrayOf(1) + gzip(data) else byteArrayOf(0) + data
        val n = nonce()
        return n to (byteArrayOf(VERSION) + n + encrypt(key, n, plain, "req".toByteArray()))
    }

    /** Returns (header JSON, body). Throws if the response wasn't made for this request. */
    fun openResponse(key: ByteArray, requestNonce: ByteArray, blob: ByteArray): Pair<String, ByteArray> {
        require(blob.size > 29 && blob[0] == VERSION) { "Bad response from bridge" }
        val plain = decrypt(key, blob.copyOfRange(1, 13), blob.copyOfRange(13, blob.size), "resp".toByteArray() + requestNonce)
        val data = if (plain[0] == 1.toByte()) gunzip(plain.copyOfRange(1, plain.size)) else plain.copyOfRange(1, plain.size)
        val nl = data.indexOf('\n'.code.toByte())
        return String(data, 0, nl) to data.copyOfRange(nl + 1, data.size)
    }

    /** PBKDF2-HMAC-SHA256, one 32-byte block (what the pairing words need). */
    fun pbkdf2(password: String, salt: ByteArray, iterations: Int): ByteArray {
        val mac = Mac.getInstance("HmacSHA256").apply { init(SecretKeySpec(password.toByteArray(), "HmacSHA256")) }
        var u = mac.doFinal(salt + byteArrayOf(0, 0, 0, 1))
        val out = u.copyOf()
        repeat(iterations - 1) {
            u = mac.doFinal(u)
            for (i in out.indices) out[i] = (out[i].toInt() xor u[i].toInt()).toByte()
        }
        return out
    }

    private fun gzip(data: ByteArray): ByteArray =
        ByteArrayOutputStream().also { out -> GZIPOutputStream(out).use { it.write(data) } }.toByteArray()

    private fun gunzip(data: ByteArray): ByteArray = GZIPInputStream(data.inputStream()).use { it.readBytes() }
}
