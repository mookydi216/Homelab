package dev.homelab.finder

import org.junit.Assert.assertEquals
import org.junit.Test
import java.io.File

/** Vectors produced by bridge/secure.py: the watch and the bridge must agree byte for byte. */
class CryptoTest {
    private fun unhex(s: String) = s.chunked(2).map { it.toInt(16).toByte() }.toByteArray()

    @Test
    fun keyAndFingerprintMatchBridge() {
        assertEquals("0d6e8552eb2c4fb9441e1b7fc48419901bd4f6face75735afda30aecdf240c50", Crypto.hex(Crypto.key("testtoken")))
        assertEquals("f243acd86e1d", Crypto.fingerprint("testtoken"))
    }

    @Test
    fun opensBridgeResponse() {
        val blob = unhex(
            "01a5b7ada5018929d2a7835cfae023e6a9343ac645b01734c0d038d20e274fbcb43afe66b657911236f3e41e7f0ef14b1b" +
                "5721b28ab66dce4d8a3664776f8a527a81226ade4d13d85c19d8e5ef6afc1b3db15fc8abef7c28074f9dc33333ffebb67c" +
                "1286ec6a25576e6aaa322344be56cc43",
        )
        val (head, body) = Crypto.openResponse(Crypto.key("testtoken"), ByteArray(12) { it.toByte() }, blob)
        assertEquals("{\"s\": 200, \"ct\": \"application/json\"}", head)
        assertEquals("watch", org.json.JSONObject(String(body)).getString("hello"))
    }

    @Test
    fun pbkdf2MatchesPython() {
        assertEquals(
            "1280ffa661754b3f01394b733c84ee7bfc155fec4c23074f9db311a89ad86885",
            Crypto.hex(Crypto.pbkdf2("tiger-lemon-ocean-pilot-zebra", "saltsaltsaltsalt".toByteArray(), 1000)),
        )
    }

    /** Writes a sealed request for the Python side to open (checked by the build script). */
    @Test
    fun sealRequestForBridge() {
        val (nonce, env) = Crypto.sealRequest(Crypto.key("testtoken"), "{\"m\":\"GET\",\"p\":\"/v1/meta\",\"t\":1}", "x".repeat(500).toByteArray())
        File(System.getProperty("java.io.tmpdir"), "cw_request.hex").writeText(Crypto.hex(nonce) + "\n" + Crypto.hex(env))
    }
}
