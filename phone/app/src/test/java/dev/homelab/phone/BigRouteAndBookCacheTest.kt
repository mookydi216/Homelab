package dev.homelab.phone

import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.net.InetAddress

class BigRouteTest {
    @Test fun routeOrderIsLanThenTailscaleThenTunnel() {
        assertEquals("Wi-Fi", BigRoute.choose(homeLan = true, tsAddress = true, tsUp = true, tunnel = true))
        assertEquals("Tailscale", BigRoute.choose(homeLan = false, tsAddress = true, tsUp = true, tunnel = true))
        assertEquals("Tunnel", BigRoute.choose(homeLan = false, tsAddress = true, tsUp = false, tunnel = true))
        assertEquals("Tunnel", BigRoute.choose(homeLan = false, tsAddress = false, tsUp = true, tunnel = true))
        assertEquals("", BigRoute.choose(homeLan = false, tsAddress = false, tsUp = false, tunnel = false))
    }

    @Test fun offerTailscaleOnlyWhenItWouldHelp() {
        assertTrue(BigRoute.offerTailscale("Tunnel", tsAddress = true, installed = true, up = false))
        assertTrue(BigRoute.offerTailscale(null, tsAddress = true, installed = true, up = false))
        assertFalse(BigRoute.offerTailscale("Wi-Fi", tsAddress = true, installed = true, up = false))
        assertFalse(BigRoute.offerTailscale("Tailscale", tsAddress = true, installed = true, up = false))
        assertFalse(BigRoute.offerTailscale("Tunnel", tsAddress = true, installed = false, up = false))
        assertFalse(BigRoute.offerTailscale("Tunnel", tsAddress = true, installed = true, up = true))
        assertFalse(BigRoute.offerTailscale("Tunnel", tsAddress = false, installed = true, up = false))
    }

    @Test fun tailscaleAddressFromTheOverview() {
        assertNull(BigRoute.tsFromOverview(JSONObject().put("name", "x")))                    // not there: keep the saved one
        assertNull(BigRoute.tsFromOverview(JSONObject().put("ts", 1731400000)))               // `ts` is a timestamp elsewhere
        assertEquals("http://100.101.102.103:8791", BigRoute.tsFromOverview(JSONObject().put("tailscale", "100.101.102.103")))
        assertEquals("http://homeserver.tail1234.ts.net:8791", BigRoute.tsFromOverview(JSONObject().put("tailscale", "homeserver.tail1234.ts.net")))
        assertEquals("http://homeserver.tail1234.ts.net:8791", BigRoute.tsFromOverview(JSONObject().put("tailscale", "http://homeserver.tail1234.ts.net:8791/")))
        assertEquals("http://100.1.2.3:9000", BigRoute.tsFromOverview(JSONObject().put("tailscale", "100.1.2.3:9000")))
        assertEquals("http://[fd7a:115c:a1e0::1]:8791", BigRoute.tsFromOverview(JSONObject().put("tailscale", "fd7a:115c:a1e0::1")))
        assertEquals("http://100.64.0.5:8791", BigRoute.tsFromOverview(JSONObject().put("tailscale", JSONObject().put("ip", "100.64.0.5").put("online", true))))
        assertEquals("http://box.ts.net:8791", BigRoute.tsFromOverview(JSONObject().put("tailscale", JSONObject().put("url", "http://box.ts.net:8791"))))
        assertEquals("http://box.ts.net:8791", BigRoute.tsFromOverview(JSONObject().put("net", JSONObject().put("tailscale", JSONObject().put("dns", "box.ts.net").put("ip", "100.64.0.5")))))
        assertEquals("http://100.64.0.5:8791", BigRoute.tsFromOverview(JSONObject().put("tailscale", JSONObject().put("ips", JSONArray().put("fd7a:115c:a1e0::5").put("100.64.0.5")))))
        assertNull(BigRoute.tsFromOverview(JSONObject().put("tailscale", JSONObject().put("ip", "100.64.0.5").put("online", false))))
        assertNull(BigRoute.tsFromOverview(JSONObject().put("tailscale", JSONObject.NULL)))
        assertNull(BigRoute.tsFromOverview(JSONObject().put("tailscale", "")))
        assertNull(BigRoute.tsFromOverview(JSONObject().put("tailscale", false)))
    }

    @Test fun manualTailscaleDialogInputIsNormalised() {
        assertEquals("http://100.64.0.10:8791", BigRoute.normalize(" 100.64.0.10 "))
        assertEquals("http://homeserver.tail1234.ts.net:8791", BigRoute.normalize("homeserver.tail1234.ts.net/"))
        assertEquals("http://100.1.2.3:9000", BigRoute.normalize("100.1.2.3:9000"))
        assertEquals("http://[fd7a:115c:a1e0::5]:8791", BigRoute.normalize("fd7a:115c:a1e0::5"))
        assertEquals("https://tail.example/home", BigRoute.normalize("https://tail.example/home/"))
        assertNull(BigRoute.normalize(""))
        assertNull(BigRoute.normalize("off"))
        assertNull(BigRoute.normalize("none"))
    }

    @Test fun tailnetAddresses() {
        assertTrue(BigRoute.isTailnet(InetAddress.getByName("100.64.0.1")))
        assertTrue(BigRoute.isTailnet(InetAddress.getByName("100.127.255.254")))
        assertFalse(BigRoute.isTailnet(InetAddress.getByName("100.128.0.1")))
        assertFalse(BigRoute.isTailnet(InetAddress.getByName("192.168.1.50")))
        assertFalse(BigRoute.isTailnet(InetAddress.getByName("10.111.0.2")))   // the Protection VPN
        assertTrue(BigRoute.isTailnet(InetAddress.getByName("fd7a:115c:a1e0:ab12::1")))
        assertFalse(BigRoute.isTailnet(InetAddress.getByName("fd00::1")))
    }

    @Test fun codecNames() {
        assertEquals(listOf("h264", "hevc", "av1"), DeviceCodecs.names(listOf("video/avc", "video/hevc", "video/avc", "video/av01", "video/unknown"), true))
        assertEquals(listOf("aac", "eac3", "opus"), DeviceCodecs.names(listOf("audio/mp4a-latm", "audio/eac3", "audio/eac3-joc", "audio/opus"), false))
    }
}

class BookCacheTest {
    private fun b(id: String, title: String, folder: String = "", ext: String = "epub") = LibItem(id, title, folder, ext, 1000)

    @Test fun evictsLeastRecentlyOpenedBeyondTheLimit() {
        val e = listOf("a" to 10L, "b" to 50L, "c" to 30L, "d" to 40L)
        assertEquals(listOf("a", "c"), BookAutoCache.evictions(e, 2))
        // the protected (just opened) "a" stays although it is the oldest; the newest one ("b") fills the second place
        assertEquals(listOf("c", "d"), BookAutoCache.evictions(e, 2, protect = setOf("a")))
        assertEquals(emptyList<String>(), BookAutoCache.evictions(e, 10))
        assertEquals(listOf("a", "b", "c", "d"), BookAutoCache.evictions(e, 0))
    }

    @Test fun wantedPutsTheNextInSeriesRightAfterTheOpenedBook() {
        val opened = mapOf("x" to 100L, "y" to 300L, "z" to 200L, "gone" to 400L)
        val exists = setOf("x", "y", "z", "n")
        assertEquals(listOf("y", "z", "x"), BookAutoCache.wanted(opened, 10, exists, emptySet()))
        assertEquals(listOf("y", "n", "z"), BookAutoCache.wanted(opened, 3, exists, emptySet(), justOpened = "y", next = "n"))
        assertEquals(listOf("y", "x"), BookAutoCache.wanted(opened, 10, exists, setOf("z")))
        assertEquals(listOf("y", "z"), BookAutoCache.wanted(opened, 10, exists, setOf("n", "x"), justOpened = "y", next = "n"))
    }

    @Test fun seriesNumbersFromRealTitles() {
        assertEquals(1f, BookSeries.number("[Bobiverse 01] • We Are Legion (We Are Bob) -- Taylor, Dennis E_ -- Bobiverse 1; We Are Bob, 2016"))
        assertEquals(2f, BookSeries.number("For We Are Many (2)"))
        assertEquals(4f, BookSeries.number("Heavens river(4)"))
        assertEquals(5f, BookSeries.number("Network Effect_ A Murderbot Novel (The Murderbot Diaries, 5) -- Wells, Martha -- The murderbot diaries, bk_ 5, Firs"))
        assertEquals(6f, BookSeries.number("Fugitive Telemetry (The Murderbot Diaries Book 6) -- Martha Wells"))
        assertEquals(7f, BookSeries.number("System Collapse (The Murderbot Diaries, #7) -- Martha Wells -- 2023-11-14"))
        assertEquals(8f, BookSeries.number("Platform Decay (The Murderbot Diaries) -- Martha Wells -- 8 of 8, 1, 2026 -- Tor Books"))
        assertNull(BookSeries.number("Project Hail Mary (Andy Weir) (z-librarysk, 1lib_260606_145927"))
        assertNull(BookSeries.number("The Prince of Milk -- Exurb1a -- 2017"))
    }

    @Test fun savedSeriesAndDecimalOrder() {
        val meta = BookMetaView(series = "Destiny's Crucible", number = 6.5f)
        assertEquals("destiny's crucible".lowercase(), BookSeries.seriesOf("Passages", meta)?.lowercase())
        assertEquals(6.5f, BookSeries.numberOf("Passages", meta))
        assertEquals("6.5", BookSeries.label(BookSeries.numberOf("Passages", meta)))
        assertEquals("3", BookSeries.label(3f))
        // Filename fallback still works when there is no saved sidecar entry.
        assertEquals(3.5f, BookSeries.numberOf("Trouble on Paradise (3.5)", null))
        assertEquals("bobiverse".lowercase(), BookSeries.seriesOf("[Bobiverse 01] We Are Legion (Bobiverse)", null)?.lowercase())
    }

    @Test fun seriesNames() {
        assertEquals("the murderbot diaries", BookSeries.name("Network Effect_ A Murderbot Novel (The Murderbot Diaries, 5)"))
        assertEquals("the murderbot diaries", BookSeries.name("Fugitive Telemetry (The Murderbot Diaries Book 6)"))
        assertEquals("the murderbot diaries", BookSeries.name("System Collapse (The Murderbot Diaries, #7)"))
        assertNull(BookSeries.name("Exit strategy [eBook - NC Digital Library] _ The Murderbot -- [4]"))
    }

    @Test fun decoratedRowsSurviveLibItemMapping() {
        val row = JSONObject().put("id", "7").put("title", "Passages").put("folder", "d").put("ext", "epub")
            .put("size", 1000).put("series", "Destiny's Crucible").put("number", 6.5)
        val item = LibItem.of(row)
        assertEquals("Destiny's Crucible", item.series)
        assertEquals(6.5f, item.number)
        assertEquals(0f, LibItem.of(JSONObject().put("title", "x").put("number", "not a number")).number)
    }

    @Test fun seriesBundlesGroupOnlyRealSeriesAndOrderVolumes() {
        val b3 = b("3", "Three", "f").copy(series = "Bobiverse", number = 3f)
        val b1 = b("1", "One", "f").copy(series = "Bobiverse", number = 1f)
        val b35 = b("35", "Three and a half", "f").copy(series = "Bobiverse", number = 3.5f)
        val solo = b("s", "Project Hail Mary", "f")
        val other = b("o2", "Other 2", "f").copy(series = "Other", number = 2f)
        val bundles = BookBundles.group(listOf(b3, b1, b35, solo, other), emptyMap())
        assertEquals(1, bundles.size)                    // a lone "Other" volume and a standalone book stay plain tiles
        assertEquals("Bobiverse", bundles.first().name)
        assertEquals(listOf("1", "3", "35"), bundles.first().books.map { it.id })  // decimal order, not lexical
        assertEquals("#1, #3, #3.5", BookBundles.volumes(bundles.first(), emptyMap()))
        assertEquals("1", BookBundles.label(bundles.first().books.first(), emptyMap()))
        // An unnumbered catch-all folder is not a series, even with several books in it.
        val loose = listOf(b("x", "Artemis"), b("y", "Dark Matter")).map { it.copy(series = "Standalone Books") }
        assertTrue(BookBundles.group(loose, emptyMap()).isEmpty())
    }

    @Test fun bundleLookupByRouteNameIsCaseInsensitive() {
        val b1 = b("1", "One").copy(series = "Bobiverse", number = 1f)
        val b2 = b("2", "Two").copy(series = "Bobiverse", number = 2f)
        val all = listOf(b2, b1, b("x", "Standalone"))
        assertEquals("1", BookBundles.find(all, emptyMap(), "bobiverse")?.books?.first()?.id)
        assertEquals("Bobiverse", BookBundles.find(all, emptyMap(), "  BOBIVERSE ")?.name)
        assertNull(BookBundles.find(all, emptyMap(), "Not a series"))
    }

    @Test fun bundleContinuePicksTheVolumeInProgress() {
        val b1 = b("1", "One").copy(series = "S", number = 1f)
        val b2 = b("2", "Two").copy(series = "S", number = 2f)
        val bundle = BookBundles.group(listOf(b1, b2), emptyMap()).first()
        assertEquals("1", BookBundles.next(bundle, mapOf("1" to 0.4f, "2" to 0f)).id)
        assertEquals("2", BookBundles.next(bundle, mapOf("1" to 1f, "2" to 0.1f)).id)
        assertEquals("1", BookBundles.next(bundle, emptyMap()).id)
    }

    @Test fun titleFallbackBundlesWorkWithoutSidecar() {
        val a = b("a", "We Are Legion (Bobiverse, 1)")
        val c = b("c", "For We Are Many (Bobiverse, 2)")
        val bundles = BookBundles.group(listOf(a, c), emptyMap())
        assertEquals(1, bundles.size)
        assertEquals(listOf("a", "c"), bundles.first().books.map { it.id })
    }

    @Test fun nextBookInAFolderOrByBracketedSeries() {
        val bob = listOf(b("1", "[Bobiverse 01] • We Are Legion (We Are Bob)", "bobyverse"), b("2", "For We Are Many (2)", "bobyverse"),
            b("3", "All These Worlds (3)", "bobyverse"), b("2x", "Some other (2)", "other"))
        assertEquals("2", BookSeries.next(bob[0], bob)?.id)
        assertEquals("3", BookSeries.next(bob[1], bob)?.id)
        assertNull(BookSeries.next(bob[2], bob))
        val mb = listOf(b("n5", "Network Effect (The Murderbot Diaries, 5)"), b("f6", "Fugitive Telemetry (The Murderbot Diaries Book 6)", ext = "azw3"),
            b("f6e", "Fugitive Telemetry (The Murderbot Diaries Book 6)"), b("o6", "Other thing (Some Series, 6)"), b("m", "The Martian -- #1"))
        assertEquals("f6e", BookSeries.next(mb[0], mb)?.id)            // same format preferred
        assertNull(BookSeries.next(mb[4], mb))                         // no series name: not obvious
    }
}
