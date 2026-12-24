package dev.homelab.phone

import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/**
 * Secrets at rest (server tokens, the SSH private key) sealed with AES-256-GCM under a key that is
 * made inside the Android Keystore and never leaves it, so a copy of the app's files is not enough to
 * read them. Values an older version saved in the clear are opened as they are and sealed on the next
 * save (see [Prefs.servers] and [SshKey]).
 */
object SecureStore {
    private const val ALIAS = "homelab-secrets"
    private const val PREFIX = "ks1:"

    @Volatile private var cached: SecretKey? = null

    /** One at a time: two threads on the very first use would each make a key, and the first one's data could never be opened. */
    @Synchronized
    private fun key(): SecretKey = cached ?: loadKey().also { cached = it }

    private fun loadKey(): SecretKey {
        val ks = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        (ks.getKey(ALIAS, null) as? SecretKey)?.let { return it }
        val gen = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore")
        gen.init(
            KeyGenParameterSpec.Builder(ALIAS, KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .setKeySize(256)
                .build(),
        )
        return gen.generateKey()
    }

    fun isSealed(stored: String): Boolean = stored.startsWith(PREFIX)

    fun seal(plain: String): String {
        val c = Cipher.getInstance("AES/GCM/NoPadding").apply { init(Cipher.ENCRYPT_MODE, key()) }
        val out = c.iv + c.doFinal(plain.toByteArray())
        return PREFIX + Base64.encodeToString(out, Base64.NO_WRAP)
    }

    /** The plain text; an unsealed (older) value comes back unchanged. */
    fun open(stored: String): String {
        if (!isSealed(stored)) return stored
        val raw = Base64.decode(stored.removePrefix(PREFIX), Base64.NO_WRAP)
        val c = Cipher.getInstance("AES/GCM/NoPadding")
        c.init(Cipher.DECRYPT_MODE, key(), GCMParameterSpec(128, raw, 0, 12))
        return String(c.doFinal(raw, 12, raw.size - 12))
    }
}
