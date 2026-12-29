package com.rimeos.remote.core.phone

import kotlinx.serialization.json.JsonArrayBuilder
import kotlinx.serialization.json.add
import kotlinx.serialization.json.addJsonArray
import kotlinx.serialization.json.addJsonObject
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import kotlinx.serialization.json.putJsonArray
import java.time.Instant
import java.time.LocalDate
import java.time.ZoneId

/**
 * This phone's health record on a computer the person chose
 * (`docs/remote-live-contract.md` §2.17).
 *
 * What the phone's own health store holds is cut into calendar days, and a
 * day is sent whole, again only when something in it changed: a watch hands
 * its readings over hours late, and a person edits a night's sleep, so there
 * is no "new since" that would stay right. The computer replaces its copy.
 *
 * Plain Kotlin, so the rules are tested on the JVM; the app reads the store.
 */
object Health {
    /** The feature a machine's `remote_hello` lists when it keeps these. */
    const val FEATURE: String = "phone_health"

    /** The most entries the computer keeps from one list of a day. */
    const val MAX_ENTRIES: Int = 2000

    /**
     * Largest day line, in bytes. A wire frame holds 65,514; a day past this
     * gives up detail, not the day: see [line].
     */
    const val LINE_BYTES: Int = 60_000

    /** How many days back the store is read: what Android gives an app without its history permission. */
    const val DAYS: Int = 30

    /** Unix milliseconds throughout. */
    data class Stage(val start: Long, val end: Long, val name: String)
    data class Sleep(val start: Long, val end: Long, val stages: List<Stage>)
    data class Exercise(val start: Long, val end: Long, val kind: String)
    data class Reading(val at: Long, val value: Double)

    /** A day's sums, as the health store adds them up across its sources. */
    data class Totals(
        val steps: Long? = null,
        val metres: Double? = null,
        val kcal: Double? = null,
        /** Lowest, average, highest beats a minute. */
        val heart: Triple<Long, Long, Long>? = null,
    )

    /** Everything read, in no order. */
    data class Record(
        val totals: Map<LocalDate, Totals> = emptyMap(),
        val sleep: List<Sleep> = emptyList(),
        val exercise: List<Exercise> = emptyList(),
        val oxygen: List<Reading> = emptyList(),
        val weight: List<Reading> = emptyList(),
        val fat: List<Reading> = emptyList(),
    )

    /**
     * One line for each of [days], oldest first. A night belongs to the day it
     * ended on, as people count it. A day with nothing in it has a line too,
     * so that one emptied on the phone is emptied on the computer.
     */
    fun lines(record: Record, days: List<LocalDate>, zone: ZoneId): Map<LocalDate, String> {
        fun day(ms: Long) = Instant.ofEpochMilli(ms).atZone(zone).toLocalDate()
        val sleep = record.sleep.groupBy { day(it.end) }
        val exercise = record.exercise.groupBy { day(it.start) }
        val oxygen = record.oxygen.groupBy { day(it.at) }
        val weight = record.weight.groupBy { day(it.at) }
        val fat = record.fat.groupBy { day(it.at) }
        return days.sorted().associateWith { d ->
            line(
                d, record.totals[d] ?: Totals(), sleep[d].orEmpty(), exercise[d].orEmpty(),
                oxygen[d].orEmpty(), weight[d].orEmpty(), fat[d].orEmpty(),
            )
        }
    }

    private fun line(
        day: LocalDate, totals: Totals, sleep: List<Sleep>, exercise: List<Exercise>,
        oxygen: List<Reading>, weight: List<Reading>, fat: List<Reading>,
    ): String {
        // Overnight blood oxygen is the only list that grows long. Past the
        // limit each span keeps its lowest reading, because a dip is the news.
        var kept = oxygen.sortedBy { it.at }
        var span = 60_000L
        while (true) {
            val text = encode(day, totals, sleep, exercise, kept, weight, fat)
            val fits = kept.size <= MAX_ENTRIES && text.toByteArray().size <= LINE_BYTES
            if (fits || span > 24 * 3_600_000L) return text
            kept = oxygen.groupBy { it.at / span }.map { (_, of) -> of.minBy { it.value } }.sortedBy { it.at }
            span *= 2
        }
    }

    private fun encode(
        day: LocalDate, totals: Totals, sleep: List<Sleep>, exercise: List<Exercise>,
        oxygen: List<Reading>, weight: List<Reading>, fat: List<Reading>,
    ): String = buildJsonObject {
        put("cmd", "phone_health")
        put("day", day.toString())
        totals.steps?.let { put("steps", it) }
        totals.metres?.let { put("metres", tenth(it)) }
        totals.kcal?.let { put("kcal", tenth(it)) }
        totals.heart?.let { (low, mean, high) ->
            putJsonArray("heart") { add(low); add(mean); add(high) }
        }
        if (sleep.isNotEmpty()) putJsonArray("sleep") {
            for (s in sleep.sortedBy { it.start }.take(MAX_ENTRIES)) addJsonObject {
                put("start", s.start)
                put("end", s.end)
                putJsonArray("stages") {
                    for (x in s.stages.sortedBy { it.start }) addJsonArray { add(x.start); add(x.end); add(x.name) }
                }
            }
        }
        if (exercise.isNotEmpty()) putJsonArray("exercise") {
            for (e in exercise.sortedBy { it.start }.take(MAX_ENTRIES)) addJsonObject {
                put("start", e.start)
                put("end", e.end)
                put("kind", e.kind)
            }
        }
        if (oxygen.isNotEmpty()) putJsonArray("oxygen") { readings(oxygen) }
        if (weight.isNotEmpty()) putJsonArray("weight") { readings(weight) }
        if (fat.isNotEmpty()) putJsonArray("fat") { readings(fat) }
    }.toString()

    private fun JsonArrayBuilder.readings(of: List<Reading>) {
        for (r in of.sortedBy { it.at }.takeLast(MAX_ENTRIES)) addJsonArray { add(r.at); add(tenth(r.value)) }
    }

    private fun tenth(x: Double): Double = Math.round(x * 10) / 10.0
}

/**
 * What one computer was already told, so an unchanged day is not sent again.
 * In memory: after the app restarts each day goes once more, and the computer
 * replaces it with the same.
 */
class HealthSent {
    private val sent = mutableMapOf<LocalDate, Int>()

    fun changed(lines: Map<LocalDate, String>): Map<LocalDate, String> =
        lines.filter { (day, line) -> sent[day] != line.hashCode() }

    fun taken(day: LocalDate, line: String) {
        sent[day] = line.hashCode()
    }
}
