package com.rimeos.remote.core.phone

import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test
import java.time.LocalDate
import java.time.ZoneId

class HealthTest {
    private val perth = ZoneId.of("Australia/Perth")
    private val day = LocalDate.of(2026, 12, 28)
    private val record = Health.Record(
        totals = mapOf(day to Health.Totals(8123, 6010.52, 2210.0, Triple(48, 71, 162))),
        // Fell asleep on the 27th in Perth, woke on the 28th.
        sleep = listOf(
            Health.Sleep(
                1798381800000, 1798410600000,
                listOf(
                    Health.Stage(1798385400000, 1798389000000, "deep"),
                    Health.Stage(1798381800000, 1798385400000, "light"),
                ),
            ),
        ),
        // Dawn on the 28th there.
        exercise = listOf(Health.Exercise(1798416400000, 1798420000000, "running")),
        oxygen = listOf(Health.Reading(1798389000000, 96.0)),
        weight = listOf(Health.Reading(1798412400000, 70.4)),
        fat = listOf(Health.Reading(1798412400000, 15.2)),
    )

    /** The computer reads this same line in rime-remoted/src/health.rs. */
    @Test
    fun `a day is the line the computer's own test reads`() {
        assertEquals(
            """{"cmd":"phone_health","day":"2026-12-28","steps":8123,"metres":6010.5,"kcal":2210.0,"heart":[48,71,162],"sleep":[{"start":1798381800000,"end":1798410600000,"stages":[[1798381800000,1798385400000,"light"],[1798385400000,1798389000000,"deep"]]}],"exercise":[{"start":1798416400000,"end":1798420000000,"kind":"running"}],"oxygen":[[1798389000000,96.0]],"weight":[[1798412400000,70.4]],"fat":[[1798412400000,15.2]]}""",
            Health.lines(record, listOf(day), perth)[day],
        )
    }

    @Test
    fun `an empty day still has a line, so what was deleted here goes there too`() {
        assertEquals(
            """{"cmd":"phone_health","day":"2026-12-29"}""",
            Health.lines(record, listOf(day.plusDays(1)), perth).values.single(),
        )
    }

    @Test
    fun `a night too long for one line keeps its lowest readings`() {
        val start = 1798381800000
        val every = List(5000) { Health.Reading(start + it * 5_000L, if (it == 3210) 81.0 else 97.0) }
        val line = Health.lines(Health.Record(oxygen = every), listOf(day), perth).values.single()
        assertTrue(line.toByteArray().size <= Health.LINE_BYTES)
        assertTrue(line.contains("[${start + 3210 * 5_000L},81.0]"))
    }

    @Test
    fun `an unchanged day is sent once`() {
        val sent = HealthSent()
        val lines = Health.lines(record, listOf(day.minusDays(1), day), perth)
        assertEquals(lines, sent.changed(lines))
        lines.forEach { (d, l) -> sent.taken(d, l) }
        assertTrue(sent.changed(lines).isEmpty())
        val edited = Health.lines(record.copy(exercise = emptyList()), listOf(day.minusDays(1), day), perth)
        assertEquals(setOf(day), sent.changed(edited).keys)
    }
}
