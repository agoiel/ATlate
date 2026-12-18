package com.manhwatranslator.core

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class AutoLangTest {
    @Test
    fun choosesKoreanJapaneseAndChineseVariants() {
        val ko = AutoLang.choose(mapOf("ko" to "안녕하세요 선배님", "ja" to "口力", "latin" to "OJ Ll"), "en")
        assertEquals("ko", ko)

        val ja = AutoLang.choose(mapOf("ko" to "", "ja" to "これはテストです！ありがとう", "zh" to "これはテストです", "latin" to ""), "ko")
        assertEquals("ja", ja)

        val zhSimp = AutoLang.choose(mapOf("ko" to "", "ja" to "这是我们的世界变化很快", "zh" to "这是我们的世界变化很快", "latin" to ""), "ko")
        assertEquals("zh", zhSimp)

        val zhTrad = AutoLang.choose(mapOf("ko" to "", "ja" to "這是我們的世界變化很快", "zh" to "這是我們的世界變化很快", "latin" to ""), "ko")
        assertEquals("zh-tw", zhTrad)
    }

    @Test
    fun preservesSelectedLatinLanguageAndReturnsNullOnNoise() {
        val en = AutoLang.choose(mapOf("ko" to "", "ja" to "", "zh" to "", Languages.LATIN to "Hello world this is English"), "es")
        assertEquals("es", en)

        val latinFallback = AutoLang.choose(mapOf("ko" to "", "ja" to "", "zh" to "", Languages.LATIN to "Hello world this is English"), "ko")
        assertEquals(Languages.LATIN, latinFallback)

        val noise = AutoLang.choose(mapOf("ko" to "?!", "ja" to "123", Languages.LATIN to "OJ Ll I7"), "ko")
        assertNull(noise)
    }

    @Test
    fun fitClassifiesGoodBadAndEmptyText() {
        assertEquals(AutoLang.EMPTY, AutoLang.fit("?!...", "ko"))
        assertEquals(AutoLang.GOOD, AutoLang.fit("안녕하세요 반갑습니다", "ko"))
        assertEquals(AutoLang.BAD, AutoLang.fit("Hello world from England", "ko"))
        assertEquals(AutoLang.BAD, AutoLang.fit("これは日本語のテストです", "zh"))
        assertEquals(AutoLang.BAD, AutoLang.fit("這是繁體中文的長句子測試", "ja"))
    }
}
