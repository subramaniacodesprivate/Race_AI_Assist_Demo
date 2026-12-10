package com.vdvc.voice

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import androidx.core.app.NotificationCompat
import androidx.core.app.ServiceCompat
import androidx.lifecycle.LifecycleService
import androidx.lifecycle.lifecycleScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.launch

/** Foreground service (type microphone) that owns the voice session while it runs. */
class VoiceService : LifecycleService() {
    companion object {
        const val ACTION_START = "com.vdvc.voice.START"
        const val ACTION_STOP = "com.vdvc.voice.STOP"
        private const val CHANNEL = "voice"
        private const val NOTIF_ID = 1
    }

    private var job: Job? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        super.onStartCommand(intent, flags, startId)
        when (intent?.action) {
            ACTION_STOP -> {
                VoiceHub.session?.stop("ended by the driver")
                stopSelfSafely()
            }
            else -> startSession()
        }
        return START_NOT_STICKY
    }

    private fun startSession() {
        val type = if (Build.VERSION.SDK_INT >= 30) ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE else 0
        try {
            ServiceCompat.startForeground(this, NOTIF_ID, notification("Connecting…"), type)
        } catch (e: Exception) {
            VoiceHub.setStatus(VoiceHub.Status.ERROR, "cannot use the microphone in the background: open VDVC Voice on the phone once (${e.javaClass.simpleName})")
            stopSelf()
            return
        }
        if (job?.isActive == true) return
        val cfg = AppConfig.load(this)
        val auth = VoiceHub.auth(this)
        if (cfg == null || auth == null || !auth.signedIn) {
            VoiceHub.setStatus(VoiceHub.Status.ERROR, "set up and sign in on the phone first")
            stopSelfSafely()
            return
        }
        job = lifecycleScope.launch {
            val session = VoiceSession(applicationContext, cfg, auth, AppConfig.clientId(applicationContext))
            VoiceHub.session = session
            updateNotification("Listening – say e.g. \"set traction control to six\"")
            session.run()
            VoiceHub.session = null
            stopSelfSafely()
        }
    }

    private fun stopSelfSafely() {
        ServiceCompat.stopForeground(this, ServiceCompat.STOP_FOREGROUND_REMOVE)
        stopSelf()
    }

    private fun notification(text: String): Notification {
        val nm = getSystemService(NotificationManager::class.java)
        if (Build.VERSION.SDK_INT >= 26 && nm.getNotificationChannel(CHANNEL) == null) {
            nm.createNotificationChannel(NotificationChannel(CHANNEL, getString(R.string.channel_name), NotificationManager.IMPORTANCE_LOW))
        }
        val open = PendingIntent.getActivity(this, 0, Intent(this, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE)
        val stop = PendingIntent.getService(this, 1, Intent(this, VoiceService::class.java).setAction(ACTION_STOP), PendingIntent.FLAG_IMMUTABLE)
        return NotificationCompat.Builder(this, CHANNEL)
            .setSmallIcon(R.drawable.ic_mic)
            .setContentTitle(getString(R.string.app_name))
            .setContentText(text)
            .setOngoing(true)
            .setContentIntent(open)
            .addAction(0, "Stop", stop)
            .build()
    }

    private fun updateNotification(text: String) {
        getSystemService(NotificationManager::class.java).notify(NOTIF_ID, notification(text))
    }
}
