package dev.homelab.phone

import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner

/** 3.89: languages, tags, aliases, version warning, seek pictures, missing chapters, colours. */
@RunWith(RobolectricTestRunner::class)
class Batch389Test {
    private val ctx = org.robolectric.RuntimeEnvironment.getApplication()

    @Test fun languages() {
        Lang.useForTest("""{"_name":"X","Home":"Início","Delete":"Apagar","Play":"Ver","Version {0}":"Versão {0}","up {0} · {1} to check":"há {0} · {1} para ver","Saved":"Guardado"}""")
        assertEquals("Início", Lang.tr("Home")); assertEquals("Apagar…", Lang.tr("Delete…")); assertEquals("▶  Ver", Lang.tr("▶  Play")); assertEquals("INÍCIO", Lang.tr("HOME"))
        assertEquals("Versão 3.89", Lang.tr("Version 3.89")); assertEquals("há 5h · 2 para ver", Lang.tr("up 5h · 2 to check")); assertEquals("Homer", Lang.tr("Homer")); assertEquals("Guardado: ", Lang.tr("Saved: "))
        Lang.useForTest(null); assertEquals("Home", Lang.tr("Home"))
        val have = Lang.available(ctx); assertTrue(have.map { it.first }.containsAll(listOf("pt", "es", "fr", "de"))); assertEquals("Português", have.first { it.first == "pt" }.second)
        for ((code, _) in have) { Lang.set(ctx, code); assertNotEquals(code, "Settings", Lang.tr("Settings")) }
        Lang.set(ctx, "en"); assertEquals("Settings", Lang.tr("Settings")); Lang.set(ctx, "")
    }

    @Test fun onlyOurTags() {
        val t = NfcTags.newToken(); assertEquals(32, t.length); assertEquals(t, NfcTags.tokenOf("homelab://tag/$t"))
        for (bad in listOf(null, "homelab://tag/abc", "https://x/tag/$t", "homelab://run/$t", "homelab://tag/$t/x")) assertNull(NfcTags.tokenOf(bad))
        assertNull("a link is not a tag", NfcTags.token(android.content.Intent(android.content.Intent.ACTION_VIEW, android.net.Uri.parse("homelab://tag/$t"))))
        NfcTags.save(ctx, NfcTags.Entry(t, "Lights", "s", "act:x", "Home")); assertEquals("act:x", NfcTags.all(ctx).single().key); NfcTags.remove(ctx, t); assertTrue(NfcTags.all(ctx).isEmpty())
    }

    @Test fun aliases() {
        assertEquals("me+github-abcd@gmail.com", makeAlias("Me@gmail.com", "https://www.github.com/login", "abcd")); assertEquals("me+google-abcd@gmail.com", makeAlias("me+x@gmail.com", "accounts.google.com", "abcd"))
        assertEquals("shop-abcd@my.net", makeAlias("@my.net", "shop.co.uk", "abcd")); assertNull(makeAlias("me", "a.com")); assertNull(makeAlias("me@x.com", ""))
        assertNotEquals(makeAlias("@my.net", "a1.com"), makeAlias("@my.net", "a1.com"))
    }

    @Test fun versionWarning() {
        Overview.appCode = 181
        fun ids(s: String) = Overview.parse(JSONObject(s)).alerts.map { it.id }
        assertEquals(listOf("ver:server:181"), ids("""{"n":"x","ver":"2.4.40"}""")); assertEquals(emptyList<String>(), ids("""{"n":"x","ver":"2.5","api":1,"app_min":181}""")); assertEquals(listOf("ver:app:190"), ids("""{"n":"x","ver":"2.5","api":1,"app_min":190}"""))
        assertEquals(emptyList<String>(), ids("""{"n":"x"}""")); Overview.appCode = 0
    }

    @Test fun picturesAndChapters() {
        assertEquals(0 to 0, SeekSheet.cell(3.0, 10.0, 25, 10)); assertEquals(4 to 2, SeekSheet.cell(249.0, 10.0, 25, 10)); assertEquals(4 to 2, SeekSheet.cell(9999.0, 10.0, 25, 10))
        assertEquals(listOf("a" to "3-5, 7, 8.5", "b" to "6"), missingGroups(listOf("4" to "a", "3" to "a", "5" to "a", "7" to "a", "8.5" to "a", "6" to "b")))
    }

    @Test fun highContrastIsReadable() {
        fun lum(c: androidx.compose.ui.graphics.Color): Double {
            fun f(v: Float): Double { return if (v <= 0.03928f) v / 12.92 else Math.pow((v + 0.055) / 1.055, 2.4) }
            return 0.2126 * f(c.red) + 0.7152 * f(c.green) + 0.0722 * f(c.blue)
        }
        fun ratio(a: androidx.compose.ui.graphics.Color, b: androidx.compose.ui.graphics.Color): Double { val x = lum(a); val y = lum(b); return (maxOf(x, y) + 0.05) / (minOf(x, y) + 0.05) }
        ThemeState.set(ctx, AppTheme.CONTRAST)
        for (m in listOf(ThemeMode.DARK, ThemeMode.LIGHT)) for (safe in listOf(false, true)) {
            ThemeState.setMode(ctx, m); ThemeState.setSafe(ctx, safe); val p = ThemeState.palette
            for ((n, c) in listOf("text" to p.text, "mute" to p.mute, "acc" to p.acc, "acc2" to p.acc2, "good" to p.good, "warn" to p.warn, "bad" to p.bad)) assertTrue("$m $n ${ratio(c, p.surf)}", ratio(c, p.surf) >= if (safe) 5.5 else 7.0)
        }
        ThemeState.setSafe(ctx, false); ThemeState.set(ctx, AppTheme.ORBIT); ThemeState.setMode(ctx, ThemeMode.SYSTEM)
    }
}
