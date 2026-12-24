package dev.homelab.phone

import org.junit.Assert.assertEquals
import org.junit.Test

/** With no Wi-Fi the manga shelf is rebuilt from the chapters kept on this phone. */
class MangaOfflineLibraryTest {
    @Test fun groupsSavedChaptersUnderTheirSeries() {
        val shelf = offlineMangaShelf(listOf(
            LibItem("ch-1", "Ch 1 · The Start", "Frieren", "cbz", 1000),
            LibItem("ch-2", "Ch 2.5 · Extra", "Frieren", "cbz", 1000),
            LibItem("ch-x", "Omake", "Frieren", "cbz", 1000),
            LibItem("ch-9", "Ch 9", "Witch Hat Atelier", "cbz", 1000),
        ))
        val series = shelf.optJSONArray("series")!!
        assertEquals(2, series.length())
        val first = series.getJSONObject(0)
        assertEquals("Frieren", first.optString("title"))
        val items = first.optJSONArray("items")!!
        assertEquals(3, items.length())
        assertEquals("ch-1", items.getJSONObject(0).optString("iid"))
        assertEquals("1", items.getJSONObject(0).optString("chapter"))
        assertEquals("2.5", items.getJSONObject(1).optString("chapter"))
        assertEquals("0", items.getJSONObject(2).optString("chapter"))
    }

    @Test fun aChapterWithoutAFolderIsIgnored() {
        val shelf = offlineMangaShelf(listOf(LibItem("ch-1", "Ch 1", "", "cbz", 1000)))
        assertEquals(0, shelf.optJSONArray("series")!!.length())
    }

    /** 2026-12-14: the phone as external storage - phone chapters join the server's series, phone-only series are added. */
    @Test fun phoneSeriesMergeIntoTheServerShelf() {
        val server = listOf(org.json.JSONObject().put("id", "s1").put("mid", "m1").put("title", "Frieren").put("chapters", 1)
            .put("items", org.json.JSONArray().put(org.json.JSONObject().put("iid", "a").put("chapter", "1"))))
        val phone = offlineMangaShelf(listOf(
            LibItem("a", "Ch 1", "Frieren", "cbz", 1), LibItem("b", "Ch 2", "Frieren", "cbz", 1),
            LibItem("z", "Ch 5", "Witch Hat Atelier", "cbz", 1))).optJSONArray("series").objects()
        val merged = mergePhoneShelf(server, phone)
        assertEquals(2, merged.size)
        assertEquals(2, merged[0].optJSONArray("items")!!.length())
        assertEquals(2, merged[0].optInt("chapters"))
        assertEquals("Witch Hat Atelier", merged[1].optString("title"))
    }

    /** 2026-12-18: the phone's copies saved under a merged duplicate's old name join the series that was kept. */
    @Test fun phoneCopiesUnderAnOldNameJoinTheMergedSeries() {
        val server = listOf(org.json.JSONObject().put("id", "m1").put("mid", "m1").put("title", "Tune In").put("status", "reading")
            .put("aka", org.json.JSONArray().put("Mayonaka Heart Tune")).put("chapters", 1)
            .put("items", org.json.JSONArray().put(org.json.JSONObject().put("iid", "a").put("chapter", "1"))))
        val phone = offlineMangaShelf(listOf(LibItem("x", "Ch 1", "Mayonaka Heart Tune", "cbz", 1),
            LibItem("y", "Ch 2", "Mayonaka Heart Tune", "cbz", 1), LibItem("z", "Ch 2", "Mayonaka Heart Tune", "cbz", 1)))
            .optJSONArray("series").objects()
        val merged = mergePhoneShelf(server, phone)
        assertEquals(1, merged.size)
        assertEquals(2, merged[0].optJSONArray("items")!!.length())
    }

    @Test fun aPhoneOnlySeriesTakesTheFollowedStatus() {
        val phone = offlineMangaShelf(listOf(LibItem("x", "Ch 1", "Old Name", "cbz", 1))).optJSONArray("series").objects()
        val rows = withFollowStatus(phone, listOf(org.json.JSONObject().put("id", "m9").put("title", "New").put("status", "reading")
            .put("aka", org.json.JSONArray().put("Old Name"))))
        assertEquals("reading", rows[0].optString("status"))
        assertEquals("m9", rows[0].optString("mid"))
    }
}
