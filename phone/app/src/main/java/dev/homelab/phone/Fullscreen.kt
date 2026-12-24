package dev.homelab.phone

import android.app.Activity
import android.content.Context
import android.content.ContextWrapper
import android.view.WindowManager
import androidx.activity.compose.BackHandler
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.platform.LocalContext
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import androidx.core.view.WindowInsetsControllerCompat

/** True video full screen for the watchers: hides the app chrome and the Android system bars together. */
internal fun fullscreenLabel(active: Boolean): String = if (active) "Exit full screen" else "Full screen"

/** The player screens own one of these; it restores the bars on dispose and Back leaves full screen first. */
@Composable
internal fun rememberFullscreen(): FullscreenState {
    val ctx = LocalContext.current
    val state = remember { FullscreenState() }
    DisposableEffect(ctx) { onDispose { state.set(ctx, false) } }
    BackHandler(enabled = state.active) { state.set(ctx, false) }
    return state
}

internal class FullscreenState internal constructor() {
    var active by mutableStateOf(false)
        private set

    fun enter(ctx: Context) = set(ctx, true)
    fun exit(ctx: Context) = set(ctx, false)
    fun toggle(ctx: Context) = set(ctx, !active)

    internal fun set(ctx: Context, on: Boolean) {
        val activity = ctx.findActivity() ?: return
        active = on
        val controller = WindowCompat.getInsetsController(activity.window, activity.window.decorView)
        if (on) {
            controller.hide(WindowInsetsCompat.Type.systemBars())
            controller.systemBarsBehavior = WindowInsetsControllerCompat.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
            activity.window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        } else {
            controller.show(WindowInsetsCompat.Type.systemBars())
            activity.window.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        }
    }
}

private fun Context.findActivity(): Activity? = when (this) {
    is Activity -> this
    is ContextWrapper -> baseContext.findActivity()
    else -> null
}
