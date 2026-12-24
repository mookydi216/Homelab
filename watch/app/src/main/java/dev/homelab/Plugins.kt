package dev.homelab

import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.sp
import androidx.wear.compose.material.ListHeader
import androidx.wear.compose.material.Text
import kotlinx.coroutines.launch
import org.json.JSONObject

private fun kindIcon(kind: String) = when (kind) {
    "weather" -> "🌦"; "camera" -> "📷"; "alarm" -> "🚨"; "sensor" -> "📟"; "link" -> "🔗"; "homeassistant" -> "🏠"; else -> "🧩"
}

/** Plugin tiles the manager shared (weather stations, alarms, sensors…): readings + their buttons. */
@Composable
fun ModulesScreen(id: String) {
    var mods by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    val tiles = remember { mutableStateOf<Map<String, JSONObject>>(emptyMap()) }
    var message by remember { mutableStateOf<String?>(null) }
    var tick by remember { mutableIntStateOf(0) }
    val scope = rememberCoroutineScope()
    val ctx = androidx.compose.ui.platform.LocalContext.current
    LaunchedEffect(id, tick) {
        while (true) {
            runCatching {
                mods = Repo.modulesVisible(id).filter { it.optBoolean("enabled", true) }
                tiles.value = mods.filter { it.optString("kind") !in setOf("camera", "link") }
                    .associate { it.optString("id") to (runCatching { Repo.moduleTile(id, it.optString("id")) }.getOrNull() ?: JSONObject()) }
            }.onFailure { message = it.message }
            Repo.pause(30_000)
        }
    }
    Screen {
        item { ListHeader { Text("Modules") } }
        mods.forEach { m ->
            val mid = m.optString("id")
            val kind = m.optString("kind")
            val t = tiles.value[mid]
            item {
                Text(kindIcon(kind) + " " + m.optString("name") + (t?.optString("state")?.takeIf { it.isNotBlank() }?.let { " · ${it.uppercase()}" } ?: ""),
                    fontWeight = FontWeight.SemiBold, textAlign = TextAlign.Center)
            }
            t?.optJSONArray("values").objects().forEach { v ->
                item { Text("${v.optString("label")}: ${v.opt("value")} ${v.optString("unit")}".trim(), fontSize = 13.sp, color = Dim) }
            }
            t?.optJSONArray("entities").objects().forEach { e ->
                val eid = e.optString("id")
                item {
                    when (e.optString("can")) {
                        "toggle", "run" -> NavChip(e.optString("name"), e.optString("state") + if (e.optString("can") == "run") " · tap to run" else "",
                            secondary = e.optString("state") !in setOf("on", "open", "playing")) {
                            scope.launch {
                                runCatching { Repo.haAct(id, mid, eid, if (e.optString("can") == "run") "run" else "toggle"); tick++ }
                                    .onFailure { message = it.message }
                            }
                        }
                        else -> Text("${e.optString("name")}: ${e.optString("state")} ${e.optString("unit")}".trim(), fontSize = 13.sp, color = Dim)
                    }
                }
            }
            if (kind == "camera") item { Text("Camera — open it on the phone", fontSize = 12.sp, color = Dim) }
            if (kind == "link") item { NavChip("Open on phone", m.optString("link"), secondary = true) { openOnPhone(ctx, m.optString("link")) } }
            val actions = m.optJSONArray("actions")
            for (i in 0 until (actions?.length() ?: 0)) {
                val name = actions!!.optString(i)
                item {
                    ConfirmChip(name, m.optString("name"), danger = false) {
                        scope.launch {
                            runCatching { Repo.moduleAction(id, mid, i); message = "$name: done"; tick++ }
                                .onFailure { message = it.message }
                        }
                    }
                }
            }
        }
        message?.let { item { Text(it, fontSize = 12.sp, color = Amber) } }
    }
}
