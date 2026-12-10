package com.vdvc.voice

import org.junit.Assert.assertEquals
import org.junit.Test

class LevelsTest {
    @Test
    fun levelsShortOrderAndNames() {
        val s = VoiceHub.levelsShort(mapOf("traction_control" to 6, "balance" to 5, "esp_stabilization" to 2))
        assertEquals("Bal 5 · TC 6 · ESP 2", s)
        assertEquals("no data", VoiceHub.levelsShort(emptyMap()))
    }
}
