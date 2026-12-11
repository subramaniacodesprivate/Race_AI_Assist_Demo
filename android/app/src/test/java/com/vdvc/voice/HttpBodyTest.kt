package com.vdvc.voice

import org.junit.Assert.assertEquals
import org.junit.Test

/** Regression: the sent Content-Type must equal the signed one (SignatureDoesNotMatch otherwise). */
class HttpBodyTest {
    @Test
    fun contentTypeIsSentExactlyAsSigned() {
        val b = Http.body("{\"a\":1}", "application/json")
        assertEquals("application/json", b.contentType().toString())
        assertEquals(7L, b.contentLength())
        assertEquals("application/x-amz-json-1.1", Http.body("{}", "application/x-amz-json-1.1").contentType().toString())
    }
}
