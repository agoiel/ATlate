package com.manhwatranslator.core

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class I18nTest {
    @Test
    fun trSwitchesBetweenRussianAndEnglish() {
        val prev = I18n.english
        try {
            I18n.english = false
            assertEquals("Готово", tr("Готово"))
            assertEquals("ko", I18n.lower("KO"))

            I18n.english = true
            assertEquals("Done", tr("Готово"))
            assertEquals("KO", I18n.lower("KO"))
            assertEquals("Gemini: request cancelled", trf("%s: запрос отменён", "Gemini"))
        } finally {
            I18n.english = prev
        }
    }

    @Test
    fun allEnglishTranslationsPreserveFormatSpecifiers() {
        val spec = Regex("%(?:\\d+\\$)?[-#+ 0,(]*\\d*(?:\\.\\d+)?[a-zA-Z%]")
        val mismatches = mutableListOf<String>()
        for ((ru, en) in I18n.EN) {
            val ruSpecs = spec.findAll(ru).map { it.value }.toList()
            val enSpecs = spec.findAll(en).map { it.value }.toList()
            if (ruSpecs != enSpecs) {
                mismatches.add("'$ru' ($ruSpecs) != '$en' ($enSpecs)")
            }
        }
        assertTrue("Format specifier mismatch:\n${mismatches.joinToString("\n")}", mismatches.isEmpty())
    }
}
