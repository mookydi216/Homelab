package dev.homelab.phone

import org.junit.After
import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment

/** 2026-12-20: texts put together from pieces are translated; a book title is not. */
@RunWith(RobolectricTestRunner::class)
class LangPiecesTest {
    @After fun off() = Lang.useForTest(null)
    private fun table() = Lang.useForTest("""{"Server":"Servidor","Security":"Segurança","paused":"em pausa","{0} chapters":"{0} capítulos","{0} in {1}":"{0} em {1}","Keep {0}":"Guardar {0}","First line":"Primeira linha","{0} of {1} chapters":"{0} de {1} capítulos"}""")

    @Test fun placesAndPieces() { table()
        assertEquals("Servidor › Segurança", Lang.tr("Server › Security"))
        assertEquals("SERVIDOR › SEGURANÇA", Lang.tr("SERVER › SECURITY"))
        assertEquals("3 capítulos · em pausa", Lang.tr("3 chapters · paused"))
        assertEquals("Primeira linha\n2 capítulos", Lang.tr("First line\n2 chapters"))
        assertEquals("3 de 9 capítulos", Lang.tr("3 of 9 chapters")) }

    @Test fun titlesStayAsTheyAre() { table()
        assertEquals("A Girl in Paris", Lang.tr("A Girl in Paris"))
        assertEquals("4 em 2", Lang.tr("4 in 2"))
        assertEquals("Guardar Frieren", Lang.tr("Keep Frieren")) }

    @Test fun everyLanguageFileWorks() {
        val ctx = RuntimeEnvironment.getApplication()
        for ((code, _) in Lang.available(ctx)) { Lang.useForTest(ctx.assets.open("lang/$code.json").use { it.readBytes().toString(Charsets.UTF_8) })
            for (g in Menu.ALL) assertNotEquals("$code ${g.sub}", g.sub, Lang.tr(g.sub)) }
    }
}
