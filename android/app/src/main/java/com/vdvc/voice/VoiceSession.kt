package com.vdvc.voice

import android.content.Context
import android.media.AudioDeviceInfo
import android.media.AudioManager
import android.os.Build
import android.util.Log
import java.nio.ByteBuffer
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.withTimeout
import kotlinx.coroutines.withTimeoutOrNull
import org.json.JSONObject
import org.webrtc.AudioSource
import org.webrtc.AudioTrack
import org.webrtc.DataChannel
import org.webrtc.IceCandidate
import org.webrtc.MediaConstraints
import org.webrtc.MediaStream
import org.webrtc.PeerConnection
import org.webrtc.PeerConnectionFactory
import org.webrtc.SdpObserver
import org.webrtc.SessionDescription
import org.webrtc.audio.AudioDeviceModule
import org.webrtc.audio.JavaAudioDeviceModule
import kotlin.coroutines.resume
import kotlin.coroutines.resumeWithException

/**
 * One conversation: KVS WebRTC viewer on the voice channel.
 *   mic (phone or car via Bluetooth HFP) -> Opus -> gateway -> Nova 2 Sonic
 *   assistant voice <- Opus <- gateway, played on the communication device
 *   data channel "vdvc": transcripts, tool results, vehicle state (specs/webrtc/README.md)
 */
class VoiceSession(
    private val ctx: Context,
    private val cfg: AppConfig,
    private val auth: CognitoAuth,
    private val clientId: String,
) {
    private val tag = "VoiceSession"
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
    private val ended = CompletableDeferred<String>()
    private val gathered = CompletableDeferred<Unit>()
    private val dcOpen = CompletableDeferred<Unit>()
    private val signalingOpen = CompletableDeferred<Unit>()

    private var adm: AudioDeviceModule? = null
    private var factory: PeerConnectionFactory? = null
    private var pc: PeerConnection? = null
    private var dc: DataChannel? = null
    private var audioSource: AudioSource? = null
    private var audioTrack: AudioTrack? = null
    private var signaling: KvsSignaling? = null
    @Volatile private var offerSent = false
    private var savedAudioMode = AudioManager.MODE_NORMAL

    companion object {
        @Volatile private var initialized = false

        fun initWebRtc(ctx: Context) {
            if (initialized) return
            synchronized(this) {
                if (!initialized) {
                    PeerConnectionFactory.initialize(PeerConnectionFactory.InitializationOptions.builder(ctx.applicationContext).createInitializationOptions())
                    initialized = true
                }
            }
        }
    }

    /** Runs until the session ends; returns the reason. */
    suspend fun run(): String {
        try {
            VoiceHub.setStatus(VoiceHub.Status.CONNECTING, "signing in")
            val creds = auth.awsCredentials()
            val sig = KvsSignaling(cfg.region, cfg.voiceChannelArn, clientId).also { signaling = it }
            VoiceHub.setStatus(VoiceHub.Status.CONNECTING, "contacting the cloud")
            val ep = sig.endpoints(creds)
            val ice = sig.iceServers(ep, creds)
            setUpAudioRouting()
            createPeer(ice)
            sig.connect(ep, creds)
            scope.launch { signalingLoop(sig) }
            withTimeout(15_000) { signalingOpen.await() }

            val offer = createOffer()
            setLocal(offer)
            withTimeoutOrNull(5_000) { gathered.await() } // include TURN candidates in the offer
            val sdp = pc?.localDescription?.description ?: offer.description
            sig.sendOffer(sdp)
            offerSent = true
            VoiceHub.setStatus(VoiceHub.Status.CONNECTING, "waiting for the voice gateway")
            withTimeoutOrNull(20_000) { dcOpen.await() } ?: return finish("the voice gateway did not answer (is it running? make status)")
            send(JSONObject().put("type", "hello").put("role", "phone").put("app_version", BuildConfig.VERSION_NAME).put("locale", java.util.Locale.getDefault().toLanguageTag()))
            return finish(ended.await())
        } catch (e: Exception) {
            Log.w(tag, "session failed", e)
            return finish(e.message ?: e.javaClass.simpleName, error = true)
        }
    }

    private suspend fun signalingLoop(sig: KvsSignaling) {
        for (ev in sig.events) {
            when (ev) {
                is KvsSignaling.Event.Open -> signalingOpen.complete(Unit)
                is KvsSignaling.Event.Answer -> pc?.setRemoteDescription(LoggingSdp("setRemote"), SessionDescription(SessionDescription.Type.ANSWER, ev.sdp))
                is KvsSignaling.Event.Candidate -> pc?.addIceCandidate(IceCandidate(ev.sdpMid ?: "0", ev.sdpMLineIndex, ev.candidate))
                is KvsSignaling.Event.Error -> {
                    Log.w(tag, ev.message)
                    if (!signalingOpen.isCompleted) signalingOpen.completeExceptionally(IllegalStateException(ev.message))
                }
                is KvsSignaling.Event.Closed -> if (!dcOpen.isCompleted) ended.complete("signaling closed")
            }
        }
    }

    private fun createPeer(ice: List<IceServerInfo>) {
        initWebRtc(ctx)
        val module = JavaAudioDeviceModule.builder(ctx.applicationContext)
            .setUseHardwareAcousticEchoCanceler(true)
            .setUseHardwareNoiseSuppressor(true)
            .createAudioDeviceModule()
        adm = module
        val f = PeerConnectionFactory.builder().setAudioDeviceModule(module).createPeerConnectionFactory()
        factory = f
        val servers = ice.map { s ->
            val b = PeerConnection.IceServer.builder(s.uris)
            if (!s.username.isNullOrEmpty()) b.setUsername(s.username)
            if (!s.password.isNullOrEmpty()) b.setPassword(s.password)
            b.createIceServer()
        }
        val rtc = PeerConnection.RTCConfiguration(servers).apply {
            sdpSemantics = PeerConnection.SdpSemantics.UNIFIED_PLAN
            continualGatheringPolicy = PeerConnection.ContinualGatheringPolicy.GATHER_ONCE
        }
        val peer = f.createPeerConnection(rtc, observer) ?: throw IllegalStateException("could not create the WebRTC peer connection")
        pc = peer
        val constraints = MediaConstraints().apply {
            mandatory.add(MediaConstraints.KeyValuePair("googEchoCancellation", "true"))
            mandatory.add(MediaConstraints.KeyValuePair("googNoiseSuppression", "true"))
            mandatory.add(MediaConstraints.KeyValuePair("googAutoGainControl", "true"))
        }
        val src = f.createAudioSource(constraints)
        audioSource = src
        val track = f.createAudioTrack("mic0", src)
        audioTrack = track
        peer.addTrack(track, listOf("vdvc"))
        val channel = peer.createDataChannel("vdvc", DataChannel.Init().apply { ordered = true })
        dc = channel
        channel.registerObserver(object : DataChannel.Observer {
            override fun onBufferedAmountChange(previousAmount: Long) {}
            override fun onStateChange() {
                when (channel.state()) {
                    DataChannel.State.OPEN -> dcOpen.complete(Unit)
                    DataChannel.State.CLOSED -> ended.complete("connection closed")
                    else -> {}
                }
            }
            override fun onMessage(buffer: DataChannel.Buffer) {
                val bytes = ByteArray(buffer.data.remaining())
                buffer.data.get(bytes)
                handleMessage(String(bytes, Charsets.UTF_8))
            }
        })
    }

    private val observer = object : PeerConnection.Observer {
        override fun onSignalingChange(newState: PeerConnection.SignalingState) {}
        override fun onIceConnectionChange(newState: PeerConnection.IceConnectionState) {
            Log.i(tag, "ICE $newState")
            if (newState == PeerConnection.IceConnectionState.FAILED) ended.complete("network path to the gateway failed")
            if (newState == PeerConnection.IceConnectionState.CLOSED) ended.complete("connection closed")
        }
        override fun onIceConnectionReceivingChange(receiving: Boolean) {}
        override fun onIceGatheringChange(newState: PeerConnection.IceGatheringState) {
            if (newState == PeerConnection.IceGatheringState.COMPLETE) gathered.complete(Unit)
        }
        override fun onIceCandidate(candidate: IceCandidate) {
            if (offerSent) signaling?.sendCandidate(candidate.sdp, candidate.sdpMid, candidate.sdpMLineIndex)
        }
        override fun onIceCandidatesRemoved(candidates: Array<out IceCandidate>) {}
        override fun onAddStream(stream: MediaStream) {}
        override fun onRemoveStream(stream: MediaStream) {}
        override fun onDataChannel(dataChannel: DataChannel) {}
        override fun onRenegotiationNeeded() {}
    }

    private fun handleMessage(text: String) {
        val m = try { JSONObject(text) } catch (e: Exception) { return }
        when (m.optString("type")) {
            "session" -> {
                val st = m.optString("status")
                val detail = m.optString("detail")
                when (st) {
                    "ready", "listening" -> VoiceHub.setStatus(VoiceHub.Status.LISTENING, "listening")
                    "connecting" -> VoiceHub.setStatus(VoiceHub.Status.CONNECTING, detail)
                    "ended" -> ended.complete(detail.ifEmpty { "session ended" })
                    "error" -> { VoiceHub.setStatus(VoiceHub.Status.ERROR, detail); ended.complete(detail) }
                }
            }
            "transcript" -> VoiceHub.addLine(m.optString("role"), m.optString("text"))
            "tool" -> {
                val r = m.optJSONObject("result") ?: JSONObject()
                val line = "${m.optString("name")}: ${r.optString("status")} (${m.optInt("latency_ms")} ms) ${r.optString("message").ifEmpty { r.optString("advice") }}".trim()
                VoiceHub.update { s ->
                    val levels = r.optJSONObject("levels")?.let { toLevels(it) }?.takeIf { it.isNotEmpty() } ?: s.levels
                    s.copy(lastTool = line, levels = levels)
                }
            }
            "state" -> {
                val st = m.optJSONObject("state") ?: JSONObject()
                VoiceHub.update { s ->
                    s.copy(
                        levels = st.optJSONObject("levels")?.let { toLevels(it) } ?: s.levels,
                        vehicleOnline = m.optBoolean("vehicle_online", false),
                        pendingConfirmation = st.optString("pending_confirmation").takeIf { it.isNotEmpty() && it != "null" },
                    )
                }
            }
        }
    }

    private fun toLevels(o: JSONObject): Map<String, Int> = o.keys().asSequence().associateWith { o.optInt(it) }

    fun send(obj: JSONObject): Boolean {
        val channel = dc ?: return false
        if (channel.state() != DataChannel.State.OPEN) return false
        return channel.send(DataChannel.Buffer(ByteBuffer.wrap(obj.toString().toByteArray(Charsets.UTF_8)), false))
    }

    fun stop(reason: String) {
        send(JSONObject().put("type", "end"))
        ended.complete(reason)
    }

    private fun finish(reason: String, error: Boolean = false): String {
        try { dc?.unregisterObserver(); dc?.close() } catch (_: Exception) {}
        try { pc?.close() } catch (_: Exception) {}
        try { pc?.dispose() } catch (_: Exception) {}
        try { audioTrack?.dispose() } catch (_: Exception) {}
        try { audioSource?.dispose() } catch (_: Exception) {}
        try { factory?.dispose() } catch (_: Exception) {}
        try { adm?.release() } catch (_: Exception) {}
        dc = null; pc = null; audioTrack = null; audioSource = null; factory = null; adm = null
        signaling?.close()
        restoreAudioRouting()
        scope.cancel()
        if (error) VoiceHub.setStatus(VoiceHub.Status.ERROR, reason) else VoiceHub.setStatus(VoiceHub.Status.IDLE, reason)
        return reason
    }

    // ---------------- SDP helpers
    private suspend fun createOffer(): SessionDescription = suspendCancellableCoroutine { cont ->
        val c = MediaConstraints().apply { mandatory.add(MediaConstraints.KeyValuePair("OfferToReceiveAudio", "true")) }
        pc!!.createOffer(object : SdpObserver {
            override fun onCreateSuccess(sdp: SessionDescription) { cont.resume(sdp) }
            override fun onSetSuccess() {}
            override fun onCreateFailure(error: String?) { cont.resumeWithException(IllegalStateException("createOffer: $error")) }
            override fun onSetFailure(error: String?) {}
        }, c)
    }

    private suspend fun setLocal(sdp: SessionDescription): Unit = suspendCancellableCoroutine { cont ->
        pc!!.setLocalDescription(object : SdpObserver {
            override fun onCreateSuccess(p0: SessionDescription?) {}
            override fun onSetSuccess() { cont.resume(Unit) }
            override fun onCreateFailure(error: String?) {}
            override fun onSetFailure(error: String?) { cont.resumeWithException(IllegalStateException("setLocalDescription: $error")) }
        }, sdp)
    }

    private inner class LoggingSdp(val what: String) : SdpObserver {
        override fun onCreateSuccess(p0: SessionDescription?) {}
        override fun onSetSuccess() { Log.i(tag, "$what ok") }
        override fun onCreateFailure(error: String?) { Log.w(tag, "$what: $error") }
        override fun onSetFailure(error: String?) {
            Log.w(tag, "$what: $error")
            ended.complete("WebRTC negotiation failed: $error")
        }
    }

    // ---------------- audio routing: car (Bluetooth HFP) > headset > loudspeaker
    private fun setUpAudioRouting() {
        val am = ctx.getSystemService(Context.AUDIO_SERVICE) as AudioManager
        savedAudioMode = am.mode
        am.mode = AudioManager.MODE_IN_COMMUNICATION
        if (Build.VERSION.SDK_INT >= 31) {
            val devices = am.availableCommunicationDevices
            val pick = devices.firstOrNull { it.type == AudioDeviceInfo.TYPE_BLUETOOTH_SCO }
                ?: devices.firstOrNull { it.type == AudioDeviceInfo.TYPE_WIRED_HEADSET || it.type == AudioDeviceInfo.TYPE_USB_HEADSET }
                ?: devices.firstOrNull { it.type == AudioDeviceInfo.TYPE_BUILTIN_SPEAKER }
            if (pick != null) am.setCommunicationDevice(pick)
        } else {
            @Suppress("DEPRECATION")
            am.isSpeakerphoneOn = true
        }
    }

    private fun restoreAudioRouting() {
        val am = ctx.getSystemService(Context.AUDIO_SERVICE) as AudioManager
        if (Build.VERSION.SDK_INT >= 31) am.clearCommunicationDevice() else {
            @Suppress("DEPRECATION")
            am.isSpeakerphoneOn = false
        }
        am.mode = savedAudioMode
    }
}
