package dev.homelab.phone

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.gestures.detectVerticalDragGestures
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.runtime.setValue
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.runtime.Composable
import androidx.compose.animation.core.animateFloat
import androidx.compose.runtime.getValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp

/** 2026-12-06 (owner pick, idea 4 "shelf with rings"): unread count badge, top right of a cover. */
@Composable
fun UnreadBadge(n: Int, modifier: Modifier = Modifier) {
    if (n <= 0) return
    val p = ThemeState.palette
    Text(if (n > 99) "99+" else "$n", fontSize = 10.sp, fontWeight = FontWeight.Bold, color = p.bg,
        modifier = modifier.clip(RoundedCornerShape(50)).background(p.acc).padding(horizontal = 6.dp, vertical = 1.dp))
}

/** A small progress ring (how far you are), bottom left of a cover. */
@Composable
fun ProgressRing(frac: Float, modifier: Modifier = Modifier, size: Dp = 24.dp) {
    if (frac <= 0f) return
    val p = ThemeState.palette
    Box(modifier.size(size).clip(RoundedCornerShape(50)).background(Color.Black.copy(alpha = .45f)), contentAlignment = Alignment.Center) {
        Canvas(Modifier.size(size - 4.dp)) {
            val w = 2.5.dp.toPx()
            drawArc(Color.White.copy(alpha = .22f), 0f, 360f, false, Offset(w / 2, w / 2), Size(this.size.width - w, this.size.height - w), style = Stroke(w))
            drawArc(p.acc, -90f, 360f * frac.coerceIn(0f, 1f), false, Offset(w / 2, w / 2), Size(this.size.width - w, this.size.height - w),
                style = Stroke(w, cap = StrokeCap.Round))
        }
    }
}

/** 2026-12-06 (idea 7, owner pick): the server as a planet, its containers as moons. Healthy moons circle quietly and
 *  small; a problem moon is bigger, glows in warning colour and its name is written above the planet. */
@Composable
fun OrbitHealth(ov: Overview) {
    val p = ThemeState.palette
    val t = androidx.compose.animation.core.rememberInfiniteTransition(label = "orbit")
    val turn by t.animateFloat(0f, 360f, androidx.compose.animation.core.infiniteRepeatable(
        androidx.compose.animation.core.tween<Float>(90_000, easing = androidx.compose.animation.core.LinearEasing)), label = "turn")
    val moons = ov.containers.sortedBy { it.name }
    val bad = moons.filter { it.bad }
    androidx.compose.foundation.layout.Column(Modifier.padding(vertical = 4.dp), horizontalAlignment = Alignment.CenterHorizontally) {
        if (bad.isNotEmpty()) Text(bad.joinToString(" · ") { it.name + " needs a look" }, fontSize = 12.sp, color = p.warn, maxLines = 2)
        Canvas(Modifier.size(220.dp)) {
            val c = Offset(size.width / 2, size.height / 2)
            val r = size.minDimension
            listOf(.30f, .44f).forEach { k -> drawCircle(p.mute.copy(alpha = .25f), r * k, c, style = Stroke(1.dp.toPx(), pathEffect = androidx.compose.ui.graphics.PathEffect.dashPathEffect(floatArrayOf(6f, 8f)))) }
            drawCircle(androidx.compose.ui.graphics.Brush.radialGradient(listOf(p.acc2, p.acc, p.bg), center = c - Offset(r * .05f, r * .05f), radius = r * .2f), r * .15f, c)
            moons.forEachIndexed { i, m ->
                val ring = if (i % 2 == 0) .30f else .44f
                val a = Math.toRadians((turn * (if (ring < .4f) 1.4f else 1f) + i * 360f / moons.size.coerceAtLeast(1)).toDouble())
                val o = c + Offset((kotlin.math.cos(a) * r * ring).toFloat(), (kotlin.math.sin(a) * r * ring).toFloat())
                val col = if (m.bad) p.warn else if (m.running) p.good else p.mute
                if (m.bad) drawCircle(col.copy(alpha = .3f), 13.dp.toPx(), o)
                drawCircle(col, if (m.bad) 6.dp.toPx() else 3.5.dp.toPx(), o)
            }
        }
        Text("${ov.cpu}% CPU · ${ov.mem}% memory · ${moons.count { it.running }} of ${moons.size} services running", fontSize = 12.sp, color = p.mute)
    }
}

/** Idea 9: a thin strip along the top of the five main pages; pulling it down opens Find anything (every library,
 *  file, page and action). A small handle shows it is there. */
@Composable
fun androidx.compose.foundation.layout.BoxScope.PullDownSearch(nav: androidx.navigation.NavHostController) {
    val p = ThemeState.palette
    var pulled by androidx.compose.runtime.remember { androidx.compose.runtime.mutableFloatStateOf(0f) }
    var bar by androidx.compose.runtime.remember { androidx.compose.runtime.mutableStateOf(false) }
    if (bar) CommandBar(nav) { bar = false }
    Box(Modifier.align(Alignment.TopCenter).fillMaxWidth().height(40.dp)
        .pointerInput(Unit) {
            detectVerticalDragGestures(
                onDragEnd = { if (pulled > 90f) { Haptics.tap(); bar = true }; pulled = 0f },
                onDragCancel = { pulled = 0f },
            ) { change, dy -> change.consume(); pulled = (pulled + dy).coerceAtLeast(0f) }
        }, contentAlignment = Alignment.TopCenter) {
        Box(Modifier.padding(top = 4.dp).size(width = (36f + (pulled / 6f).coerceAtMost(40f)).dp, height = 4.dp)
            .clip(RoundedCornerShape(2.dp)).background(p.mute.copy(alpha = if (pulled > 0f) .7f else .25f)))
    }
}
