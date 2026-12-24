package dev.homelab.phone

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class FuzzyTest {
    @Test fun typos() {
        assertTrue(Fuzzy.matches("morti", "Rick and Morty"))
        assertTrue(Fuzzy.matches("rick and morti", "Rick and Morty"))
        assertTrue(Fuzzy.matches("chlidren of time", "Children of Time -- Adrian Tchaikovsky"))
        assertTrue(Fuzzy.matches("spiderman", "Spider-Man: Homecoming"))
        assertTrue(Fuzzy.matches("bobiverse", "bobyverse"))
        assertTrue(Fuzzy.matches("qbitorent", "qBittorrent"))
        assertTrue(Fuzzy.matches("pokemon", "Pokémon"))
        assertTrue(Fuzzy.matches("dar", "Dark Matter"))          // typing the start of a word
        assertTrue(Fuzzy.matches("", "anything"))
    }
    @Test fun noFalseHits() {
        assertFalse(Fuzzy.matches("cat", "Dark Matter"))
        assertFalse(Fuzzy.matches("zelda", "Children of Time"))
        assertFalse(Fuzzy.matches("dune", "Delta-V"))
    }

    /** The quick ASCII path must give exactly what the expressions give. */
    @Test fun plainTextMatchesTheSlowWay() {
        val slow = { t: String -> t.lowercase().replace(Regex("[^\\p{L}\\p{N}]+"), " ").trim() }
        val all = (0..127).map { it.toChar() }.joinToString("")
        listOf("", " ", "--", "Spider-Man: Homecoming", "  A__b  C ", "S01E02 [1080p]", "x", "-x-", all, all.reversed())
            .forEach { assertEquals(slow(it), Fuzzy.norm(it)) }
        assertEquals("pokemon 2", Fuzzy.norm("Pokémon #2"))
    }
    @Test fun scores() {
        assertEquals(2, Fuzzy.score("dark mat", "Dark Matter"))
        assertEquals(1, Fuzzy.score("dark mattar", "Dark Matter"))
        assertEquals(0, Fuzzy.score("zelda", "Dark Matter"))
        assertEquals(2, Fuzzy.score("", "anything"))
        assertTrue(Fuzzy.matches("--", "anything"))       // no letters = matches all, also right after another query
    }
}
