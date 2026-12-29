package com.rimeos.remote.phone

import android.content.Context
import androidx.health.connect.client.HealthConnectClient
import androidx.health.connect.client.HealthConnectFeatures
import androidx.health.connect.client.permission.HealthPermission
import androidx.health.connect.client.records.BodyFatRecord
import androidx.health.connect.client.records.DistanceRecord
import androidx.health.connect.client.records.ExerciseSessionRecord
import androidx.health.connect.client.records.HeartRateRecord
import androidx.health.connect.client.records.OxygenSaturationRecord
import androidx.health.connect.client.records.Record
import androidx.health.connect.client.records.SleepSessionRecord
import androidx.health.connect.client.records.StepsRecord
import androidx.health.connect.client.records.TotalCaloriesBurnedRecord
import androidx.health.connect.client.records.WeightRecord
import androidx.health.connect.client.request.AggregateGroupByPeriodRequest
import androidx.health.connect.client.request.ReadRecordsRequest
import androidx.health.connect.client.time.TimeRangeFilter
import com.rimeos.remote.core.phone.Health
import java.time.LocalDate
import java.time.Period
import java.time.ZoneId
import kotlin.reflect.KClass

/**
 * Health Connect, read (contract §2.17): this phone's one store of health
 * readings, which a watch's own app fills. Nothing is kept here and nothing
 * is written there.
 */
object HealthStore {
    private const val PROVIDER = "com.google.android.apps.healthdata"

    private val steps = HealthPermission.getReadPermission(StepsRecord::class)
    private val distance = HealthPermission.getReadPermission(DistanceRecord::class)
    private val calories = HealthPermission.getReadPermission(TotalCaloriesBurnedRecord::class)
    private val heart = HealthPermission.getReadPermission(HeartRateRecord::class)
    private val sleep = HealthPermission.getReadPermission(SleepSessionRecord::class)
    private val exercise = HealthPermission.getReadPermission(ExerciseSessionRecord::class)
    private val oxygen = HealthPermission.getReadPermission(OxygenSaturationRecord::class)
    private val weight = HealthPermission.getReadPermission(WeightRecord::class)
    private val fat = HealthPermission.getReadPermission(BodyFatRecord::class)

    private val READINGS = setOf(steps, distance, calories, heart, sleep, exercise, oxygen, weight, fat)
    private const val BACKGROUND = HealthPermission.PERMISSION_READ_HEALTH_DATA_IN_BACKGROUND

    enum class Status {
        /** This phone has no Health Connect and cannot. */
        ABSENT,

        /** Android 13 and earlier: it is an app to install or update. */
        INSTALL,
        READY,
    }

    fun status(context: Context): Status = when (HealthConnectClient.getSdkStatus(context, PROVIDER)) {
        HealthConnectClient.SDK_AVAILABLE -> Status.READY
        HealthConnectClient.SDK_UNAVAILABLE_PROVIDER_UPDATE_REQUIRED -> Status.INSTALL
        else -> Status.ABSENT
    }

    /** What to ask for: the readings, and reading them unseen where this Health Connect has that. */
    fun permissions(context: Context): Set<String> =
        if (background(HealthConnectClient.getOrCreate(context))) READINGS + BACKGROUND else READINGS

    private fun background(client: HealthConnectClient): Boolean =
        client.features.getFeatureStatus(HealthConnectFeatures.FEATURE_READ_HEALTH_DATA_IN_BACKGROUND) ==
            HealthConnectFeatures.FEATURE_STATUS_AVAILABLE

    data class Access(val readings: Int, val of: Int, val background: Boolean)

    /** How much the person has allowed; null when there is no Health Connect to ask. */
    suspend fun access(context: Context): Access? {
        if (status(context) != Status.READY) return null
        val granted = HealthConnectClient.getOrCreate(context).permissionController.getGrantedPermissions()
        return Access(READINGS.count { it in granted }, READINGS.size, BACKGROUND in granted)
    }

    /**
     * The last [Health.DAYS] days, a line for each, or null when nothing may
     * be read. A kind the person did not allow is left out.
     */
    suspend fun read(context: Context, zone: ZoneId): Map<LocalDate, String>? {
        if (status(context) != Status.READY) return null
        val client = HealthConnectClient.getOrCreate(context)
        val granted = client.permissionController.getGrantedPermissions()
        if (READINGS.none { it in granted }) return null
        val today = LocalDate.now(zone)
        val first = today.minusDays(Health.DAYS - 1L)
        val record = Health.Record(
            totals = totals(client, granted, first, today),
            // From the evening before the first day, for the night that ends on it.
            sleep = all(client, sleep in granted, SleepSessionRecord::class, first.minusDays(1), today, zone).map { s ->
                Health.Sleep(
                    s.startTime.toEpochMilli(), s.endTime.toEpochMilli(),
                    s.stages.mapNotNull { x ->
                        stage(x.stage)?.let { Health.Stage(x.startTime.toEpochMilli(), x.endTime.toEpochMilli(), it) }
                    },
                )
            },
            exercise = all(client, exercise in granted, ExerciseSessionRecord::class, first, today, zone).map {
                Health.Exercise(it.startTime.toEpochMilli(), it.endTime.toEpochMilli(), kind(it.exerciseType))
            },
            oxygen = all(client, oxygen in granted, OxygenSaturationRecord::class, first, today, zone)
                .map { Health.Reading(it.time.toEpochMilli(), it.percentage.value) },
            weight = all(client, weight in granted, WeightRecord::class, first, today, zone)
                .map { Health.Reading(it.time.toEpochMilli(), it.weight.inKilograms) },
            fat = all(client, fat in granted, BodyFatRecord::class, first, today, zone)
                .map { Health.Reading(it.time.toEpochMilli(), it.percentage.value) },
        )
        return Health.lines(record, List(Health.DAYS) { first.plusDays(it.toLong()) }, zone)
    }

    /** Added up by Health Connect, which counts a step once when a phone and a watch both saw it. */
    private suspend fun totals(
        client: HealthConnectClient, granted: Set<String>, first: LocalDate, today: LocalDate,
    ): Map<LocalDate, Health.Totals> {
        val metrics = buildSet {
            if (steps in granted) add(StepsRecord.COUNT_TOTAL)
            if (distance in granted) add(DistanceRecord.DISTANCE_TOTAL)
            if (calories in granted) add(TotalCaloriesBurnedRecord.ENERGY_TOTAL)
            if (heart in granted) addAll(listOf(HeartRateRecord.BPM_MIN, HeartRateRecord.BPM_AVG, HeartRateRecord.BPM_MAX))
        }
        if (metrics.isEmpty()) return emptyMap()
        val range = TimeRangeFilter.between(first.atStartOfDay(), today.plusDays(1).atStartOfDay())
        return client.aggregateGroupByPeriod(AggregateGroupByPeriodRequest(metrics, range, Period.ofDays(1))).associate {
            val r = it.result
            val low = r[HeartRateRecord.BPM_MIN]
            val mean = r[HeartRateRecord.BPM_AVG]
            val high = r[HeartRateRecord.BPM_MAX]
            it.startTime.toLocalDate() to Health.Totals(
                steps = r[StepsRecord.COUNT_TOTAL],
                metres = r[DistanceRecord.DISTANCE_TOTAL]?.inMeters,
                kcal = r[TotalCaloriesBurnedRecord.ENERGY_TOTAL]?.inKilocalories,
                heart = if (low != null && mean != null && high != null) Triple(low, mean, high) else null,
            )
        }
    }

    /** Every page of one kind of record, or none when it was not allowed. */
    private suspend fun <T : Record> all(
        client: HealthConnectClient, allowed: Boolean, type: KClass<T>, first: LocalDate, last: LocalDate, zone: ZoneId,
    ): List<T> {
        if (!allowed) return emptyList()
        val range = TimeRangeFilter.between(
            first.atStartOfDay(zone).toInstant(), last.plusDays(1).atStartOfDay(zone).toInstant(),
        )
        val out = mutableListOf<T>()
        var page: String? = null
        do {
            val got = client.readRecords(ReadRecordsRequest(type, range, pageToken = page))
            out += got.records
            page = got.pageToken
        } while (page != null)
        return out
    }

    private fun stage(of: Int): String? = when (of) {
        SleepSessionRecord.STAGE_TYPE_AWAKE,
        SleepSessionRecord.STAGE_TYPE_AWAKE_IN_BED,
        SleepSessionRecord.STAGE_TYPE_OUT_OF_BED -> "awake"
        SleepSessionRecord.STAGE_TYPE_LIGHT -> "light"
        SleepSessionRecord.STAGE_TYPE_DEEP -> "deep"
        SleepSessionRecord.STAGE_TYPE_REM -> "rem"
        SleepSessionRecord.STAGE_TYPE_SLEEPING -> "asleep"
        else -> null
    }

    private fun kind(of: Int): String = when (of) {
        ExerciseSessionRecord.EXERCISE_TYPE_WALKING -> "walking"
        ExerciseSessionRecord.EXERCISE_TYPE_RUNNING -> "running"
        ExerciseSessionRecord.EXERCISE_TYPE_RUNNING_TREADMILL -> "treadmill"
        ExerciseSessionRecord.EXERCISE_TYPE_BIKING -> "cycling"
        ExerciseSessionRecord.EXERCISE_TYPE_BIKING_STATIONARY -> "exercise_bike"
        ExerciseSessionRecord.EXERCISE_TYPE_HIKING -> "hiking"
        ExerciseSessionRecord.EXERCISE_TYPE_SWIMMING_POOL,
        ExerciseSessionRecord.EXERCISE_TYPE_SWIMMING_OPEN_WATER -> "swimming"
        ExerciseSessionRecord.EXERCISE_TYPE_ROWING,
        ExerciseSessionRecord.EXERCISE_TYPE_ROWING_MACHINE -> "rowing"
        ExerciseSessionRecord.EXERCISE_TYPE_ELLIPTICAL -> "elliptical"
        ExerciseSessionRecord.EXERCISE_TYPE_STAIR_CLIMBING,
        ExerciseSessionRecord.EXERCISE_TYPE_STAIR_CLIMBING_MACHINE -> "stairs"
        ExerciseSessionRecord.EXERCISE_TYPE_STRENGTH_TRAINING,
        ExerciseSessionRecord.EXERCISE_TYPE_WEIGHTLIFTING -> "strength"
        ExerciseSessionRecord.EXERCISE_TYPE_HIGH_INTENSITY_INTERVAL_TRAINING -> "intervals"
        ExerciseSessionRecord.EXERCISE_TYPE_YOGA -> "yoga"
        ExerciseSessionRecord.EXERCISE_TYPE_PILATES -> "pilates"
        ExerciseSessionRecord.EXERCISE_TYPE_BASKETBALL -> "basketball"
        ExerciseSessionRecord.EXERCISE_TYPE_SOCCER -> "soccer"
        ExerciseSessionRecord.EXERCISE_TYPE_TENNIS -> "tennis"
        ExerciseSessionRecord.EXERCISE_TYPE_BADMINTON -> "badminton"
        ExerciseSessionRecord.EXERCISE_TYPE_DANCING -> "dancing"
        else -> "workout"
    }
}
