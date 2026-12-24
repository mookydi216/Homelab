package dev.homelab.phone

import android.Manifest
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.height
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONObject

private val P get() = ThemeState.palette

/** 2026-12-02: Assistant screen panels "Location & sensors" (AssistantSensors.kt) and "Trip reading" (TripReading.kt). */
@Composable
internal fun AssistantSensorsPanel(id: String, r: Runner) {
    val ctx = LocalContext.current
    var on by remember { mutableStateOf(AssistantSensors.enabled(ctx)) }
    var tick by remember { mutableIntStateOf(0) }
    var view by remember { mutableStateOf<JSONObject?>(null) }
    val server = Repo.servers.value.firstOrNull { it.id == id }
    val askBackground = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { tick++ }
    val askAll = rememberLauncherForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) { got ->
        if (got[Manifest.permission.ACCESS_FINE_LOCATION] == true || got[Manifest.permission.ACCESS_COARSE_LOCATION] == true) {
            AssistantSensors.setEnabled(ctx, true); on = true
            if (android.os.Build.VERSION.SDK_INT >= 29 && !PhoneLocation.backgroundAllowed(ctx)) askBackground.launch(Manifest.permission.ACCESS_BACKGROUND_LOCATION)
            server?.let { s -> r.run { AssistantSensors.report(ctx, s); tick++ } }
        }
    }
    LaunchedEffect(id, tick, on) {
        view = if (on) runCatching { Repo.callAny(id, "GET", "/v1/assistant/sensors") as? JSONObject }.getOrNull() else null
    }
    Panel {
        PanelHead("Location & sensors", if (on) "on" else "off", if (on) P.good else P.mute, small = true)
        Text("Lets the assistant know where you are (home, school, work, on a trip), your battery, network, steps, light and air pressure. " +
            "It stays on your server and is replaced by each new reading.", fontSize = 13.sp)
        SwitchRow("Share with the assistant", null, on) { want ->
            if (!want) { AssistantSensors.setEnabled(ctx, false); on = false }
            else askAll.launch(arrayOf(Manifest.permission.ACCESS_FINE_LOCATION, Manifest.permission.ACCESS_COARSE_LOCATION,
                Manifest.permission.ACTIVITY_RECOGNITION))
        }
        if (on && android.os.Build.VERSION.SDK_INT >= 29 && !PhoneLocation.backgroundAllowed(ctx)) {
            Hint("Set location to \"Allow all the time\" for this app so it also works with the screen off.")
            HlButton("Open location permission", small = true) { askBackground.launch(Manifest.permission.ACCESS_BACKGROUND_LOCATION) }
        }
        if (on) {
            view?.optString("text")?.takeIf { it.isNotBlank() }?.let { Lbl(it) }
            Lbl("Name where you are now:")
            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                listOf("home", "school", "work").forEach { n ->
                    HlButton("This is $n", small = true) {
                        r.run {
                            server?.let { s -> withContext(Dispatchers.IO) { AssistantSensors.report(ctx, s) } }
                            Repo.callAny(id, "POST", "/v1/assistant/places", JSONObject().put("name", n).put("here", true)); tick++
                        }
                    }
                }
            }
            val places = view?.optJSONArray("places").objects()
            if (places.isNotEmpty()) Lbl("Saved: " + places.joinToString(", ") { it.optString("name") })
            HlButton("Send a reading now", small = true) { server?.let { s -> r.run { AssistantSensors.report(ctx, s); tick++ } } }
        }
    }
}

@Composable
internal fun TripReadingPanel(id: String, r: Runner) {
    val ctx = LocalContext.current
    var on by remember { mutableStateOf(TripReading.enabled(ctx)) }
    var n by remember { mutableIntStateOf(TripReading.count(ctx)) }
    var note by remember { mutableStateOf<String?>(null) }
    val server = Repo.servers.value.firstOrNull { it.id == id }
    val held = remember(on, note) { OfflineBooks.tripEntries(ctx, id.take(8)).size }
    Panel {
        PanelHead("Trip reading", if (on) "$held on this phone" else "off", if (on) P.good else P.mute, small = true)
        Text("The assistant puts the next chapters of what you read, new chapters and series you liked on this phone (on Wi-Fi), " +
            "and deletes each one once you have read it - for the bus, train or a trip with no signal.", fontSize = 13.sp)
        SwitchRow("Keep chapters ready for trips", null, on) { TripReading.setEnabled(ctx, it); on = it }
        if (on) {
            Lbl("How many chapters to keep ready")
            ChipRow { listOf(6, 12, 20, 30).forEach { c -> HlChip("$c", n == c) { TripReading.setCount(ctx, c); n = c } } }
            HlButton(if (r.busy) "Packing…" else "Pack now", small = true, enabled = !r.busy) {
                server?.let { s -> r.run {
                    val res = withContext(Dispatchers.IO) { TripReading.sync(ctx, s, manual = true) }
                    note = "${res.note}" + (if (res.removed > 0) " · ${res.removed} read ones deleted" else "") + " · ${res.waiting} ready"
                } }
            }
            note?.let { Lbl(it) }
        }
        Spacer(Modifier.height(2.dp))
    }
}
