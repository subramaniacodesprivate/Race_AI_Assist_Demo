package com.vdvc.voice

import java.security.MessageDigest
import java.time.ZoneOffset
import java.time.ZonedDateTime
import java.time.format.DateTimeFormatter
import java.util.Locale
import javax.crypto.Mac
import javax.crypto.spec.SecretKeySpec

/** Temporary AWS credentials from the Cognito identity pool. */
data class AwsCredentials(
    val accessKeyId: String,
    val secretKey: String,
    val sessionToken: String?,
    val expirationEpochS: Long = 0,
)

/**
 * AWS Signature Version 4, just enough for Kinesis Video Streams:
 *  - presigned WSS URL for the signaling channel (same algorithm as the KVS JavaScript SDK and
 *    shared/kvs_signaling.py; test vector in SigV4Test)
 *  - header signing for the JSON control-plane calls (GetSignalingChannelEndpoint, GetIceServerConfig)
 */
object SigV4 {
    private const val ALGORITHM = "AWS4-HMAC-SHA256"
    private val AMZ_DATE: DateTimeFormatter = DateTimeFormatter.ofPattern("yyyyMMdd'T'HHmmss'Z'", Locale.ROOT)
    private val DATE: DateTimeFormatter = DateTimeFormatter.ofPattern("yyyyMMdd", Locale.ROOT)

    fun uriEncode(value: String, encodeSlash: Boolean = true): String {
        val sb = StringBuilder()
        for (b in value.toByteArray(Charsets.UTF_8)) {
            val c = b.toInt() and 0xff
            val ch = c.toChar()
            if (ch in 'A'..'Z' || ch in 'a'..'z' || ch in '0'..'9' || ch == '-' || ch == '_' || ch == '.' || ch == '~' || (ch == '/' && !encodeSlash)) {
                sb.append(ch)
            } else {
                sb.append('%').append(String.format(Locale.ROOT, "%02X", c))
            }
        }
        return sb.toString()
    }

    private fun queryString(params: Map<String, String>): String =
        params.toSortedMap().entries.joinToString("&") { "${uriEncode(it.key)}=${uriEncode(it.value)}" }

    fun sha256Hex(data: ByteArray): String = MessageDigest.getInstance("SHA-256").digest(data).toHex()

    private fun hmac(key: ByteArray, msg: String): ByteArray {
        val mac = Mac.getInstance("HmacSHA256")
        mac.init(SecretKeySpec(key, "HmacSHA256"))
        return mac.doFinal(msg.toByteArray(Charsets.UTF_8))
    }

    private fun signingKey(secret: String, date: String, region: String, service: String): ByteArray {
        var k = hmac(("AWS4$secret").toByteArray(Charsets.UTF_8), date)
        k = hmac(k, region)
        k = hmac(k, service)
        return hmac(k, "aws4_request")
    }

    private fun ByteArray.toHex(): String = joinToString("") { String.format(Locale.ROOT, "%02x", it.toInt() and 0xff) }

    /** wss://host/?X-Amz-...&X-Amz-Signature=... for the KVS signaling WebSocket. */
    fun presignWss(
        endpoint: String,
        query: Map<String, String>,
        creds: AwsCredentials,
        region: String,
        now: ZonedDateTime = ZonedDateTime.now(ZoneOffset.UTC),
        expiresS: Int = 299,
        service: String = "kinesisvideo",
    ): String {
        require(endpoint.startsWith("wss://") && !endpoint.contains('?')) { "endpoint must be wss:// without query" }
        val utc = now.withZoneSameInstant(ZoneOffset.UTC)
        val amzDate = utc.format(AMZ_DATE)
        val date = utc.format(DATE)
        val rest = endpoint.removePrefix("wss://")
        val slash = rest.indexOf('/')
        val host = if (slash < 0) rest else rest.substring(0, slash)
        val path = if (slash < 0) "/" else rest.substring(slash)
        val scope = "$date/$region/$service/aws4_request"
        val params = LinkedHashMap(query)
        params["X-Amz-Algorithm"] = ALGORITHM
        params["X-Amz-Credential"] = "${creds.accessKeyId}/$scope"
        params["X-Amz-Date"] = amzDate
        params["X-Amz-Expires"] = expiresS.toString()
        params["X-Amz-SignedHeaders"] = "host"
        creds.sessionToken?.let { params["X-Amz-Security-Token"] = it }
        val canonicalQuery = queryString(params)
        val canonicalRequest = listOf("GET", path, canonicalQuery, "host:$host\n", "host", sha256Hex(ByteArray(0))).joinToString("\n")
        val stringToSign = listOf(ALGORITHM, amzDate, scope, sha256Hex(canonicalRequest.toByteArray(Charsets.UTF_8))).joinToString("\n")
        val signature = hmac(signingKey(creds.secretKey, date, region, service), stringToSign).toHex()
        params["X-Amz-Signature"] = signature
        return "wss://$host$path?${queryString(params)}"
    }

    /**
     * Signs a POST with a JSON body. Returns the headers to send (Host is set by OkHttp from the URL
     * and must equal the signed value).
     */
    fun signPost(
        url: String,
        body: String,
        creds: AwsCredentials,
        region: String,
        service: String,
        now: ZonedDateTime = ZonedDateTime.now(ZoneOffset.UTC),
        contentType: String = "application/json",
    ): Map<String, String> {
        val utc = now.withZoneSameInstant(ZoneOffset.UTC)
        val amzDate = utc.format(AMZ_DATE)
        val date = utc.format(DATE)
        val noScheme = url.substringAfter("://")
        val host = noScheme.substringBefore('/')
        val path = "/" + noScheme.substringAfter('/', "")
        val headers = sortedMapOf(
            "content-type" to contentType,
            "host" to host,
            "x-amz-date" to amzDate,
        )
        creds.sessionToken?.let { headers["x-amz-security-token"] = it }
        val signedHeaders = headers.keys.joinToString(";")
        val canonicalHeaders = headers.entries.joinToString("") { "${it.key}:${it.value.trim()}\n" }
        val canonicalRequest = listOf("POST", uriEncode(path, encodeSlash = false), "", canonicalHeaders, signedHeaders, sha256Hex(body.toByteArray(Charsets.UTF_8))).joinToString("\n")
        val scope = "$date/$region/$service/aws4_request"
        val stringToSign = listOf(ALGORITHM, amzDate, scope, sha256Hex(canonicalRequest.toByteArray(Charsets.UTF_8))).joinToString("\n")
        val signature = hmac(signingKey(creds.secretKey, date, region, service), stringToSign).toHex()
        val out = linkedMapOf(
            "Content-Type" to contentType,
            "X-Amz-Date" to amzDate,
            "Authorization" to "$ALGORITHM Credential=${creds.accessKeyId}/$scope, SignedHeaders=$signedHeaders, Signature=$signature",
        )
        creds.sessionToken?.let { out["X-Amz-Security-Token"] = it }
        return out
    }
}
