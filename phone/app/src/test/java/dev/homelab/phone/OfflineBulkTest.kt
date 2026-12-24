package dev.homelab.phone

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import java.io.File

/** 2026-12-19: "Remove all waiting" on a long list froze the app (one copy of the whole list per removed row). */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = android.app.Application::class)
class OfflineBulkTest {
    private fun row(i: Int, state: String) = JSONObject().put("server", "srv").put("kind", "manga").put("id", "c$i").put("title", "Ch $i")
        .put("ext", "cbz").put("size", 300_000).put("state", state).put("done", 0).put("error", "").put("order", i.toLong()).put("folder", "Series")

    @Test fun aLongListIsHandledInOneGo() {
        val ctx = org.robolectric.RuntimeEnvironment.getApplication()
        val index = JSONObject()
        for (i in 0 until 8000) index.put("srv|manga|c$i", row(i, when { i < 10 -> "downloading"; i < 3797 -> if (i % 2 == 0) "queued" else "paused"; else -> "done" }))
        File(OfflineMedia.dir(ctx), "index.json").writeText(index.toString())
        assertEquals(8000, OfflineMedia.all(ctx).size)
        val before = OfflineMedia.all(ctx)

        val t0 = System.nanoTime()
        val waiting = before.filter { it.state != "downloading" && it.state != "done" }.map { it.key }
        assertEquals(3787, waiting.size)
        assertEquals(waiting.count { OfflineMedia.entry(ctx, "srv", "manga", it.substringAfterLast("|"))!!.state == "queued" },
            OfflineMedia.all(ctx).count { it.state == "queued" })
        OfflineMedia.pauseAll(ctx)
        assertEquals(0, OfflineMedia.all(ctx).count { it.state == "queued" || it.state == "downloading" })
        assertEquals("a list read earlier is never changed under a screen", 10, before.count { it.state == "downloading" })

        // ten of the keys are finished copies: waitingOnly must leave them alone
        val finished = OfflineMedia.all(ctx).filter { it.state == "done" }.take(10).map { it.key }
        assertEquals(3787, OfflineMedia.removeMany(ctx, waiting + finished, waitingOnly = true))
        assertEquals(8000 - 3787, OfflineMedia.all(ctx).size)
        assertEquals(8000 - 3797, OfflineMedia.all(ctx).count { it.state == "done" })
        assertEquals(250, OfflineMedia.removeMany(ctx, OfflineMedia.all(ctx).filter { it.state == "done" }.take(250).map { it.key }))
        val ms = (System.nanoTime() - t0) / 1_000_000
        println("8000 rows: pause all, remove 3787 and 250 took $ms ms")
        assertTrue("took $ms ms", ms < 10_000)
        assertEquals("and it is on disk", OfflineMedia.all(ctx).size, JSONObject(File(OfflineMedia.dir(ctx), "index.json").readText()).length())
    }

    @Test fun changingARowLeavesTheOldListAlone() {
        val f = File.createTempFile("rows", ".json").apply { writeText("""{"a":{"state":"queued"},"b":{"state":"done"}}""") }
        val st = JsonStore({ f })
        val old = st.get()
        val j = st.editRows(); editRow(j, "a")!!.put("state", "paused"); j.remove("b"); st.put(j)
        assertEquals("queued", old.getJSONObject("a").getString("state")); assertTrue(old.has("b"))
        assertEquals("paused", st.get().getJSONObject("a").getString("state")); assertFalse(st.get().has("b"))
    }

    /** Only "all anime" on: followed manga must not be queued. */
    @Test fun theCopyPassTakesOnlyWhatIsSwitchedOn() {
        val followed = setOf("m1"); val none = emptySet<String>()
        assertFalse(Away.mangaWanted("m1", allManga = false, wide = false, followed = followed, relay = none))
        assertTrue(Away.mangaWanted("m1", allManga = false, wide = true, followed = followed, relay = none))
        assertFalse(Away.mangaWanted("m2", allManga = false, wide = true, followed = followed, relay = none))
        assertTrue(Away.mangaWanted("m2", allManga = false, wide = false, followed = followed, relay = setOf("m2")))
        assertTrue(Away.mangaWanted("m2", allManga = true, wide = false, followed = none, relay = none))
    }

    /** 2026-12-19: a chapter is reported once (from the book store), not a second time from the download list. */
    @Test fun theReportTakesOnlyVideosFromTheDownloadList() {
        fun e(kind: String, state: String = "done", server: String = "s") = OfflineEntry("k", server, kind, "i", "t", "", 1, state, 1, "")
        val got = inventoryMedia(listOf(e("manga"), e("books"), e("jf"), e("jf", "queued"), e("jf", server = "x")), "s")
        assertEquals(listOf("jf"), got.map { it.kind })
    }

    /** "I pressed the remove all button for manga and it lags like crazy": pages are told once, not after every batch. */
    @Test fun pagesAreToldOncePerLongJob() {
        val ctx = org.robolectric.RuntimeEnvironment.getApplication()
        val t0 = OfflineMedia.changes.value
        OfflineMedia.hush()
        repeat(30) { OfflineMedia.flush(ctx) }
        assertEquals(t0, OfflineMedia.changes.value)
        OfflineMedia.unhush()
        assertEquals(t0 + 1, OfflineMedia.changes.value)
        OfflineMedia.flush(ctx)
        assertEquals(t0 + 2, OfflineMedia.changes.value)
    }

    /** Removing must say when a chapter exists nowhere else. */
    @Test fun chaptersOnlyOnThePhoneAreCounted() {
        fun ch(iid: String, n: String) = JSONObject().put("iid", iid).put("chapter", n)
        fun s(title: String, vararg c: JSONObject) = JSONObject().put("title", title).put("items", org.json.JSONArray(c.toList()))
        val phone = listOf(s("Shiro Seijo", ch("a", "1"), ch("b", "2")), s("Frieren", ch("c", "1"), ch("old", "2"), ch("d", "3")))
        val server = listOf(s("Sousou no Frieren", ch("c", "1"), ch("new", "2")).put("title_en", "Frieren"))
        assertEquals(3, onlyOnPhone(phone, server))
        assertTrue(mangaRemoveQuestion("Remove?", listOf(3)).contains("3 of them exist ONLY on this phone"))
        assertTrue(mangaRemoveQuestion("Remove?", listOf(0)).contains("The server has all of them"))
        assertTrue(mangaRemoveQuestion("Remove?", listOf(0, null)).contains("can't be asked"))
    }

    @Test fun theTvBoxLineSaysWhatIsHappening() {
        val o = JSONObject().put("name", "Homelab TV box").put("online", true).put("playing", true).put("title", "Sample film").put("pos_s", 760).put("dur_s", 5880.0)
        assertEquals("Homelab TV box · playing “Sample film” · 12:40 of 1:38:00", tvBoxLine(o))
        assertEquals("Homelab TV box · nothing playing", tvBoxLine(JSONObject().put("name", "Homelab TV box").put("online", true).put("title", "").put("pos_s", JSONObject.NULL)))
        assertTrue(tvBoxLine(JSONObject().put("name", "X").put("online", false)).contains("doesn't answer"))
        assertEquals("482913", tvBoxCode("48 29-13 7"))
    }
}
