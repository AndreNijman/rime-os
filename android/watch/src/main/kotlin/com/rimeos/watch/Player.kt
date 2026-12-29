package com.rimeos.watch

import android.app.Notification
import android.app.NotificationManager
import android.content.Context
import android.media.MediaMetadata
import android.media.VolumeProvider
import android.media.session.MediaSession
import android.media.session.PlaybackState

/** What the phone is playing, as a media session, so the watch's own media controls and crown work on it. */
object Player {
    private var session: MediaSession? = null

    fun show(c: Context, m: ToWatch.Media?) {
        val manager = c.getSystemService(NotificationManager::class.java)
        if (m == null) {
            session?.release()
            session = null
            manager.cancel(Show.MEDIA)
            return
        }
        val s = session ?: open(c.applicationContext).also { session = it }
        s.setMetadata(MediaMetadata.Builder()
            .putString(MediaMetadata.METADATA_KEY_TITLE, m.title)
            .putString(MediaMetadata.METADATA_KEY_ARTIST, m.artist)
            .putLong(MediaMetadata.METADATA_KEY_DURATION, if (m.length > 0) m.length else -1).build())
        s.setPlaybackState(PlaybackState.Builder()
            .setActions(PlaybackState.ACTION_PLAY or PlaybackState.ACTION_PAUSE or PlaybackState.ACTION_PLAY_PAUSE or
                PlaybackState.ACTION_SKIP_TO_NEXT or PlaybackState.ACTION_SKIP_TO_PREVIOUS)
            // The system counts on from here by itself.
            .setState(if (m.playing) PlaybackState.STATE_PLAYING else PlaybackState.STATE_PAUSED, m.position, if (m.playing) 1f else 0f).build())
        manager.notify(Show.MEDIA, Notification.Builder(c, "silent").setSmallIcon(R.drawable.ic_rime).setLocalOnly(true)
            .setContentTitle(m.title).setContentText(m.artist).setSubText(m.app).setOngoing(m.playing)
            .setStyle(Notification.MediaStyle().setMediaSession(s.sessionToken)).build())
    }

    private fun open(c: Context) = MediaSession(c, "rime").apply {
        setCallback(object : MediaSession.Callback() {
            override fun onPlay() = Link.say(FromWatch.Media(MediaCmd.Play))
            override fun onPause() = Link.say(FromWatch.Media(MediaCmd.Pause))
            override fun onSkipToNext() = Link.say(FromWatch.Media(MediaCmd.Next))
            override fun onSkipToPrevious() = Link.say(FromWatch.Media(MediaCmd.Previous))
        })
        setPlaybackToRemote(object : VolumeProvider(VOLUME_CONTROL_RELATIVE, 0, 0) {
            override fun onAdjustVolume(direction: Int) {
                if (direction != 0) Link.say(FromWatch.Media(if (direction > 0) MediaCmd.VolumeUp else MediaCmd.VolumeDown))
            }
        })
        isActive = true
    }
}
