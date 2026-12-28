package com.rimeos.watch

import android.content.Intent
import android.content.pm.PackageManager
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.result.contract.ActivityResultContracts.RequestMultiplePermissions
import androidx.activity.result.contract.ActivityResultContracts.RequestPermission
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.wear.compose.foundation.lazy.TransformingLazyColumn
import androidx.wear.compose.foundation.lazy.rememberTransformingLazyColumnState
import androidx.wear.compose.material3.AppScaffold
import androidx.wear.compose.material3.Button
import androidx.wear.compose.material3.ColorScheme
import androidx.wear.compose.material3.FilledTonalButton
import androidx.wear.compose.material3.ListHeader
import androidx.wear.compose.material3.MaterialTheme
import androidx.wear.compose.material3.ScreenScaffold
import androidx.wear.compose.material3.SwitchButton
import androidx.wear.compose.material3.Text

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        Link.start(this)
        if (Link.phone != null && Link.permitted(this)) LinkService.run(this)
        setContent {
            Look {
                AppScaffold {
                    val ringing by Alarm.on.collectAsStateWithLifecycle()
                    val due by Clocks.ringing.collectAsStateWithLifecycle()
                    if (ringing) Found() else if (due.isNotEmpty()) Ringing(due) else Home()
                }
            }
        }
    }
}

@Composable
fun Look(content: @Composable () -> Unit) {
    // Black behind everything: on this panel a black pixel is off.
    MaterialTheme(colorScheme = ColorScheme(primary = Color(0xFF91C2DC), onPrimary = Color(0xFF0B1E28), background = Color.Black), content = content)
}

@Composable
private fun Found() {
    val c = LocalContext.current
    Column(Modifier.fillMaxSize(), Arrangement.Center, Alignment.CenterHorizontally) {
        Text(stringResource(R.string.found_title), textAlign = TextAlign.Center)
        Button(onClick = { Alarm.silence(c) }) { Text(stringResource(R.string.stop)) }
    }
}

@Composable
private fun Ringing(due: List<Item>) {
    val c = LocalContext.current
    Column(Modifier.fillMaxSize().padding(horizontal = 24.dp), Arrangement.spacedBy(8.dp, Alignment.CenterVertically), Alignment.CenterHorizontally) {
        Text(due.joinToString("\n") { Words.title(c, it) }, textAlign = TextAlign.Center, style = MaterialTheme.typography.titleMedium)
        Button(onClick = Clocks::stop, Modifier.fillMaxWidth()) { Text(stringResource(R.string.stop)) }
        FilledTonalButton(onClick = Clocks::snooze, Modifier.fillMaxWidth()) { Text(stringResource(R.string.snooze)) }
    }
}

@Composable
private fun Home() {
    val c = LocalContext.current
    val phone by Link.state.collectAsStateWithLifecycle()
    val paired by Link.paired.collectAsStateWithLifecycle()
    val pairing by Link.pairing.collectAsStateWithLifecycle()
    val finding by Link.finding.collectAsStateWithLifecycle()
    val faces by Faces.state.collectAsStateWithLifecycle()
    var health by remember { mutableStateOf(Health.wanted(c)) }
    val ask = rememberLauncherForActivityResult(RequestMultiplePermissions()) {
        if (Link.permitted(c)) LinkService.run(c, LinkService.PAIR)
    }
    val askBackground = rememberLauncherForActivityResult(RequestPermission()) { Health.want(c, true) }
    val askHealth = rememberLauncherForActivityResult(RequestMultiplePermissions()) { given ->
        health = given[Health.permissions[0]] == true
        if (health) askBackground.launch(Health.background)
    }
    val list = rememberTransformingLazyColumnState()
    ScreenScaffold(list) { padding ->
        TransformingLazyColumn(Modifier.fillMaxSize(), list, contentPadding = padding) {
            item {
                ListHeader { Text(if (paired) phone.name.ifEmpty { stringResource(R.string.your_phone) } else stringResource(R.string.app_name)) }
            }
            item {
                Text(
                    when {
                        pairing -> stringResource(R.string.pairing)
                        !paired -> stringResource(R.string.not_paired)
                        !phone.connected -> stringResource(R.string.away)
                        else -> phone.battery?.let { stringResource(if (phone.charging) R.string.charging else R.string.battery, it) }
                            ?: stringResource(R.string.connected)
                    },
                    Modifier.fillMaxWidth(), textAlign = TextAlign.Center,
                )
            }
            if (!paired && !pairing) item {
                Button(onClick = { if (Link.permitted(c)) LinkService.run(c, LinkService.PAIR) else ask.launch(Link.needed) }, Modifier.fillMaxWidth()) {
                    Text(stringResource(R.string.pair))
                }
            }
            item {
                FilledTonalButton(onClick = { c.startActivity(Intent(c, ClockActivity::class.java)) }, Modifier.fillMaxWidth()) {
                    Text(stringResource(R.string.clock))
                }
            }
            if (faces != null) item {
                FilledTonalButton(onClick = { c.startActivity(Intent(c, FacesActivity::class.java)) }, Modifier.fillMaxWidth()) {
                    Text(stringResource(R.string.faces))
                }
            }
            if (paired) {
                item {
                    Button(onClick = { Link.find(!finding) }, Modifier.fillMaxWidth()) {
                        Text(stringResource(if (finding) R.string.stop_ringing else R.string.find_phone))
                    }
                }
                item {
                    SwitchButton(checked = health, onCheckedChange = { on ->
                        if (!on) {
                            health = false
                            Health.want(c, false)
                        } else if (Health.permissions.all { c.checkSelfPermission(it) == PackageManager.PERMISSION_GRANTED }) {
                            health = true
                            Health.want(c, true)
                        } else {
                            askHealth.launch(Health.permissions)
                        }
                    }, Modifier.fillMaxWidth(), secondaryLabel = { Text(stringResource(R.string.health_why)) }) {
                        Text(stringResource(R.string.health))
                    }
                }
                item {
                    FilledTonalButton(onClick = { LinkService.run(c, LinkService.FORGET) }, Modifier.fillMaxWidth()) {
                        Text(stringResource(R.string.forget))
                    }
                }
            }
        }
    }
}
