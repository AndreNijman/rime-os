package com.rimeos.watch

import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import android.database.ContentObserver
import android.media.AudioManager
import android.os.Handler
import android.os.Looper
import android.provider.Settings
import android.util.Log

/**
 * The few settings of the watch an app may change, for the phone to show and set. Only those this watch has, and this
 * app was given leave to change, are offered. After a change the phone is told what the watch now says, not what was
 * asked for: some watches put a setting back.
 */
object Tuning {
    private class One(val name: String, val min: Int, val max: Int, val uri: android.net.Uri?, val read: (Context) -> Int?, val write: (Context, Int) -> Unit)

    private fun global(name: String, key: String) = One(name, 0, 1, Settings.Global.getUriFor(key), { c ->
        if (c.checkSelfPermission(Manifest.permission.WRITE_SECURE_SETTINGS) != PackageManager.PERMISSION_GRANTED) null
        else Settings.Global.getString(c.contentResolver, key)?.toIntOrNull()
    }, { c, v -> Settings.Global.putInt(c.contentResolver, key, v) })

    private fun system(name: String, key: String, min: Int, max: Int, scale: Int = 1) = One(name, min, max, Settings.System.getUriFor(key), { c ->
        if (!Settings.System.canWrite(c)) null
        else Settings.System.getString(c.contentResolver, key)?.toIntOrNull()?.div(scale)
    }, { c, v -> Settings.System.putInt(c.contentResolver, key, v * scale) })

    private fun audio(c: Context) = c.getSystemService(AudioManager::class.java)

    /** The ringer's own steps, as a share of the loudest: the phone need not know how many there are. */
    private val volume = One("volume", 0, 100, Settings.System.CONTENT_URI, { c ->
        audio(c).takeIf { !it.isVolumeFixed }?.let { it.getStreamVolume(AudioManager.STREAM_RING) * 100 / it.getStreamMaxVolume(AudioManager.STREAM_RING) }
    }, { c, v ->
        audio(c).let { it.setStreamVolume(AudioManager.STREAM_RING, (v * it.getStreamMaxVolume(AudioManager.STREAM_RING) + 50) / 100, 0) }
    })

    private val all = listOf(
        global("always_on", "ambient_enabled"),
        global("tilt_to_wake", "ambient_tilt_to_wake"),
        global("touch_to_wake", "ambient_touch_to_wake"),
        system("auto_brightness", Settings.System.SCREEN_BRIGHTNESS_MODE, 0, 1),
        system("brightness", Settings.System.SCREEN_BRIGHTNESS, 1, 255),
        system("screen_timeout", Settings.System.SCREEN_OFF_TIMEOUT, 5, 600, 1000),
        volume,
    )

    private val hand = Handler(Looper.getMainLooper())
    private var said: List<Setting>? = null
    private var observer: ContentObserver? = null

    private fun now(c: Context): List<Setting> = all.mapNotNull { s ->
        try {
            s.read(c)?.let { Setting(s.name, it.coerceIn(s.min, s.max), s.min, s.max) }
        } catch (e: SecurityException) {
            Log.w("RimeWatch", s.name, e)
            null
        }
    }

    /** The phone is here: tell it now, and again on each change until [stop]. Main thread, like the rest. */
    fun start(c: Context) {
        stop(c)
        val tell = Runnable { tell(c) }
        observer = object : ContentObserver(hand) {
            // Dragging a slider on the watch writes many times a second.
            override fun onChange(selfChange: Boolean) {
                hand.removeCallbacks(tell)
                hand.postDelayed(tell, SETTLE)
            }
        }.also { o -> all.mapNotNull { it.uri }.distinct().forEach { c.contentResolver.registerContentObserver(it, it == Settings.System.CONTENT_URI, o) } }
        tell(c)
    }

    fun stop(c: Context) {
        observer?.let(c.contentResolver::unregisterContentObserver)
        observer = null
        said = null
    }

    private fun tell(c: Context, always: Boolean = false) {
        if (observer == null) return
        val s = now(c)
        if (s == said && !always) return
        if (Link.service?.send(FromWatch.Settings(s)) == true) said = s
    }

    fun set(c: Context, name: String, value: Int) {
        val s = all.firstOrNull { it.name == name } ?: return
        try {
            if (s.read(c) != null) s.write(c, value.coerceIn(s.min, s.max))
        } catch (e: SecurityException) {
            // Do Not Disturb holds the volume, or the leave was taken back.
            Log.w("RimeWatch", name, e)
        }
        // Even when nothing changed: the phone is showing what it asked for.
        hand.postDelayed({ tell(c, always = true) }, SETTLE)
    }

    private const val SETTLE = 400L
}
