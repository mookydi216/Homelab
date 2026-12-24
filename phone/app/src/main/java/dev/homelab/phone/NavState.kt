package dev.homelab.phone

import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.MutableState
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.viewmodel.compose.LocalViewModelStoreOwner

/**
 * Keep a screen's loaded JSON behind an immersive destination (2026-11-29 owner: going Back from the manga reader,
 * anime series or book watcher must not reset the app). Compose Navigation disposes a destination's composition when
 * another one is on top, but its NavBackStackEntry - and this ViewModel - stays alive until the entry is popped.
 *
 * Scoped to the current NavBackStackEntry through LocalViewModelStoreOwner, so different servers and different
 * entries never share a cache. Nothing is written to disk and no account/token data is stored here.
 */
internal class ScreenCacheVM : ViewModel() {
    val values = mutableMapOf<String, Any?>()
}

@Composable
internal fun <T> rememberNavCached(key: String, initial: T): MutableState<T> {
    val owner = LocalViewModelStoreOwner.current
    val cache = owner?.let { ViewModelProvider(it)[ScreenCacheVM::class.java] }
    @Suppress("UNCHECKED_CAST")
    val cached = remember(cache, key) { cache?.values?.get(key) as? T }
    val state = remember(key) { mutableStateOf(cached ?: initial) }
    DisposableEffect(cache, key) {
        onDispose { cache?.values?.set(key, state.value) }
    }
    return state
}

/** 2026-12-01 (owner: "pressing Back goes back to the same place in the list"): a list's scroll position that survives
 *  opening something and coming back. The list usually reloads empty first, so the saved place is applied once the
 *  list has enough items, not at creation (where it would be clamped to the top). */
internal data class ScrollSpot(val index: Int, val offset: Int)

internal object ScrollRestore {
    /** Apply the saved spot only when the list can show it. */
    fun ready(spot: ScrollSpot?, total: Int): Boolean = spot != null && spot.index > 0 && total > spot.index
}

@Composable
internal fun rememberNavListState(key: String): androidx.compose.foundation.lazy.LazyListState {
    var spot by rememberNavCached<ScrollSpot?>("$key:spot", null)
    val state = remember(key) { androidx.compose.foundation.lazy.LazyListState(0, 0) }
    var restored by remember(key) { mutableStateOf(spot == null) }
    androidx.compose.runtime.LaunchedEffect(state, key) {
        androidx.compose.runtime.snapshotFlow { state.layoutInfo.totalItemsCount }.collect { total ->
            if (!restored && ScrollRestore.ready(spot, total)) {
                state.scrollToItem(spot!!.index, spot!!.offset)
                restored = true
            } else if (!restored && spot?.index == 0) restored = true
        }
    }
    androidx.compose.runtime.LaunchedEffect(state, key) {
        androidx.compose.runtime.snapshotFlow { state.firstVisibleItemIndex to state.firstVisibleItemScrollOffset }.collect { (i, o) ->
            if (restored) spot = ScrollSpot(i, o)
        }
    }
    return state
}

@Composable
internal fun rememberNavGridState(key: String): androidx.compose.foundation.lazy.grid.LazyGridState {
    var spot by rememberNavCached<ScrollSpot?>("$key:spot", null)
    val state = remember(key) { androidx.compose.foundation.lazy.grid.LazyGridState(0, 0) }
    var restored by remember(key) { mutableStateOf(spot == null) }
    androidx.compose.runtime.LaunchedEffect(state, key) {
        androidx.compose.runtime.snapshotFlow { state.layoutInfo.totalItemsCount }.collect { total ->
            if (!restored && ScrollRestore.ready(spot, total)) {
                state.scrollToItem(spot!!.index, spot!!.offset)
                restored = true
            } else if (!restored && spot?.index == 0) restored = true
        }
    }
    androidx.compose.runtime.LaunchedEffect(state, key) {
        androidx.compose.runtime.snapshotFlow { state.firstVisibleItemIndex to state.firstVisibleItemScrollOffset }.collect { (i, o) ->
            if (restored) spot = ScrollSpot(i, o)
        }
    }
    return state
}
