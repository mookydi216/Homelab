package dev.homelab.phone

import java.io.File
import org.junit.Assert.assertTrue
import org.junit.Test

/** 2026-11-29 owner: going Back from a reader/watcher must restore the page behind it, not reset the app. */
class ImmersiveBackStateTest {
    private fun source(name: String): String = listOf(
        File("src/main/java/dev/homelab/phone/$name"),
        File("app/src/main/java/dev/homelab/phone/$name"),
    ).firstOrNull { it.isFile }?.readText()
        ?: error("Could not find $name from ${System.getProperty("user.dir")}")

    @Test fun navCacheLivesInTheDestinationViewModel() {
        val nav = source("NavState.kt")
        assertTrue(nav.contains("LocalViewModelStoreOwner.current"))
        assertTrue(nav.contains("ViewModelProvider(it)[ScreenCacheVM::class.java]"))
        assertTrue("cached state must be written when the immersive page disposes it",
            nav.contains("onDispose { cache?.values?.set(key, state.value) }"))
    }

    @Test fun mangaAndAnimeShelvesSkipTheirFirstFetchOnReturn() {
        val manga = source("MangaUi.kt")
        assertTrue(manga.contains("rememberNavCached<JSONObject?>(\"library:\$id\", null)"))
        assertTrue(manga.contains("if (loaded && !offlineShelf) return@LaunchedEffect"))   // the offline shelf is fetched again

        val anime = source("AnimeUi.kt")
        assertTrue(anime.contains("rememberNavCached<JSONObject?>(\"home:\$cacheKey\", null)"))
        assertTrue(anime.contains("LaunchedEffect(id) { if (!loaded || home == null) reload() }"))
    }

    @Test fun seriesAndBookShelvesAreCachedBehindTheirPlayers() {
        val details = source("MediaDetails.kt")
        assertTrue(details.contains("rememberNavCached<JSONObject?>(\"details:\$cacheKey\", null)"))
        assertTrue("a Back from an episode must not clear its note",
            details.contains("if (loaded) return@LaunchedEffect   // Back from an episode"))

        val library = source("Library.kt")
        assertTrue(library.contains("rememberNavCached<List<LibItem>>(\"lib-items:\$listKey\", emptyList())"))
        assertTrue("an ordinary Back must not refetch the library",
            library.contains("if (loaded && loadedTick == tick) return@LaunchedEffect"))

        val books = source("BooksUi.kt")
        assertTrue(books.contains("rememberNavCached<List<LibItem>>(\"items:\$cacheKey\", emptyList())"))
        assertTrue("view choices must survive the book reader",
            books.contains("rememberNavCached(\"grid:\$cacheKey\""))
        assertTrue("returning from a book must not refetch sidecar metadata",
            books.contains("LaunchedEffect(id, tick) {\n        metaMap ="))
    }

    @Test fun bookSeriesPageHasItsOwnLongPressActions() {
        val books = source("BooksUi.kt")
        assertTrue("volumes must accept a long press", books.contains("onLongClick = { menuFor = b }"))
        assertTrue(books.contains("Text(\"Move to series…\")"))
        assertTrue(books.contains("Text(\"Create new series…\")"))
        assertTrue(books.contains("Text(\"Gather loose books into this series…\")"))
        assertTrue("the actions are shared with the main shelf", books.contains("private fun SeriesAssignDialog(")
            && books.contains("private fun SeriesCheckDialog("))
    }

    @Test fun routesCarryChapterSeriesAndEpisodeNext() {
        val main = source("MainActivity.kt")
        assertTrue(main.contains("read/{id}/{kind}/{iid}?dialog={dialog}&series={series}"))
        assertTrue(main.contains("jfplay/{id}/{iid}?start={start}&next={next}&nextStart={nextStart}"))
        assertTrue("resume must not run a full sync every time a reader closes",
            main.contains("var synced = false") && main.contains("if (synced) return@repeatOnLifecycle"))
    }
}
