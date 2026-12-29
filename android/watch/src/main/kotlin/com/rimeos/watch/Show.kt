package com.rimeos.watch

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Person
import android.app.RemoteInput
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.graphics.drawable.Icon
import android.media.AudioAttributes
import android.media.MediaPlayer
import android.media.RingtoneManager
import android.os.Handler
import android.os.Looper
import android.os.VibrationAttributes
import android.os.VibrationEffect
import android.os.VibratorManager
import java.io.IOException

/** The phone's notifications and calls, as the watch's own. */
object Show {
    const val LINK = 1
    private const val CALL = 2
    const val MEDIA = 3
    private const val NOTE = 4
    private const val FOUND = 5
    const val RING = 6
    private const val MISSED = 7
    private const val PREFIX = "note:"

    private const val CH_LINK = "link"
    private const val CH_NOTE = "notes"
    private const val CH_URGENT = "urgent"
    private const val CH_SILENT = "silent"
    private const val CH_CALL = "calls"
    private const val CH_CLOCK = "clock"

    private fun manager(c: Context) = c.getSystemService(NotificationManager::class.java)

    fun channels(c: Context) {
        fun make(id: String, name: Int, importance: Int, more: NotificationChannel.() -> Unit = {}) =
            NotificationChannel(id, c.getString(name), importance).apply(more)
        manager(c).createNotificationChannels(listOf(
            make(CH_LINK, R.string.ch_link, NotificationManager.IMPORTANCE_MIN),
            make(CH_NOTE, R.string.ch_notes, NotificationManager.IMPORTANCE_HIGH) { enableVibration(true) },
            make(CH_URGENT, R.string.ch_urgent, NotificationManager.IMPORTANCE_HIGH) {
                enableVibration(true)
                vibrationPattern = longArrayOf(0, 250, 120, 250)
            },
            make(CH_SILENT, R.string.ch_silent, NotificationManager.IMPORTANCE_LOW),
            // Silent: RingService makes the noise, for as long as it is needed.
            make(CH_CLOCK, R.string.clock, NotificationManager.IMPORTANCE_HIGH) {
                setSound(null, null)
                setBypassDnd(true)
            },
            make(CH_CALL, R.string.ch_calls, NotificationManager.IMPORTANCE_HIGH) {
                setSound(RingtoneManager.getDefaultUri(RingtoneManager.TYPE_RINGTONE),
                    AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_NOTIFICATION_RINGTONE).build())
                enableVibration(true)
                vibrationPattern = longArrayOf(0, 700, 500, 700, 500)
            },
        ))
    }

    // Local only, all of it: Wear OS would otherwise offer these to the watch's other phone.
    private fun builder(c: Context, channel: String) =
        Notification.Builder(c, channel).setSmallIcon(R.drawable.ic_rime).setLocalOnly(true).setColor(c.getColor(R.color.rime_blue))

    fun link(c: Context): Notification = builder(c, CH_LINK).setContentTitle(c.getString(R.string.link_running)).setOngoing(true)
        .setContentIntent(PendingIntent.getActivity(c, 0, Intent(c, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE)).build()

    /** `data` keeps one tap's intent from replacing another's: extras alone do not tell two apart. */
    private fun tap(c: Context, what: String, key: String, action: String = "", mutable: Boolean = false): PendingIntent =
        PendingIntent.getBroadcast(c, 0,
            Intent(c, Taps::class.java).setAction(what).setData(android.net.Uri.fromParts("rime", "$key/$action", null))
                .putExtra("key", key).putExtra("action", action),
            PendingIntent.FLAG_UPDATE_CURRENT or if (mutable) PendingIntent.FLAG_MUTABLE else PendingIntent.FLAG_IMMUTABLE)

    fun note(c: Context, n: ToWatch.Note) {
        val tag = PREFIX + n.key
        // The phone repeats what it has whenever it comes back. Only new words buzz.
        val shown = manager(c).activeNotifications.firstOrNull { it.tag == tag }?.notification?.extras
            ?.getCharSequence(Notification.EXTRA_TEXT)?.toString()
        val b = builder(c, if (n.urgent) CH_URGENT else if (n.silent) CH_SILENT else CH_NOTE)
            .setContentTitle(n.title.ifEmpty { n.app }).setContentText(n.text)
            .setStyle(Notification.BigTextStyle().bigText(n.text)).setSubText(n.app)
            .setWhen(n.time).setShowWhen(n.time > 0).setAutoCancel(false)
            .setOnlyAlertOnce(shown == n.text)
            .setDeleteIntent(tap(c, Taps.DISMISS, n.key))
        for (a in n.actions) {
            if (a.id == "default") continue
            val icon = Icon.createWithResource(c, if (a.reply) R.drawable.ic_reply else R.drawable.ic_rime)
            val made = Notification.Action.Builder(icon, a.label, tap(c, Taps.ACT, n.key, a.id, a.reply))
            if (a.reply) {
                made.addRemoteInput(RemoteInput.Builder(Taps.TEXT).setLabel(a.label)
                    .setChoices(c.resources.getTextArray(R.array.quick_replies)).build())
                    .setAllowGeneratedReplies(true).setSemanticAction(Notification.Action.SEMANTIC_ACTION_REPLY)
            }
            b.addAction(made.build())
        }
        manager(c).notify(tag, NOTE, b.build())
    }

    fun gone(c: Context, key: String) {
        manager(c).cancel(PREFIX + key, NOTE)
    }

    fun sync(c: Context, keys: List<String>) {
        val keep = keys.mapTo(HashSet()) { PREFIX + it }
        for (s in manager(c).activeNotifications) {
            if (s.tag?.startsWith(PREFIX) == true && s.tag !in keep) manager(c).cancel(s.tag, s.id)
        }
    }

    /** Lights the screen with the Stop button while the watch is being looked for. */
    fun found(c: Context, on: Boolean) {
        if (!on) return manager(c).cancel(null, FOUND)
        val open = PendingIntent.getActivity(c, 2, Intent(c, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE)
        manager(c).notify(null, FOUND, builder(c, CH_URGENT).setContentTitle(c.getString(R.string.found_title))
            .setCategory(Notification.CATEGORY_ALARM).setOngoing(true).setContentIntent(open).setFullScreenIntent(open, true).build())
    }

    // ── Alarms and timers ────────────────────────────────────────────────────

    fun ringing(c: Context, items: List<Item>): Notification {
        val open = PendingIntent.getActivity(c, 3, Intent(c, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE)
        fun action(text: Int, what: String) = Notification.Action.Builder(null, c.getString(text), tap(c, what, "")).build()
        return builder(c, CH_CLOCK).setContentTitle(items.joinToString { Words.title(c, it) })
            .setCategory(Notification.CATEGORY_ALARM).setOngoing(true).setContentIntent(open).setFullScreenIntent(open, true)
            .addAction(action(R.string.stop, Taps.STOP)).addAction(action(R.string.snooze, Taps.SNOOZE)).build()
    }

    fun missed(c: Context, i: Item) = manager(c).notify(i.id, MISSED,
        builder(c, CH_SILENT).setContentTitle(c.getString(R.string.missed, Words.title(c, i))).setAutoCancel(true).build())

    // ── Calls ────────────────────────────────────────────────────────────────

    private var ringing: String? = null

    fun call(c: Context, call: ToWatch.Call) {
        val who = Person.Builder().setName(call.who).setImportant(true).build()
        val hangup = tap(c, Taps.HANGUP, call.id)
        val open = PendingIntent.getActivity(c, 1, Intent(c, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE)
        val incoming = call.state == CallState.Incoming
        ringing = call.id
        manager(c).notify(null, CALL, builder(c, if (incoming) CH_CALL else CH_SILENT)
            .setContentTitle(call.who).setContentText(c.getString(when (call.state) {
                CallState.Incoming -> R.string.call_incoming
                CallState.Outgoing -> R.string.call_outgoing
                CallState.Active -> R.string.call_active
            }))
            .setStyle(if (incoming) Notification.CallStyle.forIncomingCall(who, hangup, tap(c, Taps.ANSWER, call.id))
                      else Notification.CallStyle.forOngoingCall(who, hangup))
            .setCategory(Notification.CATEGORY_CALL).setOngoing(true)
            // CallStyle is only allowed with one of these from an app that is not itself the phone.
            .setFullScreenIntent(open, incoming).build().apply {
                if (incoming) flags = flags or Notification.FLAG_INSISTENT
            })
    }

    fun endCall(c: Context, id: String? = null) {
        if (id != null && id != ringing) return
        ringing = null
        manager(c).cancel(null, CALL)
    }
}

/** What the wearer did to a notification. */
class Taps : BroadcastReceiver() {
    override fun onReceive(c: Context, i: Intent) {
        Link.start(c)
        val key = i.getStringExtra("key") ?: return
        when (i.action) {
            DISMISS -> Link.say(FromWatch.Dismiss(key))
            ANSWER -> Link.say(FromWatch.Call(key, CallCmd.Answer))
            STOP -> Clocks.stop()
            SNOOZE -> Clocks.snooze()
            HANGUP -> Link.say(FromWatch.Call(key, CallCmd.Hangup))
            ACT -> {
                val text = RemoteInput.getResultsFromIntent(i)?.getCharSequence(TEXT)?.toString()
                Link.say(FromWatch.Act(key, i.getStringExtra("action").orEmpty(), text))
                // Wear OS shows a reply as being sent until the notification is posted again or goes. Answered is done.
                if (text != null) Show.gone(c, key)
            }
        }
    }

    companion object {
        const val DISMISS = "dismiss"
        const val ACT = "act"
        const val ANSWER = "answer"
        const val HANGUP = "hangup"
        const val STOP = "stop"
        const val SNOOZE = "snooze"
        const val TEXT = "text"
    }
}

/** An alarm's sound and shaking, for whoever asks. */
class Noise(private val c: Context) {
    private val vibrator = c.getSystemService(VibratorManager::class.java).defaultVibrator
    private val player: MediaPlayer?

    init {
        vibrator.vibrate(VibrationEffect.createWaveform(longArrayOf(0, 600, 400), 0),
            VibrationAttributes.createForUsage(VibrationAttributes.USAGE_ALARM))
        player = try {
            MediaPlayer().apply {
                setAudioAttributes(AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_ALARM).build())
                setDataSource(c, RingtoneManager.getDefaultUri(RingtoneManager.TYPE_ALARM))
                isLooping = true
                prepare()
                start()
            }
        } catch (_: IOException) {
            null // No alarm sound on this watch. It still shakes.
        }
    }

    fun stop() {
        vibrator.cancel()
        player?.release()
    }
}

/** "Find my watch": loud and shaking until it is stopped or a minute has passed. */
object Alarm {
    val on = kotlinx.coroutines.flow.MutableStateFlow(false)
    private var noise: Noise? = null
    private val main = Handler(Looper.getMainLooper())
    private var stop: Runnable? = null

    fun set(c: Context, ring: Boolean) {
        if (ring == on.value) return
        on.value = ring
        Show.found(c, ring)
        stop?.let(main::removeCallbacks)
        noise?.stop()
        noise = null
        if (!ring) return
        val app = c.applicationContext
        noise = Noise(app)
        stop = Runnable { silence(app) }.also { main.postDelayed(it, 60_000) }
    }

    /** The wearer has the watch. The phone's button goes back too. */
    fun silence(c: Context) {
        if (!on.value) return
        set(c, false)
        Link.say(FromWatch.Ring(false))
    }
}
