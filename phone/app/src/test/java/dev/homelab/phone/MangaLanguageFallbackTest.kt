package dev.homelab.phone

import java.io.File
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** Old saved chapters must stay readable, but new downloads are English-only (owner 2026-11-29). */
class MangaLanguageFallbackTest {
    private fun source(name: String): String = listOf(
        File("src/main/java/dev/homelab/phone/$name"),
        File("app/src/main/java/dev/homelab/phone/$name"),
    ).firstOrNull { it.isFile }?.readText()
        ?: error("Could not find $name from ${System.getProperty("user.dir")}")

    @Test
    fun languageLabelsAreReadable() {
        assertEquals("Spanish", mangaLangLabel("es-la"))
        assertEquals("Japanese", mangaLangLabel("JA"))
        assertEquals("Czech", mangaLangLabel("cs"))
        assertEquals("XX", mangaLangLabel("xx"))
    }

    @Test
    fun detailsDoNotOfferANonEnglishDownloadPicker() {
        val details = source("DetailsUi.kt")
        assertFalse("language chips can start a Russian download", details.contains("Repo.mangaLanguage("))
        assertTrue(details.contains("Manga downloads are English only."))
    }

    @Test
    fun settingsSayEnglishOnly() {
        assertTrue(source("MangaUi.kt").contains("Language English only"))
    }
}
