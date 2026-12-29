package com.rimeos.watch

import android.content.Context
import android.content.pm.PackageManager
import android.os.Build
import android.os.ParcelFileDescriptor
import android.util.Log
import androidx.annotation.RequiresApi
import androidx.wear.watchfacepush.WatchFacePushManager
import androidx.wear.watchfacepush.WatchFacePushManagerFactory
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import java.io.File

/**
 * Rime's own watch faces, one on the watch at a time, through Wear OS 6's Watch Face Push. An older watch, or one
 * without that service, leaves [state] null and is offered none.
 */
object Faces {
    /** In faces/, and the order they are offered in. */
    val all = listOf(
        Face("tall", "Rime Tall"), Face("line", "Rime Line"), Face("stack", "Rime Stack"), Face("hands", "Rime Hands"),
    )

    /** Asked for once: Wear OS does not ask again after a no. */
    const val PERMISSION = "com.google.wear.permission.SET_PUSHED_WATCH_FACE_AS_ACTIVE"

    val state = MutableStateFlow<FromWatch.Faces?>(null)

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
    private val one = Mutex()
    private var looking: Job? = null

    fun allowed(c: Context) = c.checkSelfPermission(PERMISSION) == PackageManager.PERMISSION_GRANTED

    /** What is on the watch now, brought up to date if this app carries a newer copy. */
    fun look(c: Context) = work(c) { now(c, it, renew = true) }

    fun choose(c: Context, id: String) {
        if (all.none { it.id == id }) return
        work(c) { m ->
            val shown = put(c, m, id)
            tell(FromWatch.Faces(all, id, shown))
            if (!shown) watchFor(c)
        }
    }

    /** The wearer has to pick the face themselves, and Wear OS does not say when they have. */
    private fun watchFor(c: Context) {
        looking?.cancel()
        looking = scope.launch {
            for (wait in listOf(10_000L, 15_000L, 30_000L, 60_000L, 120_000L)) {
                delay(wait)
                look(c).join()
                if (state.value?.shown != false) return@launch
            }
        }
    }

    private fun tell(f: FromWatch.Faces) {
        state.value = f
        Link.service?.send(f)
    }

    private fun work(c: Context, what: suspend (WatchFacePushManager) -> Unit): Job = scope.launch {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.BAKLAVA) return@launch
        one.withLock {
            try {
                what(manager(c))
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                Log.w("RimeWatch", "watch faces", e)
                // Only a watch that has shown it can hold faces has something to put right.
                state.value?.let { tell(it.copy(failed = true)) }
            } catch (e: LinkageError) {
                Log.i("RimeWatch", "this watch has no Watch Face Push", e)
            }
        }
    }

    @RequiresApi(Build.VERSION_CODES.BAKLAVA)
    private fun manager(c: Context) = WatchFacePushManagerFactory.createWatchFacePushManager(c)

    private fun packageOf(c: Context, id: String) = "${c.packageName}.watchfacepush.$id"

    private suspend fun now(c: Context, m: WatchFacePushManager, renew: Boolean) {
        val there = m.listWatchFaces().installedWatchFaceDetails.firstOrNull()
        val id = there?.packageName?.substringAfterLast('.')?.takeIf { i -> all.any { it.id == i } }
        val shown = there != null && m.isWatchFaceActive(there.packageName)
        if (renew && there != null && id != null && there.versionCode < ours(c)) put(c, m, id)
        tell(FromWatch.Faces(all, id, id != null && shown))
    }

    private fun ours(c: Context) = c.packageManager.getPackageInfo(c.packageName, 0).longVersionCode

    /** True when the face is the one the watch now shows. */
    private suspend fun put(c: Context, m: WatchFacePushManager, id: String): Boolean {
        val there = m.listWatchFaces().installedWatchFaceDetails.firstOrNull()
        // Asked before the swap: straight after one, Wear OS may still answer for the old face.
        var shown = there != null && m.isWatchFaceActive(there.packageName)
        val slot = when {
            there == null -> apk(c, id) { fd, token -> m.addWatchFace(fd, token) }
            there.packageName == packageOf(c, id) && there.versionCode == ours(c) -> there
            else -> try {
                apk(c, id) { fd, token -> m.updateWatchFace(there.slotId, fd, token) }
            } catch (e: WatchFacePushManager.UpdateWatchFaceException) {
                // Signed with another key, by an app built on another machine.
                Log.w("RimeWatch", "replacing the watch face", e)
                m.removeWatchFace(there.slotId)
                shown = false
                apk(c, id) { fd, token -> m.addWatchFace(fd, token) }
            }
        }
        if (!shown && allowed(c)) {
            shown = try {
                m.setWatchFaceAsActive(slot.slotId)
                true
            } catch (e: WatchFacePushManager.SetWatchFaceAsActiveException) {
                Log.i("RimeWatch", "the wearer has to choose the face", e) // Allowed once for each install.
                false
            }
        }
        return shown
    }

    private suspend fun <T> apk(c: Context, id: String, use: suspend (ParcelFileDescriptor, String) -> T): T {
        val token = c.assets.open("faces/$id.token").use { it.readBytes().decodeToString() }
        val f = File(c.cacheDir, "face.apk")
        c.assets.open("faces/$id.apk").use { from -> f.outputStream().use(from::copyTo) }
        return ParcelFileDescriptor.open(f, ParcelFileDescriptor.MODE_READ_ONLY).use { use(it, token) }
    }
}
