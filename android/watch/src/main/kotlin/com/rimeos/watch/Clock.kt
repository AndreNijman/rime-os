package com.rimeos.watch

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import java.time.Instant
import java.time.ZoneId
import java.time.ZonedDateTime

@Serializable
enum class Kind {
    @SerialName("alarm") Alarm,
    @SerialName("timer") Timer,
}

/**
 * An alarm or a timer, as nix/mobile/clock/rime-clock/src/model.rs describes it.
 *
 * Phone and watch each hold the whole list, ring by themselves, and may change anything while the other is away. The
 * later change wins. The rules here and there are the same, and both are tested against rime-clock/vectors.json.
 */
@Serializable
data class Item(
    val id: String,
    val kind: Kind,
    val changed: Long,
    val gone: Boolean = false,
    val label: String = "",
    /** When it rings. 0 is an alarm that is off or a timer that is paused. */
    val next: Long = 0,
    val snoozed: Boolean = false,
    val hour: Int = 0,
    val minute: Int = 0,
    /** Bit 0 is Monday. None: it rings once. */
    val days: Int = 0,
    val length: Long = 0,
    val left: Long = 0,
) {
    fun ringing(now: Long) = !gone && next != 0L && next <= now && now < next + RINGS_FOR

    private fun sound(): Boolean {
        val named = id.length in 1..40 && id.all { it in 'a'..'z' || it in 'A'..'Z' || it in '0'..'9' || it == '-' }
        return named && when (kind) {
            Kind.Alarm -> hour in 0..23 && minute in 0..59 && days in 0..127
            Kind.Timer -> length in 1..100 * 60 * MINUTE && left in 0..length
        }
    }

    private fun beats(o: Item) = compareValuesBy(this, o, Item::changed, Item::gone, Item::next) > 0

    private fun touched(now: Long) = copy(changed = maxOf(now, changed + 1))

    /** Done ringing: the next of its days, off, or for a timer, gone. */
    private fun finished(now: Long, zone: ZoneId) = when {
        kind == Kind.Timer -> copy(gone = true, snoozed = false)
        days != 0 -> copy(next = nextRing(now, hour, minute, days, zone), snoozed = false)
        else -> copy(next = 0, snoozed = false)
    }

    companion object {
        const val MINUTE = 60_000L
        const val RINGS_FOR = 5 * MINUTE
        private const val SNOOZE = 10 * MINUTE
        private const val REMEMBER = 30 * 24 * 60 * MINUTE
        private const val MOST = 100

        fun nextRing(now: Long, hour: Int, minute: Int, days: Int, zone: ZoneId): Long {
            val today = Instant.ofEpochMilli(now).atZone(zone).toLocalDate()
            return (0L..8L).map { today.plusDays(it) }
                .filter { days == 0 || days shr (it.dayOfWeek.value - 1) and 1 == 1 }
                .map { ZonedDateTime.of(it, java.time.LocalTime.of(hour, minute), zone).toInstant().toEpochMilli() }
                .first { it > now }
        }

        fun alarm(id: String, now: Long, hour: Int, minute: Int, days: Int, zone: ZoneId) =
            Item(id, Kind.Alarm, now, next = nextRing(now, hour, minute, days, zone), hour = hour, minute = minute, days = days)

        fun timer(id: String, now: Long, length: Long) = Item(id, Kind.Timer, now, next = now + length, length = length)

        fun merge(mine: List<Item>, theirs: List<Item>, now: Long): List<Item> {
            val all = mine.associateByTo(sortedMapOf()) { it.id }
            for (one in theirs) {
                if (!one.sound()) continue
                // A phone whose clock is ahead must not have the last word for ever.
                val i = one.copy(changed = minOf(one.changed, now + 10 * MINUTE))
                val old = all[i.id]
                if (if (old == null) all.size < MOST else i.beats(old)) all[i.id] = i
            }
            return all.values.toList()
        }

        fun stop(all: List<Item>, now: Long, zone: ZoneId) =
            all.map { if (it.ringing(now)) it.finished(now, zone).touched(now) else it }

        fun snooze(all: List<Item>, now: Long) = all.map {
            if (!it.ringing(now)) it
            else if (it.kind == Kind.Alarm) it.copy(next = now + SNOOZE, snoozed = true).touched(now)
            else it.copy(next = now + MINUTE).touched(now)
        }

        fun remove(all: List<Item>, id: String, now: Long) = all.map { if (it.id == id) it.copy(gone = true).touched(now) else it }

        /** An alarm on or off, a timer running or paused. */
        fun switch(all: List<Item>, id: String, on: Boolean, now: Long, zone: ZoneId) = all.map {
            if (it.id != id || it.gone) return@map it
            when {
                it.kind == Kind.Alarm -> it.copy(next = if (on) nextRing(now, it.hour, it.minute, it.days, zone) else 0)
                on && it.next == 0L -> it.copy(next = now + it.left)
                !on && it.next > now -> it.copy(next = 0, left = it.next - now)
                else -> return@map it
            }.copy(snoozed = false).touched(now)
        }

        /** Ends what rang for its five minutes, and forgets what was removed a month ago. */
        fun tick(all: List<Item>, now: Long, zone: ZoneId) = all.map {
            val end = it.next + RINGS_FOR
            if (it.gone || it.next == 0L || now < end) it else it.finished(now, zone).copy(changed = maxOf(it.changed, end))
        }.filter { !it.gone || now < it.changed + REMEMBER }

        /** The time zone or the clock changed. Alarms stay at their time on the wall. */
        fun retune(all: List<Item>, now: Long, zone: ZoneId) = all.map {
            if (it.kind != Kind.Alarm || it.gone || it.snoozed || it.next <= now) return@map it
            val next = nextRing(now, it.hour, it.minute, it.days, zone)
            if (next == it.next) it else it.copy(next = next).touched(now)
        }

        /** When something next starts or stops ringing. */
        fun wake(all: List<Item>, now: Long): Long? =
            all.filter { !it.gone && it.next != 0L }.minOfOrNull { if (it.next > now) it.next else it.next + RINGS_FOR }
    }
}
