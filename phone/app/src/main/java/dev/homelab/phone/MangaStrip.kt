package dev.homelab.phone

import android.content.Context
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.BitmapRegionDecoder
import android.graphics.Rect
import android.util.LruCache
import androidx.compose.foundation.Image
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.material3.OutlinedButton
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clipToBounds
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.input.nestedscroll.NestedScrollConnection
import androidx.compose.ui.input.nestedscroll.NestedScrollSource
import androidx.compose.ui.input.nestedscroll.nestedScroll
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext

/*
 * 2026-12-20 (owner: "make sure the manga reader works well with long strip webtoons"): one continuous scroll. A page can be
 * 800 x 16000; decoded whole it was either halved (blurry) or too big to draw, so it is read in slices of the file, at full
 * quality, and only the slices near the screen are in memory.
 */

/** A slice: rows [top] until [bottom] of page [page]. A page whose size is not known yet is one slice with bottom 0. */
internal data class StripSlice(val page: Int, val index: Int, val top: Int, val bottom: Int) { val key get() = "$page-$index" }

internal const val SLICE_ROWS = 1600

internal fun slicesOf(page: Int, height: Int): List<StripSlice> {
    val n = ((height + SLICE_ROWS / 2) / SLICE_ROWS).coerceAtLeast(1)       // no tiny last slice
    return (0 until n).map { StripSlice(page, it, it * SLICE_ROWS, if (it == n - 1) height else (it + 1) * SLICE_ROWS) }
}

/** Screen pixels from the page's top for a file row; neighbours share the same edge, so no line shows between two slices. */
internal fun stripEdge(row: Int, pageWidth: Int, shownWidth: Float): Int = Math.round(row * shownWidth / pageWidth)

/** A chapter is a long strip when at least half of the pages looked at are more than twice as tall as wide. */
internal fun looksLikeStrip(sizes: List<Pair<Int, Int>>): Boolean {
    val ok = sizes.filter { it.first > 0 && it.second > 0 }
    return ok.isNotEmpty() && ok.count { it.second > 2 * it.first } * 2 >= ok.size
}

/** Keeps the open files and the slices of one chapter. */
internal class StripPages(private val doc: PageDoc, private val screenWidth: Int) {
    private class Page(val w: Int, val h: Int, val region: BitmapRegionDecoder?, val whole: Bitmap?)
    private val locks = Array(doc.count) { Mutex() }
    private val cutting = Array(doc.count) { Mutex() }   // the list and the read-ahead ask for the same slice at the same time
    private val open = LinkedHashMap<Int, Page>()
    private val bits = object : LruCache<String, Bitmap>((Runtime.getRuntime().maxMemory() / 4).coerceAtMost(160L shl 20).toInt()) {
        override fun sizeOf(key: String, value: Bitmap) = value.byteCount }
    /** Page sizes stay known for the whole chapter, so the scroll place never jumps. */
    val sizes = mutableStateMapOf<Int, Pair<Int, Int>>()
    val failed = mutableStateMapOf<Int, Boolean>()
    @Volatile private var closed = false

    private suspend fun page(i: Int): Page? = locks[i].withLock {
        synchronized(open) { open.remove(i)?.let { open[i] = it; return@withLock it } }
        if (closed) return@withLock null
        val made = withContext(Dispatchers.IO) {
            val bytes = doc.raw?.let { f -> runCatching { f(i) }.getOrNull() }
            val region = bytes?.let { b -> runCatching { if (android.os.Build.VERSION.SDK_INT >= 31) BitmapRegionDecoder.newInstance(b, 0, b.size)
                else @Suppress("DEPRECATION") BitmapRegionDecoder.newInstance(b, 0, b.size, false) }.getOrNull() }
            if (region != null && region.width > 0 && region.height > 0) Page(region.width, region.height, region, null)
            else (bytes?.let { whole(it) } ?: runCatching { doc.render(i, screenWidth) }.getOrNull())?.let { Page(it.width, it.height, null, it) }
        } ?: return@withLock null
        synchronized(open) { open[i] = made; while (open.size > 5) { val first = open.keys.first(); open.remove(first) } }   // the garbage collector closes it: a slice may still be reading
        made
    }

    /** A picture type that cannot be read in slices (GIF, some AVIF) is decoded in one piece, smaller when it is huge. */
    private fun whole(b: ByteArray): Bitmap? = runCatching {
        val o = BitmapFactory.Options().apply { inJustDecodeBounds = true }; BitmapFactory.decodeByteArray(b, 0, b.size, o)
        var s = 1; while (o.outWidth.toLong() * o.outHeight / (s * s) > 20_000_000) s *= 2
        BitmapFactory.decodeByteArray(b, 0, b.size, BitmapFactory.Options().apply { inSampleSize = s })
    }.getOrNull()

    /** Learns page [i]'s size (and so its slices). */
    suspend fun measure(i: Int, again: Boolean = false) {
        if (i !in 0 until doc.count || (sizes[i] != null && !again)) return
        val p = page(i); if (p == null) { if (!closed) failed[i] = true } else { failed.remove(i); sizes[i] = p.w to p.h }
    }

    fun ready(s: StripSlice): Bitmap? = bits.get(s.key)

    suspend fun load(s: StripSlice): Bitmap? {
        bits.get(s.key)?.let { return it }
        if (s.bottom <= s.top) return null
        return cutting[s.page].withLock { bits.get(s.key) ?: cut(s) }
    }

    private suspend fun cut(s: StripSlice): Bitmap? {
        val p = page(s.page) ?: return null
        val b = withContext(Dispatchers.IO) { runCatching {
            val r = Rect(0, s.top, p.w, minOf(s.bottom, p.h))
            if (p.region != null) p.region.decodeRegion(r, BitmapFactory.Options().apply { inSampleSize = if (p.w >= screenWidth * 3) 2 else 1 })
            else Bitmap.createBitmap(p.whole!!, 0, r.top, r.width(), r.height())
        }.getOrNull() } ?: return null
        bits.put(s.key, b); return b
    }

    fun close() { closed = true; synchronized(open) { open.clear() }; bits.evictAll() }
}

/** Where a strip was left inside a page (0..1 of its height), kept on this phone. */
internal object StripPlace {
    private fun sp(ctx: Context) = ctx.getSharedPreferences("reader_strip", Context.MODE_PRIVATE)
    fun get(ctx: Context, iid: String, page: Int): Float = sp(ctx).getString(iid, null)?.split(':')?.takeIf { it.size == 2 && it[0] == "$page" }?.get(1)?.toFloatOrNull()?.coerceIn(0f, 1f) ?: 0f
    fun put(ctx: Context, iid: String, page: Int, at: Float) { val s = sp(ctx); s.edit().apply { if (s.all.size > 400) clear() }.putString(iid, "$page:$at").apply() }
}

/**
 * The strip itself. [page] is the page the rest of the reader believes in; a change that did not come from scrolling (slider,
 * page marks) scrolls there. Tap the top or bottom quarter to move most of a screen, the middle for the bars. Keep pulling at the
 * end for the next chapter, at the top for the one before. Pinch or double tap to zoom.
 */
@Composable
internal fun StripView(doc: PageDoc, iid: String, page: Int, onPage: (Int) -> Unit, onBars: () -> Unit, onNext: () -> Unit, onPrev: () -> Unit, modifier: Modifier = Modifier) {
    val ctx = androidx.compose.ui.platform.LocalContext.current
    val scope = rememberCoroutineScope()
    BoxWithConstraints(modifier.fillMaxSize().clipToBounds()) {
        val w = constraints.maxWidth.toFloat(); val screenH = constraints.maxHeight.toFloat(); val dens = LocalDensity.current
        val pages = remember(doc) { StripPages(doc, constraints.maxWidth) }
        DisposableEffect(pages) { onDispose { pages.close() } }
        val sizes = pages.sizes.toMap()
        val slices = remember(sizes, doc) { (0 until doc.count).flatMap { i -> sizes[i]?.let { slicesOf(i, it.second) } ?: listOf(StripSlice(i, 0, 0, 0)) } }
        val now by rememberUpdatedState(slices)
        val list = rememberLazyListState(initialFirstVisibleItemIndex = page)
        var zoom by remember { mutableFloatStateOf(1f) }
        var panX by remember { mutableFloatStateOf(0f) }
        var reported by remember(doc) { mutableIntStateOf(-1) }
        fun height(s: StripSlice, z: Float = zoom): Int = sizes[s.page]?.let { (pw, _) -> stripEdge(s.bottom, pw, w * z) - stripEdge(s.top, pw, w * z) } ?: (screenH * .9f).toInt()

        // go to a page (opening, slider): its own size first, so it opens at the right spot
        LaunchedEffect(doc, page) {
            if (page == reported) return@LaunchedEffect
            val opening = reported < 0
            for (i in listOf(page, page - 1, page + 1)) pages.measure(i)
            androidx.compose.runtime.withFrameNanos { }
            val at = if (opening) StripPlace.get(ctx, iid, page) else 0f
            val mine = now.filter { it.page == page }; val h = pages.sizes[page]?.second ?: 0
            val s = mine.lastOrNull { it.top <= at * h } ?: mine.firstOrNull() ?: return@LaunchedEffect
            val off = pages.sizes[page]?.let { (pw, ph) -> stripEdge((at * ph).toInt(), pw, w * zoom) - stripEdge(s.top, pw, w * zoom) } ?: 0
            list.scrollToItem(now.indexOf(s).coerceAtLeast(0), off.coerceAtLeast(0)); reported = page
        }
        // what is on screen: report the page, keep the place, read ahead
        LaunchedEffect(doc) {
            snapshotFlow { Triple(list.firstVisibleItemIndex, list.firstVisibleItemScrollOffset / 200, now.size) }.collect {
                if (reported < 0) return@collect
                val info = list.layoutInfo; val mid = (info.viewportStartOffset + info.viewportEndOffset) / 2
                val seen = info.visibleItemsInfo; val cur = now.getOrNull((seen.firstOrNull { it.offset <= mid && it.offset + it.size > mid } ?: seen.firstOrNull() ?: return@collect).index) ?: return@collect
                if (cur.page != reported) { reported = cur.page; onPage(cur.page) }
                now.getOrNull(list.firstVisibleItemIndex)?.takeIf { it.page == cur.page }?.let { s -> pages.sizes[s.page]?.let { (pw, ph) ->
                    StripPlace.put(ctx, iid, s.page, ((s.top + list.firstVisibleItemScrollOffset * pw / (w * zoom)) / ph).coerceIn(0f, 1f)) } }
                val at = now.indexOf(cur)
                launch {
                    for (i in listOf(cur.page + 1, cur.page - 1, cur.page + 2)) pages.measure(i)
                    for (i in at + 1..at + 3) now.getOrNull(i)?.let { pages.load(it) }; now.getOrNull(at - 1)?.let { pages.load(it) }
                }
            }
        }
        var pull by remember(doc) { mutableFloatStateOf(0f) }; var done by remember(doc) { mutableStateOf(false) }
        val need = with(dens) { 110.dp.toPx() }
        val ends = remember(doc) { object : NestedScrollConnection {
            override fun onPostScroll(consumed: Offset, available: Offset, source: NestedScrollSource): Offset {
                if (source != NestedScrollSource.UserInput || done || reported < 0) return Offset.Zero
                pull = if (consumed.y != 0f) 0f else pull + available.y
                if (pull < -need) { done = true; onNext() } else if (pull > need) { done = true; pull = 0f; onPrev() }
                return Offset.Zero
            }
            override suspend fun onPostFling(consumed: androidx.compose.ui.unit.Velocity, available: androidx.compose.ui.unit.Velocity): androidx.compose.ui.unit.Velocity { if (!done) pull = 0f; return androidx.compose.ui.unit.Velocity.Zero }
        } }
        fun zoomTo(z: Float, c: Offset) {
            val nz = z.coerceIn(1f, 4f); val f = nz / zoom; if (f == 1f) return
            val lim = (nz - 1f) * w / 2f; panX = ((c.x - w / 2f) * (1 - f) + panX * f).coerceIn(-lim, lim)
            // asked for at the next layout, when the slices have their new height: the spot under the fingers stays there
            val to = (list.firstVisibleItemScrollOffset + c.y) * f - c.y; zoom = nz; list.requestScrollToItem(list.firstVisibleItemIndex, to.toInt())
        }
        LazyColumn(Modifier.fillMaxSize().nestedScroll(ends)
            .pointerInput(doc) { detectTapGestures(onDoubleTap = { o -> zoomTo(if (zoom > 1.05f) 1f else 2f, o) }) { o ->
                when { o.y > size.height * .75f -> scope.launch { list.animateScrollBy(size.height * .8f) }
                    o.y < size.height * .25f -> scope.launch { list.animateScrollBy(-size.height * .8f) }
                    else -> onBars() } } }
            .pointerInput(doc) { awaitEachGesture {
                awaitFirstDown(requireUnconsumed = false, pass = androidx.compose.ui.input.pointer.PointerEventPass.Initial)
                do {
                    val ev = awaitPointerEvent(androidx.compose.ui.input.pointer.PointerEventPass.Initial)      // before the list scrolls
                    if (ev.changes.count { it.pressed } >= 2) { zoomTo(zoom * ev.calculateZoom(), ev.calculateCentroid()); val p = ev.calculatePan()
                        val lim = (zoom - 1f) * w / 2f; panX = (panX + p.x).coerceIn(-lim, lim); list.dispatchRawDelta(-p.y); ev.changes.forEach { it.consume() } }
                    else if (zoom > 1.05f) { val lim = (zoom - 1f) * w / 2f; panX = (panX + ev.calculatePan().x).coerceIn(-lim, lim) }
                } while (ev.changes.any { it.pressed })
            } }, state = list) {
            items(slices, key = { it.key }, contentType = { 0 }) { s ->
                var b by remember(s) { mutableStateOf(pages.ready(s)) }
                var tries by remember(s.page) { mutableIntStateOf(0) }
                LaunchedEffect(s, tries) { if (s.bottom == 0) pages.measure(s.page, tries > 0) else if (b == null) { b = pages.load(s); if (b == null) pages.failed[s.page] = true } }
                Box(Modifier.fillMaxWidth().height(with(dens) { height(s).toDp() }).clipToBounds(), contentAlignment = Alignment.Center) {
                    val pic = b
                    if (pic != null) Image(pic.asImageBitmap(), null, Modifier.requiredWidth(with(dens) { (w * zoom).toDp() }).fillMaxHeight().graphicsLayer { translationX = panX }, contentScale = ContentScale.FillBounds)
                    else if (pages.failed[s.page] == true && s.index == 0) Column(horizontalAlignment = Alignment.CenterHorizontally) {
                        Text("Page ${s.page + 1} could not be loaded", color = Color.White, fontSize = 13.sp)
                        OutlinedButton(onClick = { pages.failed.remove(s.page); tries++ }) { Text("Try again") }
                    }
                }
            }
            item(key = "end") { Box(Modifier.fillMaxWidth().height(150.dp).clickable { if (!done) { done = true; onNext() } }, contentAlignment = Alignment.Center) {
                Text(if (pull < 0) "Keep pulling for the next chapter" else "End of the chapter · pull up or tap for the next one", color = Color.White.copy(alpha = .75f), fontSize = 13.sp) } }
        }
    }
}
