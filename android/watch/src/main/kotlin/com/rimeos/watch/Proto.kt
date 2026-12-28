package com.rimeos.watch

import kotlinx.serialization.ExperimentalSerializationApi
import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.SerializationException
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonClassDiscriminator
import java.io.ByteArrayOutputStream

// What the phone and the watch say to each other: one JSON object per line. nix/mobile/watch/rime-watch/src/proto.rs is
// the description; vectors.json there holds one of each message and both ends are tested against it.

@Serializable
data class Action(val id: String, val label: String, val reply: Boolean = false)

@Serializable
data class Sample(val kind: String, val start: Long, val end: Long, val value: Double)

@Serializable
data class Face(val id: String, val name: String)

@Serializable
data class Setting(val name: String, val value: Int, val min: Int, val max: Int)

@Serializable
enum class CallState {
    @SerialName("incoming") Incoming,
    @SerialName("outgoing") Outgoing,
    @SerialName("active") Active,
}

@Serializable
enum class MediaCmd {
    @SerialName("play") Play,
    @SerialName("pause") Pause,
    @SerialName("next") Next,
    @SerialName("previous") Previous,
    @SerialName("volume_up") VolumeUp,
    @SerialName("volume_down") VolumeDown,
}

@Serializable
enum class CallCmd {
    @SerialName("answer") Answer,
    @SerialName("hangup") Hangup,
}

@OptIn(ExperimentalSerializationApi::class)
@Serializable
@JsonClassDiscriminator("t")
sealed interface ToWatch {
    @Serializable @SerialName("hello")
    data class Hello(val v: Int, val name: String) : ToWatch
    @Serializable @SerialName("sync")
    data class Sync(val keys: List<String>) : ToWatch
    @Serializable @SerialName("note")
    data class Note(
        val key: String,
        val app: String,
        val title: String = "",
        val text: String = "",
        val time: Long = 0,
        val urgent: Boolean = false,
        val silent: Boolean = false,
        val actions: List<Action> = emptyList(),
    ) : ToWatch
    @Serializable @SerialName("gone")
    data class Gone(val key: String) : ToWatch
    @Serializable @SerialName("media")
    data class Media(
        val title: String,
        val artist: String = "",
        val app: String = "",
        val playing: Boolean,
        val position: Long = 0,
        val length: Long = 0,
    ) : ToWatch
    @Serializable @SerialName("media_gone")
    data object MediaGone : ToWatch
    @Serializable @SerialName("call")
    data class Call(val id: String, val who: String, val state: CallState) : ToWatch
    @Serializable @SerialName("call_gone")
    data class CallGone(val id: String) : ToWatch
    @Serializable @SerialName("dnd")
    data class Dnd(val on: Boolean) : ToWatch
    @Serializable @SerialName("battery")
    data class Battery(val pct: Int, val charging: Boolean) : ToWatch
    @Serializable @SerialName("ring")
    data class Ring(val on: Boolean) : ToWatch
    @Serializable @SerialName("health_ack")
    data class HealthAck(val seq: Long) : ToWatch
    @Serializable @SerialName("clock")
    data class Clock(val items: List<Item>) : ToWatch
    @Serializable @SerialName("face")
    data class Face(val id: String) : ToWatch
    @Serializable @SerialName("set")
    data class Set(val name: String, val value: Int) : ToWatch
    @Serializable @SerialName("unpair")
    data object Unpair : ToWatch
}

@OptIn(ExperimentalSerializationApi::class)
@Serializable
@JsonClassDiscriminator("t")
sealed interface FromWatch {
    @Serializable @SerialName("hello")
    data class Hello(val v: Int, val name: String) : FromWatch
    @Serializable @SerialName("dismiss")
    data class Dismiss(val key: String) : FromWatch
    @Serializable @SerialName("act")
    data class Act(val key: String, val action: String, val text: String? = null) : FromWatch
    @Serializable @SerialName("media")
    data class Media(val cmd: MediaCmd) : FromWatch
    @Serializable @SerialName("call")
    data class Call(val id: String, val cmd: CallCmd) : FromWatch
    @Serializable @SerialName("dnd")
    data class Dnd(val on: Boolean) : FromWatch
    @Serializable @SerialName("battery")
    data class Battery(val pct: Int, val charging: Boolean) : FromWatch
    @Serializable @SerialName("ring")
    data class Ring(val on: Boolean) : FromWatch
    @Serializable @SerialName("health")
    data class Health(val seq: Long, val samples: List<Sample>) : FromWatch
    @Serializable @SerialName("clock")
    data class Clock(val items: List<Item>) : FromWatch
    @Serializable @SerialName("faces")
    data class Faces(val list: List<Face>, val current: String? = null, val shown: Boolean, val failed: Boolean = false) : FromWatch
    @Serializable @SerialName("settings")
    data class Settings(val list: List<Setting>) : FromWatch
}

@OptIn(ExperimentalSerializationApi::class)
object Wire {
    const val VERSION = 1
    const val SERVICE = "7269d001-6f73-4d6f-6269-6c6557617463"
    const val PSM = "7269d002-6f73-4d6f-6269-6c6557617463"
    const val MAX_LINE = 64 * 1024

    val json = Json {
        ignoreUnknownKeys = true
        encodeDefaults = true
        explicitNulls = false
    }

    fun line(m: FromWatch): ByteArray = (json.encodeToString(FromWatch.serializer(), m) + "\n").encodeToByteArray()

    /** Null for a message a newer phone sends and this app does not know. */
    fun read(line: ByteArray): ToWatch? = try {
        json.decodeFromString(ToWatch.serializer(), line.decodeToString())
    } catch (_: SerializationException) {
        null
    }

    /** Bytes in, whole lines out. */
    class Lines {
        private var held = ByteArrayOutputStream()

        fun push(bytes: ByteArray, count: Int = bytes.size): List<ByteArray> {
            val out = mutableListOf<ByteArray>()
            var from = 0
            for (i in 0 until count) {
                if (bytes[i] != '\n'.code.toByte()) continue
                held.write(bytes, from, i - from)
                out += held.toByteArray()
                held = ByteArrayOutputStream()
                from = i + 1
            }
            held.write(bytes, from, count - from)
            require(held.size() <= MAX_LINE) { "a line that never ends" }
            return out
        }
    }
}
