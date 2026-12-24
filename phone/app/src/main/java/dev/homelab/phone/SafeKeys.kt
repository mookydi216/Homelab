package dev.homelab.phone

import androidx.compose.foundation.lazy.LazyItemScope
import androidx.compose.foundation.lazy.LazyListScope
import androidx.compose.foundation.lazy.grid.LazyGridItemScope
import androidx.compose.foundation.lazy.grid.LazyGridScope
import androidx.compose.runtime.Composable

/*
 * 2026-11-22: lists crashed with "Key "wnull" was already used" (Book downloads: LazyLibrarian books have neither
 * an id nor a tmdbId). Every keyed list goes through these instead of items(list, key = …): a key that is missing,
 * blank, ends in "null" or repeats gets a unique fallback, so bad data can never crash a screen.
 */
internal fun <T> safeKeys(items: List<T>, key: (T) -> Any?): List<Any> {
    val seen = HashSet<Any>()
    return items.mapIndexed { i, t ->
        val k = runCatching { key(t) }.getOrNull()
        val s = k?.toString().orEmpty()
        if (k != null && s.isNotBlank() && !s.endsWith("null") && seen.add(k)) k
        else ("~$i~$s").also { seen.add(it) }
    }
}

fun <T> LazyListScope.itemsSafe(items: List<T>, key: (T) -> Any?, itemContent: @Composable LazyItemScope.(T) -> Unit) {
    val keys = safeKeys(items, key)
    items(items.size, key = { keys[it] }) { i -> itemContent(items[i]) }
}

fun <T> LazyGridScope.itemsSafe(items: List<T>, key: (T) -> Any?, itemContent: @Composable LazyGridItemScope.(T) -> Unit) {
    val keys = safeKeys(items, key)
    items(items.size, key = { keys[it] }) { i -> itemContent(items[i]) }
}

fun <T> androidx.compose.foundation.lazy.staggeredgrid.LazyStaggeredGridScope.itemsSafe(
    items: List<T>, key: (T) -> Any?,
    itemContent: @Composable androidx.compose.foundation.lazy.staggeredgrid.LazyStaggeredGridItemScope.(T) -> Unit,
) {
    val keys = safeKeys(items, key)
    items(items.size, key = { keys[it] }) { i -> itemContent(items[i]) }
}
