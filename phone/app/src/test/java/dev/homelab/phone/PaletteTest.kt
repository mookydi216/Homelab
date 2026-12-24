package dev.homelab.phone

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class PaletteTest {
    @Test fun actionsAreFoundByWords() {
        assertEquals("Pause all downloads", matchPaletteActions("pause downloads").first().label)
        assertTrue(matchPaletteActions("wake pc").any { it.label == "Wake the gaming PC" })
        assertTrue(matchPaletteActions("qbittorrent").size >= 2)
        assertTrue(matchPaletteActions("zzz").isEmpty() && matchPaletteActions("").isEmpty())
    }

    @Test fun questionsGoToTheAssistant() {
        assertTrue(looksLikeQuestion("what did I watch yesterday"))
        assertTrue(looksLikeQuestion("is the server ok?"))
        assertTrue(looksLikeQuestion("remind me to buy flux when I'm out"))
        assertFalse(looksLikeQuestion("qbittorrent"))
        assertFalse(looksLikeQuestion("pause downloads"))
    }
}
