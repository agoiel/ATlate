package com.manhwatranslator.core

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class GlossaryTest {
    @Test
    fun findAndApplyAnchorsRespectWordAndVerbBoundaries() {
        val g = Glossary(
            name = "Test",
            sourceLang = "ko",
            entries = listOf(
                GlossaryEntry("형", "хён"),
                GlossaryEntry("선배", "сонбэ"),
                GlossaryEntry("선배님", "сонбэ-ним"),
                GlossaryEntry("각성", "пробуждение"),
                GlossaryEntry("Gate", "Врата"),
                GlossaryEntry("田中", "Танака"),
            ),
            targetLang = "ru",
        )

        // «인형» (кукла) не должно совпасть с «형», а «선배님» находит оба префикса
        val found = g.find(listOf("인형을 봤어", "선배님 안녕하세요", "Gatekeeper opened the Gate", "強くなった田中さん"))
        val sources = found.map { it.source }.toSet()
        assertFalse("인형 should not match 형", "형" in sources)
        assertTrue("선배님" in sources && "선배" in sources)
        assertTrue("Gate" in sources)
        assertTrue("田中" in sources)

        // Глагольное окончание «각성했다» не заменяется, а существительное «각성» — заменяется
        assertEquals("각성했다 и пробуждение", g.applyAnchors("각성했다 и 각성"))
        // Целое слово Gate заменяется, Gatekeeper — нет
        assertEquals("Gatekeeper at Врата", g.applyAnchors("Gatekeeper at Gate"))
    }

    @Test
    fun addTermsFiltersInvalidAndDeduplicatesKoreanParticles() {
        val g = Glossary("Auto", "ko", listOf(GlossaryEntry("강진우", "Кан Джину")), auto = true, targetLang = "ru")
        val page = listOf("강진우가 길드 마스터와 던전에 들어갔다.")
        val added = g.addTerms(
            listOf(
                GlossaryEntry("강진우가", "Кан Джину", "dup with particle"),
                GlossaryEntry("길드", "гильдия", "org"),
                GlossaryEntry("없는단어", "фантом", "not on page"),
                GlossaryEntry("이것은 문장입니다.", "Это предложение.", "sentence"),
                GlossaryEntry("던전", "던전", "untranslated"),
            ),
            page,
        )
        assertEquals(1, added.size)
        assertEquals("길드", added[0].source)
        assertTrue(added[0].auto)
        assertEquals(1, g.autoCount)
    }

    @Test
    fun jsonRoundTripPreservesFields() {
        val g = Glossary(
            name = "Solo",
            sourceLang = "ko",
            entries = listOf(
                GlossaryEntry("헌터", "охотник", "класс", auto = false),
                GlossaryEntry("길드", "гильдия", "", auto = true),
            ),
            auto = true,
            targetLang = "ru",
        )
        val parsed = Glossary.fromJson(g.toJson(), "fallback")
        assertEquals("Solo", parsed.name)
        assertEquals("ko", parsed.sourceLang)
        assertEquals("ru", parsed.targetLang)
        assertTrue(parsed.auto)
        assertEquals(2, parsed.entries.size)
        assertFalse(parsed.entries[0].auto)
        assertTrue(parsed.entries[1].auto)
        assertTrue(parsed.fits("ru"))
        assertFalse(parsed.fits("en"))

        val textParsed = Glossary.parseText("헌터 = охотник | класс\n길드 = гильдия [авто]")
        assertEquals(2, textParsed.size)
        assertEquals("класс", textParsed[0].note)
        assertTrue(textParsed[1].auto)
    }
}
