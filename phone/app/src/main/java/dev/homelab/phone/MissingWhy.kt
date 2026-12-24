package dev.homelab.phone

import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import org.json.JSONObject

/** 2026-12-19 (owner's pick 3): on a series page, the chapters the server does not have and why, grouped by reason. */
@Composable
fun MissingWhy(id: String, mid: String) {
    var d by remember(id, mid) { mutableStateOf<JSONObject?>(null) }
    LaunchedEffect(id, mid) { d = runCatching { Repo.panelCall(id, "GET", "/v1/care/manga/missing/" + android.net.Uri.encode(mid)) as? JSONObject }.getOrNull() }   // an older server has no such page
    val rows = d?.optJSONArray("missing").objects()
    if (rows.isEmpty()) return
    SectionTitle("Missing chapters")
    missingGroups(rows.map { it.optString("chapter") to it.optString("why") }).forEach { (why, which) -> ListRow(which, why) }
    d?.optString("note")?.takeIf { it.isNotBlank() }?.let { Hint(it) }
}

/** [("3","x"),("4","x"),("7","x")] -> x: "3-4, 7" */
internal fun missingGroups(rows: List<Pair<String, String>>): List<Pair<String, String>> = rows.groupBy({ it.second }, { it.first }).map { (why, chs) ->
    val n = chs.sortedBy { it.toDoubleOrNull() ?: 1e9 }; val out = ArrayList<Pair<String, String>>()
    for (c in n) { val l = out.lastOrNull(); if (l != null && c.toIntOrNull() != null && l.second.toIntOrNull()?.plus(1) == c.toIntOrNull()) out[out.size - 1] = l.first to c else out += c to c }
    why to out.joinToString(", ") { (a, b) -> if (a == b) a else "$a-$b" }
}
