package com.rimeos.watch

import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.boolean
import kotlinx.serialization.json.int
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.long
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertNull
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test
import java.io.File
import java.time.ZoneId

/** The phone's rules and the watch's, on the same examples. */
class ClockTest {
    private val vectors = Wire.json.parseToJsonElement(File(System.getProperty("rime.clock.vectors")!!).readText()).jsonObject
    private val zone = ZoneId.of(vectors["zone"]!!.jsonPrimitive.content)
    private fun items(e: JsonElement?) = e!!.jsonArray.map { Wire.json.decodeFromJsonElement(Item.serializer(), it) }

    @Test
    fun `the next time is the phone's`() {
        for (v in vectors["next"]!!.jsonArray.map { it.jsonObject }) {
            val n = { k: String -> v[k]!!.jsonPrimitive.long }
            assertEquals(n("next"), Item.nextRing(n("now"), n("hour").toInt(), n("minute").toInt(), n("days").toInt(), zone), v.toString())
        }
    }

    @Test
    fun `every step ends where the phone's does`() {
        for (v in vectors["steps"]!!.jsonArray.map { it.jsonObject }) {
            val now = v["now"]!!.jsonPrimitive.long
            val all = items(v["items"])
            val ask = v["ask"]!!.takeIf { it != JsonNull }?.jsonObject
            val id = ask?.get("id")?.jsonPrimitive?.content.orEmpty()
            val then = when (ask?.get("t")?.jsonPrimitive?.content) {
                null -> Item.tick(all, now, zone)
                "stop" -> Item.stop(all, now, zone)
                "snooze" -> Item.snooze(all, now)
                "clock" -> Item.merge(all, items(ask["items"]), now)
                "on" -> Item.switch(all, id, ask["on"]!!.jsonPrimitive.boolean, now, zone)
                "remove" -> Item.remove(all, id, now)
                else -> error("a step this test does not know: $ask")
            }
            assertEquals(items(v["then"]), then, v["name"].toString())
        }
        assertTrue(vectors["steps"]!!.jsonArray.size >= 8)
    }

    @Test
    fun `a paused timer keeps what was left`() {
        val t = Item.timer("w1", 1000, 600_000)
        val paused = Item.switch(listOf(t), "w1", false, 241_000, zone)
        assertEquals(360_000, paused.single().left)
        assertNull(Item.wake(paused, 241_000))
        assertEquals(9_360_000, Item.wake(Item.switch(paused, "w1", true, 9_000_000, zone), 9_000_000))
    }

    @Test
    fun `nonsense from the phone is left out`() {
        val t = Item.timer("p1", 1000, 600_000)
        assertTrue(Item.merge(emptyList(), listOf(t.copy(id = "../x"), t.copy(length = 0), t.copy(kind = Kind.Alarm, hour = 24)), 0).isEmpty())
        assertEquals(600_000, Item.merge(emptyList(), listOf(t.copy(changed = Long.MAX_VALUE)), 0).single().changed)
    }
}
