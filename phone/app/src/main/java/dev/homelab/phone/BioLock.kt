package dev.homelab.phone

import android.content.Context
import android.hardware.biometrics.BiometricPrompt
import android.os.Build
import android.os.CancellationSignal
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/**
 * 2026-12-07 (owner): "make the locked files able to use fingerprint instead of password".
 * The Locked files password is kept on this phone only, encrypted with an Android Keystore key that can only be used
 * right after a fingerprint / face check (per use, never exported). The server still only ever sees the password
 * through the app's encrypted channel, exactly as when it is typed. Android's own BiometricPrompt (API 28+), so no
 * extra library. A new fingerprint enrolled on the phone invalidates the key; the password is then asked once more.
 */
internal object BioLock {
    private const val KEY = "homelab_locked_files_bio"
    private const val CHANGED = "Fingerprints on this phone changed - type the password once to turn the fingerprint back on."
    private fun sp(ctx: Context) = ctx.getSharedPreferences("bio_lock", Context.MODE_PRIVATE)
    private fun pref(server: String, slot: String = "") = "pw_" + server.hashCode() + slot   // slot "" = Locked files, "vault" = password vault / 2FA

    fun supported(ctx: Context): Boolean = Build.VERSION.SDK_INT >= Build.VERSION_CODES.P &&
        runCatching {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                ctx.getSystemService(android.hardware.biometrics.BiometricManager::class.java)
                    ?.canAuthenticate() == android.hardware.biometrics.BiometricManager.BIOMETRIC_SUCCESS
            } else ctx.packageManager.hasSystemFeature(android.content.pm.PackageManager.FEATURE_FINGERPRINT)
        }.getOrDefault(false)

    fun enabled(ctx: Context, server: String, slot: String = "") = sp(ctx).contains(pref(server, slot))

    fun forget(ctx: Context, server: String, slot: String = "") { sp(ctx).edit().remove(pref(server, slot)).apply() }

    private fun key(): SecretKey {
        val ks = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        (ks.getKey(KEY, null) as? SecretKey)?.let { return it }
        val spec = KeyGenParameterSpec.Builder(KEY, KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
            .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
            .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
            .setUserAuthenticationRequired(true)
            .apply { if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.N) setInvalidatedByBiometricEnrollment(true) }
            .build()
        return KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore").apply { init(spec) }.generateKey()
    }

    private fun dropKey() = runCatching { KeyStore.getInstance("AndroidKeyStore").apply { load(null) }.deleteEntry(KEY) }

    private fun prompt(ctx: Context, title: String, cipher: Cipher, onOk: (Cipher) -> Unit, onFail: (String) -> Unit) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.P) { onFail("Fingerprint needs Android 9 or newer"); return }
        val exec = ctx.mainExecutor
        val p = BiometricPrompt.Builder(ctx).setTitle(title).setSubtitle("Homelab")
            .setNegativeButton("Use password", exec) { _, _ -> onFail("") }
            .build()
        p.authenticate(BiometricPrompt.CryptoObject(cipher), CancellationSignal(), exec, object : BiometricPrompt.AuthenticationCallback() {
            override fun onAuthenticationSucceeded(result: BiometricPrompt.AuthenticationResult) {
                result.cryptoObject?.cipher?.let(onOk) ?: onFail("The fingerprint check gave no key")
            }
            override fun onAuthenticationError(code: Int, msg: CharSequence) {
                onFail(if (code == BiometricPrompt.BIOMETRIC_ERROR_USER_CANCELED || code == BiometricPrompt.BIOMETRIC_ERROR_CANCELED) "" else msg.toString())
            }
        })
    }

    /** After a password unlock: keep the password behind the fingerprint for next time. */
    fun enroll(ctx: Context, server: String, password: String, slot: String = "", done: (String?) -> Unit) {
        val cipher = runCatching { Cipher.getInstance("AES/GCM/NoPadding").apply { init(Cipher.ENCRYPT_MODE, key()) } }
            .getOrElse { dropKey(); done("Fingerprint isn't available: ${it.message}"); return }
        prompt(ctx, if (slot == "vault") "Use your fingerprint for the vault and 2FA codes" else "Use your fingerprint for Locked files", cipher, { c ->
            val ct = runCatching { c.doFinal(password.toByteArray()) }.getOrElse { dropKey(); done("Fingerprint isn't available: ${it.message}"); return@prompt }
            sp(ctx).edit().putString(pref(server, slot), Base64.encodeToString(c.iv, Base64.NO_WRAP) + ":" +
                Base64.encodeToString(ct, Base64.NO_WRAP)).apply()
            done(null)
        }, { e -> done(e.ifBlank { null }) })
    }

    /** Fingerprint -> the saved password (then the normal unlock call runs with it). */
    fun unlock(ctx: Context, server: String, slot: String = "", done: (password: String?, error: String?) -> Unit) {
        val saved = sp(ctx).getString(pref(server, slot), null) ?: return done(null, "No fingerprint set up yet")
        val (iv, ct) = saved.split(":").let { Base64.decode(it[0], Base64.NO_WRAP) to Base64.decode(it[1], Base64.NO_WRAP) }
        val cipher = runCatching { Cipher.getInstance("AES/GCM/NoPadding").apply { init(Cipher.DECRYPT_MODE, key(), GCMParameterSpec(128, iv)) } }
            .getOrElse {
                // a new fingerprint was added on the phone: the old key is gone on purpose
                forget(ctx, server, slot); dropKey()
                return done(null, CHANGED)
            }
        prompt(ctx, if (slot == "vault") "Unlock your vault" else "Unlock Locked files", cipher, { c ->
            // All slots share one key: once it was renewed for another slot, this one's text can't be opened any more.
            val password = runCatching { String(c.doFinal(ct)) }.getOrNull()
            if (password == null) forget(ctx, server, slot)
            done(password, if (password == null) CHANGED else null)
        }, { e -> done(null, e.ifBlank { null }) })
    }
}
