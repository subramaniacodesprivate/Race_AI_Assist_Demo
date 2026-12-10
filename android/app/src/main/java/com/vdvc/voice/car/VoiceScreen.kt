package com.vdvc.voice.car

import android.Manifest
import android.content.pm.PackageManager
import androidx.car.app.CarContext
import androidx.car.app.CarToast
import androidx.car.app.Screen
import androidx.car.app.model.Action
import androidx.car.app.model.Pane
import androidx.car.app.model.PaneTemplate
import androidx.car.app.model.Row
import androidx.car.app.model.Template
import androidx.core.content.ContextCompat
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.lifecycleScope
import androidx.lifecycle.repeatOnLifecycle
import com.vdvc.voice.VoiceHub
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

/**
 * Car screen: status, what the driver said, what Jarvis answered, current levels; Talk / Stop.
 * Always four rows so state updates count as a refresh of the same template (no step quota).
 */
class VoiceScreen(carContext: CarContext) : Screen(carContext) {
    private var lastShown: VoiceHub.State? = null

    init {
        lifecycleScope.launch {
            repeatOnLifecycle(Lifecycle.State.STARTED) {
                VoiceHub.state.collect { s ->
                    if (s != lastShown) {
                        lastShown = s
                        invalidate()
                        delay(700) // the host throttles template updates anyway
                    }
                }
            }
        }
    }

    override fun onGetTemplate(): Template {
        val s = VoiceHub.state.value
        val active = s.status == VoiceHub.Status.CONNECTING || s.status == VoiceHub.Status.LISTENING
        val statusText = when (s.status) {
            VoiceHub.Status.IDLE -> "Ready" + if (s.detail.isNotEmpty()) " (${s.detail})" else ""
            VoiceHub.Status.CONNECTING -> "Connecting… ${s.detail}"
            VoiceHub.Status.LISTENING -> "Listening – just speak"
            VoiceHub.Status.ERROR -> "Error: ${s.detail}"
        }
        val pane = Pane.Builder()
            .addRow(Row.Builder().setTitle(statusText.take(120)).addText(if (s.vehicleOnline) "Vehicle connected" else "Vehicle offline").build())
            .addRow(Row.Builder().setTitle("You").addText(s.lastUser.ifEmpty { "–" }.take(120)).build())
            .addRow(Row.Builder().setTitle("Jarvis").addText(s.lastAssistant.ifEmpty { "–" }.take(120)).build())
            .addRow(Row.Builder().setTitle("Levels").addText(VoiceHub.levelsShort(s.levels) + (s.pendingConfirmation?.let { " · say 'confirm'" } ?: "")).build())
            .addAction(
                Action.Builder()
                    .setTitle(if (active) "Stop" else "Talk")
                    .setOnClickListener { if (active) VoiceHub.stop(carContext) else start() }
                    .build(),
            )
            .build()
        return PaneTemplate.Builder(pane).setTitle("VDVC Voice").setHeaderAction(Action.APP_ICON).build()
    }

    private fun start() {
        if (ContextCompat.checkSelfPermission(carContext, Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
            carContext.requestPermissions(listOf(Manifest.permission.RECORD_AUDIO)) { granted, _ ->
                if (granted.contains(Manifest.permission.RECORD_AUDIO)) VoiceHub.start(carContext)
                else CarToast.makeText(carContext, "Microphone permission needed (allow it on the phone)", CarToast.LENGTH_LONG).show()
            }
            return
        }
        try {
            VoiceHub.start(carContext)
        } catch (e: Exception) {
            CarToast.makeText(carContext, "Open VDVC Voice on the phone once, then try again", CarToast.LENGTH_LONG).show()
        }
    }
}
