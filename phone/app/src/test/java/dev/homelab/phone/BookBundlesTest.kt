package dev.homelab.phone

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** Shelf presentation: series tiles are inline, keep every volume, and never duplicate a book. */
class BookBundlesTest {
    private fun b(id: String, title: String, folder: String = "f") = LibItem(id, title, folder, "epub", 1000)

    @Test fun unnumberedVolumesStayInTheirSeriesWhenOneNumberExists() {
        // The Murderbot Diaries: seven books in the library, only four carry a volume number.
        val numbered = listOf(5f, 1f, 4f, 6f).mapIndexed { i, n ->
            b("m$i", "Murderbot volume ${n.toInt()}").copy(series = "The Murderbot Diaries", number = n)
        }
        val unnumbered = listOf("Agency", "System Collapse Companion", "Platform Decay Extras").mapIndexed { i, t ->
            b("u$i", t).copy(series = "The Murderbot Diaries")
        }
        val solo = b("s", "Project Hail Mary")
        val bundles = BookBundles.group(numbered + unnumbered + solo, emptyMap())

        assertEquals(1, bundles.size)
        val bundle = bundles.first()
        assertEquals(7, bundle.count)
        assertEquals((numbered + unnumbered).map { it.id }.toSet(), bundle.books.map { it.id }.toSet())
        assertEquals(listOf("m1", "m2", "m0", "m3"), bundle.books.take(4).map { it.id }) // reading order by number
        assertTrue(BookBundles.volumes(bundle, emptyMap()).contains("Agency"))
    }

    @Test fun duplicateSeriesNameVariantsMergeIntoOneBundle() {
        fun pair(rawA: String, rawB: String, tag: String): BookBundle {
            val a = listOf(1f, 2f).map { b("${tag}a$it", "$tag $it").copy(series = rawA, number = it) }
            val c = listOf(3f, 4f).map { b("${tag}b$it", "$tag $it").copy(series = rawB, number = it) }
            val bundles = BookBundles.group(a + c, emptyMap())
            assertEquals("Expected one bundle for $rawA / $rawB", 1, bundles.size)
            assertEquals(4, bundles.first().count)
            return bundles.first()
        }

        pair("culture culture", "the culture the culture", "culture")
        pair("dungeon crawler carl dungeon crawler carl", "dungeon crawler carl", "dcc")
        pair("books of raksura books of raksura", "the books of the raksura the books of the raksura", "raksura")
        val vorkosigan = pair("vorkosigan vorkosigan", "miles vorkosigan miles vorkosigan", "vorkosigan")
        // Either name from the merged volume metadata still opens the same series page.
        assertEquals(vorkosigan.books.map { it.id }.toSet(),
            BookBundles.find(vorkosigan.books, emptyMap(), "Vorkosigan")?.books?.map { it.id }?.toSet())
        assertEquals(vorkosigan.books.map { it.id }.toSet(),
            BookBundles.find(vorkosigan.books, emptyMap(), "Miles Vorkosigan")?.books?.map { it.id }?.toSet())
    }

    @Test fun publisherCatchAllWithNoNumberedVolumesIsNotABundle() {
        val catchAll = listOf("Standalone Books", "Penguin", "Baen Books", "Author").flatMap { folder ->
            listOf(1, 2, 3).map { b("${folder}_$it", "$folder $it").copy(series = folder) }
        }
        val real = listOf("real1" to 1f, "real2" to 2f).map { (iid, n) ->
            b(iid, "Real ${n.toInt()}").copy(series = "Real Series", number = n)
        }
        val bundles = BookBundles.group(catchAll + real, emptyMap())
        assertEquals(1, bundles.size)
        assertEquals("Real Series", bundles.first().name)
        assertEquals(listOf("real1", "real2"), bundles.first().books.map { it.id })
    }

    @Test fun inlineEntriesReplaceMembersWithOneTileAtTheFirstVisiblePosition() {
        val b2 = b("b2", "Bobiverse Two").copy(series = "Bobiverse", number = 2f)
        val b1 = b("b1", "Bobiverse One").copy(series = "Bobiverse", number = 1f)
        val first = b("a", "Alpha")
        val last = b("c", "Charlie")
        // Already sorted the way the shelf would show them: b2 is the first visible member of the bundle.
        val sorted = listOf(first, b2, last, b1)
        val bundles = BookBundles.group(sorted, emptyMap())
        val entries = BookBundles.shelfEntries(sorted, emptyMap(), bundles)

        assertEquals(3, entries.size)
        assertTrue(entries[0] is ShelfEntry.Book)
        assertEquals("a", (entries[0] as ShelfEntry.Book).item.id)
        assertTrue(entries[1] is ShelfEntry.Series)
        val series = entries[1] as ShelfEntry.Series
        assertEquals("series:bobiverse", BookBundles.tileKey(series))
        assertEquals(listOf("b1", "b2"), series.bundle.books.map { it.id }) // reading order inside the tile
        assertTrue(entries[2] is ShelfEntry.Book)
        assertEquals("c", (entries[2] as ShelfEntry.Book).item.id)

        // Continue-reading cards and multi-select see only the books that really have their own tile.
        val shown = entries.mapNotNull { (it as? ShelfEntry.Book)?.item }
        assertEquals(listOf("a", "c"), shown.map { it.id })
    }

    // 2026-11-29 owner: series should join up even with slightly different names and sub-series folders.
    @Test fun similarNamesAreMatchedConservatively() {
        assertTrue(BookBundles.similar("Vorkosigan", "Vorkosigen"))          // one typo
        assertTrue(BookBundles.similar("The Expanse Series", "Expanse"))    // generic suffix + article
        assertTrue(BookBundles.similar("Murderbot", "Murderbot Diaries"))   // short qualifier
        assertTrue(BookBundles.similar("Miles Vorkosigan", "Vorkosigan"))
        assertFalse(BookBundles.similar("Bobiverse", "Murderbot"))
        assertFalse(BookBundles.similar("The Culture", "Cult of the Lamb"))
    }

    @Test fun slightlyDifferentNamesBecomeOneBundle() {
        fun vol(id: String, series: String, n: Float) = b(id, "$series $n").copy(series = series, number = n)
        val plain = listOf(1f, 2f).map { vol("a${it.toInt()}", "Vorkosigan", it) }
        val qualified = listOf(3f, 4f).map { vol("c${it.toInt()}", "Miles Vorkosigan", it) }
        val bundles = BookBundles.group(plain + qualified, emptyMap())

        assertEquals(1, bundles.size)
        assertEquals((plain + qualified).map { it.id }.toSet(), bundles.first().books.map { it.id }.toSet())
        assertEquals(bundles.first().books.map { it.id }.toSet(),
            BookBundles.find(bundles.first().books, emptyMap(), "Vorkosigen")?.books?.map { it.id }?.toSet())
    }

    @Test fun completeCheckFindsLooseAndSubseriesBooks() {
        val core = listOf(1f, 2f).map { b("e${it.toInt()}", "Expanse $it").copy(series = "The Expanse", folder = "Expanse", number = it) }
        val bundle = BookBundles.group(core, emptyMap()).single()
        val typo = b("x", "Expanss 9").copy(series = "Expanss", folder = "Elsewhere", number = 9f)
        val sub = b("y", "Captive War novella").copy(series = "Captive War", folder = "Expanse/Novellas")
        val unrelated = b("z", "Project Hail Mary").copy(folder = "Elsewhere")

        val found = BookBundles.strays(core + typo + sub + unrelated, emptyMap(), bundle)
        assertEquals(setOf("x", "y"), found.map { it.first.id }.toSet())
        assertTrue(found.first { it.first.id == "x" }.second.contains("close"))
        assertTrue(found.first { it.first.id == "y" }.second.contains("sub-folder"))
    }
}
