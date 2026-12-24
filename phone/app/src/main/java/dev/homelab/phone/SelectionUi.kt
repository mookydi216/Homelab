package dev.homelab.phone

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.RowScope
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp

/**
 * Shared multi-select for the phone shelves. Keys are stable server ids (or a title fallback); the
 * state only stores keys, so it survives a reload of the rows without holding stale copies of them.
 */
class SelectionState<T>(val key: (T) -> String) {
    var active by mutableStateOf(false)
        private set
    var selected by mutableStateOf<Set<String>>(emptySet())
        private set

    fun start() { active = true }

    fun toggle(item: T) {
        val k = key(item)
        if (k.isBlank()) return
        active = true
        selected = if (k in selected) selected - k else selected + k
    }

    fun clear() {
        active = false
        selected = emptySet()
    }

    fun selectAll(items: Collection<T>) {
        // Additive: selections made on another tab/view stay active, so "All" never silently drops them.
        active = true
        selected = selected + items.map(key).filter { it.isNotBlank() }
    }

    fun isSelected(item: T): Boolean = key(item) in selected
}

/** Count, All, Cancel/Clear and a sideways-scrolling slot for the shelf's bulk actions. */
@Composable
fun <T> SelectionBar(
    state: SelectionState<T>,
    all: List<T>,
    modifier: Modifier = Modifier,
    actions: @Composable RowScope.() -> Unit = {},
) {
    Row(modifier.fillMaxWidth().padding(vertical = 4.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(6.dp)) {
        Text("${state.selected.size} selected", fontSize = 13.sp, fontWeight = FontWeight.SemiBold,
            color = ThemeState.palette.text, modifier = Modifier.weight(1f))
        HlButton("All", small = true) { state.selectAll(all) }
        HlButton(if (state.selected.isEmpty()) "Cancel" else "Clear", small = true) { state.clear() }
        Row(Modifier.weight(2f).sideScroll(),
            horizontalArrangement = Arrangement.spacedBy(6.dp),
            verticalAlignment = Alignment.CenterVertically, content = actions)
    }
}

/** Selection tick on a poster/tile. An unselected tile shows a quiet ring while selecting. */
@Composable
fun SelectionBadge(selected: Boolean, modifier: Modifier = Modifier) {
    val pal = ThemeState.palette
    Box(modifier.size(20.dp).clip(CircleShape)
        .background(if (selected) pal.acc else pal.bg.copy(alpha = 0.8f))
        .border(1.dp, if (selected) pal.acc else Color.White.copy(alpha = 0.75f), CircleShape),
        contentAlignment = Alignment.Center) {
        if (selected) IconText("✓", color = Color.White, fontSize = 12.sp)
    }
}

/**
 * A clickable wrapper that toggles selection while one is active. Long-press menus keep working
 * normally the rest of the time and are suppressed during a selection.
 */
@Composable
@OptIn(androidx.compose.foundation.ExperimentalFoundationApi::class)
fun <T> Modifier.selectionClickable(
    state: SelectionState<T>,
    item: T,
    onClick: () -> Unit,
    onLongClick: (() -> Unit)? = null,
): Modifier = this.combinedClickable(
    onClick = { if (state.active) state.toggle(item) else onClick() },
    onLongClick = if (state.active || onLongClick == null) null else { { onLongClick() } },
)

/** System back leaves a selection before it closes a tab, a folder or a screen. */
@Composable
fun SelectionBackHandler(state: SelectionState<*>, enabled: Boolean = true) {
    BackHandler(enabled = enabled && state.active) { state.clear() }
}
