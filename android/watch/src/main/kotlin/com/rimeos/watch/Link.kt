package com.rimeos.watch

import android.Manifest
import android.app.NotificationManager
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.SharedPreferences
import android.content.pm.PackageManager
import android.os.Build
import androidx.core.content.edit
import kotlinx.coroutines.flow.MutableStateFlow
import java.io.File

/** What the watch knows about the phone, and what each message does here. Main thread, except where it says otherwise. */
object Link {
    data class Phone(val name: String = "", val connected: Boolean = false, val battery: Int? = null, val charging: Boolean = false)

    val state = MutableStateFlow(Phone())
    val paired = MutableStateFlow(false)
    val pairing = MutableStateFlow(false)
    /** The phone is being made to ring. */
    val finding = MutableStateFlow(false)

    @Volatile var service: LinkService? = null
    private lateinit var prefs: SharedPreferences
    lateinit var health: HealthLog
        private set
    private val outbox = Outbox(System::currentTimeMillis)
    private var app: Context? = null

    /** Safe from any thread and any component. */
    @Synchronized
    fun start(c: Context) {
        if (app != null) return
        app = c.applicationContext
        prefs = c.getSharedPreferences("link", Context.MODE_PRIVATE)
        health = HealthLog(File(c.filesDir, "health"))
        paired.value = phone != null
        state.value = Phone(name = prefs.getString("name", "").orEmpty())
        Show.channels(c)
        Clocks.start(c.applicationContext)
        Faces.look(c.applicationContext)
    }

    /** The paired phone's Bluetooth address. */
    var phone: String?
        get() = prefs.getString("phone", null)
        set(v) {
            prefs.edit(commit = true) { putString("phone", v) }
            paired.value = v != null
        }

    /** What the link itself cannot do without. */
    val needed = arrayOf(Manifest.permission.BLUETOOTH_CONNECT, Manifest.permission.BLUETOOTH_ADVERTISE, Manifest.permission.POST_NOTIFICATIONS)

    fun permitted(c: Context) = needed.take(2).all { c.checkSelfPermission(it) == PackageManager.PERMISSION_GRANTED }

    fun up(s: LinkService) {
        state.value = state.value.copy(connected = true)
        s.send(FromWatch.Hello(Wire.VERSION, Build.MODEL))
        outbox.take().forEach { s.send(it) }
        s.send(FromWatch.Clock(Clocks.items.value))
        sendHealth()
        Faces.look(s.applicationContext)
        Tuning.start(s.applicationContext)
    }

    fun down(c: Context) {
        Tuning.stop(c)
        state.value = state.value.copy(connected = false, battery = null)
        finding.value = false
        // Notifications stay: they are still news. Controls that would do nothing go.
        Player.show(c, null)
        Show.endCall(c)
        Alarm.set(c, false)
    }

    fun forgotten() {
        val c = app ?: return
        down(c)
        prefs.edit { remove("name") }
        state.value = Phone()
        Show.sync(c, emptyList())
        health.clear()
    }

    /** Say something to the phone now, or keep it for when the phone is back. */
    fun say(m: FromWatch) {
        if (service?.send(m) == true) return
        if (outbox.hold(m)) service?.knock()
    }

    /** The phone gets the whole list when it is next here; a new alarm is worth waking it for. */
    fun sayClock(items: List<Item>) {
        if (service?.send(FromWatch.Clock(items)) != true) service?.knock()
    }

    fun find(on: Boolean) {
        finding.value = on
        say(FromWatch.Ring(on))
    }

    fun heard(c: Context, m: ToWatch) {
        when (m) {
            is ToWatch.Hello -> {
                prefs.edit { putString("name", m.name) }
                state.value = state.value.copy(name = m.name)
            }
            is ToWatch.Sync -> Show.sync(c, m.keys)
            is ToWatch.Note -> Show.note(c, m)
            is ToWatch.Gone -> Show.gone(c, m.key)
            is ToWatch.Media -> Player.show(c, m)
            ToWatch.MediaGone -> Player.show(c, null)
            is ToWatch.Call -> Show.call(c, m)
            is ToWatch.CallGone -> Show.endCall(c, m.id)
            is ToWatch.Dnd -> quiet(c, m.on)
            is ToWatch.Battery -> state.value = state.value.copy(battery = m.pct, charging = m.charging)
            is ToWatch.Ring -> Alarm.set(c, m.on)
            is ToWatch.HealthAck -> {
                health.acknowledged(m.seq)
                sendHealth()
            }
            is ToWatch.Clock -> Clocks.heard(m.items)
            is ToWatch.Face -> Faces.choose(c.applicationContext, m.id)
            is ToWatch.Set -> Tuning.set(c.applicationContext, m.name, m.value)
            ToWatch.Unpair -> LinkService.run(c, LinkService.FORGET)
        }
    }

    // ── Do Not Disturb ───────────────────────────────────────────────────────

    private fun manager(c: Context) = c.getSystemService(NotificationManager::class.java)
    private fun isQuiet(c: Context) = manager(c).currentInterruptionFilter != NotificationManager.INTERRUPTION_FILTER_ALL

    private fun quiet(c: Context, on: Boolean) {
        val m = manager(c)
        if (!m.isNotificationPolicyAccessGranted || isQuiet(c) == on) return
        m.setInterruptionFilter(if (on) NotificationManager.INTERRUPTION_FILTER_PRIORITY else NotificationManager.INTERRUPTION_FILTER_ALL)
    }

    /** The phone ignores news it already has, so the change it asked for does not bounce. */
    fun quietChanged(c: Context) {
        if (manager(c).isNotificationPolicyAccessGranted) service?.send(FromWatch.Dnd(isQuiet(c)))
    }

    // ── Health ───────────────────────────────────────────────────────────────

    /** Batches are numbered by the clock, so a reinstalled app does not reuse a number. Any thread. */
    fun sendHealth() {
        val s = service ?: return
        if (phone == null) return
        health.batch(System::currentTimeMillis)?.let { s.send(it) }
    }
}

class Boot : BroadcastReceiver() {
    override fun onReceive(c: Context, i: Intent) {
        Link.start(c)
        if (Link.phone != null && Link.permitted(c)) LinkService.run(c)
        Health.apply(c)
        Clocks.tick()
    }
}
