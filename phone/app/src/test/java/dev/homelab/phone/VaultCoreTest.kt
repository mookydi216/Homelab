package dev.homelab.phone

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.util.Base64
import javax.crypto.Cipher
import javax.crypto.SecretKeyFactory
import javax.crypto.spec.IvParameterSpec
import javax.crypto.spec.PBEKeySpec
import javax.crypto.spec.SecretKeySpec

class VaultCoreTest {
    private fun e(id: String, pw: String = "p", title: String = id, user: String = "u", domain: String = "", otp: String = "", apps: List<String> = emptyList()) =
        VaultEntry(id, title, user, pw, domain, otp, apps = apps)

    @Test fun aLoginIsOnlyOfferedOnItsOwnSite() {
        assertEquals(3, matchScore("github.com", emptyList(), "www.github.com", ""))
        assertEquals(2, matchScore("github.com", emptyList(), "gist.github.com", ""))
        assertEquals(1, matchScore("accounts.google.com", emptyList(), "mail.google.com", ""))
        for (bad in listOf("github.com.evil.com", "evilgithub.com", "github.co", "com", "")) assertEquals(bad, 0, matchScore("github.com", emptyList(), bad, ""))
        assertEquals(0, matchScore("alice.github.io", emptyList(), "bob.github.io", ""))     // two people on one host
        assertEquals(0, matchScore("shop.co.uk", emptyList(), "other.co.uk", ""))
        assertEquals(0, matchScore("", emptyList(), "github.com", ""))
        assertEquals(3, matchScore("192.168.1.5", emptyList(), "192.168.1.5", ""))
        assertEquals(0, matchScore("192.168.1.5", emptyList(), "10.8.1.5", ""))
    }

    @Test fun anAppIsMatchedByItsSigningKey() {
        assertEquals(3, matchScore("", listOf("com.shop|aa"), "", "com.shop|aa"))
        assertEquals(0, matchScore("", listOf("com.shop|aa"), "", "com.shop|bb"))     // a fake app with the same name
        assertEquals(3, matchScore("", listOf("com.shop"), "", "com.shop|aa"))
        assertEquals(0, matchScore("shop.com", emptyList(), "", "com.shop|aa"))
    }

    @Test fun formFields() {
        fun k(hints: List<String> = emptyList(), type: String = "", secret: Boolean = false, email: Boolean = false, words: String = "") = fieldKind(hints, type, secret, email, words)
        assertEquals(FieldKind.USER, k(listOf("username"), "text", words = "login_field login"))                 // GitHub sign-in
        assertEquals(FieldKind.PASSWORD, k(listOf("current-password"), "password", words = "password"))
        assertEquals(FieldKind.CODE, k(listOf("one-time-code"), "text", words = "app_totp app_otp"))              // GitHub 2FA
        assertEquals(FieldKind.CODE, k(type = "text", words = "Verification code"))
        assertEquals(FieldKind.NEW_PASSWORD, k(listOf("new-password"), "password"))
        assertEquals(FieldKind.NEW_PASSWORD, k(type = "password", words = "confirmPassword"))
        assertEquals(FieldKind.PASSWORD, k(secret = true, words = "input"))
        assertEquals(FieldKind.USER, k(email = true)); assertEquals(FieldKind.USER, k(type = "email"))
        assertEquals(FieldKind.OTHER, k(type = "search", words = "search users")); assertEquals(FieldKind.OTHER, k(words = "url_bar"))
        assertEquals(FieldKind.OTHER, k(type = "text", words = "message"))
    }

    @Test fun changesOnTwoDevicesAreBothKept() {
        val base = listOf(e("a"), e("b"), e("c"), e("d"))
        val mine = listOf(e("a", "new-a"), e("b"), e("d", "mine"), e("m"))                    // edited a and d, deleted c, added m
        val theirs = listOf(e("a"), e("b", "new-b"), e("c"), e("d", "theirs"), e("t"))        // edited b and d, added t
        val r = mergeVault(base, mine, theirs).associateBy { it.id }
        assertEquals(setOf("a", "b", "d", "d-2", "m", "t"), r.keys)
        assertEquals("new-a", r["a"]!!.password); assertEquals("new-b", r["b"]!!.password)
        assertEquals("mine", r["d"]!!.password); assertEquals("theirs", r["d-2"]!!.password)
        // deleted here but changed there: kept; nothing known about the start: nothing is lost
        assertEquals(listOf("x"), mergeVault(listOf(e("x")), emptyList(), listOf(e("x", "2"))).map { it.id })
        assertEquals(setOf("p", "q"), mergeVault(emptyList(), listOf(e("p")), listOf(e("q"))).map { it.id }.toSet())
        assertEquals(theirs, mergeVault(theirs, theirs, theirs))
    }

    @Test fun importsTheUsualExports() {
        val google = "name,url,username,password,note\r\nGitHub,https://github.com/login,me,\"a,\"\"b\"\"\nc\",hi\r\nShop,android://x==@com.shop/,me,pw,\r\n"
        val g = importCsv(google, 5)
        assertEquals(listOf("github.com", ""), g.map { it.domain }); assertEquals("a,\"b\"\nc", g[0].password); assertEquals("hi", g[0].note)
        assertEquals(listOf("com.shop"), g[1].apps)
        val bitwarden = "folder,favorite,type,name,notes,fields,reprompt,login_uri,login_username,login_password,login_totp\n,,login,X,,,0,https://x.com,me,pw,JBSWY3DPEHPK3PXP\n,,note,N,text,,0,,,,\n"
        val b = importCsv(bitwarden, 5); assertEquals(1, b.size); assertEquals("JBSWY3DPEHPK3PXP", b[0].totpSecret)
        assertEquals("pw", importCsv("Title,Url,Username,Password,OTPAuth,Favorite,Archived,Tags,Notes\nT,https://t.com,me,pw,,false,false,,\n", 5).single().password)
        assertTrue(importCsv("a,b\n1,2\n", 5).isEmpty()); assertTrue(importCsv("", 5).isEmpty())
        assertEquals(1, onlyNew(g, g + e("z", "other", domain = "z.com")).size)
    }

    @Test fun importsSamsungPass() {
        fun c(s: String) = Base64.getEncoder().encodeToString(s.toByteArray())
        val text = "21\ntrue;false\nnext_table\n_id;origin_url;title;username_value;password_value\n" + listOf("1", "https://www.shop.com/in", "Shop", "me", "s;3cret").joinToString(";") { c(it) } + "\nnext_table\nx;y"
        val salt = ByteArray(20) { it.toByte() }; val iv = ByteArray(16) { 7 }
        val key = SecretKeyFactory.getInstance("PBKDF2WithHmacSHA256").generateSecret(PBEKeySpec("exp".toCharArray(), salt, 70_000, 256)).encoded
        val enc = Cipher.getInstance("AES/CBC/PKCS5Padding").apply { init(Cipher.ENCRYPT_MODE, SecretKeySpec(key, "AES"), IvParameterSpec(iv)) }.doFinal(text.toByteArray())
        val file = Base64.getEncoder().encodeToString(salt + iv + enc)
        val r = importSamsung(file, "exp".toCharArray(), 5).single()
        assertEquals("s;3cret", r.password); assertEquals("shop.com", r.domain)
        assertTrue(runCatching { importSamsung(file, "no".toCharArray(), 5) }.isFailure)
    }

    @Test fun twoFactorLinks() {
        val g = parseOtpAuth("otpauth://totp/GitHub:me?secret=JBSWY3DPEHPK3PXP&issuer=GitHub")!!
        assertEquals("github.com", g.domain); assertEquals("me", g.username)
        assertEquals("94287082", totpCode("GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ", 59, digits = 8))                    // RFC 6238
        fun f(n: Int, b: ByteArray) = byteArrayOf((n shl 3 or 2).toByte(), b.size.toByte()) + b
        val one = f(1, base32Decode("JBSWY3DPEHPK3PXP")) + f(2, "GitHub:me".toByteArray()) + f(3, "GitHub".toByteArray()) + byteArrayOf(0x20, 1, 0x28, 1, 0x30, 2)
        val link = "otpauth-migration://offline?data=" + java.net.URLEncoder.encode(Base64.getEncoder().encodeToString(f(1, one) + byteArrayOf(0x10, 1)), "UTF-8")
        val m = parseOtpMigration(link, 5).single()
        assertEquals("JBSWY3DPEHPK3PXP", m.totpSecret.trimEnd('=')); assertEquals("GitHub", m.title); assertEquals("me", m.username)
        // a code joins the login that is already saved
        val joined = addCodes(listOf(e("1", user = "me", domain = "github.com")), listOf(g)); assertEquals(1, joined.size); assertEquals(g.totpSecret, joined[0].totpSecret); assertEquals("p", joined[0].password)
        assertEquals(2, addCodes(listOf(e("1", domain = "other.com")), listOf(g)).size)
    }

    @Test fun savingALogin() {
        val have = listOf(e("1", "old", "Shop", "me", "shop.com"))
        val (same, w) = saveLogin(have, "shop.com", "", "shop.com", "me", "old", 9); assertNull(same); assertEquals("Already in the vault", w)
        val upd = saveLogin(have, "shop.com", "", "shop.com", "ME", "new", 9).first!!(have); assertEquals(listOf("new"), upd.map { it.password }); assertEquals(9L, upd[0].passwordChanged)
        assertEquals(2, saveLogin(have, "shop.com", "", "shop.com", "other", "x", 9).first!!(have).size)
        val app = saveLogin(have, "", "com.a|k", "A", "me", "x", 9).first!!(have).last(); assertEquals(listOf("com.a|k"), app.apps); assertEquals("A", app.title)
    }

    @Test fun leakCheckSendsOnlyFiveCharacters() {
        val (head, rest) = leakKey("password")
        assertEquals("5BAA6", head); assertEquals(35, rest.length)
        assertEquals(42, leakCount("0000000000000000000000000000000000A:3\r\n$rest:42\r\n", rest)); assertEquals(0, leakCount("ABC:1", rest))
    }

    @Test fun entriesKeepTheirNewFields() {
        val c = VaultEntry("1", "Visa", "Me", "", kind = "card", cardNumber = "4111", cardExpiry = "01/30", cardCode = "123", note = "n", apps = listOf("a|b"))
        assertEquals(listOf(c), jsonArrayToEntries(org.json.JSONArray(entriesToJsonArray(listOf(c)).toString())))
        assertEquals("login", jsonArrayToEntries(org.json.JSONArray("[{\"id\":\"1\",\"title\":\"t\"}]"))[0].kind)     // saved by an older version
    }

    @Test fun recoveryCode() {
        val c = VaultSession.newCode(); assertEquals(24, VaultSession.cleanCode(c).length); assertNotEquals(c, VaultSession.newCode())
        assertEquals(VaultSession.cleanCode(c), VaultSession.cleanCode(c.lowercase().replace("-", " ")))
        assertTrue(c in RecoverySheet.html(c, "today"))
    }

    @Test fun readsAQrCode() {
        val m = com.google.zxing.qrcode.QRCodeWriter().encode("otpauth://totp/GitHub:me?secret=JBSWY3DPEHPK3PXP", com.google.zxing.BarcodeFormat.QR_CODE, 300, 300)
        val px = IntArray(300 * 300) { if (m.get(it % 300, it / 300)) 0xFF000000.toInt() else 0xFFFFFFFF.toInt() }
        assertEquals("otpauth://totp/GitHub:me?secret=JBSWY3DPEHPK3PXP", QrRead.text(300, 300, px))
        assertNull(QrRead.text(300, 300, IntArray(300 * 300) { -1 }))
    }
}
