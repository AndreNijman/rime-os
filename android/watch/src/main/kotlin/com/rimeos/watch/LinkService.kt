package com.rimeos.watch

import android.annotation.SuppressLint
import android.app.NotificationManager
import android.app.Service
import android.bluetooth.BluetoothAdapter
import android.bluetooth.BluetoothDevice
import android.bluetooth.BluetoothGatt
import android.bluetooth.BluetoothGattCharacteristic
import android.bluetooth.BluetoothGattServer
import android.bluetooth.BluetoothGattServerCallback
import android.bluetooth.BluetoothGattService
import android.bluetooth.BluetoothManager
import android.bluetooth.BluetoothServerSocket
import android.bluetooth.BluetoothSocket
import android.bluetooth.le.AdvertiseData
import android.bluetooth.le.AdvertisingSet
import android.bluetooth.le.AdvertisingSetCallback
import android.bluetooth.le.AdvertisingSetParameters
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.ServiceInfo
import android.os.BatteryManager
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.os.ParcelUuid
import android.util.Log
import java.io.IOException
import java.util.UUID
import java.util.concurrent.LinkedBlockingQueue
import kotlin.concurrent.thread

/**
 * The link to the phone.
 *
 * The watch is the end that is found: it advertises while the phone is away and is silent while it is here. The phone
 * reads one characteristic to learn the number of an L2CAP channel, and everything else goes over that channel.
 * Android only answers the read, and only opens the channel, on a link encrypted with keys whose six digits a person
 * compared. Either is refused to any phone but the one paired here: the watch's other phone holds such keys too.
 */
@SuppressLint("MissingPermission") // MainActivity asks before it starts this; open() checks again.
class LinkService : Service() {
    private val main = Handler(Looper.getMainLooper())
    private val adapter: BluetoothAdapter? by lazy { getSystemService(BluetoothManager::class.java).adapter }
    private var gatt: BluetoothGattServer? = null
    private var server: BluetoothServerSocket? = null
    @Volatile private var channel: Channel? = null
    private var advertising = false
    private var listening = false
    private var lastBattery: FromWatch.Battery? = null

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        Link.start(this)
        Link.service = this
        if (!Link.permitted(this)) {
            // Restarted by Android after the wearer took the permission away. Nothing works without it.
            stopSelf()
            return
        }
        startForeground(Show.LINK, Show.link(this), ServiceInfo.FOREGROUND_SERVICE_TYPE_CONNECTED_DEVICE)
        registerReceiver(system, IntentFilter().apply {
            addAction(BluetoothAdapter.ACTION_STATE_CHANGED)
            addAction(Intent.ACTION_BATTERY_CHANGED)
            addAction(NotificationManager.ACTION_INTERRUPTION_FILTER_CHANGED)
        })
        listening = true
        open()
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        when (intent?.action) {
            PAIR -> {
                pairUntil = System.currentTimeMillis() + PAIR_FOR
                main.removeCallbacks(pairOver)
                main.postDelayed(pairOver, PAIR_FOR)
                advertise(false)
                advertise(true)
            }
            FORGET -> forget()
        }
        Link.pairing.value = pairing
        return START_STICKY
    }

    override fun onDestroy() {
        if (listening) unregisterReceiver(system)
        close()
        Link.service = null
        super.onDestroy()
    }

    // ── Pairing ──────────────────────────────────────────────────────────────

    @Volatile private var pairUntil = 0L
    private val pairing get() = System.currentTimeMillis() < pairUntil
    private val pairOver = Runnable {
        pairUntil = 0
        Link.pairing.value = false
        if (Link.phone == null) advertise(false)
    }

    /** Whether this phone may talk to the watch. The first to get here while pairing becomes the paired one. */
    @Synchronized
    private fun allowed(d: BluetoothDevice): Boolean {
        if (d.bondState != BluetoothDevice.BOND_BONDED) return false
        if (Link.phone == null && pairing) {
            Link.phone = d.address
            main.post(pairOver)
        }
        return d.address == Link.phone
    }

    private fun forget() {
        val address = Link.phone
        Link.phone = null
        channel?.close()
        advertise(false)
        // The bond itself is Android's to remove, in Settings; without `phone` set it opens nothing here.
        Log.i(TAG, "forgot $address")
        Link.forgotten()
    }

    // ── The radio ────────────────────────────────────────────────────────────

    private fun open() {
        val a = adapter ?: return
        if (!a.isEnabled || gatt != null || !Link.permitted(this)) return
        val ear = try {
            // Encrypted and authenticated; the Insecure variant is the other method.
            a.listenUsingL2capChannel()
        } catch (e: IOException) {
            Log.w(TAG, "no channel to listen on", e)
            return
        }
        server = ear
        val service = BluetoothGattService(UUID.fromString(Wire.SERVICE), BluetoothGattService.SERVICE_TYPE_PRIMARY)
        service.addCharacteristic(BluetoothGattCharacteristic(
            UUID.fromString(Wire.PSM),
            BluetoothGattCharacteristic.PROPERTY_READ,
            BluetoothGattCharacteristic.PERMISSION_READ_ENCRYPTED_MITM,
        ))
        gatt = getSystemService(BluetoothManager::class.java).openGattServer(this, Answers(ear.psm))
        // Advertising starts once the service is there to be found (onServiceAdded).
        gatt?.addService(service)
        thread(name = "accept") {
            while (true) {
                val s = try { ear.accept() } catch (_: IOException) { break }
                if (allowed(s.remoteDevice)) Channel(s).start() else s.close()
            }
        }
    }

    private fun close() {
        advertise(false)
        channel?.close()
        server?.close()
        server = null
        gatt?.close()
        gatt = null
    }

    private inner class Answers(private val psm: Int) : BluetoothGattServerCallback() {
        override fun onServiceAdded(status: Int, service: BluetoothGattService) {
            main.post { advertise(true) }
        }

        override fun onCharacteristicReadRequest(d: BluetoothDevice, id: Int, offset: Int, c: BluetoothGattCharacteristic) {
            val ok = allowed(d)
            val value = byteArrayOf(psm.toByte(), (psm shr 8).toByte())
            gatt?.sendResponse(d, id, if (ok) BluetoothGatt.GATT_SUCCESS else BluetoothGatt.GATT_READ_NOT_PERMITTED, 0,
                if (ok && offset < value.size) value.copyOfRange(offset, value.size) else null)
        }
    }

    private val advert = object : AdvertisingSetCallback() {
        override fun onAdvertisingSetStarted(set: AdvertisingSet?, power: Int, status: Int) {
            if (status != ADVERTISE_SUCCESS) {
                Log.w(TAG, "not advertising: $status")
                advertising = false
            }
        }
    }

    /** Once a second for the paired phone; ten times a second for the two minutes somebody is waiting to pair. */
    private fun advertise(on: Boolean) {
        val radio = adapter?.bluetoothLeAdvertiser ?: return
        if (!on) {
            if (advertising) radio.stopAdvertisingSet(advert)
            advertising = false
            return
        }
        if (advertising || channel != null || gatt == null || (Link.phone == null && !pairing)) return
        val how = AdvertisingSetParameters.Builder().setLegacyMode(true).setConnectable(true).setScannable(true)
            .setInterval(if (pairing) AdvertisingSetParameters.INTERVAL_LOW else AdvertisingSetParameters.INTERVAL_HIGH)
            .setTxPowerLevel(AdvertisingSetParameters.TX_POWER_MEDIUM).build()
        val what = AdvertiseData.Builder().addServiceUuid(ParcelUuid.fromString(Wire.SERVICE)).build()
        val name = AdvertiseData.Builder().setIncludeDeviceName(true).build()
        radio.startAdvertisingSet(how, what, name, null, null, advert)
        advertising = true
    }

    /**
     * Wake a sleeping phone. A phone asleep hears no LE from the watch (rime-watch's radio.rs says why), but does hear
     * its classic page. The connection is not used: awake, the phone comes back over LE by itself.
     */
    fun knock() {
        val address = Link.phone ?: return
        if (channel != null || adapter?.isEnabled != true) return
        thread(name = "knock") {
            try {
                adapter!!.getRemoteDevice(address).createInsecureRfcommSocketToServiceRecord(UUID.fromString(Wire.SERVICE))
                    .use { it.connect() }
            } catch (_: IOException) {
                // Always: there is no such classic service. Paging the phone was the point.
            }
        }
    }

    /** One connected phone: a thread that reads and a thread that writes. */
    private inner class Channel(private val socket: BluetoothSocket) {
        private val out = LinkedBlockingQueue<ByteArray>(512)

        fun start() {
            channel?.close()
            channel = this
            main.post { advertise(false) }
            thread(name = "write") {
                try {
                    while (true) {
                        val line = out.take()
                        if (line.isEmpty()) break
                        socket.outputStream.write(line)
                    }
                } catch (_: IOException) {
                }
                socket.close()
            }
            thread(name = "read") {
                val lines = Wire.Lines()
                val buf = ByteArray(8192)
                try {
                    main.post { if (channel === this) { lastBattery = null; Link.up(this@LinkService); battery(registerReceiver(null, IntentFilter(Intent.ACTION_BATTERY_CHANGED))) } }
                    while (true) {
                        val n = socket.inputStream.read(buf)
                        if (n < 0) break
                        for (l in lines.push(buf, n)) Wire.read(l)?.let { m -> main.post { Link.heard(this@LinkService, m) } }
                    }
                } catch (e: IOException) {
                    Log.i(TAG, "the phone went away: ${e.message}")
                } catch (e: IllegalArgumentException) {
                    Log.w(TAG, "the phone sent nonsense", e)
                }
                close()
                main.post {
                    if (channel === this) {
                        channel = null
                        Link.down(this@LinkService)
                        advertise(true)
                    }
                }
            }
        }

        /** False when the phone has stopped taking messages. */
        fun send(m: FromWatch): Boolean = out.offer(Wire.line(m)).also { if (!it) close() }

        fun close() {
            out.clear()
            out.offer(ByteArray(0))
            socket.close()
        }
    }

    fun send(m: FromWatch): Boolean = channel?.send(m) == true

    private fun battery(i: Intent?) {
        i ?: return
        val pct = i.getIntExtra(BatteryManager.EXTRA_LEVEL, 0) * 100 / i.getIntExtra(BatteryManager.EXTRA_SCALE, 100).coerceAtLeast(1)
        val now = FromWatch.Battery(pct, i.getIntExtra(BatteryManager.EXTRA_PLUGGED, 0) != 0)
        if (now != lastBattery && send(now)) lastBattery = now
    }

    private val system = object : BroadcastReceiver() {
        override fun onReceive(c: Context, i: Intent) {
            when (i.action) {
                BluetoothAdapter.ACTION_STATE_CHANGED ->
                    when (i.getIntExtra(BluetoothAdapter.EXTRA_STATE, 0)) {
                        BluetoothAdapter.STATE_ON -> open()
                        BluetoothAdapter.STATE_TURNING_OFF -> close()
                    }
                Intent.ACTION_BATTERY_CHANGED -> battery(i)
                NotificationManager.ACTION_INTERRUPTION_FILTER_CHANGED -> Link.quietChanged(c)
            }
        }
    }

    companion object {
        const val TAG = "RimeWatch"
        const val PAIR = "pair"
        const val FORGET = "forget"
        const val PAIR_FOR = 120_000L

        fun run(c: Context, action: String? = null) {
            c.startForegroundService(Intent(c, LinkService::class.java).setAction(action))
        }
    }
}
