package com.rimeos.watch

import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.junit.jupiter.api.Assertions.assertArrayEquals
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertFalse
import org.junit.jupiter.api.Assertions.assertNotNull
import org.junit.jupiter.api.Assertions.assertNull
import org.junit.jupiter.api.Assertions.assertThrows
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test
import org.junit.jupiter.api.io.TempDir
import java.io.File

class LinkTest {
    private val vectors: JsonObject = Wire.json.parseToJsonElement(File(System.getProperty("rime.watch.vectors")!!).readText()).jsonObject
    private fun each(name: String): JsonArray = vectors[name]!!.jsonArray

    @Test
    fun `every message the phone sends is understood`() {
        val seen = each("to_watch").map { v ->
            val m = Wire.read(v.toString().encodeToByteArray())
            assertNotNull(m, v.toString())
            assertEquals(v, Wire.json.encodeToJsonElement(ToWatch.serializer(), m!!))
            v.jsonObject["t"]!!.jsonPrimitive.content
        }
        assertEquals(16, seen.toSet().size)
    }

    @Test
    fun `every message the watch sends is one the phone reads`() {
        val seen = each("from_watch").map { v ->
            val m = Wire.json.decodeFromJsonElement(FromWatch.serializer(), v)
            assertEquals(v, Wire.json.parseToJsonElement(Wire.line(m).decodeToString()))
            v.jsonObject["t"]!!.jsonPrimitive.content
        }
        assertEquals(12, seen.toSet().size)
    }

    @Test
    fun `a message from a newer phone is skipped`() {
        assertNull(Wire.read("""{"t":"tomorrow"}""".encodeToByteArray()))
        assertNull(Wire.read("not json".encodeToByteArray()))
        assertEquals(ToWatch.Dnd(true), Wire.read("""{"t":"dnd","on":true,"until":5}""".encodeToByteArray()))
    }

    @Test
    fun `lines are cut wherever the packets were`() {
        val l = Wire.Lines()
        assertTrue(l.push("on".encodeToByteArray()).isEmpty())
        val two = l.push("e\ntwo\nth".encodeToByteArray())
        assertArrayEquals(arrayOf("one", "two"), two.map { it.decodeToString() }.toTypedArray())
        assertEquals("three", l.push("ree\nJUNK".encodeToByteArray(), 4).single().decodeToString())
        assertThrows(IllegalArgumentException::class.java) { l.push(ByteArray(Wire.MAX_LINE + 1)) }
    }

    @Test
    fun `an answer waits for the phone and a search for it does not wait long`() {
        var t = 0L
        val box = Outbox { t }
        val reply = FromWatch.Act("a", "inline-reply", "yes")
        assertTrue(box.hold(reply))
        assertFalse(box.hold(FromWatch.Dismiss("b")))
        assertTrue(box.hold(FromWatch.Ring(true)))
        assertFalse(box.hold(FromWatch.Media(MediaCmd.Next)))
        t = 61_000
        assertEquals(listOf(reply, FromWatch.Dismiss("b")), box.take())
        assertTrue(box.take().isEmpty())
        box.hold(FromWatch.Ring(true))
        box.hold(FromWatch.Ring(false))
        assertTrue(box.take().isEmpty())
    }

    @Test
    fun `readings stay on the watch until the phone has written them`(@TempDir dir: File) {
        val s = { n: Int -> Sample("steps", n.toLong(), n + 1L, 1.0) }
        var seq = 10L
        val log = HealthLog(dir)
        assertNull(log.batch { seq++ })
        log.add(List(HealthLog.PER_BATCH + 1, s))
        val first = log.batch { seq++ }!!
        log.add(listOf(s(9999)))
        // The app was restarted before the answer came.
        val again = HealthLog(dir)
        assertEquals(first, again.batch { seq++ })
        again.acknowledged(first.seq + 5)
        assertEquals(first, again.batch { seq++ })
        again.acknowledged(first.seq)
        val second = again.batch { seq++ }!!
        assertEquals(listOf(s(HealthLog.PER_BATCH), s(9999)), second.samples)
        assertTrue(second.seq != first.seq)
        again.acknowledged(second.seq)
        assertNull(again.batch { seq++ })
        assertTrue(Wire.line(first).size < Wire.MAX_LINE)
    }
}
