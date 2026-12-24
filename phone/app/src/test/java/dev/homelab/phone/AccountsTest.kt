package dev.homelab.phone

import org.junit.Assert.assertEquals
import org.junit.Test
import java.util.Locale

class AccountsTest {
    private fun inLocale(l: Locale, block: () -> Unit) {
        val old = Locale.getDefault()
        Locale.setDefault(l)
        try { block() } finally { Locale.setDefault(old) }
    }

    @Test
    fun sizes() = inLocale(Locale.US) {
        assertEquals("0 MB", size(0))
        assertEquals("340 MB", size(340L shl 20))
        assertEquals("20 GB", size(20L shl 30))
        assertEquals("1.5 GB", size(3L shl 29))
    }

    @Test
    fun wholeGigabytesHaveNoDecimalInACommaLocale() = inLocale(Locale.forLanguageTag("pt-PT")) {
        assertEquals("2 GB", size(2L shl 30))
        assertEquals("1,5 GB", size(3L shl 29))
    }
}
