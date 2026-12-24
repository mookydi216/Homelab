package dev.homelab.phone

import androidx.compose.animation.core.LinearEasing
import androidx.compose.animation.core.RepeatMode
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.tween
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.drawscope.DrawScope
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.drawscope.rotate
import androidx.compose.ui.graphics.nativeCanvas
import androidx.compose.ui.graphics.toArgb
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlin.math.PI
import kotlin.math.abs
import kotlin.math.cos
import kotlin.math.sin

/** 2026-12-02 (J11, owner pick): small animated pictures with a friendly line wherever a list can be empty.
 *  2026-12-06 (owner): the open-book page turn was broken (two lines swinging over the right page) and the owner
 *  wants the same kind of picture everywhere, a different one per place: film for Watch, notes for Music, a folder
 *  for Files, a heart for Liked, a bell for alerts, a pad for games, an orbit for "all caught up", a cloud when the
 *  server is away, a lock for the vault, a magnifier for searches with no hits, a check for "all good". */
enum class EmptyKind { NAP, BOX, BOOK, FILM, MUSIC, FOLDER, HEART, BELL, GAME, ORBIT, CLOUD, LOCK, SEARCH, CHECK, MANGA, ANIME, SERIES, PHOTO, MAIL }

private val Pal get() = ThemeState.palette

@Composable
fun EmptyArt(kind: EmptyKind, title: String, line: String = "") {
    val t = rememberInfiniteTransition(label = "empty")
    val phase by t.animateFloat(0f, 1f, infiniteRepeatable(tween(if (kind == EmptyKind.ORBIT) 6000 else 2800, easing = LinearEasing),
        RepeatMode.Restart), label = "phase")
    val ctx = androidx.compose.ui.platform.LocalContext.current
    val reduce = androidx.compose.runtime.remember {    // "Remove animations" in Android settings: hold one still frame
        runCatching { android.provider.Settings.Global.getFloat(ctx.contentResolver, android.provider.Settings.Global.ANIMATOR_DURATION_SCALE, 1f) == 0f }
            .getOrDefault(false)
    }
    Column(Modifier.fillMaxWidth().padding(vertical = 18.dp, horizontal = 12.dp), horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.spacedBy(6.dp)) {
        Canvas(Modifier.size(88.dp)) {
            val p = if (reduce) 0.25f else phase   // read while drawing: only the picture is redone, not the page
            drawEmpty(kind, p)
            // idea 15 (2026-12-07): every empty state gets a small orbit - a tilted ring and a planet going round
            if (kind != EmptyKind.ORBIT) {
                val c = Offset(size.width / 2f, size.height / 2f)
                val rx = size.width * .50f; val ry = size.height * .16f
                drawOval(Pal.acc2.copy(alpha = .28f), Offset(c.x - rx, c.y + size.height * .26f - ry), Size(rx * 2, ry * 2), style = Stroke(1.2f * density))
                val a = p * 2f * PI.toFloat()
                drawCircle(Pal.acc2, 3.2f * density, Offset(c.x + rx * cos(a), c.y + size.height * .26f + ry * sin(a)))
            }
        }
        Text(title, fontSize = 15.sp, fontWeight = FontWeight.SemiBold, color = Pal.text, textAlign = TextAlign.Center)
        if (line.isNotBlank()) Text(line, fontSize = 12.sp, color = Pal.mute, textAlign = TextAlign.Center)
    }
}

private fun DrawScope.drawEmpty(kind: EmptyKind, phase: Float) {
    val acc = Pal.acc
    val acc2 = Pal.acc2
    val mute = Pal.mute
    val bg = Pal.bg
    val surf = Pal.surf2
    val w = size.width
    val h = size.height
    val line = 2.5f * density
    val wave = sin(phase * 2f * PI.toFloat())
    when (kind) {
        EmptyKind.NAP -> {                                     // a sleepy moon with floating z's
            val r = w * 0.30f
            val c = Offset(w * 0.42f, h * 0.58f)
            drawCircle(acc.copy(alpha = .9f), r, c)
            drawCircle(bg, r * 0.82f, c + Offset(r * 0.42f, -r * 0.22f))
            for (i in 0 until 3) {
                val q = (phase + i / 3f) % 1f
                val paint = android.graphics.Paint().apply { color = mute.copy(alpha = (1f - q) * .9f).toArgb(); textSize = (12f + 8f * q) * density; isAntiAlias = true }
                drawContext.canvas.nativeCanvas.drawText("z", w * (0.62f + 0.14f * q), h * (0.42f - 0.34f * q), paint)
            }
        }
        EmptyKind.BOX -> {                                     // an empty box whose lid bobs
            val bob = wave * 3f * density
            drawRoundRect(mute, Offset(w * 0.15f, h * 0.45f), Size(w * 0.70f, h * 0.40f), CornerRadius(6f * density), style = Stroke(line))
            drawRoundRect(acc, Offset(w * 0.10f, h * 0.32f + bob), Size(w * 0.80f, h * 0.13f), CornerRadius(5f * density), style = Stroke(line))
        }
        EmptyKind.BOOK -> {                                    // an open book; one page lifts and turns over the spine
            val top = h * 0.28f
            val bottom = h * 0.74f
            val spine = w * 0.5f
            val pw = w * 0.38f
            drawRoundRect(mute, Offset(spine - pw, top), Size(pw, bottom - top), CornerRadius(4f * density), style = Stroke(line))
            drawRoundRect(mute, Offset(spine, top), Size(pw, bottom - top), CornerRadius(4f * density), style = Stroke(line))
            drawLine(mute, Offset(spine, top), Offset(spine, bottom), line)
            // the turning page: its free edge goes from the right (x = +1) to the left (x = -1) and back is a new page
            val x = cos(phase * PI.toFloat())                   // +1 -> -1 over one cycle
            val lift = (1f - abs(x)) * h * 0.06f                 // the page bows up while it stands upright
            val edge = spine + pw * x
            val page = Path().apply {
                moveTo(spine, top); quadraticBezierTo((spine + edge) / 2f, top - lift, edge, top)
                lineTo(edge, bottom); quadraticBezierTo((spine + edge) / 2f, bottom - lift, spine, bottom); close()
            }
            drawPath(page, surf)
            drawPath(page, acc, style = Stroke(line))
            for (k in 1..3) {                                    // text lines on the turning page
                val y = top + (bottom - top) * (0.22f * k)
                drawLine(acc.copy(alpha = .45f), Offset(spine + (edge - spine) * 0.2f, y), Offset(spine + (edge - spine) * 0.8f, y), line * .6f)
            }
        }
        EmptyKind.FILM -> {                                    // a film reel turning, strip running out
            val c = Offset(w * 0.42f, h * 0.46f)
            val r = w * 0.28f
            drawCircle(mute, r, c, style = Stroke(line))
            rotate(phase * 360f, c) {
                for (k in 0 until 5) {
                    val a = k * 2f * PI.toFloat() / 5f
                    drawCircle(acc, r * 0.22f, c + Offset(cos(a) * r * 0.55f, sin(a) * r * 0.55f), style = Stroke(line * .8f))
                }
            }
            drawCircle(acc, r * 0.12f, c)
            val y = c.y + r
            drawLine(mute, Offset(c.x, y), Offset(w * 0.92f, y), line)
            for (k in 0 until 4) {
                val x = w * 0.48f + ((k / 4f + phase) % 1f) * w * 0.42f
                drawRect(acc2.copy(alpha = .8f), Offset(x, y - 3f * density), Size(5f * density, 6f * density))
            }
        }
        EmptyKind.MUSIC -> {                                   // two notes bouncing out of step
            for (k in 0 until 2) {
                val b = sin((phase + k * .5f) * 2f * PI.toFloat()) * 5f * density
                val x = w * (0.32f + 0.32f * k)
                val y = h * (0.66f - 0.06f * k) + b
                drawCircle(if (k == 0) acc else acc2, w * 0.08f, Offset(x, y))
                drawLine(mute, Offset(x + w * 0.075f, y), Offset(x + w * 0.075f, y - h * 0.38f), line)
            }
            drawLine(mute, Offset(w * 0.395f, h * 0.28f + sin(phase * 2f * PI.toFloat()) * 5f * density),
                Offset(w * 0.715f, h * 0.22f + sin((phase + .5f) * 2f * PI.toFloat()) * 5f * density), line * 1.6f)
        }
        EmptyKind.FOLDER -> {                                  // a folder whose front flap breathes open
            val open = (wave + 1f) / 2f
            drawRoundRect(mute, Offset(w * 0.14f, h * 0.30f), Size(w * 0.30f, h * 0.10f), CornerRadius(4f * density), style = Stroke(line))
            drawRoundRect(mute, Offset(w * 0.14f, h * 0.36f), Size(w * 0.72f, h * 0.42f), CornerRadius(6f * density), style = Stroke(line))
            val front = Path().apply {
                moveTo(w * 0.14f, h * 0.78f); lineTo(w * 0.86f, h * 0.78f)
                lineTo(w * (0.86f + 0.04f * open), h * (0.48f + 0.06f * open)); lineTo(w * (0.18f + 0.04f * open), h * (0.48f + 0.06f * open)); close()
            }
            drawPath(front, surf)
            drawPath(front, acc, style = Stroke(line))
        }
        EmptyKind.HEART -> {                                   // a heart beating softly
            val s = 1f + 0.08f * maxOf(0f, sin(phase * 4f * PI.toFloat()))
            val c = Offset(w / 2f, h * 0.52f)
            val r = w * 0.17f * s
            val heart = Path().apply {
                moveTo(c.x, c.y + r * 1.5f)
                cubicTo(c.x - r * 2.4f, c.y + r * 0.1f, c.x - r * 1.2f, c.y - r * 1.8f, c.x, c.y - r * 0.55f)
                cubicTo(c.x + r * 1.2f, c.y - r * 1.8f, c.x + r * 2.4f, c.y + r * 0.1f, c.x, c.y + r * 1.5f); close()
            }
            drawPath(heart, acc.copy(alpha = .25f))
            drawPath(heart, acc, style = Stroke(line))
        }
        EmptyKind.BELL -> {                                    // a quiet bell swinging a little
            val pivot = Offset(w / 2f, h * 0.20f)
            rotate(wave * 12f, pivot) {
                val bell = Path().apply {
                    moveTo(w * 0.30f, h * 0.68f); quadraticBezierTo(w * 0.32f, h * 0.26f, w * 0.5f, h * 0.24f)
                    quadraticBezierTo(w * 0.68f, h * 0.26f, w * 0.70f, h * 0.68f); close()
                }
                drawPath(bell, surf)
                drawPath(bell, mute, style = Stroke(line))
                drawCircle(acc, w * 0.05f, Offset(w / 2f, h * 0.74f))
            }
            drawLine(mute, Offset(w * 0.24f, h * 0.68f), Offset(w * 0.76f, h * 0.68f), line)
        }
        EmptyKind.GAME -> {                                    // a game pad, its buttons blinking in turn
            drawRoundRect(mute, Offset(w * 0.12f, h * 0.34f), Size(w * 0.76f, h * 0.36f), CornerRadius(14f * density), style = Stroke(line))
            drawLine(mute, Offset(w * 0.24f, h * 0.52f), Offset(w * 0.38f, h * 0.52f), line)
            drawLine(mute, Offset(w * 0.31f, h * 0.45f), Offset(w * 0.31f, h * 0.59f), line)
            for (k in 0 until 2) {
                val on = ((phase * 2f).toInt() % 2) == k
                drawCircle(if (on) acc else mute.copy(alpha = .5f), w * 0.045f, Offset(w * (0.62f + 0.1f * k), h * (0.56f - 0.08f * k)))
            }
        }
        EmptyKind.ORBIT -> {                                   // a small planet; a moon circles it (space looks)
            val c = Offset(w / 2f, h / 2f)
            drawCircle(mute.copy(alpha = .5f), w * 0.36f, c, style = Stroke(line * .6f))
            drawCircle(acc2.copy(alpha = .85f), w * 0.16f, c)
            drawCircle(bg.copy(alpha = .35f), w * 0.11f, c + Offset(w * 0.05f, -w * 0.04f))
            val a = phase * 2f * PI.toFloat()
            drawCircle(acc, w * 0.05f, c + Offset(cos(a) * w * 0.36f, sin(a) * w * 0.36f))
            for (k in 0 until 4) {                            // a few far stars twinkling
                val tw = (sin((phase * 2f + k * .37f) * 2f * PI.toFloat()) + 1f) / 2f
                drawCircle(mute.copy(alpha = .25f + .5f * tw), 1.4f * density, Offset(w * (0.12f + 0.24f * k), h * (0.10f + 0.27f * (k % 2))))
            }
        }
        EmptyKind.CLOUD -> {                                   // a cloud drifting, an unplugged cable under it
            val dx = wave * 4f * density
            val c = Offset(w / 2f + dx, h * 0.42f)
            drawCircle(mute, w * 0.14f, c + Offset(-w * 0.14f, w * 0.03f), style = Stroke(line))
            drawCircle(mute, w * 0.18f, c + Offset(w * 0.03f, -w * 0.03f), style = Stroke(line))
            drawCircle(mute, w * 0.12f, c + Offset(w * 0.19f, w * 0.05f), style = Stroke(line))
            val gap = (wave + 1f) * 2f * density
            drawLine(acc, Offset(w * 0.22f, h * 0.82f), Offset(w * 0.46f - gap, h * 0.82f), line, StrokeCap.Round)
            drawLine(acc, Offset(w * 0.54f + gap, h * 0.82f), Offset(w * 0.78f, h * 0.82f), line, StrokeCap.Round)
        }
        EmptyKind.LOCK -> {                                    // a padlock; its shackle clicks shut
            val lift = maxOf(0f, wave) * h * 0.05f
            drawArc(mute, 180f, 180f, false, Offset(w * 0.32f, h * 0.20f - lift), Size(w * 0.36f, h * 0.34f), style = Stroke(line))
            drawRoundRect(surf, Offset(w * 0.24f, h * 0.42f), Size(w * 0.52f, h * 0.38f), CornerRadius(8f * density))
            drawRoundRect(acc, Offset(w * 0.24f, h * 0.42f), Size(w * 0.52f, h * 0.38f), CornerRadius(8f * density), style = Stroke(line))
            drawCircle(acc, w * 0.05f, Offset(w / 2f, h * 0.58f))
        }
        EmptyKind.SEARCH -> {                                  // a magnifier sweeping over empty ground
            val c = Offset(w * (0.42f + 0.12f * wave), h * 0.44f)
            drawCircle(acc, w * 0.17f, c, style = Stroke(line))
            drawLine(acc, c + Offset(w * 0.12f, w * 0.12f), c + Offset(w * 0.26f, w * 0.26f), line * 1.4f, StrokeCap.Round)
            drawLine(mute.copy(alpha = .5f), Offset(w * 0.1f, h * 0.86f), Offset(w * 0.9f, h * 0.86f), line * .6f)
        }
        EmptyKind.CHECK -> {                                   // a ring and a tick that draws itself
            val c = Offset(w / 2f, h / 2f)
            drawCircle(acc.copy(alpha = .2f), w * 0.34f, c)
            drawCircle(acc, w * 0.34f, c, style = Stroke(line))
            val q = minOf(1f, phase * 1.6f)
            val a = Offset(w * 0.34f, h * 0.52f)
            val b = Offset(w * 0.46f, h * 0.63f)
            val e = Offset(w * 0.67f, h * 0.40f)
            if (q < 0.4f) drawLine(acc, a, a + (b - a) * (q / 0.4f), line * 1.3f, StrokeCap.Round)
            else {
                drawLine(acc, a, b, line * 1.3f, StrokeCap.Round)
                drawLine(acc, b, b + (e - b) * ((q - 0.4f) / 0.6f), line * 1.3f, StrokeCap.Round)
            }
        }
        EmptyKind.MANGA -> {                                   // a comic page whose panels light up one by one
            val l = w * .26f; val t = h * .14f; val pw = w * .48f; val ph = h * .62f
            drawRect(surf, Offset(l, t), Size(pw, ph))
            val cells = listOf(Offset(0f, 0f) to Size(.55f, .4f), Offset(.6f, 0f) to Size(.4f, .4f), Offset(0f, .45f) to Size(1f, .55f))
            cells.forEachIndexed { i, (o, sz) ->
                val lit = ((phase * 3f).toInt() % 3) == i
                drawRect(if (lit) acc else mute.copy(alpha = .5f), Offset(l + pw * o.x + 3f, t + ph * o.y + 3f), Size(pw * sz.width - 6f, ph * sz.height - 6f), style = Stroke(line))
            }
        }
        EmptyKind.ANIME -> {                                   // a little TV with a twinkling star
            drawRoundRect(acc, Offset(w * .2f, h * .22f), Size(w * .6f, h * .42f), androidx.compose.ui.geometry.CornerRadius(10f, 10f), style = Stroke(line))
            drawLine(acc, Offset(w * .4f, h * .12f), Offset(w * .5f, h * .22f), line, StrokeCap.Round)
            drawLine(acc, Offset(w * .6f, h * .12f), Offset(w * .5f, h * .22f), line, StrokeCap.Round)
            val st = .5f + .5f * wave
            val sc = Offset(w * .5f, h * .43f); val r = w * .08f * (.6f + .4f * st)
            drawLine(acc2, sc - Offset(r, 0f), sc + Offset(r, 0f), line, StrokeCap.Round)
            drawLine(acc2, sc - Offset(0f, r), sc + Offset(0f, r), line, StrokeCap.Round)
        }
        EmptyKind.SERIES -> {                                  // three stacked episode cards sliding
            for (i in 2 downTo 0) {
                val dx = i * w * .07f + (if (i == 0) wave * w * .03f else 0f)
                drawRoundRect(if (i == 0) acc else mute.copy(alpha = .5f + .15f * (2 - i)), Offset(w * .2f + dx, h * (.24f - i * .05f)), Size(w * .5f, h * .34f),
                    androidx.compose.ui.geometry.CornerRadius(8f, 8f), style = Stroke(line))
            }
        }
        EmptyKind.PHOTO -> {                                   // a frame with a sun rising over hills
            drawRoundRect(acc, Offset(w * .2f, h * .2f), Size(w * .6f, h * .45f), androidx.compose.ui.geometry.CornerRadius(8f, 8f), style = Stroke(line))
            drawCircle(acc2, w * .06f, Offset(w * .62f, h * (.42f - .08f * (.5f + .5f * wave))))
            drawLine(mute, Offset(w * .24f, h * .6f), Offset(w * .42f, h * .44f), line, StrokeCap.Round)
            drawLine(mute, Offset(w * .42f, h * .44f), Offset(w * .56f, h * .58f), line, StrokeCap.Round)
        }
        EmptyKind.MAIL -> {                                    // an envelope whose flap opens and closes
            val l = w * .2f; val t = h * .26f; val ew = w * .6f; val eh = h * .38f
            drawRect(acc, Offset(l, t), Size(ew, eh), style = Stroke(line))
            val fy = t + eh * (.5f - .45f * (.5f + .5f * wave))
            drawLine(acc, Offset(l, t), Offset(l + ew / 2, fy), line, StrokeCap.Round)
            drawLine(acc, Offset(l + ew, t), Offset(l + ew / 2, fy), line, StrokeCap.Round)
        }
    }
}
