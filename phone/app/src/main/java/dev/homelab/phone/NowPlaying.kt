package dev.homelab.phone

import android.net.Uri
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.detectDragGestures
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import kotlinx.coroutines.delay
import kotlin.math.abs

/** A thin bar on every screen while a book is read aloud or an audiobook plays - tap to go back to the book;
 *  play/pause and stop right there. Hidden in the reader itself. */
@Composable
fun NowPlayingBar(nav: NavHostController, route: String?) {
    val st by Playback.state.collectAsState()   // music now appears on the very first play, no page change needed
    val on by ReadAloud.listening.collectAsState()
    val paused by ReadAloud.paused.collectAsState()
    val key by ReadAloud.bookKey.collectAsState()
    val title by ReadAloud.title.collectAsState()
    val audio by ReadAloud.isAudioFile.collectAsState()
    val sleepAt by ReadAloud.sleepAt.collectAsState()
    if (!on || key == null) { MusicNowPlaying(nav, route, st); return }   // one bar for books AND music
    if (route?.startsWith("read/") == true) return
    val ctx = LocalContext.current
    val p = ThemeState.palette
    val (sid, iid) = key!!.split("|", limit = 2).let { it[0] to it.getOrElse(1) { "" } }
    val card = if (p.glass) p.surf.copy(alpha = .78f) else if (p.round) (if (p.dark) p.surf2 else p.text) else p.surf
    val ink = if (p.round && !p.dark && !p.glass) p.bg else p.text
    val sub = if (p.round && !p.dark && !p.glass) p.bg.copy(alpha = .75f) else p.mute
    Row(Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 6.dp).clip(RoundedCornerShape(if (p.round) 16.dp else 0.dp)).background(card)
        .clickable { nav.navigate("read/${Uri.encode(sid)}/books/${Uri.encode(iid)}") }
        .padding(horizontal = 12.dp, vertical = 10.dp), verticalAlignment = Alignment.CenterVertically) {
        Box(Modifier.size(38.dp).clip(RoundedCornerShape(8.dp)).background(ThemeState.tint(1).first.takeIf { p.tints.isNotEmpty() } ?: Color(0xFF2B5D4F)))
        Column(Modifier.weight(1f).padding(horizontal = 12.dp)) {
            Text(title, color = ink, fontSize = 14.sp, fontWeight = FontWeight.SemiBold, maxLines = 1, overflow = TextOverflow.Ellipsis)
            Text((if (audio) "Audiobook" else "Read aloud") + (if (paused) " · paused" else "") +
                (if (sleepAt > 0) " · sleep in ${(sleepAt - System.currentTimeMillis()) / 60_000 + 1} min" else ""), color = sub, fontSize = 12.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
        }
        Box(Modifier.size(40.dp).clip(RoundedCornerShape(20.dp)).background(if (p.round && !p.dark) p.bg else p.acc).clickable { ReadAloud.togglePause(ctx) }
            .semantics { contentDescription = if (paused) "Play" else "Pause" }, contentAlignment = Alignment.Center) {
            Text(if (paused) "▶" else "❚❚", color = if (p.round && !p.dark) p.text else p.bg, fontSize = 14.sp, fontWeight = FontWeight.Bold)
        }
        Box(Modifier.size(40.dp).clip(RoundedCornerShape(20.dp)).clickable { ReadAloud.stop(ctx) }.semantics { contentDescription = "Stop" },
            contentAlignment = Alignment.Center) { IconText("✕", color = sub, fontSize = 14.sp) }
    }
}

/** Only an active music session (and not the full player route) needs the 500 ms progress ticker. */
internal fun musicBarActive(kind: String, route: String?): Boolean =
    kind == "music" && route?.startsWith("play/") != true

/** A paused bar costs no coroutine; a bar on the full player page never ticks. */
internal fun musicBarTicker(st: PlayState, route: String?): Boolean =
    st.playing && musicBarActive(st.kind, route)

/** Spotify-like mini bar: cover-tinted card, cover art, "Title • Artist", output line, playlist toggle,
 *  a big play/pause icon, ✕ to stop and close, and a 2 dp progress line. Tap opens the player, swipe changes track or stops. */
@Composable
private fun MusicNowPlaying(nav: NavHostController, route: String?, st: PlayState) {
    val song = st.current ?: return
    if (!musicBarActive(st.kind, route)) return
    if (musicBarTicker(st, route)) LaunchedEffect(Unit) {
        while (true) { delay(500L); Playback.tickPosition() }
    }
    val ctx = LocalContext.current
    val p = ThemeState.palette
    var tint by remember(song.id) { mutableStateOf<Int?>(null) }
    var connect by remember { mutableStateOf(false) }
    val inList by Playback.inPlaylist.collectAsState()
    val output by Playback.outputDevice.collectAsState()
    LaunchedEffect(song.id) { Playback.refreshInPlaylist() }
    // Glass orbit (idea 2, smarter dock): a frosted pill floating above the dock, tinted by the cover; the sky follows it
    val card = tint?.let { Color(it).copy(alpha = if (p.glass) .72f else 1f) } ?: if (p.glass) p.surf.copy(alpha = .75f) else p.surf2
    LaunchedEffect(tint) { tint?.let { SkyTint.color = Color(it) } }
    val ink = Color.White
    val sub = Color.White.copy(alpha = 0.78f)
    Box(Modifier.fillMaxWidth().padding(horizontal = if (p.glass) 12.dp else 8.dp, vertical = 4.dp).height(64.dp)
        .clip(RoundedCornerShape(if (p.glass) 22.dp else 10.dp)).background(card)
        .clickable { nav.navigate("play/${Uri.encode(Playback.serverId)}/music/${Uri.encode(song.id)}") }
        .pointerInput(song.id) {
            var dx = 0f
            var dy = 0f
            detectDragGestures(onDragStart = { dx = 0f; dy = 0f }, onDragEnd = {
                if (abs(dx) > 48f) Playback.skip(ctx, forward = dx < 0)
                else if (dy > 64f) Playback.stop(ctx)
                dx = 0f; dy = 0f
            }, onDragCancel = { dx = 0f; dy = 0f }) { _, drag -> dx += drag.x; dy += drag.y }
        }) {
        Row(Modifier.fillMaxWidth().padding(horizontal = 8.dp, vertical = 8.dp),
            verticalAlignment = Alignment.CenterVertically) {
            SongArt(Playback.serverId, song.id, song.title, Modifier.size(48.dp), corner = 6.dp,
                onTint = { tint = it })
            Spacer(Modifier.width(8.dp))
            Column(Modifier.weight(1f)) {
                Text("${song.title} • ${musicArtist(song)}", color = ink, fontSize = 14.sp,
                    fontWeight = FontWeight.SemiBold, maxLines = 1, overflow = TextOverflow.Ellipsis)
                if (output != "This phone") {
                    IconText("📺 $output", color = p.acc, fontSize = 11.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
                }
            }
            Box(Modifier.size(30.dp).clickable { connect = true }
                .semantics { contentDescription = "Connect to a device" }, contentAlignment = Alignment.Center) {
                IconText("📺", color = sub, fontSize = 15.sp)
            }
            Box(Modifier.size(30.dp).clickable { Playback.toggleInPlaylist() }
                .semantics { contentDescription = if (inList) "Remove from playlist" else "Add to playlist" },
                contentAlignment = Alignment.Center) {
                IconText(if (inList) "✓" else "＋", color = sub, fontSize = 18.sp)
            }
            Box(Modifier.size(40.dp).clickable { Playback.toggle(ctx) }
                .semantics { contentDescription = if (st.playing) "Pause" else "Play" }, contentAlignment = Alignment.Center) {
                IconText(if (st.playing) "❚❚" else "▶", color = ink, fontSize = 28.sp, lineHeight = 34.sp, fontWeight = FontWeight.Bold)
            }
            // 2026-12-01 (owner: "a way to remove the music bar when done"): stop and close; swipe down still works.
            Box(Modifier.size(30.dp).clickable { Playback.stop(ctx) }
                .semantics { contentDescription = "Stop and close" }, contentAlignment = Alignment.Center) {
                IconText("✕", color = sub, fontSize = 16.sp)
            }
        }
        val fraction = if (st.durationMs > 0) (st.positionMs.toFloat() / st.durationMs).coerceIn(0f, 1f) else 0f
        Box(Modifier.fillMaxWidth().height(2.dp).align(Alignment.BottomCenter)
            .background(Color.White.copy(alpha = 0.25f))) {
            Box(Modifier.fillMaxWidth(fraction).height(2.dp).background(Color.White))
        }
    }
    if (connect) MusicConnectSheet(Playback.serverId) { connect = false }
}
