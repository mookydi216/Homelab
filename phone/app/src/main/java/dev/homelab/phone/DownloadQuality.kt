package dev.homelab.phone

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.padding
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import kotlinx.coroutines.delay
import org.json.JSONObject
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp

/**
 * Download quality (owner request 2026-11-29): one picker on every "Add & download" place and a
 * device default in Settings → Downloads. The server maps it to a Sonarr/Radarr profile and tells the
 * normalizer what to do after import:
 *  - compact  = 1080p, re-encoded to H.264 CRF 24 (≤ 8 Mbps) — series/anime default
 *  - uhd      = 2K/4K, re-encoded at its own resolution with HEVC — film default
 *  - original = 2K/4K, never re-encoded (the old "Higher quality" box)
 */
private val P get() = ThemeState.palette

object DownloadQuality {
    const val COMPACT = "compact"
    const val UHD = "uhd"
    const val ORIGINAL = "original"
    val ALL = listOf(COMPACT, UHD, ORIGINAL)

    fun default(film: Boolean): String {
        val fallback = if (film) UHD else COMPACT
        val v = runCatching { Repo.prefs.dlQuality(film) }.getOrNull() ?: fallback
        return if (v in ALL) v else fallback
    }

    fun setDefault(film: Boolean, q: String) {
        if (q in ALL) runCatching { Repo.prefs.setDlQuality(film, q) }
    }

    fun label(q: String) = when (q) {
        COMPACT -> "Compact 1080p"
        UHD -> "2K/4K compact"
        ORIGINAL -> "Original"
        else -> q
    }

    fun hint(q: String) = when (q) {
        COMPACT -> "1080p H.264, shrunk after download (~0.3 GB per episode, ~2 GB per film)"
        UHD -> "Keeps 2K/4K, shrunk with HEVC after download (about half the size)"
        ORIGINAL -> "Keeps the download exactly as it is: biggest files, never shrunk"
        else -> ""
    }

    /** Text added to the "Added …" confirmation. */
    fun suffix(q: String) = when (q) {
        ORIGINAL -> " at Original quality"
        UHD -> " at 2K/4K"
        else -> ""
    }
}

/** Three chips + one line saying what the choice means. */
@Composable
fun QualityPicker(quality: String, onChange: (String) -> Unit, modifier: Modifier = Modifier) {
    Column(modifier.padding(top = 4.dp)) {
        ChipRow { DownloadQuality.ALL.forEach { q -> HlChip(DownloadQuality.label(q), quality == q) { onChange(q) } } }
        Text(DownloadQuality.hint(quality), fontSize = 11.sp, color = P.mute)
    }
}

/**
 * Server space saver (Drives & mirror page): what the library re-encoder is doing, how much it saved,
 * and the cleanup of torrent copies Sonarr/Radarr already imported. "Check" is a dry run; "Delete"
 * asks first and only removes finished torrents whose every video has a verified library copy.
 */
@Composable
fun SpaceSaverPanel(id: String) {
    val r = rememberRunner()
    val confirm = rememberConfirm()
    var st by keptState<JSONObject?>("DownloadQuality.SpaceSaverPanel.st:$id", null)
    var rec by keptState<JSONObject?>("DownloadQuality.SpaceSaverPanel.rec:$id", null)
    var ab by keptState<JSONObject?>("DownloadQuality.SpaceSaverPanel.ab:$id", null)   // 2026-12-18: audiobooks
    var plan by keptState<JSONObject?>("DownloadQuality.SpaceSaverPanel.plan:$id", null)
    var busy by remember { mutableStateOf(false) }
    var tick by remember { mutableIntStateOf(0) }
    LaunchedEffect(id, tick) {
        runCatching { st = Repo.mediaNormalizeStatus(id) }
        runCatching { rec = Repo.mediaReclaimStatus(id) }
        runCatching { ab = Repo.audiobookSize(id) }
    }
    LaunchedEffect(id) { while (true) { delay(30_000); tick++ } }
    val s = st ?: return
    Panel {
        PanelHead("Space saver", when {
            s.optBoolean("paused") -> "paused while you watch"
            s.optBoolean("busy") -> "shrinking"
            else -> "idle" }, P.acc)
        s.optString("encoder").takeIf { it.isNotBlank() }?.let { Lbl("Encoder: $it", mono = true) }
        val cur = s.optString("current")
        if (cur.isNotBlank()) Lbl("Now: " + cur.substringAfterLast('/'), mono = true)
        Lbl("Series/anime → 1080p H.264 · films → own resolution (up to 4K) HEVC", mono = true)
        Lbl("${s.optInt("processed")} files checked · ${bytesLabel(s.optLong("saved_bytes"))} saved", mono = true)
        val q = s.optJSONArray("candidates")
        if (q != null && q.length() > 0) Lbl("Next: " + (0 until q.length()).joinToString(", ") {
            q.optJSONObject(it).optString("path").substringAfterLast('/').take(40) }, mono = true)
        ab?.let { a ->   // 2026-12-18 (owner: "the same quality reduction for the audiobooks")
            Text("Audiobooks", fontSize = 12.sp, color = P.text, modifier = Modifier.padding(top = 8.dp))
            Lbl(if (!a.optBoolean("enabled")) "Off" else if (a.optBoolean("busy")) "Shrinking: ${a.optString("current")}"
                else "64 kbps mono (speech sounds the same) · every 15 min", mono = true)
            Lbl("${a.optInt("converted")} files shrunk · ${bytesLabel(a.optLong("saved_bytes"))} saved" +
                (if (a.optInt("failed") > 0) " · ${a.optInt("failed")} left as they were" else ""), mono = true)
            val last = a.optJSONArray("last")
            if (last != null && last.length() > 0) {
                val e = last.optJSONObject(last.length() - 1)
                Lbl("Last: ${e.optString("file").take(40)} · ${bytesLabel(e.optLong("before"))} → ${bytesLabel(e.optLong("after"))}", mono = true)
            }
            HlButton("Shrink audiobooks now", small = true, enabled = a.optBoolean("enabled") && !a.optBoolean("busy"),
                modifier = Modifier.padding(top = 4.dp)) { r.run { Repo.audiobookSizeRun(id); tick++ } }
        }
        val rc = rec
        if (rc != null) {
            Text("Torrent copies already in the library", fontSize = 12.sp, color = P.text, modifier = Modifier.padding(top = 8.dp))
            Lbl(if (rc.optBoolean("enabled")) "Deleted automatically every hour after import; joined audiobooks replace their chapter files daily"
                else "Automatic delete is off; check and delete by hand below", mono = true)
            if (rc.optLong("freed_bytes") > 0) Lbl("Freed so far: ${bytesLabel(rc.optLong("freed_bytes"))}", mono = true)
            plan?.let { pl ->
                val n = pl.optJSONArray("removed")?.length() ?: 0
                Lbl(if (pl.optBoolean("dry")) "$n torrents could go · ${bytesLabel(pl.optLong("freed_bytes"))}"
                    else "Deleted $n torrents · ${bytesLabel(pl.optLong("freed_bytes"))} freed", mono = true)
            }
            r.error?.let { ErrorFix(it) }
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.padding(top = 6.dp)) {
                HlButton(if (busy) "Checking…" else "Check", small = true, enabled = !busy) {
                    busy = true
                    r.run { try { plan = Repo.mediaReclaim(id, dry = true) } finally { busy = false } }
                }
                val ready = plan?.takeIf { it.optBoolean("dry") }?.optJSONArray("removed")?.length() ?: 0
                HlButton("Delete $ready copies", small = true, enabled = !busy && ready > 0) {
                    confirm.ask("Delete $ready torrent copies (${bytesLabel(plan?.optLong("freed_bytes") ?: 0)})? " +
                        "The library copies stay; these torrents stop seeding.") {
                        busy = true
                        r.run { try { plan = Repo.mediaReclaim(id, dry = false); tick++ } finally { busy = false } }
                    }
                }
            }
        }
    }
}
