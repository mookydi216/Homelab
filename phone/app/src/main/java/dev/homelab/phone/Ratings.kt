package dev.homelab.phone

import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.launch
import org.json.JSONObject

/**
 * 👍 / 👎 on films, series, anime, books, book series and manga (owner 2026-11-30). Saved on the server
 * (/v1/assistant/rate) so the assistant learns the owner's taste and never cleans up something he liked.
 * Tapping the active one again clears it.
 */
internal object Ratings {
    fun next(current: Int, tapped: Int): Int = if (current == tapped) 0 else tapped
}

@Composable
fun RateButtons(id: String, kind: String, key: String, title: String) {
    if (key.isBlank()) return
    var rating by remember(kind, key) { mutableIntStateOf(0) }
    val scope = rememberCoroutineScope()
    val p = ThemeState.palette
    LaunchedEffect(kind, key) {
        rating = runCatching {
            (Repo.callAny(id, "GET", "/v1/assistant/ratings?kind=${android.net.Uri.encode(kind)}&key=${android.net.Uri.encode(key)}") as? JSONObject)
                ?.optInt("rating") ?: 0
        }.getOrDefault(0)
    }
    fun set(tapped: Int) {
        val want = Ratings.next(rating, tapped)
        val before = rating
        rating = want
        scope.launch {
            runCatching {
                Repo.callAny(id, "POST", "/v1/assistant/rate", JSONObject().put("kind", kind).put("key", key)
                    .put("title", title).put("rating", want))
            }.onFailure { rating = before }
        }
    }
    Row(horizontalArrangement = Arrangement.spacedBy(2.dp)) {
        TextButton(onClick = { set(1) }) { IconText(if (rating == 1) "👍 Liked" else "👍", fontSize = 13.sp, color = if (rating == 1) p.acc else p.mute) }
        TextButton(onClick = { set(-1) }) { IconText(if (rating == -1) "👎 Not for me" else "👎", fontSize = 13.sp, color = if (rating == -1) p.bad else p.mute) }
    }
}
