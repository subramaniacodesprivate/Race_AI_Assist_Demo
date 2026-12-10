package com.vdvc.voice

import android.util.Base64
import kotlinx.coroutines.channels.Channel
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import org.json.JSONArray
import org.json.JSONObject

data class IceServerInfo(val uris: List<String>, val username: String?, val password: String?)

/** KVS WebRTC signaling as a VIEWER: endpoints, TURN servers and the presigned WebSocket. */
class KvsSignaling(private val region: String, private val channelArn: String, private val clientId: String) {

    data class Endpoints(val wss: String, val https: String)

    sealed class Event {
        object Open : Event()
        data class Answer(val sdp: String) : Event()
        data class Candidate(val candidate: String, val sdpMid: String?, val sdpMLineIndex: Int) : Event()
        data class Error(val message: String) : Event()
        object Closed : Event()
    }

    val events = Channel<Event>(Channel.UNLIMITED)
    private var socket: WebSocket? = null

    suspend fun endpoints(creds: AwsCredentials): Endpoints {
        val url = "https://kinesisvideo.$region.amazonaws.com/getSignalingChannelEndpoint"
        val body = JSONObject()
            .put("ChannelARN", channelArn)
            .put("SingleMasterChannelEndpointConfiguration", JSONObject().put("Protocols", JSONArray(listOf("WSS", "HTTPS"))).put("Role", "VIEWER"))
            .toString()
        val r = Http.postJson(url, body, SigV4.signPost(url, body, creds, region, "kinesisvideo"))
        val list = r.getJSONArray("ResourceEndpointList")
        var wss = ""
        var https = ""
        for (i in 0 until list.length()) {
            val e = list.getJSONObject(i)
            when (e.getString("Protocol")) {
                "WSS" -> wss = e.getString("ResourceEndpoint")
                "HTTPS" -> https = e.getString("ResourceEndpoint")
            }
        }
        require(wss.isNotEmpty() && https.isNotEmpty()) { "KVS returned no signaling endpoints" }
        return Endpoints(wss, https)
    }

    suspend fun iceServers(ep: Endpoints, creds: AwsCredentials): List<IceServerInfo> {
        val url = ep.https.trimEnd('/') + "/v1/get-ice-server-config"
        val body = JSONObject().put("ChannelARN", channelArn).put("ClientId", clientId).put("Service", "TURN").toString()
        val r = Http.postJson(url, body, SigV4.signPost(url, body, creds, region, "kinesisvideo"))
        val out = mutableListOf(IceServerInfo(listOf("stun:stun.kinesisvideo.$region.amazonaws.com:443"), null, null))
        val list = r.optJSONArray("IceServerList") ?: JSONArray()
        for (i in 0 until list.length()) {
            val s = list.getJSONObject(i)
            val uris = s.getJSONArray("Uris")
            out += IceServerInfo((0 until uris.length()).map { uris.getString(it) }, s.optString("Username"), s.optString("Password"))
        }
        return out
    }

    fun connect(ep: Endpoints, creds: AwsCredentials) {
        val url = SigV4.presignWss(ep.wss, mapOf("X-Amz-ChannelARN" to channelArn, "X-Amz-ClientId" to clientId), creds, region)
        // OkHttp speaks ws/wss but its Request builder expects http(s) URLs
        val req = Request.Builder().url(url.replaceFirst("wss://", "https://")).build()
        socket = Http.client.newWebSocket(req, object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                events.trySend(Event.Open)
            }

            override fun onMessage(webSocket: WebSocket, text: String) {
                if (text.isBlank()) return
                try {
                    val m = JSONObject(text)
                    val type = m.optString("messageType")
                    val payload = m.optString("messagePayload")
                    val p = if (payload.isNotEmpty()) JSONObject(String(Base64.decode(payload, Base64.DEFAULT), Charsets.UTF_8)) else JSONObject()
                    when (type) {
                        "SDP_ANSWER" -> events.trySend(Event.Answer(p.getString("sdp")))
                        "ICE_CANDIDATE" -> events.trySend(Event.Candidate(p.getString("candidate"), p.optString("sdpMid").ifEmpty { null }, p.optInt("sdpMLineIndex", 0)))
                        "STATUS_RESPONSE" -> events.trySend(Event.Error(m.optJSONObject("statusResponse")?.toString() ?: text))
                    }
                } catch (e: Exception) {
                    // ignore malformed messages
                }
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                events.trySend(Event.Error("signaling: ${t.message ?: t.javaClass.simpleName}${response?.let { " (HTTP ${it.code})" } ?: ""}"))
                events.trySend(Event.Closed)
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                events.trySend(Event.Closed)
            }
        })
    }

    private fun send(action: String, payload: JSONObject) {
        val b64 = Base64.encodeToString(payload.toString().toByteArray(Charsets.UTF_8), Base64.NO_WRAP)
        socket?.send(JSONObject().put("action", action).put("messagePayload", b64).toString())
    }

    fun sendOffer(sdp: String) = send("SDP_OFFER", JSONObject().put("type", "offer").put("sdp", sdp))

    fun sendCandidate(candidate: String, sdpMid: String?, sdpMLineIndex: Int) =
        send("ICE_CANDIDATE", JSONObject().put("candidate", candidate).put("sdpMid", sdpMid ?: "0").put("sdpMLineIndex", sdpMLineIndex))

    fun close() {
        socket?.close(1000, "bye")
        socket = null
    }
}
