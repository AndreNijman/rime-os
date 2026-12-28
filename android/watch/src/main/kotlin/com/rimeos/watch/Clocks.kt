package com.rimeos.watch

import android.app.AlarmManager
import android.app.PendingIntent
import android.app.Service
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.IBinder
import android.util.Log
import androidx.core.content.edit
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.serialization.builtins.ListSerializer
import java.io.File
import java.time.ZoneId

/** The watch's own copy of the alarms and timers. It rings with the phone away, off or flat. Main thread. */
object Clocks {
    val items = MutableStateFlow(emptyList<Item>())
    val ringing = MutableStateFlow(emptyList<Item>())
    private val list = ListSerializer(Item.serializer())
    private lateinit var app: Context
    private val file get() = File(app.filesDir, "clock.json")
    private val zone: ZoneId get() = ZoneId.systemDefault()

    fun start(c: Context) {
        app = c
        items.value = try {
            Wire.json.decodeFromString(list, file.readText())
        } catch (_: Exception) {
            emptyList() // The first start, or half written. The phone has them too.
        }
    }

    /** Ring, stop ringing, and set the next wake-up, whichever are due. */
    fun tick() {
        val now = System.currentTimeMillis()
        val after = Item.tick(items.value, now, zone)
        for (i in items.value) if (!i.gone && i.next != 0L && now >= i.next + Item.RINGS_FOR) Show.missed(app, i)
        keep(after)
        val due = after.filter { it.ringing(now) }
        if (due.map { it.id } != ringing.value.map { it.id }) {
            ringing.value = due
            RingService.show(app)
        }
        val alarms = app.getSystemService(AlarmManager::class.java)
        val fire = PendingIntent.getBroadcast(app, 0, Intent(app, Tick::class.java), PendingIntent.FLAG_IMMUTABLE)
        val at = Item.wake(after, now)
        if (at == null) alarms.cancel(fire) else alarms.setAlarmClock(AlarmManager.AlarmClockInfo(at, null), fire)
    }

    private fun keep(now: List<Item>): Boolean {
        if (now == items.value) return false
        items.value = now
        try {
            val new = File(app.filesDir, "clock.new")
            new.outputStream().use { it.write(Wire.json.encodeToString(list, now).encodeToByteArray()); it.fd.sync() }
            check(new.renameTo(file))
        } catch (e: Exception) {
            Log.e(LinkService.TAG, "alarms were not saved", e)
        }
        return true
    }

    fun heard(theirs: List<Item>) {
        if (keep(Item.merge(items.value, theirs, System.currentTimeMillis()))) tick()
    }

    /** Something the wearer did. */
    private fun change(make: (List<Item>, Long) -> List<Item>) {
        if (!keep(make(items.value, System.currentTimeMillis()))) return
        tick()
        Link.sayClock(items.value)
    }

    fun stop() = change { all, now -> Item.stop(all, now, zone) }
    fun snooze() = change { all, now -> Item.snooze(all, now) }
    fun remove(id: String) = change { all, now -> Item.remove(all, id, now) }
    fun switch(id: String, on: Boolean) = change { all, now -> Item.switch(all, id, on, now, zone) }
    fun retune() {
        change { all, now -> Item.retune(all, now, zone) }
        tick() // Setting the clock can make something due without changing it.
    }

    /** `id` null makes a new one. Its id, to open next. */
    fun alarm(id: String?, hour: Int, minute: Int, days: Int): String {
        val name = id ?: name()
        change { all, now ->
            val old = all.find { it.id == name }
            val made = Item.alarm(name, maxOf(now, (old?.changed ?: 0) + 1), hour, minute, days, zone)
            all.filter { it.id != name } + made.copy(label = old?.label.orEmpty(), next = Item.nextRing(now, hour, minute, days, zone))
        }
        return name
    }

    fun timer(length: Long) = change { all, now -> all + Item.timer(name(), now, length) }

    /** The phone's start with `p`. */
    private fun name(): String {
        val prefs = app.getSharedPreferences("clock", Context.MODE_PRIVATE)
        val n = prefs.getInt("made", 0) + 1
        prefs.edit { putInt("made", n) }
        return "w${System.currentTimeMillis().toString(16)}-$n"
    }
}

/** The time for something has come, or the clock or time zone was changed. */
class Tick : BroadcastReceiver() {
    override fun onReceive(c: Context, i: Intent) {
        Link.start(c)
        if (i.action == null) Clocks.tick() else Clocks.retune()
    }
}

/** Keeps Android from stopping the app in the middle of an alarm. */
class RingService : Service() {
    private var noise: Noise? = null

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        Link.start(this)
        // Android wants the notification even when the alarm was stopped before this started.
        startForeground(Show.RING, Show.ringing(this, Clocks.ringing.value), ServiceInfo.FOREGROUND_SERVICE_TYPE_SYSTEM_EXEMPTED)
        if (Clocks.ringing.value.isEmpty()) stopSelf() else if (noise == null) noise = Noise(this)
        return START_NOT_STICKY
    }

    override fun onDestroy() {
        noise?.stop()
        super.onDestroy()
    }

    companion object {
        /** Follow [Clocks.ringing]. */
        fun show(c: Context) {
            val i = Intent(c, RingService::class.java)
            if (Clocks.ringing.value.isEmpty()) c.stopService(i) else c.startForegroundService(i)
        }
    }
}
