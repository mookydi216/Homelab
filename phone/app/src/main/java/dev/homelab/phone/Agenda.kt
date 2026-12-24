package dev.homelab.phone

import android.app.AlarmManager
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Checkbox
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.time.LocalDate
import java.time.LocalDateTime
import java.time.YearMonth
import java.time.format.DateTimeFormatter
import java.time.format.TextStyle
import java.util.Locale

/*
 * One calendar on the server for this phone, the watch and the computer (the server page and an
 * .ics file). Each event: start/end in local time ("2027-03-12T14:30", or a day when all day), repeat day/week/month/year, until,
 * skipped days, a reminder in minutes. The phone keeps its own copy, so it works away from home; changes travel the next time it
 * reaches the server, and the newer change of an event wins (the server keeps track, calendar_store.py). The watch's week
 * timetable comes too, so each day shows its lessons.
 */
object Agenda {
    private fun file(ctx: Context, id: String) = File(ctx.filesDir, "agenda-${id.hashCode()}.json")

    class Store(val rev: Long, val events: MutableMap<String, JSONObject>, val waiting: MutableSet<String>, val week: JSONObject?)

    @Synchronized fun load(ctx: Context, id: String): Store = runCatching {
        val o = JSONObject(file(ctx, id).readText())
        val ev = o.optJSONObject("events") ?: JSONObject()
        Store(o.optLong("rev"), ev.keys().asSequence().associateWith { ev.getJSONObject(it) }.toMutableMap(),
            o.optJSONArray("waiting")?.let { a -> (0 until a.length()).map { a.getString(it) } }.orEmpty().toMutableSet(), o.optJSONObject("week"))
    }.getOrElse { Store(0, mutableMapOf(), mutableSetOf(), null) }

    @Synchronized fun save(ctx: Context, id: String, s: Store) {
        val o = JSONObject().put("rev", s.rev).put("events", JSONObject(s.events as Map<*, *>)).put("waiting", JSONArray(s.waiting.toList())).put("week", s.week)
        File(ctx.filesDir, "agenda.tmp").apply { writeText(o.toString()) }.renameTo(file(ctx, id))
    }

    /** A change made here: kept at once, sent at the next sync. */
    fun put(ctx: Context, id: String, e: JSONObject) {
        val ev = JSONObject(e.toString()).put("at", System.currentTimeMillis())
        if (ev.optString("id").isBlank()) ev.put("id", java.util.UUID.randomUUID().toString().replace("-", "").take(16))
        synchronized(this) {              // a sync that is saving right now must not lose this change
            val s = load(ctx, id)
            s.events[ev.getString("id")] = ev; s.waiting += ev.getString("id")
            save(ctx, id, s)
        }
        schedule(ctx)
    }

    fun remove(ctx: Context, id: String, eid: String) = put(ctx, id, JSONObject().put("id", eid).put("gone", true))

    /** Sends what changed here, takes what changed elsewhere (and the week timetable). */
    suspend fun sync(ctx: Context, id: String) = withContext(Dispatchers.IO) {
        val s = load(ctx, id)
        val out = JSONArray(s.waiting.mapNotNull { s.events[it] })
        val r = Repo.callAny(id, "POST", "/v1/agenda/sync", JSONObject().put("events", out).put("since", s.rev), 60_000) as? JSONObject ?: return@withContext
        val week = runCatching { Repo.callAny(id, "POST", "/v1/agenda/week", JSONObject().put("at", 0)) as? JSONObject }.getOrNull()
        synchronized(this@Agenda) {
            val now = load(ctx, id)                       // the owner may have changed something meanwhile
            r.optJSONArray("events").objects().forEach { e ->
                val old = now.events[e.optString("id")]
                if (old == null || old.optLong("at") <= e.optLong("at")) { now.events[e.optString("id")] = e; now.waiting -= e.optString("id") }
            }
            val refused = r.optJSONArray("refused").objects().map { it.optString("id") }.toSet()
            now.waiting.removeAll { it in refused || (it in s.waiting && now.events[it]?.optLong("at") == s.events[it]?.optLong("at")) }
            save(ctx, id, Store(r.optLong("rev", now.rev), now.events, now.waiting, week?.optJSONObject("doc") ?: now.week))
        }
        schedule(ctx)
    }

    // ------------------------------------------------------------------ when things happen (the same rules as the server)
    private val DAY = DateTimeFormatter.ISO_LOCAL_DATE
    private val MINUTE = DateTimeFormatter.ofPattern("yyyy-MM-dd'T'HH:mm")
    fun at(s: String): LocalDateTime = if (s.length <= 10) LocalDate.parse(s, DAY).atStartOfDay() else LocalDateTime.parse(s.take(16), MINUTE)

    private fun step(a: LocalDateTime, rep: String, n: Long): LocalDateTime? = when (rep) {
        "day" -> a.plusDays(n); "week" -> a.plusWeeks(n)
        else -> {
            val months = n * (if (rep == "year") 12 else 1)
            a.plusMonths(months).takeIf { it.dayOfMonth == a.dayOfMonth }      // the 31st in a short month, 29 February: left out
        }
    }

    data class Time(val e: JSONObject, val start: LocalDateTime, val end: LocalDateTime) {
        val allDay get() = e.optBoolean("all_day")
        val title: String get() = e.optString("title")
    }

    fun between(events: Collection<JSONObject>, a: LocalDate, b: LocalDate): List<Time> {
        val out = mutableListOf<Time>()
        for (e in events) {
            if (e.optBoolean("gone")) continue
            val s = runCatching { at(e.optString("start")) }.getOrNull() ?: continue
            val t = runCatching { at(e.optString("end")) }.getOrNull() ?: s
            val len = java.time.Duration.between(s, t)
            val rep = e.optString("repeat")
            val last = e.optString("until").takeIf { it.isNotBlank() }?.let { LocalDate.parse(it) }?.let { minOf(it, b) } ?: b
            val skip = e.optJSONArray("skip")?.let { x -> (0 until x.length()).map { x.getString(it) } }.orEmpty().toSet()
            var n = 0L
            if (rep.isNotEmpty() && s.toLocalDate() < a) {
                val days = java.time.temporal.ChronoUnit.DAYS.between(s.toLocalDate(), a) - len.toDays() - 1
                n = maxOf(0L, days / mapOf("day" to 1, "week" to 7, "month" to 31, "year" to 366).getValue(rep))
            }
            while (n < 100_000) {
                val x = if (rep.isEmpty()) s else step(s, rep, n)
                if (x != null) {
                    if (x.toLocalDate() > last) break
                    val end = x.plus(len)
                    if (!end.toLocalDate().isBefore(a) && x.toLocalDate().toString() !in skip) out += Time(e, x, end)
                }
                if (rep.isEmpty()) break
                n++
            }
        }
        return out.sortedWith(compareBy({ it.start.toLocalDate() }, { !it.allDay }, { it.start }, { it.title }))
    }

    /** The week timetable's lessons on that weekday (1 = Monday): the same lesson in two slots after each other is one. */
    fun lessons(week: JSONObject?, dow: Int): List<Triple<String, String, String>> {
        val cals = week?.optJSONArray("calendars").objects()
        val cal = cals.firstOrNull { it.optString("id") == week?.optString("activeId") } ?: cals.firstOrNull() ?: return emptyList()
        val slots = cal.optJSONArray("slots").objects()
        val day = cal.optJSONArray("days")?.optJSONArray(dow - 1) ?: return emptyList()
        val out = mutableListOf<Triple<String, String, String>>()
        for (i in 0 until minOf(slots.size, day.length())) {
            val c = day.optJSONObject(i) ?: continue
            val name = c.optString("n").takeIf { it.isNotBlank() } ?: continue
            val last = out.lastOrNull()
            if (last != null && last.first == name && last.third == slots[i].optString("s")) out[out.size - 1] = Triple(name, last.second, slots[i].optString("e"))
            else out += Triple(name, slots[i].optString("s"), slots[i].optString("e"))
        }
        return out
    }

    // ------------------------------------------------------------------ reminders
    private const val CHANNEL = "agenda"

    /** The next 40 reminders of the coming 8 days, from every server's calendar. Earlier ones are replaced. */
    @Synchronized fun schedule(ctx: Context) {
        val am = ctx.getSystemService(AlarmManager::class.java) ?: return
        val sp = ctx.getSharedPreferences("agenda", Context.MODE_PRIVATE)
        sp.getStringSet("set", emptySet()).orEmpty().forEach { code -> runCatching { am.cancel(pending(ctx, code.toInt(), "", "")) } }
        val now = LocalDateTime.now()
        val wants = Repo.servers.value.flatMap { s -> 
            val events = load(ctx, s.id).events.values
            val earliest = events.maxOfOrNull { if (it.isNull("remind")) 0 else it.optInt("remind", 0) } ?: 0   // "two weeks before" needs a longer look
            between(events, now.toLocalDate(), now.toLocalDate().plusDays(8L + (earliest / 1440).coerceIn(0, 60)))
        }
            .mapNotNull { t -> t.e.optInt("remind", -1).takeIf { t.e.has("remind") && !t.e.isNull("remind") && it >= 0 }?.let { t.start.minusMinutes(it.toLong()) to t } }
            .filter { it.first.isAfter(now) && it.first.isBefore(now.plusDays(8)) }.sortedBy { it.first }.take(40)
        val codes = mutableSetOf<String>()
        for ((whenAt, t) in wants) {
            val code = (t.e.optString("id") + t.start).hashCode()
            val ms = whenAt.atZone(java.time.ZoneId.systemDefault()).toInstant().toEpochMilli()
            val line = if (t.allDay) "Today" else t.start.toLocalTime().toString() + (t.e.optString("place").takeIf { it.isNotBlank() }?.let { " · $it" } ?: "")
            runCatching { am.setAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, ms, pending(ctx, code, t.title, line)) }.onSuccess { codes += "$code" }
        }
        sp.edit().putStringSet("set", codes).apply()
    }

    private fun pending(ctx: Context, code: Int, title: String, line: String) = PendingIntent.getBroadcast(ctx, code,
        Intent(ctx, AgendaReminderReceiver::class.java).putExtra("title", title).putExtra("line", line).putExtra("code", code),
        PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)

    fun ring(ctx: Context, code: Int, title: String, line: String) {
        val nm = ctx.getSystemService(NotificationManager::class.java) ?: return
        nm.createNotificationChannel(NotificationChannel(CHANNEL, "Calendar reminders", NotificationManager.IMPORTANCE_HIGH))
        val open = PendingIntent.getActivity(ctx, code, Intent(ctx, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK), PendingIntent.FLAG_IMMUTABLE)
        runCatching {
            nm.notify(code, android.app.Notification.Builder(ctx, CHANNEL).setSmallIcon(android.R.drawable.ic_menu_my_calendar).setContentTitle(title).setContentText(line)
                .setContentIntent(open).setAutoCancel(true).setCategory(android.app.Notification.CATEGORY_REMINDER).build())
        }
    }
}

class AgendaReminderReceiver : BroadcastReceiver() {
    override fun onReceive(ctx: Context, intent: Intent) {
        Agenda.ring(ctx, intent.getIntExtra("code", 0), intent.getStringExtra("title").orEmpty(), intent.getStringExtra("line").orEmpty())
        Agenda.schedule(ctx)                 // the next ones (the window moves on)
    }
}

private val REPEATS = listOf("" to "Once", "day" to "Every day", "week" to "Every week", "month" to "Every month", "year" to "Every year")
private val REMINDS = listOf(-1 to "No reminder", 0 to "When it starts", 10 to "10 minutes before", 60 to "1 hour before", 1440 to "1 day before")

@Composable
fun CalendarScreen(id: String, nav: NavHostController) {
    val ctx = LocalContext.current
    val r = rememberRunner()
    var tick by remember { mutableIntStateOf(0) }
    var month by remember { mutableStateOf(YearMonth.now()) }
    var day by remember { mutableStateOf(LocalDate.now()) }
    var editing by remember { mutableStateOf<JSONObject?>(null) }
    val store = remember(tick) { Agenda.load(ctx, id) }
    LaunchedEffect(id) { r.run { Agenda.sync(ctx, id); tick++ } }
    val first = month.atDay(1)
    val times = remember(store, month) { Agenda.between(store.events.values, first.minusDays(7), month.atEndOfMonth().plusDays(14)) }
    val p = ThemeState.palette
    fun change(block: () -> Unit) { block(); tick++; r.run { Agenda.sync(ctx, id); tick++ } }
    Column(Modifier.fillMaxSize()) {
        HlBackHeader("Calendar", { nav.popBackStack() }, kicker = "Server") {
            TextButton(onClick = { nav.navigate("panel/${android.net.Uri.encode(id)}/agenda") }) { Text("More") }
        }
        Column(Modifier.weight(1f).verticalScroll(rememberScrollState()).padding(horizontal = 14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                HlButton("‹", small = true) { month = month.minusMonths(1) }
                Text(month.month.getDisplayName(TextStyle.FULL, Locale.getDefault()).replaceFirstChar { it.uppercase() } + " " + month.year,
                    Modifier.weight(1f).clickable { month = YearMonth.now(); day = LocalDate.now() }, textAlign = TextAlign.Center, fontSize = 18.sp, fontWeight = FontWeight.SemiBold)
                HlButton("›", small = true) { month = month.plusMonths(1) }
            }
            Row { java.time.DayOfWeek.entries.forEach { d -> Text(d.getDisplayName(TextStyle.SHORT, Locale.getDefault()), Modifier.weight(1f), textAlign = TextAlign.Center, fontSize = 11.sp, color = p.mute) } }
            val lead = first.dayOfWeek.value - 1
            (0 until 6).forEach { w ->
                Row {
                    (0 until 7).forEach { k ->
                        val d = first.plusDays((w * 7 + k - lead).toLong())
                        val n = times.count { !it.start.toLocalDate().isAfter(d) && !it.end.toLocalDate().isBefore(d) }
                        Column(Modifier.weight(1f).aspectRatio(1f).padding(2.dp).clip(RoundedCornerShape(8.dp))
                            .background(if (d == day) p.acc.copy(alpha = .25f) else Color.Transparent).clickable { day = d; if (d.month != month.month) month = YearMonth.from(d) },
                            horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.Center) {
                            Text("${d.dayOfMonth}", fontSize = 14.sp, fontWeight = if (d == LocalDate.now()) FontWeight.Bold else FontWeight.Normal,
                                color = if (d.month == month.month) p.text else p.mute.copy(alpha = .5f))
                            Row(horizontalArrangement = Arrangement.spacedBy(2.dp)) { repeat(minOf(n, 3)) { Box(Modifier.size(4.dp).clip(CircleShape).background(p.acc)) } }
                        }
                    }
                }
            }
            PanelHead(day.format(DateTimeFormatter.ofPattern("EEEE d MMMM", Locale.getDefault())).replaceFirstChar { it.uppercase() }, small = true)
            val today = times.filter { !it.start.toLocalDate().isAfter(day) && !it.end.toLocalDate().isBefore(day) }
            Agenda.lessons(store.week, day.dayOfWeek.value).forEach { (name, a, b) -> ListRow(name, "$a – $b · timetable") }
            today.forEach { t ->
                ListRow(t.title, listOfNotNull(if (t.allDay) "All day" else "${t.start.toLocalTime()} – ${t.end.toLocalTime()}", t.e.optString("place").takeIf { it.isNotBlank() },
                    REPEATS.firstOrNull { it.first == t.e.optString("repeat") && it.first.isNotEmpty() }?.second).joinToString(" · "), onClick = { editing = JSONObject(t.e.toString()) })
            }
            if (today.isEmpty() && Agenda.lessons(store.week, day.dayOfWeek.value).isEmpty()) Hint("Nothing on this day.")
            if (store.waiting.isNotEmpty()) Lbl("${store.waiting.size} changes wait for the server")
            r.error?.let { ErrorFix(it) }
        }
        Row(Modifier.fillMaxWidth().padding(12.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            HlButton("Sync", small = true, enabled = !r.busy) { r.run { Agenda.sync(ctx, id); tick++ } }
            Spacer(Modifier.weight(1f))
            HlButton("Add", fill = true) { editing = JSONObject().put("start", "${day}T09:00").put("end", "${day}T10:00").put("remind", 10) }
        }
    }
    editing?.let { e ->
        EventEditor(e, onClose = { editing = null }, onRemove = if (store.events.containsKey(e.optString("id"))) ({
            change { Agenda.remove(ctx, id, e.optString("id")) }; editing = null }) else null) { saved -> change { Agenda.put(ctx, id, saved) }; editing = null }
    }
}

@Composable
private fun EventEditor(e: JSONObject, onClose: () -> Unit, onRemove: (() -> Unit)?, onSave: (JSONObject) -> Unit) {
    var title by remember { mutableStateOf(e.optString("title")) }
    var allDay by remember { mutableStateOf(e.optBoolean("all_day")) }
    var date by remember { mutableStateOf(e.optString("start").take(10)) }
    var from by remember { mutableStateOf(e.optString("start").drop(11).ifBlank { "09:00" }) }
    var to by remember { mutableStateOf(e.optString("end").drop(11).ifBlank { "10:00" }) }
    var endDate by remember { mutableStateOf(e.optString("end").take(10).ifBlank { date }) }
    var place by remember { mutableStateOf(e.optString("place")) }
    var repeat by remember { mutableStateOf(e.optString("repeat")) }
    var remind by remember { mutableIntStateOf(if (e.isNull("remind") || !e.has("remind")) -1 else e.optInt("remind")) }
    var wrong by remember { mutableStateOf<String?>(null) }
    AlertDialog(onDismissRequest = onClose, title = { Text(if (e.has("id")) "Change" else "New event") },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                OutlinedTextField(title, { title = it.take(200) }, Modifier.fillMaxWidth(), singleLine = true, label = { Text("What") })
                OutlinedTextField(date, { date = it.take(10) }, Modifier.fillMaxWidth(), singleLine = true, label = { Text("Day, like 2027-03-12") })
                Row(verticalAlignment = Alignment.CenterVertically) { Checkbox(allDay, { allDay = it }); Text("All day") }
                if (allDay) OutlinedTextField(endDate, { endDate = it.take(10) }, Modifier.fillMaxWidth(), singleLine = true, label = { Text("Last day") })
                else Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    OutlinedTextField(from, { from = it.take(5) }, Modifier.weight(1f), singleLine = true, label = { Text("From") })
                    OutlinedTextField(to, { to = it.take(5) }, Modifier.weight(1f), singleLine = true, label = { Text("To") })
                }
                OutlinedTextField(place, { place = it.take(200) }, Modifier.fillMaxWidth(), singleLine = true, label = { Text("Where") })
                ChipRow { REPEATS.forEach { (k, label) -> HlButton(label, small = true, fill = repeat == k) { repeat = k } } }
                ChipRow { REMINDS.forEach { (k, label) -> HlButton(label, small = true, fill = remind == k) { remind = k } } }
                wrong?.let { ErrorFix(it) }
            }
        },
        confirmButton = { TextButton(onClick = {
            val s = if (allDay) date else "${date}T$from"
            // An event past midnight keeps its number of days: this dialog has no end date for it.
            val nights = if (allDay || e.optBoolean("all_day")) 0L else runCatching {
                java.time.temporal.ChronoUnit.DAYS.between(LocalDate.parse(e.optString("start").take(10)), LocalDate.parse(e.optString("end").take(10)))
            }.getOrDefault(0L)
            val last = if (nights == 0L) date else runCatching { LocalDate.parse(date).plusDays(nights).toString() }.getOrDefault(date)
            val t = if (allDay) endDate.ifBlank { date } else "${last}T$to"
            val ok = runCatching { Agenda.at(s); Agenda.at(t) }.isSuccess && title.isNotBlank()
            if (!ok) wrong = "Write the day as 2027-03-12 and times as 14:30, and give it a name."
            else if (Agenda.at(t) < Agenda.at(s)) wrong = "The end is before the start."
            else onSave(JSONObject(e.toString()).put("title", title.trim()).put("all_day", allDay).put("start", s).put("end", t).put("place", place.trim())
                .put("repeat", repeat).put("remind", if (remind < 0) JSONObject.NULL else remind))
        }) { Text("Save") } },
        dismissButton = {
            Row {
                onRemove?.let { TextButton(onClick = it) { Text("Remove", color = Bad) } }
                TextButton(onClick = onClose) { Text("Cancel") }
            }
        })
}
