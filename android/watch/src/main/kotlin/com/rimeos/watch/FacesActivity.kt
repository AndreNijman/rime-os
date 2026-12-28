package com.rimeos.watch

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.result.contract.ActivityResultContracts.RequestPermission
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.style.TextAlign
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.wear.compose.foundation.lazy.TransformingLazyColumn
import androidx.wear.compose.foundation.lazy.items
import androidx.wear.compose.foundation.lazy.rememberTransformingLazyColumnState
import androidx.wear.compose.material3.AppScaffold
import androidx.wear.compose.material3.ListHeader
import androidx.wear.compose.material3.RadioButton
import androidx.wear.compose.material3.ScreenScaffold
import androidx.wear.compose.material3.Text

/** Rime's watch faces. */
class FacesActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        Link.start(this)
        setContent { Look { AppScaffold { Choose() } } }
    }

    override fun onResume() {
        super.onResume()
        Faces.look(applicationContext)
    }
}

@Composable
private fun Choose() {
    val c = LocalContext.current.applicationContext
    val state by Faces.state.collectAsStateWithLifecycle()
    var wanted by rememberSaveable { mutableStateOf<String?>(null) }
    val ask = rememberLauncherForActivityResult(RequestPermission()) { wanted?.let { Faces.choose(c, it) } }
    val s = state ?: return
    val list = rememberTransformingLazyColumnState()
    ScreenScaffold(list) { padding ->
        TransformingLazyColumn(Modifier.fillMaxSize(), list, contentPadding = padding) {
            item { ListHeader { Text(stringResource(R.string.faces)) } }
            val name = s.list.firstOrNull { it.id == s.current }?.name
            if (s.failed || (name != null && !s.shown)) item {
                Text(
                    if (s.failed) stringResource(R.string.face_failed) else stringResource(R.string.face_pick, name.orEmpty()),
                    Modifier.fillMaxWidth(), textAlign = TextAlign.Center,
                )
            }
            items(s.list, { it.id }) { f ->
                RadioButton(selected = f.id == s.current, onSelect = {
                    wanted = f.id
                    if (Faces.allowed(c)) Faces.choose(c, f.id) else ask.launch(Faces.PERMISSION)
                }, Modifier.fillMaxWidth()) { Text(f.name) }
            }
        }
    }
}
