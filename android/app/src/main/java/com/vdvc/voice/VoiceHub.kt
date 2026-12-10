package com.vdvc.voice

import android.content.Context
import android.content.Intent
import androidx.core.content.ContextCompat
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.update
import org.json.JSONObject

/** App-wide state shared by the phone UI, the foreground service and the Android Auto screen. */
object VoiceHub {
    enum class Status { IDLE, CONNECTING, LISTENING, ERROR }

    data class Line(val role: String, val text: String)

    data class State(
        val status: Status = Status.IDLE,
        val detail: String = "",
        val lastUser: String = "",
        val lastAssistant: String = "",
        val lastTool: String = "",
        val levels: Map<String, Int> = emptyMap(),
        val vehicleOnline: Boolean = false,
        val pendingConfirmation: String? = null,
        val transcript: List<Line> = emptyList(),
    )

    private val _state = MutableStateFlow(State())
    val state: StateFlow<State> = _state

    @Volatile var session: VoiceSession? = null

    private var auth: CognitoAuth? = null
    private var authCfg: AppConfig? = null

    fun update(fn: (State) -> State) = _state.update(fn)

    fun setStatus(status: Status, detail: String = "") = update { it.copy(status = status, detail = detail) }

    fun addLine(role: String, text: String) = update {
        val lines = (it.transcript + Line(role, text)).takeLast(40)
        if (role == "USER") it.copy(lastUser = text, transcript = lines) else it.copy(lastAssistant = text, transcript = lines)
    }

    @Synchronized
    fun auth(ctx: Context): CognitoAuth? {
        val cfg = AppConfig.load(ctx) ?: return null
        if (auth == null || authCfg != cfg) {
            auth = CognitoAuth(cfg, TokenStore(ctx.applicationContext))
            authCfg = cfg
        }
        return auth
    }

    fun start(ctx: Context) {
        val i = Intent(ctx, VoiceService::class.java).setAction(VoiceService.ACTION_START)
        ContextCompat.startForegroundService(ctx, i)
    }

    fun stop(ctx: Context) {
        session?.stop("ended by the driver")
        try {
            ctx.startService(Intent(ctx, VoiceService::class.java).setAction(VoiceService.ACTION_STOP))
        } catch (e: Exception) {
            // service already gone or background start not allowed: the session ends on its own
        }
    }

    fun sendText(text: String): Boolean {
        val s = session ?: return false
        return s.send(JSONObject().put("type", "text").put("text", text))
    }

    /** "Bal 5 · Brk 6 · Str 7 · TC 4 · ESP 2" */
    fun levelsShort(levels: Map<String, Int>): String {
        if (levels.isEmpty()) return "no data"
        val names = listOf("balance" to "Bal", "brake_balance" to "Brk", "steering_response" to "Str", "traction_control" to "TC", "esp_stabilization" to "ESP")
        return names.filter { levels.containsKey(it.first) }.joinToString(" · ") { "${it.second} ${levels[it.first]}" }
    }
}
