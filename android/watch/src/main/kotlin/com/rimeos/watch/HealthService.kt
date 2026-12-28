package com.rimeos.watch

import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import android.os.Build
import android.os.SystemClock
import android.util.Log
import androidx.core.content.edit
import androidx.health.services.client.HealthServices
import androidx.health.services.client.PassiveListenerService
import androidx.health.services.client.data.DataPointContainer
import androidx.health.services.client.data.DataType
import androidx.health.services.client.data.IntervalDataPoint
import androidx.health.services.client.data.PassiveListenerConfig
import androidx.health.services.client.data.UserActivityInfo
import androidx.health.services.client.data.UserActivityState
import java.time.Instant

/**
 * Readings the watch takes anyway, collected by Wear OS and handed over in batches with the app asleep. No sensor is
 * switched on for this. Samsung's own measurements (sleep stages, ECG, blood pressure, body composition) stay in
 * Samsung Health: Wear OS does not offer them to other apps.
 */
object Health {
    val permissions: Array<String> = if (Build.VERSION.SDK_INT >= 36) {
        arrayOf(Manifest.permission.ACTIVITY_RECOGNITION, "android.permission.health.READ_HEART_RATE")
    } else {
        arrayOf(Manifest.permission.ACTIVITY_RECOGNITION, Manifest.permission.BODY_SENSORS)
    }
    /** Android only asks for this one on its own, after the others. */
    val background: String = if (Build.VERSION.SDK_INT >= 36) "android.permission.health.READ_HEALTH_DATA_IN_BACKGROUND"
        else Manifest.permission.BODY_SENSORS_BACKGROUND

    private fun prefs(c: Context) = c.getSharedPreferences("health", Context.MODE_PRIVATE)
    fun wanted(c: Context) = prefs(c).getBoolean("on", false)

    fun want(c: Context, on: Boolean) {
        prefs(c).edit { putBoolean("on", on) }
        apply(c)
    }

    /** Registration does not survive a reboot, so [Boot] repeats it. */
    fun apply(c: Context) {
        val client = HealthServices.getClient(c).passiveMonitoringClient
        if (!wanted(c)) {
            client.clearPassiveListenerServiceAsync()
            return
        }
        if (c.checkSelfPermission(permissions[0]) != PackageManager.PERMISSION_GRANTED) return
        val types = buildSet<DataType<*, *>> {
            add(DataType.STEPS)
            add(DataType.CALORIES)
            add(DataType.DISTANCE)
            add(DataType.FLOORS)
            if (c.checkSelfPermission(permissions[1]) == PackageManager.PERMISSION_GRANTED) add(DataType.HEART_RATE_BPM)
        }
        val done = client.setPassiveListenerServiceAsync(HealthService::class.java,
            PassiveListenerConfig.builder().setDataTypes(types).setShouldUserActivityInfoBeRequested(true).build())
        done.addListener({
            try { done.get() } catch (e: Exception) { Log.w(LinkService.TAG, "Wear OS refused the health readings", e) }
        }, c.mainExecutor)
    }
}

class HealthService : PassiveListenerService() {
    override fun onCreate() {
        super.onCreate()
        Link.start(this)
    }

    override fun onNewDataPointsReceived(dataPoints: DataPointContainer) {
        val boot = Instant.ofEpochMilli(System.currentTimeMillis() - SystemClock.elapsedRealtime())
        val out = mutableListOf<Sample>()
        fun <T : Number> spans(kind: String, points: List<IntervalDataPoint<T>>) = points.mapTo(out) {
            Sample(kind, it.getStartInstant(boot).toEpochMilli(), it.getEndInstant(boot).toEpochMilli(), it.value.toDouble())
        }
        spans("steps", dataPoints.getData(DataType.STEPS))
        spans("calories", dataPoints.getData(DataType.CALORIES))
        spans("distance_m", dataPoints.getData(DataType.DISTANCE))
        spans("floors", dataPoints.getData(DataType.FLOORS))
        dataPoints.getData(DataType.HEART_RATE_BPM).filter { it.value > 0 }.mapTo(out) {
            val at = it.getTimeInstant(boot).toEpochMilli()
            Sample("heart_rate", at, at, it.value)
        }
        Link.health.add(out)
        Link.sendHealth()
    }

    override fun onUserActivityInfoReceived(info: UserActivityInfo) {
        val asleep = info.userActivityState == UserActivityState.USER_ACTIVITY_ASLEEP
        val at = info.stateChangeTime.toEpochMilli()
        Link.health.add(listOf(Sample("asleep", at, at, if (asleep) 1.0 else 0.0)))
    }
}
