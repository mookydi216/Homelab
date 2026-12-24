package dev.homelab.phone

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class GalleryFilterTest {
    @Test fun anOlderServerGetsTheOldKindFilter() {
        assertEquals("image", GalleryFilter.legacyKind("photo"))
        assertEquals("image", GalleryFilter.legacyKind("screenshot"))
        assertEquals("video", GalleryFilter.legacyKind("video"))
        assertEquals("", GalleryFilter.legacyKind(""))
    }

    @Test fun theRequestCarriesBothFilters() {
        assertEquals("offset=0&limit=300&kind=image&cat=photo", GalleryFilter.query(0, "photo"))
        assertEquals("offset=300&limit=300&kind=&cat=", GalleryFilter.query(300, ""))
        assertEquals("offset=0&limit=300&kind=image&cat=screenshot", GalleryFilter.query(0, "screenshot"))
    }

    @Test fun screenshotsChipNeedsAServerThatClassifies() {
        assertEquals(listOf("", "photo", "video", "screenshot"), GalleryFilter.chips(true).map { it.first })
        assertEquals(listOf("", "photo", "video"), GalleryFilter.chips(false).map { it.first })
    }

    @Test fun badgesUseTheServerCounts() {
        val counts = GalleryFilter.parseCounts(JSONObject("""{"all":10,"photo":6,"video":1,"screenshot":3}"""))!!
        assertEquals("All 10", GalleryFilter.chipLabel("All", counts, ""))
        assertEquals("Photos 6", GalleryFilter.chipLabel("Photos", counts, "photo"))
        assertEquals("Screenshots 3", GalleryFilter.chipLabel("Screenshots", counts, "screenshot"))
        assertEquals("Videos", GalleryFilter.chipLabel("Videos", null, "video"))          // older server: no badge
        assertNull(GalleryFilter.parseCounts(null))
    }

    @Test fun aSavedChoiceThatCannotWorkFallsBackToAll() {
        assertEquals("photo", GalleryFilter.normalize("photo", false))
        assertEquals("screenshot", GalleryFilter.normalize("screenshot", true))
        assertEquals("", GalleryFilter.normalize("screenshot", false))
        assertEquals("", GalleryFilter.normalize("bogus", true))
        assertEquals("", GalleryFilter.normalize(null, true))
    }
}
