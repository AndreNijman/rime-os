package com.rimeos.watch

import android.content.Context
import android.content.Intent
import android.os.Bundle
import android.text.format.DateFormat
import android.text.format.DateUtils
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.produceState
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.pluralStringResource
import androidx.compose.ui.res.stringResource
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.repeatOnLifecycle
import androidx.wear.compose.foundation.lazy.TransformingLazyColumn
import androidx.wear.compose.foundation.lazy.TransformingLazyColumnScope
import androidx.wear.compose.foundation.lazy.items
import androidx.wear.compose.foundation.lazy.rememberTransformingLazyColumnState
import androidx.wear.compose.material3.AppScaffold
import androidx.wear.compose.material3.Button
import androidx.wear.compose.material3.CheckboxButton
import androidx.wear.compose.material3.FilledTonalButton
import androidx.wear.compose.material3.ListHeader
import androidx.wear.compose.material3.ScreenScaffold
import androidx.wear.compose.material3.SplitSwitchButton
import androidx.wear.compose.material3.Text
import androidx.wear.compose.material3.TimePicker
import androidx.wear.compose.material3.TimePickerType
import kotlinx.coroutines.delay
import java.time.DayOfWeek
import java.time.LocalTime
import java.time.format.TextStyle
import java.util.Locale

/** How an alarm or a timer is written. */
object Words {
    fun title(c: Context, i: Item): String = i.label.ifEmpty {
        if (i.kind == Kind.Alarm) c.getString(R.string.alarm_at, time(c, i)) else c.getString(R.string.timer_of, span(i.length))
    }

    private fun format(c: Context, t: LocalTime): String =
        t.format(java.time.format.DateTimeFormatter.ofPattern(if (DateFormat.is24HourFormat(c)) "H:mm" else "h:mm a"))

    fun time(c: Context, i: Item): String = format(c, LocalTime.of(i.hour, i.minute))

    fun until(c: Context, ms: Long): String =
        format(c, java.time.Instant.ofEpochMilli(ms).atZone(java.time.ZoneId.systemDefault()).toLocalTime())

    fun span(ms: Long): String = DateUtils.formatElapsedTime((ms + 999) / 1000)

    fun day(d: DayOfWeek): String = d.getDisplayName(TextStyle.SHORT, Locale.getDefault())

    fun days(c: Context, i: Item): String = when (i.days) {
        0 -> c.getString(R.string.once)
        127 -> c.getString(R.string.every_day)
        else -> DayOfWeek.entries.filter { i.days shr (it.value - 1) and 1 == 1 }.joinToString { day(it) }
    }
}

@Composable
private fun Page(content: TransformingLazyColumnScope.() -> Unit) {
    val list = rememberTransformingLazyColumnState()
    ScreenScaffold(list) { padding -> TransformingLazyColumn(Modifier.fillMaxSize(), list, contentPadding = padding, content = content) }
}

/** Every alarm and timer. Swiping right leaves, as from any screen on the watch. */
class ClockActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        Link.start(this)
        setContent { Look { AppScaffold { All() } } }
    }
}

@Composable
private fun All() {
    val c = LocalContext.current
    val all by Clocks.items.collectAsStateWithLifecycle()
    val here = all.filter { !it.gone }
    val running = here.any { it.kind == Kind.Timer && it.next != 0L }
    val life = LocalLifecycleOwner.current
    // Once a second, and only while a running timer is on the screen.
    val now by produceState(System.currentTimeMillis(), running) {
        if (running) life.repeatOnLifecycle(Lifecycle.State.RESUMED) {
            while (true) {
                value = System.currentTimeMillis()
                delay(1000)
            }
        }
    }
    fun open(id: String? = null, new: String? = null) =
        c.startActivity(Intent(c, ItemActivity::class.java).putExtra(ItemActivity.ID, id).putExtra(ItemActivity.NEW, new))
    Page {
        item { ListHeader { Text(stringResource(R.string.clock)) } }
        items(here.filter { it.kind == Kind.Timer }.sortedBy { it.next }, { it.id }) { i ->
            Button(onClick = { open(i.id) }, Modifier.fillMaxWidth(), secondaryLabel = {
                Text(if (i.next == 0L) stringResource(R.string.paused) else i.label.ifEmpty { Words.span(i.length) })
            }) {
                Text(Words.span(if (i.next == 0L) i.left else (i.next - now).coerceAtLeast(0)))
            }
        }
        items(here.filter { it.kind == Kind.Alarm }.sortedBy { it.hour * 60 + it.minute }, { it.id }) { i ->
            SplitSwitchButton(
                checked = i.next != 0L,
                onCheckedChange = { Clocks.switch(i.id, it) },
                toggleContentDescription = Words.title(c, i),
                onContainerClick = { open(i.id) },
                modifier = Modifier.fillMaxWidth(),
                secondaryLabel = {
                    Text(if (i.snoozed) stringResource(R.string.snoozed_until, Words.until(c, i.next))
                        else listOf(i.label, Words.days(c, i)).filter { it.isNotEmpty() }.joinToString(" · "))
                },
            ) { Text(Words.time(c, i)) }
        }
        item { FilledTonalButton(onClick = { open(new = ItemActivity.ALARM) }, Modifier.fillMaxWidth()) { Text(stringResource(R.string.new_alarm)) } }
        item { FilledTonalButton(onClick = { open(new = ItemActivity.TIMER) }, Modifier.fillMaxWidth()) { Text(stringResource(R.string.new_timer)) } }
    }
}

/** One alarm or timer, or a new one. */
class ItemActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        Link.start(this)
        val new = intent.getStringExtra(NEW)
        setContent {
            Look {
                AppScaffold {
                    var id by rememberSaveable { mutableStateOf(intent.getStringExtra(ID)) }
                    val open = id
                    when {
                        open != null -> One(open, ::finish)
                        new == TIMER -> NewTimer(::finish)
                        else -> TimePicker(
                            initialTime = LocalTime.of(7, 0),
                            onTimePicked = { id = Clocks.alarm(null, it.hour, it.minute, 0) },
                            timePickerType = clockType(this@ItemActivity),
                        )
                    }
                }
            }
        }
    }

    companion object {
        const val ID = "id"
        const val NEW = "new"
        const val ALARM = "alarm"
        const val TIMER = "timer"
    }
}

private fun clockType(c: Context) =
    if (DateFormat.is24HourFormat(c)) TimePickerType.HoursMinutes24H else TimePickerType.HoursMinutesAmPm12H

@Composable
private fun NewTimer(done: () -> Unit) {
    var other by rememberSaveable { mutableStateOf(false) }
    fun start(ms: Long) {
        if (ms > 0) Clocks.timer(ms)
        done()
    }
    if (other) {
        TimePicker(LocalTime.of(0, 5), { start(it.toSecondOfDay() * 1000L) }, timePickerType = TimePickerType.HoursMinutesSeconds24H)
        return
    }
    Page {
        item { ListHeader { Text(stringResource(R.string.new_timer)) } }
        items(listOf(1, 3, 5, 10, 15, 30, 60)) { m ->
            FilledTonalButton(onClick = { start(m * Item.MINUTE) }, Modifier.fillMaxWidth()) { Text(pluralStringResource(R.plurals.minutes, m, m)) }
        }
        item { Button(onClick = { other = true }, Modifier.fillMaxWidth()) { Text(stringResource(R.string.other_time)) } }
    }
}

@Composable
private fun One(id: String, done: () -> Unit) {
    val c = LocalContext.current
    val all by Clocks.items.collectAsStateWithLifecycle()
    // Removed on the phone, or a timer that has ended.
    val i = all.find { it.id == id && !it.gone } ?: return done()
    var time by rememberSaveable { mutableStateOf(false) }
    if (time) {
        TimePicker(LocalTime.of(i.hour, i.minute), {
            Clocks.alarm(id, it.hour, it.minute, i.days)
            time = false
        }, timePickerType = clockType(c))
        return
    }
    Page {
        item { ListHeader { Text(Words.title(c, i)) } }
        if (i.kind == Kind.Timer) {
            item {
                Button(onClick = { Clocks.switch(id, i.next == 0L) }, Modifier.fillMaxWidth()) {
                    Text(stringResource(if (i.next == 0L) R.string.resume else R.string.pause))
                }
            }
        } else {
            item { Button(onClick = { time = true }, Modifier.fillMaxWidth()) { Text(stringResource(R.string.change_time)) } }
            items(DayOfWeek.entries.toList()) { d ->
                val bit = 1 shl (d.value - 1)
                CheckboxButton(checked = i.days and bit != 0, onCheckedChange = { Clocks.alarm(id, i.hour, i.minute, i.days xor bit) }, Modifier.fillMaxWidth()) {
                    Text(Words.day(d))
                }
            }
        }
        item { FilledTonalButton(onClick = { Clocks.remove(id); done() }, Modifier.fillMaxWidth()) { Text(stringResource(R.string.remove)) } }
    }
}
