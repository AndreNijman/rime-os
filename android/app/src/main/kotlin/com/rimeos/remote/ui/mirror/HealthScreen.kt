package com.rimeos.remote.ui.mirror

import android.content.Intent
import android.net.Uri
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.TopAppBarDefaults
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.unit.dp
import androidx.health.connect.client.HealthConnectClient
import androidx.health.connect.client.PermissionController
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LifecycleEventEffect
import com.rimeos.remote.core.PairedMachine
import com.rimeos.remote.phone.HealthStore
import kotlinx.coroutines.launch

/**
 * "Health on your computer" (contract §2.17): what Health Connect lets this
 * app read, asked here and only here, and which computers get it, none until
 * the person picks one.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun HealthScreen(
    machines: List<PairedMachine>,
    /** The device ids of the computers it goes to. */
    chosen: Set<String>,
    onChoose: (String, Boolean) -> Unit,
    /** More may be allowed now: the chosen computers are sent it. */
    onPermissions: () -> Unit,
    onBack: () -> Unit,
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    var status by remember { mutableStateOf(HealthStore.status(context)) }
    var access by remember { mutableStateOf<HealthStore.Access?>(null) }
    var refused by remember { mutableStateOf(false) }
    fun reread(then: () -> Unit = {}) {
        status = HealthStore.status(context)
        scope.launch {
            access = runCatching { HealthStore.access(context) }.getOrNull()
            onPermissions()
            then()
        }
    }
    // Back from Health Connect or the store: look again.
    LifecycleEventEffect(Lifecycle.Event.ON_RESUME) { reread() }
    val ask = rememberLauncherForActivityResult(PermissionController.createRequestPermissionResultContract()) {
        reread { refused = access?.readings == 0 }
    }
    val readable = (access?.readings ?: 0) > 0
    fun open(intent: Intent) {
        runCatching { context.startActivity(intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) }
    }

    Scaffold(
        containerColor = MaterialTheme.colorScheme.background,
        topBar = {
            TopAppBar(
                title = { Text("Health on your computer", style = MaterialTheme.typography.titleMedium) },
                navigationIcon = { TextButton(onClick = onBack) { Text("Back") } },
                colors = TopAppBarDefaults.topAppBarColors(containerColor = MaterialTheme.colorScheme.background),
            )
        },
    ) { padding ->
        Column(
            Modifier
                .fillMaxSize()
                .padding(padding)
                .verticalScroll(rememberScrollState())
                .padding(horizontal = 20.dp, vertical = 8.dp),
        ) {
            Text(
                "The last 30 days of sleep, blood oxygen, exercise, weight, steps and heart rate from Health " +
                    "Connect, kept on the computers you pick and brought up to date while they are connected.",
                style = MaterialTheme.typography.bodyMedium,
            )
            Text(
                "For a Galaxy Watch, open Samsung Health's settings, choose Health Connect, and allow it to " +
                    "write there. Without that there is nothing from the watch to send.",
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                modifier = Modifier.padding(top = 8.dp),
            )
            Spacer(Modifier.height(16.dp))
            when (status) {
                HealthStore.Status.ABSENT -> Text("This phone does not have Health Connect.")
                HealthStore.Status.INSTALL -> {
                    Text("Health Connect is an app to install or update on this phone.")
                    OutlinedButton(
                        onClick = {
                            open(Intent(Intent.ACTION_VIEW, Uri.parse("market://details?id=com.google.android.apps.healthdata")))
                        },
                        modifier = Modifier.padding(top = 8.dp),
                    ) { Text("Get Health Connect") }
                }
                HealthStore.Status.READY -> access?.let { a ->
                    if (a.readings < a.of || !a.background) {
                        Text(
                            if (a.readings == 0) "Allow health readings" else "${a.readings} of ${a.of} kinds allowed",
                            style = MaterialTheme.typography.titleSmall,
                        )
                        Text(
                            "Android asks which readings this app may see. You can allow some and not others." +
                                if (a.background) "" else " Allow background access too, or they only go while this app is open.",
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                        OutlinedButton(
                            onClick = { ask.launch(HealthStore.permissions(context)) },
                            modifier = Modifier.padding(top = 8.dp),
                        ) { Text("Choose readings") }
                        if (refused) {
                            Text(
                                "Nothing was allowed. If Android no longer asks, allow it in Health Connect.",
                                style = MaterialTheme.typography.bodySmall,
                                modifier = Modifier.padding(top = 8.dp),
                            )
                        }
                    }
                    if (a.readings > 0 || refused) {
                        TextButton(onClick = {
                            open(Intent(HealthConnectClient.ACTION_HEALTH_CONNECT_SETTINGS))
                        }) { Text("Open Health Connect") }
                    }
                }
            }
            HorizontalDivider(Modifier.padding(vertical = 8.dp))
            for (m in machines) {
                val on = m.deviceId in chosen
                // Turning one off never waits for a permission.
                Row(
                    Modifier
                        .fillMaxWidth()
                        .toggleable(
                            value = on,
                            enabled = readable || on,
                            role = Role.Switch,
                            onValueChange = { onChoose(m.deviceId, it) },
                        )
                        .padding(vertical = 12.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Text(m.machine, Modifier.weight(1f), style = MaterialTheme.typography.titleSmall)
                    Switch(checked = on, onCheckedChange = null, enabled = readable || on)
                }
            }
            Text(
                "Turning a computer off stops new readings. What it already has stays there, in " +
                    ".local/share/rime/health/phone, until you delete it.",
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
    }
}
