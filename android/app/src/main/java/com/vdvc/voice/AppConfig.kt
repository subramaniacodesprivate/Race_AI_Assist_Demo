package com.vdvc.voice

import android.content.Context
import org.json.JSONObject

/** Deployment configuration, pasted from `make app-config` (ids and an ARN, nothing secret). */
data class AppConfig(
    val region: String,
    val userPoolId: String,
    val clientId: String,
    val identityPoolId: String,
    val voiceChannelArn: String,
) {
    companion object {
        private const val PREFS = "vdvc_config"
        private const val KEY = "config_json"
        private val ID = Regex("^[A-Za-z0-9:_./-]{1,256}$")

        /** Parses and validates the JSON printed by `make app-config`. Throws IllegalArgumentException. */
        fun parse(text: String): AppConfig {
            val start = text.indexOf('{')
            val end = text.lastIndexOf('}')
            require(start >= 0 && end > start) { "No JSON object found" }
            val o = JSONObject(text.substring(start, end + 1))
            fun f(k: String): String {
                val v = o.optString(k, "").trim()
                require(v.isNotEmpty() && ID.matches(v)) { "Field \"$k\" is missing or invalid" }
                return v
            }
            val cfg = AppConfig(f("region"), f("userPoolId"), f("clientId"), f("identityPoolId"), f("voiceChannelArn"))
            require(cfg.voiceChannelArn.startsWith("arn:aws:kinesisvideo:${cfg.region}:")) { "voiceChannelArn does not match the region" }
            require(cfg.userPoolId.startsWith("${cfg.region}_")) { "userPoolId does not match the region" }
            return cfg
        }

        fun load(ctx: Context): AppConfig? {
            val raw = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getString(KEY, null) ?: return null
            return try { parse(raw) } catch (e: Exception) { null }
        }

        fun save(ctx: Context, cfg: AppConfig) {
            val o = JSONObject()
                .put("region", cfg.region).put("userPoolId", cfg.userPoolId).put("clientId", cfg.clientId)
                .put("identityPoolId", cfg.identityPoolId).put("voiceChannelArn", cfg.voiceChannelArn)
            ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit().putString(KEY, o.toString()).apply()
        }

        /** Stable KVS viewer client id for this installation, e.g. "phone-3f9a1c2e". */
        fun clientId(ctx: Context): String {
            val p = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
            p.getString("client_id", null)?.let { return it }
            val id = "phone-" + java.util.UUID.randomUUID().toString().replace("-", "").take(8)
            p.edit().putString("client_id", id).apply()
            return id
        }
    }
}
