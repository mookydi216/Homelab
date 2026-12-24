package dev.homelab.phone

import androidx.compose.runtime.SideEffect
import androidx.compose.ui.layout.positionInRoot
import androidx.compose.ui.layout.onGloballyPositioned
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.layout.RowScope
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material3.Icon
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import kotlinx.coroutines.delay
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.foundation.gestures.detectDragGesturesAfterLongPress
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.draw.drawWithContent
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.PathEffect
import androidx.compose.ui.graphics.Shape
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.drawscope.scale
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.graphics.vector.PathParser
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.TextUnit
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.em
import androidx.compose.ui.unit.sp

// The app's own look (design/theme-*.png): a kicker + title header, bracket panels, segmented
// meters, a quick-action grid and a Base / Locate / Cloud / Command bar. Everything here reads the
// current palette, so each of the five looks keeps its own shape, lettering and colours.

private val P get() = ThemeState.palette

/** Field looks (Forest, Sand, Tactical): squared panels, spaced-out capitals. */
val fieldLook get() = !P.round

/** Labels in capitals on the field looks, as written on Basic / High-tech. */
fun caps(s: String) = if (fieldLook) s.uppercase() else s

private fun sp(field: Double, basic: Double = 0.02, ht: Double = 0.03): TextUnit =
    (if (fieldLook) field else if (P.glow) ht else basic).em

private val condensed = FontFamily(android.graphics.Typeface.create("sans-serif-condensed", android.graphics.Typeface.NORMAL))

/** Titles: condensed on Forest/Sand, monospace on Tactical, the system face on Basic/High-tech. */
val headFont: FontFamily get() = when { P.mono -> FontFamily.Monospace; fieldLook -> condensed; ReadType.active -> FontFamily.Serif; else -> FontFamily.Default }   // pick 49
val bodyFont: FontFamily get() = if (P.mono) FontFamily.Monospace else FontFamily.Default

fun panelShape(): Shape = RoundedCornerShape(if (!P.round) 0.dp else P.radius.dp)
fun pillShape(): Shape = RoundedCornerShape(if (P.round) 24.dp else 0.dp)

/** The filled-button / selected-chip colour (Tactical uses its orange). */
private val strong get() = if (P.mono) P.acc2 else P.acc
private val glowBrush get() = Brush.horizontalGradient(listOf(P.acc, P.acc2))

// ---------------------------------------------------------------------------- header

/** "HOMELAB // BASE" over "Servers", with square/round icon buttons on the right. */
@Composable
fun HlHeader(
    kicker: String, title: String,
    icon: ImageVector? = null, iconLabel: String = "", onIcon: (() -> Unit)? = null,
    // 2026-12-08 (owner: "fix the spacing in the top"): `lead` fills the empty left side of a header with no title (the
    // server pill), and `insets = false` when the page frame already keeps clear of the status bar (it was doubled)
    lead: (@Composable () -> Unit)? = null, insets: Boolean = true,
    actions: @Composable RowScope.() -> Unit = {},
) {
    if (P.round) {   // 2.91 Calm / Tonal: a big plain title; the kicker becomes a quiet line above it (no "Homelab //")
        val sub = kicker.split("//").map { it.trim() }.filter { it.isNotBlank() && !it.equals("Homelab", true) && !it.equals(title, true) }.joinToString(" · ")
        // 2026-12-06 (owner pick "big title that tucks away"): Glass orbit shrinks the title as the page scrolls
        val tuck = if (P.glass) TitleTuck.frac else 0f
        val bare = title.isBlank()
        Row(Modifier.fillMaxWidth().then(if (insets) Modifier.statusBarsPadding() else Modifier)
            .padding(start = if (bare) 16.dp else 20.dp, end = 14.dp, top = if (bare) 6.dp else (14 - 8 * tuck).dp, bottom = if (bare) 6.dp else (12 - 6 * tuck).dp),
            verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f).pointerInput(Unit) { detectTapGestures(onDoubleTap = { Reach.toggle() }) }) {   // nav pick 5: double-tap the bar for one-handed reach
                if (bare && lead != null) lead()
                if (title.isNotBlank() && sub.isNotBlank() && tuck < .5f) Text(sub, fontSize = 13.sp, color = P.mute, maxLines = 1, overflow = TextOverflow.Ellipsis)
                if (title.isNotBlank()) Text(title, maxLines = 1, overflow = TextOverflow.Ellipsis, fontSize = if (P.tints.isNotEmpty()) 30.sp else (28 - 9 * tuck).sp,
                    fontWeight = FontWeight.Bold, letterSpacing = (-0.02).em, color = P.text)
            }
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
                actions()
                if (icon != null && onIcon != null) IconBox(icon, iconLabel, onIcon)
            }
        }
        return
    }
    Row(Modifier.fillMaxWidth().statusBarsPadding().padding(start = 18.dp, end = 14.dp, top = 8.dp, bottom = 10.dp),
        verticalAlignment = Alignment.CenterVertically) {
        Column(Modifier.weight(1f).pointerInput(Unit) { detectTapGestures(onDoubleTap = { Reach.toggle() }) }) {   // nav pick 5: double-tap the bar for one-handed reach
            Text(kicker.uppercase(), fontSize = 10.sp, letterSpacing = sp(0.22, 0.04, 0.14), fontFamily = bodyFont,
                color = when { P.mono -> P.acc2; P.round && !P.glow -> P.mute; else -> P.acc }, maxLines = 1, overflow = TextOverflow.Ellipsis)
            if (title.isNotBlank()) Text(caps(title), fontFamily = headFont, maxLines = 1, overflow = TextOverflow.Ellipsis,
                fontSize = when { P.glow -> 23.sp; P.round -> 22.sp; else -> 19.sp },
                fontWeight = FontWeight.SemiBold,
                letterSpacing = if (P.mono) 0.22.em else sp(0.16, 0.0, 0.01))
        }
        Row(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalAlignment = Alignment.CenterVertically) {
            actions()
            if (icon != null && onIcon != null) IconBox(icon, iconLabel, onIcon)
        }
    }
}

/** The bordered 30-dp icon button of the header. */
@Composable
fun IconBox(icon: ImageVector, label: String, onClick: () -> Unit) {
    val shape = RoundedCornerShape(if (P.glow) 12.dp else if (P.round) 50.dp else 0.dp)
    if (P.round) {   // a 44-dp round button on a card colour, easy to hit
        Box(Modifier.size(44.dp).clip(shape).background(P.surf.copy(alpha = .62f)).then(if (P.soft) Modifier else Modifier.border(1.dp, P.line, shape))
            .clickable(onClick = onClick), contentAlignment = Alignment.Center) {
            Icon(icon, label, tint = P.text, modifier = Modifier.size(20.dp))
        }
        return
    }
    Box(Modifier.size(34.dp).clip(shape).border(1.dp, P.line, shape).clickable(onClick = onClick), contentAlignment = Alignment.Center) {
        Icon(icon, label, tint = P.mute, modifier = Modifier.size(18.dp))
    }
}

/** True while a page is shown inside a place (Watch, Read, Photos, AI): its own back header steps aside. */
val LocalInHub = androidx.compose.runtime.staticCompositionLocalOf { false }

/** Header for the inner screens: the look's header with a back button. Inside a place only the actions stay. */
@Composable
fun HlBackHeader(title: String, onBack: () -> Unit, kicker: String = "Homelab", actions: @Composable RowScope.() -> Unit = {}) {
    if (LocalInHub.current) {
        Row(Modifier.fillMaxWidth().padding(horizontal = 8.dp), horizontalArrangement = Arrangement.End,
            verticalAlignment = Alignment.CenterVertically) { actions() }
        return
    }
    HlHeader(kicker, title, Icons.AutoMirrored.Filled.ArrowBack, "Back", onBack, actions = actions)
}

// ---------------------------------------------------------------------------- panels & text

/** A panel: surface, hairline border, bracket corners on the field looks. */
@Composable
fun Panel(modifier: Modifier = Modifier, onClick: (() -> Unit)? = null, content: @Composable ColumnScope.() -> Unit) {
    val shape = panelShape()
    val border = if (P.glow) P.acc.copy(alpha = 0.22f) else P.line
    // Glass orbit: frosted (see-through) card with a faint top light instead of a border, so the sky shows through
    val bg = if (P.glass) P.surf.copy(alpha = if (P.dark) OrbitColors.frostAlpha else .78f) else P.surf.copy(alpha = if (P.dark) .66f else .8f)   // 2026-12-07: every card is glass
    Column(
        modifier.fillMaxWidth().then(if (P.glass) Modifier.lampShadow(shape) else Modifier).clip(shape).background(bg)
            .then(if (P.glass) Modifier.glassBleed(shape) else Modifier)
            .then(if (P.glass) Modifier.background(Brush.verticalGradient(listOf(Color.White.copy(alpha = if (P.dark) .05f else .3f), Color.Transparent))) else Modifier)
            .then(if (P.soft || P.tints.isNotEmpty() || P.glass) Modifier else Modifier.border(1.dp, border, shape))
            .then(if (onClick != null) Modifier.clickable(onClick = onClick) else Modifier)
            .brackets().padding(horizontal = if (P.round) 16.dp else 13.dp, vertical = if (P.round) 14.dp else 12.dp),
        content = content,
    )
}

/** Name on the left, a status tag on the right. */
@Composable
fun PanelHead(name: String, tag: String? = null, tagColor: Color = P.good, small: Boolean = false) {
    Row(Modifier.fillMaxWidth().padding(bottom = 6.dp), verticalAlignment = Alignment.CenterVertically) {
        Text(caps(name), fontFamily = headFont, fontWeight = FontWeight.SemiBold, maxLines = 1, overflow = TextOverflow.Ellipsis,
            fontSize = if (small) 13.sp else 16.sp, letterSpacing = sp(0.1, 0.02, 0.03), modifier = Modifier.weight(1f))
        if (tag != null) Tag(tag, tagColor)
    }
}

@Composable
fun Tag(text: String, color: Color) {
    val shape = pillShape()
    val filled = P.mono
    val ink = if (filled) P.bg else color
    val sp0 = EmojiIcon.split(text)   // pick A1: a leading emoji becomes a line icon
    Row(Modifier.clip(shape).then(if (filled) Modifier.background(color) else if (P.glass) Modifier.background(color.copy(alpha = .18f)) else Modifier.border(1.dp, color, shape))
            .padding(horizontal = if (P.round) 8.dp else 6.dp, vertical = 2.dp), verticalAlignment = Alignment.CenterVertically) {
        if (sp0.path != null) { LineIcon(sp0.path, ink, 11.dp, 24f); if (sp0.rest.isNotBlank()) Spacer(Modifier.width(4.dp)) }
        if (sp0.rest.isNotBlank() || sp0.path == null)
            Text(caps(sp0.rest), fontSize = 9.5.sp, letterSpacing = sp(0.18, 0.04, 0.04), maxLines = 1, overflow = TextOverflow.Ellipsis, fontFamily = bodyFont, color = ink)
    }
}

/** Small spaced label: "QUICK ACTIONS", "SOURCES", "LAT"… */
@Composable
fun Lbl(text: String, color: Color = P.mute, mono: Boolean = false, modifier: Modifier = Modifier) =
    Text(caps(text), fontSize = if (P.round) 12.sp else 10.sp, letterSpacing = if (P.round) 0.sp else sp(0.2), color = color, modifier = modifier,
        fontFamily = if (mono || P.mono) FontFamily.Monospace else FontFamily.Default)

/** A label above a group of rows. */
@Composable
fun GroupLbl(text: String) = if (P.round) Text(text, fontSize = 14.sp, fontWeight = FontWeight.SemiBold, color = P.mute,
    modifier = Modifier.padding(top = 10.dp, bottom = 2.dp)) else Lbl(text, modifier = Modifier.padding(top = 8.dp, bottom = 2.dp))

@Composable
fun Mono(text: String, size: TextUnit = 12.sp, color: Color = P.text, modifier: Modifier = Modifier) =
    Text(text, fontFamily = FontFamily.Monospace, fontSize = size, color = color, modifier = modifier)

// ---------------------------------------------------------------------------- buttons, chips, switches

@Composable
fun HlButton(text: String, modifier: Modifier = Modifier, fill: Boolean = false, color: Color? = null,
             enabled: Boolean = true, small: Boolean = false, onClick: () -> Unit) {
    val shape = pillShape()
    val c = color ?: P.acc
    val base = modifier.alpha(if (enabled) 1f else 0.45f).clip(shape)
    val look = when {
        fill && P.glow && color == null -> Modifier.background(glowBrush)
        fill -> Modifier.background(color ?: strong)
        P.glass -> Modifier.background(c.copy(alpha = .16f))      // Glass orbit: tinted, no outline
        else -> Modifier.border(1.dp, c, shape)
    }
    Box(base.then(look).clickable(enabled = enabled) { Haptics.tap(); onClick() }
        .padding(horizontal = if (small) 8.dp else if (P.round) 18.dp else 12.dp, vertical = if (small) 4.dp else if (P.round) 11.dp else 8.dp),
        contentAlignment = Alignment.Center) {
        val ink = if (fill) (if (P.glow && color == null) Color(0xFF04101C) else P.bg) else c
        val sp0 = EmojiIcon.split(text)   // pick A1: a leading emoji becomes a line icon in the button's colour
        Row(verticalAlignment = Alignment.CenterVertically) {
            if (sp0.path != null) { LineIcon(sp0.path, ink, if (small) 13.dp else 16.dp, 24f); if (sp0.rest.isNotBlank()) Spacer(Modifier.width(6.dp)) }
            if (sp0.rest.isNotBlank() || sp0.path == null)
                Text(caps(sp0.rest), fontSize = if (small) (if (P.round) 12.sp else 9.5.sp) else if (P.round) 14.sp else 11.sp, letterSpacing = sp(0.18, 0.03, 0.03), maxLines = 1, overflow = TextOverflow.Ellipsis,
                    fontFamily = bodyFont, textAlign = TextAlign.Center,
                    fontWeight = if (fill) FontWeight.SemiBold else FontWeight.Normal, color = ink)
        }
    }
}

@Composable
fun HlChip(text: String, on: Boolean, onClick: () -> Unit) {
    val shape = pillShape()
    Box(Modifier.clip(shape)
        .then(if (on) (if (P.glow) Modifier.background(glowBrush) else Modifier.background(strong))
            else if (P.glass) Modifier.background(P.surf.copy(alpha = .55f)) else Modifier.border(1.dp, P.line, shape))
        .clickable { Haptics.tap(); onClick() }.padding(horizontal = if (P.round) 14.dp else 10.dp, vertical = if (P.round) 8.dp else 5.dp)) {
        val ink = if (on) (if (P.glow) Color(0xFF04101C) else P.bg) else P.mute
        val sp0 = EmojiIcon.split(text)   // pick A2: a leading emoji becomes a line icon in a tinted disc
        Row(verticalAlignment = Alignment.CenterVertically) {
            if (sp0.path != null) {
                IconDisc(sp0.path, if (on) ink else if (sp0.quiet) P.acc2 else P.acc, if (P.round) 20.dp else 16.dp)
                if (sp0.rest.isNotBlank()) Spacer(Modifier.width(6.dp))
            }
            if (sp0.rest.isNotBlank() || sp0.path == null)
                Text(caps(sp0.rest), fontSize = if (P.round) 13.sp else 10.5.sp, letterSpacing = if (P.round) 0.sp else sp(0.12),
                    fontFamily = if (P.round) bodyFont else FontFamily.Monospace, color = ink)
        }
    }
}

/** Scrolls sideways; an edge with more behind it fades out instead of being cut off. */
@Composable
fun Modifier.sideScroll(state: androidx.compose.foundation.ScrollState = rememberScrollState()): Modifier = this
    .drawWithContent {
        if (state.maxValue !in 1 until Int.MAX_VALUE) { drawContent(); return@drawWithContent }
        // the row is drawn on its own sheet and its ends are wiped off that; the sheet and the wipe are a little larger than
        // the row, otherwise a width that isn't a whole number of pixels leaves a thin dark line
        val fade = 28.dp.toPx().coerceAtMost(size.width / 4)
        val all = androidx.compose.ui.geometry.Rect(-2f, -2f, size.width + 2f, size.height + 2f)
        val canvas = drawContext.canvas
        canvas.saveLayer(all, androidx.compose.ui.graphics.Paint())
        drawContent()
        if (state.canScrollBackward) drawRect(Brush.horizontalGradient(listOf(Color.Black, Color.Transparent), 0f, fade), all.topLeft, all.size,
            blendMode = androidx.compose.ui.graphics.BlendMode.DstOut)
        if (state.canScrollForward) drawRect(Brush.horizontalGradient(listOf(Color.Transparent, Color.Black), size.width - fade, size.width - 1f), all.topLeft, all.size,
            blendMode = androidx.compose.ui.graphics.BlendMode.DstOut)
        canvas.restore()
    }
    .horizontalScroll(state)

/** A row of chips that scrolls sideways when it doesn't fit. */
@Composable
fun ChipRow(content: @Composable RowScope.() -> Unit) =
    Row(Modifier.fillMaxWidth().sideScroll().padding(vertical = 4.dp),
        horizontalArrangement = Arrangement.spacedBy(6.dp), content = content)

@Composable
fun HlSwitch(on: Boolean, onChange: (Boolean) -> Unit) {
    val shape = RoundedCornerShape(if (P.round) 10.dp else 0.dp)
    val onColor = if (P.mono) P.acc2 else P.acc
    Box(Modifier.size(40.dp, 20.dp).clip(shape)
        .background(if (on && P.glow) P.acc.copy(alpha = 0.2f) else P.surf2)
        .border(1.dp, if (on) onColor else P.line, shape)
        .clickable { onChange(!on) }) {
        Box(Modifier.offset(x = if (on) 22.dp else 3.dp, y = 3.dp).size(15.dp, 14.dp)
            .clip(RoundedCornerShape(if (P.round) 7.dp else 0.dp)).background(if (on) onColor else P.mute))
    }
}

/** The one list row of the app (review 2, #11): optional icon, title over a muted line, the thing on the right, and a
 *  › when the row opens something. Calm-style looks get a hairline, the squared looks a dashed rule. */
@Composable
fun ListRow(title: String, sub: String? = null, onClick: (() -> Unit)? = null, icon: String? = null, enabled: Boolean = true, trailing: (@Composable () -> Unit)? = null) {
    val line = P.line
    val ctx = androidx.compose.ui.platform.LocalContext.current
    Row(Modifier.fillMaxWidth().clip(RoundedCornerShape(if (P.round) 12.dp else 0.dp))
        .then(if (onClick != null) Modifier.clickable(enabled = enabled) { Haptics.tap(ctx); onClick() } else Modifier)
        .drawBehind {
            if (P.round) drawLine(line.copy(alpha = 0.7f), Offset(0f, size.height), Offset(size.width, size.height), 1.dp.toPx())
            else drawLine(line, Offset(0f, size.height), Offset(size.width, size.height), 1.dp.toPx(),
                pathEffect = PathEffect.dashPathEffect(floatArrayOf(4.dp.toPx(), 3.dp.toPx())))
        }
        .heightIn(min = 56.dp)
        .padding(vertical = 12.dp, horizontal = 2.dp), verticalAlignment = Alignment.CenterVertically) {
        if (icon != null) { LineIcon(icon, P.acc, 22.dp, box = 24f); Spacer(Modifier.width(14.dp)) }
        Column(Modifier.weight(1f).padding(end = 10.dp)) {
            Text(title, fontSize = 15.sp, fontFamily = bodyFont, color = P.text)
            if (!sub.isNullOrBlank()) Text(sub, fontSize = 13.sp, color = P.mute, fontFamily = bodyFont, modifier = Modifier.padding(top = 2.dp))
        }
        if (trailing != null) trailing()
        else if (onClick != null) Text("›", fontSize = 20.sp, color = P.mute)
    }
}

/** A switch row. */
@Composable
fun SwitchRow(title: String, sub: String? = null, on: Boolean, onChange: (Boolean) -> Unit) =
    ListRow(title, sub, onClick = { onChange(!on) }) { HlSwitch(on, onChange) }

// ---------------------------------------------------------------------------- strips, tiles, boxes

/** "LINK ● WIFI · 2/3 online · 3 servers" strip under the header. */
@Composable
fun LinkStrip(state: String, stateColor: Color, middle: String, right: String) {
    val shape = pillShape()
    val dashed = fieldLook
    val line = P.line
    Row(Modifier.fillMaxWidth().padding(horizontal = 16.dp).padding(bottom = 10.dp)
        .then(if (dashed) Modifier.drawBehind {
            drawRect(line, style = Stroke(1.dp.toPx(), pathEffect = PathEffect.dashPathEffect(floatArrayOf(4.dp.toPx(), 3.dp.toPx()))))
        } else Modifier.clip(shape).background(P.surf.copy(alpha = .62f)).border(1.dp, line, shape))
        .padding(horizontal = 12.dp, vertical = 6.dp), horizontalArrangement = Arrangement.SpaceBetween) {
        Row {
            Mono(caps("Link "), 10.5.sp, P.mute)
            Mono("● " + caps(state), 10.5.sp, stateColor)
        }
        Mono(middle, 10.5.sp, P.mute)
        Mono(caps(right), 10.5.sp, P.mute)
    }
}

/** Red-edged notice ("⚠ Alert — Disk C: low") with an optional button. */
@Composable
fun AlertStrip(label: String, text: String, color: Color = P.bad, content: @Composable ColumnScope.() -> Unit = {},
               action: String? = null, onAction: () -> Unit = {}) {
    val shape = panelShape()
    if (P.round) {   // a soft tinted card in the alert's colour
        Row(Modifier.fillMaxWidth().clip(shape).background(color.copy(alpha = if (P.dark) 0.18f else 0.12f))
            .padding(horizontal = 16.dp, vertical = 12.dp), verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f).padding(end = 8.dp)) {
                Text(label.trimStart('⚠', '◆', '⬆', ' '), fontSize = 12.sp, fontWeight = FontWeight.SemiBold, color = color)
                Text(text, fontSize = 14.sp, fontFamily = bodyFont, color = P.text)
                content()
            }
            if (action != null) HlButton(action, small = true, onClick = onAction)
        }
        return
    }
    val edge = if (P.mono) 4.dp else 3.dp
    Row(Modifier.fillMaxWidth().clip(shape).background(P.surf.copy(alpha = .62f))
        .drawBehind {
            if (P.mono) {        // Tactical: hazard stripes
                val step = 16.dp.toPx(); var x = -size.height
                while (x < size.width) {
                    drawLine(color.copy(alpha = 0.10f), Offset(x, size.height), Offset(x + size.height, 0f), 8.dp.toPx())
                    x += step
                }
            }
            drawRect(color, size = androidx.compose.ui.geometry.Size(edge.toPx(), size.height))
        }
        .padding(start = 11.dp + edge, end = 11.dp, top = 9.dp, bottom = 9.dp), verticalAlignment = Alignment.CenterVertically) {
        Column(Modifier.weight(1f).padding(end = 8.dp)) {
            Lbl(label, color)
            Text(text, fontSize = 13.sp, fontFamily = bodyFont)
            content()
        }
        if (action != null) HlButton(action, small = true, onClick = onAction)
    }
}

/** A labelled value box (LAT / LON / BATT). */
@Composable
fun KvBox(label: String, value: String, modifier: Modifier = Modifier, color: Color = P.text) {
    val shape = panelShape()
    if (P.round) {
        Column(modifier.clip(RoundedCornerShape(16.dp)).background(P.surf.copy(alpha = .62f)).padding(horizontal = 14.dp, vertical = 10.dp)) {
            Text(label, fontSize = 12.sp, color = P.mute)
            Text(value, fontSize = 18.sp, fontWeight = FontWeight.SemiBold, color = color)
        }
        return
    }
    Column(modifier.clip(shape).background(P.surf.copy(alpha = .62f)).border(1.dp, if (P.glow) P.acc.copy(alpha = 0.22f) else P.line, shape)
        .padding(horizontal = 9.dp, vertical = 6.dp)) {
        Lbl(label)
        Mono(value, 15.sp, color)
    }
}

/** One quick-action tile with a line icon. */
@Composable
fun QuickTile(icon: String, label: String, modifier: Modifier = Modifier, onClick: () -> Unit) {
    val shape = panelShape()
    if (P.round) {   // Calm: white card; Tonal: the tile's own colour (picked from its name, so it stays put)
        val (bgc, ink) = if (P.tints.isNotEmpty()) ThemeState.tint(label.hashCode()) else P.surf to P.acc
        Column(modifier.height(84.dp).clip(RoundedCornerShape(P.radius.dp)).background(bgc.copy(alpha = minOf(bgc.alpha, OrbitColors.frostAlpha))).clickable(onClick = onClick)
            .padding(horizontal = 6.dp, vertical = 10.dp), horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.SpaceBetween) {
            LineIcon(icon, ink, 24.dp)
            Text(label, fontSize = 12.sp, color = P.text, maxLines = 1, overflow = TextOverflow.Ellipsis, fontFamily = bodyFont)
        }
        return
    }
    Column(modifier.clip(shape).background(if (P.glow) P.surf.copy(alpha = 0.78f) else P.surf)
        .border(1.dp, if (P.glow) P.acc.copy(alpha = 0.22f) else P.line, shape)
        .clickable(onClick = onClick).padding(top = 10.dp, bottom = 8.dp, start = 2.dp, end = 2.dp),
        horizontalAlignment = Alignment.CenterHorizontally) {
        LineIcon(icon, P.acc, 22.dp)
        Spacer(Modifier.height(5.dp))
        Text(caps(label), fontSize = 9.5.sp, letterSpacing = sp(0.14), color = P.mute, maxLines = 1, overflow = TextOverflow.Ellipsis, fontFamily = bodyFont)
    }
}

/** Quick tiles, four to a row. */
@Composable
fun TileGrid(tiles: List<Triple<String, String, () -> Unit>>) {
    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        tiles.chunked(4).forEach { row ->
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                row.forEach { (icon, label, go) -> QuickTile(icon, label, Modifier.weight(1f), go) }
                repeat(4 - row.size) { Spacer(Modifier.weight(1f)) }
            }
        }
    }
}

@Composable
fun HlProgress(fraction: Float) {
    if (LookPrefs.cometBars && P.round) { CometProgress(fraction); return }   // 2026-12-07 (pick 57)
    val shape = RoundedCornerShape(if (P.round) 4.dp else 0.dp)
    val h = if (P.round) 6.dp else 5.dp
    Box(Modifier.fillMaxWidth().padding(top = 8.dp).height(h).clip(shape).background(P.fill)) {
        Box(Modifier.fillMaxWidth(fraction.coerceIn(0f, 1f)).height(h).clip(shape)
            .then(if (P.glow) Modifier.background(glowBrush) else Modifier.background(if (P.round) P.acc else P.acc2)))
    }
}

// ---------------------------------------------------------------------------- icons

/** Stroke icons drawn from the mock-up's SVG paths (viewBox = `box`). */
object Ico {
    const val WAKE = "M11 3v8M6 6a7 7 0 1 0 10 0"
    const val CLAUDE = "M4 6h14v10H9l-4 3v-3H4z"
    const val CLOUD = "M6 16h11a4 4 0 0 0 0-8 6 6 0 0 0-11 1 3.5 3.5 0 0 0 0 7z"
    const val LOCATE = "M5 11a6 6 0 1 0 12 0a6 6 0 1 0 -12 0M11 1v5M11 16v5M1 11h5M16 11h5"
    const val BASE = "M4 5h14v5H4zM4 12h14v5H4z"
    const val COMMAND = "M11 2l7 3v5c0 4-3 7-7 8-4-1-7-4-7-8V5z"
    const val BOX = "M3 7l8-4 8 4v8l-8 4-8-4zM3 7l8 4 8-4M11 11v8"
    const val APPS = "M3 3h7v7H3zM12 3h7v7h-7zM3 12h7v7H3zM12 12h7v7h-7z"
    const val CHIP = "M6 6h10v10H6zM9 2v4M13 2v4M9 16v4M13 16v4M2 9h4M2 13h4M16 9h4M16 13h4"
    const val NET = "M3 11a8 8 0 1 0 16 0a8 8 0 1 0 -16 0M3 11h16M11 3c3 3 3 13 0 16M11 3c-3 3-3 13 0 16"
    const val PLAY = "M7 4l11 7-11 7z"
    const val CLOCK = "M3 11a8 8 0 1 0 16 0a8 8 0 1 0 -16 0M11 6v5l3 3"
    const val LIST = "M4 5h14M4 9h14M4 13h14M4 17h9"
    const val GAME = "M4 8h14a2 2 0 0 1 2 2v4a3 3 0 0 1-5 2l-1-1H8l-1 1a3 3 0 0 1-5-2v-4a2 2 0 0 1 2-2zM7 10v4M5 12h4M15 11v.1M17 13v.1"
    const val MODULES = "M3 3h7v7H3zM12 3h7v7h-7zM3 12h7v7H3zM15.5 12v7M12 15.5h7"
    const val FOLDER = "M3 6h6l2 2h8v10H3z"
    const val PHOTO = "M3 5h16v12H3zM3 14l5-5 4 4 2-2 5 5M14 8v.1"
    const val SYNC = "M4 11a7 7 0 0 1 12-5l2 2M18 11a7 7 0 0 1-12 5l-2-2M18 3v5h-5M4 19v-5h5"
    const val GEAR = "M8 11a3 3 0 1 0 6 0a3 3 0 1 0 -6 0M11 2v3M11 17v3M2 11h3M17 11h3M4.6 4.6l2.1 2.1M15.3 15.3l2.1 2.1M4.6 17.4l2.1-2.1M15.3 6.7l2.1-2.1"
    const val POWER = WAKE
    const val NOTES = "M5 3h9l4 4v12H5zM14 3v4h4M8 11h7M8 14h7M8 17h4"
    const val BOOKS = "M3 5h5a3 3 0 0 1 3 3v11a2 2 0 0 0-2-2H3zM19 5h-5a3 3 0 0 0-3 3v11a2 2 0 0 1 2-2h6z"
    const val MOVIES = "M4 3h14v16H4zM4 7h3M4 11h3M4 15h3M15 7h3M15 11h3M15 15h3M7 3v16M15 3v16"
    const val MUSIC = "M8 15V5l9-2v10M3 15a2.5 2.5 0 1 0 5 0a2.5 2.5 0 1 0 -5 0M12 13a2.5 2.5 0 1 0 5 0a2.5 2.5 0 1 0 -5 0"
    const val CAMERA = "M3 7h4l1.5-2h5L15 7h4v11H3zM8 12.5a3 3 0 1 0 6 0a3 3 0 1 0 -6 0"
    const val SCREEN = "M3 4h16v11H3zM8 19h6M11 15v4"
    const val PROTECT = "M11 2l7 3v5c0 4-3 7-7 8-4-1-7-4-7-8V5zM8 10.5l2.2 2.2L14.5 8.5"
    const val TERMINAL = "M3 4h16v14H3zM6 8l3 3-3 3M11 14h5"
    const val BOLT = "M12 2L5 12h5l-1 8 7-10h-5z"
    const val PLUS = "M11 4v14M4 11h14"
    const val DOWNLOAD = "M11 3v11M6 10l5 5 5-5M4 19h14"
    const val EDIT = "M4 18l1-4L15 4l3 3L8 17zM13 6l3 3"
}

private val iconCache = HashMap<String, androidx.compose.ui.graphics.Path>()

@Composable
fun LineIcon(d: String, color: Color, size: Dp = 20.dp, box: Float = 22f) {
    val path = remember(d) { iconCache.getOrPut(d) { PathParser().parsePathString(d).toPath() } }
    Canvas(Modifier.size(size)) {
        val s = this.size.width / box
        scale(s, s, pivot = Offset.Zero) {
            // 2026-12-07 (pick 58): Settings > Look > Icon style - line, duotone (soft fill + line) or filled
            when (LookPrefs.iconStyle) {
                "duo" -> drawPath(path, color.copy(alpha = color.alpha * .22f))
                "fill" -> drawPath(path, color.copy(alpha = color.alpha * .85f))
            }
            drawPath(path, color, style = Stroke(width = if (LookPrefs.iconStyle == "fill") 1.2f else 1.6f, cap = StrokeCap.Round, join = androidx.compose.ui.graphics.StrokeJoin.Round))
        }
    }
}

// ---------------------------------------------------------------------------- bottom bar

enum class Hub(val route: String, val label: String, val icon: String) {
    // Home / Media / Locate / Files / Server only (Command folded into Server; "command" still opens for old links).
    // Owner request 2026-11-21: no Manga button in this bottom bar; Manga lives inside Media › Library instead.
    // 2026-11-22 (owner's review picks): Home · Watch · Read · Files · Server. Locate is a card on Home now, and the
    // old Media hub (route "libraryhub") is still reachable from search and widgets.
    BASE("servers", "Home", PIco.BASE), WATCH("watchhub", "Watch", PIco.MOVIES),
    READ("readhub", "Read", PIco.BOOKS), FILES("fileshub", "Files", PIco.FOLDER),
    SERVER("serverhub", "Server", PIco.CHIP),
}

/** 2026-12-06 (owner pick, idea 2 "smarter dock"): long-press a tab for its three most used places. */
private fun hubShortcuts(h: Hub): List<Pair<String, String>> = when (h) {
    Hub.BASE -> listOf("Downloads" to "downloads/{id}", "Assistant" to "assistant/{id}", "Alerts" to "alertsinbox/{id}")
    Hub.WATCH -> listOf("Downloads" to "downloadshub/{id}", "Anime" to "anime/{id}", "Kept on phone" to "offlinevideo/{id}")
    Hub.READ -> listOf("Manga" to "manga/{id}", "Audiobooks" to "audiobooks/{id}", "Books" to "library/{id}/books")
    Hub.FILES -> listOf("Photos" to "photoshub/{id}", "Storage" to "storage/{id}", "Downloads" to "downloads/{id}")   // Locked files: managers only, in Files + Manager
    Hub.SERVER -> listOf("Health" to "health/{id}", "Logs" to "logs/{id}", "Games" to "retro/{id}")
}

/** Pick E (2026-12-08): the icon on each dock shortcut in the hold-and-slide arc. */
private fun shortcutIcon(label: String): String? = EmojiIcon.path(when (label) {
    "Downloads" -> "⤓"; "Assistant" -> "✨"; "Alerts" -> "🔔"; "Anime" -> "📺"; "Kept on phone" -> "📱"; "Manga" -> "📖"
    "Audiobooks" -> "🎧"; "Books" -> "📚"; "Photos" -> "🖼"; "Storage" -> "🗄"; "Health" -> "♥"; "Logs" -> "📄"; "Games" -> "🎮"
    else -> ""
})

@OptIn(androidx.compose.foundation.ExperimentalFoundationApi::class)
@Composable
fun HubBar(current: String?, onRoute: ((String) -> Unit)? = null, onSelect: (Hub) -> Unit) {
    if (P.glass) { GlassDock(current, onRoute, onSelect); return }
    val shape = RoundedCornerShape(topStart = if (P.round) 22.dp else 0.dp, topEnd = if (P.round) 22.dp else 0.dp)
    val bg = when { P.mono -> Color(0xFF0D100B); P.glow -> Color(0xE60A101E); else -> P.surf }
    val line = P.line
    Row(Modifier.fillMaxWidth().clip(shape).background(bg)
        .drawBehind { drawLine(line, Offset(0f, 0f), Offset(size.width, 0f), 1.dp.toPx()) }
        .navigationBarsPadding().padding(top = 9.dp, bottom = 12.dp),
        horizontalArrangement = Arrangement.SpaceAround) {
        Hub.entries.forEach { h ->
            val on = h.route == current
            val pill = on && P.tints.isNotEmpty()   // Tonal: the open tab sits in a filled pill
            val c = if (pill) P.bg else if (on) P.acc else P.mute
            Column(Modifier.clip(RoundedCornerShape(16.dp)).then(if (pill) Modifier.background(P.acc) else Modifier)
                .clickable { Haptics.tap(); onSelect(h) }.padding(horizontal = if (P.round) 12.dp else 8.dp, vertical = if (pill) 6.dp else 2.dp),
                horizontalAlignment = Alignment.CenterHorizontally) {
                LineIcon(h.icon, c, 23.dp, box = 24f)   // the preview's tab icons
                Spacer(Modifier.height(3.dp))
                Text(caps(h.label), fontSize = if (P.round) 11.sp else 9.5.sp, letterSpacing = if (P.round) 0.sp else sp(0.16), color = c, fontFamily = bodyFont,
                    fontWeight = if (on && (P.glow || P.round)) FontWeight.SemiBold else FontWeight.Normal)
            }
        }
    }
}

/** Glass orbit: a floating frosted dock; the open tab glows; long-press shows shortcuts. */
@OptIn(androidx.compose.foundation.ExperimentalFoundationApi::class)
@Composable
private fun GlassDock(current: String?, onRoute: ((String) -> Unit)?, onSelect: (Hub) -> Unit) {
    var menuFor by remember { mutableStateOf<Hub?>(null) }
    // 2026-12-08 (owner: "I have to click instead of moving my finger to the place I want"): hold, slide, let go
    var dragging by remember { mutableStateOf(false) }
    var hot by remember { mutableStateOf(-1) }
    var drag by remember { mutableStateOf(Offset.Zero) }
    // idea 1 (2026-12-07): what is playing wraps its tab in a progress ring (video -> Watch, music/audiobooks -> Read)
    val play by Playback.state.collectAsState()
    val ringHub = play.current?.let { if (play.kind in setOf("music", "audiobook", "audio", "books")) Hub.READ else Hub.WATCH }
    val ringFrac = if (play.durationMs > 0) (play.positionMs.toFloat() / play.durationMs).coerceIn(0f, 1f) else 0f
    // 2026-12-07 (pick 48, liquid dock): the highlight is one drop that flows to the tapped tab - its front edge
    // leads and the back edge follows on a softer spring, so it stretches on the way and settles round.
    val tabAt = remember { androidx.compose.runtime.mutableStateMapOf<Hub, Pair<Float, Float>>() }
    var rowX by remember { mutableStateOf(0f) }
    val curHub = Hub.entries.firstOrNull { it.route == current }
    val target = curHub?.let { tabAt[it] }
    var lastLeft by remember { mutableStateOf(target?.first ?: 0f) }
    val goingRight = (target?.first ?: 0f) >= lastLeft
    SideEffect { target?.let { lastLeft = it.first } }
    val fast = androidx.compose.animation.core.spring<Float>(dampingRatio = .75f, stiffness = 600f)
    val slow = androidx.compose.animation.core.spring<Float>(dampingRatio = .62f, stiffness = 170f)
    val liquid = LookPrefs.liquidDock && target != null
    val blobL by androidx.compose.animation.core.animateFloatAsState(target?.first ?: 0f, if (goingRight) slow else fast, label = "dockL")
    val blobR by androidx.compose.animation.core.animateFloatAsState(target?.let { it.first + it.second } ?: 0f, if (goingRight) fast else slow, label = "dockR")
    Row(Modifier.fillMaxWidth().navigationBarsPadding().padding(start = 12.dp, end = 12.dp, bottom = 8.dp, top = 4.dp)
        .clip(RoundedCornerShape(26.dp)).background(P.surf.copy(alpha = if (P.dark) .78f else .9f))
        .background(Brush.verticalGradient(listOf(Color.White.copy(alpha = .05f), Color.Transparent)))
        .onGloballyPositioned { rowX = it.positionInRoot().x }
        .drawBehind {
            if (liquid) {
                val l = minOf(blobL, blobR) - rowX; val w = kotlin.math.abs(blobR - blobL)
                val inset = 6.dp.toPx()
                drawRoundRect(P.acc.copy(alpha = .2f), topLeft = Offset(l, inset), size = androidx.compose.ui.geometry.Size(w, size.height - inset * 2),
                    cornerRadius = androidx.compose.ui.geometry.CornerRadius(18.dp.toPx()))
            }
        }
        .padding(horizontal = 4.dp, vertical = 6.dp),
        horizontalArrangement = Arrangement.SpaceAround) {
        Hub.entries.forEach { h ->
            val on = h.route == current
            val c = if (on) P.acc else P.mute
            Box(Modifier.onGloballyPositioned { tabAt[h] = it.positionInRoot().x to it.size.width.toFloat() }) {
                Column(Modifier.clip(RoundedCornerShape(18.dp)).then(if (on && !liquid) Modifier.background(P.acc.copy(alpha = .2f)) else Modifier)
                    .clickable { Haptics.tap(); onSelect(h) }
                    .pointerInput(h, onRoute) {
                        if (onRoute == null) return@pointerInput
                        val n = hubShortcuts(h).size
                        fun pick(o: Offset): Int {
                            if (o.getDistance() < 28.dp.toPx() || o.y > -8.dp.toPx()) return -1
                            var a = Math.toDegrees(kotlin.math.atan2(o.y.toDouble(), o.x.toDouble())); if (a < 0) a += 360.0
                            return (0 until n).minByOrNull { k -> kotlin.math.abs(a - (200.0 + 140.0 * (k + .5) / n)) } ?: -1
                        }
                        detectDragGesturesAfterLongPress(
                            onDragStart = { Haptics.tap(); menuFor = h; dragging = true; drag = Offset.Zero; hot = -1 },
                            onDrag = { ch, d -> ch.consume(); drag += d; val k = pick(drag); if (k != hot) { hot = k; if (k >= 0) Haptics.tap() } },
                            onDragEnd = {
                                dragging = false
                                val id = Focus.id.orEmpty()
                                val k = hot; hot = -1
                                if (k >= 0 && id.isNotBlank()) { menuFor = null; onRoute(hubShortcuts(h)[k].second.replace("{id}", android.net.Uri.encode(id))) }
                            },
                            onDragCancel = { dragging = false; hot = -1 })
                    }
                    .padding(horizontal = 12.dp, vertical = 6.dp),
                    horizontalAlignment = Alignment.CenterHorizontally) {
                    Box(contentAlignment = Alignment.Center, modifier = Modifier.size(30.dp).then(if (ringHub == h) Modifier.drawBehind {
                        val sw = 2.5.dp.toPx()
                        drawCircle(P.mute.copy(alpha = .25f), radius = size.minDimension / 2 - sw / 2, style = androidx.compose.ui.graphics.drawscope.Stroke(sw))
                        drawArc(P.acc, -90f, 360f * ringFrac, false, style = androidx.compose.ui.graphics.drawscope.Stroke(sw, cap = androidx.compose.ui.graphics.StrokeCap.Round),
                            topLeft = Offset(sw / 2, sw / 2), size = androidx.compose.ui.geometry.Size(size.width - sw, size.height - sw))
                    } else Modifier)) { LineIcon(h.icon, c, if (ringHub == h) 18.dp else 23.dp, box = 24f) }
                    Spacer(Modifier.height(3.dp))
                    Text(h.label, fontSize = 11.sp, color = c, fontFamily = bodyFont, fontWeight = if (on) FontWeight.SemiBold else FontWeight.Normal)
                }
                // idea 9 (2026-12-07): hold a tab and its shortcuts fan out in an arc above it
                if (menuFor == h) androidx.compose.ui.window.Popup(alignment = Alignment.BottomCenter, offset = androidx.compose.ui.unit.IntOffset(0, -40),
                    onDismissRequest = { if (!dragging) menuFor = null }, properties = androidx.compose.ui.window.PopupProperties(focusable = !dragging)) {
                    val id = Focus.id.orEmpty()
                    val items = hubShortcuts(h)
                    // pick E (2026-12-08): the shortcuts sit on a frosted arc, each with its icon; the one under the finger grows
                    val surf = P.surf; val acc = P.acc
                    Box(Modifier.size(260.dp, 150.dp).drawBehind {
                        val c = Offset(size.width / 2, 130.dp.toPx())
                        val r = 95.dp.toPx(); val band = 58.dp.toPx()
                        drawArc(surf.copy(alpha = .82f), 196f, 148f, false, topLeft = Offset(c.x - r, c.y - r), size = androidx.compose.ui.geometry.Size(r * 2, r * 2),
                            style = androidx.compose.ui.graphics.drawscope.Stroke(band, cap = androidx.compose.ui.graphics.StrokeCap.Round))
                        drawArc(acc.copy(alpha = .35f), 196f, 148f, false, topLeft = Offset(c.x - r - band / 2, c.y - r - band / 2),
                            size = androidx.compose.ui.geometry.Size(r * 2 + band, r * 2 + band), style = androidx.compose.ui.graphics.drawscope.Stroke(1.dp.toPx()))
                    }) {
                        items.forEachIndexed { k, (label, route) ->
                            val ang = Math.toRadians(200.0 + 140.0 * (k + .5) / items.size)
                            val x = (130 + 95 * kotlin.math.cos(ang)).toInt(); val y = (130 + 95 * kotlin.math.sin(ang)).toInt()
                            val lit = hot == k
                            val sc by androidx.compose.animation.core.animateFloatAsState(if (lit) 1.22f else 1f, label = "arcItem")
                            Column(Modifier.offset { androidx.compose.ui.unit.IntOffset((x - 42).dp.roundToPx(), (y - 26).dp.roundToPx()) }.width(84.dp)
                                .graphicsLayer { scaleX = sc; scaleY = sc }
                                .clip(RoundedCornerShape(16.dp)).background(if (lit) P.acc else Color.Transparent)
                                .clickable(enabled = id.isNotBlank()) { Haptics.tap(); menuFor = null; onRoute?.invoke(route.replace("{id}", android.net.Uri.encode(id))) }
                                .padding(vertical = 5.dp), horizontalAlignment = Alignment.CenterHorizontally) {
                                shortcutIcon(label)?.let { LineIcon(it, if (lit) P.bg else P.acc, 20.dp, 24f) }
                                Text(label, fontSize = 11.sp, color = if (lit) P.bg else P.text, fontWeight = FontWeight.SemiBold, maxLines = 1, overflow = TextOverflow.Ellipsis)
                            }
                        }
                    }
                }
            }
        }
    }
}

// ---------------------------------------------------------------------------- the server the hubs show

/** Which server the Locate / Cloud / Command hubs are about (the one opened last, else the first online). */
object Focus {
    var id by mutableStateOf<String?>(null)

    fun resolve(servers: List<Server>, links: Map<String, Link>): Server? =
        servers.firstOrNull { it.id == id }
            ?: servers.firstOrNull { links.isOnline(it.id) }
            ?: servers.firstOrNull()
}

/** The server pill (review 2, #5): one small pill under the title - the server's name, a coloured dot for how it is
 *  connected (green home Wi-Fi, blue Tailscale, amber tunnel, red not reachable) and its open alerts. Tap to switch. */
@Composable
fun ServerPicker(servers: List<Server>, current: Server?, inline: Boolean = false) {
    if (current == null) return
    val links by Repo.links.collectAsState()
    val routes by Repo.api.routes.collectAsState()
    val ovs by Repo.overviews.collectAsState()
    // A bounded reconnecting state needs its own clock: otherwise the pill would keep saying
    // "reconnecting…" until the next sync result arrives.
    val now by produceState(initialValue = System.currentTimeMillis(), current?.id) {
        while (true) { value = System.currentTimeMillis(); delay(2_000L) }
    }
    var open by remember { mutableStateOf(false) }
    fun dot(s: Server): Pair<Color, String> {
        val on = links.isOnline(s.id)
        val via = routes[s.id].orEmpty()
        return when {
            links.isRecovering(s.id, now) -> P.warn to "reconnecting…"
            !on -> P.bad to "not reachable"
            via.contains("tunnel", true) || via.contains("cloudflare", true) -> P.warn to "via tunnel"
            via.contains("tailscale", true) -> P.acc to "via Tailscale"
            else -> P.good to (if (via.isBlank()) "online" else "via $via")
        }
    }
    val (c, line) = dot(current)
    val alerts = AlertHides.visible(current.id, ovs[current.id]?.alerts ?: emptyList()).size
    Box(if (inline) Modifier else Modifier.padding(horizontal = 16.dp).padding(bottom = 8.dp)) {
        Row(Modifier.clip(RoundedCornerShape(50)).background(P.fill).clickable(enabled = servers.size > 1) { open = true }
            .padding(horizontal = 12.dp, vertical = 6.dp), verticalAlignment = Alignment.CenterVertically) {
            Box(Modifier.size(9.dp).clip(RoundedCornerShape(50)).background(c))
            Spacer(Modifier.width(8.dp))
            Text(current.name, fontSize = 13.sp, color = P.text, fontFamily = bodyFont, maxLines = 1, overflow = TextOverflow.Ellipsis)
            Text("  ·  $line", fontSize = 12.sp, color = P.mute, fontFamily = bodyFont, maxLines = 1, overflow = TextOverflow.Ellipsis)
            if (alerts > 0) {
                Spacer(Modifier.width(8.dp))
                Text("$alerts", fontSize = 11.sp, color = P.bg, modifier = Modifier.clip(RoundedCornerShape(50)).background(P.warn)
                    .padding(horizontal = 6.dp, vertical = 1.dp))
            }
            if (servers.size > 1) Text("  ▾", fontSize = 12.sp, color = P.mute)
        }
        androidx.compose.material3.DropdownMenu(open, { open = false }) {
            servers.forEach { s ->
                val (dc, dl) = dot(s)
                androidx.compose.material3.DropdownMenuItem(text = {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Box(Modifier.size(9.dp).clip(RoundedCornerShape(50)).background(dc))
                        Spacer(Modifier.width(8.dp))
                        Text(s.name + "  ·  " + dl, color = ServerAccent.shade(s.id)?.let { if (P.dark) it.dark else it.light } ?: P.text)
                    }
                }, onClick = { Focus.id = s.id; open = false })
            }
        }
    }
}

/** Empty hub: nothing paired yet. */
@Composable
fun NoServerYet(onAdd: () -> Unit) {
    Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
        Panel {
            PanelHead("No servers yet", null)
            Text("Install the agent on your PC, then add it here while you're on the same Wi-Fi.", fontSize = 13.sp, fontFamily = bodyFont)
            Spacer(Modifier.height(10.dp))
            HlButton("Add a server", fill = true, onClick = onAdd)
            Spacer(Modifier.height(10.dp))
            // 2026-12-06 (owner): the app is also a manga and anime center for people with no server.
            Text("No server? Use the app on its own: search and read manga from MangaDex, keep chapters on this phone, " +
                "save what you like, and see popular anime. You can add a server later.", fontSize = 13.sp, fontFamily = bodyFont)
            Spacer(Modifier.height(6.dp))
            HlButton("Use without a server") { PhoneOnly.enable() }
        }
    }
}

/**
 * 2026-12-07 (owner: "correct these black boxes" - Containers, Drives & mirror, Other machines): Material's ListItem
 * paints colorScheme.surface (solid) over the live sky. Every list row now uses this glass one instead.
 */
@Composable
fun GlassListItem(
    headlineContent: @Composable () -> Unit,
    modifier: Modifier = Modifier,
    overlineContent: (@Composable () -> Unit)? = null,
    supportingContent: (@Composable () -> Unit)? = null,
    leadingContent: (@Composable () -> Unit)? = null,
    trailingContent: (@Composable () -> Unit)? = null,
) = androidx.compose.material3.ListItem(
    headlineContent = headlineContent,
    modifier = Modifier.padding(vertical = 2.dp).clip(RoundedCornerShape(14.dp)).then(modifier),
    overlineContent = overlineContent,
    supportingContent = supportingContent,
    leadingContent = leadingContent,
    trailingContent = trailingContent,
    colors = androidx.compose.material3.ListItemDefaults.colors(containerColor = P.surf.copy(alpha = 0.55f)),
)

// ---------------------------------------------------------------------------- 2026-12-08: emoji -> line icons (picks A1 + A2)

/**
 * Owner picks A1 + A2 (Orbit Previews IV): emoji at the start of a chip / button / tag label render differently on every
 * phone and clash with the dock's line icons. [HlChip], [HlButton] and [Tag] now swap a known leading emoji for a line
 * icon in the same stroke weight (24-unit paths, drawn by [LineIcon]). Chips put it in a small tinted disc (A2: accent
 * = acts now, sand = quiet / timers); buttons and tags show the bare line icon (A1). Unknown emoji stay as text.
 */
object EmojiIcon {
    private const val HEADPHONES = "M4 15v-3a8 8 0 0 1 16 0v3M4 15h3v5H4zM17 15h3v5h-3z"
    private const val DICE = "M4 4h16v16H4zM8.5 8.5v.1M15.5 15.5v.1M12 12v.1M15.5 8.5v.1M8.5 15.5v.1"
    private const val LOCK = "M6 11h12v9H6zM8 11V8a4 4 0 0 1 8 0v3"
    private const val KEY = "M3 15a4 4 0 1 0 8 0a4 4 0 1 0 -8 0M10 12l9-9M16 6l3 3M14 8l2 2"
    private const val FOLDER = "M3 6h6l2 2h10v11H3z"
    private const val PICTURE = "M3 5h18v14H3zM3 16l5-5 4 4 3-3 6 6M15 9v.1"
    private const val CAMERA = "M3 8h4l2-3h6l2 3h4v11H3zM9 13a3 3 0 1 0 6 0a3 3 0 1 0 -6 0"
    private const val TV = "M3 7h18v12H3zM8 3l4 4 4-4"
    private const val CLIP = "M20 11l-8 8a5 5 0 0 1-7-7l9-9a3.5 3.5 0 0 1 5 5l-9 9a2 2 0 0 1-3-3l8-8"
    private const val DOC = "M6 3h9l4 4v14H6zM15 3v4h4M9 12h7M9 16h7"
    private const val BOOK = "M3 5h6a3 3 0 0 1 3 3v12a2 2 0 0 0-2-2H3zM21 5h-6a3 3 0 0 0-3 3v12a2 2 0 0 1 2-2h7z"
    private const val THUMB_UP = "M7 10v11M15 5l-1 5h6l-2 11H7V10l5-8c2 0 3 1 3 3z"
    private const val THUMB_DOWN = "M17 14V3M9 19l1-5H4l2-11h11v11l-5 8c-2 0-3-1-3-3z"
    private const val MIC = "M12 3a3 3 0 0 1 3 3v5a3 3 0 0 1-6 0V6a3 3 0 0 1 3-3zM5 11a7 7 0 0 0 14 0M12 18v3M9 21h6"
    private const val HEART = "M12 20s-7-4.5-7-10a4 4 0 0 1 7-2.5A4 4 0 0 1 19 10c0 5.5-7 10-7 10z"
    private const val SEARCH = "M4 10a6 6 0 1 0 12 0a6 6 0 1 0 -12 0M15 15l5 5"
    private const val SPEAKER = "M4 9h4l5-4v14l-5-4H4zM16 9a4 4 0 0 1 0 6M18.5 6.5a8 8 0 0 1 0 11"
    private const val MUTE = "M4 9h4l5-4v14l-5-4H4zM16 9l5 6M21 9l-5 6"
    private const val PIN = "M12 21s-6-6-6-11a6 6 0 0 1 12 0c0 5-6 11-6 11zM10 10a2 2 0 1 0 4 0a2 2 0 1 0 -4 0"
    private const val DOWNLOAD = "M12 3v12M7 10l5 5 5-5M4 20h16"
    private const val UPLOAD = "M12 16V4M7 9l5-5 5 5M4 20h16"
    private const val HUSH = "M18 8a6 6 0 0 0-12 0c0 7-3 9-3 9h18s-3-2-3-9M3 3l18 18"
    private const val BELL = "M18 8a6 6 0 0 0-12 0c0 7-3 9-3 9h18s-3-2-3-9M10 21h4"
    private const val PHONE = "M7 2h10v20H7zM11 18h2"
    private const val BOX = "M3 7l9-4 9 4v10l-9 4-9-4zM3 7l9 4 9-4M12 11v10"
    private const val GAME = "M5 8h14a3 3 0 0 1 3 3v3a3 3 0 0 1-5.5 1.6L15 14H9l-1.5 1.6A3 3 0 0 1 2 14v-3a3 3 0 0 1 3-3zM7 10v4M5 12h4M16 11v.1M18 13v.1"
    private const val EDIT = "M4 20l1-4L16 5l3 3L8 19zM14 7l3 3"
    private const val BOLT = "M13 2L4 14h7l-1 8 9-12h-7z"
    private const val CLOUD = "M7 18h11a4 4 0 0 0 0-8 6 6 0 0 0-11.5 1.5A3.5 3.5 0 0 0 7 18z"
    private const val PUZZLE = "M4 7h4a2 2 0 1 1 4 0h4v4a2 2 0 1 1 0 4v4H4v-4a2 2 0 1 0 0-4z"
    private const val DESKTOP = "M3 4h18v12H3zM8 20h8M12 16v4"
    private const val PERSON = "M8 8a4 4 0 1 0 8 0a4 4 0 1 0 -8 0M4 21a8 8 0 0 1 16 0"
    private const val MUSIC = "M9 18V5l11-2v13M4 18a2.5 2.5 0 1 0 5 0a2.5 2.5 0 1 0 -5 0M15 16a2.5 2.5 0 1 0 5 0a2.5 2.5 0 1 0 -5 0"
    private const val FILM = "M3 9h18v11H3zM3 9l2-5h16l-2 5M8 4l-1.5 5M13 4l-1.5 5M18 4l-1.5 5"
    private const val BULB = "M9 18h6M10 21h4M12 3a6 6 0 0 0-4 10.5c.8.8 1 1.5 1 2.5h6c0-1 .2-1.7 1-2.5A6 6 0 0 0 12 3z"
    private const val PAUSE = "M8 5v14M16 5v14"
    private const val PLAY = "M7 4l13 8-13 8z"
    private const val PREV = "M6 5v14M19 5l-10 7 10 7z"
    private const val NEXT = "M18 5v14M5 5l10 7-10 7z"
    private const val WATCH = "M8 7h8v10H8zM9 7l1-4h4l1 4M9 17l1 4h4l1-4"
    private const val SHIELD = "M12 2l8 3v6c0 5-3.5 9-8 11-4.5-2-8-6-8-11V5z"
    private const val WARN = "M12 3l10 18H2zM12 10v5M12 18v.1"
    private const val TRASH = "M4 6h16M9 6V3h6v3M6 6l1 15h10l1-15M10 10v7M14 10v7"
    private const val DRIVE = "M4 4h16v6H4zM4 14h16v6H4zM8 7v.1M8 17v.1"
    private const val LINK = "M10 14a4 4 0 0 0 6 0l3-3a4 4 0 0 0-6-6l-1 1M14 10a4 4 0 0 0-6 0l-3 3a4 4 0 0 0 6 6l1-1"
    private const val SYNC = "M4 12a8 8 0 0 1 14-5l2 2M20 12a8 8 0 0 1-14 5l-2-2M20 3v6h-6M4 21v-6h6"
    private const val HOME = "M3 11l9-8 9 8M5 10v10h14V10"
    private const val SPARKLE = "M12 3l2 6 6 2-6 2-2 6-2-6-6-2 6-2z"
    private const val STAR = "M12 2l3 7 7 .5-5.5 4.5L18 21l-6-4-6 4 1.5-7L2 9.5 9 9z"
    private const val CHECK = "M4 12l5 5L20 6"
    private const val CLOSE = "M5 5l14 14M19 5L5 19"
    private const val PLUS = "M12 4v16M4 12h16"
    private const val ONION = "M12 3c-1 3-6 5-6 11a6 6 0 0 0 12 0c0-6-5-8-6-11zM12 9c-1 2-3 3.5-3 6a3 3 0 0 0 6 0c0-2.5-2-4-3-6z"
    private const val POWER = "M12 3v9M6.5 6.5a8 8 0 1 0 11 0"
    private const val KEYBOARD = "M3 6h18v12H3zM7 10v.1M11 10v.1M15 10v.1M7 14h10"
    private const val SIREN = "M6 18V12a6 6 0 0 1 12 0v6M4 18h16v3H4zM12 3V1M4.5 6L3 4.5M19.5 6L21 4.5"
    private const val SCROLL = "M7 3h11v15a3 3 0 0 1-3 3H6a3 3 0 0 1-3-3v-2h11v2a3 3 0 0 0 3 3M7 3a3 3 0 0 0-3 3v10M10 8h5M10 12h5"
    private const val STOP = "M5 5h14v14H5z"
    private const val MOON = "M20 14a8 8 0 1 1-10-10 6.5 6.5 0 0 0 10 10z"
    private const val CLOCK = "M3 12a9 9 0 1 0 18 0a9 9 0 1 0 -18 0M12 7v5l3 3"
    private const val DROP = "M12 3s6 7 6 11a6 6 0 0 1-12 0c0-4 6-11 6-11z"
    private const val CHART = "M4 20V10M10 20V4M16 20v-7M22 20H2"
    private const val GLOBE = "M3 12a9 9 0 1 0 18 0a9 9 0 1 0 -18 0M3 12h18M12 3c3 3 3 15 0 18M12 3c-3 3-3 15 0 18"
    private const val CAL = "M4 6h16v14H4zM4 10h16M9 3v5M15 3v5"
    private const val UPDOWN = "M8 20V5M4 9l4-4 4 4M16 4v15M12 15l4 4 4-4"
    private const val TARGET = "M3 12a9 9 0 1 0 18 0a9 9 0 1 0 -18 0M8 12a4 4 0 1 0 8 0a4 4 0 1 0 -8 0M12 12v.1"

    private val PATHS: Map<String, String> = mapOf(
        "🎧" to HEADPHONES, "🎲" to DICE, "🔒" to LOCK, "🔐" to LOCK, "🔑" to KEY, "📁" to FOLDER, "🗂" to FOLDER,
        "🖼" to PICTURE, "📷" to CAMERA, "📸" to CAMERA, "📺" to TV, "📎" to CLIP, "📄" to DOC, "📝" to DOC, "📖" to BOOK,
        "📚" to BOOK, "📜" to SCROLL, "👍" to THUMB_UP, "👎" to THUMB_DOWN, "🎙" to MIC, "🎤" to MIC, "♥" to HEART, "♡" to HEART,
        "❤" to HEART, "🔍" to SEARCH, "🔎" to SEARCH, "🔊" to SPEAKER, "🔉" to SPEAKER, "🔈" to SPEAKER, "🔇" to MUTE,
        "📌" to PIN, "📍" to PIN, "⤓" to DOWNLOAD, "⬇" to DOWNLOAD, "📥" to DOWNLOAD, "⬆" to UPLOAD, "📤" to UPLOAD,
        "🤫" to HUSH, "🔕" to HUSH, "🔔" to BELL, "📱" to PHONE, "📦" to BOX, "🎮" to GAME, "🕹" to GAME, "✎" to EDIT,
        "🖊" to EDIT, "✏" to EDIT, "⚡" to BOLT, "☁" to CLOUD, "🧩" to PUZZLE, "🖥" to DESKTOP, "💻" to DESKTOP, "👤" to PERSON,
        "🎵" to MUSIC, "🎶" to MUSIC, "♪" to MUSIC, "🎬" to FILM, "🎞" to FILM, "💡" to BULB, "⏸" to PAUSE, "⏯" to PLAY,
        "▶" to PLAY, "⏮" to PREV, "⏭" to NEXT, "⌚" to WATCH, "🛡" to SHIELD, "⚠" to WARN, "🚨" to SIREN, "🗑" to TRASH,
        "🗄" to DRIVE, "💾" to DRIVE, "💽" to DRIVE, "🔗" to LINK, "🔄" to SYNC, "↻" to SYNC, "🏠" to HOME, "⌂" to HOME,
        "✨" to SPARKLE, "✦" to SPARKLE, "★" to STAR, "☆" to STAR, "⭐" to STAR, "✓" to CHECK, "✔" to CHECK, "☑" to CHECK,
        "✅" to CHECK, "✕" to CLOSE, "✗" to CLOSE, "❌" to CLOSE, "➕" to PLUS, "🧅" to ONION, "⏻" to POWER, "⌨" to KEYBOARD,
        "⛔" to STOP, "⏹" to STOP, "🌙" to MOON, "⏰" to CLOCK, "⏱" to CLOCK, "🕐" to CLOCK,
        "💧" to DROP, "📊" to CHART, "📈" to CHART, "🖨" to DOC, "🔥" to BOLT, "🌐" to GLOBE, "🧠" to SPARKLE, "📅" to CAL, "📆" to CAL,
        "◉" to WATCH, "⇅" to UPDOWN, "⇵" to UPDOWN, "↕" to UPDOWN, "↻" to SYNC, "🔄" to SYNC, "◎" to TARGET, "🎯" to TARGET,
    )
    /** Quiet / timer actions get the sand disc (A2); everything else the accent. */
    private val QUIET = setOf("🤫", "🔕", "⏸", "🌙", "⏰", "⏱", "🕐", "🔇")
    private val LEAD = Regex("^\\s*([\\x{1F000}-\\x{1FAFF}\\x{2190}-\\x{21FF}\\x{2300}-\\x{23FF}\\x{25A0}-\\x{27BF}\\x{2900}-\\x{297F}\\x{2B00}-\\x{2BFF}])\\x{FE0F}?\\s*")

    /** The line-icon path for one emoji (null = none). */
    fun path(e: String): String? = PATHS[e]

    class Split(val path: String?, val rest: String, val quiet: Boolean)
    private val cache = HashMap<String, Split>()   // labels hold counts and sizes, so it is emptied when it gets long

    /** The label's leading emoji as a line-icon path (null = none / unknown) and the label without it. */
    fun split(text: String): Split = cache[text] ?: cut(text).also { if (cache.size >= 1000) cache.clear(); cache[text] = it }

    private fun cut(text: String): Split {
        val m = LEAD.find(text) ?: return Split(null, text, false)
        val e = m.groupValues[1]
        val p = PATHS[e] ?: return Split(null, text, false)
        return Split(p, text.substring(m.range.last + 1), e in QUIET)
    }
}

/** A2: a line icon in a small tinted disc, for chips. */
@Composable
fun IconDisc(path: String, tint: Color, size: Dp = 20.dp) {
    Box(Modifier.size(size).clip(CircleShape).background(tint.copy(alpha = .25f)), contentAlignment = Alignment.Center) {
        LineIcon(path, tint, size * .66f, 24f)
    }
}

/** Pick A1 for plain text labels (TextButtons, rating marks): a known leading emoji is drawn as a line icon.
 *  2026-12-08: takes the usual Text options too, so any Text("🎧 …") can become IconText("🎧 …"). */
@Composable
fun IconText(text: String, modifier: Modifier = Modifier, color: Color = Color.Unspecified, fontSize: TextUnit = TextUnit.Unspecified,
             iconSize: Dp = 16.dp, fontWeight: FontWeight? = null, style: androidx.compose.ui.text.TextStyle = androidx.compose.material3.LocalTextStyle.current,
             maxLines: Int = Int.MAX_VALUE, softWrap: Boolean = true, overflow: TextOverflow = TextOverflow.Clip, lineHeight: TextUnit = TextUnit.Unspecified,
             textAlign: TextAlign? = null) {
    val ink = if (color != Color.Unspecified) color else if (style.color != Color.Unspecified) style.color else androidx.compose.material3.LocalContentColor.current
    val sp0 = EmojiIcon.split(text)
    if (sp0.path == null) { Text(text, modifier, color = color, fontSize = fontSize, fontWeight = fontWeight, style = style, maxLines = maxLines,
        softWrap = softWrap, overflow = overflow, lineHeight = lineHeight, textAlign = textAlign); return }
    Row(modifier, verticalAlignment = Alignment.CenterVertically) {
        LineIcon(sp0.path, ink, iconSize, 24f)
        if (sp0.rest.isNotBlank()) { Spacer(Modifier.width(6.dp)); Text(sp0.rest, color = color, fontSize = fontSize, fontWeight = fontWeight, style = style,
            maxLines = maxLines, softWrap = softWrap, overflow = overflow, lineHeight = lineHeight, textAlign = textAlign) }
    }
}


/** 2026-12-08 (owner: "make the icons look way better"): a line icon on a rounded, tinted badge with a light top edge. */
@Composable
fun IconBadge(path: String, tint: Color, size: Dp = 40.dp) {
    val r = RoundedCornerShape(size * .32f)
    Box(Modifier.size(size).clip(r)
        .background(Brush.linearGradient(listOf(tint.copy(alpha = .30f), tint.copy(alpha = .10f))))
        .border(1.dp, Brush.verticalGradient(listOf(Color.White.copy(alpha = .18f), Color.Transparent)), r),
        contentAlignment = Alignment.Center) {
        LineIcon(path, tint, size * .55f, 24f)
    }
}
