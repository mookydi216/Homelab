package dev.homelab

import android.app.RemoteInput
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.foundation.gestures.calculateZoom
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.input.pointer.PointerEventPass
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.unit.Density
import androidx.wear.input.RemoteInputIntentHelper
import kotlin.math.pow

/**
 * App-wide text zoom. Text is re-laid out at the new size (not a bitmap blow-up), so
 * zoomed messages still wrap to the round screen.
 */
object Zoom {
    const val MIN = 0.6f
    const val MAX = 2.5f

    var scale by mutableFloatStateOf(1f)

    /** Time of the last change, so screens can flash a "130%" indicator. */
    var changedAt by mutableLongStateOf(0L)

    fun set(value: Float) {
        val v = value.coerceIn(MIN, MAX)
        if (v == scale) return
        scale = v
        changedAt = System.currentTimeMillis()
        Repo.prefs.zoom = v
    }

    /** Bezel click = exactly ±10 %; smooth crowns zoom proportionally. */
    fun rotate(pixels: Float, detent: Boolean) =
        set(if (detent) Math.round((scale + 0.1f * Math.signum(pixels)) * 10) / 10f else scale + pixels / 600f)

    val percent get() = (scale * 100).toInt()
}

/** Applies the zoom to every `sp` size below it. */
@Composable
fun Zoomed(content: @Composable () -> Unit) {
    val d = LocalDensity.current
    CompositionLocalProvider(LocalDensity provides Density(d.density, d.fontScale * Zoom.scale), content = content)
}

/**
 * Two-finger pinch anywhere on the screen zooms. Runs in the Initial pass so it can
 * claim the pinch before the list sees it, while one-finger swipes still scroll.
 * Amplified so a small pinch near the centre is enough: on the Watch Ultra, fingers
 * near the edge are taken by the touch bezel, which made zooming out unreliable.
 */
fun Modifier.pinchToZoom(onZoom: (Float) -> Unit = { Zoom.set(Zoom.scale * it.pow(1.8f)) }): Modifier =
    pointerInput(Unit) {
        awaitEachGesture {
            awaitFirstDown(requireUnconsumed = false)
            do {
                val event = awaitPointerEvent(PointerEventPass.Initial)
                if (event.changes.count { it.pressed } >= 2) {
                    val z = event.calculateZoom()
                    if (z != 1f) {
                        onZoom(z)
                        event.changes.forEach { it.consume() }
                    }
                }
            } while (event.changes.any { it.pressed })
        }
    }

/** Launches the system Wear input (voice, keyboard, handwriting on Galaxy). */
@Composable
fun rememberTextInput(label: String, onCancel: () -> Unit = {}, onText: (String) -> Unit): () -> Unit {
    val callback by rememberUpdatedState(onText)
    val cancel by rememberUpdatedState(onCancel)
    val launcher = rememberLauncherForActivityResult(ActivityResultContracts.StartActivityForResult()) { result ->
        val text = result.data?.let { RemoteInput.getResultsFromIntent(it) }?.getCharSequence("text")?.toString()?.trim()
        if (!text.isNullOrEmpty()) callback(text) else cancel()
    }
    return {
        val intent = RemoteInputIntentHelper.createActionRemoteInputIntent()
        RemoteInputIntentHelper.putRemoteInputsExtra(intent, listOf(RemoteInput.Builder("text").setLabel(label).build()))
        launcher.launch(intent)
    }
}
