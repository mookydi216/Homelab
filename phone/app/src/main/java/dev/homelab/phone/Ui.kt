package dev.homelab.phone

import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.layout.positionInParent

import androidx.compose.ui.layout.onGloballyPositioned

import androidx.compose.foundation.shape.RoundedCornerShape
import android.content.Intent
import android.net.Uri
import android.os.Build
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Card
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.TextButton
import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.dynamicDarkColorScheme
import androidx.compose.material3.dynamicLightColorScheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.em
import androidx.compose.ui.unit.sp
import androidx.compose.ui.text.font.FontFamily

@Composable
fun Dot(color: Color, size: Int = 10) = Box(Modifier.size(size.dp).clip(CircleShape).background(color))

fun levelColor(percent: Int) = when {
    percent >= 90 -> Bad
    percent >= 75 -> Warn
    else -> Good
}

@Composable
fun Meter(label: String, percent: Int, detail: String = "$percent%") {
    Column(Modifier.fillMaxWidth().padding(vertical = 4.dp)) {
        Row(Modifier.fillMaxWidth().padding(bottom = 3.dp)) {
            Text(caps(label), fontSize = 12.sp, letterSpacing = if (fieldLook) 0.12.em else 0.02.em, fontFamily = bodyFont,
                maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f))
            Text(detail, fontSize = 12.sp, fontFamily = FontFamily.Monospace, maxLines = 1, overflow = TextOverflow.Ellipsis)
        }
        val pl = ThemeState.palette
        if (pl.round && !pl.glow) {   // Calm / Tonal: one smooth rounded bar
            Box(Modifier.fillMaxWidth().height(8.dp).clip(RoundedCornerShape(4.dp)).background(pl.fill)) {
                Box(Modifier.fillMaxWidth(percent.coerceIn(0, 100) / 100f).height(8.dp).clip(RoundedCornerShape(4.dp)).background(levelColor(percent)))
            }
        } else if (!pl.glow) Segments(percent, levelColor(percent)) else GlowBar(percent, levelColor(percent))
    }
}

/** A gauge as 20 segments, field-instrument style. */
@Composable
fun Segments(percent: Int, color: Color) {
    val p = ThemeState.palette
    val off = p.surf2
    val lit = (percent.coerceIn(0, 100) + 2) / 5
    Canvas(Modifier.fillMaxWidth().height(if (p.mono) 9.dp else if (p.round) 8.dp else 7.dp)) {
        val gap = (if (p.round) 3 else 2).dp.toPx()
        val w = (size.width - gap * 19) / 20
        val rad = androidx.compose.ui.geometry.CornerRadius(if (p.round) 3.dp.toPx() else 0f)
        for (i in 0 until 20) drawRoundRect(if (i < lit) color else off, Offset(i * (w + gap), 0f),
            androidx.compose.ui.geometry.Size(w, size.height), rad)
    }
}

/** High-tech gauge: one thin bar, cyan into the level colour (violet into rose when critical). */
@Composable
fun GlowBar(percent: Int, color: Color) {
    val p = ThemeState.palette
    val from = if (percent >= 90) p.acc2 else p.acc
    Canvas(Modifier.fillMaxWidth().height(6.dp)) {
        val rad = androidx.compose.ui.geometry.CornerRadius(4.dp.toPx())
        drawRoundRect(p.surf2, cornerRadius = rad)
        val w = size.width * percent.coerceIn(0, 100) / 100f
        if (w > 0f) drawRoundRect(androidx.compose.ui.graphics.Brush.horizontalGradient(listOf(from, color), 0f, w),
            size = androidx.compose.ui.geometry.Size(w, size.height), cornerRadius = rad)
    }
}

/** Small line chart; `max` null = scale to the data. */
@Composable
fun LineChart(title: String, series: List<Pair<List<Number>, Color>>, max: Float? = null, label: String = "") {
    Card(Modifier.fillMaxWidth()) {
        Column(Modifier.padding(12.dp)) {
            Row {
                Text(title, fontWeight = FontWeight.SemiBold, modifier = Modifier.weight(1f))
                Text(label, color = MaterialTheme.colorScheme.onSurfaceVariant, style = MaterialTheme.typography.bodySmall)
            }
            Spacer(Modifier.height(8.dp))
            val grid = MaterialTheme.colorScheme.outlineVariant
            Canvas(Modifier.fillMaxWidth().height(110.dp)) {
                val top = max ?: (series.flatMap { it.first }.maxOfOrNull { it.toFloat() } ?: 1f).coerceAtLeast(1f)
                for (i in 0..4) {
                    val y = size.height * i / 4
                    drawLine(grid, Offset(0f, y), Offset(size.width, y), strokeWidth = 1f)
                }
                for ((values, color) in series) {
                    if (values.size < 2) continue
                    val path = Path()
                    values.forEachIndexed { i, v ->
                        val x = size.width * i / (values.size - 1)
                        val y = size.height * (1f - (v.toFloat() / top).coerceIn(0f, 1f))
                        if (i == 0) path.moveTo(x, y) else path.lineTo(x, y)
                    }
                    drawPath(path, color, style = Stroke(width = 4f))
                }
            }
            Text("last hour", style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
    }
}

/** Ask before anything destructive. */
class Confirm {
    var pending by mutableStateOf<Pair<String, () -> Unit>?>(null)
    fun ask(question: String, action: () -> Unit) {
        Haptics.cue(Haptics.Cue.NEEDS_YOU)   // 2026-12-22 (QoL 9): a tap that removes something feels different
        pending = question to action
    }
}

@Composable
fun rememberConfirm(): Confirm {
    val c = remember { Confirm() }
    c.pending?.let { (question, action) ->
        AlertDialog(
            onDismissRequest = { c.pending = null },
            title = { Text(question) },
            confirmButton = { TextButton(onClick = { Haptics.cue(Haptics.Cue.DONE); c.pending = null; action() }) { Text("Yes") } },
            dismissButton = { TextButton(onClick = { c.pending = null }) { Text("Cancel") } },
        )
    }
    return c
}

fun openUrl(ctx: android.content.Context, url: String) {
    runCatching { ctx.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url)).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) }
}

/** Where each section title sits on a page (review 2 #20: Settings search jumps there). */
val LocalSectionMarks = androidx.compose.runtime.staticCompositionLocalOf<MutableMap<String, Int>?> { null }

private val SECTION_ICONS = mapOf("Guides" to PIco.BOOKS, "Server" to PIco.COMMAND, "Look" to PIco.APPS, "Text size" to PIco.APPS,
    "Feel (vibration on taps)" to PIco.BOLT, "Light or dark" to PIco.APPS, "Alerts while the app is closed" to PIco.PULSE,
    "Home screen widget" to PIco.MODULES, "App updates" to PIco.DOWNLOAD, "Data" to PIco.FOLDER, "Books on this phone" to PIco.BOOKS,
    "Security" to PIco.PROTECT)

@Composable
fun SectionTitle(text: String) {
    val marks = LocalSectionMarks.current
    val icon = if (marks != null) SECTION_ICONS[text] else null   // icon groups only on Settings
    Row(Modifier.padding(top = if (ThemeState.palette.round) 18.dp else 12.dp, bottom = 4.dp)
        .then(if (marks != null) Modifier.onGloballyPositioned { marks[text] = it.positionInParent().y.toInt() } else Modifier),
        verticalAlignment = Alignment.CenterVertically) {
        if (icon != null) { LineIcon(icon, ThemeState.palette.acc, 18.dp, box = 24f); Spacer(Modifier.width(8.dp)) }
        if (ThemeState.palette.round) Text(text, fontSize = 15.sp, fontWeight = androidx.compose.ui.text.font.FontWeight.SemiBold,
            color = ThemeState.palette.mute)
        else Text(text, style = MaterialTheme.typography.titleSmall, color = MaterialTheme.colorScheme.primary)
    }
}

@Composable
fun StatusLine(color: Color, text: String) {
    Row(verticalAlignment = Alignment.CenterVertically) {
        Dot(color)
        Spacer(Modifier.width(6.dp))
        Text(text, style = MaterialTheme.typography.bodySmall)
    }
}
