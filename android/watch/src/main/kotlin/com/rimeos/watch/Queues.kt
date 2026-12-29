package com.rimeos.watch

import kotlinx.serialization.Serializable
import kotlinx.serialization.builtins.ListSerializer
import java.io.File

/** What the wearer did while the phone was away, until it is back or no longer matters. */
class Outbox(private val now: () -> Long) {
    private class Waiting(val message: FromWatch, val at: Long)

    private val waiting = ArrayDeque<Waiting>()

    /** True when the phone is worth waking for this. */
    @Synchronized
    fun hold(m: FromWatch): Boolean {
        val keep = m is FromWatch.Act || m is FromWatch.Dismiss || m is FromWatch.Ring
        if (!keep) return false
        if (m is FromWatch.Ring) waiting.removeAll { it.message is FromWatch.Ring }
        if (m == FromWatch.Ring(false)) return false
        waiting += Waiting(m, now())
        while (waiting.size > MOST) waiting.removeFirst()
        return m !is FromWatch.Dismiss
    }

    @Synchronized
    fun take(): List<FromWatch> {
        val t = now()
        val out = waiting.filter { t - it.at < if (it.message is FromWatch.Ring) RING_FOR else KEEP_FOR }.map { it.message }
        waiting.clear()
        return out
    }

    companion object {
        const val MOST = 50
        /** A phone that starts ringing long after somebody looked for it only startles. */
        const val RING_FOR = 60_000L
        const val KEEP_FOR = 24 * 3_600_000L
    }
}

/**
 * Health readings kept on the watch until the phone says they are on its disk.
 *
 * Readings gather in `next`; [batch] freezes them under a number, and the same batch is offered until that number is
 * acknowledged. The phone drops a number it has already written, so a lost acknowledgement costs nothing.
 */
class HealthLog(private val dir: File) {
    @Serializable
    private data class Batch(val seq: Long, val samples: List<Sample>)

    private val list = ListSerializer(Sample.serializer())
    private val next = File(dir, "next")
    private val sent = File(dir, "sent")

    init { dir.mkdirs() }

    private fun <T> read(f: File, make: (String) -> T): T? = try {
        if (f.exists()) make(f.readText()) else null
    } catch (_: Exception) {
        null // Half written when the watch died. The readings in it are lost, not the ones to come.
    }

    private fun write(f: File, text: String) {
        val new = File(dir, f.name + ".new")
        new.outputStream().use { it.write(text.encodeToByteArray()); it.fd.sync() }
        check(new.renameTo(f)) { "cannot replace $f" }
    }

    @Synchronized
    fun add(samples: List<Sample>) {
        if (samples.isEmpty()) return
        val all = read(next) { Wire.json.decodeFromString(list, it) }.orEmpty() + samples
        write(next, Wire.json.encodeToString(list, all.takeLast(MOST)))
    }

    @Synchronized
    fun batch(seq: () -> Long): FromWatch.Health? {
        val open = read(sent) { Wire.json.decodeFromString(Batch.serializer(), it) }
        if (open != null) return FromWatch.Health(open.seq, open.samples)
        val all = read(next) { Wire.json.decodeFromString(list, it) }.orEmpty()
        if (all.isEmpty()) return null
        val b = Batch(seq(), all.take(PER_BATCH))
        write(sent, Wire.json.encodeToString(Batch.serializer(), b))
        write(next, Wire.json.encodeToString(list, all.drop(PER_BATCH)))
        return FromWatch.Health(b.seq, b.samples)
    }

    @Synchronized
    fun acknowledged(seq: Long) {
        val open = read(sent) { Wire.json.decodeFromString(Batch.serializer(), it) }
        if (open?.seq == seq) sent.delete()
    }

    @Synchronized
    fun clear() {
        next.delete()
        sent.delete()
    }

    companion object {
        /** About a fortnight of minutes. */
        const val MOST = 20_000
        /** Well inside [Wire.MAX_LINE]. */
        const val PER_BATCH = 400
    }
}
