package dev.homelab.phone

import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import org.json.JSONObject

/**
 * Server › Storage on every device (2026-12-17, owner picks 1, 2, 3, 4; approved preview "Storage"):
 * one bar per device (the server's disks, each phone that keeps things for it, each retro handheld), the low-space
 * warning, where new things go (the existing relay switches + watched leaving + the phone's reserve), what each series
 * takes on this phone, and the watched episodes that left it (Bring back, 7 days).
 */

private val P get() = ThemeState.palette

@Composable
fun StorageUnitsScreen(id: String, nav: NavHostController) {
    val ctx = LocalContext.current
    val r = rememberRunner()
    var phones by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var handhelds by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var tick by remember { mutableIntStateOf(0) }
    LaunchedEffect(id, tick) {
        r.run {
            phones = Repo.phoneStorage(id)?.optJSONArray("devices").objects()
            handhelds = runCatching { Repo.retroDevices(id)?.optJSONArray("devices").objects() }.getOrDefault(emptyList())
        }
    }
    val ovs by Repo.overviews.collectAsState()
    val ov = ovs[id]
    Column(Modifier.fillMaxSize()) {
        HlBackHeader("Storage", { nav.popBackStack() }, kicker = "Server // every device")
        Column(Modifier.verticalScroll(rememberScrollState()).padding(horizontal = 16.dp).padding(bottom = 16.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp)) {
            if (PhoneSpace.low(ctx)) Panel { PanelHead("Phone almost full", null, Warn); Lbl(PhoneSpace.lowText(ctx)) }
            r.error?.let { ErrorFix(it) }

            // ---- one bar per device
            Panel {
                ov?.disks.orEmpty().filter { !it.mount.startsWith("/boot") && !it.mount.startsWith("/run") && !it.mount.startsWith("/snap") && it.total > 0 }
                    .sortedByDescending { it.total }.take(3).forEach { d ->
                        val free = d.total * (100 - d.percent) / 100
                        UnitBar(d.label, "${bytesLabel(free)} free",
                            d.percent / 100f, 0f, if (d.percent >= 90) Warn else P.acc)
                    }
                val me = Repo.prefs.deviceId
                val mine = phones.firstOrNull { it.optString("device") == me }
                UnitBar("This phone", "${bytesLabel(PhoneSpace.free(ctx))} free",
                    1f - PhoneSpace.free(ctx).toFloat() / PhoneSpace.total(ctx).coerceAtLeast(1),
                    (mine?.optLong("used_by_homelab") ?: 0L).toFloat() / PhoneSpace.total(ctx).coerceAtLeast(1),
                    if (PhoneSpace.low(ctx)) Warn else P.acc)
                phones.filter { it.optString("device") != me && it.optLong("total") > 0 }.forEach { p ->
                    val t = p.optLong("total"); val f = p.optLong("free")
                    UnitBar(p.optString("name"), "${bytesLabel(f)} free · ${retroAgo(p.optLong("at"))}",
                        1f - f.toFloat() / t, p.optLong("used_by_homelab").toFloat() / t, P.acc)
                }
                handhelds.forEach { h ->
                    val rp = h.optJSONObject("report") ?: return@forEach
                    val t = rp.optLong("total"); val f = rp.optLong("free")
                    if (t > 0) UnitBar(h.optString("name"), "${bytesLabel(f)} free · ${retroAgo(rp.optLong("at"))}", 1f - f.toFloat() / t, 0f, P.acc2)
                }
                Lbl("Darker part of a phone's bar: what it keeps for the Homelab.")
            }

            // ---- where new things go (rules)
            GroupLbl("Where new things go")
            Panel {
                PhoneStorageSwitches(id, listOf("anime", "manga"))
                var leave by remember { mutableStateOf(Away.leaveWatched(ctx)) }
                SwitchRow("Watched episodes leave this phone", "2 days after you watch them. Each one can be brought back for 7 days.", leave) {
                    leave = it; Away.setLeaveWatched(ctx, it)
                }
                PhoneSpace.sdDir(ctx)?.let { sd ->
                    var useSd by remember { mutableStateOf(PhoneSpace.useSd(ctx)) }
                    SwitchRow("Save new downloads to the SD card", "${bytesLabel(sd.usableSpace)} free on the card. What is already on the phone stays where it is.", useSd) {
                        useSd = it; PhoneSpace.setUseSd(ctx, it)
                    }
                }
                var reserve by remember { mutableIntStateOf(PhoneSpace.reserveGb(ctx)) }
                Lbl("Stop moving things here when less than this is free:")
                ChipRow { listOf(4, 8, 16, 32).forEach { gb -> HlChip("$gb GB", reserve == gb) { reserve = gb; PhoneSpace.setReserveGb(ctx, gb) } } }
                Lbl("Each manga's page has its own \"Relay to phone\" switch; a series' own choice wins over these.")
            }

            // ---- what each series takes on this phone (pick 3)
            val me = Repo.prefs.deviceId
            val series = phones.firstOrNull { it.optString("device") == me }?.optJSONArray("series").objects().sortedByDescending { it.optLong("bytes") }
            if (series.isNotEmpty()) {
                GroupLbl("On this phone, by series")
                Panel {
                    series.take(40).forEach { s ->
                        val title = s.optString("title")
                        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                            Column(Modifier.weight(1f)) {
                                Text(title, fontSize = 13.sp, fontWeight = FontWeight.SemiBold, maxLines = 1, overflow = TextOverflow.Ellipsis)
                                Lbl("${s.optInt("n")} ${s.optString("kind")} · ${bytesLabel(s.optLong("bytes"))}")
                            }
                            if (s.optString("kind") == "episodes") {
                                var keep by remember(title) { mutableStateOf(Away.keepsWatched(ctx, title)) }
                                HlChip(if (keep) "Keeps watched" else "Watched leave", keep) { keep = !keep; Away.setKeepsWatched(ctx, title, keep) }
                            }
                        }
                    }
                }
            }

            // ---- weekly clean-up suggestions (phone-only pick 8)
            val clean = remember(tick) { PhoneSpace.cleanupSuggestions(ctx).filter { it.server == id } }
            if (clean.isNotEmpty()) {
                GroupLbl("Could go to free space")
                Panel {
                    Lbl("${clean.size} episodes you watched or kept over 60 days without watching · ${bytesLabel(clean.sumOf { it.size })}")
                    clean.take(8).forEach { e -> Lbl("· ${e.title} (${bytesLabel(e.size)})") }
                    HlButton("Remove these (Bring back works for 7 days)", small = true) { OfflineBulk.run(ctx, "Removing ${clean.size}", { tick++ }) { PhoneSpace.cleanUp(ctx, clean); "Removed ${clean.size} from this phone." } }
                }
            }

            // ---- watched that left (pick 4)
            val left = remember(tick) { PhoneSpace.left(ctx).filter { it.optString("server") == id }.sortedByDescending { it.optLong("at") } }
            if (left.isNotEmpty()) {
                GroupLbl("Left this phone (watched)")
                Panel {
                    left.take(30).forEach { o ->
                        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                            Column(Modifier.weight(1f)) {
                                Text(o.optString("title"), fontSize = 13.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
                                Lbl("${bytesLabel(o.optLong("size"))} · ${retroAgo(o.optLong("at") / 1000)}")
                            }
                            HlButton("Bring back", small = true) {
                                val err = PhoneSpace.bringBack(ctx, o)
                                android.widget.Toast.makeText(ctx, err ?: "Coming back to this phone", android.widget.Toast.LENGTH_SHORT).show()
                                tick++
                            }
                        }
                    }
                }
            }
        }
    }
}

/** One device: a rounded bar, filled by what is used; [homelab] the part kept for the Homelab, drawn stronger. */
@Composable
private fun UnitBar(name: String, right: String, used: Float, homelab: Float, color: Color) {
    Column(Modifier.padding(vertical = 4.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Row {
            Text(name, fontSize = 13.sp, fontWeight = FontWeight.SemiBold, color = P.text, modifier = Modifier.weight(1f), maxLines = 1, overflow = TextOverflow.Ellipsis)
            Text(right, fontSize = 12.sp, color = if (color == Warn) Warn else P.mute)
        }
        Box(Modifier.fillMaxWidth().height(8.dp).clip(RoundedCornerShape(4.dp)).background(P.fill)) {
            Box(Modifier.fillMaxWidth(used.coerceIn(0f, 1f)).fillMaxHeight().clip(RoundedCornerShape(4.dp)).background(color.copy(alpha = .45f)))
            if (homelab > 0f) Box(Modifier.fillMaxWidth(homelab.coerceIn(0f, used.coerceIn(0f, 1f))).fillMaxHeight()
                .clip(RoundedCornerShape(4.dp)).background(color))
        }
    }
}

/** Home: shown only when this phone is nearly full (pick 1). */
@Composable
fun LowSpaceCard(id: String, nav: NavHostController) {
    val ctx = LocalContext.current
    if (!PhoneSpace.low(ctx)) return
    Panel(onClick = { nav.navigate("phonestorage/" + android.net.Uri.encode(id)) }) {
        PanelHead("Phone almost full", null, Warn)
        Lbl(PhoneSpace.lowText(ctx))
    }
}
