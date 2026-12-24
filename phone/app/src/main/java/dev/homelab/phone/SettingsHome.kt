package dev.homelab.phone

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.IntrinsicSize
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp

private val P get() = ThemeState.palette

/** The first page of Settings: what people change often is set right here, the rest are tiles that show how they are set now. */
@Composable
internal fun SettingsHome(open: (String) -> Unit) {
    Column(Modifier.padding(top = 14.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
        LookCard(open)
        AlertsCard(open)
        TouchCard()
        SettingsTiles(open)
        GroupLbl("In other places")
        ChipRow {
            HlChip("📖 Reading", false) { open("group/{id}/read") }
            HlChip("🎬 Watching", false) { open("group/{id}/watch") }
            HlChip("⤓ Downloads", false) { open("downloadshub/{id}") }
            HlChip("🖥 Server", false) { open("serversettings/{id}") }
            HlChip("📚 Guides", false) { open("guides") }
        }
    }
}

@Composable
private fun CardHead(icon: String, title: String, more: String? = null, onMore: () -> Unit = {}) {
    Row(Modifier.fillMaxWidth().heightIn(min = 40.dp), verticalAlignment = Alignment.CenterVertically) {
        IconBadge(icon, P.acc, 32.dp)
        Text(title, fontSize = 17.sp, fontWeight = FontWeight.SemiBold, color = P.text, maxLines = 1, overflow = TextOverflow.Ellipsis,
            modifier = Modifier.weight(1f).padding(start = 12.dp))
        if (more != null) Text("$more ›", fontSize = 14.sp, color = P.acc,
            modifier = Modifier.clip(RoundedCornerShape(10.dp)).clickable { Haptics.tap(); onMore() }.padding(horizontal = 8.dp, vertical = 10.dp))
    }
}

/** One choice out of a few, all in sight. */
@Composable
private fun Choice(options: List<String>, picked: Int, onPick: (Int) -> Unit) {
    val shape = pillShape()
    Row(Modifier.fillMaxWidth().height(IntrinsicSize.Min).clip(shape).background(P.fill).padding(3.dp)) {
        options.forEachIndexed { i, label ->
            val on = i == picked
            Box(Modifier.weight(1f).fillMaxHeight().heightIn(min = 38.dp).clip(shape).background(if (on) P.acc else Color.Transparent)
                .clickable { Haptics.tap(); onPick(i) }.semantics { selected = on }.padding(horizontal = 4.dp, vertical = 6.dp), contentAlignment = Alignment.Center) {
                Text(label, fontSize = 13.sp, fontWeight = if (on) FontWeight.SemiBold else FontWeight.Normal, color = if (on) P.bg else P.text,
                    textAlign = TextAlign.Center, maxLines = 1, overflow = TextOverflow.Ellipsis)
            }
        }
    }
}

@Composable
private fun LookCard(open: (String) -> Unit) = Panel {
    val ctx = LocalContext.current
    CardHead(PIco.APPS, "Look", "Colours") { open("theme") }
    Row(Modifier.fillMaxWidth().padding(vertical = 8.dp).sideScroll(), horizontalArrangement = Arrangement.spacedBy(4.dp)) {
        AppTheme.entries.forEach { t -> LookDot(t, ExtrasTheme.active == null && ThemeState.theme == t) { ThemeState.set(ctx, t) } }
    }
    val modes = listOf(ThemeMode.SYSTEM to "Phone's", ThemeMode.LIGHT to "Light", ThemeMode.DARK to "Dark", ThemeMode.BLACK to "Black")
    Choice(modes.map { it.second }, modes.indexOfFirst { it.first == ThemeState.mode }) { ThemeState.setMode(ctx, modes[it].first) }
    Spacer(Modifier.height(8.dp))
    Choice(TextSize.steps.map { it.second }, TextSize.steps.indexOfFirst { it.first == TextSize.scale }) { TextSize.set(ctx, TextSize.steps[it].first) }
    Text("Text size", fontSize = 12.sp, color = P.mute, modifier = Modifier.padding(top = 4.dp, start = 6.dp))
}

/** A look as a small ball in its own colours. */
@Composable
private fun LookDot(look: AppTheme, on: Boolean, pick: () -> Unit) {
    val c = ThemeState.paletteOf(look)
    Column(Modifier.width(68.dp).clip(RoundedCornerShape(12.dp)).clickable { Haptics.tap(); pick() }
        .semantics { selected = on; contentDescription = look.label }.padding(vertical = 4.dp), horizontalAlignment = Alignment.CenterHorizontally) {
        Box(Modifier.size(46.dp).border(2.dp, if (on) P.acc else Color.Transparent, CircleShape).padding(4.dp).clip(CircleShape)
            .background(Brush.linearGradient(0f to c.bg, .48f to c.bg, .52f to c.acc, .76f to c.acc, .8f to c.acc2, 1f to c.acc2))
            .border(1.dp, P.text.copy(alpha = .25f), CircleShape))
        Text(look.label, fontSize = 11.sp, color = if (on) P.text else P.mute, maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.padding(top = 4.dp))
    }
}

@Composable
private fun AlertsCard(open: (String) -> Unit) = Panel {
    val ctx = LocalContext.current
    var how by remember { mutableIntStateOf(Repo.prefs.alerts) }
    CardHead(PIco.PULSE, "Notifications", "More") { open("alerts") }
    Spacer(Modifier.height(4.dp))
    Choice(listOf("Off", "15 min", "Instant", "Push"), how) { AlertService.choose(ctx, it); how = it; if (it == 3) open("alerts") }
    Text(ALERT_WAYS[how.coerceIn(ALERT_WAYS.indices)], fontSize = 12.sp, color = P.mute, modifier = Modifier.padding(top = 6.dp, start = 6.dp))
}

@Composable
private fun TouchCard() = Panel {
    val ctx = LocalContext.current
    CardHead(PIco.BOLT, "Vibration and sound")
    Spacer(Modifier.height(4.dp))
    Choice(listOf("Off", "Light", "Medium", "Strong"), Haptics.strength) { Haptics.set(ctx, it) }
    Row(Modifier.fillMaxWidth().padding(top = 6.dp).heightIn(min = 44.dp).clickable { FeelPrefs.switchSounds(!FeelPrefs.sounds) }, verticalAlignment = Alignment.CenterVertically) {
        Text("Soft sounds on taps", fontSize = 15.sp, color = P.text, modifier = Modifier.weight(1f).padding(start = 6.dp))
        HlSwitch(FeelPrefs.sounds) { FeelPrefs.switchSounds(it) }
    }
}

private class SettingsTile(val key: String, val icon: String, val title: String, val now: String)

@Composable
private fun SettingsTiles(open: (String) -> Unit) {
    val ctx = LocalContext.current
    val languages = remember { Lang.available(ctx).toMap() }
    val version = remember { runCatching { ctx.packageManager.getPackageInfo(ctx.packageName, 0).versionName }.getOrNull().orEmpty() }
    val skies = SkyPrefs.KINDS.filter { it.first in SkyPrefs.kinds }.map { Lang.tr(it.second) }
    val onOff = { on: Boolean -> if (on) "On" else "Off" }
    val tiles = listOf(
        SettingsTile("sky", PIco.CLOUD, "Sky and effects", if (P.backdrop == Backdrop.SPACE) skies.joinToString(" + ") else "Icons, covers"),
        SettingsTile("text", PIco.NOTES, "Language", when (Lang.choice) { "" -> "Same as the phone"; "en" -> "English"; else -> languages[Lang.choice] ?: Lang.choice }),
        SettingsTile("away", PIco.FOLDER, "Take it with you", onOff(Away.keepOn(ctx))),
        SettingsTile("alone", PIco.SCREEN, "Without the server", onOff(PhoneOnly.noServer)),
        SettingsTile("connection", PIco.NET, "Connection", if (Repo.prefs.autoTailscale) "Tailscale by itself" else "Tailscale by hand"),
        SettingsTile("shortcuts", PIco.MODULES, "Shortcuts", "NFC tags, widgets"),
        SettingsTile("updates", PIco.DOWNLOAD, "App updates", "Version $version"),
        SettingsTile("move", PIco.SEND, "New phone", "Move everything"),
    )
    Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
        tiles.chunked(2).forEach { pair ->
            Row(Modifier.height(IntrinsicSize.Min), horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                pair.forEach { t ->
                    Panel(Modifier.weight(1f).fillMaxHeight(), onClick = { Haptics.tap(); open(t.key) }) {
                        IconBadge(t.icon, P.acc, 36.dp)
                        Text(t.title, fontSize = 15.sp, fontWeight = FontWeight.SemiBold, color = P.text, maxLines = 2, overflow = TextOverflow.Ellipsis,
                            modifier = Modifier.padding(top = 10.dp))
                        Text(t.now, fontSize = 13.sp, color = P.mute, maxLines = 1, overflow = TextOverflow.Ellipsis)
                    }
                }
            }
        }
    }
}
