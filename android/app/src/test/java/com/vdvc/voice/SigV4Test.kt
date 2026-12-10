package com.vdvc.voice

import java.time.ZoneOffset
import java.time.ZonedDateTime
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/** Vectors shared with gateway/tests/test_kvs_signaling.py and cross-checked with botocore. */
class SigV4Test {
    private val creds = AwsCredentials("AKIDEXAMPLE", "wJalrXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY", "IQoJb3JpZ2luX2VjEXAMPLE/token+abc==")
    private val now = ZonedDateTime.of(2026, 12, 10, 8, 30, 0, 0, ZoneOffset.UTC)
    private val arn = "arn:aws:kinesisvideo:ap-south-1:123456789012:channel/vdvc-voice/1765350000000"

    @Test
    fun presignedWssUrlMatchesPythonAndBotocore() {
        val url = SigV4.presignWss(
            "wss://v-1a2b3c4d.kinesisvideo.ap-south-1.amazonaws.com",
            mapOf("X-Amz-ChannelARN" to arn, "X-Amz-ClientId" to "phone-test"),
            creds, "ap-south-1", now,
        )
        assertTrue(url, url.startsWith("wss://v-1a2b3c4d.kinesisvideo.ap-south-1.amazonaws.com/?X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-ChannelARN=arn%3Aaws%3Akinesisvideo"))
        assertTrue(url, url.contains("&X-Amz-Signature=51d4e962be6896df72bfa530b0a9df79d288d0f1d03db6c0065cf38d29272abc&"))
        assertTrue(url, url.contains("X-Amz-Security-Token=IQoJb3JpZ2luX2VjEXAMPLE%2Ftoken%2Babc%3D%3D"))
    }

    @Test
    fun headerSigningMatchesBotocore() {
        val body = "{\"ChannelARN\":\"$arn\",\"SingleMasterChannelEndpointConfiguration\":{\"Protocols\":[\"WSS\",\"HTTPS\"],\"Role\":\"VIEWER\"}}"
        val h = SigV4.signPost("https://kinesisvideo.ap-south-1.amazonaws.com/getSignalingChannelEndpoint", body, creds, "ap-south-1", "kinesisvideo", now)
        assertEquals(
            "AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/20261210/ap-south-1/kinesisvideo/aws4_request, SignedHeaders=content-type;host;x-amz-date;x-amz-security-token, Signature=a8097673000a62e6000a81fcc67bca0078e997bb7ffc609990558cad37659ca7",
            h["Authorization"],
        )
        assertEquals("20261210T083000Z", h["X-Amz-Date"])

        val body2 = "{\"ChannelARN\":\"$arn\",\"ClientId\":\"phone-test\",\"Service\":\"TURN\"}"
        val h2 = SigV4.signPost("https://v-1a2b3c4d.kinesisvideo.ap-south-1.amazonaws.com/v1/get-ice-server-config", body2, creds, "ap-south-1", "kinesisvideo", now)
        assertTrue(h2["Authorization"]!!.endsWith("Signature=529dda0f42d3fb0622a7ca276e5460e7e97a9ca5bee55925b4263ee9c7dc63e7"))
    }

    @Test
    fun uriEncodingIsRfc3986() {
        assertEquals("a%20b%2Bc%2F~-_.", SigV4.uriEncode("a b+c/~-_."))
        assertEquals("/v1/get-ice-server-config", SigV4.uriEncode("/v1/get-ice-server-config", encodeSlash = false))
    }
}
