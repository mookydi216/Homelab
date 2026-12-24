package dev.homelab.phone

import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner

/** 2026-12-20 (owner): everything can be reached by tapping, and every page has one place. */
@RunWith(RobolectricTestRunner::class)
class MenuTest {
    /** The pages the server offers (agent panels, 2026-12-20). */
    private val panels = ("lights integrations adblock torrents duplicates briefing subtitles services people documents ai history activity upkeep deps sentinel clipboard memos photos security " +
        "tunnel devices sandbox setup digest retro memories backupreport accountstorage mediadupes trips dongle mangacare servercare containercare deadlinks printer models3d clips words layouts " +
        "quotes anilist authors mangatext sunrise tvframe phonebackup calllog contacts agenda kicad parts uptime catalogue canary versions spare recorders").split(" ")
    private val entries = Menu.ALL.flatMap { g -> g.parts.flatMap { it.second } + g.inside }

    @Test fun everyFeatureHasAPlace() {
        val names = FEATURES.map { it.name }
        assertEquals("only found by search", emptyList<String>(), names.filter { it !in entries && it !in Menu.SELF })
        assertEquals("named in the menu but gone", emptyList<String>(), entries.filter { !it.startsWith("panel:") && it !in names })
        assertEquals("in two places", emptyList<String>(), entries.groupBy { it }.filter { it.value.size > 1 }.keys.toList())
    }

    @Test fun everyServerPageHasAPlace() = assertEquals(emptyList<String>(), panels.filter { it !in Menu.placed && it !in Menu.NAMED_PANELS })

    @Test fun noTileOpensTheSamePageTwice() {
        val shown = Menu.ALL.flatMap { g -> g.parts.flatMap { it.second } }.filter { !it.startsWith("panel:") }.map { n -> FEATURES.first { it.name == n } }
        assertEquals(emptyMap<String, List<String>>(), shown.groupBy { it.go("x") }.mapValues { e -> e.value.map { it.name } }.filter { it.value.size > 1 })
        assertEquals(Menu.ALL.size, Menu.ALL.map { it.id }.toSet().size)
    }

    @Test fun groupsHaveSomethingToOpen() { for (g in Menu.ALL) assertTrue(g.id, g.route != null || g.parts.isNotEmpty()) }

    @Test fun longWordsGetSmaller() {
        Lang.useForTest("""{"Transfers":"Transferências"}""")
        assertEquals(14f, tileFont("Games", 14f, 11.5f)); assertTrue(tileFont("Transfers", 14f, 11.5f) < 12f); assertTrue(tileFont("W".repeat(60), 14f, 11.5f) > 8f); Lang.useForTest(null)
    }
}
