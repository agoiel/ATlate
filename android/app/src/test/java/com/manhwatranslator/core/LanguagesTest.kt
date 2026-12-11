package com.manhwatranslator.core

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class LanguagesTest {
    @Test
    fun srcLookupFallsBackToDefault() {
        assertEquals("ko", Languages.src("ko").code)
        assertEquals("ja", Languages.src("ja").code)
        assertTrue(Languages.src("en").isLatin)
        assertFalse(Languages.src("ko").isLatin)
        assertEquals("ko", Languages.src("unknown-code").code)
    }

    @Test
    fun detectIdentifiesScriptsAccurately() {
        val ko = Languages.src("ko")
        val ja = Languages.src("ja")
        val en = Languages.src("en")

        assertEquals("ko", Languages.detect("안녕하세요", en).code)
        assertEquals("ja", Languages.detect("こんにちは世界", ko).code)
        assertEquals("zh", Languages.detect("你好世界", ko).code)
        // Kanji when Japanese is selected stays Japanese
        assertEquals("ja", Languages.detect("世界", ja).code)
        // Latin text when non-Latin is selected switches to generic Latin
        assertEquals(Languages.LATIN, Languages.detect("Hello world", ko).code)
        // Latin text when English is selected stays English
        assertEquals("en", Languages.detect("Hello world", en).code)
    }
}
