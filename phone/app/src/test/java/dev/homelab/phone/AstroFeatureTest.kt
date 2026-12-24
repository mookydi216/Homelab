package dev.homelab.phone

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/** The offline Astro page must be reachable from search / Home pins, not just from a raw deep link. */
class AstroFeatureTest {
    @Test fun astroIsListedAndOpensItsOwnRoute() {
        val f = FEATURES.firstOrNull { it.name == "Astro / stargazing" }
        assertTrue("Astro feature missing from FEATURES", f != null)
        assertEquals("astro/srv%201", f!!.go("srv%201"))
        assertTrue(f.words.contains("astrophotography"))
    }

    @Test fun starmapIsFindableBySearch() {
        assertEquals("Astro / stargazing", searchFeatures("starmap", false).firstOrNull()?.name)
        assertEquals("Astro / stargazing", searchFeatures("star map", false).firstOrNull()?.name)
        assertTrue(searchFeatures("stars", false).any { it.name == "Astro / stargazing" })
    }

    /** 2026-12-20: the Server tab is made of groups now; the star map has its tile in "Maps and stars", for every account. */
    @Test fun serverTabHasTheStarMap() {
        val g = Menu.SERVER.flatMap { it.second }.firstOrNull { it.id == "maps" }
        assertTrue("Server tab has no Maps and stars group", g != null)
        assertTrue("no star map tile", g!!.parts.any { "Astro / stargazing" in it.second })
        assertEquals(false, g.manager)
        assertEquals("Server › Maps and stars", Menu.whereIs("Astro / stargazing"))
    }
}
