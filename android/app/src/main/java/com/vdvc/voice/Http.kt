package com.vdvc.voice

import java.io.IOException
import java.util.concurrent.TimeUnit
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONObject

class AwsError(val type: String, message: String) : IOException(message)

object Http {
    val client: OkHttpClient = OkHttpClient.Builder()
        .connectTimeout(10, TimeUnit.SECONDS)
        .readTimeout(20, TimeUnit.SECONDS)
        .pingInterval(20, TimeUnit.SECONDS)
        .build()

    /**
     * Request body with EXACTLY the given Content-Type. OkHttp's String.toRequestBody() appends
     * "; charset=utf-8", which breaks SigV4 because content-type is a signed header.
     */
    fun body(text: String, contentType: String): RequestBody = text.toByteArray(Charsets.UTF_8).toRequestBody(contentType.toMediaType())

    /** POST a JSON body; returns the parsed JSON response or throws AwsError with the AWS error type. */
    suspend fun postJson(url: String, body: String, headers: Map<String, String>): JSONObject = withContext(Dispatchers.IO) {
        val contentType = headers["Content-Type"] ?: "application/json"
        val req = Request.Builder().url(url).post(body(body, contentType))
        headers.forEach { (k, v) -> if (k != "Content-Type") req.header(k, v) }
        client.newCall(req.build()).execute().use { resp ->
            val text = resp.body?.string().orEmpty()
            val json = try { JSONObject(text.ifEmpty { "{}" }) } catch (e: Exception) { JSONObject() }
            if (!resp.isSuccessful) {
                val type = (json.optString("__type").ifEmpty { json.optString("code") }).substringAfterLast('#').ifEmpty { "HTTP ${resp.code}" }
                val msg = json.optString("message").ifEmpty { json.optString("Message") }.ifEmpty { text.take(200) }
                throw AwsError(type, "$type: $msg")
            }
            json
        }
    }

    /** AWS JSON 1.1 protocol call (Cognito): unsigned, the target header selects the operation. */
    suspend fun awsJson(url: String, target: String, body: JSONObject): JSONObject =
        postJson(url, body.toString(), mapOf("Content-Type" to "application/x-amz-json-1.1", "X-Amz-Target" to target))
}
